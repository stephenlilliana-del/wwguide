# 发布产物追溯与完整性

在 Windows 的干净 Git 工作区中，从需要发布的提交构建。

```powershell
python -m tools.check_release
python tools/build_app.py --output-dir "dist/candidate" --verify
```

构建在目标父目录下的临时目录中进行。文件静态校验和离线验收通过后才会移入目标目录。已有的同名目录会保留。缺少 Git、工作区有未提交内容、或构建期间无法复核源提交时，`--verify` 会失败。省略 `--verify` 仍可创建本地包。`BUILD_INFO.json` 中 `source_status` 为 `clean` 表示构建前后读到同一干净提交，`dirty` 表示发现未提交内容，`unavailable` 表示无法查询 Git，`changed` 表示构建期间提交发生变化。通过离线验收的候选应有对应的 `RELEASE_CHECK.json`。启用 `--include-local-assets` 的个人包会被干净包验收拒绝。

本机 Git 忽略规则隐藏的角色文件也会被判为未提交的构建输入。干净包复制文档、数据和图标时会拒绝文件链接和目录联接。

PyInstaller 收集分发文件时会排除 `_tk_data/images/` 下路径和 SHA-256 均与已核实样本一致的 Tcl/Tk 8.6 展示 GIF。Tk 更新后，如果有新增或内容变化的 GIF，干净包检查仍会拒绝它们，需先核实来源和用途。

新版 `BUILD_INFO.json` 记录源 Git 提交、实际应用版本、Python、PyInstaller、关键依赖版本和分发文件的 SHA-256。清单键是使用 `/` 的相对路径，覆盖 EXE、`_internal`、文档、默认数据、图标和 CMD 文件。根目录 `BUILD_INFO.json` 与 `RELEASE_CHECK.json` 排除在清单之外。`RELEASE_CHECK.json` 保存构建记录原始文件的 SHA-256，供验收结论与候选对应。

```powershell
python -m tools.check_release --package "dist/candidate/鸣潮手搓练习辅助" --static-only
python -m tools.check_release --package "dist/candidate/鸣潮手搓练习辅助" --report "复验报告.json"
```

静态检查对比清单中的路径集合与每个文件的哈希，从 EXE 的冻结归档中读取应用版本，并检查必需能力及其文件。读取冻结归档需要与构建端兼容的 Python 和 PyInstaller。不加 `--static-only` 时还会运行离线命令，使用包外临时目录和 Windows 系统 PATH。新版包的无控制台 EXE 会初始化隐藏的 Tk 窗口，自检报告记录初始化结果及实际应用与 Python 版本。运行后会重新核对分发文件与构建记录。验收不会启动游戏或录制。使用过的包可能已保存个人数据，复核时应使用干净候选。验收报告只能创建为新文件。

只有在复核确认为旧版的包时才加 `--allow-legacy`。旧包的结果沿用旧记录的范围，无法提供新版文件级完整性或源提交证明。应从可信渠道取得包和报告。清单及报告的哈希可检测误改和漏传，同时依赖可信的发布来源。
