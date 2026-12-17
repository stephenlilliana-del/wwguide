"""B 方向脚本会话接入主循环的回归测试。"""

from __future__ import annotations

from pathlib import Path
from types import MethodType, SimpleNamespace

from wwguide import app as app_module
from wwguide.app import App
from wwguide.planner.rotation import TeamPlan
from wwguide.roster.loader import load_roster


ROOT = Path(__file__).resolve().parents[1]


def _roster():
    return load_roster(ROOT / "data" / "roster")


class _Overlay:
    def __init__(self):
        self.calls: list[dict] = []

    def set_step(self, **kwargs):
        self.calls.append(kwargs)

    def show_message(self, *args, **kwargs):
        pass


class _Session:
    def __init__(self, *, active=True, status=None, pause_reason=""):
        self.active = active
        self.pause_reason = pause_reason
        self.status_value = status or SimpleNamespace(
            action="待命", current_char="", tracks=[], note="")
        self.snapshots = []
        self.teams = []

    def update_snapshot(self, state, **kwargs):
        self.snapshots.append((state, kwargs))

    def status(self):
        return self.status_value

    def set_team(self, team, slots):
        self.teams.append((list(team), list(slots)))


def _fake_app(roster, session):
    plan = TeamPlan(
        team=["ciaccona", "cartethyia"],
        steps=[object()],
        loop_from=0,
        slots=[0, 2],
    )
    fake = SimpleNamespace(
        roster=roster,
        engine=SimpleNamespace(
            update=lambda _state: (_ for _ in ()).throw(
                AssertionError("B 模式不应更新旧线性教练"))),
        plan=plan,
        team_ids=None,
        _failed=False,
        _last_frame=None,
        _last_state=None,
        _warned_no_template=False,
        _templates=[],
        _auto_player=session,
        _combat_session=session,
        _next_visual_at=0.0,
        _paused_overlay_dirty=False,
        _auto_paused_at=None,
        _auto_started_once=True,
        toggle_key="F10",
        overlay=_Overlay(),
        _team_elements=lambda: ["wind", "wind", "wind"],
        _show_script_overlay=lambda state, paused=False: App._show_script_overlay(
            fake, state, paused=paused),
    )
    fake._combat_track_text = MethodType(App._combat_track_text, fake)
    fake._char_at_slot = MethodType(App._char_at_slot, fake)
    return fake


def test_scripted_session_takes_over_auto_execution(monkeypatch):
    roster = _roster()
    status = SimpleNamespace(
        action="夏空：R 后立刻交棒",
        current_char="夏空",
        tracks=[("ciaccona", "演绎·后台自动主音", 24.5, True)],
        note="intro_role_order",
    )
    session = _Session(active=True, status=status)
    fake = _fake_app(roster, session)
    state = SimpleNamespace(
        hud_visible=True,
        current_index=0,
        concerto=0.91,
        forte=None,
        forte_confidence=0.0,
    )
    monkeypatch.setattr(app_module, "read_frame", lambda *args, **kwargs: state)

    App._process(fake, SimpleNamespace(), SimpleNamespace())

    assert session.snapshots
    assert session.snapshots[0][0] is state
    call = fake.overlay.calls[-1]
    assert call["step_text"] == "夏空：R 后立刻交棒"
    assert "后台留场" in call["next_text"]
    assert "夏空·演绎·后台自动主音" in call["next_text"]
    assert "回切会结束" in call["next_text"]
    assert "后台 1" in call["status"]
    assert "策略：intro_role_order" in call["progress"]


def test_paused_scripted_session_keeps_status_and_shows_hint(monkeypatch):
    roster = _roster()
    session = _Session(
        active=False,
        status=SimpleNamespace(
            action="卡提希娅：E1→E2", current_char="卡提希娅",
            tracks=[], note=""),
    )
    fake = _fake_app(roster, session)
    state = SimpleNamespace(
        hud_visible=True,
        current_index=2,
        concerto=0.0,
        forte=None,
        forte_confidence=0.0,
    )
    monkeypatch.setattr(app_module, "read_frame", lambda *args, **kwargs: state)

    App._process(fake, SimpleNamespace(), SimpleNamespace())

    call = fake.overlay.calls[-1]
    assert call["hint"] == "已暂停，按 F10 继续"
    assert call["status"].startswith("已暂停 ·")


def test_start_team_passes_slot_mapping_to_scripted_session(monkeypatch):
    roster = _roster()
    session = _Session()
    plan = TeamPlan(
        team=["ciaccona", "cartethyia"],
        steps=[object()],
        loop_from=0,
        slots=[0, 2],
    )
    fake = SimpleNamespace(
        roster=roster,
        plan=None,
        engine=None,
        _failed=False,
        _combat_session=session,
        _auto_player=session,
        _follow_user=True,
        _preview_cache_key=None,
        _preview_cache=None,
        _team_elements_key=None,
        _team_elements_cache=None,
        _auto_paused_at=None,
        _paused_overlay_dirty=False,
        overlay=SimpleNamespace(show_message=lambda *args, **kwargs: None),
    )
    monkeypatch.setattr(app_module, "build_plan", lambda *args, **kwargs: plan)
    monkeypatch.setattr(app_module, "CoachEngine", lambda **kwargs: object())

    App._start_with_team(fake, ["ciaccona", "cartethyia"], [0, 2])

    assert session.teams == [
        (["ciaccona", "cartethyia"], [0, 2]),
    ]


def test_tick_reschedules_after_processing_exception():
    class Root:
        def __init__(self):
            self.after_calls = []

        def after(self, delay, callback):
            self.after_calls.append((delay, callback))
            return "scheduled"

    class Overlay:
        def __init__(self):
            self.messages = []

        def show_message(self, *args, **kwargs):
            self.messages.append(args)

    root = Root()
    trace = []
    fake = SimpleNamespace(
        _after_id="old",
        _running=True,
        _perf=None,
        _auto_player=SimpleNamespace(active=True),
        _hotkey=SimpleNamespace(poll=lambda: False),
        _next_visual_at=0.0,
        _combat_session=None,
        _should_skip_visual=lambda _now: False,
        _grab_frame=lambda: (_ for _ in ()).throw(
            RuntimeError("capture failed")),
        overlay=Overlay(),
        _tick_error_count=0,
        _last_tick_error_report=0.0,
        _trace_write=lambda kind, **data: trace.append((kind, data)),
        root=root,
    )
    fake._tick = lambda: App._tick(fake)

    App._tick(fake)

    assert len(root.after_calls) == 1
    assert root.after_calls[0][1] is fake._tick
    assert fake.overlay.messages
    assert trace and trace[-1][0] == "tick_error"
    assert trace[-1][1]["error"] == "RuntimeError"
