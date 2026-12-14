"""Resolve a single WeChat Channels share via Tencent Yuanbao and Finder preview."""
import json
import os
import re
import secrets
import time
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

import requests

from core.browser_login import browser_login
from core.session_store import YUANBAO_ACCOUNT as ACCOUNT, file_lock, sessions
from engine import automatic_douyin, yuanbao
from engine.media_resolver import MediaError, UA, session


SITE = '微信视频号'
YUANBAO = 'https://yuanbao.tencent.com'
CHANNELS = 'https://channels.weixin.qq.com'
PARSE_API = YUANBAO + '/api/weixin/get_parse_result'
FEED_API = CHANNELS + '/finder-preview/api/feed/get_feed_info'
FEED_PAGE = CHANNELS + '/finder-preview/pages/feed'
LOGIN_HINT = '请在「设置 → 账号」选择「微信视频号（腾讯元宝）」，登录腾讯元宝并保存会话后重试。'


def share_url(parts):
    """Only forward the share ID. Never submit arbitrary page URLs or tracking parameters."""
    if parts.scheme not in ('http', 'https') or parts.netloc.lower() != parts.hostname:
        return ''
    if parts.hostname in ('weixin.qq.com', 'www.weixin.qq.com') and parts.path.startswith('/sph/'):
        identifier = parts.path.removeprefix('/sph/').removesuffix('/')
    elif parts.hostname == 'channels.weixin.qq.com' and parts.path.rstrip('/') == '/finder-preview/pages/sph':
        ids = parse_qs(parts.query).get('id', [])
        identifier = ids[0] if len(ids) == 1 else ''
    else:
        return ''
    if re.fullmatch(r'[A-Za-z0-9_-]{1,128}', identifier):
        return 'https://weixin.qq.com/sph/' + identifier
    return ''


def _feed_page(token, eid):
    return FEED_PAGE + '?' + urlencode({
        'entry_card_type': 48, 'comment_scene': 39, 'appid': 0,
        'token': token, 'entry_scene': 0, 'eid': eid,
    })


def _post(client, endpoint, payload):
    parsing = endpoint == PARSE_API
    service = '腾讯元宝' if parsing else '微信视频号预览'
    origin = YUANBAO if parsing else CHANNELS
    headers = {'Origin': origin, 'Referer': YUANBAO + '/', 'Accept': 'application/json, text/plain, */*'}
    params = None
    if not parsing:
        # Match the actual Finder preview page. Keep its temporary parameters
        # on this same-origin POST only, never on a cover or video request.
        headers['Referer'] = _feed_page(payload['baseReq']['generalToken'], payload['exportId'])
        headers['Accept-Language'] = 'zh-CN,zh;q=0.9,en;q=0.8'
        params = {'_rid': f'{int(time.time()):x}-{secrets.token_hex(4)}', '_pageUrl': FEED_PAGE}
    try:
        with client.post(endpoint, params=params, json=payload, headers=headers, allow_redirects=False,
                         timeout=(8, 20), stream=True) as response:
            status = response.status_code
            if status == 429:
                raise MediaError('RATE_LIMITED', '平台请求受限，请稍后重试')
            if status in (401, 403):
                if parsing:
                    raise MediaError('AUTH_REQUIRED', LOGIN_HINT)
                raise MediaError('ACCESS_DENIED', '微信视频号预览不可用，请检查作品权限或重新复制分享链接。')
            if status in (404, 410):
                raise MediaError('CONTENT_UNAVAILABLE', '视频号链接已失效或作品不可用。')
            # Finder's POST may return 201 with a normal feed. Still require
            # a valid response body and check the service's own error codes.
            if not 200 <= status < 300:
                raise MediaError('NETWORK_ERROR', f'{service}请求失败（HTTP {status}）')
            body = bytearray()
            for block in response.iter_content(65536):
                body.extend(block)
                if len(body) > 2 * 1024 * 1024:
                    raise MediaError('EXTRACTOR_CHANGED', '视频号解析响应过大。')
            try:
                result = json.loads(body)
            except ValueError:
                result = None
    except requests.RequestException:
        raise MediaError('NETWORK_ERROR', f'无法连接{service}，请检查网络或代理设置。') from None
    if not isinstance(result, dict):
        raise MediaError('EXTRACTOR_CHANGED', f'{service}未返回有效数据（HTTP {status}）。')
    error = result.get('error')
    if parsing and isinstance(error, dict) and str(error.get('code')) in ('20000', '401', '403'):
        raise MediaError('AUTH_REQUIRED', LOGIN_HINT)
    data = result.get('data')
    if (not isinstance(data, dict) or result.get('errCode') not in (None, 0, '0')
            or data.get('errCode') not in (None, 0, '0')
            or (isinstance(error, dict) and error.get('code') not in (None, 0, '0'))):
        raise MediaError('CONTENT_UNAVAILABLE', '视频号链接已失效或作品不可用。')
    return data


def _media_url(value, *, cover=False):
    if not isinstance(value, str) or len(value) > 32768:
        return ''
    # Unwrap an encoded *whole URL* only. Decoding the query of a normal
    # signed address would corrupt the signature, including encoded pluses.
    value = value.strip()
    if re.match(r'^(?:https?%3a|%2f%2f)', value, re.I):
        value = unquote(value)
    if re.search(r'[\x00-\x20\x7f\\]', value):
        return ''
    if value.startswith('//'):
        value = 'https:' + value
    try:
        parts = urlsplit(value)
    except ValueError:
        return ''
    host = parts.hostname or ''
    if parts.scheme not in ('http', 'https') or parts.path in ('', '/'):
        return ''
    port = ':443' if parts.scheme == 'https' else ':80'
    if parts.netloc.lower() not in (host, host + port) or not re.fullmatch(r'[a-z0-9.-]+', host):
        return ''
    # Some previews return HTTP or scheme-relative URLs. Only download via HTTPS.
    secure = parts._replace(scheme='https', netloc=host, fragment='').geturl()
    if cover and (host.endswith('.qpic.cn') or host.endswith('.qlogo.cn')):
        return secure
    if not (host.endswith('.video.qq.com') or host in ('findervideo.tc.qq.com', 'wxapp.tc.qq.com')):
        return ''
    path = unquote(parts.path).lower()
    if path in ('/0.mp4', '/1.mp4'):
        return ''
    if not cover and (path.startswith('/thumb') or path.endswith(('.jpg', '.jpeg', '.png', '.webp', '.gif'))):
        return ''
    return secure


def _positive_int(value):
    return int(value) if re.fullmatch(r'[0-9]{1,12}', str(value)) else 0


def _check_preview(data, feed):
    # A 201 response can still carry a per-post playback error. Never relay
    # raw error HTML, signed links or account information to the client.
    for owner in (data, feed):
        error = owner.get('errMsg')
        if not isinstance(error, dict):
            continue
        raw = str(error.get('type', 0))
        code = int(raw) if re.fullmatch(r'-?[0-9]{1,10}', raw) else 0
        if code or error.get('title') or error.get('content'):
            raise MediaError('WECHAT_PREVIEW_DENIED', f'微信未开放这条作品的网页播放（预览提示 {code}）。请在微信中重新分享该作品后再试。')
    kind = _positive_int(feed.get('mediaType'))
    if kind == 2:
        raise MediaError('WECHAT_ALBUM', '微信将这条作品标记为图集，没有提供独立视频。')
    if kind == 9:
        raise MediaError('WECHAT_LIVE', '微信将这条作品标记为直播，暂不支持下载。')


def _streams(feed):
    for key, codec, priority in (('h264', 'avc1', 2), ('h265', 'hev1', 1)):
        stream = feed.get(key + 'VideoInfo')
        if isinstance(stream, str):
            stream = {'videoUrl': stream}
        if isinstance(stream, dict):
            yield key, codec, priority, stream, (stream.get('videoUrl'), stream.get('url'))
    yield 'default', '', 0, feed, (feed.get('videoUrl'),)
    yield 'original', '', 0, feed, (feed.get('originVideoUrl'),)
    # The alternative objectDesc form nests the video inside media[0].
    # Only use a single, unencrypted video. Never mistake a picture for it.
    media = feed.get('media')
    if _positive_int(feed.get('mediaType')) == 4 and isinstance(media, list) and len(media) == 1:
        item = media[0]
        if isinstance(item, dict) and item.get('decodeKey') in (None, '', 0, '0'):
            base, suffix = item.get('url'), item.get('urlToken')
            if isinstance(base, str) and suffix:
                base = base + suffix if isinstance(suffix, str) and suffix.startswith(('?', '&')) else ''
            yield 'media', '', 0, item, (item.get('videoUrl'), base)


def _preview_video(preview, proxy):
    """Try the same official preview in a fresh Edge window, with no login profile."""
    if os.environ.get('OMNI_AUTOMATIC_BROWSER') == 'off':
        return '', '已关闭浏览器补全'
    if not preview.startswith(FEED_PAGE + '?'):
        return '', '预览页无效'
    try:
        expected = parse_qs(urlsplit(preview).query)['eid']
        with automatic_douyin.browser(proxy=proxy) as page:
            navigation = page.call('Page.navigate', {'url': preview}, timeout=10)
            if navigation.get('errorText'):
                return '', 'Edge 无法打开预览页'
            deadline = time.monotonic() + 10
            outcome = '网页未显示播放器'
            while time.monotonic() < deadline:
                time.sleep(.25)
                try:
                    result = page.call('Runtime.evaluate', {'returnByValue': True, 'expression': """
                        (() => {
                            const players = document.querySelectorAll('video');
                            if (players.length !== 1) return null;
                            const v = players[0];
                            return {page: location.href, src: v.currentSrc || v.src, failed: !!v.error};
                        })()
                    """})
                except RuntimeError:
                    continue  # Initial navigation can replace the execution context.
                info = result.get('result', {}).get('value')
                if not isinstance(info, dict):
                    continue
                current = urlsplit(info['page'])
                if (current._replace(query='', fragment='').geturl().rstrip('/') != FEED_PAGE
                        or parse_qs(current.query).get('eid') != expected):
                    return '', '预览页已跳转'
                source = _media_url(info.get('src'))
                if source and not info.get('failed'):
                    return source, '网页播放器'
                outcome = '播放器没有可用直链'
            return '', outcome
    except Exception:
        # Browser errors can contain the signed page URL or the proxy string.
        return '', 'Edge 预览未完成'


def _video_info(url, data, *, preview='', proxy=''):
    feed = data.get('feedInfo')
    obj = data.get('object')
    desc = obj.get('objectDesc') if isinstance(obj, dict) else None
    if not isinstance(feed, dict):
        feed = {}
    if isinstance(desc, dict):
        feed = {**desc, **feed}
    _check_preview(data, feed)
    if not isinstance(data.get('feedInfo'), dict) and not isinstance(desc, dict):
        raise MediaError('CONTENT_UNAVAILABLE', '微信未返回作品信息，请确认分享链接仍然有效。')
    formats = []
    cover = _media_url(feed.get('coverUrl'), cover=True)
    seen = {'', cover}
    rejected = []
    for key, codec, priority, stream, candidates in _streams(feed):
        for value in candidates:
            source = _media_url(value)
            if source and source != cover:
                break
            if value and key not in rejected:
                rejected.append(key)
        if source in seen:
            continue
        seen.add(source)
        formats.append({
            'format_id': 'wx_' + key, 'url': source, 'ext': 'mp4', 'quality': priority,
            'vcodec': codec, 'width': _positive_int(stream.get('width') or stream.get('videoWidth')),
            'height': _positive_int(stream.get('height') or stream.get('videoHeight')),
            'filesize_approx': _positive_int(stream.get('fileSize') or stream.get('videoSize') or stream.get('size')),
            'http_headers': {'Referer': CHANNELS + '/', 'User-Agent': UA},
        })
    if not formats:
        kind = _positive_int(feed.get('mediaType'))
        reason = '地址未通过检查 ' + '/'.join(rejected) if rejected else '未返回视频地址'
        if kind in (0, 4) and preview:
            source, outcome = _preview_video(preview, proxy)
            if source and source != cover:
                formats.append({'format_id': 'wx_preview', 'url': source, 'ext': 'mp4', 'quality': 0,
                                'http_headers': {'Referer': CHANNELS + '/', 'User-Agent': UA}})
            else:
                reason += '，' + outcome
        if not formats:
            raise MediaError('NO_MEDIA', f'微信网页预览没有可用的视频源（类型 {kind}，{reason}）。请尝试在微信中重新复制分享链接。')
    identifier = url.rsplit('/', 1)[-1]
    author = data.get('authorInfo')
    return {
        'id': 'wx-sph-' + identifier, 'webpage_url': url, 'extractor': 'WeChatChannels',
        'title': str(feed.get('description') or '').strip()[:240] or f'{SITE} {identifier}',
        'uploader': str(author.get('nickname') or '') if isinstance(author, dict) else '',
        'thumbnail': cover,
        'duration': _positive_int(feed.get('videoPlayLen')), 'formats': formats,
    }


def _parse(url, proxy):
    state = sessions.status(ACCOUNT)
    if state['enabled'] and browser_login.status(ACCOUNT)['running']:
        raise MediaError('AUTH_REQUIRED', f'请先完成「{ACCOUNT}」的登录并保存会话。')
    if state['enabled'] and state.get('browserProfile'):
        profile = browser_login.profile(ACCOUNT)
        if not profile.is_dir():
            raise MediaError('AUTH_REQUIRED', LOGIN_HINT)
        # Serialize batch requests. A queued task cannot reuse a cleared,
        # disabled or replaced session while waiting for the profile.
        with file_lock(profile.parent / (profile.name + '.lock'), timeout=45):
            if sessions.status(ACCOUNT)['generation'] != state['generation']:
                raise MediaError('SOURCE_EXPIRED', '元宝会话已更改，请重新解析。')
            parsed = yuanbao.request_in_edge(profile, proxy, url, leased=True)
            if sessions.status(ACCOUNT)['generation'] != state['generation']:
                raise MediaError('SOURCE_EXPIRED', '元宝会话已更改，请重新解析。')
            return parsed
    # Keep manual cookie imports and anonymous access separate from Edge.
    with session(proxy=proxy) as client:
        client.cookies.update(sessions.jar(ACCOUNT))
        return _post(client, PARSE_API, {'url': url, 'type': 'video_channel_url', 'scene': 1})


def resolve(raw, proxy=''):
    url = share_url(urlsplit(raw))
    if not url:
        raise MediaError('NO_MEDIA', '请复制微信视频号的完整分享链接。')
    parsed = _parse(url, proxy)
    try:
        playable = urlsplit(str(parsed.get('playable_url') or ''))
        # These are opaque URL parameters, not form data. A literal '+' is
        # significant in a base64 token, just like its encoded form '%2B'.
        valid = playable._replace(query='', fragment='').geturl().rstrip('/') == FEED_PAGE
        query = parse_qs(playable.query.replace('+', '%2B')) if valid else {}
    except ValueError:
        query = {}
    # wx_export_id is not the preview page's eid.
    if len(query.get('eid', [])) != 1 or len(query.get('token', [])) != 1:
        raise MediaError('MEDIA_UNCONFIRMED', '腾讯元宝未返回视频号播放信息，请检查作品是否公开或换一条分享链接。')
    with session(proxy=proxy) as client:
        data = _post(client, FEED_API, {'exportId': query['eid'][0], 'baseReq': {'generalToken': query['token'][0]}})
    return _video_info(url, data, preview=_feed_page(query['token'][0], query['eid'][0]), proxy=proxy)
