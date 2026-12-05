"""文字识别，用于判定靠颜色特征分不清的页面。

为什么需要 OCR：战斗页有动态光照、粒子特效、单位动画，整屏像素持续变化，
SKIP 按钮的颜色也会随场景从亮青变深青。实测四种颜色判据都不稳定
（右上 UI 蓝占比 0.35~0.54、按钮亮度与其他页重叠、左侧列表 0.14~0.63、
TURN 区域模板相关系数仅 0.108）。而右上角的「TURN 01/10」文字位置和字形都固定，
OCR 一次就能读准。

模型走 rapidocr-onnxruntime：纯 Python + ONNX，不依赖系统安装，
首次加载约 2~3 秒，之后常驻复用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

import mlgg.vision.detect

_engine = None


def _get_engine():
    """懒加载 OCR 引擎。首次调用会加载模型，之后复用同一实例。"""
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR

        _engine = RapidOCR()
    return _engine


def frame_to_array(frame: mlgg.vision.detect.Frame) -> np.ndarray:
    """把 Frame 转成 OpenCV 需要的 HxWx3 数组。

    优先用 Frame 自带的 _rgb 缓冲区；没有时退回逐像素读取。
    直接依赖 _rgb 会让任何只实现 pixel() 的适配器在 OCR 这里静默失败——
    实测过 read_title 因此返回空串，导致页面被判错。
    逐像素回退只用于测试桩这类小图场景，生产路径始终走缓冲区。
    """
    rgb = getattr(frame, "_rgb", None)
    if rgb is not None:
        arr = np.frombuffer(rgb, dtype=np.uint8)
        return arr.reshape(frame.height, frame.width, 3).copy()

    arr = np.empty((frame.height, frame.width, 3), dtype=np.uint8)
    for y in range(frame.height):
        for x in range(frame.width):
            arr[y, x] = frame.pixel(x, y)
    return arr


def read_text(
    frame: mlgg.vision.detect.Frame,
    roi: tuple[float, float, float, float] | None = None,
) -> list[str]:
    """识别画面中的文字，返回文本行列表。

    roi 用归一化比例 (x0, y0, x1, y1) 限定区域，能显著提速并减少误识别。
    """
    return [item.text for item in read_items(frame, roi)]


@dataclass
class TextBox:
    """一段识别出的文字及其在画面中的位置。"""

    text: str
    cx: float
    cy: float
    x0: float
    y0: float
    x1: float
    y1: float

    def contains(self, x: float, y: float) -> bool:
        return self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1


def read_items(
    frame: mlgg.vision.detect.Frame,
    roi: tuple[float, float, float, float] | None = None,
) -> list[TextBox]:
    """识别画面文字，返回带坐标的文本块。

    需要把「Lv36/40」这样的数值对应到它属于哪个条目时，必须靠坐标配对，
    因为 OCR 只保证按阅读顺序返回，不保证语义分组。
    """
    arr = frame_to_array(frame)
    off_x = off_y = 0
    if roi is not None:
        h, w = arr.shape[:2]
        xa, ya = int(roi[0] * w), int(roi[1] * h)
        xb, yb = min(int(roi[2] * w), w), min(int(roi[3] * h), h)
        arr = arr[ya:yb, xa:xb]
        off_x, off_y = xa, ya

    result, _ = _get_engine()(arr)
    if not result:
        return []

    boxes: list[TextBox] = []
    for box, text, _conf in result:
        xs = [p[0] + off_x for p in box]
        ys = [p[1] + off_y for p in box]
        boxes.append(
            TextBox(
                text=text,
                cx=(min(xs) + max(xs)) / 2,
                cy=(min(ys) + max(ys)) / 2,
                x0=min(xs),
                y0=min(ys),
                x1=max(xs),
                y1=max(ys),
            )
        )
    return boxes


# 战斗页右上角 TURN 回合数所在区域
BATTLE_TURN_ROI = (0.70, 0.0, 1.0, 0.09)

# 匹配 01/10 这类回合数
_TURN_RE = re.compile(r"\d{1,2}\s*/\s*\d{1,2}")


def is_battle(frame: mlgg.vision.detect.Frame) -> bool:
    """用 TURN 回合数判定是否在战斗页。

    只认「数字/数字」这个模式：其他页面不会出现这种格式的文本，
    而战斗页每回合右上角都有，且位置固定在 BATTLE_TURN_ROI 内。
    """
    texts = read_text(frame, BATTLE_TURN_ROI)
    for t in texts:
        if _TURN_RE.search(t):
            return True
    return False
