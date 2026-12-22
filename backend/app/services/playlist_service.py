from __future__ import annotations

from typing import List
from uuid import UUID

from fastapi import HTTPException

from app.repositories.downloads import DownloadRepository
from app.repositories.library import LibraryRepository
from app.repositories.playlists import PlaylistRepository
from app.schemas.downloads import DownloadTaskCreate
from app.schemas.playlists import Playlist, PlaylistCreate, PlaylistItemCreate, PlaylistUpdate
from app.services.analyzer import detect_platform
from app.services.downloads import DownloadService
from app.storage.media_storage import StorageService


class PlaylistService:
    def __init__(
        self,
        repository: PlaylistRepository,
        *,
        library: LibraryRepository | None = None,
        downloads: DownloadService | None = None,
        storage: StorageService | None = None,
    ) -> None:
        self.repository = repository
        self.library = library or LibraryRepository()
        self.downloads = downloads or DownloadService(DownloadRepository())
        self.storage = storage or StorageService()

    def list(self, user_id: UUID) -> list[Playlist]:
        return self.repository.list(user_id)

    def get(self, user_id: UUID, playlist_id: UUID) -> Playlist | None:
        return self.repository.get(user_id, playlist_id)

    def create(self, user_id: UUID, payload: PlaylistCreate) -> Playlist:
        return self.repository.create(user_id, payload)

    def update(self, user_id: UUID, playlist_id: UUID, payload: PlaylistUpdate) -> Playlist | None:
        return self.repository.update(user_id, playlist_id, payload)

    def delete(self, user_id: UUID, playlist_id: UUID) -> Playlist | None:
        return self.repository.delete(user_id, playlist_id)

    def add_item(self, user_id: UUID, playlist_id: UUID, payload: PlaylistItemCreate) -> Playlist | None:
        return self.repository.add_item(user_id, playlist_id, payload)

    def remove_item(self, user_id: UUID, playlist_id: UUID, item_id: UUID) -> Playlist | None:
        return self.repository.remove_item(user_id, playlist_id, item_id)

    def reorder(self, user_id: UUID, playlist_id: UUID, item_ids: List[UUID]) -> Playlist | None:
        return self.repository.reorder(user_id, playlist_id, item_ids)

    def queue_downloads(self, user_id: UUID, playlist_id: UUID) -> tuple[Playlist, int, int] | None:
        """Queue a download for every playlist item whose file is missing.

        Items whose media file is already on disk are skipped, so pressing
        download twice does not fetch the same video twice.
        """
        playlist = self.repository.get(user_id, playlist_id)
        if playlist is None:
            return None
        queued = 0
        skipped = 0
        for item in playlist.items:
            if self._has_local_file(item.media_path):
                skipped += 1
                continue
            library_item = self.library.get(user_id, item.library_item_id)
            if library_item is None:
                skipped += 1
                continue
            platform = detect_platform(str(library_item.source_url))
            try:
                self.downloads.create(
                    DownloadTaskCreate(
                        source_url=library_item.source_url,
                        platform=platform.value,
                        title=library_item.title,
                        format_id="best",
                        authorized=True,
                    ),
                    user_id,
                )
            except HTTPException:
                skipped += 1
                continue
            queued += 1
        return playlist, queued, skipped

    def _has_local_file(self, media_path: str | None) -> bool:
        if not media_path:
            return False
        try:
            return self.storage.exists(media_path)
        except (ValueError, OSError):
            return False
