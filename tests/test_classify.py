"""页面识别回归：用合成帧验证 classify 的每一条判别分支。

为什么不用真实截图：真实截图单张 1.4MB，入库体积大，且降采样会破坏
left_band 判据（实测 50% 缩放下调装页被判成弹窗）。合成帧可以精确控制
各 ROI 的像素构成，直接锁住每条判据的阈值与判别顺序。

OCR 被替换成桩：合成帧里没有真实文字，读标题只会得到空串。
桩返回预设标题，用来覆盖三个浅色页面的分支。
"""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import mlgg.vision.detect as detect  # noqa: E402
import mlgg.vision.states as states  # noqa: E402

# 实测取色，与真实画面一致
DARK_BLUE = (20, 30, 90)
CYAN = (108, 191, 235)
PINK = (253, 40, 151)
WHITE = (255, 255, 255)
GREY = (200, 200, 200)
DARK = (40, 40, 40)

W, H = 640, 360


def build(paint) -> detect.Frame:
    """按 paint(nx, ny) -> (r, g, b) 逐像素生成帧。"""
    rgb = bytearray(W * H * 3)
    for y in range(H):
        ny = y / H
        for x in range(W):
            r, g, b = paint(x / W, ny)
            i = (y * W + x) * 3
            rgb[i] = r
            rgb[i + 1] = g
            rgb[i + 2] = b
    return detect.Frame(W, H, bytes(rgb))


def band(x0: float, y0: float, x1: float, y1: float, color):
    """返回一个判断点是否落在矩形内的函数。"""

    def hit(nx: float, ny: float) -> bool:
        return x0 <= nx <= x1 and y0 <= ny <= y1

    return hit, color


class OcrStub:
    """替换 ocr 模块。标题与右下按钮文字由用例预设，is_battle 固定返回 False。

    read_text 必须按 roi 区分返回：左上角标题区与右下角按钮区读的是不同文字。
    之前不分 roi 一起返回，导致「有离开按钮」这条判据在测试里永远和标题同步，
    覆盖不到真实场景（外援页标题区是空的，只有右下有「离开」）。
    """

    def __init__(self, title: str = "", battle: bool = False, leave: bool = False,
                 cave: str = ""):
        self.title = title
        self.battle = battle
        self.leave = leave
        self.cave = cave

    def _boxes(self, frame):
        """造出带坐标的文本块。位置要落进 states.ZONES 各区域内，
        read_zones 才能按坐标把它们分对地方。"""
        W, H = frame.width, frame.height
        out = []
        def put(nx, ny, text):
            x, y = nx * W, ny * H
            # read_zones 只用到 cx/cy，不必构造真的 TextBox，
            # 也就不用把真 ocr 模块拉进来（它会加载 rapidocr 模型）
            out.append(types.SimpleNamespace(text=text, cx=x, cy=y))
        if self.title:
            put(0.10, 0.05, self.title)
        if self.cave:
            put(0.50, 0.04, self.cave)
        if self.battle:
            put(0.85, 0.03, "TURN 01/10")
        if self.leave:
            put(0.90, 0.93, "离开")
        return out

    def _read_items(self, frame, roi=None):
        boxes = self._boxes(frame)
        if roi is None:
            return boxes
        x0, y0, x1, y1 = roi
        return [b for b in boxes
                if x0 <= b.cx / frame.width <= x1 and y0 <= b.cy / frame.height <= y1]

    def _read_text(self, frame, roi=None):
        return [b.text for b in self._read_items(frame, roi)]

    def install(self) -> None:
        """把桩装到 sys.modules 和包属性两处。

        states 里用的是 `from mlgg.vision import ocr`，走的是包属性查找，
        只改 sys.modules 不够——必须同时覆盖 mlgg.vision.ocr 属性。
        """
        import mlgg.vision

        stub = types.ModuleType("mlgg.vision.ocr")
        stub.read_text = self._read_text
        stub.read_items = self._read_items
        stub.is_battle = lambda frame: self.battle
        self._pkg = mlgg.vision
        self._prev = getattr(mlgg.vision, "ocr", None)
        sys.modules["mlgg.vision.ocr"] = stub
        mlgg.vision.ocr = stub

    def uninstall(self) -> None:
        sys.modules.pop("mlgg.vision.ocr", None)
        if self._prev is not None:
            self._pkg.ocr = self._prev
        elif hasattr(self._pkg, "ocr"):
            delattr(self._pkg, "ocr")


def classify_with(frame: detect.Frame, title: str = "", battle: bool = False,
                  leave: bool = False, cave: str = ""):
    stub = OcrStub(title, battle, leave, cave)
    stub.install()
    try:
        return states.classify(frame)
    finally:
        stub.uninstall()


class ClassifyTest(unittest.TestCase):
    def test_loading_full_white(self):
        """整屏白：加载过场或窗口被白色界面遮挡。"""
        frame = build(lambda nx, ny: WHITE)
        page, _ = classify_with(frame)
        self.assertEqual(page, states.Page.LOADING)

    def test_battle_by_top_ui_blue(self):
        """暗蓝底 + 右上角青色 SKIP：走快速通道，不需要 OCR。"""
        skip, color = band(0.86, 0.04, 1.0, 0.14, CYAN)
        frame = build(lambda nx, ny: color if skip(nx, ny) else DARK_BLUE)
        page, feat = classify_with(frame)
        self.assertEqual(page, states.Page.BATTLE)
        self.assertGreater(feat.top_ui_blue, 0.25)

    def test_relic_dark_blue_no_pink(self):
        """暗蓝底 + 「遗物选择」大标题 + 右下无粉：遗物选择。"""
        frame = build(lambda nx, ny: DARK_BLUE)
        page, _ = classify_with(frame, battle=False, cave="遗物选择")
        self.assertEqual(page, states.Page.RELIC)

    def test_route_dark_blue_with_pink(self):
        """暗蓝底 + 右下粉色确认按钮：路线选择。"""
        btn, color = band(0.78, 0.86, 1.0, 1.0, PINK)
        frame = build(lambda nx, ny: color if btn(nx, ny) else DARK_BLUE)
        page, _ = classify_with(frame, battle=False, cave="路线选择")
        self.assertEqual(page, states.Page.ROUTE)

    def test_battle_overrides_relic_by_ocr(self):
        """暗蓝底两种都像时，OCR 读到 TURN 必须判成战斗，不能落进遗物。"""
        frame = build(lambda nx, ny: DARK_BLUE)
        page, _ = classify_with(frame, battle=True)
        self.assertEqual(page, states.Page.BATTLE)

    def test_victory_white_top_with_pink(self):
        """上部白底 + 右下粉：VICTORY。"""
        btn, color = band(0.78, 0.86, 1.0, 1.0, PINK)
        frame = build(lambda nx, ny: color if btn(nx, ny) else (WHITE if ny < 0.5 else DARK))
        page, feat = classify_with(frame)
        self.assertEqual(page, states.Page.VICTORY)
        self.assertGreater(feat.top_white, 0.35)

    def test_shop_by_left_bands(self):
        """左侧 9 条青色描边 + 中央商品列表 + 右下完成钮：调装页。

        色带数是最关键的判据：首页左侧是整块广告位只有 2~5 条，
        关卡页左侧大图边框能凑出 7 条，两者都靠这一条排除。

        中央必须带商品卡片而不是整片白：真实调装页 full_white 只有 0.38，
        整片白会被 full_white > 0.85 的加载判据先吃掉。

        右下「完成」按钮要有描边而不是整片白：真实值 finish_btn≈0.69，
        整片白会撞上 VICTORY 结算动画判据（finish_btn>0.8 且中央白>0.55）。
        """
        bands = [(0.20 + i * 0.06, 0.20 + i * 0.06 + 0.025) for i in range(9)]
        # 商品行：灰底卡片 + 右侧品红购买按钮，五行
        rows = [(0.24 + i * 0.10, 0.24 + i * 0.10 + 0.07) for i in range(5)]

        def paint(nx, ny):
            # 右下完成按钮：白底 + 灰描边。必须先判，否则会被下面的底栏判据吞掉
            if 0.82 <= nx <= 0.99 and 0.90 <= ny <= 0.96:
                edge = nx < 0.835 or nx > 0.975 or ny < 0.907 or ny > 0.953
                return GREY if edge else WHITE
            if ny < 0.10 or ny >= 0.90:
                return WHITE
            if 0.005 <= nx <= 0.125:
                for y0, y1 in bands:
                    if y0 <= ny <= y1:
                        return CYAN
                return GREY
            for y0, y1 in rows:
                if y0 <= ny <= y1:
                    return PINK if 0.72 <= nx <= 0.92 else GREY
            return WHITE

        page, feat = classify_with(build(paint))
        self.assertEqual(page, states.Page.SHOP)
        self.assertGreaterEqual(feat.left_band, 8)

    def test_dialog_popup_beats_loading(self):
        """顶部蓝条 + 底部粉按钮的确认框：必须判弹窗，不能被加载插画吃掉。

        这类弹窗盖住底层页面后没有标题栏与导航栏，正是加载插画的判据，
        判别顺序写反会让循环只等待不处理（实测卡了 15 次轮询）。
        """
        bar, bar_color = band(0.24, 0.19, 0.76, 0.28, CYAN)
        btn, btn_color = band(0.52, 0.74, 0.68, 0.80, PINK)

        def paint(nx, ny):
            if bar(nx, ny):
                return bar_color
            if btn(nx, ny):
                return btn_color
            return DARK

        page, feat = classify_with(build(paint))
        self.assertEqual(page, states.Page.POPUP)
        self.assertGreater(feat.dialog_bar, 0.5)
        self.assertGreater(feat.dialog_btn, 0.3)

    def test_stage_prep_by_bottom_pink(self):
        """浅色顶栏 + 右下粉：关卡准备页。"""
        btn, color = band(0.78, 0.86, 1.0, 1.0, PINK)
        frame = build(lambda nx, ny: color if btn(nx, ny) else (WHITE if ny >= 0.90 else GREY))
        page, feat = classify_with(frame)
        self.assertEqual(page, states.Page.STAGE_PREP)
        self.assertGreater(feat.bottom_pink, 0.15)

    def _light_page(self, title: str) -> states.Page:
        frame = build(lambda nx, ny: WHITE if ny >= 0.90 else GREY)
        page, _ = classify_with(frame, title=title)
        return page

    def test_light_pages_split_by_title(self):
        """三个浅色页面颜色特征重叠，只能靠左上角标题区分。"""
        self.assertEqual(self._light_page("迷宫探索"), states.Page.MAZE_HOME)
        self.assertEqual(self._light_page("关卡"), states.Page.STAGE_MENU)
        self.assertEqual(self._light_page("指挥官 RANK"), states.Page.HOME)

    def test_light_page_falls_back_to_maze_home(self):
        """标题读不出时退回 MAZE_HOME：它是导航链路的终点，误判影响最小。"""
        self.assertEqual(self._light_page(""), states.Page.MAZE_HOME)

    # ---------- 迷宫途中三个分支页面 ----------

    def _dark_page(self, title: str, cave: str = "", leave: bool = False) -> states.Page:
        """暗蓝底 + 指定标题：迷宫分支页都落在这个区间。"""
        frame = build(lambda nx, ny: DARK_BLUE)
        page, _ = classify_with(frame, title=title, cave=cave, leave=leave)
        return page

    def test_support_page_by_title(self):
        """召唤外援页：暗蓝底，靠标题里的「召唤」「外援」区分。

        用户规则是直接离开、不招募，所以必须先能认出它——
        认不出就会落到遗物页的处理逻辑，去点第一张卡（那里没有卡）。
        """
        for title in ("召唤外援", "支援角色", "SELECT HELPER", "SUPPORT"):
            self.assertEqual(self._dark_page(title), states.Page.SUPPORT, title)

    def test_event_page_by_title(self):
        """随机事件页：标题含「事件」「EVENT」等。"""
        for title in ("随机事件", "EVENT", "遭遇"):
            self.assertEqual(self._dark_page(title), states.Page.EVENT, title)

    def test_mid_shop_page_by_title(self):
        """中途商店页：标题含商店字样 + 右下有「离开」。

        「商店」二字在浅色首页 tab 上也会出现，所以暗蓝底时必须有
        「离开」按钮才认中途商店——实测这一页确实只有「离开」可点。
        """
        for title in ("商店", "SHOP", "补给"):
            self.assertEqual(
                self._dark_page(title, leave=True), states.Page.MID_SHOP, title)

    def test_branch_page_falls_back_to_battle(self):
        """什么标题都读不到时判战斗（等待），不能瞎猜成分支页或遗物。

        实测战斗开场动画就是这个状态：暗蓝底、左上角与中上标题区都读不出。
        之前它掉进「按颜色猜遗物」，于是对着战斗画面连点第一张卡的位置，
        空转到卡死。战斗十几秒自己会结束，等待才是安全默认。
        """
        self.assertEqual(self._dark_page(""), states.Page.BATTLE)

    def test_dark_page_without_title_falls_back_by_card_brightness(self):
        """OCR 挂掉时的兜底：有亮色卡片才按颜色猜遗物/路线。

        实测遗物/路线页 center_white 0.055~0.06（三张带图案的卡片，
        不是整片白），战斗场景 0.003（纯 3D 画面）。阈值 0.03 留一倍间隔。

        合成帧按真实亮度水平画三张小卡，不能画整块白——整块白会让
        center_white 到 0.46，先被弹窗判据吃掉，测不到这条兜底。
        """
        cols = ((0.10, 0.26), (0.42, 0.58), (0.74, 0.90))
        y0, y1 = 0.24, 0.60

        def paint(nx: float, ny: float):
            if y0 <= ny <= y1 and any(a <= nx <= b for a, b in cols):
                return WHITE
            return DARK_BLUE

        page, feat = classify_with(build(paint))
        self.assertGreater(feat.center_white, 0.03)
        self.assertLess(feat.center_white, 0.45)
        self.assertEqual(page, states.Page.RELIC)

    def test_defeat_page(self):
        """战败页判 DEFEAT，不能落到结算或遗物。

        战败与结算都是大字横幅 + 右下按钮，但点「下一步」之后走向不同：
        战败回大厅，结算进遗物选择。判错方向会白跑一趟。
        """
        for title in ("战败", "DEFEAT", "DEFERT", "TRY AGAIN"):
            self.assertEqual(self._dark_page(title), states.Page.DEFEAT, title)

    def test_defeat_by_cave_banner(self):
        """战败横幅在画面中上时也认得。"""
        frame = build(lambda nx, ny: DARK_BLUE)
        page, _ = classify_with(frame, cave="DEFEAT")
        self.assertEqual(page, states.Page.DEFEAT)

    def test_login_failure_is_not_defeat(self):
        """「登录失败」这类提示不能算战败。

        关键词里刻意不收裸的「失败」：登录失败、连接失败的提示也有这两个字，
        那是标题页状态，误判成战败会去点根本不存在的下一步按钮。
        """
        frame = build(lambda nx, ny: DARK_BLUE)
        page, _ = classify_with(frame, title="登录失败 SIGN IN FAILED")
        self.assertNotEqual(page, states.Page.DEFEAT)

    def test_support_page_without_title(self):
        """召唤外援页没有左上角标题，只能靠右下「离开」按钮认出。

        实测（.tmp/relic_stuck.png）：说明文字「请选择想要编入的外援属性」
        在画面中间 (0.62, 0.26)，TITLE_ROI 读回来是空的。之前只靠标题判据，
        这页被误判成遗物选择，连点二十多次第一张遗物卡空转。
        """
        frame = build(lambda nx, ny: DARK_BLUE)
        page, _ = classify_with(frame, title="", leave=True)
        self.assertEqual(page, states.Page.SUPPORT)

    def test_leave_button_alone_is_not_mid_shop(self):
        """只有「离开」时归为 SUPPORT；标题里带商店字样才归 MID_SHOP。

        两页行为相同（都点离开），但日志要能区分，否则排查时对不上画面。
        """
        frame = build(lambda nx, ny: DARK_BLUE)
        page, _ = classify_with(frame, title="商店", leave=True)
        self.assertEqual(page, states.Page.MID_SHOP)

    def test_relic_has_no_leave_button(self):
        """遗物页右下没有「离开」，不能被 SUPPORT 判据抢走。

        实测右下区：外援页 ['离开']，遗物页 []，路线页 ['路线选择']。
        """
        frame = build(lambda nx, ny: DARK_BLUE)
        page, _ = classify_with(frame, title="", leave=False, cave="遗物选择")
        self.assertEqual(page, states.Page.RELIC)

    def test_branch_does_not_swallow_route(self):
        """路线页右下有粉按钮，仍要判成路线，不能被分支判据抢走。"""
        btn, color = band(0.78, 0.86, 1.0, 1.0, PINK)
        frame = build(lambda nx, ny: color if btn(nx, ny) else DARK_BLUE)
        page, _ = classify_with(frame, title="", cave="路线选择")
        self.assertEqual(page, states.Page.ROUTE)

    # ---------- 右上角 X：弹窗浮层识别 ----------

    def _x_frame(self, with_x: bool) -> detect.Frame:
        """构造带/不带右上角 X 的暗色画面。

        X 用两条 4px 宽的实心对角线画出来，与实测截图
        （.tmp/stuck_now.png，34×32px，臂宽 4~5px）一致。
        """
        cx, cy, half = int(0.966 * W), int(0.0587 * H), 17

        def paint(nx: float, ny: float):
            px, py = nx * W, ny * H
            if with_x and abs(px - cx) <= half and abs(py - cy) <= half:
                # 两条对角线：|dx| ≈ |dy|，臂宽 4px
                if abs(abs(px - cx) - abs(py - cy)) <= 2:
                    return WHITE
            return DARK_BLUE

        return build(paint)

    def test_close_x_detected(self):
        """带右上角 X 的画面必须能定位到 X。"""
        btn = states.find_close_x(self._x_frame(True))
        self.assertIsNotNone(btn)
        assert btn is not None
        self.assertAlmostEqual(btn[0], 0.966, places=2)
        self.assertAlmostEqual(btn[1], 0.059, places=2)

    def test_close_x_absent(self):
        """没有 X 的画面不能报出位置，否则会去点空白处。"""
        self.assertIsNone(states.find_close_x(self._x_frame(False)))

    def test_gear_icon_is_not_x(self):
        """主界面右上角的齿轮图标不能被当成 X。

        实测齿轮也能凑出实心对角线，但它周围挤着邮箱、主页等白色图标。
        漏掉这条判据的后果：点齿轮打开设置菜单，关掉菜单又点齿轮，
        实测来回死循环 13 轮以上。
        """
        cx, cy, half = int(0.963 * W), int(0.055 * H), 16
        # 齿轮本体：实心对角线（会被几何判据接受）
        # 周围一圈：密集白色图标（外圈判据必须把它排除）
        ring_r = 30

        def paint(nx: float, ny: float):
            px, py = nx * W, ny * H
            dx, dy = abs(px - cx), abs(py - cy)
            if dx <= half and dy <= half and abs(dx - dy) <= 2:
                return WHITE
            # 周围图标：外圈方环上的白块
            if ring_r - 6 <= max(dx, dy) <= ring_r:
                if (int(px) // 8 + int(py) // 8) % 3 == 0:
                    return WHITE
            return DARK_BLUE

        self.assertIsNone(states.find_close_x(build(paint)))

    def test_float_popup_classified_as_popup(self):
        """带 X 的浮层弹窗必须判成 POPUP，不能被加载插画判据吃掉。

        实测限时商店弹窗：title_bar=0.00 nav_bar=0.00 top_dark_blue=0.05，
        三个条件全中加载判据，循环连等 15 次轮询、脱困后又立刻卡回来。
        """
        page, _ = classify_with(self._x_frame(True))
        self.assertEqual(page, states.Page.POPUP)

    def test_nav_page_is_not_popup(self):
        """带底部导航栏的 tab 页（商店/道具/学员等）不能判成弹窗。

        实测商店页 center_white≈0.66，被判成 POPUP，循环去点右上角——
        那里是主页/邮箱图标，点开一个关一个，无限循环 13 轮以上。
        有底部导航栏就说明是正常页面。

        商品区用灰色卡片而不是整片白：真实商店页 full_white 只有 0.18，
        整片白会先被 full_white > 0.85 的加载判据吃掉。
        """
        rows = [(0.20 + i * 0.14, 0.20 + i * 0.14 + 0.11) for i in range(4)]

        def paint(nx: float, ny: float):
            if ny >= 0.90:
                return WHITE  # 底部导航栏
            for y0, y1 in rows:
                if y0 <= ny <= y1:
                    return GREY  # 商品卡片
            return WHITE  # 卡片之间的白底

        page, feat = classify_with(build(paint), title="商店")
        self.assertEqual(page, states.Page.HOME)
        self.assertGreater(feat.nav_bar, 0.35)

    def test_popup_needs_no_nav(self):
        """没有导航栏的白底浮层不能因为上面那条判据被放行成正常页面。

        这类浮层由 has_close_x 或 dialog_bar/dialog_btn 判据兜住，
        不是靠 center_white。这里只验证 nav_bar 确实低，不会误入 HOME。
        """

        def paint(nx: float, ny: float):
            if 0.15 <= ny <= 0.85:
                return WHITE
            return DARK

        _, feat = classify_with(build(paint))
        self.assertLess(feat.nav_bar, 0.35)


if __name__ == "__main__":
    unittest.main(verbosity=2)
