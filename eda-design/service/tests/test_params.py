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
    json.dump({"schemaVersion": 2, "parts": parts}, tmp, ensure_ascii=False)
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
        self.assertEqual(st["schema_version"], 2)
        self.assertEqual(st["count"], 21)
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
    def _cap(self, curve, status="collected"):
        return ParamRecord(**_base(kind="capacitor", value="10uF",
                                   tolerance="±10%", dc_bias=curve,
                                   dc_bias_status=status))

    def test_interpolation(self):
        rec = self._cap([[0, 1.0], [3.3, 0.5]])
        ratio, status = rec.dc_bias_factor(1.65)
        self.assertEqual(status, "ok")
        self.assertAlmostEqual(ratio, 0.75)

    def test_missing_curve_is_not_one(self):
        rec = self._cap(None, status="no_part_specific_curve")
        ratio, status = rec.dc_bias_factor(3.3)
        self.assertIsNone(ratio)
        self.assertIn("未采集", status)

    def test_out_of_range(self):
        rec = self._cap([[0, 1.0], [3.3, 0.5]])
        ratio, status = rec.dc_bias_factor(5.0)
        self.assertIsNone(ratio)
        self.assertIn("超出", status)


class TestAudit(unittest.TestCase):
    def test_real_table_audit_gate(self):
        au = ParamTable().audit()
        self.assertTrue(au["ok"], au["hard"])
        self.assertGreaterEqual(au["coverage"]["known_pct"], 0.80)

    def test_missing_curve_is_flagged(self):
        au = ParamTable().audit()
        self.assertTrue(any("C15850" in w and "偏压曲线" in w for w in au["warn"]))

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


if __name__ == "__main__":
    unittest.main()
