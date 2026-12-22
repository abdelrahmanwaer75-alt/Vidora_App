from app.extractors.ytdlp.adapter import YtDlpExtractor
from app.schemas.analyzer import Platform


class DailymotionExtractor(YtDlpExtractor):
    """Dailymotion support through the shared yt-dlp adapter."""

    platform = Platform.DAILYMOTION
    allowed_hosts = ("dailymotion.com", "dai.ly")
