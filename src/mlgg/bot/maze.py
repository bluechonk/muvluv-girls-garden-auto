"""层数读取与切换。

页面上「探索开始区域」卡片显示 `START AREA [装饰]NNN[装饰]`，左右各有一个
蓝色箭头按钮，点一下层数 ±1。默认显示游戏记住的上次选择。

## 层数为什么不能走常规 OCR

数字是科技风描边字形。走常规 OCR 流程（检测 + 识别）时，检测器会把三位数
拆成多段、或把装饰框当成字。把数字区裁出来、二值化、放大后直接交给
**识别模型**（跳过检测）则稳定得到完整数字。

两个必须避开的坑（实测）：
1. **不要补白边**。补 15px 后 `178` 会被读成 `1.78`，正则只取到 `1`。
2. **不要只取第一段数字**。识别结果可能是 `1.78`、`17 8` 之类，
   要把所有数字段拼起来再解析。

## 层数范围

实测可到 200+（三位数），上限随账号解锁变化，不写死。箭头步进 ±1，
走到端点停住不再变。

## 坐标

1303x733 客户区实测（2026-12-05）：
  左箭头 (0.5175, 0.3524)   右箭头 (0.9785, 0.3524)
  数字区 x 945~1190, y 200~340
"""

from __future__ import annotations

import re
import time

import numpy as np

import mlgg.vision.detect
import mlgg.vision.ocr

# 左/右切换箭头（归一化，实测）
ARROW_LEFT = (0.5175, 0.3524)
ARROW_RIGHT = (0.9785, 0.3524)

# 层数数字区（归一化）。层数最多三位，覆盖三段数字的完整宽度。
FLOOR_ROI = (0.725, 0.273, 0.913, 0.464)

# 二值化阈值：数字是深灰描边，背景是浅蓝灰渐变。
_BINARIZE_THRESHOLD = 125

# 放大倍数：原始数字高约 110px，放大 4 倍后识别最稳。
_SCALE = 4

# 点击箭头后等画面刷新。实测数字切换动画约 0.4s，但一次点击可能被 Unity
# 处理成多步，所以每次点完都必须重新读，不能假设「点一次 = 一步」。
_CLICK_WAIT = 0.35

# 最多点多少次。层数可到三位数，一次点击又可能推进多步，
# 这里只作为防死循环的硬上限，正常情况下几十次内就能命中。
_MAX_CLICKS = 60

_DIGITS_RE = re.compile(r"\d{1,3}")


def _render_roi(frame: mlgg.vision.detect.Frame) -> np.ndarray:
    """把数字区裁出来、二值化、放大，返回可直接喂识别模型的数组。

    不补白边：补边会让识别模型在数字间插入小数点，三位数被读成 `1.78`。
    """
    x0 = int(FLOOR_ROI[0] * frame.width)
    y0 = int(FLOOR_ROI[1] * frame.height)
    x1 = min(int(FLOOR_ROI[2] * frame.width), frame.width)
    y1 = min(int(FLOOR_ROI[3] * frame.height), frame.height)
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        raise ValueError(f"无效层数区域 {FLOOR_ROI}")

    arr = np.full((h * _SCALE, w * _SCALE, 3), 255, dtype=np.uint8)
    for y in range(h * _SCALE):
        sy = y0 + y // _SCALE
        for x in range(w * _SCALE):
            sx = x0 + x // _SCALE
            r, g, b = frame.pixel(sx, sy)
            v = (r * 299 + g * 587 + b * 114) // 1000
            arr[y, x] = 0 if v < _BINARIZE_THRESHOLD else 255
    return arr


def _parse_floor(text: str) -> int | None:
    """从识别文本里解析层数。

    识别结果可能是 `178`、`1.78`、`17 8`，取所有数字段拼接后整体解析，
    避免只取到第一段。
    """
    digits = "".join(re.findall(r"\d", text))
    if not digits:
        return None
    value = int(digits)
    # 三位数上限：把 `1.78` 拼成 178 之后仍在合理范围；再长的视为误读
    if value > 999:
        return None
    return value


def read_floor(frame: mlgg.vision.detect.Frame) -> int | None:
    """读当前显示的层数。读不到返回 None。"""
    try:
        arr = _render_roi(frame)
    except ValueError:
        return None

    engine = mlgg.vision.ocr._get_engine()
    result, _ = engine.text_rec([arr])
    if not result:
        return None
    return _parse_floor(result[0][0])


def _click(sess, pos: tuple[float, float]) -> None:
    sess.click_norm(*pos)
    time.sleep(_CLICK_WAIT)


def select_floor(sess, target: int) -> bool:
    """把探索开始区域切到 target 层。

    闭环推进：每点一下就读一次层数，直到命中目标。

    为什么不能「按差值点 N 次」：实测一次点击会被 Unity 处理成 1~2 步
    （6 次点击产生 9~11 步变化），步数不可预知。只有每步回读才能保证
    不会越过目标。

    端点会停住不再变，连点两次读数不变即判定到边界，返回 False。
    """
    current = read_floor(sess.grab())
    if current is None:
        return False
    if current == target:
        return True

    stalled = 0
    for _ in range(_MAX_CLICKS):
        arrow = ARROW_RIGHT if target > current else ARROW_LEFT
        _click(sess, arrow)
        now = read_floor(sess.grab())
        if now is None:
            return False
        if now == target:
            return True
        if now == current:
            stalled += 1
            if stalled >= 2:
                return False
            continue
        stalled = 0
        current = now
    return current == target
