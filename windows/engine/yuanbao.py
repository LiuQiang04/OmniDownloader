"""Use Yuanbao's web client in the app-owned Edge profile after explicit sign-in."""
import json
import re
import time

from core.browser_login import LOGIN_URLS, edge_profile
from core.session_store import YUANBAO_ACCOUNT
from engine.automatic_douyin import CDP
from engine.media_resolver import MediaError


# The account and contextual headers stay in the page. Return only the status
# of the failing step or the preview URL, never user info or raw API responses.
# API reference: muflycn/download-wechat-channels, scripts/yuanbao_bridge.mjs.
_REQUEST = r"""
async (share) => {
    if (location.origin !== 'https://yuanbao.tencent.com') return {step: 'page'};
    const api = window.$webApi;
    const send = async (path, body) => {
        const headers = {...api.getYbCommonHeaders(), Accept: 'application/json, text/plain, */*',
                         'X-Requested-With': 'XMLHttpRequest'};
        if (body) {
            headers['Content-Type'] = 'application/json';
            headers['X-AgentID'] = 'naQivTmsDa/cf4d0079-ed1b-4c55-a3f3-2ca1379727d1';
        }
        const req = {url: path, headers};
        await api.setContextualRequestHeaders(req);
        if (body && userId) {
            req.headers['T-UserID'] = String(userId);
            req.headers['X-ID'] = String(userId);
        }
        const response = await fetch('https://yuanbao.tencent.com' + path, {
            method: body ? 'POST' : 'GET', headers: req.headers, body: JSON.stringify(body),
            credentials: 'same-origin', mode: 'same-origin', redirect: 'error',
            cache: 'no-store', signal: AbortSignal.timeout(body ? 15000 : 8000)
        });
        if (!response.ok) return {status: response.status};
        const json = await response.json();
        const code = String(json?.error?.code ?? json?.errCode ?? 0);
        if (code !== '0') return {status: ['401', '403', '429', '20000'].includes(code) ? Number(code) : -1};
        return {status: response.status, data: json?.data ?? json};
    };
    let userId;
    const user = await send('/api/getuserinfo');
    if (user.status < 200 || user.status >= 300) return {step: 'account', status: user.status};
    const info = user.data?.userInfo ?? user.data?.user ?? user.data;
    userId = info?.userId || info?.userid || info?.user_id || info?.id || info?.uid;
    if (!userId || String(userId) === '0') return {step: 'account', status: -1};
    if (!share) return {step: 'verified'};
    const media = await send('/api/weixin/get_parse_result', {
        type: 'video_channel_url', url: share, scene: 1
    });
    const url = media.data?.playable_url;
    return {step: 'parse', status: media.status, url: typeof url === 'string' ? url : ''};
}
"""

_READY = """location.origin === 'https://yuanbao.tencent.com' && document.readyState !== 'loading' &&
    typeof window.$webApi?.getYbCommonHeaders === 'function' &&
    typeof window.$webApi?.setContextualRequestHeaders === 'function'"""


def _evaluate(page, share):
    deadline = time.monotonic() + 16
    while time.monotonic() < deadline:
        try:
            ready = page.call('Runtime.evaluate', {'expression': _READY, 'returnByValue': True})
            if ready.get('result', {}).get('value') is True:
                break
        except RuntimeError:
            pass  # The initial navigation may replace the execution context.
        time.sleep(.2)
    else:
        raise MediaError('YUANBAO_PAGE', '元宝网页未能加载解析组件，请检查 Edge 能否正常打开腾讯元宝，再点重试。')
    expression = f'({_REQUEST})({json.dumps(share)})'
    response = page.call('Runtime.evaluate', {
        'expression': expression, 'awaitPromise': True, 'returnByValue': True,
    }, timeout=28 if share else 12)
    result = response.get('result', {}).get('value')
    if not isinstance(result, dict):
        raise MediaError('YUANBAO_REQUEST', '元宝网页请求未完成，请检查网络或代理设置后重试。')
    return result


def _interpret(result, share):
    step, status = result.get('step'), result.get('status')
    if step == 'verified' and not share:
        return None
    if status == 429:
        raise MediaError('RATE_LIMITED', '元宝请求过于频繁，请稍后重试。')
    if step == 'account':
        if status in (401, 20000):
            if not share:
                raise MediaError('YUANBAO_SIGN_IN', '元宝尚未确认登录。请在重新打开的 Edge 窗口确认已显示本人头像，再点保存。')
            raise MediaError('AUTH_REQUIRED', f'「{YUANBAO_ACCOUNT}」的会话已失效，请重新登录并保存。')
        raise MediaError('YUANBAO_ACCOUNT', '元宝未能确认账号状态，请检查专用 Edge 窗口中的元宝页面是否正常。')
    if step != 'parse' or not share:
        raise MediaError('YUANBAO_PAGE', '元宝网页未就绪，请稍后重试。')
    if status in (401, 403, 20000):
        raise MediaError('YUANBAO_PARSE_DENIED', f'元宝账号已确认，但视频号解析请求被拒绝（{status}）。请稍后重试或换一条公开分享链接。')
    if not isinstance(status, int) or not 200 <= status < 300:
        raise MediaError('YUANBAO_PARSE', '元宝账号已确认，但未能解析这条链接。请检查分享链接或稍后重试。')
    return {'playable_url': result.get('url')}


def request_in_edge(profile, proxy, share='', *, leased=False):
    """Verify on save, or resolve one canonical link using that same Edge profile."""
    from websockets.sync.client import connect
    if share and not re.fullmatch(r'https://weixin\.qq\.com/sph/[A-Za-z0-9_-]{1,128}', share):
        raise MediaError('NO_MEDIA', '请复制微信视频号的完整分享链接。')
    try:
        with edge_profile(profile, proxy=proxy, visible=False, _leased=leased,
                          _no_pages=True, _restore_session=True) as browser:
            target = browser.call('Target.createTarget', {'url': 'about:blank'})['targetId']
            port = int((profile / 'DevToolsActivePort').read_text('utf-8').splitlines()[0])
            with connect(f'ws://127.0.0.1:{port}/devtools/page/{target}', open_timeout=5,
                         close_timeout=1, max_size=1024*1024, proxy=None) as socket:
                page = CDP(socket)
                navigation = page.call('Page.navigate', {'url': LOGIN_URLS[YUANBAO_ACCOUNT]}, timeout=10)
                if navigation.get('errorText'):
                    raise MediaError('YUANBAO_PAGE', '元宝网页无法打开，请检查 Edge 和网络后重试。')
                return _interpret(_evaluate(page, share), share)
    except MediaError:
        raise
    except Exception as exc:
        if str(exc).startswith(('[SESSION_BUSY]', '[PROFILE_BUSY]')):
            raise MediaError('YUANBAO_BUSY', '元宝专用窗口正在使用中，请先完成会话保存再重试。') from None
        if str(exc).startswith(('[EDGE_UNAVAILABLE]', '[PROXY_UNSUPPORTED]', '[DEBUG_UNAVAILABLE]', '[UNSAFE_PROFILE]')):
            raise
        raise MediaError('YUANBAO_BROWSER', '无法通过专用 Edge 窗口访问元宝，请检查浏览器与网络后重试。') from None
