# 公开实战视频用于训练的可行性调查

调查日期：2026-12-17（Asia/Shanghai）。样本和数字来自
`tools/survey_videos.py` 对 Bilibili 公开搜索页的元数据抓取，不是对视频内容的
授权声明。抓取只读取无需登录即可访问的搜索卡片和公开视频信息，不绕过验证码、
付费墙或登录限制。

## 本轮样本

- 10 组关键词：实战、深塔、全息、矩阵、配队、角色实战、无伤、手法、轴、攻略。
- 去重后 557 条视频，累计公开时长约 108.8 小时；时长中位数 3 分 12 秒，
  90 分位约 18 分 47 秒；272 个不同作者。
- 标题分类：深塔 63、全息 57、矩阵 53、配队 54、攻略/手法 48，其余 282 条为
  其他实战、混剪或包含实战片段的综合内容。分类只依据标题关键词，是粗分而非
  人工标注。
- 另外抽取 60 条详情，60 条都成功返回；其中 2 条是多 P 视频，17 条有非空简介。
  抽 30 条视频的分辨率，30 条可读取，其中 25 条为 16:9。抽 50 条查公开字幕，
  0 条有字幕（包含 AI 字幕）。所以“直接从视频字幕提取按键轴”目前不可行。

数据文件：

- `data/research/video_survey.json`：全部公开卡片元数据。
- `data/research/video_detail_sample.json`：60 条详情抽样。
- `data/research/subtitle_sample.json`：50 条字幕可用性抽样。
- `data/research/dimension_sample.json`：30 条分辨率抽样。

## 能做什么

1. **场景和阶段识别**：从高分辨率 16:9 战斗录像抽帧，可以训练或微调
   “战斗中/菜单/结算”“深塔/全息/矩阵”“技能阶段”等视觉分类器。公开视频
   足够覆盖不同角色、镜头、UI 缩放和画质，适合做域随机化。
2. **策略评估和模仿学习的示范池**：人工挑出无解说、固定镜头、HUD 完整、
   角色和轴标签清楚的片段，可以作为离线策略的观察集和对照集。它不能直接
   告诉模型“按了什么键”，但可以用来检验状态识别、动作阶段和战斗节奏。
3. **数据飞轮**：本机现有 `--rl-demo` 只读采集能同步记录真实按键、角色和
   时间戳。先由人按自己的轴打几十场，得到输入标签；再用公开视频扩充视觉
   状态覆盖。这样比从视频猜测按键可靠得多。
4. **自动剪辑候选**：用标题、标签、时长、分辨率和作者先筛出候选，再由人
   快速确认是否含纯战斗片段。不要自动把“攻略/评测/前瞻/试玩会”都当作
   高质量战斗数据。

## 不能直接做什么

- **不能从视频画面唯一还原键盘轴**：没有同步输入流，键位、连招窗口和同屏
  特效都可能一对多；字幕样本 0/50 更说明目前没有可靠的文本监督。
- **不能把视频下载等同于获得训练授权**：视频版权归作者/发行方，公开可见
  不等于可再分发或用于商业模型。项目应只保存公开元数据、封面缩略图和人工
  确认后的片段索引；下载原视频和抽帧入库前逐条确认授权/平台条款。
- **不能只靠视频做强化学习**：视频没有动作和奖励，不能直接计算 PPO 的优势；
  只能做行为克隆、状态识别或离线评价。真正的强化学习仍需可交互环境或带
  动作/奖励的私有数据。
- **不能忽略游戏协议风险**：任何自动输入训练都必须经过显式开关、前台窗口
  检查和用户风险确认。只读采集器不发送输入。

## 建议的数据分层

| 层 | 内容 | 规模目标 | 用途 |
|---|---|---:|---|
| L0 元数据 | 标题、BV、时长、作者、标签 | 500+ 条 | 筛选与覆盖分析 |
| L1 片段索引 | 人工确认的战斗起止秒、角色、Boss | 100~300 段 | 视觉分类、评测 |
| L2 同步示范 | 本机 `--rl-demo` 的画面+真实按键 | 20~50 小时 | 行为克隆 |
| L3 奖励数据 | 通关、剩余时间、受伤、连段质量 | 每场明确标注 | 策略评估/RL |

## 复现

```powershell
py -3.15 tools/survey_videos.py --pages 2 --delay 0.5
```

报告只统计公开元数据；训练前必须补齐授权、人工筛选和同步输入标签。

## 素材之前：检查视频训练环境

不需要先准备清单或录像。源码项目可以运行：

```powershell
.\run.bat --doctor --video
.\run.bat --doctor --video --video-output "D:\文档\视觉实验结果"
```

完整解压的便携包可以在程序文件夹运行 `.\Start-Check.cmd --video`；需要保存诊断时加 `--report "新的诊断.txt"`。诊断只检查 NumPy、OpenCV、内置视觉入口，以及输出位置或其现有上级是否可写，不创建输出目录，不读清单、录像或实际解码，不试训，也不验证具体视频的编解码器。未提供清单不是错误；确认环境后再准备有权处理的本地清单。

便携包从主界面「视频训练」进入轻量 NumPy/OpenCV 视觉索引、编码器或状态预测；源码的 `python -m wwguide.rl` 命令不用于窗口版 EXE。PPO 或 Torch 实时策略训练只在符合 PyTorch 要求的源码环境按 `requirements-rl.txt` 准备，不是视觉训练的前置。部署包不带任何个人录像或训练原料。

## 授权片段的视觉索引管线

`wwguide.rl.video_dataset` 不下载视频，只读取调用者提供的本地片段清单。
清单里的每个片段都必须显式写明 `"authorized": true`，确认你本人拥有处理
该片段的权利；否则管线会拒绝整份清单。`--allow-unverified` 只用于本地
临时测试，不能用来处理来源不明的视频。

清单示例：

```json
{
  "clips": [
    {
      "id": "tower-boss-01",
      "video": "clips/tower-boss-01.mp4",
      "start_seconds": 12.5,
      "end_seconds": 48.0,
      "authorized": true,
      "source": "本人录制",
      "labels": {"mode": "深塔", "boss": "无妄者"},
      "key_events": [{"at": 18.0, "note": "阶段转换"}]
    },
    {
      "id": "frame-sequence-02",
      "frames": ["frames/0001.png", "frames/0002.png"],
      "authorized": true
    }
  ]
}
```

相对路径相对于清单所在目录解析。`frames` 适合已经人工抽好的有序图片；
`video` 支持 OpenCV 能读取的本地视频。两种方式都不复制、不改写、不上传
源素材。`authorized` 必须是 JSON 布尔值 `true`，字符串 `"true"` 或数字
`1` 不会被当作授权；时间范围必须是有限数字，结束时间不得早于开始时间。
`sample_fps` 必须是有限正数，避免静默改写采样间隔或生成无法使用的时间戳。

建立索引并查看摘要：

```powershell
py -3.15 -m wwguide.rl video-index data/video/manifest.json data/video/index `
  --sample-fps 1 --max-frames 600 --diverse 30
py -3.15 -m wwguide.rl video-inspect data/video/index/index.json
py -3.15 -m wwguide.rl video-candidates data/video/index data/video/candidates
py -3.15 -m wwguide.rl video-train data/video/index --output models/visual_encoder.npz
py -3.15 -m wwguide.rl video-evaluate models/visual_encoder.npz data/video/index
py -3.15 -m wwguide.rl video-encode models/visual_encoder.npz data/video/index data/video/embeddings.npz
py -3.15 -m wwguide.rl video-hud data/video/manifest.json data/video/hud
py -3.15 -m wwguide.rl video-hud-audit data/video/hud/hud-observations.jsonl
py -3.15 -m wwguide.rl video-hud-sequences data/video/hud/hud-observations.jsonl
py -3.15 -m wwguide.rl video-hud-world-train data/video/hud/hud-sequences.npz data/video/hud/hud-world.npz
py -3.15 -m wwguide.rl video-hud-world-errors data/video/hud/hud-sequences.npz data/video/hud/hud-world.npz
py -3.15 -m wwguide.rl video-hud-states data/video/hud/hud-observations.jsonl data/video/hud/state-map
```

输出目录包含：

- `features.npz`：192 维视觉描述符（16x9 亮度缩略图、三通道直方图、HUD
  上下区域统计、四象限亮度、亮度/饱和度/对比度和边缘密度）、归一化特征、
  时间、帧间活动度、弱相位标签、片段 id 和帧引用。
- `contrastive_pairs.npz`：同一片段相邻采样帧作为正样本、不同片段帧作为
  负样本的索引，用于时间对比自监督预训练。`anchor`、`positive`、`negative`
  均为一维整数数组。索引会排除跨越缺失帧/损坏帧造成的大时间缺口，不会把
  相隔数秒的画面伪装成相邻帧；活动度对全黑等零向量帧返回 0，而不会因
  余弦距离的除零保护误报为满幅变化。
- `index.json`：逐片段状态、候选事件段（活动度峰值窗口）、片段标签、人工
  关键事件和按最远点采样选出的视觉多样性片段。
- `video-candidates` 或界面「切候选片段」会读取视觉索引，把活动度峰值扩展成
  带前后缓冲的候选窗口，合并间隔很近的窗口，并写出 `candidates.json` 与
  `candidates.md`。每条候选包含原始 `source`、绝对起止秒、帧索引和帧引用，
  方便人工直接回到视频确认；窗口会被裁剪到所属片段的实际时间范围和全局
  帧数组范围内，绝不会跨片段合并，时间范围与帧索引会对齐到落在窗口内的
  采样帧。未确认授权的片段不会被写入候选清单，含表格分隔符的元数据会明确
  报错而不是破坏 Markdown；它只是“值得看的片段”，不是动作标签，也不会
  自动下载或改写源视频。
- `visual_encoder.npz`（由 `video-train` 生成）：192 维描述符到低维单位
  向量的纯 NumPy 时间对比编码器，带训练集归一化参数、温度和训练摘要。
  验证按整段录像来源留出。同一规范视频文件、共用图像帧或相同显式
  `source_id` 的片段会归一组；用途说明 `source` 不用于分组。
  两侧不共享来源，验证帧不参与归一化或参数更新；正常对比负例来自训练侧的其他来源。
  独立视觉检索要至少三组来源（两组训练，一组留出）；单来源若有足够隔远的帧，
  或只有两组来源，均只报告“训练内自测，无独立验证”。
  摘要保留兼容字段 `held_out_clips`、`training_clips`，并附 `split_basis` 和两侧来源数。
- `video-evaluate` 只对原索引中可核验来源的留出组报告独立检索；缺少来源证据、
  换索引、来源变化或无合格对比对时返回 `unavailable`、`evaluated_pairs=0` 和空分数。
  不会把训练分数当作独立成绩。不同文件/图像若来自同一次录屏，请明确填相同
  `source_id`；工具不承诺识别所有裁切、重编码或复制的素材。
- `embeddings.npz`（由 `video-encode` 生成）：每帧的紧凑视觉嵌入，连同
  片段 id、时间、帧引用和弱相位，可用于后续阶段分类或事件聚类。
- `hud-observations.jsonl`（由 `video-hud` 生成）：对每帧按实际画面尺寸
  运行本地 HUD 识别器，输出与实机一致的 21 维观测、HUD/角色是否可靠、帧引用
  和时间；逐帧结果写入 `hud-observations.json` 摘要。它只保存可观察状态，
  **不生成 action 或 reward**，因此可用来扩充视觉状态覆盖、做状态分布对比，
  不能直接充当行为克隆标签。若清单的 `labels.team_ids` 给出队伍，会记录为
  元数据；当前像素识别器仍以画面 HUD 为准，不凭空补出不可见字段。
- `video-hud-audit` 或界面上的「审计 HUD 数据」会读取
  `hud-observations.jsonl`，报告有效记录率、HUD 可见率、输入提示可见率、
  队伍可靠率、每条片段的记录数、逐片段质量和最弱片段、以及 21 维状态多样性。损坏行只计入损坏数，
  不会污染状态统计；报告明确标记 `has_action_labels: false`，不能把高
  可见率误读成“已经得到可训练的动作策略”。审计同时写出 `hud-audit.json`，
  给出 `insufficient/review/ready` 结论和下一步建议。
- `hud-sequences.npz`（由 `video-hud-sequences` 或界面流水线生成）：把同一片段
  的 HUD 观测按时间排序后，生成 43 维相邻帧特征：21 维当前状态、21 维状态差分
  和 1 维 HUD 可见性变化。损坏行会被跳过，不产生动作或奖励标签，适合做视觉
  状态/阶段模型的时序输入，不能直接当行为克隆标签。缺少时间戳的旧记录
  按输入顺序保留，但不虚构相邻差分；同一片段内超过 1.5 秒的时间缺口、
  时间倒退或缺失时间戳都不会被当作相邻帧，避免把菜单遮挡/丢帧误训成真实
  状态变化。
- `hud-world.npz`（由 `video-hud-world-train` 或界面「训练状态预测器」生成）：
  用同片段相邻帧训练 43→21 维的下一状态预测器，并按整段录像来源留出验证；报告训练/
  验证 MSE、MAE 和片段数。`video-hud-world-errors` 会列出预测误差最高的帧，
  用来优先人工复核阶段转换和异常画面。报告同时带出原视频的绝对秒数、帧引用
  以及 `hud-review.csv`，方便按位置回看。它只描述可观察状态变化，误差不是奖励，
  也不能把预测出的状态当成动作标签。训练后还会写出 `hud-world-errors.json` 和
  `hud-review.md`，界面「查看复核帧」可直接显示误差最高的片段/帧。
  报告中的 `high_error_segments` 会把同一片段内相邻的高误差帧合并为连续复核段，
  给出 `clip_id`、`frame_start`、`frame_end`、`peak_mse` 和 `frames`，避免只按
  单帧排名时把一次阶段转换拆成许多零散提示；这些段同样只是人工复核线索，
  不包含动作或奖励标签，并且不会跨越片段边界、时间缺口或不相邻的帧索引合并。
  `predict_hud_errors` 还会校验归一化参数的形状和有限性，损坏模型会被拒绝。
  `video-hud-states` 会聚类可观察 HUD 状态，输出 `hud-state-map.json` 和
  `hud-state-map.md`，列出每个簇的帧数、占比、出现片段、稀有标记以及同片段
  内的常见转移。它用于发现阶段覆盖缺口和挑选复核样本，不推断按键，也不是
  奖励模型；簇编号只对应当前聚类结果，不能当作游戏固定阶段编号。
  训练结果同时报告“保持现状”基线的验证 MSE 和 `skill_vs_baseline`；若预测器
  没有优于基线，会给出警告，不能把低 MSE 当作有效的状态预测能力。
  `hud-review.csv` 使用标准 CSV 转义（片段名和帧引用可安全包含逗号、引号与
  换行），`hud-world-errors.json` 会记录因时间缺口跳过的转义数量。

**重要边界**：`quiet`、`burst`、`transition` 只是帧间视觉变化相位，不是
“普攻/技能/闪避”等动作标签。候选事件段也只是可能值得复核的战斗节奏窗口。
公开视频缺少同步输入流，不能据此伪造按键标签，更不能直接做 PPO 强化学习。

## 推荐的训练闭环

1. 先用公开元数据筛选角色、场景和时长合适的候选视频，并逐条确认授权。
2. 用 `video-index` 建立视觉索引，优先复核 `diverse_clips` 和高活动度
   事件段，补齐人工片段边界、Boss、阶段和失败/通关标签。
3. 用这些视觉特征训练场景/阶段分类器，或把时间对比预训练作为视觉编码器
   初始化，用于判断当前画面是否可靠、处于哪个战斗阶段。
4. 用本机 `--rl-demo` 同步采集真人画面状态与真实按键（L2 层），与已标注
   的视觉状态对齐后训练行为克隆策略。
5. 在可交互环境中记录通关、剩余时间、受伤和无效输入作为奖励，再进行
   离线强化学习或小规模在线 PPO；公开视频本身只承担视觉表征、评测和
   候选片段发现，不充当动作或奖励来源。

## 更深入的训练路线：先视觉、再动作、最后奖励

视频最有价值的部分不是“猜按键”，而是提供大量不同角色、镜头、画质和 Boss
的视觉状态。建议把问题拆成三个互不伪造标签的阶段：

1. **视觉自监督**：用 `features.npz` 的 192 维描述符和
   `contrastive_pairs.npz` 做时间对比学习，目标是把同一片段的相邻帧拉近、
   不同片段推远。它学习“战斗节奏如何变化”，不需要按键标签。先用它训练
   轻量编码器或验证现有描述符能否区分阶段，再决定是否值得训练更大的视觉
   模型。注意当前目标是单正例/单负例的轻量对比分类；它能发现表示或采样
   问题，但 `retrieval_accuracy` 不等于实战动作识别率，也不等于通关能力。
2. **阶段与事件监督**：人工复核 `diverse_clips` 和活动度候选段，标注
   战斗/菜单、Boss 阶段、角色入场、爆发窗口、失败/通关等粗标签。只训练
   这些可观察事件，不把 `quiet/burst` 当作技能动作。
3. **带动作标签的模仿学习**：本机 `--rl-demo` 同步记录画面与真实按键，是
   唯一可靠的按键监督。公开视频的视觉编码器只作为初始化或数据增强，最终
   仍用本机同步样本训练 21 维实时策略，并用整段会话留出验证集。
4. **奖励与世界模型**：先记录通关、剩余时间、受伤、连段中断等稀疏奖励，
   再评估是否值得学习“预测下一状态”的世界模型做离线 rollout。公开视频
   没有动作和奖励，不能替代这一步；在奖励噪声大、样本少时，优先做行为克隆
   和离线策略评估，不要直接上大规模 PPO。

建议的里程碑：先积累 20~50 小时本机同步示范并让验证集按会话稳定复现，
再比较“纯当前帧”“当前帧+短历史”“视觉预训练初始化”三组模型的
balanced accuracy、ECE 和实战存活/通关指标。只有真实对局指标稳定提升，
才值得扩大模型和训练预算。

### 训练前就绪度检查（只读）

```powershell
python -m wwguide.rl video-inspect data/video/index
python -m wwguide.rl video-inspect data/video/index/index.json --hud-sequences data/video/hud/hud-sequences.npz
```

报告逐录像来源列片段、可读帧、可用相邻帧对，也会指出损坏帧、失败片段和达到取帧上限的情况；失败提示不会回显本机路径。独立留出状态是：`possible`（具备组数和连续帧条件，不代表模型已验证）、`training_only`（仅训练内自测）、`insufficient`（需补连续帧）或 `not_verified`（缺少可靠分组或必要文件）。报告会给出还缺几段不同原始录像或缺连续采样的原因。没提供 HUD 序列时不会凭视觉索引宣布 HUD 已就绪。

只看视频、候选片段或弱相位标签不能生成已验证的按键/奖励数据；动作策略仍需真人同步示范。

`video-inspect` 的 `cross_source_repetition` 会额外检查跨已知来源组的**完全相同动态描述符序列**：要求四帧相邻、都不是平坦画面，且连续画面有明显变化。报告只列匿名来源组与计数。不回读原视频或帧，不做近似推断，也不自动合并来源或改标签/验证分组。提示不等于像素相同或同源证明，`no_match` 也不表示排除了裁剪/转码后的复用。

若出现 `review`，请人工核对对应来源组。确实来自同一录像时，给它们填写相同的清单 `source_id`，再重建索引。重复检查默认最多处理 16,000 帧、16 MiB 探针数组，超出会明确标记 `skipped_budget`；不影响原就绪报告。可以选择少量已授权代表性素材另建小索引复查。静止或连续帧不足时则标 `insufficient`。
