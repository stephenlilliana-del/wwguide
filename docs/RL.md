# 本地战斗强化学习

`wwguide.rl` 是本地版独立的战斗智能实验闭环，不依赖 OKWW。默认只提示和
只读采集；实时策略控制必须由用户显式开启，并复用自动打出的前台校验、
暂停、松键和输入代次保护。

1. `wwguide.rl.sim.CombatEnv`：确定性、可重复的轻量战斗仿真器。
2. `wwguide.rl.ppo`：纯 PyTorch 的小型 PPO（Actor-Critic）。
3. `wwguide.rl.features`：把本地 `GameState` 编码成 21 维实时观测，并把
   状态、动作、奖励写入 JSONL。
4. `wwguide.rl.bridge`：从提示轴或本地脚本状态提取动作标签，只读记录样本。
5. `wwguide.rl.live`：从真实录制离线训练 21 维 Actor-Critic（行为克隆）。
6. `wwguide.rl.control`：显式加载实时模型后在后台按策略执行，和角色脚本
   互斥；低置信度、不可靠画面、失焦或暂停时不会发键。

自动战斗本身也有两条项目自有的执行器：`wwguide.combat.local_axis.LocalAxisRunner`
只消费本地自定义轴，`wwguide.combat.local_plan.LocalPlanRunner` 只消费本地排轴；
两者都复用同一个前台校验、暂停、松键和输入代次保护，不导入旧角色脚本。实时策略
仍优先于本地计划，旧脚本仅是没有本地轴/计划时的历史兼容路径。

## 运行

```powershell
py -3.15 -m wwguide.rl train --episodes 120 --rollout-steps 256 --output models/combat_ppo.pt
py -3.15 -m wwguide.rl evaluate models/combat_ppo.pt --episodes 20
```

本机当前 PyTorch 是 CPU 版；CPU 也能训练小型网络。若以后安装 CUDA 版，
可用 `--device cuda`。仿真器只建模冷却、能量、协奏、切人、Boss 预警和
奖励，不代表逐帧游戏物理，训练结果需要真实画面数据校准后再评估。

PPO 的采样、旧策略概率和更新阶段使用同一份动作 mask；冷却、能量不足或
切人冷却中的动作会被明确屏蔽，避免采样分布和优化分布不一致。模型加载
使用 `weights_only=True` 并校验格式，不加载任意 Python 对象。

## 实时数据

`TransitionRecorder.record_state()` 接受本地 `GameState`，`CombatTransitionBridge`
可以记录本地会话状态和动作。奖励目前由调用者提供（例如命中、伤害、通关、
无效输入、超时），不会从攻略文字自动猜测。

主窗口勾选「只读采集对局数据」或在命令行加
`--rl-record data/rl/live-recording.jsonl` 即可采集。记录包含 21 维观测、
动作、由可见状态变化产生的保守塑形奖励和元数据；不会发送按键。提示模式
采集当前轴的下一步，脚本自动模式采集角色脚本的状态动作。

### 录制你本人的真实操作示范

1. 在「设置」关闭「自动打出」。进入「训练数据」，不加载实时策略，也不同时开启「只读采集对局数据」。
2. 勾选 **「准备真人操作示范」**。这只准备，不会录制或创建文件。总览的普通 **「开始提示」不会录制真人示范**，即使已经勾选。
3. 在「训练数据」明确点击 **「开始真人示范」**，进入只提示录制。保持游戏在前台、战斗 HUD 可读、阵容确认。只有浮层显示 **「真人示范已就绪」** 才开始手动操作；看到提示条、等待画面或等待阵容，都不代表录制已就绪。
4. 点浮层 **「退出 (Esc)」** 或按 Esc 停止。等待结果显示「已停止」，再核对真人动作条数。仍显示「正在停止」时不要开始下一段；如果显示「只有等待，未录到真人动作」，这次不能当作有效示范。

如果首次录制前只想检查环境，源码运行 `run.bat --doctor --demo`；新版独立包运行 `Start-Check.cmd --demo`，也可加 `--report "新的预检报告.txt"`。默认检查真实录制目录 `data/rl/human-demo-sessions/` 或其现有上级；用 `--demo-output "本机录制文件夹"` 可检查另一个文件夹（不是 JSONL 文件名）。检查只验证 Windows 后端可加载、输出目录可写；不打开游戏、不读取按键或旧录制，也不会创建录制目录。预检通过不能替代实机 HUD、阵容与真人动作的确认。

工作台默认每次在 `data/rl/human-demo-sessions/` 新建一个 JSONL，不向旧录制追加。
命令行可以用 `--rl-demo data/rl/human-demo-sessions/my-new-demo.jsonl` 预选一个
**尚不存在**的文件名；打开后仍需按「开始真人示范」才录，普通「开始提示」不录。

新版便携包的训练样本只读体检：在程序目录的 PowerShell 中明确指定你自己选择的本机 JSONL：

```powershell
.\Sample-Check.cmd "D:\录制\第一段.jsonl" "D:\录制\第二段.jsonl" --validation-fraction 0.2
```

它不扫描录制目录或通配符，不读取未选择的文件，始终干跑，不支持 `--output`、训练参数或未经验证的提示样本。结果只包含脱敏的样本、动作和会话筛选统计；返回 0 说明检查已运行，仍需看 `eligible` 或 `no_trainable_actions`，不能据此断定能训练、评估泛化或验证实机效果。旧版文件没有录制会话 ID，即使按文件分组也不证明来源独立。使用 `--help` 看支持的筛选参数。

录制器只读取你本人按下的左键、E、Q、R、1/2/3 和 Shift，将操作与可靠的画面
状态配对保存为 21 维 JSONL。它不会发送输入、自动操作、读取游戏内存或修改游戏文件。
左键短按记为普攻，按住至少 0.35 秒记为重击。1/2/3 分别记为 `switch_1`、
`switch_2`、`switch_3`；旧录制的 `switch_next` 仍可训练和评估。游戏失焦、
HUD 不可靠或画面状态过期时不采样，也不猜测奖励。连续半秒没按战斗键时可能
写入“等待”；等待不是真人动作。自动打出开启时，工作台拒绝开始真人录制。
阵容变化后的样本会跳过；若只是 HUD 短暂失去队伍信息，恢复为同一阵容后
会继续记录，恢复为另一阵容则仍按变化处理，不会改写旧样本的阵容标签。
提示模式下的普通「只读采集」记录的是界面建议步骤，用户是否真的按下无法
确认，因此标为 `hint_unverified`，默认不参与策略训练；只有已执行的角色脚本
动作、真人示范和其它带实际动作来源的录制才进入训练。确需研究提示文本时
可在 `live-train` 显式加 `--allow-hint`，但应把结果视为有偏数据。
自动脚本处于暂停或停止状态时，即使状态栏还显示最后一个步骤，也不会再把它
记成新的已执行动作。

建议先在训练场或低风险战斗用同一阵容录几段。只把**确认录到非等待真人动作**
的独立文件用于真人示范训练。旧的全等待试录、未核实的录制、提示轴、合成样例
和未同步按键的视频不要混为真人示范。训练会排除全等待会话；已录到动作的会话
中，等待仍可作为闲置样本保留。

录制写入会拒绝 NaN/Inf、未知动作和异常奖励；读取时损坏行会给出具体
行号。每条样本带独立录制会话 id，追加录制不会把 `step` 归零。`inspect-record`
会统计动作覆盖、等待比例、来源分布、奖励分布和损坏行数量。真人录制在阵容
变化或阵容暂时无法识别时会停止写入，避免把旧标签错配到新阵容。
录制启动时已经按住的键会被记为初始状态，不会凭空产生一次“按下”；鼠标
按下后如果切出游戏、松键时游戏已不在前台，这次跨窗口的点击不会写入。

## 训练实时策略

用「录制概览」和 `inspect-record` 核对文件。检查 `trainable_nonwait_samples`
大于 0，并确认来源确实为本人动作；样本总数、等待条数或单种动作都不能证明覆盖充分。
将下例路径替换为你已核对的独立录制。训练、验证和最后另做的评估不要复用同一场。

```powershell
$demoA = "data/rl/human-demo-sessions/demo-session-a.jsonl"
$demoB = "data/rl/human-demo-sessions/demo-session-b.jsonl"
$heldOutDemo = "data/rl/human-demo-sessions/demo-separate-evaluation.jsonl"
py -3.15 -m wwguide.rl inspect-record $demoA $demoB $heldOutDemo
py -3.15 -m wwguide.rl live-train $demoA $demoB --epochs 40 --output models/combat_live.pt
py -3.15 -m wwguide.rl live-evaluate models/combat_live.pt $heldOutDemo
```

`live-evaluate` 与主窗口的「评估实时策略」默认都排除 `hint_unverified`，
只使用真人按键或已执行脚本动作；确需研究提示文本时显式加 `--allow-hint`。
训练和评估都是离线操作，本身不会加载模型去操控游戏。

实时模型是离线模仿学习模型，不是在线 PPO，也不是 33 维仿真 PPO。录制
里至少要有几种动作和足够多的对局样本；训练输出会给出训练/验证准确率、
balanced accuracy、macro-F1、逐动作准确率、混淆矩阵、平均置信度、低置信度
比例、ECE 和验证会话/阵容分布。`--validation-fraction`（默认 0.2）按整段
录制会话留出验证集，避免相邻帧泄漏；只有单会话时才退回会话内切分并明确
警告。温度校准只在训练集上拟合，验证集保持独立，不会用同一批数据既校准
又报分。没有真实录制时不会伪造模型，也不能把 `combat_ppo.pt` 直接当
实时模型加载（加载器会明确拒绝）。

新训练的实时策略有 11 个动作：攻击、重击、技能、解放、声骸、切到下一位、
切到 1/2/3 号位、闪避、等待。旧 8 动作实时模型继续兼容，`switch_next`
按当前阵容顺序切到下一位；仿真 PPO 仍固定为 8 动作，不与实时模型混用。
`switch_1/2/3` 只有在对应槽位存在、槽位可确认且不是当前角色时才会执行，
未知当前角色或队伍信息时一律不发键。

21 维观测只包含 HUD、协奏、回路与技能可用状态，不包含角色身份。不同
阵容如果碰巧产生相同观测，却要求不同动作，会互相污染标签。`live-train`
因此支持 `--team` 只取某一套阵容（按队伍顺序填写），验证和评估也有同名
参数；训练发现数据混有多套阵容时会在警告中明确提示。训练报告里的
`confidence_threshold` 可在 `0~1` 间调整，`live-train`、`live-evaluate`
的 `--confidence-threshold` 会使用同一阈值统计低置信度比例。没有留出
验证样本时，验证准确率和宏 F1 明确报告为 `0` 并给出警告，不会把训练集
分数冒充泛化结果。

## 显式实时控制

```powershell
py -3.15 -m wwguide.app --team jinhsi,sanhua --auto --auto-start `
  --rl-model models/combat_live.pt --rl-min-confidence 0.8 `
  --rl-record data/rl/live-recording.jsonl
```

`--rl-model` 必须同时带 `--auto`。实时策略在主循环中按帧推理，原角色脚本
线程暂停接管；它跟随同一个开始/暂停热键，未开始时不会发键，也不会绕过
本地会话的前台、暂停、松键和输入代次检查。模型不确定、画面不可靠或当前
动作不在可用集合时只会等待，并记录 `low_confidence` 或 `not_allowed`；
退出、暂停、切换阵容、失焦和异常路径都会
停止并释放按键。建议先在训练场、低置信度阈值和录制模式下验证，再用于
实战。

推理前会校验观测维度与有限值；模型抛错、输出未知动作、置信度不是有限的
`0~1` 数值时统一记为 `inference_error` 并等待，不发送输入。后台策略线程
退出时也会通知会话并释放按键。

PPO 和实时策略训练需要在源码环境安装 `requirements-rl.txt`。
录制检查、便携模型导出和离线评估只需基础依赖。评估会分别报告参与评分的样本数和跳过的损坏行数。
在「训练数据」的实时策略区点「清除选择」可切回只提示模式，保留磁盘上的模型。
沿用上面已确认含有真人动作的文件，可以直接训练出 `.npz`，
也可以从已训练好的 `.pt` 导出（任选一种）：

```powershell
py -3.15 -m wwguide.rl live-train $demoA $demoB --output models/combat_live.npz
py -3.15 -m wwguide.rl live-export models/combat_live.pt models/combat_live.npz
```

便携包不包含大型 Torch 运行时，但内置 NumPy 推理，可以直接加载 `.npz`
或兼容的实时 `.pt` 权重。主窗口的「选择实时策略」入口也支持这两种文件。
NPZ/PT 加载会校验格式标记、观测/动作维度、权重形状和有限值；损坏模型
会被拒绝而不是在战斗中产生未定义输出。
校准温度随模型一起保存，NumPy 推理和 Torch 推理使用同一温度缩放。
实时控制审计会分别统计决策、实际执行、等待、低置信度、动作不允许、无效
会话和输入被拒绝的次数及原因，便于判断模型是不敢按还是输入层拦截。
实时控制默认限制每秒最多 6 个动作，超限计为 `rate_limited`；这个保护在
模型推理之后、实际输入之前生效，不能靠提高置信度绕过。
训练数据页可以直接调整最低置信度并应用到下一次开始会话；低于阈值的
决策只等待不按键，适合先在训练场逐步放宽。
训练摘要在导出便携 `.npz` 时随模型保存，选择模型后主窗口会显示验证准确率、
macro-F1、ECE、最弱动作和首条风险提示；旧模型没有摘要时会明确提示，而不会
显示伪造分数。训练结果中的完整混淆矩阵和逐类准确率仍以 `live-train` 输出为准。
若本机没有 CUDA，CPU 足够训练这个 21 维小网络；本机 RTX 3060 可用于后续
接入 GPU 训练，但当前默认安全配置是 CPU。

## 授权视频的视觉索引

视频不提供同步按键，因此只用于视觉表征、场景/阶段识别和候选片段筛选：

```powershell
py -3.15 -m wwguide.rl video-index data/video/manifest.json data/video/index --diverse 30
py -3.15 -m wwguide.rl video-inspect data/video/index/index.json
py -3.15 -m wwguide.rl video-train data/video/index --output models/visual_encoder.npz
py -3.15 -m wwguide.rl video-evaluate models/visual_encoder.npz data/video/index
```

清单中每个片段需明确写 `"authorized": true`；详见 `docs/VIDEO_TRAINING.md`。
输出的 192 维特征、活动度、弱相位标签和时间对比样本只描述画面变化，不
包含真实按键动作。另需真人按键标签时，请单独使用上文的「开始真人示范」流程，
核对录制后再用于 `live-train`。
视觉编码器训练按片段隔离验证集；评估时如果模型记录了训练/验证片段，
优先只对独立验证片段计算检索指标并标注 `evaluation_scope=held_out_clips`，
不会把训练片段当作泛化结果。
