"""阶段 4（面板）的回归测试。

覆盖四层：
1. 协议：WebSocket 握手/帧编解码（含 126/127 长度与掩码强制）；
2. 数据：余量榜/候选/溯源/容差口径；
3. 一致性：面板与 CLI 用同一套编排，数值必须相等；
4. 服务：静态资源、token、路径越界、WS 往返、延迟预算。
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import os
import io
import socket
import struct
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer

from tracelab import __version__, cli, margins, panel, ws
from tracelab.params import ParamError


# --------------------------------------------------------------------------
# 1. WebSocket 协议
# --------------------------------------------------------------------------

class TestWebSocketCodec(unittest.TestCase):
    def test_rfc6455_accept_vector(self):
        # RFC 6455 §1.3 的官方示例
        self.assertEqual(ws.accept_key("dGhlIHNhbXBsZSBub25jZQ=="),
                         "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_server_frames_are_not_masked(self):
        raw = ws.encode_frame(ws.OP_TEXT, b"hello")
        self.assertEqual(raw[1] & 0x80, 0)
        self.assertEqual(raw[0] & 0x0F, ws.OP_TEXT)

    def test_client_frame_roundtrip_lengths(self):
        for size in (0, 5, 125, 126, 200, 65535, 65536, 70000):
            payload = bytes((i * 7) % 256 for i in range(size))
            raw = ws.encode_client_frame(ws.OP_TEXT, payload)
            fin, op, back = ws.decode_client_frame(raw)
            self.assertTrue(fin)
            self.assertEqual(op, ws.OP_TEXT)
            self.assertEqual(back, payload, f"size={size}")

    def test_unmasked_client_frame_is_rejected(self):
        raw = ws.encode_frame(ws.OP_TEXT, b"no-mask")  # 服务端帧格式 = 无掩码
        with self.assertRaises(ws.WSError):
            ws.FrameReader(io.BytesIO(raw).read, require_mask=True).read()

    def test_close_payload_carries_code(self):
        body = ws.close_payload(1009, "too big")
        self.assertEqual(body[:2], b"\x03\xf1")
        self.assertIn(b"too big", body)


# --------------------------------------------------------------------------
# 2/3. 面板数据 + 与 CLI 的一致性
# --------------------------------------------------------------------------

class TestPanelData(unittest.TestCase):
    def test_rc_state_shape_and_budget(self):
        s = panel.analyze({"topo": "rc_lpf"})
        self.assertTrue(s["ok"])
        self.assertEqual(s["version"], __version__)
        self.assertEqual(s["topology"]["id"], "rc_lpf")
        self.assertEqual(len(s["parts"]), 2)
        self.assertEqual(len(s["sweep"]["f_hz"]), 81)
        self.assertEqual(s["mc"]["n"], 200)
        self.assertTrue(s["margins"])
        self.assertLess(s["timing"]["total_ms"], 300)
        for key in ("R", "C"):
            self.assertIn(key, s["tolerances"])
            self.assertTrue(s["tolerances"][key]["source"])

    def test_panel_matches_cli_numbers(self):
        args = cli.build_parser().parse_args([
            "simulate", "--topo", "rc_lpf", "--fc", "1.45k", "--rs", "100",
            "--rl", "1M", "--r-part", "C21190", "--c-part", "C1591"])
        expected, _ = cli._solve_from_args(args)
        got = panel.analyze({"topo": "rc_lpf", "fc": "1.45k", "rs": "100",
                             "rl": "1M", "r_part": "C21190", "c_part": "C1591"})
        self.assertAlmostEqual(got["result"]["R"], expected["R"], places=9)
        self.assertAlmostEqual(got["result"]["C"], expected["C"], places=15)
        self.assertAlmostEqual(got["result"]["fc_actual_hz"],
                               expected["fc_actual_hz"], places=9)
        self.assertAlmostEqual(got["result"]["dc_gain"], expected["dc_gain"], places=12)

    def test_panel_matches_cli_divider(self):
        args = cli.build_parser().parse_args([
            "solve", "--topo", "divider", "--vin", "5", "--vout", "3.4", "--rl", "1M",
            "--r1-part", "C23162", "--r2-part", "C25804"])
        expected, _ = cli._solve_from_args(args)
        got = panel.analyze({"topo": "divider"})
        self.assertAlmostEqual(got["result"]["R1"], expected["R1"], places=9)
        self.assertAlmostEqual(got["result"]["R2"], expected["R2"], places=9)
        self.assertAlmostEqual(got["result"]["vout_actual"],
                               expected["vout_actual"], places=12)

    def test_rc_margins_cover_the_known_criteria(self):
        s = panel.analyze({"topo": "rc_lpf"})
        ids = {m["id"] for m in s["margins"]}
        self.assertEqual(ids, {"load", "source", "fc", "gain", "band", "validity"})
        order = {"fail": 0, "warn": 1, "ok": 2, "info": 3}
        seq = [order[m["severity"]] for m in s["margins"]]
        self.assertEqual(seq, sorted(seq), "余量榜必须先按危险度排序")

    def test_gain_margin_is_not_a_false_alarm(self):
        # 回归：曾用全局 25% 阈值，把 0.9989 的增益判成"余量不足"
        s = panel.analyze({"topo": "rc_lpf"})
        gain = next(m for m in s["margins"] if m["id"] == "gain")
        self.assertEqual(gain["severity"], "ok")

    def test_load_violation_is_fail(self):
        s = panel.analyze({"topo": "rc_lpf", "fc": "1k", "rs": "0", "rl": "1k"})
        load = next(m for m in s["margins"] if m["id"] == "load")
        self.assertEqual(load["severity"], "fail")
        self.assertLess(load["margin_frac"], 0)
        self.assertGreaterEqual(s["margin_summary"]["fail"], 1)
        self.assertIn("已越限", s["margin_summary"]["headline"])

    def test_band_uses_15pct_budget(self):
        s = panel.analyze({"topo": "rc_lpf"})
        band = next(m for m in s["margins"] if m["id"] == "band")
        self.assertIn("±15%", band["limit_display"])
        self.assertGreater(band["margin_frac"], 0)

    def test_derating_requires_explicit_bias(self):
        without = panel.analyze({"topo": "rc_lpf"})
        self.assertNotIn("derating", {m["id"] for m in without["margins"]})
        with_bias = panel.analyze({"topo": "rc_lpf", "fc": "50", "bias_v": 5,
                                   "c_part": "C19702"})
        derating = next(m for m in with_bias["margins"] if m["id"] == "derating")
        self.assertEqual(derating["kind"], "experience")
        self.assertIn("10V / (2×5V)", derating["display"])

    def test_bias_state_surfaces_operating_point(self):
        s = panel.analyze({"topo": "rc_lpf", "fc": "50", "bias_v": 5,
                           "c_part": "C19702"})
        op = s["operating_point"]["bias"]
        self.assertAlmostEqual(op["factor"], 0.283, places=3)
        self.assertAlmostEqual(op["c_effective_f"], s["result"]["C"], places=15)
        self.assertIn("25℃", op["curve_conditions"])
        self.assertTrue(op["source_url"])

    def test_negative_bias_is_rejected(self):
        with self.assertRaises(ValueError):
            panel.analyze({"topo": "rc_lpf", "bias_v": -1, "c_part": "C19702"})

    def test_bias_outside_curve_range_is_an_error_not_1_0(self):
        # 无曲线的料已由换料补齐；这里守"曲线不覆盖工作点 → 报错，不外推"
        with self.assertRaises(ParamError):
            panel.analyze({"topo": "rc_lpf", "bias_v": 12, "c_part": "C19702"})

    def test_divider_margins(self):
        s = panel.analyze({"topo": "divider"})
        ids = {m["id"] for m in s["margins"]}
        self.assertEqual(ids, {"vout", "load", "power", "impedance"})
        self.assertTrue(all(m["severity"] in ("ok", "warn") for m in s["margins"]))

    def test_divider_power_flagged_as_experience(self):
        s = panel.analyze({"topo": "divider", "vout": "2.5", "r1_part": "C23345",
                           "r2_part": "C23345"})
        power = next(m for m in s["margins"] if m["id"] == "power")
        self.assertEqual(power["kind"], "experience")
        self.assertEqual(power["severity"], "fail")

    def test_infeasible_has_no_sweep(self):
        s = panel.analyze({"topo": "rc_lpf", "fc": "1G",
                           "r_part": None, "c_part": None})
        self.assertEqual(s["result"]["feasibility"], "infeasible")
        self.assertIsNone(s["sweep"])
        self.assertEqual(s["margins"], [])

    def test_candidates_do_not_invent_prices(self):
        s = panel.analyze({"topo": "rc_lpf"})
        c = s["candidates"]
        self.assertTrue(c["items"])
        self.assertTrue(all(x["price"] is None for x in c["items"]))
        self.assertIn("不编价差", c["price_note"])
        # 候选必须真的更接近目标，而不是把 4.7k 塞进 1k 的位置
        for item in c["items"]:
            self.assertLessEqual(item["err_pct"], 2.0)

    def test_bias_candidates_exclude_parts_without_curve_coverage(self):
        # 12V 工作点：10V 耐压的 C19702 曲线不覆盖 → 候选里排除并写明原因
        s = panel.analyze({"topo": "rc_lpf", "fc": "50", "bias_v": 12,
                           "c_part": "C15850"})
        excluded = {x["lcsc"] for x in s["candidates"]["excluded"]}
        self.assertIn("C19702", excluded)

    def test_provenance_carries_sources_and_formulas(self):
        s = panel.analyze({"topo": "rc_lpf"})
        prov = s["provenance"]
        roles = {p["role"] for p in prov["parts"]}
        self.assertEqual(roles, {"R", "C"})
        for p in prov["parts"]:
            self.assertTrue(p["source"])
            self.assertTrue(p["fetched_at"])
            self.assertTrue(p["tolerance_dist"])
        labels = {f["label"] for f in prov["formulas"]}
        self.assertIn("fc", labels)
        self.assertIn("直流增益", labels)
        self.assertTrue(prov["assumptions"])
        self.assertTrue(prov["decisions"])

    def test_uncovered_is_explicit(self):
        s = panel.analyze({"topo": "rc_lpf"})
        text = " ".join(s["uncovered"])
        self.assertIn("偏压降容", text)
        self.assertIn("温度", text)
        div = panel.analyze({"topo": "divider"})
        self.assertTrue(any("Monte Carlo" in x for x in div["uncovered"]))

    def test_catalog_endpoint_has_all_parts(self):
        data = panel.catalog_endpoint()
        self.assertEqual(len(data["items"]), 24)
        kinds = {x["kind"] for x in data["items"]}
        self.assertIn("resistor", kinds)
        self.assertIn("capacitor", kinds)

    def test_bench_meets_300ms_budget(self):
        b = panel.bench({"topo": "rc_lpf"}, n=5)
        self.assertEqual(b["n"], 5)
        self.assertLess(b["p95_ms"], 300, b)


# --------------------------------------------------------------------------
# 2b. Sallen-Key 面板（v0.12）
# --------------------------------------------------------------------------

class TestSallenKeyPanel(unittest.TestCase):
    def test_sk_state_shape(self):
        s = panel.analyze({"topo": "sallen_key"})
        self.assertTrue(s["ok"])
        self.assertEqual(s["topology"]["id"], "sallen_key")
        # 四颗无源件 + 运放：器件集合就是 07 v0.11 落到画布的那 5 颗
        roles = {p["role"] for p in s["parts"]}
        self.assertEqual(roles, {"R1", "R2", "C1", "C2", "U"})
        self.assertEqual(len(s["sweep"]["f_hz"]), 81)
        self.assertEqual(s["mc"]["n"], 200)
        self.assertLess(s["timing"]["total_ms"], 300)
        # SK 的容差必须逐颗给，不能退化成一个 R/C
        self.assertEqual(set(s["tolerances"]), {"R1", "R2", "C1", "C2"})
        for role in ("R1", "R2", "C1", "C2"):
            self.assertTrue(s["tolerances"][role]["source"])

    def test_panel_matches_cli_sk(self):
        args = cli.build_parser().parse_args([
            "solve", "--topo", "sallen_key", "--fc", "1k", "--q", "0.707",
            "--rs", "100", "--rl", "1M", "--vout-pk", "1",
            "--r1-part", "C23008", "--r2-part", "C23008",
            "--c1-part", "C84723", "--c2-part", "C1613",
            "--opamp-part", "C398358"])
        expected, _ = cli._solve_from_args(args)
        got = panel.analyze({"topo": "sallen_key"})
        for key in ("R1", "R2", "C1", "C2"):
            self.assertAlmostEqual(got["result"][key], expected[key], places=12)
        self.assertAlmostEqual(got["result"]["fc_actual_hz"],
                               expected["fc_actual_hz"], places=9)
        self.assertAlmostEqual(got["result"]["q_actual"],
                               expected["q_actual"], places=9)
        self.assertEqual(got["result"]["opamp"]["verdict"],
                         expected["opamp"]["verdict"])

    def test_sk_mc_reports_q_distribution(self):
        s = panel.analyze({"topo": "sallen_key"})
        mc = s["mc"]
        # 只报 fc 的分布会把"通带平坦度其实没保证"藏起来
        self.assertLess(mc["q_p05"], mc["q_p50"])
        self.assertLess(mc["q_p50"], mc["q_p95"])
        self.assertGreater(mc["q_spread_pct"], 0)
        self.assertIn("C1", mc["note"])

    def test_sk_margins_cover_known_criteria(self):
        s = panel.analyze({"topo": "sallen_key"})
        ids = {m["id"] for m in s["margins"]}
        expected = {"fc", "q", "source", "ratio", "band", "band_q",
                    "opamp_gbw", "opamp_sr", "opamp_iout", "validity"}
        self.assertEqual(ids, expected)
        order = {"fail": 0, "warn": 1, "ok": 2, "info": 3}
        seq = [order[m["severity"]] for m in s["margins"]]
        self.assertEqual(seq, sorted(seq), "余量榜必须先按危险度排序")
        gbw = next(m for m in s["margins"] if m["id"] == "opamp_gbw")
        self.assertIn("10MHz", gbw["display"].replace(" ", ""))

    def test_sk_opamp_shortfall_is_fail(self):
        # 直接喂一份"运放不够快"的结果：余量榜必须判 fail，而不是"有数就算过"
        result = {"R1": 34000.0, "R2": 34000.0, "C1": 6.8e-9, "C2": 3.3e-9,
                  "rs_ohm": 100.0, "fc_actual_hz": 1001.33, "fc_target_hz": 1000.0,
                  "f0_hz": 986.7, "q_actual": 0.7177, "q_target": 0.707,
                  "zeta": 0.6966,
                  "opamp": {"source": "测试", "rows": [
                      {"name": "GBW", "required": 100e3, "actual": 50e3,
                       "pass": False, "applicable": True},
                      {"name": "SR", "required": 6.3e-3, "actual": 1e-3,
                       "pass": False, "applicable": True},
                      {"name": "Iout", "required": None, "actual": None,
                       "pass": None, "applicable": False},
                  ]}}
        items = margins.for_sallen_key(result, None, [], None, {})
        gbw = next(m for m in items if m.id == "opamp_gbw")
        self.assertEqual(gbw.severity, "fail")
        iout = next(m for m in items if m.id == "opamp_iout")
        self.assertEqual(iout.kind, "info")
        self.assertIn("不适用", iout.display)

    def test_sk_without_opamp_is_info_not_pass(self):
        s = panel.analyze({"topo": "sallen_key", "opamp_part": None})
        opamp = next(m for m in s["margins"] if m["id"] == "opamp")
        self.assertEqual(opamp["kind"], "info")
        self.assertIn("未绑定运放", opamp["display"])
        self.assertTrue(any("未绑定运放" in x for x in s["uncovered"]))

    def test_sk_candidates_respect_both_criteria(self):
        s = panel.analyze({"topo": "sallen_key"})
        c = s["candidates"]
        for item in c["items"]:
            self.assertLessEqual(item["fc_err_pct"], 2.0)
            self.assertLessEqual(item["q_err_pct"], 10.0)
            self.assertIsNone(item["price"])
        self.assertIn("不编价差", c["price_note"])
        self.assertTrue(c["opamp_note"])

    def test_sk_bias_is_rejected_not_assumed(self):
        # SK 有两颗电容、工作点要逐颗给：单个 --bias-v 表达不了（ADR-024）
        with self.assertRaises(ValueError):
            panel.analyze({"topo": "sallen_key", "bias_v": 5})

    def test_sk_bad_q_is_rejected(self):
        with self.assertRaises(ValueError):
            panel.analyze({"topo": "sallen_key", "q": "0"})

    def test_sk_infeasible_has_no_sweep(self):
        # 不绑料（自由反解）时 1GHz 超出 R/C 范围 → 无解；绑料时按 ADR-010 只报警
        s = panel.analyze({"topo": "sallen_key", "fc": "1G",
                           "r1_part": None, "r2_part": None,
                           "c1_part": None, "c2_part": None, "opamp_part": None})
        self.assertEqual(s["result"]["feasibility"], "infeasible")
        self.assertIsNone(s["sweep"])
        self.assertEqual(s["margins"], [])

    def test_sk_uncovered_states_the_gaps(self):
        text = " ".join(panel.analyze({"topo": "sallen_key"})["uncovered"])
        self.assertIn("理想 VCVS", text)
        self.assertIn("VCC", text)
        self.assertIn("偏压", text)

    def test_sk_xcheck_matches(self):
        out = panel.run_xcheck({"topo": "sallen_key"})
        self.assertEqual(out["fidelity"], "spice")
        self.assertEqual(out["verdict"], "match", out)
        self.assertEqual(len(out["criteria"]), 9)

    def test_panel_cli_url_carries_topology(self):
        args = cli.build_parser().parse_args(["panel", "--topo", "sallen_key"])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.cmd_panel(args), 0)
        self.assertIn("topo=sallen_key", buf.getvalue())

    def test_catalog_includes_opamps(self):
        data = panel.catalog_endpoint()
        self.assertEqual(len(data["items"]), 24)
        self.assertTrue(data["opamps"])
        chip = data["opamps"][0]
        self.assertEqual(chip["lcsc"], "C398358")
        self.assertIn("out", chip["pins"])
        self.assertIn("gbw_hz", chip["specs"])



class TestLdoPanel(unittest.TestCase):
    """v0.15 第四栏：LDO 的面板状态必须是"工作点 + 手册窗口"，不是假仿真。"""

    def test_state_shape_has_no_fake_simulation(self):
        s = panel.analyze({"topo": "ldo_stability"})
        self.assertTrue(s["ok"])
        self.assertEqual(s["topology"]["id"], "ldo_stability")
        # 显式 null：前端与测试都能断言"没有假装仿真"（ADR-030）
        self.assertIsNone(s["sweep"])
        self.assertIsNone(s["mc"])
        self.assertEqual(s["fidelity"], "analytic")
        roles = {p["role"] for p in s["parts"]}
        self.assertEqual(roles, {"U", "CIN", "COUT", "CBYP"})
        self.assertLess(s["timing"]["total_ms"], 300)

    def test_esr_curve_is_labelled_as_a_lookup(self):
        s = panel.analyze({"topo": "ldo_stability"})
        ec = s["esr_curve"]
        self.assertGreater(len(ec["points"]), 20)
        self.assertLessEqual(len(ec["points"]), 80)
        self.assertEqual(ec["window_ohm"], [0.002, 0.5])
        self.assertAlmostEqual(ec["marker_ohm"], 0.0064071, places=6)
        self.assertIn("25℃", ec["conditions"])
        self.assertIsNotNone(ec["band"]["min_at_hz"])
        # 曲线点必须是"频率递增、ESR 为正"的真数据
        fs = [p[0] for p in ec["points"]]
        self.assertEqual(fs, sorted(fs))
        self.assertTrue(all(p[1] > 0 for p in ec["points"]))

    def test_margins_cover_ldo_criteria(self):
        s = panel.analyze({"topo": "ldo_stability"})
        ids = {m["id"] for m in s["margins"]}
        self.assertEqual(ids, {"dropout", "tj", "cout", "esr_lo", "esr_hi",
                               "cin", "cin_val"})
        order = {"fail": 0, "warn": 1, "ok": 2, "info": 3}
        seq = [order[m["severity"]] for m in s["margins"]]
        self.assertEqual(seq, sorted(seq), "余量榜必须先按危险度排序")

    def test_no_esr_window_means_not_evaluated(self):
        # AMS1117 的厂商手册没有 ESR 章节：稳定性必须"不可评估"，不是"通过"
        s = panel.analyze({"topo": "ldo_stability", "part": "C2891839",
                           "iout": "0.2"})
        self.assertEqual(s["result"]["stability"], "not_evaluated")
        esr = next(m for m in s["margins"] if m["id"] == "esr")
        self.assertEqual(esr["kind"], "info")
        self.assertIn("不可评估", esr["display"])
        self.assertTrue(any("不可评估" in x for x in s["uncovered"]))

    def test_mc_and_bias_are_rejected_not_ignored(self):
        with self.assertRaises(ValueError):
            panel.analyze({"topo": "ldo_stability", "mc": 100})
        with self.assertRaises(ValueError):
            panel.analyze({"topo": "ldo_stability", "bias_v": 5})

    def test_esr_frequency_is_recorded_as_an_assumption(self):
        s = panel.analyze({"topo": "ldo_stability"})
        self.assertTrue(s["result"]["esr_freq_assumed"])
        self.assertTrue(any("100kHz" in x for x in s["uncovered"]))
        s2 = panel.analyze({"topo": "ldo_stability", "esr_freq": "1M"})
        self.assertFalse(s2["result"]["esr_freq_assumed"])
        self.assertAlmostEqual(s2["esr_curve"]["marker_ohm"],
                               s2["result"]["esr_ohm"], places=15)

    def test_candidates_must_satisfy_all_three_rules(self):
        s = panel.analyze({"topo": "ldo_stability"})
        c = s["candidates"]
        for item in c["items"]:
            self.assertEqual(item["role"], "COUT")
            self.assertIsNone(item["price"])
            lo, hi = s["esr_curve"]["window_ohm"]
            self.assertGreaterEqual(item["esr_ohm"], lo)
            self.assertLessEqual(item["esr_ohm"], hi)
            self.assertGreaterEqual(item["cout_eff_uf"], 0.5)
            self.assertGreaterEqual(item["voltage_rating"], 2 * 3.3)
        self.assertIn("不编价差", c["price_note"])
        # 越线的料必须给出原因，而不是悄悄消失
        self.assertTrue(any("窗口" in x["reason"] or "频段" in x["reason"]
                            or "耐压" in x["reason"] or "容值" in x["reason"]
                            for x in c["excluded"]))

    def test_xcheck_is_refused_without_a_netlist(self):
        with self.assertRaises(ValueError) as ctx:
            panel.run_xcheck({"topo": "ldo_stability"})
        self.assertIn("没有 AC/瞬态网表", str(ctx.exception))

    def test_catalog_includes_ldos(self):
        data = panel.catalog_endpoint()
        self.assertEqual(len(data["ldos"]), 2)
        by_lcsc = {x["lcsc"]: x for x in data["ldos"]}
        self.assertEqual(by_lcsc["C2867572"]["pins"]["ep"], ["7"])
        self.assertEqual(by_lcsc["C2867572"]["esr_window_ohm"], [0.002, 0.5])
        self.assertIsNone(by_lcsc["C2891839"]["esr_window_ohm"])

    def test_provenance_has_ldo_formulas(self):
        s = panel.analyze({"topo": "ldo_stability"})
        labels = [f["label"] for f in s["provenance"]["formulas"]]
        self.assertEqual(labels, ["压差", "功耗", "结温", "有效容值", "ESR 窗口",
                                  "输入电容"])
        self.assertEqual(s["provenance"]["parts"][0]["kind"], "ldo")


# --------------------------------------------------------------------------
# 4. HTTP / WS 服务
# --------------------------------------------------------------------------

class TestRenameCompat(unittest.TestCase):
    """v0.13 更名 Trace：旧命令/旧环境变量在一个发布周期内仍然可用（ADR-029）。"""

    def test_shim_exists_and_forwards_to_trace(self):
        root = Path(__file__).resolve().parents[2]
        shim = root / "bin" / "eda-design"
        self.assertTrue(shim.exists())
        text = shim.read_text(encoding="utf-8")
        self.assertIn("bin/trace", text)
        self.assertIn("改名为 trace", text)

    def test_old_token_env_is_still_read(self):
        old = dict(os.environ)
        try:
            os.environ.pop("TRACE_TOKEN", None)
            os.environ["EDA_DESIGN_TOKEN"] = "old-token"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cli.cmd_panel(cli.build_parser().parse_args(["panel"]))
            self.assertIn("已设置", buf.getvalue())
        finally:
            os.environ.clear()
            os.environ.update(old)


class TestServer(unittest.TestCase):
    TOKEN = "test-token"

    @classmethod
    def setUpClass(cls):
        from tracelab.server import Handler
        os.environ["TRACE_TOKEN"] = cls.TOKEN
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        os.environ.pop("TRACE_TOKEN", None)

    def _req(self, method, path, body=None, token=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = dict(headers or {})
        if body is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def test_panel_index_served_with_csp(self):
        resp, body = self._req("GET", "/panel/")
        self.assertEqual(resp.status, 200)
        self.assertIn("Trace", body.decode("utf-8"))
        self.assertIn("default-src", resp.getheader("Content-Security-Policy") or "")

    def test_panel_assets_served(self):
        for path, mime in (("/panel/panel.js", "text/javascript"),
                           ("/panel/panel.css", "text/css")):
            resp, body = self._req("GET", path)
            self.assertEqual(resp.status, 200)
            self.assertIn(mime, resp.getheader("Content-Type"))
            self.assertTrue(body)

    def test_path_traversal_is_404(self):
        for path in ("/panel/../server.py", "/panel/../../etc/passwd",
                     "/panel/%2e%2e/%2e%2e/etc/passwd"):
            resp, _ = self._req("GET", path)
            self.assertEqual(resp.status, 404, path)

    def test_api_requires_token(self):
        resp, _ = self._req("POST", "/api/analyze", body=json.dumps({"topo": "rc_lpf"}))
        self.assertEqual(resp.status, 401)

    def test_api_analyze_ok(self):
        payload = json.dumps({"topo": "rc_lpf", "fc": "1.45k",
                              "r_part": "C21190", "c_part": "C1591"})
        resp, body = self._req("POST", "/api/analyze", body=payload, token=self.TOKEN)
        self.assertEqual(resp.status, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertEqual(data["result"]["R"], 1000.0)
        self.assertTrue(data["margins"])

    def test_catalog_over_get(self):
        resp, body = self._req("GET", "/api/catalog", token=self.TOKEN)
        self.assertEqual(resp.status, 200)
        data = json.loads(body)
        self.assertEqual(len(data["items"]), 24)
        # 运放不在参数表里：目录必须同时给芯片库，否则 SK 下拉框是空的
        self.assertTrue(data["opamps"])

    def test_ws_state_roundtrip_sk(self):
        sock, status = self._ws_connect()
        self.assertIn("101", status)
        reader = ws.FrameReader(sock.recv, require_mask=False)
        sock.sendall(ws.encode_client_frame(
            ws.OP_TEXT,
            json.dumps({"type": "update", "id": 43,
                        "payload": {"topo": "sallen_key"}}).encode()))
        fin, opcode, data = reader.read()
        msg = json.loads(data)
        self.assertEqual(msg["id"], 43)
        self.assertEqual(msg["state"]["result"]["R1"], 34000.0)
        self.assertAlmostEqual(msg["state"]["result"]["q_actual"], 0.7177, places=3)
        self.assertEqual(len(msg["state"]["parts"]), 5)
        sock.sendall(ws.encode_client_frame(ws.OP_CLOSE, struct.pack("!H", 1000)))
        sock.close()

    def test_health_reports_trace_service(self):
        resp, body = self._req("GET", "/health")
        self.assertEqual(resp.status, 200)
        data = json.loads(body)
        self.assertEqual(data["service"], "trace")
        self.assertIn("sallen_key", data["topologies"])

    def test_health_cors_is_open(self):
        # 扩展入口要用 /health 做版本门禁；它只含版本等元数据
        resp, _ = self._req("GET", "/health",
                            headers={"Origin": "https://pro.lceda.cn"})
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "*")

    def test_preflight_allows_editor_origin(self):
        resp, _ = self._req("OPTIONS", "/api/xcheck", headers={
            "Origin": "https://pro.lceda.cn",
            "Access-Control-Request-Method": "POST",
        })
        self.assertEqual(resp.status, 204)
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"),
                         "https://pro.lceda.cn")
        self.assertIn("POST", resp.getheader("Access-Control-Allow-Methods"))
        self.assertIn("Content-Type", resp.getheader("Access-Control-Allow-Headers"))

    def test_cors_rejects_unknown_origin(self):
        resp, _ = self._req("OPTIONS", "/api/xcheck", headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        })
        self.assertEqual(resp.status, 204)
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))
        resp, _ = self._req("GET", "/api/catalog",
                            headers={"Origin": "https://evil.example"})
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))

    def test_unknown_topology_is_400(self):
        resp, body = self._req("POST", "/api/analyze",
                               body=json.dumps({"topo": "nope"}), token=self.TOKEN)
        self.assertEqual(resp.status, 400)
        self.assertFalse(json.loads(body)["ok"])

    def _ws_connect(self, token=True):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        q = f"?token={self.TOKEN}" if token else ""
        sock.sendall((
            f"GET /ws{q} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            self.assertTrue(chunk, "握手未完成连接就断了")
            buf += chunk
        return sock, buf.split(b"\r\n", 1)[0].decode()

    def test_ws_requires_token(self):
        sock, status = self._ws_connect(token=False)
        self.assertIn("401", status)
        sock.close()

    def test_ws_state_roundtrip(self):
        sock, status = self._ws_connect()
        self.assertIn("101", status)
        reader = ws.FrameReader(sock.recv, require_mask=False)
        sock.sendall(ws.encode_client_frame(
            ws.OP_TEXT,
            json.dumps({"type": "update", "id": 42,
                        "payload": {"topo": "rc_lpf"}}).encode()))
        fin, opcode, data = reader.read()
        self.assertEqual(opcode, ws.OP_TEXT)
        msg = json.loads(data)
        self.assertEqual(msg["type"], "state")
        self.assertEqual(msg["id"], 42, "面板靠 id 丢弃过期回包")
        self.assertEqual(msg["state"]["result"]["R"], 1000.0)
        sock.sendall(ws.encode_client_frame(ws.OP_CLOSE, struct.pack("!H", 1000)))
        sock.close()

    def test_ws_ping_pong(self):
        sock, _ = self._ws_connect()
        reader = ws.FrameReader(sock.recv, require_mask=False)
        sock.sendall(ws.encode_client_frame(ws.OP_PING, b"hb"))
        fin, opcode, data = reader.read()
        self.assertEqual(opcode, ws.OP_PONG)
        self.assertEqual(data, b"hb")
        sock.close()

    def test_ws_bad_json_gets_error_not_disconnect(self):
        sock, _ = self._ws_connect()
        reader = ws.FrameReader(sock.recv, require_mask=False)
        sock.sendall(ws.encode_client_frame(ws.OP_TEXT, b"{not json"))
        fin, opcode, data = reader.read()
        self.assertEqual(json.loads(data)["type"], "error")
        sock.sendall(ws.encode_client_frame(ws.OP_TEXT, b'{"type":"ping","id":1}'))
        fin, opcode, data = reader.read()
        self.assertEqual(json.loads(data)["type"], "pong")
        sock.close()


if __name__ == "__main__":
    unittest.main()
