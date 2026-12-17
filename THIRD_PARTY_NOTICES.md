# 第三方来源与许可声明

## 本项目许可

本项目以 **GNU Affero General Public License v3.0 or later**
（`AGPL-3.0-or-later`）发布，完整条款见仓库根目录的 `LICENSE`。

Copyright (C) 2026 stephenlilliana-del

## ok-ww 来源说明

本项目的部分战斗策略、角色脚本、画面识别和输入节奏参考或改编自
[ok-oldking/ok-wuthering-waves](https://github.com/ok-oldking/ok-wuthering-waves)
（以下简称 ok-ww）。

- 参考提交：`08372e155899d36f15736d9c04c30dee042df454`
- 提交日期：2026-12-15
- 上游根许可证：`LICENSE.txt`，内容为 GNU Affero General Public License
  Version 3, 19 November 2007 的完整文本
- 上游元数据作者：`ok-oldking <firedcto@gmail.com>`
- 本地改编与重新标定日期：2026-12-16

上游根许可证明确以 AGPL-3.0 授权。上游 `setup.py` 中仍保留
`License :: OSI Approved :: MIT License` 这一陈旧且与根许可证冲突的分类器；
该元数据不改变上游以根 `LICENSE.txt` 授权的结论。

### 拷贝、参考与改编范围

以下文件包含对 ok-ww 思路、规则或实现细节的参考与改编，均已按本项目的数据结构、
识别方式和运行流程重写，并补充了本地功能：

- `wwguide/combat/core.py`
  - 参考 ok-ww 战斗层的动态切人策略、冻结时钟、治疗角色提前收手、无变奏支援链限制、
    buff 剩余时间选择及 `BaseChar` 字段语义。
  - 本地重写为纯 dataclass 离线模型，新增 `LingerTrack` 后台留场轨、回切锁，
    以及夏空演绎、卡提希娅大小卡回场等约束；并新增限时强制回场、一次性免费变奏授权、
    冷却/后台轨阻挡原因与成功后 consume/clear 语义。
- `wwguide/combat/scripts.py`
  - `CiacconaScript` 改编自上游 `src/char/Ciaccona.py`，包括入场普攻、声骸、跳 A、
    E、回路重击、解放和属性回场限制等行为。
  - `LilyScript` 改编自上游 `src/char/Lily.py`，包括梦乡持续时间、普通回切限制和
    解放后立即切走等规则。
  - `VerinaScript` 改编自上游 `src/char/Verina.py`，包括技能顺序、协奏满或超时收手
    等规则。
  - `BaizhiScript` 改编自上游 `src/char/Baizhi.py`，并按本地角色数据补入念意攒层、
    R 后 10 秒频隙回响留场轨与协奏满提前收手。
  - `MortefiScript` 改编自上游 `src/char/Mortefi.py`，R 确认后登记 10 秒全队后台
    协同轨，E 改为单发、最多观察 2 秒并区分发送与视觉确认，未确认时保守等待后收手；
    若 E/Q 补满能量则允许一次有界 R 重试。
  - `XiangliYaoScript` 改编自上游 `src/char/Xiangliyao.py`，把 R 后洞见窗口保存为
    有界的跨入场状态，每次回场只发一次 E，并在最多 2 秒内等待冷却或动画证据后交棒。
  - `SanhuaScript` 改编自上游 `src/char/Sanhua.py`，保留按住普攻期间插入 R/E 的
    和弦节奏，按住输入绑定会话代次，暂停或失焦强制松键后不再继续后续动作。
  - `JinhsiScript` 参考上游 `src/char/Jinhsi.py` 的乘岁凌霄分阶段思路，本地改写为
    有界合轴脚本：确认技能冷却或动画后才登记强制回场；惊龙破空缺少普通冷却，只有
    逐天取月冷却、四段凌霄后图标恢复和单发后连续两帧动画证据链完整时才授予 5 秒同奏，未确认时
    不会照抄上游未赋值的 `has_free_intro` 空状态。
  - 本地改为简化状态读取、`ScriptedBattleSession` 与后台轨登记，并新增数据驱动的
    `GenericScript` 兜底。
- `wwguide/vision/character.py`
  - 珂莱塔回路框参考上游 `src/char/Carlotta.py` 的坐标并按本地画面重新归一化、
    标定范围和阈值。
  - 长离颜色与分段识别参考上游 `src/char/Changli.py`，并用真实测试帧重新标定。
  - 夏空回路框参考上游 `src/char/Ciaccona.py` 并重新标定阈值。
  - 椿回路识别参考上游 `src/char/Camellya.py` 的判据思路，本地重写为比例条识别。
- `wwguide/engine/policy.py`、`wwguide/auto_input.py`
  - 输入节奏参考上游的技能补按超时、入场连点、`flick_resonance`、短窗口处理及
    固定间隔连点等做法。
  - 本地抽象为 `CharacterPolicy`、`InputPattern` 和通用 `AutoPlayer`，未直接复制
    上游输入框架。
- `wwguide/combat/session.py`、`wwguide/combat/task.py`
  - 截帧共享、等待画面同步，以及角色脚本与任务交互方式参考 ok-ww 架构。
  - 新增串行和弦原语、截帧到发键延迟快照以及动作级事件汇总，便于区分视觉、决策和
    输入阶段耗时。
  - 本地重写为独立线程、`ScriptedBattleSession` 和 `CombatTask`，未引入
    ok-script 或 `BaseChar` 框架。

`data/roster/ciaccona.json` 与 `data/roster/lily.json` 的数据来源标注为
wuthering.gg 和 Prydwen；其中的角色行为说明参考了 ok-ww 的对应角色脚本，
但 JSON 数据并非直接拷贝自 ok-ww。

## 无担保与商标说明

本项目与 ok-ww 均按“现状”提供，不附带任何明示或暗示的担保；完整免责条款见
`LICENSE`。本项目与库洛游戏（Kuro Games）及 ok-ww 的维护者均无关联，
相关游戏名称、角色名称和商标归其各自权利人所有。
