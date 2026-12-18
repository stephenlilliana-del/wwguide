# 发布产物追溯与完整性

## 从隔离环境构建 Windows x64 干净包

从要发布的干净 Git 提交构建。基准取自 v0.3.9 候选（源提交 `0b2ffe3`）的 `BUILD_INFO.json`，包括 Windows x64 CPython 3.11.18、PyInstaller 6.22.3、mss 10.2.0、NumPy 2.4.6、OpenCV 5.1.0.95 和 PyInstaller hooks 2026.11。`requirements-build-windows-x64.txt` 固定这些版本、Windows 对应的传递依赖以及每个安装 wheel 的 SHA-256。源码运行、开发测试和训练继续使用各自的 `requirements*.txt`。

在仓库根目录运行以下 PowerShell 命令。准备带 Tcl/Tk 的 CPython 3.11.18 x64 和 `uv`，并选用尚未使用过的 `build/` 子目录。若需安装用户级解释器，可先运行 `uv python install --no-bin cpython-3.11.18-windows-x86_64-none`。已有符合要求的解释器时可直接指定 `$basePython` 为其绝对路径。`build/` 已被 Git 忽略。

```powershell
$basePython = uv --no-config python find --managed-python --no-python-downloads cpython-3.11.18-windows-x86_64-none
if ($LASTEXITCODE -ne 0) { throw '找不到指定的 CPython 3.11.18 x64' }
& $basePython -I -c 'import platform,sys,tkinter; print(sys.executable); print(platform.python_version(), platform.machine(), tkinter.Tcl().eval("info patchlevel"))'
if ($LASTEXITCODE -ne 0) { throw '无法检查构建解释器及 Tcl/Tk' }

$venv = 'build/release-v050/.venv'
if (Test-Path -LiteralPath $venv) { throw '请选择新的构建虚拟环境目录' }
uv --no-config venv --no-project --no-python-downloads --python $basePython $venv
if ($LASTEXITCODE -ne 0) { throw '无法创建构建虚拟环境' }
$buildPython = (Resolve-Path -LiteralPath "$venv/Scripts/python.exe").Path
uv --no-config pip sync --python $buildPython --no-python-downloads --default-index 'https://pypi.org/simple' --require-hashes --only-binary ':all:' --strict requirements-build-windows-x64.txt
if ($LASTEXITCODE -ne 0) { throw '构建依赖安装失败' }
uv --no-config pip check --python $buildPython
if ($LASTEXITCODE -ne 0) { throw '构建依赖不兼容' }
& $buildPython -E -s -m tools.check_release
if ($LASTEXITCODE -ne 0) { throw '构建前源码检查失败' }
& $buildPython -E -s tools/build_app.py --output-dir 'dist/candidate' --verify
if ($LASTEXITCODE -ne 0) { throw '候选构建或验收失败' }
```

`--verify` 核对解释器和已安装的依赖集合，也会拒绝混装了测试或训练依赖的环境。测试依赖应安装到另一个环境。构建在目标父目录下的临时目录中进行。文件静态校验和离线验收通过后才会移入目标目录。已有的同名目录会保留。缺少 Git、工作区有未提交内容、或构建期间无法复核源提交时，`--verify` 会失败。省略 `--verify` 仍可创建本地包。`BUILD_INFO.json` 中 `source_status` 为 `clean` 表示构建前后读到同一干净提交，`dirty` 表示发现未提交内容，`unavailable` 表示无法查询 Git，`changed` 表示构建期间提交发生变化。通过离线验收的候选应有对应的 `RELEASE_CHECK.json`。启用 `--include-local-assets` 的个人包会被干净包验收拒绝。

本机 Git 忽略规则隐藏的角色文件也会被判为未提交的构建输入。干净包复制文档、数据和图标时会拒绝文件链接和目录联接。

PyInstaller 收集分发文件时会排除 `_tk_data/images/` 下路径和 SHA-256 均与已核实样本一致的 Tcl/Tk 8.6 展示 GIF。Tk 更新后，如果有新增或内容变化的 GIF，干净包检查仍会拒绝它们，需先核实来源和用途。

验收版 `BUILD_INFO.json` 记录源 Git 提交、实际应用版本、Python、PyInstaller、锁定的全部依赖版本和分发文件的 SHA-256。清单键是使用 `/` 的相对路径，覆盖 EXE、`_internal`、文档、默认数据、图标和 CMD 文件。根目录 `BUILD_INFO.json` 与 `RELEASE_CHECK.json` 排除在清单之外。`RELEASE_CHECK.json` 保存构建记录原始文件的 SHA-256，供验收结论与候选对应。构建时应在本地保留解释器路径和使用的命令，供集成复现。每次构建生成自己的文件哈希清单，环境锁定用于复现构建过程和验收结果。

## 创建本地发布文件

便携包内的 README 取自 PORTABLE.md，保留开箱步骤和本地文档。新版运行验收还通过 Axis-Tool.cmd 导出带中文文件名的分解练习卡，并确认同名文件保持不变。

完成前面的构建和验收后，可在同一干净提交上运行以下命令。将目标改为尚未使用的目录。

```powershell
& $buildPython -E -s -m tools.archive_release 'dist/candidate/鸣潮手搓练习辅助' 'dist/v0.5.0'
```

工具在本机生成 Windows x64 ZIP、精选源码 ZIP、整轮示例和四张分解练习卡、验收报告及 SHA256SUMS.txt。输出前检查包内文件、验收记录和提交，并重新读取两个 ZIP 的目录和 CRC。命令不会上传文件或创建远端版本。

源码 ZIP 从提交读取白名单内的运行代码、构建工具、测试、角色表、文档、示例与界面资源。它不含 Git 历史、实机截图、头像模板、研究抓取物、个人录制或模型。运行全量真实帧检查需要保有原测试素材的完整 Git 检出。移出 Git 跟踪的旧文件仍可能出现在历史提交中。

## 复验候选

```powershell
& $buildPython -E -s -m tools.check_release --package 'dist/candidate/鸣潮手搓练习辅助' --static-only
& $buildPython -E -s -m tools.check_release --package 'dist/candidate/鸣潮手搓练习辅助' --report 'build/复验报告.json'
```

静态检查对比清单中的路径集合与每个文件的哈希，从 EXE 的冻结归档中读取应用版本，并检查必需能力及其文件。读取冻结归档需要与构建端兼容的 Python 和 PyInstaller。不加 `--static-only` 时还会运行离线命令，使用包外临时目录和 Windows 系统 PATH。新版包的无控制台 EXE 会初始化隐藏的 Tk 窗口，自检报告记录初始化结果及实际应用与 Python 版本。运行后会重新核对分发文件与构建记录。验收不会启动游戏或录制。使用过的包可能已保存个人数据，复核时应使用干净候选。验收报告只能创建为新文件。

离线验收从包外运行 `Offline-Rehearsal.cmd`、`Axis-Tool.cmd`、`Party-Check.cmd` 和 `Sample-Check.cmd`，以合成输入校验结果、退出码和只读行为。本次构建机为有 Python 的 Windows 11 Home x64，可执行上述隔离 PATH 的验收。当前没有可用的全新、无 Python 的 Windows 虚拟机，虚拟机验收待补。

只有在复核确认为旧版的包时才加 `--allow-legacy`。旧包的结果沿用旧记录的范围，无法提供新版文件级完整性或源提交证明。应从可信渠道取得包和报告。清单及报告的哈希可检测误改和漏传，同时依赖可信的发布来源。
