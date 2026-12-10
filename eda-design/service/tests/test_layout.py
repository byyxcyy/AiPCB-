"""阶段 3：落图与对账的回归测试。

分两层，和 ``test_spice.py`` 同一个思路：

- **纯逻辑**（不需要 EDA）：设计网表、deck 交叉核对、playbook 编译、
  对账判据——全部用构造出来的回读数据，不碰真画布；
- **通道行为**：用假的 ``easyeda`` 输出验证「读错页要报错」「工具失败不算通过」。

真实的端到端（写画布 → 回读 → 对账）由 ``bin/eda-design layout --apply``
在装了 EDA 的机器上跑，不放进单测——单测不能依赖当前桌面开着哪个窗口。
"""

from __future__ import annotations

import json
import unittest
from unittest import mock

from eda_design import canvas, design, playbook, reconcile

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
    "C": {"lcsc": "C14663", "mpn": "CC0603KRX7R9BB104", "value": "100nF",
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
                ref, "C21190" if ref.startswith("R") else "C14663"),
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
            "C3": {"lcsc": "C14663", "value": "100nF"}}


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
        from eda_design import cli
        read = {"result": {"components": [
            {"componentType": "sheet"}, {"componentType": "part", "designator": "R1"}]}}
        with mock.patch.object(canvas, "read_page", return_value=read):
            with self.assertRaises(design.DesignError) as ctx:
                cli._assert_page_empty("PAGE", "P1")
        self.assertIn("R1", str(ctx.exception))

    def test_empty_page_passes(self):
        from eda_design import cli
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
                  "C3": {"lcsc": "C14663", "value": "100 nF"}}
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


if __name__ == "__main__":
    unittest.main()
