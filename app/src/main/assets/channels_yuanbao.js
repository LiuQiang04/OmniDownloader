// Keep this first-party request in sync with windows/engine/yuanbao.py.
// The caller only reads the status and the Finder preview, never credentials.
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
