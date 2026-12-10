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
             "| 位号 | LCSC | 型号 | 值 | 容差 | 手册 | 来源 |",
             "|---|---|---|---|---|---|---|"]
    for p in params:
        pages = p.get("datasheet_pages") or []
        url = p.get("datasheet_url")
        if url and pages:
            page_txt = f"[p.{','.join(str(x) for x in pages)}]({url})"
        elif url:
            page_txt = f"[PDF]({url})"
        else:
            page_txt = "—"
        tolerance = p.get("tolerance") or "unknown（不参与容差分析）"
        src = (p.get("source") or "—").replace("|", "\\|")
        lines.append(f"| {p.get('role') or '—'} | {p.get('lcsc')} | {p.get('mpn')} | "
                     f"{p.get('value') or '—'} | {tolerance} | {page_txt} | {src} |")
    return lines


def _tolerance_md(tolerances: dict) -> list[str]:
    if not tolerances:
        return []
    lines = ["## 容差来源", ""]
    for role, item in tolerances.items():
        lines.append(f"- **{role}**: {item.get('display')} — {item.get('source')}")
    lines.append("")
    notes = [v.get("note") for v in tolerances.values() if v.get("note")]
    for note in dict.fromkeys(notes):
        lines.append(f"- 注：{note}")
    return lines


def _spice_md(s: dict) -> list[str]:
    """SPICE 对拍一节：判据表 + 关键数字，结论不藏在 JSON 里。"""
    lines = ["## SPICE 对拍（ngspice）", ""]
    eng = s.get("engine") or {}
    deck = s.get("deck") or {}
    lines.append(f"- 引擎: {eng.get('version', '?')}（`{eng.get('path', '?')}`，"
                 f"{eng.get('source', '?')}）")
    lines.append(f"- 网表: `{deck.get('path', '?')}`")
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
        lines += ["| 位号 | LCSC | Value |", "|---|---|---|"]
        for ref, v in canvas["parts"].items():
            lines.append(f"| {ref} | {v.get('lcsc') or '—'} | {v.get('value') or '—'} |")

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
    spice = (report.get("extras") or {}).get("spice")
    if spice:
        lines.extend(_spice_md(spice))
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
    missing_curve = [p for p in params
                     if p.get("kind") == "capacitor"
                     and not p.get("has_dc_bias")]
    if missing_curve:
        uncovered[1] = ("直流偏压降容（本设计所用电容缺曲线：" +
                        "、".join(p["lcsc"] for p in missing_curve) + "，未评估）")
    for item in uncovered:
        lines.append(f"- {item}")
    return "\n".join(lines) + "\n"


def write(report: dict, out_dir: str, stem: str) -> tuple[str, str]:
    p = Path(out_dir)
    p.mkdir(parents=True, exist_ok=True)
    jp = p / f"{stem}.json"
    mp = p / f"{stem}.md"
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    mp.write_text(to_markdown(report), encoding="utf-8")
    return str(jp), str(mp)
