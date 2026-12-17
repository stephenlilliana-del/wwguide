# 自定义轴

本地版不依赖 OKWW，轴功能在 `wwguide/custom_axis.py` 里独立实现。它既可以
给提示模式使用，也可以在显式勾选「自动打出」后按轴执行；默认仍然只是只读
提示。

## 能记录什么

每一步记录：角色（`char_id`）、头像位（`slot`，0~2）、动作
（`attack/heavy/skill/forte/liberation/echo/intro/dodge/jump/wait/switch`）、
按键、持续时间、延迟、重复次数、是否长按、取消/中断方式、可选的判定条件
（`con_full`、`forte_full`、`forte_empty`、`skill_ready`、`lib_ready`、
`echo_ready`），以及动作时间窗（命中开始/结束、可取消、锁定、后摇）。
时间窗和置信度用于判断何时可以安全接下一招或切人；低置信度的数据不会被
当成精确帧数据。

## 三种录入方式

1. **可读文本**：见 `data/user/sample-axis.txt`。一行一步，`角色: 动作
   1.0s key=e confidence=high`，适合直接手改。
2. **JSON**：主窗口「导出 JSON」得到完整版本化数据（`schema_version: 2`），
   也兼容 `schema_version: 1`。
3. **CSV**：可以按 `order,char_id,slot,op,key,label,duration,delay,repeat,
   hold,cancel,condition,note,confidence,hit_start,...` 列在表格里编辑。

## 导入和导出

主窗口的「导入自定义轴」支持 `.txt`、`.axis`、`.json`、`.csv`；「导出 JSON」
和「导出文本」可把当前轴另存。命令行同样可用：

没有现成轴时，轴编排页的「编辑轴」可以直接新建草稿并逐项编辑：角色、动作、
按键、时长、延迟、重复次数、命中开始、可取消、锁定结束、后摇结束、条件、
可信度和备注。编辑器支持新增、上移、下移、
删除和保存当前步骤，也能修改轴名称、循环起点和循环次数；新增、移动、删除
先作用于草稿，只有点「保存当前步骤」才写回当前轴。保存后立即更新提示与显式自动打出使用的轴。对无法直接
写回的社区导入轴，编辑器会另存为本地 JSON，不会破坏原备份。

文本轴的 `duration=1.2` 表示动作持续时间，`delay=0.4` 表示动作前等待；
两者会分别保留，不会互相覆盖。导入后可查看每一步的时间窗和可信度，
再决定是否用于提示或显式开启的自动打出。

### 条件等待

给不发送按键的步骤设置 `condition`，就会在提示和自动打出中使用同一套判据。
例如，完整轴中可以加入一步 `珂莱塔: 等待 1.2s condition=forte_empty`，最多等待 1.2 秒。
步骤只读取指定角色在场时的 HUD，可靠读数达到条件就提前继续；该步骤不会切人。
`forte_empty` 需要连续两帧可靠的空回路读数。遇到读数抖动、HUD 消失、角色不符
或暂停时，重新计算连续帧数。每次重复和每轮循环都独立判定。

暂停期间不计时。运行中如果一直读不到可靠的条件值，到达 `duration` 后继续下一步。
角色没有对应的回路检测器时，`forte_full` 和 `forte_empty` 都会等到超时后继续。
提示模式会显示条件等待超时，自动打出的诊断记录用 `condition_wait` 事件区分
`matched`（提前满足）和 `timeout`（超时继续）。未填写条件的等待与
`delay` 仍使用原有的计时方式。旧版轴文件无需重新导出即可使用。

### 社区排轴站备份

截至 2026-12-17，较成熟的公开排轴站是
[wuwa-rotation.com](https://www.wuwa-rotation.com/)（源码项目
`meteor4321/Wuthering-Waves-Rotation-Planner`）。它用三条角色泳道上的
自由文本块表示轴，支持本地队伍存档、图片导出和 JSON 整站备份；它并没有
公开跨工具的按键/时间窗标准。`wwguide.custom_axis` 现在可以直接导入它的
整站备份 JSON：选择「导入自定义轴」后选该备份，若文件里有多个队伍/轴，
会弹出列表让你选一条。导入会保留块原文；能精确识别的动作标为中等置信度，
不能识别的文本会保留为不发送输入的“等待”占位，并标为低置信度，使用前
请补齐动作、按键和时长。导入器不会改写或上传原备份。

本地版的「导出 JSON」仍是带版本号的单轴格式；多条轴可保存为本地 JSON 合集
（`wwguide-local-axis-bundle`，命令行 `export-batch`）。没有社区工具公开
支持我们的扩展格式，因此不冒充“一键回写网站”；跨站传输请使用对方备份
或把动作序列粘贴到对方编辑器。

```powershell
py -3.15 -m wwguide.custom_axis validate data/user/sample-axis.txt
py -3.15 -m wwguide.custom_axis export data/user/sample-axis.txt out.json
py -3.15 -m wwguide.app --axis data/user/sample-axis.txt
```

## 社区攻略文本

`community_text_to_axis()` 是保守转换器：识别中英文动作词，保留无法识别的
原文到 `metadata.unparsed_lines`，所有推断时长的步骤都标为 `low`。它不会
假装已经从攻略里知道逐帧时间。`wwguide.custom_axis convert` 可以生成待校正
轴：

```powershell
py -3.15 -m wwguide.custom_axis convert guide.txt out.json --char jinhsi
py -3.15 -m wwguide.custom_axis export-batch axis-a.json axis-b.json axes.json
```

目前公开的排轴/伤害工具（例如 Wuthering Tools 的 Rotations 区域）主要用
“可粘贴的动作序列 + 每个动作的伤害明细”表达轴，没有统一的游戏内逐帧
时间窗标准；因此这里采用“动作序列 + 可选时间窗”的超集格式，而不是只存
一串文字。导入其他网站时先转换再核对时长，不要把推断值直接用于自动输入。

## 自动执行的边界

自动轴复用本地会话的前台校验、暂停、松键和输入代次保护；暂停、退出、
切换阵容、失焦、发送失败都会停止当前动作并释放按键。游戏用户协议和账号
风险由用户自行承担，建议先在训练场、只读提示或低风险环境验证。

### 校正导入阵容或取出合集中的一条轴

`list` 会列出轴编号、步数、角色对应的实际头像位，以及本地角色库里找不到的角色。编号和显示的头像位均从 1 开始；JSON 中的 `slot` 仍从 0 开始。

```powershell
python -m wwguide.custom_axis list "社区备份.json"
python -m wwguide.custom_axis validate "社区备份.json" --index 2
python -m wwguide.custom_axis export "社区备份.json" "第二条.csv" --index 2
python -m wwguide.custom_axis remap "社区备份.json" "已校正.json" --index 2 --replace "slot-1=今汐"
```

`remap` 的输入可以是单轴、合集或社区备份。目标角色可填写本地角色 id 或完整中英文名称；多次使用 `--replace` 会同时替换，例如两位角色可互换，不会串改。步骤、物理头像位、时间窗、循环和来源保留；不会给未知动作猜按键。未改的未知角色允许留在草稿中，但不能开始执行。输出必须是尚不存在的新文件，原文件不会被改写。

### 导入前预检（只读）

同时检查多份单轴、合集或社区备份，不必打开游戏，也不会改写输入、生成输出文件或尝试替你选择动作：

```powershell
python -m wwguide.custom_axis preflight "社区备份.json" "自己的合集.json" "待检查.csv"
python -m wwguide.custom_axis preflight "自己的合集.json" --json
```

- **离线条件通过**：文件、角色 ID 和输入动作通过静态检查，不代表已验证游戏内效果。
- **建议校正**：输出会指出具体占位、无按键或时序未核对的步骤，可继续用编辑器或 `remap` 校正。
- **不可执行**：包括角色无匹配、没有输入动作，以及无限循环区只有等待。先修正后再使用。
- **文件或成员有问题**：报告原成员编号或社区备份位置；即使前面有坏成员，也继续报告后面的成员和文件。本地合集的正常导入仍要求每个成员有效，预检不会把坏成员从文件里删掉。社区备份可导入的成员编号沿用 `list`，另附原队伍和轴的位置。

批量退出码：全部通过为 0，仅需建议校正为 1，有阻塞、损坏或被跳过成员为 2。JSON 中的头像位、步骤和来源位置均从 1 开始。

### 批量校正整份合集并复验

先用 `preflight` 查看成员号，只读预览计划（不写文件），确认后再加 `--output`：

```powershell
python -m wwguide.custom_axis preflight "原始合集.json"
python -m wwguide.custom_axis remap-batch "原始合集.json" --replace "2:slot-1=今汐" --replace "5:旧ID=散华"
python -m wwguide.custom_axis remap-batch "原始合集.json" --replace "2:slot-1=今汐" --replace "5:旧ID=散华" --output "已校正合集.json"
python -m wwguide.custom_axis preflight "已校正合集.json"
```

成员号从 1 开始，与预检报告中的编号一致；可在同一次调用中指定同一成员的多个旧 ID。换角色只替换队伍与步骤里的角色 ID，不移动头像位或改动作、循环和时序。预览和另存后都会列出每条轴的校正结果及仍需复核的问题；加 `--json` 可看结构化结果。未选的轴原样保留，即使它仍需要校正。

如果某个已选成员仍有未知角色、映射冲突或角色名有歧义，整次操作报错、不写出部分结果。含被跳过成员的社区备份也不能批量另存，以免漏掉内容。输出是新的本地 JSON 合集（不是社区网站备份），不能与原路径相同，也不覆盖现有文件。角色改过后，请重新核对原轴的动作适用性和时序。

### 交接或分享前比较两条轴

```powershell
python -m wwguide.custom_axis compare "原始合集.json" "已校正合集.json" --index 2 --against-index 2
python -m wwguide.custom_axis compare "已校正轴.json" "交换用.csv" --json
```

按规范化数据比较，不受 JSON 缩进、字段顺序或等价格式影响。多成员文件要分别指定两侧的成员号，避免默认挑第一条。报告列出变化的头像位、共同步骤的相对顺序、增删步骤，以及按键、等待、时长、时间窗、条件、循环、来源和附加字段。新增/移除按稳定步骤 ID 判定；更换 ID 会被视作先删后增。名称或已有的来源 ID 有差异时打印核对提示，不推测作者意图。

对照是只读操作。退出码：0 表示语义一致、无来源文件跳过提示；1 表示有差异或来源文件带有跳过提示；2 表示文件、格式或成员号有问题。普通报告会缩短过长的字段显示，`--json` 输出完整值，并明确区分“缺失”和 `null`。槽位和步骤位置在报告中从 1 开始；逐字段里的原始 `slot` 和 `loop_from` 值仍从 0 开始。
