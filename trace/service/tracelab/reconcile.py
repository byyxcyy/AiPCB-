"""落图对账：画布回读 vs 设计网表（阶段 3 的后半）。

对账不是"看一眼对不对"。它是逐条判据，和阶段 2 的 SPICE 对拍同一个规格：

============================  ==========================================
判据                          含义
============================  ==========================================
part_set                      画布器件集合 == 设计器件集合（多一颗/少一颗都算）
part_lcsc                     每颗料的 LCSC 一致
part_value                    每颗料的 Value 一致（归一化后比较）
pin_set                       每颗料的引脚号集合一致（符号没被换错）
pin_net                       每个引脚的网络名一致（逐引脚，不是"大致连上了"）
net_members                   每条网络的引脚集合一致（双向）
floating                      悬空引脚数为 0
============================  ==========================================

结论只有 ``match`` / ``mismatch``；读不到画布抛 :class:`canvas.CanvasUnavailable`，
CLI 退出码 3 —— **读不到不等于一致**（与 ADR-011 同一条原则）。

设计里的板外边界（Rs/Rl/Vin）不参与画布对账：它们本来就不该在图上。
它们要参与的是 ``design.assert_deck_matches``（确认仿的与落的是同一个数）。
"""

from __future__ import annotations

import re

from .design import Design

# 判据名集中在这里，报告与测试引用同一份字符串
CRITERIA = (
    "part_set",
    "part_lcsc",
    "part_value",
    "pin_set",
    "pin_net",
    "net_members",
    "floating",
    "geometry",
)

# 几何类里算「电气错误」的计数：非 0 即判失败。
# 版式类（marker-overlap / titleblock / 折标）不进判据，只报告——
# 把它们混进来，会让人以为"搬一下标签"等于"电路对了"。
GEOMETRY_BLOCKING = (
    "floatingPins",
    "geomNetMismatches",
    "netMarkerMismatches",
    "multiNetWires",
    "wireCrossings",
    "wireOverPins",
    "zeroLengthWires",
    "danglingWires",
    "duplicateNetMarkers",
)

# 只报告、不判失败的版式项
GEOMETRY_ADVISORY = (
    "markerOverlaps",
    "missingPartitions",
    "foldedNetLabels",
    "redundantNetMarkers",
    "reversedNetFlags",
    "outOfSheet",
    "titleblockOverlaps",
)


def _norm_value(text: str | None) -> str:
    """把 1kΩ / 1kohm / 1KΩ 归一到同一写法。"""
    if not text:
        return ""
    t = text.strip().lower().replace(" ", "")
    t = t.replace("µ", "u").replace("μ", "u").replace("Ω", "ohm").replace("ω", "ohm")
    t = re.sub(r"\s+", "", t)
    # 电阻的"欧"是可省的：1kΩ 与 1k 是同一个值，不该报成不一致
    return re.sub(r"ohms?$", "", t)


def canvas_parts(read_result: dict, values: dict[str, dict] | None = None) -> dict[str, dict]:
    """把 ``sch read`` 的 components 整理成 {ref: {lcsc, pins{num: net}}}。"""
    values = values or {}
    out: dict[str, dict] = {}
    for c in read_result.get("components") or []:
        if c.get("componentType") != "part":
            continue
        ref = c.get("designator")
        if not ref:
            continue
        meta = values.get(ref) or {}
        out[ref] = {
            "lcsc": c.get("supplierId") or meta.get("lcsc"),
            "value": meta.get("value"),
            "mpn": meta.get("mpn") or c.get("manufacturerId"),
            "pins": {str(p.get("number")): p.get("net")
                     for p in (c.get("pins") or [])},
        }
    return out


def canvas_nets(read_result: dict) -> dict[str, set[str]]:
    """{net: {REF.PIN}} —— 直接来自官方制造网表。"""
    return {n["net"]: set(n.get("pins") or []) for n in read_result.get("nets") or []}


def _row(name: str, value, limit: str, ok: bool, note: str = "") -> dict:
    return {"name": name, "value": value, "limit": limit,
            "pass": bool(ok), "note": note}


def compare(design: Design, read_result: dict,
            values: dict[str, dict] | None = None,
            check: dict | None = None) -> dict:
    """逐条判据比较；返回 criteria / verdict / diff / canvas 摘要。"""
    parts = canvas_parts(read_result, values)
    nets = canvas_nets(read_result)
    floating = list(read_result.get("floatingPins") or [])
    diff: list[str] = []

    want_refs = set(design.board_refs)
    got_refs = set(parts)
    missing = sorted(want_refs - got_refs)
    extra = sorted(got_refs - want_refs)
    for r in missing:
        diff.append(f"画布缺少器件 {r}（设计里有 {design.part(r).display}）")
    for r in extra:
        diff.append(f"画布多出器件 {r}（设计里没有）")
    part_set_ok = not missing and not extra

    lcsc_bad: list[str] = []
    for p in design.parts:
        got = parts.get(p.ref)
        if not got:
            continue
        if (got.get("lcsc") or "") != (p.lcsc or ""):
            lcsc_bad.append(f"{p.ref}: 画布 {got.get('lcsc')} / 设计 {p.lcsc}")
    for line in lcsc_bad:
        diff.append("LCSC 不一致 " + line)

    value_bad: list[str] = []
    for p in design.parts:
        got = parts.get(p.ref)
        if not got:
            continue
        if p.kind in ("opamp", "ldo"):
            # 运放与 LDO 的 Value 属性是 `={Manufacturer Part}`（有些库干脆为空），
            # 数值比对没有意义；型号才是身份，按 MPN 比。
            got_v = got.get("mpn") or got.get("value")
            want_v = p.mpn or p.display
            if (got_v or "") != (want_v or ""):
                value_bad.append(f"{p.ref}: 画布 MPN {got_v!r} / 设计 {want_v!r}")
            continue
        if _norm_value(got.get("value")) != _norm_value(p.display):
            value_bad.append(f"{p.ref}: 画布 {got.get('value')!r} / 设计 {p.display!r}")
    for line in value_bad:
        diff.append("Value 不一致 " + line)

    pin_bad: list[str] = []
    for p in design.parts:
        got = parts.get(p.ref)
        if not got:
            continue
        want = set(p.pins)
        have = {k for k in got["pins"]}
        if want != have:
            pin_bad.append(f"{p.ref}: 画布引脚 {sorted(have)} / 符号定义 {sorted(want)}")
    for line in pin_bad:
        diff.append("引脚集合不一致 " + line)

    pin_net_bad: list[str] = []
    for pinref in design.all_pins():
        ref, _, pin = pinref.partition(".")
        want = design.pin_net(ref, pin)
        got = (parts.get(ref) or {}).get("pins", {}).get(pin)
        # 设计里没连的引脚（不该存在）也要求画布同为空
        if want != got:
            pin_net_bad.append(f"{pinref}: 画布 {got!r} / 设计 {want!r}")
    for line in pin_net_bad:
        diff.append("引脚网络不一致 " + line)

    want_nets = {n.name: set(n.pins) for n in design.nets}
    net_bad: list[str] = []
    for name in sorted(set(want_nets) | set(nets)):
        want = want_nets.get(name)
        got = nets.get(name)
        if want is None:
            net_bad.append(f"{name}: 画布多出网络（{len(got)} 引脚）")
        elif got is None:
            net_bad.append(f"{name}: 画布缺少网络（设计 {sorted(want)}）")
        elif want != got:
            only_want = sorted(want - got)
            only_got = sorted(got - want)
            net_bad.append(f"{name}: 少 {only_want or '—'} 多 {only_got or '—'}")
    for line in net_bad:
        diff.append("网络成员不一致 " + line)

    floating_ok = not floating
    for pinref in floating:
        diff.append(f"悬空引脚 {pinref}（没有连到任何网络）")

    criteria = [
        _row("part_set", f"{len(got_refs)} 颗", "与设计一致（{0} 颗）".format(len(want_refs)),
             part_set_ok),
        _row("part_lcsc", f"{len(design.parts) - len(lcsc_bad)}/{len(design.parts)} 一致",
             "全部一致", not lcsc_bad),
        _row("part_value", f"{len(design.parts) - len(value_bad)}/{len(design.parts)} 一致",
             "全部一致", not value_bad),
        _row("pin_set", f"{len(design.parts) - len(pin_bad)}/{len(design.parts)} 一致",
             "全部一致", not pin_bad),
        _row("pin_net", f"{len(design.all_pins()) - len(pin_net_bad)}/"
                        f"{len(design.all_pins())} 一致",
             "全部一致", not pin_net_bad),
        _row("net_members", f"{len(want_nets) - len(net_bad)}/{len(want_nets)} 一致",
             "全部一致", not net_bad),
        _row("floating", f"{len(floating)} 个", "0 个", floating_ok),
    ]

    advisories: list[str] = []
    if check is not None:
        summary = check.get("summary") or {}
        counts = {k: int(summary.get(k) or 0) for k in GEOMETRY_BLOCKING}
        bad = {k: v for k, v in counts.items() if v}
        for name, n in bad.items():
            diff.append(f"几何/电气检查 {name}={n}（sch check）")
        total = sum(counts.values())
        criteria.append(_row(
            "geometry", f"{total} 个电气问题", "0 个",
            total == 0, note="sch check 的电气类计数"))
        for name in GEOMETRY_ADVISORY:
            n = int(summary.get(name) or 0)
            if n:
                advisories.append(f"{name}={n}")
    else:
        advisories.append("未执行 sch check（几何/电气计数未评估）")
    return {
        "schemaVersion": 1,
        "topology": design.topology,
        "criteria": criteria,
        "diff": diff,
        "advisories": advisories,
        "verdict": "match" if all(c["pass"] for c in criteria) else "mismatch",
        "canvas": {
            "parts": {ref: {"lcsc": v.get("lcsc"), "value": v.get("value"),
                            "mpn": v.get("mpn")}
                      for ref, v in sorted(parts.items())},
            "nets": {k: sorted(v) for k, v in sorted(nets.items())},
            "floatingPins": floating,
            "netlistAvailable": bool(read_result.get("netlistAvailable")),
        },
        "design": design.to_dict(),
    }
