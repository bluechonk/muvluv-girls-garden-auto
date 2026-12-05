"""GUI 主题：配色、字体、全局样式表。

两套配色用同一组语义 token 描述，切换主题只换 token 值，不改控件代码。
深色是默认——自动化工具长时间挂在旁边，深色不刺眼。

颜色取值与游戏 UI 无关联，是独立的产品配色：主色用品红呼应游戏按钮，
但不照搬游戏里的 (253,40,151)，那个饱和度在桌面上太扎眼。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    """一套主题的全部颜色。名字按用途，不按色相。"""

    bg: str
    surface: str
    surface_alt: str
    surface_sunken: str
    border: str
    border_soft: str
    text: str
    text_muted: str
    text_faint: str
    accent: str
    accent_hover: str
    accent_text: str
    accent_soft: str
    green: str
    green_soft: str
    red: str
    red_soft: str
    yellow: str
    yellow_soft: str
    blue: str
    blue_soft: str


DARK = Palette(
    bg="#0d0f13",
    surface="#171a20",
    surface_alt="#1e222a",
    surface_sunken="#101318",
    border="#2b313b",
    border_soft="#232830",
    text="#e9ebef",
    text_muted="#8b94a4",
    text_faint="#5d6675",
    accent="#f2469f",
    accent_hover="#ff5cae",
    accent_text="#ffffff",
    accent_soft="#3a1428",
    green="#46c46c",
    green_soft="#13301d",
    red="#f4555c",
    red_soft="#341618",
    yellow="#d9a021",
    yellow_soft="#33280d",
    blue="#5aa5ff",
    blue_soft="#12243d",
)

LIGHT = Palette(
    bg="#eef0f4",
    surface="#ffffff",
    surface_alt="#f4f6f9",
    surface_sunken="#e9ecf1",
    border="#dce0e7",
    border_soft="#e8ebf0",
    text="#15171c",
    text_muted="#646c7c",
    text_faint="#9aa2b1",
    accent="#d41a7c",
    accent_hover="#b8156a",
    accent_text="#ffffff",
    accent_soft="#fce9f4",
    green="#17793a",
    green_soft="#e4f6e9",
    red="#c31d2a",
    red_soft="#fdeaea",
    yellow="#8f5f00",
    yellow_soft="#fdf3dc",
    blue="#0a5fc4",
    blue_soft="#e6f0fd",
)

FONT_STACK = '"Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif'
MONO_STACK = '"Cascadia Mono", "Consolas", "Courier New", monospace'


def stylesheet(p: Palette) -> str:
    """生成全局样式表。

    Qt 的样式表不支持变量，所以每个控件都要把颜色写死进来。
    用 f-string 拼一次，控件里就只写 objectName / 属性，不碰颜色。
    """
    return f"""
    QWidget {{
        background: {p.bg};
        color: {p.text};
        font-family: {FONT_STACK};
        font-size: 13px;
    }}
    QMainWindow, QDialog {{ background: {p.bg}; }}

    /* 标题栏 */
    #TitleBar {{
        background: {p.surface};
        border-bottom: 1px solid {p.border};
    }}
    #AppName {{ font-size: 13px; font-weight: 500; }}
    #AppSub {{ font-size: 11px; color: {p.text_muted}; }}
    #Logo {{
        background: {p.accent};
        color: #ffffff;
        border-radius: 7px;
        font-size: 11px;
        font-weight: 500;
    }}
    #ConnText {{ color: {p.text_muted}; font-size: 12px; }}
    #ConnMono {{ font-family: {MONO_STACK}; color: {p.text_muted}; font-size: 12px; }}

    /* 三栏 */
    #LeftPanel {{
        background: {p.surface};
        border-right: 1px solid {p.border};
    }}
    #RightPanel {{
        background: {p.surface};
        border-left: 1px solid {p.border};
    }}
    #CenterPanel {{ background: {p.bg}; }}
    #BottomLog {{
        background: {p.surface};
        border-top: 1px solid {p.border};
    }}

    /* 分组标题 */
    #GroupTitle {{
        color: {p.text_faint};
        font-size: 10px;
        font-weight: 500;
        letter-spacing: 1px;
    }}
    #KeyText {{ color: {p.text_muted}; font-size: 12px; }}
    #ValueMono {{
        font-family: {MONO_STACK};
        font-size: 12px;
        color: {p.text};
    }}

    /* 按钮 */
    QPushButton {{
        background: {p.surface_alt};
        border: 1px solid {p.border};
        border-radius: 7px;
        padding: 6px 10px;
        font-size: 12px;
        color: {p.text};
    }}
    QPushButton:hover {{ background: {p.surface_sunken}; }}
    QPushButton:pressed {{ background: {p.border_soft}; }}
    QPushButton:disabled {{ color: {p.text_faint}; background: {p.surface}; }}

    QPushButton#PrimaryButton {{
        background: {p.accent};
        border: none;
        color: {p.accent_text};
        font-weight: 500;
        padding: 8px 10px;
    }}
    QPushButton#PrimaryButton:hover {{ background: {p.accent_hover}; }}
    QPushButton#PrimaryButton:disabled {{ background: {p.surface_alt}; color: {p.text_faint}; }}

    QPushButton#DangerButton {{
        background: {p.red_soft};
        border: none;
        color: {p.red};
        font-weight: 500;
        padding: 8px 10px;
    }}
    QPushButton#DangerButton:hover {{ border: 1px solid {p.red}; }}

    QPushButton#GhostButton {{
        background: transparent;
        border: 1px solid {p.border};
        color: {p.text_muted};
        padding: 4px 9px;
        font-size: 11px;
    }}

    /* 输入框 */
    QSpinBox, QDoubleSpinBox {{
        background: {p.surface_alt};
        border: 1px solid {p.border};
        border-radius: 7px;
        padding: 5px 8px;
        font-family: {MONO_STACK};
        font-size: 12px;
        color: {p.text};
        selection-background-color: {p.accent};
    }}
    QSpinBox:focus, QDoubleSpinBox:focus {{ border: 1px solid {p.accent}; }}
    QSpinBox::up-button, QDoubleSpinBox::up-button,
    QSpinBox::down-button, QDoubleSpinBox::down-button {{
        width: 14px;
        background: {p.surface_sunken};
        border: none;
    }}
    QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
    QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
        background: {p.border};
    }}

    QCheckBox {{ color: {p.text_muted}; font-size: 12px; spacing: 8px; }}
    QCheckBox::indicator {{
        width: 15px; height: 15px;
        border-radius: 4px;
        border: 1px solid {p.border};
        background: {p.surface_alt};
    }}
    QCheckBox::indicator:checked {{
        background: {p.accent};
        border: 1px solid {p.accent};
    }}
    QCheckBox::indicator:checked:hover {{ background: {p.accent_hover}; }}

    /* 预览 */
    #PreviewFrame {{
        background: #0a0c10;
        border: 1px solid {p.border};
        border-radius: 8px;
    }}
    #PreviewHint {{ color: {p.text_faint}; font-size: 12px; }}

    #PageChip {{
        background: {p.accent_soft};
        color: {p.accent};
        border-radius: 6px;
        padding: 3px 9px;
        font-size: 12px;
        font-weight: 500;
    }}
    #StageMeta {{ color: {p.text_muted}; font-size: 12px; }}
    #StageMetaMono {{
        font-family: {MONO_STACK};
        color: {p.text};
        font-size: 12px;
    }}

    /* 龙宫矿 */
    #OreCard {{
        background: {p.surface_alt};
        border: 1px solid {p.border_soft};
        border-radius: 8px;
    }}
    #OreNumber {{
        font-family: {MONO_STACK};
        font-size: 26px;
        font-weight: 500;
        color: {p.text};
    }}
    #OreNumber[zero="true"] {{ color: {p.green}; }}
    #OreLabel {{ color: {p.text_muted}; font-size: 11px; }}
    #OreTag {{
        background: {p.green_soft};
        color: {p.green};
        border-radius: 9px;
        padding: 2px 8px;
        font-size: 10px;
    }}
    #OreTag[warn="true"] {{ background: {p.yellow_soft}; color: {p.yellow}; }}

    /* 进度条 */
    QProgressBar {{
        background: {p.surface_sunken};
        border: none;
        border-radius: 2px;
        max-height: 4px;
        min-height: 4px;
    }}
    QProgressBar::chunk {{ background: {p.accent}; border-radius: 2px; }}
    QProgressBar[full="true"]::chunk {{ background: {p.green}; }}

    #ModName {{ font-size: 12px; color: {p.text}; }}
    #ModCount {{
        font-family: {MONO_STACK};
        font-size: 11px;
        color: {p.text_muted};
    }}

    /* 条目 */
    #ItemName {{ font-size: 12px; color: {p.text}; }}
    #ItemMeta {{
        font-family: {MONO_STACK};
        font-size: 11px;
        color: {p.text_muted};
    }}
    #ItemMeta[full="true"] {{ color: {p.green}; }}
    #ItemSep {{ background: {p.border_soft}; max-height: 1px; min-height: 1px; border: none; }}

    /* 日志 */
    #LogHead {{ color: {p.text_muted}; font-size: 11px; }}
    #LogView {{
        background: {p.surface};
        border: none;
        font-family: {MONO_STACK};
        font-size: 11px;
        color: {p.text_muted};
        selection-background-color: {p.blue_soft};
    }}

    /* 滚动条 */
    QScrollArea {{ background: transparent; border: none; }}
    QScrollBar:vertical {{
        background: transparent;
        width: 9px;
        margin: 0;
    }}
    QScrollBar::handle:vertical {{
        background: {p.border};
        border-radius: 4px;
        min-height: 24px;
    }}
    QScrollBar::handle:vertical:hover {{ background: {p.text_faint}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}

    /* 分隔线 */
    QFrame#HSep {{ background: {p.border_soft}; max-height: 1px; min-height: 1px; border: none; }}

    /* 状态栏 */
    QStatusBar {{
        background: {p.surface};
        border-top: 1px solid {p.border};
        color: {p.text_muted};
        font-size: 11px;
    }}
    QStatusBar::item {{ border: none; }}
    """


def log_colors(p: Palette) -> dict[str, str]:
    """日志行的级别配色，供 QTextEdit 富文本使用。"""
    return {
        "ts": p.text_faint,
        "info": p.text_muted,
        "act": p.blue,
        "ok": p.green,
        "warn": p.yellow,
        "err": p.red,
    }
