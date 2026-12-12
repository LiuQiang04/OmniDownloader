"""Exercise generic page analysis and browser-assisted downloads with real media."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import threading

from fastapi.testclient import TestClient
import pytest

from core.config import config
from core.models import BrowserMediaSource, DownloadTask, DownloadType
from engine.ffmpeg_helper import get_ffmpeg_path
from engine.media_verifier import probe
from engine.ytdlp_engine import YtDlpEngine
from omni_server import app


@pytest.fixture
def web_video(tmp_path, monkeypatch):
    video = tmp_path / 'fixture.mp4'
    manifest_path = tmp_path / 'stream.m3u8'
    ffmpeg = get_ffmpeg_path()
    subprocess.run([ffmpeg, '-y', '-f', 'lavfi', '-i', 'color=blue:s=320x180:r=25',
                    '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '1',
                    '-c:v', 'libx264', '-c:a', 'aac', str(video)], check=True, capture_output=True)
    subprocess.run([ffmpeg, '-y', '-i', str(video), '-c', 'copy', '-f', 'hls',
                    str(manifest_path)], check=True, capture_output=True)
    manifest = manifest_path.read_bytes()
    requested = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requested.append(self.path)
            if self.path.startswith('/watch'):
                self.send_body('text/html', b'<title>Lazy video fixture</title><base href="/assets/">'
                               b'<video data-video-src="play?sig=a%2fb&amp;id=1&amp;sig=b%20c" type="video/mp4"></video>')
            elif self.path.startswith('/several'):
                self.send_body('text/html', b'<title>Two clips</title><video data-src="/first.mp4"></video>'
                               b'<video data-src="/second.mp4"></video>')
            elif self.path == '/configured':
                revision = requested.count('/configured')
                html = '<title>Two players</title><div data-config="broken"></div>'
                for clip in ('a', 'b') if revision <= 2 else ('b', 'a'):
                    config = json.dumps({
                        'video': {'url': f'/playlist/{clip}?sig={revision}&x=a%2fb', 'type': 'hls'},
                        'video_h265': {'url': '/backup.mp4'},
                        'video_player_ads': [{'src': '/ad.mp4'}],
                    }).replace('/', r'\/').replace('&', '&amp;')
                    html += (f'<div class="dplayer" data-video_id="{clip}" data-video_title="Clip {clip}" '
                             f"data-config='{config}'></div>")
                self.send_body('text/html', html.encode())
            elif self.path.startswith('/playlist/'):
                if self.headers.get('Referer') != f'http://{self.headers["Host"]}/configured':
                    self.send_error(403)
                else:
                    self.send_body('application/vnd.apple.mpegurl', manifest.replace(b'stream0.ts', b'/stream0.ts'))
            elif self.path == '/stream0.ts' and self.headers.get('Referer', '').endswith('/configured'):
                self.send_body('video/mp2t', (tmp_path / 'stream0.ts').read_bytes())
            elif self.path == '/alternate':
                self.send_body('text/html', b"""<div data-config='{"video":{"url":"/missing.mp4"},
                               "video_h265":{"url":"/second.mp4"}}'></div>""")
            elif self.path == '/assets/play?sig=a%2fb&id=1&sig=b%20c':
                if 'watch' not in self.headers.get('Referer', ''):
                    self.send_error(403)
                else:
                    self.send_body('video/mp4', video.read_bytes())
            elif self.path in ('/first.mp4', '/second.mp4'):
                self.send_body('video/mp4', video.read_bytes())
            elif self.path in ('/manifest', '/stream0.ts'):
                if not self.headers.get('Referer', '').endswith('/runtime'):
                    self.send_error(403)
                elif self.path == '/manifest':
                    self.send_body('application/vnd.apple.mpegurl', manifest)
                else:
                    self.send_body('video/mp2t', (tmp_path / 'stream0.ts').read_bytes())
            elif self.path in ('/runtime', '/empty'):
                self.send_body('text/html', b'<title>Player shell</title><div id="player"></div>')
            else:
                self.send_error(404)

        def send_body(self, mime, body):
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except ConnectionError:
                pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    monkeypatch.setattr(config, 'download_dir', str(tmp_path / 'exports'))
    monkeypatch.setattr(config, 'proxy_url', '')
    monkeypatch.setattr(YtDlpEngine, '_cache', {})
    yield f'http://127.0.0.1:{server.server_port}', requested
    server.shutdown()
    server.server_close()
    worker.join(timeout=3)


def download(url, **fields):
    task = DownloadTask(id='web-video-test', url=url, title='fixture', downloadType=DownloadType.VIDEO_WITH_AUDIO, **fields)
    output = Path(asyncio.run(YtDlpEngine.download(task, lambda *args: None, asyncio.Event())))
    result = probe(output)
    assert output.suffix == '.mp4'
    assert result['width'] == 320 and result['height'] == 180 and result['audio']


def test_lazy_webpage_preserves_signed_url_and_downloads_from_home(web_video):
    base, requested = web_video
    url = base + '/watch?sig=a%2fb&id=1&sig=b%20c'
    with TestClient(app) as client:
        response = client.post('/api/media/analyze', json={'url': url})
    assert response.status_code == 200, response.text
    result = response.json()['data']
    assert result['title'] == 'Lazy video fixture' and result['url'] == url
    download(url, mediaId=result['mediaId'], selectedVideoFormatId=result['availableVideoFormats'][0]['formatId'])
    assert '/watch?sig=a%2fb&id=1&sig=b%20c' in requested
    assert '/assets/play?sig=a%2fb&id=1&sig=b%20c' in requested


def test_multiple_page_videos_are_independently_downloadable_after_cache_reset(web_video):
    base, requested = web_video
    url = base + '/several?key=a%20b&key=c%2fd'
    metadata = asyncio.run(YtDlpEngine.extract(url, '网络视频'))
    items = metadata.multi_media_list
    assert len(items) == 2 and items[0].media_id != items[1].media_id
    assert items[1].url.startswith(url + '&omni_media=')
    YtDlpEngine._cache.clear()
    download(items[1].url, mediaId=items[1].media_id, selectedVideoFormatId=items[1].available_video_formats[0].format_id)
    assert requested[-1] == '/second.mp4'


def test_extensionless_browser_hls_uses_referer_for_manifest_and_segments(web_video):
    base, _ = web_video
    media = BrowserMediaSource(contentType='application/vnd.apple.mpegurl', referer=base + '/runtime')
    download(base + '/manifest', browserMedia=media)


def test_configured_players_before_playback_keep_selection_after_signature_rotation(web_video):
    base, requested = web_video
    with TestClient(app) as client:
        response = client.post('/api/media/analyze', json={'url': base + '/configured'})
    assert response.status_code == 200, response.text
    items = response.json()['data']['multiMediaList']
    assert [item['title'] for item in items] == ['Clip a', 'Clip b']
    assert all(len(item['availableVideoFormats']) == 1 for item in items)
    assert '/stream0.ts' not in requested
    item = items[1]
    YtDlpEngine._cache.clear()
    download(item['url'], mediaId=item['mediaId'], selectedVideoFormatId=item['availableVideoFormats'][0]['formatId'])
    assert requested[-1] == '/stream0.ts'
    assert len(set(path for path in requested if path.startswith('/playlist/b?') and path.endswith('&x=a%2fb'))) == 2
    assert not {'/backup.mp4', '/ad.mp4'}.intersection(requested)


def test_configured_player_uses_alternate_if_primary_fails(web_video):
    base, requested = web_video
    download(base + '/alternate')
    assert '/missing.mp4' in requested and requested[-1] == '/second.mp4'


def test_empty_page_returns_browser_assist_action(web_video):
    base, _ = web_video
    with TestClient(app) as client:
        response = client.post('/api/media/analyze', json={'url': base + '/empty'})
        assert response.status_code == 400 and response.json()['errorCode'] == 'BROWSER_ASSIST_REQUIRED'
        opened = client.post('/api/browser-assist/open', json={'url': '分享文本 ' + base + '/runtime', 'native': True})
        assert opened.json() == {'nativeUrl': base + '/runtime'}


def test_browser_download_rejects_non_media_and_cross_site_calls():
    with TestClient(app) as client:
        request = {'url': 'https://example.test/not-a-video', 'title': 'fixture', 'contentType': 'text/html'}
        assert client.post('/api/browser-assist/download', json=request).status_code == 400
        assert client.post('/api/browser-assist/download', json=request, headers={'Origin': 'https://example.test'}).status_code == 403
