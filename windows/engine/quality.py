"""Deterministic selection. Resolution labels never serve as format identities."""
import re


def label(width, height):
    edge = min(width, height) if width and height else max(width, height)
    tier = {4320: '8K', 3240: '6K', 2880: '5K', 2160: '4K'}.get(edge, f'{edge}p')
    return f'{tier} · {width}×{height}' if width and height else tier


def dimension(f):
    w, h = int(f.get('width') or 0), int(f.get('height') or 0)
    return min(w, h) if w and h else max(w, h)


def score(f):
    w, h = int(f.get('width') or 0), int(f.get('height') or 0)
    return (w * h, dimension(f), float(f.get('fps') or 0), float(f.get('quality') or 0), str(f.get('format_id', '')))


def height_from_legacy(value):
    text = value.lower()
    for k, h in [('8k', 4320), ('6k', 3240), ('5k', 2880), ('4k', 2160), ('2k', 1440)]:
        if k in text:
            return h
    m = re.search(r'(\d{3,5})p', text)
    return int(m[1]) if m else 0


def resolution_choices(metadata, container='mp4'):
    """Project the extractor's full stream list onto the home screen only."""
    groups = {}
    for fmt in metadata.available_video_formats:
        if fmt.is_audio_only:
            continue
        edge = dimension({'width': fmt.width, 'height': fmt.height}) or height_from_legacy(fmt.resolution_label)
        if not edge and re.fullmatch(r'\d{3,4}', fmt.resolution_label):
            edge = int(fmt.resolution_label)
        codec = fmt.vcodec.lower()
        compatible = (codec.startswith(('vp', 'av01')) if container == 'webm'
                      else codec.startswith(('avc', 'h264', 'h.264')))
        rank = (compatible, fmt.ext == container, fmt.fps, fmt.video_bitrate_kbps)
        if edge not in groups or rank > groups[edge][0]:
            groups[edge] = (rank, fmt)
    if len(groups) > 1:
        groups.pop(0, None)
    formats = [groups[h][1].model_copy(update={'resolution_label': f'{h}p' if h else '最高源画质'})
               for h in sorted(groups, reverse=True)]
    return metadata.model_copy(update={
        'available_video_formats': formats,
        'multi_media_list': [resolution_choices(item, container) for item in metadata.multi_media_list],
    })


def choose(formats, intent=None, exact_id=''):
    intent = intent or {}
    candidates = [f for f in formats if f.get('vcodec') != 'none' and (dimension(f) > 0 or f.get('vcodec') or (f.get('url') and f.get('ext') in ('mp4', 'webm', 'mkv', 'mov'))) and not f.get('has_drm')]
    codec = intent.get('codecPreference', 'auto')
    dynamic = intent.get('dynamicRangePreference', 'auto')
    if dynamic != 'auto':
        candidates = [f for f in candidates if (str(f.get('dynamic_range') or '').upper() == 'SDR' if dynamic == 'SDR'
                      else bool(f.get('dynamic_range')) and str(f['dynamic_range']).upper() != 'SDR')]
    if codec != 'auto':
        candidates = [f for f in candidates if str(f.get('vcodec', '')).startswith(codec)]
    fps = intent.get('targetFps', 0)
    if fps:
        candidates = [f for f in candidates if (f.get('fps') or 0) >= fps]
    if exact_id:
        match = next((f for f in candidates if str(f.get('format_id')) == str(exact_id)), None)
        if match:
            return match
        if not intent.get('allowLowerQuality', False):
            raise ValueError('[QUALITY_UNAVAILABLE] 指定格式已失效，请重新选择')
    limit = intent.get('maxHeight') or 0
    if limit:
        candidates = [f for f in candidates if 0 < dimension(f) <= limit and
                      (intent.get('mode') != 'TARGET_TIER' or intent.get('allowLowerQuality', False) or dimension(f) == limit)]
    originals = [f for f in candidates if not f.get('is_upscaled')]
    if originals:
        candidates = originals
    if not candidates:
        raise ValueError('[QUALITY_UNAVAILABLE] 没有满足画质条件的可访问视频流')
    return max(candidates, key=score)
