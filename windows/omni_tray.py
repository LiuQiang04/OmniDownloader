"""
OmniDownloader Windows 后台托盘静默运行守护程序
所有服务组件仅在后台静默执行，无控制台黑框窗口，自动调起浏览器并在右下角常驻托盘
"""

import os
import sys

# 针对 Windows GUI / 无控制台纯后台模式，保护标准流，杜绝 [Errno 22] Invalid argument
if sys.stdout is None or not hasattr(sys.stdout, "write"):
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None or not hasattr(sys.stderr, "write"):
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
if sys.stdin is None:
    sys.stdin = open(os.devnull, "r", encoding="utf-8")

import time
import json
import socket
import threading
import webbrowser
import subprocess
import urllib.request
import urllib.error
from pathlib import Path
from PIL import Image, ImageDraw

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = wintypes.HWND

# 确保将当前 windows 目录加入模块搜索路径
CURRENT_DIR = Path(__file__).parent.resolve()
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

from engine.engine_override import activate_engine_override, verify_override_or_rollback

activate_engine_override()
verify_override_or_rollback()

import pystray
from pystray import MenuItem as item
import uvicorn

import omni_server
from omni_server import app
from core.config import config


def is_port_in_use(port: int = 58000) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(('127.0.0.1', port)) == 0


class ServerThread(threading.Thread):
    def __init__(self, host: str, port: int):
        super().__init__()
        self.host = host
        self.port = port
        self.server = None
        self.daemon = True

    def run(self):
        cfg = uvicorn.Config(app, host=self.host, port=self.port, log_level="warning")
        self.server = uvicorn.Server(cfg)
        self.server.run()

    def stop(self):
        if self.server:
            self.server.should_exit = True


def generate_tray_icon():
    """加载高分辨率应用托盘图标"""
    logo_path = CURRENT_DIR / "web" / "static" / "logo.png"
    if logo_path.exists():
        try:
            return Image.open(logo_path)
        except Exception:
            pass

    width = 64
    height = 64
    image = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    dc = ImageDraw.Draw(image)
    dc.rounded_rectangle([4, 4, width - 4, height - 4], radius=16, fill=(79, 70, 229, 255))
    dc.rectangle([28, 14, 36, 36], fill=(255, 255, 255, 255))
    dc.polygon([(20, 34), (44, 34), (32, 46)], fill=(255, 255, 255, 255))
    dc.rectangle([18, 48, 46, 52], fill=(255, 255, 255, 255))
    return image


def is_omni_browser_window(window_class: str, title: str) -> bool:
    # Explorer folders, terminals and the native client can all contain the app name.
    return (window_class in ('Chrome_WidgetWin_1', 'MozillaWindowClass')
            and (title == 'OmniDownloader' or title.startswith(('OmniDownloader - ', 'OmniDownloader — '))))


def find_omni_browser_window():
    """只匹配正在显示下载页的浏览器窗口。"""
    if sys.platform != "win32":
        return None
    found_hwnds = []

    def enum_cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                window_class = ctypes.create_unicode_buffer(128)
                user32.GetClassNameW(hwnd, window_class, len(window_class))
                if is_omni_browser_window(window_class.value, buf.value):
                    found_hwnds.append(hwnd)
                    return False
        return True

    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows(EnumProc(enum_cb), 0)

    return found_hwnds[0] if found_hwnds else None


def force_foreground_window(hwnd):
    """只有 Windows 确实激活了目标窗口才视为成功。"""
    if not hwnd or sys.platform != "win32":
        return False
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return user32.GetForegroundWindow() == hwnd and not user32.IsIconic(hwnd)
    except OSError:
        return False


def check_server_active_page(host: str = "127.0.0.1", port: int = 58000) -> bool:
    """向本地后端服务查询是否存在正在运行的活跃网页客户端"""
    url = f"http://{host}:{port}/api/system/client-status"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "OmniDownloader-Tray"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=1.2) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                return data.get("hasActivePage", False)
    except Exception:
        pass
    return False


def is_page_open_in_browser(host: str = "127.0.0.1", port: int = 58000) -> bool:
    """后台标签或其他客户端的连接本身不能证明用户能看到下载页。"""
    hwnd = find_omni_browser_window()
    return bool(hwnd and check_server_active_page(host, port) and force_foreground_window(hwnd))


def smart_open_browser(force: bool = False, host: str = "127.0.0.1", port: int = 58000):
    """
    智能唤起浏览器页面：
    若浏览器中已存在页面，则聚焦/激活该页面，不拉起新页面；
    仅当浏览器中未存在页面时，才拉起新页面。
    """
    if not force:
        if is_page_open_in_browser(host, port):
            print("[OmniTray] 浏览器中已存在 OmniDownloader 页面，已聚焦激活现有页面，不拉起新页面。")
            return False

    print("[OmniTray] 浏览器中未检测到已打开的页面，正在拉起新页面...")
    return webbrowser.open(f"http://{host}:{port}/")


def open_browser(icon=None, item=None):
    smart_open_browser(force=False)


def open_folder(icon=None, item=None):
    folder = str(Path(config.download_dir).resolve())
    if sys.platform == "win32":
        subprocess.Popen(f'explorer "{folder}"')


def on_exit(icon, item, server_thread):
    if icon is not None:
        try:
            icon.stop()
        except Exception:
            pass
    from core.browser_login import browser_login
    try:
        browser_login.shutdown()
    except Exception:
        pass
    if server_thread:
        server_thread.stop()
        server_thread.join(timeout=0.45)
    # 确保子进程完全退出
    os._exit(0)


def toggle_autostart(icon, item):
    try:
        from setup_shortcuts import is_autostart_enabled, enable_autostart
        new_state = not is_autostart_enabled()
        enable_autostart(new_state)
    except Exception as e:
        print(f"切换开机自启动失败: {e}")


def get_autostart_state(item):
    try:
        from setup_shortcuts import is_autostart_enabled
        return is_autostart_enabled()
    except Exception:
        return False


def main():
    host = "127.0.0.1"
    port = int(os.environ.get("OMNI_PORT", "58000"))
    server_url = f"http://{host}:{port}"
    is_autostart = ("--autostart" in sys.argv or "--silent" in sys.argv)
    no_tray = ("--no-tray" in sys.argv)

    # 1. 多实例防重检测：如果端口已经被占用，说明后台服务已在运行
    if is_port_in_use(port):
        if not is_autostart and not no_tray and getattr(config, "enable_web_service", True):
            from engine.service_features import compatible_login_service, VERSION
            compatible = False
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(server_url + '/openapi.json', timeout=2) as response:
                    compatible = compatible_login_service(json.loads(response.read(1024*1024)))
            except Exception: pass
            if not compatible:
                if sys.platform == 'win32':
                    ctypes.windll.user32.MessageBoxW(None,
                        f'端口 {port} 上的服务尚未包含本次 Google 登录修复，或不是 OmniDownloader。\n请从旧版托盘正常退出后台服务，再启动 {VERSION}。\n未结束旧进程，原有下载和登录数据保持不变。',
                        'OmniDownloader：请先退出旧版服务', 0x30)
                return
            # 用户通过快捷方式启动：智能聚焦已有页面或拉起新页面
            smart_open_browser(force=False, host=host, port=port)
        # 已有实例常驻托盘守护，新进程无需重复创建托盘，安全彻底退出
        os._exit(0)

    # 2. 服务未运行，启动本地后端服务（提前注册退出回调，避免启动竞态）
    server_thread = ServerThread(host, port)
    omni_server.set_shutdown_handler(lambda: on_exit(None, None, server_thread))
    server_thread.start()

    # 等待服务就绪
    for _ in range(50):
        if is_port_in_use(port):
            break
        time.sleep(0.1)

    if no_tray:
        # 由 WinUI 3 桌面端托管系统托盘与生命周期，不在 Python 层创建重复托盘
        omni_server.set_shutdown_handler(lambda: on_exit(None, None, server_thread))
        while server_thread.is_alive():
            server_thread.join(0.5)
        return

    # 3. 冷启动时的浏览器打开逻辑
    if not is_autostart and getattr(config, "enable_web_service", True):
        smart_open_browser(force=False, host=host, port=port)

    # 4. 创建系统托盘图标
    icon_image = generate_tray_icon()
    menu_items = []
    if getattr(config, "enable_web_service", True):
        menu_items.append(item(f'🌐 打开网页版 (http://127.0.0.1:{port})', lambda icon, item: smart_open_browser(force=False, host=host, port=port), default=True))
    menu_items.extend([
        item('📂 打开下载文件夹', open_folder),
        pystray.Menu.SEPARATOR,
        item('❌ 退出后台服务', lambda icon, item: on_exit(icon, item, server_thread))
    ])

    tray_icon = pystray.Icon(
        name="OmniDownloader",
        icon=icon_image,
        title="OmniDownloader - 后台下载服务运行中",
        menu=tuple(menu_items)
    )
    omni_server.set_shutdown_handler(lambda: on_exit(tray_icon, None, server_thread))

    tray_icon.run()


if __name__ == "__main__":
    main()

