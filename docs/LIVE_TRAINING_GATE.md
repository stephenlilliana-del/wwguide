# 动作训练前检查真人录制

`inspect-record` 先查看你明确给出的 JSONL。它会显示 `trainable_samples`、`trainable_nonwait_samples` 以及 `excluded_sessions`，不会自动搜索或读取其他录制。

```powershell
python -m wwguide.rl inspect-record ".\已授权录制.jsonl"
python -m wwguide.rl live-train ".\已授权录制.jsonl" --output ".\models\combat-live-new.pt"
```

- 训练只接受在本次阵容、观测和动作筛选之后仍有非等待动作的可用会话。有动作的会话中，正常的 `wait` 会保留；只有 `wait` 的会话不会进入训练、独立留出或实时模型评估。
- 按录制行的会话 ID 分组；缺少会话 ID 的旧文件，按整文件处理。不依文件名判断实际录制或试录。排除报告用命令行输入顺序及文件内会话顺序，不打印原始会话 ID。
- `--allow-hint` 是明确的实验选项，提示动作不能将实际只有等待的已执行会话洗成有效示范。训练前若无合格动作，命令报错，不创建模型；已有模型也不覆盖。
- 单会话随机切分若让训练或验证一侧只剩等待，取消该切分，明确报告没有独立验证。只有少量动作或单一会话仍不能证明策略质量。
