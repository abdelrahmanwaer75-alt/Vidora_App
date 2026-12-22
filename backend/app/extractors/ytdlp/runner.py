"""Isolated yt-dlp subprocess runner.

The API process never downloads anything and the worker never imports yt-dlp's
internals: every platform operation is one `python -m yt_dlp` child process with
an argv list (never a shell), a scratch HOME, no user config and a hard timeout.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import shutil
import signal
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.extractors.base import DownloadCancelled

logger = logging.getLogger("vidora.ytdlp")

PROGRESS_PREFIX = "VIDORA_PROGRESS"
PATH_PREFIX = "VIDORA_PATH"
MAX_ERROR_LENGTH = 400
POLL_INTERVAL_SECONDS = 0.5

TRANSIENT_MARKERS = (
    "timed out",
    "timeout",
    "temporary failure",
    "connection reset",
    "connection aborted",
    "remote end closed",
    "http error 5",
    "http error 429",
    "too many requests",
    "unable to download webpage",
    "network is unreachable",
    "temporary failure in name resolution",
)


class YtDlpUnavailable(RuntimeError):
    """yt-dlp is not installed in this runtime."""


class YtDlpCommandError(RuntimeError):
    """yt-dlp exited non-zero; `retryable` says whether a retry can help."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class ProgressUpdate:
    bytes_downloaded: int
    total_bytes: int | None
    speed: float | None
    eta: int | None


def ytdlp_installed() -> bool:
    """True when the yt-dlp module can be executed with this interpreter."""
    try:
        return importlib.util.find_spec("yt_dlp") is not None
    except (ImportError, ValueError):
        return False


def _number(token: str) -> float | None:
    if token in {"NA", "None", ""}:
        return None
    try:
        return float(token)
    except ValueError:
        return None


def parse_progress_line(line: str) -> ProgressUpdate | None:
    """Parse one `--progress-template` line into a progress update."""
    if not line.startswith(PROGRESS_PREFIX):
        return None
    parts = line.split()
    if len(parts) < 6:
        return None
    downloaded = _number(parts[1])
    if downloaded is None or downloaded < 0:
        return None
    total = _number(parts[2])
    if total is None or total <= 0:
        total = _number(parts[3])
    if total is not None and total <= 0:
        total = None
    speed = _number(parts[4])
    eta = _number(parts[5])
    return ProgressUpdate(
        bytes_downloaded=int(downloaded),
        total_bytes=int(total) if total is not None else None,
        speed=speed if speed is not None and speed >= 0 else None,
        eta=int(eta) if eta is not None and eta >= 0 else None,
    )


def parse_path_line(line: str) -> str | None:
    """Return the final file path printed by `--print after_move:...`."""
    if not line.startswith(PATH_PREFIX):
        return None
    path = line[len(PATH_PREFIX) :].strip()
    return path or None


def classify_error(stderr: str) -> bool:
    """True when the failure looks transient and a bounded retry is worthwhile."""
    text = stderr.lower()
    return any(marker in text for marker in TRANSIENT_MARKERS)


def summarize_error(stderr: str, fallback: str) -> str:
    """Keep the last ERROR line so the client gets a short, useful reason."""
    for line in reversed([item.strip() for item in stderr.splitlines() if item.strip()]):
        if line.upper().startswith("ERROR"):
            return line[:MAX_ERROR_LENGTH]
    return (stderr.strip() or fallback)[:MAX_ERROR_LENGTH]


class YtDlpRunner:
    def __init__(
        self,
        *,
        executable: str | None = None,
        timeout_seconds: int = 1800,
        metadata_timeout_seconds: int = 120,
        max_filesize_mb: int = 2048,
        socket_timeout_seconds: int = 20,
        retries: int = 3,
        ffmpeg_location: str | None = None,
    ) -> None:
        self._executable = executable
        self._timeout_seconds = timeout_seconds
        self._metadata_timeout_seconds = metadata_timeout_seconds
        self._max_filesize_mb = max_filesize_mb
        self._socket_timeout_seconds = socket_timeout_seconds
        self._retries = retries
        self._ffmpeg_location = ffmpeg_location

    @property
    def available(self) -> bool:
        return self._base_command() is not None

    def _base_command(self) -> list[str] | None:
        if self._executable:
            resolved = shutil.which(self._executable) or self._executable
            return [resolved]
        if ytdlp_installed():
            return [sys.executable, "-m", "yt_dlp"]
        found = shutil.which("yt-dlp")
        return [found] if found else None

    def _common_args(self, workdir: Path) -> list[str]:
        args = [
            "--ignore-config",
            "--no-config",
            "--no-cache-dir",
            "--no-color",
            "--no-warnings",
            "--newline",
            "--socket-timeout",
            str(self._socket_timeout_seconds),
            "--retries",
            str(self._retries),
            "--paths",
            f"home:{workdir}",
            "--paths",
            f"temp:{workdir}",
        ]
        if self._ffmpeg_location:
            args += ["--ffmpeg-location", self._ffmpeg_location]
        return args

    @staticmethod
    def _environment(workdir: Path) -> dict[str, str]:
        """A minimal environment: no proxies, tokens or user config leak in."""
        return {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(workdir),
            "TMPDIR": str(workdir),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONUNBUFFERED": "1",
            "NO_COLOR": "1",
        }

    async def fetch_metadata(self, url: str, workdir: Path) -> dict[str, Any]:
        command = self._base_command()
        if command is None:
            raise YtDlpUnavailable("yt-dlp is not installed in this runtime")
        args = [
            *command,
            *self._common_args(workdir),
            "--dump-single-json",
            "--skip-download",
            "--no-playlist",
            url,
        ]
        stdout, stderr, code = await self._run(
            args, workdir, timeout_seconds=self._metadata_timeout_seconds
        )
        if code != 0:
            raise YtDlpCommandError(
                summarize_error(stderr, "yt-dlp could not read this URL"),
                retryable=classify_error(stderr),
            )
        payload = self._parse_json(stdout)
        if payload is None:
            raise YtDlpCommandError("yt-dlp returned no readable metadata", retryable=False)
        return payload

    @staticmethod
    def _parse_json(stdout: str) -> dict[str, Any] | None:
        start = stdout.find("{")
        if start < 0:
            return None
        try:
            payload = json.loads(stdout[start:])
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    async def download(
        self,
        url: str,
        *,
        format_selector: str,
        workdir: Path,
        output_template: str,
        progress: Callable[[ProgressUpdate], Awaitable[None]],
        cancellation: Callable[[], Awaitable[bool]],
    ) -> Path:
        command = self._base_command()
        if command is None:
            raise YtDlpUnavailable("yt-dlp is not installed in this runtime")
        args = [
            *command,
            *self._common_args(workdir),
            "--no-playlist",
            "--continue",
            "--format",
            format_selector,
            "--merge-output-format",
            "mp4",
            "--output",
            output_template,
            "--max-filesize",
            f"{self._max_filesize_mb}M",
            "--progress-template",
            "download:"
            + PROGRESS_PREFIX
            + " %(progress.downloaded_bytes)s %(progress.total_bytes)s"
            " %(progress.total_bytes_estimate)s %(progress.speed)s %(progress.eta)s",
            "--print",
            f"after_move:{PATH_PREFIX} %(filepath)s",
            # --print implies --quiet, which would hide every progress line.
            "--no-quiet",
            "--progress",
            url,
        ]
        stdout, stderr, code = await self._run(
            args,
            workdir,
            progress=progress,
            cancellation=cancellation,
            timeout_seconds=self._timeout_seconds,
        )
        if code != 0:
            raise YtDlpCommandError(
                summarize_error(stderr, "yt-dlp could not download this URL"),
                retryable=classify_error(stderr),
            )
        for line in stdout.splitlines():
            candidate = parse_path_line(line)
            if candidate:
                path = Path(candidate)
                if not path.is_absolute():
                    path = workdir / path
                if path.is_file():
                    return path
        produced = sorted(
            (item for item in workdir.rglob("*") if item.is_file() and not item.name.endswith(".part")),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        if not produced:
            raise YtDlpCommandError("yt-dlp reported success but wrote no file", retryable=False)
        return produced[0]

    async def _run(
        self,
        args: list[str],
        workdir: Path,
        *,
        progress: Callable[[ProgressUpdate], Awaitable[None]] | None = None,
        cancellation: Callable[[], Awaitable[bool]] | None = None,
        timeout_seconds: int | None = None,
    ) -> tuple[str, str, int]:
        loop = asyncio.get_running_loop()
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=str(workdir),
            env=self._environment(workdir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        stdout_lines: list[str] = []
        stderr_chunks: list[str] = []

        async def read_stdout() -> None:
            assert process.stdout is not None
            async for raw in process.stdout:
                line = raw.decode("utf-8", "replace").rstrip()
                update = parse_progress_line(line)
                if update is not None:
                    if progress is not None:
                        await progress(update)
                    continue
                stdout_lines.append(line)

        async def read_stderr() -> None:
            assert process.stderr is not None
            async for raw in process.stderr:
                stderr_chunks.append(raw.decode("utf-8", "replace"))

        readers = [asyncio.create_task(read_stdout()), asyncio.create_task(read_stderr())]
        waiter = asyncio.create_task(process.wait())
        deadline = loop.time() + (timeout_seconds or self._timeout_seconds)
        try:
            while not waiter.done():
                done, _ = await asyncio.wait({waiter}, timeout=POLL_INTERVAL_SECONDS)
                if done:
                    break
                if loop.time() > deadline:
                    await self._terminate(process)
                    raise YtDlpCommandError(
                        "yt-dlp exceeded its time limit", retryable=True
                    )
                if cancellation is not None and await cancellation():
                    await self._terminate(process)
                    raise DownloadCancelled("The download was cancelled by the user")
        finally:
            if not waiter.done():
                await self._terminate(process)
            await waiter
            for reader in readers:
                if not reader.done():
                    reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
        return (
            "\n".join(stdout_lines),
            "".join(stderr_chunks),
            process.returncode if process.returncode is not None else -1,
        )

    @staticmethod
    async def _terminate(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except asyncio.TimeoutError:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            await process.wait()
