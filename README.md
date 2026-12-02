# pairwise-fullscreen-cursor

## 领域

应用开发（桌面视频播放器 / 全屏播放 / 光标与控制栏交互）

## 主题

全屏光标与快捷键

## 题目给出的六个故障与修复方针

应用进入全屏播放后鼠标静止三秒自动隐藏光标，用户移动鼠标时光标没有立刻
出现、需要大幅移动；全屏退出时光标仍处于隐藏状态，桌面上的鼠标不可见，
用户以为系统卡死；多显示器下全屏只覆盖主屏，另一屏上鼠标移动会唤出光标
并显示控制栏、画面闪烁；触摸设备上全屏后手指点击不显示控制栏，只能靠
键盘退出；全屏切换动画期间连续按两次快捷键，应用在窗口化与全屏之间卡住。

要修的是六条原则，`desktop/fullcursor.py` 以**纯 Python（无第三方依赖）
的确定性仿真**逐条落地，六个修复原语与题目要求一一对应：

| 缺陷 | 入口 | 关键不变量 / 证据（`f(1)` 报告实算值） |
| --- | --- | --- |
| 微动不唤醒、要大幅移动 | `fsc_cursor_wake` | 固定策略“任意非零位移即唤醒”：8 次 1px 微动在第 0 个事件唤醒（`fixed.first_wake_event_index=0`、`first_wake_delta_px=1.0`）；旧 24px 门槛把 8 次微动全吞（`legacy.non_waking_events=8`），直到第 9 个 48px 大移动才醒（`legacy.first_wake_event_index=8`）。11 个边界探针（1/2/3/8/12/23/24/25/48px 与 8×3px 脉冲）逐条对照 |
| 退出后光标仍隐藏、像系统卡死 | `fsc_restore_on_exit` | 退出同刻无条件 `force_restore`：可见=True、`system_suppressed=False`、抑制深度归零、空闲定时器取消、强制恢复计数=1，且发生在 250ms 动画结束之前（`immediate.fsm_state=EXITING`）；排空到 9000ms 仍可见、窗口化不自动隐藏。旧条件式软恢复在“空闲已隐藏”路径是 no-op，`legacy.after_drain.desktop_cursor_visible=False`。Escape 路径与重复恢复幂等探针 |
| 副屏移动唤出覆盖层、画面闪烁 | `fsc_multi_screen` | 全屏主窗口矩形=主屏 `[0,0,1920,1080]`（`FS_MAIN_RECT`），指针先做主窗口命中测试；右屏 6 次移动全部 `counted=False`、`outside_ignored=6`、光标/栏保持隐藏、唤醒 0 次。闪烁探针（副屏移动落在 3100/6200/9300ms）：固定路径副屏唤出 0 次，旧全局监听 3 次唤出、2 个显隐循环。9 个几何采样点覆盖主屏边角、x=1920 边界、右屏、左屏负坐标、屏外 |
| 触摸点击不显示控制栏 | `fsc_touch_reveal` | 轻点分类（时长 ≤300ms 且位移 ≤10px slop）通过主窗口门控后走与鼠标相同的唤出+超时重置链路，并在触点放置光标标记：80ms/2px 点击后 `revealed=True`、光标与控制栏可见、marker=`{960,540}`、截止时刻重置为 6100，6099 可见/6100 再隐藏。旧实现无 touch 监听器（`taps_handled=0`），只有键盘 Escape 可用。6 个手势边界探针 + 副屏点击门控 |
| 动画期间连按两次快捷键卡住 | `fsc_toggle_fsm` | 权威四态状态机 `WINDOWED/ENTERING/FULLSCREEN/EXITING` + 合法迁移；动画中的第二次按键合并为单个 `pending-toggle`，动画完成后串行补做反向切换。canonical 双按（t=0、120ms，动画 250ms）状态路径 `[WINDOWED, ENTERING, FULLSCREEN, EXITING, WINDOWED]`，终态 WINDOWED、不卡、无非法迁移。旧“取消完成回调却不重新挂”竞态复刻出 `stuck=True`、`transitioning` 永久为真、后续按键被拒。三连按合并多余 1 次；单按落 FULLSCREEN；稳态再按回 WINDOWED；`transition_ms=0` 也收敛 |
| 超时不按活动重置、控制栏早藏 | `fsc_timeout_reset` | 唯一权威截止时刻 `last_activity + 3000ms`，鼠标/触摸/按键/滚轮任一被主窗口接纳的活动都替换旧定时器（generation 递增、`active_timer_count` 恒 1）。活动在 500/1400/2200/2800ms 后截止时刻依次为 3500/4400/5200/5800；3000 与 5799 仍可见，5800 准时隐藏，6000 活动唤醒并把截止推到 9000。旧堆叠定时器（初始+4 次活动=5 个）在 3000 就藏，距最后活动仅 200ms。四类活动矩阵与副屏不重置探针 |

九个生命周期入口把上述机制组装成流水线：`load_fullcursor`（宽松配置载入，
支持标量/dict/JSON 串/`k=v` 串/`{"path": ...}` JSON 文件）、
`build_fullcursor`（六场景实跑 + 26 步 canonical 时间线重放 + SHA-256
指纹）、`render_fullcursor`（14 个渲染节点的 HTML 覆盖层 + ASCII 布局 +
6 个关键状态帧）、`validate_fullcursor`（16 项不变量检查 + 10 个坏配置
探针、20 个结构化问题）、`metrics_fullcursor`（6/6 需求与扁平/`counters`
双份计数器，含 legacy 对照计数器）、`audit_fullcursor`（8 个阶段全 ok、
`violations=[]`、26 个事件轨迹）、`fallback_fullcursor`（8 类降级矩阵
全过，支持 `{"case": ...}` 与 `{"events": [...]}` 定制路由）、
`determinism_fullcursor`（build/scenarios/replay/metrics/render 五种操作、
N 次运行 SHA-256 全一致，跨进程哈希相同）、`replay_fullcursor`（默认重放
26 事件/8 迁移终态 WINDOWED；自定义事件序列宽容处理，坏事件结构化报错）。

## 目录

- `desktop/__init__.py`：空包标记
- `desktop/fullcursor.py`：15 个入口的完整确定性实现（纯标准库，约 3.0k 行），
  内含可直接驱动的 `FullscreenCursorController` / `FullscreenFSM` /
  `CursorModel` / `ControlBarModel` / `EventLog` 引擎，以及六个朴素旧行为
  对照模型（`legacy_wake_decisions`、`legacy_exit_sequence`、
  `legacy_global_pointer_run`、`LegacyTouchHandler`、
  `legacy_double_toggle`、`legacy_idle_timer_run`）
- `tests/test_fullcursor.py`：仓库自带 15 个参数化契约用例（原样未改）
- `tests/test_fullcursor_behavior.py`：205 个行为用例（参数化展开后），
  锁定六项修复与九条流水线，含 10 种畸形输入 × 15 入口的韧性矩阵
- `verify_behaviors.py`：仓库根独立自检，145 项检查，纯标准库，
  可在 `python3 -I` 隔离模式下运行
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q                 # 15 契约 + 205 行为 = 220 passed
python3 -I verify_behaviors.py       # 145 checks, 0 failures -> ALL PASS, exit 0
python -m desktop.fullcursor         # 打印 build 摘要 JSON
```

单独查看某个修复的数值报告：

```bash
python3 -c "import desktop.fullcursor as m; \
w=m.fsc_cursor_wake(1); print('wake', w['wake_first_event_index'], w['legacy']['first_wake_event_index'])"
# 期望输出：wake 0 8

python3 -c "import desktop.fullcursor as m; \
r=m.fsc_restore_on_exit(1)['fixed']['immediate']; print(r['cursor_visible'], r['force_restore_count'], r['idle_deadline_ms'])"
# 期望输出：True 1 None

python3 -c "import desktop.fullcursor as m; \
f=m.fsc_toggle_fsm(1)['canonical_double_press']; print(f['final_state'], f['state_path'])"
# 期望输出：WINDOWED ['WINDOWED', 'ENTERING', 'FULLSCREEN', 'EXITING', 'WINDOWED']

python3 -c "import json, desktop.fullcursor as m; \
print(json.dumps(m.build_fullcursor(1)['summary'], ensure_ascii=False, indent=2))"
```

## 调用约定

所有公开入口接受统一契约 `fn(1)`：返回内置确定性场景的富 dict（带 `ok`
与可断言字段，所有输出 JSON 安全）；也接受世界/配置 dict、JSON 字符串、
`k=v` 字符串、事件序列与 `*args/**kwargs`，对 `None`、畸形对象、越界
数值、损坏事件流都安全收敛而不抛异常。时间全部由调用方以毫秒显式传入
（`controller.pump(now)` / 各事件的 `t`），模块不读墙钟、不用随机源，
同输入跨进程 SHA-256 一致。

## 设计要点

- 六条修复共享同一个有状态控制器，而不是六段互不相干的演示数据：
  指针/触摸事件先过主窗口矩形门控，再进“活动 → 重置唯一超时 → 必要时
  唤出”的同一条链路；退出与 Escape 走同一个强制恢复点；快捷键走唯一
  FSM 入口。
- 报告里的 legacy 数字由独立的朴素模型在**同一脚本**上实跑得到
  （含事件队列取消竞态、定时器堆叠、全局指针监听、无触摸绑定），
  固定路径数字由真实控制器逐事件驱动得到；`validate_fullcursor` 的 16 项
  检查与 `verify_behaviors.py` 都会复核这些恒等式。
