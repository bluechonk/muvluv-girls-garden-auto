"""屏幕矩形截图，供外置 RPA 做画面核验与模板匹配。

用 GDI BitBlt 而非 PrintWindow：Unity 用 D3D 渲染，PrintWindow 常返回黑屏，
BitBlt 抓的是显示器最终合成结果，且与后续鼠标注入共用同一屏幕坐标系。
"""

from __future__ import annotations

import argparse
import ctypes
import struct
import sys
import zlib
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

SRCCOPY = 0x00CC0020
BI_RGB = 0
DIB_RGB_COLORS = 0
PW_RENDERFULLCONTENT = 0x00000002
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def set_dpi_awareness() -> None:
    try:
        user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
    except (AttributeError, OSError):
        pass


def _dib_to_rgb(mem_dc, bitmap, w: int, h: int) -> bytes:
    """从内存位图取出像素并转成自上而下的 RGB。"""
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    # 负高度表示自上而下存储，省一次翻转
    bmi.bmiHeader.biHeight = -h
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB

    buf = ctypes.create_string_buffer(w * h * 4)
    got = gdi32.GetDIBits(mem_dc, bitmap, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
    if got == 0:
        raise OSError(ctypes.get_last_error(), "GetDIBits failed")

    raw = buf.raw
    # 源是 BGRA，转成 RGB
    out = bytearray(w * h * 3)
    out[0::3] = raw[2::4]
    out[1::3] = raw[1::4]
    out[2::3] = raw[0::4]
    return bytes(out)


def grab_rgb(x: int, y: int, w: int, h: int) -> bytes:
    """抓取屏幕矩形，返回自上而下的 RGB 像素字节流。

    抓的是显示器最终合成结果，窗口被遮挡时会抓到遮挡物。
    需要无视遮挡时用 grab_client。
    """
    if w <= 0 or h <= 0:
        raise ValueError(f"无效尺寸 {w}x{h}")

    screen_dc = user32.GetDC(None)
    if not screen_dc:
        raise OSError(ctypes.get_last_error(), "GetDC failed")
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, w, h)
    old = gdi32.SelectObject(mem_dc, bitmap)
    try:
        if not gdi32.BitBlt(mem_dc, 0, 0, w, h, screen_dc, x, y, SRCCOPY):
            raise OSError(ctypes.get_last_error(), "BitBlt failed")
        return _dib_to_rgb(mem_dc, bitmap, w, h)
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(None, screen_dc)


def grab_client(hwnd: int, client_w: int, client_h: int, offset_x: int, offset_y: int) -> bytes:
    """用 PrintWindow 截取客户区，窗口被遮挡或不在前台也能拿到内容。

    实测（2026-12-05）：本游戏（Unity D3D12）对 PrintWindow 的 PW_RENDERFULLCONTENT
    响应良好，被记事本完全遮挡时仍返回 100% 有效画面；而 PrintWindow 抓的是整窗，
    因此要按客户区相对窗口左上角的偏移裁切。

    这条路径的意义是让自动化彻底不干扰用户：截图不需要激活窗口。
    """
    if client_w <= 0 or client_h <= 0:
        raise ValueError(f"无效尺寸 {client_w}x{client_h}")

    win_rect = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(win_rect))
    win_w = win_rect.right - win_rect.left
    win_h = win_rect.bottom - win_rect.top

    screen_dc = user32.GetDC(None)
    if not screen_dc:
        raise OSError(ctypes.get_last_error(), "GetDC failed")
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, win_w, win_h)
    old = gdi32.SelectObject(mem_dc, bitmap)
    try:
        if not user32.PrintWindow(wintypes.HWND(hwnd), mem_dc, PW_RENDERFULLCONTENT):
            raise OSError(ctypes.get_last_error(), "PrintWindow failed")
        full = _dib_to_rgb(mem_dc, bitmap, win_w, win_h)
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(None, screen_dc)

    # 从整窗截图裁出客户区
    stride = client_w * 3
    out = bytearray(client_w * client_h * 3)
    for row in range(client_h):
        sy = row + offset_y
        if sy < 0 or sy >= win_h:
            continue
        src = (sy * win_w + offset_x) * 3
        dst = row * stride
        out[dst : dst + stride] = full[src : src + stride]
    return bytes(out)


def write_png(path: str, w: int, h: int, rgb: bytes) -> None:
    """写最小 PNG，避免引入 Pillow 依赖。"""
    raw = bytearray()
    stride = w * 3
    for row in range(h):
        raw.append(0)  # 每行过滤类型 None
        raw += rgb[row * stride : (row + 1) * stride]

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="抓取屏幕矩形并保存 PNG")
    parser.add_argument("--x", type=int, required=True)
    parser.add_argument("--y", type=int, required=True)
    parser.add_argument("--w", type=int, required=True)
    parser.add_argument("--h", type=int, required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    set_dpi_awareness()
    rgb = grab_rgb(args.x, args.y, args.w, args.h)
    write_png(args.out, args.w, args.h, rgb)
    print(f"saved {args.out} {args.w}x{args.h} at ({args.x},{args.y})", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
