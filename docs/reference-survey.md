# 参考实现对照

对照开源实现与通用方案，记录「别人怎么做」与「我们为什么不照搬」。
结论优先：三条里有一条值得吸收，两条不适用。

## 一、抢鼠标：业界三种做法

### 1. 短促置前 + SendInput（MuvLuvAssist 默认）

`reference/MuvLuvAssist/src/muvluv_assist/win32/input.py` 的
`FgFlashInputController`：

1. `GetForegroundWindow` 记下原前台窗口
2. 游戏不在前台时，先 `_wait_for_user_idle`：`GetLastInputInfo` 取最后输入时间，
   或 `GetAsyncKeyState` 查鼠标键是否按住；用户刚动过就等（默认最多 1.5 秒）
3. `AttachThreadInput` + `SetForegroundWindow` 把游戏提到前台
4. `SetCursorPos` 到目标点，等 35ms 让游戏处理 hover
5. `SendInput` 按下抬起，再等 35ms
6. `finally` 里还原前台窗口和光标位置

与我们的实现对比：

| 项 | MuvLuvAssist | 本项目 |
| --- | --- | --- |
| 提前台 | 每次都提 | 不在前台就**暂停等待**，绝不主动提 |
| 光标 | SetCursorPos → 点 → 还原 | 一次 SendInput 批次内移动+点击+还原（7ms） |
| 用户活动检测 | `GetLastInputInfo` + `GetAsyncKeyState` | 光标位置采样 |
| 点击间隔 | 35ms 前置 + 35ms 后置 | 无固定等待，靠页面判定 |

差异根源是需求不同：MuvLuvAssist 假设「这台机器专用于挂机」，
所以每次点击都闪一下前台无所谓。本项目要求「绝对不能打扰用户」，
所以选了「不在前台就等」——代价是不能边用电脑边挂机。

### 2. 移动窗口到光标下（StealthFollowInputController）

这是本项目没有、值得知道的做法：

1. 给游戏窗口加 `WS_EX_LAYERED`，`SetLayeredWindowAttributes` 把 alpha 设为 1
   （**窗口近乎隐形**）
2. 把窗口整体移动到「目标点正好落在当前光标下」的位置
3. 光标原地不动，直接 `SendInput` 左键
4. 移回原位、还原 alpha、还原前台

它用「移动窗口」代替「移动光标」，用户看到的是光标没动、窗口闪了一下。
代价是要临时改窗口位置和透明属性，对全屏/无边框游戏不适用，
且窗口移动本身有动画感。

### 3. 进程内桥接（DirectBridgeInputController / BepInEx 插件）

在游戏里加载插件，暴露本地 HTTP 接口，Python 发 `POST /click`。
零焦点、零光标、零闪烁，但需要改游戏（装插件），与「外部非侵入」的目标冲突。
本项目排除。

### 通用工具的做法

- **Qirabot**（[文档](https://qirabot.com/docs/zh/backends/windows-games.html)）：
  明确不做后台静默。SendInput + 每次点击前后把窗口提前台，按键发 DirectInput
  扫描码（不是虚拟键码）。文档直言「运行任务时这台机器基本要专用于该窗口」。
- **go-game-vision**：`ClickOptions` 里有 `RestoreFocus` 开关，本质也是置前再还原。
- **mc_input**：提供 `delivery: "post"` 的后台投递模式，但那是给走消息队列的应用，
  Unity 收不到。

**结论：不抢鼠标这一块，外部方案只有「置前再还原」和「移动窗口」两条路。
本项目已选前者并做成「不在前台就暂停」，与需求一致，不需要改。**

## 二、页面分类：业界主流是「固定 ROI + 文字指纹」

MuvLuvAssist 的 `maze/states.py` 是最直接的对照，它做的是**同一款游戏**的分类任务：

```python
# 每个页面元素写死一个 Box（1920x1013 基准分辨率）
_ACHIEVEMENTS_TITLE_BOX = Box(620, 40, 1300, 120)
_LEVEL_UP_BOX = Box(600, 175, 1320, 270)
_COMBAT_TOP_BOX = Box(1320, 5, 1780, 60)
_SUPPORT_TYPE_TITLE_BOX = Box(880, 220, 1480, 315)
```

`classify_screen` 的顺序：

1. **过渡帧优先**：整屏均值 >242 或 <12、或标准差 <18 直接判 TRANSITION，
   不做后续识别。这是最省事也最有效的第一步。
2. 有右上角 X → 弹窗（再按弹窗内文字细分促销/成就/购买）
3. 有 SKIP 按钮 → 战斗
4. **读左上角徽章文字**（`TOP_LEFT_BADGE_BOX`），按关键词分流：
   `select helper` / `tune-up` / `battle simulation` / `quest preparation` /
   `maze dive` / `extracurricular` / `tactical exercises`
5. 标题兜底：`SELECT RELIC` / `SELECT ROUTE` / `SEARCH RESULTS`
6. 再兜底：`VICTORY` / `DEFEAT` 关键词

关键设计：

- **OCR 结果按 Box 缓存**（`read_text_cached`），同一帧内同一区域只识别一次。
  一次分类要读 10+ 个区域，不缓存会重复跑 OCR。
- **固定 ROI 而不是整屏 OCR**：每个 Box 都很小，识别快且不会被页面其他文字干扰。
- **顺序即优先级**，从「最不可能误判的特征」排到「最可能混淆的」。

对比本项目：

| 项 | MuvLuvAssist | 本项目 |
| --- | --- | --- |
| 坐标基准 | 1920x1013 固定基准，按比例缩放 | 归一化 0..1 |
| 分类依据 | 固定 ROI + 文字关键词 | 分区文字指纹 + 颜色兜底 |
| 分区数量 | 每个页面一个专属 Box | 4 个通用区（title/cave/hud/action） |
| OCR 缓存 | 按 Box 缓存 | 按区缓存 |
| 过渡帧 | 均值/标准差判定，优先 | 整屏白占比判定 |
| 颜色 | 少量（粉 CTA、暗色分割） | 主力（SHOP/BATTLE 唯一特征前置） |

**值得吸收的一点**：MuvLuvAssist 的「过渡帧优先」判据比我们的更细——
它用**灰度标准差**而不是单一颜色占比，能识别「灰蒙蒙的渐变淡出帧」，
我们目前只看白像素比例，对深色淡出可能漏判。

**不建议照搬的一点**：它的固定 Box 是 1920x1013 基准、按比例缩放。
本项目已经用归一化坐标 + 分区，分辨率无关性更好；改成固定 Box 反而退步。

## 三、按键操作

MuvLuvAssist 的按键实现要点（本项目目前不用键盘，记录备查）：

- 发 **DirectInput 扫描码**（`MapVirtualKey` + `KEYEVENTF_SCANCODE`），
  不是虚拟键码。Unity 的旧 Input Manager 轮询的是扫描码层。
- 扫描码表外的字符回退到 `KEYEVENTF_UNICODE`。
- 按下与释放可拆分（`key_down` / `key_up`），支持长按和组合键。
- 打字前把输入法切到英文并关 IME，否则字母被中文候选窗吃掉。

本项目当前完全用鼠标点击驱动，没有键盘输入需求。若将来需要（比如快捷键跳过），
按上面三条做，不要直接 `keybd_event` 发虚拟键码。

## 四、截图

| 方案 | 本项目 | 说明 |
| --- | --- | --- |
| PrintWindow + PW_RENDERFULLCONTENT | 主力 | 遮挡可用，33ms/帧 |
| BitBlt | 备选 | 20ms/帧，但被遮挡会抓到遮挡物 |
| Windows Graphics Capture | 未采用 | 更快更真实，但要 WinRT 绑定，破坏零依赖 |

Qirabot 也是 PrintWindow 优先、GPU 合成窗口回退到屏幕抓取，与本项目一致。
WGC 的收益在当前场景不成立：33ms 一帧远快于页面切换间隔（数百毫秒），
瓶颈不在截图。

## 五、结论

| 方案 | 是否采纳 | 理由 |
| --- | --- | --- |
| 置前 + SendInput | 已在用 | 改成「不在前台就暂停」，符合不打扰要求 |
| 移动窗口到光标下 | 不采纳 | 改窗口位置和透明度，对全屏不适用，观感差 |
| 进程内桥接 | 不采纳 | 需改游戏，违背外部非侵入目标 |
| 虚拟 HID | 不采纳 | 要装内核驱动，本机不解决任何现有问题 |
| UIA 控件树 | 已实测不可行 | 子 HWND 数量为 0 |
| 固定 ROI + 文字指纹 | 已用同类做法 | 我们的归一化分区更适合分辨率变化 |
| 过渡帧灰度标准差判据 | **可吸收** | 比单一白像素占比更稳，见下 |
| DirectInput 扫描码按键 | 备查 | 当前无键盘需求 |

## 六、可落地的改进项

评估后**没有需要落地的改进**。逐条说明：

### 过渡帧灰度标准差判据：实测收益不成立

MuvLuvAssist 用「灰度均值 >242 或 <12、或标准差 <18」判过渡帧。理论上比
单一白像素占比更稳，所以实测验证了一遍：

| 场景 | 灰度均值 | 灰度标准差 | 当前判定 |
| --- | --- | --- | --- |
| 迷宫探索页 | 157.9 | 61.2 | maze_home |
| 首页 | 161.3 | 60.7 | home |
| 关卡菜单 | 152.6 | 61.1 | stage_menu |

正常页面 std 都在 60 左右，离阈值 18 有巨大余量，判据本身安全。
但采样 22 帧（60ms 间隔）观察「关卡菜单 → 迷宫探索」的切换，
**整个转场在 60ms 内完成**，中间没有任何 std 偏低的帧被捕捉到。

原因是本项目页面切换是瞬间切场景，不是 MuvLuvAssist 面对的那种淡入淡出。
既然抓不到过渡帧，加这条判据等于加了代码却永远不触发，属于无效复杂度。

结论：**不加**。当前整屏白占比判定已够用，实测 103 轮长跑零误判。

### 其余项

- 输入层不改：三条外部路径（置前还原 / 移动窗口 / 进程桥接）已穷举，
  当前选择与「不打扰」需求最匹配。
- 分类框架不改：91 个单测 + 103 轮长跑已覆盖，换框架的收益小于引入回归的风险。
- 键盘支持不加：当前流程纯鼠标驱动，无键盘需求。

## 七、一个实测发现（与本主题无关但值得记录）

调试期间游戏窗口被最小化，`pick_game_window` 直接返回 `None`，
因为它的过滤条件包含 `minimized == False`。这导致所有自动化脚本
在窗口最小化时抛 `AttributeError: 'NoneType' has no attribute 'client_origin'`。

这不是 bug——最小化的窗口本来就没法可靠截图。但报错信息不友好。
若要改进，应在 `pick_game_window` 返回 None 时给出明确提示
（「游戏窗口已最小化，请还原后再运行」），而不是让调用方拿到 None 崩掉。
已记录，未实施——属于体验优化，不影响功能正确性。
