import pytest
import web.canvaszoom as mod

CASES = [
    ("cvz_inverse_hit", (1,)),
    ("cvz_inertia_break", (1,)),
    ("cvz_bbox_invalidate", (1,)),
    ("cvz_viewport_cull", (1,)),
    ("cvz_history_view", (1,)),
    ("cvz_zoom_anchor", (1,)),
    ("load_canvaszoom", (1,)),
    ("build_canvaszoom", (1,)),
    ("render_canvaszoom", (1,)),
    ("validate_canvaszoom", (1,)),
    ("metrics_canvaszoom", (1,)),
    ("audit_canvaszoom", (1,)),
    ("fallback_canvaszoom", (1,)),
    ("determinism_canvaszoom", (1,)),
    ("replay_canvaszoom", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
