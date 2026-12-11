"""v0.6 新增：容差分布、偏压工作点、分压绑定、画布 deck（结构等价）。

这些测试都**不依赖 EDA**：画布数据用与 ``sch connectivity`` 同形的 fixture，
通道行为（读 JSON、失败报错）由 ``test_layout.py`` 的假 runner 覆盖。
"""

from __future__ import annotations

import argparse
import math
import unittest

from tracelab import cli, design, netlist, simulate
from tracelab.params import ParamError, ParamTable, parse_tolerance_dist
from tracelab.topologies import divider, rc_lpf


# --------------------------------------------------------------------------
# 容差分布
# --------------------------------------------------------------------------

class TestDistributionParse(unittest.TestCase):
    def test_uniform(self):
        d = parse_tolerance_dist({"kind": "uniform", "source": "只知限值"})
        self.assertEqual(d["kind"], "uniform")

    def test_normal_default_sigmas(self):
        d = parse_tolerance_dist({"kind": "normal", "source": "工程假设"})
        self.assertEqual(d["sigmas_at_limit"], 3.0)
        self.assertTrue(d["truncate"])

    def test_missing_source_is_rejected(self):
        with self.assertRaises(ParamError):
            parse_tolerance_dist({"kind": "normal"})

    def test_bad_kind_is_rejected(self):
        with self.assertRaises(ParamError):
            parse_tolerance_dist({"kind": "lognormal", "source": "x"})

    def test_sigmas_must_be_positive(self):
        with self.assertRaises(ParamError):
            parse_tolerance_dist({"kind": "normal", "sigmas_at_limit": 0,
                                  "source": "x"})

    def test_real_table_declares_distributions(self):
        table = ParamTable()
        st = table.stats()
        self.assertEqual(st["count"], 24)
        self.assertGreaterEqual(st["with_distribution"], 20)
        for rec in table.records.values():
            if rec.kind in ("resistor", "capacitor"):
                self.assertIsNotNone(rec.distribution, rec.lcsc)
                self.assertIn("假设", rec.distribution["source"])
        self.assertNotIn("未声明容差分布",
                         " ".join(table.audit()["warn"]))

    def test_sigma_is_limit_over_n(self):
        rec = ParamTable().require("C21190")
        self.assertAlmostEqual(rec.tolerance_sigma, 0.01 / 3, places=12)


# --------------------------------------------------------------------------
# Monte Carlo：分布与确定性乘子
# --------------------------------------------------------------------------

def _mc(dist_r, dist_c, n=2000, **kw):
    return simulate.monte_carlo(1000.0, 100e-9, 100.0, 1e6,
                                tol_r=0.01, tol_c=0.10, n=n, seed=7,
                                dist_r=dist_r, dist_c=dist_c, **kw)


class TestMonteCarlo(unittest.TestCase):
    def test_normal_is_narrower_than_uniform(self):
        uni = _mc({"kind": "uniform", "source": "x"},
                  {"kind": "uniform", "source": "x"})
        nor = _mc({"kind": "normal", "sigmas_at_limit": 3, "source": "x"},
                  {"kind": "normal", "sigmas_at_limit": 3, "source": "x"})
        self.assertLess(nor["spread_pct"], uni["spread_pct"] * 0.8)

    def test_seed_is_reproducible(self):
        a = _mc(None, None, n=300)
        b = _mc(None, None, n=300)
        self.assertEqual(a["fc_p05_hz"], b["fc_p05_hz"])
        self.assertEqual(a["fc_p95_hz"], b["fc_p95_hz"])

    def test_bias_shift_moves_center(self):
        base = _mc(None, None, n=1000)
        shifted = _mc(None, None, n=1000, shift_c=0.5)
        # fc ∝ 1/C：C 减半，fc 约翻倍
        self.assertAlmostEqual(shifted["fc_p50_hz"] / base["fc_p50_hz"],
                               2.0, delta=0.15)
        self.assertEqual(shifted["shifts"]["C"], 0.5)

    def test_temperature_extra_term_widens(self):
        a = _mc(None, None, n=2000)
        b = _mc(None, None, n=2000, extra_r=0.006)
        self.assertGreater(b["spread_pct"], a["spread_pct"])

    def test_default_is_uniform_and_says_so(self):
        mc = _mc(None, None, n=100)
        self.assertEqual(mc["distribution"]["R"]["kind"], "uniform")
        self.assertIn("均匀", mc["note"])


# --------------------------------------------------------------------------
# 偏压工作点（ADR-016 的接入前提）
# --------------------------------------------------------------------------

class TestBiasAssessment(unittest.TestCase):
    def test_c19702_at_5v(self):
        ass = ParamTable().require("C19702").dc_bias_assessment(5.0)
        self.assertEqual(ass["status"], "ok")
        self.assertAlmostEqual(ass["factor"], 0.283, places=3)
        self.assertIn("25℃", ass["curve_conditions"])
        self.assertIsNotNone(ass["source_url"])

    def test_missing_curve_is_not_one(self):
        # 参数表里已经没有"无曲线"的电容（2026-12-11 换料补齐），
        # 用一条合成记录守住"未采集 ≠ 1.0"的语义。
        from tracelab.params import ParamRecord
        rec = ParamRecord(lcsc="C0", mpn="X", kind="capacitor",
                          value="100nF", dc_bias=None)
        ass = rec.dc_bias_assessment(3.3)
        self.assertIsNone(ass["factor"])
        self.assertIn("未采集", ass["status"])

    def test_out_of_range_is_not_extrapolated(self):
        ass = ParamTable().require("C19702").dc_bias_assessment(12.0)
        self.assertIsNone(ass["factor"])
        self.assertIn("超出", ass["status"])

    def test_temperature_mismatch_is_refused(self):
        ass = ParamTable().require("C19702").dc_bias_assessment(5.0, 85.0)
        self.assertIsNone(ass["factor"])
        self.assertFalse(ass["temperature_ok"])
        self.assertIn("TCC", ass["status"])


def _args(**kw) -> argparse.Namespace:
    base = dict(topo="rc_lpf", bias_v=None, temp=None)
    base.update(kw)
    return argparse.Namespace(**base)


class TestOperatingPointCLI(unittest.TestCase):
    def _args(self, **kw) -> argparse.Namespace:
        base = dict(topo="rc_lpf", bias_v=None, temp=None)
        base.update(kw)
        return argparse.Namespace(**base)

    def _biased(self, bias_v=5.0, temp=None):
        """按真实流程：先解析乘子→按 C_eff 求解→再写工作点元数据。"""
        parts = [{"role": "C", "lcsc": "C19702"}]
        args = self._args(bias_v=bias_v, temp=temp)
        bias = cli._resolve_bias(args, parts)
        C_nom = 10e-6
        bias["c_nominal"] = C_nom
        res = rc_lpf.solve(fc=1000, rs=100, rl=1e6,
                           r_fixed=1000.0, c_fixed=C_nom * bias["factor"])
        result = res.to_dict()
        bias["fc_nominal"] = rc_lpf.fc_of(1000.0, C_nom, 100.0, 1e6)
        return cli._apply_operating_point(args, result, parts, bias), bias

    def test_bias_rewrites_c_and_fc(self):
        out, bias = self._biased()
        self.assertAlmostEqual(bias["factor"], 0.283, places=3)
        self.assertAlmostEqual(out["C_nominal"], 10e-6)
        self.assertAlmostEqual(out["C"], 10e-6 * bias["factor"], places=15)
        self.assertAlmostEqual(out["fc_actual_hz"],
                               rc_lpf.fc_of(1000.0, out["C"], 100.0, 1e6))
        self.assertEqual(out["C_human"], "10uF")          # BOM 仍标称
        self.assertEqual(out["C_eff_human"], "2.829uF")

    def test_bias_is_applied_before_choosing_r(self):
        """关键回归：R 必须按有效容值选，否则 fc 会偏 3.5 倍。"""
        parser = cli.build_parser()
        args = parser.parse_args([
            "solve", "--topo", "rc_lpf", "--fc", "100", "--rs", "100",
            "--rl", "1M", "--c-part", "C19702", "--bias-v", "5"])
        result, _ = cli._solve_from_args(args)
        self.assertGreater(result["R"], 400)
        self.assertAlmostEqual(result["fc_actual_hz"], 100.0, delta=1.0)

    def test_bias_without_bound_capacitor_errors(self):
        with self.assertRaises(ParamError):
            cli._resolve_bias(self._args(bias_v=5.0), [])

    def test_bias_outside_curve_range_errors(self):
        # 曲线只到 10V：12V 不可评估，不按 1.0 外推（C19702 现在是唯一
        # 一个"曲线有边界"的常用料；无曲线的料已由换料补齐）
        with self.assertRaises(ParamError) as ctx:
            cli._resolve_bias(self._args(bias_v=12.0), [{"role": "C", "lcsc": "C19702"}])
        self.assertIn("不可评估", str(ctx.exception))

    def test_temperature_without_resistor_errors(self):
        result = rc_lpf.solve(fc=1000, rs=100, rl=1e6,
                              r_fixed=1000.0, c_fixed=10e-6).to_dict()
        with self.assertRaises(ParamError):
            cli._apply_operating_point(self._args(temp=85.0), result, [], None)

    def test_temperature_only_does_not_change_nominal(self):
        result = rc_lpf.solve(fc=1000, rs=100, rl=1e6,
                              r_fixed=1000.0, c_fixed=10e-6).to_dict()
        out = cli._apply_operating_point(self._args(temp=85.0), result,
                                         [{"role": "R", "lcsc": "C21190"}], None)
        self.assertEqual(out["C"], result["C"])
        self.assertAlmostEqual(out["tempco_extra_frac"], 100e-6 * 60, places=12)
        self.assertIsNone(out["operating_point"].get("bias"))

    def test_layout_uses_effective_c_but_keeps_nominal_display(self):
        out, _bias = self._biased()
        meta = {"R": {"lcsc": "C21190", "mpn": "X", "value": "1kΩ",
                      "libraryUuid": "L", "uuid": "U"},
                "C": {"lcsc": "C19702", "mpn": "Y", "value": "10uF",
                      "libraryUuid": "L", "uuid": "U"}}
        d = design.rc_lpf_design(out, refs={"R": "R1", "C": "C1"}, part_meta=meta)
        deck = netlist.rc_lpf_deck(out["R"], out["C"], out["rs_ohm"],
                                   out["rl_ohm"], fmin=10, fmax=1e6)
        self.assertEqual(d.assert_deck_matches(deck.values), [])
        self.assertEqual(d.part("C1").display, "10uF")          # 画布 / BOM 用标称
        self.assertAlmostEqual(d.part("C1").value, out["C"])     # deck 用有效值

    def test_divider_rejects_bias(self):
        with self.assertRaises(ParamError):
            cli._resolve_bias(self._args(topo="divider", bias_v=5.0), [])


# --------------------------------------------------------------------------
# 分压：固定料值
# --------------------------------------------------------------------------

class TestDividerFixed(unittest.TestCase):
    def test_both_fixed_uses_values_as_is(self):
        r = divider.solve(vin=5, vout=3.4, rl=1e6,
                          r1_fixed=4700, r2_fixed=10000)
        self.assertEqual((r.R1, r.R2), (4700, 10000))
        self.assertAlmostEqual(r.vout_actual, 3.39052, places=4)
        self.assertFalse(any("偏离目标" in w for w in r.warnings))

    def test_one_fixed_solves_the_other(self):
        r = divider.solve(vin=5, vout=3.3, rl=1e6, r1_fixed=4700)
        self.assertEqual(r.R1, 4700)
        self.assertGreater(r.R2, 0)
        self.assertLess(abs(r.vout_actual - 3.3) / 3.3, 0.02)

    def test_bad_ratio_is_rejected_upfront(self):
        with self.assertRaises(ValueError):
            divider.solve(vin=5, vout=3.4, r1_fixed=1000, r2_fixed=0)

    def test_offset_over_two_percent_warns(self):
        r = divider.solve(vin=5, vout=3.3, rl=1e6,
                          r1_fixed=4700, r2_fixed=10000)
        self.assertGreater(abs(r.vout_actual - 3.3) / 3.3, 0.02)
        self.assertTrue(any("偏离目标" in w for w in r.warnings))


# --------------------------------------------------------------------------
# 画布 deck：connectivity → SPICE + 结构等价
# --------------------------------------------------------------------------

def _conn_rc() -> dict:
    return {
        "components": [
            {"id": "c1", "ref": "R2",
             "pins": [{"number": "1"}, {"number": "2"}]},
            {"id": "c2", "ref": "C3",
             "pins": [{"number": "1"}, {"number": "2"}]},
        ],
        "nets": [
            {"id": "n_in", "name": "IN", "role": "signal"},
            {"id": "n_out", "name": "OUT", "role": "signal"},
            {"id": "n_gnd", "name": "GND", "role": "ground"},
        ],
        "connections": [
            {"componentId": "c1", "pinNumber": "1", "netId": "n_in"},
            {"componentId": "c1", "pinNumber": "2", "netId": "n_out"},
            {"componentId": "c2", "pinNumber": "1", "netId": "n_out"},
            {"componentId": "c2", "pinNumber": "2", "netId": "n_gnd"},
        ],
    }


def _values_rc() -> dict:
    return {"R2": {"value": "1kΩ", "kind": "resistor"},
            "C3": {"value": "100nF", "kind": "capacitor"}}


def _conn_div() -> dict:
    return {
        "components": [
            {"id": "c1", "ref": "R3",
             "pins": [{"number": "1"}, {"number": "2"}]},
            {"id": "c2", "ref": "R4",
             "pins": [{"number": "1"}, {"number": "2"}]},
        ],
        "nets": [
            {"id": "n_vin", "name": "VIN", "role": "power"},
            {"id": "n_vout", "name": "VOUT", "role": "signal"},
            {"id": "n_gnd", "name": "GND", "role": "ground"},
        ],
        "connections": [
            {"componentId": "c1", "pinNumber": "1", "netId": "n_vin"},
            {"componentId": "c1", "pinNumber": "2", "netId": "n_vout"},
            {"componentId": "c2", "pinNumber": "1", "netId": "n_vout"},
            {"componentId": "c2", "pinNumber": "2", "netId": "n_gnd"},
        ],
    }


class TestCanvasDeck(unittest.TestCase):
    def test_rc_deck_from_connectivity(self):
        boundary, _ = netlist.boundary_elements(
            "rc_lpf", {"rs_ohm": 100.0, "rl_ohm": 1e6})
        deck = netlist.from_connectivity(
            _conn_rc(), _values_rc(), topology="rc_lpf", boundary=boundary,
            analyses=("ac", "op", "tran"), tstop=1e-3, tstep=5e-7)
        self.assertEqual(deck.origin, "canvas")
        self.assertAlmostEqual(deck.values["R2"], 1000.0)
        self.assertAlmostEqual(deck.values["C3"], 1e-7)
        self.assertAlmostEqual(deck.values["Rs"], 100.0)
        self.assertIn("R2 IN OUT", deck.text)
        self.assertEqual(deck.check(), [])

    def test_rc_structure_is_isomorphic_to_model(self):
        boundary, _ = netlist.boundary_elements(
            "rc_lpf", {"rs_ohm": 100.0, "rl_ohm": 1e6})
        canvas = netlist.from_connectivity(
            _conn_rc(), _values_rc(), topology="rc_lpf", boundary=boundary,
            analyses=("ac", "op", "tran"), tstop=1e-3, tstep=5e-7)
        model = netlist.rc_lpf_deck(1000.0, 1e-7, 100.0, 1e6, fmin=10, fmax=1e6)
        self.assertEqual(netlist.isomorphic(
            model.text, canvas.text, name_map={"R": "R2", "C": "C3"}), [])

    def test_wrong_connection_is_not_isomorphic(self):
        conn = _conn_rc()
        # 把 C3.2 从 GND 改到 OUT：C 被短路，电路不同
        for c in conn["connections"]:
            if c["componentId"] == "c2" and c["pinNumber"] == "2":
                c["netId"] = "n_out"
        boundary, _ = netlist.boundary_elements(
            "rc_lpf", {"rs_ohm": 100.0, "rl_ohm": 1e6})
        canvas = netlist.from_connectivity(
            conn, _values_rc(), topology="rc_lpf", boundary=boundary,
            analyses=("ac",), tstop=1e-3, tstep=5e-7)
        model = netlist.rc_lpf_deck(1000.0, 1e-7, 100.0, 1e6, fmin=10, fmax=1e6)
        problems = netlist.isomorphic(
            model.text, canvas.text, name_map={"R": "R2", "C": "C3"})
        self.assertTrue(problems)

    def test_wrong_value_is_reported(self):
        values = _values_rc()
        values["R2"] = {"value": "2.2kΩ", "kind": "resistor"}
        boundary, _ = netlist.boundary_elements(
            "rc_lpf", {"rs_ohm": 100.0, "rl_ohm": 1e6})
        canvas = netlist.from_connectivity(
            _conn_rc(), values, topology="rc_lpf", boundary=boundary,
            analyses=("ac",), tstop=1e-3, tstep=5e-7)
        model = netlist.rc_lpf_deck(1000.0, 1e-7, 100.0, 1e6, fmin=10, fmax=1e6)
        problems = netlist.isomorphic(
            model.text, canvas.text, name_map={"R": "R2", "C": "C3"})
        self.assertTrue(any("数值不同" in p for p in problems), problems)

    def test_missing_pin_is_an_error(self):
        conn = _conn_rc()
        conn["connections"] = conn["connections"][:-1]   # C3.2 悬空
        boundary, _ = netlist.boundary_elements(
            "rc_lpf", {"rs_ohm": 100.0, "rl_ohm": 1e6})
        with self.assertRaises(netlist.ConnectivityError):
            netlist.from_connectivity(
                conn, _values_rc(), topology="rc_lpf", boundary=boundary,
                analyses=("ac",), tstop=1e-3, tstep=5e-7)

    def test_three_pin_part_is_an_error(self):
        conn = _conn_rc()
        conn["components"].append({"id": "c9", "ref": "U1",
                                   "pins": [{"number": str(i)} for i in (1, 2, 3)]})
        conn["nets"].append({"id": "n_x", "name": "X"})
        conn["connections"].append({"componentId": "c9", "pinNumber": "1",
                                    "netId": "n_x"})
        boundary, _ = netlist.boundary_elements(
            "rc_lpf", {"rs_ohm": 100.0, "rl_ohm": 1e6})
        with self.assertRaises(netlist.ConnectivityError):
            netlist.from_connectivity(
                conn, _values_rc(), topology="rc_lpf", boundary=boundary,
                analyses=("ac",), tstop=1e-3, tstep=5e-7)

    def test_divider_deck_from_connectivity(self):
        boundary, _ = netlist.boundary_elements(
            "divider", {"vin": 5.0, "rl_ohm": 1e6})
        canvas = netlist.from_connectivity(
            _conn_div(), {"R3": {"value": "4.7kΩ", "kind": "resistor"},
                          "R4": {"value": "10kΩ", "kind": "resistor"}},
            topology="divider", boundary=boundary, analyses=("op",))
        model = netlist.divider_deck(5.0, 4700.0, 10000.0, 1e6)
        self.assertEqual(netlist.isomorphic(
            model.text, canvas.text, name_map={"R1": "R3", "R2": "R4"}), [])

    def test_deck_elements_parses_v_dc(self):
        els = netlist.deck_elements("Vin in 0 DC 5 AC 0\nR1 in out 4700\n")
        self.assertEqual(els[0]["kind"], "v")
        self.assertEqual(els[0]["value"], 5.0)


class TestRefMatching(unittest.TestCase):
    def test_match_by_kind_and_value(self):
        values = {"R3": {"value": "4.7kΩ", "kind": "resistor"},
                  "R4": {"value": "10kΩ", "kind": "resistor"}}
        mapping, problems = cli._match_refs(
            [("R1", "resistor", 4700.0), ("R2", "resistor", 10000.0)], values)
        self.assertEqual(mapping, {"R1": "R3", "R2": "R4"})
        self.assertEqual(problems, [])

    def test_unmatched_is_reported(self):
        mapping, problems = cli._match_refs(
            [("R1", "resistor", 4700.0)],
            {"R3": {"value": "1kΩ", "kind": "resistor"}})
        self.assertEqual(mapping, {})
        self.assertTrue(problems)


if __name__ == "__main__":
    unittest.main()
