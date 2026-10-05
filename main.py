# 打包为exe文件: pyinstaller main.spec -y

import logging
import time

import webview
import pystray
import subprocess
from threading import Thread
from PIL import Image
from src.api import Api
from src.services import services
from src.utils import WebView2Checker, UtilsFile, UtilsUpdate, utils_path, ocr
from src.utils.window_metrics import (
    DEFAULT_H,
    DEFAULT_W,
    MIN_H,
    MIN_W,
    dpi_info,
    enable_dpi_awareness,
    plan_window_size,
    ui_scale_for,
    work_area,
)
from src.macro import Macro
from src.key_mapping import KeyMapping
from src.scrcpy import ScrcpyManager, WsStreamServer


logger = logging.getLogger(__name__)


class AutoGameApp:
    def __init__(self):
        services.utils_path = utils_path
        services.ocr = ocr
        services.utils_file = UtilsFile()
        services.ws_stream_server = WsStreamServer()
        services.scrcpy_manager = ScrcpyManager()
        services.api = Api()
        services.macro = Macro()
        services.key_mapping = KeyMapping()

        self.webview2_checker = WebView2Checker()

        # 初始化更新模块：提取内嵌的 update.exe / update.json
        self.utils_update = UtilsUpdate()
        self.utils_update.extract_bundled_files()

        self.debug = True
        self.window = None
        self.tray = None

    @property
    def _utils_path(self):
        return services.utils_path

    @property
    def _api(self):
        return services.api

    @property
    def _macro(self):
        return services.macro

    def _get_adaptive_window_size(self):
        """
        窗口初始尺寸与位置。

        改自 DSH 桌面壳的做法（原实现按屏幕分辨率反推尺寸，高分屏/小屏都不稳，见
        src/utils/window_metrics.py 开头的说明）：
          · 固定**逻辑**尺寸 1280×820（DSH 就是 1280×820 / 最小 520×600），不随分辨率反推；
          · 小屏按**工作区**（不含任务栏）夹到 90%，然后居中；
          · 物理像素的放大缩小交给**系统 DPI 缩放**（进程已声明 PerMonitorV2），这里不乘缩放比。
        """
        want_w, want_h = DEFAULT_W, DEFAULT_H
        cfg = {}
        try:
            cfg = self._utils_file.load_config_file() or {}
        except Exception:
            cfg = {}
        # 允许配置里覆盖默认尺寸（"窗口尺寸": "1440x900"）
        size = str(cfg.get('windowSize') or '').lower().replace('*', 'x')
        if 'x' in size:
            try:
                want_w, want_h = [int(v) for v in size.split('x', 1)]
            except Exception:
                want_w, want_h = DEFAULT_W, DEFAULT_H

        x, y, w, h = plan_window_size(want_w, want_h)
        logger.info('窗口尺寸计划：想要 %dx%d → 实际 %dx%d @ (%d,%d)；工作区 %s；DPI %s'
                    % (want_w, want_h, w, h, x, y, work_area(), dpi_info()))
        return w, h, x, y

    def _get_index_path(self):
        """
        获取HTML文件的路径，先检查打包环境的路径，若不存在则返回开发环境的路径。
        """
        # 检查打包环境的路径
        if self._utils_path.is_frozen():
            index_path = self._utils_path.index_html_path
            if index_path.exists():
                self.debug = False
                return str(index_path)
        # 开发环境
        self.debug = True
        return 'http://localhost:5173'

    def _create_window(self):
        """
        创建主窗口。
        """
        win_width, win_height, pos_x, pos_y = self._get_adaptive_window_size()
        index_path = self._get_index_path()

        self.window = webview.create_window(
            title='AutoGame',
            url=index_path,
            width=win_width,
            height=win_height,
            x=pos_x,
            y=pos_y,
            min_size=(MIN_W, MIN_H),
            frameless=True,
            easy_drag=False,
            js_api=self._api
        )
        services.window = self.window
        self.window.events.closed += self.on_window_closed
        # 尺寸变化 → 推一次界面缩放（前端不用改：直接注入 documentElement.style.zoom）
        try:
            self.window.events.resized += self.on_window_resized
        except Exception as e:            # 老版本 pywebview 没有这个事件也不影响启动
            logger.warning('注册 resized 事件失败（不影响使用）：%s', e)
        self._ui_scale_cfg = self._load_ui_scale_cfg()
        self._last_ui_scale_at = 0.0
        self._last_ui_scale = None
        self._apply_ui_scale(force=True)

    # ---------- 界面缩放（把 DSH 的"字号变量"思路用在现成前端上：注入整页 zoom，零前端改动）----------
    def _load_ui_scale_cfg(self):
        """配置项：windowZoom（'auto' 或 0.8~1.5 的数字）、windowZoomOnResize（默认 True）"""
        try:
            cfg = self._utils_file.load_config_file() or {}
        except Exception:
            cfg = {}
        return {'mode': cfg.get('windowZoom', 'auto'), 'on_resize': bool(cfg.get('windowZoomOnResize', True))}

    def _apply_ui_scale(self, force=False):
        """按当前窗口尺寸注入界面缩放。

        为什么用 zoom 而不是改前端：AutoGame 前端是 Vue + Vite 构建产物，
        改字号要重新 build；而 zoom 是 Chromium 真正的布局缩放（不是 transform 拉伸），
        文字依然清晰，一行 evaluate_js 就能生效。
        """
        cfg = getattr(self, '_ui_scale_cfg', None) or {'mode': 'auto', 'on_resize': True}
        if not self.window or cfg.get('mode') in (None, 'off'):
            return
        mode = cfg['mode']
        if mode == 'auto':
            try:
                w, h = int(self.window.width), int(self.window.height)
            except Exception:
                return
            scale = ui_scale_for(w, h)
        else:
            try:
                scale = min(max(float(mode), 0.8), 1.5)
            except Exception:
                scale = 1.0
        if not force and scale == self._last_ui_scale:
            return
        self._last_ui_scale = scale
        js = ("(function(){var s=%s;"
              "document.documentElement.style.zoom=(Math.abs(s-1)<0.005)?'':String(s);"
              "})()" % scale)
        try:
            self.window.evaluate_js(js)
            logger.debug('界面缩放 %.3f 已应用', scale)
        except Exception as e:
            logger.debug('应用界面缩放失败：%s', e)

    def on_window_resized(self, *args, **kwargs):
        """拖边缘时会被高频调用 —— 这里做 60ms 节流，避免把 evaluate_js 刷爆。"""
        cfg = getattr(self, '_ui_scale_cfg', None) or {'on_resize': True}
        if not cfg.get('on_resize', True):
            return
        now = time.monotonic()
        if now - getattr(self, '_last_ui_scale_at', 0.0) < 0.06:
            return
        self._last_ui_scale_at = now
        self._apply_ui_scale()

    def on_window_closed(self):
        """
        窗口关闭事件处理。
        """
        if self.tray:
            self.tray.visible = False
            self.tray.stop()
        if self._macro:
            self._macro.restore_mouse_icon()
            self._macro.stop()
        logger.info('应用已关闭')

    def show_window(self):
        """
        显示主窗口。
        """
        if self.window:
            self.window.show()

    def exit_app(self):
        """
        退出应用。
        """
        if self.window:
            self.window.destroy()
        if self.tray:
            self.tray.visible = False
            self.tray.stop()
        if self._macro:
            self._macro.restore_mouse_icon()
            self._macro.stop()
        subprocess.Popen(
            "taskkill /f /im adb.exe",
            shell=True,
            creationflags=subprocess.CREATE_NO_WINDOW
        )

        # 退出时触发更新解压覆盖
        if hasattr(self, 'utils_update'):
            self.utils_update.apply_on_exit()

    def _create_tray(self):
        """
        创建系统托盘图标。
        """
        icon_path = self._utils_path.logo_tray_path
        image = Image.open(icon_path)

        def on_tray_click(icon, item):
            self.show_window()

        menu = pystray.Menu(
            pystray.MenuItem('显示主界面', on_tray_click, default=True),
            pystray.MenuItem('退出', self.exit_app)
        )

        self.tray = pystray.Icon('AutoGame', image, 'AutoGame', menu)

    def run_tray(self):
        """
        运行系统托盘图标。
        """
        self._create_tray()
        self.tray.run()

    def run(self):
        """
        运行应用。
        """
        self._create_window()
        Thread(target=self.run_tray).start()
        Thread(target=self._macro.start).start()

        # 后台线程检查版本更新
        self.utils_update.start_update_check()

        webview.start(debug=self.debug)


if __name__ == '__main__':
    # 先声明 DPI 感知（PerMonitorV2，Electron 也是这么干的），再建窗口：
    # 高分屏文字才清晰、跨显示器拖动尺寸才对。必须在 webview.start() 之前调用。
    logger.info('DPI 感知：%s；DPI=%s', enable_dpi_awareness(), dpi_info())
    app = AutoGameApp()
    app.webview2_checker.check_and_prompt()
    app.run()
