"""実機・Kafka不要: python3 -m unittest discover -s tests -p test_run_storage.py"""
import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import csv
import datetime
from functools import partial
import importlib.util
import io
import math
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = (ROOT, ROOT / "202610beamtime_1port")


def load(path):
    spec = importlib.util.spec_from_file_location("storage_test_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FrozenDate(datetime.datetime):
    @classmethod
    def now(cls):
        return cls(2026, 11, 13, 15, 30, 0)


class VNA:
    def __init__(self):
        self.sweeps = 0
        self.writes = []

    def write(self, command):
        self.writes.append(command)

    def query(self, command):
        if command == "*OPC?":
            self.sweeps += 1
            return "1"
        if "SDATa" in command:
            return f"{self.sweeps},0,0,{2*self.sweeps}"
        if "STIMulus" in command:
            return "1897400000,1897402500"
        return "0,No error"


def read_rows(path):
    with path.open() as stream:
        return list(csv.DictReader(stream))


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.silence = redirect_stdout(io.StringIO())
        self.silence.__enter__()
        self.addCleanup(self.silence.__exit__, None, None, None)

    def modules(self, base):
        helper = load(base / "run_number.py")
        helper.DATA_DIR = (Path(self.tmp.name) / base.name / "data").resolve()
        dependencies = {"run_number": helper, "pyvisa": types.ModuleType("pyvisa"),
                        "anc350_linux": types.SimpleNamespace(ANC350=Mock())}
        with patch.dict(sys.modules, dependencies):
            vna = load(base / "vna_tools.py")
            piezo = load(base / "piezo_tools.py")
        return helper, vna, piezo

    def test_relocated_folder_and_unrelated_working_directory(self):
        for i, base in enumerate(VERSIONS):
            with self.subTest(base=base):
                folder = Path(self.tmp.name) / f"beamtime_{i}" / "arbitrary_name"
                folder.mkdir(parents=True)
                (folder / "run_number.py").write_bytes((base / "run_number.py").read_bytes())
                helper = load(folder / "run_number.py")
                old = Path.cwd()
                try:
                    os.chdir(self.tmp.name)
                    _, saved = helper.get_run_directory()
                finally:
                    os.chdir(old)
                self.assertEqual(saved.parent.parent, (folder / "data").resolve())

    def test_legacy_numbers_empty_runs_and_append_across_dates(self):
        for base in VERSIONS:
            with self.subTest(base=base):
                h, _, _ = self.modules(base)
                old = h.DATA_DIR / "20200101" / "Run007"
                old.mkdir(parents=True)
                legacy = old / "Run007_120000_piezo_old.csv"
                legacy.write_text("old data")
                with patch.object(h.datetime, "datetime", FrozenDate):
                    self.assertEqual(h.get_run_directory(7), (7, old))
                    n, folder = h.get_run_directory()
                    self.assertEqual(n, 8)
                    self.assertEqual(folder, h.DATA_DIR / "20261113" / "Run000008")
                    self.assertEqual(h.get_run_directory()[0], 9)
                self.assertEqual(legacy.read_text(), "old data")
                self.assertEqual(h.next_run_number(), 10)

    def test_concurrent_allocation_and_independent_versions(self):
        for base in VERSIONS:
            h, _, _ = self.modules(base)
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: h.get_run_directory()[0], range(8)))
            self.assertEqual(sorted(results), list(range(1, 9)))

    def test_invalid_and_ambiguous_run_numbers(self):
        for base in VERSIONS:
            h, _, _ = self.modules(base)
            for invalid in (0, -1, 1.5, "1", True):
                with self.assertRaises(ValueError):
                    h.get_run_directory(invalid)
            for day in ("20200101", "20200102"):
                (h.DATA_DIR / day / "Run000003").mkdir(parents=True)
            with self.assertRaises(RuntimeError):
                h.get_run_directory(3)

    def test_file_pair_collisions_png_raw_and_partial_failure(self):
        for base in VERSIONS:
            with self.subTest(base=base):
                h, _, _ = self.modules(base)
                n, folder = h.get_run_directory()
                with patch.object(h.datetime, "datetime", FrozenDate):
                    (folder / "Run000001_153000_combined_same_final.png").write_bytes(b"existing png")
                    raw_dir = folder / "raw_data"
                    raw_dir.mkdir()
                    raw = raw_dir / "Run000001_153000_raw_same_2.csv"
                    raw.write_text("existing raw")
                    with h.open_measurement_files(folder, n, "same") as (summary, f, rawname, rf):
                        self.assertTrue(summary.endswith("same_3.csv"))
                        self.assertTrue(rawname.endswith("same_3.csv"))
                        f.write("summary")
                        rf.write("raw")
                    with self.assertRaises(RuntimeError):
                        with h.open_measurement_files(folder, n, "same") as (partial_name, f, _, _):
                            f.write("partial")
                            raise RuntimeError("disk/write error")
                    with h.open_measurement_files(folder, n, "same") as (next_name, _, _, _):
                        self.assertNotEqual(partial_name, next_name)
                self.assertEqual(Path(partial_name).read_text(), "partial")
                self.assertEqual(raw.read_text(), "existing raw")
                self.assertEqual(Path(summary).read_text(), "summary")

    def test_vna_csv_values_raw_sweeps_same_run_and_subdir(self):
        for base in VERSIONS:
            with self.subTest(base=base):
                h, vna, _ = self.modules(base)
                n, folder = h.get_run_directory()
                znb = VNA()
                with patch.object(h.datetime, "datetime", FrozenDate):
                    first = Path(vna.measure_and_save(znb, "same", run_num=n))
                    second = Path(vna.measure_and_save(VNA(), "same", run_num=n))
                self.assertEqual(first.parent, folder)
                self.assertTrue(second.name.endswith("same_2.csv"))
                rows = read_rows(first)
                self.assertEqual(len(rows), 8)
                self.assertEqual(rows[0]["Measurement_Mode"], "110_Wide")
                self.assertEqual(float(rows[0]["S11_Amp_Mean"]), 5.5)
                self.assertAlmostEqual(float(rows[0]["S11_Amp_Err"]), math.sqrt(55/6))
                self.assertEqual(float(rows[1]["S11_Amp_Mean"]), 11)
                self.assertEqual(float(rows[1]["S11_Phase_Mean"]), 90)
                self.assertEqual(float(rows[1]["S21_Phase_Mean"]), 90)
                raw = next((folder / "raw_data").glob("*same.csv"))
                self.assertEqual(len(read_rows(raw)), 80)
                self.assertEqual(znb.sweeps, 10)
                self.assertEqual(len([c for c in znb.writes if c.endswith(":IMMediate")]), 40)
                self.assertEqual(Path(vna.measure_and_save(VNA(), "sub", "nested", run_num=n)).parent, folder / "nested")
                self.assertNotEqual(Path(vna.measure_and_save(VNA())).parent, folder)

    def test_piezo_and_vna_share_run_and_preserve_measurements(self):
        for base in VERSIONS:
            h, vna, piezo = self.modules(base)
            n, folder = h.get_run_directory()
            atc = Mock()
            atc.get_position.side_effect = [[0, .004, .002], [0, .006, .004]]
            atc.get_voltage.return_value = [30, 30, 30]
            atc.get_frequency.return_value = [1500, 1500, 1500]
            atc.get_offset.return_value = [0, 0, 0]
            atc.get_status.return_value = [[], ["running"], []]
            means = piezo.measure_and_save(atc, run_num=n, num_measurements=2, interval=0)
            self.assertEqual(means, [0, .005, .003])
            rows = read_rows(next(folder.glob("*_piezo_data.csv")))
            self.assertAlmostEqual(float(rows[1]["Position_Err [m]"]), math.sqrt(2)*.001)
            self.assertEqual(rows[1]["Status"], "running")
            self.assertEqual(Path(vna.measure_and_save(VNA(), run_num=n)).parent, folder)
            self.assertEqual(h.next_run_number(), 2)

    def controller_namespace(self, base, h, vna):
        # Extract functions without importing Kafka or executing module-level chdir.
        name = "frequency_controller.py" if base == ROOT else "frequency_controller_1port.py"
        tree = ast.parse((base / name).read_text())
        functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
        plot = Mock()
        plot.gca.return_value.transAxes = object()
        plot.savefig.side_effect = lambda stream, **kw: stream.write(b"test plot")
        ns = dict(csv=csv, os=os, plt=plot, vna_tools=vna, run_number=h,
                  partial=partial, TUNING_TOLERANCE_KHZ=10, VNA_RESOURCE="fake",
                  KAFKA_SERVER="fake", KAFKA_TOPIC="fake")
        exec(compile(ast.Module(body=functions, type_ignores=[]), str(base/name), "exec"), ns)
        return ns

    def test_controller_plot_pair_final_labels_and_overwrite_guard(self):
        for base in VERSIONS:
            h, vna, _ = self.modules(base)
            ns = self.controller_namespace(base, h, vna)
            n, folder = h.get_run_directory()
            with patch.object(h.datetime, "datetime", FrozenDate):
                for _ in range(2):
                    frequency = ns["save_vna_data"](VNA(), "TM110", 1.8974, 0, 1.8974, run_num=n)
                    self.assertEqual(frequency, 1.8974)
            pngs = list(folder.glob("*_final.png"))
            self.assertEqual(len(pngs), 2)
            for png in pngs:
                self.assertTrue(png.with_name(png.name.replace("_final.png", ".csv")).exists())
                self.assertEqual(png.read_bytes(), b"test plot")
            title = ns["plt"].title.call_args.args[0]
            self.assertIn("(Final)", title)
            if base != ROOT:
                self.assertIn("1port", title)
            # Reusing an externally supplied CSV must not overwrite its existing PNG.
            csvname = str(pngs[0].with_name(pngs[0].name.replace("_final.png", ".csv")))
            with patch.object(vna, "measure_and_save", return_value=csvname):
                with self.assertRaises(FileExistsError):
                    ns["save_vna_data"](VNA(), "TM110", 1.8974, 0, 1.8974, run_num=n)

    def test_controller_one_run_per_command_and_failed_run_not_reused(self):
        for base in VERSIONS:
            h, vna, _ = self.modules(base)
            ns = self.controller_namespace(base, h, vna)
            znb, rm = Mock(), Mock()
            ns["pyvisa"] = types.SimpleNamespace(ResourceManager=lambda *a: rm)
            ns["vna_tools"] = types.SimpleNamespace(get_vna_resource=lambda *a:znb, setup_vna=Mock(), is_setup=Mock(return_value=False), disconnect_vna=vna.disconnect_vna)
            messages = [types.SimpleNamespace(value={"command":"tune", "mode":mode, "target_frequency":f})
                        for mode,f in [("TM110",1.8974),("TM210",2.5659)]]
            consumer = Mock()
            consumer.poll.side_effect = [{0:messages}, KeyboardInterrupt()]
            ns["create_consumer"] = lambda:consumer
            ns["notify_slack"] = Mock()
            ns["VNA_NARROW_RANGE"] = {"TM110":{"min_ghz":1.8954,"max_ghz":1.8994},
                                      "TM210":{"min_ghz":2.5639,"max_ghz":2.5679}}
            callbacks = []
            ns["save_vna_data"] = Mock()
            def tune(**kw):
                cb = kw["save_callback"]
                callbacks.append(cb)
                cb(tuning_index=0)
                cb(tuning_index=1)
                if len(callbacks) == 1:
                    raise RuntimeError("tuning failed")
                return kw["target_f0"]
            ns["tune_piezo"] = tune
            ns["run_controller"](Mock())
            self.assertEqual([cb.keywords["run_num"] for cb in callbacks], [1, 2])
            self.assertEqual([c.kwargs["run_num"] for c in ns["save_vna_data"].call_args_list], [1,1,2,2])
            self.assertEqual(h.next_run_number(), 3)
            consumer.close.assert_called_once()
            znb.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
