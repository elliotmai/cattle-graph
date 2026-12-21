#!/usr/bin/env python3
"""Keep our own copy of the videos on GalaxyFarm's sale lots.

Sale pages host lot videos as HLS streams (CCI Auction) or Vimeo links (SC
Online Sales), and they vanish when the sale ends. GalaxyFarm's
`/api/cron/media-queue` lists the ones with no copy and an upload address for
each; this downloads one with ffmpeg (HLS) or yt-dlp (Vimeo), PUTs the mp4 to
that address, and moves on. GalaxyFarm finds the copy by its key, so nothing is
reported back.

    GF_URL=https://galaxyfarm.netlify.app GF_CRON_KEY=... ./deploy/save_videos.py

Needs ffmpeg and yt-dlp on the box. Ten videos a run; runs daily from
cattle-refresh and can be run by hand.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request

MAX_BYTES = 400 * 1024 * 1024


def fetch(url: str, key: str) -> list[dict]:
    req = urllib.request.Request(
        url.rstrip("/") + "/api/cron/media-queue",
        headers={"authorization": f"Bearer {key}", "user-agent": "cattle-graph-save-videos"},
    )
    with urllib.request.urlopen(req, timeout=120) as response:  # noqa: S310 (our own site)
        return json.load(response).get("items", [])


def download_command(url: str, out: str) -> list[str] | None:
    """The command that writes `url` as an mp4 at `out`, or None for a link we cannot read."""
    if ".m3u8" in url:
        return ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", url, "-c", "copy",
                "-bsf:a", "aac_adtstoasc", out]
    if "vimeo.com" in url or "youtube.com" in url or "youtu.be" in url:
        return ["yt-dlp", "--quiet", "--no-playlist", "-f", "mp4/best", "-o", out, url]
    if url.lower().split("?")[0].endswith(".mp4"):
        return ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", url, "-c", "copy", out]
    return None


def upload(path: str, upload_url: str, content_type: str) -> None:
    size = os.path.getsize(path)
    if size == 0 or size > MAX_BYTES:
        raise RuntimeError(f"{size} bytes is not a video worth keeping")
    with open(path, "rb") as handle:
        req = urllib.request.Request(upload_url, data=handle, method="PUT",
                                     headers={"content-type": content_type, "content-length": str(size)})
        with urllib.request.urlopen(req, timeout=1800):  # noqa: S310 (signed bucket URL)
            pass


def main() -> int:
    url = os.environ.get("GF_URL", "").strip()
    key = os.environ.get("GF_CRON_KEY", "").strip()
    if not url or not key:
        print("GF_URL and GF_CRON_KEY are not set; nothing to do", file=sys.stderr)
        return 0
    if shutil.which("ffmpeg") is None:
        print("ffmpeg is not installed on this box", file=sys.stderr)
        return 1
    saved = failed = 0
    for item in fetch(url, key):
        command_dir = tempfile.mkdtemp(prefix="sale-video-")
        out = os.path.join(command_dir, "video.mp4")
        try:
            command = download_command(item["url"], out)
            if command is None:
                print(f"skipped (unknown video type): {item['url']}", file=sys.stderr)
                continue
            subprocess.run(command, check=True, timeout=1800)
            upload(out, item["uploadUrl"], item.get("contentType", "video/mp4"))
            saved += 1
        except Exception as error:  # one bad video must not stop the rest
            failed += 1
            print(f"failed {item.get('url')}: {error}", file=sys.stderr)
        finally:
            shutil.rmtree(command_dir, ignore_errors=True)
    print(f"{saved} videos saved, {failed} failed", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
