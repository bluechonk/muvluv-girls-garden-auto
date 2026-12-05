"""定位游戏窗口并计算几何信息。

设计要点：
- 必须先声明 Per-Monitor DPI 感知，否则高 DPI 缩放下 API 返回的是虚拟化坐标，
  后续注入鼠标会整体偏移。这个调用必须早于任何窗口 API。
- 同时给出三种矩形：window（含不可见边框）、frame（DWM 实际可见外框）、
  client（客户区，即游戏真正绘制区域）。所有取点一律以 client 为基准。
- 只用 ctypes，不引入第三方依赖，避免给辅助工具增加打包负担。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import sys
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import asdict, dataclass, field

# 默认进程名，可用 --exe 覆盖
DEFAULT_EXE = "muv_luv_girlsgarden_cl.exe"

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
except OSError:  # 极老系统没有 DWM，退化为只用 GetWindowRect
    dwmapi = None

# DWM 扩展边框：排除窗口阴影等不可见区域，得到肉眼看到的真实外框
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def set_dpi_awareness() -> str:
    """声明 DPI 感知，返回实际生效的模式名。"""
    # V2 优先，其次旧接口，最后交给系统决定
    try:
        if user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return "per-monitor-v2"
    except (AttributeError, OSError):
        pass
    try:
        shcore = ctypes.WinDLL("shcore")
        if shcore.SetProcessDpiAwareness(2) == 0:  # 枚举值 2 即逐显示器 DPI 感知
            return "per-monitor"
    except (AttributeError, OSError):
        pass
    return "system-or-none"


def find_pids(exe_name: str) -> list[int]:
    """按进程可执行文件名查找 PID，不区分大小写。"""
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE or not snap:
        raise OSError(ctypes.get_last_error(), "CreateToolhelp32Snapshot failed")

    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    target = exe_name.lower()
    pids: list[int] = []
    try:
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == target:
                pids.append(int(entry.th32ProcessID))
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return pids


def _rect_dict(r: RECT) -> dict:
    return {
        "left": r.left,
        "top": r.top,
        "right": r.right,
        "bottom": r.bottom,
        "width": r.right - r.left,
        "height": r.bottom - r.top,
    }


def _window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


@dataclass
class WindowGeometry:
    pid: int
    hwnd: int
    title: str
    class_name: str
    visible: bool
    minimized: bool
    foreground: bool
    window: dict = field(default_factory=dict)
    frame: dict = field(default_factory=dict)
    client_local: dict = field(default_factory=dict)
    client_origin: dict = field(default_factory=dict)
    client: dict = field(default_factory=dict)
    monitor: dict = field(default_factory=dict)
    dpi: int = 0
    scale: float = 1.0


def get_geometry(hwnd: int, pid: int) -> WindowGeometry:
    window = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(window))

    frame = RECT()
    got_frame = False
    if dwmapi is not None:
        # 返回非 0 表示失败（如窗口未启用 DWM 合成），此时 frame 退回 window
        hr = dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.byref(frame),
            ctypes.sizeof(frame),
        )
        got_frame = hr == 0
    if not got_frame:
        frame = RECT(window.left, window.top, window.right, window.bottom)

    # 客户区：原点恒为 (0,0)，尺寸即游戏绘制区域
    client_local = RECT()
    user32.GetClientRect(hwnd, ctypes.byref(client_local))

    origin = POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(origin))

    client_screen = RECT(
        origin.x,
        origin.y,
        origin.x + client_local.right,
        origin.y + client_local.bottom,
    )

    monitor = MONITORINFO()
    monitor.cbSize = ctypes.sizeof(MONITORINFO)
    hmon = user32.MonitorFromWindow(wintypes.HWND(hwnd), 2)  # 2 = MONITOR_DEFAULTTONEAREST
    mon_dict: dict = {}
    if hmon and user32.GetMonitorInfoW(hmon, ctypes.byref(monitor)):
        mon_dict = {
            "rect": _rect_dict(monitor.rcMonitor),
            "work_rect": _rect_dict(monitor.rcWork),
            "primary": bool(monitor.dwFlags & 1),
        }

    try:
        dpi = int(user32.GetDpiForWindow(wintypes.HWND(hwnd)))
    except (AttributeError, OSError):
        dpi = 96

    return WindowGeometry(
        pid=pid,
        hwnd=int(hwnd),
        title=_window_title(hwnd),
        class_name=_window_class(hwnd),
        visible=bool(user32.IsWindowVisible(hwnd)),
        minimized=bool(user32.IsIconic(hwnd)),
        foreground=user32.GetForegroundWindow() == hwnd,
        window=_rect_dict(window),
        frame=_rect_dict(frame),
        client_local={
            "width": client_local.right,
            "height": client_local.bottom,
        },
        client_origin={"x": origin.x, "y": origin.y},
        client=_rect_dict(client_screen),
        monitor=mon_dict,
        dpi=dpi,
        scale=round(dpi / 96.0, 3),
    )


def enum_windows(pids: list[int]) -> list[WindowGeometry]:
    """枚举属于指定进程的所有顶层窗口。"""
    targets = set(pids)
    found: list[WindowGeometry] = []

    def callback(hwnd, _lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in targets:
            found.append(get_geometry(hwnd, int(pid.value)))
        return True

    user32.EnumWindows(WNDENUMPROC(callback), 0)
    return found


def pick_game_window(windows: list[WindowGeometry]) -> WindowGeometry | None:
    """从候选窗口里挑游戏主窗口。

    Unity 常附带零尺寸的隐藏窗口，因此优先可见、有标题、客户区非零，再按面积取最大。
    """
    candidates = [w for w in windows if w.visible and w.client_local["width"] > 0 and w.client_local["height"] > 0]
    if not candidates:
        return None
    candidates.sort(
        key=lambda w: (
            bool(w.title),
            w.client_local["width"] * w.client_local["height"],
        ),
        reverse=True,
    )
    return candidates[0]


def activate(hwnd: int) -> None:
    """把窗口提到前台。

    直接 SetForegroundWindow 常被系统前台锁拦截，先做一次 AttachThreadInput
    把当前线程与目标线程的输入队列并起来，再调用才稳定生效。
    """
    target_thread = user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), None)
    current_thread = kernel32.GetCurrentThreadId()
    attached = False
    if target_thread and target_thread != current_thread:
        attached = bool(user32.AttachThreadInput(current_thread, target_thread, True))
    try:
        if user32.IsIconic(wintypes.HWND(hwnd)):
            user32.ShowWindow(wintypes.HWND(hwnd), 9)  # 9 = SW_RESTORE
        user32.SetForegroundWindow(wintypes.HWND(hwnd))
        user32.BringWindowToTop(wintypes.HWND(hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(current_thread, target_thread, False)


def foreground_hwnd() -> int:
    """当前前台窗口句柄，无前台时返回 0。"""
    return int(user32.GetForegroundWindow() or 0)


@contextmanager
def borrow_foreground(hwnd: int):
    """临时把 hwnd 提到前台，退出时把焦点还给原来那个窗口。

    为什么需要它：Unity New Input System 走 Raw Input，只认前台窗口，
    后台窗口收到的 SendInput 会被直接丢弃。所以「点击生效」和「不抢焦点」
    天生冲突——光标位置可以点完还原，输入焦点还原不了。

    折中办法是把前台借过来用一下马上还：整个过程几十毫秒，用户既不会
    看到窗口跳动，也不会丢失正在输入的焦点。游戏本来就在前台时不做任何事。

    归还前再确认一次前台仍是游戏：期间用户可能已经自己切走了，
    硬抢回来反而更扰民。
    """
    previous = foreground_hwnd()
    if previous == hwnd:
        yield False
        return
    activate(hwnd)
    try:
        yield True
    finally:
        if previous and foreground_hwnd() == hwnd:
            activate(previous)


def format_report(geo: WindowGeometry, dpi_mode: str) -> str:
    c = geo.client
    w = geo.window
    lines = [
        "游戏窗口",
        f"  PID          {geo.pid}",
        f"  HWND         0x{geo.hwnd:08X}",
        f"  标题         {geo.title or '(无)'}",
        f"  窗口类       {geo.class_name}",
        f"  DPI 模式     {dpi_mode}  窗口 DPI {geo.dpi}  缩放 {geo.scale}x",
        f"  前台/最小化  {geo.foreground} / {geo.minimized}",
        "",
        "几何（屏幕物理像素）",
        f"  窗口矩形     ({w['left']}, {w['top']}) - ({w['right']}, {w['bottom']})  {w['width']}x{w['height']}",
        f"  可见外框     ({geo.frame['left']}, {geo.frame['top']}) - ({geo.frame['right']}, {geo.frame['bottom']})  {geo.frame['width']}x{geo.frame['height']}",
        f"  客户区原点   ({geo.client_origin['x']}, {geo.client_origin['y']})",
        f"  客户区尺寸   {c['width']}x{c['height']}",
        f"  客户区矩形   ({c['left']}, {c['top']}) - ({c['right']}, {c['bottom']})",
        "",
        "边框",
        f"  左边框       {geo.client_origin['x'] - w['left']}",
        f"  上边框       {geo.client_origin['y'] - w['top']}",
        f"  右/下边框    {w['right'] - c['right']} / {w['bottom'] - c['bottom']}",
    ]
    if geo.monitor:
        m = geo.monitor
        lines += [
            "",
            "显示器",
            f"  分辨率       {m['rect']['width']}x{m['rect']['height']}",
            f"  工作区       {m['work_rect']['width']}x{m['work_rect']['height']}",
            f"  主显示器     {m['primary']}",
        ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="定位游戏窗口并计算几何")
    parser.add_argument("--exe", default=DEFAULT_EXE, help=f"进程名，默认 {DEFAULT_EXE}")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--all", action="store_true", help="列出该进程的全部窗口")
    parser.add_argument("--activate", action="store_true", help="把窗口提到前台后再输出")
    args = parser.parse_args(argv)

    dpi_mode = set_dpi_awareness()

    pids = find_pids(args.exe)
    if not pids:
        print(f"process {args.exe} not found, game may not be running.", file=sys.stderr)
        return 1

    windows = enum_windows(pids)
    if not windows:
        print(f"process {pids} exists but no top-level window.", file=sys.stderr)
        return 1

    if args.all:
        payload = {
            "dpi_mode": dpi_mode,
            "pids": pids,
            "windows": [asdict(w) for w in windows],
        }
    else:
        geo = pick_game_window(windows)
        if geo is None:
            print("no visible game window found.", file=sys.stderr)
            return 1
        if args.activate:
            activate(geo.hwnd)
            geo = get_geometry(geo.hwnd, geo.pid)
        payload = {"dpi_mode": dpi_mode, "pids": pids, "window": asdict(geo)}
        if not args.json:
            print(format_report(geo, dpi_mode))
            return 0

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for w in windows:
            print(format_report(w, dpi_mode))
            print("-" * 50)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
