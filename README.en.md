# WWGuide

**Learn a Wuthering Waves rotation one transition at a time.** WWGuide is a local Windows practice tool with a standalone browser player. The interface and character guides are in Simplified Chinese.

[中文](README.md) · [Practice card](examples/WWGuide.html) · [Windows releases](https://github.com/stephenlilliana-del/wwguide/releases) · [Changelog](CHANGELOG.md)

![The current cue, next actions and practice range](docs/images/practice.png)

## Try it without installing anything

Open [the sample card](examples/WWGuide.html) on GitHub, choose **Download raw file**, then open the downloaded HTML in a browser. It works offline with keyboard or touch controls. No game client is required.

| Chinese label | Meaning |
| --- | --- |
| 逐步跟练 | Wait for the correct key. Release between taps. In this mode a hold gesture takes 0.3 seconds. |
| 节奏挑战 | Follow the estimated timing after a two-second countdown. Only the onset of a hold is graded. |
| 只看演示 | Watch the sequence once without scoring. |
| 等待 | Wait for the next cue. No input is needed. |
| 重练易错段 | Retry the most difficult step with the transition on each side. |

Press Enter to start or pause. Use F and G for the left and right mouse buttons. The hold threshold is a practice convention. Check the actual HUD for in-game timing.

## Desktop workbench

Extract the full Windows x64 ZIP and launch `鸣潮手搓练习辅助.exe`. Choose **练习示例** for a sample or **分解练习** for a focused drill. **阵容 → 搜索与收藏** searches by name, ID, element or role. Empty party slots retain their original switch keys.

To run from source with Python and Tk, open PowerShell in the project folder.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m wwguide
```

Generate a standalone card with a new output filename. Each built-in drill includes prerequisites and a reference for the mechanic.

```powershell
python -m wwguide --axis-tool card --lesson sanhua --output sanhua.html
python -m wwguide --axis-tool card --team jinhsi,sanhua --output team.html
```

## Scope

Offline practice handles designated controls within its own window. It does not capture the screen, send input to the game or save key logs. The exported card includes display names and action labels, so review them before sharing.

Live hints use screen capture. Optional simulated input is off by default and may put an account at risk. Planner scores compare possible orders for one team. They do not measure damage. Timing estimates and rotation suggestions require independent verification.

[Practice and sources](docs/PRACTICE.md) · [Contributing](CONTRIBUTING.md) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [AGPL-3.0-or-later](LICENSE)

Unofficial project. No affiliation with Kuro Games.
