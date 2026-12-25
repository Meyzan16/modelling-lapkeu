"""Agen diversifikasi: dampak bunga dan dolar ke tiap ticker, serta proyeksi portofolio kas, saham, dan obligasi dalam rupiah."""
import numpy as np

from . import market, model, valuation
from .market import weekly

BANKS = model.TICKERS
ASSETS = {  # kode: (nama, kelas, mata uang)
    "kas_idr": ("Kas rupiah", "Kas", "IDR"), "kas_usd": ("Kas dolar (BIL)", "Kas", "USD"),
    **{t: (market.STOCKS[t][0], "Saham", "IDR") for t in BANKS},
    "sbn10": ("SBN 10 tahun", "Obligasi", "IDR"), "IEF": ("Treasury AS 7–10 tahun (IEF)", "Obligasi", "USD"), "EMB": ("Obligasi negara berkembang (EMB)", "Obligasi", "USD"),
}
_even = lambda w: {t: w / len(BANKS) for t in BANKS}  # dibagi rata, supaya contoh tidak memihak satu bank
MIX = {"Bertahan": {"kas_idr": .3, "kas_usd": .1, **_even(.15), "sbn10": .3, "IEF": .1, "EMB": .05},
       "Seimbang": {"kas_idr": .15, "kas_usd": .05, **_even(.4), "sbn10": .2, "IEF": .1, "EMB": .1},
       "Bertumbuh": {"kas_idr": .05, "kas_usd": .05, **_even(.7), "sbn10": .1, "IEF": .05, "EMB": .05}}
# Asumsi yang tidak bisa diukur dari data terbuka, selalu ditampilkan di layar.
SBN_YIELD_VOL = .009  # gejolak yield SBN setahun; riwayat hariannya tidak terbuka
SBN_CORR = {"saham": .3, "fx": -.5}
# Variabel global: kode: (nama, guncangan contoh, "beda" untuk selisih atau "log" untuk persen)
DRIVERS = {"ust10": ("Treasury AS 10 tahun", 1.0, "beda"), "dxy": ("Indeks dolar", .05, "log"), "usdidr": ("Dolar terhadap rupiah", .10, "log"),
           "brent": ("Minyak Brent", .20, "log"), "gold": ("Emas", .10, "log"), "spx": ("Saham AS (S&P 500)", -.10, "log"), "vix": ("Indeks takut (VIX)", 10.0, "beda")}


def _ols(y, *xs):
    """Regresi linear dengan galat baku tahan heteroskedastisitas (HC1), karena gejolak pasar tidak seragam."""
    n = len(y)
    X = np.column_stack([np.ones(n), *xs])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    e = y - X @ beta
    inv = np.linalg.inv(X.T @ X)
    se = np.sqrt(np.diag(inv @ (X.T * e ** 2) @ X @ inv) * n / (n - X.shape[1]))
    return beta, beta / se, 1 - e @ e / ((y - y.mean()) @ (y - y.mean()))


def _returns(lr):
    """Return log dalam rupiah untuk aset yang punya riwayat harga terbuka."""
    fx = lr["usdidr"]
    return {**{t: lr[t] for t in BANKS}, "bank": np.log(np.exp(lr[list(BANKS)]).mean(axis=1, skipna=False)), "kas_usd": lr["BIL"] + fx, "IEF": lr["IEF"] + fx, "EMB": lr["EMB"] + fx}


def actual():
    return market.cached("actual", 1800, _actual)


def _actual():
    """Gerak pasar yang benar-benar terjadi, dan bagian yang dijelaskan variabel global.

    Kepekaan dihitung bersama untuk semua variabel sekaligus, jadi bagian tiap variabel bisa dijumlahkan tanpa hitung ganda."""
    w = weekly()
    lr = np.log(w).diff()
    x = np.column_stack([w[k].diff() if v[2] == "beda" else lr[k] for k, v in DRIVERS.items()])
    d = market.history()
    fits = {}
    for a, y in _returns(lr).items():
        ok = np.isfinite(x).all(axis=1) & y.notna().to_numpy()
        if ok.sum() < 100:
            raise ValueError("Riwayat terlalu pendek")
        b, t, r2 = _ols(y[ok].to_numpy(), *x[ok].T)
        fits[a] = (b[1:], t[1:], r2)
    out = {"date": str(d.index[-1])[:10], "r2": {a: float(f[2]) for a, f in fits.items()}, "t": {k: {a: float(f[1][i]) for a, f in fits.items()} for i, k in enumerate(DRIVERS)}, "windows": {}}
    full = d.ffill()
    for name, months in market.WINDOWS:
        i = market.back(d.index, months)
        z, a0 = full.iloc[-1], full.iloc[i]
        gross = z / a0
        mv = np.array([z[k] - a0[k] if v[2] == "beda" else np.log(gross[k]) for k, v in DRIVERS.items()])
        real = {**{t: gross[t] for t in BANKS}, "bank": gross[list(BANKS)].mean(), **{k: gross[f] * gross["usdidr"] for k, f in (("kas_usd", "BIL"), ("IEF", "IEF"), ("EMB", "EMB"))}}
        parts, total = {k: {} for k in DRIVERS}, {}
        for a, (b, _, _) in fits.items():
            c = b * mv
            total[a] = float(np.expm1(c.sum()))
            scale = total[a] / c.sum() if abs(c.sum()) > 1e-12 else 1.0  # dari return log ke persen biasa
            for k, v in zip(DRIVERS, c):
                parts[k][a] = float(v * scale)
        out["windows"][name] = {"since": str(d.index[i])[:10], "move": {k: float(m if DRIVERS[k][2] == "beda" else np.expm1(m)) for k, m in zip(DRIVERS, mv)},
                                "real": {k: float(v - 1) for k, v in real.items()}, "parts": parts, "total": total}
    return out


def bonds():
    """SBN dan Treasury AS bertenor sama, hasil setahun dalam rupiah bila yield tetap, pada tiga laju dolar yang nyata atau netral."""
    m, a = market.macro(), assumptions()
    pace = {"neutral": a["fx_neutral"], "past5": a["fx_past"], "year": (actual() or {}).get("windows", {}).get("y1", {}).get("move", {}).get("usdidr")}
    rows = []
    for t in (1, 2, 5, 10, 20, 30):
        us, idn = (market.at(m.get(k, {}).get("data", {}).get("curve", []), t) for k in ("ust", "sbn"))
        if us is None or idn is None:
            continue
        rows.append({"tenor": t, "ust": us, "sbn": idn, "dur_ust": par_duration(us, t), "dur_sbn": par_duration(idn, t), "breakeven": (1 + idn) / (1 + us) - 1,
                     "idr": {k: (1 + us) * (1 + v) - 1 for k, v in pace.items() if v is not None}})
    if not rows:
        raise RuntimeError("Kurva obligasi belum lengkap. Coba lagi sebentar lagi.")
    return {"pace": pace, "rows": rows}


def drivers():
    return market.cached("drivers", 3600, _drivers)


def _drivers():
    """Dampak tiap variabel secara terpisah, dalam rupiah. Gerak lain yang biasanya ikut terjadi sudah termasuk di dalamnya."""
    w = weekly()
    lr = np.log(w).diff()
    ret, out = _returns(lr), {}
    for k, (name, size, kind) in DRIVERS.items():
        x = w[k].diff() if kind == "beda" else lr[k]
        step = size if kind == "beda" else np.log1p(size)
        hit = {}
        for a, y in ret.items():
            ok = (x.notna() & y.notna()).to_numpy()
            if ok.sum() < 100:
                continue
            xs, ys = x[ok].to_numpy(), y[ok].to_numpy()
            b, t, r2 = _ols(ys, xs)
            bad = xs * np.sign(size) >= np.quantile(xs * np.sign(size), .9)  # 10% minggu dengan gerak paling tajam ke arah guncangan
            hit[a] = {"effect": float(np.exp(b[1] * step) - 1), "ratio": float(np.exp(b[1] * (1 if kind == "beda" else np.log(1.01))) - 1), "t": float(t[1]), "r2": float(r2), "weeks": int(ok.sum()),
                      "sharp": float(np.expm1(ys[bad]).mean()), "sharp_down": float((ys[bad] < 0).mean()), "other": float(np.expm1(ys[~bad]).mean()), "sharp_n": int(bad.sum()),
                      "sharp_move": float(xs[bad].mean() if kind == "beda" else np.expm1(xs[bad]).mean())}
        out[k] = {"name": name, "size": size, "kind": kind, "hit": hit}
    return out


def togetherness():
    """Korelasi mingguan antarbank: makin dekat 1, makin sedikit manfaat menyebar dana di antara kelimanya."""
    c = np.log(weekly()[list(BANKS)]).diff().dropna().corr()
    pairs = [(a, b, float(c.loc[a, b])) for i, a in enumerate(BANKS) for b in BANKS[i + 1:]]
    return {"matrix": {a: {b: float(c.loc[a, b]) for b in BANKS} for a in BANKS}, "mean": float(np.mean([p[2] for p in pairs]))}


def sbn_hit(step=.01):
    """Bila yield SBN naik satu poin: obligasi lewat durasi, bank lewat biaya modal di model valuasi."""
    d = par_duration(market.facts()["sbn10"])
    return {"sbn10": -d * step + .6 * d ** 2 * step ** 2, "duration": d, "banks": market.cached("rate_hit", 3600, lambda: valuation.rate_impact(step=.01))}


def sensitivity():
    return market.cached("sens", 3600, _sensitivity)


def _sensitivity():
    """Regresi return mingguan terhadap perubahan yield Treasury 10 tahun dan USD/IDR, maksimal 5 tahun."""
    w = weekly()
    dy, fx = w["ust10"].diff(), np.log(w["usdidr"]).diff()
    out = []
    names = {**market.STOCKS, **market.FUNDS}
    for t in names:
        if t not in w:
            continue
        y = np.log(w[t]).diff()
        ok = (y.notna() & dy.notna() & fx.notna()).to_numpy()
        n = int(ok.sum())
        if n < 100:
            continue
        Y = y[ok].to_numpy()
        beta, tv, r2 = _ols(Y, dy[ok].to_numpy(), fx[ok].to_numpy())
        yr = w[t].dropna()
        out.append({"ticker": t, "name": names[t][0], "sector": names[t][1], "usd": t in market.FUNDS,
                    "rate": float(beta[1]), "rate_t": float(tv[1]), "fx": float(beta[2]), "fx_t": float(tv[2]), "r2": float(r2), "weeks": n,
                    "vol": float(Y.std() * np.sqrt(52)), "y1": float(yr.iloc[-1] / yr.iloc[market.back(yr.index, 12)] - 1)})
    return out


def par_duration(y, years=10, freq=2):
    """Durasi modifikasi obligasi yang kuponnya sama dengan yield."""
    return (1 - (1 + y / freq) ** (-freq * years)) / y


def _yields():
    import yfinance as yf
    out = {}
    for t in ("EMB",):
        i = yf.Ticker(t).info
        out[t] = {"yield": i.get("yield") or i.get("trailingAnnualDividendYield")}
    if not all(v["yield"] and 0 < v["yield"] < .2 for v in out.values()):
        raise ValueError("Yield dana tidak lengkap")
    return out


def assumptions(fx=None, erp=None):
    """Perkiraan hasil per tahun dalam rupiah. Kas dan obligasi memakai yield hari ini; saham bank memakai yield SBN ditambah premi risiko dikali beta terukur."""
    f, y, d = market.facts(), market.cached("yields", 12 * 3600, _yields), market.history()
    if not y or d is None or not all(f.get(k) for k in ("sbn10", "sbn_short", "ust10", "ust3m", "infl", "us_infl")):
        raise RuntimeError("Data suku bunga atau harga belum lengkap. Coba lagi sebentar lagi.")
    rate = d["usdidr"].dropna()
    past = float((rate.iloc[-1] / rate.iloc[0]) ** (365.25 / (rate.index[-1] - rate.index[0]).days) - 1)
    # Bawaan netral: pelemahan rupiah yang membuat obligasi dolar dan SBN memberi hasil sama.
    neutral = (1 + f["sbn10"]) / (1 + f["ust10"]) - 1
    fx = neutral if fx is None else fx
    erp = model.load("banks.json")["macro"]["erp"] if erp is None else erp
    beta = valuation.betas()
    local = {"kas_idr": (f["sbn_short"], f"SBN tenor terpendek {f['sbn_short']:.2%}"), "kas_usd": (f["ust3m"], f"Treasury 3 bulan {f['ust3m']:.2%}"),
             "sbn10": (f["sbn10"], f"Yield SBN 10 tahun {f['sbn10']:.2%}"), "IEF": (f["ust10"], f"Yield Treasury 10 tahun {f['ust10']:.2%}"),
             "EMB": (y["EMB"]["yield"], f"Yield distribusi dana {y['EMB']['yield']:.2%}, belum dikurangi risiko gagal bayar"),
             **{t: (f["sbn10"] + beta[t] * erp, f"SBN {f['sbn10']:.2%} + beta {beta[t]:.2f} × premi {erp:.1%}") for t in BANKS}}
    ret = {k: (1 + v) * (1 + (fx if ASSETS[k][2] == "USD" else 0)) - 1 for k, (v, _) in local.items()}
    return {"fx": fx, "fx_neutral": neutral, "fx_past": past, "fx_from": str(rate.index[0])[:10], "local": {k: v[0] for k, v in local.items()}, "why": {k: v[1].replace(".", ",") for k, v in local.items()}, "ret": ret,
            "erp": erp}


def risk():
    """Kovarians tahunan return rupiah dari riwayat mingguan. SBN memakai asumsi gejolak yield."""
    w = weekly()
    lr = np.log(w).diff()
    fx = lr["usdidr"]
    keys = list(ASSETS)
    cols = {"kas_usd": lr["BIL"] + fx, **{t: lr[t] for t in BANKS}, "IEF": lr["IEF"] + fx, "EMB": lr["EMB"] + fx}
    m = np.column_stack([cols[k] for k in cols] + [fx])
    m = m[np.isfinite(m).all(axis=1)]
    c = np.cov(m.T) * 52
    names = list(cols) + ["fx"]
    sd = np.sqrt(np.diag(c))
    corr = c / np.outer(sd, sd)
    svol = par_duration(market.facts()["sbn10"]) * SBN_YIELD_VOL
    n = len(keys)
    C, S = np.eye(n), np.zeros(n)
    for i, a in enumerate(keys):
        S[i] = 0.002 if a == "kas_idr" else svol if a == "sbn10" else sd[names.index(a)]
        for j, b in enumerate(keys):
            if i == j or "kas_idr" in (a, b):
                continue
            if "sbn10" in (a, b):
                o = b if a == "sbn10" else a
                C[i, j] = SBN_CORR["saham"] if o in BANKS else SBN_CORR["fx"] * corr[names.index(o), names.index("fx")]
            else:
                C[i, j] = corr[names.index(a), names.index(b)]
    val, vec = np.linalg.eigh(C)  # pastikan matriks tetap sah setelah asumsi disisipkan
    C = vec @ np.diag(np.clip(val, 1e-6, None)) @ vec.T
    C /= np.sqrt(np.outer(np.diag(C), np.diag(C)))
    return keys, S, C, len(m)


def shock(us=0.0, sbn=0.0, fx=0.0):
    """Dampak seketika. us dan sbn dalam poin persentase desimal (0.01 = 1 poin), fx kenaikan dolar."""
    s = {x["ticker"]: x for x in sensitivity() or []}
    lfx = np.log1p(fx)
    h = sbn_hit()
    dur = h["duration"]
    fund = lambda t: float(np.exp(s[t]["rate"] * us * 100 + s[t]["fx"] * lfx + lfx) - 1)
    return {"kas_idr": 0.0, "kas_usd": fx,
            # Bank: kepekaan terukur terhadap bunga AS dan dolar, ditambah dampak SBN lewat biaya modal di model valuasi.
            **{t: float(np.exp(s[t]["rate"] * us * 100 + s[t]["fx"] * lfx) * (1 + h["banks"][t]) ** (sbn * 100) - 1) for t in BANKS},
            "sbn10": -dur * sbn + .6 * dur ** 2 * sbn ** 2, "IEF": fund("IEF"), "EMB": fund("EMB")}


def portfolio(weights, years=10, amount=100.0, fx=None, us=0.0, sbn=0.0, usd=0.0, erp=None):
    a = assumptions(fx, erp)
    keys, S, C, n = risk()
    w = np.array([weights.get(k, 0.0) for k in keys])
    if w.sum() <= 0:
        raise RuntimeError("Isi bobot sedikitnya satu aset.")
    w = w / w.sum()
    hit = shock(us, sbn, usd)
    start = amount * (1 + float(w @ [hit[k] for k in keys]))
    r = np.array([a["ret"][k] for k in keys])
    rng = np.random.default_rng(11)
    L = np.linalg.cholesky(C + 1e-9 * np.eye(len(keys)))
    v, path = np.full(4000, start), [{"year": 0, "p10": start, "p50": start, "p90": start}]
    worst = np.zeros(4000)
    for t in range(1, years + 1):  # bobot dikembalikan ke target tiap tahun
        z = rng.standard_normal((4000, len(keys))) @ L.T
        gross = np.exp(np.log1p(r) - S ** 2 / 2 + z * S)
        g = gross @ w
        v = v * g
        worst = np.minimum(worst, g - 1)
        p = np.percentile(v, [10, 50, 90])
        path.append({"year": t, "p10": float(p[0]), "p50": float(p[1]), "p90": float(p[2])})
    cov = np.outer(S, S) * C
    infl = (1 + market.facts()["infl"]) ** years
    contrib = w * (cov @ w)
    return {"weights": dict(zip(keys, map(float, w))), "path": path, "expected": float(w @ r), "vol": float(np.sqrt(w @ cov @ w)), "shock": hit, "shock_total": start / amount - 1,
            "loss_prob": float(np.mean(v < amount)), "below_infl": float(np.mean(v < amount * infl)), "bad_year": float(np.percentile(worst, 10)),
            "risk_share": dict(zip(keys, map(float, contrib / contrib.sum()))), "assumptions": a, "vols": dict(zip(keys, map(float, S))), "weeks": n,
            "stock_risk": float(sum(x for k, x in zip(keys, contrib / contrib.sum()) if k in BANKS)),
            "usd_share": float(sum(x for k, x in zip(keys, w) if ASSETS[k][2] == "USD"))}
