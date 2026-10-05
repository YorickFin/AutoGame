# -*- coding: utf-8 -*-
"""窗口尺寸与 DPI 适配 —— 照 DSH 桌面壳的做法。

原来用 `scale_factor = (screen_width - 1920) * (0.2 / 640)` 按屏幕分辨率反推窗口大小，问题：
  1. 跟"界面能不能放下"无关；2. 完全不管系统缩放（125%/150%）；3. 不管工作区（任务栏），小屏会顶出去。

DSH 的做法（从它的 Electron 主进程 `lib/main.js` 的 `createWindow` 读出来的）：
  **固定逻辑尺寸 1280×820、最小 520×600，不 setZoomFactor** —— 不同分辨率/缩放的清晰度交给系统 DPI 缩放。
本模块在它基础上补两条：小屏按**工作区**夹到 90% 并居中；AutoGame 界面更密，最小放宽到 900×640。

纯函数 + 少量一次性 Win32 调用，不依赖 webview，可直接跑：

    python src/utils/window_metrics.py
"""
import ctypes

# 自己独立的 WinDLL 实例（**不要改 ctypes.windll.* 上函数的原型**：那是全进程共享的，
# 改了会把 pywebview 自己的 window.move()/resize() 一起弄坏 —— 见 window_snap.py 的说明）
U32 = ctypes.WinDLL("user32", use_last_error=True)
G32 = ctypes.WinDLL("gdi32", use_last_error=True)
SHCORE = ctypes.WinDLL("shcore", use_last_error=True)

DEFAULT_W, DEFAULT_H = 1280, 820        # 与 DSH createWindow 一致
MIN_W, MIN_H = 900, 640                 # AutoGame 界面比 DSH 密，最小放宽
WORK_AREA_RATIO = 0.9

UI_BASE_W, UI_BASE_H = 1280, 800        # 前端按这个逻辑尺寸设计
UI_SCALE_MIN, UI_SCALE_MAX = 0.8, 1.5

SPI_GETWORKAREA = 0x0030


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def work_area():
    """主显示器工作区（不含任务栏）→ (l, t, r, b)；拿不到返回 None"""
    try:
        r = RECT()
        if U32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0):
            return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        pass
    return None


def plan_window_size(want_w=DEFAULT_W, want_h=DEFAULT_H, wa=None):
    """算出 (x, y, w, h)：固定逻辑尺寸 → 小屏按工作区夹紧 → 居中。纯函数，可单测。"""
    l, t, r, b = wa or work_area() or (0, 0, 1920, 1080)
    avail_w, avail_h = max(1, r - l), max(1, b - t)
    w = min(int(want_w), int(avail_w * WORK_AREA_RATIO))
    h = min(int(want_h), int(avail_h * WORK_AREA_RATIO))
    w, h = max(w, MIN_W), max(h, MIN_H)
    w, h = min(w, avail_w), min(h, avail_h)
    x = l + max(0, (avail_w - w) // 2)
    y = t + max(0, (avail_h - h) // 2)
    return x, y, w, h


def enable_dpi_awareness():
    """声明 Per-Monitor V2（Electron 同款）：高分屏文字清晰、跨显示器拖动尺寸正确。返回生效档位名。"""
    try:
        if U32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "PerMonitorV2"
    except Exception:
        pass
    try:
        if SHCORE.SetProcessDpiAwareness(2) == 0:
            return "PerMonitor"
    except Exception:
        pass
    try:
        if U32.SetProcessDPIAware():
            return "System"
    except Exception:
        pass
    return "none"


def dpi_info(hwnd=None):
    """当前 DPI 与缩放比（日志用：150% → dpi=144、scale=1.5）"""
    try:
        if hwnd:
            dpi = int(U32.GetDpiForWindow(ctypes.c_void_p(hwnd)))
        else:
            hdc = U32.GetDC(0)
            dpi = int(G32.GetDeviceCaps(hdc, 88))       # LOGPIXELSX
            U32.ReleaseDC(0, hdc)
        return dpi, round(dpi / 96.0, 3)
    except Exception:
        return 96, 1.0


def ui_scale_for(width, height, base_w=UI_BASE_W, base_h=UI_BASE_H):
    """按窗口逻辑尺寸算界面缩放比（夹在上下限内）。纯函数。"""
    if not width or not height:
        return 1.0
    s = min(float(width) / base_w, float(height) / base_h)
    return round(min(max(s, UI_SCALE_MIN), UI_SCALE_MAX), 3)


if __name__ == "__main__":
    print("DPI 感知：%s   当前 DPI=%d（缩放 %.2fx）" % (enable_dpi_awareness(), *dpi_info()))
    print("当前工作区：%s\n" % (work_area(),))
    print("%-32s %-12s %s" % ("场景", "想要", "实际（位置 + 尺寸）"))
    for name, wa in [("1366x768 工作区（小本）", (0, 0, 1366, 728)),
                     ("1920x1080 工作区", (0, 0, 1920, 1040)),
                     ("2560x1440 工作区", (0, 0, 2560, 1400)),
                     ("3840x2160 工作区（4K）", (0, 0, 3840, 2120)),
                     ("副屏 1280x720 @ (1920,0)", (1920, 0, 3200, 680))]:
        x, y, w, h = plan_window_size(DEFAULT_W, DEFAULT_H, wa)
        print("%-32s %-12s %dx%d @ (%d,%d)   界面缩放 %.2fx"
              % (name, "%dx%d" % (DEFAULT_W, DEFAULT_H), w, h, x, y, ui_scale_for(w, h)))
