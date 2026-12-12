# 标题字体来源

| 文件 | 上游 | 字重 | 内部字体族 |
| --- | --- | --- | --- |
| `NEV-Rounded-Title-Bold.woff2` | [nowar-fonts/Nowar-Rounded](https://github.com/nowar-fonts/Nowar-Rounded) v0.3.0 的 `NowarRounded-Bliz-700-0.3.0`（技能内 `assets/fonts/NowarRounded-CN-Bold.ttf`，SHA-256 `ed5fccf2bd649a0012874f8146dc874755c2bf3d8391541f56d4bcba7acbfa15`） | 700 | NEV Rounded Title |

- 许可：SIL OFL 1.1，全文见 `OFL.txt`；上游保留字体名 “Nowar”、“有爱”、“有愛”。
- 本文件是**修改版**：用 fontTools 子集化（ASCII + GB2312 全部 6763 字 + 常用标点，去除 hinting），并把内部名称与 PostScript 名改为 `NEV Rounded Title` / `NEVRoundedTitle-Bold`，不使用上游保留字体名。
- 子集脚本：`work/ba-skin/make_font_subset.py`（仓库根目录）。
- 只用于蔚蓝档案外观下的标题；生僻字回退系统字体。
