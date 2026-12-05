# 项目结构

## 分层

按「依赖只能向下」分四层。上层可以调下层，下层不知道上层存在。

| 层 | 职责 | 依赖 |
| --- | --- | --- |
| `core` | Win32 底层能力：窗口定位、截图、输入注入、Steam 启动 | 仅标准库与 ctypes |
| `vision` | 画面理解：取色、连通域、OCR、页面状态识别 | `core` |
| `bot` | 业务逻辑：启动推进、自动循环、弹窗清理、调装购买 | `core`、`vision` |
| `gui` | PyQt6 控制台 | `bot`、`vision`、`core` |

`core` 里没有任何游戏业务语义，换成别的游戏也能用；`vision` 只回答「这是哪一页、
元素在哪」，不做点击；`bot` 才决定「这一页该点哪里」。

## 目录

```
src/mlgg/
├── __init__.py          包说明与分层说明
├── cli.py               命令行入口：geo / shot / move / click / find / selftest
│
├── core/                Win32 底层，不含业务语义
│   ├── window.py        进程枚举、窗口枚举、几何计算、DPI 感知、置前
│   ├── capture.py       GDI BitBlt 与 PrintWindow 截图、PNG 编码
│   ├── input.py         坐标换算、SendInput 注入、用户活动避让
│   └── steam.py         注册表定位游戏路径、启动、进程存活检测
│
├── vision/              画面理解
│   ├── detect.py        取色、颜色连通域分割、按钮定位
│   ├── ocr.py           文字识别（RapidOCR）、战斗页 TURN 判定
│   └── states.py        页面状态枚举与识别判据、右上角 X 检测
│
├── bot/                 业务逻辑
│   ├── boot.py          启动游戏并推进到主页
│   ├── loop.py          自动探索主循环、事件回调、外部停止
│   ├── popup.py         弹窗清理
│   ├── shop.py          调装页购买、花光龙宫矿
│   └── shop_state.py    调装页状态采集与 10 分钟缓存
│
└── gui/                 PyQt6 控制台
    ├── app.py           主窗口、循环线程、预览、日志
    └── theme.py         配色与全局样式表
```

## 为什么这样分

### 为什么要包化

原来是 `src/` 下 15 个平铺的 `.py`，靠 `sys.path` 拼接互相 import。三个问题：

1. 测试要写 `sys.path.insert(0, .../src)` 才能 import，GUI 里也得写一遍
2. 模块名太通用（`states`、`detect`、`input_core`），装成包后容易和其他库撞名
3. 看不出谁依赖谁

改成 `src/mlgg/` 包，用绝对导入 `from mlgg.vision import states`，依赖关系一眼可见。
`pyproject.toml` 里 `package = true`，`uv sync` 时作为可安装包处理，不再需要路径 hack。

### 为什么叫这些名字

| 原名 | 新名 | 理由 |
| --- | --- | --- |
| `game_window.py` | `core/window.py` | 模块内已有 `game_window` 变量，文件同名会造成 `game_window.game_window` 这种别扭写法 |
| `screen_capture.py` | `core/capture.py` | 缩短，`core` 已表达底层语义 |
| `input_core.py` | `core/input.py` | 去掉 `_core` 后缀，层级已经说明了 |
| `auto_loop.py` | `bot/loop.py` | 层级已表达「自动」 |
| `mlgg.py` | `cli.py` | 包本身就叫 mlgg，入口文件叫 cli 更清楚 |

### 为什么不拆更细

考虑过把 `loop.py`（718 行）拆成「状态机 + 动作执行 + 统计」，也考虑过把 `shop.py`
（516 行）拆成「购买 + 花光策略」。没拆，因为：

- 这两个模块的耦合点就在同一个流程里，拆开会产生大量跨文件参数传递
- 单个函数仍然短（最长约 60 行），可读性问题不在文件长度
- 拆分的收益（少滚屏）小于成本（跳文件找逻辑）

行数不是拆分依据，职责边界才是。

## 依赖方向

```
cli ──┐
      ├──> bot ──> vision ──> core
gui ──┘         ↗
```

- `core` 不 import 任何上层模块
- `vision` 只 import `core`
- `bot` import `core` 与 `vision`
- `gui` import 全部三层，但**只做观察与控制**，不搬业务逻辑

违反方向的典型反例：让 `states.py` 去点鼠标。识别层只回答「是什么、在哪」，
点不点、点哪里由 `bot` 决定。

## 其他目录

```
config/                 运行时配置
├── anchors.json        点位配置（导航、调装、倍率）
└── shop_state.json     调装页状态缓存（不入库）

docs/                   文档
├── README.md           技术路线、实测环境、坐标体系、判据表
├── architecture.md     本文件
└── maze-issues.md      实机问题记录（现象、证据、根因、修复）

tests/                  单测
├── test_classify.py    页面识别，合成帧覆盖每条判别分支
└── test_geometry.py    坐标换算与购买判据

.tmp/                   诊断脚本、截图、日志（不入库，保留不删）
reference/              第三方参考实现（不入库）
```

## 运行

```bash
uv sync

# 命令行
uv run mlgg geo --activate
uv run python -m mlgg.bot.loop --max-cycles 50

# 图形界面
uv run python -m mlgg.gui.app

# 测试
uv run python -m unittest discover -s tests -v
```
