from app.extractors.ytdlp.adapter import YtDlpExtractor
from app.schemas.analyzer import Platform


class SoundCloudExtractor(YtDlpExtractor):
    """Soundcloud support through the shared yt-dlp adapter."""

    platform = Platform.SOUNDCLOUD
    allowed_hosts = ("soundcloud.com", "snd.sc")
