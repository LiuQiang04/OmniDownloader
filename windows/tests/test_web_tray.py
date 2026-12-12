"""Windows Web launcher must show the UI even when launched from its own folder."""
import sys
from unittest.mock import Mock

import pytest

if sys.platform != 'win32':
    pytest.skip('Windows tray integration', allow_module_level=True)

import omni_tray as tray


@pytest.mark.parametrize('window_class,title,expected', [
    ('CabinetWClass', 'OmniDownloader_Web', False),
    ('CabinetWClass', 'OmniDownloader - 文件资源管理器', False),
    ('Chrome_WidgetWin_1', 'OmniDownloader_Web - Google Search - Google Chrome', False),
    ('Chrome_WidgetWin_1', 'OmniDownloader - Google Chrome', True),
    ('Chrome_WidgetWin_1', 'OmniDownloader - 个人 - Microsoft Edge', True),
    ('MozillaWindowClass', 'OmniDownloader — Mozilla Firefox', True),
])
def test_window_identity(window_class, title, expected):
    assert tray.is_omni_browser_window(window_class, title) is expected


@pytest.mark.parametrize('window,connected,focused', [
    (None, False, False),  # Explorer folder only
    (None, True, False),   # background tab or another SSE client
    (123, False, False),   # stale browser page
    (123, True, False),    # Windows denied foreground activation
    (123, True, True),
])
def test_relaunch_only_reuses_a_visible_connected_page(monkeypatch, window, connected, focused):
    monkeypatch.setattr(tray, 'find_omni_browser_window', lambda: window)
    status = Mock(return_value=connected)
    activate = Mock(return_value=focused)
    launch = Mock(return_value=True)
    monkeypatch.setattr(tray, 'check_server_active_page', status)
    monkeypatch.setattr(tray, 'force_foreground_window', activate)
    monkeypatch.setattr(tray.webbrowser, 'open', launch)

    tray.smart_open_browser(port=61438)
    if window:
        status.assert_called_once_with('127.0.0.1', 61438)
    if window and connected:
        activate.assert_called_once_with(window)
    else:
        activate.assert_not_called()
    if focused:
        launch.assert_not_called()
    else:
        launch.assert_called_once_with('http://127.0.0.1:61438/')
