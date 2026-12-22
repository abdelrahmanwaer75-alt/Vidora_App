from app.extractors.ytdlp.adapter import YtDlpExtractor
from app.schemas.analyzer import Platform


class TwitchExtractor(YtDlpExtractor):
    """Twitch support through the shared yt-dlp adapter."""

    platform = Platform.TWITCH
    allowed_hosts = ("twitch.tv",)
