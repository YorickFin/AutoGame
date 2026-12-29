# -*- coding: utf-8 -*-
"""窗口贴边吸附的**屏幕级预览框** + 吸附区域计算。

为什么需要它：pywebview 的 `frameless=True` 把 `WS_CAPTION` 去掉了，系统那套"拖到屏幕边上自动吸附"
就不会触发；而 WebView2 的内容是**子窗口**、盖满客户区，真实的命中测试由子窗口回答（HTCLIENT），
顶层窗口的 `WM_NCHITTEST` 根本轮不到。所以拖动、吸附判定、预览框都得自己来：

  · 拖动与吸附判定：交给前端（`frontend/src/App.vue` 里 startWindowDrag），
    因为它拿得到 mousemove/mouseup 的屏幕坐标；
  · **预览框**：必须是"屏幕级"的独立小窗口 —— 网页里的 `position:fixed` div 只能画在自己窗口内，
    而吸附目标常在窗口外，坐标系也不同（客户区 vs 屏幕），画出来必然对不上。

本模块提供两件事：
  1. `SnapPreview` —— 分层 + 点击穿透 + 置顶 + 不抢焦点的无边框小窗口，自己一条消息线程；
  2. `snap_rect` / `zone_at` —— 与前端一致的吸附几何（后端也能算，便于单测与兜底）。

⚠ 重要教训：**绝对不要改 `ctypes.windll.user32` 上函数的 argtypes/restype** ——
`windll` 是全进程共享的函数表，改了会把 pywebview 自己的 `window.move()/resize()`（内部也用
`SetWindowPos`）一起弄坏，窗口会"既不能移动也不能拉伸"。这里一律用自己独立的 WinDLL 实例。

直接用解释器跑本文件可看到吸附几何的自测：

    python src/utils/window_snap.py
"""
import ctypes
import threading
import time

U32 = ctypes.WinDLL("user32", use_last_error=True)
G32 = ctypes.WinDLL("gdi32", use_last_error=True)
K32 = ctypes.WinDLL("kernel32", use_last_error=True)

# 与前端保持一致的触发距离 / 颜色
SNAP_TRIGGER = 12
PREVIEW_FILL = 0x00FF8D4C          # BGR：#4C8DFF（界面主色）
PREVIEW_ALPHA = 90                 # 0~255

WM_NCHITTEST = 0x0084
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_APP_SHOW = 0x8001
WM_APP_HIDE = 0x8002
HTTRANSPARENT = -1
HWND_TOPMOST = -1
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
LWA_ALPHA = 0x00000002
SWP_SHOWWINDOW = 0x0040
SWP_NOACTIVATE = 0x0010
SW_HIDE = 0


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def work_area():
    """工作区（不含任务栏）→ (l, t, r, b)；失败返回 (0,0,1920,1080)"""
    try:
        r = RECT()
        if U32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
            return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        pass
    return (0, 0, 1920, 1080)


def zone_at(x, y, wa=None, trigger=SNAP_TRIGGER):
    """光标在哪个吸附区：left/right/max/tl/tr/bl/br，不在边缘返回 None。纯函数。"""
    l, t, r, b = wa or work_area()
    left = x <= l + trigger
    right = x >= r - 1 - trigger
    top = y <= t + trigger
    bottom = y >= b - 1 - trigger
    if top and left:
        return "tl"
    if top and right:
        return "tr"
    if bottom and left:
        return "bl"
    if bottom and right:
        return "br"
    if top:
        return "max"
    if left:
        return "left"
    if right:
        return "right"
    return None


def snap_rect(zone, wa=None):
    """吸附区的目标矩形 (x, y, w, h)。纯函数。"""
    if not zone:
        return None
    l, t, r, b = wa or work_area()
    w, h = r - l, b - t
    hw, hh = w // 2, h // 2
    table = {
        "left": (l, t, hw, h),
        "right": (l + w - hw, t, hw, h),
        "max": (l, t, w, h),
        "tl": (l, t, hw, hh),
        "tr": (l + w - hw, t, hw, hh),
        "bl": (l, b - hh, hw, hh),
        "br": (l + w - hw, b - hh, hw, hh),
    }
    return table.get(zone)


class SnapPreview:
    """屏幕级吸附预览框（分层 + 点击穿透 + 置顶 + 不抢焦点），自己一条消息线程。"""

    CLASS_NAME = "AutoGameSnapPreview"
    WINDOW_TITLE = "autogame-snap-preview"

    def __init__(self, log=None):
        self.hwnd = None
        self.thread = None
        self.ready = threading.Event()
        self.pending = None
        self._proc = None
        self._log = log

    # ---------- 日志 ----------
    def _say(self, msg):
        if not self._log:
            return
        try:
            with open(self._log, "a", encoding="utf-8") as f:
                f.write("%s  [snap-preview] %s\n" % (time.strftime("%H:%M:%S"), msg))
        except OSError:
            pass

    # ---------- 生命周期 ----------
    def start(self):
        """建好窗口（幂等）。**建议在窗口 shown 时就调用**：别等到第一次拖动 —— 那样拖动会卡在建窗上。"""
        if self.thread and self.thread.is_alive():
            return self.hwnd
        self.thread = threading.Thread(target=self._run, name="snap-preview", daemon=True)
        self.thread.start()
        self.ready.wait(3)
        return self.hwnd

    def show(self, x, y, w, h):
        self.start()
        if not self.hwnd:
            return False
        if not U32.IsWindow(ctypes.c_void_p(self.hwnd)):
            self._say("show 失败：窗口已失效（消息循环退出了？）")
            self.hwnd, self.thread = None, None
            return False
        self.pending = (int(x), int(y), int(w), int(h))
        U32.PostMessageW(ctypes.c_void_p(self.hwnd), WM_APP_SHOW, 0, 0)
        return True

    def hide(self):
        if self.hwnd:
            U32.PostMessageW(ctypes.c_void_p(self.hwnd), WM_APP_HIDE, 0, 0)
        return True

    def stop(self):
        if self.hwnd:
            U32.PostMessageW(ctypes.c_void_p(self.hwnd), WM_CLOSE, 0, 0)
        return True

    # ---------- 线程体 ----------
    def _run(self):
        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", ctypes.c_uint), ("lpfnWndProc", ctypes.c_void_p),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", ctypes.c_void_p), ("hIcon", ctypes.c_void_p),
                        ("hCursor", ctypes.c_void_p), ("hbrBackground", ctypes.c_void_p),
                        ("lpszMenuName", ctypes.c_wchar_p), ("lpszClassName", ctypes.c_wchar_p)]

        class MSG(ctypes.Structure):
            # x64 上 MSG 是 48 字节（末尾还有 lPrivate）：少写字段会让 GetMessageW 越界写，
            # 线程会莫名其妙死掉、窗口跟着消失（踩过）
            _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint),
                        ("wParam", ctypes.c_ulonglong), ("lParam", ctypes.c_longlong),
                        ("time", ctypes.c_ulong), ("pt_x", ctypes.c_long), ("pt_y", ctypes.c_long),
                        ("lPrivate", ctypes.c_ulong)]

        proc_type = ctypes.WINFUNCTYPE(ctypes.c_longlong, ctypes.c_void_p, ctypes.c_uint,
                                       ctypes.c_ulonglong, ctypes.c_longlong)

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_NCHITTEST:
                return HTTRANSPARENT            # 预览框不参与命中测试（鼠标穿透）
            if msg == WM_APP_SHOW:
                r = self.pending
                if r:
                    U32.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(HWND_TOPMOST),
                                     int(r[0]), int(r[1]), int(r[2]), int(r[3]),
                                     SWP_NOACTIVATE | SWP_SHOWWINDOW)
                return 0
            if msg == WM_APP_HIDE:
                U32.ShowWindow(ctypes.c_void_p(hwnd), SW_HIDE)
                return 0
            if msg == WM_CLOSE:
                U32.DestroyWindow(ctypes.c_void_p(hwnd))
                return 0
            if msg == WM_DESTROY:
                U32.PostQuitMessage(0)
                return 0
            return U32.DefWindowProcW(ctypes.c_void_p(hwnd), msg, wparam, lparam)

        try:
            self._proc = proc_type(wndproc)      # 必须持引用，否则回调被回收
            # 类型必须写全：这些函数的返回值是**指针宽度**，ctypes 默认 c_int 会截断 → 静默失败
            K32.GetModuleHandleW.restype = ctypes.c_void_p
            K32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
            G32.CreateSolidBrush.restype = ctypes.c_void_p
            G32.CreateSolidBrush.argtypes = [ctypes.c_uint32]
            U32.RegisterClassW.restype = ctypes.c_uint16
            U32.RegisterClassW.argtypes = [ctypes.c_void_p]
            U32.CreateWindowExW.restype = ctypes.c_void_p
            U32.CreateWindowExW.argtypes = [ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                            ctypes.c_uint32, ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
            U32.DefWindowProcW.restype = ctypes.c_longlong
            U32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_ulonglong,
                                           ctypes.c_longlong]
            U32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            U32.GetMessageW.restype = ctypes.c_int
            U32.GetMessageW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]

            wc = WNDCLASSW()
            wc.lpfnWndProc = ctypes.cast(self._proc, ctypes.c_void_p)
            wc.hInstance = K32.GetModuleHandleW(None)
            wc.hbrBackground = G32.CreateSolidBrush(PREVIEW_FILL)
            wc.lpszClassName = self.CLASS_NAME
            atom = U32.RegisterClassW(ctypes.byref(wc))
            self.hwnd = U32.CreateWindowExW(
                WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
                self.CLASS_NAME, self.WINDOW_TITLE, 0x80000000,     # WS_POPUP
                -2000, -2000, 10, 10, None, None, wc.hInstance, None)
            if self.hwnd:
                U32.SetWindowTextW(ctypes.c_void_p(self.hwnd), self.WINDOW_TITLE)
                U32.SetLayeredWindowAttributes(ctypes.c_void_p(self.hwnd), 0, PREVIEW_ALPHA, LWA_ALPHA)
                self._say("预览框窗口已创建 hwnd=%s（atom=%s）" % (self.hwnd, atom))
            else:
                self._say("预览框窗口创建失败：atom=%s err=%s" % (atom, K32.GetLastError()))
        except Exception as e:
            self._say("创建预览框异常：%s: %s" % (type(e).__name__, e))
            self.hwnd = None
        self.ready.set()

        msg = MSG()
        while True:
            ret = U32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                self._say("消息循环退出：GetMessage=%s err=%s" % (ret, K32.GetLastError()))
                break
            U32.TranslateMessage(ctypes.byref(msg))
            U32.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    import sys
    try:                                    # 控制台是 GBK 时，✓ 这类字符会让 print 直接抛异常
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    wa = work_area()
    print("工作区 = %s" % (wa,))
    print("\n吸附几何自测：")
    for zone in ("left", "right", "max", "tl", "tr", "bl", "br"):
        print("  %-6s → %s" % (zone, snap_rect(zone, wa)))
    l, t, r, b = wa
    print("\n命中判定自测：")
    cases = [(l, (t + b) // 2, "left"), (r - 1, (t + b) // 2, "right"),
             ((l + r) // 2, t, "max"), (l, t, "tl"), (r - 1, t, "tr"),
             (l, b - 1, "bl"), (r - 1, b - 1, "br"),
             ((l + r) // 2, (t + b) // 2, None)]
    ok = True
    for x, y, want in cases:
        got = zone_at(x, y, wa)
        good = got == want
        ok = ok and good
        print("  (%d,%d) → %-6s 期望 %-6s %s" % (x, y, got, want, "✓" if good else "✗"))
    print("\n预览框窗口：")
    pv = SnapPreview()
    hwnd = pv.start()
    print("  创建 %s；显示左半屏 1 秒后隐藏" % ("成功 hwnd=%s" % hwnd if hwnd else "失败"))
    if hwnd:
        pv.show(*snap_rect("left", wa))
        time.sleep(1.0)
        pv.hide()
        time.sleep(0.3)
        pv.stop()
    print("\n结论：%s" % ("✓ 几何与判定全部符合预期" if ok else "✗ 有不符项"))
