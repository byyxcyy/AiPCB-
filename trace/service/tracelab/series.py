"""E 系列标称值与取整。

取整必须显式：工程上不存在 1591.5494Ω 的电阻，只有 E96 里的 1.58k。
返回"最近标称值 + 实际偏差"，而不是悄悄四舍五入。
"""

from __future__ import annotations

import math

E12 = [1.0, 1.2, 1.5, 1.8, 2.2, 2.7, 3.3, 3.9, 4.7, 5.6, 6.8, 8.2]
E24 = [1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0,
       3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1]
E96 = [1.00, 1.02, 1.05, 1.07, 1.10, 1.13, 1.15, 1.18, 1.21, 1.24,
       1.27, 1.30, 1.33, 1.37, 1.40, 1.43, 1.47, 1.50, 1.54, 1.58,
       1.62, 1.65, 1.69, 1.74, 1.78, 1.82, 1.87, 1.91, 1.96, 2.00,
       2.05, 2.10, 2.15, 2.21, 2.26, 2.32, 2.37, 2.43, 2.49, 2.55,
       2.61, 2.67, 2.74, 2.80, 2.87, 2.94, 3.01, 3.09, 3.16, 3.24,
       3.32, 3.40, 3.48, 3.57, 3.65, 3.74, 3.83, 3.92, 4.02, 4.12,
       4.22, 4.32, 4.42, 4.53, 4.64, 4.75, 4.87, 4.99, 5.11, 5.23,
       5.36, 5.49, 5.62, 5.76, 5.90, 6.04, 6.19, 6.34, 6.49, 6.65,
       6.81, 6.98, 7.15, 7.32, 7.50, 7.68, 7.87, 8.06, 8.25, 8.45,
       8.66, 8.87, 9.09, 9.31, 9.53, 9.76]
E48 = E96[::2]

SERIES = {"E6": E12[::2], "E12": E12, "E24": E24, "E48": E48, "E96": E96}


def nearest(value: float, series: str = "E96") -> float:
    """返回该 E 系列中最接近的标称值（跨十进制）。"""
    if value <= 0:
        raise ValueError("标称值必须为正")
    decade = 10 ** math.floor(math.log10(value))
    best: tuple[float, float] = (math.inf, value)
    for step in (0.01, 0.1, 1, 10, 100):
        base = decade * step
        for v in SERIES[series]:
            cand = v * base
            err = abs(math.log(cand / value))
            if err < best[0]:
                best = (err, cand)
    return best[1]


def candidates(lo: float, hi: float, series: str = "E96") -> list[float]:
    """列出 [lo, hi] 内的全部标称值。"""
    out: list[float] = []
    if lo <= 0 or hi < lo:
        return out
    start = math.floor(math.log10(lo)) - 1
    end = math.ceil(math.log10(hi)) + 1
    for e in range(start, end + 1):
        for v in SERIES[series]:
            cand = v * (10 ** e)
            if lo <= cand <= hi:
                out.append(cand)
    return sorted(set(out))
