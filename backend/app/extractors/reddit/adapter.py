from app.extractors.ytdlp.adapter import YtDlpExtractor
from app.schemas.analyzer import Platform


class RedditExtractor(YtDlpExtractor):
    """Reddit support through the shared yt-dlp adapter."""

    platform = Platform.REDDIT
    allowed_hosts = ("reddit.com", "redd.it", "v.redd.it")
