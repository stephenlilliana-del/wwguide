<p align="center"><img src="assets/wwguide.png" width="78" alt="WWGuide"></p>

<h1 align="center">WWGuide · 鸣潮手搓练习</h1>

<p align="center"><strong>把一条长轴拆成几步，练熟最容易断的那一段。</strong></p>
<p align="center">
  <a href="examples/WWGuide.html">下载练习卡</a> ·
  <a href="https://github.com/stephenlilliana-del/wwguide/releases">Windows 版本</a> ·
  <a href="docs/PRACTICE.md">练习指南</a> ·
  <a href="docs/MANUAL.md">完整手册</a> ·
  <a href="README.en.md">English</a>
</p>

![WWGuide 离线练习室，当前按键、后三步和可选段的时间线](docs/images/practice.png)

**不用开游戏，也能先练一轮。** 逐步模式会等你按对。熟悉顺序后再开节奏挑战，看看哪一步总是漏按。练完可以把错得最多的一步和它前后的衔接单独拿出来重练。

### 现在就试

| 你想做什么 | 从这里开始 |
| --- | --- |
| 直接试按键 | 打开 [WWGuide.html](examples/WWGuide.html)，在 GitHub 文件页点 **Download raw file** 下载，再用浏览器打开。支持键盘和触屏，无需安装。 |
| 练自己的队伍 | 从 [Releases](https://github.com/stephenlilliana-del/wwguide/releases) 选择 Windows x64 便携包，完整解压后双击 **鸣潮手搓练习辅助.exe**。没有预编译包时可用下方源码命令。 |
| 只练某个角色 | 在桌面版点 **分解练习**。散华、今汐、维里奈和珂莱塔各有一段，附前置条件和[机制出处](docs/PRACTICE.md#分解练习的依据)。 |
| 改一条攻略轴 | 在 **轴编排** 导入 JSON、文本、CSV 或社区备份。也可以把手选队伍的自动排轴复制成草稿。[格式与示例](docs/CUSTOM_AXIS.md) |

按 **Enter** 开始或暂停。显示“等待”时不用操作。桌面练习区支持直接点击鼠标，**F / G** 也可以代替左右键。需要连击时，每次都要松开再按。

### 从编队到复盘

![桌面版首页，离线示例和实战提示各自独立](docs/images/overview.png)

**选人。** 本版收录 61 份角色配置。按名字、属性或定位搜索，点击位置换人，常用队伍可存到本机。第 2 位留空时，第 3 位仍对应数字 3。

**读轴。** 规划器会比较同一队伍的上场顺序，展示估计时长与评分理由。点击具体动作能看按键、条件、时间窗和角色参考链接。评分来自本地模型，不能直接当作实测伤害。

**练习。** 选起点、终点，用 0.5× 到 1.25× 的速度演示或跟拍。连击按拍计分，自动等待不计分。离线练习只检查输入顺序和节奏，无法判断游戏里的命中、资源或取消是否成功。

**分享。** 选好要练的几步，导出单文件 HTML。对方下载后就能练。卡片不包含原始文件路径、私人备注、录制和成绩，分享前请检查自定义动作名。

<details>
<summary>看排轴依据和本轮复盘</summary>

![比较上场顺序与时间窗](docs/images/axis.png)

![用模拟输入演示练习复盘与易错段重练](docs/images/review.png)

</details>

### 从源码启动

Windows 上使用带 Tk 的 Python。建议在项目根目录打开 PowerShell，使用独立环境。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m wwguide
```

只导出练习卡或查看排轴时，也可以使用命令行。输出文件须使用新文件名。

```powershell
python -m wwguide --axis-tool card --lesson jinhsi --output jinhsi.html
python -m wwguide --axis-tool card --team "今汐,散华" --output team.html
python -m wwguide --plan-only "今汐,散华"
```

### 运行边界

- **离线练习**只响应练习窗口内的指定操作，不截屏、不向游戏发键、不录制。浏览器卡片可断网使用。
- **实战提示**使用系统截图识别画面。首次使用干净包没有个人头像模板，可先手选阵容。模板、特效、分辨率和游戏更新都会影响识别。[只读验收与退出方法](docs/LIVE_CHECK.md)
- **自动打出**默认关闭。启用后会模拟键鼠操作，可能违反游戏规则并带来账号风险。项目不保证账号安全。练习示例不会打开这个开关。
- **实验功能**包含主动开启的[本地录制和离线训练](docs/RL.md)、[授权视频处理](docs/VIDEO_TRAINING.md)与[样本验收](docs/LIVE_TRAINING_GATE.md)。视频标题、画面观测和真实按键标签分别处理。

### 一起改进

发现某一步不对，最有帮助的是**角色、版本、触发前提、可核对的来源和具体时间点**。请勿附上账号信息或无权分享的素材。参见[贡献指南](CONTRIBUTING.md)、[质量检查](docs/QUALITY_CHECK.md)、[版本变化](CHANGELOG.md)与[构建说明](docs/RELEASE_INTEGRITY.md)。

非官方社区项目，与库洛游戏无关联。部分代码参考或改编自 ok-ww。请阅读[第三方来源声明](THIRD_PARTY_NOTICES.md)和 [AGPL-3.0-or-later](LICENSE)。
