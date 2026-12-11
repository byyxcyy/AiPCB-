"""MCP stdio 服务（v0.17 欠账批第 6 步）：契约、schema 生成、错误语义。

测的是**契约**，不是数值：工具有没有从声明生成、调用是否等价于
``trace <cmd> --json``、退出码 0/2 与传输故障是否区分、通知不回包。
"""

from __future__ import annotations

import io
import json
import unittest

from tracelab import mcp


def _roundtrip(lines: list[dict]) -> list[dict]:
    """把消息喂给 serve()，收集所有响应（忽略空行）。"""
    stdin = io.StringIO("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")
    stdout = io.StringIO()
    mcp.serve(stdin, stdout)
    return [json.loads(x) for x in stdout.getvalue().splitlines() if x.strip()]


def _call(name: str, arguments: dict) -> dict:
    out = _roundtrip([{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments}}])
    return out[0]


def _payload(resp: dict) -> dict:
    return json.loads(resp["result"]["content"][0]["text"])


class ToolSchemaTest(unittest.TestCase):
    def setUp(self):
        self.tools = {t["name"]: t for t in mcp.build_tools()}

    def test_tool_set_is_generated_from_declarations(self):
        self.assertEqual(len(self.tools), 15)
        for key in ("rc_lpf", "divider", "sallen_key", "ldo_stability"):
            for prefix in ("solve_", "layout_"):
                self.assertIn(prefix + key, self.tools)
        for key in ("rc_lpf", "sallen_key"):
            self.assertIn("simulate_" + key, self.tools)
        # LDO 没有 AC 网表：不生成 simulate / render 工具（没有就是没有）
        self.assertNotIn("simulate_ldo_stability", self.tools)

    def test_ldo_inputs_come_from_declaration(self):
        props = self.tools["solve_ldo_stability"]["inputSchema"]["properties"]
        req = self.tools["solve_ldo_stability"]["inputSchema"]["required"]
        self.assertEqual(set(req), {"part", "vin", "iout", "ta"})
        self.assertEqual(props["en_mode"]["enum"], ["vin", "ext"])
        self.assertEqual(props["en_mode"]["default"], "vin")
        self.assertEqual(props["cin_part"]["type"], "string")
        self.assertIn("参数表", props["cin_part"]["description"])

    def test_layout_is_plan_only_by_default(self):
        for name in ("layout_rc_lpf", "layout_ldo_stability"):
            props = self.tools[name]["inputSchema"]["properties"]
            self.assertIs(props["apply"]["default"], False)
            self.assertIn("page", self.tools[name]["inputSchema"]["required"])

    def test_every_tool_has_complete_schema(self):
        for name, tool in self.tools.items():
            schema = tool["inputSchema"]
            self.assertEqual(schema["type"], "object", name)
            self.assertIn("required", schema, name)
            for prop in schema["properties"].values():
                self.assertIn("type", prop, name)


class ProtocolTest(unittest.TestCase):
    def test_initialize_and_list(self):
        out = _roundtrip([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "ping"},
        ])
        self.assertEqual(len(out), 3)          # 通知不回包
        self.assertEqual(out[0]["result"]["protocolVersion"], mcp.PROTOCOL_VERSION)
        self.assertEqual(out[0]["result"]["serverInfo"]["name"], "trace")
        self.assertEqual(len(out[1]["result"]["tools"]), 15)
        self.assertEqual(out[2]["result"], {})

    def test_unknown_method_and_bad_json(self):
        stdin = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"bogus"}\n'
                            'not json\n')
        stdout = io.StringIO()
        mcp.serve(stdin, stdout)
        out = [json.loads(x) for x in stdout.getvalue().splitlines()]
        self.assertEqual(out[0]["error"]["code"], -32601)
        self.assertEqual(out[1]["error"]["code"], -32700)

    def test_unknown_tool_is_an_error(self):
        resp = _call("nope", {})
        self.assertEqual(resp["error"]["code"], -32602)

    def test_unknown_argument_is_refused(self):
        resp = _call("solve_rc_lpf", {"fc": "1k", "nonesuch": 1})
        self.assertTrue(resp["result"]["isError"])
        self.assertIn("不认识的参数", resp["result"]["content"][0]["text"])


class ToolCallTest(unittest.TestCase):
    def test_solve_equals_cli_json(self):
        resp = _call("solve_rc_lpf", {"fc": "1k", "rs": "100", "rl": "1M"})
        payload = _payload(resp)
        self.assertFalse(resp["result"]["isError"])
        self.assertEqual(payload["exitCode"], 0)
        result = payload["data"]["result"]
        self.assertEqual(result["topology"], "rc_lpf")
        self.assertAlmostEqual(result["fc_actual_hz"], 1000, delta=5)

    def test_infeasible_is_a_result_not_a_transport_error(self):
        resp = _call("solve_rc_lpf", {"fc": "1G"})
        payload = _payload(resp)
        self.assertFalse(resp["result"]["isError"])
        self.assertEqual(payload["exitCode"], 2)
        self.assertEqual(payload["data"]["result"]["feasibility"], "infeasible")

    def test_ldo_solve_carries_cin_and_stability(self):
        resp = _call("solve_ldo_stability", {
            "part": "C2867572", "vin": 5, "iout": 0.5, "ta": 25,
            "cout_part": "C15850", "cin_part": "C15849"})
        r = _payload(resp)["data"]["result"]
        self.assertEqual(r["cin_uf_nom"], 1.0)
        self.assertEqual(r["stability"], "pass")
        self.assertEqual(r["en_mode"], "vin")
        self.assertEqual(len(r["margins"]), 7)

    def test_params_bias_and_esr(self):
        bias = _payload(_call("params_bias", {"lcsc": "C19702", "voltage": 5}))
        self.assertAlmostEqual(bias["data"]["factor"], 0.2829, places=3)
        esr = _payload(_call("params_esr", {"lcsc": "C15850", "freq": "100k"}))
        self.assertAlmostEqual(esr["data"]["esr_ohm"], 0.006407, places=6)

    def test_params_audit_reports_no_curve_gap(self):
        au = _payload(_call("params_audit", {}))["data"]
        self.assertTrue(au["ok"])
        self.assertFalse(any("偏压曲线" in w for w in au["warn"]))

    def test_missing_required_argument_is_an_error(self):
        resp = _call("solve_rc_lpf", {})
        self.assertTrue(resp["result"]["isError"])


class ArgvTest(unittest.TestCase):
    def test_layout_apply_is_explicit(self):
        _, argv = mcp._argv_for_tool("layout_rc_lpf",
                                     {"fc": "1k", "page": "P1"})
        self.assertNotIn("--apply", argv)
        self.assertIn("--page", argv)
        _, argv2 = mcp._argv_for_tool("layout_rc_lpf",
                                      {"fc": "1k", "page": "P1", "apply": True})
        self.assertIn("--apply", argv2)

    def test_flag_names_follow_cli(self):
        cmd, argv = mcp._argv_for_tool("solve_ldo_stability", {
            "part": "C2867572", "vin": 5, "iout": 0.5, "ta": 25,
            "cin_part": "C15849", "en_mode": "ext"})
        self.assertEqual(cmd, "solve")
        self.assertIn("--cin-part", argv)
        self.assertIn("--en-mode", argv)
        self.assertIn("ext", argv)
        self.assertEqual(argv[-1], "--json")
