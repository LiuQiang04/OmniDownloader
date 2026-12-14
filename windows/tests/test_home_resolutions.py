import asyncio

import pytest
from pydantic import ValidationError

from core.models import VideoMetadata, FormatOption
from engine.quality import resolution_choices


def video(*formats):
    return VideoMetadata(title="Demo", url="https://weixin.qq.com/sph/Example", availableVideoFormats=list(formats))


def stream(key, codec, width=0, height=0, label="Unknown"):
    return FormatOption(formatId=key, resolutionLabel=label, width=width, height=height, vcodec=codec)


def test_choices_preserve_format_identity_and_full_extractor_data():
    raw = video(stream("hi", "hev1", 1080, 1920), stream("compat", "avc1", 1080, 1920),
                stream("lo", "vp9", label="720p"), stream("unknown", "avc1"))
    raw.multi_media_list.append(video(stream("b", "hevc"), stream("a", "h264")))
    result = resolution_choices(raw)
    assert [(f.resolution_label, f.format_id) for f in result.available_video_formats] == [
        ("1080p", "compat"), ("720p", "lo")]
    assert [f.format_id for f in result.multi_media_list[0].available_video_formats] == ["a"]
    assert len(raw.available_video_formats) == 4
    assert raw.available_video_formats[1].resolution_label == "Unknown"


def test_home_projection_is_opt_in(monkeypatch):
    import omni_server as server
    raw = video(stream("hevc", "hevc"), stream("avc", "avc1"))

    async def analyze(_):
        return raw

    monkeypatch.setattr(server, "analyze_url", analyze)
    monkeypatch.setattr(server.config, "default_container", "mkv")
    monkeypatch.setattr(server.config, "default_download_type", "VIDEO_ONLY")
    full = asyncio.run(server.analyze_media(server.AnalyzeRequest(url=raw.url)))
    assert full["data"] is raw
    home = asyncio.run(server.analyze_media(server.AnalyzeRequest(url=raw.url, simpleChoices=True)))["data"]
    assert home["defaultContainer"] == "mkv"
    assert home["defaultDownloadType"] == "VIDEO_ONLY"
    assert [f["formatId"] for f in home["availableVideoFormats"]] == ["avc"]
    with pytest.raises(ValidationError):
        server.UpdateSettingsRequest(defaultContainer="invalid")


def test_preferences_survive_restart(monkeypatch, tmp_path):
    import core.config as config_module
    from core.config import AppConfig
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(AppConfig, "_instance", None)
    config = AppConfig()
    config.default_container = "webm"
    config.default_download_type = "VIDEO_ONLY"
    config.save()
    config._load()
    assert config.to_dict()["defaultContainer"] == "webm"
    assert config.to_dict()["defaultDownloadType"] == "VIDEO_ONLY"
