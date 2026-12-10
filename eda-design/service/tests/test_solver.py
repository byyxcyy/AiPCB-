"""求解器回归测试：数值、取整、不可行判定、单位解析。"""

from __future__ import annotations

import math
import unittest

from eda_design import series, units
from eda_design.topologies import divider, rc_lpf


class TestUnits(unittest.TestCase):
    def test_suffixes(self):
        self.assertEqual(units.parse("1k"), 1000)
        self.assertAlmostEqual(units.parse("4k7"), 4700)
        self.assertAlmostEqual(units.parse("100n"), 1e-7)
        self.assertAlmostEqual(units.parse("2.2u"), 2.2e-6)
        self.assertAlmostEqual(units.parse("1M"), 1e6)
        self.assertAlmostEqual(units.parse("1e-6"), 1e-6)

    def test_bad(self):
        with self.assertRaises(units.UnitError):
            units.parse("abc")

    def test_fmt(self):
        self.assertEqual(units.fmt(1000, "Ω"), "1kΩ")
        self.assertEqual(units.fmt(1e-7, "F"), "100nF")


class TestSeries(unittest.TestCase):
    def test_nearest_on_series(self):
        self.assertAlmostEqual(series.nearest(1591.5), 1580.0)

    def test_candidates(self):
        vals = series.candidates(900, 1100)
        self.assertIn(1000.0, vals)


class TestRCLPF(unittest.TestCase):
    def test_basic_feasible(self):
        r = rc_lpf.solve(fc=1000, rs=100, rl=1e6)   # 轻载：源阻抗小、负载 >> R
        self.assertNotEqual(r.feasibility, "infeasible")
        self.assertLess(abs(r.fc_actual - 1000) / 1000, 0.05)
        self.assertGreater(r.dc_gain, 0.99)

    def test_heavy_load_is_warned_and_attenuated(self):
        # rs=1k, rl=10k 时极点被负载主导：能解，但增益明显下降，必须报 warn
        r = rc_lpf.solve(fc=1000, rs=1000, rl=10000)
        self.assertEqual(r.feasibility, "warn")
        self.assertLess(r.dc_gain, 0.9)
        self.assertTrue(any("负载" in w for w in r.warnings))

    def test_infeasible_reason(self):
        r = rc_lpf.solve(fc=1e6, rs=1000, rl=10000,
                         c_range=(1e-10, 1e-11), r_range=(10, 1e6))
        self.assertEqual(r.feasibility, "infeasible")
        self.assertTrue(r.errors and "无解" in r.errors[0])

    def test_load_pulling_warns(self):
        r = rc_lpf.solve(fc=1000, rs=0, rl=100)  # 100Ω 负载远小于 R
        self.assertEqual(r.feasibility, "warn")

    def test_fc_formula_includes_source(self):
        # R=1k, C=100nF, Rs=0 → fc=1/(2π·1k·100n)=1591.5Hz
        self.assertAlmostEqual(rc_lpf.fc_of(1000, 100e-9, 0, math.inf), 1591.549, places=2)


class TestDivider(unittest.TestCase):
    def test_5v_to_3v3_light_load(self):
        r = divider.solve(vin=5, vout=3.3, i_ma=1, rl=1e6)
        self.assertLess(abs(r.vout_actual - 3.3) / 3.3, 0.005)
        self.assertGreater(r.R1, 0)
        self.assertGreater(r.R2, 0)

    def test_10k_load_pulls_output_low(self):
        # 1mA 预算、10k 负载：负载电流占比过大，输出必然偏低并 warn
        r = divider.solve(vin=5, vout=3.3, i_ma=1, rl=10000)
        self.assertEqual(r.feasibility, "warn")
        self.assertLess(r.vout_actual, 3.3 * 0.995)


if __name__ == "__main__":
    unittest.main()
