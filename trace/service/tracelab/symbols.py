"""符号引脚表：从库导出的 `.elibz2` / `.elibu` 里读"符号上的每个脚"。

为什么要单独一层（ADR-031）：

- LDO 的符号脚数不固定（TLV76733 7 脚、AMS1117-3.3 4 脚），漏一个 EP 就是
  "根本没接"——画布上不报错，对账时才变成 `floatingPins=1`；
- 引脚表**不是手抄的**：`easyeda lib device get` → `lib symbol export-source`
  → 解 zip → 读 `.elibu` 的 PIN/ATTR，是工具产物；
- `.elibu` 没有公开文档，格式随宿主改。所以解析**失败就报错**，不跳过；
  识别不了的记录类型忽略，但 PIN/ATTR 解析失败绝不当成"没有这个脚"。

指纹（fingerprint）只由「引脚号 + 引脚名」决定：厂商每次导出都会换 `client`
与 `updateTime`（实测同一符号两次导出的字节不同），所以字节哈希只能当快照。
这与参数表的 `curve_sha256`（数据指纹）/ `sha256_html`（页面快照）是同一组分工。
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

_DECODER = json.JSONDecoder()


class SymbolError(ValueError):
    """符号文件读不出来或引脚表不可信（不可静默降级）。"""


def _split_record(line: str) -> tuple[dict, dict]:
    """一行一条记录：`<head json>||<body json>|`。

    body 后面那个 `|` 是记录分隔符，不是 JSON 的一部分，所以用 raw_decode
    只吃第一个值；直接 json.loads 会因为尾部多一个字符而失败。
    """
    head, sep, body = line.partition("||")
    if not sep:
        raise SymbolError(f"记录缺少 '||' 分隔：{line[:80]!r}")
    try:
        head_obj = _DECODER.raw_decode(head.strip())[0]
    except json.JSONDecodeError as exc:
        raise SymbolError(f"记录头不是 JSON：{line[:80]!r}") from exc
    body = body.strip()
    if body.startswith("|"):
        body = body[1:].strip()
    try:
        body_obj = _DECODER.raw_decode(body)[0] if body else {}
    except json.JSONDecodeError as exc:
        raise SymbolError(f"记录体不是 JSON：{line[:80]!r}") from exc
    if not isinstance(head_obj, dict) or not isinstance(body_obj, dict):
        raise SymbolError(f"记录不是对象：{line[:80]!r}")
    return head_obj, body_obj


def parse_elibu(text: str) -> dict:
    """解析 `.elibu`（行式 JSON），返回 {title, pins:[{number,name,x,y,rotation}]}。

    PIN 记录给位置，紧接着的 ATTR 记录（`parentId` 指回 PIN）给
    `Pin Number` / `Pin Name` / `Pin Type`。缺号的脚、重号的脚都直接报错：
    一个"读不出来的脚"和一个"不存在"的脚在对账里长得一样，不能放过。
    """
    pins: dict[str, dict] = {}
    title = ""
    for raw in text.splitlines():
        if not raw.strip():
            continue
        head, body = _split_record(raw)
        kind = head.get("type")
        if kind == "PIN":
            pins[head.get("id")] = {
                "x": body.get("x"), "y": body.get("y"),
                "rotation": body.get("rotation"), "attrs": {},
            }
        elif kind == "ATTR":
            parent = body.get("parentId")
            if parent in pins:
                pins[parent]["attrs"][body.get("key")] = body.get("value")
        elif kind == "META":
            title = str(body.get("title") or title)

    if not pins:
        raise SymbolError("符号里没有任何 PIN 记录：读到的不是符号文件？")

    out: list[dict] = []
    for pid, pin in pins.items():
        attrs = pin["attrs"]
        number = str(attrs.get("Pin Number") or "").strip()
        name = str(attrs.get("Pin Name") or "").strip()
        if not number:
            raise SymbolError(f"PIN {pid} 没有 Pin Number：脚号读不出来就不能落图")
        if not name:
            raise SymbolError(f"PIN {pid}（{number} 脚）没有 Pin Name")
        out.append({
            "number": number, "name": name,
            "x": pin["x"], "y": pin["y"], "rotation": pin["rotation"],
        })

    numbers = [p["number"] for p in out]
    dup = sorted({n for n in numbers if numbers.count(n) > 1})
    if dup:
        raise SymbolError(f"符号里有重复脚号 {dup}：一个脚号只能出现一次")
    out.sort(key=lambda p: int(p["number"]) if p["number"].isdigit() else 10 ** 9)
    return {"title": title, "pins": out}


def fingerprint_pairs(pairs: list[tuple[str, str]]) -> str:
    """规范化指纹：只由 (引脚号, 引脚名) 决定，与导出时间/client 无关。"""
    ordered = sorted(
        ((str(n), str(nm)) for n, nm in pairs),
        key=lambda p: (int(p[0]) if p[0].isdigit() else 10 ** 9, p[0]),
    )
    payload = {"pins": [[n, name] for n, name in ordered]}
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()
    return hashlib.sha256(blob).hexdigest()


def pin_table_fingerprint(pins: list[dict]) -> str:
    return fingerprint_pairs([(p["number"], p["name"]) for p in pins])


def read_archive(path: str | Path) -> dict:
    """读 `.elibz2`（zip），返回 {title, pins, sourceSha256}。

    只接受**恰好一个** `.elibu` 成员：多成员时无法判断哪一份是权威符号，
    猜一个等于把"读错了"变成"读到了"。
    """
    path = Path(path)
    try:
        blob = path.read_bytes()
    except OSError as exc:
        raise SymbolError(f"符号文件读不到：{path}（{exc}）") from exc
    try:
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if n.endswith(".elibu")]
            if len(names) != 1:
                raise SymbolError(
                    f"符号包里有 {len(names)} 个 .elibu 成员（要求恰好 1 个）：{names}")
            text = zf.read(names[0]).decode("utf-8")
    except zipfile.BadZipFile as exc:
        raise SymbolError(f"符号包不是 zip：{path}") from exc
    parsed = parse_elibu(text)
    parsed["sourceSha256"] = hashlib.sha256(blob).hexdigest()
    return parsed


def compare_with_record(fetched: dict, record: dict) -> list[str]:
    """把实测引脚表与芯片库条目比对，返回差异列表（空 = 一致）。

    `record` 就是 `ldos.json` 的一条：`symbolUuid` / `pinCount` /
    `pins`（角色 → 脚号）/ `pin_names`（脚号 → 名字）/ `pinSource`。
    """
    problems: list[str] = []
    want_symbol = str(record.get("symbolUuid") or "")
    got_symbol = str(fetched.get("symbolUuid") or "")
    if want_symbol and got_symbol and want_symbol != got_symbol:
        problems.append(f"symbolUuid 变了：库 {got_symbol} / 记录 {want_symbol}")

    pins = fetched["pins"]
    numbers = {p["number"] for p in pins}
    want_numbers = {
        str(n) for nums in (record.get("pins") or {}).values() for n in nums
    }
    count = record.get("pinCount")
    if count is not None and int(count) != len(pins):
        problems.append(f"脚数不一致：实测 {len(pins)} / 记录 pinCount={count}")
    if numbers != want_numbers:
        problems.append(
            f"脚号集合不一致：实测 {sorted(numbers)} / 记录 {sorted(want_numbers)}")

    names = record.get("pin_names") or {}
    for pin in pins:
        want = str(names.get(pin["number"], "")).strip()
        if want and want != pin["name"]:
            problems.append(
                f"{pin['number']} 脚名字变了：实测 {pin['name']!r} / 记录 {want!r}")

    got_fp = pin_table_fingerprint(pins)
    want_fp = str((record.get("pinSource") or {}).get("pinFingerprint") or "")
    if want_fp and want_fp != got_fp:
        problems.append(f"引脚表指纹不一致：实测 {got_fp} / 记录 {want_fp}")
    return problems
