"""Agen valuasi: nilai intrinsik per saham dari empat metode, margin of safety, dan sensitivitasnya."""
import numpy as np

from . import market, model

SAFE = 0.25  # batas margin of safety yang dianggap tebal


def ddm(b, path, ke, g):
    """Nilai kini dividen 10 tahun ditambah nilai akhir, dalam Rp per saham."""
    per = lambda v: v / b["shares"] * 1000
    rows, pv = [], 0.0
    for i, p in enumerate(path, 1):
        f = 1 / (1 + ke) ** i
        rows.append({"year": p["year"], "net": p["net"], "dps": per(p["dividend"]), "factor": f, "pv": per(p["dividend"]) * f})
        pv += per(p["dividend"]) * f
    # Setelah tahun ke-10 keunggulan menyusut: ROE jangka panjang = titik tengah ROE terakhir dan biaya modal.
    roe = (path[-1]["roe"] + ke) / 2
    end = max(per(path[-1]["equity"]) * (roe - g) / (ke - g), 0)
    return {"rows": rows, "pv_dividends": pv, "terminal": end, "pv_terminal": end / (1 + ke) ** len(path), "roe_long": roe,
            "value": pv + end / (1 + ke) ** len(path)}


def verdict(price, low, mid, high):
    """Kedudukan harga terhadap nilai intrinsik. Margin of safety = (nilai - harga) / nilai."""
    mos = (mid - price) / mid if mid > 0 else None
    if mos is None or price > high:
        state = "above"
    elif price < low:
        state = "below"
    else:
        state = "around"
    return {"mos": mos, "state": state, "thick": mos is not None and mos >= SAFE, "mos_low": (low - price) / low if low > 0 else None}


def value(ticker, banks=None):
    banks = banks or market.live_banks()
    b, m = banks["banks"][ticker], banks["macro"]
    r = model.ratios(b, m)
    ke, g, price = r["ke"], m["terminal_growth"], b["price"]
    paths = {s: model.simulate(b, m, model.defaults(b, s), 10) for s in model.SCENARIOS}
    ri = {s: float(v) for s, (_, v) in paths.items()}
    path = [{k: float(v) if k != "year" else v for k, v in p.items()} for p in paths["dasar"][0]]
    d = {s: ddm(b, p, ke, g)["value"] for s, (p, _) in paths.items()}
    bvps, eps = b["equity"] / b["shares"] * 1000, b["ttm"]["net"] / b["shares"] * 1000
    fair_pbv = max((r["roe"] - g) / (ke - g), 0)
    peers = {t: model.ratios(banks["banks"][t], m)["per"] for t in model.TICKERS if t != ticker}
    peer = float(np.median(list(peers.values())))
    methods = [
        {"id": "ri", "name": "Laba di atas biaya modal", "value": ri["dasar"], "how": "Modal sekarang ditambah nilai kini laba yang melebihi biaya modal."},
        {"id": "ddm", "name": "Dividen masa depan (DDM)", "value": d["dasar"], "how": "Nilai kini dividen 10 tahun ditambah nilai bank sesudahnya."},
        {"id": "pbv", "name": "PBV wajar", "value": fair_pbv * bvps, "how": "ROE sekarang dianggap bertahan. (ROE − pertumbuhan) ÷ (biaya modal − pertumbuhan) × nilai buku."},
        {"id": "peer", "name": "PER bank lain", "value": peer * eps, "how": "Laba per saham dikali PER tengah empat bank lain."},
    ]
    # Nilai intrinsik hanya dari tiga metode berbasis laba dan modal bank itu sendiri; PER bank lain adalah harga pasar, jadi pembanding saja.
    own = [x["value"] for x in methods[:3]]
    mid, low, high = float(np.median(own)), min(own + [ri["pesimis"], d["pesimis"]]), max(own + [ri["optimis"], d["optimis"]])
    step = (-.01, -.005, 0, .005, .01)
    grid = []
    for dk in step:
        p, _ = model.simulate(b, m, model.defaults(b), 10, ke_add=dk)
        grid.append([ddm(b, p, ke + dk, g + dg)["value"] for dg in step])
    c = b.get("consensus") or {}
    return {"ticker": ticker, "short": b["short"], "price": price, "low": low, "mid": mid, "high": high, **verdict(price, low, mid, high),
            "buy_below": mid * (1 - SAFE), "safe": SAFE, "methods": methods, "scenarios": {"ri": ri, "ddm": d}, "ddm": ddm(b, path, ke, g),
            "grid": {"ke": [ke + x for x in step], "g": [g + x for x in step], "values": grid},
            "inputs": {"rf": m["rf"], "beta": b["beta"], "beta_market": betas().get(ticker), "erp": m["erp"], "ke": ke, "g": g, "roe": r["roe"], "bvps": bvps, "eps": eps,
                       "pbv": r["pbv"], "fair_pbv": fair_pbv, "per": r["per"], "peer_per": peer, "implied_roe": r["implied_roe"]},
            "target": {k: c.get(k) for k in ("target", "low", "high", "analysts", "date")}}


def betas():
    """Beta terukur: gerak mingguan saham terhadap IHSG, maksimal 5 tahun."""
    if not market.ready("history"):
        return {}  # jangan menahan halaman valuasi hanya untuk angka pembanding
    return market.cached("betas", 3600, _betas) or {}


def _betas():
    w = market.weekly()
    r = np.log(w[["ihsg", *model.TICKERS]]).diff().dropna()
    return {t: float(np.cov(r[t], r["ihsg"])[0, 1] / r["ihsg"].var()) for t in model.TICKERS}


def rate_impact(banks=None, step=.01):
    """Perubahan nilai model bila SBN 10 tahun naik satu poin, lewat biaya modal saja."""
    banks = banks or market.live_banks()
    out = {}
    for t in model.TICKERS:
        b, m = banks["banks"][t], banks["macro"]
        a = model.defaults(b)
        out[t] = float(model.simulate(b, m, a, 10, ke_add=step)[1] / model.simulate(b, m, a, 10)[1] - 1)
    return out


def all_banks():
    banks = market.live_banks()
    return {"as_of": banks["as_of"], "rows": [value(t, banks) for t in model.TICKERS]}
