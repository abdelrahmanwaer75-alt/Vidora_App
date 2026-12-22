import asyncio
from typing import cast
from uuid import UUID

from app.core.typing import as_http_url
from app.extractors.base import DownloadCancelled, DownloadResult
from app.queue.stream import DownloadQueue
from app.repositories.downloads import DownloadRepository
from app.repositories.library import LibraryRepository
from app.schemas.downloads import DownloadStatus, DownloadTaskCreate
from worker import process_once


class FakeQueue:
    def __init__(self, task_id):
        self.task_id = task_id
        self.events: list[str] = []

    def dequeue(self, timeout=1):
        task_id, self.task_id = self.task_id, None
        return task_id

    def ack(self, message_id):
        return True

    def publish_event(self, task_id, event, **payload):
        self.events.append(event)
        return True


class Registry:
    def __init__(self, extractor):
        self.extractor = extractor

    def get(self, _platform):
        return self.extractor


class PausingExtractor:
    """Stands in for a running transfer that notices the user paused it."""

    available = True

    def __init__(self, repository):
        self.repository = repository

    async def download(self, task, progress, cancellation_requested):
        self.repository.update(task.id, status=DownloadStatus.PAUSED.value)
        assert await cancellation_requested() is True
        raise DownloadCancelled("paused by the user")


class CompletingExtractor:
    available = True

    async def download(self, task, progress, cancellation_requested):
        await progress(10, 10, 1.0, 0)
        return DownloadResult(
            output_path="downloads/clip.mp4",
            output_filename="clip.mp4",
            bytes_downloaded=10,
            total_bytes=10,
            extension="mp4",
            mime_type="video/mp4",
        )


def _queued_task(repository, owner: UUID):
    return repository.create(
        DownloadTaskCreate(
            source_url=as_http_url("https://vimeo.com/1"),
            platform="vimeo",
            format_id="best",
            authorized=True,
        ),
        owner,
    )


def test_a_paused_download_stays_paused_instead_of_failing() -> None:
    repository = DownloadRepository()
    owner = UUID("22222222-2222-2222-2222-222222222222")
    task = _queued_task(repository, owner)
    queue = FakeQueue(task.id)

    asyncio.run(
        process_once(
            cast(DownloadQueue, queue),
            repository,
            extractor_registry=Registry(PausingExtractor(repository)),
        )
    )

    current = repository.get_any(task.id)
    assert current is not None
    assert current.status == DownloadStatus.PAUSED
    assert "paused" in queue.events


def test_a_completed_download_is_stored_and_added_to_the_library() -> None:
    repository = DownloadRepository()
    library = LibraryRepository()
    owner = UUID("33333333-3333-3333-3333-333333333333")
    task = _queued_task(repository, owner)
    queue = FakeQueue(task.id)

    asyncio.run(
        process_once(
            cast(DownloadQueue, queue),
            repository,
            library_repository=library,
            extractor_registry=Registry(CompletingExtractor()),
        )
    )

    current = repository.get_any(task.id)
    assert current is not None
    assert current.status == DownloadStatus.COMPLETED
    assert current.output_path == "downloads/clip.mp4"
    assert current.progress_percent == 100
    items = library.list(owner)
    assert [item.filename for item in items] == ["clip.mp4"]
    assert "completed" in queue.events
