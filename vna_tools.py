import pyvisa
import math
import csv
import time
import statistics

import run_number
from run_number import next_run_number

# カラーコードの定義
RED = "\033[91m"
GREEN = "\033[92m"
RESET = "\033[0m"

VNA_RESOURCE = "TCPIP0::192.168.12.4::inst0::INSTR"

def get_vna_resource(rm, resource_string, max_retries=3):
  for i in range(max_retries):
    znb = None
    try:
      print(f"Connecting... ({i+1}/{max_retries})")
      znb = rm.open_resource(resource_string)
      time.sleep(0.5)
      znb.query("*IDN?")
      print(f"{GREEN}Connected successfully!{RESET}")
      return znb
    except Exception as e:
      if znb is not None:
        try:
          znb.close()
        except Exception as close_error:
          print(f"{RED}Failed connection close: {close_error}{RESET}")
      print(f"\033[91mConnection attempt {i+1} failed: {e}\033[0m")
      if i < max_retries - 1:
        wait_time = 0.5
        print(f"Retrying in {wait_time}s...")
        time.sleep(wait_time)
      else:
        print("Maximum retry attempts reached.")
        raise e

def set_marker(znb, ch, trc_name, mk_num, freq_str):
  """指定したトレースにマーカーを置き、周波数を設定する"""
  znb.write(f"CALCulate{ch}:PARameter:SELect '{trc_name}'")
  znb.write(f"CALCulate{ch}:MARKer{mk_num}:STATe ON")
  znb.write(f"CALCulate{ch}:MARKer{mk_num}:X {freq_str}")

# setup_vnaと一致すべき掃引条件: 中心Hz、幅Hz、点数、IF帯域幅Hz。
# 表示・マーカー・校正は is_setup の判定対象外。
SETUP_SENSE = {
  1: (1.92e9, 100e6, 801, 100e3),
  2: (1.8974e9, 4e6, 1601, 10e3),
  3: (2.59e9, 100e6, 801, 100e3),
  4: (2.5659e9, 4e6, 1601, 10e3),
}
# トレース名・Sパラメータ・表示種別を一か所に定義。
SETUP_LAYOUT = {
  1: (("Trc1", "S11", "s11"), ("Trc2", "S21", "s21")),
  2: (("Trc3", "S11", "smith"), ("Trc4", "S11", "s11"), ("Trc5", "S21", "s21")),
  3: (("Trc6", "S11", "s11"), ("Trc7", "S21", "s21")),
  4: (("Trc8", "S11", "smith"), ("Trc9", "S11", "s11"), ("Trc10", "S21", "s21")),
}
SETUP_TRACES = {ch: {name: parameter for name, parameter, _ in traces}
                for ch, traces in SETUP_LAYOUT.items()}
DISPLAY_LAYOUT = (
  (1, ("Trc1", "Trc2")), (2, ("Trc3",)), (3, ("Trc4", "Trc5")),
  (4, ("Trc6", "Trc7")), (5, ("Trc8",)), (6, ("Trc9", "Trc10")),
)
# マーカー1=下限、2=中心、3=上限。
NU12_RANGE = ("1897.1MHz", "1897.4MHz", "1897.7MHz")
NU34_RANGE = ("2565.6MHz", "2565.9MHz", "2566.2MHz")
MARKER_LAYOUT = {
  1: (("Trc1", "Trc2"), NU12_RANGE),
  2: (("Trc4", "Trc5"), NU12_RANGE),
  3: (("Trc6", "Trc7"), NU34_RANGE),
  4: (("Trc8", "Trc9"), NU34_RANGE),
}
MEASURE_TRACES = (
  (1, "Trc1", "Trc2", "110_Wide"),
  (2, "Trc4", "Trc5", "110_Narrow"),
  (3, "Trc6", "Trc7", "210_Wide"),
  (4, "Trc9", "Trc10", "210_Narrow"),
)
# S11形式、S21形式、S11縦軸範囲、S21縦軸範囲。表示だけを変更する。
DISPLAY_SCALES = {
  "linear": ("MLINear", "MLINear", (0, 1), (0, 0.05)),
  "db": ("MLOGarithmic", "MLOGarithmic", (-45, 0), (-45, 0)),
  "swr": ("SWR", "MLINear", (1, 10), (0, 0.05)),
}


def is_setup(znb):
  """掃引条件とトレースが従来のsetup_vnaと一致すればTrue。読み出しのみ。

  不一致・非数値・通信エラーはFalseとする。表示形式やマーカーは調べない。
  """
  try:
    for ch, (center, span, points, ifbw) in SETUP_SENSE.items():
      raw = znb.query(f"CALCulate{ch}:PARameter:CATalog?").strip()
      if raw.startswith("'") and raw.endswith("'") and raw.count("'") == 2:
        raw = raw[1:-1]
      tokens = next(csv.reader([raw], skipinitialspace=True))
      if len(tokens) == 1 and "," in tokens[0]:
        tokens = next(csv.reader(tokens, skipinitialspace=True))
      tokens = [token.strip().strip("\"'") for token in tokens]
      if len(tokens) % 2 or len(tokens) != 2 * len(SETUP_TRACES[ch]):
        return False
      if dict(zip(tokens[::2], tokens[1::2])) != SETUP_TRACES[ch]:
        return False
      actual = (
        float(znb.query(f"SENSe{ch}:FREQuency:CENTer?")),
        float(znb.query(f"SENSe{ch}:FREQuency:SPAN?")),
        float(znb.query(f"SENSe{ch}:SWEep:POINts?")),
        float(znb.query(f"SENSe{ch}:BANDwidth?")),
      )
      expected = (center, span, points, ifbw)
      if actual[2] != points or not all(
          math.isfinite(value) and math.isclose(value, target, rel_tol=1e-6)
          for value, target in zip(actual, expected)):
        return False
    return True
  except Exception as e:
    print(f"{RED}VNA setup check failed: {e}{RESET}")
    return False

def set_display_scale(znb, scale="linear"):
  """表示だけを線形/dB/SWRへ変更する。掃引条件・校正・保存値は変更しない。"""
  scale = scale.lower()
  if scale not in DISPLAY_SCALES:
    raise ValueError('scale must be "linear", "db" or "swr"')
  s11_format, s21_format, s11_range, s21_range = DISPLAY_SCALES[scale]
  formats = {"s11": s11_format, "s21": s21_format, "smith": "SMITh"}
  for ch, traces in SETUP_LAYOUT.items():
    for name, _, kind in traces:
      znb.write(f"CALCulate{ch}:PARameter:SELect '{name}'")
      znb.write(f"CALCulate{ch}:FORMat {formats[kind]}")
  # 別形式から戻したときにも古い縦軸範囲が残らないよう、上下限を設定する。
  for win, traces in DISPLAY_LAYOUT:
    if len(traces) == 2:
      for index, (bottom, top) in enumerate((s11_range, s21_range), start=1):
        znb.write(f"DISPlay:WINDow{win}:TRACe{index}:Y:SCALe:BOTTom {bottom}")
        znb.write(f"DISPlay:WINDow{win}:TRACe{index}:Y:SCALe:TOP {top}")


def setup_vna(znb, scale="linear"):
  """従来の掃引条件・トレースを設定。scaleは表示だけに適用する。"""
  if scale.lower() not in DISPLAY_SCALES:
    raise ValueError('scale must be "linear", "db" or "swr"')
  print("Setting up VNA...")
  znb.timeout = 10000
  for ch, (center, span, points, ifbw) in SETUP_SENSE.items():
    znb.write(f"CONFigure:CHANnel{ch}:STATe ON")
    znb.write(f"INITiate{ch}:CONTinuous ON")
    znb.write(f"CALCulate{ch}:PARameter:DELete:ALL")
    znb.write(f"SENSe{ch}:FREQuency:CENTer {center}")
    znb.write(f"SENSe{ch}:BANDwidth {ifbw}")
    znb.write(f"SENSe{ch}:FREQuency:SPAN {span}")
    znb.write(f"SENSe{ch}:SWEep:POINts {points}")
    for name, parameter, _ in SETUP_LAYOUT[ch]:
      znb.write(f"CALCulate{ch}:PARameter:SDEFine '{name}', '{parameter}'")
  for win, traces in DISPLAY_LAYOUT:
    znb.write(f"DISPlay:WINDow{win}:STATE ON")
    for index, name in enumerate(traces, start=1):
      znb.write(f"DISPlay:WINDow{win}:TRACe{index}:FEED '{name}'")
  set_display_scale(znb, scale)
  for ch, (traces, frequencies) in MARKER_LAYOUT.items():
    for name in traces:
      for number, frequency in enumerate(frequencies, start=1):
        set_marker(znb, ch, name, number, frequency)
  print("VNA Error Check:", znb.query("SYSTem:ERRor?"))


def disconnect_vna(znb, rm=None):
  """表示更新とローカル操作への復帰を試みて切断する。各処理の失敗は表示する。"""
  if znb is not None:
    try:
      znb.write("SYSTem:DISPlay:UPDate ON")
    except Exception as e:
      print(f"{RED}Display update ON failed: {e}{RESET}")
    try:
      znb.control_ren(pyvisa.constants.RenLineOperation.address_gtl)
    except Exception:
      try:
        znb.write("@LOC")
      except Exception as e:
        print(f"{RED}Go to local failed: {e}{RESET}")
    try:
      znb.close()
    except Exception as e:
      print(f"{RED}VNA close failed: {e}{RESET}")
  if rm is not None:
    try:
      rm.close()
    except Exception as e:
      print(f"{RED}ResourceManager close failed: {e}{RESET}")


def _query_floats(znb, command):
  return [float(x) for x in znb.query(command).strip().split(',')]


def fetch_freqs(znb, ch):
  """周波数軸 [Hz] を読み出す。"""
  return _query_floats(znb, f"CALCulate{ch}:DATA:STIMulus?")


def fetch_sdata(znb, ch, trc_name):
  """トレースの複素データを読み出す。"""
  vals = _query_floats(znb, f"CALCulate{ch}:DATA:TRACe? '{trc_name}', SDATa")
  return [complex(vals[i*2], vals[i*2+1]) for i in range(len(vals)//2)]


def amplitudes(data):
  """従来と同じhypotで振幅を計算する。"""
  return [math.hypot(z.real, z.imag) for z in data]


def fetch_amp_phase(znb, ch, trc_name):
  """線形振幅と位相 [deg]。画面の表示形式には依存しない。"""
  data = fetch_sdata(znb, ch, trc_name)
  return amplitudes(data), [math.degrees(math.atan2(z.imag, z.real)) for z in data]


def measure_and_save(znb, suffix_arg="data", sub_dir=None, run_num=None):
  """10回測定して、このコード一式の data/日付/RunXXXXXX/ に保存する。

  run_num省略時は新Runを確保。指定時は既存Runへ追加（日付をまたいでも同じ場所）。
  sub_dirは互換性のため維持し、Runフォルダ内のサブフォルダを指定する。
  CSVの戻り値は保存先の絶対パス。測定・CSVの列構成は従来どおり。
  """
  run_num, run_dir = run_number.get_run_directory(run_num)
  output_dir = run_dir
  if sub_dir:
    output_dir = (run_dir / sub_dir).resolve()
    if run_dir.resolve() not in output_dir.parents and output_dir != run_dir.resolve():
      raise ValueError("sub_dir must stay inside the Run directory")
  znb.timeout = 60000
  
  try:
    for ch in range(1, 5):
      znb.write(f"INITiate{ch}:CONTinuous OFF")
    znb.write("FORMat:DATA ASCii")
  
    data_store = {
      1: {'s11_a': [], 's11_p': [], 's21_a': [], 's21_p': []},
      2: {'s11_a': [], 's11_p': [], 's21_a': [], 's21_p': []},
      3: {'s11_a': [], 's11_p': [], 's21_a': [], 's21_p': []},
      4: {'s11_a': [], 's11_p': [], 's21_a': [], 's21_p': []}
    }
  
    config = [(ch, s11, s21) for ch, s11, s21, _ in MEASURE_TRACES]
    num_measurements = 10

    for m in range(num_measurements):
      print(f"Measuring... ({m+1}/{num_measurements})")
      for ch in range(1, 5):
        znb.write(f"INITiate{ch}:IMMediate")
      znb.query("*OPC?")

      for ch, t1, t2 in config:
        a1, p1 = fetch_amp_phase(znb, ch, t1)
        a2, p2 = fetch_amp_phase(znb, ch, t2)
        data_store[ch]['s11_a'].append(a1)
        data_store[ch]['s11_p'].append(p1)
        data_store[ch]['s21_a'].append(a2)
        data_store[ch]['s21_p'].append(p2)

    freqs = {}
    for ch, _, _ in config:
      freqs[ch] = fetch_freqs(znb, ch)

  finally:
    # 取得途中の例外・Ctrl+Cでも全chの連続掃引への復帰を試みる。
    for ch in range(1, 5):
      try:
        znb.write(f"INITiate{ch}:CONTinuous ON")
      except Exception as e:
        print(f"{RED}Ch{ch} continuous sweep ON failed: {e}{RESET}")

  print("VNA Error Check:", znb.query("SYSTem:ERRor?"))

  # --- CSV書き出し（既存ファイルは上書きしない）---
  names = {ch: name for ch, _, _, name in MEASURE_TRACES}
  
  with run_number.open_measurement_files(output_dir, run_num, suffix_arg) as files:
    summary_filename, summary_file, raw_filename, raw_file = files
    with summary_file as f:
      writer = csv.writer(f)
      header = ['Measurement_Mode', 'Frequency [Hz]']
      for s_type in ['S11', 'S21']:
        header += [f'{s_type}_Amp_Mean', f'{s_type}_Amp_Err', f'{s_type}_Phase_Mean', f'{s_type}_Phase_Err']
      writer.writerow(header)
      for ch, t1, t2 in config:
        ch_freqs = freqs[ch]
        ch_data = data_store[ch]
        for i in range(len(ch_freqs)):
          row = [names[ch], ch_freqs[i]]
          for s_base in ['s11', 's21']:
            for s_type in ['_a', '_p']:
              samples = [run[i] for run in ch_data[s_base + s_type]]
              row.append(statistics.mean(samples))
              row.append(statistics.stdev(samples))
          writer.writerow(row)
    print(f"Summary saved to: {summary_filename}")

    with raw_file as f:
      writer = csv.writer(f)
      writer.writerow(['Measurement_Mode', 'Measurement_Count', 'Frequency [Hz]', 'S11_Amp', 'S11_Phase', 'S21_Amp', 'S21_Phase'])
      for ch, _, _ in config:
        ch_freqs = freqs[ch]
        ch_data = data_store[ch]
        for m_idx in range(num_measurements):
          for i in range(len(ch_freqs)):
            row = [names[ch], m_idx + 1, ch_freqs[i], ch_data['s11_a'][m_idx][i], ch_data['s11_p'][m_idx][i], ch_data['s21_a'][m_idx][i], ch_data['s21_p'][m_idx][i]]
            writer.writerow(row)
  print(f"Raw data saved to: {raw_filename}")
  return summary_filename

def find_min_freq(znb, ch, trc_name, threshold=0.5):
  """S11の振幅が threshold 以下の範囲内で最小値となる周波数を返す。

  Parameters
  ----------
  znb        : VNAリソース
  ch         : チャンネル番号 (1〜4)
  trc_name   : S11のトレース名 (例: 'Trc1')
  threshold  : 探索対象とする振幅の上限 (デフォルト: 0.5)
               振幅 <= threshold の点のうち最小値を探す

  Returns
  -------
  freq_min   : 最小値の周波数 [Hz]、条件を満たす点がなければ None
  amp_min    : その振幅値、条件を満たす点がなければ None
  """
  freqs = fetch_freqs(znb, ch)
  amps = amplitudes(fetch_sdata(znb, ch, trc_name))

  # threshold 以下のデータのみ抽出
  candidates = [(f, a) for f, a in zip(freqs, amps) if a <= threshold]

  if not candidates:
    print(f"{RED}[find_s11_min_freq] Ch{ch} '{trc_name}': "
          f"振幅 <= {threshold} の点が見つかりませんでした。{RESET}")
    return None, None

  freq_min, amp_min = min(candidates, key=lambda x: x[1])
  print(f"{GREEN}[find_s11_min_freq] Ch{ch} '{trc_name}': "
        f"最小振幅 = {amp_min:.6f} @ {freq_min/1e6:.4f} MHz{RESET}")
  return freq_min, amp_min
