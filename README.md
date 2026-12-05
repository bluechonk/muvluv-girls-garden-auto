# Muv-Luv 少女庭园 迷宫自动探索 Bot

基于视觉识别的 GUI 自动化 Bot，用于《Muv-Luv 少女庭园》的迷宫自动探索。
截取游戏窗口画面、按颜色特征与 OCR 识别界面状态、模拟鼠标点击推进流程。
不注入进程、不读取游戏内存、不修改网络数据。

面向的玩法是刷迷宫：进迷宫 → 打完 → 结算页把本次探索专属资源「龙宫矿」花光 →
退出 → 再来一轮，全自动。

完整技术路线、实测环境、坐标体系与判据表见 [docs/README.md](docs/README.md)。
代码分层与目录职责见 [docs/architecture.md](docs/architecture.md)。
各页面的识别标签与特征值见 [docs/page-fingerprints.md](docs/page-fingerprints.md)。
龙宫矿的按位购买与打标跳过策略见 [docs/purchase-strategy.md](docs/purchase-strategy.md)。

## 特点

- **不抢鼠标也不抢焦点**：点击用合并的单次 `SendInput` 完成，7ms 内移动、按下、抬起、
  还原，光标回读位置与点击前一致（实测采样 1775 次，光标 0% 被移动）；
  焦点则完全不碰——游戏在后台时暂停等待而非切前台。
  截图走 `PrintWindow`，游戏被完全遮挡时仍能识别。
- **不碰游戏内存**：纯外置。进程枚举、窗口枚举、GDI 截图、输入注入，全部走 Win32 API。
- **资源必须花光**：右上角龙宫矿是本次探索的专属资源，退出时剩余会被系统回收。
  程序用 OCR 读数值，只有明确读出 0 才点「完成」，读不到就按未归零处理。
  所有模块满级时剩余资源本就花不掉，这种情况按正常处理继续下一轮。
- **长跑加固**：单轮异常只计数不终止；窗口句柄失效自动重新获取；游戏崩溃自动重启回主页；
  卡死时点首页 tab 脱困。

## 快速开始

需要 Windows（依赖 Win32 API）、Python 3.10+、[uv](https://docs.astral.sh/uv/)。

```bash
uv sync
```

```bash
# 查看游戏窗口几何
uv run mlgg geo --activate

# 验证坐标链路（只移动不点击，无副作用）
uv run mlgg selftest --activate

# 按客户区截图
uv run mlgg shot --out .tmp/shot.png --activate

# 归一化坐标点击
uv run mlgg click 0.895 0.848 --activate
```

## 使用前提：游戏必须留在前台

Unity New Input System 走 Raw Input，**只认前台窗口的输入**。
而把游戏切到前台这个动作本身就会打断你正在用的窗口——两者不可兼得。

本项目选择的策略是**绝不主动抢焦点**：游戏不在前台时，
点击会暂停等待，你切回游戏它自动继续。

这意味着：

- 想让程序干活，就得把游戏窗口留在前台。
- 你切去别的应用时程序会停着不动，日志里会有一行
  `游戏不在前台，暂停点击等待切回`，之后不再刷屏。
- 等待期间不计入探索轮次，也不会被误判成卡死而重启游戏。

代价是不能一边用电脑一边挂机。这是 Unity 输入机制决定的硬约束，
不是实现缺陷。

## 图形界面

```bash
uv run python -m mlgg.gui.app
```

三栏控制台：左侧调轮次与时长、开关崩溃重启；中间是游戏画面实时预览和当前页面；
右侧是龙宫矿读数、四模块进度、当前在买什么；底部日志滚动。

停止按钮不会杀线程——它置位一个停止标志，循环在当前轮次结束后自行退出，
避免在输入序列发到一半时被切断。

预览是独立抓帧的，不依赖循环的事件：循环卡在「加载中」这类等待页面上时
不会产生页面变化事件，只靠事件的话画面会停住。

## 自动刷迷宫（命令行）

游戏需已启动并登录。程序会自己清理启动弹窗、找到窗口、从当前页面推进到迷宫循环。

```bash
# 跑 50 轮
uv run python -m mlgg.bot.loop --max-cycles 50

# 按时间跑 1 小时
uv run python -m mlgg.bot.loop --hours 1 --max-cycles 10000
```

| 参数 | 说明 |
| --- | --- |
| `--max-cycles` | 动作轮次上限，安全阀 |
| `--hours` | 按时间运行，到点正常退出 |
| `--stall-limit` | 同一页面连续多少次无变化判定卡死，默认 15 |
| `--no-restart` | 游戏崩溃时不自动重启 |
| `--quiet` | 只输出关键事件 |

页面与动作的对应关系：

| 页面 | 动作 |
| --- | --- |
| 战斗 | 点右上角 SKIP 直接跳结算 |
| 遗物选择 | 点第一张卡 |
| 路线选择 | 点右下确认 |
| VICTORY | 点下一步 |
| 调装（结算） | 按优先级购买，龙宫矿花到 0 才点完成 |
| 弹窗 | 点右上角 X；带粉色主按钮的是重新登录，回标题重登 |

调装页购买优先级：每日（技能报告II → 技能报告I）→ 采掘（资金 / 训练报告 / 技术报告）→
圣遗物 → 类型装备。每个 tab 开始前都把倍率拉到 MAX。

## 测试

```bash
uv run python -m unittest discover -s tests -v
```

`tests/test_geometry.py` 覆盖坐标换算与购买判据。
`tests/test_classify.py` 用合成帧覆盖页面识别的每条判别分支。

两套都必须在 Windows 上跑：`input_core`、`detect`、`screen_capture` 在模块顶层就调
`ctypes.WinDLL`，Linux 上 import 阶段直接抛 `AttributeError`。CI 里 ubuntu job
只做语法编译，单测全部放 windows-latest。

不用真实截图做回归：单张 1.4MB，且降采样会破坏 `left_band` 判据（实测 50% 缩放下
调装页被判成弹窗）。合成帧能精确控制各 ROI 的像素构成，直接把阈值与判别顺序锁住。

## 贡献

`main` 受保护，禁止直推。改动走特性分支 + PR + CI + Squash Merge。
详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 免责声明

仅供个人学习自动化技术使用。使用前请自行确认不违反游戏的服务条款。
本工具不修改游戏文件、不读取游戏内存、不修改网络数据。
