#!/usr/bin/env python3
"""批 A 基线快照：检查（默认）或重写。

    python3 tools/snapshot_cli.py             # 只检查，零写入
    python3 tools/snapshot_cli.py --list      # 列出用例
    python3 tools/snapshot_cli.py --apply     # 重写基线（先看 diff，再决定）
    python3 tools/snapshot_cli.py --only solve.sallen_key   # 只跑匹配的用例

重写规则见 ``service/tests/snapshot_cases.py``：
只有**有意**改输出格式时才 ``--apply``；数值判据仍由各自单测负责。
退出码：0 一致 / 1 有不一致（或基线缺失）/ 2 用法错误。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "service"))
sys.path.insert(0, str(ROOT / "service" / "tests"))

import snapshot_cases as snap  # noqa: E402


def _selected(only: str | None) -> list[dict]:
    cases = list(snap.CASES_BY_NAME.items())
    if only:
        cases = [(n, c) for n, c in cases if only in n]
    return [c for _, c in cases]


def _entry(name: str, case: dict, got: dict) -> dict:
    entry = {"name": name, "kind": case["kind"],
             "argv": list(case.get("argv") or []),
             "exit": got["exit"],
             "stream": ("stdout" if got["stdout"]
                        else ("stderr" if got["stderr"] else "stdout")),
             "env": got["env"]}
    if case.get("artifacts"):
        entry["artifacts"] = list(case["artifacts"])
    return entry


def _write(case: dict, entry: dict, got: dict) -> None:
    name = case["name"]
    if got["stdout"] and got["stderr"]:
        raise SystemExit(f"{name}: stdout 与 stderr 都有内容，当前快照格式不支持")
    out = snap.render(entry, got[entry["stream"]])
    snap.snapshot_path(name).write_text(out, encoding="utf-8")
    for artifact, content in got["artifacts"].items():
        ext = artifact.rsplit(".", 1)[-1]
        (snap.SNAP_DIR / f"{name}.{ext}").write_text(content, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="批 A 基线快照")
    parser.add_argument("--apply", action="store_true", help="重写基线（默认只检查）")
    parser.add_argument("--list", action="store_true", help="列出用例")
    parser.add_argument("--only", default=None, help="只处理名字里含该串的用例")
    args = parser.parse_args(argv)

    cases = _selected(args.only)
    if args.list:
        for case in cases:
            print(case["name"])
        print(f"\n共 {len(cases)} 条")
        return 0

    if args.apply:
        snap.SNAP_DIR.mkdir(parents=True, exist_ok=True)
        entries = []
        for case in cases:
            got = snap.capture(case)
            if got["env"].get("ngspice") is None and case.get("requires") == "ngspice":
                print(f"- 跳过 {case['name']}（没有 ngspice，不写基线）")
                continue
            entry = _entry(case["name"], case, got)
            _write(case, entry, got)
            entries.append(entry)
        # 没被本次选中的用例，保留原基线；索引按全量重写
        by_name = {e["name"]: e for e in entries}
        for name, case in snap.CASES_BY_NAME.items():
            if name in by_name:
                continue
            old = snap.read_index()["cases"].get(name)
            if old is None:
                print(f"! {name}: 没有基线，本次也没选中（用 --only 之外的调用补）")
                continue
            by_name[name] = old
        snap.write_index(list(by_name.values()))
        print(f"已重写 {len(entries)} 条 → {snap.SNAP_DIR}")
        return 0

    index = snap.read_index().get("cases") or {}
    problems: list[str] = []
    skipped = 0
    for case in cases:
        name = case["name"]
        entry = index.get(name)
        if case.get("requires") == "ngspice":
            found = snap.spice.find_ngspice()
            version = snap.spice.version_of(found[0]) if found else None
            if found is None:
                skipped += 1
                print(f"- 跳过 {name}（没有 ngspice）")
                continue
            recorded = (entry or {}).get("env", {}).get("ngspice")
            if entry is not None and recorded != version:
                skipped += 1
                print(f"- 跳过 {name}（基线 {recorded} / 本机 {version}）")
                continue
        problems.extend(snap.compare(name, case, entry))
    if problems:
        print("\n".join(problems))
        print(f"\n{len(problems)} 处不一致（{len(cases)} 条用例，跳过 {skipped} 条）")
        return 1
    print(f"快照一致：{len(cases) - skipped} 条（跳过 {skipped} 条）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
