"""yt-dlp calls made by download.py.

A YouTube run makes one page visit: call 1 saves the video details, and the
caption and media calls reuse them. Exactly one caption track is requested,
because asking for many auto-translated tracks is what draws HTTP 429, and
"blocked" must never look like "this video has no captions".
"""
from __future__ import annotations

import functools
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "watch" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import download  # noqa: E402
import gate  # noqa: E402
import notemode  # noqa: E402

URL = "https://www.youtube.com/watch?v=rlOpbu3Enkw"


BOT_CHECK = "ERROR: [youtube] x: Sign in to confirm you\u2019re not a bot. Use --cookies"
CAPTION_429 = ("WARNING: Unable to download video subtitles for 'en-orig': "
               "HTTP Error 429: Too Many Requests")


def _track(name: str, translated: bool = False) -> list[dict]:
    url = f"https://www.youtube.com/api/timedtext?lang={name}"
    return [{"ext": "vtt", "url": url + (f"&tlang={name}" if translated else "")}]


ENGLISH = {"id": "rlOpbu3Enkw", "language": "en",
           "automatic_captions": {"en-orig": _track("en"), "tr": _track("tr", True)}}


class FakeYtDlp:
    """Stands in for subprocess.run: writes the files yt-dlp would write."""

    def __init__(self, info: dict | None, page_error: str = "",
                 caption_errors: tuple[str, ...] = (), media_error: str = "") -> None:
        self.info = info
        self.page_error = page_error
        self.caption_errors = list(caption_errors)
        self.media_error = media_error
        self.calls: list[list[str]] = []

    def __call__(self, cmd, *args, stderr=None, **kwargs):
        self.calls.append(list(cmd))
        out_dir = Path(cmd[cmd.index("-o") + 1]).parent
        error = ""
        if "--sub-langs" in cmd:
            if self.caption_errors:
                error = self.caption_errors.pop(0)
            else:
                name = cmd[cmd.index("--sub-langs") + 1].replace("\\", "")
                (out_dir / f"video.{name}.vtt").write_text("WEBVTT\n", encoding="utf-8")
        elif "--skip-download" in cmd:
            error = self.page_error
            if self.info is not None:
                _info_json(out_dir, **self.info)
        else:
            error = self.media_error
            if not error:
                (out_dir / "video.mp4").write_bytes(b"\x00")
        os.write(stderr, error.encode())

        class _Result:
            returncode = 1 if error else 0

        return _Result()


@pytest.fixture
def yt_dlp(monkeypatch):
    monkeypatch.setattr(download.shutil, "which", lambda name: f"/usr/bin/{name}")

    def install(info, **kwargs) -> FakeYtDlp:
        fake = FakeYtDlp(info, **kwargs)
        monkeypatch.setattr(download.subprocess, "run", fake)
        return fake

    return install


def _gate_state() -> dict:
    return json.loads((Path(os.environ["WATCH_STATE_DIR"]) / "youtube.json").read_text())


def test_one_page_visit_and_one_caption_track(yt_dlp, tmp_path):
    fake = yt_dlp(ENGLISH)
    got = download.fetch_captions(URL, tmp_path)
    page, captions = fake.calls
    assert URL in page and not any("sub" in arg for arg in page)
    assert URL not in captions and "--ignore-errors" in captions
    assert captions[captions.index("--load-info-json") + 1] == str(tmp_path / "video.info.json")
    assert captions[captions.index("--sub-langs") + 1] == r"en\-orig"
    assert got["caption_state"] == "found"
    assert Path(got["subtitle_path"]).name == "video.en-orig.vtt"


def test_no_listed_track_is_none_with_no_second_call(yt_dlp, tmp_path):
    fake = yt_dlp({"id": "x", "language": "tr",
                   "automatic_captions": {"en": _track("en", True)}})
    got = download.fetch_captions(URL, tmp_path)
    assert (got["caption_state"], got["subtitle_path"], len(fake.calls)) == ("none", None, 1)


def test_a_caption_429_is_retried_once_then_blocked_and_the_video_still_downloads(
        yt_dlp, tmp_path, fake_clock):
    fake = yt_dlp(ENGLISH, caption_errors=(CAPTION_429, CAPTION_429))
    got = download.fetch_captions(URL, tmp_path)
    assert (got["caption_state"], len(fake.calls)) == ("blocked", 3)
    assert 60 in fake_clock.sleeps
    assert "blocked_until" not in _gate_state()
    assert download.download_url(URL, tmp_path, fetched=got)["caption_state"] == "blocked"


def test_a_caption_429_that_clears_is_found(yt_dlp, tmp_path):
    yt_dlp(ENGLISH, caption_errors=(CAPTION_429,))
    assert download.fetch_captions(URL, tmp_path)["caption_state"] == "found"


def test_an_unknown_caption_error_is_blocked_without_a_retry(yt_dlp, tmp_path):
    fake = yt_dlp(ENGLISH, caption_errors=("WARNING: something new",))
    assert download.fetch_captions(URL, tmp_path)["caption_state"] == "blocked"
    assert len(fake.calls) == 2


def test_the_download_reuses_the_details_and_keeps_the_captions(yt_dlp, tmp_path):
    fake = yt_dlp(ENGLISH)
    fetched = download.fetch_captions(URL, tmp_path)
    got = download.download_url(URL, tmp_path, fetched=fetched)
    media = fake.calls[2]
    assert "--load-info-json" in media and URL not in media
    assert not any("sub" in arg for arg in media)
    assert got["subtitle_path"] == fetched["subtitle_path"]
    assert got["info"]["id"] == "rlOpbu3Enkw"


def test_the_download_uses_the_url_when_no_details_were_saved(yt_dlp, tmp_path):
    fake = yt_dlp(None, page_error="ERROR: network is down")
    fetched = download.fetch_captions(URL, tmp_path)
    got = download.download_url(URL, tmp_path, fetched=fetched)
    assert URL in fake.calls[1] and "--load-info-json" not in fake.calls[1]
    assert got["caption_state"] == "blocked"


@pytest.mark.parametrize("error, seconds, says", [
    ("ERROR: HTTP Error 429: Too Many Requests", 900, "429"),
    ("ERROR: This content isn't available, try again later.", 3600, "try again later"),
    (BOT_CHECK, 3600, "WATCH_YT_COOKIES=1"),
])
def test_a_refused_page_pauses_every_session(yt_dlp, tmp_path, fake_clock, error, seconds, says):
    yt_dlp(None, page_error=error)
    with pytest.raises(gate.RateLimited, match=says):
        download.fetch_captions(URL, tmp_path)
    assert _gate_state()["blocked_until"] == pytest.approx(fake_clock.now + seconds)


def test_a_403_asks_the_page_once_more_and_never_pauses(yt_dlp, tmp_path):
    fake = yt_dlp(ENGLISH, media_error="ERROR: unable to download video data: HTTP Error 403: Forbidden")
    fetched = download.fetch_captions(URL, tmp_path)
    with pytest.raises(SystemExit, match="did not produce a video"):
        download.download_url(URL, tmp_path, fetched=fetched)
    assert "--load-info-json" in fake.calls[2] and URL in fake.calls[3]
    assert len(fake.calls) == 4
    assert "blocked_until" not in _gate_state()


def test_youtube_calls_use_no_cookies_unless_asked(yt_dlp, tmp_path, monkeypatch):
    fake = yt_dlp(ENGLISH)
    download.download_url(URL, tmp_path, fetched=download.fetch_captions(URL, tmp_path))
    assert len(fake.calls) == 3
    for call in fake.calls:
        assert "--no-cookies-from-browser" in call
        assert call[call.index("--sleep-requests") + 1] == "0.75"

    monkeypatch.setenv("WATCH_YT_COOKIES", "1")
    download.fetch_captions(URL, tmp_path)
    assert not any("--no-cookies-from-browser" in call for call in fake.calls[3:])


def test_other_sites_skip_the_gate_and_the_youtube_flags(yt_dlp, tmp_path):
    fake = yt_dlp(ENGLISH)
    download.fetch_captions("https://notyoutube.com/v/1", tmp_path)
    assert not any("--no-cookies-from-browser" in c or "--sleep-requests" in c for c in fake.calls)
    assert not (Path(os.environ["WATCH_STATE_DIR"]) / "youtube.json").exists()


@pytest.mark.skipif(shutil.which("yt-dlp") is None, reason="needs the real yt-dlp")
def test_a_page_with_two_videos_gives_the_first_ones_captions(tmp_path, monkeypatch):
    """Real yt-dlp on a local page: the page's own details must not replace the video's."""
    site = tmp_path / "site"
    site.mkdir()
    page = ""
    for name in ("first", "second"):
        (site / f"{name}.mp4").write_bytes(b"\x00" * 64)
        (site / f"{name}.vtt").write_text(
            f"WEBVTT\n\n00:00.000 --> 00:01.000\n{name}\n", encoding="utf-8")
        page += (f'<video src="{name}.mp4">'
                 f'<track kind="subtitles" srclang="en" src="{name}.vtt"></video>')
    (site / "page.html").write_text(f"<html><title>Two</title>{page}</html>", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            got = download.fetch_captions(
                f"http://127.0.0.1:{server.server_port}/page.html", tmp_path / "out")
        finally:
            server.shutdown()
    assert got["caption_state"] == "found"
    assert "first" in Path(got["subtitle_path"]).read_text(encoding="utf-8")


def test_a_gate_folder_that_cannot_be_written_does_not_stop_the_run(yt_dlp, tmp_path, monkeypatch):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    if os.access(locked, os.W_OK):
        pytest.skip("this user can write anywhere")
    monkeypatch.setenv("WATCH_STATE_DIR", str(locked / "gate"))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    yt_dlp(ENGLISH)
    assert download.fetch_captions(URL, tmp_path / "out")["caption_state"] == "found"
    assert (tmp_path / "watch-gate" / "youtube.json").exists()


@pytest.mark.parametrize("raw, want", [
    # A manual track in the video's own language beats the automatic original.
    ({"language": "tr", "subtitles": {"en": _track("en"), "tr": _track("tr")},
      "automatic_captions": {"tr-orig": _track("tr")}}, ("tr", False)),
    # The original beats a manual English translation.
    ({"language": "tr", "subtitles": {"en": _track("en")},
      "automatic_captions": {"tr-orig": _track("tr")}}, ("tr-orig", True)),
    ({"language": "tr", "subtitles": {"en-GB": _track("en-GB")}}, ("en-GB", False)),
    ({"subtitles": {"live_chat": [{"ext": "json"}]}}, None),
    ({"subtitles": None, "automatic_captions": None}, None),
])
def test_pick_track_order(raw, want):
    assert download._pick_track(raw) == want


def test_pick_subtitle_prefers_original_over_translation(tmp_path):
    for name in ("video.en.vtt", "video.tr-orig.vtt"):
        (tmp_path / name).write_text("WEBVTT\n", encoding="utf-8")
    assert download._pick_subtitle(tmp_path).name == "video.tr-orig.vtt"


# --- an auto-dubbed video ----------------------------------------------------
# YouTube's auto-dubbing gives each dubbed audio track its own "<lang>-orig"
# caption track, so one English video arrived with twenty of them. The picker
# took the first alphabetically, and a captions-only note on Bt7Wn3Kd9Qy
# (2026-12-22, info.json language "en-US") was handed Bengali. The video's own
# declared language says which "-orig" is the spoken one.

@pytest.mark.parametrize("language, want", [
    ("en-US", "video.en-orig.vtt"),
    ("hi", "video.hi-orig.vtt"),
    (None, "video.bn-orig.vtt"),
])
def test_a_dubbed_video_gets_the_track_in_its_own_language(yt_dlp, tmp_path, language, want):
    yt_dlp({"id": "Bt7Wn3Kd9Qy", "language": language, "automatic_captions": {
        f"{name}-orig": _track(name) for name in ("bn", "de", "en", "hi")}})
    got = download.fetch_captions(URL, tmp_path)
    assert Path(got["subtitle_path"]).name == want


# --- what the projection is allowed to drop ----------------------------------
# `_read_info` narrows yt-dlp's info.json down to the handful of fields the
# report and the run record read. Narrowing is right, and it is also silent: a
# key dropped here fails somewhere that never mentions download.py. `id` was
# dropped, so `--make-note` on a YouTube link filed its run under
# `local-<digest>` and reported no error at all. `video_id_of`'s own unit test
# passed the whole time, because it was handed a dict this function never
# produces. These go through the real json instead.

def _info_json(tmp_path: Path, **fields) -> Path:
    path = tmp_path / "video.info.json"
    path.write_text(json.dumps(fields), encoding="utf-8")
    return path


def test_the_platform_id_survives_the_projection(tmp_path: Path):
    info = download._read_info(
        _info_json(tmp_path, id="dQw4w9WgXcQ", display_id="dQw4w9WgXcQ",
                   title="A Tutorial", uploader="Someone", duration=562.9,
                   webpage_url=URL),
        URL)
    assert info["id"] == "dQw4w9WgXcQ"


def test_a_url_run_is_named_after_the_video_not_a_digest(tmp_path: Path):
    """The composition, which is where the defect lived: each half was right
    and the pair was not."""
    info = download._read_info(
        _info_json(tmp_path, id="dQw4w9WgXcQ", title="A Tutorial",
                   webpage_url=URL),
        URL)
    assert notemode.video_id_of(URL, info) == "dQw4w9WgXcQ"


def test_display_id_alone_still_names_the_run(tmp_path: Path):
    """Both keys are carried, and each has to earn its line: some extractors
    give `display_id` and no `id` at all."""
    info = download._read_info(
        _info_json(tmp_path, display_id="some-slug", title="A Tutorial"), URL)
    assert notemode.video_id_of(URL, info) == "some-slug"


def test_a_source_with_no_id_still_falls_back(tmp_path: Path):
    info = download._read_info(_info_json(tmp_path, title="A Tutorial"), URL)
    assert notemode.video_id_of(URL, info).startswith("local-")
