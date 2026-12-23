#!/usr/bin/env python3
"""Download a video via yt-dlp, or resolve a local file path.

Also fetches one caption track in VTT format so transcribe.py can parse it
without needing Whisper. A URL costs one page visit: the first yt-dlp call saves
the video details and the caption and media calls reuse them.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import gate


VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".flv", ".wmv"}

YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")
YOUTUBE_SPACING = 8
CAPTION_RETRY_SECONDS = 60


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


def _is_youtube(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith(f".{h}") for h in YOUTUBE_HOSTS)


def _yt_dlp(url: str, args: list[str]) -> tuple[int, str]:
    """Run yt-dlp once; return its exit code and stderr, which is also shown live."""
    cmd = ["yt-dlp"]
    if _is_youtube(url):
        gate.wait("youtube", YOUTUBE_SPACING)
        cmd += ["--sleep-requests", "0.75"]
        if os.environ.get("WATCH_YT_COOKIES") != "1":
            cmd.append("--no-cookies-from-browser")

    read_fd, write_fd = os.pipe()
    chunks: list[bytes] = []

    def tee() -> None:
        while chunk := os.read(read_fd, 4096):
            chunks.append(chunk)
            sys.stderr.write(chunk.decode("utf-8", "replace"))
            sys.stderr.flush()

    reader = threading.Thread(target=tee, daemon=True)
    reader.start()
    try:
        result = subprocess.run(cmd + args, stdout=sys.stderr, stderr=write_fd)
    finally:
        os.close(write_fd)
        reader.join()
        os.close(read_fd)
    return result.returncode, b"".join(chunks).decode("utf-8", "replace")


def _is_429(stderr: str) -> bool:
    return bool(re.search(r"HTTP Error 429|Too Many Requests", stderr, re.I))


def _stop_if_rate_limited(url: str, stderr: str) -> None:
    """Pause every session and stop, when YouTube refused the page itself.

    HTTP 403 is not a rate limit, so it never lands here.
    """
    if not _is_youtube(url):
        return
    if re.search(r"confirm you.{1,3}re not a bot", stderr, re.I):
        gate.block("youtube", 3600)
        raise gate.RateLimited(
            "YouTube asked for a bot check, so all YouTube calls pause for 60 minutes. "
            "After that, run the same command with WATCH_YT_COOKIES=1 to use the browser login.")
    if re.search(r"try again later", stderr, re.I):
        gate.block("youtube", 3600)
        raise gate.RateLimited(
            "YouTube said to try again later, so all YouTube calls pause for 60 minutes. "
            "Run the same command again after that.")
    if _is_429(stderr):
        gate.block("youtube", 900)
        raise gate.RateLimited(
            "YouTube answered HTTP 429, so all YouTube calls pause for 15 minutes. "
            "Run the same command again after that.")


def _pick_track(raw: dict) -> tuple[str, bool] | None:
    """Name the one caption track to request, and whether it is automatic.

    Order: a manual track in the video's own language, the original automatic
    track, then English. YouTube names the original automatic track
    "<lang>-orig"; a link with `tlang=` is a machine translation, never picked.
    """
    def usable(tracks: dict | None) -> list[str]:
        return sorted(
            name for name, formats in (tracks or {}).items()
            if name != "live_chat" and formats
            and not any("tlang=" in (f.get("url") or "") for f in formats))

    def match(names: list[str], language: str) -> str | None:
        base = language.split("-")[0]
        for wanted in (language, base):
            for name in names:
                if name.lower() == wanted:
                    return name
        return next((n for n in names if n.lower().startswith(f"{base}-")), None)

    manual = usable(raw.get("subtitles"))
    auto = usable(raw.get("automatic_captions"))
    originals = [n for n in auto if n.endswith("-orig")]
    plain = [n for n in auto if not n.endswith("-orig")]
    language = (raw.get("language") or "").lower()
    if not language and len(originals) == 1:
        language = originals[0].removesuffix("-orig").lower()

    if language and (name := match(manual, language)):
        return name, False
    if originals:
        # A dubbed video lists one "-orig" per dubbed audio track.
        spoken = match([n.removesuffix("-orig") for n in originals], language) if language else None
        return (f"{spoken}-orig" if spoken else originals[0]), True
    if language and (name := match(plain, language)):
        return name, True
    if name := match(manual, "en"):
        return name, False
    if name := match(plain, "en"):
        return name, True
    return None


def _fetch_track(url: str, out_dir: Path, info_path: Path, track: str, automatic: bool) -> Path | None:
    """Fetch one caption track from the saved details; None means it was blocked."""
    args = [
        "--skip-download",
        "--load-info-json", str(info_path),
        "--write-auto-subs" if automatic else "--write-subs",
        "--sub-langs", re.escape(track),
        "--sub-format", "vtt",
        "--convert-subs", "vtt",
        # Without this a caption 429 makes yt-dlp fetch the page again.
        "--ignore-errors",
        "-o", str(out_dir / "video.%(ext)s"),
    ]
    target = out_dir / f"video.{track}.vtt"
    _, stderr = _yt_dlp(url, args)
    if not target.exists() and _is_youtube(url) and _is_429(stderr):
        print(f"[watch] captions answered HTTP 429; retrying once in {CAPTION_RETRY_SECONDS}s",
              file=sys.stderr)
        time.sleep(CAPTION_RETRY_SECONDS)
        _yt_dlp(url, args)
    return target if target.exists() else None


def fetch_captions(url: str, out_dir: Path) -> dict:
    """Fetch metadata and the best VTT caption track without downloading video.

    `caption_state` is `found`, `none` (the video lists no usable track) or
    `blocked` (a track may exist but could not be fetched).
    """
    if shutil.which("yt-dlp") is None:
        raise SystemExit("yt-dlp is not installed. Install with: brew install yt-dlp")

    out_dir.mkdir(parents=True, exist_ok=True)
    info_path = out_dir / "video.info.json"
    info_path.unlink(missing_ok=True)
    code, stderr = _yt_dlp(url, [
        "--skip-download",
        "--write-info-json",
        "--no-playlist",
        "--no-write-playlist-metafiles", "--playlist-items", "1",
        "--ignore-errors",
        "-o", str(out_dir / "video.%(ext)s"),
        "--",
        url,
    ])

    subtitle: Path | None = None
    state = "blocked"
    try:
        raw = json.loads(info_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _stop_if_rate_limited(url, stderr)
        print(f"[watch] yt-dlp exited {code} without video details; captions are unknown",
              file=sys.stderr)
    else:
        picked = _pick_track(raw)
        if picked is None:
            state = "none"
        else:
            subtitle = _fetch_track(url, out_dir, info_path, *picked)
            state = "found" if subtitle else "blocked"
    return {
        "video_path": None,
        "subtitle_path": str(subtitle) if subtitle else None,
        "info": _read_info(info_path, url) or {"url": url},
        "downloaded": False,
        "caption_state": state,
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
    fetched: dict | None = None,
) -> dict:
    """Download the media. `fetched` is what `fetch_captions` returned, if it ran."""
    if shutil.which("yt-dlp") is None:
        raise SystemExit("yt-dlp is not installed. Install with: brew install yt-dlp")

    out_dir.mkdir(parents=True, exist_ok=True)
    info_path = out_dir / "video.info.json"
    if fetched is None and not info_path.exists():
        fetched = fetch_captions(url, out_dir)

    fmt = "ba/bestaudio" if audio_only else "bv*[height<=720]+ba/b[height<=720]/bv+ba/b"
    args = [
        "-N", "8",
        "-f", fmt,
        "--merge-output-format", "mp4",
        "--no-playlist",
        "--no-write-playlist-metafiles", "--playlist-items", "1",
        "--ignore-errors",
        "-o", str(out_dir / "video.%(ext)s"),
    ]
    from_url = args + ["--write-info-json", "--", url]
    reused = info_path.exists()

    code, stderr = _yt_dlp(url, args + ["--load-info-json", str(info_path)] if reused else from_url)
    video = _pick_video(out_dir)
    if video is None and reused:
        # Saved media links expire, and with --ignore-errors yt-dlp does not go
        # back to the page for fresh ones. --abort-on-error would, but it also
        # turns a harmless cookie-store error into a failed run.
        _stop_if_rate_limited(url, stderr)
        print("[watch] saved media links did not work; asking the page once more", file=sys.stderr)
        code, stderr = _yt_dlp(url, from_url)
        video = _pick_video(out_dir)
    if video is None:
        _stop_if_rate_limited(url, stderr)
        raise SystemExit(
            f"yt-dlp did not produce a video file in {out_dir} (exit {code})"
        )

    info = _read_info(info_path, url)
    if fetched is None:
        subtitle = _pick_subtitle(out_dir, info.get("language"))
        fetched = {"subtitle_path": str(subtitle) if subtitle else None,
                   "caption_state": "found" if subtitle else "none"}
    known = fetched.get("info") or {}
    return {
        "video_path": str(video),
        "subtitle_path": fetched.get("subtitle_path"),
        "info": (known if known.get("id") else info or known) or {"url": url},
        "downloaded": True,
        "caption_state": fetched.get("caption_state") or "none",
    }


def download(
    source: str,
    out_dir: Path,
    audio_only: bool = False,
    fetched: dict | None = None,
) -> dict:
    if is_url(source):
        return download_url(source, out_dir, audio_only=audio_only, fetched=fetched)
    return resolve_local(source)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("usage: download.py <url-or-path> <out-dir>", file=sys.stderr)
        raise SystemExit(2)
    result = download(sys.argv[1], Path(sys.argv[2]))
    print(json.dumps(result, indent=2))
