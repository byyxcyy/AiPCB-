"""eda-design 命令行：求解 / 仿真 / 体检 / 起服务。

设计约束：CLI 只做 I/O 与编排，所有数值来自 service 里的求解器；
缺参数就报错，不猜默认值。
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
from pathlib import Path

from . import __version__, report, simulate, spice, xcheck
from .params import DATA_ROOT, ParamError, ParamTable, parse_tolerance
from .topologies import REGISTRY, get as get_topology
from .units import UnitError, parse


def _tol(text: str) -> float:
    """容差既接受 0.01 也接受 1%。"""
    t = text.strip()
    if t.endswith("%"):
        return float(t[:-1]) / 100.0
    v = parse(t)
    return v / 100.0 if v > 1 else v


def _rl(text: str | None) -> float:
    if text in (None, "", "inf", "INF"):
        return math.inf
    return parse(text)


def _dump(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _topology_meta(topo: str) -> dict:
    path = DATA_ROOT / "topologies" / f"{topo}.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _bind_part(table: ParamTable, lcsc: str, kind: str, role: str) -> tuple[float, dict]:
    """把 LCSC 编号换成真实值：类型必须对，值必须能解析。"""
    rec = table.require(lcsc)
    if rec.kind != kind:
        raise ParamError(f"{lcsc} 是 {rec.kind}，不能当 {kind} 用")
    try:
        value = rec.numeric_value()
    except ParamError as exc:
        raise ParamError(f"{lcsc} 无法参与求解：{exc}") from exc
    return value, rec.provenance(role)


def _resolve_tol(explicit: str | None, rec, default: float, label: str
                 ) -> tuple[float, dict]:
    """容差优先用显式值，其次参数表，最后才是默认值——并在报告里写明来源。"""
    if explicit is not None:
        val = _tol(explicit)
        if rec is not None and rec.tolerance_frac is not None:
            conflict = abs(val - rec.tolerance_frac) > 1e-9
            source = (f"CLI 显式 {val*100:.4g}%（覆盖参数表 {rec.lcsc} {rec.tolerance}）"
                      if conflict else
                      f"CLI 显式 {val*100:.4g}%（与参数表 {rec.lcsc} 一致）")
            return val, {"display": _fmt_pct(val), "source": source,
                         "note": f"{label} 容差被 CLI 覆盖，参数表值未生效" if conflict else None}
        return val, {"display": _fmt_pct(val),
                     "source": f"CLI 显式 {val*100:.4g}%（未绑定器件）", "note": None}
    if rec is not None:
        frac = rec.tolerance_frac
        if frac is None:
            raise ParamError(
                f"{rec.lcsc}（{rec.mpn}）容差未知，不参与容差分析；"
                f"若确知请显式传 --tol-{label.lower()} 并说明来源")
        return frac, {"display": _fmt_pct(frac),
                      "source": f"参数表 {rec.lcsc}（{rec.tolerance}）", "note": None}
    return default, {"display": _fmt_pct(default),
                     "source": "默认值（未绑定器件，非参数表）",
                     "note": f"{label} 容差未追溯到具体料"}


def _fmt_pct(v: float) -> str:
    return f"±{v*100:.4g}%"


def _disp_width(text: str) -> int:
    """终端列宽：CJK 全角算 2 列。"""
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def cmd_doctor(args: argparse.Namespace) -> int:
    from .params import DATA_ROOT

    checks = []
    checks.append(("python", sys.version.split()[0], "ok"))
    checks.append(("eda-design", __version__, "ok"))
    for rel in ("topologies/rc_lpf.json", "topologies/divider.json", "params/params.json"):
        p = DATA_ROOT / rel
        checks.append((rel, "present" if p.exists() else "MISSING",
                       "ok" if p.exists() else "fail"))
    try:
        table = ParamTable()
        st = table.stats()
        status = "ok" if st["known_pct"] >= 0.80 else "fail"
        checks.append(("params 容差覆盖",
                       f"{st['known']}/{st['count']} = {100*st['known_pct']:.0f}%"
                       f"（目标 ≥80%）", status))
        au = table.audit()
        trace_status = "ok" if not au["hard"] else "fail"
        checks.append(("params 溯源",
                       f"来源+日期 {st['with_source']}/{st['count']}，"
                       f"手册页码 {st['with_datasheet_pages']}/{st['count']}",
                       trace_status))
    except ParamError as exc:
        checks.append(("params", str(exc).splitlines()[0], "fail"))

    easyeda = shutil.which("easyeda")
    if not easyeda:
        for cand in (Path.home() / ".local/bin/easyeda",
                     Path("/usr/local/bin/easyeda"),
                     Path.home() / "bin/easyeda"):
            if cand.exists():
                easyeda = str(cand)
                break
    checks.append(("easyeda CLI", easyeda or "未安装（画布读写需要）",
                   "ok" if easyeda else "warn"))

    hit = spice.find_ngspice()
    if hit:
        binary, origin = hit
        checks.append(("ngspice", f"{spice.version_of(binary)}  {binary}（{origin}）", "ok"))
    else:
        checks.append(("ngspice", "未找到（阶段 2 对拍需要；可运行 tools/fetch_ngspice.sh）",
                       "warn"))
    fmt_width = max(_disp_width(c[0]) for c in checks)
    for name, value, status in checks:
        mark = {"ok": "✓", "warn": "⚠", "fail": "✗"}[status]
        pad = " " * (fmt_width - _disp_width(name))
        print(f"{mark} {name}{pad}  {value}")
    return 0 if all(c[2] != "fail" for c in checks) else 1


def _solve_from_args(args: argparse.Namespace) -> tuple[dict, list[dict]]:
    mod = get_topology(args.topo)
    parts: list[dict] = []
    r_fixed = c_fixed = None
    r_part = getattr(args, "r_part", None)
    c_part = getattr(args, "c_part", None)
    if (r_part or c_part) and args.topo != "rc_lpf":
        raise ParamError("--r-part/--c-part 目前只支持 rc_lpf（分压的绑定在下一阶段）")
    table = ParamTable() if (r_part or c_part) else None
    if r_part:
        r_fixed, prov = _bind_part(table, r_part, "resistor", "R")
        parts.append(prov)
    if c_part:
        c_fixed, prov = _bind_part(table, c_part, "capacitor", "C")
        parts.append(prov)

    if args.topo == "rc_lpf":
        res = mod.solve(
            fc=parse(args.fc), rs=parse(args.rs), rl=_rl(args.rl),
            c_range=(parse(args.c_min), parse(args.c_max)),
            r_range=(parse(args.r_min), parse(args.r_max)),
            c_series=args.c_series, r_series=args.r_series,
            r_fixed=r_fixed, c_fixed=c_fixed,
        )
        return res.to_dict(), parts
    if args.topo == "divider":
        res = mod.solve(
            vin=parse(args.vin), vout=parse(args.vout),
            r_total=parse(args.r_total) if args.r_total else None,
            i_ma=parse(args.i_ma) if args.i_ma else None,
            rl=_rl(args.rl), r_series=args.r_series,
        )
        return res.to_dict(), parts
    raise KeyError(args.topo)


def cmd_solve(args: argparse.Namespace) -> int:
    result, parts = _solve_from_args(args)
    if args.json:
        _dump({"result": result, "parts": parts} if parts else result)
        return 0 if result.get("feasibility") != "infeasible" else 2

    if result.get("feasibility") == "infeasible":
        print("✗ 无解")
        for e in result.get("errors", []):
            print("  " + e)
        return 2

    print(f"拓扑: {result['topology']}")
    for p in parts:
        print(f"  绑定 {p['role']} = {p['lcsc']} {p['mpn']}（{p['value']}，"
              f"{p['tolerance'] or '容差未知'}）")
    if args.topo == "rc_lpf":
        print(f"  R = {result['R_human']}   C = {result['C_human']}")
        print(f"  fc: 目标 {result['fc_target_hz']:.6g} Hz → 实际 {result['fc_actual_hz']:.6g} Hz"
              f" ({result['fc_error_pct']:+.2f}%)")
        print(f"  直流增益: {result['dc_gain']:.4f} ({result['dc_gain_db']:+.2f} dB)")
        s = result["sensitivity"]
        print(f"  灵敏度: dln(fc)/dln(R)={s['dln_fc_dln_R']:+.3f}  "
              f"dln(fc)/dln(C)={s['dln_fc_dln_C']:+.3f}")
    else:
        print(f"  R1 = {result['R1_human']}   R2 = {result['R2_human']}")
        print(f"  Vout: 目标 {result['vout_target']:.4g} V → 实际 {result['vout_actual']:.4f} V"
              f" ({result['vout_error_pct']:+.2f}%)")
        print(f"  分压电流 {result['i_divider_ma']:.4g} mA，功耗 {result['p_divider_mw']:.4g} mW")

    for w in result.get("warnings", []):
        print(f"  ⚠ {w}")
    if args.report:
        extras = {"topology_meta": _topology_meta(args.topo)}
        if parts:
            extras["params"] = parts
        r = report.design_report(result, extras)
        jp, mp = report.write(r, args.out or "out", args.report)
        print(f"  报告: {jp}  {mp}")
    return 0


def cmd_simulate(args: argparse.Namespace) -> int:
    result, parts = _solve_from_args(args)
    if result.get("feasibility") == "infeasible":
        print("✗ 无解，无法仿真")
        for e in result.get("errors", []):
            print("  " + e)
        return 2
    if args.topo != "rc_lpf":
        print("simulate 目前只支持 rc_lpf")
        return 2

    rl = float("inf") if result["rl_ohm"] is None else result["rl_ohm"]
    r_rec = next((p for p in parts if p["role"] == "R"), None)
    c_rec = next((p for p in parts if p["role"] == "C"), None)
    # provenance 是 dict；这里需要原始记录才能拿容差，重新取一次（表很小）
    table = ParamTable()
    tol_r, tol_r_src = _resolve_tol(args.tol_r, table.get(r_rec["lcsc"]) if r_rec else None,
                                    0.01, "R")
    tol_c, tol_c_src = _resolve_tol(args.tol_c, table.get(c_rec["lcsc"]) if c_rec else None,
                                    0.10, "C")
    sweep = simulate.ac_sweep(result["R"], result["C"], result["rs_ohm"], rl,
                              fmin=parse(args.fmin), fmax=parse(args.fmax),
                              points=args.points, tol_r=tol_r, tol_c=tol_c)
    mc = simulate.monte_carlo(result["R"], result["C"], result["rs_ohm"], rl,
                              tol_r=tol_r, tol_c=tol_c, n=args.mc)

    outdir = Path(args.out or "out")
    outdir.mkdir(parents=True, exist_ok=True)
    stem = args.report or args.topo
    csv_path = outdir / f"{stem}_ac.csv"
    with csv_path.open("w", encoding="utf-8") as fh:
        fh.write("f_hz,mag_db,band_min_db,band_max_db,phase_deg\n")
        for i, f in enumerate(sweep.f):
            fh.write(f"{f:.6g},{sweep.mag_db[i]:.4f},{sweep.band_min_db[i]:.4f},"
                     f"{sweep.band_max_db[i]:.4f},{sweep.phase_deg[i]:.4f}\n")

    png = None
    if not args.no_png:
        png = simulate.plot_png(
            sweep, str(outdir / f"{stem}_ac.png"),
            title=f"RC LPF   R={result['R_human']}   C={result['C_human']}"
                  f"   fc={sweep.fc_nominal:.4g} Hz",
            mc=mc,
        )

    payload = {
        "solve": result,
        "sweep": sweep.to_dict(),
        "monte_carlo": mc,
        "params": parts,
        "tolerances": {"R": tol_r_src, "C": tol_c_src},
        "artifacts": {"csv": str(csv_path), "png": png},
    }
    if args.report:
        extras = {"sweep_points": len(sweep.f), "monte_carlo": mc,
                  "topology_meta": _topology_meta(args.topo),
                  "params": parts,
                  "tolerances": {"R": tol_r_src, "C": tol_c_src}}
        r = report.design_report(result, extras)
        jp, mp = report.write(r, str(outdir), args.report)
        payload["artifacts"].update({"report_json": jp, "report_md": mp})

    if args.json:
        _dump(payload)
        return 0

    print(f"拓扑: {result['topology']}  R={result['R_human']} C={result['C_human']}")
    for p in parts:
        print(f"  绑定 {p['role']} = {p['lcsc']} {p['mpn']}（{p["value"]}，{p["tolerance"] or "容差未知"}）")
    print(f"  容差 R {tol_r_src['display']} ← {tol_r_src['source']}")
    print(f"  容差 C {tol_c_src['display']} ← {tol_c_src['source']}")
    print(f"fc = {sweep.fc_nominal:.6g} Hz（名义）")
    print(f"Monte Carlo n={mc['n']}: fc p5={mc['fc_p05_hz']:.4g}  p50={mc['fc_p50_hz']:.4g}"
          f"  p95={mc['fc_p95_hz']:.4g} Hz（离散度 {mc['spread_pct']:.1f}%）")
    print(f"CSV: {csv_path}")
    if png:
        print(f"PNG: {png}")
    return 0


def _xcheck_csv(payload: dict, workdir: Path) -> dict:
    """曲线落 CSV（报告只放判据与摘要，原始点放这里）。"""
    art: dict[str, str] = {}
    ac = payload.get("ac")
    if ac:
        p = workdir / "ac.csv"
        with p.open("w", encoding="utf-8") as fh:
            fh.write("f_hz,analytic_db,spice_db,diff_db\n")
            for i, f in enumerate(ac["f_hz"]):
                fh.write(f"{f:.6g},{ac['analytic_db'][i]:.6f},"
                         f"{ac['spice_db'][i]:.6f},"
                         f"{ac['analytic_db'][i] - ac['spice_db'][i]:+.6g}\n")
        art["ac_csv"] = str(p)
    tran = payload.get("tran")
    if tran:
        p = workdir / "tran.csv"
        with p.open("w", encoding="utf-8") as fh:
            fh.write("t_s,analytic_v,spice_v\n")
            for i, t in enumerate(tran["t_s"]):
                fh.write(f"{t:.9g},{tran['analytic_v'][i]:.6g},{tran['spice_v'][i]:.6g}\n")
        art["tran_csv"] = str(p)
    return art


def _xcheck_report_payload(payload: dict) -> dict:
    """去掉与报告重复的大数组（曲线已在 CSV 里）。"""
    out = {k: v for k, v in payload.items() if k not in ("ac", "tran")}
    if payload.get("ac"):
        out["ac"] = {k: v for k, v in payload["ac"].items()
                     if k not in ("f_hz", "analytic_db", "spice_db")}
    if payload.get("tran"):
        out["tran"] = {k: v for k, v in payload["tran"].items()
                       if k not in ("t_s", "analytic_v", "spice_v")}
    return out


def _print_xcheck(payload: dict) -> None:
    e = payload["engine"]
    print(f"引擎: {e['version']}  {e['path']}（{e['source']}）")
    print(f"网表: {payload['deck']['path']}")
    print(f"  元件值读回核对: {'一致' if not payload['deck']['assertions'] else payload['deck']['assertions']}")
    if payload.get("ac"):
        ac = payload["ac"]
        print(f"AC 对拍: {ac['n_points']} 点，{ac['fmin_hz']:.4g}–{ac['fmax_hz']:.4g} Hz，"
              f"通带点 {ac['passband_points']}")
        print(f"  |H| 最大相对偏差 {ac['mag_rel_max_pct']:.4g}% @ {ac['mag_rel_at_hz']:.4g} Hz")
        print(f"  全扫频最大 dB 偏差 {ac['mag_db_err_max']:.4g} dB @ {ac['mag_db_err_at_hz']:.4g} Hz")
        print(f"  相位最大偏差 {ac['phase_err_max_deg']:.4g}° @ {ac['phase_err_at_hz']:.4g} Hz")
        if ac["fc_analytic_hz"] and ac["fc_spice_hz"]:
            print(f"  fc: 解析 {ac['fc_analytic_hz']:.6g} Hz / SPICE {ac['fc_spice_hz']:.6g} Hz"
                  f"（Δ {ac['fc_delta_pct']:+.4g}%）")
        else:
            print("  fc: 扫频范围内没有 −3 dB 穿越点（无法比较）")
    if payload.get("op") and payload["topology"] != "divider":
        op = payload["op"]
        print(f"  直流增益: 解析 {op['dc_gain_analytic']:.6f} / SPICE {op['dc_gain_spice']:.6f}"
              f"（Δ {op['dc_delta_pct']:+.4g}%）")
    if payload.get("tran"):
        tr = payload["tran"]
        print(f"瞬态对拍: 阶跃 0→1 V，{tr['n_points']} 点，tstop={tr['tstop_s']:.4g} s")
        if tr["rise_analytic_s"] and tr["rise_spice_s"]:
            print(f"  上升时间 10–90%: 解析 {tr['rise_analytic_s']*1e6:.4g} µs /"
                  f" SPICE {tr['rise_spice_s']*1e6:.4g} µs（Δ {tr['rise_delta_pct']:+.4g}%）")
        print(f"  过冲: 解析 {tr['overshoot_analytic_pct']:.4g}% / SPICE {tr['overshoot_spice_pct']:.4g}%"
              + (f"（振铃 {tr['ringing_hz']:.4g} Hz，ζ={tr['zeta']:.3g}）" if tr.get("ringing_hz") else ""))
        print(f"  波形最大偏差 {tr['wave_err_max_pct']:.4g}% of 终值 {tr['final_v']:.4g} V")
        if tr["inrush_analytic_a"] is not None:
            print(f"  峰值浪涌电流: 解析 {tr['inrush_analytic_a']*1e3:.4g} mA /"
                  f" SPICE {tr['inrush_spice_a']*1e3:.4g} mA（Δ {tr['inrush_delta_pct']:+.4g}%）")
    if payload["topology"] == "divider":
        op = payload["op"]
        print(f"工作点: SPICE Vout={op['v_out']:.6g} V，解析 {op['vout_analytic']:.6g} V"
              f"（Δ {op['vout_delta_pct']:+.6g}%）")
        print(f"        源电流 {op['i_source_a']*1e3:.4g} mA（含负载；解析分压支路"
              f" {op['i_source_analytic_a']*1e3:.4g} mA）")
    bad = [c for c in payload["criteria"] if not c["pass"]]
    if bad:
        print("判据:")
        for c in payload["criteria"]:
            mark = "✓" if c["pass"] else "✗"
            val = "—" if c["value"] is None else f"{c['value']:.4g}"
            print(f"  {mark} {c['name']:14} {val}  （限 {c['limit']}）"
                  + (f"  {c['note']}" if c.get("note") else ""))
    print(f"结论: {payload['verdict']}（{len(payload['criteria'])} 条判据，"
          f"{len(bad)} 条未通过）")


def cmd_xcheck(args: argparse.Namespace) -> int:
    result, parts = _solve_from_args(args)
    if result.get("feasibility") == "infeasible":
        print("✗ 无解，无法对拍")
        for e in result.get("errors", []):
            print("  " + e)
        return 2

    outdir = Path(args.out or "out")
    stem = args.report or f"xcheck_{args.topo}"
    workdir = outdir / "spice" / stem
    rl = math.inf if result.get("rl_ohm") is None else result["rl_ohm"]
    # 阈值单位是“百分比”：--tol-pct 5 表示 5%
    tol = args.tol_pct
    try:
        if args.topo == "rc_lpf":
            payload = xcheck.run_rc_lpf(
                result["R"], result["C"], result["rs_ohm"], rl,
                fmin=parse(args.fmin), fmax=parse(args.fmax), ppd=args.ppd,
                esl=parse(args.esl), do_tran=not args.no_tran,
                workdir=workdir, tol_pct=tol)
        else:
            payload = xcheck.run_divider(
                result["vin"], result["R1"], result["R2"], rl,
                result["vout_actual"], workdir=workdir, tol_pct=tol)
    except spice.SpiceMissing as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 3
    except spice.SpiceError as exc:
        print(f"✗ SPICE 对拍失败: {exc}", file=sys.stderr)
        return 3

    art = _xcheck_csv(payload, workdir)
    if payload.get("ac") and not args.no_png:
        ac = payload["ac"]
        art["png"] = simulate.plot_compare_png(
            ac["f_hz"], ac["analytic_db"], ac["spice_db"],
            str(workdir / "compare.png"),
            title=f"{args.topo}  analytic vs ngspice   R={result.get('R_human', '')}"
                  f"  C={result.get('C_human', '')}",
            fc_a=ac["fc_analytic_hz"], fc_s=ac["fc_spice_hz"])
    payload["artifacts"] = art
    if args.report:
        extras = {"spice": _xcheck_report_payload(payload),
                  "topology_meta": _topology_meta(args.topo)}
        if parts:
            extras["params"] = parts
        r = report.design_report(result, extras)
        jp, mp = report.write(r, str(outdir), args.report)
        payload["artifacts"].update({"report_json": jp, "report_md": mp})

    if args.json:
        _dump(payload)
        return 0 if payload["verdict"] == "match" else 2

    for w in result.get("warnings", []):
        print(f"  ⚠ {w}")
    _print_xcheck(payload)
    for name, path in art.items():
        print(f"  {name}: {path}")
    return 0 if payload["verdict"] == "match" else 2



    c = rec.conditions or {}
    keys = ("package", "dielectric", "voltage_rating", "color", "vr", "if",
            "impedance", "frequency")
    return " ".join(f"{k}={c[k]}" for k in keys if k in c)


def cmd_params(args: argparse.Namespace) -> int:
    table = ParamTable()
    if args.params_cmd == "list":
        recs = list(table.records.values())
        if args.kind:
            recs = [r for r in recs if r.kind == args.kind]
        if args.unknown:
            recs = [r for r in recs if not r.known]
        if args.json:
            _dump([r.to_dict() for r in recs])
            return 0
        print(f"{'LCSC':9} {'型号':24} {'值':12} {'容差':8} {'类型':10} 条件")
        for r in recs:
            print(f"{r.lcsc:9} {r.mpn:24} {str(r.value):12} "
                  f"{str(r.tolerance or 'unknown'):8} {r.kind:10} {_cond_text(r)}")
        print(f"\n共 {len(recs)} 条")
        return 0

    if args.params_cmd == "show":
        rec = table.require(args.lcsc)
        _dump({**rec.to_dict(), "path": str(table.path)})
        return 0

    if args.params_cmd == "audit":
        au = table.audit(args.threshold)
        if args.json:
            _dump(au)
            return 0 if au["ok"] else 1
        st = au["coverage"]
        print(f"参数表: {st['path']}")
        print(f"  条数 {st['count']}；已知容差 {st['known']} "
              f"({100*st['known_pct']:.1f}%)，硬阈值 {100*au['known_threshold']:.0f}%")
        print(f"  有容差语义 {st['tolerance_applicable']} 条，已知 "
              f"{st['applicable_known']} ({100*st['applicable_known_pct']:.1f}%)")
        print(f"  来源+日期 {st['with_source']}/{st['count']}；"
              f"手册页码 {st['with_datasheet_pages']}/{st['count']}")
        for kind, k in sorted(st["by_kind"].items()):
            print(f"  - {kind:10} {k['known']}/{k['count']}")
        print()
        if au["hard"]:
            print("✗ 必须修：")
            for x in au["hard"]:
                print("  - " + x)
        if au["warn"]:
            print("⚠ 已知缺口（显式列出，不静默通过）：")
            for x in au["warn"]:
                print("  - " + x)
        if au["ok"] and not au["warn"]:
            print("✅ 全部通过")
        elif au["ok"]:
            print("✅ 硬性门禁通过（有已知缺口，均已列出）")
        return 0 if au["ok"] else 1

    if args.params_cmd == "bias":
        rec = table.require(args.lcsc)
        ratio, status = rec.dc_bias_factor(args.voltage)
        if ratio is None:
            print(f"{rec.lcsc} {rec.mpn} @ {args.voltage:g}V: 不可评估（{status}）")
            print("  不把未知当 1.0；报告会标注“偏压降容未评估”")
            return 0
        print(f"{rec.lcsc} {rec.mpn} @ {args.voltage:g}V: "
              f"C/C0 = {ratio:.3f}（{status}）")
        return 0

    raise ParamError(f"未知 params 子命令: {args.params_cmd}")


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve
    serve(args.host, args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="eda-design",
                                description="原理图设计求解器 + 仿真（数值可审计）")
    p.add_argument("--version", action="version", version=f"eda-design {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="环境与数据体检").set_defaults(func=cmd_doctor)

    for name, help_text in (("solve", "给定指标反解元件值"),
                            ("simulate", "AC 扫频 + 容差包络 + Monte Carlo"),
                            ("xcheck", "解析法 vs ngspice 对拍（阶段 2）")):
        s = sub.add_parser(name, help=help_text)
        s.add_argument("--topo", required=True, choices=sorted(REGISTRY))
        s.add_argument("--json", action="store_true")
        s.add_argument("--out", default="out")
        s.add_argument("--report", default=None, help="写报告的前缀名")
        s.add_argument("--c-series", default="E12", choices=["E6", "E12", "E24", "E48", "E96"])
        s.add_argument("--r-series", default="E96", choices=["E6", "E12", "E24", "E48", "E96"])
        s.add_argument("--r-part", default=None,
                       help="绑定真实电阻料号（LCSC C 编号），值/容差都取自参数表")
        s.add_argument("--c-part", default=None,
                       help="绑定真实电容料号（LCSC C 编号），值/容差都取自参数表")
        # rc_lpf
        s.add_argument("--fc", help="目标截止频率，如 1k")
        s.add_argument("--rs", default="0", help="源阻抗，如 1k")
        s.add_argument("--rl", default="inf", help="负载阻抗，如 10k / inf")
        s.add_argument("--c-min", default="100p")
        s.add_argument("--c-max", default="10u")
        s.add_argument("--r-min", default="10")
        s.add_argument("--r-max", default="1M")
        # divider
        s.add_argument("--vin")
        s.add_argument("--vout")
        s.add_argument("--r-total")
        s.add_argument("--i-ma")
        if name == "simulate":
            s.add_argument("--fmin", default="10")
            s.add_argument("--fmax", default="1M")
            s.add_argument("--points", type=int, default=61)
            s.add_argument("--mc", type=int, default=200)
            s.add_argument("--tol-r", default=None,
                           help="覆盖电阻容差（默认从参数表取；未绑定器件时 1%%）")
            s.add_argument("--tol-c", default=None,
                           help="覆盖电容容差（默认从参数表取；未绑定器件时 10%%）")
            s.add_argument("--no-png", action="store_true")
        if name == "xcheck":
            s.add_argument("--fmin", default="10")
            s.add_argument("--fmax", default="1M")
            s.add_argument("--ppd", type=int, default=10,
                           help="AC 每十倍频点数（ngspice ac dec）")
            s.add_argument("--tol-pct", type=float, default=None,
                           help="对拍阈值（百分比，默认 5）")
            s.add_argument("--esl", default="0",
                           help="串联 ESL（如 10u），用于观察振铃/过冲；0 表示理想一阶")
            s.add_argument("--no-tran", action="store_true", help="跳过瞬态对拍")
            s.add_argument("--no-png", action="store_true")
        funcs = {"solve": cmd_solve, "simulate": cmd_simulate, "xcheck": cmd_xcheck}
        s.set_defaults(func=funcs[name])

    pr = sub.add_parser("params", help="参数表：列表/详情/审计/偏压")
    psub = pr.add_subparsers(dest="params_cmd", required=True)
    pl = psub.add_parser("list", help="列出料号")
    pl.add_argument("--kind", default=None)
    pl.add_argument("--unknown", action="store_true", help="只看容差未知的")
    pl.add_argument("--json", action="store_true")
    ps = psub.add_parser("show", help="单条详情 + 溯源")
    ps.add_argument("lcsc")
    pa = psub.add_parser("audit", help="覆盖率与缺口审计")
    pa.add_argument("--json", action="store_true")
    pa.add_argument("--threshold", type=float, default=0.80)
    pb = psub.add_parser("bias", help="按偏压查电容保持率")
    pb.add_argument("lcsc")
    pb.add_argument("--voltage", type=float, required=True)
    pr.set_defaults(func=cmd_params)

    sv = sub.add_parser("serve", help="本地 HTTP 服务")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)
    sv.set_defaults(func=cmd_serve)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "serve":
        return args.func(args)
    if args.cmd == "doctor":
        return args.func(args)
    try:
        return args.func(args)
    except ParamError as exc:
        print(f"✗ 参数表错误: {exc}", file=sys.stderr)
        return 2
    except UnitError as exc:
        print(f"✗ 参数错误: {exc}", file=sys.stderr)
        return 2
    except KeyError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
