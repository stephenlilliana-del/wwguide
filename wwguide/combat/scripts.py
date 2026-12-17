"""角色专属战斗脚本。

部分角色流程参考并移植自 ok-ww：
https://github.com/ok-oldking/ok-wuthering-waves
参考提交：08372e155899d36f15736d9c04c30dee042df454（AGPL-3.0）。

修改说明：将 ok-ww 的动态切人与角色循环适配到本项目的
``CombatTask`` / ``ScriptedBattleSession`` / ``GameState``；所有输入均由
当前 HUD、技能图标、协奏环和已确认动作驱动。专属模板不可用时使用有界
动作回退，不假设未实现的画面识别器存在。
"""

from __future__ import annotations

from typing import Any

from wwguide.combat.core import (CIACCONA_RECITAL_DURATION,
                                  CombatMember)
from wwguide.roster.loader import Character, Step

OKWW_COMMIT = "08372e155899d36f15736d9c04c30dee042df454"
CARTETHYIA_FORM_LABEL = "芙露德莉斯·显化"


def _confirmed(result: Any) -> bool:
    """只有发送后看到状态变化（或旧接口直接返回 True）才算确认。"""
    if result is None:
        return False
    if isinstance(result, bool):
        return result
    clicked = bool(getattr(result, "clicked", result))
    if hasattr(result, "confirmed"):
        return clicked and bool(result.confirmed)
    return clicked


def _binding_lost(result: Any) -> bool:
    if result is None:
        return False
    return bool(
        getattr(result, "aborted", False)
        or getattr(result, "reason", "") in {
            "stopped",
            "team_changed",
            "input_invalidated",
            "current_changed",
            "not_current",
            "control_not_visible",
        }
    )


def _session_alive(session: Any) -> bool:
    return bool(
        getattr(session, "active", True)
        and getattr(session, "_running", True)
    )


def _forte_value(state: Any) -> float | None:
    value = getattr(state, "forte", None)
    if value is None:
        return None
    confidence = getattr(
        state, "forte_confidence", 1.0 if value is not None else 0.0)
    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        return None
    if confidence < 0.6:
        return None
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return None


def _track_active(track: Any, now: float) -> bool:
    active = getattr(track, "active", None)
    if callable(active):
        return bool(active(now))
    return now < float(getattr(track, "ends_at", 0.0))


class BaseScript:
    def __init__(self, task, member: CombatMember) -> None:
        self.task = task
        self.member = member
        self.session = task.session
        self.char: Character | None = task.roster.get(member.char_id)
        self._hold_bindings: dict[str, int | None] = {}

    @property
    def state(self):
        view = self.session.latest()
        return None if view is None else view.state

    def _alive(self) -> bool:
        return _session_alive(self.session)

    def status(self, action: str, note: str = "") -> None:
        setter = getattr(self.task, "_set_status", None)
        if setter is not None:
            setter(action, self.member, note=note)

    def _handoff(self, *, free_intro: bool = False) -> bool:
        if not self._alive():
            return False
        if free_intro:
            return bool(self.task.switch_next(
                self.member.char_id, free_intro=True))
        return bool(self.task.switch_next(self.member.char_id))

    def _input_generation(self) -> int | None:
        value = getattr(self.session, "input_generation", None)
        if value is None:
            return None
        try:
            return int(value() if callable(value) else value)
        except (TypeError, ValueError):
            return None

    def _key_down(self, key: str) -> bool:
        if not self._alive() or not self._still_current():
            return False
        down = getattr(self.session, "down", None)
        if down is None or not down(key):
            return False
        generation = self._input_generation()
        if not self._hold_valid(key, generation=generation, bound=False):
            self._key_up(key)
            return False
        self._hold_bindings[key] = generation
        return True

    def _key_up(self, key: str) -> None:
        self._hold_bindings.pop(key, None)
        up = getattr(self.session, "up", None)
        if up is not None:
            up(key)

    def _hold_valid(
        self,
        key: str,
        *,
        generation: int | None = None,
        bound: bool = True,
    ) -> bool:
        if not self._alive() or not self._still_current():
            return False
        if bound and key not in self._hold_bindings:
            return False
        expected = (
            self._hold_bindings.get(key) if bound else generation
        )
        current = self._input_generation()
        if (expected is not None and current is not None
                and expected != current):
            return False
        held_check = getattr(self.session, "is_key_held", None)
        if callable(held_check):
            try:
                if not held_check(key):
                    return False
            except Exception:
                return False
        return True

    def _wait_holding(self, key: str, seconds: float) -> bool:
        delay = max(0.0, float(seconds))
        if not self._hold_valid(key):
            return False
        deadline = self.session.now() + delay
        binding = self._hold_bindings.get(key)
        waiter = getattr(self.session, "wait_bound_input", None)
        while True:
            remaining = deadline - self.session.now()
            if remaining <= 0:
                return self._hold_valid(key)
            step = min(remaining, 0.05)
            if binding is not None and callable(waiter):
                if not waiter(binding, step):
                    return False
            elif self.session.sleep(step) is False:
                return False
            if not self._hold_valid(key):
                return False

    def _hud_visible(self) -> bool:
        state = self.state
        return bool(state is not None and getattr(state, "hud_visible", False))

    def _still_current(self) -> bool:
        state = self.state
        if state is None:
            return True
        if (getattr(state, "input_visible", False)
                and getattr(state, "current_index", -1) >= 0):
            return state.current_index == self.member.index
        return True

    def _skill_ready(self, name: str) -> bool:
        state = self.state
        if state is None or not getattr(state, "hud_visible", False):
            return False
        return bool(state.skill_ready(name))

    def _any_core_skill_ready(self) -> bool:
        return any(
            self._skill_ready(name)
            for name in ("resonance", "echo", "liberation")
        )

    def _forte(self) -> float | None:
        return _forte_value(self.state)

    def _forte_stacks(self, segments: int) -> int | None:
        value = self._forte()
        if value is None:
            return None
        return int(round(value * max(1, segments)))

    def _forte_spent(self, state: Any) -> bool:
        value = _forte_value(state)
        return value is not None and value <= 0.05

    def _concerto_full(self) -> bool:
        state = self.state
        return bool(
            state is not None
            and getattr(state, "concerto_confidence", 0.0) >= 0.5
            and getattr(state, "concerto", 0.0) >= 0.98
        )

    def _field_expired(self, started: float, limit: float) -> bool:
        return self.session.now() - started >= limit

    def perform(self) -> None:
        if not self._alive():
            return
        self.status(f"{self.member.name}：执行脚本")
        self.do_perform()

    def do_perform(self) -> None:
        raise NotImplementedError

    def normal_attack(
        self,
        duration: float,
        *,
        interval: float = 0.1,
        until=None,
    ) -> bool:
        """在动作窗口内连点普攻；暂停期间窗口冻结。"""
        if not self._alive():
            return False
        duration = max(0.0, duration)
        interval = max(0.02, interval)
        deadline = self.session.now() + duration
        max_steps = max(1, int(duration / interval) + 3)
        self.status(f"{self.member.name}：普攻")
        for _ in range(max_steps):
            if not self._alive():
                return False
            if self.session.now() >= deadline:
                return True
            state = self.state
            if until is not None and state is not None and until(state):
                return True
            if not self._still_current():
                return False
            cycle_started = self.session.now()
            if self.session.tap("lmb") is False:
                return False
            remaining = deadline - self.session.now()
            if remaining <= 0:
                return True
            elapsed = self.session.now() - cycle_started
            self.session.sleep(min(max(0.0, interval - elapsed), remaining))
        return True

    def tap_key(
        self,
        key: str,
        duration: float = 0.2,
        interval: float = 0.1,
    ) -> bool:
        if not self._alive():
            return False
        duration = max(0.0, duration)
        interval = max(0.02, interval)
        deadline = self.session.now() + duration
        max_steps = max(1, int(duration / interval) + 3)
        for _ in range(max_steps):
            if not self._alive():
                return False
            if self.session.now() >= deadline:
                return True
            if not self._still_current():
                return False
            cycle_started = self.session.now()
            if self.session.tap(key) is False:
                return False
            remaining = deadline - self.session.now()
            if remaining <= 0:
                return True
            elapsed = self.session.now() - cycle_started
            self.session.sleep(min(max(0.0, interval - elapsed), remaining))
        return True

    def _hold_lmb(self, duration: float, *, until=None) -> bool:
        if not self._alive():
            return False

        def guarded_until(state):
            if (getattr(state, "input_visible", False)
                    and state.current_index >= 0
                    and state.current_index != self.member.index):
                return True
            return bool(until is not None and until(state))

        return self.session.hold(
            "lmb", max(0.0, duration), until=guarded_until) is not False

    def resonance(self) -> bool:
        if (not self._alive() or not self._still_current()
                or not self._skill_ready("resonance")):
            return False
        self.status(f"{self.member.name}：E")
        return _confirmed(self.task.click_skill(
            self.member.char_id, "resonance", "e"))

    def _single_resonance(self, *, timeout: float = 2.0):
        if (not self._alive() or not self._still_current()
                or not self._skill_ready("resonance")):
            return None
        self.status(f"{self.member.name}：E（单发）")
        return self.task.single_tap_skill(
            self.member.char_id,
            "resonance",
            "e",
            timeout=timeout,
        )

    def quick_resonance(self, *, settle: float = 0.25) -> bool:
        """只发送一次 E，并在有界窗口内等待状态或动画确认。"""
        result = self._single_resonance(timeout=settle)
        return bool(result is not None and result.clicked)

    def echo(self) -> bool:
        if not self._alive() or not self._skill_ready("echo"):
            return False
        self.status(f"{self.member.name}：声骸")
        return bool(self.task.click_echo(self.member.char_id))

    def _cast_liberation(
        self,
        *,
        single_tap: bool = False,
        wait_recovery: bool = True,
        action: str | None = None,
        note: str = "",
        timeout: float | None = None,
    ):
        if not self._alive() or not self._skill_ready("liberation"):
            return None
        self.status(
            action or f"{self.member.name}：R 解放",
            note=note,
        )
        kwargs = {
            "single_tap": single_tap,
            "wait_recovery": wait_recovery,
        }
        if timeout is not None:
            kwargs["timeout"] = timeout
        return self.task.click_liberation(
            self.member.char_id, **kwargs)


class GenericScript(BaseScript):
    """数据驱动兜底：仍由动态切人控制，但动作细节不如专属脚本。"""

    def _steps(self) -> list[Step]:
        assert self.char is not None
        visits = int(self.member.extra.get("visits", 0))
        self.member.extra["visits"] = visits + 1
        if (self.char.double_intro and visits == 0
                and self.char.rotation_first):
            return list(self.char.rotation_first)
        return list(self.char.rotation)

    @staticmethod
    def _condition(name: str | None, state) -> bool:
        if name == "con_full":
            return (state.concerto_confidence >= 0.5
                    and state.concerto >= 0.98)
        if name in ("forte_full", "forte_empty"):
            if state.forte is None or state.forte_confidence < 0.6:
                return False
            return state.forte >= 0.98 if name == "forte_full" else state.forte <= 0.02
        if name == "skill_ready":
            return state.skill_ready("resonance")
        if name == "lib_ready":
            return state.skill_ready("liberation")
        if name == "echo_ready":
            return state.skill_ready("echo")
        return False

    def _run_step(self, action: Step) -> None:
        if not self._alive():
            return
        key = (action.key or "").strip().lower()
        state = self.state
        if action.op == "intro":
            self.normal_attack(min(action.duration, 0.8))
            return
        if action.op == "attack":
            self.normal_attack(
                action.duration,
                until=(lambda s: self._condition(action.until, s))
                if action.until else None)
            return
        if action.op == "jump":
            self.session.tap("space")
            self.session.sleep(max(0.05, min(action.duration, 0.3)))
            return
        if action.op == "dodge":
            self.session.tap("shift")
            self.session.sleep(max(0.05, min(action.duration, 0.3)))
            return
        if action.op == "wait":
            self.session.sleep(action.duration)
            return
        if action.op == "heavy" or key == "lmb_hold":
            until = ((lambda s: self._condition(action.until, s))
                     if action.until else None)
            self.status(f"{self.member.name}：{action.label}")
            self._hold_lmb(action.duration, until=until)
            return
        if action.op == "skill":
            if key == "lmb":
                self.normal_attack(action.duration)
            elif key in ("e", "q", "r"):
                skill = {"e": "resonance", "q": "echo",
                         "r": "liberation"}[key]
                if state is not None and state.skill_ready(skill):
                    self.task.click_skill(
                        self.member.char_id, skill, key,
                        timeout=max(1.6, min(action.duration + 0.5, 2.2)))
            return
        if action.op == "echo":
            self.echo()
            return
        if action.op == "liberation":
            if state is not None and state.skill_ready("liberation"):
                self.task.click_liberation(
                    self.member.char_id,
                    single_tap=bool(
                        self.char and self.char.handoff_after_liberation))
            return
        if action.op == "forte":
            if key == "lmb_hold":
                until = ((lambda s: self._condition(action.until, s))
                         if action.until else None)
                self._hold_lmb(max(action.duration, 0.25), until=until)
            elif key in ("lmb", "rmb", "e", "q", "r",
                         "space", "shift"):
                self.tap_key(
                    key, min(max(action.duration, 0.15), 0.45),
                    interval=0.1)

    def do_perform(self) -> None:
        if self.char is None or self.state is None:
            self._handoff()
            return
        if not self._hud_visible() and not self._any_core_skill_ready():
            self._handoff()
            return
        for action in self._steps():
            if not self._alive():
                return
            if self.member.is_healer and self._concerto_full():
                break
            if action.op == "intro" and not self.member.has_intro:
                continue
            self._run_step(action)
        self._handoff()


class CiacconaScript(BaseScript):
    """夏空：开大后立刻交棒，演绎期间只留场、不重复按 R。"""

    RECITAL_LABEL = "演绎·后台自动主音"
    RECITAL_DURATION = CIACCONA_RECITAL_DURATION
    CARTETHYIA_RETURN_BLOCK = 8.0
    LIGHT_DOT_RETURN_BLOCK = 20.0
    LIBERATION_CONFIRM_TIMEOUT = 2.5

    def _attribute(self) -> int:
        ids = {member.char_id for member in self.task.members}
        if "cartethyia" in ids:
            return 3
        if ids & {"phoebe", "zani"}:
            return 2
        return 1

    def _recital_active(self) -> bool:
        now = self.session.now()
        if (self.member.recital_started_at >= 0
                and now < self.member.recital_started_at
                + self.RECITAL_DURATION):
            return True
        return any(
            getattr(track, "char_id", "") == "ciaccona"
            and getattr(track, "label", "") == self.RECITAL_LABEL
            and _track_active(track, now)
            for track in self.task.tracks
        )

    def _cartethyia_is_big(self) -> bool:
        cart = self.task.member("cartethyia")
        if cart is None:
            return False
        if not cart.form_small:
            return True
        now = self.session.now()
        return any(
            getattr(track, "char_id", "") == "cartethyia"
            and getattr(track, "label", "") == CARTETHYIA_FORM_LABEL
            and _track_active(track, now)
            for track in self.task.tracks
        )

    def do_perform(self) -> None:
        if self._recital_active():
            self.status("夏空：演绎中直接交棒", note="不重复按 R")
            self._handoff()
            return
        if self.state is None:
            self._handoff()
            return

        attribute = self._attribute()
        fast = attribute == 3 and not self._cartethyia_is_big()
        waited = False

        if self.member.has_intro:
            self.normal_attack(0.8)
            if not fast:
                self.normal_attack(0.7)

        if not self._alive():
            return
        if self._skill_ready("echo"):
            self.echo()

        forte = self._forte()
        if (not self.member.has_intro and not fast
                and (forte is None or forte < 0.98)):
            self.session.tap("space")
            self.normal_attack(0.4)
            self.normal_attack(0.2)

        if self.resonance():
            waited = True

        forte = self._forte()
        if forte is not None and forte >= 0.98:
            self.status("夏空：四拍重奏")
            self._hold_lmb(1.2, until=self._forte_spent)
            waited = True

        if self._skill_ready("liberation"):
            if waited:
                self.session.sleep(0.4)
            self.status(
                "夏空：R 后立刻交棒",
                note="演绎持续时再次 R 或切回会提前结束",
            )
            result = self.task.click_liberation(
                self.member.char_id,
                single_tap=True,
                wait_recovery=True,
                confirm_timeout=self.LIBERATION_CONFIRM_TIMEOUT,
            )
            if _confirmed(result):
                now = self.session.now()
                self.member.recital_started_at = now
                return_block = (
                    self.CARTETHYIA_RETURN_BLOCK
                    if attribute == 3
                    else self.LIGHT_DOT_RETURN_BLOCK
                )
                self.task.record_linger(
                    "ciaccona",
                    label=self.RECITAL_LABEL,
                    mode="state",
                    duration=self.RECITAL_DURATION,
                    return_block=return_block,
                    return_ends_state=True,
                    confidence="medium",
                    source=(
                        f"ok-ww Ciaccona.py @ {OKWW_COMMIT}; "
                        "修改：CombatTask 单次 R 与头像栏恢复后立即交棒；"
                        "本地帧轨迹约 31.67s，取 32s 保守上界，"
                        "ok-ww in_outro 按 30s 判定增益"
                    ),
                    events=("每约1.7s自动生成主音(不回协奏)",),
                )
                if attribute == 2:
                    self.tap_key("a", duration=0.6, interval=0.08)
                self._handoff()
                return
            if getattr(result, "clicked", False):
                self.status(
                    "夏空：R 未确认，暂不登记演绎",
                    note=getattr(result, "reason", "") or "not_confirmed",
                )
                self._handoff()
                return

        if (self._hud_visible() and self._skill_ready("echo")
                and not self._recital_active()):
            self.echo()
        self._handoff()


class LilyScript(GenericScript):
    """莉莉：进入梦乡后立刻切走，安魂锁定期内不重新展开轮转。"""

    SLUMBERLAND_LABEL = "梦乡"
    SLUMBERLAND_DURATION = 50.0
    SLUMBERLAND_RETURN_BLOCK = 25.0

    def _slumberland_track(self):
        now = self.session.now()
        active = [
            track for track in self.task.tracks
            if getattr(track, "char_id", "") == self.member.char_id
            and getattr(track, "label", "") == self.SLUMBERLAND_LABEL
            and _track_active(track, now)
        ]
        if not active:
            return None
        return max(
            active,
            key=lambda track: float(getattr(track, "started_at", 0.0)),
        )

    def _slumberland_blocked(self) -> bool:
        track = self._slumberland_track()
        if track is None:
            return False
        started = float(getattr(
            track, "started_at", self.session.now()))
        if (self.member.has_intro
                and self.session.now() - started
                >= self.SLUMBERLAND_RETURN_BLOCK):
            return False
        return True

    def _run_step(self, action: Step) -> bool:
        if action.op != "liberation":
            super()._run_step(action)
            return False
        if not self._skill_ready("liberation"):
            return False
        result = self.task.click_liberation(
            self.member.char_id,
            single_tap=True,
            wait_recovery=True,
        )
        if _confirmed(result):
            self.task.record_linger(
                self.member.char_id,
                label=self.SLUMBERLAND_LABEL,
                mode="state",
                duration=self.SLUMBERLAND_DURATION,
                return_block=self.SLUMBERLAND_RETURN_BLOCK,
                return_ends_state=False,
                confidence="high",
                source=(
                    f"ok-ww Lily.py @ {OKWW_COMMIT}; "
                    "修改：CombatTask 单次 R，记录 50s 梦乡与 25s 回切锁"
                ),
                events=("每3s回血", "后台梦缚停止攻击"),
            )
        elif getattr(result, "clicked", False):
            self.status(
                "莉莉：R 未确认，暂不登记梦乡",
                note=getattr(result, "reason", "") or "not_confirmed",
            )
        return bool(getattr(result, "clicked", False))

    def do_perform(self) -> None:
        if self.char is None or self.state is None:
            self._handoff()
            return
        if not self._hud_visible() and not self._any_core_skill_ready():
            self._handoff()
            return
        if self._slumberland_blocked():
            self.status("莉莉：梦乡中自动留场", note="25s 内不接受普通回切")
            self._handoff()
            return
        for action in self._steps():
            if not self._alive():
                return
            liberation_attempted = self._run_step(action)
            if (action.op == "liberation"
                    and (liberation_attempted
                         or self._slumberland_track() is not None)):
                break
        self._handoff()


class VerinaScript(BaseScript):
    """维里奈：3A → R → E → Q → 重击/跳A；协奏满或超时立刻交棒。"""

    FIELD_TIME = 6.5

    def _should_stop(self, started: float) -> bool:
        state = self.state
        if state is None:
            return True
        return (self._concerto_full()
                or self._field_expired(started, self.FIELD_TIME))

    def do_perform(self) -> None:
        if self.state is None:
            self._handoff()
            return
        started = self.session.now()
        if self._should_stop(started):
            self._handoff()
            return
        self.normal_attack(0.6)
        for operation in (self._cast_lib, self.resonance, self.echo):
            if not self._alive() or self._should_stop(started):
                break
            operation()
        if self._alive() and not self._should_stop(started):
            self.session.sleep(0.8)
            if self._alive() and not self._should_stop(started):
                state = self.state
                forte = _forte_value(state)
                if forte is not None and forte >= 0.98:
                    self._hold_lmb(0.7, until=self._forte_spent)
                self.session.tap("space")
                self.normal_attack(0.5)
        self._handoff()

    def _cast_lib(self) -> bool:
        result = self._cast_liberation(
            single_tap=False,
            wait_recovery=True,
            action="维里奈：R 草木生长",
        )
        return _confirmed(result)


class CarlottaScript(BaseScript):
    """珂莱塔：满回路重击或 R 后尽早交棒，遵循 ok-ww 的速切窗口。

    折枝专属互锁需要额外的敌方/回路画面判据，当前走保守的有界主循环。
    """

    INTRO_TIME = 1.3
    SETUP_HEAVY_TIME = 0.6
    FORTE_HOLD_TIMEOUT = 2.0
    FIELD_TIME = 12.6

    def do_perform(self) -> None:
        if self.state is None:
            self._handoff()
            return
        started = self.session.now()
        if self.member.has_intro:
            self.normal_attack(self.INTRO_TIME)
        if not self._alive():
            return
        if self._field_expired(started, self.FIELD_TIME):
            self._handoff()
            return

        forte = self._forte()
        if forte is not None and forte >= 0.98:
            self.status("珂莱塔：满回路重击")
            self._hold_lmb(
                self.FORTE_HOLD_TIMEOUT,
                until=self._forte_spent,
            )
            self._handoff()
            return

        if self._skill_ready("liberation"):
            result = self._cast_liberation(
                single_tap=False,
                wait_recovery=True,
                action="珂莱塔：R 新浪潮时代",
            )
            if _confirmed(result):
                self.echo()
                self._handoff()
                return

        if self._skill_ready("resonance"):
            if (not self.member.has_intro
                    and (forte is None or forte <= 0.1)):
                self.status("珂莱塔：重击起手")
                self._hold_lmb(self.SETUP_HEAVY_TIME)
            if self.resonance():
                self._handoff()
                return

        if self.echo():
            self._handoff()
            return
        self.normal_attack(0.31)
        self._handoff()


class ChangliScript(BaseScript):
    """长离：四格回路优先重击，三格且有 E 时保 E；R 后接重击再速切。"""

    INTRO_TIME = 0.3
    INTRO_SETTLE = 0.2
    FORTE_SEGMENTS = 4
    FORTE_HOLD_TIMEOUT = 1.2
    FIELD_TIME = 12.9

    def do_perform(self) -> None:
        if self.state is None:
            self._handoff()
            return
        started = self.session.now()
        if self.member.has_intro:
            self.normal_attack(self.INTRO_TIME)
            self.session.sleep(self.INTRO_SETTLE)
        if not self._alive():
            return
        if self._field_expired(started, self.FIELD_TIME):
            self._handoff()
            return

        stacks = self._forte_stacks(self.FORTE_SEGMENTS)
        if stacks is not None and stacks >= self.FORTE_SEGMENTS:
            self.status("长离：满回路焚身以火")
            self._hold_lmb(
                self.FORTE_HOLD_TIMEOUT,
                until=self._forte_spent,
            )
            self._handoff()
            return

        e_ready = self._skill_ready("resonance")
        lib_ready = self._skill_ready("liberation")
        if lib_ready and not (stacks is not None and stacks >= 3 and e_ready):
            result = self._cast_liberation(
                single_tap=False,
                wait_recovery=True,
                action="长离：R 离火照丹心",
            )
            if _confirmed(result):
                self.status("长离：R 接焚身以火")
                self._hold_lmb(
                    self.FORTE_HOLD_TIMEOUT,
                    until=self._forte_spent,
                )
                self._handoff()
                return

        if e_ready and self.resonance():
            self._handoff()
            return
        if self.echo():
            self._handoff()
            return
        self.normal_attack(0.1)
        self._handoff()


class ZhezhiScript(BaseScript):
    """折枝：缺少灵韵/鹤影识别，按 ok-ww 非互锁主循环保守驱动 E 与 R。"""

    INTRO_TIME = 1.5
    E_FOLLOWUP_ATTACK = 0.8
    FIELD_TIME = 7.1

    def do_perform(self) -> None:
        if self.state is None:
            self._handoff()
            return
        started = self.session.now()
        if self.member.has_intro:
            self.normal_attack(self.INTRO_TIME)
        if not self._alive():
            return

        liberation_cast = False
        if (not self._field_expired(started, self.FIELD_TIME)
                and self._skill_ready("liberation")):
            result = self._cast_liberation(
                single_tap=False,
                wait_recovery=True,
                action="折枝：R 虚实境趣",
            )
            liberation_cast = _confirmed(result)
        if not self._alive():
            return

        resonance_cast = False
        if (not self._field_expired(started, self.FIELD_TIME)
                and self._skill_ready("resonance")):
            resonance_cast = self.resonance()
        if not self._alive():
            return

        if resonance_cast:
            self.normal_attack(self.E_FOLLOWUP_ATTACK)
            if not self._alive():
                return
        if self.echo():
            self._handoff()
            return
        if not resonance_cast and not liberation_cast:
            self.normal_attack(0.1)
        self._handoff()


class ShorekeeperScript(BaseScript):
    """守岸人：E/R/Q 核心增益优先；E 不可用时只做一次有界重击兜底。"""

    INTRO_TIME = 1.2
    FALLBACK_HEAVY_TIME = 1.2
    FIELD_TIME = 8.8

    def do_perform(self) -> None:
        if self.state is None:
            self._handoff()
            return
        started = self.session.now()
        if self.member.has_intro:
            self.normal_attack(self.INTRO_TIME)
        if not self._alive():
            return

        if not self._field_expired(started, self.FIELD_TIME):
            self.echo()
        if not self._alive():
            return

        if (not self._field_expired(started, self.FIELD_TIME)
                and self._skill_ready("liberation")):
            self._cast_liberation(
                single_tap=False,
                wait_recovery=True,
                action="守岸人：R 终末回环",
            )
        if not self._alive():
            return

        resonance_cast = False
        if (not self._field_expired(started, self.FIELD_TIME)
                and self._skill_ready("resonance")):
            resonance_cast = self.resonance()
        if (not resonance_cast and self._alive()
                and self._hud_visible() and not self._concerto_full()
                and not self._field_expired(started, self.FIELD_TIME)):
            self.status("守岸人：重击·演绎兜底")
            self._hold_lmb(self.FALLBACK_HEAVY_TIME)
        self._handoff()


class RoverAeroScript(BaseScript):
    """气动漂泊者：失去飞行/弦风息识别后，保守复现 ok-ww 的风形态短轴。"""

    INTRO_AERIAL_TIMES = (0.37, 0.4)
    E_AERIAL_TIME = 0.77
    AERIAL_DROP_TIME = 0.4
    FIELD_TIME = 6.2

    def do_perform(self) -> None:
        if self.state is None:
            self._handoff()
            return
        started = self.session.now()
        if self.member.has_intro:
            for duration in self.INTRO_AERIAL_TIMES:
                self.normal_attack(duration)
                if not self._alive():
                    return

        if not self._field_expired(started, self.FIELD_TIME):
            self.echo()
        if not self._alive():
            return

        if (not self._field_expired(started, self.FIELD_TIME)
                and self._skill_ready("resonance")):
            if self.resonance():
                self.normal_attack(self.E_AERIAL_TIME)
                self._hold_lmb(self.AERIAL_DROP_TIME)
        if not self._alive():
            return

        if (not self._field_expired(started, self.FIELD_TIME)
                and self._skill_ready("liberation")):
            self._cast_liberation(
                single_tap=False,
                wait_recovery=True,
                action="气动漂泊者：R 万象归墟",
            )
        if not self._alive():
            return

        if (not self._field_expired(started, self.FIELD_TIME)
                and self._skill_ready("resonance")):
            self.resonance()
        self._handoff()


class CartethyiaScript(BaseScript):
    """卡提希娅：剑影与大小卡模板未接入，按确认的 R 记录 12s 显化轨。

    当前只把 R 的成功确认当作显化起点，不修改 ``member.form_small``。
    大卡专属终结技依赖 ok-ww 的 ``lib_cartethyia_big`` 模板，当前不做
    无依据猜测；形态结束时由 12s 轨自然回退到小卡流程。
    """

    INTRO_TIME = 1.2
    SMALL_BUILD_TIME = 0.8
    SMALL_POST_R_TIME = 0.8
    BIG_ATTACK_TIME = 1.2
    FORM_DURATION = 12.0
    SMALL_FIELD_TIME = 14.0
    BIG_FIELD_TIME = 6.5

    def _active_form_track(self):
        now = self.session.now()
        for track in self.task.tracks:
            if (getattr(track, "char_id", "") == self.member.char_id
                    and getattr(track, "label", "") == CARTETHYIA_FORM_LABEL
                    and _track_active(track, now)):
                return track
        return None

    def _is_big_form(self) -> bool:
        return (not self.member.form_small
                or self._active_form_track() is not None)

    def do_perform(self) -> None:
        if self.state is None:
            self._handoff()
            return
        started = self.session.now()
        if self._is_big_form():
            self._perform_big(started)
        else:
            self._perform_small(started)
        self._handoff()

    def _perform_small(self, started: float) -> None:
        echo_done = False
        if self.member.has_intro:
            self.normal_attack(self.INTRO_TIME)
        if not self._alive():
            return
        if not self.member.has_intro:
            echo_done = self.echo()
        if not self._alive():
            return
        if self._field_expired(started, self.SMALL_FIELD_TIME):
            return

        self.normal_attack(self.SMALL_BUILD_TIME)
        if not self._alive():
            return
        if self._field_expired(started, self.SMALL_FIELD_TIME):
            return

        if self._skill_ready("resonance"):
            self.resonance()
        if not self._alive():
            return
        if not echo_done and not self._field_expired(
                started, self.SMALL_FIELD_TIME):
            echo_done = self.echo()
        if not self._alive():
            return

        if (self._skill_ready("liberation")
                and not self._field_expired(started, self.SMALL_FIELD_TIME)):
            result = self._cast_liberation(
                single_tap=False,
                wait_recovery=True,
                action="卡提希娅：R 化身芙露德莉斯",
            )
            if _confirmed(result):
                self.task.record_linger(
                    self.member.char_id,
                    label=CARTETHYIA_FORM_LABEL,
                    mode="state",
                    duration=self.FORM_DURATION,
                    return_block=0.0,
                    return_ends_state=False,
                    confidence="medium",
                    source=(
                        f"ok-ww Cartethyia.py @ {OKWW_COMMIT}; "
                        "修改：专属剑影/大小卡模板未实现，"
                        "仅以已确认的 R 记录 12s 显化状态轨，"
                        "不伪造 member.form_small"
                    ),
                    events=("显化持续12s", "大卡终结技待专属识别接入"),
                )
                if not self._alive():
                    return
                if (not self._field_expired(started, self.SMALL_FIELD_TIME)
                        and self._skill_ready("resonance")):
                    self.resonance()
                if not self._field_expired(started, self.SMALL_FIELD_TIME):
                    self.normal_attack(self.SMALL_POST_R_TIME)

    def _perform_big(self, started: float) -> None:
        if not self.member.has_intro:
            self.echo()
        if not self._alive():
            return
        if (not self._field_expired(started, self.BIG_FIELD_TIME)
                and self._skill_ready("resonance")):
            self.resonance()
        if not self._alive():
            return
        if self._field_expired(started, self.BIG_FIELD_TIME):
            return
        self.normal_attack(self.BIG_ATTACK_TIME)
        if not self._alive():
            return
        if (not self._field_expired(started, self.BIG_FIELD_TIME)
                and self._skill_ready("resonance")):
            self.resonance()


class BaizhiScript(BaseScript):
    """白芷：R 留下 10 秒频隙回响，围绕念意完成 E/重击后尽快交棒。"""

    ECHO_LABEL = "频隙回响·后台治疗协攻"
    ECHO_DURATION = 10.0
    FIELD_TIME = 6.5
    INTRO_TIME = 1.2
    BUILD_TIME = 0.5
    HEAVY_TIME = 1.0

    def _should_stop(self, started: float) -> bool:
        return (
            not self._alive()
            or self._concerto_full()
            or self._field_expired(started, self.FIELD_TIME)
        )

    def do_perform(self) -> None:
        if self.state is None:
            self._handoff()
            return
        if not self._hud_visible() and not self._any_core_skill_ready():
            self._handoff()
            return
        started = self.session.now()
        if self._should_stop(started):
            self._handoff()
            return
        if self.member.has_intro:
            self.normal_attack(self.INTRO_TIME)
        if self._should_stop(started):
            self._handoff()
            return

        self.normal_attack(self.BUILD_TIME)
        if self._should_stop(started):
            self._handoff()
            return

        if self._skill_ready("liberation"):
            result = self._cast_liberation(
                single_tap=False,
                wait_recovery=True,
                timeout=4.0,
                action="白芷：R 刹那合弥",
                note="频隙回响切人后继续跟随登场角色",
            )
            if _confirmed(result):
                self.task.record_linger(
                    self.member.char_id,
                    label=self.ECHO_LABEL,
                    mode="entity",
                    duration=self.ECHO_DURATION,
                    return_block=0.0,
                    return_ends_state=False,
                    confidence="high",
                    source=(
                        f"ok-ww Baizhi.py @ {OKWW_COMMIT}; "
                        "修改：R 确认后登记 10s 后台频隙回响；"
                        "结合 roster 数据按念意攒层、E、重击、声骸顺序执行"
                    ),
                    events=("每2.5s回血并协同攻击", "切人后跟随登场角色"),
                )
        if self._should_stop(started):
            self._handoff()
            return

        self.normal_attack(self.BUILD_TIME)
        if self._should_stop(started):
            self._handoff()
            return
        if self._skill_ready("resonance"):
            self.resonance()
        if self._should_stop(started):
            self._handoff()
            return

        self.normal_attack(self.BUILD_TIME)
        if self._should_stop(started):
            self._handoff()
            return
        self.status("白芷：重击消耗念意")
        self._hold_lmb(self.HEAVY_TIME)
        if self._should_stop(started):
            self._handoff()
            return

        if self._skill_ready("echo"):
            self.echo()
        self._handoff()


class MortefiScript(BaseScript):
    """莫特斐：R 提供 10 秒后台协同，随后 E/Q 有界收尾并立即交棒。"""

    BUFF_LABEL = "浮翼狂想·全队后台协同"
    BUFF_DURATION = 10.0
    FIELD_TIME = 5.5
    INTRO_TIME = 0.8
    RESONANCE_TIMEOUT = 2.0
    UNCERTAIN_RESONANCE_SETTLE = 0.8

    def _should_stop(self, started: float) -> bool:
        return (
            not self._alive()
            or self._concerto_full()
            or self._field_expired(started, self.FIELD_TIME)
        )

    def _record_buff(self) -> None:
        self.task.record_linger(
            self.member.char_id,
            label=self.BUFF_LABEL,
            mode="state",
            duration=self.BUFF_DURATION,
            return_block=0.0,
            return_ends_state=False,
            confidence="high",
            source=(
                f"ok-ww Mortefi.py @ {OKWW_COMMIT}; "
                "修改：R 单轮确认后登记 10s 全队后台协同轨，"
                "E 单发观察 2s，未确认时保守等待而不接后续动作"
            ),
            events=("登场角色普攻/重击命中触发加强音",),
        )

    def do_perform(self) -> None:
        if self.state is None:
            self._handoff()
            return
        if not self._hud_visible() and not self._any_core_skill_ready():
            self._handoff()
            return
        started = self.session.now()
        if self._should_stop(started):
            self._handoff()
            return
        if self.member.has_intro:
            self.normal_attack(self.INTRO_TIME)
        if self._should_stop(started):
            self._handoff()
            return

        liberation_result = None
        if self._skill_ready("liberation"):
            liberation_result = self._cast_liberation(
                single_tap=False,
                wait_recovery=True,
                timeout=4.0,
                action="莫特斐：R 暴烈终曲",
                note="浮翼狂想覆盖下一位登场角色",
            )
            if _confirmed(liberation_result):
                self._record_buff()
        if self._should_stop(started):
            self._handoff()
            return

        cast_any = _confirmed(liberation_result)
        resonance_result = None
        if self._skill_ready("resonance"):
            resonance_result = self._single_resonance(
                timeout=self.RESONANCE_TIMEOUT)
            if _binding_lost(resonance_result):
                return
            if (resonance_result is not None
                    and resonance_result.clicked
                    and not _confirmed(resonance_result)):
                self.status(
                    "莫特斐：E 未确认，保守等待",
                    note="不继续接声骸或 R，避免打断可能仍在演出的怒火赋格",
                )
                if self.session.sleep(
                        self.UNCERTAIN_RESONANCE_SETTLE) is False:
                    return
                if not self._alive():
                    return
                self._handoff()
                return
            cast_any = _confirmed(resonance_result) or cast_any
        if self._should_stop(started):
            self._handoff()
            return
        if self._skill_ready("echo"):
            cast_any = self.echo() or cast_any
        if self._should_stop(started):
            self._handoff()
            return

        retry_result = None
        if (not _confirmed(liberation_result)
                and self._skill_ready("liberation")):
            retry_result = self._cast_liberation(
                single_tap=False,
                wait_recovery=True,
                timeout=1.5,
                action="莫特斐：R 有界重试",
            )
            if _confirmed(retry_result):
                self._record_buff()
        if (not cast_any and not _confirmed(retry_result)
                and not self._field_expired(started, self.FIELD_TIME)):
            self.normal_attack(0.5)
        self._handoff()


class XiangliYaoScript(BaseScript):
    """相里要：R 后进入 24 秒洞见窗口；每次回场单发 E 并等待确认。"""

    INSIGHT_LABEL = "洞见·幻方窗口"
    INSIGHT_DURATION = 24.0
    INTRO_TIME = 1.0
    INSIGHT_UNTIL = "xiangli_yao_insight_until"
    RESONANCE_TIMEOUT = 2.0

    def _insight_until(self) -> float | None:
        value = self.member.extra.get(self.INSIGHT_UNTIL)
        try:
            return None if value is None else float(value)
        except (TypeError, ValueError):
            return None

    def _in_insight(self) -> bool:
        until = self._insight_until()
        if until is None:
            return False
        if self.session.now() >= until:
            self.member.extra.pop(self.INSIGHT_UNTIL, None)
            return False
        return True

    def _record_insight(self) -> None:
        now = self.session.now()
        self.member.extra[self.INSIGHT_UNTIL] = (
            now + self.INSIGHT_DURATION)
        self.task.record_linger(
            self.member.char_id,
            label=self.INSIGHT_LABEL,
            mode="state",
            duration=self.INSIGHT_DURATION,
            return_block=0.0,
            return_ends_state=False,
            confidence="medium",
            source=(
                f"ok-ww Xiangliyao.py @ {OKWW_COMMIT}; "
                "修改：将 25s 洞见改为 24s 有界角色状态，"
                "每次回场仅发一次 E，等待状态或动画证据后交棒"
            ),
            events=("E 一相万殊冷却7s", "超算效能/幻方窗口"),
        )

    def _perform_insight(self):
        if self._skill_ready("resonance"):
            return self._single_resonance(timeout=self.RESONANCE_TIMEOUT)
        if self._skill_ready("echo"):
            self.echo()
            return None
        self.normal_attack(0.35)
        return None

    def do_perform(self) -> None:
        if self.state is None:
            self._handoff()
            return
        if not self._hud_visible() and not self._any_core_skill_ready():
            self._handoff()
            return
        if self.member.has_intro:
            self.normal_attack(self.INTRO_TIME)
        if not self._alive():
            return

        if self._in_insight():
            result = self._perform_insight()
            if _binding_lost(result):
                return
            self._handoff()
            return

        liberation_result = None
        if self._skill_ready("liberation"):
            liberation_result = self._cast_liberation(
                single_tap=False,
                wait_recovery=True,
                timeout=4.5,
                action="相里要：R 思维矩阵",
                note="进入 24s 洞见窗口",
            )
            if _confirmed(liberation_result):
                self._record_insight()
                result = self._perform_insight()
                if _binding_lost(result):
                    return
                self._handoff()
                return
        if not self._alive():
            return

        cast_any = _confirmed(liberation_result)
        if self._skill_ready("echo"):
            cast_any = self.echo() or cast_any
        if self._skill_ready("resonance"):
            resonance_result = self._single_resonance(
                timeout=self.RESONANCE_TIMEOUT)
            if _binding_lost(resonance_result):
                return
            cast_any = _confirmed(resonance_result) or cast_any
        if not cast_any:
            self.normal_attack(0.2)
        self._handoff()


class SanhuaScript(BaseScript):
    """散华：复刻 ok-ww 按住普攻期间插 R/E 的短轴，引爆后立即交棒。"""

    FIELD_TIME = 4.5
    R_HOLD_TIME = 0.95
    E_HOLD_TIME = 0.85
    EXPLOSION_WAIT = 0.8
    E_FOLLOWUP = 0.3
    INTRO_TIME = 0.2

    def do_perform(self) -> None:
        if self.state is None:
            self._handoff()
            return
        if not self._hud_visible() and not self._any_core_skill_ready():
            self._handoff()
            return
        started = self.session.now()
        if self.member.has_intro:
            self.normal_attack(self.INTRO_TIME)
        if not self._alive():
            return
        if self._field_expired(started, self.FIELD_TIME):
            self._handoff()
            return

        if not self._key_down("lmb"):
            self._handoff()
            return
        liberation_cast = False
        try:
            if not self._wait_holding("lmb", 0.02):
                return
            hold_started = self.session.now()
            if self._skill_ready("liberation"):
                self.status(
                    "散华：按住普攻中 R 焦瞑冻土",
                    note="ok-ww 和弦节奏，不先松开普攻",
                )
                result = self.task.click_liberation(
                    self.member.char_id,
                    single_tap=False,
                    wait_recovery=True,
                    timeout=2.5,
                )
                liberation_cast = _confirmed(result)
                if not self._hold_valid("lmb"):
                    return
                if liberation_cast and not self._wait_holding("lmb", 0.15):
                    return
                hold_target = self.R_HOLD_TIME
            elif self._skill_ready("resonance"):
                self._key_up("lmb")
                resonance_cast = self.resonance()
                if not self._alive():
                    return
                if not resonance_cast:
                    if self._still_current():
                        self._handoff()
                    return
                if not self._key_down("lmb"):
                    self._handoff()
                    return
                hold_started = self.session.now()
                if not self._wait_holding("lmb", 0.1):
                    return
                hold_target = self.E_HOLD_TIME
            else:
                hold_target = self.E_HOLD_TIME

            remaining = (
                hold_target - (self.session.now() - hold_started))
            if remaining > 0 and not self._wait_holding("lmb", remaining):
                return
        finally:
            self._key_up("lmb")
        if not self._alive():
            return

        self.session.sleep(self.EXPLOSION_WAIT)
        if not self._alive():
            return
        if liberation_cast and self._skill_ready("resonance"):
            self.resonance()
            self.session.sleep(self.E_FOLLOWUP)
        if not self._alive():
            return
        if self._concerto_full() and self._skill_ready("echo"):
            self.echo()
        self._handoff()


class JinhsiScript(BaseScript):
    """今汐：把乘岁凌霄拆成可回场的合轴阶段。

    每个阶段只在技能图标进入冷却或出现明确的 HUD 动画证据后交棒。
    惊龙破空没有普通冷却，只有“逐天取月已确认冷却、四段凌霄后图标
    提前恢复、单发后连续两帧观察到动画”这一证据链完整时才登记一次
    5 秒同奏。
    """

    STAGE_KEY = "jinhsi_stage"
    STAGE_UNTIL_KEY = "jinhsi_stage_until"
    FORTE_STARTED_KEY = "jinhsi_forte_started_at"
    FOUR_ATTACKS_KEY = "jinhsi_four_attacks_done"
    RESONANCE_COOLDOWN_KEY = "jinhsi_resonance_cooldown_seen"

    STAGE_INCARNATION = "incarnation"
    STAGE_FORTE = "forte"
    STAGE_DURATION = 10.0
    FORCE_RETURN_DURATION = 9.0
    FOUR_ATTACKS_TIME = 3.17
    RESONANCE_TIMEOUT = 2.0
    LIBERATION_SPLIT_TIMEOUT = 1.8
    FORTE_READY_WAIT = 0.7
    FREE_INTRO_DURATION = 5.0
    NORMAL_COOLDOWN_SECONDS = 10.0
    FORTE_EARLY_READY_LIMIT = 8.8

    def _now(self) -> float:
        return self.session.now()

    def _stage_remaining(self) -> float | None:
        raw_until = self.member.extra.get(self.STAGE_UNTIL_KEY)
        try:
            until = float(raw_until)
        except (TypeError, ValueError):
            return None
        return max(0.0, until - self._now())

    def _stage(self) -> str:
        raw_stage = self.member.extra.get(self.STAGE_KEY, "")
        stage = str(raw_stage) if raw_stage else ""
        remaining = self._stage_remaining()
        if not stage or remaining is None or remaining <= 0:
            self._clear_stage()
            return ""
        return stage

    def _set_stage(
        self,
        stage: str,
        duration: float,
        *,
        started_at: float | None = None,
    ) -> None:
        now = self._now()
        started = now if started_at is None else started_at
        self.member.extra[self.STAGE_KEY] = stage
        self.member.extra[self.STAGE_UNTIL_KEY] = started + duration
        self.member.extra[self.FOUR_ATTACKS_KEY] = False
        if stage == self.STAGE_FORTE:
            self.member.extra[self.FORTE_STARTED_KEY] = started
            self.member.extra[self.RESONANCE_COOLDOWN_KEY] = True

    def _clear_stage(self) -> None:
        for key in (
            self.STAGE_KEY,
            self.STAGE_UNTIL_KEY,
            self.FORTE_STARTED_KEY,
            self.FOUR_ATTACKS_KEY,
            self.RESONANCE_COOLDOWN_KEY,
        ):
            self.member.extra.pop(key, None)

    def _wait_hud(self, timeout: float = 1.5) -> bool:
        deadline = self._now() + max(0.0, timeout)
        while self._alive():
            state = self.state
            if (state is not None and state.hud_visible
                    and state.input_visible):
                return True
            if self._now() >= deadline:
                return False
            view = self.session.latest()
            if view is None:
                self.session.sleep(0.05)
            else:
                self.session.wait_next(view.revision, 0.08)
        return False

    def _schedule_return(self, *, reason: str, delay: float = 0.0) -> bool:
        scheduler = getattr(self.task, "schedule_force_return", None)
        if not callable(scheduler):
            return False
        duration = self.FORCE_RETURN_DURATION
        remaining = self._stage_remaining()
        if remaining is not None:
            duration = min(duration, max(0.0, remaining - delay))
            if duration <= 0:
                return False
        return bool(scheduler(
            self.member.char_id,
            duration=duration,
            reason=reason,
            delay=delay,
        ))

    def _grant_free_intro(self, source: str) -> bool:
        granter = getattr(self.task, "grant_free_intro", None)
        if not callable(granter):
            return False
        return bool(granter(
            self.member.char_id,
            duration=self.FREE_INTRO_DURATION,
            source=source,
        ))

    @staticmethod
    def _animation_evidence(result: Any) -> bool:
        return bool(
            result is not None
            and getattr(result, "animation_detected", False)
            and int(getattr(result, "animation_frames", 0) or 0) >= 2
        )

    def _perform_intro(self) -> None:
        if self._skill_ready("resonance") and self.resonance():
            self._set_stage(
                self.STAGE_INCARNATION, self.STAGE_DURATION)
            self._schedule_return(reason="乘岁凌霄待续")
            self._handoff()
            return
        if not self._alive() or not self._still_current():
            return
        if self._skill_ready("echo"):
            self.echo()
        self._handoff()

    def _try_split_liberation(self) -> bool:
        if not self._skill_ready("liberation"):
            return False
        result = self._cast_liberation(
            single_tap=True,
            wait_recovery=False,
            timeout=self.LIBERATION_SPLIT_TIMEOUT,
            action="今汐：R 移岁诛邪",
            note="启动后合轴交棒，保留乘岁凌霄回场窗口",
        )
        if _binding_lost(result):
            return True
        if result is None or not result.clicked:
            return False
        if _confirmed(result) or self._animation_evidence(result):
            self.status("今汐：R 已确认，合轴交棒")
            self._schedule_return(reason="乘岁凌霄待续")
            self._handoff()
            return True
        self.status(
            "今汐：R 未确认，保守交棒",
            note="不登记未经确认的强制回场",
        )
        self._handoff()
        return True

    def _try_enter_forte(self) -> bool:
        if not self._skill_ready("resonance"):
            return False
        attempted_at = self._now()
        result = self._single_resonance(timeout=self.RESONANCE_TIMEOUT)
        if _binding_lost(result):
            return True
        if result is None or not result.clicked:
            return False
        if not _confirmed(result):
            self.status(
                "今汐：逐天取月未确认",
                note="不登记凌霄阶段，避免误判后续收尾",
            )
            self._handoff()
            return True
        self._set_stage(
            self.STAGE_FORTE,
            self.STAGE_DURATION,
            started_at=attempted_at,
        )
        self._schedule_return(reason="凌霄普攻待续")
        self._handoff()
        return True

    def _perform_incarnation(self) -> None:
        if not self._wait_hud():
            self._schedule_return(reason="画面未就绪")
            self._handoff()
            return
        if self._try_split_liberation():
            return

        started = self._now()
        while self._alive() and self._still_current():
            if self._try_split_liberation():
                return
            if self._try_enter_forte():
                return
            if self._now() - started >= 1.6:
                break
            if not self.normal_attack(
                    0.35,
                    until=lambda state: (
                        state.skill_ready("liberation")
                        or state.skill_ready("resonance")
                    )):
                return

        if not self._alive() or not self._still_current():
            return
        if self._skill_ready("echo"):
            self.echo()
        if not self._alive() or not self._still_current():
            return
        self._schedule_return(reason="等待逐天取月/解放", delay=0.2)
        self._handoff()

    def _try_finisher(self) -> bool:
        started = self.member.extra.get(self.FORTE_STARTED_KEY)
        try:
            started_at = float(started)
        except (TypeError, ValueError):
            return False
        elapsed = self._now() - started_at
        cooldown_seen = bool(self.member.extra.get(
            self.RESONANCE_COOLDOWN_KEY, False))
        if (not cooldown_seen
                or elapsed >= self.FORTE_EARLY_READY_LIMIT
                or not self._skill_ready("resonance")):
            return False
        result = self._single_resonance(
            timeout=self.RESONANCE_TIMEOUT)
        if _binding_lost(result):
            return True
        if result is None or not result.clicked:
            return False
        if not (_confirmed(result) or self._animation_evidence(result)):
            self.status(
                "今汐：惊龙破空未确认",
                note="不登记同奏，避免伪造免费变奏",
            )
            self._clear_stage()
            self._handoff()
            return True
        if not self._grant_free_intro(
                "jinhsi_forte_single_tap_animation"):
            self.status(
                "今汐：同奏证据已确认但授权失败",
                note="回退到普通交棒",
            )
            self._clear_stage()
            self._handoff()
            return True
        self.status(
            "今汐：惊龙破空确认，5 秒同奏交棒",
            note="同奏入场",
        )
        self._clear_stage()
        self._handoff(free_intro=True)
        return True

    def _perform_forte(self) -> None:
        if not self._wait_hud():
            self._schedule_return(reason="画面未就绪")
            self._handoff()
            return
        if not bool(self.member.extra.get(self.FOUR_ATTACKS_KEY, False)):
            if not self.normal_attack(self.FOUR_ATTACKS_TIME):
                return
            if not self._alive() or not self._still_current():
                return
            self.member.extra[self.FOUR_ATTACKS_KEY] = True
            self.status(
                "今汐：凌霄·普攻四段完成",
                note="等待惊龙破空图标证据",
            )

        if self._skill_ready("echo"):
            self.echo()
            if not self._alive() or not self._still_current():
                return

        if self._try_finisher():
            return

        deadline = self._now() + self.FORTE_READY_WAIT
        while (self._alive() and self._still_current()
               and self._now() < deadline):
            if self._skill_ready("resonance"):
                if self._try_finisher():
                    return
                break
            self.session.sleep(0.05)

        if not self._alive() or not self._still_current():
            return
        raw_started = self.member.extra.get(self.FORTE_STARTED_KEY)
        try:
            elapsed = self._now() - float(raw_started)
        except (TypeError, ValueError):
            elapsed = self.NORMAL_COOLDOWN_SECONDS
        if elapsed < self.FORTE_EARLY_READY_LIMIT:
            self._schedule_return(reason="等待惊龙破空", delay=0.15)
        else:
            self.status(
                "今汐：未取得惊龙破空证据",
                note="按普通交棒处理，不登记同奏",
            )
            self._clear_stage()
        self._handoff()

    def do_perform(self) -> None:
        if self.state is None:
            self._handoff()
            return
        stage = self._stage()
        if stage == self.STAGE_INCARNATION:
            self._perform_incarnation()
            return
        if stage == self.STAGE_FORTE:
            self._perform_forte()
            return
        if (not self._hud_visible()
                and not self._any_core_skill_ready()):
            self._handoff()
            return
        if self.member.has_intro:
            self._perform_intro()
            return
        if self._skill_ready("echo"):
            self.echo()
        self._handoff()


_SCRIPT_CLASSES: dict[str, type[BaseScript]] = {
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


def script_for(task, member: CombatMember) -> BaseScript:
    """按角色 id 返回专属脚本；未覆盖角色走动态数据驱动兜底。"""
    script_class = _SCRIPT_CLASSES.get(member.char_id, GenericScript)
    return script_class(task, member)


def scripted_character_ids() -> tuple[str, ...]:
    """已经接入专属实现（非通用兜底）的角色。"""
    return tuple(_SCRIPT_CLASSES)
