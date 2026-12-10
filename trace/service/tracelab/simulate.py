"""解析法 AC 扫频 + 容差包络 + Monte Carlo + 绘图（纯标准库 + PIL）。

解析法是实时路径（毫秒级）；ngspice 对拍在 ``xcheck.py``，
不放进这里，避免"画图"与"验证"耦合。
"""

from __future__ import annotations

import itertools
import math
import random
from dataclasses import dataclass, field

from .topologies import rc_lpf, sallen_key_lpf


@dataclass
class Sweep:
    f: list[float] = field(default_factory=list)
    mag_db: list[float] = field(default_factory=list)
    phase_deg: list[float] = field(default_factory=list)
    band_min_db: list[float] = field(default_factory=list)
    band_max_db: list[float] = field(default_factory=list)
    fc_nominal: float = 0.0
    corners: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "f_hz": self.f,
            "mag_db": self.mag_db,
            "phase_deg": self.phase_deg,
            "band_min_db": self.band_min_db,
            "band_max_db": self.band_max_db,
            "fc_nominal_hz": self.fc_nominal,
            "corners": self.corners,
        }


def _logspace(lo: float, hi: float, n: int) -> list[float]:
    a, b = math.log10(lo), math.log10(hi)
    return [10 ** (a + (b - a) * i / (n - 1)) for i in range(n)]


def ac_sweep(R: float, C: float, rs: float, rl: float,
             fmin: float = 10.0, fmax: float = 1e6, points: int = 61,
             tol_r: float = 0.01, tol_c: float = 0.10) -> Sweep:
    """名义曲线 + 四角容差包络（一阶 RC 的便捷入口）。"""
    return ac_sweep_params(
        lambda f, p: rc_lpf.transfer(f, p["R"], p["C"], rs, rl),
        {"R": R, "C": C}, {"R": tol_r, "C": tol_c},
        fmin=fmin, fmax=fmax, points=points,
        fc_nominal=rc_lpf.fc_of(R, C, rs, rl), rs=rs, rl=rl)


def ac_sweep_sk(R1: float, R2: float, C1: float, C2: float, rs: float, rl: float,
                fmin: float = 10.0, fmax: float = 1e6, points: int = 61,
                tol_r: float = 0.01, tol_c: float = 0.10,
                tol: dict[str, float] | None = None) -> Sweep:
    """Sallen-Key 的 AC 包络：16 角（R1/R2/C1/C2 各取 ±容差）。

    ``tol`` 可逐颗给（绑定真实料后四颗容差可能不同）；不给时沿用
    ``tol_r``/``tol_c`` 的旧口径（R1=R2、C1=C2）。
    """
    t = dict(tol) if tol else {"R1": tol_r, "R2": tol_r,
                              "C1": tol_c, "C2": tol_c}
    return ac_sweep_params(
        lambda f, p: sallen_key_lpf.transfer(
            f, p["R1"], p["R2"], p["C1"], p["C2"], rs),
        {"R1": R1, "R2": R2, "C1": C1, "C2": C2},
        t,
        fmin=fmin, fmax=fmax, points=points,
        fc_nominal=sallen_key_lpf.fc3_of(R1, R2, C1, C2, rs), rs=rs, rl=rl)


def ac_sweep_params(h_fn, base: dict[str, float], tol: dict[str, float], *,
                    fmin: float, fmax: float, points: int,
                    fc_nominal: float, rs: float, rl: float) -> Sweep:
    """通用 AC 包络：``h_fn(f, params)`` 给复频响应，每个参数取 ±tol 组成角点。

    角点数是 2^n（RC=4、SK=16）：线性网络在参数区间上的极值出现在角点，
    所以这是包络而不是"抽样看起来差不多"。
    """
    f = _logspace(fmin, fmax, points)
    h = [h_fn(x, base) for x in f]
    mag = [20 * math.log10(abs(v)) if abs(v) > 0 else -400 for v in h]
    phase = [math.degrees(math.atan2(v.imag, v.real)) for v in h]

    names = list(base)
    # 每个角点 = 每个参数取同一个符号极值；2^n 个角点覆盖参数区间
    corners: dict = {"tolerance": dict(tol)}
    corner_params: list[dict] = []
    for combo in itertools.product((-1, +1), repeat=len(names)):
        p = {n: base[n] * (1 + s * tol[n]) for n, s in zip(names, combo)}
        corner_params.append(p)
        for n, s in zip(names, combo):
            corners[f"{n}_{'min' if s < 0 else 'max'}"] = p[n]
    corners_h = [[abs(h_fn(x, p)) for x in f] for p in corner_params]

    band_min, band_max = [], []
    for i in range(len(f)):
        vals = [20 * math.log10(hh[i]) if hh[i] > 0 else -400 for hh in corners_h]
        band_min.append(min(vals))
        band_max.append(max(vals))

    return Sweep(f=f, mag_db=mag, phase_deg=phase,
                 band_min_db=band_min, band_max_db=band_max,
                 fc_nominal=fc_nominal, corners=corners)


def monte_carlo(R: float, C: float, rs: float, rl: float,
                tol_r: float = 0.01, tol_c: float = 0.10,
                n: int = 200, seed: int = 20261210,
                dist_r: dict | None = None, dist_c: dict | None = None,
                shift_r: float = 1.0, shift_c: float = 1.0,
                extra_r: float = 0.0, extra_c: float = 0.0) -> dict:
    """一阶 RC 的 Monte Carlo（按参数表分布抽样，ADR-018）。

    - ``dist_*``：``{"kind": "uniform"}`` 或 ``{"kind": "normal", "sigmas_at_limit": 3,
      "truncate": true}``；None 表示参数表没给分布，退回均匀（并写进结果）。
    - ``shift_*``：确定性乘子（偏压降容、显式工作点修正）。它**不是**随机量，
      不参与分布，但会改变每个样本的中心。
    - ``extra_*``：额外的相对不确定度（如电阻温漂上限），按同一分布类型抽样。

    不把"没建模的不确定性"混进随机量：偏压是查表得到的确定乘子，
    温度耦合没有模型时直接拒绝（见 ``cli``），不在这里偷偷加方差。
    """
    res = monte_carlo_params(
        lambda p: {"fc": rc_lpf.fc_of(p["R"], p["C"], rs, rl)},
        {"R": R, "C": C},
        {"R": tol_r, "C": tol_c},
        n=n, seed=seed,
        dists={"R": dist_r, "C": dist_c},
        shifts={"R": shift_r, "C": shift_c},
        extras={"R": extra_r, "C": extra_c})
    s = res["stats"]["fc"]
    return {
        "n": n, "seed": seed,
        "tolerance": {"R": tol_r, "C": tol_c},
        "distribution": {k: v for k, v in res["distribution"].items()},
        "shifts": {"R": shift_r, "C": shift_c},
        "fc_p05_hz": s["p05"], "fc_p50_hz": s["p50"], "fc_p95_hz": s["p95"],
        "spread_pct": s["spread_pct"],
        "model": (f"R = R0 × {shift_r:g} × (1 + tol_R + extra_R)；"
                  f"C = C0 × {shift_c:g} × (1 + tol_C + extra_C)"),
        "note": _dist_note(_relative_model(tol_r, dist_r),
                           _relative_model(tol_c, dist_c)),
    }


def monte_carlo_sk(R1: float, R2: float, C1: float, C2: float,
                   rs: float, rl: float,
                   tol_r: float = 0.01, tol_c: float = 0.10,
                   n: int = 200, seed: int = 20261210,
                   dist_r: dict | None = None, dist_c: dict | None = None,
                   tol: dict[str, float] | None = None,
                   dists: dict[str, dict | None] | None = None) -> dict:
    """Sallen-Key 的 MC：四个元件各自抽样，同时统计 fc 与 Q 的分布。

    逐颗容差/分布可给 ``tol`` 与 ``dists``（绑定真实料后四颗料的规格不同）；
    不给时沿用 ``tol_r``/``tol_c`` 与 ``dist_r``/``dist_c``。

    Q 的离散度是本拓扑的重点：E12 容值比已经让 Q 偏一点，容差再让它飘——
    只报 fc 的分布会把"通带平坦度其实没保证"藏起来。
    """
    t = dict(tol) if tol else {"R1": tol_r, "R2": tol_r,
                              "C1": tol_c, "C2": tol_c}
    d = (dict(dists) if dists else
         {"R1": dist_r, "R2": dist_r, "C1": dist_c, "C2": dist_c})
    res = monte_carlo_params(
        lambda p: {"fc": sallen_key_lpf.fc3_of(p["R1"], p["R2"], p["C1"], p["C2"], rs),
                   "q": sallen_key_lpf.q_of(p["R1"], p["R2"], p["C1"], p["C2"], rs)},
        {"R1": R1, "R2": R2, "C1": C1, "C2": C2},
        t,
        n=n, seed=seed,
        dists=d, shifts={}, extras={})
    fc, q = res["stats"]["fc"], res["stats"]["q"]
    return {
        "n": n, "seed": seed,
        "tolerance": dict(t),
        "distribution": res["distribution"],
        "fc_p05_hz": fc["p05"], "fc_p50_hz": fc["p50"], "fc_p95_hz": fc["p95"],
        "spread_pct": fc["spread_pct"],
        "q_p05": q["p05"], "q_p50": q["p50"], "q_p95": q["p95"],
        "q_spread_pct": q["spread_pct"],
        "model": ("R1,R2,C1,C2 各自按自己的容差/分布抽样；fc 与 Q 逐样本重算"),
        "note": "；".join(
            _dist_one(name, _relative_model(t[name], d.get(name)))
            for name in ("R1", "R2", "C1", "C2")),
    }


def monte_carlo_params(metric, base: dict[str, float], tol: dict[str, float], *,
                       n: int, seed: int,
                       dists: dict[str, dict | None] | None = None,
                       shifts: dict[str, float] | None = None,
                       extras: dict[str, float] | None = None) -> dict:
    """通用 Monte Carlo：每个参数按自身分布抽样，``metric(params)`` 给一组指标。

    返回 ``stats``（每指标的 p05/p50/p95/spread_pct）与 ``distribution``（每个参数
    实际用的分布及来源），互不混淆。
    """
    if n <= 0:
        raise ValueError("Monte Carlo 样本数必须 > 0")
    dists = dists or {}
    shifts = shifts or {}
    extras = extras or {}
    rng = random.Random(seed)
    models = {name: _relative_model(tol[name], dists.get(name)) for name in base}
    samples: dict[str, list[float]] = {}
    for _ in range(n):
        p = {}
        for name, nominal in base.items():
            m = models[name]
            rel = (_sample_rel(rng, m)
                   + _sample_rel(rng, m, extras.get(name, 0.0)))
            p[name] = nominal * shifts.get(name, 1.0) * (1 + rel)
        for key, val in metric(p).items():
            samples.setdefault(key, []).append(val)

    def pct(vals: list[float], p: float) -> float:
        vals = sorted(vals)
        idx = min(len(vals) - 1, max(0, int(round(p * (len(vals) - 1)))))
        return vals[idx]

    stats = {}
    for key, vals in samples.items():
        p05, p50, p95 = pct(vals, 0.05), pct(vals, 0.50), pct(vals, 0.95)
        stats[key] = {"p05": p05, "p50": p50, "p95": p95,
                      "spread_pct": 100 * (p95 - p05) / p50}

    def describe(name: str) -> dict:
        m = models[name]
        return {"kind": m["kind"], "limit_frac": tol[name],
                "sigmas_at_limit": m.get("sigmas_at_limit"),
                "truncate": m.get("truncate"),
                "extra_limit_frac": extras.get(name, 0.0)}

    return {"n": n, "seed": seed, "stats": stats,
            "distribution": {name: describe(name) for name in base}}


def _relative_model(limit: float, dist: dict | None) -> dict:
    """把参数表的分布声明归一成抽样器参数；缺省 = 均匀（最保守）。"""
    if dist is None:
        return {"kind": "uniform", "limit": float(limit)}
    kind = str(dist.get("kind") or "uniform").lower()
    if kind not in ("uniform", "normal"):
        raise ValueError(f"不支持的分布类型: {kind!r}")
    if kind == "uniform":
        return {"kind": "uniform", "limit": float(limit)}
    sigmas = float(dist.get("sigmas_at_limit") or 3.0)
    if sigmas <= 0:
        raise ValueError("sigmas_at_limit 必须 > 0")
    return {"kind": "normal", "sigmas_at_limit": sigmas,
            "truncate": bool(dist.get("truncate", True)), "limit": float(limit)}


def _sample_rel(rng: random.Random, model: dict, limit: float | None = None) -> float:
    """抽一个相对偏差；limit 给定时覆盖 model 的规格限（用于额外项）。"""
    L = float(model["limit"] if limit is None else limit)
    if L <= 0:
        return 0.0
    if model["kind"] == "uniform":
        return rng.uniform(-L, L)
    sigma = L / model["sigmas_at_limit"]
    # 截断：重抽到落在 ±L 内；极端情况下夹紧，保证不会给出超规格样本
    for _ in range(10000):
        x = rng.gauss(0.0, sigma)
        if not model.get("truncate", True) or abs(x) <= L:
            return x
    return max(-L, min(L, x))


def _dist_note(model_r: dict, model_c: dict) -> str:
    return _dist_one("R", model_r) + "；" + _dist_one("C", model_c)


def _dist_one(name: str, m: dict) -> str:
    if m["kind"] == "uniform":
        return f"{name} 均匀（只知道限值，上限估计）"
    return (f"{name} 截断正态（规格限 = {m['sigmas_at_limit']:g}σ）"
            if m.get("truncate", True) else
            f"{name} 正态（规格限 = {m['sigmas_at_limit']:g}σ，未截断）")



def plot_png(sweep: Sweep, out: str, title: str = "RC LPF — nominal vs tolerance band",
             mc: dict | None = None) -> str:
    from PIL import Image, ImageDraw

    W, H = 980, 560
    L, Rm, T, B = 90, 30, 56, 64
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)

    fmin, fmax = sweep.f[0], sweep.f[-1]
    lo = max(-80.0, math.floor(min(sweep.band_min_db) / 10) * 10)
    hi = 5.0
    lx0, lx1 = math.log10(fmin), math.log10(fmax)

    def px(fv: float) -> float:
        return L + (math.log10(fv) - lx0) / (lx1 - lx0) * (W - L - Rm)

    def py(db: float) -> float:
        return T + (hi - db) / (hi - lo) * (H - T - B)

    # 网格
    for db in range(int(lo), int(hi) + 1, 10):
        y = py(db)
        d.line([(L, y), (W - Rm, y)], fill=(230, 230, 230))
        d.text((L - 44, y - 6), f"{db} dB", fill=(90, 90, 90))
    for dec in range(int(math.floor(lx0)), int(math.ceil(lx1)) + 1):
        for m in (1, 2, 5):
            fv = m * 10 ** dec
            if fmin <= fv <= fmax:
                x = px(fv)
                d.line([(x, T), (x, H - B)], fill=(240, 240, 240))
                label = f"{fv:g}"
                d.text((x - 10, H - B + 8), label, fill=(90, 90, 90))

    # Monte Carlo 的 fc 离散区间（先画在底层，用半透明竖带）
    if mc and "fc_p05_hz" in mc:
        from PIL import Image as _Image
        overlay = _Image.new("RGBA", (W, H), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        x0, x1 = px(mc["fc_p05_hz"]), px(mc["fc_p95_hz"])
        od.rectangle([x0, T, x1, H - B], fill=(255, 214, 102, 40))
        img = _Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
        d = ImageDraw.Draw(img)
        d.text((x0 + 4, H - B - 18), f"fc p5..p95  {mc['fc_p05_hz']:.4g} - {mc['fc_p95_hz']:.4g} Hz",
               fill=(140, 110, 20))

    # 容差带（四角包络）
    poly = [(px(f), py(v)) for f, v in zip(sweep.f, sweep.band_max_db)]
    poly += [(px(f), py(v)) for f, v in zip(reversed(sweep.f), reversed(sweep.band_min_db))]
    d.polygon(poly, fill=(214, 232, 254))
    d.line([(px(f), py(v)) for f, v in zip(sweep.f, sweep.band_max_db)], fill=(120, 165, 220))
    d.line([(px(f), py(v)) for f, v in zip(sweep.f, sweep.band_min_db)], fill=(120, 165, 220))

    # -3dB 线
    y3 = py(-3)
    d.line([(L, y3), (W - Rm, y3)], fill=(200, 120, 60))
    d.text((W - Rm - 54, y3 - 14), "-3 dB", fill=(200, 120, 60))

    # 名义曲线
    d.line([(px(f), py(v)) for f, v in zip(sweep.f, sweep.mag_db)], fill=(180, 30, 40), width=3)

    # fc 标线
    xfc = px(sweep.fc_nominal)
    d.line([(xfc, T), (xfc, H - B)], fill=(120, 160, 120))
    d.text((xfc + 6, T + 6), f"fc={sweep.fc_nominal:.4g} Hz", fill=(60, 110, 60))

    # 标题与轴
    d.text((L, 18), title, fill=(30, 30, 30))
    if mc:
        d.text((L, 34), f"MC n={mc['n']}  spread(p5..p95)={mc['spread_pct']:.1f}%", fill=(110, 110, 110))
    d.text((L, H - 26), "Frequency (Hz, log)", fill=(60, 60, 60))
    d.text((10, T - 18), "Magnitude", fill=(60, 60, 60))

    img.save(out)
    return out


def plot_compare_png(f: list[float], analytic_db: list[float], spice_db: list[float],
                     out: str, title: str, fc_a: float | None = None,
                     fc_s: float | None = None) -> str:
    """解析 vs SPICE 的幅频叠图（同一坐标系，逐点对应）。"""
    from PIL import Image, ImageDraw

    W, H = 980, 560
    L, Rm, T, B = 90, 30, 56, 64
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    title = title.replace("Ω", "ohm").replace("µ", "u")

    fmin, fmax = f[0], f[-1]
    lo = max(-100.0, math.floor(min(min(analytic_db), min(spice_db)) / 10) * 10)
    hi = 5.0
    lx0, lx1 = math.log10(fmin), math.log10(fmax)

    def px(fv: float) -> float:
        return L + (math.log10(fv) - lx0) / (lx1 - lx0) * (W - L - Rm)

    def py(db: float) -> float:
        return T + (hi - db) / (hi - lo) * (H - T - B)

    for db in range(int(lo), int(hi) + 1, 10):
        y = py(db)
        d.line([(L, y), (W - Rm, y)], fill=(230, 230, 230))
        d.text((L - 44, y - 6), f"{db} dB", fill=(90, 90, 90))
    for dec in range(int(math.floor(lx0)), int(math.ceil(lx1)) + 1):
        for m in (1, 2, 5):
            fv = m * 10 ** dec
            if fmin <= fv <= fmax:
                x = px(fv)
                d.line([(x, T), (x, H - B)], fill=(240, 240, 240))
                d.text((x - 10, H - B + 8), f"{fv:g}", fill=(90, 90, 90))

    y3 = py(-3)
    d.line([(L, y3), (W - Rm, y3)], fill=(200, 120, 60))
    d.text((W - Rm - 54, y3 - 14), "-3 dB", fill=(200, 120, 60))

    # 解析线画粗、SPICE 细虚线压在上面：两条重合时仍能看出是两条
    d.line([(px(x), py(v)) for x, v in zip(f, analytic_db)], fill=(205, 70, 70), width=6)
    pts = [(px(x), py(v)) for x, v in zip(f, spice_db)]
    for i in range(0, len(pts) - 1, 2):
        d.line([pts[i], pts[i + 1]], fill=(25, 70, 160), width=2)

    if fc_a:
        d.line([(px(fc_a), T), (px(fc_a), H - B)], fill=(120, 160, 120))
        d.text((px(fc_a) + 6, T + 6), f"fc analytic={fc_a:.4g} Hz", fill=(60, 110, 60))
    if fc_s:
        d.line([(px(fc_s), T), (px(fc_s), H - B)], fill=(120, 120, 190))
        d.text((px(fc_s) + 6, T + 22), f"fc ngspice={fc_s:.4g} Hz", fill=(70, 70, 150))

    d.text((L, 18), title, fill=(30, 30, 30))
    d.text((L, 34), "red: analytic   blue dashed: ngspice   overlap = match",
           fill=(110, 110, 110))
    d.text((L, H - 26), "Frequency (Hz, log)", fill=(60, 60, 60))
    d.text((10, T - 18), "Magnitude", fill=(60, 60, 60))

    img.save(out)
    return out
