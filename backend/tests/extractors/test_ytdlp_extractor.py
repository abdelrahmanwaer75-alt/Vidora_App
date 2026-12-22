import asyncio
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from app.core.typing import as_http_url
from app.extractors.base import (
    DownloadNotAvailable,
    ExtractorFailure,
    TransientDownloadError,
)
from app.extractors.ytdlp.adapter import YtDlpExtractor
from app.extractors.ytdlp.runner import (
    ProgressUpdate,
    YtDlpCommandError,
    parse_path_line,
    parse_progress_line,
    classify_error,
)
from app.schemas.analyzer import MediaKind, Platform
from app.schemas.downloads import DownloadStatus, DownloadTask
from app.storage.media_storage import StorageService


class VimeoExtractor(YtDlpExtractor):
    platform = Platform.VIMEO
    allowed_hosts = ("vimeo.com",)


PAYLOAD = {
    "title": "A clip",
    "description": "d" * 3000,
    "duration": 12.7,
    "uploader": "Someone",
    "thumbnail": "https://i.vimeocdn.com/video.jpg",
    "availability": "public",
    "formats": [
        {
            "format_id": "hls-720",
            "ext": "mp4",
            "vcodec": "avc1",
            "acodec": "mp4a",
            "height": 720,
            "width": 1280,
            "tbr": 1500.4,
            "filesize": 1024,
            "fps": 30,
        },
        {"format_id": "audio-m4a", "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "tbr": 128},
        {"format_id": "storyboard", "ext": "mhtml", "vcodec": "none", "acodec": "none", "protocol": "mhtml"},
        {"format_id": "manifest", "ext": "json", "vcodec": "none", "acodec": "none"},
    ],
}


class FakeRunner:
    def __init__(self, *, payload=None, available=True, error=None, download_error=None):
        self.payload = payload if payload is not None else PAYLOAD
        self._available = available
        self.error = error
        self.download_error = download_error
        self.download_call: dict[str, object] = {}

    @property
    def available(self) -> bool:
        return self._available

    async def fetch_metadata(self, url: str, workdir: Path) -> dict:
        assert workdir.is_dir()
        if self.error is not None:
            raise self.error
        return self.payload

    async def download(self, url, *, format_selector, workdir, output_template, progress, cancellation):
        if self.download_error is not None:
            raise self.download_error
        self.download_call = {
            "url": url,
            "format_selector": format_selector,
            "output_template": output_template,
        }
        await progress(ProgressUpdate(512, 1024, 2048.0, 3))
        target = workdir / "A clip [abc].mp4"
        target.write_bytes(b"x" * 512)
        return target


def build_extractor(tmp_path: Path, runner: FakeRunner, *, platforms: str = "vimeo") -> VimeoExtractor:
    return VimeoExtractor(
        runner=runner,  # type: ignore[arg-type]
        storage=StorageService(root=str(tmp_path / "media")),
        enabled_platforms=platforms,
    )


def build_task(**overrides: object) -> DownloadTask:
    now = datetime.now(timezone.utc)
    task = DownloadTask(
        id=uuid4(),
        owner_id=uuid4(),
        source_url=as_http_url("https://vimeo.com/123456"),
        platform="vimeo",
        title="A clip",
        format_id="hls-720",
        format_type="video",
        extension="mp4",
        mime_type="video/mp4",
        quality="720p",
        status=DownloadStatus.QUEUED,
        created_at=now,
        updated_at=now,
    )
    return task.model_copy(update=overrides) if overrides else task


def test_analyze_returns_real_metadata_and_formats(tmp_path: Path) -> None:
    extractor = build_extractor(tmp_path, FakeRunner())
    result = asyncio.run(extractor.analyze("https://vimeo.com/123456", authorized=True))

    assert result.supported is True
    assert result.title == "A clip"
    assert result.duration == 12
    assert result.uploader == "Someone"
    assert len(result.description or "") == 2000
    assert [item.format_id for item in result.video_formats] == ["hls-720"]
    assert [item.format_id for item in result.audio_formats] == ["audio-m4a"]
    assert result.video_formats[0].resolution == "1280x720"
    assert result.video_formats[0].estimated_size_bytes == 1024
    assert result.video_formats[0].fps == 30
    assert result.content_kind is MediaKind.VIDEO
    # Storyboards and manifests are not downloadable media and must not appear.
    assert all(item.extension not in {"mhtml", "json"} for item in result.formats)


def test_analyze_requires_explicit_authorization(tmp_path: Path) -> None:
    extractor = build_extractor(tmp_path, FakeRunner())
    with pytest.raises(PermissionError):
        asyncio.run(extractor.analyze("https://vimeo.com/123456"))


def test_analyze_rejects_urls_from_other_hosts(tmp_path: Path) -> None:
    extractor = build_extractor(tmp_path, FakeRunner())
    with pytest.raises(ValueError):
        asyncio.run(extractor.analyze("https://vimeo.com.evil.test/123456", authorized=True))


def test_platform_disabled_by_configuration_is_truthful(tmp_path: Path) -> None:
    extractor = build_extractor(tmp_path, FakeRunner(), platforms="")
    assert extractor.available is False
    result = asyncio.run(extractor.analyze("https://vimeo.com/123456", authorized=True))
    assert result.supported is False
    assert result.formats == []
    assert "FEATURE_NOT_AVAILABLE" in result.message


def test_missing_ytdlp_reports_unavailable(tmp_path: Path) -> None:
    extractor = build_extractor(tmp_path, FakeRunner(available=False))
    assert extractor.available is False
    with pytest.raises(DownloadNotAvailable):
        asyncio.run(extractor.download(build_task(), _noop_progress, _never_cancelled))


def test_runner_failure_becomes_extractor_failure(tmp_path: Path) -> None:
    extractor = build_extractor(
        tmp_path, FakeRunner(error=YtDlpCommandError("Video unavailable", retryable=False))
    )
    with pytest.raises(ExtractorFailure):
        asyncio.run(extractor.analyze("https://vimeo.com/123456", authorized=True))


def test_download_reports_progress_and_stores_inside_the_media_root(tmp_path: Path) -> None:
    runner = FakeRunner()
    extractor = build_extractor(tmp_path, runner)
    seen: list[tuple[int, int | None, float | None, int | None]] = []

    async def progress(bytes_downloaded, total_bytes, speed, eta):
        seen.append((bytes_downloaded, total_bytes, speed, eta))

    result = asyncio.run(extractor.download(build_task(), progress, _never_cancelled))

    assert seen == [(512, 1024, 2048.0, 3)]
    assert runner.download_call["format_selector"] == "hls-720+bestaudio/hls-720/best"
    assert result.output_path.startswith("downloads/")
    assert result.output_filename == "A clip [abc].mp4"
    assert result.bytes_downloaded == 512
    assert result.mime_type == "video/mp4"
    assert (tmp_path / "media" / result.output_path).is_file()


def test_retryable_runner_failure_is_transient(tmp_path: Path) -> None:
    extractor = build_extractor(
        tmp_path,
        FakeRunner(download_error=YtDlpCommandError("HTTP Error 503", retryable=True)),
    )
    with pytest.raises(TransientDownloadError):
        asyncio.run(extractor.download(build_task(), _noop_progress, _never_cancelled))


def test_permanent_runner_failure_is_not_retried(tmp_path: Path) -> None:
    extractor = build_extractor(
        tmp_path,
        FakeRunner(download_error=YtDlpCommandError("Video unavailable", retryable=False)),
    )
    with pytest.raises(YtDlpCommandError):
        asyncio.run(extractor.download(build_task(), _noop_progress, _never_cancelled))


def test_format_selector_prefers_best_audio_and_falls_back() -> None:
    assert VimeoExtractor.format_selector("best") == "bestvideo*+bestaudio/best"
    assert VimeoExtractor.format_selector("137") == "137+bestaudio/137/best"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("VIDORA_PROGRESS 1024 2048 NA 512.5 3", ProgressUpdate(1024, 2048, 512.5, 3)),
        ("VIDORA_PROGRESS 512 NA 4096 NA NA", ProgressUpdate(512, 4096, None, None)),
        ("VIDORA_PROGRESS 100 0 NA 10 1", ProgressUpdate(100, None, 10.0, 1)),
        ("VIDORA_PROGRESS NA 100 NA NA NA", None),
        ("VIDORA_PROGRESS 100", None),
        ("[download]  10% of 1.00MiB", None),
    ],
)
def test_parse_progress_line(line: str, expected: ProgressUpdate | None) -> None:
    assert parse_progress_line(line) == expected


def test_parse_path_line() -> None:
    assert parse_path_line("VIDORA_PATH /media/Clip.mp4") == "/media/Clip.mp4"
    assert parse_path_line("VIDORA_PATH   ") is None
    assert parse_path_line("[download] done") is None


def test_error_classification() -> None:
    assert classify_error("ERROR: unable to download webpage: HTTP Error 503") is True
    assert classify_error("ERROR: Video unavailable") is False


async def _noop_progress(*_: object) -> None:
    return None


async def _never_cancelled() -> bool:
    return False
