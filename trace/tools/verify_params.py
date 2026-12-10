"""参数表 ↔ EasyEDA 库记录一致性核对（维护流水线工具）。

逐条按 LCSC 编号取库记录（离线确定的 by-lcsc），比对 value / tolerance /
package / voltage / dielectric；不一致即非零退出。

用法：
    python3 tools/verify_params.py [params.json 路径]

需要本机 easyeda CLI（只读，不改项目/库）。
"""
import json
import pathlib
import re
import shutil
import subprocess
import sys


def _easyeda() -> str:
    hit = shutil.which("easyeda")
    if hit:
        return hit
    for cand in (pathlib.Path.home() / ".local/bin/easyeda",
                 pathlib.Path("/usr/local/bin/easyeda")):
        if cand.exists():
            return str(cand)
    raise SystemExit("✗ 未找到 easyeda CLI（参数表核对需要只读的 lib 查询）")


E = _easyeda()
ROOT = pathlib.Path(__file__).resolve().parents[1]
TABLE = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data/params/params.json"

parts = json.load(open(TABLE, encoding="utf-8"))["parts"]
bad = []


def field(desc, name):
    m = re.search(rf"{name}:([^;]*)", desc or "")
    return m.group(1).strip() if m else None


def record(lcsc):
    p = subprocess.run([E, "lib", "by-lcsc", "--lcsc", lcsc],
                       capture_output=True, text=True, timeout=60)
    d = json.loads(p.stdout)
    comps = d.get("result", {}).get("components", [])
    return comps[0] if comps else None


def footprint(mpn):
    p = subprocess.run([E, "lib", "search", "--query", mpn, "--limit", "3"],
                       capture_output=True, text=True, timeout=60)
    try:
        d = json.loads(p.stdout)
    except json.JSONDecodeError:
        return None
    for c in d.get("result", {}).get("components", []):
        if c.get("manufacturerId") == mpn:
            return c.get("footprintName") or ""
    return None


for part in parts:
    c = record(part["lcsc"])
    if c is None:
        bad.append((part["lcsc"], "库记录不存在"))
        continue
    desc = c.get("description") or ""
    lib_value = c.get("value")
    if lib_value and part["value"] and lib_value != part["value"]:
        bad.append((part["lcsc"], f"value: 表 {part['value']} vs 库 {lib_value}"))
    if part["kind"] in ("resistor", "capacitor"):
        lib_tol = field(desc, "精度")
        if lib_tol and part["tolerance"] and lib_tol != part["tolerance"]:
            bad.append((part["lcsc"], f"tolerance: 表 {part['tolerance']} vs 库 {lib_tol}"))
        lib_pkg = footprint(part["mpn"]) or ""
        pkg = (part.get("conditions") or {}).get("package", "")
        if pkg and pkg not in lib_pkg:
            bad.append((part["lcsc"], f"package: 表 {pkg} vs 库 footprint {lib_pkg}"))
        if part["kind"] == "capacitor":
            lib_v = field(desc, "额定电压")
            table_v = (part.get("conditions") or {}).get("voltage_rating")
            if lib_v and table_v and lib_v != table_v:
                bad.append((part["lcsc"], f"voltage: 表 {table_v} vs 库 {lib_v}"))
            lib_d = field(desc, "温度系数")
            table_d = (part.get("conditions") or {}).get("dielectric")
            if lib_d and table_d and lib_d != table_d:
                bad.append((part["lcsc"], f"dielectric: 表 {table_d} vs 库 {lib_d}"))
    elif part["kind"] == "crystal":
        lib_tol = field(desc, "常温频差")
        if lib_tol and part["tolerance"] and lib_tol != part["tolerance"]:
            bad.append((part["lcsc"], f"tolerance: 表 {part['tolerance']} vs 库 {lib_tol}"))
    elif part["kind"] == "ferrite":
        lib_tol = field(desc, "误差")
        if lib_tol and part["tolerance"] and lib_tol != part["tolerance"]:
            bad.append((part["lcsc"], f"tolerance: 表 {part['tolerance']} vs 库 {lib_tol}"))

if bad:
    print(f"✗ {len(bad)} 处与库记录不一致：")
    for lcsc, msg in bad:
        print(f"  {lcsc}: {msg}")
    sys.exit(1)
print(f"✓ {len(parts)} 条与 EasyEDA 库记录逐项一致（value/tolerance/package/voltage/dielectric）")
