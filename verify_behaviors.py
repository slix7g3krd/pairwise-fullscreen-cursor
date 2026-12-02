#!/usr/bin/env python3
"""pairwise-fullscreen-cursor 六项修复的独立行为自检（纯标准库，不依赖 pytest）。

运行：
    python3 -I verify_behaviors.py

它与仓库自带的契约测试（15 个 fn(1) is not None）和 tests/test_fullcursor_behavior.py
互补：本脚本直接按题面六条修复方针逐条核对返回结构与关键不变量，并覆盖自定义
输入、畸形输入韧性、引擎类直接复用与跨运行确定性。全部通过时退出码 0。
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))

import desktop.fullcursor as mod  # noqa: E402

ok = True
checks_run = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok, checks_run
    checks_run += 1
    status = "PASS" if cond else "FAIL"
    if not cond:
        ok = False
    print(f"[{status}] {name} {detail}")


def section(title: str) -> None:
    print(f"\n== {title} ==")


ENTRIES = mod.ENTRY_NAMES
FIX_ENTRIES = mod.FIX_ENTRIES

# --------------------------------------------------------------------------- #
# 0. 契约入口 f(1)：ok dict、JSON 安全、proof 强对照
# --------------------------------------------------------------------------- #
section("0. 15 个契约入口 f(1)")
for name in ENTRIES:
    r = getattr(mod, name)(1)
    check(f"{name}(1) 是 dict", isinstance(r, dict))
    check(f"{name}(1) ok=True", r.get("ok") is True, str(r.get("errors", ""))[:120])
    try:
        json.dumps(r, ensure_ascii=False)
        json_ok = True
    except (TypeError, ValueError) as exc:
        json_ok = False
        print("   json error:", exc)
    check(f"{name}(1) JSON 安全", json_ok)

for name in FIX_ENTRIES:
    r = getattr(mod, name)(1)
    check(f"{name} proof.canonical_fixture_strong",
          r.get("proof", {}).get("canonical_fixture_strong") is True)
    check(f"{name} 全部 proof checks 通过",
          all(c["passed"] for c in r["proof"]["checks"]),
          str([c["id"] for c in r["proof"]["checks"] if not c["passed"]]))

# --------------------------------------------------------------------------- #
# 1. 光标按微动唤醒
# --------------------------------------------------------------------------- #
section("1. 光标按微动唤醒")
w = mod.fsc_cursor_wake(1)
fx, lg = w["fixed"], w["legacy"]
check("固定路径首个 1px 微动即唤醒 index=0", fx["first_wake_event_index"] == 0,
      f"got {fx['first_wake_event_index']}")
check("固定首唤醒位移 1px", fx["first_wake_delta_px"] == 1.0)
check("固定序列结束光标+控制栏可见",
      fx["cursor_visible_after_sequence"] is True
      and fx["control_bar_visible_after_sequence"] is True)
check("旧路径 24px 门槛、8 次微动全吞",
      lg["threshold_px"] == 24.0 and lg["non_waking_events"] == 8
      and lg["first_wake_event_index"] == 8
      and lg["first_wake_delta_px"] == 48.0,
      f"first={lg['first_wake_event_index']} delta={lg['first_wake_delta_px']}")
pb = {p["name"]: p for p in w["probes"]}
check("探针 1px 固定醒/旧不醒",
      pb["micro-1px"]["fixed_wakes"] is True and pb["micro-1px"]["legacy_wakes"] is False)
check("探针 24px 边界旧路径唤醒", pb["boundary-24px"]["legacy_wakes"] is True)
check("探针 23px 旧路径不唤醒", pb["near-threshold-23px"]["legacy_wakes"] is False)
check("8x3px 微动脉冲旧路径不醒、固定首事件醒",
      pb["micro-burst-8x3px-total-24"]["legacy_wakes"] is False
      and pb["micro-burst-8x3px-total-24"]["fixed_first_index"] == 0
      and pb["micro-burst-8x3px-total-24"]["legacy_first_index"] is None)

rt = mod.FullscreenCursorController()
rt.bootstrap_fullscreen(0)
rt.pump(3000)
check("引擎：3s 静止后光标隐藏", rt.cursor.visible is False)
wr = rt.pointer_move(961, 540, 3100, dx=1, dy=0)
check("引擎：1px 微动返回 woke 且光标/栏可见",
      wr["woke"] is True and rt.cursor.visible and rt.bar.visible)
check("引擎：微动重置截止时刻到 6100", rt.idle_deadline_ms == 6100.0)

# --------------------------------------------------------------------------- #
# 2. 退出按强制恢复
# --------------------------------------------------------------------------- #
section("2. 退出按强制恢复")
rr = mod.fsc_restore_on_exit(1)
im, after = rr["fixed"]["immediate"], rr["fixed"]["after_drain"]
check("退出前处于隐藏抑制态",
      rr["pre_exit"]["cursor_visible"] is False
      and rr["pre_exit"]["system_suppressed"] is True)
check("退出同刻强制恢复：可见/不抑制/深度0/计数1/定时器取消",
      im["cursor_visible"] is True and im["system_suppressed"] is False
      and im["hide_depth"] == 0 and im["force_restore_count"] == 1
      and im["idle_deadline_ms"] is None, str(im))
check("恢复先于 250ms 动画结束（立即，不是回调后）",
      im["fsm_state"] == "EXITING" and im["at_ms"] == 4000.0)
check("动画结束进 WINDOWED 且 5s 后仍可见",
      after["fsm_state"] == "WINDOWED" and after["still_visible_after_5s"] is True)
check("旧路径退出后桌面光标仍隐藏（卡死症状复刻）",
      rr["legacy"]["cursor_restored_on_exit"] is False
      and rr["legacy"]["after_drain"]["desktop_cursor_visible"] is False
      and rr["legacy"]["after_drain"]["user_perceives_system_freeze"] is True)
check("Escape 路径同样强制恢复且只计一次",
      rr["fixed"]["escape_probe"]["cursor_restored"] is True
      and rr["fixed"]["escape_probe"]["force_restore_count"] == 1)
rep = next(p for p in rr["probes"] if p["name"] == "repeated-force-restore-idempotent")
check("重复恢复幂等计数递增且仍可见", rep["fixed_restored"] is True
      and rep["force_counts"][0] == 1 and rep["force_counts"][1] >= 2)

rt2 = mod.FullscreenCursorController()
rt2.bootstrap_fullscreen(0)
rt2.pump(4000)
rt2.exit_fullscreen(4000, reason="verify")
check("引擎：exit_fullscreen 立即清除抑制",
      rt2.cursor.system_suppressed is False and rt2.cursor.hide_depth == 0)
rt2.pump(9000)
check("引擎：排空后 WINDOWED 且光标可见",
      rt2.fsm.state == "WINDOWED" and rt2.cursor.visible is True)

# --------------------------------------------------------------------------- #
# 3. 多屏按主窗口判定
# --------------------------------------------------------------------------- #
section("3. 多屏按主窗口判定")
ms = mod.fsc_multi_screen(1)
check("全屏矩形=主屏 [0,0,1920,1080]，home=mon-main",
      ms["main_window_rect"]["right"] == 1920.0
      and ms["main_window_rect"]["bottom"] == 1080.0
      and ms["home_monitor_id"] == "mon-main")
check("右屏 6 次移动全部忽略",
      ms["fixed"]["outside_ignored"] == 6 and ms["fixed"]["outside_events"] == 6)
check("副屏路径后光标/栏保持隐藏",
      ms["fixed"]["cursor_remains_hidden"] is True
      and ms["fixed"]["bar_remains_hidden"] is True)
check("副屏移动唤醒数=0", ms["fixed"]["wakes_from_outside"] == 0)
fp = ms["flicker_probe"]
check("闪烁探针：固定路径 0 次副屏唤出", fp["fixed_reveals_from_outside"] == 0)
check("闪烁探针：旧全局策略 3 次唤出 / 2 个显隐循环",
      fp["legacy_reveals_from_outside"] == 3
      and fp["legacy_hide_show_cycles"] == 2)
check("回到主屏内移动立即唤醒",
      ms["reentry"]["inside"] is True and ms["reentry"]["woke"] is True)
gp = {p["name"]: p for p in ms["probes"]}
check("几何：主屏中心/右下角/边界 x=1920 命中",
      gp["main-center"]["fixed_counted"] is True
      and gp["main-bottom-right-edge"]["fixed_counted"] is True
      and gp["boundary-x-1920"]["fixed_counted"] is True)
check("几何：右屏中心/近边界不命中且 monitor=mon-right",
      gp["right-center"]["fixed_counted"] is False
      and gp["right-center"]["monitor_id"] == "mon-right"
      and gp["right-near-boundary"]["fixed_counted"] is False)
check("几何：左屏负坐标识别为 mon-left；屏外无 monitor",
      gp["left-monitor"]["monitor_id"] == "mon-left"
      and gp["off-all-screens"]["monitor_id"] is None)
check("旧策略对所有采样点都计活动（对照）",
      all(p["legacy_counted"] is True for p in ms["probes"]))

rt3 = mod.FullscreenCursorController()
rt3.bootstrap_fullscreen(0)
rt3.pump(3000)
o = rt3.pointer_move(2400, 540, 3100, dx=200)
check("引擎：副屏事件 counted=False 且不唤醒",
      o["counted"] is False and o["inside"] is False and rt3.cursor.visible is False)
i = rt3.pointer_move(960, 540, 3200)
check("引擎：主屏内事件 counted=True 且 woke",
      i["counted"] is True and i["woke"] is True)

# --------------------------------------------------------------------------- #
# 4. 触控按点击唤出
# --------------------------------------------------------------------------- #
section("4. 触控按点击唤出")
tc = mod.fsc_touch_reveal(1)
check("canonical 轻点分类成立（80ms/2px）",
      tc["canonical_tap"]["is_tap"] is True
      and tc["canonical_tap"]["inside"] is True)
check("点击唤出 revealed/source/marker/可见",
      tc["fixed"]["revealed"] is True
      and tc["fixed"]["reveal_source"] == "touch-tap"
      and tc["fixed"]["cursor_visible_after_tap"] is True
      and tc["fixed"]["control_bar_visible_after_tap"] is True
      and tc["fixed"]["marker"] == {"x": 960.0, "y": 540.0})
check("点击重置超时到 6100，6099 可见/6100 隐藏",
      tc["fixed"]["idle_deadline_ms"] == 6100.0
      and tc["fixed"]["rehide_check"] == {"at_6099_visible": True, "at_6100_hidden": True})
check("旧实现无触摸监听、0 次处理，但键盘退出可用",
      tc["legacy"]["touch_listener_bound"] is False
      and tc["legacy"]["taps_handled"] == 0
      and tc["legacy"]["keyboard_exit_works"] is True)
tp = {p["name"]: p for p in tc["probes"]}
check("手势分类：slop 边界/零时长算轻点",
      tp["tap-at-slop-boundary"]["fixed_is_tap"] is True
      and tp["zero-duration-tap"]["fixed_is_tap"] is True)
check("手势分类：长按/120px 拖动/超时慢拖不算轻点",
      tp["long-press-600ms"]["fixed_is_tap"] is False
      and tp["drag-120px"]["fixed_is_tap"] is False
      and tp["slow-drag-over-slop"]["fixed_is_tap"] is False)
check("副屏点击被门控不唤出",
      tp["tap-on-secondary-monitor"]["fixed_inside"] is False
      and tp["tap-on-secondary-monitor"]["fixed_reveals"] is False)

rt4 = mod.FullscreenCursorController()
rt4.bootstrap_fullscreen(0)
rt4.pump(3000)
tap = rt4.touch_tap(960, 540, 3100, duration_ms=80, dx=2, dy=0)
check("引擎：touch_tap 返回 handled+revealed 且 bar 可见",
      tap["handled"] is True and tap["revealed"] is True and rt4.bar.visible)

# --------------------------------------------------------------------------- #
# 5. 切换按状态机
# --------------------------------------------------------------------------- #
section("5. 切换按状态机")
tf = mod.fsc_toggle_fsm(1)
d = tf["canonical_double_press"]
check("双按状态路径完整收敛 WINDOWED",
      d["state_path"] == ["WINDOWED", "ENTERING", "FULLSCREEN", "EXITING", "WINDOWED"],
      str(d["state_path"]))
check("双按最终 WINDOWED、不卡、无非法迁移、光标可见",
      d["final_state"] == "WINDOWED" and d["stuck"] is False
      and d["illegal_transitions"] == 0 and d["cursor_visible"] is True)
check("双按期间第二次按键被挂起为 1 个 pending",
      d["presses"][1]["queued"] is True and d["presses"][1]["coalesced"] is False)
check("旧竞态复刻：stuck + transitioning 永久 + 后续按键被拒",
      tf["legacy"]["stuck"] is True
      and tf["legacy"]["transitioning_after_drain"] is True
      and tf["legacy"]["later_toggle_rejected"] is True
      and tf["legacy"]["state_label"] == "stuck-between-windowed-and-fullscreen")
check("三连按合并多余 1 次、终态 WINDOWED",
      tf["triple_press"]["final_state"] == "WINDOWED"
      and tf["triple_press"]["coalesced_extra_presses"] == 1)
check("单按落 FULLSCREEN；稳态再按回 WINDOWED；0ms 动画收敛",
      tf["single_toggle"]["final_state"] == "FULLSCREEN"
      and tf["settled_toggle"]["first_settled_state"] == "FULLSCREEN"
      and tf["settled_toggle"]["final_state"] == "WINDOWED"
      and tf["instant_transition"]["final_state"] == "WINDOWED")

fsm = mod.FullscreenFSM(250)
fsm.request_toggle(0)
q2 = fsm.request_toggle(120)
q3 = fsm.request_toggle(150)
applied = fsm.complete_due(1000)
check("FSM 直接驱动：挂起/合并标志正确",
      q2["queued"] is True and q2["coalesced"] is False
      and q3["coalesced"] is True)
check("FSM 直接驱动：历史四迁移、终态 WINDOWED、pending 清空、完成记录 3 条",
      [h["to"] for h in fsm.history] == ["ENTERING", "FULLSCREEN", "EXITING", "WINDOWED"]
      and fsm.state == "WINDOWED" and fsm.pending is None and len(applied) == 3)

# --------------------------------------------------------------------------- #
# 6. 显示按超时重置
# --------------------------------------------------------------------------- #
section("6. 显示按超时重置")
tr = mod.fsc_timeout_reset(1)
check("四次活动后截止时刻 3500/4400/5200/5800",
      [x["deadline_ms"] for x in tr["deadline_trace"]] == [3500.0, 4400.0, 5200.0, 5800.0])
cp = {c["at_ms"]: c for c in tr["checkpoints"]}
check("3000 与 5799 仍可见（旧 3000 时刻被推后）",
      cp[3000]["cursor_visible"] is True and cp[5799]["cursor_visible"] is True)
check("5800（最后活动 2800+3000）准时隐藏",
      cp[5800]["cursor_visible"] is False and cp[5800]["idle_hid"] is True)
check("6000 活动唤醒并把截止推到 9000；8999 可见/9000 隐藏",
      cp[6000]["woke"] is True and cp[6000]["deadline_ms"] == 9000.0
      and cp[8999]["cursor_visible"] is True and cp[9000]["cursor_visible"] is False)
check("固定路径单一定时器、generation=6、四类活动全重置",
      tr["fixed"]["max_active_timer_count"] == 1
      and tr["fixed"]["timer_generation_final"] == 6
      and tr["fixed"]["all_activity_types_reset"] is True)
check("旧堆叠定时器 5 个实例、3000 早藏、距最后活动 200ms",
      tr["legacy"]["timer_instances"] == 5 and tr["legacy"]["hide_at_ms"] == 3000.0
      and tr["legacy"]["gap_between_last_activity_and_hide_ms"] == 200.0
      and tr["legacy"]["hid_during_recent_activity"] is True)
check("活动类型矩阵 mouse/touch/key/wheel 全部 reset_ok",
      all(p["reset_ok"] for p in tr["activity_type_matrix"]),
      str([(p["source"], p["reset_ok"]) for p in tr["activity_type_matrix"]]))
check("副屏活动不重置超时、3000 照常隐藏",
      tr["outside_gate_probe"]["reset_blocked"] is True
      and tr["outside_gate_probe"]["hide_at_3000"] is True)

rt5 = mod.FullscreenCursorController()
rt5.bootstrap_fullscreen(0)
rt5.pointer_move(961, 540, 500, dx=1)
rt5.touch_tap(960, 540, 1400, duration_ms=50, dx=1)
rt5.key_press("space", 2200)
check("引擎：3 次活动后 generation=4、活动定时器恒 1、deadline=5200",
      rt5.timer_generation == 4 and rt5.active_timer_count == 1
      and rt5.idle_deadline_ms == 5200.0)

# --------------------------------------------------------------------------- #
# 7. 九个流水线入口
# --------------------------------------------------------------------------- #
section("7. 流水线 load/build/render/validate/metrics/audit/fallback/determinism/replay")
ld = mod.load_fullcursor(1)
check("load(1) canonical 15 入口 + 3000ms 常量",
      ld["ok"] is True and ld["entry_count"] == 15
      and ld["constants"]["idle_hide_ms"] == 3000.0)
with tempfile.TemporaryDirectory() as td:
    feed = Path(td) / "feed.json"
    feed.write_text(json.dumps({"idle_hide_ms": 2500, "tap_slop_px": 12}), encoding="utf-8")
    lf = mod.load_fullcursor({"path": str(feed)})
    check("load 自定义 JSON 路径合并文件值",
          lf["ok"] and lf["path_loaded"] and lf["config"]["idle_hide_ms"] == 2500
          and lf["config"]["tap_slop_px"] == 12)
lm = mod.load_fullcursor({"path": "/nonexistent/fsc-feed.json"})
check("load 缺失路径结构化失败不抛异常", lm["ok"] is False and lm["path_error"].startswith("file-not-found"))

b = mod.build_fullcursor(1)
s = b["summary"]
check("build 六修复全 ok、strong=6、事件 26、阶段 8、fingerprint 64",
      b["ok"] and s["all_fixes_ok"] and s["canonical_strong_count"] == 6
      and s["canonical_events"] == 26 and s["stage_count"] == 8
      and len(s["fingerprint"]) == 64 and s["replay_ok"] and s["final_fsm_state"] == "WINDOWED")

rnd = mod.render_fullcursor(1)
check("render 14 节点 / 6 帧 / HTML 关键锚点齐全",
      rnd["ok"] and rnd["rendered_nodes"] == 14 and rnd["frame_count"] == 6
      and all(rnd["html_checks"].values())
      and 'id="fsc-control-bar"' in rnd["html"] and "退出全屏" in rnd["html"])
check("render 隐藏帧 cursor_css=none、唤醒帧=default",
      rnd["frames"][1]["cursor_css"] == "none"
      and rnd["frames"][2]["cursor_css"] == "default")

v = mod.validate_fullcursor(1)
check("validate 16/16 通过、ok", v["ok"] and v["checks_passed"] == v["checks_total"] == 16)
check("validate 10 个坏配置全拒绝、问题数>=15（实测 %d）" % v["bad_issue_count"],
      v["bad_probe_count"] == 10 and v["bad_config_rejected"]
      and all(p["rejected"] for p in v["bad_probe_results"])
      and v["bad_issue_count"] >= 15)
check("check_config 独立校验：坏值有问题、合法配置空",
      bool(mod.check_config({"idle_hide_ms": -1}))
      and bool(mod.check_config({"monitors": []}))
      and mod.check_config({"idle_hide_ms": 3000, "transition_ms": 250}) == [])

mt = mod.metrics_fullcursor(1)
c = mt["counters"]
check("metrics 6/6 需求与关键计数器",
      mt["all_requirements_met"] and mt["requirements_met"] == 6
      and c["canonical_events"] == 26 and c["audit_stages"] == 8
      and c["wake_fixed_first_index"] == 0 and c["wake_legacy_first_index"] == 8
      and c["multi_outside_events_ignored"] == 6
      and mt["fsm_final_state"] == "WINDOWED" and c["fsm_legacy_stuck"] == 1
      and c["timeout_fixed_hide_ms"] == 5800.0
      and c["timeout_legacy_hide_ms"] == 3000.0
      and mt["legacy_counters"]["exit_cursor_left_hidden"] == 1)

au = mod.audit_fullcursor(1)
check("audit 8 阶段全 ok、violations=[]、26 事件",
      au["ok"] and au["violations"] == [] and au["stage_count"] == 8
      and all(st["status"] == "ok" for st in au["stages"])
      and au["event_count"] == 26
      and [st["id"] for st in au["stages"]][:3] == ["load", "build", "cursor_wake"])

fb = mod.fallback_fullcursor(1)
check("fallback 矩阵 8/8 all_safe",
      fb["ok"] and fb["probes_total"] == 8 and fb["probes_ok"] == 8 and fb["all_safe"])
fn_case = mod.fallback_fullcursor({"case": "corrupt_event_script"})
check("fallback 命名 case 路由", fn_case["ok"] is True and fn_case["case"] == "corrupt_event_script")
fb_ev = mod.fallback_fullcursor({"events": [{"type": "key", "key": "f", "t": 1},
                                           {"type": "advance", "t": 300}]})
check("fallback 自定义事件宽容重放", fb_ev["ok"] is True
      and fb_ev["final"]["fsm_state"] == "FULLSCREEN")

dt = mod.determinism_fullcursor(1)
check("determinism(1) 两次哈希一致且 sha256 长度 64",
      dt["deterministic"] and dt["runs"] == 2 and len(dt["hashes"]) == 2
      and dt["hashes"][0] == dt["hashes"][1] and len(dt["hash"]) == 64)
for op in ("build", "scenarios", "replay", "metrics", "render"):
    d3 = mod.determinism_fullcursor({"operation": op, "runs": 3})
    check(f"determinism operation={op} runs=3 三哈希一致",
          d3["deterministic"] and len(set(d3["hashes"])) == 1)

rp = mod.replay_fullcursor(1)
check("replay canonical 26 事件/8 迁移/终态 WINDOWED/光标可见/快照一致",
      rp["ok"] and rp["events"] == 26 and rp["transitions"] == 8
      and rp["final"]["fsm_state"] == "WINDOWED"
      and rp["final"]["cursor"]["visible"] is True
      and rp["matches_built_snapshot"] and rp["invariants_ok"]
      and rp["errors"] == [])
rc = mod.replay_fullcursor([
    {"type": "mouse_move", "x": 100, "y": 100, "t": 10, "dx": 1},
    {"type": "touch_tap", "x": 200, "y": 200, "t": 20, "duration_ms": 50},
    {"type": "key", "key": "f", "t": 30},
    {"type": "advance", "t": 400},
])
check("replay 自定义 4 事件 -> FULLSCREEN 无错误",
      rc["ok"] and rc["events"] == 4 and rc["final"]["fsm_state"] == "FULLSCREEN")
rb = mod.replay_fullcursor([{"type": "frobnicate"}, None])
check("replay 坏事件结构化 errors 且 ok=False（不抛异常）",
      rb["ok"] is False and len(rb["errors"]) == 2)

# --------------------------------------------------------------------------- #
# 8. 全入口畸形输入韧性
# --------------------------------------------------------------------------- #
section("8. 全入口 / 全畸形输入韧性")
weird_calls = [(), (None,), ({"x": [None, 1, object()]},), ("garbage;k=v",),
               ("",), (object(),), ([1, 2, 3],), (-5,)]
robust_fail = []
for name in ENTRIES:
    fn = getattr(mod, name)
    for args in weird_calls:
        try:
            r = fn(*args)
            assert isinstance(r, dict)
            json.dumps(r, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001
            robust_fail.append(f"{name}{args!r}: {exc!r}")
check("15 入口 x 8 种畸形调用全部返回 JSON-safe dict 且不抛异常",
      not robust_fail, "; ".join(robust_fail[:3]))

seed_fail = []
for seed in (1, 2, 3, 7, 42):
    for name in FIX_ENTRIES:
        r = getattr(mod, name)(seed)
        if not (r.get("ok") and r["proof"]["canonical_fixture_strong"]):
            seed_fail.append(f"{name}({seed})")
check("六场景对多种整数种子保持 canonical strong", not seed_fail, str(seed_fail))

# --------------------------------------------------------------------------- #
# 9. 朴素对照模型的变异敏感性（测试能抓回退）
# --------------------------------------------------------------------------- #
section("9. 朴素对照与变异敏感性")
lw = mod.legacy_wake_decisions(
    [{"t": i * 100, "dx": 1.0, "dy": 0} for i in range(8)]
    + [{"t": 900, "dx": 48.0, "dy": 0}])
check("legacy_wake_decisions 复现 8 微吞 + 48 醒",
      lw["first_wake_event_index"] == 8 and lw["non_waking_events"] == 8)
lt = mod.legacy_double_toggle((0, 120), end_ms=1000)
check("legacy_double_toggle 复现卡滞", lt["stuck"] is True and lt["later_toggle_rejected"])
li = mod.legacy_idle_timer_run([(500, "m"), (1400, "t"), (2200, "k"), (2800, "m")])
check("legacy_idle_timer 复现堆叠早藏 3000/5 定时器/200ms 间隙",
      li["hide_at_ms"] == 3000 and li["timer_instances"] == 5
      and li["gap_between_last_activity_and_hide_ms"] == 200.0)
lg_run = mod.legacy_global_pointer_run(
    [{"t": 3100, "x": 2200}, {"t": 6200, "x": 2400}, {"t": 9300, "x": 2600}])
check("legacy_global_pointer_run 复现副屏 3 唤出/2 循环",
      lg_run["reveals"] == 3 and lg_run["flicker_cycles"] == 2)

# 两次独立 build 的指纹一致（进程内）
h_a = mod.build_fullcursor(1)["fingerprint"]
h_b = mod.build_fullcursor(1)["fingerprint"]
check("两次 build 指纹一致", h_a == h_b and len(h_a) == 64)

print()
print(f"共 {checks_run} 项检查")
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
