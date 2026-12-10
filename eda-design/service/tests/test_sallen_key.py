"""Sallen-Key 二阶低通（v0.10）：求解 / requirements / deck / 对拍 / CLI 回归。

这个拓扑的四个"新东西"都要钉住，否则下次改动会悄悄退化：
1. Q 是独立指标：等阻值时 Q = ½·√(C1/C2)，取整后 Q 会偏，必须如实报；
2. requirements 是拓扑输出：GBW/SR/Iout 能算给数、算不了写"缺什么"；
3. 负载不改变理想跟随器的传递函数：Rl 只进 Iout 要求；
4. 与 ngspice 的对拍必须覆盖 AC/DC/瞬态（Q 决定过冲，不能只比幅频）。
"""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path

from eda_design import cli, netlist, report, simulate, spice, xcheck
from eda_design.params import DATA_ROOT, ParamError
from eda_design.topologies import REGISTRY
from eda_design.topologies import sallen_key_lpf as sk


class TestModel(unittest.TestCase):
    def test_registered_and_contract_present(self):
        self.assertIn("sallen_key", REGISTRY)
        p = DATA_ROOT / "topologies" / "sallen_key.json"
        self.assertTrue(p.exists())
        meta = json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(meta["id"], "topo.sallen_key_lpf_unity")
        self.assertIn("GBW", meta["requirements"]["opamp"])
        self.assertEqual(meta["validity"]["f_max_hz"], 100_000)

    def test_dc_gain_is_unity_and_load_independent(self):
        self.assertEqual(sk.dc_gain_of(1e6), 1.0)
        self.assertEqual(sk.dc_gain_of(math.inf), 1.0)

    def test_transfer_matches_second_order_shape(self):
        R = 10_000.0
        C1, C2 = 22e-9, 11e-9
        f0 = sk.f0_of(R, R, C1, C2)
        q = sk.q_of(R, R, C1, C2)
        self.assertAlmostEqual(abs(sk.transfer(f0, R, R, C1, C2)), q, places=9)
        self.assertAlmostEqual(abs(sk.transfer(0.0, R, R, C1, C2)), 1.0, places=12)
        # 高频滚降 −40 dB/dec：频率 ×10 时 |H| 掉约 100 倍
        ratio = abs(sk.transfer(10 * f0, R, R, C1, C2)) / abs(sk.transfer(f0, R, R, C1, C2))
        self.assertLess(ratio, 0.05)

    def test_fc_equals_f0_at_butterworth(self):
        R = 10_000.0
        C1, C2 = 2.0, 1.0
        C1, C2 = C1 * 1e-9, C2 * 1e-9
        fc = sk.fc3_of(R, R, C1, C2)
        f0 = sk.f0_of(R, R, C1, C2)
        self.assertAlmostEqual(sk.q_of(R, R, C1, C2), 1 / math.sqrt(2), places=9)
        self.assertAlmostEqual(fc, f0, places=6)

    def test_rs_shifts_f0_and_q(self):
        R = 10_000.0
        C1, C2 = 22e-9, 11e-9
        q0 = sk.q_of(R, R, C1, C2, rs=0.0)
        q1 = sk.q_of(R, R, C1, C2, rs=1000.0)
        # Rs 同时进 s 项与 ω0² 的 (1+Rs/R1)：一阶上相互抵消，二阶上是额外阻尼
        self.assertLess(q1, q0)
        self.assertLess(abs(q1 - q0) / q0, 0.01)
        self.assertLess(sk.f0_of(R, R, C1, C2, rs=1000.0),
                        sk.f0_of(R, R, C1, C2, rs=0.0))


class TestSolve(unittest.TestCase):
    def test_basic_feasible(self):
        r = sk.solve(fc=1000, q=0.707, rs=0, rl=1e6, vout_pk=1.0)
        self.assertEqual(r.feasibility, "ok")
        self.assertEqual(r.R1, r.R2)
        self.assertLess(abs(r.fc_actual - 1000) / 1000, 0.02)
        self.assertLess(abs(r.q_actual - 0.707) / 0.707, 0.10)
        self.assertGreater(r.C1, r.C2)
        self.assertAlmostEqual(r.zeta, 1 / (2 * r.q_actual), places=12)

    def test_high_q_ratio(self):
        r = sk.solve(fc=10_000, q=2.0, rs=0, rl=1e6)
        self.assertNotEqual(r.feasibility, "infeasible")
        self.assertAlmostEqual(r.C1 / r.C2, 4 * 2.0 ** 2, delta=4 * 2.0 ** 2 * 0.35)
        self.assertLess(abs(r.q_actual - 2.0) / 2.0, 0.10)

    def test_rs_included_in_actual(self):
        r = sk.solve(fc=1000, q=0.707, rs=500, rl=1e6)
        self.assertAlmostEqual(r.fc_actual,
                               sk.fc3_of(r.R1, r.R2, r.C1, r.C2, 500))
        self.assertAlmostEqual(r.q_actual,
                               sk.q_of(r.R1, r.R2, r.C1, r.C2, 500))

    def test_infeasible_has_reason(self):
        r = sk.solve(fc=1e6, q=0.707, c_range=(1e-10, 1e-11),
                     r_range=(10, 1e6))
        self.assertEqual(r.feasibility, "infeasible")
        self.assertTrue(r.errors and "无解" in r.errors[0])

    def test_far_miss_is_infeasible_not_warn(self):
        """范围内"最接近"仍偏 25%：判无解，不给 warn 让用户误以为能用。

        用 CLI 同一组解析后的边界（``10u`` 解析成 9.999…e-06，10µF 这一档被排除），
        保证复现的是用户真会遇到的窄范围场景，而不是构造出来的浮点边界。
        """
        args = cli.build_parser().parse_args([
            "solve", "--topo", "sallen_key", "--fc", "100", "--q", "0.707",
            "--r-max", "100", "--c-min", "1u", "--c-max", "10u"])
        r, _ = cli._solve_from_args(args)
        self.assertEqual(r["feasibility"], "infeasible")
        self.assertIn("找不到", r["errors"][0])
        self.assertIn("放宽", r["errors"][0])

    def test_validity_warning_above_100k(self):
        r = sk.solve(fc=200_000, q=0.707)
        self.assertEqual(r.feasibility, "warn")
        self.assertTrue(any("有效域" in w for w in r.warnings))

    def test_bad_inputs(self):
        with self.assertRaises(ValueError):
            sk.solve(fc=0, q=0.707)
        with self.assertRaises(ValueError):
            sk.solve(fc=1000, q=0)
        with self.assertRaises(ValueError):
            sk.solve(fc=1000, q=0.707, rl=0)

    def test_to_dict_has_requirements_and_sensitivity(self):
        d = sk.solve(fc=1000, q=0.707, rl=1e6, vout_pk=1.0).to_dict()
        self.assertEqual(d["topology"], "sallen_key")
        self.assertEqual([x["name"] for x in d["requirements"]], ["GBW", "SR", "Iout"])
        self.assertAlmostEqual(d["sensitivity"]["dln_fc_dln_R"], -1.0, delta=0.05)


class TestRequirements(unittest.TestCase):
    def test_gbw_rule(self):
        reqs = sk.requirements_of(1000.0, 0.707)
        gbw = reqs[0]
        self.assertEqual(gbw["status"], "computed")
        self.assertAlmostEqual(gbw["value_hz"], 100_000.0)

    def test_slew_and_current_need_amplitude(self):
        reqs = sk.requirements_of(1000.0, 0.707, rl=10_000.0, vout_pk=None)
        by = {r["name"]: r for r in reqs}
        self.assertEqual(by["SR"]["status"], "not_evaluated")
        self.assertIn("vout-pk", by["SR"]["reason"])
        self.assertEqual(by["Iout"]["status"], "not_evaluated")

    def test_slew_and_current_values(self):
        reqs = {r["name"]: r for r in
                sk.requirements_of(1000.0, 0.707, rl=10_000.0, vout_pk=2.0)}
        self.assertAlmostEqual(reqs["SR"]["value_v_per_s"], 2 * math.pi * 1000 * 2.0)
        self.assertAlmostEqual(reqs["Iout"]["value_a"], 2.0 / 10_000.0)

    def test_infinite_load_has_no_current_requirement(self):
        reqs = {r["name"]: r for r in
                sk.requirements_of(1000.0, 0.707, rl=math.inf, vout_pk=1.0)}
        self.assertEqual(reqs["Iout"]["status"], "not_applicable")
        self.assertIn("Rl=∞", reqs["Iout"]["reason"])

    def test_check_opamp_match_and_mismatch(self):
        result = sk.solve(fc=1000, q=0.707, rl=1e6, vout_pk=1.0).to_dict()
        ok = sk.check_opamp(result, gbw_hz=10e6, sr_v_per_us=20, iout_a=0.02)
        self.assertEqual(ok["verdict"], "match")
        bad = sk.check_opamp(result, gbw_hz=50e3, sr_v_per_us=20, iout_a=0.02)
        self.assertEqual(bad["verdict"], "mismatch")
        self.assertFalse([r for r in bad["rows"] if r["name"] == "GBW"][0]["pass"])

    def test_check_opamp_partial_specs_is_incomplete_not_match(self):
        result = sk.solve(fc=1000, q=0.707, rl=1e6, vout_pk=1.0).to_dict()
        out = sk.check_opamp(result, gbw_hz=10e6)   # 只给 GBW，SR/Iout 没有实测
        self.assertEqual(out["verdict"], "incomplete")
        self.assertIn("不能当作通过", out["note"])

    def test_check_opamp_without_specs_is_incomplete(self):
        result = sk.solve(fc=1000, q=0.707, rl=1e6, vout_pk=1.0).to_dict()
        out = sk.check_opamp(result)
        self.assertEqual(out["verdict"], "incomplete")
        self.assertTrue(all(r["pass"] is None for r in out["rows"]))


class TestDeck(unittest.TestCase):
    def test_deck_values_and_opamp(self):
        d = netlist.sallen_key_deck(10_000, 10_000, 22e-9, 11e-9, 100, 1e6,
                                    fmin=10, fmax=1e5)
        self.assertEqual(d.check(), [])
        self.assertEqual(d.values["R1"], 10_000)
        self.assertIn("E1 out 0 np out 1e6", d.text)
        self.assertEqual(d.meta["opamp_gain"], 1e6)

    def test_tampered_deck_is_caught(self):
        d = netlist.sallen_key_deck(10_000, 10_000, 22e-9, 11e-9, 100, 1e6,
                                    fmin=10, fmax=1e5)
        bad = d.text.replace("C1 n2 out 2.2e-08", "C1 n2 out 3.3e-08")
        self.assertTrue(netlist.assert_deck_values(bad, d.values))

    def test_deck_rejects_bad_sweep(self):
        with self.assertRaises(ValueError):
            netlist.sallen_key_deck(1e3, 1e3, 1e-9, 1e-9, 0, 1e6, fmin=0, fmax=10)


class TestSimulate(unittest.TestCase):
    def test_sweep_has_sixteen_corners(self):
        r = sk.solve(fc=1000, q=0.707)
        s = simulate.ac_sweep_sk(r.R1, r.R2, r.C1, r.C2, 0, 1e6,
                                 fmin=10, fmax=1e5, points=21)
        self.assertIn("tolerance", s.corners)
        for k in ("R1", "R2", "C1", "C2"):
            self.assertIn(f"{k}_min", s.corners)
            self.assertIn(f"{k}_max", s.corners)
        self.assertEqual(len(s.corners), 9)   # tolerance + 4 参数 × min/max
        self.assertEqual(len(s.band_min_db), 21)
        self.assertLessEqual(min(s.band_min_db), max(s.band_max_db))

    def test_mc_reports_fc_and_q(self):
        r = sk.solve(fc=1000, q=0.707)
        mc = simulate.monte_carlo_sk(r.R1, r.R2, r.C1, r.C2, 0, 1e6, n=300)
        self.assertLess(mc["fc_p05_hz"], mc["fc_p50_hz"])
        self.assertLess(mc["fc_p50_hz"], mc["fc_p95_hz"])
        self.assertGreater(mc["spread_pct"], 1.0)
        self.assertLess(mc["q_p05"], mc["q_p95"])
        self.assertGreater(mc["q_spread_pct"], 0.5)


class TestXcheck(unittest.TestCase):
    def test_compare_ac_accepts_analytic_curve(self):
        f = [10 * 10 ** (i / 10) for i in range(51)]
        h = [sk.transfer(x, 10_000, 10_000, 22e-9, 11e-9, 100) for x in f]
        ac = xcheck.compare_ac(f, h, 10_000, 11e-9, 100, 1e6, h_analytic=h)
        self.assertLess(ac["mag_rel_max_pct"], 1e-9)
        self.assertLess(abs(ac["fc_delta_pct"]), 1e-9)

    def test_compare_tran_accepts_model(self):
        m = xcheck.StepModel(K=1.0, wn=2 * math.pi * 1000.0, zeta=0.5)
        t = [i * 1e-5 for i in range(400)]
        v = [m.value(x) for x in t]
        tr = xcheck.compare_tran(t, v, None, 10_000, 1e-8, 100, 1e6,
                                 model=m, inrush_analytic=1.0 / (100 + 10_000))
        self.assertLess(tr["wave_err_max_pct"], 1e-9)
        self.assertAlmostEqual(tr["inrush_analytic_a"], 1.0 / 10_100, places=12)

    def test_ngspice_parity(self):
        if spice.find_ngspice() is None:
            self.skipTest("ngspice 不可用（跑 tools/fetch_ngspice.sh）")
        r = sk.solve(fc=1000, q=0.707, rs=100, rl=1e6, vout_pk=1.0)
        with tempfile.TemporaryDirectory() as td:
            payload = xcheck.run_sallen_key(
                r.R1, r.R2, r.C1, r.C2, r.rs, r.rl,
                fmin=10, fmax=100e3, ppd=20, workdir=Path(td))
        self.assertEqual(payload["verdict"], "match")
        names = {c["name"] for c in payload["criteria"]}
        self.assertIn("ac_fc", names)
        self.assertIn("tran_overshoot", names)
        self.assertLess(payload["ac"]["mag_rel_max_pct"], 0.01)
        self.assertLess(abs(payload["tran"]["overshoot_spice_pct"]
                            - payload["tran"]["overshoot_analytic_pct"]), 0.05)


class TestCLI(unittest.TestCase):
    def _args(self, *extra: str):
        return cli.build_parser().parse_args(
            ["solve", "--topo", "sallen_key", "--fc", "1k", "--q", "0.707", *extra])

    def test_solve_from_args(self):
        result, parts = cli._solve_from_args(self._args())
        self.assertEqual(parts, [])
        self.assertEqual(result["topology"], "sallen_key")
        self.assertAlmostEqual(result["fc_actual_hz"], 1000, delta=20)

    def test_missing_q_is_an_error(self):
        args = cli.build_parser().parse_args(
            ["solve", "--topo", "sallen_key", "--fc", "1k"])
        with self.assertRaises(ParamError) as ctx:
            cli._solve_from_args(args)
        self.assertIn("--q", str(ctx.exception))

    def test_bias_not_supported(self):
        with self.assertRaises(ParamError):
            cli._solve_from_args(self._args("--bias-v", "5"))

    def test_opamp_flags_only_for_sallen_key(self):
        args = cli.build_parser().parse_args(
            ["solve", "--topo", "rc_lpf", "--fc", "1k", "--opamp-gbw", "10M"])
        with self.assertRaises(ParamError):
            cli._solve_from_args(args)

    def test_opamp_check_attached(self):
        result, _ = cli._solve_from_args(self._args(
            "--vout-pk", "1", "--opamp-gbw", "10M",
            "--opamp-sr", "20", "--opamp-iout-ma", "20"))
        self.assertEqual(result["opamp"]["verdict"], "match")

    def test_layout_is_refused_before_canvas(self):
        rc = cli.main(["layout", "--topo", "sallen_key", "--fc", "1k",
                       "--q", "0.707", "--page", "P_ANY"])
        self.assertEqual(rc, 2)

    def test_deck_is_refused(self):
        rc = cli.main(["deck", "--topo", "sallen_key", "--fc", "1k",
                       "--q", "0.707", "--page", "P_ANY"])
        self.assertEqual(rc, 2)

    def test_simulate_writes_artifacts(self):
        with tempfile.TemporaryDirectory() as td:
            rc = cli.main(["simulate", "--topo", "sallen_key", "--fc", "1k",
                           "--q", "0.707", "--rs", "100", "--rl", "1M",
                           "--mc", "50", "--points", "31", "--no-png",
                           "--out", td, "--report", "sk_test"])
            self.assertEqual(rc, 0)
            self.assertTrue((Path(td) / "sk_test_ac.csv").exists())
            self.assertTrue((Path(td) / "sk_test.json").exists())
            md = (Path(td) / "sk_test.md").read_text(encoding="utf-8")
            self.assertIn("运放规格要求", md)
            self.assertIn("GBW", md)


class TestReportSection(unittest.TestCase):
    def test_requirements_section_rendered(self):
        result, _ = cli._solve_from_args(cli.build_parser().parse_args(
            ["solve", "--topo", "sallen_key", "--fc", "1k", "--q", "0.707",
             "--vout-pk", "1", "--opamp-gbw", "10M"]))
        md = report.to_markdown(report.design_report(result, {"topology_meta": {}}))
        self.assertIn("运放规格要求（requirements）", md)
        self.assertIn("候选运放规格匹配", md)
        self.assertIn("`100*fc`", md)


if __name__ == "__main__":
    unittest.main()


class TestBinding(unittest.TestCase):
    """v0.11：四颗真实料绑定（ADR-010：值原样使用，偏离只报警）。"""

    def test_fixed_values_are_used_as_is(self):
        r = sk.solve(fc=1000, q=0.707, rs=100, rl=1e6,
                     r1_fixed=34000, r2_fixed=34000,
                     c1_fixed=6.8e-9, c2_fixed=3.3e-9)
        self.assertEqual((r.R1, r.R2, r.C1, r.C2),
                         (34000.0, 34000.0, 6.8e-9, 3.3e-9))
        self.assertAlmostEqual(r.fc_actual, 1001.33, delta=1)
        self.assertEqual(r.feasibility, "ok")
        self.assertTrue(math.isfinite(r.sensitivity["dln_fc_dln_R1"]))

    def test_fixed_values_skip_e_series_rounding(self):
        # 12.345k 不在 E96 里：绑定就原样使用，不偷偷换成 12.4k
        r = sk.solve(fc=1000, q=0.707, r1_fixed=12345, r2_fixed=12345,
                     c1_fixed=6.8e-9, c2_fixed=3.3e-9)
        self.assertEqual(r.R1, 12345.0)

    def test_partial_binding_is_an_error(self):
        with self.assertRaises(ValueError) as ctx:
            sk.solve(fc=1000, q=0.707, r1_fixed=34000)
        self.assertIn("四颗", str(ctx.exception))

    def test_far_off_parts_warn_but_are_not_infeasible(self):
        # 用户选了这颗料：偏离是"发现"，不是"无解"（不自动换值）
        r = sk.solve(fc=1000, q=0.707, r1_fixed=1000, r2_fixed=1000,
                     c1_fixed=6.8e-9, c2_fixed=3.3e-9)
        self.assertEqual(r.feasibility, "warn")
        self.assertTrue(any("真实料" in w for w in r.warnings))
        self.assertFalse(r.errors)


class TestBoundCLI(unittest.TestCase):
    def _args(self, *extra: str):
        return cli.build_parser().parse_args(
            ["solve", "--topo", "sallen_key", "--fc", "1k", "--q", "0.707",
             "--rs", "100", "--rl", "1M", *extra])

    def test_four_parts_plus_opamp_bind_and_check(self):
        result, parts = cli._solve_from_args(self._args(
            "--r1-part", "C23008", "--r2-part", "C23008",
            "--c1-part", "C84723", "--c2-part", "C1613",
            "--opamp-part", "C398358", "--vout-pk", "1"))
        self.assertEqual([p["role"] for p in parts], ["R1", "R2", "C1", "C2"])
        self.assertEqual(result["opamp_part"]["mpn"], "TLV9061IDBVR")
        self.assertEqual(result["opamp"]["verdict"], "match")
        self.assertIn("芯片库 C398358", result["opamp"]["source"])
        self.assertAlmostEqual(result["fc_actual_hz"], 1001.33, delta=1)

    def test_partial_binding_is_refused(self):
        with self.assertRaises(ParamError) as ctx:
            cli._solve_from_args(self._args("--r1-part", "C23008"))
        self.assertIn("四颗", str(ctx.exception))

    def test_opamp_part_rejected_for_other_topologies(self):
        args = cli.build_parser().parse_args(
            ["solve", "--topo", "rc_lpf", "--fc", "1k",
             "--opamp-part", "C398358"])
        with self.assertRaises(ParamError):
            cli._solve_from_args(args)
