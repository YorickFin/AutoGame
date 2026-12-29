"""给 frameless 窗口补回系统框架样式（从 pywebview 本地 fork 的 FrameStyles 迁入项目）。

为什么需要：pywebview 的 `frameless=True` 去掉了 `WS_CAPTION`/`WS_THICKFRAME`，系统就不再管理这个窗口：
`Win+方向键` 无效、没有贴边吸附、`Win+↑` 不能最大化、没有系统菜单。官方 pywebview 没有对应开关，
所以项目自己在窗口显示后对 hwnd 安装：

  · 重新加上 `WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU`；
  · `WM_NCCALCSIZE` 返回 0：非客户区保持零尺寸，不画系统边框/标题栏，客户区与外观都不变；
  · `WM_GETMINMAXINFO` 把最大化矩形夹到当前显示器的工作区（否则不可见的边框厚度会让最大化
    窗口比工作区大一圈，盖住任务栏）。

注意事项（踩过的坑）：
  · 窗口过程要在改样式之前子类化，否则 `SWP_FRAMECHANGED` 触发的 `WM_NCCALCSIZE` 还是旧过程处理，
    会画出 7px 系统边框；
  · 必须保留 WNDPROC 回调引用（`self._proc`），否则被 Python 回收后窗口过程悬空会崩；
  · 用独立的 `ctypes.WinDLL` 实例设置函数原型 —— 不要改 `ctypes.windll` 的共享函数表，
    那会把 pywebview 自己的 `window.move()/resize()`（内部也用 `SetWindowPos`）一起弄坏。
"""
import ctypes
import ctypes.wintypes as wintypes
import logging
import sys

logger = logging.getLogger(__name__)

_GWL_STYLE = -16
_GWLP_WNDPROC = -4
_WM_NCCALCSIZE = 0x0083
_WM_GETMINMAXINFO = 0x0024
_WS_THICKFRAME = 0x00040000
_WS_MINIMIZEBOX = 0x00020000
_WS_MAXIMIZEBOX = 0x00010000
_WS_SYSMENU = 0x00080000
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_FRAMECHANGED = 0x0020
_MONITOR_DEFAULTTONEAREST = 2

# frameless 窗口缺少的框架样式。WS_THICKFRAME 让系统重新管理窗口（Win+方向键、吸附、最大化、还原），
# 另外两个让它出现在任务栏窗口菜单里并带系统菜单。
FRAME_STYLES = _WS_THICKFRAME | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX | _WS_SYSMENU


def with_frame_styles(style: int) -> int:
    """返回补上框架样式后的窗口 style（幂等：已经有的样式不会重复加）。"""
    return int(style) | FRAME_STYLES


class _MINMAXINFO(ctypes.Structure):
    _fields_ = [
        ('ptReserved', wintypes.POINT),
        ('ptMaxSize', wintypes.POINT),
        ('ptMaxPosition', wintypes.POINT),
        ('ptMinTrackSize', wintypes.POINT),
        ('ptMaxTrackSize', wintypes.POINT),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD),
        ('rcMonitor', wintypes.RECT),
        ('rcWork', wintypes.RECT),
        ('dwFlags', wintypes.DWORD),
    ]


class FrameStyles:
    """给 frameless 窗口补回框架样式，但不画边框（机制见模块说明）。"""

    def __init__(self, hwnd: int) -> None:
        self.hwnd = ctypes.c_void_p(int(hwnd))
        self.installed = False
        self._user32 = None
        self._proc = None  # 保活 WNDPROC 回调；被回收会导致进程崩溃
        self._old_proc = None
        self._old_style = None

    def install(self) -> bool:
        """子类化窗口过程并补上框架样式；失败返回 False。"""
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        self._user32 = user32

        try:
            user32.SetWindowLongPtrW.restype = ctypes.c_void_p
            user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            user32.CallWindowProcW.restype = ctypes.c_longlong
            user32.CallWindowProcW.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint,
                ctypes.c_ulonglong,
                ctypes.c_longlong,
            ]
            user32.SetWindowPos.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
            ]
            user32.MonitorFromWindow.restype = ctypes.c_void_p
            user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

            proc_type = ctypes.WINFUNCTYPE(
                ctypes.c_longlong,
                ctypes.c_void_p,
                ctypes.c_uint,
                ctypes.c_ulonglong,
                ctypes.c_longlong,
            )
            self._proc = proc_type(self._wndproc)
            self._old_proc = user32.SetWindowLongPtrW(
                self.hwnd, _GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p)
            )
            if not self._old_proc:
                self._proc = None
                return False

            self._old_style = user32.GetWindowLongW(self.hwnd, _GWL_STYLE)
            wanted = with_frame_styles(self._old_style)
            if wanted != self._old_style:
                user32.SetWindowLongW(self.hwnd, _GWL_STYLE, wanted)
                user32.SetWindowPos(
                    self.hwnd,
                    None,
                    0,
                    0,
                    0,
                    0,
                    _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_FRAMECHANGED,
                )
            self.installed = True
            return True
        except Exception as e:
            logger.warning('给 hwnd=0x%x 安装 FrameStyles 失败: %s', self.hwnd.value or 0, e)
            # 已经子类化过就必须先换回旧窗口过程，否则释放回调引用后窗口过程悬空会崩溃
            if self._old_proc:
                try:
                    self._user32.SetWindowLongPtrW(self.hwnd, _GWLP_WNDPROC, self._old_proc)
                except Exception:
                    pass
            self._proc = None
            return False

    def uninstall(self) -> None:
        """还原原来的窗口过程与样式。"""
        if not self.installed or self._user32 is None:
            return
        try:
            self._user32.SetWindowLongPtrW(self.hwnd, _GWLP_WNDPROC, self._old_proc)
            if self._old_style is not None:
                self._user32.SetWindowLongW(self.hwnd, _GWL_STYLE, self._old_style)
                self._user32.SetWindowPos(
                    self.hwnd,
                    None,
                    0,
                    0,
                    0,
                    0,
                    _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_FRAMECHANGED,
                )
        finally:
            self._proc = None
            self.installed = False

    def _wndproc(self, hwnd, message, wparam, lparam):
        if message == _WM_NCCALCSIZE and wparam:
            return 0  # 非客户区零尺寸：客户区之外什么都不画

        if message == _WM_GETMINMAXINFO:
            # 先让默认过程填完其它字段，再把最大化矩形夹到当前显示器的工作区
            result = self._user32.CallWindowProcW(self._old_proc, hwnd, message, wparam, lparam)
            try:
                info = ctypes.cast(ctypes.c_void_p(lparam), ctypes.POINTER(_MINMAXINFO)).contents
                monitor = self._user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
                monitor_info = _MONITORINFO()
                monitor_info.cbSize = ctypes.sizeof(_MONITORINFO)
                if self._user32.GetMonitorInfoW(monitor, ctypes.byref(monitor_info)):
                    work = monitor_info.rcWork
                    info.ptMaxPosition.x, info.ptMaxPosition.y = work.left, work.top
                    info.ptMaxSize.x, info.ptMaxSize.y = (
                        work.right - work.left,
                        work.bottom - work.top,
                    )
            except Exception as e:
                logger.warning('限制 hwnd=0x%x 最大化尺寸失败: %s', hwnd, e)
            return result

        return self._user32.CallWindowProcW(self._old_proc, hwnd, message, wparam, lparam)


def hwnd_of(window):
    """取 pywebview Window 的顶层 hwnd；取不到返回 None。"""
    try:
        native = getattr(window, 'native', None)
        handle = getattr(native, 'Handle', None)
        if handle is not None:
            return int(handle.ToInt64())
    except Exception:
        pass
    try:
        title = getattr(window, 'title', None)
        if title:
            user32 = ctypes.WinDLL('user32', use_last_error=True)
            user32.FindWindowW.restype = ctypes.c_void_p
            user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
            return user32.FindWindowW(None, title) or None
    except Exception:
        pass
    return None


def install_frame_styles(window):
    """给 pywebview 的 frameless 窗口安装 FrameStyles。

    返回 FrameStyles 实例（调用方需要持有引用，避免被回收）或 None（非 Windows / 取不到句柄 / 安装失败）。
    """
    if sys.platform != 'win32':
        return None
    hwnd = hwnd_of(window)
    if not hwnd:
        logger.warning('未取到窗口句柄，跳过 FrameStyles 安装')
        return None
    styles = FrameStyles(hwnd)
    if not styles.install():
        logger.warning('FrameStyles 安装失败（hwnd=0x%x）', hwnd)
        return None
    logger.info('FrameStyles 已安装（hwnd=0x%x）', hwnd)
    return styles
