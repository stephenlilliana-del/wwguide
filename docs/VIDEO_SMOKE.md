# 无素材的视觉训练冒烟检查

在项目根目录执行：

```powershell
python -m wwguide.rl.video_smoke
```

也可使用 `--format json` 获得一份不带路径的结构化报告。使用当前 Python 环境中的 NumPy 和 OpenCV；缺依赖时按项目 `requirements.txt` 安装。命令不会联网、读取你的录像、读取现有模型、打开游戏或发送按键。合成帧、索引和测试模型只放在系统临时目录，正常完成、报错和取消时都会尝试清理，不会写入项目 `data/video` 或 `models`。

它会生成不同颜色、结构和运动轨迹的 40 张合成帧，来自 4 个模拟来源。用真实索引和视觉编码器走完整链路。之后从磁盘重新加载模型，按来源核对训练与留出没有重叠。不会把合成表现或分数当成真实视频效果，不验证游戏画面识别、按键、视频容器解码或战斗策略。

Windows 实测输出：

```text
通过：检查依赖
通过：生成合成帧（clips 5 · sources 4 · frames 40）
通过：建立视觉索引（frames 40 · feature_dim 192 · pairs 35）
通过：训练视觉编码器（epochs 3 · train_pairs 21 · validation_pairs 14）
通过：重新加载（embedding_dim 8）
通过：验证独立留出（train_sources 3 · held_out_sources 1 · evaluated_pairs 14）
独立留出：已确认训练与留出来源不重叠。
仅验证环境和训练管线，不代表真实视频识别或操作效果。
```

退出码：0 表示管线与独立留出通过，1 表示在报告标明的阶段失败，130 表示中断。合成样例不产生可投入实战的模型。有合法素材后，再按 [授权视频片段清单](VIDEO_MANIFEST.md) 准备正式数据。
