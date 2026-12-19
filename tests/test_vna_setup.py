"""VNAの実機へ接続せず、設定判定と起動時分岐を検証する。"""
import argparse
import ast
from contextlib import redirect_stdout
import io
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch
from test_run_storage import ROOT, VERSIONS
import test_run_storage as storage


class VNASetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        quiet = redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def modules(self, base):
        return storage.StorageTests.modules(self, base)

    def configured_vna(self, module):
        # Derive responses from the actual setup_vna commands, not the check constants.
        znb = Mock()
        values, traces = {}, {}
        def write(command):
            sense = re.fullmatch(r"SENSe(\d+):([^ ]+) (.+)", command)
            if sense:
                ch, parameter, value = sense.groups()
                match = re.fullmatch(r"([0-9.eE+-]+)(GHz|MHz|kHz|Hz)?", value)
                number, unit = match.groups()
                values[f"SENSe{ch}:{parameter}?"] = str(float(number) *
                    {None:1, "Hz":1, "kHz":1e3, "MHz":1e6, "GHz":1e9}[unit])
            trace = re.fullmatch(r"CALCulate(\d+):PARameter:SDEFine '([^']+)', '([^']+)'", command)
            if trace:
                ch, name, parameter = trace.groups()
                traces.setdefault(ch, []).extend([name, parameter])
        def query(command):
            if command == "SYSTem:ERRor?":
                return "0,No error"
            if ":PARameter:CATalog?" in command:
                ch = re.search(r"CALCulate(\d+)", command).group(1)
                return "'" + ",".join(traces[ch]) + "'"
            return values[command]
        znb.write.side_effect = write
        znb.query.side_effect = query
        module.setup_vna(znb)
        znb.reset_mock()
        return znb, values, traces

    def test_real_setup_commands_match_check_constants_and_check_only_reads(self):
        for base in VERSIONS:
            _, vna, _ = self.modules(base)
            znb, _, _ = self.configured_vna(vna)
            self.assertTrue(vna.is_setup(znb))
            znb.write.assert_not_called()

    def test_each_sweep_condition_and_trace_mismatch(self):
        for base in VERSIONS:
            _, vna, _ = self.modules(base)
            for channel in range(1,5):
                for parameter in ("FREQuency:CENTer", "FREQuency:SPAN", "SWEep:POINts", "BANDwidth"):
                    znb, values, _ = self.configured_vna(vna)
                    key = f"SENSe{channel}:{parameter}?"
                    values[key] = str(float(values[key]) + 10000)
                    self.assertFalse(vna.is_setup(znb), (base, channel, parameter))
                znb, _, traces = self.configured_vna(vna)
                traces[str(channel)][1] = "S22"
                self.assertFalse(vna.is_setup(znb))

    def test_catalog_quote_variants_and_order(self):
        for base in VERSIONS:
            _, vna, _ = self.modules(base)
            for style in ("none", "whole_double", "each_double", "each_single", "reversed"):
                znb, _, traces = self.configured_vna(vna)
                normal = znb.query.side_effect
                def query(command):
                    if ":PARameter:CATalog?" not in command:
                        return normal(command)
                    ch = re.search(r"CALCulate(\d+)", command).group(1)
                    tokens = traces[ch]
                    if style == "whole_double": return '"' + ",".join(tokens) + '"'
                    if style == "each_double": return ",".join('"'+t+'"' for t in tokens)
                    if style == "each_single": return ",".join("'"+t+"'" for t in tokens)
                    if style == "reversed":
                        tokens = [t for pair in list(zip(tokens[::2],tokens[1::2]))[::-1] for t in pair]
                    return ",".join(tokens)
                znb.query.side_effect = query
                self.assertTrue(vna.is_setup(znb), (base,style))

    def test_failed_and_nonfinite_queries_require_setup(self):
        for base in VERSIONS:
            _, vna, _ = self.modules(base)
            for response in ("nan", "inf", "bad value"):
                znb, values, _ = self.configured_vna(vna)
                values["SENSe1:FREQuency:CENTer?"] = response
                self.assertFalse(vna.is_setup(znb))
            znb = Mock()
            znb.query.side_effect = TimeoutError("no reply")
            self.assertFalse(vna.is_setup(znb))
            znb.write.assert_not_called()

    def test_single_measurement_setup_skip_and_force_flags(self):
        for base in VERSIONS:
            source = ast.parse((base / "test_main.py").read_text())
            main = next(n for n in source.body if isinstance(n, ast.FunctionDef) and n.name == "main")
            for ready, argv in ((True, ["test_main.py", "sample"]),
                                (False, ["test_main.py"]),
                                (True, ["test_main.py", "--setup", "sample"]),
                                (True, ["test_main.py", "sample", "--setup"])):
                vna = Mock()
                znb, rm = Mock(), Mock()
                vna.get_vna_resource.return_value = znb
                vna.is_setup.return_value = ready
                vna.disconnect_vna.side_effect = lambda device, manager: (device.close() if device is not None else None, manager.close())
                ns = {"argparse":argparse, "vna_tools":vna,
                      "pyvisa":types.SimpleNamespace(ResourceManager=lambda *a:rm)}
                exec(compile(ast.Module(body=[main],type_ignores=[]),"main","exec"),ns)
                with patch.object(sys,"argv",argv): ns["main"]()
                self.assertEqual(vna.setup_vna.call_count, int(not ready or "--setup" in argv))
                if "--setup" in argv: vna.is_setup.assert_not_called()
                suffix = "sample" if "sample" in argv else "data"
                vna.measure_and_save.assert_called_once_with(znb,suffix)
                vna.disconnect_vna.assert_called_once_with(znb,rm)
                znb.close.assert_called_once()
                rm.close.assert_called_once()

    def test_controller_setup_skip_and_force(self):
        for base in VERSIONS:
            h,vna,_ = self.modules(base)
            for ready,force in ((True,False),(False,False),(True,True)):
                ns = storage.StorageTests.controller_namespace(self,base,h,vna)
                znb,rm,consumer=Mock(),Mock(),Mock()
                consumer.poll.side_effect=KeyboardInterrupt()
                ns["pyvisa"] = types.SimpleNamespace(ResourceManager=lambda *a:rm)
                service = types.SimpleNamespace(get_vna_resource=lambda *a:znb,
                           setup_vna=Mock(), is_setup=Mock(return_value=ready), disconnect_vna=vna.disconnect_vna)
                ns["vna_tools"]=service
                ns["create_consumer"]=lambda:consumer
                ns["run_controller"](Mock(),force_setup=force)
                self.assertEqual(service.setup_vna.call_count,int(not ready or force))
                if force: service.is_setup.assert_not_called()
                znb.close.assert_called_once()


    def test_formats_smith_markers_and_scale_changes_do_not_reset_sweeps(self):
        for base in VERSIONS:
            _, vna, _ = self.modules(base)
            for scale, expected_s11, expected_s21 in (("linear","MLINear","MLINear"),
                                                       ("db","MLOGarithmic","MLOGarithmic"),
                                                       ("swr","SWR","MLINear")):
                znb = Mock()
                znb.query.return_value="0,No error"
                vna.setup_vna(znb,scale=scale)
                writes=[c.args[0] for c in znb.write.call_args_list]
                self.assertEqual(sum(":MARKer" in c and ":X " in c for c in writes),24)
                self.assertIn("CALCulate2:MARKer1:X 1897.1MHz", writes)
                self.assertIn("CALCulate2:MARKer2:X 1897.4MHz", writes)
                self.assertIn("CALCulate2:MARKer3:X 1897.7MHz", writes)
                self.assertIn("CALCulate4:MARKer2:X 2565.9MHz", writes)
                selected=None
                for command in writes:
                    if ":PARameter:SELect " in command: selected=command.split("'")[1]
                    if ":FORMat " in command:
                        fmt=command.split()[-1]
                        expected="SMITh" if selected in ("Trc3","Trc8") else (
                            expected_s21 if selected in ("Trc2","Trc5","Trc7","Trc10") else expected_s11)
                        self.assertEqual(fmt,expected)
                znb.reset_mock()
                vna.set_display_scale(znb,scale)
                writes=[c.args[0] for c in znb.write.call_args_list]
                self.assertFalse(any("SENSe" in c or "DELete" in c or "SDEFine" in c for c in writes))
                vna.set_display_scale(znb,"linear")
                self.assertIn("DISPlay:WINDow1:TRACe1:Y:SCALe:BOTTom 0",
                              [c.args[0] for c in znb.write.call_args_list])
            znb=Mock()
            with self.assertRaises(ValueError): vna.setup_vna(znb,scale="bad")
            znb.write.assert_not_called()

    def test_csv_values_are_independent_of_display_scale(self):
        from test_run_storage import VNA, read_rows
        for base in VERSIONS:
            _,vna,_=self.modules(base)
            baseline=None
            for scale in ("linear","db","swr"):
                znb=VNA()
                vna.setup_vna(znb,scale=scale)
                path=Path(vna.measure_and_save(znb))
                rows=read_rows(path)
                if baseline is None: baseline=rows
                else: self.assertEqual(rows,baseline)

    def test_disconnect_ren_fallback_and_close_even_when_commands_fail(self):
        for base in VERSIONS:
            _,vna,_=self.modules(base)
            operation=object()
            constants=types.SimpleNamespace(RenLineOperation=types.SimpleNamespace(address_gtl=operation))
            vna.pyvisa.constants=constants
            znb,rm=Mock(),Mock()
            vna.disconnect_vna(znb,rm)
            znb.control_ren.assert_called_once_with(operation)
            self.assertNotIn(unittest.mock.call("@LOC"),znb.write.call_args_list)
            znb,rm=Mock(),Mock()
            znb.control_ren.side_effect=RuntimeError("REN unsupported")
            vna.disconnect_vna(znb,rm)
            znb.write.assert_any_call("@LOC")
            znb,rm=Mock(),Mock()
            znb.write.side_effect=RuntimeError("disconnected")
            znb.control_ren.side_effect=RuntimeError("disconnected")
            znb.close.side_effect=RuntimeError("close failed")
            vna.disconnect_vna(znb,rm)
            znb.close.assert_called_once()
            rm.close.assert_called_once()
            rm=Mock()
            vna.disconnect_vna(None,rm)
            rm.close.assert_called_once()

    def test_measurement_cli_display_only_and_cleanup_on_measurement_error(self):
        for base in VERSIONS:
            tree=ast.parse((base/"test_main.py").read_text())
            main=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="main")
            _,vna,_=self.modules(base)
            znb,rm=Mock(),Mock()
            service=Mock()
            service.get_vna_resource.return_value=znb
            service.is_setup.return_value=True
            service.disconnect_vna.side_effect=lambda device,manager:vna.disconnect_vna(device,manager)
            ns={"argparse":argparse,"vna_tools":service,
                "pyvisa":types.SimpleNamespace(ResourceManager=lambda *a:rm)}
            exec(compile(ast.Module(body=[main],type_ignores=[]),"main","exec"),ns)
            with patch.object(sys,"argv",["test_main.py","--scale","dB","sample"]): ns["main"]()
            service.setup_vna.assert_not_called()
            service.set_display_scale.assert_called_once_with(znb,"db")
            service.measure_and_save.side_effect=RuntimeError("measurement failed")
            with patch.object(sys,"argv",["test_main.py"]):
                with self.assertRaises(RuntimeError): ns["main"]()
            self.assertEqual(service.disconnect_vna.call_count,2)
            self.assertEqual(rm.close.call_count,2)

    def test_controller_cleanup_on_setup_and_consumer_creation_failure(self):
        for base in VERSIONS:
            h,vna,_=self.modules(base)
            for where in ("connect","setup","consumer","consumer_close"):
                ns=storage.StorageTests.controller_namespace(self,base,h,vna)
                znb,rm,consumer=Mock(),Mock(),Mock()
                service=types.SimpleNamespace(get_vna_resource=Mock(return_value=znb),
                    is_setup=Mock(return_value=False), setup_vna=Mock(), disconnect_vna=vna.disconnect_vna)
                ns["pyvisa"]=types.SimpleNamespace(ResourceManager=lambda *a:rm)
                ns["vna_tools"]=service
                ns["create_consumer"]=Mock(return_value=consumer)
                consumer.poll.side_effect=KeyboardInterrupt()
                if where=="connect": service.get_vna_resource.side_effect=RuntimeError("connection failed")
                elif where=="setup": service.setup_vna.side_effect=RuntimeError("setup failed")
                elif where=="consumer": ns["create_consumer"].side_effect=RuntimeError("consumer failed")
                else: consumer.close.side_effect=RuntimeError("close failed")
                with self.assertRaises(RuntimeError): ns["run_controller"](Mock())
                rm.close.assert_called_once()
                if where!="connect": znb.close.assert_called_once()


    def test_failed_connection_handles_are_closed_before_retry(self):
        for base in VERSIONS:
            _,vna,_=self.modules(base)
            bad,good,rm=Mock(),Mock(),Mock()
            bad.query.side_effect=TimeoutError("IDN failed")
            rm.open_resource.side_effect=[bad,good]
            with patch.object(vna.time,"sleep") as sleep:
                self.assertIs(vna.get_vna_resource(rm,"fake"),good)
                self.assertEqual(sleep.call_count,3)  # 初回待ち、再試行待ち、2回目待ち
            bad.close.assert_called_once()
            good.close.assert_not_called()

    def test_failed_acquisition_restores_all_continuous_sweeps(self):
        for base in VERSIONS:
            _,vna,_=self.modules(base)
            znb=Mock()
            znb.query.side_effect=RuntimeError("sweep failed")
            with self.assertRaises(RuntimeError): vna.measure_and_save(znb)
            for ch in range(1,5): znb.write.assert_any_call(f"INITiate{ch}:CONTinuous ON")

    def test_frequency_command_to_tuning_and_saved_final_plot(self):
        from functools import partial
        from test_run_storage import load
        for base in VERSIONS:
            for mode,target in (("TM110",1.8974),("TM210",2.5659)):
                with self.subTest(base=base,mode=mode):
                    h,vna,piezo=self.modules(base)
                    producer=Mock()
                    with patch.dict(sys.modules,{"kafka":types.SimpleNamespace(KafkaProducer=lambda **kw:producer)}):
                        command=load(base/"frequency_command.py")
                    sender=command.FrequencyCommandProducer()
                    sender.send_target(mode,target*1e6)
                    message=producer.send.call_args.kwargs["value"]
                    sender.close()
                    with patch.dict(sys.modules,{"vna_tools":vna,"piezo_tools":piezo}):
                        tune=load(base/"tune_piezo.py")
                    axis=1 if mode=="TM110" else 2
                    atc=Mock()
                    steps={1:0,2:0}
                    atc.get_position.side_effect=lambda a:piezo.INITIAL_POSITION[a]+steps[a]*1e-6
                    def move(a,n,delay): steps[a]+=n
                    atc.move_by_steps.side_effect=move
                    znb=Mock()
                    def query(command):
                        if "STIMulus?" in command:
                            f=target*1e9-100000+steps[axis]*1000
                            return f"{f-2500},{f},{f+2500}"
                        if "SDATa" in command: return "0.2,0,0.01,0,0.2,0"
                        return "0"
                    znb.query.side_effect=query
                    ns=storage.StorageTests.controller_namespace(self,base,h,vna)
                    received_mode,received_frequency=ns["parse_command"](message)
                    self.assertEqual((received_mode,received_frequency),(mode,target))
                    n,folder=h.get_run_directory()
                    result=tune.tune_piezo(atc,znb,received_frequency,mode=received_mode,
                        wait_time=0,max_iterations=3,save_callback=partial(ns["save_vna_data"],run_num=n))
                    self.assertEqual(result,target)
                    self.assertEqual(steps[axis],100)
                    self.assertEqual(len(list(folder.glob("*_combined_*.csv"))),2)
                    self.assertEqual(len(list(folder.glob("*_final.png"))),1)
                    self.assertEqual(len(list((folder/"raw_data").glob("*.csv"))),2)


if __name__ == "__main__":
    unittest.main()
