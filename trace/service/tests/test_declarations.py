"""批 A 第 3 步：声明接口（inputs / outputs / parts / circuit / capabilities）。

钉五件事：

1. 四个类都写全接口五节，且 ``capabilities`` 与适配器的 ``can_*`` 属性逐项一致；
2. 声明的输入名同时是 CLI flag 与面板字段——声明不是"另写一份清单"；
3. ``parts`` ↔ ``circuit`` ↔ 绑定输入三处角色一致，没有绑不上的器件；
4. ``outputs`` 只用三种图元（xy / bands / table），每行都有来源；
5. 缺字段/写错时给**可读**错误：消息要点名是哪个字段（负例逐条断言）。

本步不改任何输出：38 条 CLI 快照仍逐字一致（``tools/snapshot_cli.py``）。
"""

from __future__ import annotations

import argparse
import json
import re
import tempfile
import types
import unittest
from pathlib import Path

from tracelab import cli
from tracelab.kernel import (
    CAPABILITIES,
    CAPABILITY_FLAGS,
    INPUT_TYPES,
    INTERFACE_SECTIONS,
    TOPOLOGY_SCHEMA,
    VISUAL_KINDS,
    SpecError,
    load_registry,
    parse_spec,
)
from tracelab.topologies import REGISTRY

REPO = Path(__file__).resolve().parents[2]
PANEL = REPO / "panel" / "index.html"

#: 面板里不是"拓扑输入"的控件（视口缩放等纯展示项）。
PANEL_UI_ONLY = {"viewport"}


def _decl(**overrides) -> dict:
    """一份最小但**完整**的声明：任何一节缺席都会被 require_interface 拒绝。"""
    data = {
        "schema": TOPOLOGY_SCHEMA,
        "kind": "topology",
        "title": "测试拓扑",
        "maturity": "draft",
        "ports": [{"name": "IN", "type": "analog"},
                  {"name": "GND", "type": "ground"}],
        "models": [{"name": "fc", "expr": "1/(2*pi*R*C)"}],
        "validity": {"rules": ["R > 0"], "assumptions": ["集总参数"]},
        "requirements": {},
        "known_issues": ["仅用于测试"],
        "capabilities": {name: name == "solve" for name in CAPABILITIES},
        "inputs": [
            {"name": "fc", "label": "截止频率", "type": "float", "required": True},
            {"name": "r_part", "label": "电阻料号", "type": "part",
             "roles": ["R"], "required": False, "group": "binding"},
        ],
        "outputs": [{"name": "summary", "label": "结果", "source": "result",
                     "visual": {"kind": "table", "columns": ["fc_actual_hz"]}}],
        "parts": [{"role": "R", "kinds": ["resistor"], "label": "电阻",
                   "required": True}],
        "circuit": {
            "nodes": ["IN", "OUT", "GND"],
            "parts": [{"role": "R", "type": "resistor", "at": [10, 10]}],
            "wires": [["IN", "R.a"], ["R.b", "OUT"], ["OUT", "GND"]],
        },
    }
    data.update(overrides)
    return data


class _Driver:
    """假的适配器：能力全是 false，只有一处 ``solve``。"""

    key = "x"

    def solve(self, req):              # pragma: no cover - 只用于加载校验
        return None


def _module(driver=None) -> types.SimpleNamespace:
    module = types.SimpleNamespace(solve=lambda **kw: None)
    if driver is not None:
        module.TOPOLOGY = driver
    return module


def _load(decl: dict, driver=None):
    """在临时目录里加载一份声明（走注册表的完整校验）。"""
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "x.json").write_text(
            json.dumps(decl, ensure_ascii=False), encoding="utf-8")
        return load_registry(td, {"x": _module(driver)})


def _cli_flags() -> set[str]:
    """把 ``build_parser()`` 里所有子命令的 option string 收集成并集。"""
    flags: set[str] = set()

    def walk(parser: argparse.ArgumentParser) -> None:
        for action in parser._actions:
            flags.update(action.option_strings)
            if isinstance(action, argparse._SubParsersAction):
                for sub in action.choices.values():
                    walk(sub)

    walk(cli.build_parser())
    return flags


def _panel_fields() -> set[str]:
    text = PANEL.read_text(encoding="utf-8")
    return set(re.findall(r'name="([a-z][a-z0-9_]*)"', text)) - PANEL_UI_ONLY


class DeclarationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = load_registry()

    def test_every_topology_has_complete_interface(self):
        for entry in self.registry:
            with self.subTest(key=entry.key):
                spec = entry.spec
                for section in INTERFACE_SECTIONS:
                    self.assertIsNotNone(getattr(spec, section),
                                         f"{entry.key}.{section} 必须声明")
                self.assertTrue(spec.inputs)
                self.assertTrue(spec.outputs)
                self.assertTrue(spec.parts)
                self.assertTrue(spec.circuit.nodes)
                self.assertEqual(set(spec.capabilities), set(CAPABILITIES))

    def test_capabilities_match_adapter_flags(self):
        """声明说"能做"就必须真有那个方法；反过来也不许瞒着（A3 的双向校验）。"""
        for entry in self.registry:
            with self.subTest(key=entry.key):
                self.assertTrue(entry.spec.supports("solve"))
                for name, flag in CAPABILITY_FLAGS.items():
                    declared = entry.spec.supports(name)
                    actual = bool(getattr(entry.driver, flag, False))
                    self.assertEqual(declared, actual,
                                     f"{entry.key}.{name} 与 {flag} 不一致")

    def test_capability_matrix_is_pinned(self):
        """ADR-032 的口径不能靠"记得"：LDO 没有 simulate/xcheck/deck，
        divider 没有 simulate，SK 没有画布 deck。"""
        expected = {
            "rc_lpf": {"solve", "simulate", "xcheck", "deck", "canvas_deck",
                       "design", "layout"},
            "divider": {"solve", "xcheck", "deck", "canvas_deck",
                        "design", "layout"},
            "sallen_key": {"solve", "simulate", "xcheck", "deck",
                           "design", "layout"},
            "ldo_stability": {"solve", "design", "layout"},
        }
        for key, yes in expected.items():
            enabled = {name for name in CAPABILITIES
                       if self.registry.supports(key, name)}
            with self.subTest(key=key):
                self.assertEqual(enabled, yes)

    def test_maturity_matches_adr_025_and_032(self):
        expected = {"rc_lpf": "golden", "divider": "golden",
                    "sallen_key": "golden", "ldo_stability": "analytic"}
        for key, maturity in expected.items():
            with self.subTest(key=key):
                self.assertEqual(self.registry.get(key).spec.maturity, maturity)

    def test_required_inputs_are_pinned(self):
        expected = {
            "rc_lpf": {"fc"},
            "divider": {"vin", "vout"},
            "sallen_key": {"fc", "q"},
            "ldo_stability": {"part", "vin", "iout", "ta"},
        }
        for key, required in expected.items():
            with self.subTest(key=key):
                got = {i.name for i in self.registry.get(key).spec.inputs
                       if i.required}
                self.assertEqual(got, required)

    def test_every_input_is_a_cli_flag(self):
        """声明里的名字就是 ``--flag``：A4 由声明生成 CLI 时靠这条前提。"""
        flags = _cli_flags()
        for entry in self.registry:
            for item in entry.spec.inputs:
                with self.subTest(key=entry.key, input=item.name):
                    self.assertIn("--" + item.name.replace("_", "-"), flags)

    def test_panel_has_no_undeclared_fields(self):
        """面板只画声明里有的输入（方向是"面板 ⊆ 声明"，反向由 A4/B1 收口）。"""
        declared = {item.name for entry in self.registry
                    for item in entry.spec.inputs}
        unknown = sorted(_panel_fields() - declared)
        self.assertEqual(unknown, [],
                         f"面板有声明里没有的字段：{unknown}——先补声明，别让面板自成一套")

    def test_input_types_and_groups_are_known(self):
        for entry in self.registry:
            for item in entry.spec.inputs:
                with self.subTest(key=entry.key, input=item.name):
                    self.assertIn(item.type, INPUT_TYPES)
                    self.assertTrue(item.label.strip())
                    if item.type in ("part", "chip"):
                        self.assertTrue(item.roles, "绑定输入必须说填哪个角色")
                    if item.type == "chip":
                        self.assertTrue(item.table)

    def test_every_declared_part_is_bindable_and_drawn(self):
        for entry in self.registry:
            spec = entry.spec
            roles = set(spec.part_roles)
            with self.subTest(key=entry.key, aspect="circuit"):
                self.assertEqual({p.role for p in spec.circuit.parts}, roles)
            with self.subTest(key=entry.key, aspect="inputs"):
                covered = {r for item in spec.inputs for r in item.roles}
                self.assertEqual(covered, roles,
                                 f"{entry.key}: 没被任何输入覆盖的角色 "
                                 f"{sorted(roles - covered)}")
            with self.subTest(key=entry.key, aspect="adapter"):
                used = set(getattr(entry.driver, "roles", ()))
                self.assertTrue(used <= roles,
                                f"{entry.key}: 适配器用了未声明的角色 {sorted(used - roles)}")

    def test_ldo_declares_all_layout_roles(self):
        """LDO 落图是 4 器件（U/CIN/COUT/CBYP）；少一个就是"漏画一颗"。"""
        spec = self.registry.get("ldo_stability").spec
        self.assertEqual(set(spec.part_roles), {"U", "CIN", "COUT", "CBYP"})
        required = {p.role for p in spec.parts if p.required}
        self.assertEqual(required, {"U", "CIN", "COUT"})   # CBYP 可选

    def test_outputs_use_the_three_primitives(self):
        kinds = set()
        for entry in self.registry:
            for out in entry.spec.outputs:
                with self.subTest(key=entry.key, output=out.name):
                    self.assertIn(out.visual["kind"], VISUAL_KINDS)
                    self.assertTrue(out.label.strip())
                    self.assertTrue(out.source.strip(), "输出要说明来自哪一块")
                    kinds.add(out.visual["kind"])
        self.assertEqual(kinds, set(VISUAL_KINDS),
                         "三种图元都要有真实用例（否则 B3 无从验证）")

    def test_circuit_wires_are_consistent(self):
        for entry in self.registry:
            circuit = entry.spec.circuit
            nodes = set(circuit.nodes)
            used = {token for wire in circuit.wires for token in wire}
            with self.subTest(key=entry.key):
                self.assertTrue(nodes <= used, "每个节点都要真的接上")
                for wire in circuit.wires:
                    self.assertNotEqual(wire[0], wire[1])
                    for token in wire:
                        self.assertTrue(token in nodes or "." in token,
                                        f"{entry.key}: 端点 {token!r} 既不是节点也不是角色端子")

    def test_to_dict_is_json_serializable_and_keeps_sections(self):
        for entry in self.registry:
            payload = entry.spec.to_dict()
            with self.subTest(key=entry.key):
                self.assertEqual(payload["schema"], TOPOLOGY_SCHEMA)
                self.assertEqual(len(payload["inputs"]), len(entry.spec.inputs))
                self.assertEqual(len(payload["outputs"]), len(entry.spec.outputs))
                self.assertEqual(len(payload["parts"]), len(entry.spec.parts))
                self.assertIn("nodes", payload["circuit"])
                self.assertEqual(json.loads(json.dumps(payload, ensure_ascii=False)),
                                 payload)

    def test_all_four_registered_keys_are_covered(self):
        self.assertEqual(self.registry.keys(), sorted(REGISTRY))

    def test_interface_sections_stay_out_of_report_meta(self):
        """声明长出机器接口，但报告仍是"文档视图"：批 A 的输出逐字不变。"""
        from tracelab import binding

        for entry in self.registry:
            meta = binding.topology_meta(entry.key)
            with self.subTest(key=entry.key):
                self.assertEqual(set(INTERFACE_SECTIONS) & set(meta), set())
                self.assertTrue(meta.get("title"))
                self.assertIn("validity", meta)

        # 钉住 rc_lpf 的文档键集合：加一节接口不该改动这份元数据。
        self.assertEqual(set(binding.topology_meta("rc_lpf")), {
            "id", "kind", "title", "ports", "variables", "spec", "models",
            "requirements", "validity", "tradeoffs", "known_issues",
            "maturity", "maturity_note",
        })


class DeclarationErrorTest(unittest.TestCase):
    """写错时错误消息要能定位；不能"加载成功但声明是空的"。"""

    def test_input_field_errors(self):
        def single(**patch):
            item = {"name": "fc", "label": "截止频率", "type": "float",
                    "required": False}
            item.update(patch)
            return _decl(inputs=[item])

        cases = {
            "未知 type": ({"type": "complex"}, "inputs[0].type"),
            "range 用在 text 上": ({"type": "text", "range": [0, 1]},
                                   "inputs[0].range"),
            "enum 缺 choices": ({"type": "enum"}, "choices"),
            "part 缺 roles": ({"type": "part"}, "roles"),
            "chip 缺 table": ({"type": "chip", "roles": ["R"]}, "table"),
            "required 又给 default": ({"required": True, "default": 1000},
                                      "default"),
            "default 超出 range": ({"range": [1, 10], "default": 100},
                                   "不在 range"),
            "default 类型不对": ({"default": "abc"}, "default"),
            "名字不是标识符": ({"name": "Fc"}, "--<name>"),
        }
        for label, (patch, fragment) in cases.items():
            with self.subTest(label):
                with self.assertRaises(SpecError) as ctx:
                    parse_spec("x", single(**patch))
                self.assertIn(fragment, str(ctx.exception))

        missing_required = single()
        missing_required["inputs"][0].pop("required")
        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", missing_required)
        self.assertIn("required", str(ctx.exception))

        # 正向对照：float 允许 "inf"（rl 的默认值），不能被默认值校验误伤。
        parse_spec("x", single(default="inf"))

    def test_duplicate_and_empty_sections(self):
        data = _decl()
        data["inputs"].append(dict(data["inputs"][0]))
        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", data)
        self.assertIn("inputs 名字重复", str(ctx.exception))

        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", _decl(inputs=[]))
        self.assertIn("inputs 必须是非空数组", str(ctx.exception))

    def test_output_visual_errors(self):
        cases = {
            "未知图元": ({"kind": "pie"}, "visual.kind"),
            "xy 缺 series": ({"kind": "xy", "x": "f_hz"}, "series"),
            "xy 缺横轴": ({"kind": "xy", "series": ["mag_db"]}, "visual.x"),
            "table 缺 columns": ({"kind": "table"}, "columns"),
            "table 混入 series": ({"kind": "table", "columns": ["a"],
                                   "series": ["b"]}, "series/x"),
            "未定义的键": ({"kind": "table", "columns": ["a"], "zoom": 2}, "未定义的键"),
        }
        for label, (visual, fragment) in cases.items():
            with self.subTest(label):
                data = _decl(outputs=[{"name": "o", "label": "结果",
                                       "source": "result", "visual": visual}])
                with self.assertRaises(SpecError) as ctx:
                    parse_spec("x", data)
                self.assertIn(fragment, str(ctx.exception))

        data = _decl(outputs=[{"name": "o", "label": "结果", "source": "result",
                               "visual": {"kind": "table", "columns": ["a"]}},
                              {"name": "o", "label": "结果2", "source": "result",
                               "visual": {"kind": "table", "columns": ["b"]}}])
        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", data)
        self.assertIn("outputs 名字重复", str(ctx.exception))

    def test_part_errors(self):
        cases = {
            "角色必须大写": ({"role": "r1"}, "大写标识符"),
            "未知 kind": ({"kinds": ["ferrite"]}, "未知器件类型"),
            "缺 required": ({"required": None}, "required"),
        }
        for label, (patch, fragment) in cases.items():
            with self.subTest(label):
                part = {"role": "R", "kinds": ["resistor"], "label": "电阻",
                        "required": True}
                part.update(patch)
                with self.assertRaises(SpecError) as ctx:
                    parse_spec("x", _decl(parts=[part]))
                self.assertIn(fragment, str(ctx.exception))

    def test_circuit_errors(self):
        base = {"nodes": ["IN", "OUT", "GND"],
                "parts": [{"role": "R", "type": "resistor", "at": [10, 10]}],
                "wires": [["IN", "R.a"], ["R.b", "OUT"], ["OUT", "GND"]]}
        cases = {
            "未知节点": ({"wires": [["IN", "R.a"], ["R.b", "NOPE"], ["OUT", "GND"]]},
                        "未声明的节点"),
            "未声明角色": ({"wires": [["IN", "Q.a"], ["R.b", "OUT"], ["OUT", "GND"]]},
                          "未声明的器件角色"),
            "自环": ({"wires": [["IN", "IN"], ["R.b", "OUT"], ["OUT", "GND"]]},
                    "两端相同"),
            "悬空节点": ({"nodes": ["IN", "OUT", "GND", "NC"],
                          "wires": [["IN", "R.a"], ["R.b", "OUT"], ["OUT", "GND"]]},
                        "没有任何连线"),
            "非法朝向": ({"parts": [{"role": "R", "type": "resistor",
                                     "at": [10, 10], "orient": 45}]},
                        "orient"),
            "坐标不是两个数": ({"parts": [{"role": "R", "type": "resistor",
                                          "at": [10]}]}, "at"),
        }
        for label, (patch, fragment) in cases.items():
            with self.subTest(label):
                circuit = dict(base)
                circuit.update(patch)
                with self.assertRaises(SpecError) as ctx:
                    parse_spec("x", _decl(circuit=circuit))
                self.assertIn(fragment, str(ctx.exception))

    def test_registry_requires_complete_interface(self):
        for section in INTERFACE_SECTIONS:
            with self.subTest(section=section):
                data = _decl()
                data.pop(section)
                if section == "parts":
                    data.pop("circuit")   # 少了 parts，circuit 的角色就无从核对
                with self.assertRaises(SpecError) as ctx:
                    _load(data)
                self.assertIn(section, str(ctx.exception))
                self.assertIn("接口必须完整", str(ctx.exception))

    def test_circuit_part_must_be_declared_and_wired(self):
        """示意图多画一颗器件：它既不在 parts 里，也没接线——两处都要报。"""
        extra = _decl(parts=[{"role": "R", "kinds": ["resistor"], "label": "电阻",
                              "required": True},
                             {"role": "C", "kinds": ["capacitor"], "label": "电容",
                              "required": True}],
                      inputs=[{"name": "fc", "label": "截止频率", "type": "float",
                               "required": True},
                              {"name": "r_part", "label": "电阻料号", "type": "part",
                               "roles": ["R"], "required": False,
                               "group": "binding"},
                              {"name": "c_part", "label": "电容料号", "type": "part",
                               "roles": ["C"], "required": False,
                               "group": "binding"}])
        with self.assertRaises(SpecError) as ctx:
            _load(extra)
        self.assertIn("circuit 与 parts", str(ctx.exception))

        data = _decl()
        data["circuit"]["parts"].append(
            {"role": "C", "type": "capacitor", "at": [20, 10]})
        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", data)
        self.assertIn("不在 parts 声明里", str(ctx.exception))

        data = _decl(parts=[{"role": "R", "kinds": ["resistor"], "label": "电阻",
                             "required": True},
                            {"role": "C", "kinds": ["capacitor"], "label": "电容",
                             "required": True}])
        data["circuit"]["parts"].append(
            {"role": "C", "type": "capacitor", "at": [20, 10]})
        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", data)
        self.assertIn("没有任何连线", str(ctx.exception))

    def test_registry_requires_full_capabilities(self):
        data = _decl(capabilities={"solve": True})
        with self.assertRaises(SpecError) as ctx:
            _load(data)
        self.assertIn("capabilities 必须写全", str(ctx.exception))

    def test_registry_rejects_capability_drift(self):
        class Drift(_Driver):
            can_simulate = True          # 声明里是 false

        with self.assertRaises(SpecError) as ctx:
            _load(_decl(), Drift())
        self.assertIn("capabilities.simulate", str(ctx.exception))
        self.assertIn("can_simulate", str(ctx.exception))

    def test_registry_rejects_section_inconsistency(self):
        bad = _decl(parts=[{"role": "R", "kinds": ["resistor"], "label": "电阻",
                            "required": True},
                           {"role": "C", "kinds": ["capacitor"], "label": "电容",
                            "required": True}])
        with self.assertRaises(SpecError) as ctx:
            _load(bad)
        self.assertIn("circuit 与 parts", str(ctx.exception))

        unbound = _decl(inputs=[{"name": "fc", "label": "截止频率",
                                 "type": "float", "required": True}])
        with self.assertRaises(SpecError) as ctx:
            _load(unbound)
        self.assertIn("没有对应的输入", str(ctx.exception))

    def test_interface_is_not_required_by_parse_spec(self):
        """解析层保持三态（外部夹具/过渡声明仍可解析），严格性在注册表。"""
        spec = parse_spec("x", {"schema": TOPOLOGY_SCHEMA, "title": "t",
                                "maturity": "draft",
                                "ports": [{"name": "IN"}],
                                "validity": {"rules": ["r"], "assumptions": ["a"]}})
        self.assertIsNone(spec.inputs)
        self.assertIsNone(spec.circuit)
        self.assertIsNone(spec.capabilities)


if __name__ == "__main__":
    unittest.main()
