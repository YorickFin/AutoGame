# -*- coding: utf-8 -*-
"""真实鼠标测 AutoGame 的窗口行为：移动 / 边缘拉伸 / 贴边吸附 / 吸附预览框。

用法：
    <AutoGame venv python> check_window_native.py [窗口标题] [预览框类名]
默认：窗口标题 AutoGame，预览框类名 AutoGameSnapPreview
（另一个宿主「球球领土战争 · 流水线」用 DSHPipeSnapPreview，见 Game_Pipeline_Skill 里的同名工具。）

会短暂移动真实鼠标（测完归位），并会把窗口先提到最前 —— 否则合成点击会落到别的窗口上。
"""
import ctypes
import ctypes.wintypes as wt
import sys
import time

u = ctypes.windll.user32
k = ctypes.windll.kernel32
u.FindWindowW.restype = ctypes.c_void_p
u.GetForegroundWindow.restype = ctypes.c_void_p
u.WindowFromPoint.restype = ctypes.c_void_p
LD, LU = 0x0002, 0x0004
TITLE = sys.argv[1] if len(sys.argv) > 1 else "AutoGame"
PREVIEW_CLASS = sys.argv[2] if len(sys.argv) > 2 else "AutoGameSnapPreview"
HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
SWP = 0x0004 | 0x0010 | 0x0040


class R(ctypes.Structure):
    _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]


def rect(h):
    r = R()
    u.GetWindowRect(ctypes.c_void_p(h), ctypes.byref(r))
    return (r.l, r.t, r.r, r.b)


def size(h):
    l, t, r, b = rect(h)
    return (r - l, b - t, l, t)


def wa():
    r = R()
    u.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
    return (r.l, r.t, r.r, r.b)


def front(h, x=640, y=290, w=1280, hh=820):
    """把窗口提到最前并**保持置顶**（检查期间不摘），否则别的窗口（如 DSH）会盖住它、
    合成点击就落到别人身上 —— 实测踩过：以为窗口行为坏了，其实是点击打到了前台另一个窗口。

    另外 SetForegroundWindow 从后台进程直接调用会被前台锁忽略，要用 AttachThreadInput
    把自己的线程挂到当前前台线程上再调用。
    """
    tid_fg = u.GetWindowThreadProcessId(u.GetForegroundWindow(), None)
    tid_me = k.GetCurrentThreadId()
    attached = False
    if tid_fg and tid_fg != tid_me:
        attached = bool(u.AttachThreadInput(tid_me, tid_fg, True))
    u.SetWindowPos(ctypes.c_void_p(h), ctypes.c_void_p(HWND_TOPMOST), x, y, w, hh, SWP)
    u.BringWindowToTop(ctypes.c_void_p(h))
    u.SetForegroundWindow(ctypes.c_void_p(h))
    if attached:
        u.AttachThreadInput(tid_me, tid_fg, False)
    time.sleep(0.5)


def unstick(h, x, y, w, hh):
    """检查结束：摘掉置顶，把窗口放回原处。"""
    u.SetWindowPos(ctypes.c_void_p(h), ctypes.c_void_p(HWND_NOTOPMOST), x, y, w, hh, SWP)
    time.sleep(0.2)


def glide(x0, y0, x1, y1, steps=26, delay=0.012):
    for i in range(1, steps + 1):
        u.SetCursorPos(int(x0 + (x1 - x0) * i / steps), int(y0 + (y1 - y0) * i / steps))
        time.sleep(delay)
    u.SetCursorPos(int(x1), int(y1))


def preview_rect():
    ph = u.FindWindowW(PREVIEW_CLASS, None) or u.FindWindowW(None, "autogame-snap-preview")
    if not ph:
        return None, False
    l, t, r, b = rect(ph)
    return (r - l, b - t, l, t), bool(u.IsWindowVisible(ctypes.c_void_p(ph)))


def main():
    h = u.FindWindowW(None, TITLE)
    if not h:
        print("✗ 没找到窗口：%s" % TITLE)
        return 2
    W = wa()
    cur = wt.POINT()
    u.GetCursorPos(ctypes.byref(cur))
    res = {}
    try:
        return run_cases(h, W, cur, res)
    finally:
        # 无论成功失败都摘掉置顶，别把窗口留在"永远最前"的状态
        try:
            w, hh, x, y = size(h)
            unstick(h, x, y, w, hh)
            u.SetCursorPos(cur.x, cur.y)
        except Exception:
            pass


def run_cases(h, W, cur, res):

    # ---- 1) 拖动窗口（不贴边）----
    front(h)
    w0, h0, x0, y0 = size(h)
    u.SetCursorPos(x0 + w0 // 2, y0 + 12)
    time.sleep(0.25)
    u.mouse_event(LD, 0, 0, 0, 0)
    time.sleep(0.2)
    glide(x0 + w0 // 2, y0 + 12, x0 + w0 // 2 - 220, y0 + 12 + 90)
    time.sleep(0.25)
    u.mouse_event(LU, 0, 0, 0, 0)
    time.sleep(0.7)
    w1, h1, x1, y1 = size(h)
    moved = abs(x1 - (x0 - 220)) <= 6 and abs(y1 - (y0 + 90)) <= 6 and (w1, h1) == (w0, h0)
    res["窗口移动"] = moved
    print("  1) 移动：%s → %s   %s" % ((w0, h0, x0, y0), (w1, h1, x1, y1), "✓" if moved else "✗"))

    # ---- 2) 拉右边缘 +140 ----
    front(h)
    w2, h2, x2, y2 = size(h)
    my = y2 + h2 // 2
    u.SetCursorPos(x2 + w2 - 3, my)
    time.sleep(0.3)
    u.mouse_event(LD, 0, 0, 0, 0)
    time.sleep(0.2)
    glide(x2 + w2 - 3, my, x2 + w2 - 3 + 140, my)
    time.sleep(0.25)
    u.mouse_event(LU, 0, 0, 0, 0)
    time.sleep(0.7)
    w3, h3, x3, y3 = size(h)
    resized = (w3 - w2 > 100) and (abs(h3 - h2) <= 4)
    res["边缘拉伸"] = resized
    print("  2) 拉伸：宽 %d → %d（高 %d → %d）   %s" % (w2, w3, h2, h3, "✓" if resized else "✗"))

    # ---- 3) 拖到左边缘：预览框 == 左半屏，松手后窗口 == 同一矩形 ----
    front(h)
    w4, h4, x4, y4 = size(h)
    u.SetCursorPos(x4 + w4 // 2, y4 + 12)
    time.sleep(0.25)
    u.mouse_event(LD, 0, 0, 0, 0)
    time.sleep(0.2)
    glide(x4 + w4 // 2, y4 + 12, W[0], (W[1] + W[3]) // 2)
    time.sleep(0.55)
    pv, vis = preview_rect()
    u.mouse_event(LU, 0, 0, 0, 0)
    time.sleep(0.9)
    after = size(h)
    pv2, vis2 = preview_rect()
    hw, hh = (W[2] - W[0]) // 2, W[3] - W[1]
    want = (hw, hh, W[0], W[1])
    ok_pv = pv is not None and vis and all(abs(pv[i] - want[i]) <= 2 for i in range(4))
    ok_after = all(abs(after[i] - want[i]) <= 2 for i in range(4))
    ok_hide = not vis2
    res["预览框一致"] = ok_pv
    res["贴边吸附"] = ok_after
    res["预览框收起"] = ok_hide
    print("  3) 贴左边缘：预览框=%s 可见=%s，期望=%s  %s" % (pv, vis, want, "✓" if ok_pv else "✗"))
    print("     松手后窗口=%s  %s；预览框已收起=%s %s"
          % (after, "✓" if ok_after else "✗", ok_hide, "✓" if ok_hide else "✗"))

    print("\n=== 小结 ===")
    for k, v in res.items():
        print("  %-12s %s" % (k, "✓" if v else "✗"))
    return 0 if all(res.values()) else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main())
