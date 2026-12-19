# automation
 Automation of measurements for the MuSEUM experiment

## 操作マニュアル

- 最新版：[マニュアル_v2.3.pdf](マニュアル_v2.3.pdf)
- 編集用原稿：[マニュアル.tex](マニュアル.tex)
- PDFの再生成：`python3 build_manual.py`（LuaLaTeX・latexmk が必要）

- 保存・VNA操作の補足：[RUN_STORAGE.md](RUN_STORAGE.md)
- Linuxへ移す際は、各コード一式に `run_number.py` を含めてください。
- 実機・Kafkaなしの確認：`python3 -m unittest discover -s tests`
