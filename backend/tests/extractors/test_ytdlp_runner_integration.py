"""Integration tests that run the real yt-dlp subprocess.

They download from a local HTTP server, so they never touch the internet.
"""

import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from app.extractors.base import DownloadCancelled
from app.extractors.ytdlp.runner import ProgressUpdate, YtDlpRunner, ytdlp_installed

pytestmark = pytest.mark.skipif(not ytdlp_installed(), reason="yt-dlp is not installed")

SIZE = 2 * 1024 * 1024


class _Handler(BaseHTTPRequestHandler):
    delay = 0.0

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(SIZE))
        self.end_headers()
        chunk = b"x" * 65536
        for _ in range(SIZE // len(chunk)):
            try:
                self.wfile.write(chunk)
                self.wfile.flush()
            except BrokenPipeError:
                return
            if self.delay:
                time.sleep(self.delay)

    def log_message(self, *args: object) -> None:
        return


@pytest.fixture
def server():
    servers: list[HTTPServer] = []

    def factory(delay: float = 0.0) -> str:
        handler = type("Handler", (_Handler,), {"delay": delay})
        httpd = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        servers.append(httpd)
        return f"http://127.0.0.1:{httpd.server_port}/clip.mp4"

    yield factory
    for httpd in servers:
        httpd.shutdown()


def test_real_download_reports_progress_and_returns_the_file(server, tmp_path: Path) -> None:
    url = server()
    workdir = tmp_path / "work"
    workdir.mkdir()
    updates: list[ProgressUpdate] = []

    async def progress(update: ProgressUpdate) -> None:
        updates.append(update)

    async def never() -> bool:
        return False

    path = asyncio.run(
        YtDlpRunner(timeout_seconds=120).download(
            url,
            format_selector="best",
            workdir=workdir,
            output_template="%(title).150B [%(id)s].%(ext)s",
            progress=progress,
            cancellation=never,
        )
    )

    assert path.is_file()
    assert path.stat().st_size == SIZE
    assert updates, "yt-dlp progress was never reported"
    assert updates[-1].bytes_downloaded == SIZE
    assert updates[-1].total_bytes == SIZE


def test_cancelling_stops_the_process_and_keeps_the_partial_file(server, tmp_path: Path) -> None:
    url = server(delay=0.05)
    workdir = tmp_path / "work"
    workdir.mkdir()
    started = time.monotonic()

    async def progress(_update: ProgressUpdate) -> None:
        return None

    async def cancel_soon() -> bool:
        return time.monotonic() - started > 1

    with pytest.raises(DownloadCancelled):
        asyncio.run(
            YtDlpRunner(timeout_seconds=120).download(
                url,
                format_selector="best",
                workdir=workdir,
                output_template="%(title).150B [%(id)s].%(ext)s",
                progress=progress,
                cancellation=cancel_soon,
            )
        )

    assert time.monotonic() - started < 30
    leftovers = [item.name for item in workdir.iterdir()]
    assert any(name.endswith(".part") for name in leftovers), leftovers
