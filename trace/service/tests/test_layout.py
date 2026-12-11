"""阶段 3：落图与对账的回归测试。

分两层，和 ``test_spice.py`` 同一个思路：

- **纯逻辑**（不需要 EDA）：设计网表、deck 交叉核对、playbook 编译、
  对账判据——全部用构造出来的回读数据，不碰真画布；
- **通道行为**：用假的 ``easyeda`` 输出验证「读错页要报错」「工具失败不算通过」。

真实的端到端（写画布 → 回读 → 对账）由 ``bin/trace layout --apply``
在装了 EDA 的机器上跑，不放进单测——单测不能依赖当前桌面开着哪个窗口。
"""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from tracelab import canvas, design, netlist, playbook, reconcile

RESULT = {
    "topology": "rc_lpf",
    "R": 1000.0, "C": 1e-07,
    "R_human": "1kΩ", "C_human": "100nF",
    "rs_ohm": 100.0, "rl_ohm": 1_000_000.0,
    "fc_actual_hz": 1448.45,
}

META = {
    "R": {"lcsc": "C21190", "mpn": "0603WAF1001T5E", "value": "1kΩ",
          "libraryUuid": "LIB", "uuid": "DEVR"},
    "C": {"lcsc": "C1591", "mpn": "CC0603KRX7R9BB104", "value": "100nF",
          "libraryUuid": "LIB", "uuid": "DEVC"},
}


def _design(**kw) -> design.Design:
    kw.setdefault("refs", {"R": "R2", "C": "C3"})
    kw.setdefault("part_meta", META)
    return design.rc_lpf_design(RESULT, **kw)


def _read(pins_by_ref: dict | None = None,
          floating: list[str] | None = None,
          extra_parts: list[dict] | None = None,
          lcsc: dict[str, str] | None = None) -> dict:
    """构造一个和真 ``sch read`` 同形的回读结果。"""
    pins_by_ref = pins_by_ref or {
        "R2": {"1": "IN", "2": "OUT"},
        "C3": {"1": "OUT", "2": "GND"},
    }
    comps = []
    for ref, pins in pins_by_ref.items():
        comps.append({
            "componentType": "part", "designator": ref,
            "supplierId": (lcsc or {}).get(
                ref, "C21190" if ref.startswith("R") else "C1591"),
            "pins": [{"number": k, "name": k, "net": v} for k, v in pins.items()],
        })
    for c in extra_parts or []:
        comps.append(c)
    nets: dict[str, list[str]] = {}
    for ref, pins in pins_by_ref.items():
        for num, net in pins.items():
            if net:
                nets.setdefault(net, []).append(f"{ref}.{num}")
    return {
        "componentCount": len(comps) + 1,
        "components": comps,
        "nets": [{"net": k, "pins": sorted(v), "isGlobal": True,
                  "degree": len(v)} for k, v in nets.items()],
        "floatingPins": floating or [],
        "netlistAvailable": True,
    }


def _values() -> dict[str, dict]:
    return {"R2": {"lcsc": "C21190", "value": "1kΩ"},
            "C3": {"lcsc": "C1591", "value": "100nF"}}


def _check(**counts) -> dict:
    summary = {k: 0 for k in reconcile.GEOMETRY_BLOCKING}
    summary.update({k: 0 for k in reconcile.GEOMETRY_ADVISORY})
    summary.update(counts)
    return {"passed": True, "summary": summary, "findings": []}


def _names(payload: dict) -> dict[str, dict]:
    return {c["name"]: c for c in payload["criteria"]}


class DesignTest(unittest.TestCase):
    def test_nets_and_externals(self):
        d = _design()
        self.assertEqual([p.ref for p in d.parts], ["R2", "C3"])
        self.assertEqual(d.pin_net("R2", "1"), "IN")
        self.assertEqual(d.pin_net("R2", "2"), "OUT")
        self.assertEqual(d.pin_net("C3", "1"), "OUT")
        self.assertEqual(d.pin_net("C3", "2"), "GND")
        self.assertEqual(d.net_by_name("GND").kind, "ground")
        # Rs/Rl 是板外边界：进 deck，不落图
        self.assertEqual([e.role for e in d.externals], ["Rs", "Rl"])
        self.assertNotIn("Rs", d.board_refs)

    def test_infinite_load_is_not_an_external(self):
        r = dict(RESULT, rl_ohm=None)
        d = design.rc_lpf_design(r, part_meta=META)
        self.assertEqual([e.role for e in d.externals], ["Rs"])

    def test_deck_cross_check_passes_and_catches_drift(self):
        d = _design()
        good = {"Rs": 100.0, "R": 1000.0, "C": 1e-07, "Rl": 1e6}
        self.assertEqual(d.assert_deck_matches(good), [])
        bad = dict(good, R=4700.0)
        problems = d.assert_deck_matches(bad)
        self.assertTrue(any("R" in p and "不同源" in p for p in problems))
        missing = {"R": 1000.0, "C": 1e-07}
        self.assertTrue(any("Rs" in p for p in d.assert_deck_matches(missing)))

    def test_unplaceable_part_is_an_error_not_a_guess(self):
        d = design.rc_lpf_design(RESULT, refs={"R": "R2", "C": "C3"},
                                 part_meta={"R": META["R"]})  # C 未绑料号
        with self.assertRaises(design.DesignError) as ctx:
            d.assert_placeable()
        self.assertIn("C", str(ctx.exception))

    def test_roundtrip_dict(self):
        d = _design()
        again = design.Design.from_dict(d.to_dict())
        self.assertEqual(again.to_dict(), d.to_dict())
        self.assertEqual(again.assert_deck_matches(
            {"Rs": 100.0, "R": 1000.0, "C": 1e-07, "Rl": 1e6}), [])


class PlaybookTest(unittest.TestCase):
    def test_steps_cover_guard_place_connect_save_verify(self):
        pb = playbook.build(_design(), "PAGE1")
        ids = [s["id"] for s in pb["steps"]]
        self.assertEqual(ids[0], "guard-empty")
        self.assertEqual(ids[-2:], ["save", "verify-landed"])
        self.assertEqual(pb["meta"]["doc"], "PAGE1")
        self.assertEqual(ids.count("place-R2"), 1)
        # guard 必须在放置之前：不在已有电路上叠画
        self.assertLess(ids.index("guard-empty"), ids.index("place-R2"))
        # 每个引脚都必须有一条网络步骤
        for pinref in _design().all_pins():
            ref, _, pin = pinref.partition(".")
            self.assertIn(f"net-{ref}-{pin}", ids)

    def test_connect_flags_are_explicit(self):
        pb = playbook.build(_design(), "PAGE1")
        steps = {s["id"]: s for s in pb["steps"] if "run" in s}
        self.assertEqual(steps["net-R2-1"]["flags"],
                         {"pin": "R2:1", "kind": "net_port_in", "net": "IN",
                          "offset": playbook.STUB_OFFSET})
        self.assertEqual(steps["net-C3-2"]["flags"]["kind"], "ground")
        self.assertEqual(steps["place-R2"]["run"], "sch place")

    def test_verify_step_asserts_no_floating(self):
        pb = playbook.build(_design(), "PAGE1")
        verify = pb["steps"][-1]
        self.assertEqual(verify["assert"]["$.floatingPins"], "len==0")
        self.assertEqual(verify["assert"]["$.nets"], "len==3")

    def test_layout_is_deterministic(self):
        a = playbook.build(_design(), "PAGE1")
        b = playbook.build(_design(), "PAGE1")
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))
        flags = {s["id"]: s["flags"] for s in a["steps"] if "run" in s}
        self.assertEqual(flags["place-R2"]["x"], 200.0)
        self.assertEqual(flags["place-C3"]["rotation"], 270.0)

    def test_unknown_topology_falls_back_to_grid(self):
        d = _design()
        d.topology = "something_else"
        pb = playbook.build(d, "PAGE1")
        coords = [(s["flags"]["x"], s["flags"]["y"]) for s in pb["steps"]
                  if s["id"].startswith("place-")]
        self.assertEqual(coords, [(200.0, 300.0), (320.0, 300.0)])

    def test_unbound_part_refuses_to_compile(self):
        d = design.rc_lpf_design(RESULT, refs={"R": "R2", "C": "C3"},
                                 part_meta={"R": META["R"]})
        with self.assertRaises(design.DesignError):
            playbook.build(d, "PAGE1")


class GuardTest(unittest.TestCase):
    """落图前置检查：不在非空页上叠画，也不覆盖上一次的计划。"""

    def test_non_empty_page_is_refused_before_writing_anything(self):
        from tracelab import cli
        read = {"result": {"components": [
            {"componentType": "sheet"}, {"componentType": "part", "designator": "R1"}]}}
        with mock.patch.object(canvas, "read_page", return_value=read):
            with self.assertRaises(design.DesignError) as ctx:
                cli._assert_page_empty("PAGE", "P1")
        self.assertIn("R1", str(ctx.exception))

    def test_empty_page_passes(self):
        from tracelab import cli
        read = {"result": {"components": [{"componentType": "sheet"}]}}
        with mock.patch.object(canvas, "read_page", return_value=read):
            cli._assert_page_empty("PAGE", "P1")  # 不抛异常即通过


class ReconcileTest(unittest.TestCase):
    def test_match(self):
        payload = reconcile.compare(_design(), _read(), _values(), _check())
        self.assertEqual(payload["verdict"], "match")
        self.assertEqual([c for c in payload["criteria"] if not c["pass"]], [])
        self.assertEqual(len(payload["criteria"]), 8)

    def test_value_spelling_is_equivalent(self):
        d = _design()
        values = {"R2": {"lcsc": "C21190", "value": "1k"},
                  "C3": {"lcsc": "C1591", "value": "100 nF"}}
        payload = reconcile.compare(d, _read(), values, _check())
        self.assertTrue(_names(payload)["part_value"]["pass"], payload["diff"])

    def test_pin_on_wrong_net(self):
        bad = _read({"R2": {"1": "IN", "2": "OUT_TYPO"}, "C3": {"1": "OUT", "2": "GND"}})
        payload = reconcile.compare(_design(), bad, _values(), _check())
        self.assertEqual(payload["verdict"], "mismatch")
        self.assertFalse(_names(payload)["pin_net"]["pass"])
        self.assertFalse(_names(payload)["net_members"]["pass"])
        self.assertTrue(any("R2.2" in d and "OUT_TYPO" in d for d in payload["diff"]))

    def test_missing_and_extra_parts(self):
        missing = _read({"R2": {"1": "IN", "2": "OUT"}})
        payload = reconcile.compare(_design(), missing, _values(), _check())
        self.assertFalse(_names(payload)["part_set"]["pass"])

        extra = _read(extra_parts=[{"componentType": "part", "designator": "R9",
                                    "supplierId": "C25804", "pins": []}])
        payload = reconcile.compare(_design(), extra, _values(), _check())
        self.assertFalse(_names(payload)["part_set"]["pass"])
        self.assertTrue(any("R9" in d for d in payload["diff"]))

    def test_lcsc_mismatch(self):
        # 回读里的 supplierId 是权威；对账必须拿它比，不能被参数表「对齐」掉
        payload = reconcile.compare(_design(), _read(lcsc={"R2": "C25804"}),
                                    _values(), _check())
        self.assertFalse(_names(payload)["part_lcsc"]["pass"])
        self.assertTrue(any("C25804" in d for d in payload["diff"]))

    def test_floating_pin_fails(self):
        payload = reconcile.compare(_design(), _read(floating=["C3.2"]),
                                    _values(), _check())
        self.assertFalse(_names(payload)["floating"]["pass"])

    def test_geometry_electrical_counts_block_but_layout_noise_does_not(self):
        payload = reconcile.compare(_design(), _read(), _values(),
                                    _check(wireCrossings=2, markerOverlaps=4,
                                           missingPartitions=1))
        self.assertFalse(_names(payload)["geometry"]["pass"])
        self.assertTrue(any("wireCrossings" in d for d in payload["diff"]))
        clean = reconcile.compare(_design(), _read(), _values(),
                                  _check(markerOverlaps=4, missingPartitions=1))
        self.assertEqual(clean["verdict"], "match")

    def test_geometry_not_evaluated_is_reported_not_silently_passed(self):
        payload = reconcile.compare(_design(), _read(), _values(), None)
        self.assertNotIn("geometry", _names(payload))
        self.assertTrue(any("未执行" in a for a in payload["advisories"]))


class _FakeRunner:
    """替换 canvas.run_easyeda：按顺序返回预置输出。"""

    def __init__(self, payloads: list[dict]):
        self.payloads = payloads
        self.calls: list[list[str]] = []

    def __call__(self, args, *, timeout=canvas.DEFAULT_TIMEOUT):
        self.calls.append(args)
        payload = self.payloads.pop(0)
        return 0, json.dumps(payload, ensure_ascii=False), ""


def _envelope(result: dict, doc: str | None = None) -> dict:
    env = {"ok": True, "result": result}
    if doc:
        env["context"] = {"documentUuid": doc}
    return env


class CanvasChannelTest(unittest.TestCase):
    def test_stale_read_retries_and_recovers(self):
        runner = _FakeRunner([_envelope({"components": []}, "OTHER"),
                              _envelope({"components": []}, "PAGE1")])
        with mock.patch.object(canvas, "run_easyeda", runner):
            payload = canvas.read_page("PAGE1")
        self.assertEqual(payload["context"]["documentUuid"], "PAGE1")
        self.assertEqual(len(runner.calls), 2)

    def test_stale_read_never_returns_the_wrong_page(self):
        runner = _FakeRunner([_envelope({"components": []}, "OTHER"),
                              _envelope({"components": []}, "OTHER")])
        with mock.patch.object(canvas, "run_easyeda", runner):
            with self.assertRaises(canvas.StaleRead):
                canvas.read_page("PAGE1")

    def test_daemon_ok_reads_health_even_with_trailing_text(self):
        # daemon health 是「JSON + 人读的 ✓ 行」，不是纯信封
        health = {"status": "found",
                  "found": {"raw": {"windows": [{"windowId": "w1"}]}}}
        text = json.dumps(health) + "\n✓ daemon v1.25.2\n"
        with mock.patch.object(canvas, "run_easyeda",
                               lambda a, timeout=0: (0, text, "")):
            self.assertTrue(canvas.daemon_ok())

    def test_daemon_ok_is_false_without_a_connected_window(self):
        health = {"status": "found", "found": {"raw": {"windows": []}}}
        with mock.patch.object(canvas, "run_easyeda",
                               lambda a, timeout=0: (0, json.dumps(health), "")):
            self.assertFalse(canvas.daemon_ok())

    def test_failed_command_is_an_error_not_a_result(self):
        runner = _FakeRunner([{"ok": False,
                               "error": {"message": "daemon unreachable"}}])
        with mock.patch.object(canvas, "run_easyeda", runner):
            with self.assertRaises(canvas.CanvasUnavailable):
                canvas.read_page("PAGE1")


DIV_RESULT = {
    "topology": "divider",
    "R1": 4700.0, "R2": 10000.0,
    "R1_human": "4.7kΩ", "R2_human": "10kΩ",
    "vin": 5.0, "vout_target": 3.4, "vout_actual": 3.39052,
    "rl_ohm": 1_000_000.0,
}

DIV_META = {
    "R1": {"lcsc": "C23162", "mpn": "0603WAF4701T5E", "value": "4.7kΩ",
           "libraryUuid": "LIB", "uuid": "DEVR1"},
    "R2": {"lcsc": "C25804", "mpn": "0603WAF1002T5E", "value": "10kΩ",
           "libraryUuid": "LIB", "uuid": "DEVR2"},
}


def _div_design() -> design.Design:
    return design.divider_design(DIV_RESULT, refs={"R1": "R3", "R2": "R4"},
                                 part_meta=DIV_META)


class DividerDesignTest(unittest.TestCase):
    def test_nets_and_externals(self):
        d = _div_design()
        self.assertEqual([p.ref for p in d.parts], ["R3", "R4"])
        self.assertEqual(d.pin_net("R3", "1"), "VIN")
        self.assertEqual(d.pin_net("R3", "2"), "VOUT")
        self.assertEqual(d.pin_net("R4", "1"), "VOUT")
        self.assertEqual(d.pin_net("R4", "2"), "GND")
        self.assertEqual(d.net_by_name("VIN").kind, "power")
        self.assertEqual([e.role for e in d.externals], ["Vin", "Rl"])

    def test_deck_cross_check_uses_same_numbers(self):
        d = _div_design()
        deck = netlist.divider_deck(5.0, 4700.0, 10000.0, 1e6)
        self.assertEqual(deck.check(), [])
        self.assertEqual(d.assert_deck_matches(deck.values), [])

    def test_playbook_places_both_resistors(self):
        pb = playbook.build(_div_design(), "PAGE1")
        ids = [s["id"] for s in pb["steps"]]
        self.assertIn("place-R3", ids)
        self.assertIn("place-R4", ids)
        flags = {s["id"]: s["flags"] for s in pb["steps"] if "run" in s}
        self.assertEqual(flags["net-R3-1"]["kind"], "power")
        self.assertEqual(flags["net-R4-2"]["kind"], "ground")
        self.assertEqual(pb["steps"][-1]["assert"]["$.nets"], "len==3")

    def test_reconcile_match(self):
        read = _read({"R3": {"1": "VIN", "2": "VOUT"},
                      "R4": {"1": "VOUT", "2": "GND"}},
                     lcsc={"R3": "C23162", "R4": "C25804"})
        values = {"R3": {"lcsc": "C23162", "value": "4.7kΩ"},
                  "R4": {"lcsc": "C25804", "value": "10kΩ"}}
        payload = reconcile.compare(_div_design(), read, values, _check())
        self.assertEqual(payload["verdict"], "match", payload["diff"])

    def test_reconcile_catches_swapped_pin(self):
        read = _read({"R3": {"1": "VIN", "2": "VOUT"},
                      "R4": {"1": "GND", "2": "VOUT"}},
                     lcsc={"R3": "C23162", "R4": "C25804"})
        values = {"R3": {"lcsc": "C23162", "value": "4.7kΩ"},
                  "R4": {"lcsc": "C25804", "value": "10kΩ"}}
        payload = reconcile.compare(_div_design(), read, values, _check())
        self.assertEqual(payload["verdict"], "mismatch")
        self.assertTrue(any("R4.1" in d for d in payload["diff"]))


if __name__ == "__main__":
    unittest.main()


# --------------------------------------------------------------------------
# v0.11：Sallen-Key 落图（5 器件 / 6 网络 / 运放引脚映射）
# --------------------------------------------------------------------------

SK_RESULT = {
    "topology": "sallen_key",
    "R1": 34000.0, "R2": 34000.0, "C1": 6.8e-09, "C2": 3.3e-09,
    "R1_human": "34kΩ", "R2_human": "34kΩ",
    "C1_human": "6.8nF", "C2_human": "3.3nF",
    "rs_ohm": 100.0, "rl_ohm": 1_000_000.0,
    "fc_actual_hz": 1001.33, "q_actual": 0.7177,
}

SK_META = {
    "R1": {"lcsc": "C23008", "mpn": "0603WAF3402T5E", "value": "34kΩ",
           "libraryUuid": "LIB", "uuid": "DEVR"},
    "R2": {"lcsc": "C23008", "mpn": "0603WAF3402T5E", "value": "34kΩ",
           "libraryUuid": "LIB", "uuid": "DEVR"},
    "C1": {"lcsc": "C84723", "mpn": "CL10B682KB8NNNC", "value": "6.8nF",
           "libraryUuid": "LIB", "uuid": "DEVC1"},
    "C2": {"lcsc": "C1613", "mpn": "CL10B332KB8NNNC", "value": "3.3nF",
           "libraryUuid": "LIB", "uuid": "DEVC2"},
}

SK_OPAMP = {
    "lcsc": "C398358", "mpn": "TLV9061IDBVR", "manufacturer": "TI",
    "libraryUuid": "LIB", "uuid": "DEVU", "symbolUuid": "SYMU",
    "pins": {"out": "1", "in_plus": "3", "in_minus": "4",
             "vcc": "5", "gnd": "2"},
    "pinNames": {"1": "OUT", "2": "V-", "3": "IN+", "4": "IN-", "5": "V+"},
}


def _sk_design(opamp=None) -> design.Design:
    return design.sallen_key_design(
        SK_RESULT,
        refs={"R1": "R5", "R2": "R6", "C1": "C4", "C2": "C5", "U": "U2"},
        part_meta=SK_META, opamp=opamp or SK_OPAMP)


def _sk_read(swap_inputs: bool = False) -> dict:
    in_p, in_m = ("4", "3") if swap_inputs else ("3", "4")
    pins = {
        "R5": {"1": "IN", "2": "N1"},
        "R6": {"1": "N1", "2": "N2"},
        "C4": {"1": "N1", "2": "OUT"},
        "C5": {"1": "N2", "2": "GND"},
        "U2": {"1": "OUT", "2": "GND", in_p: "N2", in_m: "OUT", "5": "VCC"},
    }
    lcsc = {"R5": "C23008", "R6": "C23008",
            "C4": "C84723", "C5": "C1613", "U2": "C398358"}
    comps = [{"componentType": "part", "designator": ref,
              "supplierId": lcsc[ref],
              "pins": [{"number": n, "name": n, "net": net}
                       for n, net in p.items()]}
             for ref, p in pins.items()]
    nets: dict[str, list[str]] = {}
    for ref, p in pins.items():
        for num, net in p.items():
            if net:
                nets.setdefault(net, []).append(f"{ref}.{num}")
    return {
        "componentCount": len(comps) + 1,
        "components": comps,
        "nets": [{"net": k, "pins": sorted(v), "isGlobal": True,
                  "degree": len(v)} for k, v in nets.items()],
        "floatingPins": [],
        "netlistAvailable": True,
    }


def _sk_values() -> dict[str, dict]:
    return {
        "R5": {"lcsc": "C23008", "mpn": "0603WAF3402T5E", "value": "34kΩ"},
        "R6": {"lcsc": "C23008", "mpn": "0603WAF3402T5E", "value": "34kΩ"},
        "C4": {"lcsc": "C84723", "mpn": "CL10B682KB8NNNC", "value": "6.8nF"},
        "C5": {"lcsc": "C1613", "mpn": "CL10B332KB8NNNC", "value": "3.3nF"},
        # 运放没有 Value 属性：身份是 MPN
        "U2": {"lcsc": "C398358", "mpn": "TLV9061IDBVR", "value": None},
    }


class SallenKeyDesignTest(unittest.TestCase):
    def test_five_parts_six_nets_and_role_pin_mapping(self):
        d = _sk_design()
        self.assertEqual(d.topology, "sallen_key")
        self.assertEqual([p.ref for p in d.parts], ["R5", "R6", "C4", "C5", "U2"])
        u = d.part("U2")
        self.assertEqual(u.kind, "opamp")
        self.assertEqual(u.pins, ("1", "2", "3", "4", "5"))
        self.assertEqual(u.model, "ideal_vcvs")
        # 引脚来自芯片库的角色映射，不是按封装猜的
        self.assertEqual(d.pin_net("U2", "1"), "OUT")   # out
        self.assertEqual(d.pin_net("U2", "4"), "OUT")   # in_minus（跟随器反馈）
        self.assertEqual(d.pin_net("U2", "3"), "N2")    # in_plus
        self.assertEqual(d.pin_net("U2", "5"), "VCC")   # 供电只落图
        self.assertEqual(d.pin_net("U2", "2"), "GND")
        self.assertEqual(sorted(n.name for n in d.nets),
                         ["GND", "IN", "N1", "N2", "OUT", "VCC"])
        self.assertEqual([e.role for e in d.externals], ["Rs", "Rl"])

    def test_missing_opamp_is_refused(self):
        with self.assertRaises(design.DesignError):
            design.sallen_key_design(SK_RESULT, part_meta=SK_META, opamp=None)

    def test_deck_cross_check_includes_ideal_model_declaration(self):
        d = _sk_design()
        deck = netlist.sallen_key_deck(34000, 34000, 6.8e-9, 3.3e-9,
                                       100.0, 1e6, fmin=10, fmax=1e6)
        self.assertEqual(deck.check(), [])
        self.assertEqual(d.assert_deck_matches(deck.values, deck.meta), [])
        # 没有 meta 就不能算"同源"：理想运放没有元件值可比
        self.assertTrue(any("opamp_gain" in p
                            for p in d.assert_deck_matches(deck.values)))
        bad = dict(deck.meta, opamp_gain=1e5)
        self.assertTrue(any("增益" in p
                            for p in d.assert_deck_matches(deck.values, bad)))

    def test_playbook_places_five_and_connects_thirteen_pins(self):
        pb = playbook.build(_sk_design(), "PAGE_SK")
        s = playbook.summary(pb)
        self.assertEqual(s["place"], 5)
        self.assertEqual(s["connect"], 13)   # 4×2 + 5
        ids = [x["id"] for x in pb["steps"]]
        self.assertIn("place-U2", ids)
        flags = {x["id"]: x["flags"] for x in pb["steps"] if "run" in x}
        self.assertEqual(flags["net-U2-5"]["kind"], "power")
        self.assertEqual(flags["net-U2-5"]["net"], "VCC")
        self.assertEqual(flags["net-U2-2"]["kind"], "ground")
        self.assertEqual(pb["steps"][-1]["assert"]["$.nets"], "len==6")

    def test_reconcile_match(self):
        payload = reconcile.compare(_sk_design(), _sk_read(), _sk_values(), _check())
        self.assertEqual(payload["verdict"], "match", payload["diff"])
        self.assertEqual(payload["canvas"]["parts"]["U2"]["mpn"], "TLV9061IDBVR")

    def test_reconcile_catches_swapped_opamp_inputs(self):
        payload = reconcile.compare(_sk_design(), _sk_read(swap_inputs=True),
                                    _sk_values(), _check())
        self.assertEqual(payload["verdict"], "mismatch")
        self.assertTrue(any("U2.3" in d for d in payload["diff"]), payload["diff"])

    def test_reconcile_compares_opamp_by_mpn_not_value(self):
        values = _sk_values()
        values["U2"] = {"lcsc": "C398358", "mpn": "LMV321", "value": None}
        payload = reconcile.compare(_sk_design(), _sk_read(), values, _check())
        self.assertEqual(payload["verdict"], "mismatch")
        self.assertTrue(any("MPN" in d for d in payload["diff"]), payload["diff"])


class ChipTableTest(unittest.TestCase):
    def test_real_chip_is_loaded_with_pin_map(self):
        from tracelab.chips import ChipTable
        chip = ChipTable().require("C398358")
        self.assertEqual(chip.mpn, "TLV9061IDBVR")
        self.assertEqual(chip.pin("out"), "1")
        self.assertEqual(chip.pin("in_plus"), "3")
        self.assertEqual(chip.pin("in_minus"), "4")
        self.assertEqual(chip.pin("vcc"), "5")
        self.assertEqual(chip.pin("gnd"), "2")
        self.assertGreater(chip.specs["gbw_hz"], 0)
        self.assertTrue(chip.source and chip.fetched_at)

    def test_missing_pin_role_is_rejected(self):
        import json as _json
        import tempfile
        from tracelab import chips
        raw = {"schemaVersion": 1, "chips": [{
            "lcsc": "C1", "mpn": "X", "manufacturer": "Y", "kind": "opamp",
            "package": "SOT-23-5",
            "libraryUuid": "L", "deviceUuid": "D", "symbolUuid": "S",
            "pins": {"out": "1", "in_plus": "2", "in_minus": "3", "vcc": "4"},
            "pin_names": {"1": "OUT", "2": "IN+", "3": "IN-", "4": "V+"},
            "specs": {"gbw_hz": 1e6, "sr_v_per_s": 1e6, "iout_a": 0.01},
            "source": "test", "fetched_at": "2026-12-10",
        }]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8") as fh:
            _json.dump(raw, fh)
            path = fh.name
        with self.assertRaises(chips.ChipError):
            chips.ChipTable(path)
        os.unlink(path)


class DestaggerChannelTest(unittest.TestCase):
    """v0.17 欠账批：落图后自动收版式（destagger），失败不冒充成功。"""

    def test_destagger_runs_apply_and_parses_result(self):
        payload = {"applied": True, "rounds": 2, "plan": {"moves": [1, 2]},
                   "overlapsBefore": 3, "overlapsAfter": 0,
                   "converged": True, "rolledBack": False}
        with mock.patch.object(canvas, "run_easyeda",
                               return_value=(0, json.dumps(payload), "")) as run:
            got = canvas.destagger("PAGE1")
        self.assertEqual(got["overlapsAfter"], 0)
        args = run.call_args[0][0]
        self.assertIn("--apply", args)
        self.assertIn("--json", args)
        self.assertEqual(args[-1], "PAGE1")

    def test_destagger_failure_is_an_error_not_a_silent_skip(self):
        with mock.patch.object(canvas, "run_easyeda", return_value=(1, "", "boom")):
            with self.assertRaises(canvas.CanvasUnavailable):
                canvas.destagger("PAGE1")
