"""角色专属战斗脚本的离线行为测试。"""

from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wwguide.combat.core import CombatMember, LingerTrack
from wwguide.combat.scripts import (
    BaizhiScript,
    BaseScript,
    CarlottaScript,
    CartethyiaScript,
    ChangliScript,
    CiacconaScript,
    GenericScript,
    JinhsiScript,
    LilyScript,
    MortefiScript,
    RoverAeroScript,
    SanhuaScript,
    ShorekeeperScript,
    VerinaScript,
    XiangliYaoScript,
    ZhezhiScript,
    script_for,
    scripted_character_ids,
)
from wwguide.combat.task import SkillCastResult
from wwguide.roster.loader import load_roster
from wwguide.vision.state import GameState, SkillState


ROOT = Path(__file__).resolve().parents[1]
ALL_SCRIPT_IDS = (
    "ciaccona",
    "lily",
    "verina",
    "cartethyia",
    "rover-aero",
    "carlotta",
    "changli",
    "zhezhi",
    "shorekeeper",
    "baizhi",
    "mortefi",
    "xiangli-yao",
    "sanhua",
    "jinhsi",
)


@pytest.fixture(scope="module")
def roster():
    return load_roster(ROOT / "data" / "roster")


def make_state(
    *,
    ready=(),
    hud_visible=True,
    party_visible=None,
    concerto=0.0,
    concerto_confidence=0.0,
    forte=None,
    forte_confidence=0.0,
    current_index=0,
):
    ready = set(ready)
    skills = {
        name: SkillState(
            ready=name in ready,
            confidence=1.0 if name in ready else 0.2,
        )
        for name in ("resonance", "echo", "liberation")
    }
    return GameState(
        hud_visible=bool(hud_visible),
        party_visible=(
            bool(hud_visible) if party_visible is None else bool(party_visible)
        ),
        current_index=current_index,
        concerto=concerto,
        concerto_confidence=concerto_confidence,
        skills=skills,
        forte=forte,
        forte_confidence=forte_confidence,
    )


def make_member(
    roster,
    char_id,
    *,
    index=0,
    has_intro=False,
    form_small=True,
):
    char = roster.get(char_id)
    return CombatMember(
        char_id=char_id,
        name=char.display if char else char_id,
        index=index,
        role=char.role if char else "main_dps",
        buff_time=char.outro_buff_time if char else 0.0,
        has_intro=has_intro,
        form_small=form_small,
    )


class FakeSession:
    def __init__(
        self,
        state=None,
        *,
        clock=0.0,
        active=True,
        running=True,
        on_tap=None,
    ):
        self._state = state
        self._clock = float(clock)
        self.active = bool(active)
        self._running = bool(running)
        self._revision = 0
        self._on_tap = on_tap
        self.input_generation = 1
        self.held_keys = set()
        self._on_wait_bound = None
        self.wait_bound_calls = []
        self.log = []
        self.tap_calls = []
        self.hold_calls = []
        self.statuses = []
        self.down_keys = []
        self.up_keys = []

    def now(self):
        return self._clock

    def advance(self, seconds):
        self._clock += max(0.0, float(seconds))

    def latest(self):
        if self._state is None:
            return None
        return SimpleNamespace(
            state=self._state,
            revision=self._revision,
            at=self._clock,
        )

    def set_state(self, state):
        self._state = state
        self._revision += 1

    def set_status(self, **kwargs):
        self.statuses.append(kwargs)

    def sleep(self, seconds):
        if not self._running:
            return False
        self._clock += max(0.0, float(seconds))
        return True

    def tap(self, key, hold=0.02, *, require_control=True):
        self.log.append(("tap", key))
        self.tap_calls.append(key)
        if not self.active or not self._running:
            return False
        if self._on_tap is not None:
            self._on_tap(key)
        self._clock += max(0.0, float(hold))
        return True

    def down(self, key, *, require_control=True):
        if not self.active or not self._running:
            return False
        self.held_keys.add(key)
        self.down_keys.append(key)
        self.log.append(("down", key))
        return True

    def up(self, key):
        self.held_keys.discard(key)
        self.up_keys.append(key)
        self.log.append(("up", key))

    def is_key_held(self, key):
        return key in self.held_keys

    def wait_bound_input(self, generation, seconds):
        self.wait_bound_calls.append((generation, float(seconds)))
        if self._on_wait_bound is not None:
            self._on_wait_bound()
        if (not self.active or not self._running
                or self.input_generation != generation):
            return False
        self._clock += max(0.0, float(seconds))
        return True

    def hold(self, key, duration, *, until=None, require_control=True):
        self.log.append(("hold", key, round(float(duration), 3)))
        self.hold_calls.append((key, float(duration)))
        if not self.active or not self._running:
            return False
        elapsed = 0.0
        end = max(0.0, float(duration))
        while elapsed < end:
            if until is not None and self._state is not None:
                if until(self._state):
                    return True
            step = min(0.05, end - elapsed)
            self._clock += step
            elapsed += step
        return True


class FakeTask:
    def __init__(
        self,
        roster,
        members,
        session,
        *,
        clicked=True,
        advance_on_liberation=0.0,
        unlock_liberation_on_resonance=False,
        single_tap_confirmed=True,
        single_tap_animation=False,
        single_tap_animation_frames=None,
        single_tap_wait=0.0,
        liberation_confirmed=True,
    ):
        self.roster = roster
        self.members = list(members)
        self.session = session
        self.log = session.log
        self.tracks = []
        self.statuses = []
        self.linger_calls = []
        self._clicked = clicked
        self._advance_on_liberation = float(advance_on_liberation)
        self._unlock_liberation_on_resonance = bool(
            unlock_liberation_on_resonance)
        self._single_tap_confirmed = bool(single_tap_confirmed)
        self._single_tap_animation = bool(single_tap_animation)
        self._single_tap_animation_frames = single_tap_animation_frames
        self._single_tap_wait = float(single_tap_wait)
        self._liberation_confirmed = bool(liberation_confirmed)
        self.single_tap_calls = []
        self.switch_calls = []
        self.force_return_calls = []
        self.free_intro_calls = []

    @property
    def tap_calls(self):
        return self.session.tap_calls

    @property
    def hold_calls(self):
        return self.session.hold_calls

    def _should_click(self, skill):
        if isinstance(self._clicked, dict):
            return bool(self._clicked.get(skill, True))
        return bool(self._clicked)

    def member(self, char_id):
        return next(
            (item for item in self.members if item.char_id == char_id),
            None,
        )

    def _set_status(self, action, member=None, note=""):
        self.statuses.append(
            {"action": action, "member": member, "note": note}
        )

    def _consume(self, skill):
        state = self.session._state
        if state is None:
            return
        reading = state.skills.get(skill)
        if reading is not None:
            reading.ready = False
            reading.on_cooldown = True

    def click_skill(self, char_id, skill, key, *, timeout=2.0):
        self.log.append(("skill", skill, key))
        clicked = self._should_click(skill)
        if clicked:
            self._consume(skill)
        return SkillCastResult(
            clicked=clicked,
            duration=0.1 if clicked else 0.0,
            confirmed=clicked,
        )

    def single_tap_skill(self, char_id, skill, key, *, timeout=2.0):
        self.single_tap_calls.append(
            (char_id, skill, key, round(float(timeout), 3))
        )
        self.log.append(("single_tap", skill, key))
        started = self.session.now()
        clicked = self._should_click(skill)
        if clicked:
            if self.session.tap(key) is False:
                clicked = False
        if clicked:
            if self._single_tap_wait > 0:
                self.session.advance(self._single_tap_wait)
            self._consume(skill)
            if (skill == "resonance"
                    and self._unlock_liberation_on_resonance):
                state = self.session._state
                if state is not None:
                    liberation = state.skills.get("liberation")
                    if liberation is not None:
                        liberation.ready = True
                        liberation.on_cooldown = False
                        liberation.confidence = 1.0
        frames = self._single_tap_animation_frames
        if frames is None:
            frames = 2 if self._single_tap_animation else 0
        return SkillCastResult(
            clicked=clicked,
            duration=(
                max(0.0, self.session.now() - started)
                if clicked else 0.0
            ),
            animation_detected=clicked and self._single_tap_animation,
            animation_frames=int(frames) if clicked else 0,
            confirmed=clicked and self._single_tap_confirmed,
            reason=(
                "confirmed" if clicked and self._single_tap_confirmed
                else "not_confirmed_timeout" if clicked
                else "send_failed"
            ),
        )

    def click_echo(self, char_id, *, timeout=1.0):
        self.log.append(("echo",))
        clicked = self._should_click("echo")
        if clicked:
            self._consume("echo")
        return clicked

    def click_liberation(
        self,
        char_id,
        *,
        single_tap=False,
        wait_recovery=True,
        timeout=None,
        confirm_timeout=None,
    ):
        self.log.append(("liberation", bool(single_tap), bool(wait_recovery)))
        self.last_liberation_confirm_timeout = confirm_timeout
        clicked = self._should_click("liberation")
        if clicked:
            self._consume("liberation")
            self.session.advance(self._advance_on_liberation)
        return SkillCastResult(
            clicked=clicked,
            duration=0.2 if clicked else 0.0,
            confirmed=clicked and self._liberation_confirmed,
        )

    def switch_next(self, current_id=None, *, free_intro=False):
        self.log.append(("switch", current_id))
        self.switch_calls.append({
            "current_id": current_id,
            "free_intro": bool(free_intro),
        })
        return True

    def schedule_force_return(
        self,
        char_id,
        *,
        duration,
        reason="",
        delay=0.0,
    ):
        member = self.member(char_id)
        if member is None:
            return False
        granted = member.schedule_must_return(
            self.session.now(),
            duration=duration,
            reason=reason,
            delay=delay,
        )
        self.force_return_calls.append({
            "char_id": char_id,
            "duration": duration,
            "reason": reason,
            "delay": delay,
            "granted": granted,
        })
        return granted

    def grant_free_intro(
        self,
        char_id,
        *,
        duration=5.0,
        source="",
    ):
        member = self.member(char_id)
        if member is None:
            return False
        granted = member.grant_free_intro(
            self.session.now(),
            duration=duration,
            source=source,
        )
        self.free_intro_calls.append({
            "char_id": char_id,
            "duration": duration,
            "source": source,
            "granted": granted,
        })
        return granted

    def record_linger(
        self,
        char_id,
        *,
        label,
        mode,
        duration,
        return_block=0.0,
        return_ends_state=False,
        confidence="medium",
        source="",
        events=(),
    ):
        now = self.session.now()
        track = LingerTrack(
            char_id=char_id,
            label=label,
            mode=mode,
            started_at=now,
            ends_at=now + duration,
            return_block_until=now + return_block,
            return_ends_state=return_ends_state,
            confidence=confidence,
            source=source,
            events=tuple(events),
        )
        self.tracks[:] = [
            item for item in self.tracks
            if not (item.char_id == char_id and item.label == label)
        ]
        self.tracks.append(track)
        self.linger_calls.append(
            {
                "char_id": char_id,
                "label": label,
                "mode": mode,
                "duration": duration,
                "return_block": return_block,
                "return_ends_state": return_ends_state,
                "confidence": confidence,
                "source": source,
                "events": tuple(events),
            }
        )
        if char_id == "ciaccona":
            member = self.member(char_id)
            if member is not None:
                member.recital_started_at = now
                member.recital_return_block_until = now + max(
                    return_block, 8.0)
        return track


def build_script(
    roster,
    char_id,
    *,
    state=None,
    extra_ids=(),
    clicked=True,
    clock=0.0,
    active=True,
    running=True,
    has_intro=False,
    form_small=True,
    advance_on_liberation=0.0,
    unlock_liberation_on_resonance=False,
    single_tap_confirmed=True,
    single_tap_animation=False,
    single_tap_animation_frames=None,
    single_tap_wait=0.0,
    liberation_confirmed=True,
):
    session = FakeSession(
        state,
        clock=clock,
        active=active,
        running=running,
    )
    member = make_member(
        roster,
        char_id,
        has_intro=has_intro,
        form_small=form_small,
    )
    members = [member]
    for offset, extra_id in enumerate(extra_ids, start=1):
        members.append(make_member(roster, extra_id, index=offset))
    task = FakeTask(
        roster,
        members,
        session,
        clicked=clicked,
        advance_on_liberation=advance_on_liberation,
        unlock_liberation_on_resonance=unlock_liberation_on_resonance,
        single_tap_confirmed=single_tap_confirmed,
        single_tap_animation=single_tap_animation,
        single_tap_animation_frames=single_tap_animation_frames,
        single_tap_wait=single_tap_wait,
        liberation_confirmed=liberation_confirmed,
    )
    return script_for(task, member), task, session, member


def task_events(task):
    return [entry for entry in task.log if entry[0] != "tap"]


def index_of(log, event):
    return log.index(event)


def test_registry_covers_specialists_and_preserves_generic_fallback(roster):
    expected = {
        "ciaccona": CiacconaScript,
        "lily": LilyScript,
        "verina": VerinaScript,
        "cartethyia": CartethyiaScript,
        "rover-aero": RoverAeroScript,
        "carlotta": CarlottaScript,
        "changli": ChangliScript,
        "zhezhi": ZhezhiScript,
        "shorekeeper": ShorekeeperScript,
        "baizhi": BaizhiScript,
        "mortefi": MortefiScript,
        "xiangli-yao": XiangliYaoScript,
        "sanhua": SanhuaScript,
        "jinhsi": JinhsiScript,
    }
    assert scripted_character_ids() == ALL_SCRIPT_IDS
    assert tuple(expected) == ALL_SCRIPT_IDS

    for char_id, expected_class in expected.items():
        script, _task, _session, _member = build_script(
            roster, char_id, state=make_state())
        assert type(script) is expected_class

    unknown_member = CombatMember(
        char_id="unknown-resonator",
        name="Unknown",
        index=0,
        role="main_dps",
    )
    unknown_session = FakeSession(make_state())
    unknown_task = FakeTask(
        roster, [unknown_member], unknown_session)
    assert type(script_for(unknown_task, unknown_member)) is GenericScript


def test_scripts_keep_okww_attribution_and_commit():
    source = (ROOT / "wwguide" / "combat" / "scripts.py").read_text(
        encoding="utf-8")
    assert "ok-oldking/ok-wuthering-waves" in source
    assert "08372e155899d36f15736d9c04c30dee042df454" in source
    assert "AGPL-3.0" in source
    assert "修改说明" in source


def test_ciaccona_r_single_tap_records_recital_and_hands_off(roster):
    script, task, session, member = build_script(
        roster,
        "ciaccona",
        state=make_state(ready=("resonance", "echo", "liberation")),
        extra_ids=("verina",),
    )

    script.perform()

    r_index = index_of(task.log, ("liberation", True, True))
    assert not [
        entry for entry in task.log[r_index + 1:]
        if entry == ("tap", "lmb") or entry == ("tap", "a")
    ]
    assert task.log[-1] == ("switch", "ciaccona")
    assert len(task.linger_calls) == 1
    call = task.linger_calls[0]
    assert call["label"] == CiacconaScript.RECITAL_LABEL
    assert call["duration"] == CiacconaScript.RECITAL_DURATION == 32.0
    assert call["return_block"] == 20.0
    assert call["return_ends_state"] is True
    assert "31.67" in call["source"]
    assert member.recital_started_at >= 0
    assert task.last_liberation_confirm_timeout == (
        CiacconaScript.LIBERATION_CONFIRM_TIMEOUT)


def test_ciaccona_team_variants_select_correct_return_lock(roster):
    small, small_task, _small_session, _ = build_script(
        roster,
        "ciaccona",
        state=make_state(ready=("resonance", "echo", "liberation")),
        extra_ids=("cartethyia",),
    )
    small.perform()
    assert small_task.linger_calls[0]["return_block"] == 8.0
    assert all(entry != ("tap", "space") for entry in small_task.log)

    big_session = FakeSession(
        make_state(ready=("resonance", "echo", "liberation")))
    big_member = make_member(roster, "ciaccona")
    big_cart = make_member(
        roster, "cartethyia", index=1, form_small=False)
    big_task = FakeTask(
        roster,
        [big_member, big_cart],
        big_session,
    )
    big = script_for(big_task, big_member)
    big.perform()
    assert big_task.linger_calls[0]["return_block"] == 8.0
    assert ("tap", "space") in big_task.log

    light, light_task, _light_session, _ = build_script(
        roster,
        "ciaccona",
        state=make_state(ready=("resonance", "echo", "liberation")),
        extra_ids=("phoebe",),
    )
    light.perform()
    assert light_task.linger_calls[0]["return_block"] == 20.0
    r_index = index_of(light_task.log, ("liberation", True, True))
    after_r = light_task.log[r_index + 1:]
    assert ("tap", "a") in after_r
    assert ("tap", "lmb") not in after_r
    assert light_task.log[-1] == ("switch", "ciaccona")


def test_ciaccona_reentry_never_retriggers_r(roster):
    script, task, session, _member = build_script(
        roster,
        "ciaccona",
        state=make_state(ready=("resonance", "echo", "liberation")),
    )
    task.record_linger(
        "ciaccona",
        label=CiacconaScript.RECITAL_LABEL,
        mode="state",
        duration=32.0,
        return_block=20.0,
        return_ends_state=True,
    )
    session.advance(5.0)
    task.log.clear()

    script.perform()

    assert task.log == [("switch", "ciaccona")]
    assert len(task.linger_calls) == 1


def test_ciaccona_failed_r_does_not_forge_linger(roster):
    script, task, _session, _member = build_script(
        roster,
        "ciaccona",
        state=make_state(ready=("resonance", "echo", "liberation")),
        clicked={"liberation": False},
    )

    script.perform()

    assert ("liberation", True, True) in task.log
    assert task.linger_calls == []
    assert task.log[-1] == ("switch", "ciaccona")


@pytest.mark.parametrize(
    "char_id,label",
    [
        ("ciaccona", CiacconaScript.RECITAL_LABEL),
        ("lily", LilyScript.SLUMBERLAND_LABEL),
        ("cartethyia", "芙露德莉斯·显化"),
    ],
)
def test_stateful_r_requires_visual_confirmation_before_recording_linger(
    roster, char_id, label,
):
    script, task, _session, _member = build_script(
        roster,
        char_id,
        state=make_state(ready=("liberation",)),
        clicked={"liberation": True},
    )

    def unconfirmed(*args, **kwargs):
        task.log.append(("liberation", bool(kwargs.get("single_tap")), True))
        return SkillCastResult(
            clicked=True,
            duration=1.0,
            confirmed=False,
            reason="not_confirmed_timeout",
        )

    task.click_liberation = unconfirmed

    script.perform()

    assert task.linger_calls == []
    assert not any(
        call["label"] == label for call in task.linger_calls)
    assert task.log[-1] == ("switch", char_id)


def test_lily_records_slumberland_and_hands_off_immediately(roster):
    script, task, session, member = build_script(
        roster,
        "lily",
        state=make_state(ready=("resonance", "echo", "liberation")),
        has_intro=True,
    )

    script.perform()

    r_index = index_of(task.log, ("liberation", True, True))
    assert task.log[r_index + 1:] == [("switch", "lily")]
    assert len(task.linger_calls) == 1
    call = task.linger_calls[0]
    assert call["label"] == "梦乡"
    assert call["duration"] == 50.0
    assert call["return_block"] == 25.0
    assert call["return_ends_state"] is False
    assert member.recital_started_at == -1.0
    assert session.now() < 20.0


def test_lily_active_slumberland_blocks_rotation_until_intro_lock_lapses(roster):
    script, task, session, member = build_script(
        roster,
        "lily",
        state=make_state(ready=("resonance", "echo", "liberation")),
    )
    task.record_linger(
        "lily",
        label="梦乡",
        mode="state",
        duration=50.0,
        return_block=25.0,
        return_ends_state=False,
    )
    session.advance(5.0)
    task.log.clear()

    script.perform()

    assert task.log == [("switch", "lily")]
    assert all(entry[0] not in ("skill", "echo", "liberation")
               for entry in task.log)

    session.advance(25.0)
    member.has_intro = True
    task.log.clear()
    script.perform()

    assert ("liberation", True, True) in task.log
    assert len(task.linger_calls) == 2


def test_verina_order_and_full_concerto_early_exit(roster):
    script, task, _session, _member = build_script(
        roster,
        "verina",
        state=make_state(ready=("resonance", "echo", "liberation")),
    )
    script.perform()
    order = [
        entry[0] for entry in task.log
        if entry[0] in ("liberation", "skill", "echo")
    ]
    assert order == ["liberation", "skill", "echo"]
    assert ("tap", "space") in task.log
    assert task.log[-1] == ("switch", "verina")

    full_script, full_task, _full_session, _ = build_script(
        roster,
        "verina",
        state=make_state(
            ready=("resonance", "echo", "liberation"),
            concerto=1.0,
            concerto_confidence=0.9,
        ),
    )
    full_script.perform()
    assert full_task.log == [("switch", "verina")]
    assert full_task.tap_calls == []


def test_verina_field_timeout_skips_remaining_skills(roster):
    script, task, _session, _member = build_script(
        roster,
        "verina",
        state=make_state(ready=("resonance", "echo", "liberation")),
        advance_on_liberation=6.5,
    )

    script.perform()

    assert ("liberation", False, True) in task.log
    assert not any(entry[0] == "skill" for entry in task.log)
    assert ("echo",) not in task.log
    assert ("tap", "space") not in task.log
    assert task.log[-1] == ("switch", "verina")


def test_carlotta_full_forte_heavy_hands_off_before_r(roster):
    script, task, _session, _member = build_script(
        roster,
        "carlotta",
        state=make_state(
            ready=("resonance", "echo", "liberation"),
            forte=1.0,
            forte_confidence=0.9,
        ),
    )

    script.perform()

    assert task.hold_calls == [("lmb", 2.0)]
    assert task.log[-1] == ("switch", "carlotta")
    assert not any(entry[0] in ("liberation", "skill", "echo")
                   for entry in task.log)


def test_carlotta_r_then_echo_quick_handoff(roster):
    script, task, _session, _member = build_script(
        roster,
        "carlotta",
        state=make_state(
            ready=("resonance", "echo", "liberation"),
            forte=0.25,
            forte_confidence=0.9,
        ),
    )

    script.perform()

    assert task.log == [
        ("liberation", False, True),
        ("echo",),
        ("switch", "carlotta"),
    ]


def test_carlotta_resonance_quick_handoff_and_empty_fallback(roster):
    script, task, _session, _member = build_script(
        roster,
        "carlotta",
        state=make_state(
            ready=("resonance", "echo"),
            forte=0.25,
            forte_confidence=0.9,
        ),
    )
    script.perform()
    assert task.log == [
        ("skill", "resonance", "e"),
        ("switch", "carlotta"),
    ]

    setup_script, setup_task, _session, _ = build_script(
        roster,
        "carlotta",
        state=make_state(
            ready=("resonance",),
            forte=0.0,
            forte_confidence=0.9,
        ),
    )
    setup_script.perform()
    assert setup_task.hold_calls == [("lmb", 0.6)]
    assert setup_task.log[-2:] == [
        ("skill", "resonance", "e"),
        ("switch", "carlotta"),
    ]

    idle_script, idle_task, idle_session, _ = build_script(
        roster,
        "carlotta",
        state=make_state(forte=0.0, forte_confidence=0.9),
    )
    idle_script.perform()
    assert idle_task.log[-1] == ("switch", "carlotta")
    assert len(idle_task.tap_calls) <= 5
    assert idle_session.now() <= 1.0


def test_changli_forte_rules_and_quick_handoff(roster):
    full_script, full_task, _session, _ = build_script(
        roster,
        "changli",
        state=make_state(
            ready=("resonance", "echo", "liberation"),
            forte=1.0,
            forte_confidence=0.9,
        ),
    )
    full_script.perform()
    assert full_task.hold_calls == [("lmb", 1.2)]
    assert full_task.log[-1] == ("switch", "changli")
    assert not any(entry[0] in ("liberation", "skill", "echo")
                   for entry in full_task.log)

    three_script, three_task, _session, _ = build_script(
        roster,
        "changli",
        state=make_state(
            ready=("resonance", "echo", "liberation"),
            forte=0.75,
            forte_confidence=0.9,
        ),
    )
    three_script.perform()
    assert three_task.log == [
        ("skill", "resonance", "e"),
        ("switch", "changli"),
    ]

    low_script, low_task, _session, _ = build_script(
        roster,
        "changli",
        state=make_state(
            ready=("resonance", "echo", "liberation"),
            forte=0.25,
            forte_confidence=0.9,
        ),
    )
    low_script.perform()
    assert ("liberation", False, True) in low_task.log
    assert low_task.hold_calls == [("lmb", 1.2)]
    assert not any(entry[0] in ("skill", "echo") for entry in low_task.log)
    assert low_task.log[-1] == ("switch", "changli")


def test_changli_unknown_forte_still_bounded(roster):
    script, task, _session, _member = build_script(
        roster,
        "changli",
        state=make_state(ready=("resonance",)),
        has_intro=True,
    )

    script.perform()

    assert ("skill", "resonance", "e") in task.log
    assert task.log[-1] == ("switch", "changli")
    assert task.linger_calls == []


def test_zhezhi_r_e_echo_handoff_and_empty_fallback(roster):
    script, task, _session, _member = build_script(
        roster,
        "zhezhi",
        state=make_state(ready=("resonance", "echo", "liberation")),
        has_intro=True,
    )

    script.perform()

    events = task_events(task)
    assert events == [
        ("liberation", False, True),
        ("skill", "resonance", "e"),
        ("echo",),
        ("switch", "zhezhi"),
    ]
    assert task.tap_calls.count("lmb") >= 15

    idle_script, idle_task, _session, _ = build_script(
        roster,
        "zhezhi",
        state=make_state(),
    )
    idle_script.perform()
    assert idle_task.log[-1] == ("switch", "zhezhi")
    assert 1 <= len(idle_task.tap_calls) <= 3


def test_shorekeeper_core_handoff_and_bounded_heavy_fallback(roster):
    script, task, _session, _member = build_script(
        roster,
        "shorekeeper",
        state=make_state(ready=("resonance", "echo", "liberation")),
    )

    script.perform()

    assert task.log == [
        ("echo",),
        ("liberation", False, True),
        ("skill", "resonance", "e"),
        ("switch", "shorekeeper"),
    ]

    fallback_script, fallback_task, _session, _ = build_script(
        roster,
        "shorekeeper",
        state=make_state(),
    )
    fallback_script.perform()
    assert fallback_task.hold_calls == [("lmb", 1.2)]
    assert fallback_task.log[-1] == ("switch", "shorekeeper")

    full_script, full_task, _session, _ = build_script(
        roster,
        "shorekeeper",
        state=make_state(
            concerto=1.0,
            concerto_confidence=0.9,
        ),
    )
    full_script.perform()
    assert full_task.log == [("switch", "shorekeeper")]


def test_rover_aero_uses_short_e_echo_r_sequence(roster):
    script, task, session, _member = build_script(
        roster,
        "rover-aero",
        state=make_state(ready=("resonance", "echo", "liberation")),
        has_intro=True,
    )

    script.perform()

    assert task_events(task) == [
        ("echo",),
        ("skill", "resonance", "e"),
        ("hold", "lmb", 0.4),
        ("liberation", False, True),
        ("switch", "rover-aero"),
    ]
    assert task.tap_calls.count("lmb") >= 12
    assert session.now() < 15.0

    idle_script, idle_task, _session, _ = build_script(
        roster,
        "rover-aero",
        state=make_state(),
    )
    idle_script.perform()
    assert idle_task.log == [("switch", "rover-aero")]


def test_cartethyia_confirmed_r_tracks_form_without_mutating_member(roster):
    script, task, _session, member = build_script(
        roster,
        "cartethyia",
        state=make_state(ready=("resonance", "echo", "liberation")),
    )

    script.perform()

    assert member.form_small is True
    assert len(task.linger_calls) == 1
    call = task.linger_calls[0]
    assert call["label"] == "芙露德莉斯·显化"
    assert call["mode"] == "state"
    assert call["duration"] == 12.0
    assert call["return_block"] == 0.0
    assert call["return_ends_state"] is False
    assert "08372e155899d36f15736d9c04c30dee042df454" in call["source"]
    assert task.log.count(("liberation", False, True)) == 1
    assert task.log[-1] == ("switch", "cartethyia")


def test_cartethyia_form_track_and_external_big_form_skip_r(roster):
    script, task, session, member = build_script(
        roster,
        "cartethyia",
        state=make_state(ready=("resonance", "echo")),
    )
    task.tracks.append(LingerTrack(
        char_id="cartethyia",
        label="芙露德莉斯·显化",
        mode="state",
        started_at=session.now() - 1.0,
        ends_at=session.now() + 11.0,
    ))

    script.perform()

    assert ("echo",) in task.log
    assert ("skill", "resonance", "e") in task.log
    assert not any(entry[0] == "liberation" for entry in task.log)
    assert task.linger_calls == []
    assert task.log[-1] == ("switch", "cartethyia")
    assert member.form_small is True

    external_script, external_task, _session, external_member = build_script(
        roster,
        "cartethyia",
        state=make_state(ready=("resonance",)),
        form_small=False,
    )
    external_script.perform()
    assert external_member.form_small is False
    assert not any(entry[0] == "liberation" for entry in external_task.log)
    assert external_task.log[-1] == ("switch", "cartethyia")


def test_cartethyia_failed_r_does_not_record_form_track(roster):
    script, task, _session, member = build_script(
        roster,
        "cartethyia",
        state=make_state(ready=("resonance", "echo", "liberation")),
        clicked={"liberation": False},
    )

    script.perform()

    assert task.linger_calls == []
    assert member.form_small is True
    assert task.log[-1] == ("switch", "cartethyia")


def test_baizhi_records_frequency_echo_and_stops_when_concerto_full(roster):
    script, task, _session, _member = build_script(
        roster,
        "baizhi",
        state=make_state(
            ready=("resonance", "echo", "liberation")),
    )

    script.perform()

    events = task_events(task)
    assert events.index(("liberation", False, True)) < events.index(
        ("skill", "resonance", "e"))
    assert events.index(("skill", "resonance", "e")) < events.index(("echo",))
    assert task.hold_calls == [("lmb", 1.0)]
    assert len(task.linger_calls) == 1
    linger = task.linger_calls[0]
    assert linger["label"] == "频隙回响·后台治疗协攻"
    assert linger["mode"] == "entity"
    assert linger["duration"] == 10.0
    assert task.log[-1] == ("switch", "baizhi")

    full_script, full_task, _full_session, _ = build_script(
        roster,
        "baizhi",
        state=make_state(
            ready=("resonance", "echo", "liberation"),
            concerto=1.0,
            concerto_confidence=1.0,
        ),
        has_intro=True,
    )
    full_script.perform()
    assert full_task.log == [("switch", "baizhi")]
    assert full_task.linger_calls == []


def test_baizhi_unconfirmed_r_never_forges_lingering_echo(roster):
    script, task, _session, _member = build_script(
        roster,
        "baizhi",
        state=make_state(ready=("liberation",)),
        clicked={"liberation": False},
    )

    script.perform()

    assert task.linger_calls == []
    assert task.log[-1] == ("switch", "baizhi")


def test_mortefi_buff_then_single_shot_e_and_bounded_r_retry(roster):
    script, task, _session, _member = build_script(
        roster,
        "mortefi",
        state=make_state(
            ready=("resonance", "echo", "liberation")),
        clicked={"liberation": False},
        has_intro=True,
    )

    script.perform()

    events = task_events(task)
    assert events.count(("liberation", False, True)) == 2
    assert events.index(("liberation", False, True)) < events.index(("echo",))
    assert task.tap_calls.count("e") == 1
    assert task.linger_calls == []
    assert task.log[-1] == ("switch", "mortefi")

    ok_script, ok_task, _session, _member = build_script(
        roster,
        "mortefi",
        state=make_state(
            ready=("resonance", "echo", "liberation")),
        has_intro=True,
    )
    ok_script.perform()
    assert ok_task.tap_calls.count("e") == 1
    assert len(ok_task.linger_calls) == 1
    linger = ok_task.linger_calls[0]
    assert linger["label"] == "浮翼狂想·全队后台协同"
    assert linger["mode"] == "state"
    assert linger["duration"] == 10.0
    assert ok_task.log[-1] == ("switch", "mortefi")


def test_mortefi_retries_r_when_energy_fills_during_e_or_q(roster):
    script, task, _session, _member = build_script(
        roster,
        "mortefi",
        state=make_state(ready=("resonance", "echo")),
        has_intro=True,
        unlock_liberation_on_resonance=True,
    )

    script.perform()

    events = task_events(task)
    e_index = next(
        index for index, entry in enumerate(events)
        if entry[:3] == ("single_tap", "resonance", "e")
    )
    r_index = index_of(events, ("liberation", False, True))
    assert e_index < r_index
    assert events.count(("liberation", False, True)) == 1
    assert len(task.linger_calls) == 1
    assert task.linger_calls[0]["label"] == "浮翼狂想·全队后台协同"
    assert task.log[-1] == ("switch", "mortefi")


def test_mortefi_waits_instead_of_cancelling_unconfirmed_e(roster):
    script, task, session, _member = build_script(
        roster,
        "mortefi",
        state=make_state(
            ready=("resonance", "echo")),
        unlock_liberation_on_resonance=True,
        single_tap_confirmed=False,
    )

    script.perform()

    assert task.single_tap_calls[0][3] == MortefiScript.RESONANCE_TIMEOUT
    assert ("echo",) not in task.log
    assert not any(entry[0] == "liberation" for entry in task.log)
    assert session.now() >= MortefiScript.UNCERTAIN_RESONANCE_SETTLE
    assert task.log[-1] == ("switch", "mortefi")


def test_xiangli_yao_reenters_insight_for_one_e_then_immediately_hands_off(
    roster,
):
    script, task, session, member = build_script(
        roster,
        "xiangli-yao",
        state=make_state(ready=("resonance", "echo", "liberation")),
    )

    script.perform()

    assert member.extra["xiangli_yao_insight_until"] == pytest.approx(24.0)
    assert [item["mode"] for item in task.linger_calls] == ["state"]
    assert task.linger_calls[0]["duration"] == 24.0
    assert task.tap_calls.count("e") == 1
    assert task.single_tap_calls == [
        ("xiangli-yao", "resonance", "e", 2.0)
    ]
    assert task.log[-1] == ("switch", "xiangli-yao")
    assert ("echo",) not in task.log

    reentry_script, reentry_task, reentry_session, reentry_member = build_script(
        roster,
        "xiangli-yao",
        state=make_state(ready=("resonance", "echo", "liberation")),
    )
    reentry_member.extra["xiangli_yao_insight_until"] = (
        reentry_session.now() + 12.0)

    reentry_script.perform()

    assert reentry_task.tap_calls.count("e") == 1
    assert reentry_task.single_tap_calls == [
        ("xiangli-yao", "resonance", "e", 2.0)
    ]
    assert not any(entry[0] == "liberation" for entry in reentry_task.log)
    assert reentry_task.linger_calls == []
    assert reentry_task.log[-1] == ("switch", "xiangli-yao")


def test_xiangli_yao_failed_r_does_not_create_insight_window(roster):
    script, task, session, member = build_script(
        roster,
        "xiangli-yao",
        state=make_state(ready=("resonance", "echo", "liberation")),
        clicked={"liberation": False},
    )

    script.perform()

    assert "xiangli_yao_insight_until" not in member.extra
    assert task.linger_calls == []
    assert task.tap_calls.count("e") == 1
    assert session.now() < 1.0


def test_quick_resonance_does_not_cast_after_external_switch(roster):
    script, task, _session, _member = build_script(
        roster,
        "xiangli-yao",
        state=make_state(ready=("resonance",), current_index=1),
    )

    assert script.quick_resonance(settle=0.3) is False
    assert task.tap_calls == []


def test_sanhua_chords_r_while_holding_lmb_then_explodes(roster):
    script, task, _session, _member = build_script(
        roster,
        "sanhua",
        state=make_state(
            ready=("resonance", "echo", "liberation"),
            concerto=1.0,
            concerto_confidence=1.0,
        ),
    )

    script.perform()

    log = task.log
    down_index = index_of(log, ("down", "lmb"))
    liberation_index = index_of(log, ("liberation", False, True))
    up_index = index_of(log, ("up", "lmb"))
    assert down_index < liberation_index < up_index
    assert log.count(("down", "lmb")) == 1
    assert log.count(("up", "lmb")) == 1
    assert ("echo",) in log
    assert task.linger_calls == []
    assert log[-1] == ("switch", "sanhua")


def test_sanhua_e_path_releases_and_reholds_lmb_around_skill(roster):
    script, task, _session, _member = build_script(
        roster,
        "sanhua",
        state=make_state(ready=("resonance",)),
    )

    script.perform()

    log = task.log
    assert log.count(("down", "lmb")) == 2
    assert log.count(("up", "lmb")) == 2
    first_up = index_of(log, ("up", "lmb"))
    e_index = next(
        index for index, entry in enumerate(log)
        if entry[0] == "skill")
    second_down_index = [
        index for index, entry in enumerate(log)
        if entry == ("down", "lmb")
    ][1]
    assert first_up < e_index < second_down_index
    assert log[-1] == ("switch", "sanhua")


def test_sanhua_stops_when_forced_release_invalidates_lmb_hold(roster):
    script, task, session, _member = build_script(
        roster,
        "sanhua",
        state=make_state(ready=("resonance", "liberation")),
    )

    def invalidate_hold():
        session.held_keys.clear()
        session.input_generation += 1

    session._on_wait_bound = invalidate_hold

    script.perform()

    assert ("down", "lmb") in task.log
    assert ("up", "lmb") in task.log
    assert not any(entry[0] == "liberation" for entry in task.log)
    assert task.log[-1] == ("up", "lmb")
    assert not session.held_keys


def test_sanhua_does_not_rehold_after_unconfirmed_e(roster):
    script, task, _session, _member = build_script(
        roster,
        "sanhua",
        state=make_state(
            ready=("resonance",),
            concerto=1.0,
            concerto_confidence=1.0,
        ),
        clicked={"resonance": False},
    )

    script.perform()

    assert task.log.count(("down", "lmb")) == 1
    assert ("up", "lmb") in task.log
    assert ("echo",) not in task.log
    assert ("switch", "sanhua") in task.log


def test_jinhsi_intro_e_schedules_force_return_and_cuts_during_animation(
    roster,
):
    script, task, session, member = build_script(
        roster,
        "jinhsi",
        state=make_state(ready=("resonance", "echo")),
        extra_ids=("verina",),
        has_intro=True,
    )

    script.perform()

    assert ("skill", "resonance", "e") in task.log
    assert len(task.force_return_calls) == 1
    call = task.force_return_calls[0]
    assert call["char_id"] == "jinhsi"
    assert call["duration"] == JinhsiScript.FORCE_RETURN_DURATION
    assert member.must_return_active(session.now())
    assert member.extra[JinhsiScript.STAGE_KEY] == (
        JinhsiScript.STAGE_INCARNATION)
    assert task.switch_calls[-1] == {
        "current_id": "jinhsi",
        "free_intro": False,
    }


def test_jinhsi_incarnation_casts_r_once_and_hands_off_during_animation(
    roster,
):
    script, task, session, member = build_script(
        roster,
        "jinhsi",
        state=make_state(
            ready=("resonance", "echo", "liberation")),
        extra_ids=("verina",),
        clock=10.0,
    )
    member.extra[JinhsiScript.STAGE_KEY] = (
        JinhsiScript.STAGE_INCARNATION)
    member.extra[JinhsiScript.STAGE_UNTIL_KEY] = 20.0

    script.perform()

    assert ("liberation", True, False) in task.log
    assert ("single_tap", "resonance", "e") not in task.log
    assert len(task.force_return_calls) == 1
    assert task.force_return_calls[0]["reason"] == "乘岁凌霄待续"
    assert task.switch_calls[-1]["current_id"] == "jinhsi"
    assert session.tap_calls == []


def test_jinhsi_unconfirmed_r_hands_off_without_force_return(roster):
    script, task, _session, member = build_script(
        roster,
        "jinhsi",
        state=make_state(ready=("liberation",)),
        extra_ids=("verina",),
        clock=10.0,
        liberation_confirmed=False,
    )
    member.extra[JinhsiScript.STAGE_KEY] = (
        JinhsiScript.STAGE_INCARNATION)
    member.extra[JinhsiScript.STAGE_UNTIL_KEY] = 20.0

    script.perform()

    assert ("liberation", True, False) in task.log
    assert task.force_return_calls == []
    assert task.switch_calls[-1] == {
        "current_id": "jinhsi",
        "free_intro": False,
    }


def test_jinhsi_enter_forte_uses_single_tap_and_first_attempt_time(roster):
    script, task, session, member = build_script(
        roster,
        "jinhsi",
        state=make_state(ready=("resonance",)),
        extra_ids=("verina",),
        clock=10.0,
        single_tap_confirmed=True,
        single_tap_wait=1.5,
    )
    member.extra[JinhsiScript.STAGE_KEY] = (
        JinhsiScript.STAGE_INCARNATION)
    member.extra[JinhsiScript.STAGE_UNTIL_KEY] = 20.0

    script.perform()

    assert ("single_tap", "resonance", "e") in task.log
    assert task.single_tap_calls == [
        ("jinhsi", "resonance", "e", JinhsiScript.RESONANCE_TIMEOUT),
    ]
    assert member.extra[JinhsiScript.STAGE_KEY] == (
        JinhsiScript.STAGE_FORTE)
    assert member.extra[JinhsiScript.FORTE_STARTED_KEY] == pytest.approx(
        10.0)
    assert member.extra[JinhsiScript.STAGE_UNTIL_KEY] == pytest.approx(
        20.0)
    assert session.now() > 11.0
    assert task.force_return_calls[-1]["reason"] == "凌霄普攻待续"


def test_jinhsi_forte_animation_evidence_grants_one_free_intro(roster):
    script, task, session, member = build_script(
        roster,
        "jinhsi",
        state=make_state(ready=("resonance", "echo")),
        extra_ids=("verina",),
        clock=10.0,
        single_tap_confirmed=False,
        single_tap_animation=True,
    )
    member.extra[JinhsiScript.STAGE_KEY] = JinhsiScript.STAGE_FORTE
    member.extra[JinhsiScript.STAGE_UNTIL_KEY] = 20.0
    member.extra[JinhsiScript.FORTE_STARTED_KEY] = 8.0
    member.extra[JinhsiScript.FOUR_ATTACKS_KEY] = False
    member.extra[JinhsiScript.RESONANCE_COOLDOWN_KEY] = True

    script.perform()

    assert len(task.free_intro_calls) == 1
    grant = task.free_intro_calls[0]
    assert grant["char_id"] == "jinhsi"
    assert grant["duration"] == 5.0
    assert grant["source"] == "jinhsi_forte_single_tap_animation"
    assert task.switch_calls[-1] == {
        "current_id": "jinhsi",
        "free_intro": True,
    }
    assert JinhsiScript.STAGE_KEY not in member.extra
    assert member.free_intro_active(session.now())


def test_jinhsi_single_frame_hud_flicker_never_grants_free_intro(roster):
    script, task, session, member = build_script(
        roster,
        "jinhsi",
        state=make_state(ready=("resonance",)),
        extra_ids=("verina",),
        clock=10.0,
        single_tap_confirmed=False,
        single_tap_animation=True,
        single_tap_animation_frames=1,
    )
    member.extra[JinhsiScript.STAGE_KEY] = JinhsiScript.STAGE_FORTE
    member.extra[JinhsiScript.STAGE_UNTIL_KEY] = 20.0
    member.extra[JinhsiScript.FORTE_STARTED_KEY] = 8.0
    member.extra[JinhsiScript.FOUR_ATTACKS_KEY] = True
    member.extra[JinhsiScript.RESONANCE_COOLDOWN_KEY] = True

    script.perform()

    assert task.free_intro_calls == []
    assert task.switch_calls[-1]["free_intro"] is False
    assert not member.free_intro_active(session.now())


def test_jinhsi_unconfirmed_forte_never_forges_free_intro(roster):
    script, task, session, member = build_script(
        roster,
        "jinhsi",
        state=make_state(ready=("resonance",)),
        extra_ids=("verina",),
        clock=10.0,
        single_tap_confirmed=False,
        single_tap_animation=False,
    )
    member.extra[JinhsiScript.STAGE_KEY] = JinhsiScript.STAGE_FORTE
    member.extra[JinhsiScript.STAGE_UNTIL_KEY] = 20.0
    member.extra[JinhsiScript.FORTE_STARTED_KEY] = 8.0
    member.extra[JinhsiScript.FOUR_ATTACKS_KEY] = True
    member.extra[JinhsiScript.RESONANCE_COOLDOWN_KEY] = True

    script.perform()

    assert task.free_intro_calls == []
    assert task.switch_calls[-1]["free_intro"] is False
    assert not member.free_intro_active(session.now())
    assert JinhsiScript.STAGE_KEY not in member.extra


def test_jinhsi_does_not_mistake_natural_cooldown_for_finisher(roster):
    script, task, _session, member = build_script(
        roster,
        "jinhsi",
        state=make_state(ready=("resonance",)),
        extra_ids=("verina",),
        clock=20.0,
    )
    member.extra[JinhsiScript.STAGE_KEY] = JinhsiScript.STAGE_FORTE
    member.extra[JinhsiScript.STAGE_UNTIL_KEY] = 30.0
    member.extra[JinhsiScript.FORTE_STARTED_KEY] = 10.0
    member.extra[JinhsiScript.FOUR_ATTACKS_KEY] = True
    member.extra[JinhsiScript.RESONANCE_COOLDOWN_KEY] = True

    script.perform()

    assert ("single_tap", "resonance", "e") not in task.log
    assert task.free_intro_calls == []
    assert task.switch_calls[-1]["free_intro"] is False


def test_attack_loops_do_not_add_tap_hold_to_configured_interval(roster):
    session = FakeSession(make_state())
    member = make_member(roster, "verina")
    task = FakeTask(roster, [member], session)

    class _AttackLoopScript(BaseScript):
        def do_perform(self):
            self.normal_attack(0.3, interval=0.1)
            self.tap_key("a", duration=0.3, interval=0.1)

    script = _AttackLoopScript(task, member)
    script.perform()

    assert session.tap_calls.count("lmb") == 3
    assert session.tap_calls.count("a") == 3
    assert session.now() == pytest.approx(0.6)


@pytest.mark.parametrize("char_id", ALL_SCRIPT_IDS)
def test_missing_state_hands_off_without_input(roster, char_id):
    script, task, session, _member = build_script(roster, char_id, state=None)

    script.perform()
    script.perform()

    assert task.log == [
        ("switch", char_id),
        ("switch", char_id),
    ]
    assert task.tap_calls == []
    assert task.hold_calls == []
    assert task.linger_calls == []
    assert session.now() == 0.0


@pytest.mark.parametrize("char_id", ALL_SCRIPT_IDS)
def test_hidden_hud_and_repeated_perform_remain_bounded(roster, char_id):
    script, task, session, _member = build_script(
        roster,
        char_id,
        state=make_state(
            ready=(),
            hud_visible=False,
            party_visible=True,
        ),
    )

    script.perform()
    script.perform()

    assert len(task.log) <= 30
    assert session.now() < 10.0
    assert task.linger_calls == []
    assert task.log[-1] == ("switch", char_id)


@pytest.mark.parametrize("char_id", ALL_SCRIPT_IDS)
def test_inactive_and_stopped_sessions_never_send_input(roster, char_id):
    for active, running in ((False, True), (True, False)):
        script, task, _session, _member = build_script(
            roster,
            char_id,
            state=make_state(ready=("resonance", "echo", "liberation")),
            active=active,
            running=running,
        )
        script.perform()
        assert task.log == []
        assert task.statuses == []


class _LongActionScript(BaseScript):
    def do_perform(self):
        self.normal_attack(10.0, interval=0.1)
        self.tap_key("a", duration=10.0, interval=0.1)


def test_base_loops_stop_when_session_deactivates_mid_action(roster):
    session_holder = {}

    def stop_after_first_tap(_key):
        session_holder["session"].active = False

    session = FakeSession(
        make_state(),
        on_tap=stop_after_first_tap,
    )
    session_holder["session"] = session
    member = make_member(roster, "verina")
    task = FakeTask(roster, [member], session)
    script = _LongActionScript(task, member)

    script.normal_attack(10.0, interval=0.1)
    script.tap_key("a", duration=10.0, interval=0.1)

    assert session.tap_calls == ["lmb"]
    assert session.now() < 1.0
