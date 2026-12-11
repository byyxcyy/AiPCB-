"""LDO 稳定性（v0.14）：ESR 曲线、芯片库、压差/结温/窗口判据、CLI 与报告。"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from tracelab import cli, ldo, report, server
from tracelab.chips import ChipError, LdoTable, pin_fingerprint
from tracelab.params import ParamError, ParamTable
from tracelab.topologies import ldo_stability


def _esr_meta(**over):
    meta = {
        "method": "test",
        "conditions": {"temperature_c": 25, "dc_bias_v": 0, "ac_level_vrms": 0},
        "source_url": "https://example.invalid/part",
        "fetched_at": "2026-12-10",
        "curve_sha256": "0" * 64,
    }
    meta.update(over)
    return meta


def _cap_record(**over):
    rec = {
        "lcsc": "C1", "mpn": "TESTCAP", "kind": "capacitor", "value": "10uF",
        "tolerance": "±10%", "conditions": {"package": "0805"},
        "esr": [[100.0, 0.05], [1e5, 0.01], [1e7, 0.02]],
        "esr_meta": _esr_meta(),
        "source": "test", "fetched_at": "2026-12-10",
    }
    rec.update(over)
    return rec


def _write_table(parts: list[dict]) -> Path:
    tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    json.dump({"schemaVersion": 3, "parts": parts}, tmp, ensure_ascii=False)
    tmp.close()
    return Path(tmp.name)


def _write_ldos(chips: list[dict]) -> Path:
    tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    json.dump({"schemaVersion": 2, "chips": chips}, tmp, ensure_ascii=False)
    tmp.close()
    return Path(tmp.name)


def _ldo_record(**over):
    rec = {
        "lcsc": "C9", "mpn": "TESTLDO", "manufacturer": "T", "kind": "ldo",
        "package": "SOT-23-5",
        "vout_v": 3.3, "vout_tol_frac": 0.01,
        "vin_min_v": 2.5, "vin_max_v": 16.0,
        "iout_max_a": 1.0, "iq_a": 6e-5, "iq_max_a": 9.5e-5,
        "dropout_points": [[0.8, 1.3], [1.0, 1.4]],
        "dropout_condition": "max",
        "theta_ja_c_per_w": 77.7, "theta_ja_conditions": "JEDEC",
        "tj_max_c": 125, "tj_min_c": -40,
        "cout_min_uf": 1.0, "cout_max_uf": 220.0,
        "cout_effective_min_uf": 0.5,
        "esr_min_ohm": 0.002, "esr_max_ohm": 0.5,
        "stability_condition": "TJ=-40..125",
        "symbolUuid": "sym-test",
        "pinCount": 4,
        "pins": {"vin": ["3"], "vout": ["2", "4"], "gnd": ["1"]},
        "pin_names": {"1": "GND", "2": "VOUT", "3": "VIN", "4": "VOUT"},
        "requiredStraps": {}, "defaultStraps": {},
        "pinSource": {"method": "test", "deviceUuid": "dev-test",
                      "sourceSha256": "0" * 64, "fetchedAt": "2026-12-10"},
        "source": "test", "fetched_at": "2026-12-10",
    }
    rec.update(over)
    src = dict(rec.get("pinSource") or {})
    if "pinFingerprint" not in src:
        src["pinFingerprint"] = pin_fingerprint(rec["pins"], rec["pin_names"])
    rec["pinSource"] = src
    return rec


class TestEsrCurves(unittest.TestCase):
    def test_real_table_has_esr_for_all_caps(self):
        table = ParamTable()
        st = table.stats()
        self.assertEqual(st["with_esr"], 11)
        # 2026-12-11：换掉无曲线源的那颗后，所有电容都有 ESR 曲线
        self.assertTrue(table.require("C1591").has_esr)
        self.assertNotIn("缺 ESR 曲线", "\n".join(table.audit()["warn"]))

    def test_esr_at_100k_matches_vendor_curve(self):
        rec = ParamTable().require("C15850")
        value, status = rec.esr_at(1e5)
        self.assertEqual(status, "ok")
        self.assertAlmostEqual(value, 0.006407, delta=1e-5)

    def test_esr_out_of_range_is_unknown(self):
        rec = ParamTable().require("C26409")   # 100pF：曲线从 100MHz 起
        value, reason = rec.esr_at(1e5)
        self.assertIsNone(value)
        self.assertIn("超出", reason)

    def test_esr_band_finds_minimum(self):
        band = ParamTable().require("C602037").esr_band(1e4, 1e7)
        self.assertIsNotNone(band)
        self.assertLess(band["min_ohm"], 0.0025)
        self.assertAlmostEqual(band["min_ohm"], 0.002028, delta=1e-5)

    def test_curve_without_meta_is_rejected(self):
        path = _write_table([_cap_record(esr_meta={})])
        with self.assertRaises(ParamError) as ctx:
            ParamTable(path)
        self.assertIn("source_url", str(ctx.exception))

    def test_curve_without_fingerprint_is_rejected(self):
        path = _write_table([_cap_record(esr_meta=_esr_meta(curve_sha256="abc"))])
        with self.assertRaises(ParamError) as ctx:
            ParamTable(path)
        self.assertIn("curve_sha256", str(ctx.exception))

    def test_non_increasing_frequency_is_rejected(self):
        path = _write_table([_cap_record(esr=[[1e5, 0.01], [100.0, 0.05]])])
        with self.assertRaises(ParamError) as ctx:
            ParamTable(path)
        self.assertIn("严格递增", str(ctx.exception))

    def test_esr_does_not_have_to_be_monotonic(self):
        # 自谐振点两侧先降后升；要求单调会把真实曲线判废
        path = _write_table([_cap_record(
            esr=[[100.0, 0.05], [1e6, 0.002], [1e7, 0.02]])])
        table = ParamTable(path)
        self.assertTrue(table.require("C1").has_esr)

    def test_provenance_exposes_esr(self):
        p = ParamTable().require("C15850").provenance(role="C")
        self.assertTrue(p["has_esr"])
        self.assertEqual(p["esr_conditions"], "25℃ / 0Vdc / 0Vrms")
        self.assertAlmostEqual(p["esr_at_100k_ohm"], 0.006407, delta=1e-5)


class TestLdoChipTable(unittest.TestCase):
    def test_real_ldo_table_loads(self):
        table = LdoTable()
        self.assertEqual(set(table.records), {"C2867572", "C2891839"})
        tlv = table.require("C2867572")
        self.assertEqual(tlv.esr_window, (0.002, 0.5))
        self.assertIsNone(table.require("C2891839").esr_window)

    def test_dropout_is_stepwise_upper_bound(self):
        chip = LdoTable().require("C2867572")
        self.assertEqual(chip.dropout_at(0.5), (1.4, "ok"))
        self.assertEqual(chip.dropout_at(1.0), (1.4, "ok"))
        value, reason = chip.dropout_at(1.2)
        self.assertIsNone(value)
        self.assertIn("超过", reason)

    def test_half_window_is_rejected(self):
        path = _write_ldos([_ldo_record(esr_min_ohm=0.002, esr_max_ohm=None)])
        with self.assertRaises(ChipError):
            LdoTable(path)

    def test_window_without_condition_is_rejected(self):
        path = _write_ldos([_ldo_record(stability_condition="")])
        with self.assertRaises(ChipError) as ctx:
            LdoTable(path)
        self.assertIn("stability_condition", str(ctx.exception))

    def test_missing_source_is_rejected(self):
        rec = _ldo_record()
        rec.pop("source")
        path = _write_ldos([rec])
        with self.assertRaises(ChipError):
            LdoTable(path)


    def test_real_ldo_pins_match_measured_symbol(self):
        tlv = LdoTable().require("C2867572")
        self.assertEqual(tlv.pin_count, 7)
        self.assertEqual(tlv.symbol_uuid, "4a0395eaa51d4cf5889d943ccc1f3c82")
        self.assertEqual(tlv.pins["gnd"], ("3", "5"))
        self.assertEqual(tlv.pins["ep"], ("7",))
        self.assertEqual(tlv.pin_names["2"], "FB/SNS")
        self.assertEqual(tlv.required_straps, {"sns": "vout", "ep": "gnd"})
        self.assertEqual(tlv.default_straps, {"en": "vin"})
        ams = LdoTable().require("C2891839")
        self.assertEqual(ams.pin_count, 4)
        self.assertEqual(ams.pins["vout"], ("2", "4"))
        self.assertEqual(set(ams.pins), {"vin", "vout", "gnd"})
        self.assertEqual(ams.required_straps, {})

    def test_pin_count_mismatch_is_rejected(self):
        path = _write_ldos([_ldo_record(pinCount=6)])
        with self.assertRaises(ChipError) as ctx:
            LdoTable(path)
        self.assertIn("pinCount", str(ctx.exception))

    def test_dropping_ep_is_rejected(self):
        rec = _ldo_record(
            pinCount=7,
            pins={"vin": ["6"], "vout": ["1"], "gnd": ["3", "5"], "en": ["4"],
                  "sns": ["2"]},
            pin_names={"1": "OUT", "2": "FB/SNS", "3": "GND", "4": "EN",
                       "5": "GND", "6": "IN", "7": "EP"})
        path = _write_ldos([rec])
        with self.assertRaises(ChipError) as ctx:
            LdoTable(path)
        self.assertIn("EP", str(ctx.exception))

    def test_duplicate_pin_across_roles_is_rejected(self):
        rec = _ldo_record(
            pins={"vin": ["3"], "vout": ["2", "4"], "gnd": ["1"], "ep": ["1"]},
            pinCount=4)
        path = _write_ldos([rec])
        with self.assertRaises(ChipError) as ctx:
            LdoTable(path)
        self.assertIn("同时属于", str(ctx.exception))

    def test_pin_names_must_cover_all_pins(self):
        rec = _ldo_record(pin_names={"1": "GND", "2": "VOUT", "3": "VIN"})
        path = _write_ldos([rec])
        with self.assertRaises(ChipError) as ctx:
            LdoTable(path)
        self.assertIn("pin_names", str(ctx.exception))

    def test_strap_target_must_be_a_defined_role(self):
        rec = _ldo_record(requiredStraps={"sns": "vcc"})
        path = _write_ldos([rec])
        with self.assertRaises(ChipError) as ctx:
            LdoTable(path)
        self.assertIn("不是已定义角色", str(ctx.exception))

    def test_hand_edited_pin_table_is_rejected(self):
        rec = _ldo_record()
        rec["pinSource"]["pinFingerprint"] = "0" * 64
        path = _write_ldos([rec])
        with self.assertRaises(ChipError) as ctx:
            LdoTable(path)
        self.assertIn("pinFingerprint", str(ctx.exception))

    def test_empty_symbol_uuid_is_rejected(self):
        path = _write_ldos([_ldo_record(symbolUuid="")])
        with self.assertRaises(ChipError):
            LdoTable(path)

class TestLdoTopology(unittest.TestCase):
    def _part(self):
        return LdoTable().require("C2867572").to_dict()

    def test_pass_case(self):
        res = ldo_stability.solve(part=self._part(), vin=5.0, iout=0.5, ta=25.0,
                                  cout_uf=10.0, cout_eff_uf=6.955,
                                  esr_ohm=0.0064, esr_freq_hz=1e5)
        self.assertEqual(res.stability, "pass")
        self.assertAlmostEqual(res.tj_c, 91.08, delta=0.1)
        self.assertAlmostEqual(res.pd_w, 0.8505, delta=1e-3)
        self.assertEqual(res.feasibility, "ok")
        self.assertEqual(_verdict(res.requirements), "match")

    def test_esr_above_window_fails(self):
        res = ldo_stability.solve(part=self._part(), vin=5.0, iout=0.5, ta=25.0,
                                  cout_uf=10.0, cout_eff_uf=9.0,
                                  esr_ohm=7.96, esr_freq_hz=1e5)
        self.assertEqual(res.stability, "fail")
        self.assertTrue(any("上限" in e for e in res.errors))
        self.assertEqual(res.feasibility, "infeasible")

    def test_esr_below_window_fails(self):
        part = dict(self._part(), esr_window_ohm=[0.01, 0.5])
        res = ldo_stability.solve(part=part, vin=5.0, iout=0.5, ta=25.0,
                                  cout_uf=10.0, cout_eff_uf=9.0,
                                  esr_ohm=0.002, esr_freq_hz=1e5)
        self.assertEqual(res.stability, "fail")
        self.assertTrue(any("下限" in e for e in res.errors))

    def test_band_crossing_is_a_warning_not_a_failure(self):
        part = dict(self._part(), esr_window_ohm=[0.003, 0.5])
        band = {"lo_hz": 1e4, "hi_hz": 1e7, "min_ohm": 0.0024,
                "min_at_hz": 5e5, "max_ohm": 0.01, "max_at_hz": 1e4}
        res = ldo_stability.solve(part=part, vin=5.0, iout=0.5, ta=25.0,
                                  cout_uf=10.0, cout_eff_uf=9.0,
                                  esr_ohm=0.0035, esr_freq_hz=1e5, esr_band=band)
        self.assertEqual(res.stability, "pass")
        self.assertTrue(any("低于窗口下限" in w for w in res.warnings))

    def test_thin_esr_margin_warns(self):
        res = ldo_stability.solve(part=self._part(), vin=5.0, iout=0.5, ta=25.0,
                                  cout_uf=22.0, cout_eff_uf=13.86,
                                  esr_ohm=0.00203, esr_freq_hz=494e3)
        self.assertEqual(res.stability, "pass")
        self.assertTrue(any("距窗口边界仅" in w for w in res.warnings))
        self.assertEqual(res.feasibility, "warn")

    def test_no_window_is_not_evaluated(self):
        part = LdoTable().require("C2891839").to_dict()
        # 0.2A：压差/结温都过得去，只剩「没有 ESR 窗口」这一条不可评估
        res = ldo_stability.solve(part=part, vin=5.0, iout=0.2, ta=25.0,
                                  cout_uf=10.0, cout_eff_uf=9.0, esr_ohm=0.006)
        self.assertEqual(res.stability, "not_evaluated")
        self.assertEqual(res.esr_status, "not_evaluated")
        self.assertEqual(res.feasibility, "warn")
        self.assertEqual(_verdict(res.requirements), "incomplete")

    def test_thermal_failure(self):
        res = ldo_stability.solve(part=self._part(), vin=5.0, iout=0.5, ta=60.0,
                                  cout_uf=10.0, cout_eff_uf=9.0, esr_ohm=0.006)
        self.assertTrue(any("结温" in e for e in res.errors))

    def test_dropout_failure(self):
        res = ldo_stability.solve(part=self._part(), vin=4.3, iout=0.5, ta=25.0,
                                  cout_uf=10.0, cout_eff_uf=9.0, esr_ohm=0.006)
        self.assertTrue(any("压差不足" in e for e in res.errors))

    def test_effective_capacitance_failure(self):
        res = ldo_stability.solve(part=self._part(), vin=5.0, iout=0.5, ta=25.0,
                                  cout_uf=0.1, cout_eff_uf=0.0961, esr_ohm=0.34)
        self.assertTrue(any("有效输出电容" in e for e in res.errors))

    def test_vin_out_of_range(self):
        res = ldo_stability.solve(part=self._part(), vin=20.0, iout=0.1, ta=25.0,
                                  cout_uf=10.0, cout_eff_uf=9.0, esr_ohm=0.006)
        self.assertTrue(any("推荐范围" in e for e in res.errors))


class TestLdoAnalyze(unittest.TestCase):
    def test_binds_real_cap_and_bias(self):
        result, parts = ldo.analyze(part="C2867572", vin=5, iout=0.5, ta=25,
                                    cout_part="C15850")
        # v0.15 起 COUT 有独立角色（CIN/COUT/CBYP 要分开落图），不再叫 "C"
        self.assertEqual({p["role"] for p in parts}, {"U", "COUT"})
        self.assertAlmostEqual(result["cout_eff_uf"], 6.9546, delta=1e-3)
        self.assertEqual(result["stability"], "pass")
        # 5 条原有 + 1 条输入电容耐压（未绑定 → info）
        # + 1 条输入电容容值（未绑定 → info，2026-12-11 欠账批）
        self.assertEqual(len(result["margins"]), 7)

    def test_cin_below_datasheet_recommendation_warns(self):
        """手册 NOM 1µF：绑 100nF 要出 warn，但不升级成 infeasible。"""
        result, _ = ldo.analyze(part="C2867572", vin=5, iout=0.5, ta=25,
                                cout_part="C15850", cin_part="C1525")
        self.assertAlmostEqual(result["cin_uf"], 0.1, places=9)
        self.assertEqual(result["cin_uf_nom"], 1.0)
        self.assertEqual(result["feasibility"], "warn")
        self.assertTrue(any("低于手册推荐值" in w for w in result["warnings"]))
        row = next(m for m in result["margins"] if m["id"] == "cin_val")
        self.assertEqual(row["severity"], "warn")
        self.assertIn("1µF", row["limit_display"])

    def test_cin_at_recommendation_is_ok(self):
        result, _ = ldo.analyze(part="C2867572", vin=5, iout=0.5, ta=25,
                                cout_part="C15850", cin_part="C15849")
        row = next(m for m in result["margins"] if m["id"] == "cin_val")
        self.assertEqual(row["severity"], "ok")
        self.assertFalse(any("低于手册推荐值" in w for w in result["warnings"]))

    def test_ams1117_has_no_cin_recommendation(self):
        result, _ = ldo.analyze(part="C2891839", vin=5, iout=0.2, ta=25,
                                cout_part="C15850", cin_part="C15849")
        row = next(m for m in result["margins"] if m["id"] == "cin_val")
        self.assertEqual(row["kind"], "info")
        self.assertIn("手册未给", row["display"])

    def test_en_mode_ext_marks_result_and_requires_en_pin(self):
        result, _ = ldo.analyze(part="C2867572", vin=5, iout=0.5, ta=25,
                                cout_part="C15850", en_mode="ext")
        self.assertEqual(result["en_mode"], "ext")
        with self.assertRaises(ParamError):
            ldo.analyze(part="C2891839", vin=5, iout=0.2, ta=25,
                        cout_part="C15850", en_mode="ext")

    def test_esr_frequency_assumption_is_recorded(self):
        result, _ = ldo.analyze(part="C2867572", vin=5, iout=0.5, ta=25,
                                cout_part="C15850")
        self.assertTrue(result["esr_freq_assumed"])
        self.assertTrue(any("默认工程假设" in a for a in result["assumptions"]))

    def test_explicit_frequency(self):
        result, _ = ldo.analyze(part="C2867572", vin=5, iout=0.5, ta=25,
                                cout_part="C15850", esr_freq_hz=1e6,
                                esr_freq_explicit=True)
        self.assertFalse(result["esr_freq_assumed"])
        self.assertAlmostEqual(result["esr_ohm"], 0.002967, delta=1e-5)

    def test_bad_cap_kind_is_rejected(self):
        with self.assertRaises(ParamError):
            ldo.analyze(part="C2867572", vin=5, iout=0.5, ta=25,
                        cout_part="C21190")   # 电阻

    def test_unknown_ldo_is_rejected(self):
        with self.assertRaises(ChipError):
            ldo.analyze(part="C000", vin=5, iout=0.5, ta=25)


class TestLdoCli(unittest.TestCase):
    def _run(self, argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = cli.main(argv)
        return rc, buf.getvalue()

    def test_solve_passes_and_prints_window(self):
        rc, out = self._run(["solve", "--topo", "ldo_stability",
                             "--part", "C2867572", "--vin", "5",
                             "--iout", "0.5", "--ta", "25",
                             "--cout-part", "C15850"])
        self.assertEqual(rc, 0)
        self.assertIn("稳定性", out)
        self.assertIn("ESR", out)
        self.assertIn("落在手册 ESR 窗口内", out)

    def test_solve_thermal_failure_returns_2(self):
        rc, out = self._run(["solve", "--topo", "ldo_stability",
                             "--part", "C2867572", "--vin", "5",
                             "--iout", "0.5", "--ta", "60",
                             "--cout-part", "C15850"])
        self.assertEqual(rc, 2)
        self.assertIn("结温", out)

    def test_ams1117_is_not_evaluated(self):
        rc, out = self._run(["solve", "--topo", "ldo_stability",
                             "--part", "C2891839", "--vin", "5",
                             "--iout", "0.2", "--ta", "25",
                             "--cout-part", "C15850"])
        self.assertEqual(rc, 0)
        self.assertIn("不可评估", out)
        self.assertIn("稳定性", out)

    def test_missing_part_is_an_error(self):
        with self.assertRaises(ParamError) as ctx:
            cli._solve_from_args(cli.build_parser().parse_args(
                ["solve", "--topo", "ldo_stability", "--vin", "5",
                 "--iout", "0.5", "--ta", "25"]))
        self.assertIn("--part", str(ctx.exception))

    def test_temp_flag_is_refused(self):
        with self.assertRaises(ParamError):
            cli._solve_from_args(cli.build_parser().parse_args(
                ["solve", "--topo", "ldo_stability", "--part", "C2867572",
                 "--vin", "5", "--iout", "0.5", "--ta", "25", "--temp", "50"]))

    def test_simulate_refused_and_layout_demands_bindings(self):
        rc, out = self._run(["simulate", "--topo", "ldo_stability",
                             "--part", "C2867572", "--vin", "5",
                             "--iout", "0.5", "--ta", "25"])
        self.assertEqual(rc, 2)
        # 落图不再"不支持"，而是要求先绑 CIN（判据的输入 ≠ 设计的输入）
        rc, out = self._run(["layout", "--topo", "ldo_stability",
                             "--part", "C2867572", "--vin", "5",
                             "--iout", "0.5", "--ta", "25", "--page", "P"])
        self.assertEqual(rc, 2)
        self.assertIn("--cin-part", out)

    def test_params_esr(self):
        rc, out = self._run(["params", "esr", "C15850", "--freq", "100k"])
        self.assertEqual(rc, 0)
        self.assertIn("6.407mΩ", out)
        rc, out = self._run(["params", "esr", "C26409", "--freq", "100k"])
        self.assertEqual(rc, 0)
        self.assertIn("不可评估", out)

    def test_json_output_is_machine_readable(self):
        rc, out = self._run(["solve", "--topo", "ldo_stability", "--json",
                             "--part", "C2867572", "--vin", "5",
                             "--iout", "0.5", "--ta", "25",
                             "--cout-part", "C15850"])
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertEqual(payload["result"]["stability"], "pass")
        self.assertEqual(payload["result"]["part"]["lcsc"], "C2867572")


class TestLdoReportAndServer(unittest.TestCase):
    def test_report_has_ldo_section_and_no_opamp_section(self):
        result, parts = ldo.analyze(part="C2867572", vin=5, iout=0.5, ta=25,
                                    cout_part="C15850")
        md = report.to_markdown(report.design_report(
            result, {"params": parts, "topology_meta": {}}))
        self.assertIn("LDO 工作点与稳定性", md)
        self.assertIn("ESR", md)
        self.assertIn("相位裕度/环路增益", md)
        self.assertNotIn("运放规格要求", md)

    def test_report_lists_ldo_params_with_esr(self):
        result, parts = ldo.analyze(part="C2867572", vin=5, iout=0.5, ta=25,
                                    cout_part="C15850")
        md = report.to_markdown(report.design_report(
            result, {"params": parts, "topology_meta": {}}))
        self.assertIn("TLV76733DRVT", md)
        self.assertIn("6.41mΩ", md)

    def test_report_marks_missing_window(self):
        result, parts = ldo.analyze(part="C2891839", vin=5, iout=0.2, ta=25,
                                    cout_part="C15850")
        md = report.to_markdown(report.design_report(
            result, {"params": parts, "topology_meta": {}}))
        self.assertIn("手册未给 ESR 窗口", md)
        self.assertIn("不可评估", md)

    def test_server_solve_ldo(self):
        out = server._solve({"topo": "ldo_stability", "part": "C2867572",
                             "vin": "5", "iout": "0.5", "ta": "25",
                             "cout_part": "C15850"})
        self.assertEqual(out["stability"], "pass")
        self.assertEqual(out["topology"], "ldo_stability")


def _verdict(rows):
    return ldo_stability._verdict(rows)


if __name__ == "__main__":
    unittest.main()
