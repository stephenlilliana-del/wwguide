"""轴规划器。

思路（规则 + 枚举打分，不是黑盒）：
1. 枚举 2~3 人队伍的全部上场顺序；主输出带 double_intro 时额外枚举
   "同一轮吃两次变奏"的顺序；
2. 每个顺序展开成"副输出/辅助先铺垫 → 延奏 → 主输出爆发"的闭环；
3. 按"主输出爆发吃到多少增益覆盖"+"单位时间伤害"+"延奏是否浪费"打分；
4. 取最高分，并给出人能看懂的理由。

核心规则来自鸣潮的机制：协奏值满后切人触发延奏（给下一位增益），
下一位入场触发变奏。所以轴的质量主要看：增益是否覆盖主输出的爆发段。

延奏语义（见 roster.loader.OUTRO_SCOPES）：
- next_only：切人即掉 —— 增益窗口在"被增益的角色切走"时截断；
- on_field / team：不随切人消失 —— 按延奏时长原样保留。
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass

from wwguide.engine.timeline import (ActionWindow, preserved_damage,
                                     resolve_action_window, timeline_for)
from wwguide.planner.rotation import (ActionTimeline, OrderEstimate, PlanStep, StepKind,
                                      TeamPlan, char_field_time)
from wwguide.roster.loader import (CONCERTO_MAX, Character, Roster, Step,
                                   estimate_concerto)

# 评分权重
W_BUFF_COVER = 100.0   # 主输出爆发被增益覆盖的比例
W_DAMAGE = 40.0        # 单位时间伤害
W_WASTE = -25.0        # 延奏增益被浪费的比例
W_SHORT_BUFF = -15.0   # 增益比主输出爆发还短

SWITCH_KEYS = ("1", "2", "3")
SWITCH_DURATION = 0.3
MAX_TEAM = 3            # 游戏最多 3 人上场
MAX_SEGMENTS = 5        # 一轮最多 5 段（双人/三人轮切轴的实际长度）

# 协奏垫刀：缺口多少点 → 补几段普攻（每段约 4.5 点、0.4 秒）
PAD_HIT_CONCERTO = 4.5
PAD_HIT_TIME = 0.4
CONCERTO_FULL = 0.95


@dataclass
class _Segment:
    """一轮里的一个角色段落。"""

    char: Character
    steps: list[Step]
    burst: bool = False      # 是不是主输出的完整爆发段（打分看这一段）
    short: bool = False      # 是不是"第一次入场"的短轴（不要求把协奏打满）


@dataclass
class _Occ:
    """闭环里的一次入场（稳态下）：这一段打完协奏到多少、要不要垫刀、切人有没有延奏。"""

    seg: _Segment
    steps: list[Step]        # 这一次入场实际要打的动作（没有变奏技时去掉入场那一步）
    after: float             # 这一段打完（垫刀前）的协奏比例
    pad: bool                # 切人前要不要垫一段普攻
    full: bool               # 切人时有没有延奏/变奏


@dataclass
class _Candidate:
    order: tuple[str, ...]
    plan: TeamPlan
    score: float
    reasons: list[str]
    note: str = ""


def _pick_main(chars: list[Character]) -> Character:
    """选主输出：role 优先，其次看整轮伤害权重与站场时长。"""
    def key(char: Character) -> tuple:
        is_main = 1 if char.is_main_dps() else 0
        damage = sum(step.damage for step in char.rotation)
        return (is_main, damage, char.field_time)
    return max(chars, key=key)


def _pad_step(after: float) -> Step | None:
    """这套轴（加上带进来的协奏）打不满时，补一段"普攻垫到协奏满"。"""
    if after >= CONCERTO_FULL:
        return None
    missing = (1.0 - after) * CONCERTO_MAX
    hits = max(1, int(round(missing / PAD_HIT_CONCERTO)))
    return Step(
        op="attack",
        label="普攻垫到协奏满",
        key="lmb",
        duration=round(hits * PAD_HIT_TIME, 1),
        count=hits,
        until="con_full",
        optional=True,
        note=f"按这套轴协奏约 {after * 100:.0f}%，补普攻到满再切人",
    )


def _segment_gain(steps: list[Step]) -> float:
    """这一段回复的协奏比例（0~1）。"""
    return min(1.0, estimate_concerto(steps) / CONCERTO_MAX)


def _entry_steps(seg: _Segment, intro: bool) -> list[Step]:
    """这一次入场实际要打的动作。

    变奏技只在「协奏满时切人」才触发；协奏没满就切进来时这一步不会发生，
    所以既不能排进轴里，也不能算进这一段的协奏回复。
    """
    if intro:
        return seg.steps
    return [action for action in seg.steps if action.op != "intro"]


def _has_free_trigger(seg: _Segment, steps: list[Step]) -> bool:
    """这一段有没有放过【同奏】的触发动作（解放或回路动作）。"""
    return (seg.char.free_outro and bool(steps)
            and steps[-1].op in ("liberation", "forte"))


def _action_effective_time(char_id: str, action: Step, *,
                           exit_mode: str = "normal") -> float:
    """动作在当前轴位置上实际占用的安全时长。"""
    timeline = timeline_for(char_id, action)
    window = resolve_action_window(action.duration, timeline)
    return getattr(window, exit_mode)


def _step_exit_mode(index: int, total: int, *, multi: bool,
                    padded: bool) -> str:
    """多段轴末步直接切人；单通末步则循环接回本角色首步。"""
    if index < total - 1 or (multi and padded):
        return "chain"
    return "switch" if multi else "chain"


def _effective_step_times(
        seg: _Segment, steps: list[Step], *, multi: bool, padded: bool
) -> list[tuple[Step, float, ActionWindow, str, ActionTimeline | None]]:
    timed: list[tuple[
        Step, float, ActionWindow, str, ActionTimeline | None]] = []
    total = len(steps)
    for index, action in enumerate(steps):
        mode = _step_exit_mode(index, total, multi=multi, padded=padded)
        timeline = timeline_for(seg.char.id, action)
        window = resolve_action_window(action.duration, timeline)
        timed.append((action, getattr(window, mode), window, mode, timeline))
    return timed


def _segment_time(seg: _Segment, steps: list[Step], *,
                  multi: bool = False, padded: bool = False) -> float:
    if not steps:
        return 0.0
    total = sum(duration for _action, duration, _window, _mode, _timeline
                in _effective_step_times(
                    seg, steps, multi=multi, padded=padded))
    return total if total > 0 else char_field_time(seg.char, steps)


def _trigger_time(steps: list[Step], char_id: str | None = None, *,
                  multi: bool = False, padded: bool = False) -> float:
    """触发动作在段内的时刻（【同奏】是放动作那一刻拿到的）。"""
    offset = 0.0
    last = 0.0
    total = len(steps)
    for index, action in enumerate(steps):
        if action.op in ("liberation", "forte"):
            last = offset
        if char_id is None:
            duration = action.duration
        else:
            duration = _action_effective_time(
                char_id,
                action,
                exit_mode=_step_exit_mode(
                    index, total, multi=multi, padded=padded),
            )
        offset += duration
    return last


def _simulate(segments: list[_Segment], team: list[Character],
              allow_free: bool = True) -> tuple[list[list[_Occ]], int]:
    """把闭环空跑到稳态，返回稳态下每一轮的入场序列和稳态是几轮一循环。

    协奏条跨入场保留（后台角色各自留着自己的条）；离场触发延奏会把条清空，
    没满就留着下次入场接着攒。垫刀也算在时间轴里——排出来的轴每轮都垫，
    稳态就得按"每轮都垫"算，否则垫刀时长会算短。
    【同奏】每 free_outro_cd 秒只能拿一次，且用它触发延奏时**不消耗协奏条**
    （页面：协奏已满且有同奏时只消耗同奏效果）。
    返回的 period 是 1 或 2；8 轮内没收敛返回 0（调用方取最后一轮）。
    """
    state = {c.id: 0.0 for c in team}
    ready_at = {c.id: float("-inf") for c in team}
    now = 0.0
    prev_full = False      # 上一段切人时有没有延奏/变奏（决定这一段有没有变奏技）
    rounds: list[tuple[tuple, list[_Occ]]] = []

    for _ in range(8):
        snapshot = (tuple(sorted(state.items())),
                    tuple(sorted((cid, round(ready_at[cid] - now, 3))
                                 for cid in state)))
        occs: list[_Occ] = []
        for seg in segments:
            cid = seg.char.id
            steps = _entry_steps(seg, prev_full)
            after = min(1.0, state[cid] + _segment_gain(steps))
            multi = len(segments) > 1
            free = (allow_free and _has_free_trigger(seg, steps)
                    and now + _trigger_time(
                        steps, cid, multi=multi) >= ready_at[cid])
            handoff = (seg.char.handoff_after_liberation
                       and bool(steps) and steps[-1].op == "liberation")
            pad = (multi and not seg.short and not free and not handoff
                   and after < CONCERTO_FULL)
            full = free or pad or after >= CONCERTO_FULL
            if free:
                cast = now + _trigger_time(
                    steps, cid, multi=multi, padded=pad)
                ready_at[cid] = cast + seg.char.free_outro_cd
                state[cid] = after            # 同奏不消耗协奏条
            else:
                state[cid] = 0.0 if full else after
            occs.append(_Occ(seg, steps, after, pad, full))
            now += _segment_time(
                seg, steps, multi=multi, padded=pad)
            if pad:
                step = _pad_step(after)
                if step is not None:
                    now += _action_effective_time(
                        cid, step, exit_mode="switch")
            if multi:
                now += SWITCH_DURATION
            # 只有真的切人时，上一段的延奏/变奏才决定这一段有没有变奏技
            prev_full = full and multi
        rounds.append((snapshot, occs))

    for period in (1, 2):
        if len(rounds) < 2 * period:
            continue
        if (rounds[-1][0] == rounds[-1 - period][0]
                and rounds[-2][0] == rounds[-2 - period][0]):
            return [occs for _snap, occs in rounds[-period:]], period
    return [rounds[-1][1]], 0


def _same_actions(first: list[_Occ], second: list[_Occ]) -> bool:
    """两轮按的东西是不是完全一样（垫不垫、垫多久、切人有没有延奏）。"""
    if len(first) != len(second):
        return False
    for a, b in zip(first, second):
        if (a.pad, a.full) != (b.pad, b.full):
            return False
        pad_a = _pad_step(a.after) if a.pad else None
        pad_b = _pad_step(b.after) if b.pad else None
        if (pad_a.duration if pad_a else 0.0) != (pad_b.duration if pad_b else 0.0):
            return False
    return True


def _steady_occs(segments: list[_Segment],
                 team: list[Character]) -> tuple[list[_Occ], str]:
    """稳态下每次入场怎么打；同奏有冷却、稳态是两轮交替时带上说明。"""
    cd_char = next((seg.char for seg in segments if seg.char.free_outro_cd > 0), None)
    rounds, period = _simulate(segments, team)
    if len(segments) == 1:
        # 单通：没有切人，同奏和垫刀都用不上，永远只排一轮
        return rounds[0], ""
    if cd_char is None or period == 1:
        return rounds[-1], ""
    if period == 2 and _same_actions(rounds[0], rounds[1]):
        return rounds[0], (
            f"{cd_char.display} 的【同奏】有 {cd_char.free_outro_cd:.0f}s 冷却，"
            "比一轮循环长：每两轮只有一轮能用同奏，另一轮靠协奏打满；"
            "两轮按键完全一样，所以轴仍按一轮排")
    if period == 2:
        return rounds[0] + rounds[1], (
            f"{cd_char.display} 的【同奏】有 {cd_char.free_outro_cd:.0f}s 冷却，"
            "比一轮循环长：这条轴按两轮一循环排（一轮用同奏，一轮靠协奏打满）")
    rounds, _period = _simulate(segments, team, allow_free=False)
    return rounds[-1], (
        f"{cd_char.display} 的【同奏】有 {cd_char.free_outro_cd:.0f}s 冷却，"
        "两轮循环都转不回来：按「没有同奏」排，切人前垫到协奏满")


def _build_cycle(segments: list[_Segment], team: list[Character],
                 slots: list[int] | None = None,
                 occs: list[_Occ] | None = None) -> TeamPlan:
    """把一串段落展开成一个闭环。

    每个段落后面跟一次切人，最后一段切回第一段，
    这样循环播放时轴是完整的（不会漏掉"切回"这一步）。
    切人键按**队伍站位**（HUD 第几个头像）算，不是按上场顺序算。
    只有一个角色（单通）时不插切人，也不要求把协奏打满。
    occs 是稳态下每次入场怎么打（协奏、垫刀、同奏）；不给就现算。
    """
    team_ids = [c.id for c in team]
    slot_of = {cid: (slots[i] if slots and i < len(slots) else i)
               for i, cid in enumerate(team_ids)}
    plan = TeamPlan(team=team_ids, slots=[slot_of[cid] for cid in team_ids])
    if occs is None:
        occs, _note = _steady_occs(segments, team)
    elapsed = 0.0
    seg_times: list[tuple[float, float]] = []
    segment_damages: list[float] = []
    pending: list[tuple[str, float, float, str, int]] = []
    padded = 0.0
    single = len(occs) == 1

    for position, occ in enumerate(occs):
        seg = occ.seg
        char = seg.char
        nxt = occs[(position + 1) % len(occs)].seg
        seg_start = elapsed
        has_pad = occ.pad and not single
        actions = [
            action for action in occ.steps
            if not (single and action.op == "intro")
        ]
        timed_actions = _effective_step_times(
            seg, actions, multi=not single, padded=has_pad)

        added = 0.0
        effective_damage = 0.0
        raw_damage = 0.0
        for action, duration, window, mode, timeline in timed_actions:
            plan.steps.append(PlanStep(
                kind=StepKind.ACTION,
                char_id=char.id,
                action=action,
                label=action.label,
                note=action.note,
                duration=duration,
                timeline=timeline,
            ))
            added += duration
            raw_damage += action.damage
            effective_damage += preserved_damage(
                action.damage,
                exit_time=duration,
                timeline=timeline,
                switching=mode == "switch",
            )
        if raw_damage <= 0:
            effective_damage = 0.1
        elapsed += added

        if single:
            # 单通：没有切人，协奏不用打满，也没有延奏
            seg_times.append((seg_start, elapsed))
            segment_damages.append(effective_damage)
            continue

        if has_pad:
            pad = _pad_step(occ.after)
            if pad is not None:
                pad_time = _action_effective_time(
                    char.id, pad, exit_mode="switch")
                pad_timeline = timeline_for(char.id, pad)
                padded += pad_time
                plan.steps.append(PlanStep(
                    kind=StepKind.ACTION,
                    char_id=char.id,
                    action=pad,
                    label=pad.label,
                    note=pad.note,
                    duration=pad_time,
                    timeline=pad_timeline,
                ))
                elapsed += pad_time
                effective_damage += preserved_damage(
                    pad.damage,
                    exit_time=pad_time,
                    timeline=pad_timeline,
                    switching=True,
                )

        seg_times.append((seg_start, elapsed))
        segment_damages.append(effective_damage)

        buff_time = char.outro_buff_time
        if buff_time > 0 and occ.full:
            window_start = elapsed + SWITCH_DURATION
            pending.append((char.id, window_start, window_start + buff_time,
                            char.outro_scope, (position + 1) % len(occs)))

        plan.steps.append(PlanStep(
            kind=StepKind.SWITCH,
            char_id=char.id,
            to_char_id=nxt.char.id,
            switch_key=SWITCH_KEYS[slot_of[nxt.char.id]],
            label=f"切到 {nxt.char.display}",
            duration=SWITCH_DURATION,
            intro=occ.full,
            outro=buff_time > 0 and occ.full,
        ))
        elapsed += SWITCH_DURATION

    plan.cycle_time = elapsed
    plan._padded = padded                                  # type: ignore[attr-defined]
    # 延奏窗口：next_only 的增益在"被增益的角色切走"时就没了
    buffs: list[tuple[str, float, float]] = []
    for owner, start, end, scope, index in pending:
        if scope == "next_only":
            limit = seg_times[index][1]
            if index == 0:          # 跨到下一轮
                limit += elapsed
            end = min(end, limit)
        if end > start:
            buffs.append((owner, start, end))

    burst = next((t for t, o in zip(seg_times, occs) if o.seg.burst), None)
    plan._buffs = buffs                                  # type: ignore[attr-defined]
    plan._burst = burst or (0.0, 0.0)                    # type: ignore[attr-defined]
    plan._seg_times = list(seg_times)                    # type: ignore[attr-defined]
    plan._segments = [(o.seg.char.id, o.seg.burst, damage)
                      for o, damage in zip(occs, segment_damages)]
    return plan


def _score(plan: TeamPlan, main: Character,
           chars: list[Character]) -> tuple[float, list[str]]:
    """稳态评分。

    轴是循环播放的，排在主输出后面的队友延奏要到下一轮才生效。
    所以把循环展开两轮，评估第二轮里主输出爆发段的增益覆盖——
    那才是长期打下来的真实情况。只看一轮会严重低估"辅助排在主输出之后"
    的顺序。
    """
    reasons: list[str] = []
    by_id = {c.id: c for c in chars}

    cycle = plan.cycle_time
    burst_start, burst_end = getattr(plan, "_burst", (0.0, 0.0))
    main_len = max(0.0, burst_end - burst_start)
    main_lo = cycle + burst_start
    main_hi = main_lo + main_len

    buffs: list[tuple[str, float, float]] = []
    for offset in (0.0, cycle):
        for buff_id, start, end in getattr(plan, "_buffs", []):
            buffs.append((buff_id, start + offset, end + offset))

    total_buff_time = sum(b[2] - b[1] for b in buffs)

    # 覆盖：增益并集盖住主输出爆发段的多少（并集，不重复计数）
    intervals = []
    for _id, start, end in buffs:
        lo, hi = max(start, main_lo), min(end, main_hi)
        if hi > lo:
            intervals.append((lo, hi))
    intervals.sort()
    merged: list[list[float]] = []
    for lo, hi in intervals:
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    covered = sum(hi - lo for lo, hi in merged)
    cover_ratio = min(1.0, covered / main_len) if main_len > 0 else 0.0

    # 浪费：增益落在主输出所有段落（双变奏轴里第一次入场也算用上了）之外的时间
    seg_times = getattr(plan, "_seg_times", [])
    segments = getattr(plan, "_segments", [])
    main_windows = [(offset + seg_times[i][0], offset + seg_times[i][1])
                    for offset in (0.0, cycle)
                    for i, (cid, _burst, _d) in enumerate(segments)
                    if cid == main.id and i < len(seg_times)]
    wasted = 0.0
    for _id, start, end in buffs:
        used = 0.0
        for lo, hi in main_windows:
            used += max(0.0, min(end, hi) - max(start, lo))
        wasted += (end - start) - used
    waste_ratio = (wasted / total_buff_time) if total_buff_time > 0 else 0.0

    # 单位时间伤害：各段伤害权重之和 / 循环时长
    damage_sum = 0.0
    for _char_id, _burst, damage in getattr(plan, "_segments", []):
        damage_sum += damage
    dps_ratio = damage_sum / plan.cycle_time if plan.cycle_time > 0 else 0.0

    score = (W_BUFF_COVER * cover_ratio
             + W_DAMAGE * dps_ratio
             + W_WASTE * waste_ratio)

    seen_short: set[str] = set()
    for buff_id, start, end in buffs:
        if (end - start) < main_len * 0.6 and buff_id not in seen_short:
            # 只罚"本来想给主输出爆发、却盖不住"的延奏；别的角色的增益不算
            if min(end, main_hi) <= max(start, main_lo):
                continue
            seen_short.add(buff_id)
            score += W_SHORT_BUFF
            reasons.append(
                f"{by_id[buff_id].display} 的延奏只有 {end - start:.0f}s，"
                f"盖不住 {main.display} 的 {main_len:.1f}s 爆发")

    if cover_ratio >= 0.8:
        reasons.append(f"{main.display} 的爆发有 {cover_ratio * 100:.0f}% 吃到增益")
    else:
        reasons.append(f"{main.display} 的爆发只有 {cover_ratio * 100:.0f}% 吃到增益")
    if waste_ratio > 0.3:
        reasons.append(f"约 {waste_ratio * 100:.0f}% 的延奏增益被浪费")
    reasons.append(f"循环约 {plan.cycle_time:.1f}s")

    # 同分时的决胜：让主输出的爆发段尽量晚入场，吃到的增益最新鲜
    segments = getattr(plan, "_segments", [])
    burst_pos = max((i for i, (cid, burst, _d) in enumerate(segments)
                     if cid == main.id and burst), default=0)
    score += 0.5 * burst_pos / max(1, len(segments) - 1)
    return score, reasons


def _segments_for(seq: list[Character], main: Character) -> list[_Segment]:
    """把上场顺序变成段落。

    同一个角色在一轮里出现两次时（有 rotation_first 的话）第一次用短轴、
    第二次用完整轴；主输出的最后一次入场才是"爆发段"（打分看这一段）。
    """
    counts: dict[str, int] = {}
    for char in seq:
        counts[char.id] = counts.get(char.id, 0) + 1

    segments: list[_Segment] = []
    seen: set[str] = set()
    for char in seq:
        first_visit = char.id not in seen
        seen.add(char.id)
        use_short = (first_visit and counts[char.id] >= 2
                     and char.rotation_first is not None)
        segments.append(_Segment(
            char,
            char.rotation_first if use_short else char.rotation,  # type: ignore[arg-type]
            burst=False,
            short=use_short,
        ))
    # 主输出的最后一次入场 = 爆发段
    for segment in reversed(segments):
        if segment.char.id == main.id:
            segment.burst = True
            break
    return segments


def _double_orders(others: list[Character], main: Character) -> list[list[Character]]:
    """主输出一轮吃两次变奏的上场顺序。

    结构：队友全部先上（顺序任意）→ 主输出第一次入场 → 1~n-1 个队友 → 主输出第二次入场。
    相邻两段不能是同一个角色，循环衔接处也一样。
    """
    orders: list[list[Character]] = []
    for pre in itertools.permutations(others):
        for size in range(1, len(others) + 1):
            for mid in itertools.permutations(others, size):
                seq = list(pre) + [main] + list(mid) + [main]
                if len(seq) > MAX_SEGMENTS:
                    continue
                if any(seq[i].id == seq[i + 1].id for i in range(len(seq) - 1)):
                    continue
                if seq[0].id == seq[-1].id:
                    continue
                orders.append(seq)
    return orders


def _slots_problem(slots: list[int], team_ids: list[str]) -> str | None:
    """头像位不合法时返回一句说明；合法返回 None。

    头像位决定切人按哪个数字键：越界会让切人键取不到，重复会让两个角色
    共用一个键，所以宁可报错也不要猜。超过 MAX_TEAM 的部分会被截掉，
    只校验真正用上的那几个。
    """
    if len(slots) != len(team_ids):
        return (f"头像位数量（{len(slots)}）与队伍人数（{len(team_ids)}）"
                "不一致，无法排轴")
    for slot in slots:
        if not isinstance(slot, int) or not 0 <= slot < MAX_TEAM:
            return (f"头像位 {slot} 超出范围（HUD 只有 1~{MAX_TEAM} 号位），"
                    "无法排轴")
    used = slots[:MAX_TEAM]
    if len(set(used)) != len(used):
        return f"头像位重复（{used}）：两个角色会抢同一个切人键，无法排轴"
    return None


def plan_team(team_ids: list[str], roster: Roster,
              slots: list[int] | None = None) -> TeamPlan:
    """为一支队伍生成最优轴。

    人数任意：1 人（单通）就是一个人打完自己的轴、不切人；2~3 人正常轮切。
    slots 是每个角色在 HUD 上的头像位（0 起），默认按队伍顺序排 0/1/2。
    """
    chars = [roster.get(cid) for cid in team_ids]
    missing = [cid for cid, c in zip(team_ids, chars) if c is None]
    if missing:
        plan = TeamPlan(team=list(team_ids))
        plan.warnings.append(f"角色库缺少：{', '.join(missing)}，无法排轴")
        return plan
    chars = [c for c in chars if c is not None]
    if not chars:
        plan = TeamPlan(team=[])
        plan.warnings.append("队伍为空，无法排轴")
        return plan
    duplicated = [cid for i, cid in enumerate(team_ids) if cid in team_ids[:i]]
    if duplicated:
        plan = TeamPlan(team=list(team_ids))
        plan.warnings.append(
            f"队伍里有重复角色：{', '.join(duplicated)}，无法排轴")
        return plan
    if slots is not None:
        problem = _slots_problem(slots, team_ids)
        if problem:
            plan = TeamPlan(team=list(team_ids), slots=list(slots))
            plan.warnings.append(problem)
            return plan
    slot_list = list(slots) if slots else list(range(len(chars)))
    if len(chars) > MAX_TEAM:
        dropped = [c.id for c in chars[MAX_TEAM:]]
        chars = chars[:MAX_TEAM]
        slot_list = slot_list[:MAX_TEAM]
        extra_warning = (f"游戏最多 {MAX_TEAM} 人上场，"
                         f"已按前 {MAX_TEAM} 人排轴（去掉 {', '.join(dropped)}）")
    else:
        extra_warning = ""

    main = _pick_main(chars)
    candidates: list[_Candidate] = []

    def add(segments: list[_Segment]) -> None:
        occs, note = _steady_occs(segments, chars)
        plan = _build_cycle(segments, chars, slot_list, occs=occs)
        score, reasons = _score(plan, main, chars)
        candidates.append(_Candidate(tuple(s.char.id for s in segments),
                                     plan, score, reasons, note))

    if len(chars) == 1:
        # 单通：没有队友可切，双变奏也无从谈起
        add(_segments_for(list(chars), main))
    elif main.double_intro:
        # 角色数据标了 double_intro 就按"一轮吃两次变奏"排：这是角色机制决定的
        # （椿的含苞爆发、珂莱塔配桃祈、卡提希娅），不该为了分数退回单次入场。
        for seq in _double_orders([c for c in chars if c.id != main.id], main):
            add(_segments_for(seq, main))
    else:
        for order in itertools.permutations(chars):
            add(_segments_for(list(order), main))

    if not candidates:
        plan = TeamPlan(team=[c.id for c in chars], slots=slot_list)
        plan.warnings.append(
            f"{main.display} 标了 double_intro，但这支队伍排不出两次入场的顺序")
        return plan

    ranked = sorted(candidates, key=lambda c: -c.score)
    best = ranked[0]
    best.plan.estimates = tuple(OrderEstimate(
        c.order, c.plan.cycle_time, c.score, tuple(c.reasons)) for c in ranked)
    best.plan.score = best.score
    # 闭环本身就是一个完整循环，从头开始播（不跳过任何角色的段落）
    best.plan.loop_from = 0
    if extra_warning:
        best.plan.warnings.append(extra_warning)
    if best.note:
        best.plan.warnings.append(best.note)
    pad_total = getattr(best.plan, "_padded", 0.0)
    if pad_total >= 2.0:
        best.plan.warnings.append(
            f"轴里有「普攻垫到协奏满」（整轮约 {pad_total:.1f}s）：延奏会把协奏条清空，"
            "所以稳态下每轮入场基本从 0 开始；这一步识别到协奏环读满就跳，"
            "时长只是超时兜底")
    if main.double_intro and sum(1 for cid, _b, _d in getattr(best.plan, "_segments", [])
                                if cid == main.id) >= 2:
        best.plan.warnings.append(
            f"{main.display} 的轴按「一轮吃两次变奏」排（第一次用短轴）")
    low = [char.display for char in chars if char.confidence == "low"]
    if low:
        best.plan.warnings.append(
            f"{'、'.join(low)} 的数据可信度是 low（轴或数值多为估计），"
            "练之前先和攻略对一遍")

    for cand in ranked[1:3]:
        if cand.score > best.score - 12:
            order = "→".join(roster.display_name(cid) for cid in cand.order)
            best.plan.warnings.append(
                f"备选顺序 {order} 得分接近"
                f"（{cand.score:.1f} vs {best.score:.1f}）")
    return best.plan


def explain(plan: TeamPlan, roster: Roster) -> str:
    """把轴和理由写成人能读的文本。"""
    lines = [f"阵容：{' / '.join(roster.display_name(c) for c in plan.team)}"]
    if plan.estimates:
        lines.append("排轴估算（仅用于同队顺序比较，不代表实测伤害）")
        for item in plan.estimates:
            order = " → ".join(roster.display_name(cid) for cid in item.order)
            lines.append(f"  {item.score:.1f} 分   {item.time:.1f}s   {order}")
        lines.extend(f"  {reason}" for reason in plan.estimates[0].reasons)
    if plan.warnings:
        lines.append("")
        for warning in plan.warnings:
            lines.append(f"⚠ {warning}")
    lines.append("")
    lines.append(plan.to_text(roster))
    lines.append("")
    lines.append(f"循环时长约 {plan.cycle_time:.1f}s，评分 {plan.score:.1f}")
    return "\n".join(lines)
