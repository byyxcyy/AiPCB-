"""从厂商官网取电容的 DC bias 曲线，写进参数表（维护流水线工具）。

为什么是"取"而不是"描"：
    三星的器件页面把绘制曲线用的**原始数值点**以 JSON 嵌在页面里
    （`var datasheetData = [...]`，`graphType: "DCBias"`，`asixYOption: "DeltaC"`）。
    取这份数值，等于拿厂商发布的数据；从图上目测几个点再写成数据，
    是用估计冒充测量（ADR-002 明令禁止）。本工具只做前一种。

做法：
    1. 按参数表里的 MPN 推导厂方检索型号（型号末位是包装代码，厂方网页按基本型号索引）；
    2. 解析页面里的规格表，与参数表逐项核对（容量/容差/耐压/介质/封装）——
       对不上就拒绝写入，避免把曲线挂到错的料上；
    3. 取 DCBias 曲线的 ΔC% 点，转成 [[V, C/C0], ...]；
    4. 与第二个官方页面（product.samsungsem.com）逐点比对，不一致就拒绝；
    5. 记录来源 URL、页面 sha256、测量条件、取数日期。缺任何一项都不算可追溯。

用法：
    python3 tools/fetch_dc_bias.py                      # 只体检 + 打印，不写
    python3 tools/fetch_dc_bias.py --apply              # 写入 params.json
    python3 tools/fetch_dc_bias.py --only C19702 --apply
    python3 tools/fetch_dc_bias.py --refresh --apply    # 已有曲线的也重取

退出码：0 全部成功；1 有料失败（不会写半份数据）；2 参数/网络错误。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))

from tracelab import units  # noqa: E402

TABLE = ROOT / "data/params/params.json"

WEBLIB = "https://weblib.samsungsem.com/mlcc/mlcc-ec-data-sheet.do?partNumber={pn}"
PRODUCT = "https://product.samsungsem.com/cn/mlcc/{pn}.do"
UA = "Mozilla/5.0 (trace params maintenance; +tools/fetch_dc_bias.py)"

# 目前只有三星官网提供按型号的 DC bias 数值（结构化 JSON）
SUPPORTED_MPN_PREFIX = ("CL",)

STATUS = "vendor_datasheet_curve"
METHOD = "vendor_web_datasheet_json"


class FetchError(RuntimeError):
    pass


# ---------------------------------------------------------------- 抓取

def get(url: str, retries: int = 3, timeout: int = 40) -> bytes:
    last: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    raise FetchError(f"HTTP {resp.status} {url}")
                return resp.read()
        except (urllib.error.URLError, TimeoutError, FetchError) as exc:
            last = exc
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
    raise FetchError(f"取不到 {url}: {last}")


# ---------------------------------------------------------------- 解析

def _datasheet_data(html: str) -> list:
    """取出页面里 `var datasheetData = [ ... ];` 的数组（括号配平，不在引号内计数）。"""
    m = re.search(r"var\s+datasheetData\s*=\s*", html)
    if not m:
        raise FetchError("页面里没有 datasheetData（不是器件页？）")
    i = m.end()
    depth = 0
    in_str = False
    esc = False
    for k in range(i, len(html)):
        c = html[k]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return json.loads(html[i:k + 1])
    raise FetchError("datasheetData 数组没有闭合")


def _spec_cells(html: str) -> list[str]:
    """规格表一行：容量/容差/耐压/介质/封装/长/宽/厚。"""
    m = re.search(r'<th scope="row">Value</th>(.*?)</tr>', html, re.S)
    if not m:
        raise FetchError("页面里没有规格表（Value 行）")
    raw = re.findall(r"<td>(.*?)</td>", m.group(1), re.S)
    out = []
    for cell in raw:
        text = re.sub(r"<br\s*/?>", " ", cell)
        text = re.sub(r"<[^>]+>", "", text)
        text = text.replace("&plusmn;", "±").replace("&nbsp;", " ").strip()
        out.append(re.sub(r"\s+", " ", text))
    return out


def _dcbias(html: str) -> tuple[dict, list[tuple[float, float]]]:
    """返回 (条件字典, [(V, ΔC%)...])。"""
    data = _datasheet_data(html)
    block = next((b for b in data if b.get("graphType") == "DCBias"), None)
    if not block:
        raise FetchError("页面里没有 DCBias 曲线")
    entries = block.get("selectPartsList") or []
    if len(entries) != 1:
        # 多条意味着同一型号有多个测试条件；不猜，要求人工确认
        raise FetchError(f"DCBias 有 {len(entries)} 组条件，需人工确认取哪一组")
    entry = entries[0]
    charts = [c for c in entry.get("chartList") or [] if c.get("asixYOption") == "DeltaC"]
    if len(charts) != 1:
        raise FetchError(f"DCBias chartList 里 DeltaC 曲线有 {len(charts)} 条，需人工确认")
    pts = [(float(p["x"]), float(p["y"])) for p in charts[0]["data"]]
    cond = {
        "temperature_c": float(entry.get("degC")),
        "frequency_hz": float(entry.get("dsDcFre")),
        "ac_level_vrms": float(entry.get("dsDcSign")),
        "parts_name": entry.get("partsName"),
        "dc_offset_v": float(entry.get("vdc", 0.0)),
    }
    return cond, pts


# ---------------------------------------------------------------- 核对

def query_part_number(rec: dict) -> str:
    """订货号 → 厂方网页检索用型号。

    三星订货号 15 位，末位是包装代码（C/E/D…）；网页按前 14 位（基本型号）索引。
    只对 15 位、且去掉末位后仍以原型号开头的做裁剪，其余原样试。
    """
    mpn = rec["mpn"]
    return mpn[:14] if len(mpn) == 15 else mpn


def _value(text: str, what: str) -> float:
    """'100.0nF' / '1kΩ' → 基本单位数值；解析失败按取数失败处理。"""
    stripped = re.sub(r"\s*(ohms?|Ω|F|H|Hz|f|h)\s*$", "", str(text), flags=re.I)
    try:
        return units.parse(stripped)
    except units.UnitError as exc:
        raise FetchError(f"{what} 无法解析: {text!r}（{exc}）") from exc


def assert_identity(rec: dict, cells: list[str], cond: dict) -> None:
    """页面上的规格必须与参数表逐项一致，否则拒绝写曲线。"""
    if len(cells) < 5:
        raise FetchError(f"{rec['lcsc']}: 规格表列数不足 {len(cells)}")
    want_value = _value(rec["value"], f"{rec['lcsc']} 表内值")
    got_value = _value(cells[0], f"{rec['lcsc']} 页面容量")
    if abs(got_value - want_value) > 0.005 * max(want_value, 1e-30):
        raise FetchError(f"{rec['lcsc']}: 容量不符（表 {rec['value']} vs 页 {cells[0]}）")
    if rec.get("tolerance") and cells[1] != rec["tolerance"]:
        raise FetchError(f"{rec['lcsc']}: 容差不符（表 {rec['tolerance']} vs 页 {cells[1]}）")
    conds = rec.get("conditions") or {}
    rated_text = str(conds.get("voltage_rating", "")).rstrip("Vv ")
    if rated_text and cells[2]:
        got_v = float(re.match(r"([0-9.]+)", cells[2]).group(1))
        if abs(got_v - float(rated_text)) > 1e-9:
            raise FetchError(f"{rec['lcsc']}: 耐压不符（表 {rated_text}V vs 页 {cells[2]}）")
    if conds.get("dielectric") and cells[3] != conds["dielectric"]:
        raise FetchError(f"{rec['lcsc']}: 介质不符（表 {conds['dielectric']} vs 页 {cells[3]}）")
    pkg = conds.get("package")
    if pkg and not cells[4].startswith(str(pkg)):
        raise FetchError(f"{rec['lcsc']}: 封装不符（表 {pkg} vs 页 {cells[4]}）")
    if cond.get("parts_name") and cond["parts_name"] != rec["mpn"]:
        # 允许"基本型号"（少一位包装代码），但不允许张冠李戴
        if not rec["mpn"].startswith(str(cond["parts_name"])):
            raise FetchError(f"{rec['lcsc']}: 页面型号 {cond['parts_name']} 与 {rec['mpn']} 不对应")


def normalize_curve(points: list[tuple[float, float]], rec: dict) -> list[tuple[float, float]]:
    """厂商数组里有少量局部乱序点（如 3.9V 后跟 3.7V）。按电压排序，不插值、不改值。

    乱序只允许是"局部抖动"，若大面积乱序说明取错了 x 轴语义，必须失败而不是硬排。
    """
    inversions = sum(1 for a, b in zip(points, points[1:]) if b[0] < a[0])
    limit = max(3, len(points) // 20)
    if inversions > limit:
        raise FetchError(f"{rec['lcsc']}: {inversions} 处电压倒序（上限 {limit}），疑似取错曲线")
    pts = sorted(points, key=lambda p: p[0])
    xs = [x for x, _ in pts]
    if len(set(xs)) != len(xs):
        raise FetchError(f"{rec['lcsc']}: 排序后仍有重复电压点，需人工确认")
    if inversions:
        print(f"       ↳ {rec['lcsc']}: 厂商数组有 {inversions} 处局部乱序，已按电压排序")
    return pts


def assert_curve(points: list[tuple[float, float]], rec: dict) -> None:
    if len(points) < 5:
        raise FetchError(f"{rec['lcsc']}: 曲线点太少（{len(points)}）")
    xs = [x for x, _ in points]
    if abs(xs[0]) > 1e-9:
        raise FetchError(f"{rec['lcsc']}: 曲线不从 0V 起（{xs[0]}V）")
    if any(b <= a for a, b in zip(xs, xs[1:])):
        raise FetchError(f"{rec['lcsc']}: 曲线电压不是严格递增")
    ys = [y for _, y in points]
    if any(not -100.0 < y <= 5.0 for y in ys):
        raise FetchError(f"{rec['lcsc']}: ΔC 超出 (-100%, 5%]")
    if any(b > a + 0.5 for a, b in zip(ys, ys[1:])):
        raise FetchError(f"{rec['lcsc']}: ΔC 不单调（偏压升高反而回升）")


# ---------------------------------------------------------------- 组装

def to_ratio(points: list[tuple[float, float]]) -> list[list[float]]:
    """ΔC% → C/C0，并压到 6 位小数（1e-6 远小于任何容差分辨率）。"""
    out = []
    for v, dc in points:
        r = 1.0 + dc / 100.0
        if not 0.0 < r <= 1.05:
            raise FetchError(f"保持率异常: {v}V → {r}")
        out.append([round(v, 6), round(r, 6)])
    return out


def curve_sha256(pts: list[tuple[float, float]]) -> str:
    """曲线内容的指纹：只由数值点决定，页面外观变了它也不变。

    页面 HTML 的 sha256 每次抓取都可能不同（脚本版本/会话令牌），
    拿它做"数据有没有漂移"的判断会天天报警；这里钉住的是数据本身。
    """
    canon = json.dumps([[round(v, 9), round(y, 9)] for v, y in pts],
                       separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def build(rec: dict, cross_check: bool = True) -> dict:
    pn = query_part_number(rec)
    raw = get(WEBLIB.format(pn=pn))
    html = raw.decode("utf-8", "replace")
    cells = _spec_cells(html)
    cond, pts = _dcbias(html)
    assert_identity(rec, cells, cond)
    pts = normalize_curve(pts, rec)
    assert_curve(pts, rec)

    cross_ok = None
    if cross_check:
        alt = get(PRODUCT.format(pn=pn)).decode("utf-8", "replace")
        _, pts2 = _dcbias(alt)
        if [round(v, 9) for v, _ in pts] != [round(v, 9) for v, _ in pts2] or \
           [round(y, 9) for _, y in pts] != [round(y, 9) for _, y in pts2]:
            raise FetchError(f"{rec['lcsc']}: 两个官方页面曲线不一致，拒写")
        cross_ok = PRODUCT.format(pn=pn)

    meta = {
        "method": METHOD,
        "axis": "delta_c_percent",
        "conditions": {
            "temperature_c": cond["temperature_c"],
            "frequency_hz": cond["frequency_hz"],
            "ac_level_vrms": cond["ac_level_vrms"],
        },
        "source_url": WEBLIB.format(pn=pn),
        "cross_checked_url": cross_ok,
        "part_number_queried": pn,
        "part_number_note": (f"订货号 {rec['mpn']} 末位为包装代码；厂方网页按基本型号 {pn} 索引"
                             if pn != rec["mpn"] else "型号与厂方网页一致"),
        "points": len(pts),
        "voltage_range_v": [round(pts[0][0], 6), round(pts[-1][0], 6)],
        "curve_sha256": curve_sha256(pts),
        "sha256_html": hashlib.sha256(raw).hexdigest(),
        "fetched_at": time.strftime("%Y-%m-%d"),
        "extractor": "tools/fetch_dc_bias.py",
    }
    return {
        "dc_bias": to_ratio(pts),
        "dc_bias_status": STATUS,
        "dc_bias_meta": meta,
        "_cond": cond,
    }


# ---------------------------------------------------------------- 写表

def dump_table(table: dict) -> str:
    """序列化成与现有文件一致（indent=2）；dc_bias 压成一行，便于 diff 与阅读。"""
    sentinels: dict[str, str] = {}
    copy = json.loads(json.dumps(table))
    for part in copy.get("parts", []):
        for field, tag in (("dc_bias", "DCBIAS"), ("esr", "ESR")):
            curve = part.get(field)
            if isinstance(curve, list) and curve:
                key = f"__{tag}_{part['lcsc']}__"
                sentinels[json.dumps(key)] = json.dumps(curve, ensure_ascii=False,
                                                        separators=(",", ":"))
                part[field] = key
    text = json.dumps(copy, indent=2, ensure_ascii=False)
    for quoted, compact in sentinels.items():
        text = text.replace(quoted, compact)
    return text + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="取厂商 DC bias 曲线并写入参数表")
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
        wanted = [p for p in wanted if p.get("dc_bias")]
        return verify(wanted, args)

    if not args.refresh:
        wanted = [p for p in wanted if not p.get("dc_bias")]

    if not wanted:
        print("没有需要取曲线的电容（加 --refresh 可重取）")
        return 0

    print(f"待取 {len(wanted)} 只：{', '.join(p['lcsc'] for p in wanted)}")
    skipped: list[tuple[str, str]] = []
    failed = []
    for part in wanted:
        if not part["mpn"].startswith(SUPPORTED_MPN_PREFIX):
            skipped.append((part["lcsc"], f"{part['mpn']} 无厂商结构化曲线源"))
            print(f"  – {part['lcsc']:8} {part['mpn']:18} 跳过：非三星 MLCC，本工具无数据源")
            continue
        tag = f"{part['lcsc']:8} {part['mpn']:18}"
        try:
            got = build(part, cross_check=not args.no_cross_check)
        except FetchError as exc:
            failed.append(part["lcsc"])
            print(f"  ✗ {tag} {exc}")
            continue
        meta, cond = got["dc_bias_meta"], got["_cond"]
        r3 = _ratio_at(got["dc_bias"], 3.3)
        r5 = _ratio_at(got["dc_bias"], 5.0)
        rv = got["dc_bias"][-1][1]
        print(f"  ✓ {tag} {meta['points']:3d} 点 {meta['voltage_range_v'][0]:g}–"
              f"{meta['voltage_range_v'][1]:g}V "
              f"@{cond['temperature_c']:g}℃ {cond['frequency_hz']:g}Hz "
              f"{cond['ac_level_vrms']:g}Vrms | "
              f"3.3V→{_pct(r3)} 5V→{_pct(r5)} 额定→{_pct(rv)}"
              f"{' (双源一致)' if meta['cross_checked_url'] else ''}")
        part["dc_bias"] = got["dc_bias"]
        part["dc_bias_status"] = got["dc_bias_status"]
        part["dc_bias_meta"] = got["dc_bias_meta"]
        part.setdefault("datasheet", {})["weblib"] = meta["source_url"]
        note = "；偏压曲线取自三星器件页 DCBias 数据（weblib，见 dc_bias_meta）"
        src = part.get("source") or ""
        if "偏压曲线取自" not in src:
            part["source"] = src + note

    if skipped:
        print(f"\n– 跳过 {len(skipped)} 只（仍记为缺口，不编数据）："
              + "、".join(f"{lc}({why})" for lc, why in skipped))

    if failed:
        print(f"\n✗ {len(failed)} 只取数失败，未写入：{', '.join(failed)}")
        print("  （不写半份数据：要么全成功，要么参数表保持原样）")
        return 1

    text = dump_table(table)
    if args.apply:
        path.write_text(text, encoding="utf-8")
        print(f"\n✅ 已写入 {path}（{len(text)} 字节）")
    else:
        print("\n（dry-run：未写入。加 --apply 落盘）")
        print(f"  预计文件大小 {len(text)} 字节")
    return 0


def verify(parts: list[dict], args: argparse.Namespace) -> int:
    """表里的曲线与厂商现值是否仍一致（数据漂移检测）。"""
    print(f"核对 {len(parts)} 只电容的曲线指纹（curve_sha256）")
    drift = []
    for part in parts:
        tag = f"{part['lcsc']:8} {part['mpn']:18}"
        want = (part.get("dc_bias_meta") or {}).get("curve_sha256")
        if not want:
            drift.append(part["lcsc"])
            print(f"  ✗ {tag} 表里没有 curve_sha256（旧格式，需 --refresh 重取）")
            continue
        try:
            got = build(part, cross_check=not args.no_cross_check)
        except FetchError as exc:
            drift.append(part["lcsc"])
            print(f"  ✗ {tag} {exc}")
            continue
        now = got["dc_bias_meta"]["curve_sha256"]
        if now == want:
            print(f"  ✓ {tag} 一致 {now[:12]}…")
        else:
            drift.append(part["lcsc"])
            print(f"  ✗ {tag} 漂移：表 {want[:12]}… vs 厂商 {now[:12]}…")
    if drift:
        print(f"\n✗ {len(drift)} 只漂移/取不到：{', '.join(drift)}")
        print("  厂商改了数据时这是信号而不是故障：确认后跑 --refresh --apply 更新。")
        return 1
    print("\n✅ 全部一致")
    return 0


def _ratio_at(curve: list[list[float]], v: float) -> float | None:
    for (v0, r0), (v1, r1) in zip(curve, curve[1:]):
        if v0 <= v <= v1:
            return r0 + (r1 - r0) * (v - v0) / (v1 - v0)
    return curve[-1][1] if v > curve[-1][0] else curve[0][1]


def _pct(r: float | None) -> str:
    return "  —  " if r is None else f"{100*r:5.1f}%"


if __name__ == "__main__":
    sys.exit(main())
