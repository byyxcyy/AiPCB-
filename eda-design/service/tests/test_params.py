"""参数表测试：unknown 语义、溯源、条件可比性、偏压曲线、审计门禁。"""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path

from eda_design import report
from eda_design.params import ParamError, ParamRecord, ParamTable, parse_tolerance
from eda_design.topologies import rc_lpf


def _write_table(parts: list[dict]) -> Path:
    tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    json.dump({"schemaVersion": 3, "parts": parts}, tmp, ensure_ascii=False)
    tmp.close()
    return Path(tmp.name)


def _base(lcsc="C1", **over):
    item = {
        "lcsc": lcsc, "mpn": "X", "kind": "resistor", "value": "1kΩ",
        "tolerance": "±1%", "conditions": {"package": "0603"},
        "source": "test", "fetched_at": "2026-12-10",
    }
    item.update(over)
    return item


class TestToleranceParse(unittest.TestCase):
    def test_percent(self):
        self.assertAlmostEqual(parse_tolerance("±1%"), 0.01)
        self.assertAlmostEqual(parse_tolerance("±0.25%"), 0.0025)
        self.assertAlmostEqual(parse_tolerance("±20%"), 0.20)
        self.assertAlmostEqual(parse_tolerance("1%"), 0.01)

    def test_ppm(self):
        self.assertAlmostEqual(parse_tolerance("±10ppm"), 1e-5)

    def test_unknown_is_none_not_zero(self):
        self.assertIsNone(parse_tolerance(None))

    def test_bad_raises(self):
        with self.assertRaises(ParamError):
            parse_tolerance("±1V")


class TestValidation(unittest.TestCase):
    def test_real_table_loads(self):
        table = ParamTable()
        st = table.stats()
        self.assertEqual(st["schema_version"], 3)
        self.assertEqual(st["count"], 24)
        self.assertGreaterEqual(st["known_pct"], 0.80)
        self.assertEqual(st["applicable_known_pct"], 1.0)

    def test_missing_value_is_rejected(self):
        path = _write_table([_base(value=None)])
        with self.assertRaises(ParamError):
            ParamTable(path)

    def test_duplicate_lcsc_is_rejected(self):
        path = _write_table([_base("C1"), _base("C1")])
        with self.assertRaises(ParamError):
            ParamTable(path)

    def test_bad_tolerance_is_rejected(self):
        path = _write_table([_base(tolerance="1V")])
        with self.assertRaises(ParamError):
            ParamTable(path)

    def test_value_spec_mismatch_is_rejected(self):
        path = _write_table([_base(value="1kΩ",
                                   specs={"resistance_ohm": 2200.0})])
        with self.assertRaises(ParamError):
            ParamTable(path)


class TestUnknownSemantics(unittest.TestCase):
    def test_unknown_tolerance_not_known(self):
        rec = ParamRecord(**_base(tolerance=None))
        self.assertFalse(rec.known)
        self.assertIsNone(rec.tolerance_frac)
        self.assertTrue(rec.tolerance_applies)

    def test_require_known_raises(self):
        path = _write_table([_base(tolerance=None)])
        table = ParamTable(path)
        with self.assertRaises(ParamError):
            table.require_known_tolerance("C1")

    def test_led_tolerance_not_applicable(self):
        rec = ParamRecord(**_base(kind="led", value="red", tolerance=None))
        self.assertFalse(rec.tolerance_applies)
        self.assertFalse(rec.known)


class TestComparability(unittest.TestCase):
    def test_same_value_different_condition_raises(self):
        table = ParamTable()
        # 都是 100nF，但 0402/16V 与 0603/50V：条件不同，不可横比
        with self.assertRaises(ParamError):
            table.assert_comparable("C1525", "C14663")

    def test_different_value_raises(self):
        table = ParamTable()
        with self.assertRaises(ParamError):
            table.assert_comparable("C15849", "C1779")

    def test_same_kind_same_value_comparable(self):
        rec_a = ParamRecord(**_base("C1"))
        rec_b = ParamRecord(**_base("C2", mpn="Y"))
        table = ParamTable.__new__(ParamTable)   # 只测比较逻辑，不读文件
        table.records = {"C1": rec_a, "C2": rec_b}
        table.assert_comparable("C1", "C2")


class TestBiasCurve(unittest.TestCase):
    META = {
        "method": "vendor_web_datasheet_json",
        "axis": "delta_c_percent",
        "conditions": {"temperature_c": 25.0, "frequency_hz": 1000.0,
                       "ac_level_vrms": 1.0},
        "source_url": "https://example.invalid/part", "fetched_at": "2026-12-10",
    }

    def _cap(self, curve, with_meta=True, **over):
        kw = dict(kind="capacitor", value="10uF", tolerance="±10%", dc_bias=curve)
        if with_meta:
            kw["dc_bias_meta"] = dict(self.META)
        kw.update(over)
        return ParamRecord(**_base(**kw))

    def test_interpolation(self):
        rec = self._cap([[0, 1.0], [3.3, 0.5]])
        ratio, status = rec.dc_bias_factor(1.65)
        self.assertEqual(status, "ok")
        self.assertAlmostEqual(ratio, 0.75)

    def test_missing_curve_is_not_one(self):
        rec = self._cap(None, dc_bias_status="no_part_specific_curve")
        ratio, status = rec.dc_bias_factor(3.3)
        self.assertIsNone(ratio)
        self.assertIn("未采集", status)

    def test_out_of_range(self):
        rec = self._cap([[0, 1.0], [3.3, 0.5]])
        ratio, status = rec.dc_bias_factor(5.0)
        self.assertIsNone(ratio)
        self.assertIn("超出", status)

    def test_conditions_are_human_readable(self):
        self.assertEqual(self._cap([[0, 1.0]]).dc_bias_conditions(), "25℃ / 1kHz / 1Vrms")
        rec = self._cap([[0, 1.0]], dc_bias_meta={"conditions": {"frequency_hz": 1e6}})
        self.assertEqual(rec.dc_bias_conditions(), "1MHz")

    # ---- 真实参数表里的曲线 ----

    def test_every_collected_curve_is_traceable(self):
        table = ParamTable()
        with_curve = [r for r in table.records.values() if r.has_dc_bias]
        self.assertEqual(len(with_curve), 10, "10 只三星电容应有曲线")
        for rec in with_curve:
            meta = rec.dc_bias_meta
            self.assertTrue(meta.get("source_url"), rec.lcsc)
            self.assertTrue(meta.get("conditions"), rec.lcsc)
            self.assertTrue(meta.get("fetched_at"), rec.lcsc)
            self.assertEqual(len(meta.get("curve_sha256", "")), 64, rec.lcsc)
            self.assertEqual(meta.get("points"), len(rec.dc_bias), rec.lcsc)
            self.assertEqual(rec.dc_bias_status, "vendor_datasheet_curve", rec.lcsc)

    def test_collected_curves_are_well_formed(self):
        for rec in ParamTable().records.values():
            if not rec.has_dc_bias:
                continue
            xs, rs = [p[0] for p in rec.dc_bias], [p[1] for p in rec.dc_bias]
            self.assertEqual(xs[0], 0.0, rec.lcsc)
            self.assertAlmostEqual(rs[0], 1.0, places=6, msg=rec.lcsc)
            self.assertTrue(all(b > a for a, b in zip(xs, xs[1:])), rec.lcsc)
            self.assertTrue(all(0 < r <= 1.5 for r in rs), rec.lcsc)
            rated = float(str(rec.conditions["voltage_rating"]).rstrip("V"))
            self.assertAlmostEqual(xs[-1], rated, places=6, msg=rec.lcsc)

    def test_c0g_has_no_bias_derating(self):
        """Class I（C0G）在偏压下不降容；这条能证明 ΔC 轴没读反。"""
        rec = ParamTable().require("C26409")          # 100pF C0G 0402 50V
        self.assertTrue(all(r == 1.0 for _, r in rec.dc_bias))

    def test_high_cap_x5r_does_derate(self):
        """Class II 高容值在额定电压下必然大幅降容，与 C0G 形成对照。"""
        table = ParamTable()
        for lcsc in ("C15849", "C19702", "C15850", "C602037", "C1779"):
            rec = table.require(lcsc)
            ratio, status = rec.dc_bias_factor(rec.dc_bias_range[1])
            self.assertEqual(status, "ok", lcsc)
            self.assertLess(ratio, 0.2, f"{lcsc} 额定电压下仍 >20%，曲线可疑")

    def test_pinned_values(self):
        """钉住几个点：数据被误改/重取时报警，而不是悄悄漂移。"""
        table = ParamTable()
        cases = [("C19702", 5.0, 0.283), ("C15850", 5.0, 0.497),
                 ("C602037", 3.3, 0.630), ("C1779", 3.3, 0.839)]
        for lcsc, v, want in cases:
            got, _ = table.require(lcsc).dc_bias_factor(v)
            self.assertAlmostEqual(got, want, places=3, msg=f"{lcsc}@{v}V")

    # ---- 不合格的曲线必须被拒（ADR-002） ----

    def test_curve_without_source_is_rejected(self):
        part = _base("C9", kind="capacitor", value="10uF", tolerance="±10%",
                     dc_bias=[[0, 1.0], [3.3, 0.5]])
        with self.assertRaises(ParamError) as ctx:
            ParamTable(_write_table([part]))
        self.assertIn("source_url", str(ctx.exception))

    def test_non_monotonic_curve_is_rejected(self):
        part = self._part_with_curve([[0, 1.0], [5.0, 0.5], [3.3, 0.6]])
        with self.assertRaises(ParamError) as ctx:
            ParamTable(_write_table([part]))
        self.assertIn("严格递增", str(ctx.exception))

    def test_curve_must_start_at_zero(self):
        part = self._part_with_curve([[0.5, 1.0], [3.3, 0.6]])
        with self.assertRaises(ParamError) as ctx:
            ParamTable(_write_table([part]))
        self.assertIn("必须从 0V 起", str(ctx.exception))

    def test_curve_ratio_out_of_bounds_is_rejected(self):
        part = self._part_with_curve([[0, 1.0], [3.3, 2.0]])
        with self.assertRaises(ParamError) as ctx:
            ParamTable(_write_table([part]))
        self.assertIn("保持率", str(ctx.exception))

    def test_single_point_curve_is_rejected(self):
        part = self._part_with_curve([[0, 1.0]])
        with self.assertRaises(ParamError) as ctx:
            ParamTable(_write_table([part]))
        self.assertIn("至少 2 个点", str(ctx.exception))

    def _part_with_curve(self, curve):
        return _base("C9", kind="capacitor", value="10uF", tolerance="±10%",
                     dc_bias=curve, dc_bias_meta=dict(self.META))


class TestAudit(unittest.TestCase):
    def test_real_table_audit_gate(self):
        au = ParamTable().audit()
        self.assertTrue(au["ok"], au["hard"])
        self.assertGreaterEqual(au["coverage"]["known_pct"], 0.80)

    def test_missing_curve_is_flagged(self):
        au = ParamTable().audit()
        # 唯一还缺曲线的电容：跨厂商的 100nF（YAGEO），仍是显式缺口
        self.assertTrue(any("C14663" in w and "偏压曲线" in w for w in au["warn"]))
        # 已采集的不许再被当成缺口
        self.assertFalse(any("C15850" in w and "偏压曲线" in w for w in au["warn"]))

    def test_bias_coverage_in_stats(self):
        st = ParamTable().stats()
        self.assertEqual(st["capacitors"], 11)
        self.assertEqual(st["with_dc_bias"], 10)

    def test_missing_source_is_hard(self):
        path = _write_table([_base(source=None)])
        table = ParamTable(path)
        au = table.audit()
        self.assertFalse(au["ok"])
        self.assertTrue(any("不可追溯" in h for h in au["hard"]))

    def test_low_coverage_is_hard(self):
        parts = [_base(f"C{i}", tolerance=None) for i in range(3)]
        parts.append(_base("C9"))
        table = ParamTable(_write_table(parts))
        au = table.audit()
        self.assertFalse(au["ok"])


class TestProvenance(unittest.TestCase):
    def test_every_real_record_traceable(self):
        for rec in ParamTable().records.values():
            self.assertTrue(rec.has_source, rec.lcsc)
            self.assertTrue(rec.comparable, rec.lcsc)
            self.assertTrue(rec.datasheet, rec.lcsc)
            if not rec.has_datasheet_pages:
                self.assertTrue(rec.datasheet.get("note"), rec.lcsc)

    def test_provenance_fields(self):
        p = ParamTable().require("C21190").provenance("R")
        self.assertEqual(p["lcsc"], "C21190")
        self.assertEqual(p["tolerance"], "±1%")
        self.assertEqual(p["datasheet_pages"], [2, 5, 6])
        self.assertEqual(len(p["datasheet_sha256"]), 64)
        self.assertEqual(p["fetched_at"], "2026-12-10")

    def test_numeric_value_from_specs(self):
        self.assertAlmostEqual(ParamTable().require("C21190").numeric_value(), 1000)
        self.assertAlmostEqual(ParamTable().require("C14663").numeric_value(), 1e-7)


class TestFixedPartSolve(unittest.TestCase):
    def test_fixed_r_uses_that_value(self):
        r = rc_lpf.solve(fc=1000, rs=100, rl=1e6, r_fixed=1000)
        self.assertEqual(r.R, 1000)
        self.assertNotEqual(r.feasibility, "infeasible")
        self.assertTrue(any("绑定真实器件" in w for w in r.warnings))

    def test_fixed_both_reports_offset(self):
        r = rc_lpf.solve(fc=1000, rs=100, rl=1e6, r_fixed=1000, c_fixed=100e-9)
        self.assertEqual(r.R, 1000)
        self.assertEqual(r.C, 100e-9)
        self.assertAlmostEqual(r.fc_actual, 1448.45, places=1)
        self.assertTrue(any("偏离目标" in w for w in r.warnings))


class TestReportSection(unittest.TestCase):
    def test_params_section_present(self):
        table = ParamTable()
        parts = [table.require("C21190").provenance("R")]
        rep = report.design_report({"topology": "rc_lpf", "warnings": []},
                                   {"params": parts,
                                    "tolerances": {"R": {"display": "±1%",
                                                         "source": "参数表 C21190"}}})
        md = report.to_markdown(rep)
        self.assertIn("## 参数出处", md)
        self.assertIn("C21190", md)
        self.assertIn("## 容差来源", md)
        self.assertIn("p.2,5,6", md)

    def test_curve_present_not_flagged_as_missing(self):
        rec = ParamRecord(**_base("C9", kind="capacitor", value="10uF",
                                  tolerance="±10%", dc_bias=[[0, 1.0], [3.3, 0.6]]))
        rep = report.design_report({"topology": "rc_lpf", "warnings": []},
                                   {"params": [rec.provenance("C")]})
        md = report.to_markdown(rep)
        self.assertNotIn("缺曲线", md)
        self.assertIn("直流偏压降容", md)

    def test_operating_point_section(self):
        rep = report.design_report(
            {"topology": "rc_lpf", "warnings": []},
            {"operating_point": {
                "bias": {"voltage_v": 5.0, "factor": 0.283,
                         "c_nominal_f": 1e-5, "c_effective_f": 2.83e-6,
                         "c_nominal_human": "10uF",
                         "lcsc": "C19702", "mpn": "CL10A106KP8NNNC",
                         "curve_conditions": "25℃ / 1kHz", "interpolation": "linear",
                         "source_url": "https://example/x", "curve_sha256": "a" * 64,
                         "note": "确定性乘子"},
                "temperature_c": 85.0, "tempco_ppm_per_c": 100,
                "temperature_extra_fraction": 0.006,
                "temperature_note": "电阻温漂进 MC"}})
        md = report.to_markdown(rep)
        self.assertIn("## 工作点：偏压与温度", md)
        self.assertIn("10uF → 2.83uF", md)
        self.assertIn("85 ℃", md)
        self.assertIn("偏压降容（已按 5V 工作点乘入", md)

    def test_distribution_line_in_tolerance_section(self):
        rep = report.design_report(
            {"topology": "rc_lpf", "warnings": []},
            {"tolerances": {"R": {"display": "±1%", "source": "参数表",
                                  "dist": "normal（规格限 = 3σ，截断）",
                                  "dist_source": "工程假设"}}})
        md = report.to_markdown(rep)
        self.assertIn("分布: normal", md)
        self.assertIn("工程假设", md)

    def test_canvas_deck_section(self):
        info = {
            "page": {"uuid": "P1", "label": "P1"},
            "mapping": {"R1": "R3", "R2": "R4"},
            "canvas_deck": {"path": "out/deck/x/canvas.cir"},
            "criteria": [
                {"name": "canvas_structure", "value": "同构",
                 "limit": "节点可改名后等价", "pass": True},
            ],
            "verdict": "match",
        }
        rep = report.design_report({"topology": "divider", "warnings": []},
                                   {"canvas_deck": info})
        md = report.to_markdown(rep)
        self.assertIn("## 画布网表", md)
        self.assertIn("canvas_structure", md)
        self.assertIn("同一个电路", md)


if __name__ == "__main__":
    unittest.main()
