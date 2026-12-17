"""角色级输入策略（方向 A 的角色策略层，也是以后转向方向 B 的接入口）。

默认策略按步骤语义推导输入模式：
- 切人 / 技能 / 声骸 / 解放：每 0.1s 重发，直到画面确认（图标进 CD / 头像切换）
- 普攻 / 垫刀：在动作窗口内每 0.1s 连点
- lmb_hold / 文案明确写“长按/按住”的 E/Q/R：按住到动作窗口结束
- 跳/闪避 / 文案明确写“短按”的动作：短按，多段按窗口铺开

以后要给某个角色写 ok-ww 风格专属脚本，可以：
1. 注册一个 CharacterPolicy 子类覆盖 pattern_for()（改这个角色的输入形状），或
2. 在 AutoPlayer 里按角色 id 接专属执行器（完整 do_perform 逻辑）。
"""

from __future__ import annotations

from dataclasses import dataclass

from wwguide.planner.rotation import PlanStep, StepKind

TAP_HOLD = 0.015
RETRY_INTERVAL = 0.1
CLICK_INTERVAL = 0.1
SKILL_RETRY_TIMEOUT = 2.0      # 对齐 ok-ww：按了技能 2s 还亮着就不再补按
SWITCH_SPAM_TIMEOUT = 5.0
FORTE_TAP_WINDOW = 0.35        # 回路/强化 E 只关开头重发一小段，避免多充能技能多按
UNTIL_HOLD_MIN_WINDOW = 2.0


def _label_has_hold_semantics(label: str | None) -> bool:
    text = label or ""
    return any(word in text for word in ("长按", "按住"))


def _label_has_tap_semantics(label: str | None) -> bool:
    text = label or ""
    return any(word in text for word in ("短按", "点按"))


def _action_key(action) -> str:
    key = (action.key or "").strip().lower()
    return "lmb" if key == "lmb_hold" else key


def _tap_pattern(key: str, action) -> InputPattern:
    if not key or key == "none":
        return InputPattern()
    count = max(1, int(action.count or 1))
    if count > 1:
        duration = max(action.duration,
                       (count - 1) * CLICK_INTERVAL + 0.05)
        interval = max(CLICK_INTERVAL, duration / count)
        return InputPattern("taps", key, duration, interval, count)
    return InputPattern("tap", key)


@dataclass(frozen=True)
class InputPattern:
    """一次步骤输入的形状。"""

    kind: str = "none"          # none / stream / hold / tap / taps
    key: str = ""
    duration: float = 0.0
    interval: float = CLICK_INTERVAL
    count: int = 1
    land: bool = False          # 按不出来时穿插左键下落攻击落地（滞空开大）


class CharacterPolicy:
    """默认通用策略；按角色 id 注册子类即可覆盖。"""

    def confirm_without_hud(self, step: PlanStep, elapsed: float) -> bool:
        """标准技能栏消失时是否可确认该动作已经成功施放。"""
        return False

    def can_early_switch(self, step: PlanStep, state, char,
                         next_step: PlanStep | None = None) -> bool:
        """协奏已满时是否提前收手去切人（覆盖全部角色定位）。

        - 治疗/辅助：协奏满就能走，不让队友空等；
        - 副输出且带延奏增益：只在当前动作已经是该角色段落的最后一步（下一步就切人）
          时才因协奏满提前结束它的后摇，避免跳过后续声骸/解放等关键动作；
        - 主输出 / 无延奏增益的副输出：默认打完自己的动作；
        个别角色可用注册的专属策略覆盖（如散华可随时切）。
        """
        if char is None:
            return False
        role = getattr(char, "role", "")
        if role in ("healer", "support"):
            pass
        elif role == "sub_dps" and getattr(char, "outro_buff_time", 0.0) > 0:
            if not (next_step is not None and next_step.kind is StepKind.SWITCH):
                return False
        else:
            return False
        return (state.concerto_confidence >= 0.5 and state.concerto >= 0.98)

    def can_cancel_tail(self, step: PlanStep, next_step: PlanStep | None) -> bool:
        """普攻后摇能否被下一步取消（合轴尾取消）。"""
        if step.kind is not StepKind.ACTION or step.action is None:
            return False
        action = step.action
        if action.op != "attack" or action.key != "lmb" or action.until:
            return False
        if next_step is None:
            return False
        if next_step.kind is StepKind.SWITCH:
            return True
        if (next_step.kind is StepKind.ACTION and next_step.action
                and next_step.char_id == step.char_id
                and next_step.action.key in ("e", "q", "r", "space", "shift")):
            return True   # 普攻后摇用技能/声骸/解放/跳跃/闪避取消
        return False

    def duration_override(self, step: PlanStep, next_step: PlanStep | None,
                          char=None) -> float | None:
        """覆盖步骤的估算时长；返回 None 表示用动作自带时长。

        治疗/辅助默认用短窗口（入场/普攻/跳跃都偏快，伤害不是重点）；
        输出角色保留动作数据里的估算时长，只靠通用的入场接技能缩短和合轴尾取消。
        """
        if char is None or getattr(char, "role", "") not in ("healer", "support"):
            return None
        if step.kind is not StepKind.ACTION or step.action is None:
            return None
        action = step.action
        if action.op == "intro":
            return min(action.duration, 0.45)
        if action.op == "attack" and action.key == "lmb" and not action.until:
            return min(action.duration, 0.55)
        if action.op == "jump":
            return min(action.duration, 0.25)
        return None

    def pattern_for(self, step: PlanStep) -> InputPattern:
        if step.kind is StepKind.SWITCH:
            key = (step.switch_key or "").strip().lower()
            if not key:
                return InputPattern()
            return InputPattern("stream", key, SWITCH_SPAM_TIMEOUT,
                                RETRY_INTERVAL)

        if step.kind is not StepKind.ACTION or step.action is None:
            return InputPattern()
        action = step.action
        key = (action.key or "").strip().lower()
        if key in ("", "none"):
            if action.op == "intro" and action.duration > 0:
                # 入场动画期间一直连点左键（ok-ww wait_intro 的做法）：取消落地/预输入下一招；
                # 若入场后接技能被教练提前放行，token 改变会自然提前停止
                return InputPattern("stream", "lmb",
                                    max(0.2, action.duration), CLICK_INTERVAL)
            return InputPattern()

        if key == "lmb_hold":
            duration = max(action.duration, 0.1)
            if action.until:
                # 按住等回路条读空这类条件由教练判定：按住时长给够
                # （教练推进下一步时 token 变了会自动松开；超时兜底同教练超时）
                duration = max(action.duration * 3, action.duration + 2.0)
            return InputPattern("hold", "lmb", duration)

        if key in ("lmb", "rmb"):
            count = max(1, int(action.count or 1))
            if action.until == "con_full":
                duration = max(action.duration * 3, action.duration + 2.0)
            elif action.until:
                # 例如 普攻键 死告（until forte_empty）：按到这一步结束
                duration = max(action.duration, 0.1)
            else:
                duration = max(action.duration, 0.1)
                if count > 1:
                    duration = max(duration,
                                   (count - 1) * CLICK_INTERVAL + 0.05)
            if (not action.until
                    and _label_has_tap_semantics(action.label)):
                return _tap_pattern(key, action)
            return InputPattern("stream", key, duration, CLICK_INTERVAL)

        if action.op in ("skill", "echo", "liberation"):
            if _label_has_hold_semantics(action.label):
                duration = max(action.duration, 0.1)
                if action.until:
                    duration = max(duration * 3,
                                   duration + UNTIL_HOLD_MIN_WINDOW)
                return InputPattern("hold", key, duration)
            if _label_has_tap_semantics(action.label):
                return _tap_pattern(key, action)
            duration = SKILL_RETRY_TIMEOUT
            if max(1, int(action.count or 1)) > 1:
                duration = max(duration, action.duration)
            return InputPattern("stream", key, duration, RETRY_INTERVAL,
                                land=(action.op == "liberation"))

        if action.op == "forte" and key in ("e", "q", "r"):
            if _label_has_hold_semantics(action.label):
                duration = max(action.duration, 0.1)
                if action.until:
                    duration = max(duration * 3,
                                   duration + UNTIL_HOLD_MIN_WINDOW)
                return InputPattern("hold", key, duration)
            if _label_has_tap_semantics(action.label):
                return _tap_pattern(key, action)
            # 回路/强化 E/Q/R 图标不一定会进冷却（教练按时长推进）：
            # 单次只在开头重发一小段（对齐 ok-ww 的 flick_resonance），
            # 多段按次数均匀铺开，避免多充能技能被连点多按掉
            taps = max(1, int(action.count or 1))
            if taps > 1:
                interval = max(CLICK_INTERVAL, action.duration / taps)
                return InputPattern("taps", key, action.duration, interval, taps)
            duration = min(max(action.duration, 0.15), FORTE_TAP_WINDOW)
            return InputPattern("stream", key, duration, RETRY_INTERVAL)

        taps = max(1, int(action.count or 1))
        if taps == 1:
            return InputPattern("tap", key)
        interval = max(CLICK_INTERVAL, action.duration / taps)
        return InputPattern("taps", key, action.duration, interval, taps)


class VerinaPolicy(CharacterPolicy):
    """维里奈：参考 ok-ww 的节奏（入场/普攻/空中攻击都按短窗口处理）。"""

    def duration_override(self, step: PlanStep, next_step: PlanStep | None,
                          char=None) -> float | None:
        if step.kind is not StepKind.ACTION or step.action is None:
            return None
        action = step.action
        if action.op == "intro":
            return min(action.duration, 0.45)
        if action.op == "attack" and action.key == "lmb" and not action.until:
            return min(action.duration, 0.55)
        if action.op == "jump":
            return min(action.duration, 0.25)
        return None


class SanhuaPolicy(CharacterPolicy):
    """散华：副输出/普攻拐，协奏满了就可以走，不把纯伤害的第二次引爆打完。"""

    def can_early_switch(self, step: PlanStep, state, char,
                         next_step: PlanStep | None = None) -> bool:
        return state.concerto_confidence >= 0.5 and state.concerto >= 0.98


class JinhsiPolicy(CharacterPolicy):
    """今汐：惊龙破空（E, forte）图标不进冷却、靠时长推进，只在开头重发一小段，
    避免动画结束后多按出一次 E。"""

    def pattern_for(self, step: PlanStep) -> InputPattern:
        if (step.kind is StepKind.ACTION and step.action is not None
                and step.action.op == "forte"
                and (step.action.key or "").lower() == "e"
                and step.action.until):
            return InputPattern("stream", "e",
                                min(max(step.action.duration, 0.15),
                                    FORTE_TAP_WINDOW),
                                RETRY_INTERVAL)
        return super().pattern_for(step)


class CiacconaPolicy(CharacterPolicy):
    """夏空：演绎期间再次按 R 会提前收尾，因此解放只能单发。"""

    def pattern_for(self, step: PlanStep) -> InputPattern:
        if (step.kind is StepKind.ACTION and step.action is not None
                and step.action.op == "liberation"):
            return InputPattern("tap", "r")
        return super().pattern_for(step)

    def confirm_without_hud(self, step: PlanStep, elapsed: float) -> bool:
        return (step.kind is StepKind.ACTION and step.action is not None
                and step.action.op == "liberation"
                and elapsed >= max(0.35, min(step.action.duration, 0.8)))


class LilyPolicy(CiacconaPolicy):
    """莉莉：梦乡期间再次短按 R 会提前退出，同样只能单发。"""


class ChixiaPolicy(CharacterPolicy):
    """炽霞：咔咔压制要长按扫射，轰轰要单次短按退出扫射。"""

    def pattern_for(self, step: PlanStep) -> InputPattern:
        if step.kind is StepKind.ACTION and step.action is not None:
            action = step.action
            label = action.label or ""
            key = _action_key(action)
            if "咔咔压制" in label:
                duration = max(action.duration, 0.1)
                if action.until:
                    duration = max(duration * 3,
                                   duration + UNTIL_HOLD_MIN_WINDOW)
                return InputPattern("hold", key, duration)
            if "轰轰" in label:
                return _tap_pattern(key, action)
        return super().pattern_for(step)


class XiangliYaoPolicy(CharacterPolicy):
    """相里要：解裂重构是短按派生普攻；万方法则仍按短窗口防误触多充能。"""

    def pattern_for(self, step: PlanStep) -> InputPattern:
        if step.kind is StepKind.ACTION and step.action is not None:
            action = step.action
            label = action.label or ""
            if "解裂重构" in label:
                return _tap_pattern(_action_key(action), action)
        return super().pattern_for(step)


class ZhezhiPolicy(CharacterPolicy):
    """折枝：重击·构形由单次短按普攻触发。"""

    def pattern_for(self, step: PlanStep) -> InputPattern:
        if (step.kind is StepKind.ACTION and step.action is not None
                and "构形" in (step.action.label or "")):
            action = step.action
            return _tap_pattern(_action_key(action), action)
        return super().pattern_for(step)


DEFAULT_POLICY = CharacterPolicy()
POLICY_REGISTRY: dict[str, CharacterPolicy] = {
    "verina": VerinaPolicy(),
    "sanhua": SanhuaPolicy(),
    "jinhsi": JinhsiPolicy(),
    "chixia": ChixiaPolicy(),
    "xiangli-yao": XiangliYaoPolicy(),
    "zhezhi": ZhezhiPolicy(),
    "ciaccona": CiacconaPolicy(),
    "lily": LilyPolicy(),
}


def register_policy(char_id: str, policy: CharacterPolicy) -> None:
    """按角色 id 注册专属策略（方向 B 的接入口）。"""
    POLICY_REGISTRY[char_id] = policy


def policy_for(char_id: str | None) -> CharacterPolicy:
    return POLICY_REGISTRY.get(char_id or "", DEFAULT_POLICY)
