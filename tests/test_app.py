"""命令行与主循环的回归：参数解析、退出码、失败后不重试、依赖预检。"""

import sys
import threading
import time
from pathlib import Path
from types import MethodType, SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.test_party_identity_session import ORIGINAL, SWAPPED, battle  # noqa: E402
from wwguide import app as app_module  # noqa: E402
from wwguide import deps  # noqa: E402
from wwguide.app import (App, app_root, ensure_streams, parse_region,  # noqa: E402
                         parse_team, print_plan, resolve_team)
from wwguide.roster.loader import load_roster  # noqa: E402

FRAMES = ROOT / "data" / "frames"


def _wait_until(predicate, timeout=1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


@pytest.fixture(scope="module")
def roster():
    return load_roster(ROOT / "data" / "roster")


def _fake_app(roster, **extra):
    """够 _process / _start_with_team / _rescan 用的假 App（不开窗口）。"""
    fake = SimpleNamespace(
        roster=roster, engine=None, plan=None, team_ids=None, _failed=False,
        _last_frame=None, _last_state=None, _warned_no_template=False,
        _templates=[], _auto_player=None,
        _next_visual_at=0.0, _paused_overlay_dirty=False,
        _auto_paused_at=None, _auto_started_once=False, toggle_key="F10",
        overlay=SimpleNamespace(show_message=lambda *a, **k: None,
                                set_step=lambda **k: None),
        _team_elements=lambda: None,
        _load_templates=lambda: [],
    )
    for key, value in extra.items():
        setattr(fake, key, value)
    fake._start_with_team = MethodType(App._start_with_team, fake)
    fake._process = MethodType(App._process, fake)
    fake._rescan = MethodType(App._rescan, fake)
    fake._char_at_slot = MethodType(App._char_at_slot, fake)
    fake._auto_token = MethodType(App._auto_token, fake)
    fake._should_skip_visual = MethodType(App._should_skip_visual, fake)
    fake._show_auto_paused_overlay = MethodType(App._show_auto_paused_overlay, fake)
    fake._preview_texts = MethodType(App._preview_texts, fake)
    fake._preview_cache_key = None
    fake._preview_cache = None
    fake._team_elements_cache = None
    fake._team_elements_key = None
    return fake


def _frame():
    from wwguide.vision.image_io import read_image
    from wwguide.vision.layout import Layout

    frame = read_image(FRAMES / "ow_switch1.png")
    if frame is None:
        pytest.skip("没有真实帧")
    return frame, Layout(frame.shape[1], frame.shape[0])


# ---- 参数解析 ----

def test_parse_region_ok():
    assert parse_region("10,20,300,400") == (10, 20, 300, 400)
    assert parse_region("10，20，300，400") == (10, 20, 300, 400)   # 中文逗号
    assert parse_region(None) is None


@pytest.mark.parametrize("bad", ["1,2,3", "a,b,c,d", "0,0,0,100", "0,0,100,-1"])
def test_parse_region_rejects(bad):
    with pytest.raises(SystemExit):
        parse_region(bad)


def test_parse_team():
    assert parse_team("a, b ，c") == ["a", "b", "c"]
    assert parse_team("") == []


def test_resolve_team_accepts_names(roster):
    assert resolve_team("今汐,长离,散华", roster) == ["jinhsi", "changli", "sanhua"]
    assert resolve_team("Jinhsi", roster) == ["jinhsi"]


def test_resolve_team_empty(roster):
    with pytest.raises(SystemExit):
        resolve_team("", roster)


def test_resolve_team_unknown(roster):
    with pytest.raises(SystemExit):
        resolve_team("nosuch,今汐", roster)


def test_print_plan_exit_code(roster):
    """警告（备选顺序接近之类）不算失败；排不出轴才算。"""
    assert print_plan(["jinhsi", "changli", "sanhua"], roster) == 0
    assert print_plan(["jinhsi", "jinhsi"], roster) == 1


# ---- 失败路径 ----

def test_failed_plan_does_not_retry(roster):
    """识别成功但排轴失败时只试一次，不能每帧重识别重排轴。"""
    frame, layout = _frame()
    attempts = []

    def identify(_frame, _layout, state=None):
        attempts.append(state)
        return ["carlotta", "carlotta", "verina"], [0, 1, 2]  # 重复角色 → 排不出轴

    fake = _fake_app(roster, _identify_team=identify)
    for _ in range(3):
        fake._process(frame, layout)
    assert len(attempts) == 1
    assert fake._failed
    assert fake.engine is None


def test_manual_team_never_auto_identifies(roster):
    """--team 指定过阵容时不再自动识别（否则会悄悄换成屏幕上的队伍）。"""
    frame, layout = _frame()

    def identify(*_args, **_kwargs):
        raise AssertionError("手动指定阵容后不该再自动识别")

    fake = _fake_app(roster, team_ids=["jinhsi"], _identify_team=identify)
    fake._process(frame, layout)
    assert fake.engine is None


def test_rescan_keeps_manual_team(roster):
    """F5 重新识别时，手动指定的阵容要重新排轴，而不是退化成自动识别。"""
    fake = _fake_app(roster, team_ids=["jinhsi", "changli", "sanhua"], _failed=True)
    fake._rescan()
    assert fake.engine is not None
    assert not fake._failed


def test_auto_party_status_offers_manual_selection_before_first_capture(monkeypatch):
    messages, party = [], []
    overlay = SimpleNamespace(
        show_message=lambda *values: messages.append(values),
        set_party_status=lambda *values: party.append(values), destroy=lambda: None)
    root = SimpleNamespace(bind_all=lambda *_: None, unbind_all=lambda *_: None,
                           after=lambda *_: "tick", after_cancel=lambda *_: None)
    capture = SimpleNamespace(grab=lambda: pytest.fail("启动提示前不应抓帧"), close=lambda: None)
    templates = iter([[], [("jinhsi", object())], []])
    monkeypatch.setattr(app_module, "ScreenCapture", lambda **_: capture)
    monkeypatch.setattr(app_module, "Overlay", lambda *_, **__: overlay)
    monkeypatch.setattr(App, "_load_templates", lambda _: next(templates))

    with monkeypatch.context() as no_console:
        no_console.setattr(sys, "stdout", None)
        no_console.setattr(sys, "stderr", None)
        app = App(None, root=root)

    try:
        assert "头像模板" in messages[-1][0] and "返回工作台" in messages[-1][1]
        assert party[-1] == ("头像位 · 自动识别 · 无可用头像模板 · 按 Esc 返回工作台手动指定",
                             ("等待确认",) * 3)
        app._rescan()
        assert messages[-1][0] == "重新识别阵容中…"
        assert party[-1] == ("头像位 · 自动识别 · 重新识别中", ("等待确认",) * 3)
        app._rescan()
        assert "无可用头像模板" in party[-1][0]
    finally:
        app.stop()


def test_auto_party_status_clears_partial_results_then_shows_sparse_slots(monkeypatch, roster):
    from wwguide.vision.state import GameState

    state = GameState(current_index=0)
    party, steps = [], []
    templates = [("jinhsi", object())]
    fake = _fake_app(
        roster, _templates=templates, _load_templates=lambda: templates,
        _trace_write=lambda *_, **__: None,
        _identify_team=lambda *args: (["jinhsi"], [0]))
    fake.overlay.set_party_status = lambda *values: party.append(values)
    fake.overlay.set_step = lambda **values: steps.append(values)
    monkeypatch.setattr(app_module, "read_frame", lambda *_, **__: state)
    monkeypatch.setattr(app_module, "has_detector", lambda _: False)
    monkeypatch.setattr(app_module, "unidentified_slot_evidence",
                        lambda *args: {2: "numeric_plaque"} if args[2] == [0] else {})
    monkeypatch.setattr(app_module, "refine_occupied_party", lambda *args: None)

    fake._process(None, None)
    assert fake.engine is None
    assert party[-1] == ("头像位 · 自动识别 · 身份待确认", ("今汐", "等待确认", "等待确认"))
    state.hud_visible = False
    fake._process(None, None)
    assert party[-1] == ("头像位 · 自动识别 · 等待战斗画面", ("等待确认",) * 3)
    state.hud_visible = True
    fake._identify_team = lambda *args: None
    fake._process(None, None)
    assert party[-1] == ("头像位 · 自动识别 · 未匹配到头像", ("等待确认",) * 3)
    fake._identify_team = lambda *args: (["sanhua", "jinhsi"], [2, 0])
    fake._process(None, None)
    assert party[-1] == ("头像位 · 自动识别 · 已识别", ("今汐", "等待确认", "散华"))
    assert fake.engine is not None
    fake._process(None, None)
    assert steps[-1]["step_text"] and party[-1][1][2] == "散华"
    fake._rescan()
    assert party[-1] == ("头像位 · 自动识别 · 重新识别中", ("等待确认",) * 3)


def test_manual_and_custom_axis_party_status_use_declared_slots(roster):
    from wwguide.custom_axis import AxisStep, CustomAxis

    party = []
    fake = _fake_app(roster, team_ids=["sanhua", "jinhsi"])
    fake.overlay.set_party_status = lambda *values: party.append(values)
    fake._start_with_team(fake.team_ids)
    assert party[-1] == ("头像位 · 手动指定 · 已指定", ("散华", "今汐", "未配置"))

    axis = CustomAxis("稀疏头像位", ["sanhua", "jinhsi"],
                      [AxisStep("1", "sanhua", 2, "skill", "e", 0.05)], slots=[2, 0])
    App._apply_custom_axis(fake, axis)
    assert party[-1] == ("头像位 · 自定义轴 · 已载入", ("今汐", "未配置", "散华"))


@pytest.mark.parametrize("live_policy", [False, True])
def test_party_status_clears_on_pause_review_and_conflict_then_rebinds(battle, live_policy):
    app, session, read = battle.app, battle.session, battle.read
    party = []
    app.overlay.set_party_status = lambda *values: party.append(values)
    app._using_live_model = live_policy
    if live_policy:
        session.set_external_control(True)
    first = tuple(app.roster.display_name(ORIGINAL[slot]) if slot in ORIGINAL
                  else "等待确认" for slot in range(3))
    waiting = ("等待确认",) * 3
    app._start_with_team(list(ORIGINAL.values()), list(ORIGINAL))
    read(ORIGINAL)
    assert party[-1] == ("头像位 · 自动识别 · 已识别", first)

    app._toggle_auto()
    assert party[-1] == ("头像位 · 自动识别 · 已暂停", waiting)
    app._toggle_auto()
    assert party[-1] == ("头像位 · 自动识别 · 等待战斗画面", waiting)
    read(ORIGINAL)
    assert party[-1][1] == first
    read(SWAPPED)
    assert party[-1] == ("头像位 · 自动识别 · 复核中", waiting)
    read(ORIGINAL, advance=0.20)
    assert party[-1] == ("头像位 · 自动识别 · 已识别", first)

    read(SWAPPED)
    read(SWAPPED, advance=0.20)
    assert party[-1] == ("头像位 · 自动识别 · 阵容冲突", waiting)
    assert app.plan is None and not session.active
    app._rescan()
    assert party[-1] == ("头像位 · 自动识别 · 重新识别中", waiting)
    read(SWAPPED)
    assert not session.active
    assert party[-1] == ("头像位 · 自动识别 · 已识别", (first[2], first[1], first[0]))
    assert all(event == ("release_all",) for event in battle.sender.events)


def test_failed_manual_team_skips_visual_work(roster):
    """手动阵容排轴失败后，只轮询热键，不再每帧抓图识别。"""
    fake = _fake_app(roster, team_ids=["jinhsi"], _failed=True)
    fake._next_visual_at = 0.0
    assert fake._should_skip_visual(time.monotonic()) is True


def test_layout_cache_reuses_same_size():
    fake = SimpleNamespace(_layout_cache={})
    first = App._layout_for(fake, 1920, 1080)
    second = App._layout_for(fake, 1920, 1080)
    other = App._layout_for(fake, 2560, 1440)
    assert first is second
    assert other is not first


def test_paused_overlay_is_redrawn_once_without_grabbing(monkeypatch):
    """自动暂停时复用最近状态刷新一次提示，之后跳过抓帧。"""
    calls = []
    fake = SimpleNamespace(
        engine=object(),
        team_ids=None,
        _failed=False,
        _auto_player=SimpleNamespace(active=False),
        _last_state=object(),
        _paused_overlay_dirty=True,
        _next_visual_at=float("inf"),
        _show_auto_paused_overlay=lambda state: calls.append(state),
    )
    assert App._should_skip_visual(fake, 0.0) is True
    assert len(calls) == 1
    assert fake._paused_overlay_dirty is False
    assert App._should_skip_visual(fake, 0.0) is True
    assert len(calls) == 1


def test_paused_auto_recognition_keeps_grabbing_until_engine_exists(roster):
    """暂停且还没识别出阵容时，不能因为留着旧状态就永久跳过抓帧。"""
    fake = _fake_app(
        roster,
        _auto_player=SimpleNamespace(active=False, clear_context=lambda: None),
        _last_state=object(),
        _next_visual_at=0.0,
    )
    assert App._should_skip_visual(fake, 0.0) is False

    fake._next_visual_at = 10.0
    assert App._should_skip_visual(fake, 1.0) is True


def test_rescan_while_paused_auto_still_identifies_team(roster):
    """暂停时按 F5 自动重识别，仍要抓帧识别，并在建成轴后显示暂停提示。"""
    overlay_calls = []
    fake = _fake_app(
        roster,
        _auto_player=SimpleNamespace(active=False, clear_context=lambda: None),
        _last_state=object(),
        _identify_team=lambda _frame, _layout, state=None: (
            ["carlotta", "sanhua", "verina"], [0, 1, 2]),
        overlay=SimpleNamespace(
            show_message=lambda *a, **k: None,
            set_step=lambda **k: overlay_calls.append(k)),
    )
    fake._rescan()
    assert fake.engine is None
    assert App._should_skip_visual(fake, 0.0) is False

    frame, layout = _frame()
    fake._process(frame, layout)
    assert fake.engine is not None
    assert fake._paused_overlay_dirty is True
    assert App._should_skip_visual(fake, 0.0) is True
    assert len(overlay_calls) == 1
    assert "待开始" in overlay_calls[0]["status"]
    assert App._should_skip_visual(fake, 0.0) is True
    assert len(overlay_calls) == 1


def test_rescan_manual_team_while_paused_refreshes_overlay_once(roster):
    """暂停时手动阵容按 F5 重建引擎，提示条要刷新一次而不是停在旧内容。"""
    overlay_calls = []
    fake = _fake_app(
        roster,
        team_ids=["jinhsi"],
        _auto_player=SimpleNamespace(active=False, clear_context=lambda: None),
        _last_state=SimpleNamespace(concerto=0.0),
        overlay=SimpleNamespace(
            show_message=lambda *a, **k: None,
            set_step=lambda **k: overlay_calls.append(k)),
    )
    fake._rescan()
    assert fake._last_state is None and fake._last_frame is None
    assert fake.engine is not None
    assert fake._paused_overlay_dirty is True
    assert App._should_skip_visual(fake, 0.0) is True
    assert len(overlay_calls) == 1
    assert App._should_skip_visual(fake, 0.0) is True
    assert len(overlay_calls) == 1


def test_show_auto_paused_overlay_without_engine_is_safe(roster):
    fake = _fake_app(roster)
    fake.overlay = SimpleNamespace(
        set_step=lambda **k: (_ for _ in ()).throw(AssertionError("不该刷新")))
    App._show_auto_paused_overlay(fake, SimpleNamespace(concerto=0.0))


def test_idle_visual_interval_is_slower_than_active(monkeypatch):
    idle = SimpleNamespace(engine=None)
    active = SimpleNamespace(engine=object())
    assert App._visual_interval_ms(idle) == app_module.IDLE_VISUAL_INTERVAL_MS
    assert App._visual_interval_ms(active) == app_module.FRAME_INTERVAL_MS


def test_tick_schedules_against_absolute_frame_deadline(monkeypatch):
    """处理耗时不能叠加到 30ms 目标周期上。"""
    clock = {"mono": 10.0, "perf": 20.0}
    fake_time = SimpleNamespace(
        monotonic=lambda: clock["mono"],
        perf_counter=lambda: clock["perf"])
    monkeypatch.setattr(app_module, "time", fake_time)
    scheduled = []
    def grab():
        clock["mono"] += 0.020
        clock["perf"] += 0.020
        return None
    fake = SimpleNamespace(
        _running=True, _after_id="old", _auto_player=None, _hotkey=None,
        _should_skip_visual=lambda _now: False,
        _grab_frame=grab,
        _perf=None,
        _next_visual_at=0.0,
        _visual_interval_ms=lambda: 30,
        root=SimpleNamespace(
            after=lambda delay, callback: scheduled.append(delay) or "next"),
    )
    fake._tick = MethodType(App._tick, fake)
    App._tick(fake)
    assert fake._next_visual_at == pytest.approx(10.030)
    assert scheduled[-1] == 10


def test_tick_catches_up_after_slow_visual_frame(monkeypatch, roster):
    """单帧处理超期后，下一次 tick 应立即追赶而不是再空等一个周期。"""
    clock = {"mono": 10.0, "perf": 20.0}
    fake_time = SimpleNamespace(
        monotonic=lambda: clock["mono"],
        perf_counter=lambda: clock["perf"])
    monkeypatch.setattr(app_module, "time", fake_time)
    scheduled = []
    grabs = []
    intervals = iter((30, 20, 30))

    def grab():
        grabs.append(clock["mono"])
        clock["mono"] += 0.050
        clock["perf"] += 0.050
        return None

    fake = _fake_app(
        roster,
        _running=True,
        _after_id="old",
        _hotkey=None,
        _perf=None,
        _grab_frame=grab,
        _visual_interval_ms=lambda: next(intervals),
        root=SimpleNamespace(
            after=lambda delay, callback: scheduled.append(delay) or "next"),
    )
    fake._tick = MethodType(App._tick, fake)

    App._tick(fake)
    assert len(grabs) == 1
    assert grabs[0] == pytest.approx(10.0)

    App._tick(fake)
    assert len(grabs) == 2
    assert grabs[1] == pytest.approx(10.050)
    assert fake._next_visual_at == pytest.approx(10.080)
    assert scheduled[-1] == 1


def test_tick_stamps_capture_before_grabbing_frame(monkeypatch):
    clock = {"mono": 10.0, "perf": 20.0}
    fake_time = SimpleNamespace(
        monotonic=lambda: clock["mono"],
        perf_counter=lambda: clock["perf"])
    monkeypatch.setattr(app_module, "time", fake_time)
    seen = []
    frame = SimpleNamespace(shape=(1080, 1920, 3))
    layout = SimpleNamespace(is_narrow=False)
    capture_context = SimpleNamespace(wall_at=10.0)

    def begin_capture():
        assert clock["mono"] == capture_context.wall_at
        return capture_context

    def grab():
        clock["mono"] += 0.040
        clock["perf"] += 0.040
        return frame

    def process(frame_arg, layout_arg, *, captured_at=None, capture=None):
        assert capture is capture_context
        seen.append((frame_arg, layout_arg, captured_at, clock["mono"]))

    fake = SimpleNamespace(
        _running=True,
        _after_id="old",
        _auto_player=None,
        _hotkey=None,
        _combat_session=SimpleNamespace(now=lambda: clock["mono"], begin_capture=begin_capture),
        _should_skip_visual=lambda _now: False,
        _grab_frame=grab,
        _layout_for=lambda _w, _h: layout,
        _process=process,
        _warned_narrow=False,
        _seen_frame=True,
        _black_shown=False,
        _perf=None,
        _next_visual_at=0.0,
        _visual_interval_ms=lambda: 30,
        _tick=App._tick,
        root=SimpleNamespace(
            after=lambda delay, callback: "next"),
    )

    App._tick(fake)

    assert seen == [(frame, layout, 10.0, 10.04)]


def test_process_sets_input_context_before_overlay_format(monkeypatch, roster):
    """输入上下文必须先于提示文本构造，避免输入被 UI 格式化拖慢。"""
    from wwguide.engine.coach import StepProgress
    from wwguide.planner.rotation import PlanStep, StepKind, TeamPlan

    events = []
    step = PlanStep(kind=StepKind.NOTE, label="等待", duration=1.0)
    progress = StepProgress(index=0, step=step, started_at=1.0)
    plan = TeamPlan(team=["jinhsi"], steps=[step], loop_from=0)
    fake = _fake_app(
        roster,
        plan=plan,
        engine=SimpleNamespace(
            update=lambda state: events.append("update") or progress,
            upcoming=lambda count=2: [], loops=0, current=progress),
        _auto_player=SimpleNamespace(
            pause_reason="",
            set_context=lambda *args: events.append("context"),
            active=True),
        overlay=SimpleNamespace(set_step=lambda **kwargs: events.append("overlay")),
    )
    state = SimpleNamespace(
        hud_visible=True, current_index=0, concerto=0.5, forte=0.0,
        forte_confidence=0.0)
    monkeypatch.setattr(app_module, "read_frame", lambda *a, **k: state)
    monkeypatch.setattr(
        app_module, "format_step",
        lambda *a, **k: events.append("format") or "等待")
    frame = SimpleNamespace()
    App._process(fake, frame, SimpleNamespace())
    assert events == ["update", "context", "format", "overlay"]


def test_team_elements_cache_invalidates_on_plan_change(roster):
    from wwguide.planner.rotation import TeamPlan

    plan = TeamPlan(team=["jinhsi"], steps=[object()], loop_from=0)
    fake = _fake_app(roster, plan=plan)
    fake._team_elements = MethodType(App._team_elements, fake)
    first = fake._team_elements()
    assert fake._team_elements() is first
    old_slot = plan.slot_of("jinhsi")
    fake.plan = TeamPlan(
        team=["sanhua"], steps=[object()], loop_from=0, slots=[2])
    second = fake._team_elements()
    assert second is not first
    assert second[old_slot] == ""


def test_perf_monitor_reports_fixed_window(monkeypatch):
    emitted = []
    perf = app_module.PerfMonitor(
        report_frames=2, report_seconds=100,
        clock=lambda: 1.0, emit=emitted.append)
    perf._tick_clock = lambda: 1.05
    perf.add("capture", 12.0)
    perf.add("vision", 18.0)
    perf.on_tick(1.0, 1.0)
    assert emitted == []
    perf.on_tick(1.03, 1.03)
    assert len(emitted) == 1
    report = emitted[0]
    assert "[性能]" in report
    assert "frames=2" in report
    assert "capture=12.0ms" in report
    assert "capture_max=12.0ms" in report
    assert "vision=18.0ms" in report
    assert "vision_max=18.0ms" in report


def test_perf_monitor_uses_same_clock_for_tick_work_by_default():
    emitted = []
    readings = iter([10.0, 10.1])
    perf = app_module.PerfMonitor(
        report_frames=1, report_seconds=100,
        clock=lambda: next(readings), emit=emitted.append)
    perf.on_tick(9.95)
    assert len(emitted) == 1
    assert "tick=50.0ms" in emitted[0]


def test_perf_monitor_reports_avg_max_and_unobserved_metrics_as_na():
    emitted = []
    perf = app_module.PerfMonitor(
        report_frames=1, report_seconds=100,
        clock=lambda: 1.0, emit=emitted.append)
    perf._tick_clock = lambda: 1.0
    perf.add("capture", 10.0)
    perf.add("capture", 30.0)
    perf.on_tick(1.0, 1.0)

    report = emitted[0]
    assert "capture=20.0ms" in report
    assert "capture_max=30.0ms" in report
    assert "ctx→ready=n/a" in report
    assert "ready→down=n/a" in report
    assert "ctx→down=n/a" in report
    assert "cast=n/a" in report
    assert "switch=n/a" in report
    assert "perform=n/a" in report
    assert "linger=n/a" in report
    assert "script_error=n/a" in report
    assert "ctx→ready=0.0ms" not in report


def test_perf_input_event_latency_and_failure_counters():
    emitted = []
    perf = app_module.PerfMonitor(report_frames=1, report_seconds=100,
                                  emit=emitted.append)
    perf._tick_clock = lambda: 1.0
    perf.on_input_event("ready", context_to_ready_ms=4.0)
    perf.on_input_event(
        "down",
        context_to_down_ms=7.0,
        ready_to_down_ms=3.0,
        snapshot_age_ms=18.0,
        publish_to_down_ms=5.0,
    )
    perf.on_input_event("send_failure", delay=0.2)
    perf.on_tick(1.0, None)
    assert len(emitted) == 1
    assert "ctx→ready=4.0ms" in emitted[0]
    assert "ready→down=3.0ms" in emitted[0]
    assert "ctx→down=7.0ms" in emitted[0]
    assert "snap_age=18.0ms" in emitted[0]
    assert "pub→down=5.0ms" in emitted[0]
    assert "fail:1" in emitted[0]
    assert "backoff:200ms" in emitted[0]


def test_perf_monitor_aggregates_combat_action_events():
    emitted = []
    perf = app_module.PerfMonitor(
        report_frames=1, report_seconds=100,
        clock=lambda: 2.0, emit=emitted.append)
    perf._tick_clock = lambda: 2.0

    perf.on_input_event("cast", duration_ms=100.0)
    perf.on_event("cast", duration_ms=300.0)
    perf.on_event("switch", duration_ms=50.0)
    perf.on_event("switch", duration_ms=150.0)
    perf.on_event("perform", duration_ms=900.0)
    perf.on_event("perform", duration_ms=1100.0)
    perf.on_event("linger", duration_ms=8000.0, return_block_ms=2000.0)
    perf.on_event("linger", duration_ms=20000.0, return_block_ms=6000.0)
    perf.on_event("script_error", duration_ms=20.0)
    perf.on_event("script_error", duration_ms=40.0)
    perf.on_event("unknown_event", duration_ms=999.0)
    perf.on_tick(2.0, None)

    report = emitted[0]
    assert "cast=200.0ms" in report
    assert "cast_max=300.0ms" in report
    assert "switch=100.0ms" in report
    assert "switch_max=150.0ms" in report
    assert "perform=1000.0ms" in report
    assert "perform_max=1100.0ms" in report
    assert "linger=14000.0ms" in report
    assert "linger_max=20000.0ms" in report
    assert "linger_block=4000.0ms" in report
    assert "linger_block_max=6000.0ms" in report
    assert "script_error=30.0ms" in report
    assert "script_error_max=40.0ms" in report
    assert (
        "cast:2/switch:2/perform:2/linger:2/script_error:2"
        in report
    )
    assert "unknown_event" not in report


def test_perf_monitor_emit_runs_without_holding_event_lock():
    emit_started = threading.Event()
    producer_done = threading.Event()
    emitted = []

    def emit(report):
        emitted.append(report)
        emit_started.set()
        assert producer_done.wait(1.0)

    perf = app_module.PerfMonitor(
        report_frames=1, report_seconds=100, clock=lambda: 1.0, emit=emit)
    tick_thread = threading.Thread(target=perf.on_tick, args=(1.0,))
    tick_thread.start()
    assert emit_started.wait(1.0)
    perf.on_input_event("context")
    producer_done.set()
    tick_thread.join(1.0)
    assert not tick_thread.is_alive()
    assert len(emitted) == 1
    perf.on_tick(1.0)
    assert "ctx:1" in emitted[-1]


def test_perf_monitor_concurrent_events_are_not_lost():
    emitted = []
    perf = app_module.PerfMonitor(
        report_frames=8, report_seconds=100, emit=emitted.append)
    workers = 4
    per_worker = 2000

    def produce():
        for _ in range(per_worker):
            perf.on_input_event("context")

    threads = [threading.Thread(target=produce) for _ in range(workers)]
    for thread in threads:
        thread.start()
    while any(thread.is_alive() for thread in threads):
        perf.on_tick(perf._clock())
        time.sleep(0.0001)
    for thread in threads:
        thread.join()
    for _ in range(8):
        perf.on_tick(perf._clock())
    perf.flush()

    counts = [
        int(report.split("ctx:")[1].split("/")[0])
        for report in emitted
    ]
    assert sum(counts) == workers * per_worker


def test_paused_step_hotkeys_request_overlay_refresh():
    fake = SimpleNamespace(
        engine=SimpleNamespace(
            skip=lambda: None, prev_step=lambda: None, restart=lambda: None),
        _paused_overlay_dirty=False,
    )
    for handler in (App._on_skip, App._on_prev, App._on_restart):
        fake._paused_overlay_dirty = False
        handler(fake)
        assert fake._paused_overlay_dirty is True


def test_stop_flushes_pending_perf_window():
    emitted = []
    perf = app_module.PerfMonitor(
        report_frames=10, report_seconds=100,
        clock=lambda: 1.0, emit=emitted.append)
    perf.add("capture", 5.0)
    perf.on_tick(1.0)
    fake = SimpleNamespace(
        _closed=False, _running=True, _perf=perf,
        _after_id=None, _bound_sequences=[], _hotkey=None,
        _auto_player=None, capture=None,
        overlay=SimpleNamespace(destroy=lambda: None),
        _on_stop=None, _own_root=False, root=SimpleNamespace(destroy=lambda: None),
    )
    App.stop(fake)
    assert len(emitted) == 1
    assert "frames=1" in emitted[0]
    assert "capture=5.0ms" in emitted[0]


def test_auto_input_reports_latency_and_failure_events():
    from wwguide.auto_input import AutoPlayer
    from wwguide.planner.rotation import PlanStep, StepKind

    events = []

    class Sender:
        def __init__(self):
            self.fail = True

        def down(self, key):
            return not self.fail

        def up(self, key):
            return True

        def release_all(self):
            pass

    sender = Sender()
    player = AutoPlayer(
        sender=sender,
        guard=SimpleNamespace(check=lambda: (True, "")),
        policy_for=lambda _cid: SimpleNamespace(
            pattern_for=lambda _step: SimpleNamespace(
                kind="tap", key="e", duration=0.0)),
        on_event=lambda kind, **data: events.append((kind, data)))
    player._notify_event = (
        lambda kind, **data: events.append((kind, data)))
    step = PlanStep(kind=StepKind.ACTION, char_id="a",
                    action=SimpleNamespace(), label="E")
    player._context_revision = 1
    player._context_at = time.perf_counter() - 0.01
    player._token = ("t", 0)
    player._step = step
    player._hud_visible = True
    player._char_ok = True
    player._generation = 0
    assert player._wait_ready(("t", 0), 0)
    assert player._send_down(("t", 0), 0, "e") is False
    sender.fail = False
    assert player._send_down(("t", 0), 0, "e") is True
    kinds = [kind for kind, _ in events]
    assert kinds == ["ready", "send_failure", "down"]
    assert events[0][1]["context_to_ready_ms"] >= 5.0
    assert events[2][1]["context_to_down_ms"] >= 5.0


# ---- 依赖预检 ----

def test_environment_has_all_dependencies():
    assert deps.missing_dependencies() == []
    assert deps.missing_dependencies(need_gui=True) == []


def test_missing_dependency_exits_with_hint(monkeypatch):
    monkeypatch.setattr(deps, "REQUIRED",
                        (("definitely_not_installed_xyz", "some-pkg", "测试"),))
    with pytest.raises(SystemExit) as exc:
        deps.ensure_dependencies()
    message = str(exc.value)
    assert "definitely_not_installed_xyz" in message
    assert "requirements.txt" in message


def test_tkinter_is_only_required_for_the_gui():
    """缺 tkinter 时不开界面的命令也要能跑，所以预检默认不查它。"""
    names = {name for name, _package, _purpose in deps.REQUIRED}
    assert "tkinter" not in names
    assert "tkinter" in {name for name, _p, _u in deps.GUI_REQUIRED}
    assert "tkinter" in deps.tkinter_hint()


# ---- 主窗口：手动阵容下拉框 ----

def test_parse_manual_choices(roster):
    from wwguide.ui.main_window import EMPTY_CHOICE, choice_for, parse_choices

    chosen = choice_for(roster.get("jinhsi"))
    assert parse_choices([chosen, EMPTY_CHOICE, EMPTY_CHOICE], roster) == ["jinhsi"]
    with pytest.raises(ValueError, match="至少选一个"):
        parse_choices(["", EMPTY_CHOICE], roster)


def test_parse_manual_choices_rejects_duplicate(roster):
    from wwguide.ui.main_window import choice_for, parse_choices

    chosen = choice_for(roster.get("jinhsi"))
    with pytest.raises(ValueError, match="两次"):
        parse_choices([chosen, chosen], roster)


def test_parse_manual_choices_rejects_unknown(roster):
    from wwguide.ui.main_window import parse_choices

    with pytest.raises(ValueError, match="认不出"):
        parse_choices(["不存在 · nosuch"], roster)


def test_elevated_args_for_auto_play():
    from wwguide.ui.main_window import elevated_args

    assert elevated_args(None) == ["--auto", "--auto-start"]
    assert elevated_args(["jinhsi", "sanhua"], monitor=2,
                         region=(1, 2, 300, 400), perf=True) == [
        "--auto", "--auto-start", "--team", "jinhsi,sanhua", "--monitor", "2",
        "--region", "1,2,300,400", "--perf"]
    assert "--rl-demo" in elevated_args(None, rl_demo="data/rl/human.jsonl")


def test_main_passes_perf_flag_to_main_window(monkeypatch):
    import wwguide.ui.main_window as main_window_module

    captured = []

    class FakeMainWindow:
        def __init__(self, *args, **kwargs):
            captured.append(kwargs)

        def run(self):
            pass

    monkeypatch.setattr(app_module, "_TK_ERROR", None)
    monkeypatch.setattr(main_window_module, "MainWindow", FakeMainWindow)

    assert app_module.main(["--perf"]) == 0
    assert captured[0]["perf"] is True
    assert app_module.main([]) == 0
    assert captured[1]["perf"] is False


def test_auto_start_requires_auto_flag(monkeypatch):
    """单独传隐藏参数 --auto-start 不能开启自动输入。"""
    import wwguide.ui.main_window as main_window_module

    captured = []

    class FakeMainWindow:
        def __init__(self, *args, **kwargs):
            captured.append(kwargs)

        def run(self):
            pass

    monkeypatch.setattr(app_module, "_TK_ERROR", None)
    monkeypatch.setattr(main_window_module, "MainWindow", FakeMainWindow)

    assert app_module.main(["--auto-start"]) == 0
    assert captured[0]["auto_start"] is False
    assert app_module.main(["--auto", "--auto-start"]) == 0
    assert captured[1]["auto_start"] is True


def test_app_auto_start_activates_scripted_session(monkeypatch):
    """提权重启的 --auto-start 必须真的打开脚本会话，而不是仍停在待开始。"""
    from wwguide.combat import session as session_module

    class FakeSession:
        def __init__(self, roster):
            self.roster = roster
            self.active = False

        def set_active(self, active):
            self.active = bool(active)

        def start(self):
            pass

        def focus_game(self):
            pass

    fake_session = FakeSession(None)
    monkeypatch.setattr(
        session_module, "ScriptedBattleSession",
        lambda roster, **kwargs: fake_session)
    from wwguide import hotkey as hotkey_module

    class FakeHotkey:
        def start(self):
            return True

    monkeypatch.setattr(hotkey_module, "GlobalHotkey", lambda key: FakeHotkey())

    class FakeOverlay:
        def __init__(self, *args, **kwargs):
            pass

        def show_message(self, *args, **kwargs):
            pass

        def set_step(self, **kwargs):
            pass

        def destroy(self):
            pass

    class FakeRoot:
        def withdraw(self):
            pass

        def after(self, delay, callback):
            return "after"

        def bind_all(self, *args):
            pass

        def protocol(self, *args):
            pass

    monkeypatch.setattr(app_module, "Overlay", FakeOverlay)
    monkeypatch.setattr(App, "_load_templates", lambda self: [])
    monkeypatch.setattr(App, "_start_with_team", lambda self, team_ids: None)

    app = App(["jinhsi"], root=FakeRoot(), auto_input=True, auto_start=True)
    assert app._auto_player.active
    assert app._auto_player is app._combat_session
    assert app._auto_paused_at is None
    assert app._auto_started_once is True

    paused = App(["jinhsi"], root=FakeRoot(), auto_input=True)
    assert not paused._auto_player.active
    assert paused._auto_paused_at is not None
    assert paused._auto_started_once is False


def test_main_window_passes_auto_start_and_consumes_it(monkeypatch):
    """主窗口只应在提权重启后的第一次启动自动打出。"""
    import wwguide.ui.main_window as main_window_module
    from wwguide.ui.main_window import MainWindow

    created = []

    class FakeVar:
        def __init__(self, value=""):
            self.value = value

        def get(self):
            return self.value

        def set(self, value):
            self.value = value

    class FakeRoot:
        def withdraw(self):
            pass

        def deiconify(self):
            pass

        def lift(self):
            pass

        def focus_force(self):
            pass

        def after(self, *args):
            return "after"

        def after_cancel(self, after_id):
            pass

    window = SimpleNamespace(
        roster=object(),
        selected_team=lambda: ["jinhsi"],
        monitor_var=FakeVar("1"),
        region_var=FakeVar(""),
        auto_var=FakeVar(True),
        frame_path=None,
        root=FakeRoot(),
        _auto_start=True,
        _auto_start_after_id=None,
        _focus_after_id=None,
        session=None,
        toggle_key="F10",
        set_message=lambda *args, **kwargs: None,
        _on_session_stop=lambda: None,
    )
    window._cancel_auto_start = lambda: MainWindow._cancel_auto_start(window)
    window._cancel_focus_game = lambda: MainWindow._cancel_focus_game(window)

    def fake_app(*args, **kwargs):
        created.append(kwargs)
        return SimpleNamespace(auto_input_enabled=True, focus_game=lambda: None)

    monkeypatch.setattr(main_window_module, "App", fake_app)
    monkeypatch.setattr(
        main_window_module, "plan_team",
        lambda team, roster: SimpleNamespace(steps=[object()], warnings=[]))
    monkeypatch.setattr(main_window_module, "is_admin", lambda: True)

    MainWindow.start_session(window)
    assert created[0]["auto_start"] is True
    assert window._auto_start is False
    assert window.session is not None

    MainWindow._on_session_stop(window)
    MainWindow.start_session(window)
    assert created[1]["auto_start"] is False


def test_main_window_consumes_auto_start_after_failed_attempt(monkeypatch):
    """首次启动失败或 UAC 取消后，手动重试不能再次自动开始。"""
    import wwguide.ui.main_window as main_window_module
    from wwguide.ui.main_window import MainWindow

    class FakeVar:
        def __init__(self, value=""):
            self.value = value

        def get(self):
            return self.value

    class FakeRoot:
        def withdraw(self):
            pass

        def deiconify(self):
            pass

        def lift(self):
            pass

        def focus_force(self):
            pass

        def after(self, *args):
            return "after"

        def after_cancel(self, after_id):
            pass

    def make_window(auto=True):
        window = SimpleNamespace(
            roster=object(),
            selected_team=lambda: ["jinhsi"],
            monitor_var=FakeVar("1"),
            region_var=FakeVar(""),
            auto_var=FakeVar(auto),
            frame_path=None,
            root=FakeRoot(),
            _auto_start=True,
            _auto_start_after_id=None,
            _focus_after_id=None,
            session=None,
            toggle_key="F10",
            set_message=lambda *args, **kwargs: None,
            _on_session_stop=lambda: None,
        )
        window._cancel_auto_start = lambda: MainWindow._cancel_auto_start(window)
        window._cancel_focus_game = lambda: MainWindow._cancel_focus_game(window)
        return window

    window = make_window()
    window.selected_team = lambda: (_ for _ in ()).throw(ValueError("bad team"))
    MainWindow.start_session(window)
    assert window._auto_start is False

    window = make_window()
    monkeypatch.setattr(main_window_module, "is_admin", lambda: False)
    monkeypatch.setattr(main_window_module, "relaunch_as_admin", lambda args: False)
    monkeypatch.setattr(
        main_window_module, "plan_team",
        lambda team, roster: SimpleNamespace(steps=[object()], warnings=[]))
    MainWindow.start_session(window)
    assert window._auto_start is False
    assert window.session is None

    monkeypatch.setattr(main_window_module, "is_admin", lambda: True)
    monkeypatch.setattr(
        main_window_module, "plan_team",
        lambda team, roster: SimpleNamespace(steps=[object()], warnings=[]))
    created = []

    def fake_app(*args, **kwargs):
        created.append(kwargs)
        return SimpleNamespace(auto_input_enabled=True, focus_game=lambda: None)

    monkeypatch.setattr(main_window_module, "App", fake_app)
    MainWindow.start_session(window)
    assert created[0]["auto_start"] is False
    assert window._auto_start is False


def test_repeated_skill_retries_input_after_cooldown_recovery(monkeypatch):
    from wwguide.auto_input import AutoPlayer
    from wwguide.engine.coach import CoachEngine
    from wwguide.engine.policy import CharacterPolicy, InputPattern
    from wwguide.planner.rotation import PlanStep, StepKind, TeamPlan
    from wwguide.roster.loader import Roster, Step
    from wwguide.vision.state import GameState, SkillState

    class TapPolicy(CharacterPolicy):
        def pattern_for(self, step):
            return InputPattern("tap", "e")

    class Sender:
        def __init__(self):
            self.events = []

        def down(self, key):
            self.events.append(("down", key))
            return True

        def up(self, key):
            self.events.append(("up", key))
            return True

        def release_all(self):
            pass

    class Guard:
        def check(self):
            return True, ""

    def game_state(ready=False, cooling=False):
        skills = {
            name: SkillState(ready=ready, on_cooldown=cooling, confidence=0.9)
            for name in ("resonance", "echo", "liberation")
        }
        return GameState(hud_visible=True, current_index=0, skills=skills)

    action = Step(op="skill", label="E", key="e", duration=0.5)
    step = PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                    label="E", duration=0.5)
    engine = CoachEngine(
        plan=TeamPlan(team=["a"], steps=[step], loop_from=0),
        roster=Roster())
    engine.update(game_state(ready=True))
    engine.update(game_state(cooling=True))
    assert engine.loops == 1
    assert ("a", "resonance") in engine._skill_used

    sender = Sender()
    player = AutoPlayer(sender=sender, guard=Guard(),
                        policy_for=lambda char_id: TapPolicy())
    fake_app = SimpleNamespace(engine=engine)
    token = App._auto_token(fake_app, engine.current)
    player.start()
    try:
        player.set_context(token, engine.current.step, True)
        assert _wait_until(lambda: ("down", "e") in sender.events)
        assert _wait_until(lambda: len(sender.events) == 2)
        first_count = len(sender.events)

        progress = engine.update(game_state(cooling=True))
        assert progress.attempts == 0
        progress = engine.update(game_state(ready=True))
        assert progress.attempts == 1
        retry_token = App._auto_token(fake_app, progress)
        assert retry_token != token
        player.set_context(retry_token, progress.step, True)
        assert _wait_until(lambda: len(sender.events) >= first_count + 2)
        assert ("down", "e") in sender.events[first_count:]
    finally:
        player.stop()


def test_toggle_auto_pause_during_hidden_hud_counts_once(monkeypatch):
    from wwguide.engine import coach as coach_module
    from wwguide.engine.coach import CoachEngine
    from wwguide.planner.rotation import PlanStep, StepKind, TeamPlan
    from wwguide.roster.loader import Roster, Step
    from wwguide.vision.state import GameState, SkillState

    clock = {"now": 100.0}
    fake_time = SimpleNamespace(time=lambda: clock["now"])
    monkeypatch.setattr(coach_module, "time", fake_time)
    monkeypatch.setattr(app_module, "time", fake_time)

    action = Step(op="attack", label="普攻", key="lmb", duration=0.2)
    step = PlanStep(kind=StepKind.ACTION, char_id="a", action=action,
                    label="普攻", duration=0.2)
    engine = CoachEngine(
        plan=TeamPlan(team=["a"], steps=[step], loop_from=0),
        roster=Roster())
    hidden = GameState(
        hud_visible=False, current_index=0,
        skills={name: SkillState(ready=True, confidence=0.9)
                for name in ("resonance", "echo", "liberation")})
    visible = GameState(
        hud_visible=True, current_index=0,
        skills={name: SkillState(ready=True, confidence=0.9)
                for name in ("resonance", "echo", "liberation")})

    engine.update(hidden)
    clock["now"] = 101.0
    fake_app = SimpleNamespace(
        _auto_player=SimpleNamespace(toggle_active=lambda: True),
        engine=engine,
        _auto_paused_at=101.0,
        _auto_started_once=False)
    clock["now"] = 106.0
    App._toggle_auto(fake_app)
    progress = engine.update(visible)

    assert progress.elapsed == pytest.approx(0.0)
    assert engine.loops == 0
    assert fake_app._auto_paused_at is None
    assert fake_app._auto_started_once is True


def test_main_window_rejects_reentry_and_stale_focus(monkeypatch):
    """已有会话时不再创建第二个；停止后的延迟聚焦回调不得执行。"""
    import wwguide.ui.main_window as main_window_module
    from wwguide.ui.main_window import MainWindow

    focus_calls = []
    pending = {}

    class FakeRoot:
        def withdraw(self):
            pass

        def after(self, delay, callback):
            pending["callback"] = callback
            return "after"

        def after_cancel(self, after_id):
            pending.pop("callback", None)

    existing = SimpleNamespace(auto_input_enabled=True,
                               focus_game=lambda: focus_calls.append(True))
    window = SimpleNamespace(
        session=existing,
        root=FakeRoot(),
        _auto_start=True,
        _auto_start_after_id=None,
        _focus_after_id=None,
        set_message=lambda *args, **kwargs: None,
    )
    window._cancel_auto_start = lambda: MainWindow._cancel_auto_start(window)
    window._cancel_focus_game = lambda: MainWindow._cancel_focus_game(window)
    MainWindow.start_session(window)
    assert window.session is existing
    assert "callback" not in pending

    window.session = None
    session = SimpleNamespace(focus_game=lambda: focus_calls.append(True))
    window.session = session
    window._focus_after_id = window.root.after(
        120, lambda: MainWindow._focus_session(window, session))
    callback = pending.pop("callback")
    window.session = None
    callback()
    assert focus_calls == []


# ---- 打包（冻结环境）----

def test_frozen_app_skips_dependency_check(monkeypatch):
    """打包后依赖都自带，find_spec 误报也不能拦住启动。"""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(deps, "REQUIRED",
                        (("definitely_not_installed_xyz", "some-pkg", "测试"),))
    deps.ensure_dependencies()


def test_frozen_app_root_is_exe_dir(monkeypatch, tmp_path):
    """打包后 data 目录在 exe 旁边，不在 _internal 里。"""
    exe = tmp_path / "wwguide.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert app_root() == tmp_path.resolve()


def test_ensure_streams_replaces_none(monkeypatch):
    """windowed 打包后 stdout/stderr 是 None，打印不能崩。"""
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    ensure_streams()
    assert sys.stdout is not None
    assert sys.stderr is not None
    print("ok")


def test_source_app_root_is_project_dir():
    assert app_root() == ROOT
    assert (app_module.DATA / "roster").is_dir()


def test_hotkey_listener_loss_stops_before_next_capture():
    from unittest.mock import Mock
    fake = SimpleNamespace(_running=True, _auto_player=SimpleNamespace(active=True),
                           _hotkey=SimpleNamespace(registered=False), _grab_frame=Mock())
    fake.stop = Mock(side_effect=lambda: setattr(fake, "_running", False))
    App._tick(fake)
    fake.stop.assert_called_once()
    fake._grab_frame.assert_not_called()


def test_stop_revokes_input_even_if_diagnostics_and_capture_cleanup_fail():
    calls = []

    def fail():
        raise OSError("unavailable")

    fake = SimpleNamespace(
        _closed=False, _running=True, _after_id=None, _bound_sequences=[],
        _auto_player=SimpleNamespace(set_active=calls.append, stop=lambda: calls.append("stopped")),
        _hotkey=SimpleNamespace(stop=lambda: calls.append("hotkey")),
        _perf=SimpleNamespace(flush=fail), capture=SimpleNamespace(close=fail),
        overlay=SimpleNamespace(destroy=lambda: calls.append("destroyed")),
        _on_stop=lambda: calls.append("done"))
    App.stop(fake)
    App.stop(fake)
    assert calls == [False, "hotkey", "stopped", "destroyed", "done"]


def test_perf_excludes_poll_only_callbacks_from_visual_fps():
    reports = []
    perf = app_module.PerfMonitor(report_frames=20, report_seconds=100,
                                  clock=lambda: 5.0, emit=reports.append)
    perf.on_tick(5.0)
    perf.on_tick(5.0, 5.0)
    perf.flush(elapsed=0.1)
    assert "frames=2 visual_frames=1 fps=10.0" in reports[0]


def test_trial_limit_survives_relaunch_and_requires_explicit_auto():
    from wwguide.ui.main_window import elevated_args
    assert elevated_args(None, trial_seconds=25)[-2:] == ["--trial-seconds", "25"]
    for argv in (["--trial-seconds", "10"], ["--auto", "--trial-seconds", "0"],
                 ["--auto", "--trial-seconds", "61"],
                 ["--auto", "--trial-seconds", "2", "--shot", "sample.png"]):
        with pytest.raises(SystemExit) as raised:
            app_module.main(argv)
        assert raised.value.code == 2
