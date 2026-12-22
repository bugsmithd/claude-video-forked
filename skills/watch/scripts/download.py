#!/usr/bin/env python3
"""Download a video via yt-dlp, or resolve a local file path.

Also fetches subtitles (manual first, then auto-generated) in VTT format so
transcribe.py can parse them without needing Whisper.
"""
from __future__ import annotations

import glob
import json
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse


VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".flv", ".wmv"}

# YouTube tags the spoken-language auto-caption track "<lang>-orig" (e.g. "tr-orig")
# and every other language is a machine translation of it. Requesting only "en.*"
# silently returns an English translation of a non-English video, so ask for the
# original first and keep English as the fallback for sources with no -orig track.
#
# The English half is spelled out rather than "en.*" on purpose: the wildcard also
# matches YouTube's ~30 auto-translated tracks (en-ar, en-zh, ...), which
# _pick_subtitle never selects and which trigger HTTP 429 on the way.
#
# Known gap: a video with MANUAL subtitles in a non-English language matches
# neither pattern and comes back with no captions. Reading info.json's "language"
# field and requesting it directly is the fix if that case shows up.
SUB_LANGS = ".*-orig,en,en-US,en-GB"


def is_url(source: str) -> bool:
    if source.startswith("-"):
        return False
    parsed = urlparse(source)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def resolve_local(path: str) -> dict:
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise SystemExit(f"File not found: {p}")
    if p.suffix.lower() not in VIDEO_EXTS:
        print(
            f"[watch] warning: {p.suffix} is not a known video extension, proceeding anyway",
            file=sys.stderr,
        )
    # A subtitle file sitting beside the video is the local equivalent of a
    # caption track, and ignoring it meant handing /watch a recording and its
    # own transcript still transcribed the audio from scratch.
    sidecars = sorted(p.parent.glob(f"{glob.escape(p.stem)}*.vtt"))
    return {
        "video_path": str(p),
        "subtitle_path": str(sidecars[0]) if sidecars else None,
        "info": {"title": p.name, "url": str(p)},
        "downloaded": False,
    }


def _pick_subtitle(out_dir: Path, language: str | None = None) -> Path | None:
    candidates = sorted(out_dir.glob("video*.vtt"))
    if not candidates:
        return None
    # An auto-dubbed video carries one "<lang>-orig" track per dubbed audio
    # track, so "-orig" alone no longer names the spoken one. The video's own
    # declared language does ("en-US" -> "en-orig"); without it the first
    # "-orig" below is kept, as before.
    if language:
        base = language.split("-")[0].lower()
        for tag in (language.lower(), base):
            for c in candidates:
                if c.name.lower().endswith(f".{tag}-orig.vtt"):
                    return c
    # The spoken-language track wins over any translation of it, so "-orig" is
    # checked before the English markers. Without this the English translation is
    # picked even when the original was downloaded alongside it.
    for markers in (("-orig.",), (".en.", ".en-US.", ".en-GB.")):
        for c in candidates:
            if any(m in c.name for m in markers):
                return c
    return candidates[0]


def _pick_video(out_dir: Path) -> Path | None:
    for ext in (".mp4", ".mkv", ".webm", ".mov", ".m4a", ".mp3", ".opus"):
        for candidate in out_dir.glob(f"video*{ext}"):
            return candidate
    for candidate in out_dir.glob("video.*"):
        if candidate.suffix.lower() in VIDEO_EXTS:
            return candidate
    return None


def fetch_captions(url: str, out_dir: Path) -> dict:
    """Fetch metadata and best available VTT captions without downloading video."""
    if shutil.which("yt-dlp") is None:
        raise SystemExit("yt-dlp is not installed. Install with: brew install yt-dlp")

    out_dir.mkdir(parents=True, exist_ok=True)
    output_template = str(out_dir / "video.%(ext)s")
    cmd = [
        "yt-dlp",
        "--skip-download",
        "--write-info-json",
        "--write-subs",
        "--write-auto-subs",
        "--sub-langs", SUB_LANGS,
        "--sub-format", "vtt",
        "--convert-subs", "vtt",
        "--no-playlist",
        "--ignore-errors",
        "-o", output_template,
        "--",
        url,
    ]
    result = subprocess.run(cmd, stdout=sys.stderr, stderr=sys.stderr)
    if result.returncode != 0:
        print(
            f"[watch] yt-dlp exited {result.returncode} during caption fetch; "
            f"captions may be unavailable",
            file=sys.stderr,
        )
    info = _read_info(out_dir / "video.info.json", url)
    subtitle = _pick_subtitle(out_dir, (info or {}).get("language"))
    return {
        "video_path": None,
        "subtitle_path": str(subtitle) if subtitle else None,
        "info": info or {"url": url},
        "downloaded": False,
    }


def _read_info(info_path: Path, url: str) -> dict:
    info: dict = {}
    if info_path.exists():
        try:
            raw = json.loads(info_path.read_text(encoding="utf-8"))
            info = {
                # `id` IS LOAD-BEARING, not metadata. Note mode names a run
                # directory after it, and while this projection dropped the key
                # every URL run fell through to the fallback meant for local
                # files -- `--make-note` on a YouTube link filed itself under
                # `local-<digest of the URL>` and reported nothing wrong.
                # video_id_of's unit test passed throughout, because it was
                # handed a dict this function never produced.
                "id": raw.get("id"),
                "display_id": raw.get("display_id"),
                "title": raw.get("title"),
                "uploader": raw.get("uploader") or raw.get("channel"),
                "duration": raw.get("duration"),
                # The uploader's declared language, seeding the OpenRouter pin.
                "language": raw.get("language"),
                "url": raw.get("webpage_url") or url,
            }
        except Exception as exc:
            print(f"[watch] info.json parse failed: {exc}", file=sys.stderr)
            info = {"url": url}
    return info


def download_url(
    url: str,
    out_dir: Path,
    audio_only: bool = False,
) -> dict:
    if shutil.which("yt-dlp") is None:
        raise SystemExit("yt-dlp is not installed. Install with: brew install yt-dlp")

    out_dir.mkdir(parents=True, exist_ok=True)
    output_template = str(out_dir / "video.%(ext)s")

    fmt = "ba/bestaudio" if audio_only else "bv*[height<=720]+ba/b[height<=720]/bv+ba/b"
    cmd = [
        "yt-dlp",
        "-N", "8",
        "-f", fmt,
        "--merge-output-format", "mp4",
        "--write-info-json",
        "--write-subs",
        "--write-auto-subs",
        "--sub-langs", SUB_LANGS,
        "--sub-format", "vtt",
        "--convert-subs", "vtt",
        "--no-playlist",
        "--ignore-errors",
        "-o", output_template,
        "--",
        url,
    ]

    # yt-dlp may exit non-zero if a subtitle variant fails (e.g. 429) even when
    # the video itself downloaded fine. Treat "video file present" as success.
    result = subprocess.run(cmd, stdout=sys.stderr, stderr=sys.stderr)
    video = _pick_video(out_dir)
    if video is None:
        raise SystemExit(
            f"yt-dlp did not produce a video file in {out_dir} (exit {result.returncode})"
        )

    info = _read_info(out_dir / "video.info.json", url)
    subtitle = _pick_subtitle(out_dir, (info or {}).get("language"))

    return {
        "video_path": str(video),
        "subtitle_path": str(subtitle) if subtitle else None,
        "info": info or {"url": url},
        "downloaded": True,
    }


def download(
    source: str,
    out_dir: Path,
    audio_only: bool = False,
) -> dict:
    if is_url(source):
        return download_url(source, out_dir, audio_only=audio_only)
    return resolve_local(source)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("usage: download.py <url-or-path> <out-dir>", file=sys.stderr)
        raise SystemExit(2)
    result = download(sys.argv[1], Path(sys.argv[2]))
    print(json.dumps(result, indent=2))
