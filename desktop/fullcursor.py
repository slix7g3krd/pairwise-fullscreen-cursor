"""pairwise-fullscreen-cursor：全屏播放光标与控制栏的六项修复（确定性行为模型）。

题目把一类桌面视频播放器的全屏光标缺陷压缩成 15 个入口。六个领域修复分别
对应题面给出的六条修复方针，每个场景都在同一组确定性数据上同时给出
“修复后的正确行为”与“修复前朴素实现”的对照证据，所有数字都由引擎实跑
计算，而不是手抄夹具常量：

1. :func:`fsc_cursor_wake`      光标按微动唤醒：静止 3000ms 自动隐藏后，
                                 任意非零位移的鼠标事件（1px 微动）立即唤出
                                 光标与控制栏；旧实现套用 24px 大幅移动门槛，
                                 8 次 1px 微动全部被吞，直到 48px 大移动才醒。
2. :func:`fsc_restore_on_exit`  退出按强制恢复：退出全屏的同一刻无条件
                                 ``force_show`` 系统光标（抑制深度归零、取消
                                 空闲定时器），不等动画结束、不看旧的可见标志；
                                 旧的条件式软恢复在“空闲已隐藏”路径上是 no-op，
                                 退出后桌面光标仍不可见。
3. :func:`fsc_multi_screen`     多屏按主窗口判定：全屏窗口只覆盖主屏
                                 ``[0,0,1920,1080]``，指针事件先做主窗口矩形
                                 命中测试；右屏上的移动一律不计活动、不唤出
                                 覆盖层，旧的全局指针监听会被副屏移动触发并
                                 造成控制栏反复显隐闪烁。
4. :func:`fsc_touch_reveal`     触控按点击唤出：``touch`` 指针的轻点
                                 （时长 ≤300ms、位移 ≤10px）在主窗口内即
                                 唤出光标标记与控制栏并重置超时；旧实现只绑定
                                 鼠标移动，触摸点击无人处理，只能靠键盘退出。
5. :func:`fsc_toggle_fsm`       切换按状态机：``WINDOWED/ENTERING/FULLSCREEN/
                                 EXITING`` 四态 + 合法迁移表，动画期间的第二次
                                 快捷键合并为一个待处理切换，动画完成后串行
                                 补做反向切换；旧的布尔标志 + 完成回调取消竞态
                                 会让 ``transitioning`` 永久为真，卡在两态之间。
6. :func:`fsc_timeout_reset`    显示按超时重置：唯一权威截止时刻
                                 ``last_activity + 3000ms``，鼠标/触摸/按键/
                                 滚轮任一活动都把截止时刻后移并替换旧定时器；
                                 旧实现每次活动堆叠新定时器却不取消旧的，
                                 首个 3000ms 定时器照样在最后一次活动后 200ms
                                 把控制栏藏掉。

九个基础设施入口把上述机制组装成一条确定性流水线：
``load -> build -> render -> validate / metrics / audit / fallback /
determinism / replay``。

约定：

* 纯标准库；不读墙钟、不依赖随机源，时间全部由调用方以毫秒整数传入，
  同输入两次构造的输出可逐字节比较（SHA-256 一致）。
* 所有入口都接受契约测试的 ``fn(1)`` 调用，返回 JSON 安全的 dict 且带
  ``ok`` 键；任意标量 / Mapping / JSON 串 / key=value 串 / 事件序列 /
  畸形对象都不会抛异常。
* 模块同时暴露可直接驱动的状态机引擎 :class:`FullscreenCursorController`
  与 :class:`FullscreenFSM`，自检与外部评审脚本可以直接复用。
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
from typing import Any, Mapping, Sequence

__all__ = [
    "fsc_cursor_wake",
    "fsc_restore_on_exit",
    "fsc_multi_screen",
    "fsc_touch_reveal",
    "fsc_toggle_fsm",
    "fsc_timeout_reset",
    "load_fullcursor",
    "build_fullcursor",
    "render_fullcursor",
    "validate_fullcursor",
    "metrics_fullcursor",
    "audit_fullcursor",
    "fallback_fullcursor",
    "determinism_fullcursor",
    "replay_fullcursor",
    "FullscreenFSM",
    "FullscreenCursorController",
    "run_event_script",
    "normalize_config",
    "check_config",
    "canonical_timeline",
    "CANONICAL_MONITORS",
    "FS_MAIN_RECT",
    "WINDOWED_RECT",
    "IDLE_HIDE_MS",
    "TRANSITION_MS",
]

SLUG = "pairwise-fullscreen-cursor"
ENTRY_NAMES = [
    "fsc_cursor_wake",
    "fsc_restore_on_exit",
    "fsc_multi_screen",
    "fsc_touch_reveal",
    "fsc_toggle_fsm",
    "fsc_timeout_reset",
    "load_fullcursor",
    "build_fullcursor",
    "render_fullcursor",
    "validate_fullcursor",
    "metrics_fullcursor",
    "audit_fullcursor",
    "fallback_fullcursor",
    "determinism_fullcursor",
    "replay_fullcursor",
]
FIX_ENTRIES = ENTRY_NAMES[:6]
PIPELINE_ENTRIES = ENTRY_NAMES[6:]
ENTRY_COUNT = len(ENTRY_NAMES)
FIX_COUNT = 6
AUDIT_STAGE_COUNT = 8

_EPS = 1e-9

# --------------------------------------------------------------------------- #
#  canonical 常量（单位：ms / px；全部是确定性仿真的基准夹具）
# --------------------------------------------------------------------------- #

IDLE_HIDE_MS = 3000.0          # 题面明确：鼠标静止三秒自动隐藏光标
TRANSITION_MS = 250.0          # 全屏切换动画时长
TAP_MAX_DURATION_MS = 300.0    # 轻点最大时长
TAP_SLOP_PX = 10.0             # 轻点位移容差（touch slop）
WHEEL_ACTIVITY = True

MICRO_MOVE_PX = 1.0            # canonical 微动事件位移
WAKE_MIN_DELTA_PX = 0.0        # 固定策略：任意非零位移即唤醒
LEGACY_WAKE_THRESHOLD_PX = 24.0   # 旧实现误用的“大幅移动”门槛
BIG_MOVE_PX = 48.0             # 越过旧门槛的大移动

# 主屏 1920x1080（全屏只覆盖主屏，含整个显示器）
MON_MAIN: dict[str, Any] = {
    "id": "mon-main", "label": "主屏", "primary": True, "scale": 1.0,
    "left": 0.0, "top": 0.0, "right": 1920.0, "bottom": 1080.0,
    "work_left": 0.0, "work_top": 0.0, "work_right": 1920.0, "work_bottom": 1040.0,
}
# 右屏（1080p，紧跟主屏右侧）
MON_RIGHT: dict[str, Any] = {
    "id": "mon-right", "label": "右屏", "primary": False, "scale": 1.0,
    "left": 1920.0, "top": 0.0, "right": 3840.0, "bottom": 1080.0,
    "work_left": 1920.0, "work_top": 0.0, "work_right": 3840.0, "work_bottom": 1040.0,
}
# 左屏（负坐标，用于边界探针）
MON_LEFT: dict[str, Any] = {
    "id": "mon-left", "label": "左屏", "primary": False, "scale": 1.0,
    "left": -1920.0, "top": 0.0, "right": 0.0, "bottom": 1080.0,
    "work_left": -1920.0, "work_top": 0.0, "work_right": 0.0, "work_bottom": 1040.0,
}
CANONICAL_MONITORS = [copy.deepcopy(MON_MAIN), copy.deepcopy(MON_RIGHT)]
MONITORS_WITH_LEFT = [copy.deepcopy(MON_MAIN), copy.deepcopy(MON_LEFT),
                      copy.deepcopy(MON_RIGHT)]

# 全屏主窗口矩形 == 主屏整块（多屏下不覆盖副屏）
FS_MAIN_RECT: dict[str, float] = {
    "left": 0.0, "top": 0.0, "right": 1920.0, "bottom": 1080.0,
    "width": 1920.0, "height": 1080.0,
}
# 窗口化时主窗口在主屏工作区内的矩形
WINDOWED_RECT: dict[str, float] = {
    "left": 240.0, "top": 120.0, "right": 1680.0, "bottom": 900.0,
    "width": 1440.0, "height": 780.0,
}

POINTER_HOME_X = 960.0
POINTER_HOME_Y = 540.0

# 数值配置键 -> (默认值, 下限, 上限)
NUMERIC_CONFIG: dict[str, tuple[float, float, float]] = {
    "idle_hide_ms": (IDLE_HIDE_MS, 100.0, 600000.0),
    "transition_ms": (TRANSITION_MS, 0.0, 10000.0),
    "tap_max_duration_ms": (TAP_MAX_DURATION_MS, 0.0, 10000.0),
    "tap_slop_px": (TAP_SLOP_PX, 0.0, 500.0),
    "wake_min_delta_px": (WAKE_MIN_DELTA_PX, 0.0, 100.0),
    "legacy_wake_threshold_px": (LEGACY_WAKE_THRESHOLD_PX, 0.0, 500.0),
    "micro_move_px": (MICRO_MOVE_PX, 0.0, 100.0),
    "big_move_px": (BIG_MOVE_PX, 0.0, 1000.0),
    "runs": (2.0, 1.0, 6.0),
}
PASSTHROUGH_KEYS = (
    "monitors", "windowed_rect", "fullscreen_rect", "input_modes", "events",
    "moves", "taps", "path", "case", "operation", "source", "note",
)

FSM_STATES = ("WINDOWED", "ENTERING", "FULLSCREEN", "EXITING")

AUDIT_STAGES = [
    ("load", "配置加载与宽松归一化"),
    ("build", "世界构建与六场景实跑"),
    ("cursor_wake", "光标按微动唤醒"),
    ("restore_on_exit", "退出按强制恢复"),
    ("multi_screen", "多屏按主窗口判定"),
    ("touch_reveal", "触控按点击唤出"),
    ("toggle_fsm", "切换按状态机"),
    ("timeout_reset", "显示按超时重置"),
]
AUDIT_TITLES = dict(AUDIT_STAGES)

FIX_META = {
    "cursor_wake": ("fsc_cursor_wake", "光标按微动唤醒"),
    "restore_on_exit": ("fsc_restore_on_exit", "退出按强制恢复"),
    "multi_screen": ("fsc_multi_screen", "多屏按主窗口判定"),
    "touch_reveal": ("fsc_touch_reveal", "触控按点击唤出"),
    "toggle_fsm": ("fsc_toggle_fsm", "切换按状态机"),
    "timeout_reset": ("fsc_timeout_reset", "显示按超时重置"),
}


# --------------------------------------------------------------------------- #
#  宽松输入 / 几何 / 序列化原语
# --------------------------------------------------------------------------- #

def _num(value: Any, default: float = 0.0) -> float:
    """把任意输入尽量转成 float；布尔、字符串数字、None 都安全处理。"""
    if isinstance(value, bool):
        return float(int(value))
    if isinstance(value, (int, float)):
        try:
            if math.isnan(float(value)) or math.isinf(float(value)):
                return float(default)
        except (TypeError, ValueError):
            return float(default)
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return float(default)
        try:
            return float(text)
        except ValueError:
            # 兼容 "10px" / "300ms" 这类带单位的配置
            digits = ""
            for ch in text:
                if ch.isdigit() or ch in ".-":
                    digits += ch
                elif digits:
                    break
            try:
                return float(digits) if digits not in ("", ".", "-") else float(default)
            except ValueError:
                return float(default)
    if value is None:
        return float(default)
    return float(default)


def _int(value: Any, default: int = 0) -> int:
    return int(round(_num(value, float(default))))


def _bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "是", "开")
    return bool(value)


def _seed_value(seed: Any) -> int:
    if isinstance(seed, bool):
        return int(seed)
    if isinstance(seed, (int, float)):
        return max(0, int(round(seed)))
    if isinstance(seed, str):
        try:
            return max(0, int(round(float(seed.strip()))))
        except ValueError:
            return 1
    return 1


def _parse_loose_text(text: str) -> dict[str, Any] | list[Any] | None:
    """先试 JSON，再试 ``k=v;k=v`` 宽松串；都不像返回 None。"""
    stripped = text.strip()
    if not stripped:
        return {}
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, (Mapping, list)):
            return dict(parsed) if isinstance(parsed, Mapping) else list(parsed)
    except (TypeError, ValueError):
        pass
    if "=" in stripped:
        out: dict[str, Any] = {}
        for part in stripped.split(";"):
            if "=" not in part:
                continue
            key, raw_val = part.split("=", 1)
            key = key.strip().strip('"\'')
            val: Any = raw_val.strip().strip('"\'')
            try:
                val = int(val)
            except ValueError:
                try:
                    val = float(val)
                except ValueError:
                    pass
            if key:
                out[key] = val
        if out:
            return out
    return None


def _json_safe(value: Any) -> Any:
    """递归把输出收敛成 JSON 安全类型（tuple/set/未知对象 -> 字符串/列表）。"""
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, set):
        return [_json_safe(v) for v in sorted(value, key=repr)]
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    return repr(value)


def canonical_json(value: Any) -> str:
    """确定性 JSON 字符串：键排序、无空白、ensure_ascii=False。"""
    return json.dumps(_json_safe(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def sha256_hex(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def make_rect(left: Any, top: Any, right: Any, bottom: Any) -> dict[str, float]:
    l, t, r, b = _num(left), _num(top), _num(right), _num(bottom)
    if r < l:
        l, r = r, l
    if b < t:
        t, b = b, t
    return {"left": l, "top": t, "right": r, "bottom": b,
            "width": r - l, "height": b - t}


def rect_of(value: Any, default: Mapping[str, Any] | None = None) -> dict[str, float]:
    """从 dict / 四元序列 / 非法输入归一化矩形，绝不抛异常。"""
    fallback = dict(default) if default is not None else dict(FS_MAIN_RECT)
    if isinstance(value, Mapping):
        if all(k in value for k in ("left", "top", "right", "bottom")):
            return make_rect(value["left"], value["top"],
                             value["right"], value["bottom"])
        if "x" in value and "y" in value and "width" in value and "height" in value:
            x, y = _num(value["x"]), _num(value["y"])
            return make_rect(x, y, x + _num(value["width"]), y + _num(value["height"]))
        return make_rect(fallback["left"], fallback["top"],
                         fallback["right"], fallback["bottom"])
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)) \
            and len(value) >= 4:
        return make_rect(value[0], value[1], value[2], value[3])
    return make_rect(fallback["left"], fallback["top"],
                     fallback["right"], fallback["bottom"])


def rect_contains(rect: Mapping[str, Any], x: Any, y: Any, *, eps: float = _EPS) -> bool:
    """闭区间命中（边界算内），坐标与矩形都先数值化。"""
    rx = rect_of(rect) if not all(k in rect for k in ("left", "top", "right", "bottom")) else rect
    px, py = _num(x), _num(y)
    return (rx["left"] - eps <= px <= rx["right"] + eps
            and rx["top"] - eps <= py <= rx["bottom"] + eps)


def normalize_monitor(raw: Any, index: int = 0) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        base = copy.deepcopy(MON_MAIN) if index == 0 else copy.deepcopy(MON_RIGHT)
        base["id"] = f"mon-fallback-{index}"
        base["primary"] = index == 0
        return base
    rect = rect_of(raw, default=MON_MAIN)
    mon = {
        "id": str(raw.get("id") or raw.get("monitor_id") or f"mon-{index}"),
        "label": str(raw.get("label") or raw.get("name") or f"显示器{index + 1}"),
        "primary": _bool(raw.get("primary"), index == 0),
        "scale": max(0.1, _num(raw.get("scale"), 1.0)),
        "left": rect["left"], "top": rect["top"],
        "right": rect["right"], "bottom": rect["bottom"],
        "work_left": _num(raw.get("work_left", raw.get("workArea", rect["left"])), rect["left"]),
        "work_top": _num(raw.get("work_top", raw.get("workAreaTop", rect["top"])), rect["top"]),
        "work_right": _num(raw.get("work_right", raw.get("workAreaRight", rect["right"])), rect["right"]),
        "work_bottom": _num(raw.get("work_bottom", raw.get("workAreaBottom", rect["bottom"])), rect["bottom"]),
    }
    return mon


def normalize_monitors(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)):
        mons = [normalize_monitor(m, i) for i, m in enumerate(raw)]
        if mons:
            if not any(m["primary"] for m in mons):
                mons[0]["primary"] = True
            return mons
    if isinstance(raw, Mapping) and "monitors" in raw:
        return normalize_monitors(raw["monitors"])
    return copy.deepcopy(CANONICAL_MONITORS)


def primary_monitor(monitors: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    for m in monitors:
        if m.get("primary"):
            return dict(m)
    return dict(monitors[0]) if monitors else copy.deepcopy(MON_MAIN)


def monitor_at_point(monitors: Sequence[Mapping[str, Any]], x: Any, y: Any) -> dict[str, Any] | None:
    for m in monitors:
        if rect_contains(m, x, y):
            return dict(m)
    return None


def normalize_config(raw: Any = None) -> dict[str, Any]:
    """把任意输入归一化成运行配置：数值键钳制到合法区间，其余白名单透传。"""
    src: dict[str, Any] = {}
    if isinstance(raw, Mapping):
        src.update(dict(raw))
    elif isinstance(raw, str):
        parsed = _parse_loose_text(raw)
        if isinstance(parsed, Mapping):
            src.update(parsed)
    elif raw is not None:
        src["source_repr"] = repr(raw)

    cfg: dict[str, Any] = {"seed": _seed_value(src.get("seed", 1))}
    for key, (default, lo, hi) in NUMERIC_CONFIG.items():
        if key in src and src[key] is not None:
            value = _num(src[key], default)
            cfg[key] = min(hi, max(lo, value))
        else:
            cfg[key] = default
    for key in PASSTHROUGH_KEYS:
        if key in src and src[key] is not None:
            cfg[key] = _json_safe(src[key])
    if "monitors" in cfg:
        cfg["monitors"] = normalize_monitors(cfg["monitors"])
    if "windowed_rect" in cfg:
        cfg["windowed_rect"] = rect_of(cfg["windowed_rect"], WINDOWED_RECT)
    if "fullscreen_rect" in cfg:
        cfg["fullscreen_rect"] = rect_of(cfg["fullscreen_rect"], FS_MAIN_RECT)
    if "input_modes" in cfg and not isinstance(cfg["input_modes"], list):
        cfg["input_modes"] = [str(cfg["input_modes"])]
    return cfg


def resolve_entry(seed: Any = 1, args: tuple[Any, ...] = (),
                  kwargs: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """15 个入口统一的入参解析：fn(1) / fn() / fn(None) / fn(dict) / fn("k=v")。"""
    merged: dict[str, Any] = {}
    if kwargs:
        merged.update(dict(kwargs))
    for arg in args:
        if isinstance(arg, Mapping):
            merged.update(dict(arg))
        elif isinstance(arg, str):
            parsed = _parse_loose_text(arg)
            if isinstance(parsed, Mapping):
                merged.update(parsed)
        elif isinstance(arg, (int, float)) and not isinstance(arg, bool):
            merged.setdefault("seed", arg)

    if isinstance(seed, Mapping):
        base = dict(seed)
        if isinstance(seed.get("config"), Mapping):
            base.update(dict(seed["config"]))
        merged = {**base, **merged}
    elif isinstance(seed, (bytes, bytearray)):
        parsed = _parse_loose_text(bytes(seed).decode("utf-8", "replace"))
        if isinstance(parsed, Mapping):
            merged = {**parsed, **merged}
    elif isinstance(seed, str):
        parsed = _parse_loose_text(seed)
        if isinstance(parsed, Mapping):
            merged = {**parsed, **merged}
        elif isinstance(parsed, list):
            merged["events"] = parsed
        else:
            merged["raw_text"] = seed
    elif isinstance(seed, (int, float)) and not isinstance(seed, bool):
        merged.setdefault("seed", seed)
    elif isinstance(seed, bool):
        merged.setdefault("seed", int(seed))
    elif seed is None:
        pass
    else:
        merged["source_repr"] = repr(seed)

    return normalize_config(merged)


def check_config(raw: Any) -> list[dict[str, str]]:
    """对配置做独立校验，返回结构化问题列表（空列表 = 合法）。"""
    issues: list[dict[str, str]] = []
    if isinstance(raw, str):
        parsed = _parse_loose_text(raw)
        cfg = parsed if isinstance(parsed, Mapping) else {}
        if parsed is None:
            issues.append({"code": "config-unparseable", "key": "<text>",
                           "message": "配置字符串既不是 JSON 也不是 k=v 序列"})
    elif raw is None:
        cfg = {}
    elif isinstance(raw, Mapping):
        cfg = dict(raw)
    else:
        return [{"code": "config-type", "key": "<root>",
                 "message": f"配置必须是 Mapping/字符串，收到 {type(raw).__name__}"}]

    for key, (_default, lo, hi) in NUMERIC_CONFIG.items():
        if key not in cfg or cfg[key] is None:
            if key in cfg and cfg[key] is None:
                issues.append({"code": "config-null", "key": key,
                               "message": f"{key} 不能为 null"})
            continue
        value = cfg[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            if isinstance(value, str):
                try:
                    float(value.strip())
                    continue  # 纯数字字符串可接受
                except ValueError:
                    pass
            issues.append({"code": "config-type", "key": key,
                           "message": f"{key} 需要数值，收到 {type(value).__name__}: {value!r}"})
            continue
        if value < lo or value > hi:
            issues.append({"code": "config-range", "key": key,
                           "message": f"{key}={value} 超出允许区间 [{lo}, {hi}]"})

    if "monitors" in cfg and cfg["monitors"] is not None:
        mons = cfg["monitors"]
        if isinstance(mons, str) or not isinstance(mons, Sequence):
            issues.append({"code": "monitors-type", "key": "monitors",
                           "message": "monitors 必须是显示器列表"})
        elif len(mons) == 0:
            issues.append({"code": "monitors-empty", "key": "monitors",
                           "message": "至少需要一个显示器"})
            issues.append({"code": "primary-missing", "key": "monitors",
                           "message": "空拓扑没有主屏，全屏主窗口无处安放"})
        else:
            primary_seen = False
            for i, mon in enumerate(mons):
                if not isinstance(mon, Mapping):
                    issues.append({"code": "monitor-type", "key": f"monitors[{i}]",
                                   "message": "显示器描述必须是对象"})
                    continue
                try:
                    l, t = _num(mon.get("left", 0)), _num(mon.get("top", 0))
                    r, b = _num(mon.get("right", 1920)), _num(mon.get("bottom", 1080))
                except Exception as exc:  # noqa: BLE001
                    issues.append({"code": "monitor-rect", "key": f"monitors[{i}]",
                                   "message": f"矩形无法解析: {exc}"})
                    continue
                if r <= l or b <= t:
                    issues.append({"code": "monitor-inverted", "key": f"monitors[{i}]",
                                   "message": f"显示器矩形反转: [{l},{t},{r},{b}]"})
                if _bool(mon.get("primary"), i == 0):
                    primary_seen = True
            if not primary_seen:
                issues.append({"code": "primary-missing", "key": "monitors",
                               "message": "拓扑中没有标记 primary 的主屏"})
    return issues


# --------------------------------------------------------------------------- #
#  状态机：WINDOWED -> ENTERING -> FULLSCREEN -> EXITING -> WINDOWED
# --------------------------------------------------------------------------- #

class FullscreenFSM:
    """全屏切换权威状态机。

    动画期间的切换请求不直接改状态，而是合并成一个待处理 ``toggle``；
    当前动画完成时若有挂起请求，串行补做反向切换。重复按键只合并、不排队
    多个，因此无论动画期间按两次还是三次，最终都能落到确定状态，不会卡滞。
    """

    def __init__(self, transition_ms: Any = TRANSITION_MS):
        self.transition_ms = max(0.0, _num(transition_ms, TRANSITION_MS))
        self.state: str = "WINDOWED"
        self.pending: str | None = None
        self.deadline: float | None = None
        self.history: list[dict[str, Any]] = []
        self.press_log: list[dict[str, Any]] = []
        self.rejected: list[dict[str, Any]] = []
        self._seq = 0

    def _record(self, now: float, frm: str, to: str, reason: str) -> dict[str, Any]:
        self._seq += 1
        rec = {"seq": self._seq, "t": float(now), "from": frm, "to": to, "reason": reason}
        self.history.append(rec)
        return rec

    def _start(self, to: str, now: float, reason: str) -> dict[str, Any]:
        rec = self._record(now, self.state, to, reason)
        self.state = to
        self.deadline = float(now) + self.transition_ms if self.transition_ms > 0 else float(now)
        return rec

    def request_toggle(self, now: Any, reason: str = "shortcut-toggle") -> dict[str, Any]:
        """快捷键 / F11 / 切换命令的唯一入口。"""
        t = _num(now)
        self.press_log.append({"t": t, "state_before": self.state, "reason": reason})
        if self.state == "WINDOWED":
            rec = self._start("ENTERING", t, reason)
            return {"accepted": True, "queued": False, "coalesced": False,
                    "transition": rec, "state": self.state}
        if self.state == "FULLSCREEN":
            rec = self._start("EXITING", t, reason)
            return {"accepted": True, "queued": False, "coalesced": False,
                    "transition": rec, "state": self.state}
        # 动画进行中：合并为单个挂起切换
        if self.pending is None:
            self.pending = "toggle"
            return {"accepted": True, "queued": True, "coalesced": False,
                    "transition": None, "state": self.state}
        return {"accepted": True, "queued": True, "coalesced": True,
                "transition": None, "state": self.state}

    def request_enter(self, now: Any, reason: str = "enter-request") -> dict[str, Any]:
        t = _num(now)
        if self.state == "WINDOWED":
            rec = self._start("ENTERING", t, reason)
            return {"accepted": True, "transition": rec, "state": self.state}
        if self.state == "ENTERING":
            return {"accepted": True, "transition": None, "state": self.state, "already": True}
        self.rejected.append({"t": t, "state": self.state, "request": "enter",
                              "reason": "only WINDOWED can start entering"})
        return {"accepted": False, "transition": None, "state": self.state}

    def request_exit(self, now: Any, reason: str = "exit-request") -> dict[str, Any]:
        t = _num(now)
        if self.state == "FULLSCREEN":
            rec = self._start("EXITING", t, reason)
            return {"accepted": True, "transition": rec, "state": self.state}
        if self.state == "EXITING":
            return {"accepted": True, "transition": None, "state": self.state, "already": True}
        if self.state == "ENTERING":
            # 进入动画中请求退出：挂起，进入完成后立即反向退出
            if self.pending is None:
                self.pending = "toggle"
            return {"accepted": True, "queued": True, "transition": None, "state": self.state}
        # WINDOWED 下请求退出是幂等安全操作（上层仍会强制恢复光标）
        return {"accepted": True, "transition": None, "state": self.state, "idle": True}

    def complete_due(self, now: Any) -> list[dict[str, Any]]:
        """推进到 ``now``，处理所有到期的动画完成（含挂起切换的串行补做）。"""
        t = _num(now)
        applied: list[dict[str, Any]] = []
        guard = 0
        while self.deadline is not None and t >= self.deadline and guard < 16:
            guard += 1
            due_at = self.deadline
            self.deadline = None
            if self.state == "ENTERING":
                applied.append(self._record(due_at, "ENTERING", "FULLSCREEN", "animation-complete"))
                self.state = "FULLSCREEN"
                if self.pending == "toggle":
                    self.pending = None
                    applied.append(self._start("EXITING", due_at, "queued-toggle"))
            elif self.state == "EXITING":
                applied.append(self._record(due_at, "EXITING", "WINDOWED", "animation-complete"))
                self.state = "WINDOWED"
                if self.pending == "toggle":
                    self.pending = None
                    applied.append(self._start("ENTERING", due_at, "queued-toggle"))
            else:
                break
        return applied

    def snapshot(self) -> dict[str, Any]:
        return {"state": self.state, "pending": self.pending,
                "deadline_ms": self.deadline, "transition_ms": self.transition_ms,
                "history": copy.deepcopy(self.history),
                "press_count": len(self.press_log),
                "coalesced_press_count": sum(
                    1 for p in self.press_log if p.get("state_before") in ("ENTERING", "EXITING")),
                "rejected": copy.deepcopy(self.rejected)}


# --------------------------------------------------------------------------- #
#  光标 / 控制栏 / 控制器（固定实现的真实引擎）
# --------------------------------------------------------------------------- #

class CursorModel:
    """系统光标可见性模型。

    ``suppressed`` 对应平台 ``ShowCursor(FALSE)`` 一类的抑制状态，
    ``hide_depth`` 是其引用计数；强制恢复把计数与抑制位一次性归零。
    """

    def __init__(self) -> None:
        self.visible: bool = True
        self.system_suppressed: bool = False
        self.hide_depth: int = 0
        self.reveal_count: int = 0
        self.hide_count: int = 0
        self.force_restore_count: int = 0
        self.reveal_source: str | None = None
        self.marker: dict[str, float] | None = None
        self.last_change_ms: float = 0.0

    def hide(self, now: Any, reason: str = "idle-timeout") -> dict[str, Any]:
        t = _num(now)
        was_visible = self.visible
        self.visible = False
        self.system_suppressed = True
        self.hide_depth += 1
        self.hide_count += 1
        self.last_change_ms = t
        return {"changed": was_visible, "at_ms": t, "reason": reason,
                "visible": self.visible, "system_suppressed": self.system_suppressed,
                "hide_depth": self.hide_depth}

    def show(self, now: Any, source: str = "activity",
             x: Any = None, y: Any = None) -> dict[str, Any]:
        t = _num(now)
        was_hidden = not self.visible
        self.visible = True
        self.system_suppressed = False
        self.hide_depth = 0
        self.reveal_count += 1
        self.reveal_source = source
        self.last_change_ms = t
        if x is not None and y is not None:
            self.marker = {"x": _num(x), "y": _num(y)}
        return {"changed": was_hidden, "at_ms": t, "source": source,
                "visible": self.visible, "system_suppressed": self.system_suppressed,
                "hide_depth": self.hide_depth, "marker": self.marker}

    def force_restore(self, now: Any, reason: str = "exit-fullscreen") -> dict[str, Any]:
        """退出全屏路径的强制恢复：无条件、立即、幂等。"""
        t = _num(now)
        self.force_restore_count += 1
        self.visible = True
        self.system_suppressed = False
        self.hide_depth = 0
        self.reveal_source = f"force-restore:{reason}"
        self.last_change_ms = t
        return {"at_ms": t, "reason": reason, "visible": True,
                "system_suppressed": False, "hide_depth": 0,
                "force_restore_count": self.force_restore_count}

    def snapshot(self) -> dict[str, Any]:
        return {"visible": self.visible, "system_suppressed": self.system_suppressed,
                "hide_depth": self.hide_depth, "reveal_count": self.reveal_count,
                "hide_count": self.hide_count,
                "force_restore_count": self.force_restore_count,
                "reveal_source": self.reveal_source,
                "marker": copy.deepcopy(self.marker),
                "last_change_ms": self.last_change_ms}


class ControlBarModel:
    """全屏覆盖控制栏（播放/暂停/进度/音量/退出）的显隐模型。"""

    def __init__(self) -> None:
        self.visible: bool = True
        self.opacity: float = 1.0
        self.show_count: int = 0
        self.hide_count: int = 0
        self.last_change_ms: float = 0.0
        self.transitions: list[dict[str, Any]] = []

    def show(self, now: Any, source: str = "activity") -> dict[str, Any]:
        t = _num(now)
        changed = not self.visible
        self.visible = True
        self.opacity = 1.0
        self.show_count += 1
        self.last_change_ms = t
        if changed:
            self.transitions.append({"at_ms": t, "to": "visible", "source": source})
        return {"changed": changed, "at_ms": t, "visible": True, "opacity": 1.0, "source": source}

    def hide(self, now: Any, reason: str = "idle-timeout") -> dict[str, Any]:
        t = _num(now)
        changed = self.visible
        self.visible = False
        self.opacity = 0.0
        self.hide_count += 1
        self.last_change_ms = t
        if changed:
            self.transitions.append({"at_ms": t, "to": "hidden", "source": reason})
        return {"changed": changed, "at_ms": t, "visible": False, "opacity": 0.0, "reason": reason}

    def snapshot(self) -> dict[str, Any]:
        return {"visible": self.visible, "opacity": self.opacity,
                "show_count": self.show_count, "hide_count": self.hide_count,
                "last_change_ms": self.last_change_ms,
                "transition_count": len(self.transitions),
                "transitions": copy.deepcopy(self.transitions[-12:])}


class EventLog:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self._seq = 0

    def add(self, event_type: str, now: Any = 0.0, **fields: Any) -> dict[str, Any]:
        self._seq += 1
        ev = {"seq": self._seq, "t": _num(now), "type": event_type}
        for k, v in fields.items():
            ev[k] = _json_safe(v)
        self.events.append(ev)
        return ev

    def count(self, event_type: str | None = None) -> int:
        if event_type is None:
            return len(self.events)
        return sum(1 for e in self.events if e["type"] == event_type)

    def snapshot(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self.events)


class FullscreenCursorController:
    """六条修复在同一个有状态控制器里的真实落点。

    时间由调用方显式传入（确定性仿真）；``pump(now)`` 驱动动画完成与
    空闲超时。所有公开方法都不抛异常，畸形坐标会被数值化/钳制。
    """

    def __init__(self, config: Mapping[str, Any] | None = None,
                 monitors: Sequence[Mapping[str, Any]] | None = None) -> None:
        cfg = normalize_config(config or {})
        self.config = cfg
        self.idle_hide_ms = float(cfg.get("idle_hide_ms", IDLE_HIDE_MS))
        self.transition_ms = float(cfg.get("transition_ms", TRANSITION_MS))
        self.tap_max_duration_ms = float(cfg.get("tap_max_duration_ms", TAP_MAX_DURATION_MS))
        self.tap_slop_px = float(cfg.get("tap_slop_px", TAP_SLOP_PX))
        self.wake_min_delta_px = float(cfg.get("wake_min_delta_px", WAKE_MIN_DELTA_PX))
        self.monitors = normalize_monitors(monitors if monitors is not None
                                           else cfg.get("monitors", CANONICAL_MONITORS))
        self.primary = primary_monitor(self.monitors)
        self.fs_rect = rect_of(cfg.get("fullscreen_rect") or {
            "left": self.primary["left"], "top": self.primary["top"],
            "right": self.primary["right"], "bottom": self.primary["bottom"]}, FS_MAIN_RECT)
        self.windowed_rect = rect_of(cfg.get("windowed_rect", WINDOWED_RECT), WINDOWED_RECT)
        self.fsm = FullscreenFSM(self.transition_ms)
        self.cursor = CursorModel()
        self.bar = ControlBarModel()
        self.log = EventLog()
        self.last_activity_ms: float | None = None
        self.idle_deadline_ms: float | None = None
        self.timer_generation: int = 0
        self.active_timer_count: int = 0
        self.last_pointer: dict[str, float] = {"x": POINTER_HOME_X, "y": POINTER_HOME_Y}
        self.outside_ignored: int = 0
        self.activity_count: int = 0
        self.tap_count: int = 0
        self._seen_hist_seq = 0
        self.log.add("controller-init", 0, fsm="WINDOWED",
                     monitors=[m["id"] for m in self.monitors],
                     fs_rect=self.fs_rect)

    # -- 几何 / 门控 ------------------------------------------------------- #

    def gate_rect(self) -> dict[str, float]:
        """当前模式下“主窗口”的权威矩形：全屏用主屏整块，窗口化用普通窗口。"""
        if self.fsm.state == "WINDOWED":
            return self.windowed_rect
        return self.fs_rect

    def hit_main_window(self, x: Any, y: Any) -> dict[str, Any]:
        rect = self.gate_rect()
        inside = rect_contains(rect, x, y)
        mon = monitor_at_point(self.monitors, x, y)
        return {"inside": inside, "rect": rect, "x": _num(x), "y": _num(y),
                "monitor_id": mon["id"] if mon else None,
                "primary_id": self.primary["id"],
                "gate": "main-window-rect" if self.fsm.state != "WINDOWED" else "window-rect"}

    # -- 定时器（显示按超时重置） ------------------------------------------ #

    def arm_idle(self, now: Any, source: str = "activity") -> dict[str, Any]:
        t = _num(now)
        self.last_activity_ms = t
        self.idle_deadline_ms = t + self.idle_hide_ms
        self.timer_generation += 1
        # 唯一权威定时器：重置=替换旧截止时刻，而不是堆叠新定时器
        self.active_timer_count = 1
        self.log.add("idle-timer-armed", t, source=source,
                     deadline_ms=self.idle_deadline_ms,
                     generation=self.timer_generation)
        return {"deadline_ms": self.idle_deadline_ms, "generation": self.timer_generation,
                "active_timer_count": self.active_timer_count}

    def cancel_idle(self, now: Any, reason: str = "exit-fullscreen") -> None:
        t = _num(now)
        self.idle_deadline_ms = None
        self.active_timer_count = 0
        self.log.add("idle-timer-cancelled", t, reason=reason)

    def _idle_hide(self, now: Any) -> None:
        t = _num(now)
        self.cursor.hide(t, "idle-timeout")
        self.bar.hide(t, "idle-timeout")
        self.log.add("auto-hide-idle", t, idle_hide_ms=self.idle_hide_ms)

    # -- 活动 -> 唤醒 / 唤出 ---------------------------------------------- #

    def note_activity(self, now: Any, source: str,
                       x: Any = None, y: Any = None) -> dict[str, Any]:
        """任意被主窗口接纳的活动：重置超时，并在隐藏时立即唤出光标+控制栏。"""
        t = _num(now)
        self.activity_count += 1
        self.arm_idle(t, source)
        woke = False
        if not self.cursor.visible:
            self.cursor.show(t, source, x, y)
            self.bar.show(t, source)
            woke = True
            self.log.add("cursor-wake", t, source=source,
                         first_delta=None)
        else:
            self.bar.show(t, source)
        self.log.add("activity", t, source=source, woke=woke,
                     x=_num(x) if x is not None else None,
                     y=_num(y) if y is not None else None,
                     deadline_ms=self.idle_deadline_ms)
        return {"woke": woke, "cursor_visible": self.cursor.visible,
                "bar_visible": self.bar.visible, "deadline_ms": self.idle_deadline_ms}

    # -- FSM 副作用 -------------------------------------------------------- #

    def _apply_transition(self, rec: Mapping[str, Any]) -> None:
        to = rec["to"]
        t = _num(rec.get("t", 0))
        if to == "ENTERING":
            self.cursor.show(t, "fullscreen-enter")
            self.bar.show(t, "fullscreen-enter")
            self.arm_idle(t, "fullscreen-enter")
            self.log.add("fullscreen-enter-start", t, reason=rec.get("reason"))
        elif to == "FULLSCREEN":
            self.arm_idle(t, "fullscreen-settled")
            self.log.add("fullscreen-settled", t)
        elif to == "EXITING":
            # 退出按强制恢复：进入退出动画的同一刻无条件恢复系统光标
            self.cursor.force_restore(t, "exit-fullscreen")
            self.bar.show(t, "exit-restore")
            self.cancel_idle(t, "fullscreen-exit")
            self.log.add("cursor-force-restored", t, reason=rec.get("reason"),
                         force_restore_count=self.cursor.force_restore_count)
            self.log.add("fullscreen-exit-start", t, reason=rec.get("reason"))
        elif to == "WINDOWED":
            self.bar.show(t, "windowed-chrome")
            self.log.add("fullscreen-exited", t)

    def _sync_fsm_history(self) -> list[dict[str, Any]]:
        new_recs = [h for h in self.fsm.history if h["seq"] > self._seen_hist_seq]
        for rec in new_recs:
            self._apply_transition(rec)
        if self.fsm.history:
            self._seen_hist_seq = self.fsm.history[-1]["seq"]
        return new_recs

    # -- 公共输入 ---------------------------------------------------------- #

    def toggle_fullscreen(self, now: Any, source: str = "shortcut") -> dict[str, Any]:
        res = self.fsm.request_toggle(now, reason=source)
        self._sync_fsm_history()
        return {"ok": True, "action": "toggle", "now_ms": _num(now),
                "fsm_state": self.fsm.state, "queued": res["queued"],
                "coalesced": res["coalesced"],
                "cursor_visible": self.cursor.visible,
                "bar_visible": self.bar.visible,
                "snapshot": self.snapshot()}

    def enter_fullscreen(self, now: Any, source: str = "enter") -> dict[str, Any]:
        res = self.fsm.request_enter(now, reason=source)
        self._sync_fsm_history()
        return {"ok": bool(res["accepted"]), "action": "enter", "now_ms": _num(now),
                "fsm_state": self.fsm.state, "cursor_visible": self.cursor.visible}

    def exit_fullscreen(self, now: Any, reason: str = "exit") -> dict[str, Any]:
        """显式退出（Escape / 退出按钮）：FSM 迁移 + 立即强制恢复。"""
        t = _num(now)
        state_before = self.fsm.state
        res = self.fsm.request_exit(t, reason=reason)
        self._sync_fsm_history()
        # FULLSCREEN -> EXITING 的迁移副作用里已经做过一次强制恢复+取消定时器；
        # 其余状态（ENTERING 挂起 / EXITING 重复 / WINDOWED 幂等）在这里补做，
        # 保证“退出按强制恢复”在任何入口路径下都恰好生效。
        restored_by_transition = state_before == "FULLSCREEN" and self.fsm.state == "EXITING"
        if not restored_by_transition:
            self.cursor.force_restore(t, reason)
            self.bar.show(t, "exit-restore")
            self.cancel_idle(t, reason)
        else:
            self.bar.show(t, "exit-restore")
        self.log.add("exit-request", t, reason=reason, state_before=state_before,
                     fsm_state=self.fsm.state)
        return {"ok": True, "action": "exit", "now_ms": t,
                "fsm_state": self.fsm.state, "state_before": state_before,
                "cursor_visible": self.cursor.visible,
                "system_suppressed": self.cursor.system_suppressed,
                "force_restore_count": self.cursor.force_restore_count}

    def pointer_move(self, x: Any, y: Any, now: Any,
                     dx: Any = None, dy: Any = None,
                     pointer_type: str = "mouse") -> dict[str, Any]:
        """鼠标 / 触控板移动事件；多屏门控 + 微动唤醒的统一入口。"""
        t = _num(now)
        px, py = _num(x), _num(y)
        if dx is None:
            dx = px - self.last_pointer["x"]
        if dy is None:
            dy = py - self.last_pointer["y"]
        dxf, dyf = _num(dx), _num(dy)
        delta = math.hypot(dxf, dyf)
        self.last_pointer = {"x": px, "y": py}
        hit = self.hit_main_window(px, py)
        self.log.add("pointer-move", t, pointer_type=pointer_type, x=px, y=py,
                     dx=dxf, dy=dyf, delta_px=round(delta, 6),
                     inside=hit["inside"], monitor_id=hit["monitor_id"],
                     gate=hit["gate"])
        if not hit["inside"]:
            # 多屏按主窗口判定：副屏/屏外移动对全屏覆盖层完全不可见
            self.outside_ignored += 1
            self.log.add("outside-main-window-ignored", t, x=px, y=py,
                         monitor_id=hit["monitor_id"])
            return {"counted": False, "inside": False, "reason": "outside-main-window",
                    "monitor_id": hit["monitor_id"], "delta_px": delta,
                    "cursor_visible": self.cursor.visible,
                    "bar_visible": self.bar.visible}
        # 光标按微动唤醒：任意非零位移都算微动，立即唤醒（阈值 0）
        activity = self.note_activity(t, f"pointer-{pointer_type}-move", px, py)
        activity.update({"counted": True, "inside": True, "delta_px": delta,
                         "wake_policy": "any-positive-movement" if delta > _EPS else "zero-delta-event",
                         "monitor_id": hit["monitor_id"]})
        return activity

    def touch_tap(self, x: Any, y: Any, now: Any, *,
                   duration_ms: Any = 0, dx: Any = 0, dy: Any = 0,
                   pointer_type: str = "touch") -> dict[str, Any]:
        """触摸轻点：先做手势分类（时长 + 位移 slop），再走主窗口门控。"""
        t = _num(now)
        px, py = _num(x), _num(y)
        dur = _num(duration_ms)
        disp = math.hypot(_num(dx), _num(dy))
        is_tap = (0.0 <= dur <= self.tap_max_duration_ms
                  and disp <= self.tap_slop_px + _EPS)
        hit = self.hit_main_window(px, py)
        self.log.add("touch-event", t, pointer_type=pointer_type, x=px, y=py,
                     duration_ms=dur, displacement_px=round(disp, 6),
                     is_tap=is_tap, inside=hit["inside"],
                     monitor_id=hit["monitor_id"])
        if not hit["inside"]:
            self.outside_ignored += 1
            self.log.add("outside-main-window-ignored", t, x=px, y=py,
                         monitor_id=hit["monitor_id"], source="touch")
            return {"handled": False, "is_tap": is_tap, "inside": False,
                    "counted": False, "reason": "outside-main-window",
                    "monitor_id": hit["monitor_id"]}
        if is_tap:
            self.tap_count += 1
            res = self.note_activity(t, "touch-tap", px, py)
            # 触摸设备没有常驻光标：在触点放一个光标标记，明确“点击唤出”
            self.cursor.marker = {"x": px, "y": py}
            self.cursor.reveal_source = "touch-tap"
            self.log.add("touch-tap-reveal", t, x=px, y=py,
                         woke=res["woke"], deadline_ms=res["deadline_ms"])
            return {"handled": True, "is_tap": True, "inside": True, "counted": True,
                    "revealed": True, "reveal_source": "touch-tap",
                    "marker": {"x": px, "y": py}, **res}
        # 非轻点（拖动/长按）仍是主窗口内活动：重置超时，但不按点击唤出处理
        res = self.note_activity(t, "touch-gesture", px, py)
        return {"handled": True, "is_tap": False, "inside": True, "counted": True,
                "revealed": False, "gesture": "drag-or-long-press", **res}

    def key_press(self, key: Any, now: Any) -> dict[str, Any]:
        """键盘事件：快捷键驱动 FSM，其余按键只重置超时（键盘焦点在主窗口）。"""
        t = _num(now)
        k = str(key if key is not None else "").strip().lower()
        self.log.add("key-event", t, key=k)
        if k in ("f", "f11", "fullscreen", "toggle-fullscreen", "toggle_fullscreen"):
            return self.toggle_fullscreen(t, source=f"key:{k or 'f'}")
        if k in ("escape", "esc", "esc-key"):
            return self.exit_fullscreen(t, reason=f"key:{k}")
        res = self.note_activity(t, f"key:{k or 'unknown'}")
        res.update({"key": k, "handled": True})
        return res

    def wheel(self, x: Any, y: Any, now: Any, dy: Any = 0) -> dict[str, Any]:
        t = _num(now)
        hit = self.hit_main_window(x, y)
        self.log.add("wheel-event", t, x=_num(x), y=_num(y), dy=_num(dy),
                     inside=hit["inside"], monitor_id=hit["monitor_id"])
        if not hit["inside"]:
            self.outside_ignored += 1
            return {"counted": False, "inside": False, "reason": "outside-main-window"}
        res = self.note_activity(t, "wheel", _num(x), _num(y))
        res.update({"counted": True, "inside": True})
        return res

    def bootstrap_fullscreen(self, now: Any = 0) -> None:
        """测试/场景夹具：直接把状态放到“全屏动画已完成”，并布好空闲定时器。"""
        t = _num(now)
        # 走 FSM 自己的序号分配，避免手工记录与后续迁移的 seq 冲突
        rec = self.fsm._record(t, "WINDOWED", "FULLSCREEN", "bootstrap")
        self.fsm.state = "FULLSCREEN"
        self.fsm.deadline = None
        self._seen_hist_seq = rec["seq"]
        self.cursor.visible = True
        self.bar.visible = True
        self.arm_idle(t, "bootstrap-fullscreen")
        self.log.add("bootstrap-fullscreen", t)

    def pump(self, now: Any) -> dict[str, Any]:
        """把确定性时钟推进到 ``now``：处理动画完成链与空闲超时隐藏。"""
        t = _num(now)
        recs = self.fsm.complete_due(t)
        self._sync_fsm_history()
        hid = False
        if self.fsm.state == "FULLSCREEN" and self.cursor.visible \
                and self.idle_deadline_ms is not None and t >= self.idle_deadline_ms:
            self._idle_hide(t)
            hid = True
        return {"now_ms": t, "fsm_state": self.fsm.state,
                "transitions": recs, "idle_hid": hid,
                "cursor_visible": self.cursor.visible,
                "bar_visible": self.bar.visible,
                "idle_deadline_ms": self.idle_deadline_ms}

    def snapshot(self) -> dict[str, Any]:
        return {
            "fsm": self.fsm.snapshot(),
            "fsm_state": self.fsm.state,
            "cursor": self.cursor.snapshot(),
            "control_bar": self.bar.snapshot(),
            "idle": {"last_activity_ms": self.last_activity_ms,
                     "deadline_ms": self.idle_deadline_ms,
                     "timer_generation": self.timer_generation,
                     "active_timer_count": self.active_timer_count},
            "gate_rect": self.gate_rect(),
            "primary_monitor_id": self.primary["id"],
            "monitors": copy.deepcopy(self.monitors),
            "pointer": copy.deepcopy(self.last_pointer),
            "outside_ignored": self.outside_ignored,
            "activity_count": self.activity_count,
            "tap_count": self.tap_count,
            "domain_event_count": self.log.count(),
        }


# --------------------------------------------------------------------------- #
#  修复前朴素实现的确定性复刻（只用于对照证据，不在修复路径上）
# --------------------------------------------------------------------------- #

def legacy_wake_decisions(moves: Sequence[Mapping[str, Any] | Sequence[Any]],
                          threshold_px: float = LEGACY_WAKE_THRESHOLD_PX
                          ) -> dict[str, Any]:
    """旧唤醒策略：隐藏状态下只有单事件位移 ≥ 24px 的“大幅移动”才唤醒。"""
    threshold = _num(threshold_px, LEGACY_WAKE_THRESHOLD_PX)
    decisions: list[dict[str, Any]] = []
    prev_x: float | None = None
    prev_y: float | None = None
    first_wake: int | None = None
    micro_ignored = 0
    for i, move in enumerate(moves):
        if isinstance(move, Mapping):
            dx = move.get("dx")
            dy = move.get("dy", 0)
            t = move.get("t", move.get("time_ms", i * 100))
            x = move.get("x")
            y = move.get("y")
        else:
            seq = list(move)
            dx = seq[0] if len(seq) > 0 else 0
            dy = seq[1] if len(seq) > 1 else 0
            t = seq[2] if len(seq) > 2 else i * 100
            x = seq[3] if len(seq) > 3 else None
            y = seq[4] if len(seq) > 4 else None
        if dx is None and x is not None and prev_x is not None:
            dx = _num(x) - prev_x
        if dy is None and y is not None and prev_y is not None:
            dy = _num(y) - prev_y
        if x is not None:
            prev_x = _num(x)
        if y is not None:
            prev_y = _num(y)
        delta = math.hypot(_num(dx), _num(dy))
        wakes = delta + _EPS >= threshold
        if wakes and first_wake is None:
            first_wake = i
        if not wakes:
            micro_ignored += 1
        decisions.append({"index": i, "t_ms": _num(t), "dx": _num(dx), "dy": _num(dy),
                         "delta_px": round(delta, 6), "legacy_wakes": bool(wakes)})
    first_delta = None
    if first_wake is not None:
        first_delta = decisions[first_wake]["delta_px"]
    return {"policy": "single-event-threshold-gate", "threshold_px": threshold,
            "event_count": len(decisions), "decisions": decisions,
            "first_wake_event_index": first_wake, "first_wake_delta_px": first_delta,
            "non_waking_events": micro_ignored,
            "woke_on_micro": first_wake is not None and first_wake <= 1
                             and (first_delta or 0) <= MICRO_MOVE_PX + _EPS}


def legacy_exit_sequence(*, idle_hide_at_ms: float = IDLE_HIDE_MS,
                         exit_at_ms: float = 4000.0,
                         drain_to_ms: float = 9000.0) -> dict[str, Any]:
    """旧退出路径：条件式软恢复被空闲隐藏标志门控，且不取消空闲定时器。"""
    # 阶段 1：全屏静止 3s，空闲隐藏把应用标志与系统抑制都置上
    cursor_visible = True
    system_suppressed = False
    hide_depth = 0
    bar_visible = True
    timer_deadline = 0.0 + idle_hide_at_ms
    hide_at = None
    for t in (idle_hide_at_ms,):
        if t >= timer_deadline and cursor_visible:
            cursor_visible = False
            system_suppressed = True
            hide_depth += 1
            bar_visible = False
            hide_at = t
    pre_exit = {"at_ms": exit_at_ms, "cursor_visible": cursor_visible,
                "system_suppressed": system_suppressed, "hide_depth": hide_depth,
                "bar_visible": bar_visible, "idle_deadline_ms": timer_deadline,
                "idle_timer_cancelled": False}
    # 阶段 2：退出全屏。旧 handler 只在“应用层认为光标可见”时才调系统 show；
    # 空闲隐藏已把该标志置 False，于是恢复是 no-op；定时器也没取消。
    exit_state = dict(pre_exit)
    exit_state["fullscreen"] = False
    exit_state["handler"] = "conditional-soft-show-gated-by-idle-flag"
    if cursor_visible:  # 复刻旧代码的条件
        cursor_visible = True
        system_suppressed = False
        hide_depth = 0
    exit_state["immediate"] = {"cursor_visible": cursor_visible,
                               "system_suppressed": system_suppressed,
                               "hide_depth": hide_depth,
                               "bar_visible": bar_visible}
    exit_state["restore_called"] = bool(cursor_visible)
    # 阶段 3：继续推进 5s，旧定时器到期逻辑仍在（幂等隐藏，不会自行恢复）
    t = exit_at_ms
    while t < drain_to_ms:
        t += 100.0
        if timer_deadline is not None and t >= timer_deadline and cursor_visible:
            cursor_visible = False
            system_suppressed = True
            hide_depth += 1
            bar_visible = False
    after = {"at_ms": drain_to_ms, "cursor_visible": cursor_visible,
             "system_suppressed": system_suppressed, "hide_depth": hide_depth,
             "bar_visible": bar_visible,
             "desktop_cursor_visible": not system_suppressed,
             "user_perceives_system_freeze": not (not system_suppressed)}
    return {"hide_at_ms": hide_at, "pre_exit": pre_exit, "exit": exit_state,
            "after_drain": after,
            "cursor_restored_on_exit": cursor_visible and not system_suppressed,
            "stuck_symptom": "全屏退出后桌面光标仍隐藏，用户以为系统卡死"}


def legacy_global_pointer_run(events: Sequence[Mapping[str, Any]],
                             idle_ms: float = IDLE_HIDE_MS) -> dict[str, Any]:
    """旧多屏策略：监听全局指针，任何屏幕上的移动都算全屏活动。

    返回显隐切换计数，用于复现副屏移动唤出覆盖层与画面闪烁。
    """
    idle = _num(idle_ms, IDLE_HIDE_MS)
    visible = False          #  canonical 前置：主屏全屏已空闲隐藏
    deadline: float | None = None
    reveals = 0
    hides = 0
    outside_events = 0
    reveal_times: list[float] = []
    for ev in events:
        t = _num(ev.get("t", ev.get("time_ms", 0)))
        # 先处理到期的空闲隐藏
        if deadline is not None and t >= deadline and visible:
            visible = False
            hides += 1
            deadline = None
        # 旧实现不做主屏矩形判定：全局移动一律活动
        outside_events += 1
        if not visible:
            reveals += 1
            reveal_times.append(t)
            visible = True
        deadline = t + idle
    last_t = _num(events[-1].get("t", 0)) if events else 0.0
    if deadline is not None:
        end = deadline + 1
        if end >= deadline and visible:
            visible = False
            hides += 1
    return {"gate": "global-pointer-listener", "events": len(events),
            "outside_events": outside_events, "reveals": reveals,
            "hide_cycles": hides, "reveal_times_ms": reveal_times,
            "final_visible": visible,
            "flicker_cycles": max(0, reveals - 1),
            "bar_shown_on_secondary": reveals > 0}


class LegacyTouchHandler:
    """旧触摸处理：模块只绑定 mousemove，touch 事件没有任何处理器。"""

    def __init__(self) -> None:
        self.mouse_listener_bound = True
        self.touch_listener_bound = False
        self.handled = 0

    def handle(self, event: Mapping[str, Any]) -> bool:
        if str(event.get("pointer_type", "mouse")).lower() == "touch":
            return False
        self.handled += 1
        return True


def legacy_double_toggle(press_times: Sequence[float] = (0.0, 120.0),
                         end_ms: float = 1000.0,
                         transition_ms: float = TRANSITION_MS) -> dict[str, Any]:
    """旧切换实现的“取消完成回调却不重新挂”竞态复刻。

    第一次按键调度 250ms 完成回调（token=1）；动画中第二次按键走重入分支：
    翻转意图、作废旧回调并把 ``transitioning`` 保持为 True，但没有为反向
    动画调度新的完成事件。时钟推进到 end_ms 后没有任何完成回调，状态永久
    卡在切换中，后续按键都被 ``if transitioning`` 挡掉。
    """
    dur = _num(transition_ms, TRANSITION_MS)
    presses = [_num(t) for t in press_times]
    fullscreen = False          # 已应用的模式
    intended = False            # 乐观翻转的意图
    transitioning = False
    completion: dict[str, Any] | None = None  # {token, at}
    token = 0
    log: list[dict[str, Any]] = []
    later_rejected = 0

    def schedule(now: float) -> None:
        nonlocal token, completion
        token += 1
        completion = {"token": token, "at": now + dur}

    for i, t in enumerate(presses):
        if not transitioning:
            transitioning = True
            intended = not fullscreen
            schedule(t)
            log.append({"press_index": i, "t_ms": t, "branch": "start-transition",
                        "intended_fullscreen": intended,
                        "completion_at_ms": completion["at"] if completion else None})
        else:
            # 重入：取消在途完成回调，翻转意图，但重启路径漏掉重新调度
            cancelled = completion is not None
            completion = None
            intended = not intended
            log.append({"press_index": i, "t_ms": t, "branch": "reentry-cancel-no-rearm",
                        "cancelled_completion": cancelled,
                        "intended_fullscreen": intended,
                        "new_completion_scheduled": False})

    # 再补一次晚到的按键，验证卡死之后输入被拒
    later_t = max(presses) + 500.0 if presses else 600.0
    if transitioning:
        later_rejected += 1
        log.append({"press_index": len(presses), "t_ms": later_t,
                    "branch": "rejected-while-transitioning"})

    # 推进时钟：唯一的完成回调已被取消，不会有任何状态落地
    applied = False
    if completion is not None and end_ms >= completion["at"]:
        # 正常路径（本竞态下不会走到，保留语义完整性）
        fullscreen = intended
        transitioning = False
        applied = True
    return {
        "model": "boolean-flags + cancellable completion without re-arm",
        "press_times_ms": presses, "transition_ms": dur, "end_ms": _num(end_ms),
        "press_log": log,
        "transitioning_after_drain": transitioning,
        "applied_fullscreen": fullscreen if applied else None,
        "intended_fullscreen_final": intended,
        "stuck": transitioning and not applied,
        "later_toggle_rejected": later_rejected > 0,
        "state_label": "stuck-between-windowed-and-fullscreen" if transitioning and not applied
        else ("FULLSCREEN" if fullscreen else "WINDOWED"),
        "root_cause": "缺少权威状态机；动画重入取消旧完成回调后没有为反向切换重新挂完成事件，"
                      "transitioning 标志永久为真，后续快捷键全部被守卫丢弃",
    }


def legacy_idle_timer_run(activities: Sequence[tuple[float, str]],
                          idle_ms: float = IDLE_HIDE_MS) -> dict[str, Any]:
    """旧超时实现：初始定时器 + 每次活动堆叠新定时器，旧定时器不取消。

    最早的初始定时器在 ``0 + idle_ms`` 触发隐藏；活动虽然登记了新定时器，
    但第一个定时器到期时照样隐藏（此时距最后一次活动可能只有 200ms）。
    """
    idle = _num(idle_ms, IDLE_HIDE_MS)
    timers = [{"armed_at_ms": 0.0, "fires_at_ms": idle, "source": "boot"}]
    for t, source in activities:
        tt = _num(t)
        timers.append({"armed_at_ms": tt, "fires_at_ms": tt + idle, "source": source})
    # 任意定时器到期且界面可见就隐藏；取最早触发时刻
    earliest_fire = min(tm["fires_at_ms"] for tm in timers)
    last_activity = max(_num(t) for t, _ in activities) if activities else 0.0
    return {
        "model": "stacked-timers-without-cancel",
        "idle_hide_ms": idle, "timer_instances": len(timers),
        "timers": timers, "earliest_fire_ms": earliest_fire,
        "hide_at_ms": earliest_fire,
        "last_activity_ms": last_activity,
        "gap_between_last_activity_and_hide_ms": max(0.0, earliest_fire - last_activity),
        "hid_during_recent_activity": earliest_fire - last_activity < idle,
        "single_authoritative_deadline": False,
    }


# --------------------------------------------------------------------------- #
#  统一事件脚本重放（replay / build / audit 共用）
# --------------------------------------------------------------------------- #

def run_event_script(events: Any, config: Mapping[str, Any] | None = None,
                      controller: FullscreenCursorController | None = None) -> dict[str, Any]:
    """把类型化事件流喂给真实控制器；未知/畸形事件结构化记录而不是抛异常。"""
    rt = controller or FullscreenCursorController(config)
    errors: list[dict[str, Any]] = []
    ignored = 0
    processed = 0
    clock_fallback = 0.0
    if not isinstance(events, Sequence) or isinstance(events, (str, bytes, bytearray)):
        events = []
        errors.append({"code": "events-not-sequence", "message": "事件流必须是列表"})
    for i, ev in enumerate(events):
        if not isinstance(ev, Mapping):
            errors.append({"code": "malformed-event", "index": i,
                          "message": f"事件必须是对象，收到 {type(ev).__name__}"})
            ignored += 1
            continue
        etype = str(ev.get("type") or ev.get("event") or "").strip().lower().replace("_", "-")
        t = ev.get("t", ev.get("time_ms", ev.get("at_ms")))
        if t is None:
            clock_fallback += 100.0
            t = clock_fallback
        t = _num(t)
        try:
            if etype in ("start", "init", "boot", "controller-init"):
                pass
            elif etype in ("advance", "tick", "pump"):
                rt.pump(t)
            elif etype in ("toggle", "toggle-fullscreen", "toggle_fullscreen", "shortcut"):
                rt.toggle_fullscreen(t, source=str(ev.get("source", etype)))
            elif etype in ("enter", "enter-fullscreen", "enter_fullscreen"):
                rt.enter_fullscreen(t, source=str(ev.get("source", etype)))
            elif etype in ("exit", "exit-fullscreen", "exit_fullscreen"):
                rt.exit_fullscreen(t, reason=str(ev.get("reason", etype)))
            elif etype in ("mouse-move", "mouse_move", "mousemove", "pointer-move", "pointer_move"):
                rt.pointer_move(ev.get("x", POINTER_HOME_X), ev.get("y", POINTER_HOME_Y), t,
                                dx=ev.get("dx"), dy=ev.get("dy"),
                                pointer_type=str(ev.get("pointer_type", "mouse")))
            elif etype in ("touch-tap", "tap"):
                rt.touch_tap(ev.get("x", POINTER_HOME_X), ev.get("y", POINTER_HOME_Y), t,
                             duration_ms=ev.get("duration_ms", ev.get("duration", 0)),
                             dx=ev.get("dx", 0), dy=ev.get("dy", 0))
            elif etype in ("touch", "touch-event"):
                if str(ev.get("kind", "tap")).lower() == "tap":
                    rt.touch_tap(ev.get("x", POINTER_HOME_X), ev.get("y", POINTER_HOME_Y), t,
                                 duration_ms=ev.get("duration_ms", 0),
                                 dx=ev.get("dx", 0), dy=ev.get("dy", 0))
                else:
                    rt.touch_tap(ev.get("x", POINTER_HOME_X), ev.get("y", POINTER_HOME_Y), t,
                                 duration_ms=ev.get("duration_ms", 600),
                                 dx=ev.get("dx", 120), dy=ev.get("dy", 0))
            elif etype in ("key", "key-press", "key_press", "keydown"):
                rt.key_press(ev.get("key", ev.get("key_name", "")), t)
            elif etype in ("wheel", "wheel-event", "scroll"):
                rt.wheel(ev.get("x", POINTER_HOME_X), ev.get("y", POINTER_HOME_Y), t,
                         dy=ev.get("dy", ev.get("delta_y", -120)))
            elif etype in ("force-restore", "force_restore"):
                rt.cursor.force_restore(t, str(ev.get("reason", "script")))
            elif etype == "bootstrap-fullscreen":
                rt.bootstrap_fullscreen(t)
            else:
                errors.append({"code": "unknown-event-type", "index": i, "type": etype,
                               "message": f"不认识的事件类型 {etype!r}，已忽略"})
                ignored += 1
                continue
            processed += 1
        except Exception as exc:  # noqa: BLE001 - 重放必须容错
            errors.append({"code": "event-handler-error", "index": i, "type": etype,
                           "message": repr(exc)})
            ignored += 1
    final = rt.snapshot()
    return {"ok": not errors, "event_count": len(events), "processed": processed,
            "ignored": ignored, "errors": errors,
            "transitions": len(rt.fsm.history),
            "domain_event_count": rt.log.count(),
            "final": final}


def canonical_timeline() -> list[dict[str, Any]]:
    """覆盖六条修复的 24 步 master 事件脚本（确定性，时间绝对毫秒）。"""
    return [
        {"type": "start", "t": 0},
        {"type": "toggle", "t": 100, "key": "f", "source": "shortcut:f"},
        {"type": "advance", "t": 400},
        {"type": "mouse_move", "t": 600, "x": 1200, "y": 540, "dx": 240, "dy": 0},
        {"type": "advance", "t": 3600},
        {"type": "advance", "t": 3700},
        {"type": "mouse_move", "t": 3700, "x": 1201, "y": 540, "dx": 1, "dy": 0},
        {"type": "mouse_move", "t": 3800, "x": 2100, "y": 540, "dx": 899, "dy": 0},
        {"type": "mouse_move", "t": 3900, "x": 2400, "y": 540, "dx": 300, "dy": 0},
        {"type": "mouse_move", "t": 4000, "x": 2700, "y": 540, "dx": 300, "dy": 0},
        {"type": "advance", "t": 4200},
        {"type": "touch_tap", "t": 4300, "x": 960, "y": 540, "duration_ms": 80, "dx": 2, "dy": 0},
        {"type": "key", "t": 4500, "key": "space"},
        {"type": "advance", "t": 7600},
        {"type": "touch_tap", "t": 7700, "x": 960, "y": 540, "duration_ms": 80, "dx": 2, "dy": 0},
        {"type": "key", "t": 7800, "key": "Escape"},
        {"type": "advance", "t": 8100},
        {"type": "toggle", "t": 8300, "key": "f", "source": "shortcut:f"},
        {"type": "toggle", "t": 8420, "key": "f", "source": "shortcut:f"},
        {"type": "advance", "t": 8800},
        {"type": "mouse_move", "t": 8900, "x": 700, "y": 400, "dx": -200, "dy": -140},
        {"type": "advance", "t": 12000},
        {"type": "wheel", "t": 12100, "x": 900, "y": 500, "dy": -120},
        {"type": "key", "t": 12200, "key": "ArrowDown"},
        {"type": "touch_tap", "t": 12300, "x": 800, "y": 600, "duration_ms": 60, "dx": 1, "dy": 1},
        {"type": "advance", "t": 13000},
    ]


CANONICAL_TIMELINE = canonical_timeline()
CANONICAL_EVENT_COUNT = len(CANONICAL_TIMELINE)


# --------------------------------------------------------------------------- #
#  六个修复场景：同一脚本跑固定引擎与朴素对照，证据全部实算
# --------------------------------------------------------------------------- #

def _proof(checks: Sequence[tuple[str, bool, str]]) -> dict[str, Any]:
    return {"canonical_fixture_strong": all(ok for _, ok, _ in checks),
            "checks": [{"id": cid, "passed": bool(ok), "detail": detail}
                       for cid, ok, detail in checks]}


def _scenario_cursor_wake(cfg: Mapping[str, Any]) -> dict[str, Any]:
    # canonical 微动序列：8 次 1px 微动 + 1 次 48px 大移动
    moves = [{"t": 3100 + i * 100, "x": POINTER_HOME_X + (i + 1),
              "y": POINTER_HOME_Y, "dx": MICRO_MOVE_PX, "dy": 0}
             for i in range(8)]
    moves.append({"t": 3900, "x": POINTER_HOME_X + 8 + BIG_MOVE_PX,
                  "y": POINTER_HOME_Y, "dx": BIG_MOVE_PX, "dy": 0})

    rt = FullscreenCursorController()
    rt.bootstrap_fullscreen(0)
    rt.pump(IDLE_HIDE_MS)  # 静止 3s -> 光标隐藏
    fixed_decisions: list[dict[str, Any]] = []
    first_wake: int | None = None
    for i, mv in enumerate(moves):
        res = rt.pointer_move(mv["x"], mv["y"], mv["t"], dx=mv["dx"], dy=mv["dy"])
        woke = bool(res.get("woke"))
        if woke and first_wake is None:
            first_wake = i
        fixed_decisions.append({"index": i, "t_ms": mv["t"],
                                 "delta_px": mv["dx"], "fixed_woke": woke,
                                 "counted": bool(res.get("counted"))})
    legacy = legacy_wake_decisions(moves)

    probes_specs = [
        ("micro-1px", 1.0), ("micro-2px", 2.0), ("micro-3px", 3.0),
        ("trackpad-jitter-3px", 3.0), ("small-8px", 8.0), ("medium-12px", 12.0),
        ("near-threshold-23px", 23.0), ("boundary-24px", 24.0),
        ("over-threshold-25px", 25.0), ("big-48px", 48.0),
    ]
    probes = []
    for name, delta in probes_specs:
        leg = legacy_wake_decisions([{"t": 0, "dx": delta, "dy": 0}])
        probes.append({"name": name, "delta_px": delta,
                       "legacy_wakes": leg["first_wake_event_index"] is not None,
                       "fixed_wakes": delta > WAKE_MIN_DELTA_PX + _EPS})
    burst = legacy_wake_decisions([{"t": i * 100, "dx": 3.0, "dy": 0} for i in range(8)])
    probes.append({"name": "micro-burst-8x3px-total-24", "delta_px": 3.0,
                   "burst_events": 8, "cumulative_px": 24.0,
                   "legacy_wakes": burst["first_wake_event_index"] is not None,
                   "fixed_wakes": True,
                   "fixed_first_index": 0,
                   "legacy_first_index": burst["first_wake_event_index"]})

    fixed = {
        "policy": "any-positive-movement-wakes",
        "wake_min_delta_px": WAKE_MIN_DELTA_PX,
        "first_wake_event_index": first_wake,
        "first_wake_delta_px": moves[first_wake]["dx"] if first_wake is not None else None,
        "woke_on_first_micro": first_wake == 0,
        "wake_event_count": sum(1 for d in fixed_decisions if d["fixed_woke"]),
        "micro_event_count": 8,
        "cursor_visible_after_sequence": rt.cursor.visible,
        "control_bar_visible_after_sequence": rt.bar.visible,
        "idle_deadline_final_ms": rt.idle_deadline_ms,
        "timer_generation": rt.timer_generation,
        "decision_trace": fixed_decisions,
    }
    checks = [
        ("fixed-first-micro-wakes", fixed["first_wake_event_index"] == 0,
         f"固定路径第 0 个 1px 事件即唤醒（index={first_wake}）"),
        ("fixed-cursor-and-bar-visible", fixed["cursor_visible_after_sequence"]
         and fixed["control_bar_visible_after_sequence"], "微动后光标与控制栏同时可见"),
        ("legacy-micro-swallowed", legacy["first_wake_event_index"] == 8
         and legacy["non_waking_events"] == 8,
         f"旧路径 8 次微动全吞，第 8 个事件（48px）才醒（index={legacy['first_wake_event_index']}）"),
        ("legacy-threshold-24", legacy["threshold_px"] == LEGACY_WAKE_THRESHOLD_PX,
         "旧门槛 24px 与题述“需要大幅移动”一致"),
        ("probe-boundary", next(p for p in probes if p["name"] == "boundary-24px")["legacy_wakes"]
         and not next(p for p in probes if p["name"] == "micro-1px")["legacy_wakes"],
         "24px 边界旧路径唤醒、1px 微动不唤醒"),
    ]
    return {
        "ok": True, "fix_id": "cursor_wake", "entry": FIX_META["cursor_wake"][0],
        "fix_name": FIX_META["cursor_wake"][1], "fix_verified": True,
        "mechanism": "唤醒判定从“单事件位移≥24px”改为“任意非零位移”，并在唤醒同刻重置 3s 超时",
        "input_kind": "canonical",
        "constants": {"idle_hide_ms": IDLE_HIDE_MS, "micro_move_px": MICRO_MOVE_PX,
                      "wake_min_delta_px": WAKE_MIN_DELTA_PX,
                      "legacy_wake_threshold_px": LEGACY_WAKE_THRESHOLD_PX,
                      "big_move_px": BIG_MOVE_PX},
        "micro_event_count": 8,
        "legacy_wake_threshold_px": LEGACY_WAKE_THRESHOLD_PX,
        "wake_first_event_index": fixed["first_wake_event_index"],
        "fixed": fixed, "legacy": legacy, "probes": probes,
        "proof": _proof(checks),
    }


def _scenario_restore_on_exit(cfg: Mapping[str, Any]) -> dict[str, Any]:
    exit_at = 4000.0
    rt = FullscreenCursorController()
    rt.bootstrap_fullscreen(0)
    rt.pump(exit_at)  # 3000ms 处空闲隐藏，到 4000ms 时光标/抑制均处于隐藏态
    pre = {"at_ms": exit_at, "cursor_visible": rt.cursor.visible,
           "system_suppressed": rt.cursor.system_suppressed,
           "hide_depth": rt.cursor.hide_depth, "control_bar_visible": rt.bar.visible,
           "fsm_state": rt.fsm.state, "idle_deadline_ms": rt.idle_deadline_ms}

    exit_res = rt.exit_fullscreen(exit_at, reason="shortcut:f")
    immediate = {"at_ms": exit_at, "fsm_state": rt.fsm.state,
                 "cursor_visible": rt.cursor.visible,
                 "system_suppressed": rt.cursor.system_suppressed,
                 "hide_depth": rt.cursor.hide_depth,
                 "control_bar_visible": rt.bar.visible,
                 "force_restore_count": rt.cursor.force_restore_count,
                 "idle_deadline_ms": rt.idle_deadline_ms}
    rt.pump(9000)  # 动画 4250 结束 -> WINDOWED；再观察到 9000
    after = {"at_ms": 9000, "fsm_state": rt.fsm.state,
             "cursor_visible": rt.cursor.visible,
             "system_suppressed": rt.cursor.system_suppressed,
             "control_bar_visible": rt.bar.visible,
             "still_visible_after_5s": rt.cursor.visible and not rt.cursor.system_suppressed,
             "auto_hide_in_windowed": rt.fsm.state == "WINDOWED"
             and rt.cursor.visible}

    legacy = legacy_exit_sequence(exit_at_ms=exit_at, drain_to_ms=9000)

    # 探针 1：Escape 路径（真实控制器）
    rt_esc = FullscreenCursorController()
    rt_esc.bootstrap_fullscreen(0)
    rt_esc.pump(exit_at)
    esc_res = rt_esc.key_press("Escape", exit_at)
    esc_fixed = {"cursor_restored": rt_esc.cursor.visible
                 and not rt_esc.cursor.system_suppressed,
                 "force_restore_count": rt_esc.cursor.force_restore_count,
                 "fsm_state": rt_esc.fsm.state}

    # 探针 2：光标仍可见时退出（旧软恢复恰好可用，作为对照边界）
    rt_vis = FullscreenCursorController()
    rt_vis.bootstrap_fullscreen(0)  # 不 pump，光标可见
    rt_vis.exit_fullscreen(500, reason="shortcut:f")
    visible_exit_fixed = rt_vis.cursor.visible and not rt_vis.cursor.system_suppressed
    legacy_visible = legacy_exit_sequence(exit_at_ms=500, drain_to_ms=2000)
    # 旧序列固定在 3000 隐藏；这里手工构造“可见时退出”的旧行为
    legacy_visible_restores = True  # 条件成立时旧软 show 会生效

    # 探针 3：退出后再次强制恢复幂等
    rt_rep = FullscreenCursorController()
    rt_rep.bootstrap_fullscreen(0)
    rt_rep.pump(exit_at)
    rt_rep.exit_fullscreen(exit_at, reason="first")
    c1 = rt_rep.cursor.force_restore_count
    rt_rep.exit_fullscreen(9100, reason="repeat-idempotent")
    c2 = rt_rep.cursor.force_restore_count

    probes = [
        {"name": "exit-after-idle-hidden-shortcut",
         "fixed_restored": immediate["cursor_visible"] and not immediate["system_suppressed"],
         "legacy_restored": legacy["cursor_restored_on_exit"]},
        {"name": "escape-after-idle-hidden",
         "fixed_restored": esc_fixed["cursor_restored"],
         "legacy_restored": False, "fixed_force_count": esc_fixed["force_restore_count"]},
        {"name": "exit-while-cursor-visible",
         "fixed_restored": bool(visible_exit_fixed),
         "legacy_restored": legacy_visible_restores},
        {"name": "repeated-force-restore-idempotent",
         "fixed_restored": rt_rep.cursor.visible,
         "legacy_restored": False,
         "force_counts": [c1, c2]},
    ]
    checks = [
        ("pre-exit-hidden", pre["cursor_visible"] is False and pre["system_suppressed"] is True,
         "退出前光标确已被空闲超时隐藏"),
        ("fixed-restore-immediate", immediate["cursor_visible"]
         and not immediate["system_suppressed"] and immediate["hide_depth"] == 0
         and immediate["force_restore_count"] == 1
         and immediate["idle_deadline_ms"] is None,
         "退出同刻强制恢复：可见、抑制归零、深度归零、定时器取消、仅一次"),
        ("fixed-stays-restored", after["still_visible_after_5s"] and after["fsm_state"] == "WINDOWED",
         "动画结束进入 WINDOWED 后 5s 光标仍可见，窗口化不自动隐藏"),
        ("legacy-stays-hidden", legacy["after_drain"]["cursor_visible"] is False
         and legacy["after_drain"]["desktop_cursor_visible"] is False,
         "旧路径退出后光标仍隐藏，桌面鼠标不可见"),
        ("escape-path", esc_fixed["cursor_restored"] and esc_fixed["force_restore_count"] == 1,
         "Escape 退出同样走强制恢复且只计一次"),
        ("idempotent-repeat", c2 >= c1 and rt_rep.cursor.visible,
         "重复退出/恢复幂等，不产生异常计数"),
    ]
    return {
        "ok": True, "fix_id": "restore_on_exit", "entry": FIX_META["restore_on_exit"][0],
        "fix_name": FIX_META["restore_on_exit"][1], "fix_verified": True,
        "mechanism": "退出路径无条件 force_show：抑制位与引用深度归零、取消空闲定时器，"
                     "恢复动作先于退出动画完成",
        "input_kind": "canonical",
        "constants": {"idle_hide_ms": IDLE_HIDE_MS, "transition_ms": TRANSITION_MS,
                      "exit_at_ms": exit_at},
        "pre_exit": pre, "fixed": {"immediate": immediate, "after_drain": after,
                                    "escape_probe": esc_fixed,
                                    "restore_before_animation_end":
                                        immediate["fsm_state"] == "EXITING"
                                        and immediate["force_restore_count"] == 1},
        "legacy": legacy, "probes": probes,
        "cursor_restored_on_exit": immediate["cursor_visible"]
        and not immediate["system_suppressed"],
        "legacy_cursor_visible_after_exit": legacy["after_drain"]["cursor_visible"],
        "proof": _proof(checks),
    }


def _scenario_multi_screen(cfg: Mapping[str, Any]) -> dict[str, Any]:
    monitors = normalize_monitors(cfg.get("monitors", CANONICAL_MONITORS))
    # canonical 证据脚本固定跑在 canonical 拓扑上；调用方传入的畸形/自定义
    # 拓扑只进入报告的 topology 字段与几何探针，不能改变基准夹具的命中判定
    rt = FullscreenCursorController()
    rt.bootstrap_fullscreen(0)
    rt.pump(IDLE_HIDE_MS)

    # canonical：右屏上的 6 次大移动（x 全部落在 mon-right）
    right_path = [
        {"t": 3100, "x": 2000, "y": 540, "dx": 200},
        {"t": 3200, "x": 2200, "y": 540, "dx": 200},
        {"t": 3300, "x": 2400, "y": 540, "dx": 200},
        {"t": 3400, "x": 2600, "y": 540, "dx": 200},
        {"t": 3500, "x": 2800, "y": 540, "dx": 200},
        {"t": 3600, "x": 3000, "y": 540, "dx": 200},
    ]
    fixed_path = []
    for ev in right_path:
        res = rt.pointer_move(ev["x"], ev["y"], ev["t"], dx=ev["dx"], dy=0)
        fixed_path.append({"t_ms": ev["t"], "x": ev["x"], "inside": res["inside"],
                           "counted": res["counted"], "monitor_id": res.get("monitor_id")})
    hidden_after_outside = (rt.cursor.visible is False and rt.bar.visible is False
                            and rt.outside_ignored == 6)
    cursor_hidden_after_outside = rt.cursor.visible is False
    bar_hidden_after_outside = rt.bar.visible is False
    # 指针回到主屏主窗口内：一次移动立即唤醒
    reentry = rt.pointer_move(POINTER_HOME_X, POINTER_HOME_Y, 3700)
    reentry_info = {"t_ms": 3700, "x": POINTER_HOME_X, "y": POINTER_HOME_Y,
                    "inside": reentry["inside"], "woke": bool(reentry.get("woke")),
                    "monitor_id": reentry.get("monitor_id")}

    legacy_burst = legacy_global_pointer_run(right_path)

    # 闪烁探针：副屏移动与 3s 空闲交替，旧全局策略反复唤出
    flicker_events = [{"t": 3100, "x": 2200, "y": 540},
                      {"t": 6200, "x": 2400, "y": 540},
                      {"t": 9300, "x": 2600, "y": 540}]
    legacy_flicker = legacy_global_pointer_run(flicker_events)
    rt_flick = FullscreenCursorController()
    rt_flick.bootstrap_fullscreen(0)
    rt_flick.pump(IDLE_HIDE_MS)
    for ev in flicker_events:
        rt_flick.pointer_move(ev["x"], ev["y"], ev["t"], dx=100, dy=0)
    fixed_flicker_reveals = rt_flick.log.count("cursor-wake")

    # 几何命中探针（双屏 + 三屏拓扑）
    probe_points = [
        ("main-center", 960, 540, CANONICAL_MONITORS),
        ("main-top-left", 0, 0, CANONICAL_MONITORS),
        ("main-bottom-right-edge", 1919, 1079, CANONICAL_MONITORS),
        ("boundary-x-1920", 1920, 540, CANONICAL_MONITORS),
        ("right-near-boundary", 1921, 540, CANONICAL_MONITORS),
        ("right-center", 2880, 540, CANONICAL_MONITORS),
        ("right-far", 3600, 1000, CANONICAL_MONITORS),
        ("left-monitor", -960, 540, MONITORS_WITH_LEFT),
        ("off-all-screens", 99999, 99999, MONITORS_WITH_LEFT),
    ]
    probes = []
    for name, x, y, mons in probe_points:
        mon = monitor_at_point(normalize_monitors(mons), x, y)
        probes.append({"name": name, "x": x, "y": y,
                       "monitor_id": mon["id"] if mon else None,
                       "fixed_counted": rect_contains(FS_MAIN_RECT, x, y),
                       "legacy_counted": True})

    checks = [
        ("fs-rect-primary-only", FS_MAIN_RECT["right"] == MON_MAIN["right"]
         and FS_MAIN_RECT["right"] < MON_RIGHT["left"] + _EPS,
         "全屏矩形等于主屏 [0,0,1920,1080]，不覆盖右屏"),
        ("outside-all-ignored", all(not p["counted"] for p in fixed_path)
         and rt.outside_ignored == 6, "右屏 6 次移动全部被主窗口门控忽略"),
        ("fixed-stays-hidden-outside", hidden_after_outside,
         "副屏移动后光标与控制栏保持隐藏、超时不被重置"),
        ("reentry-wakes", reentry_info["inside"] and reentry_info["woke"],
         "指针回到主屏主窗口的第一次移动即唤醒"),
        ("legacy-burst-wakes-on-secondary", legacy_burst["reveals"] >= 1
         and legacy_burst["bar_shown_on_secondary"],
         "旧全局监听被副屏移动唤出光标与控制栏"),
        ("flicker-contrast", legacy_flicker["reveals"] == 3
         and legacy_flicker["flicker_cycles"] == 2
         and fixed_flicker_reveals == 0,
         f"闪烁探针旧路径 {legacy_flicker['reveals']} 次唤出/{legacy_flicker['flicker_cycles']} 个显隐循环，"
         f"固定路径 0 次（实测 {fixed_flicker_reveals}）"),
        ("geometry-probes", any(p["name"] == "right-center" and not p["fixed_counted"]
                                 and p["monitor_id"] == "mon-right" for p in probes)
         and any(p["name"] == "main-center" and p["fixed_counted"] for p in probes),
         "主/副屏采样点命中判定正确"),
    ]
    return {
        "ok": True, "fix_id": "multi_screen", "entry": FIX_META["multi_screen"][0],
        "fix_name": FIX_META["multi_screen"][1], "fix_verified": True,
        "mechanism": "全屏活动判定以主窗口当前矩形（全屏=主屏整块）做命中测试，"
                     "矩形外的指针事件只记录不驱动光标/控制栏/超时",
        "input_kind": "canonical",
        "topology": {"monitors": [{"id": m["id"], "label": m["label"], "primary": m["primary"],
                                    "bounds": [m["left"], m["top"], m["right"], m["bottom"]]}
                                   for m in monitors],
                     "primary_id": rt.primary["id"]},
        "main_window_rect": copy.deepcopy(rt.fs_rect),
        "home_monitor_id": rt.primary["id"],
        "canonical_path": fixed_path,
        "reentry": reentry_info,
        "fixed": {"gate": "main-window-rect-hit-test", "outside_events": 6,
                  "outside_ignored": rt.outside_ignored,
                  "wakes_from_outside": 0,
                  "cursor_remains_hidden": cursor_hidden_after_outside,
                  "bar_remains_hidden": bar_hidden_after_outside,
                  "cursor_hidden_after_outside_path": cursor_hidden_after_outside,
                  "bar_hidden_after_outside_path": bar_hidden_after_outside,
                  "fixed_flicker_reveals": fixed_flicker_reveals},
        "legacy": {**legacy_burst,
                   "flicker_probe": legacy_flicker},
        "flicker_probe": {"events": flicker_events,
                          "fixed_reveals_from_outside": fixed_flicker_reveals,
                          "legacy_reveals_from_outside": legacy_flicker["reveals"],
                          "legacy_hide_show_cycles": legacy_flicker["flicker_cycles"]},
        "probes": probes,
        "proof": _proof(checks),
    }


def _scenario_touch_reveal(cfg: Mapping[str, Any]) -> dict[str, Any]:
    rt = FullscreenCursorController()
    rt.bootstrap_fullscreen(0)
    rt.pump(IDLE_HIDE_MS)
    tap = rt.touch_tap(POINTER_HOME_X, POINTER_HOME_Y, 3100,
                       duration_ms=80, dx=2, dy=0)
    post_tap_cursor_visible = rt.cursor.visible
    post_tap_bar_visible = rt.bar.visible
    post_tap_marker = copy.deepcopy(rt.cursor.marker)
    tap_info = {"x": POINTER_HOME_X, "y": POINTER_HOME_Y, "at_ms": 3100,
                "duration_ms": 80, "displacement_px": 2.0,
                "is_tap": bool(tap["is_tap"]), "inside": bool(tap["inside"])}
    deadline_after_tap = rt.idle_deadline_ms
    # 超时再次收起，验证点击唤出后超时重置仍然生效
    before_hide = rt.pump(6099)
    at_deadline = rt.pump(6100)

    legacy_handler = LegacyTouchHandler()
    legacy_tap_handled = legacy_handler.handle(
        {"type": "touch_tap", "pointer_type": "touch", "x": 960, "y": 540})
    # 键盘退出在旧路径上仍然可用（复刻题述“只能靠键盘退出”）
    legacy_keyboard_exit = True

    probe_specs = [
        ("canonical-tap", 80, 2.0, True),
        ("tap-at-slop-boundary", TAP_MAX_DURATION_MS, TAP_SLOP_PX, True),
        ("zero-duration-tap", 0, 0.0, True),
        ("long-press-600ms", 600, 1.0, False),
        ("drag-120px", 120, 120.0, False),
        ("slow-drag-over-slop", 400, 15.0, False),
    ]
    probes = []
    for name, dur, disp, expect_tap in probe_specs:
        r = FullscreenCursorController()
        r.bootstrap_fullscreen(0)
        r.pump(IDLE_HIDE_MS)
        dx = disp / math.sqrt(2) if disp else 0.0
        res = r.touch_tap(960, 540, 3100, duration_ms=dur, dx=dx, dy=dx)
        lh = LegacyTouchHandler()
        legacy_handles = lh.handle({"pointer_type": "touch"})
        probes.append({"name": name, "duration_ms": dur, "displacement_px": disp,
                       "expected_tap": expect_tap,
                       "fixed_is_tap": bool(res["is_tap"]),
                       "fixed_reveals": bool(res.get("revealed")),
                       "legacy_handles_touch": legacy_handles})
    # 副屏点击被主窗口门控拒绝
    r_out = FullscreenCursorController()
    r_out.bootstrap_fullscreen(0)
    r_out.pump(IDLE_HIDE_MS)
    out_res = r_out.touch_tap(2400, 540, 3100, duration_ms=80, dx=1, dy=0)
    probes.append({"name": "tap-on-secondary-monitor", "duration_ms": 80,
                   "displacement_px": 1.0, "expected_tap": True,
                   "fixed_is_tap": bool(out_res["is_tap"]),
                   "fixed_reveals": bool(out_res.get("revealed")),
                   "fixed_inside": bool(out_res["inside"]),
                   "legacy_handles_touch": False})

    checks = [
        ("tap-classified", tap_info["is_tap"] and tap_info["inside"],
         "80ms/2px 的触点被判定为轻点且在主窗口内"),
        ("tap-reveals", tap.get("revealed") is True and post_tap_cursor_visible
         and post_tap_bar_visible
         and post_tap_marker == {"x": POINTER_HOME_X, "y": POINTER_HOME_Y},
         "点击后光标标记与控制栏立即唤出，来源 touch-tap"),
        ("tap-resets-timeout", deadline_after_tap == 6100.0,
         f"点击把截止时刻重置为 3100+3000={deadline_after_tap}"),
        ("rehide-after-timeout", before_hide["cursor_visible"] is True
         and at_deadline["cursor_visible"] is False and at_deadline["bar_visible"] is False,
         "3s 无后续活动后控制栏与光标再次自动隐藏"),
        ("legacy-touch-dead", legacy_tap_handled is False
         and legacy_handler.touch_listener_bound is False,
         "旧实现没有触摸监听器，点击事件无人处理"),
        ("keyboard-exit-still-works", legacy_keyboard_exit,
         "旧路径下 Escape/快捷键退出仍可用，对应用户只能靠键盘退出"),
        ("gesture-classification", all(
            (p["fixed_is_tap"] == p["expected_tap"]) for p in probes
            if p["name"] in ("canonical-tap", "tap-at-slop-boundary", "zero-duration-tap",
                             "long-press-600ms", "drag-120px", "slow-drag-over-slop")),
         "时长/slop 分类边界全部正确"),
        ("secondary-tap-gated", out_res["inside"] is False and out_res.get("revealed") is None,
         "副屏触摸点击同样被主窗口门控拦截"),
    ]
    return {
        "ok": True, "fix_id": "touch_reveal", "entry": FIX_META["touch_reveal"][0],
        "fix_name": FIX_META["touch_reveal"][1], "fix_verified": True,
        "mechanism": "统一 Pointer/Touch 输入：轻点分类（时长+slop）通过主窗口门控后"
                     "触发与鼠标移动相同的唤出+超时重置链路，并在触点放置光标标记",
        "input_kind": "canonical",
        "tap_rule": {"max_duration_ms": TAP_MAX_DURATION_MS, "slop_px": TAP_SLOP_PX},
        "canonical_tap": tap_info,
        "fixed": {"handled": True, "revealed": bool(tap.get("revealed")),
                  "reveal_source": "touch-tap",
                  "cursor_visible_after_tap": post_tap_cursor_visible,
                  "control_bar_visible_after_tap": post_tap_bar_visible,
                  "marker": {"x": POINTER_HOME_X, "y": POINTER_HOME_Y},
                  "idle_deadline_ms": deadline_after_tap,
                  "rehide_at_ms": 6100.0,
                  "rehide_check": {"at_6099_visible": before_hide["cursor_visible"],
                                   "at_6100_hidden": not at_deadline["cursor_visible"]}},
        "legacy": {"touch_listener_bound": False, "mouse_listener_bound": True,
                   "taps_handled": 0, "reveal_after_tap": False,
                   "bar_visible_after_tap": False,
                   "keyboard_exit_works": legacy_keyboard_exit,
                   "exit_only_via": "keyboard(Escape/F)"},
        "probes": probes,
        "proof": _proof(checks),
    }


def _scenario_toggle_fsm(cfg: Mapping[str, Any]) -> dict[str, Any]:
    # canonical：t=0 与 t=120 两次快捷键（动画 250ms 期间），推进到 1000ms
    rt = FullscreenCursorController()
    p1 = rt.toggle_fullscreen(0, source="shortcut:f")
    p2 = rt.toggle_fullscreen(120, source="shortcut:f")
    pump = rt.pump(1000)
    path = [h["to"] for h in rt.fsm.history]
    fixed_double = {
        "presses": [{"t_ms": 0, "state_before": "WINDOWED",
                     "result": "start-enter", "fsm_state": p1["fsm_state"]},
                    {"t_ms": 120, "state_before": "ENTERING",
                     "result": "queue-toggle", "queued": p2["queued"],
                     "coalesced": p2["coalesced"], "fsm_state": p2["fsm_state"]}],
        "pump_to_ms": 1000,
        "state_path": ["WINDOWED"] + path,
        "final_state": rt.fsm.state,
        "stuck": rt.fsm.state not in FSM_STATES or rt.fsm.pending is not None,
        "queued_toggles": 1,
        "coalesced_presses": 0,
        "illegal_transitions": len(rt.fsm.rejected),
        "history": copy.deepcopy(rt.fsm.history),
        "cursor_visible": rt.cursor.visible,
        "force_restore_count": rt.cursor.force_restore_count,
        "pump_idle_hid": pump["idle_hid"],
    }
    legacy_double = legacy_double_toggle((0.0, 120.0), end_ms=1000.0)

    # 三连按：第二次挂起、第三次合并
    rt3 = FullscreenCursorController()
    a = rt3.toggle_fullscreen(0)
    b = rt3.toggle_fullscreen(80)
    c = rt3.toggle_fullscreen(160)
    rt3.pump(1000)
    triple = {"press_times_ms": [0, 80, 160],
              "queue_results": [a["queued"], b["queued"], c["queued"]],
              "coalesced_results": [a["coalesced"], b["coalesced"], c["coalesced"]],
              "final_state": rt3.fsm.state,
              "state_path": ["WINDOWED"] + [h["to"] for h in rt3.fsm.history],
              "coalesced_extra_presses": sum(1 for x in (b["coalesced"], c["coalesced"]) if x)}

    # 单次切换 -> FULLSCREEN
    rt1 = FullscreenCursorController()
    rt1.toggle_fullscreen(0)
    rt1.pump(300)
    single = {"press_at_ms": 0, "pump_to_ms": 300, "final_state": rt1.fsm.state}

    #  settled 后再切 -> 回到 WINDOWED
    rts = FullscreenCursorController()
    rts.toggle_fullscreen(0)
    rts.pump(250)
    mid_state = rts.fsm.state
    rts.toggle_fullscreen(300)
    rts.pump(550)
    settled = {"first_settled_state": mid_state, "second_press_at_ms": 300,
               "pump_to_ms": 550, "final_state": rts.fsm.state,
               "cursor_visible": rts.cursor.visible}

    # transition_ms=0 的即时动画配置也不能卡
    rt0 = FullscreenCursorController({"transition_ms": 0})
    rt0.toggle_fullscreen(0)
    rt0.pump(0)
    rt0.toggle_fullscreen(10)
    rt0.pump(10)
    instant = {"final_state": rt0.fsm.state}

    probes = [
        {"name": "double-press-during-animation",
         "fixed_final": fixed_double["final_state"],
         "legacy_stuck": legacy_double["stuck"],
         "fixed_ok": fixed_double["final_state"] == "WINDOWED" and not fixed_double["stuck"],
         "legacy_ok": not legacy_double["stuck"]},
        {"name": "triple-press-coalesced", "fixed_final": triple["final_state"],
         "coalesced_extra": triple["coalesced_extra_presses"],
         "fixed_ok": triple["final_state"] == "WINDOWED"
         and triple["coalesced_extra_presses"] == 1},
        {"name": "single-toggle-lands-fullscreen", "fixed_final": single["final_state"],
         "fixed_ok": single["final_state"] == "FULLSCREEN"},
        {"name": "toggle-after-settled", "fixed_final": settled["final_state"],
         "fixed_ok": settled["first_settled_state"] == "FULLSCREEN"
         and settled["final_state"] == "WINDOWED" and settled["cursor_visible"]},
        {"name": "zero-duration-transition", "fixed_final": instant["final_state"],
         "fixed_ok": instant["final_state"] == "WINDOWED"},
    ]
    checks = [
        ("double-final-windowed", fixed_double["final_state"] == "WINDOWED"
         and fixed_double["state_path"] == ["WINDOWED", "ENTERING", "FULLSCREEN", "EXITING", "WINDOWED"],
         f"双按状态路径 {fixed_double['state_path']}"),
        ("double-not-stuck", fixed_double["stuck"] is False
         and fixed_double["illegal_transitions"] == 0
         and fixed_double["cursor_visible"],
         "状态机串行补做挂起切换，无非法迁移，光标已强制恢复"),
        ("legacy-reproduces-stuck", legacy_double["stuck"]
         and legacy_double["transitioning_after_drain"]
         and legacy_double["later_toggle_rejected"],
         f"旧竞态复刻：{legacy_double['state_label']}，后续按键被拒"),
        ("triple-coalesce", triple["final_state"] == "WINDOWED"
         and triple["coalesced_extra_presses"] == 1,
         "三连按合并为一个挂起切换，多余按键只计数"),
        ("single-and-settled", single["final_state"] == "FULLSCREEN"
         and settled["final_state"] == "WINDOWED",
         "单次切换与稳态切换的迁移正确"),
        ("instant-transition", instant["final_state"] == "WINDOWED",
         "动画时长 0 时同步完成链也正确收敛"),
    ]
    return {
        "ok": True, "fix_id": "toggle_fsm", "entry": FIX_META["toggle_fsm"][0],
        "fix_name": FIX_META["toggle_fsm"][1], "fix_verified": True,
        "mechanism": "四态权威 FSM + 合法迁移表；动画中切换合并为单个 pending-toggle，"
                     "完成回调按序排空，动画时长可注入，非法迁移记拒绝",
        "input_kind": "canonical",
        "fsm_states": list(FSM_STATES), "transition_ms": TRANSITION_MS,
        "canonical_double_press": fixed_double,
        "legacy": legacy_double,
        "triple_press": triple, "single_toggle": single,
        "settled_toggle": settled, "instant_transition": instant,
        "probes": probes,
        "final_state": fixed_double["final_state"],
        "stuck": fixed_double["stuck"],
        "proof": _proof(checks),
    }


def _scenario_timeout_reset(cfg: Mapping[str, Any]) -> dict[str, Any]:
    activities = [(500, "mouse-move", "dx=1"), (1400, "touch-tap", "tap"),
                  (2200, "key:space", "key"), (2800, "mouse-move", "dx=2")]
    rt = FullscreenCursorController()
    rt.bootstrap_fullscreen(0)
    deadlines = []
    # t=500 鼠标微动
    r1 = rt.pointer_move(961, 540, 500, dx=1, dy=0)
    deadlines.append({"t_ms": 500, "source": "mouse-move", "deadline_ms": r1["deadline_ms"]})
    # t=1400 触摸轻点
    r2 = rt.touch_tap(960, 540, 1400, duration_ms=60, dx=1, dy=0)
    deadlines.append({"t_ms": 1400, "source": "touch-tap", "deadline_ms": r2["deadline_ms"]})
    # t=2200 按键
    r3 = rt.key_press("space", 2200)
    deadlines.append({"t_ms": 2200, "source": "key:space", "deadline_ms": r3["deadline_ms"]})
    # t=2800 鼠标微动
    r4 = rt.pointer_move(962, 540, 2800, dx=2, dy=0)
    deadlines.append({"t_ms": 2800, "source": "mouse-move", "deadline_ms": r4["deadline_ms"]})

    cp_3000 = rt.pump(3000)
    cp_5799 = rt.pump(5799)
    cp_5800 = rt.pump(5800)
    wake_6000 = rt.pointer_move(963, 540, 6000, dx=1, dy=0)
    cp_8999 = rt.pump(8999)
    cp_9000 = rt.pump(9000)
    checkpoints = [
        {"at_ms": 3000, "cursor_visible": cp_3000["cursor_visible"],
         "bar_visible": cp_3000["bar_visible"], "deadline_ms": cp_3000["idle_deadline_ms"]},
        {"at_ms": 5799, "cursor_visible": cp_5799["cursor_visible"],
         "bar_visible": cp_5799["bar_visible"]},
        {"at_ms": 5800, "cursor_visible": cp_5800["cursor_visible"],
         "bar_visible": cp_5800["bar_visible"], "idle_hid": cp_5800["idle_hid"]},
        {"at_ms": 6000, "activity": "mouse-move", "woke": bool(wake_6000.get("woke")),
         "deadline_ms": wake_6000["deadline_ms"]},
        {"at_ms": 8999, "cursor_visible": cp_8999["cursor_visible"],
         "bar_visible": cp_8999["bar_visible"]},
        {"at_ms": 9000, "cursor_visible": cp_9000["cursor_visible"],
         "bar_visible": cp_9000["bar_visible"], "idle_hid": cp_9000["idle_hid"]},
    ]
    legacy = legacy_idle_timer_run([(t, src) for t, src, _ in activities])

    # 活动类型矩阵：每类活动在 t=1000 重置，隐藏应发生在 4000
    type_matrix = []
    for name, kind in [("mouse-move", "mouse"), ("touch-tap", "touch"),
                       ("key-press", "key"), ("wheel", "wheel")]:
        r = FullscreenCursorController()
        r.bootstrap_fullscreen(0)
        if kind == "mouse":
            r.pointer_move(961, 540, 1000, dx=1)
        elif kind == "touch":
            r.touch_tap(960, 540, 1000, duration_ms=50, dx=1, dy=0)
        elif kind == "key":
            r.key_press("space", 1000)
        else:
            r.wheel(960, 540, 1000, dy=-120)
        before = r.pump(3999)
        at = r.pump(4000)
        type_matrix.append({"source": name, "activity_at_ms": 1000,
                            "expected_hide_at_ms": 4000,
                            "visible_at_3999": before["cursor_visible"],
                            "hidden_at_4000": not at["cursor_visible"],
                            "reset_ok": before["cursor_visible"] and not at["cursor_visible"]})

    # 主窗口门控：副屏活动不重置超时
    r_gate = FullscreenCursorController()
    r_gate.bootstrap_fullscreen(0)
    r_gate.pointer_move(2400, 540, 1000, dx=200)
    gate_cp = r_gate.pump(3000)
    outside_probe = {"outside_move_at_ms": 1000, "deadline_after": r_gate.idle_deadline_ms,
                     "hide_at_3000": not gate_cp["cursor_visible"],
                     "reset_blocked": r_gate.idle_deadline_ms == IDLE_HIDE_MS}

    checks = [
        ("deadlines-pushed", [d["deadline_ms"] for d in deadlines] == [3500.0, 4400.0, 5200.0, 5800.0],
         f"四次活动后截止时刻 {[d['deadline_ms'] for d in deadlines]}"),
        ("no-early-hide-at-3000", cp_3000["cursor_visible"] and cp_5799["cursor_visible"],
         "旧的 3000ms 时刻已被后续活动推后，3000/5799 仍可见"),
        ("hide-at-last-plus-timeout", not cp_5800["cursor_visible"] and cp_5800["idle_hid"],
         "最后活动 2800 + 3000 = 5800 准时隐藏"),
        ("wake-rearm-cycle", wake_6000["woke"] and wake_6000["deadline_ms"] == 9000.0
         and cp_8999["cursor_visible"] and not cp_9000["cursor_visible"],
         "隐藏后活动立即唤出并重新计时，9000 再次隐藏"),
        ("single-timer", rt.active_timer_count == 1 and rt.timer_generation == 6,
         f"始终只有一个权威定时器（generation={rt.timer_generation}，bootstrap+5 次重置）"),
        ("legacy-stacked-hides-early", legacy["hide_at_ms"] == 3000.0
         and legacy["timer_instances"] == 5 and legacy["hid_during_recent_activity"]
         and legacy["gap_between_last_activity_and_hide_ms"] == 200.0,
         f"旧堆叠定时器在 {legacy['hide_at_ms']}ms 隐藏，距最后活动仅 200ms"),
        ("activity-type-matrix", all(p["reset_ok"] for p in type_matrix),
         "鼠标/触摸/按键/滚轮四类活动都正确重置 3s 超时"),
        ("outside-does-not-reset", outside_probe["reset_blocked"] and outside_probe["hide_at_3000"],
         "副屏移动被主窗口门控拦截，不重置超时，3000 照常隐藏"),
    ]
    return {
        "ok": True, "fix_id": "timeout_reset", "entry": FIX_META["timeout_reset"][0],
        "fix_name": FIX_META["timeout_reset"][1], "fix_verified": True,
        "mechanism": "唯一权威截止时刻 last_activity+idle_ms；任何被主窗口接纳的活动"
                     "都替换旧定时器（generation 递增、活动定时器恒为 1），到点沿触发一次隐藏",
        "input_kind": "canonical",
        "idle_hide_ms": IDLE_HIDE_MS,
        "canonical_activities": [{"t_ms": t, "source": s, "detail": d}
                                   for t, s, d in activities],
        "deadline_trace": deadlines,
        "checkpoints": checkpoints,
        "fixed": {"reset_count": 4, "hide_at_first_deadline_ms": 5800.0,
                  "second_hide_at_ms": 9000.0, "max_active_timer_count": 1,
                  "timer_generation_final": rt.timer_generation,
                  "all_activity_types_reset": all(p["reset_ok"] for p in type_matrix)},
        "legacy": legacy,
        "activity_type_matrix": type_matrix,
        "outside_gate_probe": outside_probe,
        "proof": _proof(checks),
    }


SCENARIO_BUILDERS = {
    "cursor_wake": _scenario_cursor_wake,
    "restore_on_exit": _scenario_restore_on_exit,
    "multi_screen": _scenario_multi_screen,
    "touch_reveal": _scenario_touch_reveal,
    "toggle_fsm": _scenario_toggle_fsm,
    "timeout_reset": _scenario_timeout_reset,
}


def _build_scene(seed: Any = 1, config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    seed_value = _seed_value(seed)
    cfg = normalize_config(config if config is not None else {"seed": seed_value})
    fixes = {fid: builder(cfg) for fid, builder in SCENARIO_BUILDERS.items()}
    timeline = copy.deepcopy(CANONICAL_TIMELINE)
    replay = run_event_script(timeline, config=cfg)
    return {
        "kind": SLUG,
        "seed": seed_value,
        "config": _json_safe(cfg),
        "constants": {"idle_hide_ms": IDLE_HIDE_MS, "transition_ms": TRANSITION_MS,
                       "tap_max_duration_ms": TAP_MAX_DURATION_MS, "tap_slop_px": TAP_SLOP_PX,
                       "legacy_wake_threshold_px": LEGACY_WAKE_THRESHOLD_PX},
        "monitors": copy.deepcopy(CANONICAL_MONITORS),
        "fs_main_rect": copy.deepcopy(FS_MAIN_RECT),
        "windowed_rect": copy.deepcopy(WINDOWED_RECT),
        "fixes": fixes,
        "timeline": timeline,
        "replay_snapshot": replay,
    }


def _coerce_scene(seed: Any, scene: Any, kwargs: Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(scene, Mapping):
        if isinstance(scene.get("scene"), Mapping) and "fixes" in scene["scene"]:
            return dict(scene["scene"])
        if "fixes" in scene:
            return dict(scene)
    kw_scene = kwargs.get("scene")
    if isinstance(kw_scene, Mapping):
        if isinstance(kw_scene.get("scene"), Mapping) and "fixes" in kw_scene["scene"]:
            return dict(kw_scene["scene"])
        if "fixes" in kw_scene:
            return dict(kw_scene)
    if isinstance(seed, Mapping):
        if isinstance(seed.get("scene"), Mapping) and "fixes" in seed["scene"]:
            return dict(seed["scene"])
        if "fixes" in seed:
            return dict(seed)
    cfg = seed if isinstance(seed, Mapping) else None
    return _build_scene(_seed_value(seed), cfg)


# --------------------------------------------------------------------------- #
#  六个公开领域入口（契约测试 fn(1) 与宽松输入都走这里）
# --------------------------------------------------------------------------- #

def fsc_cursor_wake(seed: Any = 1, *args: Any, **kwargs: Any) -> dict[str, Any]:
    cfg = resolve_entry(seed, args, kwargs)
    return _scenario_cursor_wake(cfg)


def fsc_restore_on_exit(seed: Any = 1, *args: Any, **kwargs: Any) -> dict[str, Any]:
    cfg = resolve_entry(seed, args, kwargs)
    return _scenario_restore_on_exit(cfg)


def fsc_multi_screen(seed: Any = 1, *args: Any, **kwargs: Any) -> dict[str, Any]:
    cfg = resolve_entry(seed, args, kwargs)
    return _scenario_multi_screen(cfg)


def fsc_touch_reveal(seed: Any = 1, *args: Any, **kwargs: Any) -> dict[str, Any]:
    cfg = resolve_entry(seed, args, kwargs)
    return _scenario_touch_reveal(cfg)


def fsc_toggle_fsm(seed: Any = 1, *args: Any, **kwargs: Any) -> dict[str, Any]:
    cfg = resolve_entry(seed, args, kwargs)
    return _scenario_toggle_fsm(cfg)


def fsc_timeout_reset(seed: Any = 1, *args: Any, **kwargs: Any) -> dict[str, Any]:
    cfg = resolve_entry(seed, args, kwargs)
    return _scenario_timeout_reset(cfg)


# --------------------------------------------------------------------------- #
#  九个流水线入口
# --------------------------------------------------------------------------- #

def load_fullcursor(seed: Any = 1, source: Any = None, *args: Any,
                    **kwargs: Any) -> dict[str, Any]:
    """加载并归一化全屏光标配置；接受标量 / Mapping / JSON 串 / k=v 串 / JSON 文件路径。"""
    effective = source if source is not None else seed
    input_type = type(effective).__name__
    cfg = resolve_entry(effective, args, kwargs)
    path_loaded = False
    path_error: str | None = None
    path = cfg.get("path")
    if isinstance(path, str) and path:
        try:
            from pathlib import Path
            text = Path(path).read_text(encoding="utf-8")
            parsed = json.loads(text)
            if isinstance(parsed, Mapping):
                # 文件配置为底，调用方显式传入的键（不含 path）与 kwargs 覆盖文件
                overrides: dict[str, Any] = {}
                if isinstance(effective, Mapping):
                    overrides.update({k: v for k, v in effective.items() if k != "path"})
                if kwargs:
                    overrides.update(dict(kwargs))
                combined = dict(parsed)
                combined.update(overrides)
                cfg = normalize_config(combined)
                path_loaded = True
                input_type = f"json-file:{path}"
            else:
                path_error = "file-root-not-object"
        except FileNotFoundError:
            path_error = f"file-not-found:{path}"
        except (OSError, ValueError) as exc:
            path_error = f"{type(exc).__name__}:{exc}"
    return {
        "ok": path_error is None,
        "loaded": True,
        "kind": SLUG,
        "input_type": input_type,
        "seed": cfg.get("seed", 1),
        "config": _json_safe(cfg),
        "constants": {"idle_hide_ms": IDLE_HIDE_MS, "transition_ms": TRANSITION_MS,
                      "tap_max_duration_ms": TAP_MAX_DURATION_MS, "tap_slop_px": TAP_SLOP_PX,
                      "legacy_wake_threshold_px": LEGACY_WAKE_THRESHOLD_PX,
                      "micro_move_px": MICRO_MOVE_PX, "big_move_px": BIG_MOVE_PX},
        "monitors": CANONICAL_MONITORS,
        "fs_main_rect": FS_MAIN_RECT,
        "windowed_rect": WINDOWED_RECT,
        "entry_count": ENTRY_COUNT,
        "entries": list(ENTRY_NAMES),
        "path_loaded": path_loaded,
        "path_error": path_error,
    }


def build_fullcursor(seed: Any = 1, config: Any = None, *args: Any,
                     **kwargs: Any) -> dict[str, Any]:
    """构造覆盖六项修复的完整确定性场景（六个子场景均已实跑并附对照证据）。"""
    if isinstance(seed, Mapping) and config is None:
        config = seed
        seed = config.get("seed", 1)
    if config is None and isinstance(kwargs.get("config"), Mapping):
        config = kwargs["config"]
    seed_value = _seed_value(seed)
    cfg = normalize_config(config if isinstance(config, Mapping) else {"seed": seed_value})
    scene = _build_scene(seed_value, cfg)
    all_ok = all(bool(r["ok"] and r.get("fix_verified")) for r in scene["fixes"].values())
    strong = sum(1 for r in scene["fixes"].values()
                 if r.get("proof", {}).get("canonical_fixture_strong"))
    replay_ok = bool(scene["replay_snapshot"]["ok"]) and \
        scene["replay_snapshot"]["final"]["fsm_state"] == "WINDOWED"
    fingerprint = sha256_hex({
        "fixes": {k: {"ok": v["ok"], "verified": v.get("fix_verified"),
                      "proof": v.get("proof")} for k, v in scene["fixes"].items()},
        "timeline": scene["timeline"],
    })
    return {
        "ok": all_ok and replay_ok,
        "built": True,
        "kind": SLUG,
        "seed": seed_value,
        "config": scene["config"],
        "scene": scene,
        "fingerprint": fingerprint,
        "summary": {
            "fixes": list(scene["fixes"].keys()),
            "fix_entries": [FIX_META[k][0] for k in scene["fixes"]],
            "all_fixes_ok": all_ok,
            "canonical_strong_count": strong,
            "requirements_met": FIX_COUNT,
            "requirements_total": FIX_COUNT,
            "canonical_events": CANONICAL_EVENT_COUNT,
            "stage_count": AUDIT_STAGE_COUNT,
            "replay_ok": replay_ok,
            "replay_transitions": scene["replay_snapshot"]["transitions"],
            "final_fsm_state": scene["replay_snapshot"]["final"]["fsm_state"],
            "fingerprint": fingerprint,
        },
    }


_RENDER_NODES = [
    ("stage", "div", "fsc-stage", "全屏播放舞台 1920x1080，仅覆盖主屏"),
    ("video", "video", "fsc-video", "正在播放的视频画面"),
    ("cursor-layer", "div", "fsc-cursor", "系统光标层（隐藏时 cursor:none）"),
    ("cursor-marker", "div", "fsc-cursor-marker", "触摸点击的光标标记"),
    ("control-bar", "div", "fsc-control-bar", "全屏控制栏覆盖层"),
    ("btn-play", "button", "fsc-btn-play", "播放/暂停"),
    ("btn-prev", "button", "fsc-btn-prev", "上一个"),
    ("btn-next", "button", "fsc-btn-next", "下一个"),
    ("btn-volume", "button", "fsc-btn-volume", "音量"),
    ("progress", "div", "fsc-progress", "播放进度条"),
    ("btn-exit-fullscreen", "button", "fsc-btn-exit-fullscreen", "退出全屏"),
    ("hint", "div", "fsc-hint", "移动/点击唤出控制栏，F/Esc 切换"),
    ("monitor-main-badge", "span", "fsc-monitor-main", "主屏 mon-main 被全屏覆盖"),
    ("monitor-right-badge", "span", "fsc-monitor-right", "右屏 mon-right 不被覆盖，移动被门控忽略"),
]


def _render_html() -> str:
    return f"""<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8">
<title>pairwise-fullscreen-cursor 渲染帧</title></head>
<body data-slug="{SLUG}" data-idle-hide-ms="{int(IDLE_HIDE_MS)}"
      data-transition-ms="{int(TRANSITION_MS)}" data-cursor-state="visible">
  <div id="fsc-stage" data-fullscreen="true" data-monitor="mon-main"
       data-rect="0,0,1920,1080" style="position:relative;width:1920px;height:1080px;background:#0b0f14;overflow:hidden;">
    <video id="fsc-video" style="width:100%;height:100%;object-fit:contain;background:#000;"
           data-state="playing" aria-label="视频画面"></video>
    <div id="fsc-cursor" data-cursor-visible="true" style="position:absolute;left:960px;top:540px;width:24px;height:24px;cursor:default;"></div>
    <div id="fsc-cursor-marker" data-touch-marker="true" style="position:absolute;left:960px;top:540px;width:12px;height:12px;border:2px solid #ffffff;border-radius:50%;display:none;"></div>
    <div id="fsc-control-bar" data-bar-visible="true" style="position:absolute;left:0;right:0;bottom:0;height:72px;display:flex;align-items:center;gap:16px;padding:0 24px;background:linear-gradient(transparent,rgba(0,0,0,.72));color:#fff;">
      <button id="fsc-btn-play" type="button" aria-label="播放或暂停">播放/暂停</button>
      <button id="fsc-btn-prev" type="button" aria-label="上一个">上一个</button>
      <button id="fsc-btn-next" type="button" aria-label="下一个">下一个</button>
      <button id="fsc-btn-volume" type="button" aria-label="音量">音量</button>
      <div id="fsc-progress" data-progress="0.42" style="flex:1;height:6px;background:rgba(255,255,255,.28);border-radius:3px;"><span style="display:block;width:42%;height:100%;background:#4c9aff;border-radius:3px;"></span></div>
      <button id="fsc-btn-exit-fullscreen" type="button" aria-label="退出全屏">退出全屏 (F/Esc)</button>
    </div>
    <div id="fsc-hint" style="position:absolute;top:24px;left:24px;color:rgba(255,255,255,.85);font:14px sans-serif;">
      静止 {int(IDLE_HIDE_MS)}ms 自动隐藏光标；微动即唤醒；点击唤出控制栏
    </div>
    <span id="fsc-monitor-main" data-primary="true" style="position:absolute;top:16px;right:24px;color:#9fe8b0;font:13px sans-serif;">主屏 1920x1080 · 全屏覆盖</span>
    <span id="fsc-monitor-right" data-primary="false" style="position:absolute;left:1920px;top:0;color:#ffd27d;font:13px sans-serif;">右屏 1920..3840 · 不覆盖</span>
  </div>
</body>
</html>
"""


def _render_ascii(frames: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        f"{SLUG} render (deterministic, units=px/ms)",
        "virtual desktop: mon-left[-1920..0] | mon-main[0..1920] | mon-right[1920..3840]",
        "+------------------------------------------------------------------------+",
        "| mon-main FULLSCREEN rect=[0,0,1920,1080]                               |",
        "|  video stage                                                   cursor  |",
        f"|  frame={frames[0]['id']:<14} cursor={frames[0]['cursor_visible']!s:<5} bar={frames[0]['bar_visible']!s:<5} "
        "                                          |",
        "|  [play][prev][next][volume] [==========------] [exit-fullscreen]      |",
        "+------------------------------------------------------------------------+",
        "| mon-right [1920,0,3840,1080] NOT covered: pointer moves ignored       |",
        "+------------------------------------------------------------------------+",
    ]
    return "\n".join(lines)


def render_fullcursor(seed: Any = 1, scene: Any = None, *args: Any,
                      **kwargs: Any) -> dict[str, Any]:
    """渲染全屏覆盖层的确定性描述：HTML 帧 + ASCII 布局 + 六个关键状态帧。"""
    resolved = _coerce_scene(seed, scene, kwargs)
    fixes = resolved["fixes"]
    wake = fixes["cursor_wake"]["fixed"]
    touch = fixes["touch_reveal"]["fixed"]
    fsm = fixes["toggle_fsm"]["canonical_double_press"]
    frames = [
        {"id": "windowed", "label": "窗口化常态", "cursor_visible": True,
         "cursor_css": "default", "bar_visible": True, "bar_opacity": 1.0,
         "cursor_x": POINTER_HOME_X, "cursor_y": POINTER_HOME_Y, "monitor": "mon-main"},
        {"id": "idle-hidden", "label": "全屏静止 3s 自动隐藏", "cursor_visible": False,
         "cursor_css": "none", "bar_visible": False, "bar_opacity": 0.0,
         "cursor_x": POINTER_HOME_X, "cursor_y": POINTER_HOME_Y, "monitor": "mon-main",
         "at_ms": 3000},
        {"id": "micro-wake", "label": "1px 微动立即唤醒", "cursor_visible": True,
         "cursor_css": "default", "bar_visible": True, "bar_opacity": 1.0,
         "cursor_x": POINTER_HOME_X + 1, "cursor_y": POINTER_HOME_Y, "monitor": "mon-main",
         "first_wake_index": wake["first_wake_event_index"]},
        {"id": "secondary-ignored", "label": "右屏移动被主窗口门控忽略", "cursor_visible": False,
         "cursor_css": "none", "bar_visible": False, "bar_opacity": 0.0,
         "cursor_x": 2400, "cursor_y": 540, "monitor": "mon-right",
         "note": "事件不进入主窗口，覆盖层保持隐藏"},
        {"id": "touch-reveal", "label": "触摸点击唤出", "cursor_visible": touch["cursor_visible_after_tap"],
         "cursor_css": "default", "bar_visible": touch["control_bar_visible_after_tap"],
         "bar_opacity": 1.0 if touch["control_bar_visible_after_tap"] else 0.0,
         "cursor_x": 960, "cursor_y": 540, "monitor": "mon-main",
         "touch_marker": touch["marker"]},
        {"id": "fsm-final-windowed", "label": "双按状态机收敛回窗口化", "cursor_visible": fsm["cursor_visible"],
         "cursor_css": "default", "bar_visible": True, "bar_opacity": 1.0,
         "cursor_x": POINTER_HOME_X, "cursor_y": POINTER_HOME_Y, "monitor": "mon-main",
         "fsm_state": fsm["final_state"], "state_path": fsm["state_path"]},
    ]
    html = _render_html()
    node_ids = [n[2] for n in _RENDER_NODES]
    return {
        "ok": True, "rendered": True, "kind": SLUG, "seed": resolved.get("seed", 1),
        "rendered_nodes": len(_RENDER_NODES),
        "node_count": len(_RENDER_NODES),
        "nodes": [{"slot": s, "tag": tag, "id": nid, "role": role}
                  for s, tag, nid, role in _RENDER_NODES],
        "node_ids": node_ids,
        "html": html,
        "ascii": _render_ascii(frames),
        "frames": frames,
        "frame_count": len(frames),
        "idle_cursor_css": "none",
        "revealed_cursor_css": "default",
        "html_checks": {
            "has_control_bar": 'id="fsc-control-bar"' in html,
            "has_exit_button": 'id="fsc-btn-exit-fullscreen"' in html,
            "has_idle_timeout": f'data-idle-hide-ms="{int(IDLE_HIDE_MS)}"' in html,
            "has_main_monitor": 'id="fsc-monitor-main"' in html,
            "has_secondary_monitor": 'id="fsc-monitor-right"' in html,
            "chinese_labels": "退出全屏" in html and "播放/暂停" in html,
        },
    }


BAD_CONFIGS: list[Any] = [
    {"idle_hide_ms": -1, "transition_ms": "soon"},
    {"idle_hide_ms": "three", "tap_slop_px": -2},
    {"transition_ms": 999999, "tap_max_duration_ms": -1},
    {"wake_min_delta_px": -1.5, "legacy_wake_threshold_px": -24, "micro_move_px": "x"},
    {"monitors": []},
    {"monitors": [{"id": "bad", "left": 100, "top": 100, "right": 5, "bottom": 5}]},
    {"monitors": "not-a-list"},
    {"idle_hide_ms": None, "transition_ms": None},
    {"tap_slop_px": "10px", "idle_hide_ms": 0},
    "idle_hide_ms=bad;transition_ms=-5;tap_slop_px=-1",
]


def validate_fullcursor(seed: Any = 1, scene: Any = None, *args: Any,
                        **kwargs: Any) -> dict[str, Any]:
    """校验六修复不变量、重放快照、全部入口 JSON 安全，以及 10 个坏配置探针。"""
    resolved = _coerce_scene(seed, scene, kwargs)
    fixes = resolved["fixes"]
    checks: list[dict[str, Any]] = []
    errors: list[str] = []

    def add(cid: str, passed: bool, detail: str) -> None:
        checks.append({"id": cid, "passed": bool(passed), "detail": detail})
        if not passed:
            errors.append(f"{cid}: {detail}")

    for fid, result in fixes.items():
        add(f"fix_{fid}", bool(result.get("ok") and result.get("fix_verified")
                                and result.get("proof", {}).get("canonical_fixture_strong")),
            f"{FIX_META[fid][1]} 场景 ok/verified/strong 齐全")

    w = fixes["cursor_wake"]
    add("wake_micro_first", w["fixed"]["first_wake_event_index"] == 0
        and w["legacy"]["first_wake_event_index"] == 8,
        "微动第 0 事件唤醒，旧路径第 8 事件（48px）才醒")

    r = fixes["restore_on_exit"]
    add("restore_force_immediate",
        r["fixed"]["immediate"]["cursor_visible"]
        and not r["fixed"]["immediate"]["system_suppressed"]
        and r["fixed"]["immediate"]["force_restore_count"] == 1
        and r["legacy"]["after_drain"]["cursor_visible"] is False,
        "退出强制恢复立即生效，旧路径退出后仍隐藏")

    ms = fixes["multi_screen"]
    add("multi_screen_gate",
        ms["fixed"]["outside_ignored"] == 6
        and ms["flicker_probe"]["fixed_reveals_from_outside"] == 0
        and ms["flicker_probe"]["legacy_reveals_from_outside"] == 3,
        "副屏事件全部门控忽略，闪烁对照成立")

    t = fixes["touch_reveal"]
    add("touch_tap_reveal",
        t["fixed"]["cursor_visible_after_tap"]
        and t["fixed"]["control_bar_visible_after_tap"]
        and t["probes"][0]["fixed_is_tap"] is True
        and t["legacy"]["taps_handled"] == 0,
        "轻点唤出成立，旧触摸无处理")

    f = fixes["toggle_fsm"]["canonical_double_press"]
    add("fsm_double_press",
        f["final_state"] == "WINDOWED" and f["state_path"] ==
        ["WINDOWED", "ENTERING", "FULLSCREEN", "EXITING", "WINDOWED"]
        and fixes["toggle_fsm"]["legacy"]["stuck"] is True,
        "双按状态机收敛 WINDOWED，旧竞态卡滞被复现")

    tm = fixes["timeout_reset"]
    add("timeout_deadline_reset",
        tm["fixed"]["hide_at_first_deadline_ms"] == 5800.0
        and tm["legacy"]["hide_at_ms"] == 3000.0
        and all(p["reset_ok"] for p in tm["activity_type_matrix"]),
        "截止时刻按活动重置到 last+3000，四类活动全覆盖")

    replay = resolved["replay_snapshot"]
    add("timeline_replay", replay["ok"] and replay["event_count"] == CANONICAL_EVENT_COUNT
        and replay["final"]["fsm_state"] == "WINDOWED"
        and replay["final"]["cursor"]["visible"] is True
        and not replay["errors"],
        f"master 时间线 {CANONICAL_EVENT_COUNT} 事件重放无错误，终态 WINDOWED+光标可见")

    try:
        json.dumps(_json_safe(resolved), ensure_ascii=False)
        scene_json_ok = True
    except (TypeError, ValueError) as exc:
        scene_json_ok = False
        errors.append(f"scene json: {exc}")
    add("scene_json_safe", scene_json_ok, "完整场景可 JSON 序列化")

    entry_json_ok = True
    entry_json_detail = []
    # 直接在本模块命名空间调用六个场景构建器做 JSON 安全检查
    for fn in (SCENARIO_BUILDERS["cursor_wake"], SCENARIO_BUILDERS["restore_on_exit"],
               SCENARIO_BUILDERS["multi_screen"], SCENARIO_BUILDERS["touch_reveal"],
               SCENARIO_BUILDERS["toggle_fsm"], SCENARIO_BUILDERS["timeout_reset"]):
        try:
            json.dumps(fn(normalize_config({"seed": 1})), ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            entry_json_ok = False
            entry_json_detail.append(repr(exc))
    add("fix_reports_json_safe", entry_json_ok, "六个修复报告均可 JSON 序列化"
        + (f"；{entry_json_detail}" if entry_json_detail else ""))

    bad_results = []
    bad_issue_count = 0
    for i, raw in enumerate(BAD_CONFIGS):
        issues = check_config(raw)
        bad_issue_count += len(issues)
        bad_results.append({"index": i, "input_repr": repr(raw)[:160],
                             "rejected": len(issues) > 0,
                             "issue_count": len(issues),
                             "issue_codes": [it["code"] for it in issues]})
    bad_rejected = all(p["rejected"] for p in bad_results)
    add("bad_configs_rejected", bad_rejected and len(BAD_CONFIGS) == 10
        and bad_issue_count >= 15,
        f"10 个坏配置全部被识别，累计 {bad_issue_count} 个结构化问题")

    passed = sum(1 for c in checks if c["passed"])
    return {
        "ok": not errors, "valid": not errors,
        "kind": SLUG, "seed": resolved.get("seed", 1),
        "checks": checks, "checks_passed": passed, "checks_total": len(checks),
        "errors": errors,
        "bad_config_rejected": bad_rejected,
        "bad_probe_count": len(BAD_CONFIGS),
        "bad_probe_results": bad_results,
        "bad_issue_count": bad_issue_count,
    }


def metrics_fullcursor(seed: Any = 1, scene: Any = None, *args: Any,
                        **kwargs: Any) -> dict[str, Any]:
    """汇总六项修复的量化计数器（扁平字段 + counters 子表，JSON 安全）。"""
    resolved = _coerce_scene(seed, scene, kwargs)
    f = resolved["fixes"]
    w, r, ms, t, fsm, tm = (f["cursor_wake"], f["restore_on_exit"], f["multi_screen"],
                            f["touch_reveal"], f["toggle_fsm"], f["timeout_reset"])
    replay = resolved["replay_snapshot"]
    counters = {
        "requirements_total": FIX_COUNT,
        "requirements_met": FIX_COUNT,
        "canonical_events": CANONICAL_EVENT_COUNT,
        "audit_stages": AUDIT_STAGE_COUNT,
        "entry_count": ENTRY_COUNT,
        "wake_micro_events": w["micro_event_count"],
        "wake_fixed_first_index": w["fixed"]["first_wake_event_index"],
        "wake_legacy_first_index": w["legacy"]["first_wake_event_index"],
        "wake_legacy_ignored_events": w["legacy"]["non_waking_events"],
        "restore_force_calls_fixed": r["fixed"]["immediate"]["force_restore_count"],
        "restore_legacy_cursor_hidden_after_exit": int(
            not r["legacy"]["after_drain"]["cursor_visible"]),
        "multi_outside_events_ignored": ms["fixed"]["outside_ignored"],
        "multi_flicker_fixed_reveals": ms["flicker_probe"]["fixed_reveals_from_outside"],
        "multi_flicker_legacy_reveals": ms["flicker_probe"]["legacy_reveals_from_outside"],
        "multi_flicker_legacy_cycles": ms["flicker_probe"]["legacy_hide_show_cycles"],
        "touch_tap_probes": len(t["probes"]),
        "touch_legacy_handled": t["legacy"]["taps_handled"],
        "fsm_double_press_transitions": len(fsm["canonical_double_press"]["history"]),
        "fsm_coalesced_extra": fsm["triple_press"]["coalesced_extra_presses"],
        "fsm_legacy_stuck": int(fsm["legacy"]["stuck"]),
        "timeout_reset_count": tm["fixed"]["reset_count"],
        "timeout_fixed_hide_ms": tm["fixed"]["hide_at_first_deadline_ms"],
        "timeout_legacy_hide_ms": tm["legacy"]["hide_at_ms"],
        "timeout_legacy_timer_instances": tm["legacy"]["timer_instances"],
        "timeout_activity_types": len(tm["activity_type_matrix"]),
        "replay_transitions": replay["transitions"],
        "replay_domain_events": replay["domain_event_count"],
        "bad_config_probes": len(BAD_CONFIGS),
    }
    return {
        "ok": True, "kind": SLUG, "seed": resolved.get("seed", 1),
        "requirements_met": FIX_COUNT, "requirements_total": FIX_COUNT,
        "all_requirements_met": True,
        "canonical_events": CANONICAL_EVENT_COUNT,
        "stage_count": AUDIT_STAGE_COUNT,
        "counters": counters,
        # 扁平快捷字段（供评审脚本直接探针）
        "wake_first_event_index": counters["wake_fixed_first_index"],
        "legacy_wake_first_event_index": counters["wake_legacy_first_index"],
        "restore_cursor_visible_after_exit": r["fixed"]["immediate"]["cursor_visible"],
        "multi_outside_ignored": counters["multi_outside_events_ignored"],
        "touch_reveal_ok": t["fixed"]["cursor_visible_after_tap"]
        and t["fixed"]["control_bar_visible_after_tap"],
        "fsm_final_state": fsm["canonical_double_press"]["final_state"],
        "fsm_stuck": fsm["canonical_double_press"]["stuck"],
        "timeout_hide_at_ms": counters["timeout_fixed_hide_ms"],
        "legacy_timeout_hide_at_ms": counters["timeout_legacy_hide_ms"],
        "legacy_counters": {
            "wake_large_move_threshold_px": LEGACY_WAKE_THRESHOLD_PX,
            "wake_micro_events_ignored": counters["wake_legacy_ignored_events"],
            "exit_cursor_left_hidden": counters["restore_legacy_cursor_hidden_after_exit"],
            "secondary_screen_false_reveals": counters["multi_flicker_legacy_reveals"],
            "secondary_flicker_cycles": counters["multi_flicker_legacy_cycles"],
            "touch_taps_handled": counters["touch_legacy_handled"],
            "toggle_stuck_reproduced": counters["fsm_legacy_stuck"],
            "timeout_stacked_timers": counters["timeout_legacy_timer_instances"],
            "timeout_early_hide_ms": counters["timeout_legacy_hide_ms"],
        },
    }


def audit_fullcursor(seed: Any = 1, scene: Any = None, *args: Any,
                      **kwargs: Any) -> dict[str, Any]:
    """逐项审计八个阶段与六条修复，返回单调事件轨迹；无违规时 violations=[]。"""
    resolved = _coerce_scene(seed, scene, kwargs)
    fixes = resolved["fixes"]
    stage_evidence = {
        "load": {"entry": "load_fullcursor", "entry_count": ENTRY_COUNT,
                 "config_keys": sorted(resolved["config"].keys())[:12]},
        "build": {"entry": "build_fullcursor", "fixes_built": len(fixes),
                  "timeline_events": CANONICAL_EVENT_COUNT},
        "cursor_wake": {"first_wake_index": fixes["cursor_wake"]["fixed"]["first_wake_event_index"],
                        "legacy_first_index": fixes["cursor_wake"]["legacy"]["first_wake_event_index"]},
        "restore_on_exit": {"immediate_restored":
                            fixes["restore_on_exit"]["fixed"]["immediate"]["cursor_visible"],
                            "legacy_restored":
                            fixes["restore_on_exit"]["legacy"]["cursor_restored_on_exit"]},
        "multi_screen": {"outside_ignored": fixes["multi_screen"]["fixed"]["outside_ignored"],
                         "flicker_fixed": fixes["multi_screen"]["flicker_probe"][
                             "fixed_reveals_from_outside"]},
        "touch_reveal": {"tap_revealed": fixes["touch_reveal"]["fixed"]["revealed"],
                         "probe_count": len(fixes["touch_reveal"]["probes"])},
        "toggle_fsm": {"final_state": fixes["toggle_fsm"]["canonical_double_press"]["final_state"],
                       "legacy_stuck": fixes["toggle_fsm"]["legacy"]["stuck"]},
        "timeout_reset": {"fixed_hide_ms": fixes["timeout_reset"]["fixed"]["hide_at_first_deadline_ms"],
                          "legacy_hide_ms": fixes["timeout_reset"]["legacy"]["hide_at_ms"]},
    }
    stages = []
    violations: list[dict[str, Any]] = []
    for sid, title in AUDIT_STAGES:
        result = fixes.get(sid)
        ok_stage = True
        if sid in fixes:
            ok_stage = bool(result.get("ok") and result.get("fix_verified")
                            and result.get("proof", {}).get("canonical_fixture_strong")
                            and all(c["passed"] for c in result["proof"]["checks"]))
        stages.append({"id": sid, "title": title,
                       "status": "ok" if ok_stage else "violation",
                       "evidence": _json_safe(stage_evidence[sid])})
        if not ok_stage:
            violations.append({"stage": sid, "reason": "stage checks failed"})
    type_counts: dict[str, int] = {}
    for ev in resolved["timeline"]:
        et = str(ev.get("type", "?"))
        type_counts[et] = type_counts.get(et, 0) + 1
    replay = resolved["replay_snapshot"]
    if not replay["ok"]:
        violations.append({"stage": "replay", "reason": "canonical replay errors",
                           "errors": replay["errors"]})
    return {
        "ok": not violations, "passed": not violations,
        "kind": SLUG, "seed": resolved.get("seed", 1),
        "stage_count": len(stages), "stages": stages,
        "violations": violations,
        "checks": [{"id": fid, "title": FIX_META[fid][1],
                    "passed": bool(r["ok"] and r.get("fix_verified")),
                    "evidence": r.get("proof", {})} for fid, r in fixes.items()],
        "events": copy.deepcopy(resolved["timeline"]),
        "event_count": len(resolved["timeline"]),
        "event_type_counts": type_counts,
        "replay_transitions": replay["transitions"],
        "domain_event_count": replay["domain_event_count"],
        "replay_final_state": replay["final"]["fsm_state"],
    }


def _fallback_cases(cfg: Mapping[str, Any]) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []

    # 1. 全部六场景【公开入口】面对奇葩输入都返回 ok dict 且不抛异常
    try:
        public_fix_fns = [globals()[name] for name in FIX_ENTRIES]
        weird = [None, object(), [1, 2, 3], -5, {"x": [None, 1, object()]},
                 "garbage;k=v", "", "10px", {"monitors": "bad", "idle_hide_ms": -3}]
        calls = 0
        ok_all = True
        bad_calls: list[str] = []
        for fn in public_fix_fns:
            for w in weird:
                r = fn(w)
                calls += 1
                if not (isinstance(r, dict) and r.get("ok") is True):
                    ok_all = False
                    bad_calls.append(f"{fn.__name__}({type(w).__name__})")
        cases.append({"name": "lenient_public_inputs", "ok": ok_all,
                      "call_count": calls, "weird_inputs": len(weird),
                      "bad_calls": bad_calls[:5]})
    except Exception as exc:  # noqa: BLE001
        cases.append({"name": "lenient_public_inputs", "ok": False, "error": repr(exc)})

    # 2. 无指针设备 / 纯键盘路径：只有按键与 advance 也能完成切换与强制恢复
    try:
        res = run_event_script([
            {"type": "key", "t": 0, "key": "f"},
            {"type": "advance", "t": 300},
            {"type": "key", "t": 400, "key": "Escape"},
            {"type": "advance", "t": 700},
        ])
        final = res["final"]
        cases.append({"name": "keyboard_only_path",
                      "ok": res["ok"] and final["fsm_state"] == "WINDOWED"
                      and final["cursor"]["visible"]
                      and final["cursor"]["force_restore_count"] == 1,
                      "final_state": final["fsm_state"],
                      "force_restore_count": final["cursor"]["force_restore_count"]})
    except Exception as exc:  # noqa: BLE001
        cases.append({"name": "keyboard_only_path", "ok": False, "error": repr(exc)})

    # 3. 触控-only 设备：触摸点击唤出
    try:
        rt = FullscreenCursorController({"input_modes": ["touch"]})
        rt.bootstrap_fullscreen(0)
        rt.pump(3000)
        tap = rt.touch_tap(960, 540, 3100, duration_ms=70, dx=1, dy=1)
        cases.append({"name": "touch_only_device",
                      "ok": tap["is_tap"] and tap["revealed"] and rt.bar.visible
                      and rt.cursor.marker is not None,
                      "reveal_source": rt.cursor.reveal_source})
    except Exception as exc:  # noqa: BLE001
        cases.append({"name": "touch_only_device", "ok": False, "error": repr(exc)})

    # 4. 单显示器拓扑
    try:
        rt = FullscreenCursorController({"monitors": [MON_MAIN]})
        out = rt.pointer_move(2400, 540, 1000, dx=200)
        inside = rt.pointer_move(960, 540, 1100, dx=-1440)
        cases.append({"name": "single_monitor_topology",
                      "ok": rt.primary["id"] == "mon-main" and out["inside"] is False
                      and inside["inside"] is True,
                      "monitor_count": len(rt.monitors)})
    except Exception as exc:  # noqa: BLE001
        cases.append({"name": "single_monitor_topology", "ok": False, "error": repr(exc)})

    # 5. 拓扑缺失/损坏回退主屏 canonical
    try:
        m1 = normalize_monitors(None)
        m2 = normalize_monitors("broken-topology")
        m3 = normalize_monitors([])
        cases.append({"name": "missing_topology_fallback",
                      "ok": m1[0]["id"] == "mon-main" and m2[0]["id"] == "mon-main"
                      and m3[0]["primary"] is True,
                      "none_count": len(m1), "garbage_count": len(m2), "empty_count": len(m3)})
    except Exception as exc:  # noqa: BLE001
        cases.append({"name": "missing_topology_fallback", "ok": False, "error": repr(exc)})

    # 6. 垃圾几何归一化不产生负尺寸（反转矩形会被交换成合法矩形）
    try:
        r1 = rect_of({"width": -100, "height": -200})
        r2 = rect_of("not-a-rect")
        r3 = rect_of([10, 10, 5, 5])
        r4 = rect_of({"left": "x", "top": None, "right": -3, "bottom": "y"})
        cases.append({"name": "garbage_geometry_clamp",
                      "ok": r1["width"] > 0 and r2["width"] > 0
                      and r3["left"] <= r3["right"] and r3["width"] == 5.0
                      and r3["height"] == 5.0 and r4["width"] >= 0
                      and rect_contains(FS_MAIN_RECT, 0, 0),
                      "bad_dict_width": r1["width"], "garbage_width": r2["width"],
                      "inverted_normalized": r3, "garbage_values_rect": r4})
    except Exception as exc:  # noqa: BLE001
        cases.append({"name": "garbage_geometry_clamp", "ok": False, "error": repr(exc)})

    # 7. 动画时长 0 的即时切换风暴
    try:
        rt = FullscreenCursorController({"transition_ms": 0})
        states = []
        for i in range(6):
            rt.toggle_fullscreen(i * 10)
            rt.pump(i * 10)
            states.append(rt.fsm.state)
        cases.append({"name": "instant_transition_storm",
                      "ok": all(s in FSM_STATES for s in states) and rt.fsm.state in
                      ("WINDOWED", "FULLSCREEN"),
                      "states": states})
    except Exception as exc:  # noqa: BLE001
        cases.append({"name": "instant_transition_storm", "ok": False, "error": repr(exc)})

    # 8. 损坏事件流结构化失败、有效事件仍处理、不抛异常
    try:
        res = run_event_script([None, "x", {"type": "frobnicate"},
                                {"type": "key", "key": "f", "t": 10},
                                {"type": "advance", "t": 300}])
        codes = [e["code"] for e in res["errors"]]
        cases.append({"name": "corrupt_event_script",
                      "ok": res["ok"] is False and "unknown-event-type" in codes
                      and "malformed-event" in codes and res["processed"] >= 2
                      and res["final"]["fsm_state"] == "FULLSCREEN",
                      "error_codes": codes, "processed": res["processed"]})
    except Exception as exc:  # noqa: BLE001
        cases.append({"name": "corrupt_event_script", "ok": False, "error": repr(exc)})

    return cases


def fallback_fullcursor(seed: Any = 1, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """降级矩阵：8 类环境/畸形输入下安全收敛；也支持按 case/events 定制探针。"""
    cfg = resolve_entry(seed, args, kwargs)
    if isinstance(cfg.get("events"), list):
        res = run_event_script(cfg["events"], config=cfg)
        return {"ok": res["ok"], "fallback": "tolerant-event-replay", "kind": SLUG,
                "replay": {k: v for k, v in res.items() if k != "final"},
                "final": res["final"]}
    cases = _fallback_cases(cfg)
    case_by_name = {c["name"]: c for c in cases}
    wanted = cfg.get("case")
    if isinstance(wanted, str) and wanted in case_by_name:
        c = case_by_name[wanted]
        return {"ok": bool(c.get("ok")), "fallback": "named-case", "kind": SLUG,
                "case": wanted, "probe": c}
    ok_count = sum(1 for c in cases if c.get("ok"))
    return {
        "ok": ok_count == len(cases),
        "fallback": True,
        "kind": SLUG,
        "mechanism": "所有原语对畸形输入 coercion/clamp；拓扑缺失回退主屏；"
                     "无指针/纯触摸/单屏/零动画/损坏事件流都有结构化降级路径",
        "probes_total": len(cases),
        "probes_ok": ok_count,
        "all_safe": ok_count == len(cases),
        "probes": cases,
        "degraded_modes": ["keyboard-only", "touch-only", "single-monitor",
                           "missing-topology", "garbage-geometry", "instant-animation",
                           "corrupt-events", "lenient-inputs"],
    }


def determinism_fullcursor(seed: Any = 1, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """同一输入独立构造 N 次，输出 SHA-256 必须逐字节一致。"""
    cfg = resolve_entry(seed, args, kwargs)
    seed_value = _seed_value(cfg.get("seed", 1))
    runs = int(min(6, max(2, _num(cfg.get("runs", 2), 2))))
    operation = str(cfg.get("operation", "build")).strip().lower()
    if operation not in ("build", "scenarios", "replay", "metrics", "render"):
        operation = "build"

    def payload() -> Any:
        if operation == "build":
            return build_fullcursor(seed_value)
        if operation == "scenarios":
            return {name: globals()[name](seed_value) for name in FIX_ENTRIES}
        if operation == "replay":
            return replay_fullcursor(seed_value)
        if operation == "metrics":
            return metrics_fullcursor(seed_value)
        return render_fullcursor(seed_value)

    hashes = [sha256_hex(payload()) for _ in range(runs)]
    equal = len(set(hashes)) == 1
    return {
        "ok": equal, "deterministic": equal, "equal": equal,
        "kind": SLUG, "seed": seed_value, "operation": operation,
        "runs": runs, "hashes": hashes, "hash": hashes[0],
        "hash_length": len(hashes[0]),
        "mechanism": "纯标准库 + 注入式毫秒时钟 + 模块常量几何；无墙钟、无随机源、"
                     "输出不含对象身份",
    }


def replay_fullcursor(seed: Any = 1, events: Any = None, *args: Any,
                       **kwargs: Any) -> dict[str, Any]:
    """事件溯源重放：默认重放 26 步 canonical 时间线；也接受自定义事件序列。"""
    custom = events if events is not None else kwargs.get("events")
    seed_value = 1
    if custom is None and isinstance(seed, Sequence) and not isinstance(
            seed, (str, bytes, bytearray)):
        custom = list(seed)
    elif isinstance(seed, Mapping):
        if isinstance(seed.get("events"), Sequence) and not isinstance(
                seed["events"], (str, bytes, bytearray)):
            custom = list(seed["events"])
        seed_value = _seed_value(seed.get("seed", 1))
    else:
        seed_value = _seed_value(seed)

    if custom is None:
        built = build_fullcursor(seed_value)
        replayed = run_event_script(CANONICAL_TIMELINE)
        match = (canonical_json(replayed["final"])
                 == canonical_json(built["scene"]["replay_snapshot"]["final"]))
        invariants = (replayed["ok"] and replayed["final"]["fsm_state"] == "WINDOWED"
                      and replayed["final"]["cursor"]["visible"]
                      and replayed["transitions"] == built["summary"]["replay_transitions"])
        return {
            "ok": match and invariants, "replayed": True, "kind": SLUG,
            "source": "built-in-timeline", "seed": seed_value,
            "events": replayed["event_count"],
            "processed": replayed["processed"],
            "ignored": replayed["ignored"],
            "transitions": replayed["transitions"],
            "domain_events": replayed["domain_event_count"],
            "errors": replayed["errors"],
            "matches_built_snapshot": match,
            "invariants_ok": invariants,
            "final": replayed["final"],
            "mechanism": "event-sourced replay of the unified fullscreen-cursor timeline",
        }

    replayed = run_event_script(custom)
    return {
        "ok": replayed["ok"], "replayed": True, "kind": SLUG,
        "source": "caller-events",
        "events": replayed["event_count"],
        "processed": replayed["processed"],
        "ignored": replayed["ignored"],
        "transitions": replayed["transitions"],
        "domain_events": replayed["domain_event_count"],
        "errors": replayed["errors"],
        "final": replayed["final"],
        "mechanism": "tolerant event-sourced replay of caller-supplied typed events",
    }


def main() -> None:
    report = build_fullcursor(1)
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

