"""Mesin rasio, skor, proyeksi, dan valuasi bank. Semua uang dalam Rp triliun, saham dalam miliar lembar."""
import json
import os
import shutil
import tempfile
from pathlib import Path

import numpy as np

DATA = Path(__file__).parent / "data"
ONLINE = bool(os.environ.get("VERCEL"))  # versi publik di Vercel: berkas aplikasi hanya bisa dibaca
if ONLINE:
    DATA = Path(shutil.copytree(DATA, Path(tempfile.gettempdir()) / "telaah-data", dirs_exist_ok=True))
TICKERS = ["BBCA", "BBRI", "BMRI", "BBNI", "BBTN"]
CAR_FLOOR = 0.17   # dividen dipangkas bila modal turun ke bawah batas ini
FADE = 0.70        # keunggulan laba setelah masa proyeksi menyusut 30% per tahun
LONG_GROWTH = 0.07 # pertumbuhan kredit nominal di tahun ke-10

# nim: perubahan relatif terhadap margin bank, tercapai bertahap dalam 3 tahun
SCENARIOS = {
    "pesimis": {"growth": -0.03, "nim": -0.12, "coc_mult": 1.35, "eff": -0.05},
    "dasar": {"growth": 0.0, "nim": -0.03, "coc_mult": 1.0, "eff": 0.0},
    "optimis": {"growth": 0.02, "nim": 0.05, "coc_mult": 0.85, "eff": 0.05},
}

# (metrik, nilai untuk skor 0, nilai untuk skor 100)
SCALES = {
    "roe": (0.08, 0.22), "npl": (0.05, 0.01), "coc": (0.035, 0.004), "casa": (0.40, 0.85),
    "car": (0.14, 0.26), "risk_margin": (0.015, 0.055), "cagr": (-0.02, 0.12),
}
WEIGHTS = {"Profitabilitas": 25, "Kualitas aset": 20, "Pendanaan": 15, "Bisnis dan manajemen": 15,
           "Modal": 10, "Margin setelah risiko": 10, "Pertumbuhan laba": 5}


def load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def save(name, obj):
    tmp = DATA / (name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(DATA / name)


def scale(key, value):
    lo, hi = SCALES[key]
    return float(np.clip((value - lo) / (hi - lo), 0, 1) * 100)


def ldr_score(ldr):
    """Sehat di 78%-92%; turun ke nol pada 58% atau 108%."""
    gap = max(0.78 - ldr, ldr - 0.92, 0)
    return float(np.clip(1 - gap / 0.16 if ldr > 0.92 else 1 - gap / 0.20, 0, 1) * 100)


def fixed(b):
    """Tiga asumsi awal yang dihitung dari laporan tahunan, tanpa angka yang diisi tangan."""
    a = b["annual"]
    ys = sorted(a)[-5:]
    cagr = (a[ys[-1]]["loans"] / a[ys[0]]["loans"]) ** (1 / (len(ys) - 1)) - 1
    coc = [a[y]["prov"] / a[y]["loans"] for y in ys if a[y]["prov"] is not None]
    paid = [y for y in ys if a[y]["dps"] is not None][-3:]
    payout = sum(a[y]["dps"] for y in paid) * b["shares"] / 1000 / sum(a[y]["net"] for y in paid)
    # Pertumbuhan tinggi jarang bertahan, jadi titik awalnya di tengah antara riwayat dan jangka panjang.
    return {"growth": (cagr + LONG_GROWTH) / 2, "coc_cycle": sum(coc) / len(coc), "payout": float(np.clip(payout, 0, 1)),
            "loan_cagr": cagr, "years": [ys[0], ys[-1]], "coc_years": len(coc), "payout_years": [paid[0], paid[-1]]}


def past(b):
    """Riwayat tahunan untuk disambung dengan proyeksi. EPS memakai jumlah saham sekarang agar sebanding."""
    rows, prev = [], None
    for y in sorted(b["annual"]):
        v = b["annual"][y]
        rows.append({"year": int(y), "net": v["net"], "growth": v["net"] / prev["net"] - 1 if prev else None, "eps": v["net"] / b["shares"] * 1000,
                     "dps": v["dps"], "loans": v["loans"], "equity": v["equity"], "coc": v["prov"] / v["loans"] if v["prov"] is not None else None,
                     "roe": v["net"] / ((v["equity"] + prev["equity"]) / 2) if prev else v["net"] / v["equity"]})
        prev = v
    return rows


def quarters(b):
    """Riwayat per kuartal. Laporan berisi jumlah sejak Januari, jadi laba satu kuartal adalah selisih dengan periode sebelumnya."""
    q, rows = b.get("quarters", {}), []
    single = {}
    for p, r in q.items():
        before = {"net": 0, "nii": 0} if p[5:] == "03" else q.get(f"{p[:5]}{int(p[5:]) - 3:02d}", {})
        single[p] = {k: r[k] - before[k] if r.get(k) is not None and before.get(k) is not None else None for k in ("net", "nii")}
    grow = lambda a, c: a / c - 1 if a is not None and c else None
    for p, r in q.items():
        y, m = int(p[:4]), int(p[5:])
        last = f"{y - 1}-{m:02d}"
        prev = f"{y}-{m - 3:02d}" if m > 3 else f"{y - 1}-12"
        rows.append({**r, "period": p, "q": f"K{m // 3} {y}", "ytd": r["net"], **single[p], "qoq": grow(single[p]["net"], single.get(prev, {}).get("net")),
                     "yoy": grow(single[p]["net"], single.get(last, {}).get("net")), "loans_yoy": grow(r.get("loans"), q.get(last, {}).get("loans"))})
    return rows


def timeline(b, path):
    """Satu garis waktu: laporan tahunan, 12 bulan terakhir, lalu proyeksi. `kind` membedakan fakta dari perkiraan."""
    per, y0 = (lambda v: v / b["shares"] * 1000), base_year(b)
    now = {"year": y0, "kind": "12 bulan", "net": b["ttm"]["net"], "eps": per(b["ttm"]["net"]), "dps": None, "loans": b["loans"], "equity": b["equity"],
           "roe": b["ttm"]["net"] / b["equity"], "coc": b["metrics"]["coc"]}
    return [{**r, "kind": "aktual"} for r in past(b) if r["year"] < y0] + [now] + \
           [{"year": p["year"], "kind": "proyeksi", "net": p["net"], "eps": per(p["net"]), "dps": per(p["dividend"]), "loans": p["loans"], "equity": p["equity"], "roe": p["roe"], "coc": None} for p in path]


def ratios(b, macro):
    m = b["metrics"]
    mcap = b["price"] * b["shares"] / 1000
    ke = macro["rf"] + b["beta"] * macro["erp"]
    g = macro["terminal_growth"]
    pbv = mcap / b["equity"]
    years = sorted(b["history"])
    first, last = b["history"][years[0]][0], b["history"][years[-1]][0]
    return {**m, "roe": b["ttm"]["net"] / b["equity"], "per": mcap / b["ttm"]["net"], "pbv": pbv, "mcap": mcap,
            "ke": ke, "implied_roe": g + pbv * (ke - g), "payout": fixed(b)["payout"], "risk_margin": m["nim"] - m["coc"],
            "cagr": (last / first) ** (1 / (len(years) - 1)) - 1}


def score(r, qual):
    q = qual["scores"]
    parts = {
        "Profitabilitas": scale("roe", r["roe"]),
        "Kualitas aset": (scale("npl", r["npl"]) + scale("coc", r["coc"])) / 2,
        "Pendanaan": 0.6 * scale("casa", r["casa"]) + 0.4 * ldr_score(r["ldr"]),
        "Bisnis dan manajemen": (q["moat"] + q["management"] + q["strategy"]) / 3 * 10,
        "Modal": scale("car", r["car"]),
        "Margin setelah risiko": scale("risk_margin", r["risk_margin"]),
        "Pertumbuhan laba": scale("cagr", r["cagr"]),
    }
    total = sum(parts[k] * w for k, w in WEIGHTS.items()) / 100
    return {"total": round(total, 1), "parts": [{"name": k, "score": round(parts[k]), "weight": w} for k, w in WEIGHTS.items()]}


def defaults(b, scenario="dasar"):
    s, f = SCENARIOS[scenario], fixed(b)
    return {"growth": f["growth"] + s["growth"], "nim_change": s["nim"] * b["ttm"]["nii"] / b["assets"], "coc": f["coc_cycle"] * s["coc_mult"],
            "efficiency": s["eff"], "payout": f["payout"]}


def base_year(b):
    return int(b.get("ttm_end", "2026-09")[:4])


def simulate(b, macro, a, years, coc_shock=None, ke_add=0.0):
    """Proyeksi laba-rugi dan modal. Asumsi boleh berupa skalar atau array (Monte Carlo)."""
    t = b["ttm"]
    ke = macro["rf"] + b["beta"] * macro["erp"] + ke_add
    # Selisih pendapatan nonbunga dan biaya operasional dikalibrasi agar tahun dasar sama dengan laporan.
    other = (t["pretax"] + b["metrics"]["coc"] * b["loans"] - t["nii"]) / b["assets"]
    margin, keep = t["nii"] / b["assets"], t["net"] / t["pretax"]
    loans, assets, eq = b["loans"], b["assets"], b["equity"]
    density = (b["equity"] / b["metrics"]["car"]) / b["assets"]
    out, pv, ri = [], 0.0, 0.0
    for y in range(1, years + 1):
        g = a["growth"] + (LONG_GROWTH - a["growth"]) * (y - 1) / 9
        avg_l, avg_a = loans * (1 + g / 2), assets * (1 + g / 2)
        loans, assets = loans * (1 + g), assets * (1 + g)
        ramp = min(y / 3, 1)
        coc = b["metrics"]["coc"] + (a["coc"] - b["metrics"]["coc"]) * ramp
        if coc_shock is not None:
            coc = coc * coc_shock[y - 1]
        pre = (margin + a["nim_change"] * ramp) * avg_a + other * (1 - a["efficiency"] * ramp * np.sign(-other)) * avg_a - coc * avg_l
        net = pre * keep
        ri = net - ke * eq
        pv = pv + ri / (1 + ke) ** y
        need = CAR_FLOOR * density * assets
        div = np.clip(np.minimum(np.maximum(net, 0) * a["payout"], eq + net - need), 0, None)
        start = eq
        eq = eq + net - div
        out.append({"year": base_year(b) + y, "net": net, "equity": eq, "loans": loans, "dividend": div,
                    "roe": net / ((start + eq) / 2), "car": eq / (density * assets)})
    tail = ri * FADE / (1 + ke - FADE) / (1 + ke) ** years
    value = np.maximum((b["equity"] + pv + tail) / b["shares"] * 1000, 0)  # kerugian pemegang saham terbatas
    return out, value


def irr(price, divs, end):
    """Imbal hasil tahunan dari beli di `price`, menerima `divs` tiap tahun, lalu menjual di `end`. Bisa skalar atau array."""
    lo, hi = np.full(np.shape(end), -.99), np.full(np.shape(end), 3.0)
    for _ in range(50):
        mid = (lo + hi) / 2
        pv = sum(d / (1 + mid) ** (i + 1) for i, d in enumerate(divs)) + end / (1 + mid) ** len(divs)
        lo, hi = np.where(pv > price, mid, lo), np.where(pv > price, hi, mid)
    return (lo + hi) / 2


# Perubahan PER saat menjual dibanding PER sekarang
EXIT = {"pesimis": 0.8, "dasar": 1.0, "optimis": 1.15}


def investor(b, macro, path, mpath, exit_per, rng):
    """Tabel ala analis: EPS, dividen, nilai buku, harga, dan ROI bila membeli satu saham di harga sekarang."""
    per_share = lambda v: v / b["shares"] * 1000
    price, years, rows, cum = b["price"], len(path), [], 0.0
    prev = b["ttm"]["net"]
    for i, p in enumerate(path):
        eps, dps = per_share(p["net"]), per_share(p["dividend"])
        cum += dps
        end = max(eps, 0) * exit_per
        rows.append({"year": p["year"], "net": p["net"], "growth": p["net"] / prev - 1 if prev > 0 else None, "eps": eps, "pe": price / eps if eps > 0 else None, "dps": dps,
                     "bvps": per_share(p["equity"]), "roe": p["roe"], "price": end, "roi": (end + cum) / price - 1,
                     "annual": float(irr(price, [r["dps"] for r in rows] + [dps], end))})
        prev = p["net"]
    last, rf = rows[-1], macro["rf"]
    # PER saat menjual yang membuat hasilnya sama dengan memegang SBN
    need = price * (1 + rf) ** years - sum(r["dps"] * (1 + rf) ** (years - 1 - i) for i, r in enumerate(rows))
    n = len(mpath[-1]["net"])
    ends = np.maximum(per_share(mpath[-1]["net"]), 0) * exit_per * rng.lognormal(0, .25, n)
    sims = irr(price, [per_share(p["dividend"]) for p in mpath], ends)
    return {"rows": rows, "exit_per": exit_per, "per_now": price / per_share(b["ttm"]["net"]), "eps_now": per_share(b["ttm"]["net"]),
            "annual": last["annual"], "roi": last["roi"], "dividends": cum, "end_price": last["price"], "sbn": rf,
            "per_to_match_sbn": max(need, 0) / last["eps"] if last["eps"] > 0 else None,
            "range": [float(v) for v in np.percentile(sims, [10, 50, 90])], "below_sbn": float(np.mean(sims < rf)), "loss": float(np.mean(sims < 0))}


def project(ticker, scenario="dasar", years=10, overrides=None, banks=None, exit_per=None):
    banks = banks or load("banks.json")
    b, macro = banks["banks"][ticker], banks["macro"]
    a = {**defaults(b, scenario), **(overrides or {})}
    path, value = simulate(b, macro, a, years)
    n = 3000
    rng = np.random.default_rng(7)
    mc = {"growth": a["growth"] + rng.normal(0, 0.02, n), "nim_change": a["nim_change"] + rng.normal(0, 0.07 * b["ttm"]["nii"] / b["assets"], n),
          "coc": a["coc"] * rng.lognormal(0, 0.2, n), "efficiency": a["efficiency"] + rng.normal(0, 0.05, n), "payout": a["payout"]}
    shock = np.where(rng.random((years, n)) < 0.08, 2.2, 1.0)  # tahun krisis: peluang 8%, biaya kredit 2,2 kali
    mpath, mval = simulate(b, macro, mc, years, shock, rng.normal(0, 0.01, n))
    q = [10, 25, 50, 75, 90]
    fan = [{"year": p["year"], **{f"p{k}": float(v) for k, v in zip(q, np.percentile(p["net"], q))}} for p in mpath]
    clean = [{k: (float(v) if k != "year" else v) for k, v in p.items()} for p in path]
    net0 = b["ttm"]["net"]
    per_now = b["price"] * b["shares"] / 1000 / net0
    inv = investor(b, macro, clean, mpath, exit_per or per_now * EXIT[scenario], rng)
    return {"investor": inv, "consensus": b.get("consensus"), "ticker": ticker, "scenario": scenario, "years": years, "assumptions": {k: float(v) for k, v in a.items()},
            "base": {"net": net0, "price": b["price"], "year": base_year(b)}, "timeline": timeline(b, clean), "fixed": fixed(b), "past_src": b.get("annual_src"), "path": clean, "fan": fan, "value": float(value),
            "value_range": [float(v) for v in np.percentile(mval, [10, 50, 90])],
            "cagr": float((clean[-1]["net"] / net0) ** (1 / years) - 1) if clean[-1]["net"] > 0 else None,
            "profit_down_prob": float(np.mean(mpath[-1]["net"] < net0)),
            "dividends_per_share": sum(p["dividend"] for p in clean) / b["shares"] * 1000,
            "payout_cut": any(p["dividend"] < max(p["net"], 0) * a["payout"] * 0.99 for p in clean)}


def engine(b):
    """Pembagian setiap Rp100 pendapatan bunga bersih sampai menjadi laba."""
    t = b["ttm"]
    prov = b["metrics"]["coc"] * b["loans"]
    u = 100 / t["nii"]
    return {"nii": 100.0, "other": (t["pretax"] + prov - t["nii"]) * u, "provision": -prov * u,
            "tax": (t["net"] - t["pretax"]) * u, "net": t["net"] * u}


def lights(b, r, qual):
    """Lampu pantau: syarat yang harus tetap benar agar alasan memegang bank ini berlaku."""
    prev = (b.get("official") or {}).get("prev", {})
    pc = lambda v, d=1: f"{v * 100:.{d}f}%".replace(".", ",")
    was = lambda k: f", tahun lalu {pc(prev[k], 2)}" if prev.get(k) else ""
    level = lambda bad, watch: "bad" if bad else "watch" if watch else "ok"
    move = lambda k: r[k] / prev[k] - 1 if prev.get(k) else 0
    off = sum(p["status"] == "melenceng" for p in qual.get("promises", []))
    gap = r["implied_roe"] - r["roe"]
    return [
        {"name": "Laba di atas biaya modal", "state": level(r["roe"] < r["ke"] - .02, r["roe"] < r["ke"] + .02), "text": f"ROE {pc(r['roe'])}, biaya modal {pc(r['ke'])}."},
        {"name": "Modal cukup tebal", "state": level(r["car"] < .16, r["car"] < .185), "text": f"CAR {pc(r['car'])}{was('car')}. Batas waspada 18,5%."},
        {"name": "Kredit macet terkendali", "state": level(r["npl"] > .04, r["npl"] > .025 or move("npl") > .1), "text": f"NPL {pc(r['npl'], 2)}{was('npl')}. Batas waspada 2,5%."},
        {"name": "Margin bertahan", "state": level(move("nim") < -.12, move("nim") < -.04), "text": f"NIM {pc(r['nim'], 2)}{was('nim') or '. Pembanding resmi tahun lalu belum ada'}."},
        {"name": "Simpanan cukup untuk kredit", "state": level(r["ldr"] > 1, r["ldr"] > .92), "text": f"LDR {pc(r['ldr'])}{was('ldr')}. Batas waspada 92%."},
        {"name": "Janji manajemen ditepati", "state": level(off >= 3, off >= 1), "text": f"{off} janji melenceng dari {len(qual.get('promises', []))} yang dicatat."},
        {"name": "Harga tidak menuntut berlebihan", "state": level(gap > .04, gap > 0), "text": f"Harga menuntut ROE {pc(r['implied_roe'])}, sekarang {pc(r['roe'])}."},
    ]


def overview(banks=None):
    banks, qual = banks or load("banks.json"), load("qualitative.json")
    rows = []
    for t in TICKERS:
        b = banks["banks"][t]
        r = ratios(b, banks["macro"])
        runs = {s: project(t, s, 10, banks=banks) for s in SCENARIOS}
        vals, base = {s: p["value"] for s, p in runs.items()}, runs["dasar"]
        rows.append({"ticker": t, **{k: b[k] for k in ("name", "short", "owner", "price", "history", "notes", "ytd", "ttm")},
                     "ratios": r, "score": score(r, qual[t]), "qual": qual[t], "values": vals, "engine": engine(b),
                     "lights": lights(b, r, qual[t]), "official": b.get("official"), "consensus": b.get("consensus"), "timeline": base["timeline"], "payout": fixed(b)["payout"], "past_src": b.get("annual_src"), "quarters": quarters(b)})
    return {"as_of": banks["as_of"], "macro": banks["macro"], "banks": rows, "foreign": banks["foreign_ytd"],
            "glossary": load("glossary.json"), "weights": WEIGHTS}


def summary_text():
    o = overview()
    lines = [f"Telaah Bank, data per {o['as_of']}", ""]
    n = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    rp = lambda v: "Rp" + f"{v:,.0f}".replace(",", ".")
    for b in sorted(o["banks"], key=lambda x: -x["score"]["total"]):
        r, v = b["ratios"], b["values"]
        lines += [f"{b['ticker']} ({b['short']}): kualitas {b['score']['total']:.0f}/100",
                  f"ROE {n(r['roe']*100)}% | PBV {n(r['pbv'],2)}x | PER {n(r['per'])}x",
                  f"NPL {n(r['npl']*100)}% | CASA {n(r['casa']*100)}% | LDR {n(r['ldr']*100)}%",
                  f"Harga {rp(b['price'])}, nilai model {rp(v['pesimis'])} sampai {rp(v['optimis'])}"]
        off = [p["topic"] for p in b["qual"].get("promises", []) if p["status"] == "melenceng"]
        lines += [f"Melenceng dari janji: {'; '.join(off)}"] if off else []
        lines.append("")
    lines.append("Hasil model, bukan rekomendasi beli atau jual.")
    return "\n".join(lines)
