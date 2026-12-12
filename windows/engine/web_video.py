"""Additional media sources for ordinary webpages and the Windows assist browser."""
from dataclasses import dataclass, field
from hashlib import sha256
from html.parser import HTMLParser
import json
from urllib.parse import urljoin, urlsplit

from yt_dlp.networking import Request
from yt_dlp.utils import ExtractorError, mimetype2ext

from engine.service_features import has_video

HLS_TYPES = {'application/vnd.apple.mpegurl', 'application/x-mpegurl', 'audio/mpegurl', 'audio/x-mpegurl'}
VIDEO_EXTENSIONS = {'mp4', 'webm', 'mov', 'm4v', 'mkv', 'ogg', 'ogv', 'flv', 'avi'}
MANIFEST_EXTENSIONS = {'m3u8', 'mpd'}


def http_url(value, base=''):
    if not value or len(value) > 8192 or any(ord(char) <= 32 or ord(char) == 127 for char in value):
        return ''
    try:
        result = urljoin(base, value)
        parts = urlsplit(result)
        if parts.scheme in ('http', 'https') and parts.hostname and parts.username is None and parts.password is None:
            return parts._replace(fragment='').geturl()
    except ValueError:
        pass
    return ''


def source_kind(url, content_type=''):
    mime = content_type.partition(';')[0].strip().lower()
    path = urlsplit(url).path.lower()
    ext = path.rsplit('.', 1)[-1]
    if mime in HLS_TYPES or ext == 'm3u8':
        return 'm3u8'
    if mime == 'application/dash+xml' or ext == 'mpd':
        return 'mpd'
    if mime.startswith('video/'):
        return mimetype2ext(mime) if mimetype2ext(mime) in VIDEO_EXTENSIONS else ''
    return ext if ext in VIDEO_EXTENSIONS else ''


def read_source(ydl, url, content_type='', referer=''):
    """Use the pinned yt-dlp manifest parsers even for extensionless URLs."""
    url = http_url(url)
    if not url:
        return None
    kind = source_kind(url, content_type)
    if not kind:
        return None
    headers = {'Referer': referer} if referer.isascii() and http_url(referer) else {}
    identifier = sha256(url.encode()).hexdigest()[:16]
    if kind in MANIFEST_EXTENSIONS:
        extractor = ydl.get_info_extractor('Generic')
        if kind == 'm3u8':
            formats = extractor._extract_m3u8_formats(url, identifier, 'mp4', fatal=False, headers=headers)
        else:
            formats = extractor._extract_mpd_formats(url, identifier, fatal=False, headers=headers)
    else:
        # A browser response already verified the content type. For HTML declarations,
        # confirm the URL actually returns video before offering it in the format list.
        with ydl.urlopen(Request(url, headers={**headers, 'Range': 'bytes=0-63'})) as response:
            mime = (response.headers.get('Content-Type') or '').partition(';')[0].strip().lower()
            if not (mime.startswith('video/') or mime in ('application/octet-stream', 'binary/octet-stream')):
                return None
            length = response.headers.get('Content-Range', '').rpartition('/')[2]
            if response.status == 200:
                length = response.headers.get('Content-Length', '')
        formats = [dict(url=url, format_id='http', ext=kind, vcodec='unknown',
                        filesize=int(length) if length.isdigit() else None)]
    formats = [item for item in formats if not item.get('has_drm') and http_url(item.get('url') or '')]
    if not any(has_video(item) for item in formats):
        return None
    for index, item in enumerate(formats, 1):
        item['format_id'] = f'web-{identifier}-{index}'
        item['http_headers'] = {**(item.get('http_headers') or {}), **headers}
    return {'id': identifier, 'title': '网页视频', 'extractor': '网页视频', 'webpage_url': url, 'formats': formats}


@dataclass
class Player:
    sources: list[tuple[str, str]] = field(default_factory=list)
    title: str = ''
    player_id: str = ''
    first_valid_only: bool = False


def configured_player(attrs):
    """Read declared player sources only. Other config fields may contain ads."""
    raw = attrs['data-config']
    if len(raw) > 128 * 1024:
        return None
    try:
        config = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(config, dict) or config.get('drm'):
        return None
    player = Player(title=attrs.get('data-video_title', '').strip()[:240],
                    player_id=attrs.get('data-video_id', '').strip()[:240])
    for key in ('video', 'video_h265'):
        video = config.get(key)
        if not isinstance(video, dict) or video.get('drm'):
            continue
        url = video.get('url')
        if not isinstance(url, str) or not url.strip():
            continue
        kind = str(video.get('type', '')).lower()
        mime = {'hls': 'application/vnd.apple.mpegurl', 'dash': 'application/dash+xml'}.get(kind, '')
        player.sources.append((url.strip(), mime))
    # Alternate encodings represent the same clip. Prefer the standard stream.
    player.first_valid_only = True
    return player if player.sources else None


class WebVideoPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.base = ''
        self.title = ''
        self.thumbnail = ''
        self.title_open = False
        self.players = []
        self.current_player = None
        self.og = []
        self.og_type = ''

    def handle_starttag(self, tag, attrs):
        attrs = {key: value or '' for key, value in attrs}
        if tag == 'title':
            self.title_open = True
        elif tag == 'base' and not self.base:
            self.base = attrs.get('href', '')
        elif tag == 'video':
            self.current_player = Player()
            self.players.append(self.current_player)
            self.add_source(attrs)
        elif tag == 'source' and self.current_player:
            self.add_source(attrs)
        elif tag == 'meta':
            name = (attrs.get('property') or attrs.get('name') or '').lower()
            content = attrs.get('content', '').strip()
            if name in ('og:video', 'og:video:url', 'og:video:secure_url') and content:
                if len(self.og) < 8:
                    self.og.append(content)
            elif name == 'og:video:type':
                self.og_type = content
            elif name == 'og:image':
                self.thumbnail = content
        if attrs.get('data-config'):
            player = configured_player(attrs)
            if player:
                self.players.append(player)

    def add_source(self, attrs):
        source = attrs.get('src') or attrs.get('data-src') or attrs.get('data-video-src')
        if source and len(self.current_player.sources) < 8:
            self.current_player.sources.append((source.strip(), attrs.get('type', '')))

    def handle_endtag(self, tag):
        if tag == 'video':
            self.current_player = None
        elif tag == 'title':
            self.title_open = False

    def handle_data(self, data):
        if self.title_open and len(self.title) < 240:
            self.title += data[:240 - len(self.title)]


def extract_page(ydl, url):
    from yt_dlp.networking.exceptions import RequestError

    with ydl.urlopen(Request(url)) as response:
        mime = response.headers.get('Content-Type', '').partition(';')[0].lower()
        if mime not in ('text/html', 'application/xhtml+xml', ''):
            return None
        data = response.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            return None
        page_url = http_url(response.url)
        encoding = response.headers.get('Content-Type', '').partition('charset=')[2].strip(' \"\'') or 'utf-8'
    page = WebVideoPage()
    try:
        page.feed(data.decode(encoding, 'replace'))
    except LookupError:
        page.feed(data.decode('utf-8', 'replace'))
    base = http_url(page.base, page_url) or page_url
    entries, seen = [], set()
    candidate_groups = [player for player in page.players if player.sources][:8]
    if page.og:
        candidate_groups.append(Player([(source, page.og_type) for source in page.og]))
    attempts = 0
    for player in candidate_groups:
        formats = []
        for source, mime in player.sources:
            address = http_url(source, base)
            if player.first_valid_only and address in seen:
                break
            if not address or address in seen or not source_kind(address, mime):
                continue
            if attempts >= 8:
                break
            attempts += 1
            seen.add(address)
            # Use the page origin as fallback for cross-origin CDN requests.
            page_parts, media_parts = urlsplit(page_url), urlsplit(address)
            referer = page_url if page_parts.netloc == media_parts.netloc and page_parts.scheme == media_parts.scheme else (
                f'{page_parts.scheme}://{page_parts.netloc}/' if page_parts.scheme != 'https' or media_parts.scheme == 'https' else '')
            try:
                item = read_source(ydl, address, mime, referer)
            except (RequestError, ExtractorError):
                continue
            if item:
                formats.extend(item['formats'])
                if player.first_valid_only:
                    break
        if formats:
            title = player.title or page.title.strip() or '网页视频'
            identifier = formats[0]['format_id'].rsplit('-', 1)[0]
            # Signed CDN queries rotate on reload. Bind the selection to the
            # page's own unique clip ID, never to its position in the page.
            if player.player_id and sum(p.player_id == player.player_id for p in candidate_groups) == 1:
                identity = f'{page_url}#{player.player_id}'
                identifier = 'web-' + sha256(identity.encode()).hexdigest()[:16]
                for index, fmt in enumerate(formats, 1):
                    fmt['format_id'] = f'{identifier}-{index}'
            entries.append(dict(id=identifier, title=title, extractor='网页视频', webpage_url=page_url,
                                thumbnail=http_url(page.thumbnail, base), formats=formats))
    if len(entries) > 1:
        return {'_type': 'playlist', 'entries': entries}
    return entries[0] if entries else None
