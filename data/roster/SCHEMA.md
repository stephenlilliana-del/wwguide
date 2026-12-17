# 角色数据规范 (roster schema)

每个角色一个文件：`data/roster/<id>.json`（UTF-8，缩进 2 空格）。
`id` 用小写英文，全局唯一，例如 `jinhsi`、`changli`、`shorekeeper`。

## 顶层字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 小写英文唯一标识，与文件名一致 |
| `name_cn` | 是 | 中文名，如 `今汐` |
| `name_en` | 是 | 英文名，如 `Jinhsi` |
| `element` | 是 | `spectro` 衍射 / `electric` 导电 / `fire` 热熔 / `ice` 冷凝 / `wind` 气动 / `havoc` 湮灭 |
| `role` | 是 | `main_dps` 主输出 / `sub_dps` 副输出 / `healer` 治疗辅助 / `support` 辅助·功能位（盾辅、聚怪、专用拐） |
| `confidence` | 是 | `high` / `medium` / `low`，对整份数据可靠性的自评 |
| `sources` | 是 | 参考链接数组（wiki / 官方 / 攻略），至少 1 条 |
| `skills` | 是 | 技能说明，见下 |
| `rotation` | 是 | 上场后的标准操作序列，见下 |
| `field_time` | 是 | 打完一套 `rotation` 的估计总时长（秒，含动画） |
| `concerto_per_rotation` | 是 | 打完一套 `rotation` 后协奏值大约充到多少（0.0~1.0） |
| `double_intro` | 否 | `true` 表示这个角色一轮要吃两次变奏（椿、珂莱塔配桃祈、卡提希娅）；必须同时给 `rotation_first` |
| `rotation_first` | 否 | `double_intro` 时第一次入场用的短轴（结构同 `rotation`） |
| `free_outro` | 否 | `true` 表示这个角色**放过【同奏】触发动作（解放或回路动作）后切人不要求协奏打满**也能触发延奏/变奏（今汐【同奏】由惊龙破空触发）。规划器遇到这种段落不会插「普攻垫到协奏满」；用同奏触发延奏时协奏条不清空 |
| `free_outro_cd` | 否 | 同奏隔多少秒才能再拿一次（今汐 25）；`0` 或不写表示不限次数。冷却比一轮循环长时，规划器按「两轮一循环」排（一轮用同奏、一轮靠协奏打满）；两轮都转不回来就按「没有同奏」排并垫刀。必须和 `free_outro: true` 一起写 |
| `handoff_after_liberation` | 否 | `true` 表示末步解放会产生可留场状态，解放确认后立刻切人，不再插「普攻垫到协奏满」（夏空、莉莉）。只影响 R 后流程，不代表自动获得延奏 |
| `notes` | 否 | 补充说明（命座影响、操作要点、常见误区） |
| `chain_notes` | 否 | 关键命座对轴的影响，字符串数组 |

## `skills`

```json
"skills": {
  "resonance": {"name": "共鸣技能名", "cd": 12, "desc": "一句话"},
  "forte":     {"name": "共鸣回路名", "desc": "回路怎么攒、怎么消耗"},
  "liberation":{"name": "共鸣解放名", "cd": 25, "animation": 2.0, "desc": "一句话"},
  "intro":     {"name": "变奏技名", "desc": "入场时怎么触发、效果"},
  "outro":     {"name": "延奏名", "buff_time": 20, "scope": "next_only", "desc": "给下一位角色的增益"}
}
```

- `cd` / `animation`：**只作记录，不参与排轴和推进判定**——技能能不能放靠图标识别，
  解放动画期间 HUD 消失靠画面判断。页面没给冷却就填 `0`，不算错。
- `liberation.animation`：解放动画时长（秒），动画期间 HUD 会消失。
- `outro.buff_time`：延奏增益持续秒数；没有延奏增益则填 `0`。
- `outro.scope`：延奏语义，决定增益在"被增益的角色切走"时还在不在：

| 值 | 含义 | 例子 |
|---|---|---|
| `next_only`（默认） | 切人即掉 | 散华、灯灯、莫特斐、鉴心、桃祈、丹瑾、秋水 |
| `on_field` | 绑"登场角色"，不随切人消失 | 卡提希娅、夏空、菲比、白芷 |
| `team` | 全队，不随切人消失 | 维里奈、漂泊者·气动 |

不写 `scope` 时按 `next_only`（保守：宁可少算增益）。规划器对 `next_only` 的增益
会在被增益角色切走时截断窗口，对 `on_field` / `team` 按 `buff_time` 原样保留。

## `rotation`

按顺序执行的动作数组。**只写“上场后要按什么”**，不要写切人（切人由规划器插入）。

每个动作：

| 字段 | 必填 | 说明 |
|---|---|---|
| `op` | 是 | `attack` 普攻 / `heavy` 重击(按住) / `skill` 共鸣技能 / `forte` 回路动作 / `liberation` 共鸣解放 / `echo` 声骸 / `intro` 变奏技 / `dodge` 闪避 / `jump` 跳跃 / `wait` 垫刀等待 |
| `label` | 是 | 界面上显示的短文本，如 `E 技能`、`按住左键 重击`、`R 解放` |
| `key` | 是 | `lmb` 左键 / `lmb_hold` 按住左键 / `rmb` 右键 / `e` / `q` / `r` / `space` / `shift` / `none` |
| `duration` | 是 | 该动作占用的估计秒数（含后摇） |
| `until` | 否 | 结束条件：`forte_full` / `forte_empty` / `con_full` / `skill_ready` / `lib_ready` / `echo_ready`；写了就以识别到该状态为准，`duration` 作为超时 |
| `count` | 否 | 连续次数（普攻段数等），默认 1 |
| `damage` | 否 | 该动作在整轮输出中的相对占比 0.0~1.0，用于规划器给增益加权；整轮大致和为 1 |
| `concerto` | 否 | 这一步回复的协奏点数（页面实测值优先）；不写就按 `op` 估（见下） |
| `optional` | 否 | `true` 表示可跳过（没识别到就用普攻垫） |
| `note` | 否 | 一句话提示，显示在提示条第二行 |

`op: intro`（变奏技）**只在「协奏满时切人」才会触发**。规划器按前一段切人时
有没有延奏/变奏，决定这一段入场的变奏技排不排进轴里：没触发时这一步会被去掉，
它的 `concerto` / `damage` / `duration` 也不计入。所以变奏技要写在 `rotation`
的第一步，但不需要（也不应该）自己判断这次入场会不会触发。

## 协奏经济（`concerto` 与 `concerto_per_rotation`）

协奏上限 100 点。`rotation` 里每一步的回复量优先写页面实测值（wuthering.gg 中文页
技能详情里的"回复协奏能量"），没写时按 `op` 取默认值：

| op | 默认回复 | 依据 |
|---|---|---|
| `attack` / `heavy` | 4.5 × `count` | 整套普攻（5 段）约 20~25 点 [CONFIRMED] |
| `liberation` | 20 | [CONFIRMED] |
| `intro` | 10 | [CONFIRMED] |
| `jump` | 1 | 空中攻击 [CONFIRMED] |
| `echo` | 0 | 倾向不回 [DISPUTED] |
| `dodge` | 0 | 普通闪避取消后摇不回复；**极限闪避 +10** 要显式写 `concerto: 10` |
| `skill` / `forte` | 10 | 页面没给时的估计值，有实测值就写进 `concerto` |

- 规划器按 `rotation` 各步实际估算（`Character.estimated_concerto`），这套轴打不满时
  会在切人前插一步"普攻垫到协奏满"（`until: con_full`）。
- `concerto_per_rotation` 是声明值，`tools/check_roster.py` 会把它和估算值对比，
  差超过 0.2 就警告。
- **回路类协奏**（例：椿「每消耗 10 点【红椿·蕊】回复 4 点协奏能量」）：页面通常不给
  每个动作消耗多少，只知道"一管多少点、打完这一管回多少"。这种情况把整管的回路协奏
  记在**打完这一管的那一步**（`until: forte_empty`）的 `concerto` 里，其余动作仍按基础
  值算，并在 `notes` 里写明是按整管记的——不要按段数硬拆出一个页面没给的数。

## 完整示例

```json
{
  "id": "jinhsi",
  "name_cn": "今汐",
  "name_en": "Jinhsi",
  "element": "spectro",
  "role": "main_dps",
  "confidence": "high",
  "sources": ["https://wutheringwaves.fandom.com/wiki/Jinhsi"],
  "skills": {
    "resonance": {"name": "流光夕影", "cd": 12, "desc": "位移并造成衍射伤害"},
    "forte": {"name": "神霓飞芒", "desc": "普攻与技能积攒回路，满后重击释放"},
    "liberation": {"name": "移岁诛邪", "cd": 25, "animation": 2.0, "desc": "大范围爆发"},
    "intro": {"name": "破竹", "desc": "入场时自动触发"},
    "outro": {"name": "神霓飞芒", "buff_time": 0, "desc": "无延奏增益"}
  },
  "rotation": [
    {"op": "skill", "label": "E 技能", "key": "e", "duration": 0.6, "damage": 0.1},
    {"op": "attack", "label": "普攻", "key": "lmb", "count": 4, "duration": 1.4, "damage": 0.1},
    {"op": "liberation", "label": "R 解放", "key": "r", "duration": 2.0, "damage": 0.5},
    {"op": "forte", "label": "按住左键 重击", "key": "lmb_hold", "duration": 1.5, "until": "forte_empty", "damage": 0.3}
  ],
  "field_time": 5.5,
  "concerto_per_rotation": 1.0,
  "notes": "解放动画期间 HUD 消失，提示器会暂停判定。"
}
```

## 写数据时的原则

1. **不确定就标 `confidence: low`**，并在 `notes` 里写明哪里不确定。宁可少写，不要编造。
2. `duration` 用“正常手速 + 60FPS”的估计值，精确到 0.1 秒即可。
3. 只写通用轴（0 命、无专武）。命座差异写进 `chain_notes`。
4. `damage` 是相对权重，不需要真实数值。
5. 如果某角色有多种打法（爆发轴 / 持续轴），主 `rotation` 写最常用的，另一种写进 `rotation_alt`（同结构，可选）。
   `rotation_alt` **只存档、不参与排轴**：规划器只用 `rotation`（和 `rotation_first`）。
