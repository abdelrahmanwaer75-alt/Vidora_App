"""Platform adapter that implements analysis and download with yt-dlp.

Each allowlisted platform keeps its own extractor class so platform policy
(allowed hosts, playlist support) stays explicit, but the transport is shared.
"""

from __future__ import annotations

import shutil
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.core.config import get_settings
from app.extractors.base import (
    DownloadNotAvailable,
    DownloadResult,
    ExtractorFailure,
    ExtractorMetadata,
    PlatformExtractor,
    TransientDownloadError,
)
from app.extractors.ytdlp.runner import (
    ProgressUpdate,
    YtDlpCommandError,
    YtDlpRunner,
    YtDlpUnavailable,
)
from app.schemas.analyzer import AnalyzerResult, MediaFormat, MediaKind, Platform
from app.schemas.downloads import DownloadTask
from app.storage.media_storage import StorageService

OUTPUT_TEMPLATE = "%(title).150B [%(id)s].%(ext)s"
DESCRIPTION_LIMIT = 2000
MIME_TYPES = {
    "mp4": "video/mp4",
    "mkv": "video/x-matroska",
    "webm": "video/webm",
    "mov": "video/quicktime",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "opus": "audio/opus",
    "ogg": "audio/ogg",
    "flac": "audio/flac",
    "wav": "audio/wav",
}


class YtDlpExtractor(PlatformExtractor):
    """Analyze and download one allowlisted platform through yt-dlp."""

    platform: Platform
    allowed_hosts: tuple[str, ...] = ()
    supports_playlists: bool = False

    def __init__(
        self,
        *,
        runner: YtDlpRunner | None = None,
        storage: StorageService | None = None,
        enabled_platforms: str | None = None,
    ) -> None:
        settings = get_settings()
        self._settings = settings
        self._runner = runner or YtDlpRunner(
            executable=settings.ytdlp_binary,
            timeout_seconds=settings.ytdlp_timeout_seconds,
            metadata_timeout_seconds=settings.ytdlp_metadata_timeout_seconds,
            max_filesize_mb=settings.ytdlp_max_filesize_mb,
            socket_timeout_seconds=settings.ytdlp_socket_timeout_seconds,
        )
        self._storage = storage or StorageService()
        configured = (
            enabled_platforms
            if enabled_platforms is not None
            else settings.extractor_platforms
        )
        self._enabled = {
            item.strip().lower() for item in configured.split(",") if item.strip()
        }

    @property
    def available(self) -> bool:
        return self.platform.value in self._enabled and self._runner.available

    def validate(self, url: str, *, authorized: bool) -> None:
        super().validate(url, authorized=authorized)
        hostname = (urlparse(url).hostname or "").lower().rstrip(".")
        if not hostname:
            raise ValueError("The URL has no host")
        if self.allowed_hosts and not any(
            hostname == allowed or hostname.endswith(f".{allowed}")
            for allowed in self.allowed_hosts
        ):
            raise ValueError(
                f"{hostname} is not a {self.platform.value} host"
            )

    async def analyze(self, url: str, authorized: bool = False) -> AnalyzerResult:
        if not self.available:
            return self.unavailable_result(url)
        self.validate(url, authorized=authorized)
        workdir = self._scratch_directory()
        try:
            payload = await self._runner.fetch_metadata(url, workdir)
        except YtDlpUnavailable as exc:
            return self.unavailable_result(url, reason=str(exc))
        except YtDlpCommandError as exc:
            raise ExtractorFailure(str(exc)) from exc
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        return self.build_result(url, self.metadata_from(payload), self.formats_from(payload))

    async def get_metadata(self, url: str) -> ExtractorMetadata:
        workdir = self._scratch_directory()
        try:
            payload = await self._runner.fetch_metadata(url, workdir)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        return self.metadata_from(payload)

    async def get_formats(self, url: str) -> list[MediaFormat]:
        workdir = self._scratch_directory()
        try:
            payload = await self._runner.fetch_metadata(url, workdir)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        return self.formats_from(payload)

    async def download(
        self,
        task: DownloadTask,
        progress_callback: Callable[[int, int | None, float | None, int | None], Awaitable[None]],
        cancellation_requested: Callable[[], Awaitable[bool]],
    ) -> DownloadResult:
        if not self.available:
            raise DownloadNotAvailable(
                f"{self.platform.value} downloads are disabled in this deployment"
            )
        url = str(task.source_url)
        self.validate(url, authorized=True)
        workdir = self._task_directory(task)

        async def report(update: ProgressUpdate) -> None:
            await progress_callback(
                update.bytes_downloaded, update.total_bytes, update.speed, update.eta
            )

        try:
            final_path = await self._runner.download(
                url,
                format_selector=self.format_selector(task.format_id),
                workdir=workdir,
                output_template=OUTPUT_TEMPLATE,
                progress=report,
                cancellation=cancellation_requested,
            )
        except YtDlpUnavailable as exc:
            raise DownloadNotAvailable(str(exc)) from exc
        except YtDlpCommandError as exc:
            if exc.retryable:
                raise TransientDownloadError(str(exc)) from exc
            raise
        metadata = self._storage.metadata(final_path)
        return DownloadResult(
            output_path=self._storage.relative_path(final_path),
            output_filename=metadata.filename,
            bytes_downloaded=metadata.size,
            total_bytes=metadata.size,
            extension=metadata.extension or None,
            mime_type=metadata.mime_type or MIME_TYPES.get(metadata.extension),
        )

    @staticmethod
    def format_selector(format_id: str) -> str:
        """Prefer the requested format with the best audio, with fallbacks."""
        cleaned = (format_id or "").strip()
        if not cleaned or cleaned in {"best", "video", "audio"}:
            return "bestvideo*+bestaudio/best"
        return f"{cleaned}+bestaudio/{cleaned}/best"

    def metadata_from(self, payload: dict[str, Any]) -> ExtractorMetadata:
        limitations: list[str] = []
        availability = payload.get("availability")
        if availability not in {None, "public"}:
            limitations.append(f"availability_{availability}")
        if payload.get("is_live"):
            limitations.append("live_stream")
        description = payload.get("description")
        return ExtractorMetadata(
            title=payload.get("title"),
            description=description[:DESCRIPTION_LIMIT] if isinstance(description, str) else None,
            thumbnail=payload.get("thumbnail"),
            duration=_as_int(payload.get("duration")),
            uploader=payload.get("uploader") or payload.get("channel"),
            limitations=tuple(limitations),
        )

    def formats_from(self, payload: dict[str, Any]) -> list[MediaFormat]:
        formats: list[MediaFormat] = []
        for entry in payload.get("formats") or []:
            if not isinstance(entry, dict):
                continue
            format_id = entry.get("format_id")
            extension = entry.get("ext")
            if not format_id or not extension:
                continue
            if entry.get("vcodec") == "none" and entry.get("acodec") == "none":
                continue
            if str(entry.get("protocol") or "").startswith("mhtml"):
                continue
            kind = MediaKind.AUDIO if entry.get("vcodec") == "none" else MediaKind.VIDEO
            size = entry.get("filesize") or entry.get("filesize_approx")
            bitrate = entry.get("tbr")
            formats.append(
                MediaFormat(
                    format_id=str(format_id),
                    extension=str(extension),
                    kind=kind,
                    resolution=entry.get("resolution") or _resolution(entry),
                    quality=entry.get("format_note"),
                    mime_type=entry.get("mime_type") or MIME_TYPES.get(str(extension)),
                    estimated_size_bytes=int(size) if isinstance(size, (int, float)) and size >= 0 else None,
                    bitrate=int(bitrate) if isinstance(bitrate, (int, float)) and bitrate >= 0 else None,
                    fps=float(entry["fps"]) if isinstance(entry.get("fps"), (int, float)) and entry["fps"] >= 0 else None,
                )
            )
        return formats

    def _scratch_directory(self) -> Path:
        directory = self._storage.get_path(Path("tmp") / uuid.uuid4().hex)
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _task_directory(self, task: DownloadTask) -> Path:
        directory = self._storage.get_path(
            Path("downloads") / str(task.owner_id) / str(task.id)
        )
        directory.mkdir(parents=True, exist_ok=True)
        return directory


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value >= 0:
        return int(value)
    return None


def _resolution(entry: dict[str, Any]) -> str | None:
    height = entry.get("height")
    if isinstance(height, int) and height > 0:
        width = entry.get("width")
        return f"{width}x{height}" if isinstance(width, int) and width > 0 else f"{height}p"
    return None
