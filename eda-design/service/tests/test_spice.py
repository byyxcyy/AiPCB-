"""阶段 2：ngspice 通路与对拍判据的回归测试。

分两层：

- **纯逻辑**（不需要 ngspice）：rawfile 解析、网表生成/读回、比较函数；
- **集成**（需要 ngspice，找不到时整类 skip）：真跑 ngspice，验证
  解析法与 SPICE 在 AC/瞬态/工作点上一致，以及 ESL 振铃能被识别。
"""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eda_design import netlist, report, spice, xcheck
from eda_design.topologies import divider as divider_mod

AC_RAW = """Title: * test
Date: today
Plotname: AC Analysis
Flags: complex
No. Variables: 2
No. Points: 3
Variables:
\t0\tfrequency\tfrequency grid=3
\t1\tv(out)\tvoltage
Values:
 0\t1.000000000000000e+01,0.000000000000000e+00
\t9.900000000000000e-01,-1.000000000000000e-02

 1\t1.000000000000000e+02,0.000000000000000e+00
\t5.000000000000000e-01,-5.000000000000000e-01

 2\t1.000000000000000e+03,0.000000000000000e+00
\t1.000000000000000e-02,-9.999500000000000e-02
"""

OP_RAW = """Title: * test
Plotname: Operating Point
Flags: real
No. Variables: 3
No. Points: 1
Variables:
\t0\tv(in)\tvoltage
\t1\tv(out)\tvoltage
\t2\ti(vin)\tcurrent
Values:
 0\t5.000000000000000e+00
\t3.300000000000000e+00
\t-3.600000000000000e-04
"""

TRAN_RAW = """Title: * test
Plotname: Transient Analysis
Flags: real
No. Variables: 2
No. Points: 2
Variables:
\t0\ttime\ttime
\t1\tv(out)\tvoltage
Values:
 0\t0.000000000000000e+00
\t0.000000000000000e+00

 1\t1.000000000000000e-03
\t9.000000000000000e-01
"""


class TestRawParser(unittest.TestCase):
    def test_ac_complex(self):
        p = spice.parse_raw(AC_RAW)
        self.assertEqual(p.plotname, "AC Analysis")
        self.assertTrue(p.is_complex)
        self.assertEqual(p.names, ["frequency", "v(out)"])
        self.assertEqual(p.real("frequency"), [10.0, 100.0, 1000.0])
        v = p.get("v(out)")
        self.assertAlmostEqual(v[1].real, 0.5)
        self.assertAlmostEqual(v[1].imag, -0.5)

    def test_op_real(self):
        p = spice.parse_raw(OP_RAW)
        self.assertFalse(p.is_complex)
        self.assertEqual(p.get("v(out)")[0], 3.3)
        self.assertAlmostEqual(p.get("i(vin)")[0], -3.6e-4)

    def test_tran(self):
        p = spice.parse_raw(TRAN_RAW)
        self.assertEqual(p.real("time"), [0.0, 1e-3])
        self.assertEqual(p.get("v(out)")[-1], 0.9)

    def test_case_insensitive_get(self):
        p = spice.parse_raw(TRAN_RAW)
        self.assertEqual(p.get("V(OUT)"), p.get("v(out)"))

    def test_malformed(self):
        with self.assertRaises(spice.SpiceError):
            spice.parse_raw("Title: x\nNo. Variables: 1\n")
        with self.assertRaises(spice.SpiceError):
            # 多出一行数值 → 行数与变量数不整除
            spice.parse_raw(TRAN_RAW.replace(
                "\t9.000000000000000e-01", "\t9.000000000000000e-01\n\t0.1"))


class TestNetlist(unittest.TestCase):
    def test_rc_lpf_values_roundtrip(self):
        d = netlist.rc_lpf_deck(4750, 33e-9, 100, 1e6, fmin=10, fmax=1e6)
        self.assertEqual(d.check(), [])
        self.assertIn("R n1 out 4750", d.text)
        self.assertIn("C out 0 3.3e-08", d.text)
        self.assertIn("Rl out 0 1000000", d.text)
        self.assertTrue(d.text.rstrip().endswith(".end"))

    def test_infinite_load_omits_rl(self):
        d = netlist.rc_lpf_deck(1000, 1e-7, 0, math.inf, fmin=10, fmax=1e5)
        self.assertNotIn("Rl out 0", d.text)
        self.assertEqual(d.check(), [])

    def test_esl_inserts_inductor(self):
        d = netlist.rc_lpf_deck(1000, 1e-7, 0, 1e6, fmin=10, fmax=1e5, esl=1e-3)
        self.assertIn("L in nl 0.001", d.text)
        self.assertEqual(d.check(), [])

    def test_tampered_deck_is_caught(self):
        d = netlist.rc_lpf_deck(4750, 33e-9, 100, 1e6, fmin=10, fmax=1e6)
        bad = d.text.replace("R n1 out 4750", "R n1 out 4700")
        self.assertTrue(netlist.assert_deck_values(bad, d.values))

    def test_divider(self):
        d = netlist.divider_deck(5, 4640, 9090, 1e6)
        self.assertEqual(d.check(), [])
        self.assertIn("R1 in out 4640", d.text)


class TestCompare(unittest.TestCase):
    def _curve(self, R=4750, C=33e-9, rs=100, rl=1e6):
        f = [10 * 10 ** (i / 10) for i in range(51)]
        return f, xcheck.analytic_ac(f, R, C, rs, rl)

    def test_identical_is_match(self):
        f, h = self._curve()
        ac = xcheck.compare_ac(f, h, 4750, 33e-9, 100, 1e6)
        self.assertLess(ac["mag_rel_max_pct"], 1e-9)
        self.assertLess(ac["mag_db_err_max"], 1e-9)
        self.assertIsNotNone(ac["fc_analytic_hz"])
        self.assertAlmostEqual(ac["fc_delta_pct"], 0.0, places=9)

    def test_ten_percent_c_is_visible(self):
        f, h = self._curve()
        h_off = xcheck.analytic_ac(f, 4750, 33e-9 * 1.1, 100, 1e6)
        ac = xcheck.compare_ac(f, h_off, 4750, 33e-9, 100, 1e6)
        self.assertGreater(ac["mag_rel_max_pct"], 5.0)

    def test_fc_from_curve(self):
        f = [10 ** (i / 100) for i in range(0, 401)]  # 1 Hz .. 10 kHz
        mag = [20 * math.log10(1 / math.sqrt(1 + (x / 1000) ** 2)) for x in f]
        fc = xcheck.fc_from_curve(f, mag)
        self.assertIsNotNone(fc)
        self.assertAlmostEqual(fc, 1000, delta=5)

    def test_step_model_overshoot(self):
        m = xcheck.step_model(15.8, 1e-6, 10, 1e6, esl=2e-3)
        self.assertLess(m.zeta, 1)
        self.assertGreater(m.overshoot_pct, 20)
        # 终值应趋向 DC 增益
        self.assertAlmostEqual(m.value(1.0), m.K, places=3)

    def test_compare_tran_identical(self):
        m = xcheck.step_model(4750, 33e-9, 100, 1e6)
        t = [i * 1e-5 for i in range(200)]
        v = [m.value(x) for x in t]
        tr = xcheck.compare_tran(t, v, None, 4750, 33e-9, 100, 1e6)
        self.assertLess(tr["wave_err_max_pct"], 1e-9)
        self.assertAlmostEqual(tr["rise_delta_pct"], 0.0, places=9)

    def test_tol_pct_is_percent_not_fraction(self):
        """--tol-pct 的单位是百分比：5 表示 5%，不是 0.05。"""
        deck = netlist.rc_lpf_deck(4750, 33e-9, 100, 1e6, fmin=10, fmax=1e6)
        run = spice.RunResult(0, "", "", 0.0, Path("/tmp/x.cir"))
        ac = {"n_points": 10, "fmin_hz": 10, "fmax_hz": 1e6, "passband_points": 5,
              "mag_rel_max_pct": 10.0, "mag_rel_at_hz": 100,
              "mag_db_err_max": 0.0, "mag_db_err_at_hz": 100,
              "phase_err_max_deg": 0.0, "phase_err_at_hz": 100,
              "fc_analytic_hz": 1000, "fc_spice_hz": 1000, "fc_delta_pct": 0.0}
        dc = {"dc_gain_analytic": 1.0, "dc_gain_spice": 1.0, "dc_delta_pct": 0.0}
        strict = xcheck._assemble("rc_lpf", {}, deck, run, ac, None, dc,
                                  esl=0.0, tol_pct=5.0, workdir=Path("."))
        loose = xcheck._assemble("rc_lpf", {}, deck, run, ac, None, dc,
                                 esl=0.0, tol_pct=20.0, workdir=Path("."))
        self.assertEqual(strict["verdict"], "mismatch")
        self.assertEqual(loose["verdict"], "match")


class TestReportSection(unittest.TestCase):
    def test_markdown_contains_spice(self):
        payload = {
            "topology": "rc_lpf",
            "engine": {"version": "ngspice-47", "path": "/x", "source": "test"},
            "deck": {"path": "/x/a.cir", "values": {}, "assertions": [], "esl": 0},
            "ac": {"n_points": 10, "fmin_hz": 10, "fmax_hz": 1e5,
                   "passband_points": 8, "mag_rel_max_pct": 1e-6,
                   "mag_rel_at_hz": 100, "mag_db_err_max": 1e-7,
                   "mag_db_err_at_hz": 100, "phase_err_max_deg": 0,
                   "phase_err_at_hz": 100, "fc_analytic_hz": 1000,
                   "fc_spice_hz": 1000, "fc_delta_pct": 0},
            "tran": None, "op": {}, "runtime_s": 0.1,
            "criteria": [{"name": "ac_mag_rel", "value": 1e-6,
                          "limit": "≤5%", "pass": True, "note": ""}],
            "verdict": "match", "notes": [],
        }
        md = report.to_markdown(report.design_report(
            {"topology": "rc_lpf", "source": "x"}, {"spice": payload}))
        self.assertIn("SPICE 对拍", md)
        self.assertIn("ngspice-47", md)
        self.assertIn("match", md)


@unittest.skipUnless(spice.find_ngspice(), "需要 ngspice（tools/fetch_ngspice.sh）")
class TestNgspiceIntegration(unittest.TestCase):
    def test_rc_lpf_matches(self):
        with tempfile.TemporaryDirectory() as td:
            p = xcheck.run_rc_lpf(4750, 33e-9, 100, 1e6,
                                  fmin=10, fmax=1e6, workdir=Path(td))
        self.assertEqual(p["verdict"], "match", [c for c in p["criteria"] if not c["pass"]])
        self.assertLess(p["ac"]["mag_rel_max_pct"], 0.01)
        self.assertLess(abs(p["tran"]["rise_delta_pct"]), 1.0)
        self.assertEqual(p["deck"]["assertions"], [])

    def test_rc_lpf_ringing_with_esl(self):
        with tempfile.TemporaryDirectory() as td:
            p = xcheck.run_rc_lpf(15.8, 1e-6, 10, 1e6,
                                  fmin=10, fmax=1e6, esl=2e-3, workdir=Path(td))
        self.assertEqual(p["verdict"], "match")
        self.assertGreater(p["tran"]["overshoot_analytic_pct"], 20)
        self.assertGreater(p["tran"]["overshoot_spice_pct"], 20)
        self.assertIsNotNone(p["tran"]["ringing_hz"])

    def test_divider_matches(self):
        r = divider_mod.solve(vin=5, vout=3.3, i_ma=1, rl=1e6)
        with tempfile.TemporaryDirectory() as td:
            p = xcheck.run_divider(5, r.R1, r.R2, 1e6, r.vout_actual, workdir=Path(td))
        self.assertEqual(p["verdict"], "match")
        self.assertLess(abs(p["op"]["vout_delta_pct"]), 1e-6)

    def test_missing_ngspice_is_error_not_match(self):
        with mock.patch.object(spice, "find_ngspice", return_value=None):
            with self.assertRaises(spice.SpiceMissing):
                with tempfile.TemporaryDirectory() as td:
                    xcheck.run_rc_lpf(1000, 1e-7, 0, 1e6,
                                      fmin=10, fmax=1e5, workdir=Path(td))


if __name__ == "__main__":
    unittest.main()
