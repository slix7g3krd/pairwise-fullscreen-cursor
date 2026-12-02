import pytest
import desktop.fullcursor as mod

CASES = [
    ("fsc_cursor_wake", (1,)),
    ("fsc_restore_on_exit", (1,)),
    ("fsc_multi_screen", (1,)),
    ("fsc_touch_reveal", (1,)),
    ("fsc_toggle_fsm", (1,)),
    ("fsc_timeout_reset", (1,)),
    ("load_fullcursor", (1,)),
    ("build_fullcursor", (1,)),
    ("render_fullcursor", (1,)),
    ("validate_fullcursor", (1,)),
    ("metrics_fullcursor", (1,)),
    ("audit_fullcursor", (1,)),
    ("fallback_fullcursor", (1,)),
    ("determinism_fullcursor", (1,)),
    ("replay_fullcursor", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
