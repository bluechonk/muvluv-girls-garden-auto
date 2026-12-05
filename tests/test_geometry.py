"""坐标换算与购买判据的单测。

这些逻辑不依赖 Windows API，跨平台可跑，所以单独成文件：
CI 用 ubuntu 跑这一份，Windows 上再跑页面识别那份。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from mlgg.core.input import ClientRect  # noqa: E402


class ClientRectTest(unittest.TestCase):
    def setUp(self):
        # 实测客户区尺寸与原点
        self.rect = ClientRect(x=100, y=50, width=1303, height=733)

    def test_corners_map_to_client_edges(self):
        """四角必须落在客户区最外圈像素上，不能越界一像素。"""
        self.assertEqual(self.rect.to_client(0.0, 0.0), (0, 0))
        self.assertEqual(self.rect.to_client(1.0, 1.0), (1302, 732))

    def test_screen_offset_applied(self):
        """屏幕坐标 = 客户区原点 + 客户区内偏移。"""
        self.assertEqual(self.rect.to_screen(0.0, 0.0), (100, 50))
        self.assertEqual(self.rect.to_screen(1.0, 1.0), (1402, 782))

    def test_center_is_center(self):
        """0.5 映射到中间像素。"""
        cx, cy = self.rect.to_client(0.5, 0.5)
        self.assertEqual(cx, round(0.5 * 1302))
        self.assertEqual(cy, round(0.5 * 732))

    def test_roundtrip_screen_to_norm(self):
        """屏幕坐标反算归一化坐标，误差不超过半个像素。"""
        for nx, ny in ((0.230, 0.492), (0.8955, 0.8224), (0.934, 0.0915)):
            sx, sy = self.rect.to_screen(nx, ny)
            bx, by = self.rect.from_screen(sx, sy)
            self.assertAlmostEqual(bx, nx, places=3)
            self.assertAlmostEqual(by, ny, places=3)

    def test_out_of_range_raises(self):
        """越界坐标必须报错，不能静默截断到边缘。"""
        with self.assertRaises(ValueError):
            self.rect.to_screen(1.01, 0.5)
        with self.assertRaises(ValueError):
            self.rect.to_screen(0.5, -0.01)

    def test_aspect_and_letterbox(self):
        """16:9 客户区不需要黑边修正，明显偏离的要报出来。"""
        self.assertFalse(self.rect.needs_letterbox)
        self.assertTrue(ClientRect(0, 0, 1200, 900).needs_letterbox)

    def test_zero_height_does_not_divide(self):
        """窗口最小化时尺寸可能为 0，不能抛除零异常。"""
        self.assertEqual(ClientRect(0, 0, 800, 0).aspect, 0.0)


class ShopCriterionTest(unittest.TestCase):
    def test_enabled_button_magenta(self):
        """亮品红是可购买态。"""
        import mlgg.bot.shop

        self.assertTrue(mlgg.bot.shop.is_enabled_button(253, 40, 151))

    def test_disabled_button_dark_red(self):
        """禁用态 (102,17,61) 不能命中，否则会去点买不了的按钮。"""
        import mlgg.bot.shop

        self.assertFalse(mlgg.bot.shop.is_enabled_button(102, 17, 61))

    def test_white_background_is_not_button(self):
        """白底不能命中：圣遗物页曾因按颜色扫描把背景算成 13 个按钮。"""
        import mlgg.bot.shop

        self.assertFalse(mlgg.bot.shop.is_enabled_button(235, 237, 239))


if __name__ == "__main__":
    unittest.main(verbosity=2)
