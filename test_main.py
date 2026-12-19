import pyvisa
import argparse
import vna_tools


def main():
  parser = argparse.ArgumentParser(description="VNAを10回測定してCSVに保存する")
  parser.add_argument("suffix", nargs="?", default="data", help="ファイル名の末尾")
  parser.add_argument("--setup", action="store_true", help="設定済みでもVNAを再設定する")
  parser.add_argument("--scale", type=str.lower, choices=("linear", "db", "swr"),
                      default=None, help="VNAの表示形式（設定済みなら表示のみ変更）")
  args = parser.parse_args()
  rm = pyvisa.ResourceManager('@py')
  znb = None
  try:
    try:
      znb = vna_tools.get_vna_resource(rm, vna_tools.VNA_RESOURCE)
    except Exception as e:
      print("Connection Failed:", e)
      return
    if args.setup or not vna_tools.is_setup(znb):
      vna_tools.setup_vna(znb, scale=args.scale or "linear")
    else:
      print("VNAは設定済みなのでsetupを省略します（再設定は --setup）")
      if args.scale is not None:
        vna_tools.set_display_scale(znb, args.scale)
    vna_tools.measure_and_save(znb, args.suffix)
  finally:
    vna_tools.disconnect_vna(znb, rm)


if __name__ == "__main__":
  main()
