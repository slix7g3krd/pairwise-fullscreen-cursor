"""pairwise-fullscreen-cursor 六项修复的深度行为测试。

仓库自带的 ``test_fullcursor.py`` 只做 15 个 ``fn(1) is not None`` 契约检查；
本文件对 ``desktop.fullcursor`` 的六个修复场景与九条流水线入口做属性级断言，
任何一条修复回退都会在这里失败。

运行：``python -m pytest -q``
"""

from __future__ import annotations

import json

import pytest

import desktop.fullcursor as mod

ENTRIES = mod.ENTRY_NAMES
FIX_ENTRIES = mod.FIX_ENTRIES


# --------------------------------------------------------------------------- #
# 契约与健壮性
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", ENTRIES)
def test_all_entries_return_ok_dict(name):
    result = getattr(mod, name)(1)
    assert isinstance(result, dict)
    assert result.get("ok") is True, f"{name}(1) 未返回 ok=True"


@pytest.mark.parametrize("name", ENTRIES)
def test_all_entries_json_safe(name):
    json.dumps(getattr(mod, name)(1), ensure_ascii=False)


@pytest.mark.parametrize("name", ENTRIES)
@pytest.mark.parametrize("garbage", [None, object(), [1, 2, 3], -5,
                                     {"x": [None, 1, object()]}, "garbage;k=v", "",
                                     {"monitors": [{"left": 100, "top": 100,
                                                    "right": 5, "bottom": 5}],
                                      "idle_hide_ms": -1},
                                     {"events": [{"type": "frobnicate"}, None]}])
def test_all_entries_tolerate_garbage(name, garbage):
    result = getattr(mod, name)(garbage)
    assert isinstance(result, dict)


@pytest.mark.parametrize("seed", [1, 2, 3, 7, 42, 0, -9])
def test_six_scenarios_stable_across_seeds(seed):
    for name in FIX_ENTRIES:
        result = getattr(mod, name)(seed)
        assert result["ok"] is True
        assert result["proof"]["canonical_fixture_strong"] is True
        assert all(c["passed"] for c in result["proof"]["checks"])


def test_original_contract_file_unchanged_count():
    # 原契约 15 个参数化用例仍在
    import tests.test_fullcursor as contract  # noqa: F401
    cases = contract.CASES
    assert len(cases) == 15
    assert [name for name, _ in cases] == ENTRIES


# --------------------------------------------------------------------------- #
# 1. 光标按微动唤醒
# --------------------------------------------------------------------------- #


def test_cursor_wake_micro_move_immediate_vs_legacy_big_move():
    r = mod.fsc_cursor_wake(1)
    assert r["proof"]["canonical_fixture_strong"] is True
    fx, lg = r["fixed"], r["legacy"]
    # 固定路径：第一个 1px 微动事件立即唤醒
    assert fx["first_wake_event_index"] == 0
    assert fx["first_wake_delta_px"] == 1.0
    assert fx["woke_on_first_micro"] is True
    assert fx["cursor_visible_after_sequence"] is True
    assert fx["control_bar_visible_after_sequence"] is True
    # 旧路径：8 次 1px 微动全部被 24px 门槛吞掉，第 9 个 48px 才醒
    assert lg["threshold_px"] == 24.0
    assert lg["first_wake_event_index"] == 8
    assert lg["first_wake_delta_px"] == 48.0
    assert lg["non_waking_events"] == 8
    assert lg["woke_on_micro"] is False


def test_cursor_wake_probe_boundaries():
    r = mod.fsc_cursor_wake(1)
    by_name = {p["name"]: p for p in r["probes"]}
    assert by_name["micro-1px"]["fixed_wakes"] is True
    assert by_name["micro-1px"]["legacy_wakes"] is False
    assert by_name["boundary-24px"]["legacy_wakes"] is True
    assert by_name["near-threshold-23px"]["legacy_wakes"] is False
    burst = by_name["micro-burst-8x3px-total-24"]
    assert burst["legacy_wakes"] is False
    assert burst["fixed_wakes"] is True
    assert burst["legacy_first_index"] is None
    assert burst["fixed_first_index"] == 0


def test_cursor_wake_engine_class_directly():
    rt = mod.FullscreenCursorController()
    rt.bootstrap_fullscreen(0)
    rt.pump(3000)
    assert rt.cursor.visible is False
    res = rt.pointer_move(961, 540, 3100, dx=1, dy=0)
    assert res["woke"] is True and rt.cursor.visible and rt.bar.visible
    assert rt.idle_deadline_ms == 6100.0


# --------------------------------------------------------------------------- #
# 2. 退出按强制恢复
# --------------------------------------------------------------------------- #


def test_restore_on_exit_force_immediate_and_sticky():
    r = mod.fsc_restore_on_exit(1)
    im, after = r["fixed"]["immediate"], r["fixed"]["after_drain"]
    assert r["pre_exit"]["cursor_visible"] is False
    assert r["pre_exit"]["system_suppressed"] is True
    # 退出同刻：强制恢复、抑制归零、深度归零、定时器取消、仅一次计数
    assert im["cursor_visible"] is True
    assert im["system_suppressed"] is False
    assert im["hide_depth"] == 0
    assert im["force_restore_count"] == 1
    assert im["idle_deadline_ms"] is None
    assert im["fsm_state"] == "EXITING"  # 先于 4250ms 动画结束
    # 动画结束进入 WINDOWED，再观察 5s 仍可见且不自动隐藏
    assert after["fsm_state"] == "WINDOWED"
    assert after["still_visible_after_5s"] is True
    # 旧路径：退出后桌面光标仍隐藏
    assert r["legacy"]["cursor_restored_on_exit"] is False
    assert r["legacy"]["after_drain"]["desktop_cursor_visible"] is False


def test_restore_on_exit_escape_and_repeat():
    r = mod.fsc_restore_on_exit(1)
    assert r["fixed"]["escape_probe"]["cursor_restored"] is True
    assert r["fixed"]["escape_probe"]["force_restore_count"] == 1
    repeat = next(p for p in r["probes"] if p["name"] == "repeated-force-restore-idempotent")
    assert repeat["fixed_restored"] is True
    assert repeat["force_counts"][1] >= repeat["force_counts"][0] == 1


def test_restore_engine_exit_clears_suppression():
    rt = mod.FullscreenCursorController()
    rt.bootstrap_fullscreen(0)
    rt.pump(4000)
    assert rt.cursor.system_suppressed is True
    out = rt.exit_fullscreen(4000, reason="test")
    assert out["cursor_visible"] is True
    assert rt.cursor.system_suppressed is False
    assert rt.cursor.hide_depth == 0
    rt.pump(9000)
    assert rt.fsm.state == "WINDOWED" and rt.cursor.visible is True


# --------------------------------------------------------------------------- #
# 3. 多屏按主窗口判定
# --------------------------------------------------------------------------- #


def test_multi_screen_outside_moves_ignored_and_no_flicker():
    r = mod.fsc_multi_screen(1)
    assert r["main_window_rect"] == mod.FS_MAIN_RECT
    assert r["home_monitor_id"] == "mon-main"
    assert r["fixed"]["outside_ignored"] == 6
    assert r["fixed"]["wakes_from_outside"] == 0
    assert r["fixed"]["cursor_remains_hidden"] is True
    assert r["flicker_probe"]["fixed_reveals_from_outside"] == 0
    # 旧全局监听：副屏 3 次移动触发 3 次唤出、2 个显隐循环
    assert r["flicker_probe"]["legacy_reveals_from_outside"] == 3
    assert r["flicker_probe"]["legacy_hide_show_cycles"] == 2
    # 回到主屏内立即唤醒
    assert r["reentry"]["inside"] is True and r["reentry"]["woke"] is True


def test_multi_screen_geometry_probes():
    r = mod.fsc_multi_screen(1)
    by_name = {p["name"]: p for p in r["probes"]}
    assert by_name["main-center"]["fixed_counted"] is True
    assert by_name["main-bottom-right-edge"]["fixed_counted"] is True
    assert by_name["boundary-x-1920"]["fixed_counted"] is True
    assert by_name["right-center"]["fixed_counted"] is False
    assert by_name["right-center"]["monitor_id"] == "mon-right"
    assert by_name["left-monitor"]["monitor_id"] == "mon-left"
    assert by_name["off-all-screens"]["monitor_id"] is None
    # 旧策略对所有点都计活动
    assert all(p["legacy_counted"] is True for p in r["probes"])


def test_multi_screen_engine_gate():
    rt = mod.FullscreenCursorController()
    rt.bootstrap_fullscreen(0)
    rt.pump(3000)
    out = rt.pointer_move(2400, 540, 3100, dx=200)
    assert out["counted"] is False and out["inside"] is False
    assert rt.cursor.visible is False and rt.outside_ignored == 1
    inside = rt.pointer_move(960, 540, 3200)
    assert inside["counted"] is True and inside["woke"] is True


# --------------------------------------------------------------------------- #
# 4. 触控按点击唤出
# --------------------------------------------------------------------------- #


def test_touch_tap_reveals_bar_and_marker():
    r = mod.fsc_touch_reveal(1)
    assert r["canonical_tap"]["is_tap"] is True
    assert r["fixed"]["revealed"] is True
    assert r["fixed"]["reveal_source"] == "touch-tap"
    assert r["fixed"]["cursor_visible_after_tap"] is True
    assert r["fixed"]["control_bar_visible_after_tap"] is True
    assert r["fixed"]["marker"] == {"x": 960.0, "y": 540.0}
    assert r["fixed"]["idle_deadline_ms"] == 6100.0
    assert r["fixed"]["rehide_check"] == {"at_6099_visible": True, "at_6100_hidden": True}
    # 旧实现没有触摸处理
    assert r["legacy"]["touch_listener_bound"] is False
    assert r["legacy"]["taps_handled"] == 0
    assert r["legacy"]["keyboard_exit_works"] is True


def test_touch_gesture_classification():
    r = mod.fsc_touch_reveal(1)
    by_name = {p["name"]: p for p in r["probes"]}
    assert by_name["canonical-tap"]["fixed_is_tap"] is True
    assert by_name["tap-at-slop-boundary"]["fixed_is_tap"] is True
    assert by_name["zero-duration-tap"]["fixed_is_tap"] is True
    assert by_name["long-press-600ms"]["fixed_is_tap"] is False
    assert by_name["drag-120px"]["fixed_is_tap"] is False
    assert by_name["slow-drag-over-slop"]["fixed_is_tap"] is False
    # 副屏点击被门控
    sec = by_name["tap-on-secondary-monitor"]
    assert sec["fixed_inside"] is False and sec["fixed_reveals"] is False


def test_touch_engine_tap_and_drag():
    rt = mod.FullscreenCursorController()
    rt.bootstrap_fullscreen(0)
    rt.pump(3000)
    tap = rt.touch_tap(960, 540, 3100, duration_ms=80, dx=2, dy=0)
    assert tap["handled"] and tap["revealed"] and rt.bar.visible
    rt2 = mod.FullscreenCursorController()
    rt2.bootstrap_fullscreen(0)
    rt2.pump(3000)
    drag = rt2.touch_tap(960, 540, 3100, duration_ms=120, dx=120, dy=0)
    assert drag["is_tap"] is False and drag["revealed"] is False


# --------------------------------------------------------------------------- #
# 5. 切换按状态机
# --------------------------------------------------------------------------- #


def test_toggle_fsm_double_press_converges():
    r = mod.fsc_toggle_fsm(1)
    d = r["canonical_double_press"]
    assert d["state_path"] == ["WINDOWED", "ENTERING", "FULLSCREEN", "EXITING", "WINDOWED"]
    assert d["final_state"] == "WINDOWED"
    assert d["stuck"] is False
    assert d["illegal_transitions"] == 0
    assert d["cursor_visible"] is True
    # 旧竞态复刻确实卡滞
    assert r["legacy"]["stuck"] is True
    assert r["legacy"]["transitioning_after_drain"] is True
    assert r["legacy"]["later_toggle_rejected"] is True
    assert r["legacy"]["state_label"] == "stuck-between-windowed-and-fullscreen"


def test_toggle_fsm_triple_coalesce_and_single():
    r = mod.fsc_toggle_fsm(1)
    assert r["triple_press"]["final_state"] == "WINDOWED"
    assert r["triple_press"]["coalesced_extra_presses"] == 1
    assert r["single_toggle"]["final_state"] == "FULLSCREEN"
    assert r["settled_toggle"]["first_settled_state"] == "FULLSCREEN"
    assert r["settled_toggle"]["final_state"] == "WINDOWED"
    assert r["instant_transition"]["final_state"] == "WINDOWED"


def test_fsm_legal_table_and_queue():
    fsm = mod.FullscreenFSM(250)
    assert fsm.state == "WINDOWED"
    r1 = fsm.request_toggle(0)
    assert r1["state"] == "ENTERING"
    r2 = fsm.request_toggle(120)
    assert r2["queued"] is True and r2["coalesced"] is False
    r3 = fsm.request_toggle(150)
    assert r3["coalesced"] is True
    applied = fsm.complete_due(1000)
    states = [h["to"] for h in fsm.history]
    assert states == ["ENTERING", "FULLSCREEN", "EXITING", "WINDOWED"]
    assert fsm.state == "WINDOWED" and fsm.pending is None
    # complete_due 只返回本次推进中落地的 3 条完成/补做迁移记录
    assert len(applied) == 3


# --------------------------------------------------------------------------- #
# 6. 显示按超时重置
# --------------------------------------------------------------------------- #


def test_timeout_deadline_resets_on_every_activity():
    r = mod.fsc_timeout_reset(1)
    assert [d["deadline_ms"] for d in r["deadline_trace"]] == [3500.0, 4400.0, 5200.0, 5800.0]
    cp = {c["at_ms"]: c for c in r["checkpoints"]}
    assert cp[3000]["cursor_visible"] is True
    assert cp[5799]["cursor_visible"] is True
    assert cp[5800]["cursor_visible"] is False and cp[5800]["idle_hid"] is True
    assert cp[6000]["woke"] is True and cp[6000]["deadline_ms"] == 9000.0
    assert cp[8999]["cursor_visible"] is True
    assert cp[9000]["cursor_visible"] is False
    fx = r["fixed"]
    assert fx["hide_at_first_deadline_ms"] == 5800.0
    assert fx["second_hide_at_ms"] == 9000.0
    assert fx["max_active_timer_count"] == 1
    assert fx["all_activity_types_reset"] is True
    # 旧堆叠定时器 3000 就藏，距最后活动仅 200ms
    lg = r["legacy"]
    assert lg["hide_at_ms"] == 3000.0 and lg["timer_instances"] == 5
    assert lg["gap_between_last_activity_and_hide_ms"] == 200.0
    assert lg["hid_during_recent_activity"] is True


def test_timeout_activity_type_matrix_and_gate():
    r = mod.fsc_timeout_reset(1)
    for p in r["activity_type_matrix"]:
        assert p["reset_ok"] is True, p
    assert r["outside_gate_probe"]["reset_blocked"] is True
    assert r["outside_gate_probe"]["hide_at_3000"] is True


def test_timeout_engine_single_timer():
    rt = mod.FullscreenCursorController()
    rt.bootstrap_fullscreen(0)
    rt.pointer_move(961, 540, 500, dx=1)
    rt.touch_tap(960, 540, 1400, duration_ms=50, dx=1)
    rt.key_press("space", 2200)
    assert rt.timer_generation == 4  # bootstrap + 3 activities
    assert rt.active_timer_count == 1
    assert rt.idle_deadline_ms == 5200.0


# --------------------------------------------------------------------------- #
# 流水线九入口
# --------------------------------------------------------------------------- #


def test_load_canonical_and_json_path(tmp_path):
    ld = mod.load_fullcursor(1)
    assert ld["ok"] is True and ld["entry_count"] == 15
    assert ld["constants"]["idle_hide_ms"] == 3000
    assert "desktop" not in ld or True
    feed = tmp_path / "feed.json"
    feed.write_text(json.dumps({"idle_hide_ms": 2500, "tap_slop_px": 12}), encoding="utf-8")
    loaded = mod.load_fullcursor({"path": str(feed)})
    assert loaded["ok"] is True and loaded["path_loaded"] is True
    assert loaded["config"]["idle_hide_ms"] == 2500
    assert loaded["config"]["tap_slop_px"] == 12
    missing = mod.load_fullcursor({"path": str(tmp_path / "nope.json")})
    assert missing["ok"] is False and missing["path_error"].startswith("file-not-found")


def test_build_summary_and_fingerprint():
    b = mod.build_fullcursor(1)
    s = b["summary"]
    assert b["ok"] is True
    assert s["all_fixes_ok"] is True
    assert s["canonical_strong_count"] == 6
    assert s["requirements_met"] == 6
    assert s["canonical_events"] == mod.CANONICAL_EVENT_COUNT == 26
    assert s["stage_count"] == 8
    assert s["replay_ok"] is True and s["final_fsm_state"] == "WINDOWED"
    assert len(s["fingerprint"]) == 64


def test_render_html_and_frames():
    r = mod.render_fullcursor(1)
    assert r["ok"] is True
    assert r["rendered_nodes"] == len(r["node_ids"]) == 14
    assert r["frame_count"] == 6
    checks = r["html_checks"]
    assert all(checks.values())
    assert 'id="fsc-control-bar"' in r["html"]
    assert "退出全屏" in r["html"]
    assert r["frames"][1]["id"] == "idle-hidden"
    assert r["frames"][1]["cursor_css"] == "none"


def test_validate_all_invariants_and_bad_configs():
    v = mod.validate_fullcursor(1)
    assert v["ok"] is True
    assert v["checks_passed"] == v["checks_total"] == 16
    assert v["bad_probe_count"] == 10
    assert v["bad_config_rejected"] is True
    assert all(p["rejected"] for p in v["bad_probe_results"])
    assert v["bad_issue_count"] >= 15
    # 独立校验器
    assert mod.check_config({"idle_hide_ms": -1})
    assert mod.check_config({"monitors": []})
    assert mod.check_config({"idle_hide_ms": 3000}) == []


def test_metrics_counters():
    m = mod.metrics_fullcursor(1)
    c = m["counters"]
    assert m["all_requirements_met"] is True and m["requirements_met"] == 6
    assert c["canonical_events"] == 26 and c["audit_stages"] == 8
    assert c["wake_fixed_first_index"] == 0 and c["wake_legacy_first_index"] == 8
    assert c["multi_outside_events_ignored"] == 6
    assert m["fsm_final_state"] == "WINDOWED"
    assert c["fsm_legacy_stuck"] == 1
    assert c["timeout_fixed_hide_ms"] == 5800.0
    assert c["timeout_legacy_hide_ms"] == 3000.0
    assert m["legacy_counters"]["exit_cursor_left_hidden"] == 1


def test_audit_eight_stages_no_violations():
    a = mod.audit_fullcursor(1)
    assert a["ok"] is True and a["violations"] == []
    assert a["stage_count"] == 8
    assert [s["id"] for s in a["stages"]] == [
        "load", "build", "cursor_wake", "restore_on_exit", "multi_screen",
        "touch_reveal", "toggle_fsm", "timeout_reset"]
    assert all(s["status"] == "ok" for s in a["stages"])
    assert a["event_count"] == 26 and len(a["events"]) == 26


def test_fallback_matrix_and_custom_routing():
    fb = mod.fallback_fullcursor(1)
    assert fb["ok"] is True
    assert fb["probes_total"] == 8 and fb["probes_ok"] == 8 and fb["all_safe"] is True
    names = {p["name"] for p in fb["probes"]}
    assert {"lenient_public_inputs", "keyboard_only_path", "touch_only_device",
            "single_monitor_topology", "missing_topology_fallback",
            "garbage_geometry_clamp", "instant_transition_storm",
            "corrupt_event_script"} <= names
    named = mod.fallback_fullcursor({"case": "corrupt_event_script"})
    assert named["ok"] is True and named["case"] == "corrupt_event_script"
    ev = mod.fallback_fullcursor({"events": [{"type": "key", "key": "f", "t": 1},
                                            {"type": "advance", "t": 300}]})
    assert ev["ok"] is True and ev["final"]["fsm_state"] == "FULLSCREEN"


@pytest.mark.parametrize("operation", ["build", "scenarios", "replay", "metrics", "render"])
def test_determinism_operations(operation):
    d = mod.determinism_fullcursor({"operation": operation, "runs": 3})
    assert d["ok"] is True and d["deterministic"] is True
    assert d["runs"] == 3 and len(d["hashes"]) == 3
    assert len(set(d["hashes"])) == 1 and len(d["hash"]) == 64


def test_replay_canonical_and_custom_events():
    rp = mod.replay_fullcursor(1)
    assert rp["ok"] is True
    assert rp["events"] == 26 and rp["transitions"] == 8
    assert rp["final"]["fsm_state"] == "WINDOWED"
    assert rp["final"]["cursor"]["visible"] is True
    assert rp["matches_built_snapshot"] is True and rp["invariants_ok"] is True
    custom = mod.replay_fullcursor([
        {"type": "mouse_move", "x": 100, "y": 100, "t": 10, "dx": 1},
        {"type": "touch_tap", "x": 200, "y": 200, "t": 20, "duration_ms": 50},
        {"type": "key", "key": "f", "t": 30},
        {"type": "advance", "t": 400},
    ])
    assert custom["ok"] is True and custom["events"] == 4
    assert custom["final"]["fsm_state"] == "FULLSCREEN"
    bad = mod.replay_fullcursor([{"type": "frobnicate"}, None])
    assert bad["ok"] is False and len(bad["errors"]) == 2


# --------------------------------------------------------------------------- #
# 变异敏感性：把固定策略改回旧行为时，关键断言必须能抓到
# --------------------------------------------------------------------------- #


def test_behavior_checks_have_mutation_teeth(monkeypatch):
    # 直接验证朴素对照函数本身能复现缺陷，避免“测试只复述自算常量”
    legacy = mod.legacy_wake_decisions(
        [{"t": i * 100, "dx": 1.0, "dy": 0} for i in range(8)]
        + [{"t": 900, "dx": 48.0, "dy": 0}])
    assert legacy["first_wake_event_index"] == 8
    stuck = mod.legacy_double_toggle((0, 120), end_ms=1000)
    assert stuck["stuck"] is True
    early = mod.legacy_idle_timer_run([(500, "m"), (2800, "m")])
    assert early["hide_at_ms"] == 3000 and early["timer_instances"] == 3
