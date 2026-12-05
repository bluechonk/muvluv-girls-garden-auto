"""画面元素检测：按颜色连通域定位按钮与图标。

为什么不直接用模板匹配：按钮背景是渐变，且文字会随语言变化（简中/繁中/英/日），
模板匹配对文字渲染差异敏感。按钮的品红底色在四种语言下都一致，按底色分割更稳。

阈值是针对当前游戏主题（buildid 26966939）实测校准的，游戏改版后需重新校准。
"""

from __future__ import annotations

from dataclasses import dataclass

import mlgg.core.input
import mlgg.core.capture


@dataclass(frozen=True)
class Blob:
    """一个连通域的外接矩形与统计。"""

    x0: int
    y0: int
    x1: int
    y1: int
    pixels: int
    fill: float

    @property
    def width(self) -> int:
        return self.x1 - self.x0 + 1

    @property
    def height(self) -> int:
        return self.y1 - self.y0 + 1

    @property
    def center(self) -> tuple[int, int]:
        return (self.x0 + self.x1) // 2, (self.y0 + self.y1) // 2

    def to_norm(self, rect: mlgg.core.input.ClientRect) -> dict:
        """转成归一化坐标，写入配置用的形式。"""
        cx, cy = self.center
        w, h = rect.width - 1, rect.height - 1
        return {
            "center_norm": (round(cx / w, 4), round(cy / h, 4)),
            "box_norm": (
                round(self.x0 / w, 4),
                round(self.y0 / h, 4),
                round(self.x1 / w, 4),
                round(self.y1 / h, 4),
            ),
            "center_screen": (rect.x + cx, rect.y + cy),
            "size": (self.width, self.height),
        }


class Frame:
    """一帧客户区画面，提供按像素取色。"""

    def __init__(self, width: int, height: int, rgb: bytes):
        self.width = width
        self.height = height
        self._rgb = rgb

    @classmethod
    def grab(cls, rect: mlgg.core.input.ClientRect) -> "Frame":
        """从屏幕抓客户区。窗口被遮挡时会抓到遮挡物。"""
        rgb = mlgg.core.capture.grab_rgb(rect.x, rect.y, rect.width, rect.height)
        return cls(rect.width, rect.height, rgb)

    @classmethod
    def grab_window(cls, rect: mlgg.core.input.ClientRect, hwnd: int, offset: tuple[int, int]) -> "Frame":
        """用 PrintWindow 抓客户区，窗口被遮挡或不在前台也能拿到内容。

        offset 是客户区左上角相对窗口左上角的偏移，即边框尺寸。
        """
        rgb = mlgg.core.capture.grab_client(hwnd, rect.width, rect.height, offset[0], offset[1])
        return cls(rect.width, rect.height, rgb)

    def pixel(self, x: int, y: int) -> tuple[int, int, int]:
        i = (y * self.width + x) * 3
        return self._rgb[i], self._rgb[i + 1], self._rgb[i + 2]


def magenta_button(r: int, g: int, b: int) -> bool:
    """品红按钮底色判定。

    红高、绿低、蓝居中偏上，且红绿差大以排除橙色（闪电图标）与白色（文字）。
    """
    return r > 180 and g < 120 and 80 < b < 220 and (r - g) > 110


def find_blobs(
    frame: Frame,
    predicate,
    roi: tuple[float, float, float, float] | None = None,
    min_pixels: int = 500,
) -> list[Blob]:
    """在 ROI 内做四邻域连通域分割，按像素数降序返回。

    roi 用归一化比例 (x0, y0, x1, y1) 描述，默认全画面。
    过滤掉小于 min_pixels 的噪点。
    """
    W, H = frame.width, frame.height
    if roi is None:
        xa, ya, xb, yb = 0, 0, W - 1, H - 1
    else:
        # roi 的右/下边界常写成 1.0，换算后正好越界一格，必须钳制
        xa = max(0, min(int(roi[0] * W), W - 1))
        ya = max(0, min(int(roi[1] * H), H - 1))
        xb = max(0, min(int(roi[2] * W), W - 1))
        yb = max(0, min(int(roi[3] * H), H - 1))

    mask = bytearray(W * H)
    for y in range(ya, yb + 1):
        base = y * W
        for x in range(xa, xb + 1):
            if predicate(*frame.pixel(x, y)):
                mask[base + x] = 1

    visited = bytearray(W * H)
    blobs: list[Blob] = []
    for y in range(ya, yb + 1):
        for x in range(xa, xb + 1):
            if not mask[y * W + x] or visited[y * W + x]:
                continue
            stack = [(x, y)]
            visited[y * W + x] = 1
            x0 = x1 = x
            y0 = y1 = y
            n = 0
            while stack:
                cx, cy = stack.pop()
                n += 1
                if cx < x0:
                    x0 = cx
                elif cx > x1:
                    x1 = cx
                if cy < y0:
                    y0 = cy
                elif cy > y1:
                    y1 = cy
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nx, ny = cx + dx, cy + dy
                    if xa <= nx <= xb and ya <= ny <= yb and mask[ny * W + nx] and not visited[ny * W + nx]:
                        visited[ny * W + nx] = 1
                        stack.append((nx, ny))
            if n >= min_pixels:
                area = (x1 - x0 + 1) * (y1 - y0 + 1)
                blobs.append(Blob(x0, y0, x1, y1, n, round(n / area, 3)))

    blobs.sort(key=lambda b: b.pixels, reverse=True)
    return blobs


def find_button(
    frame: Frame,
    roi: tuple[float, float, float, float] | None = None,
    min_pixels: int = 500,
) -> Blob | None:
    """找画面里最大的品红按钮。"""
    blobs = find_blobs(frame, magenta_button, roi, min_pixels)
    return blobs[0] if blobs else None
