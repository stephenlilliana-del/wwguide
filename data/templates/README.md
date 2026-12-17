# 头像模板

自动识别阵容靠的是这里的小图：把游戏里右侧三个队伍头像框裁出来，
文件名叫 `char_<角色id>.png`，和 `data/roster/<角色id>.json` 的 id 一致。

## 怎么生成

**方法零：运行中按 F9（最省事）**

先用 `--team` 手动指定阵容跑起来（`python -m wwguide.app --team jinhsi,changli,sanhua`），
在战斗画面里按 **F9**，当前三个头像就按队伍存成模板了（在场的存 `char_<id>.png`，
不在场的存 `char_<id>_off.png`）。之后按 F5 重新识别即可。

**方法一：游戏内截图**

1. 进游戏，队伍里放好要识别的角色，处在战斗画面；
2. 截一张全屏图（PrintScreen 或 Win+Shift+S），存成 `data/debug/team.png`；
3. 运行：

   ```
   python -m tools.make_templates --image data/debug/team.png
   ```

   工具会按 4K 基准坐标裁出三个头像框，并列出当前 roster 里缺模板的角色，
   你把裁出的图改名成对应角色 id 即可。

**方法二：手工裁**

用任意看图软件，从战斗截图里裁出右侧头像（4K 下位置见
`wwguide/vision/layout.py` 的 `BOX_CHAR_1/2/3`）。裁到头像本体即可，
不要带太多背景。尺寸不固定，程序匹配时会自动缩放。

## 注意事项

- 头像框会随"当前在场角色"变化（在场的高亮、其余变灰）。
  **每种状态各存一张更稳**，命名 `char_<id>.png` 和 `char_<id>_off.png`，
  程序会两个都试。
- 不同分辨率下 HUD 位置按高度等比缩放，模板本身不用按分辨率分。
- 没有模板时程序能跑，但不能自动识别阵容，用 `--team` 手动指定。
- **漂泊者四个形态只需要一套模板**（`char_rover-aero.png` / `_off.png` 就行）：
  四个形态的头像是同一张图，实测互相相似度 0.83~0.97，模板分不出来。
  形态靠元素图标定：不在场时看头像右侧的元素图标，在场时看左下角协奏环中心的图标
  （见 `wwguide/vision/identify.py`）。给别的形态再存模板没有用，只会让匹配更乱。

## 匹配阈值

`wwguide/vision/identify.py` 里的 `MATCH_THRESHOLD`，默认 `0.7`
（实测 24 个角色：正确角色得分 ≥0.82，错误角色 ≤0.62）。误识别就调高，识别不到就调低。
