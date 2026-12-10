"""工程数值解析：支持 1k / 4k7 / 100n / 2.2u / 1.5M 等写法。

设计原则：解析失败必须抛错，绝不返回一个"看起来合理"的默认值——
参数缺失就是缺失，不能变成 0。
"""

from __future__ import annotations

import re

_MULT = {
    "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3,
    "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "R": 1.0, "": 1.0,
}

_PATTERN = re.compile(r"^\s*([+-]?\d*\.?\d+)\s*([pnuµmkKMGR]?)\s*(\d*)\s*$")


class UnitError(ValueError):
    pass


def parse(text: str | float | int) -> float:
    """把工程写法解析成基本单位数值（欧姆/法拉/伏特/安培）。"""
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).strip()
    if not s:
        raise UnitError("空数值")
    # 纯数字（含科学计数法）
    try:
        return float(s)
    except ValueError:
        pass
    m = _PATTERN.match(s)
    if not m:
        raise UnitError(f"无法解析数值: {text!r}")
    base, suffix, tail = m.group(1), m.group(2), m.group(3)
    value = float(base)
    if tail:  # 4k7 → 4.7k
        if not suffix:
            raise UnitError(f"无法解析数值: {text!r}")
        value = float(f"{base}.{tail}")
    return value * _MULT[suffix]


def fmt(value: float, unit: str = "") -> str:
    """把基本单位数值格式化成工程写法（1e3 → 1k）。"""
    if value == 0:
        return f"0{unit}"
    abs_v = abs(value)
    for exp, suffix in (
        (1e9, "G"), (1e6, "M"), (1e3, "k"), (1.0, ""),
        (1e-3, "m"), (1e-6, "u"), (1e-9, "n"), (1e-12, "p"),
    ):
        if abs_v >= exp:
            scaled = value / exp
            text = f"{scaled:.4g}"
            return f"{text}{suffix}{unit}"
    return f"{value:.4g}{unit}"
