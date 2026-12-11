"""批 A 第 1 步：契约层（声明 / 结果信封 / 注册表）的机械契约。

这里只钉四件事：

1. 4 个类的声明都能加载，``unknown`` 能力返回 ``None`` 而不是 ``False``；
2. 声明/模块的漂移（缺文件、孤儿声明、没有 solve）加载即失败；
3. ``trace.result/1`` 的每行可追（formula + condition），``margin_frac`` 与
   ``margins._ratio_margin`` 同一公式；
4. 注册表顺序固定、未知 key 报错可读。
"""

from __future__ import annotations

import json
import tempfile
import types
import unittest
from pathlib import Path

from tracelab import margins
from tracelab.kernel import (
    CAPABILITIES,
    MATURITIES,
    RESULT_SCHEMA,
    TOPOLOGY_SCHEMA,
    Criterion,
    Registry,
    Result,
    ResultError,
    SpecError,
    StressRow,
    load_registry,
    load_spec,
    margin_frac,
    parse_spec,
    severity_of,
)
from tracelab.topologies import REGISTRY


def _decl(**overrides) -> dict:
    """一份最小合法声明（负例在 overrides 里破坏它）。

    batch A 第 3 步起注册表要求接口五节完整（``require_interface``），
    所以夹具也写全——但只写最小内容，测的仍是漂移检测而不是声明内容。
    """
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


def _fake_modules(*keys: str) -> dict:
    return {key: types.SimpleNamespace(solve=lambda **kw: None) for key in keys}


def _write_decl(directory: Path, key: str, data: dict) -> None:
    (directory / f"{key}.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _criterion(**overrides) -> Criterion:
    base = dict(id="fc", label="fc 偏离目标", status="pass",
                formula="(fc_actual - fc_target) / fc_target * 100",
                condition="R=4.75kΩ, C=33nF")
    base.update(overrides)
    return Criterion(**base)


class SpecLoadTest(unittest.TestCase):
    def test_all_four_declarations_load(self):
        registry = load_registry()
        self.assertEqual(registry.keys(), sorted(REGISTRY))
        for entry in registry:
            with self.subTest(key=entry.key):
                spec = entry.spec
                self.assertEqual(spec.key, entry.key)
                self.assertTrue(spec.title.strip())
                self.assertIn(spec.maturity, MATURITIES)
                self.assertTrue(spec.ports)
                self.assertTrue(spec.validity["rules"])
                self.assertTrue(spec.validity["assumptions"])
                self.assertTrue(spec.source.is_file())
                self.assertEqual(spec.source.stem, entry.key)

    def test_spec_to_dict_is_json_serializable(self):
        spec = load_spec("rc_lpf")
        payload = spec.to_dict()
        self.assertEqual(payload["schema"], TOPOLOGY_SCHEMA)
        self.assertEqual(payload["key"], "rc_lpf")
        self.assertEqual(payload["maturity"], "golden")
        self.assertEqual(json.loads(json.dumps(payload, ensure_ascii=False)),
                         payload)

    def test_undeclared_capability_is_unknown_not_false(self):
        """解析层仍是三态：注册表要求写全，但 parse_spec 不把"没写"读成 False。"""
        data = _decl()
        data.pop("capabilities")
        spec = parse_spec("x", data)
        self.assertIsNone(spec.capabilities)
        self.assertIsNone(spec.supports("simulate"))

    def test_declared_capabilities_are_three_state(self):
        spec = parse_spec("x", _decl(capabilities={
            "solve": True, "simulate": False, "deck": True}))
        self.assertTrue(spec.supports("solve"))
        self.assertFalse(spec.supports("simulate"))
        self.assertTrue(spec.supports("deck"))
        self.assertIsNone(spec.supports("layout"))

    def test_missing_declaration_file_raises(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(SpecError) as ctx:
                load_spec("nope", td)
            self.assertIn("声明文件不存在", str(ctx.exception))

    def test_orphan_declaration_raises(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td)
            _write_decl(directory, "ghost", _decl())
            with self.assertRaises(SpecError) as ctx:
                load_registry(directory, _fake_modules())
            self.assertIn("有声明但没有注册的模块", str(ctx.exception))

    def test_module_without_declaration_raises(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(SpecError) as ctx:
                load_registry(td, _fake_modules("ghost"))
            self.assertIn("有模块但没有声明", str(ctx.exception))

    def test_module_without_solve_raises(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td)
            _write_decl(directory, "x", _decl())
            with self.assertRaises(SpecError) as ctx:
                load_registry(directory, {"x": types.SimpleNamespace()})
            self.assertIn("solve", str(ctx.exception))

    def test_duplicate_port_names_rejected(self):
        data = _decl(ports=[{"name": "IN"}, {"name": "IN"}])
        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", data)
        self.assertIn("ports 名字重复", str(ctx.exception))

    def test_bad_maturity_rejected(self):
        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", _decl(maturity="almost_done"))
        self.assertIn("maturity", str(ctx.exception))

    def test_variables_range_must_be_ordered(self):
        data = _decl(variables={"R": {"unit": "ohm", "range": [100, 10]}})
        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", data)
        self.assertIn("lo < hi", str(ctx.exception))

    def test_model_requires_expr(self):
        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", _decl(models=[{"name": "fc"}]))
        self.assertIn("models[0].expr", str(ctx.exception))

    def test_validity_requires_rules_and_assumptions(self):
        for missing in ("rules", "assumptions"):
            data = _decl()
            data["validity"] = {k: v for k, v in data["validity"].items()
                                if k != missing}
            with self.subTest(missing=missing):
                with self.assertRaises(SpecError) as ctx:
                    parse_spec("x", data)
                self.assertIn(f"validity.{missing}", str(ctx.exception))

    def test_schema_mismatch_rejected(self):
        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", _decl(schema="trace.topology/999"))
        self.assertIn("schema", str(ctx.exception))

    def test_capability_name_and_solve_are_checked(self):
        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", _decl(capabilities={"teleport": True}))
        self.assertIn("不在允许集合", str(ctx.exception))
        with self.assertRaises(SpecError) as ctx:
            parse_spec("x", _decl(capabilities={"solve": False}))
        self.assertIn("capabilities.solve", str(ctx.exception))
        self.assertIn("solve", CAPABILITIES)


class MarginSemanticsTest(unittest.TestCase):
    """ADR-021：0 = 压在限值、1 = 余量等于限值、<0 = 越限；两侧不许有两套公式。"""

    def test_min_direction_matches_margins(self):
        for actual, limit in ((2.0, 1.0), (1.0, 1.0), (0.9, 1.0), (0.0, 1.0)):
            with self.subTest(actual=actual):
                self.assertAlmostEqual(margin_frac(actual, limit, "min"),
                                       margins._ratio_margin(actual, limit, "min"))

    def test_max_direction_matches_margins(self):
        for actual, limit in ((0.0, 1.0), (1.0, 1.0), (1.2, 1.0)):
            with self.subTest(actual=actual):
                self.assertAlmostEqual(margin_frac(actual, limit, "max"),
                                       margins._ratio_margin(actual, limit, "max"))

    def test_zero_limit_is_inf_like_old_code(self):
        self.assertEqual(margin_frac(1.0, 0.0, "min"), float("inf"))
        self.assertEqual(margins._ratio_margin(1.0, 0.0, "min"), float("inf"))

    def test_bad_direction_rejected(self):
        with self.assertRaises(ValueError):
            margin_frac(1.0, 1.0, "both")

    def test_severity_matches_margins(self):
        for value in (-0.1, 0.0, 0.1, 0.25, 0.9):
            with self.subTest(value=value):
                self.assertEqual(severity_of(value), margins._severity(value))


class CriterionTest(unittest.TestCase):
    def test_row_requires_formula_and_condition(self):
        with self.assertRaises(ResultError) as ctx:
            _criterion(formula="")
        self.assertIn("formula", str(ctx.exception))
        with self.assertRaises(ResultError) as ctx:
            _criterion(condition="  ")
        self.assertIn("condition", str(ctx.exception))

    def test_not_evaluated_requires_missing(self):
        with self.assertRaises(ResultError) as ctx:
            _criterion(status="not_evaluated")
        self.assertIn("missing", str(ctx.exception))
        row = _criterion(status="not_evaluated", missing="缺 --vout-pk")
        self.assertEqual(row.to_dict()["missing"], "缺 --vout-pk")

    def test_not_applicable_requires_why(self):
        with self.assertRaises(ResultError) as ctx:
            _criterion(status="not_applicable")
        self.assertIn("why", str(ctx.exception))

    def test_margin_is_derived_when_value_and_limit_given(self):
        row = _criterion(value=1.1, limit=1.0, direction="min")
        self.assertAlmostEqual(row.margin_frac, 0.1)
        self.assertEqual(row.to_dict()["margin_frac"], row.margin_frac)

    def test_unknown_status_and_level_rejected(self):
        with self.assertRaises(ResultError):
            _criterion(status="maybe")
        with self.assertRaises(ResultError):
            _criterion(level="vibes")


class StressRowTest(unittest.TestCase):
    def _row(self, **overrides) -> StressRow:
        base = dict(role="R", quantity="vrms", value=0.995, unit="V",
                    domain="ac", condition="1 Vrms @ 100 Hz（通带）",
                    formula="|H(f)| * Vin", substituted="0.995 * 1",
                    op="passband")
        base.update(overrides)
        return StressRow(**base)

    def test_domain_and_text_fields_are_validated(self):
        with self.assertRaises(ResultError) as ctx:
            self._row(domain="microwave")
        self.assertIn("domain", str(ctx.exception))
        with self.assertRaises(ResultError) as ctx:
            self._row(formula="")
        self.assertIn("formula", str(ctx.exception))

    def test_rating_gives_margin_but_missing_rating_does_not(self):
        self.assertIsNone(self._row().margin_frac)
        row = self._row(value=0.5, rating=1.0)
        self.assertAlmostEqual(row.margin_frac, 0.5)


class ResultEnvelopeTest(unittest.TestCase):
    def _result(self, **overrides) -> Result:
        base = dict(
            key="rc_lpf", title="一阶 RC 低通", maturity="golden",
            feasibility="ok", inputs={"fc": 1000, "rs": 100},
            parts=[{"role": "R", "lcsc": "C21190", "value": 4750}],
            values={"R": 4750.0, "C": 3.3e-8},
            criteria=[_criterion()],
            warnings=[], uncovered=["温度-偏压耦合"], provenance=[],
        )
        base.update(overrides)
        return Result(**base)

    def test_envelope_shape_and_json_is_stable(self):
        result = self._result()
        payload = result.to_dict()
        self.assertEqual(payload["schema"], RESULT_SCHEMA)
        self.assertEqual(payload["topology"],
                         {"key": "rc_lpf", "title": "一阶 RC 低通",
                          "maturity": "golden"})
        self.assertEqual(set(payload), {
            "schema", "topology", "feasibility", "inputs", "parts", "values",
            "criteria", "stress", "warnings", "uncovered", "provenance"})
        text = result.to_json()
        self.assertEqual(text, result.to_json())
        self.assertEqual(json.loads(text)["criteria"][0]["formula"],
                         "(fc_actual - fc_target) / fc_target * 100")
        self.assertIn("温度-偏压耦合", text)       # 中文不转义

    def test_duplicate_criterion_ids_rejected(self):
        with self.assertRaises(ResultError) as ctx:
            self._result(criteria=[_criterion(), _criterion()])
        self.assertIn("重复", str(ctx.exception))

    def test_fail_criterion_forces_non_ok_feasibility(self):
        with self.assertRaises(ResultError) as ctx:
            self._result(criteria=[_criterion(status="fail")])
        self.assertIn("feasibility", str(ctx.exception))
        failed = self._result(feasibility="infeasible",
                              criteria=[_criterion(status="fail")])
        self.assertEqual(failed.to_dict()["feasibility"], "infeasible")

    def test_bad_feasibility_and_maturity_rejected(self):
        with self.assertRaises(ResultError):
            self._result(feasibility="fine")
        with self.assertRaises(ResultError):
            self._result(maturity="almost_done")

    def test_rows_must_be_typed(self):
        with self.assertRaises(ResultError):
            self._result(criteria=[{"id": "fc"}])
        with self.assertRaises(ResultError):
            self._result(stress=[{"role": "R"}])


class RegistryTest(unittest.TestCase):
    def test_get_unknown_key_is_readable(self):
        registry = load_registry()
        with self.assertRaises(KeyError) as ctx:
            registry.get("ghost")
        self.assertIn("未知拓扑", str(ctx.exception))
        self.assertIn("rc_lpf", str(ctx.exception))

    def test_order_is_sorted_and_stable(self):
        first = load_registry()
        second = load_registry()
        self.assertEqual(first.keys(), sorted(first.keys()))
        self.assertEqual(first.keys(), second.keys())
        self.assertIsInstance(first, Registry)
        self.assertEqual(len(first), len(REGISTRY))

    def test_registry_declares_every_capability_for_real_topologies(self):
        """批 A 第 3 步起：四类的 capabilities 全部写全（不再有 unknown 过渡态）。"""
        registry = load_registry()
        for key in registry.keys():
            for name in CAPABILITIES:
                with self.subTest(key=key, capability=name):
                    self.assertIsInstance(registry.supports(key, name), bool)
        self.assertTrue(registry.supports("rc_lpf", "simulate"))
        self.assertFalse(registry.supports("ldo_stability", "deck"))
        self.assertFalse(registry.supports("divider", "simulate"))

    def test_custom_modules_can_be_injected(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td)
            _write_decl(directory, "x", _decl())
            registry = load_registry(directory, _fake_modules("x"))
            self.assertEqual(registry.keys(), ["x"])
            self.assertEqual(registry.get("x").spec.title, "测试拓扑")


if __name__ == "__main__":
    unittest.main()
