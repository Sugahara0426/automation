"""コード一式ごとの data/、通しRun番号、上書きしない測定ファイルを管理する。

Linux/macOS向け。data/ の .run_number.lock は同時採番の競合を防ぐため残す。
番号はファイルとRunフォルダの両方から調べ、失敗した実行の空Runも再利用しない。
"""
from contextlib import contextmanager
import datetime
import fcntl
import operator
from pathlib import Path
import re

DATA_DIR = Path(__file__).resolve().parent / "data"
RUN_FILE_PATTERN = re.compile(r"Run(\d+)_")
RUN_DIR_PATTERN = re.compile(r"Run(\d+)$")


def _root(data_root):
    return DATA_DIR if data_root is None else Path(data_root).resolve()


def _number(value):
    if isinstance(value, bool):
        raise ValueError("run_num must be a positive integer")
    try:
        value = operator.index(value)
    except TypeError as exc:
        raise ValueError("run_num must be a positive integer") from exc
    if value < 1:
        raise ValueError("run_num must be a positive integer")
    return value


def run_files(data_root=None):
    """data以下の旧3桁を含むRunファイルを (番号, パス文字列) で返す。"""
    return [(int(m.group(1)), str(p)) for p in _root(data_root).rglob("*")
            if p.is_file() and (m := RUN_FILE_PATTERN.match(p.name))]


def _run_directories(root):
    return [(int(m.group(1)), p) for p in root.rglob("*")
            if p.is_dir() and (m := RUN_DIR_PATTERN.fullmatch(p.name))]


def next_run_number(data_root=None):
    """次番号の参照のみ。新しいRunの確保には get_run_directory() を使う。"""
    root = _root(data_root)
    numbers = [n for n, _ in run_files(root)] + [n for n, _ in _run_directories(root)]
    return max(numbers, default=0) + 1


def get_run_directory(run_num=None, data_root=None):
    """新Runを確保、または既存Runへ追加するため (番号, Path) を返す。

    既存のRunフォルダは日付をまたいで検索する。同番号のフォルダが複数ある
    場合は誤った保存先を選ばずエラーにする。旧ファイルは移動・改名しない。
    """
    if run_num is not None:
        run_num = _number(run_num)
    root = _root(data_root)
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".run_number.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if run_num is None:
                run_num = next_run_number(root)
            existing = [p for n, p in _run_directories(root) if n == run_num]
            if len(existing) > 1:
                raise RuntimeError(f"Run{run_num:06d} has multiple directories: {existing}")
            if existing:
                return run_num, existing[0]
            folder = root / datetime.datetime.now().strftime("%Y%m%d") / f"Run{run_num:06d}"
            folder.mkdir(parents=True, exist_ok=False)
            return run_num, folder
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


@contextmanager
def open_measurement_files(output_dir, run_num, suffix_arg="data", kind="vna"):
    """CSV一式を排他的に新規作成。衝突時は両CSVに同じ _2, _3… を付ける。

    VNAでは対応する通常PNG・final PNGの既存名も衝突対象にする。
    途中で失敗したファイルも残し、後続保存で上書きしない。
    戻り値は (summary名, summaryストリーム, raw名, rawストリーム)。
    """
    run_num = _number(run_num)
    suffix_arg = str(suffix_arg)
    if "/" in suffix_arg or "\\" in suffix_arg:
        raise ValueError("suffix_arg must be a filename suffix, not a path")
    if kind not in ("vna", "piezo"):
        raise ValueError("kind must be vna or piezo")
    folder = Path(output_dir)
    raw_dir = folder / "raw_data"
    raw_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"Run{run_num:06d}_{datetime.datetime.now():%H%M%S}"
    summary_kind, raw_kind = ("combined", "raw") if kind == "vna" else ("piezo", "piezo_raw")
    attempt = 1
    while True:
        extra = "" if attempt == 1 else f"_{attempt}"
        summary = folder / f"{prefix}_{summary_kind}_{suffix_arg}{extra}.csv"
        raw = raw_dir / f"{prefix}_{raw_kind}_{suffix_arg}{extra}.csv"
        attempt += 1
        if kind == "vna" and (summary.with_suffix(".png").exists() or
                              summary.with_name(summary.stem + "_final.png").exists()):
            continue
        try:
            summary_file = summary.open("x", newline="")
        except FileExistsError:
            continue
        try:
            raw_file = raw.open("x", newline="")
        except BaseException as exc:
            summary_file.close()
            summary.unlink()  # この呼び出しが確保した未記入ファイルだけを削除する
            if isinstance(exc, FileExistsError):
                continue
            raise
        break
    try:
        yield str(summary), summary_file, str(raw), raw_file
    finally:
        raw_file.close()
        summary_file.close()
