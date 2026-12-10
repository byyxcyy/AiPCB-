#!/usr/bin/env python3
"""从 EasyEDA 库里只读导出符号引脚表，并可与芯片库条目对指纹（ADR-031）。

用法：

    python3 tools/symbol_pins.py --lcsc C2867572            # 人读的引脚表
    python3 tools/symbol_pins.py --lcsc C2867572 --json     # 机读（喂 ldos.json）
    python3 tools/symbol_pins.py --lcsc C2867572 --verify   # 与 data/chips/ldos.json 比对

为什么要这个工具：LDO 符号脚数不固定（7 脚 / 4 脚），漏一个 EP 在画布上不会报错，
只会在对账里变成 `floatingPins=1`。引脚表必须是工具产物，不是手抄的。

实现要点：

1. `lib by-lcsc` 给 deviceUuid，`lib device get` 给 association.symbolUuid——
   **不要用画布上 `sch list` 的 symbol.uuid**：那是工程内副本，没有源文件，
   `lib symbol export-source` 会报 "Official symbol file is missing"。
2. `lib symbol export-source` 产 `.elibz2`（zip）→ `.elibu`（行式 JSON）→ PIN/ATTR。
3. 指纹只由「引脚号 + 引脚名」决定；导出字节每次都会变（client/updateTime 随机），
   只能当快照。`--verify` 比的是指纹，不是 zip 的 sha256。

退出码：0 一致/成功；2 指纹或脚号漂移；3 工具不可用/导出失败（不当作通过）。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))

from tracelab.chips import LDO_PATH  # noqa: E402
from tracelab.symbols import (  # noqa: E402
    SymbolError, compare_with_record, pin_table_fingerprint, read_archive,
)


class ToolError(RuntimeError):
    """外部工具不可用或返回了不可解析的结果。"""


def _easyeda() -> str:
    candidates = [os.environ.get("EASYEDA_BIN", ""), shutil.which("easyeda") or "",
                  str(Path.home() / ".local" / "bin" / "easyeda")]
    for cand in candidates:
        if cand and Path(cand).exists():
            return cand
    raise ToolError("找不到 easyeda CLI（设 EASYEDA_BIN 或把 ~/.local/bin 放进 PATH）")


def _run_json(args: list[str]) -> dict:
    """跑一条 easyeda 命令并取第一段 JSON。

    daemon 的 health 等命令会在 JSON 后面再打印人读的 `✓` 行，直接
    json.loads 会炸（v0.4 踩过），所以用 raw_decode 只吃第一个对象。
    """
    exe = _easyeda()
    try:
        proc = subprocess.run([exe, *args], capture_output=True, text=True,
                              timeout=180)
    except subprocess.TimeoutExpired as exc:
        raise ToolError(f"easyeda {' '.join(args)} 超时") from exc
    out = proc.stdout or ""
    if proc.returncode != 0:
        detail = (proc.stderr or out).strip().splitlines()
        raise ToolError(
            f"easyeda {' '.join(args)} 失败（退出码 {proc.returncode}）："
            f"{detail[-1] if detail else '无输出'}")
    start = out.find("{")
    if start < 0:
        raise ToolError(f"easyeda {' '.join(args)} 没有返回 JSON：{out.strip()[:200]}")
    try:
        data = json.JSONDecoder().raw_decode(out[start:])[0]
    except json.JSONDecodeError as exc:
        raise ToolError(f"easyeda {' '.join(args)} 的 JSON 解析失败") from exc
    if not isinstance(data, dict) or data.get("ok") is False:
        raise ToolError(f"easyeda {' '.join(args)} 返回 ok:false：{json.dumps(data)[:300]}")
    return data


def fetch(lcsc: str) -> dict:
    """LCSC → 库身份 → symbolUuid → 导出 → 引脚表。任一步失败即报错。"""
    lcsc = lcsc.strip().upper()
    lib = _run_json(["lib", "by-lcsc", "--lcsc", lcsc])
    comps = (lib.get("result") or {}).get("components") or []
    if not comps:
        raise ToolError(f"库里没有 {lcsc}")
    comp = comps[0]
    library_uuid = str(comp.get("libraryUuid") or "")
    device_uuid = str(comp.get("uuid") or "")
    if not library_uuid or not device_uuid:
        raise ToolError(f"{lcsc} 的库记录缺 libraryUuid/deviceUuid")

    dev = _run_json(["lib", "device", "get", "--uuid", device_uuid])
    device = (dev.get("result") or {}).get("device") or {}
    symbol_uuid = str((device.get("association") or {}).get("symbolUuid") or "")
    if not symbol_uuid:
        raise ToolError(
            f"{lcsc} 的 device 记录没有 association.symbolUuid："
            "symbolName 为空是字段缺失，但 symbolUuid 应当存在（ADR-031）")

    with tempfile.TemporaryDirectory(prefix="symbol-pins-") as tmp:
        out = Path(tmp) / "symbol.elibz2"
        _run_json(["lib", "symbol", "export-source", "--uuid", symbol_uuid,
                   "--library", library_uuid, "--out", str(out)])
        parsed = read_archive(out)

    return {
        "lcsc": lcsc,
        "mpn": str(comp.get("manufacturerId") or comp.get("name") or ""),
        "name": str(comp.get("name") or ""),
        "package": str(comp.get("package") or ""),
        "libraryUuid": library_uuid,
        "deviceUuid": device_uuid,
        "symbolUuid": symbol_uuid,
        "pinCount": len(parsed["pins"]),
        "pins": parsed["pins"],
        "title": parsed.get("title") or "",
        "pinFingerprint": pin_table_fingerprint(parsed["pins"]),
        "sourceSha256": parsed.get("sourceSha256") or "",
    }


def _load_ldos(path: Path) -> list[dict]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return list(raw.get("chips") or [])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="只读导出符号引脚表（ADR-031）")
    ap.add_argument("--lcsc", required=True, help="嘉立创编号，如 C2867572")
    ap.add_argument("--json", action="store_true", help="输出机读 JSON")
    ap.add_argument("--verify", action="store_true",
                    help="与芯片库条目比对 symbolUuid / 脚数 / 脚号 / 名字 / 指纹")
    ap.add_argument("--ldos", default=str(LDO_PATH), help="芯片库路径（默认 data/chips/ldos.json）")
    args = ap.parse_args(argv)

    try:
        data = fetch(args.lcsc)
    except (ToolError, SymbolError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 3

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        pins = " / ".join(f"{p['number']} {p['name']}" for p in data["pins"])
        pkg = f"（{data['package']}）" if data["package"] else ""
        print(f"{data['lcsc']} {data['mpn']}{pkg}")
        print(f"  symbolUuid {data['symbolUuid']}（库符号；画布上的 symbol.uuid 是工程内副本，不能拿来比）")
        print(f"  {data['pinCount']} 脚：{pins}")
        print(f"  引脚表指纹 {data['pinFingerprint'][:16]}…")
        print(f"  导出快照 {data['sourceSha256'][:16]}…（每次导出都会变，只作快照）")

    if not args.verify:
        return 0

    record = next((r for r in _load_ldos(Path(args.ldos))
                   if str(r.get("lcsc") or "").upper() == data["lcsc"]), None)
    if record is None:
        print(f"✗ {data['lcsc']} 不在 {args.ldos} 里：先登记芯片条目再 --verify",
              file=sys.stderr)
        return 2
    problems = compare_with_record(data, record)
    if problems:
        print("✗ 与芯片库不一致：", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        print("  处理：确认是厂商改了符号，还是记录过期；确认后重跑工具更新 ldos.json",
              file=sys.stderr)
        return 2
    print(f"✓ {data['lcsc']} 引脚表与 {Path(args.ldos).name} 一致"
          f"（symbolUuid / {data['pinCount']} 脚 / 指纹）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
