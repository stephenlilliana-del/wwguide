# Windows 源码全量质量检查

在 Windows 的 Git 工作区根目录运行。使用提供 Tk 的 Python 和可以创建测试窗口的桌面会话。回归用例会读取仓库内的 `data/frames/` 和 `data/templates/`，检出后须保留这些测试素材。

全量测试在收集强化学习用例时会导入 PyTorch。视频来源验证用例需要 OpenCV 能读写 MJPG 编码的 AVI，以生成并读取合成测试视频。

```powershell
python -m pip install -r requirements-dev.txt -r requirements-rl.txt
python -m tools.check_quality
```

入口运行 `python -m tools.check_release` 的源码预检和 `python -m pytest tests -q -rs`。随附的 pytest 插件从测试事件生成统计。它记录 Windows 批处理启动器、离线真实帧和 Tk 覆盖。输入用例使用测试替身，启动器用例进入离线路径，Tk 事件发给测试自身的控件。请在运行时给测试窗口留出焦点。

默认将 UTF-8 JSON 写入已忽略的 `tools/.runtime/quality-*.json`。可用 `--report <新文件路径>` 指定输出。报告含源码提交和工作区状态、系统及依赖版本、两项检查的退出码、收集及各结果数量、跳过与失败的用例和阶段。每个用例按最终结果计数，收集错误和收集跳过单独计数。报告供本地查阅，提交前请排除报告和补充素材。

| 退出码 | 报告状态 | 含义 |
| --- | --- | --- |
| `0` | `passed` | Windows 上的源码预检和全量用例均已通过，所需覆盖完整。 |
| `1` | `failed` | 预检或测试失败。查看 `checks` 内的检查退出码和原因。报告写入失败时同样返回 `1`。 |
| `2` | `unavailable` | 环境或覆盖不完整。查看 `blockers` 和 pytest 的 `details`。 |

任何用例跳过、预期失败或缺少所需覆盖都会阻断通过。真实帧应使用已有的离线素材，运行检查期间无需启动游戏、采集新截图或以管理员身份执行。
