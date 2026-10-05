# -*- coding: utf-8 -*-
"""窗口尺寸与 DPI 适配 —— 照 DSH 桌面壳的做法重写。

原来 AutoGame 用
    scale_factor = (screen_width - 1920) * (0.2 / 640)
    scale_w = 1.8 + scale_factor ...
这种"按屏幕分辨率反推窗口大小"的公式，问题有三个：
  1. 1080p 上算出 ~1200×675，2K/4K 上越算越小或越大，跟"界面能不能放下"没关系；
  2. 完全没考虑**系统缩放**（125%/150%）—— 高分屏上窗口逻辑尺寸没变，但物理像素变了；
  3. 没考虑**工作区**（任务栏），1366×768 的小本子上窗口会顶到任务栏或超出屏幕。

DSH 的做法（从它的 Electron 主进程 lib/main.js 的 createWindow 读出来的）：
  1. **固定逻辑尺寸 1280×820、最小 520×600**，不按屏幕分辨率反推窗口大小；
  2. **不 setZoomFactor** —— 不同分辨率/系统缩放的视觉一致性交给**系统 DPI 缩放**
     （前提：进程声明 PerMonitorV2 感知，它由 Electron 自动完成）；
  3. 界面自适应靠 CSS 断点 + 字号变量（与 Python 侧无关）。

本模块在 DSH 基础上加两条（都是"分辨率自适应"该有的）：
  · **小屏夹紧**：窗口不超过工作区的 90%，然后**居中到工作区**；
  · AutoGame 界面比 DSH 密（侧栏 + 编辑器），最小尺寸放宽到 900×640。

全是纯函数 + 少量一次性 Win32 调用，**不依赖 webview**，可直接单测：

    python src/utils/window_metrics.py          # 打印各种分辨率下的尺寸计划 + 当前 DPI
"""
import ctypes

# --- 与 DSH 对齐的常量 ---
DEFAULT_W, DEFAULT_H = 1280, 820        # DSH createWindow 的 width/height
DSH_MIN_W, DSH_MIN_H = 520, 600         # DSH 的 minWidth/minHeight（AutoGame 更密，见下）
MIN_W, MIN_H = 900, 640                 # AutoGame 自己的最小尺寸
WORK_AREA_RATIO = 0.9                   # 小屏时最多占工作区 90%

# --- 界面缩放（整页等比，由 main.py 注入到前端；与 DSH 的 --text-scale-factor 同思路）---
UI_BASE_W, UI_BASE_H = 1280, 800        # 前端按这个逻辑尺寸设计
UI_SCALE_MIN, UI_SCALE_MAX = 0.8, 1.5   # 缩放上下限，别把界面缩到看不清 / 放到溢出

SPI_GETWORKAREA = 0x0030


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def work_area():
    """主显示器工作区（不含任务栏），返回 (l, t, r, b)；拿不到返回 None"""
    try:
        r = RECT()
        if ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0):
            return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        pass
    return None


def plan_window_size(want_w=DEFAULT_W, want_h=DEFAULT_H, wa=None):
    """算出最终的 (x, y, w, h)：固定逻辑尺寸 → 小屏按工作区夹紧 → 居中。

    纯函数：wa 传 (l, t, r, b)，None 时自己去问系统。
    全程用**逻辑像素**：物理像素交给系统 DPI 缩放，不要在这里乘缩放比（乘了就是双份缩放）。
    """
    l, t, r, b = wa or work_area() or (0, 0, 1920, 1080)
    avail_w, avail_h = max(1, r - l), max(1, b - t)
    w = min(int(want_w), int(avail_w * WORK_AREA_RATIO))
    h = min(int(want_h), int(avail_h * WORK_AREA_RATIO))
    w = max(w, MIN_W)
    h = max(h, MIN_H)
    w, h = min(w, avail_w), min(h, avail_h)     # 工作区比最小尺寸还小时，至少别超出屏幕
    x = l + max(0, (avail_w - w) // 2)
    y = t + max(0, (avail_h - h) // 2)
    return x, y, w, h


def enable_dpi_awareness():
    """把本进程声明成 Per-Monitor V2（Electron 也是这么干的）。

    作用：高分屏文字不糊、跨显示器拖动时尺寸/位置正确。
    pywebview 自己可能已经设过，重复设置无害（失败就退到下一档）。
    返回实际生效的档位名，便于写日志核实。
    """
    try:                                              # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "PerMonitorV2"
    except Exception:
        pass
    try:                                              # PROCESS_PER_MONITOR_DPI_AWARE = 2
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return "PerMonitor"
    except Exception:
        pass
    try:
        if ctypes.windll.user32.SetProcessDPIAware():
            return "System"
    except Exception:
        pass
    return "none"


def dpi_info(hwnd=None):
    """当前 DPI 与缩放比（日志用：150% 缩放 → dpi=144、scale=1.5）"""
    try:
        if hwnd:
            dpi = int(ctypes.windll.user32.GetDpiForWindow(ctypes.c_void_p(hwnd)))
        else:
            hdc = ctypes.windll.user32.GetDC(0)
            dpi = int(ctypes.windll.gdi32.GetDeviceCaps(hdc, 88))    # LOGPIXELSX
            ctypes.windll.user32.ReleaseDC(0, hdc)
        return dpi, round(dpi / 96.0, 3)
    except Exception:
        return 96, 1.0


def ui_scale_for(width, height, base_w=UI_BASE_W, base_h=UI_BASE_H):
    """按窗口逻辑尺寸算界面缩放比（整页等比，夹在 UI_SCALE_MIN/MAX 之间）。纯函数。"""
    if not width or not height:
        return 1.0
    s = min(float(width) / base_w, float(height) / base_h)
    return round(min(max(s, UI_SCALE_MIN), UI_SCALE_MAX), 3)


if __name__ == "__main__":
    print("DPI 感知：%s   当前 DPI=%d（缩放 %.2fx）" % (enable_dpi_awareness(), *dpi_info()))
    print("当前工作区：%s" % (work_area(),))
    print()
    print("%-34s %-14s %s" % ("场景", "想要", "实际（位置 + 尺寸）"))
    for name, wa in [("1366x768  工作区（小本）", (0, 0, 1366, 728)),
                     ("1920x1080 工作区", (0, 0, 1920, 1040)),
                     ("2560x1440 工作区", (0, 0, 2560, 1400)),
                     ("3840x2160 工作区（4K）", (0, 0, 3840, 2120)),
                     ("副屏 1280x720 @ (1920,0)", (1920, 0, 3200, 680)),
                     ("极小 800x600", (0, 0, 800, 560))]:
        x, y, w, h = plan_window_size(DEFAULT_W, DEFAULT_H, wa)
        print("%-34s %-14s %dx%d @ (%d,%d)   界面缩放 %.2fx"
              % (name, "%dx%d" % (DEFAULT_W, DEFAULT_H), w, h, x, y, ui_scale_for(w, h)))
