# 保存とRun番号

ルート版と1port版は、それぞれの `run_number.py` と同じ場所の `data/` を使います。
フォルダ名・PC名・ターミナルの起動場所には依存しません。
Linuxへコード一式を移すときは、新しい `run_number.py` も同じフォルダへコピーしてください。
採番のファイルロックにはLinux/macOSの標準機能 `fcntl` を使用します。

- 新しい調整指令につき1Run。その途中のVNA測定は同じRunへ保存します。
- 単独測定は `run_num` を省略すると新しいRunを確保します。
- 同じ `run_num` を渡すと同じRunへ追加できます。過去の日付のRunも検索します。
- Run番号は各 `data/` 内で日付をまたいで連番です。旧3桁のRunも認識します。
- 空Runも番号を消費します。失敗時は番号を再利用せず、確保したフォルダを残します。
- 同じ番号のRunフォルダが複数ある場合は、保存先を推測せずエラーにします。
- 既存データの移動・改名はしません。

保存先は `data/YYYYMMDD/Run000001/`、生データはその中の `raw_data/` です。
ファイル名は秒単位の時刻を含みます。衝突した場合だけ末尾に `_2`、`_3`… を付けます。
Summary CSVとraw CSVに同じ連番が付き、PNGはSummary CSVの名前を引き継ぎます。
CSVもPNGも排他的な新規作成で上書きを防止します。途中で書き込みに失敗したファイルは残ります。

```python
import run_number
import vna_tools
import piezo_tools

run_num, run_dir = run_number.get_run_directory()
# 接続済みの機器を使う例。接続・実機操作は別途必要です。
summary = vna_tools.measure_and_save(znb, "sample", run_num=run_num)
positions = piezo_tools.measure_and_save(atc, "sample", run_num=run_num)
```

コントローラーではVNA保存のみを行います。piezo位置の自動保存は追加していません。
VNAの `sub_dir` は第3引数として残し、新しいRunフォルダ内の相対サブフォルダに適用します。
piezoの `output_dir` も維持します。相対パスはコードの場所基準、絶対パスはそのままです。
明示的に別保存先を使う場合も、採番用Runフォルダは通常のdata内に確保します。
`next_run_number()` は次番号を参照するだけです。確保には `get_run_directory()` を使ってください。
`data/.run_number.lock` は同時採番を保護する管理ファイルなので削除せず残してください。

機器・Kafkaを使わない確認:

```bash
python3 -m unittest discover -s tests -p test_run_storage.py
```

テストは一時フォルダのみを使用します。調整方式・機器接続方式・測定内容・1port表記・完了表示は今回変更していません。

## VNAのセットアップ省略

単独測定 (`test_main.py`) と周波数コントローラーの起動時に、4チャネルの
中心周波数・掃引幅・点数・IF帯域幅とトレース名/Sパラメータを確認します。
一致すればsetupを省略し、不一致または読み出しエラーなら従来のsetupを実行します。
表示形式・マーカー・校正・出力パワー・トリガなどは確認対象ではありません。
必要な場合は `--setup` で従来のセットアップを必ず実行できます。
掃引条件・測定値の計算は維持しています。以下のVNA整理で表示設定とマーカーを更新しています。

```bash
python3 test_main.py sample
python3 test_main.py --setup sample
python3 frequency_controller.py --setup
# 1port版のフォルダでは:
python3 frequency_controller_1port.py --setup
```

Pythonからは `run_controller(atc, force_setup=True)` でも強制できます。
`setup_vna(znb)` を直接呼べば、これまでどおり必ず再設定します。
全ての保存・設定確認テストは `python3 -m unittest discover -s tests` で実行できます。

## VNAの表示・マーカー・終了処理

両版のvna_tools.pyは同じ内容です。掃引条件・トレース・画面配置・測定対象を表で定義し、
setup_vnaとis_setupは同じ条件を参照します。VNAのアドレスはvna_tools.VNA_RESOURCEにまとめています。
ResourceManagerをimport時に作る処理は追加していません。

### 表示形式

```bash
# 設定済みなら表示形式だけを変更して測定
python3 test_main.py sample --scale db
python3 test_main.py sample --scale swr
# マーカーも含め全設定をやり直し、線形表示にする
python3 test_main.py sample --setup --scale linear
# コントローラーも同じ引数（1port版は対応するファイル名で起動）
python3 frequency_controller.py --scale db
python3 frequency_controller_1port.py --scale swr
```

--scaleを省略して設定済みの場合は、そのときの表示を維持します。
新規設定・強制再設定時は、省略するとlinearになります。
直接呼ぶ場合は `setup_vna(znb, scale="db")`、表示のみなら `set_display_scale(znb, "db")` を使います。

- linear: S11を0～1、S21を0～0.05で表示。
- db: S11・S21を−45～0 dBで表示。
- swr: S11をSWR（1～10）、S21を線形（0～0.05）で表示。
- スミストレースはどの表示形式でもSmith表示を維持。
- 上下限は表示切り替え時にも設定し、前の形式の範囲を残しません。

保存には表示値ではなく複素データSDATaを使い、従来と同じhypotで線形振幅を計算します。
CSVの列、単位、平均・標準偏差、10回測定は維持しています。

### 3点マーカー

マーカー1=下限、2=中心、3=上限です。

- TM110: 1897.1 / 1897.4 / 1897.7 MHz
- TM210: 2565.6 / 2565.9 / 2566.2 MHz

送付版と同じ対象（Trc1/2、Trc4/5、Trc6/7、Trc8/9）に設定します。
is_setupはマーカーを検査しないため、旧設定から反映する初回は `--setup` を付けてください。

### 終了処理

test_main.pyとコントローラーは、正常終了・例外・Ctrl+C時に共通のdisconnect_vnaを使用します。
表示更新ON、RENによるローカル操作復帰（失敗時は@LOCを試行）、機器close、ResourceManagerのcloseを試みます。
個別の切断操作が失敗しても、残りの後片付けを続けます。Kafka consumerのclose失敗時もVNAの切断を試みます。
通信断などで実際にローカル操作へ復帰したことまでは保証せず、失敗時はメッセージを表示します。

接続直後の0.5秒待ちと調整方式は変更していません。β・Q解析、スキャン機能は追加していません。
今回の確認は模擬機器で行っており、実機でのSCPI動作確認は未実施です。
