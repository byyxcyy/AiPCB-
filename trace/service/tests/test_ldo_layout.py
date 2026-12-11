"""v0.15 第 3 步：LDO 设计网表 / playbook / 无 deck 同源核对 / 对账。

分两层（与 ``test_layout.py`` 同一个思路）：

- **纯逻辑**：设计网表、引脚全归属、值同源、playbook、对账判据——
  全部用构造出来的数据，不碰真画布；
- **通道行为**：``_build_design`` 在缺 CIN / 库身份变化时必须拒绝，
  画布调用用 mock 顶替（真实的 ``--apply`` 由 ``bin/trace layout`` 在装了 EDA 的机器上跑）。
"""

from __future__ import annotations

import unittest
from unittest import mock

from tracelab import canvas, cli, design, ldo, playbook, reconcile

TLV = "C2867572"   # TLV76733DRVT：7 脚（含 EP、双 GND）
AMS = "C2891839"   # AMS1117-3.3：4 脚（双 VOUT）
CIN = "C15849"     # 1uF/50V/0603 X5R
COUT = "C15850"    # 10uF/25V/0805 X5R
CBYP = "C1525"     # 100nF/16V/0402 X7R


def _meta() -> dict[str, dict]:
    return {
        "CIN": {"lcsc": CIN, "mpn": "CL10A105KB8NNNC", "value": "1uF",
                "libraryUuid": "LIB", "uuid": "DEVCIN"},
        "COUT": {"lcsc": COUT, "mpn": "CL21A106KAYNNNE", "value": "10uF",
                 "libraryUuid": "LIB", "uuid": "DEVCOUT"},
        "CBYP": {"lcsc": CBYP, "mpn": "CL05B104KO5NNNC", "value": "100nF",
                 "libraryUuid": "LIB", "uuid": "DEVCBYP"},
    }


def _analyze(part: str = TLV, **kw) -> tuple[dict, list[dict]]:
    args = dict(part=part, vin=5.0, iout=0.5, ta=25.0,
                cout_part=COUT, cin_part=CIN)
    args.update(kw)
    return ldo.analyze(**args)


def _design(part: str = TLV, **kw) -> design.Design:
    result, _ = _analyze(part, **kw)
    refs = {"U": "U2", "CIN": "C1", "COUT": "C2"}
    if result.get("cbyp_part"):
        refs["CBYP"] = "C3"
    return design.ldo_design(result, refs=refs, part_meta=_meta())


class LdoApplyDestaggerTest(unittest.TestCase):
    """`layout --apply` 要在回读对账前自动收版式，并把结果写进 payload。"""

    def test_apply_runs_destagger_before_reconcile(self):
        import json as _json
        import tempfile
        from pathlib import Path

        chip = ldo.LdoTable().require(TLV)
        dev = {"libraryUuid": chip.library_uuid, "uuid": chip.device_uuid,
               "value": chip.mpn}
        captured = {}

        def fake_dump(payload):
            captured.update(payload)

        parser = cli.build_parser()
        with tempfile.TemporaryDirectory() as td:
            args = parser.parse_args([
                "layout", "--topo", "ldo_stability", "--part", TLV,
                "--vin", "5", "--iout", "0.5", "--ta", "25",
                "--cout-part", COUT, "--cin-part", CIN,
                "--page", "P1", "--apply", "--json", "--report", "t",
                "--out", td])
            reconcile_payload = {"verdict": "match", "criteria": [], "diff": [],
                                 "advisories": [], "canvas": {"parts": {}, "nets": {}},
                                 "page": {}}
            with mock.patch.object(canvas, "resolve_page", return_value="PAGE-UUID"), \
                 mock.patch.object(canvas, "resolve_devices",
                                   return_value={TLV: dev, CIN: dict(dev, value="1uF"),
                                                 COUT: dict(dev, value="10uF"),
                                                 CBYP: dict(dev, value="100nF")}), \
                 mock.patch.object(canvas, "used_designators", return_value=set()), \
                 mock.patch.object(canvas, "apply_playbook",
                                   return_value={"ok": True}), \
                 mock.patch.object(canvas, "destagger",
                                   return_value={"overlapsBefore": 3,
                                                 "overlapsAfter": 0,
                                                 "rounds": 2,
                                                 "plan": {"moves": [1, 2]}}) as dg, \
                 mock.patch.object(canvas, "check",
                                   return_value={"summary": {}}), \
                 mock.patch.object(cli, "_assert_page_empty"), \
                 mock.patch.object(cli, "_do_reconcile",
                                   return_value=reconcile_payload), \
                 mock.patch.object(cli, "_dump", side_effect=fake_dump):
                code = cli.cmd_layout(args)
            self.assertEqual(code, 0)
            # 临时目录里确实落了计划/playbook（汇报给用户的是文件，不是内存状态）
            self.assertTrue(Path(td, "layout", "t", "plan.json").exists())
            self.assertTrue(Path(td, "layout", "t", "playbook.json").exists())
        dg.assert_called_once_with("PAGE-UUID")
        self.assertEqual(captured["layout_fix"]["overlapsAfter"], 0)
        self.assertTrue(captured["applied"])


class LdoApplyRecoveryTest(unittest.TestCase):
    """destagger 把电气弄坏时：清页 + 按同一份 playbook 重落，版式让位电气。"""

    def test_electrical_regression_triggers_reland(self):
        import tempfile

        chip = ldo.LdoTable().require(TLV)
        dev = {"libraryUuid": chip.library_uuid, "uuid": chip.device_uuid,
               "value": chip.mpn}
        captured = {}
        checks = [{"summary": {"multiNetWires": 1, "floatingPins": 2}},
                  {"summary": {"markerOverlaps": 3}}]

        parser = cli.build_parser()
        with tempfile.TemporaryDirectory() as td:
            args = parser.parse_args([
                "layout", "--topo", "ldo_stability", "--part", TLV,
                "--vin", "5", "--iout", "0.5", "--ta", "25",
                "--cout-part", COUT, "--cin-part", CIN,
                "--page", "P1", "--apply", "--json", "--out", td])
            with mock.patch.object(canvas, "resolve_page", return_value="PAGE-UUID"), \
                 mock.patch.object(canvas, "resolve_devices",
                                   return_value={TLV: dev, CIN: dev, COUT: dev}), \
                 mock.patch.object(canvas, "used_designators", return_value=set()), \
                 mock.patch.object(canvas, "apply_playbook",
                                   return_value={"ok": True}) as ap, \
                 mock.patch.object(canvas, "destagger",
                                   return_value={"overlapsBefore": 3,
                                                 "overlapsAfter": 0,
                                                 "plan": {"moves": [1]}}), \
                 mock.patch.object(canvas, "check", side_effect=checks), \
                 mock.patch.object(canvas, "clear_page") as clear, \
                 mock.patch.object(cli, "_assert_page_empty"), \
                 mock.patch.object(cli, "_do_reconcile",
                                   return_value={"verdict": "match", "criteria": [],
                                                 "diff": [], "advisories": [],
                                                 "canvas": {"parts": {}, "nets": {}},
                                                 "page": {}}), \
                 mock.patch.object(cli, "_dump", side_effect=captured.update):
                code = cli.cmd_layout(args)
        self.assertEqual(code, 0)
        clear.assert_called_once_with("PAGE-UUID")
        self.assertEqual(ap.call_count, 2)          # 首落 + 恢复重落
        fix = captured["layout_fix"]
        self.assertTrue(fix["recovered"])
        self.assertEqual(fix["recoveredFrom"], {"multiNetWires": 1, "floatingPins": 2})
        self.assertEqual(fix["overlapsAfter"], 3)   # 重落后的首轮版式，不假装 0


class LdoGeometryTest(unittest.TestCase):
    """v0.17 欠账批：落图几何要给标记留空位，否则 destagger 收敛不到 0。"""

    def test_ldo_playbook_places_caps_away_from_chip_flags(self):
        d = _design(cbyp_part=CBYP)
        pb = playbook.build(d, "PAGE")
        xy = {}
        for step in pb["steps"]:
            if step.get("id", "").startswith("place-"):
                ref = step["flags"]["designator"]
                xy[ref] = (step["flags"]["x"], step["flags"]["y"])
        # U 的 7 个引脚在 y≈314..346，旗子在 ±60 范围内；
        # CIN/COUT 必须离开这个带，CBYP 必须在 U 下方（y 更大 = 更高）。
        ux, uy = xy["U2"]
        self.assertGreaterEqual(abs(xy["C1"][1] - uy), 200)   # CIN
        self.assertGreaterEqual(abs(xy["C2"][1] - uy), 200)   # COUT
        self.assertGreater(xy["C3"][1], uy)                    # CBYP 在下方
        # 两颗水平电容与 U 的 x 拉开，避免旗子互相压
        self.assertGreater(abs(xy["C1"][0] - ux), 150)
        self.assertGreater(abs(xy["C2"][0] - ux), 150)


class LdoDesignTest(unittest.TestCase):
    def test_tlv767_four_parts_three_nets_thirteen_pins(self):
        d = _design(cbyp_part=CBYP)
        self.assertEqual([p.ref for p in d.parts], ["U2", "C1", "C2", "C3"])
        self.assertEqual([p.role for p in d.parts], ["U", "CIN", "COUT", "CBYP"])
        self.assertEqual([n.name for n in d.nets], ["VIN", "VOUT", "GND"])
        self.assertEqual(len(d.all_pins()), 13)
        self.assertEqual(d.net_by_name("VIN").kind, "power")
        self.assertEqual(d.net_by_name("GND").kind, "ground")

    def test_pins_are_fully_assigned_per_the_datasheet_straps(self):
        d = _design(cbyp_part=CBYP)
        # 手册要求 SNS→VOUT、EP→GND；设计默认 EN→VIN（常开）
        self.assertEqual(d.pin_net("U2", "6"), "VIN")     # IN
        self.assertEqual(d.pin_net("U2", "4"), "VIN")     # EN 绑 VIN
        self.assertEqual(d.pin_net("U2", "1"), "VOUT")    # OUT
        self.assertEqual(d.pin_net("U2", "2"), "VOUT")    # SNS 绑 VOUT
        self.assertEqual(d.pin_net("U2", "3"), "GND")
        self.assertEqual(d.pin_net("U2", "5"), "GND")     # 第二个地脚
        self.assertEqual(d.pin_net("U2", "7"), "GND")     # EP
        # 每颗电容的两端
        self.assertEqual(d.pin_net("C1", "1"), "VIN")
        self.assertEqual(d.pin_net("C2", "1"), "VOUT")
        self.assertEqual(d.pin_net("C3", "1"), "VOUT")

    def test_en_external_is_its_own_net(self):
        """--en-mode ext：EN 单独成网（输入端口），不再借 VIN（2026-12-11 欠账批）。"""
        d = _design(cbyp_part=CBYP, en_mode="ext")
        self.assertEqual([n.name for n in d.nets], ["VIN", "VOUT", "GND", "EN"])
        self.assertEqual(d.net_by_name("EN").kind, "port_in")
        self.assertEqual(d.pin_net("U2", "4"), "EN")
        # IN 仍在 VIN 上，SNS/EP 的手册要求不变
        self.assertEqual(d.pin_net("U2", "6"), "VIN")
        self.assertEqual(d.pin_net("U2", "2"), "VOUT")
        self.assertEqual(d.pin_net("U2", "7"), "GND")
        self.assertEqual(len(d.all_pins()), 13)

    def test_ams1117_has_no_straps_and_only_eight_pins_without_bypass(self):
        d = _design(AMS, iout=0.2)
        self.assertEqual([p.role for p in d.parts], ["U", "CIN", "COUT"])
        self.assertEqual(len(d.all_pins()), 8)   # 4 脚 + 2 + 2
        self.assertEqual(d.pin_net("U2", "3"), "VIN")
        self.assertEqual(d.pin_net("U2", "2"), "VOUT")
        self.assertEqual(d.pin_net("U2", "4"), "VOUT")   # tab
        self.assertEqual(d.pin_net("U2", "1"), "GND")

    def test_missing_pin_is_refused_not_left_floating(self):
        result, _ = _analyze()
        chip = dict(result["part"])
        # 删掉 EP 但保留 pinCount=7：抓的正是"漏了一个脚没归属"
        chip["pins"] = {k: v for k, v in chip["pins"].items() if k != "ep"}
        bad = dict(result, part=chip)
        with self.assertRaises(design.DesignError) as ctx:
            design.ldo_design(bad, refs={"U": "U1", "CIN": "C1", "COUT": "C2"},
                              part_meta=_meta())
        self.assertIn("pinCount", str(ctx.exception))

    def test_assert_deck_matches_refuses_ldo(self):
        d = _design()
        with self.assertRaises(design.DesignError) as ctx:
            d.assert_deck_matches({})
        self.assertIn("assert_values_match", str(ctx.exception))

    def test_values_match_passes_for_fresh_design(self):
        result, _ = _analyze(cbyp_part=CBYP)
        d = design.ldo_design(result, refs={"U": "U1", "CIN": "C1",
                                            "COUT": "C2", "CBYP": "C3"},
                              part_meta=_meta())
        self.assertEqual(d.assert_values_match(result, chip=result["part"]), [])

    def test_values_match_catches_hand_edited_cin(self):
        result, _ = _analyze()
        d = _design()
        parts = [p if p.role != "CIN" else
                 design.Part(ref=p.ref, role=p.role, kind=p.kind, value=1e-9,
                             display=p.display, pins=p.pins, lcsc=p.lcsc,
                             mpn=p.mpn, lib_uuid=p.lib_uuid,
                             device_uuid=p.device_uuid)
                 for p in d.parts]
        tampered = design.Design(d.topology, parts, d.externals, d.nets, d.notes)
        problems = tampered.assert_values_match(result, chip=result["part"])
        self.assertTrue(any("CIN" in p and "参数表" in p for p in problems), problems)

    def test_values_match_requires_cin_for_layout(self):
        # solve 允许只给 COUT（判稳定性），落图要求 CIN：设计层必须报出来
        result, _ = _analyze(cin_part=None)
        d = design.ldo_design(result, refs={"U": "U1", "COUT": "C2"},
                              part_meta=_meta())
        problems = d.assert_values_match(result, chip=result["part"])
        self.assertTrue(any("缺少 CIN" in p for p in problems), problems)

    def test_values_match_catches_pin_set_drift(self):
        result, _ = _analyze()
        d = _design()
        u = d.parts[0]
        broken = design.Part(ref=u.ref, role=u.role, kind=u.kind, value=u.value,
                             display=u.display, pins=("1", "2", "3"),
                             lcsc=u.lcsc, mpn=u.mpn, lib_uuid=u.lib_uuid,
                             device_uuid=u.device_uuid, model="ldo",
                             model_param=u.model_param)
        tampered = design.Design(d.topology, [broken, *d.parts[1:]], d.externals,
                                 d.nets, d.notes)
        problems = tampered.assert_values_match(result, chip=result["part"])
        self.assertTrue(any("引脚集合" in p for p in problems), problems)


class LdoPlaybookTest(unittest.TestCase):
    def test_places_four_parts_and_connects_thirteen_pins(self):
        pb = playbook.build(_design(cbyp_part=CBYP), "PAGE1")
        ids = [s["id"] for s in pb["steps"]]
        self.assertEqual(ids[0], "guard-empty")
        self.assertEqual(ids[-2:], ["save", "verify-landed"])
        for ref in ("U2", "C1", "C2", "C3"):
            self.assertIn(f"place-{ref}", ids)
        connects = [i for i in ids if i.startswith("net-")]
        self.assertEqual(len(connects), 13)
        self.assertEqual(pb["steps"][-1]["assert"]["$.nets"], "len==3")

    def test_flags_use_power_and_ground(self):
        pb = playbook.build(_design(), "PAGE1")
        steps = {s["id"]: s for s in pb["steps"] if "run" in s}
        self.assertEqual(steps["net-U2-6"]["flags"]["kind"], "power")
        self.assertEqual(steps["net-U2-7"]["flags"]["kind"], "ground")
        self.assertEqual(steps["net-U2-2"]["flags"]["net"], "VOUT")

    def test_layout_is_deterministic_and_not_mirrored(self):
        a = playbook.build(_design(cbyp_part=CBYP), "PAGE1")
        b = playbook.build(_design(cbyp_part=CBYP), "PAGE1")
        self.assertEqual(a, b)
        steps = {s["id"]: s for s in a["steps"] if "run" in s}
        # 符号 OUT/GND/SNS 在左、IN/EN/EP 在右：COUT 在左、CIN 在右，不镜像
        self.assertLess(steps["place-C2"]["flags"]["x"], steps["place-U2"]["flags"]["x"])
        self.assertGreater(steps["place-C1"]["flags"]["x"], steps["place-U2"]["flags"]["x"])
        self.assertNotIn("mirror", steps["place-U2"]["flags"])


def _read(design_obj: design.Design) -> dict:
    """构造与真 ``sch read`` 同形的回读：引脚归属照设计网表。"""
    comps = []
    for p in design_obj.parts:
        comps.append({
            "componentType": "part", "designator": p.ref,
            "supplierId": p.lcsc,
            "manufacturerId": p.mpn,
            "pins": [{"number": n, "name": n, "net": design_obj.pin_net(p.ref, n)}
                     for n in p.pins],
        })
    nets: dict[str, list[str]] = {}
    for n in design_obj.nets:
        nets[n.name] = list(n.pins)
    return {
        "componentCount": len(comps),
        "components": comps,
        "nets": [{"net": k, "pins": sorted(v), "isGlobal": True,
                  "degree": len(v)} for k, v in nets.items()],
        "floatingPins": [],
        "netlistAvailable": True,
    }


def _values(design_obj: design.Design) -> dict[str, dict]:
    return {p.ref: {"lcsc": p.lcsc, "value": p.display,
                    "mpn": p.mpn if p.kind == "ldo" else None}
            for p in design_obj.parts}


def _check() -> dict:
    summary = {k: 0 for k in reconcile.GEOMETRY_BLOCKING}
    summary.update({k: 0 for k in reconcile.GEOMETRY_ADVISORY})
    return {"passed": True, "summary": summary, "findings": []}


class LdoReconcileTest(unittest.TestCase):
    def test_match_with_mpn_for_the_chip(self):
        d = _design(cbyp_part=CBYP)
        payload = reconcile.compare(d, _read(d), _values(d), _check())
        self.assertEqual(payload["verdict"], "match", payload["diff"])
        self.assertEqual(len(payload["criteria"]), 8)

    def test_sns_grounded_is_reported(self):
        d = _design()
        read = _read(d)
        for c in read["components"]:
            if c["designator"] == "U2":
                for p in c["pins"]:
                    if p["number"] == "2":
                        p["net"] = "GND"
        for net in read["nets"]:
            if net["net"] == "VOUT":
                net["pins"] = [x for x in net["pins"] if x != "U2.2"]
            if net["net"] == "GND":
                net["pins"] = sorted([*net["pins"], "U2.2"])
        payload = reconcile.compare(d, read, _values(d), _check())
        self.assertEqual(payload["verdict"], "mismatch")
        self.assertTrue(any("U2.2" in x and "GND" in x for x in payload["diff"]),
                        payload["diff"])


class LdoBuildDesignTest(unittest.TestCase):
    """``_build_design`` 的门禁：缺 CIN 拒绝、库身份变化拒绝。"""

    def _solve(self, **kw):
        return _analyze(**kw)

    def test_missing_cin_is_refused(self):
        result, parts = self._solve(cin_part=None)
        with mock.patch.object(canvas, "used_designators", return_value=set()), \
             mock.patch.object(canvas, "resolve_devices",
                               return_value={co_p: {"libraryUuid": "LIB", "uuid": "DEV"}
                                             for co_p in (CIN, COUT, CBYP)}):
            with self.assertRaises(design.DesignError) as ctx:
                cli._build_design("ldo_stability", result, parts)
        self.assertIn("--cin-part", str(ctx.exception))

    def test_chip_identity_drift_is_refused(self):
        result, parts = self._solve()
        chip = result["part"]
        with mock.patch.object(canvas, "used_designators", return_value=set()), \
             mock.patch.object(canvas, "resolve_devices",
                               return_value={chip["lcsc"]: {"libraryUuid": "LIB",
                                                            "uuid": "CHANGED"},
                                             CIN: {"libraryUuid": "LIB", "uuid": "D1"},
                                             COUT: {"libraryUuid": "LIB", "uuid": "D2"}}):
            with self.assertRaises(design.DesignError) as ctx:
                cli._build_design("ldo_stability", result, parts)
        self.assertIn("库身份", str(ctx.exception))

    def test_design_is_built_with_allocated_refs(self):
        result, parts = self._solve(cbyp_part=CBYP)
        chip = result["part"]
        with mock.patch.object(canvas, "used_designators", return_value={"C1", "C2"}), \
             mock.patch.object(canvas, "resolve_devices",
                               return_value={chip["lcsc"]: {"libraryUuid": chip["libraryUuid"],
                                                            "uuid": chip["uuid"]},
                                             CIN: {"libraryUuid": "LIB", "uuid": "D1"},
                                             COUT: {"libraryUuid": "LIB", "uuid": "D2"},
                                             CBYP: {"libraryUuid": "LIB", "uuid": "D3"}}):
            d = cli._build_design("ldo_stability", result, parts)
        self.assertEqual([p.ref for p in d.parts], ["U1", "C3", "C4", "C5"])


if __name__ == "__main__":
    unittest.main()
