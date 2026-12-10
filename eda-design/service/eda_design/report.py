"""把求解结果整理成可审计的报告：每个数字带公式、来源、条件。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


def design_report(result: dict, extras: dict | None = None) -> dict:
    extras = extras or {}
    return {
        "schemaVersion": 1,
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "result": result,
        "extras": extras,
        "params": extras.get("params") or [],
        "tolerances": extras.get("tolerances") or {},
        "audit": {
            "note": "所有数值来自求解器，未由语言模型估算",
            "formula": result.get("source"),
            "unknown_policy": "参数表缺失即 unknown，不默认 0",
        },
    }


def _params_table_md(params: list[dict]) -> list[str]:
    lines = ["## 参数出处", "",
             "| 位号 | LCSC | 型号 | 值 | 容差 | 偏压曲线 | 手册 | 来源 |",
             "|---|---|---|---|---|---|---|---|"]
    for p in params:
        pages = p.get("datasheet_pages") or []
        url = p.get("datasheet_url")
        if url and pages:
            page_txt = f"[p.{','.join(str(x) for x in pages)}]({url})"
        elif url:
            page_txt = f"[PDF]({url})"
        else:
            page_txt = "—"
        tolerance = ("不适用（芯片）" if p.get("kind") == "opamp"
                     else p.get("tolerance") or "unknown（不参与容差分析）")
        bias = "—"
        if p.get("has_dc_bias") and p.get("dc_bias_range"):
            lo, hi = p["dc_bias_range"]
            bias = f"0–{hi:g}V @{p.get('dc_bias_conditions') or '?'}"
        elif p.get("kind") == "capacitor":
            bias = "未采集"
        src = (p.get("source") or "—").replace("|", "\\|")
        lines.append(f"| {p.get('ref') or p.get('role') or '—'} | {p.get('lcsc')} | {p.get('mpn')} | "
                     f"{p.get('value') or '—'} | {tolerance} | {bias} | {page_txt} | {src} |")
    return lines


def _tolerance_md(tolerances: dict) -> list[str]:
    if not tolerances:
        return []
    lines = ["## 容差来源", ""]
    for role, item in tolerances.items():
        lines.append(f"- **{role}**: {item.get('display')} — {item.get('source')}")
        if item.get("dist"):
            lines.append(f"  - 分布: {item['dist']}（{item.get('dist_source') or '未注明来源'}）")
    lines.append("")
    notes = [v.get("note") for v in tolerances.values() if v.get("note")]
    for note in dict.fromkeys(notes):
        lines.append(f"- 注：{note}")
    return lines


def _operating_md(op: dict) -> list[str]:
    """偏压工作点/温度：数字从哪来、乘在哪、哪些没建模，写在一节里。"""
    if not op:
        return []
    lines = ["## 工作点：偏压与温度", ""]
    bias = op.get("bias")
    if bias:
        lines.append(f"- 直流偏压: **{bias['voltage_v']:g} V**"
                     f"（{bias['lcsc']} {bias['mpn']}）")
        lines.append(f"- 保持率: {bias['factor']:.4f} → C "
                     f"{_fmt_f(bias['c_nominal_f'])} → {_fmt_f(bias['c_effective_f'])}")
        lines.append(f"- 曲线条件: {bias.get('curve_conditions') or '条件未知'}"
                     f"；插值: {bias.get('interpolation') or '—'}")
        if bias.get("source_url"):
            sha = (bias.get("curve_sha256") or "")[:12]
            lines.append(f"- 来源: {bias['source_url']}（曲线指纹 {sha}…）")
        lines.append(f"- 性质: {bias.get('note', '')}")
    if op.get("temperature_c") is not None:
        if op.get("tempco_ppm_per_c") is None:
            lines.append(f"- 温度: {op['temperature_c']:g} ℃；{op.get('note', '')}")
        else:
            lines.append(f"- 温度: {op['temperature_c']:g} ℃；温漂 "
                         f"±{op['tempco_ppm_per_c']:g} ppm/℃ → "
                         f"额外相对不确定度 ±{100*op.get('temperature_extra_fraction', 0):.3g}%")
            lines.append(f"- {op.get('temperature_note', '')}")
    lines.append("")
    return lines


def _fmt_f(v: float) -> str:
    from .units import fmt
    return fmt(v, "F")


def _canvas_deck_md(info: dict) -> list[str]:
    """画布 deck 与模型 deck 的结构核对（替代不可用的平台 SPICE 导出）。"""
    lines = ["## 画布网表（替代平台 SPICE 导出）", ""]
    page = info.get("page") or {}
    lines.append(f"- 页面: {page.get('label') or '?'}（`{page.get('uuid', '?')}`）")
    mp = info.get("mapping") or {}
    if mp:
        lines.append("- 角色→位号: " + "、".join(f"{k}→{v}" for k, v in mp.items()))
    deck = info.get("canvas_deck") or {}
    if deck.get("path"):
        lines.append(f"- 画布 deck: `{deck['path']}`")
    if deck.get("notes"):
        for n in deck["notes"]:
            lines.append(f"- 注: {n}")
    rows = info.get("criteria") or []
    if rows:
        lines += ["", "| 判据 | 实测 | 要求 | 结果 |", "|---|---|---|---|"]
        for r in rows:
            mark = "✅" if r.get("pass") else "❌"
            lines.append(f"| {r['name']} | {r['value']} | {r['limit']} | {mark} |")
    pe = info.get("platform_export")
    if pe:
        lines.append("")
        lines.append("- 平台 `sch netlist --type spice`: "
                     + ("可用" if pe.get("available") else
                        f"不可用（{pe.get('detail')}）"))
    lines.append("")
    lines.append(f"**结论: {info.get('verdict', '?')}**"
                 + ("（画布上的电路与模型网表是同一个电路）"
                    if info.get("verdict") == "match" else "（存在差异，见上表）"))
    return lines


def _requirements_md(result: dict) -> list[str]:
    """requirements 是拓扑的输出：写清"要求什么、在什么条件下、怎么来的"。"""
    reqs = result.get("requirements") or []
    if not reqs:
        return []
    lines = ["## 运放规格要求（requirements）", "",
             "| 要求 | 表达式 | 值 | 条件 | 状态 / 来源 |",
             "|---|---|---|---|---|"]
    for r in reqs:
        if r.get("status") != "computed":
            val, cond = "—", "—"
            label = "不适用" if r.get("status") == "not_applicable" else "未评估"
            note = f"{label}：{r.get('reason') or '缺条件'}"
        else:
            if "value_hz" in r and r["value_hz"] is not None:
                val = _fmt_eng(r["value_hz"], "Hz")
            elif "value_v_per_s" in r and r["value_v_per_s"] is not None:
                val = f"{r['value_v_per_s'] / 1e6:.4g} V/µs"
            elif "value_a" in r and r["value_a"] is not None:
                val = f"{r['value_a'] * 1e3:.4g} mA"
            else:
                val = "—"
            cond = r.get("condition") or "—"
            note = r.get("source") or "—"
        lines.append(f"| {r['name']} | `{r['expr']}` | {val} | {cond} | {note} |")
    op = result.get("opamp")
    if op:
        lines += ["", "候选运放规格匹配：", "",
                  "| 要求 | 实测 | 要求值 | 结果 | 说明 |", "|---|---|---|---|---|"]
        for row in op.get("rows") or []:
            mark = ("—" if row.get("applicable") is False
                    else {True: "✅", False: "❌", None: "—"}[row["pass"]])
            lines.append(f"| {row['name']} | {_req_fmt(row, row['actual'])} "
                         f"| {_req_fmt(row, row['required'])} | {mark} "
                         f"| {row.get('note') or ''} |")
        lines += ["", f"**规格匹配结论: {op.get('verdict')}**（{op.get('note')}）"]
    lines.append("")
    return lines


def _req_fmt(row: dict, v) -> str:
    """把 requirement 的原始数值按量纲写成可读值（GBW 用 Hz、SR 用 V/µs、电流用 mA）。"""
    if v is None:
        return "—"
    if row.get("name") == "GBW":
        return _fmt_eng(v, "Hz")
    if row.get("name") == "SR":
        return f"{v / 1e6:.4g} V/µs"
    if row.get("name") == "Iout":
        return f"{v * 1e3:.4g} mA"
    return f"{v:.4g}"


def _fmt_eng(v: float, unit: str) -> str:
    from .units import fmt
    return fmt(v, unit)


def _spice_md(s: dict) -> list[str]:
    """SPICE 对拍一节：判据表 + 关键数字，结论不藏在 JSON 里。"""
    lines = ["## SPICE 对拍（ngspice）", ""]
    eng = s.get("engine") or {}
    deck = s.get("deck") or {}
    lines.append(f"- 引擎: {eng.get('version', '?')}（`{eng.get('path', '?')}`，"
                 f"{eng.get('source', '?')}）")
    origin = deck.get("origin") or "model"
    lines.append(f"- 网表: `{deck.get('path', '?')}`"
                 + ("（来源：画布 connectivity）" if origin == "canvas" else "（来源：本地模型）"))
    asserts = deck.get("assertions") or []
    lines.append("- 网表读回核对: " +
                 ("元件值与模型一致" if not asserts else "；".join(asserts)))
    if deck.get("esl"):
        lines.append(f"- 附加假设: 串联 ESL = {deck['esl']:g} H"
                     "（仅用于观察振铃/过冲，不属于理想 RC 模型）")
    ac = s.get("ac")
    if ac:
        lines.append(f"- AC: {ac['n_points']} 点，{ac['fmin_hz']:.4g}–{ac['fmax_hz']:.4g} Hz；"
                     f"|H| 最大相对偏差 {ac['mag_rel_max_pct']:.3g}%"
                     f"（@{ac['mag_rel_at_hz']:.4g} Hz），"
                     f"相位 {ac['phase_err_max_deg']:.3g}°")
        if ac.get("fc_analytic_hz") and ac.get("fc_spice_hz"):
            lines.append(f"- fc: 解析 {ac['fc_analytic_hz']:.6g} Hz / "
                         f"SPICE {ac['fc_spice_hz']:.6g} Hz"
                         f"（Δ {ac['fc_delta_pct']:+.3g}%）")
    tr = s.get("tran")
    if tr:
        rise = (f"{tr['rise_spice_s']*1e6:.4g} µs（Δ {tr['rise_delta_pct']:+.3g}%）"
                if tr.get("rise_spice_s") else "—")
        lines.append(f"- 瞬态: 10–90% 上升时间 解析 {tr['rise_analytic_s']*1e6:.4g} µs / "
                     f"SPICE {rise}；"
                     f"过冲 解析 {tr['overshoot_analytic_pct']:.3g}% / "
                     f"SPICE {tr['overshoot_spice_pct']:.3g}%"
                     + (f"（振铃 {tr['ringing_hz']:.4g} Hz，ζ={tr['zeta']:.3g}）"
                        if tr.get("ringing_hz") else ""))
        if tr.get("inrush_analytic_a") is not None:
            lines.append(f"- 峰值浪涌电流: 解析 {tr['inrush_analytic_a']*1e3:.4g} mA / "
                         f"SPICE {tr['inrush_spice_a']*1e3:.4g} mA"
                         f"（Δ {tr['inrush_delta_pct']:+.3g}%）")
    op = s.get("op") or {}
    if op and s.get("topology") == "divider":
        lines.append(f"- 工作点: SPICE Vout={op['v_out']:.6g} V / "
                     f"解析 {op['vout_analytic']:.6g} V"
                     f"（Δ {op['vout_delta_pct']:+.3g}%）")
    elif op and "dc_gain_analytic" in op:
        lines.append(f"- 直流增益: 解析 {op['dc_gain_analytic']:.6f} / "
                     f"SPICE {op['dc_gain_spice']:.6f}"
                     f"（Δ {op['dc_delta_pct']:+.3g}%）")

    crit = s.get("criteria") or []
    if crit:
        lines += ["", "| 判据 | 实测 | 限值 | 结果 |", "|---|---|---|---|"]
        for c in crit:
            mark = "✅" if c.get("pass") else "❌"
            val = "—" if c.get("value") is None else f"{c['value']:.4g}"
            note = f" {c['note']}" if c.get("note") else ""
            lines.append(f"| {c['name']} | {val}{note} | {c['limit']} | {mark} |")
    lines.append("")
    verdict = s.get("verdict", "?")
    lines.append(f"**结论: {verdict}**"
                 + ("（解析模型与 ngspice 在同一组元件值下一致）"
                    if verdict == "match" else "（存在超限项，见上表）"))
    notes = s.get("notes") or []
    if notes:
        lines.append("")
        for n in notes:
            lines.append(f"- 注：{n}")
    return lines


def _layout_md(lay: dict) -> list[str]:
    """落图对账一节：图上实际是什么，与设计网表逐条比完的结论。"""
    lines = ["## 落图对账（画布 vs 设计网表）", ""]
    page = lay.get("page") or {}
    lines.append(f"- 页面: {page.get('label') or '?'}（`{page.get('uuid', '?')}`）")
    d = lay.get("design") or {}
    parts = d.get("parts") or []
    if parts:
        lines.append("- 设计网表: " + "，".join(
            f"{p['ref']} = {p['display']}（{p.get('lcsc') or '无料号'}）" for p in parts))
    ext = d.get("externals") or []
    if ext:
        lines.append("- 板外边界（进 deck，**不落图**）: " + "，".join(
            f"{e['role']}={e.get('display') or e['value']}" for e in ext))
    nets = d.get("nets") or []
    if nets:
        lines.append("- 网络: " + "，".join(
            f"{n['name']}（{n.get('kindLabel') or n['kind']}）" for n in nets))
    notes = d.get("notes") or []
    for n in notes:
        lines.append(f"- 注：{n}")

    canvas = lay.get("canvas") or {}
    if canvas.get("parts"):
        lines += ["", "画布上实际是：", ""]
        lines += ["| 位号 | LCSC | Value / MPN |", "|---|---|---|"]
        for ref, v in canvas["parts"].items():
            shown = v.get("value") or v.get("mpn") or "—"
            lines.append(f"| {ref} | {v.get('lcsc') or '—'} | {shown} |")

    crit = lay.get("criteria") or []
    if crit:
        lines += ["", "| 判据 | 实测 | 要求 | 结果 |", "|---|---|---|---|"]
        for c in crit:
            mark = "✅" if c.get("pass") else "❌"
            lines.append(f"| {c['name']} | {c['value']} | {c['limit']} | {mark} |")
    diff = lay.get("diff") or []
    if diff:
        lines += ["", "差异："]
        for line in diff:
            lines.append(f"- {line}")
    adv = lay.get("advisories") or []
    if adv:
        lines.append("")
        lines.append("版式提示（不影响电气对账）：" + "，".join(adv))
        lines.append("")
        lines.append("> 连接方式是网络标签/端口（电气等价），不是逐条导线；"
                     "导线级版式优化属阶段 4，不在本节判据内。")
    lines.append("")
    v = lay.get("verdict", "?")
    lines.append(f"**结论: {v}**"
                 + ("（画布与设计网表一致）" if v == "match"
                    else "（存在差异，见上表；不自动「修正」成看起来对的样子）"))
    return lines


def to_markdown(report: dict) -> str:
    r = report["result"]
    meta = (report.get("extras") or {}).get("topology_meta") or {}
    lines = [f"# 设计报告 — {r.get('topology')}", ""]
    lines.append(f"生成时间: {report['generatedAt']}")
    lines.append(f"公式来源: `{r.get('source')}`")
    lines.append("")
    lines.append("## 结果")
    lines.append("")
    lines.append("| 项 | 值 |")
    lines.append("|---|---|")
    for k, v in r.items():
        if isinstance(v, (list, dict)):
            continue
        lines.append(f"| {k} | {v} |")
    lines.append("")
    warns = r.get("warnings", [])
    errs = r.get("errors", [])
    lines.append("## 判据")
    lines.append("")
    if errs:
        for e in errs:
            lines.append(f"- ❌ {e}")
    if warns:
        for w in warns:
            lines.append(f"- ⚠️ {w}")
    if not warns and not errs:
        lines.append("- ✅ 所有已实现判据通过")
    lines.append("")
    req = _requirements_md(r)
    if req:
        lines.extend(req)
    op = (report.get("extras") or {}).get("operating_point") or r.get("operating_point")
    if op:
        lines.extend(_operating_md(op))
        lines.append("")
    spice = (report.get("extras") or {}).get("spice")
    if spice:
        lines.extend(_spice_md(spice))
        if spice.get("canvas_deck"):
            lines.extend(_canvas_deck_md(spice["canvas_deck"]))
        lines.append("")
    cdeck = (report.get("extras") or {}).get("canvas_deck")
    if cdeck:
        lines.extend(_canvas_deck_md(cdeck))
        lines.append("")
    layout = (report.get("extras") or {}).get("layout")
    if layout:
        lines.extend(_layout_md(layout))
        lines.append("")
    validity = meta.get("validity") or {}
    if validity:
        lines.append("## 有效域与假设")
        lines.append("")
        for rule in validity.get("rules", []):
            lines.append(f"- 规则: {rule}")
        for a in validity.get("assumptions", []):
            lines.append(f"- 假设: {a}")
    issues = meta.get("known_issues") or []
    if issues:
        lines.append("")
        lines.append("## 已知问题")
        lines.append("")
        for i in issues:
            lines.append(f"- {i}")
    params = (report.get("extras") or {}).get("params") or []
    if params:
        lines.append("")
        lines.extend(_params_table_md(params))
        lines.append("")
        lines.append("> 手册页码指数据手册中被引用的页；`sha256` 见 JSON 报告，"
                     "用于确认读到的是同一份文档。")
    tol_lines = _tolerance_md((report.get("extras") or {}).get("tolerances") or {})
    if tol_lines:
        lines.append("")
        lines.extend(tol_lines)
    lines.append("")
    while lines and lines[-1] == "":
        lines.pop()
    lines.append("")
    lines.append("## 未覆盖项（本版不建模）")
    lines.append("")
    uncovered = ["温度漂移", "直流偏压降容", "寄生参数(ESL/ESR)", "EMC/干扰", "机械与散热"]
    op = (report.get("extras") or {}).get("operating_point") or r.get("operating_point") or {}
    bias = op.get("bias")
    caps = [p for p in params if p.get("kind") == "capacitor"]
    missing_curve = [p for p in caps if not p.get("has_dc_bias")]
    have_curve = [p for p in caps if p.get("has_dc_bias")]
    if bias:
        uncovered[1] = (f"直流偏压降容（已按 {bias['voltage_v']:g}V 工作点乘入 C："
                        f"{_fmt_f(bias['c_nominal_f'])}→{_fmt_f(bias['c_effective_f'])}；"
                        "曲线是厂商典型值、不含批次分布；TCC×偏压耦合未建模）")
    elif missing_curve:
        uncovered[1] = ("直流偏压降容（本设计所用电容缺曲线：" +
                        "、".join(p["lcsc"] for p in missing_curve) +
                        "，未评估；其余已入库）")
    elif have_curve:
        uncovered[1] = ("直流偏压降容" +
                        f"（曲线已入库：{'、'.join(p['lcsc'] for p in have_curve)}，"
                        "用 `params bias` 可查任意电压下的 C/C0；"
                        "但本次未给 --bias-v，故求解仍用标称 C）")
    if op.get("tempco_ppm_per_c") is not None:
        uncovered[0] = (f"温度漂移（电阻温漂已按 ±{op['tempco_ppm_per_c']:g} ppm/℃ "
                        "作为额外不确定度进 MC；电容 TCC 无数据，未建模）")
    elif op.get("temperature_c") is not None:
        uncovered[0] = (f"温度漂移（已给 --temp {op['temperature_c']:g}℃，"
                        "但本拓扑/本版没有可用的温度模型）")
    for item in uncovered:
        lines.append(f"- {item}")
    if r.get("requirements"):
        lines.append("- 运放非理想性（有限 GBW 对 Q 的侵蚀、压摆率/输出摆幅失真、"
                     "输入偏置与失调）：只以 requirements 表达，未进仿真（ADR-024）")
    return "\n".join(lines) + "\n"


def write(report: dict, out_dir: str, stem: str) -> tuple[str, str]:
    p = Path(out_dir)
    p.mkdir(parents=True, exist_ok=True)
    jp = p / f"{stem}.json"
    mp = p / f"{stem}.md"
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    mp.write_text(to_markdown(report), encoding="utf-8")
    return str(jp), str(mp)
