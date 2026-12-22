from app.extractors.ytdlp.adapter import YtDlpExtractor
from app.schemas.analyzer import Platform


class VimeoExtractor(YtDlpExtractor):
    """Vimeo support through the shared yt-dlp adapter."""

    platform = Platform.VIMEO
    allowed_hosts = ("vimeo.com",)
