"""从厂商官网取电容的 ESR(f) 曲线，写进参数表（维护流水线工具）。

为什么是"取"而不是"估"：
    三星器件页的 `var datasheetData` 里除了 DC bias，还有 `|Z|_R` 块：
    两条曲线（|Z| 与 R）各 300 点，x 轴是频率（MHz），y 轴单位 Ω。
    这就是厂商发布的**频域阻抗**数据，不是从图上目测的点。
    LDO 稳定性看的是 ESR 在环路频段的实际值，凭"MLCC 一般几毫欧"猜是不允许的
    （ADR-002/ADR-015 的同一条原则）。

做法（与 fetch_dc_bias 同一套核对，不另立标准）：
    1. 型号推导 + 规格表逐项核对（容量/容差/耐压/介质/封装）；
    2. 取 |Z|_R：要求恰好一组条件、恰好两条曲线；用"|Z| ≥ R 且低频容性主导"
       校验曲线语义（读反了或量纲错了会当场失败）；
    3. 与第二个官方页面逐点比对，不一致拒写；
    4. 记录条件（温度/直流偏压/交流电平）、来源 URL、页面 sha256、数据指纹、取数日期。

用法：
    python3 tools/fetch_esr.py                 # dry-run
    python3 tools/fetch_esr.py --apply         # 写入 params.json
    python3 tools/fetch_esr.py --only C15850 --apply
    python3 tools/fetch_esr.py --verify        # 只比对指纹（漂移检测）

退出码：0 成功；1 有料失败（不写半份）；2 参数/网络错误。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))
sys.path.insert(0, str(ROOT / "tools"))

import fetch_dc_bias as dcb  # noqa: E402  复用同一套抓取/身份核对

TABLE = ROOT / "data/params/params.json"

STATUS = "vendor_web_impedance_json"
METHOD = "vendor_web_impedance_json"

# 曲线覆盖 100 Hz–6 GHz；ESR 只在 LDO 环路频段有稳定性语义
ESR_BAND_HZ = (1e3, 1e7)


class FetchError(RuntimeError):
    pass


# ---------------------------------------------------------------- 取数

def _impedance_block(html: str) -> tuple[dict, list[tuple[float, float]], list[tuple[float, float]]]:
    """返回 (条件, |Z|点, R点)。x 轴单位 MHz，y 轴 Ω。"""
    data = dcb._datasheet_data(html)
    block = next((b for b in data if b.get("graphType") == "|Z|_R"), None)
    if not block:
        raise FetchError("页面里没有 |Z|_R 阻抗块")
    entries = block.get("selectPartsList") or []
    if len(entries) != 1:
        raise FetchError(f"|Z|_R 有 {len(entries)} 组条件，需人工确认取哪一组")
    entry = entries[0]
    charts = entry.get("chartList") or []
    if len(charts) != 2:
        raise FetchError(f"|Z|_R 的 chartList 有 {len(charts)} 条曲线（应为 |Z| 与 R 两条）")
    z = [(float(p["x"]), float(p["y"])) for p in charts[0]["data"]]
    r = [(float(p["x"]), float(p["y"])) for p in charts[1]["data"]]
    if len(z) != len(r):
        raise FetchError(f"|Z| 与 R 点数不同（{len(z)} vs {len(r)}）")
    cond = {
        "temperature_c": float(entry.get("degC")),
        "dc_bias_v": float(entry.get("vdc", 0.0)),
        "ac_level_vrms": float(entry.get("adc", 0.0)),
        "parts_name": entry.get("partsName"),
    }
    return cond, z, r


def _assert_axis(z: list[tuple[float, float]], r: list[tuple[float, float]],
                 rec: dict) -> None:
    """曲线语义自检：|Z| ≥ R（三角不等式），低频 |Z| 由容性主导，R 为正。

    如果两条曲线读反、或 y 轴拿错（ΔC% 当 Ω），这三条会当场失败——
    比"看起来像一条曲线"可靠。
    """
    name = rec["lcsc"]
    if len(z) < 50:
        raise FetchError(f"{name}: 阻抗曲线点太少（{len(z)}）")
    if any(x <= 0 for x, _ in z) or any(x <= 0 for x, _ in r):
        raise FetchError(f"{name}: 频率出现非正值")
    if any(b[0] <= a[0] for a, b in zip(z, z[1:])):
        raise FetchError(f"{name}: 频率不是严格递增")
    for (f, zz), (_, rr) in zip(z, r):
        if rr <= 0 or zz <= 0:
            raise FetchError(f"{name}: @{f:g}MHz 出现非正阻抗（|Z|={zz}, R={rr}）")
        if zz < rr * (1 - 1e-9):
            raise FetchError(f"{name}: @{f:g}MHz |Z|={zz} < R={rr}，两条曲线可能读反")
    # 低频端容抗应远大于 ESR（10µF/100Hz → 159Ω，100pF/100MHz → 15.9Ω）
    f0, z0 = z[0]
    r0 = r[0][1]
    if z0 < 3 * r0:
        raise FetchError(f"{name}: 首点 {f0:g}MHz 的 |Z|={z0:.3g} 未显著大于 R={r0:.3g}，"
                         "疑似取错曲线或量纲")


def _to_hz(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    return [(x * 1e6, y) for x, y in points]


def _sanity_esr(points: list[tuple[float, float]], rec: dict) -> None:
    """ESR 量级自检：MLCC 的 ESR 从低频的介质损耗（可达数十 kΩ）到高频的 mΩ 级。

    小容值电容的曲线从 100 MHz 起（可用频段不同），所以不能拿固定频段量级判断；
    这里只挡"量纲错/读到了别的列"这类明显错误。
    """
    name = rec["lcsc"]
    lo = min(y for _, y in points)
    hi = max(y for _, y in points)
    if not (1e-6 <= lo <= 1e4) or not (1e-5 <= hi <= 1e6):
        raise FetchError(f"{name}: ESR 量级异常（{lo:.3g}–{hi:.3g} Ω），疑似量纲错误")
    if hi < 2 * lo:
        raise FetchError(f"{name}: ESR 曲线动态范围只有 {hi/lo:.2f}×，疑似不是 R 曲线")


def esr_sha256(points: list[tuple[float, float]]) -> str:
    canon = json.dumps([[round(f, 3), round(r, 9)] for f, r in points],
                       separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def _round_curve(points: list[tuple[float, float]]) -> list[list[float]]:
    """频率保留 6 位有效数字、ESR 保留 9 位小数：远细于任何后级判定。"""
    return [[float(f"{f:.6g}"), round(r, 9)] for f, r in points]


def build(rec: dict, cross_check: bool = True) -> dict:
    pn = dcb.query_part_number(rec)
    raw = dcb.get(dcb.WEBLIB.format(pn=pn))
    html = raw.decode("utf-8", "replace")
    cells = dcb._spec_cells(html)
    cond, z, r = _impedance_block(html)
    dcb.assert_identity(rec, cells, cond)
    _assert_axis(z, r, rec)
    pts = _to_hz(r)
    _sanity_esr(pts, rec)

    cross_ok = None
    if cross_check:
        alt = dcb.get(dcb.PRODUCT.format(pn=pn)).decode("utf-8", "replace")
        _, z2, r2 = _impedance_block(alt)
        if _round_curve(_to_hz(r)) != _round_curve(_to_hz(r2)):
            raise FetchError(f"{rec['lcsc']}: 两个官方页面 ESR 曲线不一致，拒写")
        cross_ok = dcb.PRODUCT.format(pn=pn)

    curve = _round_curve(pts)
    meta = {
        "method": METHOD,
        "axis": "impedance_r_ohm_vs_frequency_hz",
        "conditions": {
            "temperature_c": cond["temperature_c"],
            "dc_bias_v": cond["dc_bias_v"],
            "ac_level_vrms": cond["ac_level_vrms"],
        },
        "source_url": dcb.WEBLIB.format(pn=pn),
        "cross_checked_url": cross_ok,
        "part_number_queried": pn,
        "points": len(curve),
        "frequency_range_hz": [curve[0][0], curve[-1][0]],
        "curve_sha256": esr_sha256(pts),
        "sha256_html": hashlib.sha256(raw).hexdigest(),
        "fetched_at": time.strftime("%Y-%m-%d"),
        "extractor": "tools/fetch_esr.py",
        "note": ("|Z|_R 块里的 R 曲线（chartList[1]），x 轴由 MHz 换算为 Hz；"
                 "曲线是 25℃、0V 直流偏压、0A 交流条件下的典型值"),
    }
    return {"esr": curve, "esr_status": STATUS, "esr_meta": meta, "_cond": cond}


# ---------------------------------------------------------------- 查询/写表

def esr_at(curve: list[list[float]], f_hz: float) -> float | None:
    """对数-对数插值；超出曲线范围返回 None（不默认外推）。"""
    if not curve:
        return None
    if f_hz < curve[0][0] or f_hz > curve[-1][0]:
        return None
    for (f0, r0), (f1, r1) in zip(curve, curve[1:]):
        if f0 <= f_hz <= f1:
            if f1 == f0:
                return r0
            t = (math.log(f_hz) - math.log(f0)) / (math.log(f1) - math.log(f0))
            return math.exp(math.log(r0) + (math.log(r1) - math.log(r0)) * t)
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="取厂商 ESR(f) 曲线并写入参数表")
    ap.add_argument("--apply", action="store_true", help="写入 params.json（默认只打印）")
    ap.add_argument("--only", nargs="*", metavar="LCSC", help="只处理这些料号")
    ap.add_argument("--refresh", action="store_true", help="已有曲线的也重新取")
    ap.add_argument("--no-cross-check", action="store_true", help="跳过第二官方页面比对")
    ap.add_argument("--verify", action="store_true",
                    help="只核对：重取曲线并与表里的 curve_sha256 比对，不写")
    ap.add_argument("--table", default=str(TABLE))
    args = ap.parse_args(argv)

    path = Path(args.table)
    table = json.loads(path.read_text(encoding="utf-8"))
    parts = table["parts"]
    wanted = [p for p in parts if p.get("kind") == "capacitor"]
    if args.only:
        wanted = [p for p in wanted if p["lcsc"] in set(args.only)]
        missing = set(args.only) - {p["lcsc"] for p in wanted}
        if missing:
            print(f"✗ 参数表里没有这些电容: {', '.join(sorted(missing))}", file=sys.stderr)
            return 2
    if args.verify:
        wanted = [p for p in wanted if p.get("esr")]
        return verify(wanted, args)
    if not args.refresh:
        wanted = [p for p in wanted if not p.get("esr")]
    if not wanted:
        print("没有需要取 ESR 的电容（加 --refresh 可重取）")
        return 0

    print(f"待取 {len(wanted)} 只：{', '.join(p['lcsc'] for p in wanted)}")
    skipped: list[tuple[str, str]] = []
    failed: list[str] = []
    for part in wanted:
        if not part["mpn"].startswith(dcb.SUPPORTED_MPN_PREFIX):
            skipped.append((part["lcsc"], f"{part['mpn']} 无厂商结构化阻抗源"))
            print(f"  – {part['lcsc']:8} {part['mpn']:18} 跳过：非三星 MLCC，本工具无数据源")
            continue
        tag = f"{part['lcsc']:8} {part['mpn']:18}"
        try:
            got = build(part, cross_check=not args.no_cross_check)
        except (FetchError, dcb.FetchError) as exc:
            failed.append(part["lcsc"])
            print(f"  ✗ {tag} {exc}")
            continue
        curve, meta = got["esr"], got["esr_meta"]
        e100k = esr_at(curve, 1e5)
        e1m = esr_at(curve, 1e6)
        print(f"  ✓ {tag} {meta['points']:3d} 点 {meta['frequency_range_hz'][0]:.3g}–"
              f"{meta['frequency_range_hz'][1]:.3g}Hz | "
              f"100kHz {_fmt_ohm(e100k)}  1MHz {_fmt_ohm(e1m)}"
              f"{' (双源一致)' if meta['cross_checked_url'] else ''}")
        part["esr"] = got["esr"]
        part["esr_status"] = got["esr_status"]
        part["esr_meta"] = got["esr_meta"]
        part.setdefault("datasheet", {})["esr"] = meta["source_url"]
        note = "；ESR 曲线取自三星器件页 |Z|_R 数据（见 esr_meta）"
        src = part.get("source") or ""
        if "ESR 曲线取自" not in src:
            part["source"] = src + note

    if skipped:
        print(f"\n– 跳过 {len(skipped)} 只（仍记为缺口，不编数据）："
              + "、".join(f"{lc}({why})" for lc, why in skipped))
    if failed:
        print(f"\n✗ {len(failed)} 只取数失败，未写入：{', '.join(failed)}")
        print("  （不写半份数据：要么全成功，要么参数表保持原样）")
        return 1

    text = dcb.dump_table(table)
    if args.apply:
        path.write_text(text, encoding="utf-8")
        print(f"\n✅ 已写入 {path}（{len(text)} 字节）")
    else:
        print("\n（dry-run：未写入。加 --apply 落盘）")
        print(f"  预计文件大小 {len(text)} 字节")
    return 0


def verify(parts: list[dict], args: argparse.Namespace) -> int:
    print(f"核对 {len(parts)} 只电容的 ESR 曲线指纹（curve_sha256）")
    drift = []
    for part in parts:
        tag = f"{part['lcsc']:8} {part['mpn']:18}"
        want = (part.get("esr_meta") or {}).get("curve_sha256")
        if not want:
            drift.append(part["lcsc"])
            print(f"  ✗ {tag} 表里没有 ESR curve_sha256")
            continue
        try:
            got = build(part, cross_check=not args.no_cross_check)
        except (FetchError, dcb.FetchError) as exc:
            drift.append(part["lcsc"])
            print(f"  ✗ {tag} {exc}")
            continue
        now = got["esr_meta"]["curve_sha256"]
        if now == want:
            print(f"  ✓ {tag} 一致 {now[:12]}…")
        else:
            drift.append(part["lcsc"])
            print(f"  ✗ {tag} 漂移：表 {want[:12]}… vs 厂商 {now[:12]}…")
    if drift:
        print(f"\n✗ {len(drift)} 只漂移/取不到：{', '.join(drift)}")
        print("  确认厂商改数后跑 --refresh --apply 更新。")
        return 1
    print("\n✅ 全部一致")
    return 0


def _fmt_ohm(v: float | None) -> str:
    if v is None:
        return "—"
    if v >= 1:
        return f"{v:.4g} Ω"
    if v >= 1e-3:
        return f"{v*1e3:.4g} mΩ"
    return f"{v*1e6:.4g} µΩ"


if __name__ == "__main__":
    sys.exit(main())
