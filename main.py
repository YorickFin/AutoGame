# 打包为exe文件: pyinstaller main.spec -y

import logging
import webview
import pystray
import subprocess
from threading import Thread
from PIL import Image
from src.api import Api
from src.services import services
from src.utils import WebView2Checker, UtilsFile, UtilsUpdate, utils_path, ocr
from src.utils.window_metrics import enable_dpi_awareness, plan_window_size, dpi_info, work_area
from src.utils.window_frame import install_frame_styles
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
        self._planned_geometry = None
        self._frame_styles = None  # 需持有引用，避免 WNDPROC 回调被回收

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
        获取自适应窗口大小。

        以前是 `scale_factor = (screen_width - 1920) * (0.2 / 640)` 按屏幕分辨率反推，
        问题：跟"界面能不能放下"无关、完全不管系统缩放（125%/150%）、也不管工作区（任务栏）——
        小屏会顶出屏幕。现在照 DSH 桌面壳的做法：**固定逻辑尺寸 1280×820**，
        小屏按**工作区**夹到 90% 并居中（见 src/utils/window_metrics.py，纯函数可单测）。
        """
        pos_x, pos_y, win_width, win_height = plan_window_size()
        self._planned_geometry = (pos_x, pos_y, win_width, win_height)
        logger.info('窗口尺寸：工作区=%s → %dx%d @ (%d,%d)（DPI=%s）',
                    work_area(), win_width, win_height, pos_x, pos_y, dpi_info()[1])
        return win_width, win_height, pos_x, pos_y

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

        # 无边框窗口默认会被系统"忽略"：Win+左右无效、Win+↑ 最大化成整屏（盖住任务栏）。
        # 框架样式由项目自己在 shown 后补回（见 src/utils/window_frame.py），客户区与外观都不变。
        self.window = webview.create_window(
            title='AutoGame',
            url=index_path,
            width=win_width,
            height=win_height,
            x=pos_x,
            y=pos_y,
            frameless=True,
            easy_drag=False,
            js_api=self._api
        )
        services.window = self.window
        self.window.events.closed += self.on_window_closed
        # 窗口一显示就把吸附预览框建好：别等到第一次拖动才建（那样拖动会卡在建窗上）
        self.window.events.shown += self.on_window_shown

    def on_window_shown(self):
        """
        窗口显示事件：
          1) **补回框架样式** —— 让系统重新管理无边框窗口（Win+方向键 / 最大化夹到工作区），
             见 src/utils/window_frame.py；
          2) **校正尺寸** —— pywebview 的 frameless 窗口会比请求值小一圈
             （实测请求 1280×820 拿到 1264×781），建窗后按计划值再设一次；
          3) **预热吸附预览框**（机制见 src/utils/window_snap.py）。
        """
        if self._frame_styles is None:
            self._frame_styles = install_frame_styles(self.window)
        planned = getattr(self, '_planned_geometry', None)
        if planned:
            try:
                x, y, w, h = planned
                self._api.set_window_geometry(x, y, w, h)
                logger.info('窗口尺寸校正 → %dx%d @ (%d,%d)', w, h, x, y)
            except Exception as e:
                logger.error('窗口尺寸校正失败: %s', e)
        try:
            result = self._api.snap_preview_warmup()
            logger.info('吸附预览框预热：%s', result)
        except Exception as e:
            logger.error('吸附预览框预热失败: %s', e)

    def on_window_closed(self):
        """
        窗口关闭事件处理。
        """
        try:
            self._api.snap_preview_stop()
        except Exception as e:
            logger.error('关闭吸附预览框失败: %s', e)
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
    # 先声明 DPI 感知（Per-Monitor V2，Electron 同款）：高分屏文字清晰、跨显示器尺寸正确
    logger.info('DPI 感知：%s，当前缩放 %.2fx', enable_dpi_awareness(), dpi_info()[1])
    app = AutoGameApp()
    app.webview2_checker.check_and_prompt()
    app.run()
