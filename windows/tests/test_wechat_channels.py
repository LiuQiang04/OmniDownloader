"""Tencent API fixtures and a real, local MP4 download. No live account needed."""
import asyncio
from contextlib import contextmanager
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import shutil
import threading
from urllib.parse import parse_qs, quote, urlsplit

from fastapi.testclient import TestClient
import pytest
import requests

from core import browser_login, session_store
from core.browser_login import BrowserLogin, LOGIN_URLS, NormalEdge, cookie_text
from core.batch_manager import links
from core.config import config
from core.models import DownloadTask, TaskStatus
from core.task_manager import task_manager
from engine import wechat_channels as wx
from engine.ffmpeg_helper import get_ffmpeg_path
from engine.media_verifier import probe
from engine.platforms import normalize, platform
from engine.url_sniffer import UrlSniffer
from engine.ytdlp_engine import YtDlpEngine
from omni_server import app


SHARE = 'https://weixin.qq.com/sph/AbCd0123_X'
PREVIEW = wx.CHANNELS + '/finder-preview/pages/sph?id=AbCd0123_X&from=share'
CDN = 'https://finder.video.qq.com/stodownload?encfilekey=fake%2Fvalue'
PARSED = {'data': {'wx_export_id': 'wrong-id', 'playable_url':
          wx.CHANNELS + '/finder-preview/pages/feed?eid=target%2Bid&token=token%2B%2F%3D'}}
COVER = 'https://finder.video.qq.com/cover.jpg'


def feed(**fields):
    return {'data': {'feedInfo': {'description': 'Test Clip', 'coverUrl': COVER, **fields},
                     'authorInfo': {'nickname': 'Author'}}}


@pytest.fixture
def api(monkeypatch, tmp_path):
    """Use real request preparation so origin, JSON, cookies and redirect policy are tested."""
    calls = []
    replies = []

    def send(client, request, **options):
        assert request.method == 'POST' and not options['allow_redirects']
        calls.append(request)
        status, payload = replies.pop(0)
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(payload).encode() if not isinstance(payload, bytes) else payload
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests.Session, 'send', send)
    monkeypatch.setattr(config, 'proxy_url', '')
    monkeypatch.setattr(config, 'download_dir', str(tmp_path / 'exports'))
    monkeypatch.setattr(YtDlpEngine, '_cache', {})
    monkeypatch.setenv('OMNI_STATE_DIR', str(tmp_path))
    return calls, replies


def analyze(url=SHARE):
    # No app shutdown hooks: this read-only request does not need Windows persistence.
    return TestClient(app).post('/api/media/analyze', json={'url': url})


def test_batch_deduplicates_markdown_and_preview_without_rewriting_other_urls():
    other = 'https://other.example/file?sig=a%2fb&sig=c'
    assert links(f'[{SHARE}]({SHARE}) {PREVIEW} {other}') == [SHARE, other]


@pytest.mark.parametrize('text', [
    SHARE, f'[{SHARE}]({SHARE})', f'看一下 {SHARE}?from=share。', PREVIEW,
    'http://weixin.qq.com/sph/AbCd0123_X/#wechat',
    'https://www.weixin.qq.com/sph/AbCd0123_X',
])
def test_normalized_share_link(text):
    url = UrlSniffer.extract_url(text)
    assert platform(url) == wx.SITE
    assert normalize(url) == SHARE


@pytest.mark.parametrize('url', [
    'https://weixin.qq.com.example.org/sph/AbCd0123_X', 'https://mp.weixin.qq.com/s/ABC',
    'https://weixin.qq.com/sph/a/b', 'https://me@weixin.qq.com/sph/AbCd0123_X',
    'https://example.org/?url=' + SHARE, PREVIEW + '&id=other', 'https://channels.weixin.qq.com/',
])
def test_never_submit_other_pages_to_yuanbao(url):
    assert platform(url) == '网络视频'
    with pytest.raises(wx.MediaError, match='NO_MEDIA'):
        wx.resolve(url)


def test_analyze_uses_scoped_session_and_stable_formats(api, monkeypatch):
    calls, replies = api
    assert LOGIN_URLS[wx.ACCOUNT] == wx.YUANBAO + '/'
    rows, names, _ = cookie_text(wx.ACCOUNT, [
        {'domain': 'yuanbao.tencent.com', 'name': 'session', 'value': 'synthetic'},
        {'domain': '.tencent.com', 'name': 'other', 'value': 'discard'},
    ])
    assert names == {'session'}
    assert 'discard' not in rows
    monkeypatch.setattr(wx.sessions, 'jar', lambda account: wx.sessions._jar(rows) if account == wx.ACCOUNT else None)
    replies.extend([(200, PARSED), (200, feed(h264VideoInfo={'videoUrl': CDN},
                    h265VideoInfo={'videoUrl': CDN + '&codec=hevc'}, videoUrl=CDN))])
    response = analyze(PREVIEW)
    assert response.status_code == 200, response.text
    data = response.json()['data']
    assert data['url'] == SHARE and data['siteName'] == wx.SITE
    assert data['thumbnailUrl'] == COVER
    assert (data['title'], data['author']) == ('Test Clip', 'Author')
    assert [fmt['formatId'] for fmt in data['availableVideoFormats']] == ['wx_h264', 'wx_h265']
    assert all(value not in response.text for value in ('encfilekey', 'synthetic', 'token', 'target+id'))
    first, second = calls
    assert first.url == wx.PARSE_API and second.url.split('?')[0] == wx.FEED_API
    assert parse_qs(urlsplit(second.url).query)['_pageUrl'] == [wx.FEED_PAGE]
    assert first.headers['Cookie'] == 'session=synthetic' and 'Cookie' not in second.headers
    assert second.headers['Origin'] == wx.CHANNELS
    assert second.headers['Referer'] == (
        wx.FEED_PAGE + '?entry_card_type=48&comment_scene=39&appid=0'
        '&token=token%2B%2F%3D&entry_scene=0&eid=target%2Bid')
    assert json.loads(first.body) == {'type': 'video_channel_url', 'url': SHARE, 'scene': 1}
    assert json.loads(second.body) == {'baseReq': {'generalToken': 'token+/='}, 'exportId': 'target+id'}
    assert analyze(SHARE).json()['data'] == data and len(calls) == 2


@pytest.mark.parametrize('parse_status,feed_status', [(200, 201), (201, 200), (201, 201)])
def test_created_response_with_valid_video_is_success(api, parse_status, feed_status):
    api[1].extend([(parse_status, PARSED), (feed_status, feed(h264VideoInfo={'videoUrl': CDN}))])
    response = analyze()
    assert response.status_code == 200, response.text
    assert response.json()['data']['availableVideoFormats'][0]['formatId'] == 'wx_h264'
    assert len(api[0]) == 2 and 'token' not in response.text


def test_preview_preserves_literal_plus_and_only_rebuilds_expected_parameters(api):
    calls, replies = api
    page = wx.FEED_PAGE + '?token=a+b%2Fc%3D&eid=c+d&tracking=drop'
    replies.extend([(200, {'data': {'playable_url': page}}), (201, feed(videoUrl=CDN))])
    assert analyze().status_code == 200
    request = calls[1]
    assert json.loads(request.body) == {'baseReq': {'generalToken': 'a+b/c='}, 'exportId': 'c+d'}
    assert 'token=a%2Bb%2Fc%3D' in request.headers['Referer']
    assert 'tracking' not in request.headers['Referer']


@pytest.mark.parametrize('address,expected', [
    (' ' + CDN.replace('https://', 'http://') + ' ', CDN),
    (CDN.removeprefix('https:'), CDN),
    (CDN.replace('.com/', '.com:443/'), CDN),
    (quote(CDN, safe=''), CDN),
    (CDN + '&x=%2B%2F%3D', CDN + '&x=%2B%2F%3D'),
    ('https://findervideo.tc.qq.com/251/stodownload', 'https://findervideo.tc.qq.com/251/stodownload'),
    ('//wxapp.tc.qq.com/clip.mp4', 'https://wxapp.tc.qq.com/clip.mp4'),
    ('https://finder.video.qq.com/81312345.mp4', 'https://finder.video.qq.com/81312345.mp4'),
    ('https://wxapp.tc.qq.com/thumb/cover', ''),
    ('https://wxapp.tc.qq.com.evil.example/video.mp4', ''),
    ('https://finder.video.qq.com@127.0.0.1/clip.mp4', ''),
    ('https://finder.video.qq.com:8443/video', ''),
    ('https://finder.video.qq.com/%31.mp4', ''),
    (quote('http://127.0.0.1/clip.mp4', safe=''), ''),
    (COVER, ''),
])
def test_normalize_only_known_media_hosts(address, expected):
    assert wx._media_url(address) == expected


@pytest.mark.parametrize('fields,fmt', [
    ({'originVideoUrl': CDN}, 'wx_original'),
    ({'videoUrl': 'https://finder.video.qq.com/1.mp4', 'originVideoUrl': CDN}, 'wx_original'),
    ({'h264VideoInfo': {'videoUrl': COVER, 'url': CDN}}, 'wx_h264'),
    ({'h265VideoInfo': {'videoUrl': quote(CDN, safe='')}}, 'wx_h265'),
    ({'mediaType': 4, 'media': [{'url': CDN, 'urlToken': '&token=sample'}]}, 'wx_media'),
])
def test_extract_alternate_sources(api, fields, fmt):
    api[1].extend([(200, PARSED), (201, feed(**fields))])
    response = analyze()
    assert response.status_code == 200, response.text
    assert [v['formatId'] for v in response.json()['data']['availableVideoFormats']] == [fmt]
    assert 'encfilekey' not in response.text and 'sample' not in response.text


def test_single_plain_object_media_and_no_encrypted_source():
    item = {'url': CDN, 'urlToken': '&token=sample'}
    data = {'object': {'objectDesc': {'mediaType': 4, 'media': [item]}}}
    info = wx._video_info(SHARE, data)
    assert info['formats'][0]['url'] == CDN + '&token=sample'
    item['decodeKey'] = 'nonzero'
    with pytest.raises(wx.MediaError, match='NO_MEDIA'):
        wx._video_info(SHARE, data)


@pytest.mark.parametrize('packet,expected', [
    ({'data': {'errMsg': {'type': 3, 'title': 'private response'}, 'feedInfo': {}}}, 'WECHAT_PREVIEW_DENIED'),
    (feed(errMsg={'type': 1, 'content': 'private response'}, videoUrl=CDN), 'WECHAT_PREVIEW_DENIED'),
    (feed(mediaType=2, picInfo=[{'url': CDN}]), 'WECHAT_ALBUM'),
    (feed(mediaType='9'), 'WECHAT_LIVE'),
])
def test_preview_denial_and_non_video_are_not_retried(api, monkeypatch, packet, expected):
    monkeypatch.setattr(wx, '_preview_video', lambda *args: pytest.fail('must not launch browser'))
    api[1].extend([(200, PARSED), (201, packet)])
    response = analyze()
    assert response.json()['errorCode'] == expected
    assert 'private response' not in response.text and 'encfilekey' not in response.text


@pytest.mark.parametrize('location,src,ok', [
    (wx.FEED_PAGE + '?eid=target%2Bid', CDN, True),
    (wx.FEED_PAGE + '?eid=other', CDN, False),
    ('https://other.invalid/feed?eid=target%2Bid', CDN, False),
    (wx.FEED_PAGE + '?eid=target%2Bid', 'https://evil.invalid/secret', False),
])
def test_empty_feed_uses_only_same_post_player(api, monkeypatch, location, src, ok):
    visited = []
    class Page:
        def call(self, method, params, **kwargs):
            if method == 'Page.navigate':
                visited.append(params['url'])
                return {}
            assert method == 'Runtime.evaluate'
            if len(visited) > 1:
                raise TimeoutError('secret')
            visited.append('read')
            return {'result': {'value': {'page': location, 'src': src, 'failed': False}}}
    @contextmanager
    def browser(*, proxy):
        assert proxy == ''
        yield Page()
    monkeypatch.setattr(wx.automatic_douyin, 'browser', browser)
    monkeypatch.setenv('OMNI_AUTOMATIC_BROWSER', 'on')
    api[1].extend([(200, PARSED), (201, feed(mediaType=4, videoUrl=''))])
    response = analyze()
    assert visited == [api[0][1].headers['Referer'], 'read']
    assert 'secret' not in response.text and 'token' not in response.text and 'encfilekey' not in response.text
    if ok:
        assert response.json()['data']['availableVideoFormats'][0]['formatId'] == 'wx_preview'
    else:
        assert response.json()['errorCode'] == 'NO_MEDIA'


@pytest.mark.parametrize('replies, code', [
    ([(401, b'private response')], 'AUTH_REQUIRED'),
    ([(200, {'error': {'code': '20000'}})], 'AUTH_REQUIRED'),
    ([(201, {'error': {'code': '20000'}})], 'AUTH_REQUIRED'),
    ([(429, {})], 'RATE_LIMITED'),
    ([(302, {})], 'NETWORK_ERROR'),
    ([(200, b'<html>private response</html>')], 'EXTRACTOR_CHANGED'),
    ([(200, {'data': {'wx_export_id': 'no-playable'}})], 'MEDIA_UNCONFIRMED'),
    ([(200, {'data': {'playable_url': 'https://evil.test/?token=private&eid=test'}})], 'MEDIA_UNCONFIRMED'),
    ([(200, PARSED), (403, {})], 'ACCESS_DENIED'),
    ([(200, PARSED), (302, feed(videoUrl=CDN))], 'NETWORK_ERROR'),
    ([(200, PARSED), (204, b'')], 'EXTRACTOR_CHANGED'),
    ([(200, PARSED), (201, b'<html>private response</html>')], 'EXTRACTOR_CHANGED'),
    ([(200, PARSED), (201, {'error': {'code': 1}, **feed(videoUrl=CDN)})], 'CONTENT_UNAVAILABLE'),
    ([(200, PARSED), (201, {'data': {'errCode': 1, **feed(videoUrl=CDN)['data']}})], 'CONTENT_UNAVAILABLE'),
    ([(200, PARSED), (201, feed(videoUrl='https://invalid.example/clip.mp4'))], 'NO_MEDIA'),
    ([(200, PARSED), (200, {'errCode': 1, **feed(videoUrl=CDN)})], 'CONTENT_UNAVAILABLE'),
    ([(200, PARSED), (200, feed(videoUrl='https://finder.video.qq.com/1.mp4'))], 'NO_MEDIA'),
    ([(200, PARSED), (200, feed(videoUrl='https://finder.video.qq.com.evil.test/clip.mp4'))], 'NO_MEDIA'),
    ([(200, PARSED), (200, feed(videoUrl='http://127.0.0.1/clip.mp4'))], 'NO_MEDIA'),
])
def test_platform_errors_are_actionable_and_do_not_leak(api, replies, code):
    api[1].extend(replies)
    response = analyze()
    assert response.status_code == 400
    assert response.json()['errorCode'] == code
    if code == 'AUTH_REQUIRED':
        assert wx.ACCOUNT in response.text
    assert 'private response' not in response.text and 'token' not in response.text


def test_default_source_has_no_invented_dimensions_or_codec(api):
    api[1].extend([(200, PARSED), (200, feed(videoUrl=CDN, videoSize=1048576))])
    fmt, = analyze().json()['data']['availableVideoFormats']
    assert fmt['formatId'] == 'wx_default' and fmt['approximateSize'] == '1.0 MB'
    assert not fmt['vcodec'] and not fmt['width'] and not fmt['height']


def test_login_change_invalidates_cached_sources(api, monkeypatch, tmp_path):
    monkeypatch.setattr(wx.sessions, 'directory', tmp_path)
    calls, replies = api
    replies.extend([(200, PARSED), (200, feed(h265VideoInfo=CDN)), (401, {})])
    assert analyze().status_code == 200
    wx.sessions.set_enabled(wx.ACCOUNT, False)
    assert analyze().json()['errorCode'] == 'AUTH_REQUIRED'
    assert len(calls) == 3


@pytest.fixture
def profile_login(api, monkeypatch, tmp_path):
    # Test the real login job, API, encrypted-store format and profile hand-off
    # without invoking Windows DPAPI or connecting to a real account.
    monkeypatch.setattr(session_store, 'protect', lambda data, decrypt=False: data)
    monkeypatch.setattr(wx.sessions, 'directory', tmp_path / 'sessions')
    checks = []

    class FakeWindow(NormalEdge):
        opened = True
        def reopen(self): self.opened = True
        def close(self): self.opened = False
        def is_open(self): return self.opened
        def read_cookies(self, stop): pytest.fail('must not export Edge cookies')

    @contextmanager
    def window(profile, url, proxy):
        profile.mkdir(parents=True, exist_ok=True)
        yield FakeWindow(profile, url, proxy)

    manager = BrowserLogin(wx.sessions, window)
    monkeypatch.setattr(browser_login, 'browser_login', manager)
    monkeypatch.setattr(wx, 'browser_login', manager)
    def request(profile, proxy, share='', *, leased):
        assert leased and profile == manager.profile(wx.ACCOUNT)
        checks.append(share)
        if len(checks) == 1:
            return wx.yuanbao._interpret({'step': 'account', 'status': 401}, share)
        if share:
            return PARSED['data']
        return wx.yuanbao._interpret({'step': 'verified'}, share)
    monkeypatch.setattr(wx.yuanbao, 'request_in_edge', request)
    yield manager, checks
    manager.shutdown()


def test_save_checks_account_before_reusing_profile_for_analyze(api, profile_login):
    manager, checks = profile_login
    client = TestClient(app)
    path = '/api/sessions/' + wx.ACCOUNT
    assert client.post(path + '/login', headers={'Origin': 'https://other.invalid'}).status_code == 403
    assert client.post(path + '/login').json()['phase'] == 'WAITING_LOGIN'
    assert analyze().json()['errorCode'] == 'AUTH_REQUIRED'
    assert not checks
    guest = client.post(path + '/capture')
    assert guest.status_code == 400 and 'YUANBAO_SIGN_IN' in guest.text
    assert wx.sessions.status(wx.ACCOUNT)['state'] == 'MISSING'
    assert client.get(path + '/login').json()['phase'] == 'WAITING_LOGIN'
    saved = client.post(path + '/capture').json()
    assert saved['phase'] == 'CAPTURED' and saved['session']['browserProfile']
    assert not list(wx.sessions.jar(wx.ACCOUNT))
    assert manager.save(wx.ACCOUNT)['alreadySaved']
    api[1].append((201, feed(videoUrl=CDN)))
    response = analyze(PREVIEW)
    assert response.status_code == 200 and 'token' not in response.text
    assert checks == ['', '', SHARE]
    request, = api[0]
    assert request.url.startswith(wx.FEED_API) and 'Cookie' not in request.headers
    wx.sessions.set_enabled(wx.ACCOUNT, False)
    api[1].append((401, {}))
    assert analyze().json()['errorCode'] == 'AUTH_REQUIRED'
    assert len(checks) == 3
    assert client.delete(path).json()['state'] == 'MISSING'
    assert not manager.profile(wx.ACCOUNT).exists()


def test_cookie_import_does_not_authorize_an_existing_edge_profile(api, profile_login):
    manager, checks = profile_login
    manager.profile(wx.ACCOUNT).mkdir(parents=True)
    original = wx.sessions.status(wx.ACCOUNT)
    wx.sessions.save_yuanbao_profile(original['generation'])
    wx.sessions.import_cookie_input(wx.ACCOUNT, 'session=manual')
    assert not wx.sessions.status(wx.ACCOUNT).get('browserProfile')
    api[1].append((401, {}))
    assert analyze().json()['errorCode'] == 'AUTH_REQUIRED'
    assert not checks and api[0][0].headers['Cookie'] == 'session=manual'
    with pytest.raises(ValueError, match='SOURCE_EXPIRED'):
        wx.sessions.save_yuanbao_profile(original['generation'])


@pytest.mark.parametrize('step,status,code', [
    ('account', 401, 'AUTH_REQUIRED'), ('account', 403, 'YUANBAO_ACCOUNT'),
    ('parse', 401, 'YUANBAO_PARSE_DENIED'), ('parse', 403, 'YUANBAO_PARSE_DENIED'),
    ('parse', 20000, 'YUANBAO_PARSE_DENIED'), ('parse', 429, 'RATE_LIMITED'),
    ('parse', 503, 'YUANBAO_PARSE'), ('page', 0, 'YUANBAO_PAGE'),
])
def test_yuanbao_failures_are_distinct(api, profile_login, monkeypatch, step, status, code):
    manager, _ = profile_login
    manager.profile(wx.ACCOUNT).mkdir(parents=True)
    wx.sessions.save_yuanbao_profile(wx.sessions.status(wx.ACCOUNT)['generation'])
    result = {'step': step, 'status': status, 'url': 'private response'}
    monkeypatch.setattr(wx.yuanbao, 'request_in_edge', lambda *args, **kw: wx.yuanbao._interpret(result, SHARE))
    response = analyze()
    assert response.json()['errorCode'] == code
    assert 'private response' not in response.text and not api[0]
    assert (wx.ACCOUNT in response.text) == (code == 'AUTH_REQUIRED')


@pytest.mark.parametrize('status', [200, 201])
@pytest.mark.skipif(not shutil.which('node'), reason='Node.js is needed for the page script fixture')
def test_yuanbao_page_uses_contextual_headers_without_exporting_account(status):
    script = r"""
    const assert = require('node:assert/strict');
    const share = 'https://weixin.qq.com/sph/AbCd0123_X';
    const run = __REQUEST__;
    global.location = {origin: 'https://untrusted.invalid'};
    global.window = {$webApi: {
        getYbCommonHeaders: () => ({'X-Common': 'test'}),
        setContextualRequestHeaders: async req => {req.headers['X-Context'] = req.url;}
    }};
    const paths = [];
    global.fetch = async (url, opts) => {
        const path = new URL(url).pathname;
        paths.push(path);
        assert.equal(new URL(url).origin, 'https://yuanbao.tencent.com');
        assert.equal(opts.headers['X-Context'], path);
        assert.equal(opts.headers['X-Common'], 'test');
        assert.equal(opts.credentials, 'same-origin');
        assert.equal(opts.redirect, 'error');
        if (path === '/api/getuserinfo') {
            assert.equal(opts.method, 'GET');
            return {status:__STATUS__, ok:true, json:async () => ({data:{userId:'private-id'}})};
        }
        assert.equal(path, '/api/weixin/get_parse_result');
        assert.equal(opts.method, 'POST');
        assert.equal(opts.headers['T-UserID'], 'private-id');
        assert.equal(opts.headers['X-ID'], 'private-id');
        assert.ok(opts.headers['X-AgentID']);
        assert.deepEqual(JSON.parse(opts.body), {url:share,type:'video_channel_url',scene:1});
        return {status:__STATUS__, ok:true, json:async () => ({data:{playable_url:'fixture', extra:'secret'}})};
    };
    (async () => {
        assert.deepEqual(await run(share), {step:'page'});
        assert.deepEqual(paths, []);
        location.origin = 'https://yuanbao.tencent.com';
        assert.deepEqual(await run(''), {step:'verified'});
        assert.deepEqual(paths, ['/api/getuserinfo']);
        const result = await run(share);
        assert.deepEqual(result, {step:'parse',status:__STATUS__,url:'fixture'});
        console.log(JSON.stringify(result));
        assert.deepEqual(paths.slice(1), ['/api/getuserinfo','/api/weixin/get_parse_result']);
    })().catch(error => {console.error(error); process.exitCode = 1;});
    """.replace('__REQUEST__', wx.yuanbao._REQUEST).replace('__STATUS__', str(status))
    result = subprocess.run(['node', '-e', script], check=True, timeout=10, stdout=subprocess.PIPE)
    assert wx.yuanbao._interpret(json.loads(result.stdout), SHARE) == {'playable_url': 'fixture'}


@pytest.mark.parametrize('selected', ['wx_h264', 'wx_original', 'wx_preview'])
def test_queued_download_refreshes_expired_signature_once(api, tmp_path, monkeypatch, selected):
    calls, replies = api
    video = tmp_path / 'fixture.mp4'
    subprocess.run([get_ffmpeg_path(), '-y', '-f', 'lavfi', '-i', 'color=blue:s=320x180:r=25',
                    '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '1',
                    '-c:v', 'libx264', '-c:a', 'aac', str(video)], check=True, capture_output=True)
    for version in (1, 2):
        source = CDN + f'&version={version}'
        packet = feed(
            h264VideoInfo={'videoUrl': source, 'width': 320, 'height': 180},
            h265VideoInfo={'videoUrl': CDN + '&other=1', 'width': 1280, 'height': 720},
        )
        if selected == 'wx_original':
            packet = feed(originVideoUrl=source.replace('https://', 'http://'))
        elif selected == 'wx_preview':
            packet = feed(mediaType=4, videoUrl='')
        replies.extend([(200, PARSED), (201 if version == 1 else 200, packet)])
    requests_seen = []

    class Media(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests_seen.append((self.path, self.headers.get('Referer'), self.headers.get('Cookie')))
            if not self.path.endswith('&version=2'):
                return self.send_error(403)
            self.send_response(200)
            self.send_header('Content-Type', 'video/mp4')
            self.send_header('Content-Length', str(video.stat().st_size))
            self.end_headers()
            self.wfile.write(video.read_bytes())

    server = ThreadingHTTPServer(('127.0.0.1', 0), Media)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    # Send the fixture CDN traffic to loopback after the production URL check.
    validate = wx._media_url
    def local(value, *, cover=False):
        result = validate(value, cover=cover)
        return result.replace('https://finder.video.qq.com', f'http://127.0.0.1:{server.server_port}') if not cover else result

    monkeypatch.setattr(wx, '_media_url', local)
    if selected == 'wx_preview':
        sources = iter(local(CDN + f'&version={i}') for i in (1, 2))
        monkeypatch.setattr(wx, '_preview_video', lambda page, proxy: (next(sources), '网页播放器'))
    monkeypatch.setattr(task_manager, '_save_persisted_tasks', lambda: None)
    monkeypatch.setattr(task_manager, '_register_task_in_dedup_index', lambda *args, **kwargs: None)
    try:
        meta = analyze().json()['data']
        assert meta['availableVideoFormats'][0]['formatId'] == ('wx_h265' if selected == 'wx_h264' else selected)
        task = DownloadTask(id='wx-test', title=meta['title'], url=meta['url'], mediaId=meta['mediaId'],
                            selectedVideoFormatId=selected, downloadType='VIDEO_WITH_AUDIO')
        monkeypatch.setitem(task_manager.tasks, task.id, task)
        asyncio.run(task_manager._process_task(task.id))
        assert task.status == TaskStatus.COMPLETED, task.error_message
        assert len(calls) == 4
        assert requests_seen == [
            (urlsplit(CDN).path + '?' + urlsplit(CDN).query + f'&version={i}', wx.CHANNELS + '/', None)
            for i in (1, 2)
        ]
        output = Path(task.local_file_path)
        assert output.read_bytes() == video.read_bytes()
        assert probe(output)['audio']
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)
