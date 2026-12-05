"""坐标换算与输入注入。

坐标体系分三层，任何点位只在最内层描述一次，其余层由换算得到：
1. 归一化坐标 (nx, ny)，取值 0..1，相对客户区左上角。这是唯一该写进配置的坐标系，
   窗口缩放、移动、换分辨率都不影响它。
2. 客户区像素 (cx, cy)，等于 nx * client_width 等。
3. 屏幕像素 (sx, sy)，等于客户区原点 + 客户区像素，注入 API 只认这一层。

游戏按 16:9 渲染（实测客户区 1303x733 = 1.7776），窗口被拉伸到非 16:9 时画面会加黑边，
归一化坐标仍能命中 UI，因为 UI 是随画面等比缩放的。若窗口比例偏离 16:9 过多，
可用 letterbox 修正，这里先给出检测而不强改，避免猜错渲染模式。
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from dataclasses import dataclass

user32 = ctypes.WinDLL("user32", use_last_error=True)

# 期望画面比例，用于判断是否需要黑边修正
DESIGN_ASPECT = 16 / 9

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_MOVE = 0x0001

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


@dataclass(frozen=True)
class ClientRect:
    """客户区在屏幕上的位置与尺寸，单位物理像素。"""

    x: int
    y: int
    width: int
    height: int

    @property
    def aspect(self) -> float:
        return self.width / self.height if self.height else 0.0

    @property
    def needs_letterbox(self) -> bool:
        """画面比例与 16:9 偏差超过 2% 时视为可能加黑边。"""
        return abs(self.aspect - DESIGN_ASPECT) / DESIGN_ASPECT > 0.02

    def to_screen(self, nx: float, ny: float) -> tuple[int, int]:
        """归一化坐标转屏幕像素坐标。"""
        if not 0.0 <= nx <= 1.0 or not 0.0 <= ny <= 1.0:
            raise ValueError(f"归一化坐标越界: ({nx}, {ny})")
        sx = self.x + round(nx * (self.width - 1))
        sy = self.y + round(ny * (self.height - 1))
        return sx, sy

    def to_client(self, nx: float, ny: float) -> tuple[int, int]:
        """归一化坐标转客户区内部像素坐标（左上角为 0,0）。"""
        return round(nx * (self.width - 1)), round(ny * (self.height - 1))

    def from_screen(self, sx: int, sy: int) -> tuple[float, float]:
        """屏幕坐标反算归一化坐标，用于把人工点击位置沉淀成配置。"""
        nx = (sx - self.x) / (self.width - 1)
        ny = (sy - self.y) / (self.height - 1)
        return round(nx, 6), round(ny, 6)


def _send_inputs(inputs: list[INPUT]) -> None:
    n = len(inputs)
    arr = (INPUT * n)(*inputs)
    sent = user32.SendInput(n, arr, ctypes.sizeof(INPUT))
    if sent != n:
        raise OSError(ctypes.get_last_error(), f"SendInput 仅发送 {sent}/{n}")


def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, None)
    return INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=mi))


def _virtual_screen() -> tuple[int, int, int, int]:
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return vx, vy, vw, vh


def move_to(sx: int, sy: int) -> None:
    """绝对移动鼠标。

    SendInput 的绝对坐标是按 0..65535 归一化到虚拟桌面的，不是像素，
    这一步换算漏了就会出现「点偏到屏幕另一头」的经典问题。
    """
    vx, vy, vw, vh = _virtual_screen()
    if vw <= 1 or vh <= 1:
        raise OSError("虚拟桌面尺寸异常")
    nx = round((sx - vx) * 65535 / (vw - 1))
    ny = round((sy - vy) * 65535 / (vh - 1))
    _send_inputs([_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, nx, ny)])


def click(sx: int, sy: int, button: str = "left", delay: float = 0.02) -> None:
    """移动到目标点后按下抬起。会移动真实光标。"""
    move_to(sx, sy)
    down, up = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }[button]
    _send_inputs([_mouse_input(down)])
    if delay > 0:
        time.sleep(delay)
    _send_inputs([_mouse_input(up)])


def click_norm(rect: ClientRect, nx: float, ny: float, button: str = "left") -> tuple[int, int]:
    """按归一化坐标点击，返回实际点击的屏幕坐标。会移动真实光标。"""
    sx, sy = rect.to_screen(nx, ny)
    click(sx, sy, button)
    return sx, sy


def get_cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


class UserActivityGuard:
    """检测用户是否正在使用鼠标，用于自动操作时避让。

    原理：定期采样光标位置。位置在变说明用户在用鼠标，
    此时点击会与用户操作互相干扰，应暂停。
    """

    def __init__(self, sample_window: float = 0.35, threshold_px: int = 3):
        self.sample_window = sample_window
        self.threshold_px = threshold_px
        self._last = get_cursor_pos()
        self._last_time = time.perf_counter()

    def user_is_active(self) -> bool:
        """最近 sample_window 秒内光标位移超过阈值则判定用户在用鼠标。"""
        now = time.perf_counter()
        cur = get_cursor_pos()
        if now - self._last_time < self.sample_window:
            return False
        dx = abs(cur[0] - self._last[0])
        dy = abs(cur[1] - self._last[1])
        self._last = cur
        self._last_time = now
        return dx > self.threshold_px or dy > self.threshold_px

    def wait_until_idle(self, timeout: float = 10.0, poll: float = 0.2) -> bool:
        """等到用户停止动鼠标，超时返回 False。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.user_is_active():
                return True
            time.sleep(poll)
        return False


def click_preserving_cursor(
    sx: int,
    sy: int,
    button: str = "left",
    hold: float = 0.02,
    restore_delay: float = 0.0,
) -> tuple[int, int]:
    """点击后立即把光标还原到原位置，用户感知不到鼠标被抢。

    为什么不直接后台点击：实测本游戏（Unity Input System，Raw Input 后端）
    对 PostMessage 的 WM_LBUTTONDOWN 完全不响应，即使窗口在前台；
    InjectTouchInput 在这台无触摸硬件的机器上报 ERROR_INVALID_PARAMETER(87)。
    所以只剩 SendInput 一条路，用「点完立刻还原」来达成不抢鼠标。

    实测（2026-12-05）整个点击+还原耗时约 33ms，还原后 GetCursorPos 与原位置完全一致。

    restore_delay 留给调用方在点击后等待画面响应再还原；默认 0 表示立刻还原，
    因为游戏处理点击是异步的，不需要光标停留在原地。
    """
    origin = get_cursor_pos()
    if restore_delay > 0:
        move_to(sx, sy)
        down, up = {
            "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
            "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        }[button]
        _send_inputs([_mouse_input(down)])
        time.sleep(hold)
        _send_inputs([_mouse_input(up)])
        time.sleep(restore_delay)
        move_to(*origin)
        return origin

    # 移动、按下、抬起、还原合并成一次 SendInput，让系统在同一个输入批次内处理，
    # 进一步压缩光标离开原位的时间窗口。
    vx, vy, vw, vh = _virtual_screen()
    if vw <= 1 or vh <= 1:
        raise OSError("虚拟桌面尺寸异常")
    tnx = round((sx - vx) * 65535 / (vw - 1))
    tny = round((sy - vy) * 65535 / (vh - 1))
    onx = round((origin[0] - vx) * 65535 / (vw - 1))
    ony = round((origin[1] - vy) * 65535 / (vh - 1))

    down, up = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }[button]

    _send_inputs(
        [
            _mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, tnx, tny),
            _mouse_input(down),
            _mouse_input(up),
            _mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, onx, ony),
        ]
    )
    return origin


def click_norm_preserving_cursor(
    rect: ClientRect,
    nx: float,
    ny: float,
    button: str = "left",
    restore_delay: float = 0.0,
    hwnd: int = 0,
) -> tuple[int, int]:
    """按归一化坐标点击并还原光标，返回实际点击的屏幕坐标。

    传了 hwnd 就借前台点一下再归还。必须借：Unity New Input System 走
    Raw Input，只认前台窗口，后台收到的 SendInput 会被丢弃。
    而且比这更糟——点击非前台窗口本身就会让 Windows 激活它，
    所以不显式归还的话，每次点击都把游戏留在前台，用户就感觉「一直在抢鼠标」。
    实测不归还时游戏连续占住前台 43 秒。

    游戏本来就在前台时 borrow_foreground 什么都不做，零开销。
    """
    sx, sy = rect.to_screen(nx, ny)
    if hwnd:
        from mlgg.core.window import borrow_foreground

        with borrow_foreground(hwnd):
            click_preserving_cursor(sx, sy, button, restore_delay=restore_delay)
    else:
        click_preserving_cursor(sx, sy, button, restore_delay=restore_delay)
    return sx, sy
