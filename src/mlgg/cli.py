"""视觉自动化 Bot 的命令行入口。

子命令：
  geo      输出游戏窗口几何（人读或 --json）
  shot     按客户区抓图，用于核验画面与做模板匹配
  move     把鼠标移到归一化坐标，不点击（安全调试用）
  click    按归一化坐标点击
  selftest 移动鼠标后回读光标位置，验证坐标映射链路是否正确

所有点位一律用归一化坐标 (0..1) 描述，相对客户区左上角，不写死像素。
"""

from __future__ import annotations

import argparse
import json
import sys

import mlgg.vision.detect
import mlgg.core.window
import mlgg.core.input
import mlgg.core.capture


def _locate(activate: bool) -> tuple[mlgg.core.window.WindowGeometry, mlgg.core.input.ClientRect]:
    mlgg.core.window.set_dpi_awareness()
    pids = mlgg.core.window.find_pids(mlgg.core.window.DEFAULT_EXE)
    if not pids:
        raise SystemExit(f"未找到进程 {mlgg.core.window.DEFAULT_EXE}，游戏未启动？")
    windows = mlgg.core.window.enum_windows(pids)
    geo = mlgg.core.window.pick_game_window(windows)
    if geo is None:
        raise SystemExit("未找到可见的游戏窗口。")
    if activate:
        mlgg.core.window.activate(geo.hwnd)
        geo = mlgg.core.window.get_geometry(geo.hwnd, geo.pid)
    rect = mlgg.core.input.ClientRect(
        x=geo.client_origin["x"],
        y=geo.client_origin["y"],
        width=geo.client_local["width"],
        height=geo.client_local["height"],
    )
    return geo, rect


def cmd_geo(args) -> int:
    geo, rect = _locate(args.activate)
    if args.json:
        print(
            json.dumps(
                {
                    "hwnd": geo.hwnd,
                    "pid": geo.pid,
                    "title": geo.title,
                    "client": {
                        "x": rect.x,
                        "y": rect.y,
                        "width": rect.width,
                        "height": rect.height,
                        "aspect": round(rect.aspect, 4),
                        "needs_letterbox": rect.needs_letterbox,
                    },
                    "dpi": geo.dpi,
                    "scale": geo.scale,
                    "foreground": geo.foreground,
                    "minimized": geo.minimized,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(mlgg.core.window.format_report(geo, "per-monitor-v2"))
        print()
        print(f"画面比例     {rect.aspect:.4f}（设计 {mlgg.core.input.DESIGN_ASPECT:.4f}）")
        if rect.needs_letterbox:
            print("警告         窗口比例偏离 16:9 较多，画面可能带黑边，需做 letterbox 修正")
    return 0


def cmd_shot(args) -> int:
    _, rect = _locate(args.activate)
    rgb = mlgg.core.capture.grab_rgb(rect.x, rect.y, rect.width, rect.height)
    mlgg.core.capture.write_png(args.out, rect.width, rect.height, rgb)
    print(f"saved {args.out} {rect.width}x{rect.height} at ({rect.x},{rect.y})", flush=True)
    return 0


def cmd_move(args) -> int:
    _, rect = _locate(args.activate)
    sx, sy = rect.to_screen(args.nx, args.ny)
    mlgg.core.input.move_to(sx, sy)
    print(f"move -> ({sx}, {sy})  norm=({args.nx}, {args.ny})", flush=True)
    return 0


def cmd_find(args) -> int:
    """检测画面中的品红按钮，输出包围盒与中心点。"""
    _, rect = _locate(args.activate)
    frame = mlgg.vision.detect.Frame.grab(rect)
    roi = None
    if args.roi:
        roi = tuple(float(v) for v in args.roi.split(","))
    blob = mlgg.vision.detect.find_button(frame, roi, args.min_pixels)
    if blob is None:
        print("未检测到按钮", file=sys.stderr)
        return 1
    info = blob.to_norm(rect)
    if args.json:
        print(json.dumps({"name": args.name, **info}, ensure_ascii=False, indent=2))
    else:
        cx, cy = blob.center
        print(f"元素         {args.name}")
        print(f"包围盒       客户区 x=[{blob.x0},{blob.x1}] y=[{blob.y0},{blob.y1}]  尺寸 {blob.width}x{blob.height}")
        print(f"              填充率 {blob.fill}  像素 {blob.pixels}")
        print(f"中心         客户区 ({cx}, {cy})  屏幕 {info['center_screen']}")
        print(f"归一化中心   ({info['center_norm'][0]}, {info['center_norm'][1]})")
        print(f"归一化包围盒 {info['box_norm']}")
    return 0


def cmd_click(args) -> int:
    _, rect = _locate(args.activate)
    sx, sy = mlgg.core.input.click_norm(rect, args.nx, args.ny, args.button)
    print(f"click {args.button} -> ({sx}, {sy})  norm=({args.nx}, {args.ny})", flush=True)
    return 0


def cmd_selftest(args) -> int:
    """验证 归一化 → 屏幕 → SendInput → 光标 这条链路。

    只移动不点击，对游戏无副作用；用 GetCursorPos 回读真实落点，
    偏差超过 2 像素即判定失败（1 像素级误差来自 65535 归一化取整）。
    """
    _, rect = _locate(args.activate)
    points = [(0.5, 0.5), (0.1, 0.1), (0.9, 0.9), (0.5, 0.95)]
    failures = 0
    for nx, ny in points:
        exp_x, exp_y = rect.to_screen(nx, ny)
        mlgg.core.input.move_to(exp_x, exp_y)
        pt = mlgg.core.input.wintypes.POINT()
        mlgg.core.input.user32.GetCursorPos(mlgg.core.input.ctypes.byref(pt))
        dx, dy = pt.x - exp_x, pt.y - exp_y
        ok = abs(dx) <= 2 and abs(dy) <= 2
        failures += 0 if ok else 1
        print(
            f"norm=({nx:.2f},{ny:.2f}) expect=({exp_x},{exp_y}) "
            f"actual=({pt.x},{pt.y}) delta=({dx},{dy}) {'OK' if ok else 'FAIL'}",
            flush=True,
        )
    print(f"\n{len(points) - failures}/{len(points)} passed", flush=True)
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mlgg", description="Muv-Luv 少女庭园 迷宫自动探索 Bot")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_common(p):
        p.add_argument("--activate", action="store_true", help="先把游戏窗口提到前台")

    p_geo = sub.add_parser("geo", help="输出窗口几何")
    add_common(p_geo)
    p_geo.add_argument("--json", action="store_true")
    p_geo.set_defaults(func=cmd_geo)

    p_shot = sub.add_parser("shot", help="按客户区抓图")
    add_common(p_shot)
    p_shot.add_argument("--out", required=True)
    p_shot.set_defaults(func=cmd_shot)

    p_move = sub.add_parser("move", help="移动鼠标到归一化坐标")
    add_common(p_move)
    p_move.add_argument("nx", type=float)
    p_move.add_argument("ny", type=float)
    p_move.set_defaults(func=cmd_move)

    p_click = sub.add_parser("click", help="按归一化坐标点击")
    add_common(p_click)
    p_click.add_argument("nx", type=float)
    p_click.add_argument("ny", type=float)
    p_click.add_argument("--button", default="left", choices=["left", "right", "middle"])
    p_click.set_defaults(func=cmd_click)

    p_find = sub.add_parser("find", help="检测画面中的品红按钮")
    add_common(p_find)
    p_find.add_argument("--name", default="button", help="元素名，仅用于输出标注")
    p_find.add_argument("--roi", default="", help="归一化搜索区域 x0,y0,x1,y1")
    p_find.add_argument("--min-pixels", type=int, default=500, help="最小连通域像素数")
    p_find.add_argument("--json", action="store_true")
    p_find.set_defaults(func=cmd_find)

    p_test = sub.add_parser("selftest", help="验证坐标映射链路")
    add_common(p_test)
    p_test.set_defaults(func=cmd_selftest)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
