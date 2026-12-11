"""批 A 第 2 步：统一 ``solve()`` 与去拓扑分支的机械契约。

这一步的验收是「4 个拓扑的人类输出与 JSON 快照逐字不变」（38 条基线），
这里再钉住三件重构本身必须成立的事：

1. **每个类都有统一适配器**：``TOPOLOGY.solve(Request) -> Outcome``，
   CLI / HTTP / 面板不再各写一套输入解析；
2. **调度层没有拓扑分支**：``cli`` / ``server`` / ``margins`` / ``report``
   里不允许出现按拓扑名分叉的代码（加类 = 加声明 + 模块 + 适配器）；
3. **能力是可查的**：simulate / xcheck / 画布 deck 有没有，从适配器属性就能回答，
   而不是靠调用方记住"哪个拓扑支持什么"。
"""

from __future__ import annotations

import json
import tempfile
import types
import unittest
from pathlib import Path

from tracelab import cli, kernel, margins, report, server
from tracelab.kernel import (
    Request,
    RequestError,
    SpecError,
    UnsupportedFeature,
    default_registry,
    load_registry,
)
from tracelab.topologies import REGISTRY

SERVICE = Path(__file__).resolve().parents[1] / "tracelab"

#: 每个类的最小输入：只给"没有默认值就必须显式给"的那些。
MINIMAL = {
    "rc_lpf": {"fc": "1k"},
    "divider": {"vin": "5", "vout": "3.3", "i_ma": "1"},
    "sallen_key": {"fc": "1k", "q": "0.707"},
    "ldo_stability": {"part": "C2867572", "vin": "5", "iout": "0.5",
                      "ta": "25", "cout_part": "C15850"},
}


class UniformSolveTest(unittest.TestCase):
    def test_every_class_has_a_driver(self):
        registry = default_registry()
        self.assertEqual(registry.keys(), sorted(REGISTRY))
        for entry in registry:
            with self.subTest(key=entry.key):
                self.assertIsNotNone(entry.driver)
                self.assertEqual(entry.driver.key, entry.key)
                self.assertTrue(callable(entry.driver.solve))

    def test_solve_takes_one_request_and_returns_outcome(self):
        for key, inputs in MINIMAL.items():
            with self.subTest(key=key):
                req = Request.from_mapping(key, inputs)
                outcome = default_registry().get(key).solve_request(req)
                self.assertIsInstance(outcome, kernel.Outcome)
                self.assertEqual(outcome.result["topology"], key)
                self.assertIsInstance(outcome.parts, list)
                self.assertIn(outcome.result["feasibility"],
                              ("ok", "warn", "infeasible"))

    def test_driver_solve_is_the_registry_entry(self):
        req = Request.from_mapping("rc_lpf", {"fc": "1k"})
        entry = default_registry().get("rc_lpf")
        self.assertEqual(entry.solve_request(req).result,
                         entry.driver.solve(req).result)

    def test_server_uses_the_same_solve(self):
        payload = {"topo": "rc_lpf", "fc": "1k", "rs": "100", "rl": "1M"}
        args = cli.build_parser().parse_args(
            ["solve", "--topo", "rc_lpf", "--fc", "1k", "--rs", "100",
             "--rl", "1M"])
        result, _ = cli._solve_from_args(args)
        self.assertEqual(server._solve(payload), result)

    def test_cli_solve_from_args_delegates(self):
        args = cli.build_parser().parse_args(
            ["solve", "--topo", "divider", "--vin", "5", "--vout", "3.3",
             "--i-ma", "1"])
        result, parts = cli._solve_from_args(args)
        self.assertEqual(result["topology"], "divider")
        self.assertEqual(parts, [])


class RequestTest(unittest.TestCase):
    def test_from_namespace_and_mapping_agree(self):
        ns = cli.build_parser().parse_args(
            ["solve", "--topo", "rc_lpf", "--fc", "1k", "--rs", "100"])
        a = Request.from_namespace(ns)
        b = Request.from_mapping("rc_lpf", {"fc": "1k", "rs": "100"})
        self.assertEqual(a.topology, b.topology)
        self.assertEqual(a.get("fc"), b.get("fc"))
        self.assertEqual(a.topo, "rc_lpf")

    def test_attribute_access_and_missing(self):
        req = Request.from_mapping("rc_lpf", {"fc": "1k", "temp": None})
        self.assertEqual(req.fc, "1k")
        self.assertIsNone(req.temp)           # 显式 None 与"缺省"同义
        with self.assertRaises(AttributeError):
            _ = req.not_there
        self.assertEqual(req.get("not_there", "fallback"), "fallback")

    def test_inputs_are_read_only(self):
        req = Request.from_mapping("rc_lpf", {"fc": "1k"})
        with self.assertRaises(TypeError):
            req.inputs["fc"] = "2k"      # type: ignore[index]

    def test_empty_topology_is_rejected(self):
        with self.assertRaises(RequestError):
            Request("")
        with self.assertRaises(RequestError):
            Request.from_namespace(types.SimpleNamespace(cmd="solve"))

    def test_to_dict_drops_non_json_values(self):
        ns = types.SimpleNamespace(topo="rc_lpf", fc="1k",
                                   func=lambda: None, cmd="solve")
        payload = Request.from_namespace(ns).to_dict()
        self.assertEqual(payload["topology"], "rc_lpf")
        self.assertNotIn("func", payload["inputs"])
        self.assertEqual(json.loads(json.dumps(payload))["inputs"]["fc"], "1k")


class CapabilityTest(unittest.TestCase):
    def test_capabilities_are_queryable(self):
        registry = default_registry()
        for key, sim, xchk, canvas in (
                ("rc_lpf", True, True, True),
                ("divider", False, True, True),
                ("sallen_key", True, True, False),
                ("ldo_stability", False, False, False)):
            with self.subTest(key=key):
                driver = registry.get(key).driver
                self.assertEqual(driver.can_simulate, sim)
                self.assertEqual(driver.can_xcheck, xchk)
                self.assertEqual(driver.can_canvas_deck, canvas)

    def test_missing_capability_is_an_explicit_error(self):
        ldo = default_registry().get("ldo_stability").driver
        with self.assertRaises(UnsupportedFeature) as ctx:
            ldo.xcheck(Request.from_mapping("ldo_stability", MINIMAL["ldo_stability"]),
                       {}, [], Path(tempfile.gettempdir()))
        self.assertIn("没有 AC/瞬态网表", str(ctx.exception))

    def test_model_deck_only_where_it_exists(self):
        registry = default_registry()
        for key in ("rc_lpf", "divider", "sallen_key"):
            with self.subTest(key=key):
                req = Request.from_mapping(key, MINIMAL[key])
                outcome = registry.get(key).solve_request(req)
                self.assertIsNotNone(registry.get(key).driver.deck(outcome.result))
        ldo_req = Request.from_mapping("ldo_stability", MINIMAL["ldo_stability"])
        ldo_out = registry.get("ldo_stability").solve_request(ldo_req)
        self.assertIsNone(registry.get("ldo_stability").driver.deck(ldo_out.result))


class NoDispatchBranchTest(unittest.TestCase):
    """§13 验收 1：调度与展示层不允许按拓扑名分叉。"""

    def _source(self, name: str) -> str:
        return (SERVICE / name).read_text(encoding="utf-8")

    def test_no_topology_branches_in_dispatch_layers(self):
        for name in ("cli.py", "server.py", "margins.py", "report.py"):
            with self.subTest(file=name):
                src = self._source(name)
                self.assertNotIn("if topo ==", src)
                self.assertNotIn("if args.topo ==", src)
                self.assertNotIn('"topology" ==', src)

    def test_cli_does_not_import_module_solve_directly(self):
        src = self._source("cli.py")
        self.assertNotIn("get_topology(", src)
        self.assertIn("_driver(", src)


class RegistryDriverValidationTest(unittest.TestCase):
    """适配器写错（key 不一致 / 没有 solve）时加载即失败，而不是运行期报错。"""

    @staticmethod
    def _decl() -> dict:
        return {
            "schema": kernel.TOPOLOGY_SCHEMA,
            "kind": "topology",
            "title": "测试拓扑",
            "maturity": "draft",
            "ports": [{"name": "IN"}],
            "validity": {"rules": ["R > 0"], "assumptions": ["集总"]},
            # 批 A 第 3 步起注册表要求接口完整；能力全 false 才能和假适配器对上。
            "capabilities": {name: name == "solve" for name in kernel.CAPABILITIES},
            "inputs": [{"name": "fc", "label": "截止频率", "type": "float",
                        "required": True},
                       {"name": "r_part", "label": "电阻料号", "type": "part",
                        "roles": ["R"], "required": False, "group": "binding"}],
            "outputs": [{"name": "summary", "label": "结果", "source": "result",
                         "visual": {"kind": "table", "columns": ["fc_actual_hz"]}}],
            "parts": [{"role": "R", "kinds": ["resistor"], "label": "电阻",
                       "required": True}],
            "circuit": {"nodes": ["IN", "OUT", "GND"],
                        "parts": [{"role": "R", "type": "resistor",
                                   "at": [10, 10]}],
                        "wires": [["IN", "R.a"], ["R.b", "OUT"], ["OUT", "GND"]]},
        }

    def _load(self, module):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td)
            (directory / "x.json").write_text(
                json.dumps(self._decl(), ensure_ascii=False), encoding="utf-8")
            return load_registry(directory, {"x": module})

    def test_driver_key_must_match(self):
        module = types.SimpleNamespace(
            solve=lambda **kw: None,
            TOPOLOGY=types.SimpleNamespace(key="y", solve=lambda req: None))
        with self.assertRaises(SpecError) as ctx:
            self._load(module)
        self.assertIn("key", str(ctx.exception))

    def test_driver_must_have_solve(self):
        module = types.SimpleNamespace(
            solve=lambda **kw: None,
            TOPOLOGY=types.SimpleNamespace(key="x"))
        with self.assertRaises(SpecError) as ctx:
            self._load(module)
        self.assertIn("solve", str(ctx.exception))

    def test_module_without_driver_still_loads_but_has_no_unified_entry(self):
        module = types.SimpleNamespace(solve=lambda **kw: None)
        registry = self._load(module)
        self.assertIsNone(registry.get("x").driver)
        with self.assertRaises(SpecError) as ctx:
            registry.get("x").solve_request(Request.from_mapping("x", {}))
        self.assertIn("TOPOLOGY", str(ctx.exception))


class LegacyOutputGuardTest(unittest.TestCase):
    """适配器只搬编排，不改输出：关键措辞仍由类提供（其余由 38 条快照钉住）。"""

    def test_infeasible_heading_differs_only_where_it_should(self):
        registry = default_registry()
        self.assertEqual(registry.get("ldo_stability").driver.infeasible_heading(),
                         "✗ 判定不通过")
        for key in ("rc_lpf", "divider", "sallen_key"):
            with self.subTest(key=key):
                self.assertEqual(registry.get(key).driver.infeasible_heading(),
                                 "✗ 无解")

    def test_margins_come_from_the_class(self):
        req = Request.from_mapping("rc_lpf", {"fc": "1k"})
        result = default_registry().get("rc_lpf").solve_request(req).result
        items = default_registry().get("rc_lpf").driver.margins(
            result, None, [], None, {})
        self.assertTrue(items)
        self.assertTrue(all(isinstance(m, margins.Margin) for m in items))

    def test_report_section_is_owned_by_the_class(self):
        ldo_req = Request.from_mapping("ldo_stability", MINIMAL["ldo_stability"])
        ldo_result = default_registry().get("ldo_stability").solve_request(ldo_req).result
        md = report.to_markdown(report.design_report(
            ldo_result, {"params": []}))
        self.assertIn("LDO 工作点与稳定性", md)
        rc_req = Request.from_mapping("rc_lpf", {"fc": "1k"})
        rc_result = default_registry().get("rc_lpf").solve_request(rc_req).result
        md2 = report.to_markdown(report.design_report(
            rc_result, {"params": []}))
        self.assertNotIn("LDO 工作点与稳定性", md2)


if __name__ == "__main__":
    unittest.main()
