"""Data pasar dan ekonomi dari sumber terbuka: Yahoo, Bank Indonesia, PHEI, New York Fed, BLS, Departemen Keuangan AS, dan RSS media."""
import csv
import html
import io
import json
import math
import re
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime

from . import model

BULAN = {m: i + 1 for i, m in enumerate("januari februari maret april mei juni juli agustus september oktober november desember".split())}
# kode: (simbol Yahoo, nama, desimal, satuan)
LIVE = {"ihsg": ("^JKSE", "IHSG", 0, ""), "usdidr": ("IDR=X", "USD/IDR", 0, "Rp"), "dxy": ("DX-Y.NYB", "Indeks dolar", 2, ""), "ust10": ("^TNX", "Treasury AS 10 th", 2, "%"),
        "spx": ("^GSPC", "S&P 500", 0, ""), "brent": ("BZ=F", "Minyak Brent", 2, "US$"), "gold": ("GC=F", "Emas", 0, "US$"), "vix": ("^VIX", "Indeks takut (VIX)", 2, "")}
STOCKS = {"BBCA": ("BCA", "Bank"), "BBRI": ("BRI", "Bank"), "BMRI": ("Mandiri", "Bank"), "BBNI": ("BNI", "Bank"), "BBTN": ("BTN", "Bank")}  # dana saham hanya untuk Himbara dan BCA
FUNDS = {"BIL": ("Treasury 1–3 bulan", "Kas USD"), "SHY": ("Treasury 1–3 tahun", "Obligasi USD"), "IEF": ("Treasury 7–10 tahun", "Obligasi USD"), "TLT": ("Treasury 20+ tahun", "Obligasi USD"),
         "LQD": ("Korporasi AS layak investasi", "Obligasi USD"), "EMB": ("Pemerintah negara berkembang", "Obligasi USD")}
FEEDS = {"Bank sentral AS": "https://www.federalreserve.gov/feeds/press_monetary.xml", "BBC Bisnis": "https://feeds.bbci.co.uk/news/business/rss.xml",
         "BBC Dunia": "https://feeds.bbci.co.uk/news/world/rss.xml", "The Guardian": "https://www.theguardian.com/business/rss",
         "CNBC Indonesia": "https://www.cnbcindonesia.com/market/rss", "CNN Indonesia": "https://www.cnnindonesia.com/ekonomi/rss", "Antara": "https://www.antaranews.com/rss/ekonomi.xml"}
TOPICS = {"Bunga dan bank sentral": r"suku bunga|bi[- ]rate|the fed\b|federal reserve|\bfomc\b|interest rates?|rate (?:cut|hike|rise)|bank sentral|central bank|bank indonesia|\becb\b|inflasi|inflation",
          "Rupiah dan dolar": r"rupiah|dolar|\bdollar|\bkurs\b|currency|\byuan\b|\byen\b|devisa", "Obligasi": r"obligasi|\bsbn\b|surat utang|sukuk|\bbonds?\b|treasur(?:y|ies)|\byields?\b|\bgilts?\b",
          "Saham": r"\bihsg\b|saham|\bstocks?\b|\bshares (?:in|of|fall|fell|rise|rose|jump|surge|drop|slump|tumble|slide)|wall street|bursa|\bipo\b|nasdaq|ftse|\bemiten\b", "Bank BUMN dan BCA": r"\bbca\b|\bbbca\b|\bbri\b|\bbbri\b|bank mandiri|\bbmri\b|\bbni\b|\bbbni\b|\bbtn\b|\bbbtn\b|himbara|danantara",
          "Energi dan komoditas": r"minyak|\boil\b|\bopec|\bgas\b|batu ?bara|\bcoal\b|\bemas\b|\bgold\b|nikel|nickel|\bcpo\b|sawit|tembaga|copper",
          "Geopolitik dan dagang": r"tarif|\btariffs?\b|\bperang\b|\bwar\b|sanksi|(?<!-)\bsanctions?|trade (?:deal|war|talks|truce)|\bchina\b|\btiongkok\b|\biran\b|\brussia|\brusia\b|ukrain|israel|timur tengah|middle east"}

_mem, _locks, _guard = {}, {}, threading.Lock()


def cached(key, seconds, fn):
    """Simpan hasil di memori. Bila sumber gagal, pakai hasil terakhir."""
    with _guard:
        lock = _locks.setdefault(key, threading.RLock())  # sumber lambat tidak menahan sumber lain
    with lock:
        t, v = _mem.get(key, (0, None))
        if time.time() - t < seconds:
            return v
        try:
            v = fn()
        except Exception as e:
            print(f"{key} gagal: {type(e).__name__}: {str(e)[:200]}", flush=True)
            if v is None:
                _mem[key] = (time.time() - seconds + 60, None)  # coba lagi semenit kemudian
                return None
        _mem[key] = (time.time(), v)
        return v


def ready(key):
    return _mem.get(key, (0, None))[1] is not None


def fetch(url, limit=5_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": "TelaahBank/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read(limit)


def _ok(v, lo, hi):
    if not (math.isfinite(v) and lo <= v <= hi):
        raise ValueError(f"Nilai {v} di luar kisaran wajar")
    return v


# ---------- harga berjalan ----------
def quotes():
    return cached("quotes", 30, _quotes) or {}


def _quotes():
    from yfinance.data import YfData
    sym = {v[0]: k for k, v in LIVE.items()} | {t + ".JK": t for t in STOCKS} | {t: t for t in FUNDS}
    raw = YfData().get_raw_json("https://query1.finance.yahoo.com/v7/finance/quote", params={"symbols": ",".join(sym)})
    out = {}
    for q in raw["quoteResponse"]["result"]:
        p, k = q.get("regularMarketPrice"), sym.get(q["symbol"])
        if k and p and p > 0:
            out[k] = {"price": p, "change": q.get("regularMarketChange"), "pct": (q.get("regularMarketChangePercent") or 0) / 100,
                      "time": q.get("regularMarketTime"), "delay": q.get("exchangeDataDelayedBy"), "state": q.get("marketState")}
    if not out:
        raise ValueError("Yahoo tidak mengirim harga")
    for k in sym.values():  # simbol yang sesaat hilang dari jawaban Yahoo memakai harga terakhirnya
        if k not in out and (last := _last.get(k) or _closing(k)):
            out[k] = last
    _last.update(out)
    return out


_last = {}


def _closing(k):
    """Penutupan harian terakhir, dipakai hanya bila riwayat sudah diunduh."""
    d = _mem.get("history", (0, None))[1]
    if d is None or k not in d or len(s := d[k].dropna()) < 2:
        return None
    a, b = float(s.iloc[-2]), float(s.iloc[-1])
    return {"price": b, "change": b - a, "pct": b / a - 1, "time": int(s.index[-1].timestamp()), "delay": None, "state": "CLOSED"}


def live_banks():
    """Data bank dengan harga saham terbaru."""
    b, q = model.load("banks.json"), quotes()
    if all(t in q for t in model.TICKERS):
        for t in model.TICKERS:
            b["banks"][t]["price"] = q[t]["price"]
        b["as_of"] = datetime.fromtimestamp(min(q[t]["time"] for t in model.TICKERS)).isoformat(timespec="minutes")
    return b


def history():
    """Harga penutupan harian 5 tahun, disesuaikan dividen."""
    return cached("history", 3600, _history)


def _history():
    import yfinance as yf
    names = {v[0]: k for k, v in LIVE.items()} | {t + ".JK": t for t in STOCKS} | {t: t for t in FUNDS}
    d = yf.download(list(names), period="5y", interval="1d", progress=False, auto_adjust=True)["Close"].rename(columns=names)
    d = d[d.index.dayofweek < 5].ffill(limit=5)
    if d["ihsg"].count() < 500:
        raise ValueError("Riwayat harga tidak lengkap")
    d["usdidr"] = clean(d["usdidr"])
    return d


def clean(s, limit=.015):
    """Buang lonjakan palsu: titik yang menyimpang lebih dari 1,5% dari nilai tengah 21 hari di sekitarnya. Dua hari terakhir dibiarkan."""
    mid = s.rolling(21, center=True, min_periods=5).median()
    bad = (s / mid - 1).abs() > limit
    bad.iloc[-2:] = False
    return s.mask(bad).ffill()


def weekly():
    """Penutupan mingguan, tanpa minggu yang belum selesai."""
    d = history()
    if d is None:
        raise RuntimeError("Riwayat harga belum bisa diambil. Coba lagi sebentar lagi.")
    return d.resample("W-FRI").last().iloc[:-1]


def series(key):
    d = history()
    if d is None or key not in d:
        return []
    s = d[key].dropna()
    return [[str(i)[:10], round(float(v), 4)] for i, v in s.items()]


WINDOWS = (("m1", 1), ("m3", 3), ("y1", 12))


def back(index, months):
    """Posisi hari bursa terakhir pada atau sebelum tanggal `months` bulan lalu; None bila riwayat tidak sepanjang itu."""
    import pandas as pd
    i = index.searchsorted(index[-1] - pd.DateOffset(months=months), side="right") - 1
    return None if i < 0 else int(i)


def moves(key):
    """Perubahan 1 bulan, 3 bulan, dan 1 tahun. Untuk yield dalam poin persentase, selain itu dalam persen."""
    d = history()
    if d is None or key not in d:
        return {}
    s = d[key].dropna()
    diff = key == "ust10"
    out = {}
    for name, n in WINDOWS:
        i = back(s.index, n)
        if i is not None:
            a, b = float(s.iloc[i]), float(s.iloc[-1])
            out[name] = (b - a) / 100 if diff else b / a - 1
    return out


# ---------- suku bunga dan ekonomi ----------
def tables(raw):
    text = raw.decode("utf-8", "replace")
    cell = lambda c: re.sub(r"[\s\u200b]+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
    return [[[cell(c) for c in re.findall(r"<t[dh].*?</t[dh]>", r, re.S | re.I)] for r in re.findall(r"<tr.*?</tr>", t, re.S | re.I)]
            for t in re.findall(r"<table.*?</table>", text, re.S | re.I)]


def idnum(s):
    return float(re.sub(r"[^\d,\-]", "", s).replace(",", "."))


def iddate(s):
    p = s.lower().split()
    return date(int(p[-1]), BULAN[p[-2]], int(p[0]) if len(p) == 3 else 1).isoformat()


def _bi(url, lo, hi, scale):
    for t in tables(fetch(url)):
        rows = []
        for r in t:
            try:
                r = [c for c in r if c]
                i = next(i for i, c in enumerate(r) if re.fullmatch(r"(?:\d{1,2} )?[A-Za-z]+ 20\d\d", c))
                rows.append([iddate(r[i]), round(_ok(idnum(r[i + 1]) * scale, lo, hi), 6)])
            except (StopIteration, KeyError, ValueError, IndexError):
                continue
        if len(rows) >= 2:
            return sorted(rows)
    raise ValueError("Tabel BI tidak ditemukan")


def _phei():
    pts = {}
    for t in tables(fetch("https://www.phei.co.id/Data/HPW-dan-Imbal-Hasil")):
        if t and t[0][:2] == ["Tenor Year", "Today"]:
            for r in t[1:]:
                try:
                    pts[idnum(r[0])] = [_ok(idnum(r[1]) / 100, .01, .25), idnum(r[2]) / 100]
                except (ValueError, IndexError):
                    continue
    if 10.0 not in pts:
        raise ValueError("Kurva SBN tidak terbaca")
    return {"curve": [[k, *v] for k, v in sorted(pts.items())]}


def _treasury():
    for y in (date.today().year, date.today().year - 1):
        raw = fetch(f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{y}/all?type=daily_treasury_yield_curve&field_tdr_date_value={y}&page&_format=csv")
        rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
        if rows:
            r = rows[0]
            ten = {"1 Mo": 1 / 12, "3 Mo": .25, "6 Mo": .5, "1 Yr": 1, "2 Yr": 2, "3 Yr": 3, "5 Yr": 5, "7 Yr": 7, "10 Yr": 10, "20 Yr": 20, "30 Yr": 30}
            m, d, yy = r["Date"].split("/")
            return {"date": f"{yy}-{m}-{d}", "curve": [[t, _ok(float(r[k]) / 100, -.02, .2)] for k, t in ten.items() if r.get(k)]}
    raise ValueError("Kurva Treasury kosong")


def _fed():
    """Batas atas target bunga The Fed, dari data harian New York Fed."""
    t = date.today()
    raw = fetch(f"https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate={t.year - 5}-01-01&endDate={t.isoformat()}")
    r = sorted((x["effectiveDate"], x["targetRateTo"] / 100) for x in json.loads(raw)["refRates"] if x.get("targetRateTo") is not None)
    steps = [list(x) for i, x in enumerate(r) if i in (0, len(r) - 1) or x[1] != r[i - 1][1]]
    return {"rate": _ok(r[-1][1], 0, .2), "date": r[-1][0], "history": steps}


def _uscpi():
    """Inflasi AS setahun, dari indeks harga konsumen BLS."""
    data = json.loads(fetch("https://api.bls.gov/publicAPI/v1/timeseries/data/CUUR0000SA0"))["Results"]["series"][0]["data"]
    v = {(int(x["year"]), int(x["period"][1:])): float(x["value"]) for x in data if x["period"] != "M13" and re.fullmatch(r"[\d.]+", x["value"])}
    y, m = max(v)
    return {"yoy": _ok(v[y, m] / v[y - 1, m] - 1, -.05, .2), "date": f"{y}-{m:02d}-01"}


SOURCES = {
    "bi_rate": ("BI-Rate", "Bank Indonesia", "https://www.bi.go.id/id/statistik/indikator/bi-rate.aspx", lambda u: {"rows": _bi(u, .02, .2, .01)}),
    "jisdor": ("Kurs JISDOR", "Bank Indonesia", "https://www.bi.go.id/id/statistik/informasi-kurs/jisdor/default.aspx", lambda u: {"rows": _bi(u, 8000, 40000, 1)}),
    "inflasi": ("Inflasi Indonesia", "Bank Indonesia", "https://www.bi.go.id/id/statistik/indikator/data-inflasi.aspx", lambda u: {"rows": _bi(u, -.03, .2, .01)}),
    "sbn": ("Kurva SBN", "PHEI", "https://www.phei.co.id/Data/HPW-dan-Imbal-Hasil", lambda u: _phei()),
    "ust": ("Kurva Treasury AS", "Departemen Keuangan AS", "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_yield_curve", lambda u: _treasury()),
    "fed": ("Bunga The Fed", "New York Fed", "https://www.newyorkfed.org/markets/reference-rates/effr", lambda u: _fed()),
    "uscpi": ("Inflasi AS", "BLS", "https://www.bls.gov/cpi/", lambda u: _uscpi()),
}


def refresh_macro():
    """Ambil semua sumber. Yang gagal memakai nilai terakhir beserta tanggal lamanya."""
    try:
        old = model.load("macro.json")
    except FileNotFoundError:
        old = {}
    out, bad = {}, []
    for k, (name, src, url, fn) in SOURCES.items():
        try:
            out[k] = {"data": fn(url), "fetched": datetime.now().isoformat(timespec="minutes"), "ok": True}
        except Exception as e:
            bad.append(name)
            if k in old:
                out[k] = {**old[k], "ok": False, "error": str(e)[:120]}
    model.save("macro.json", out)
    b = model.load("banks.json")  # biaya modal di model bank ikut angka resmi terbaru
    m = facts(out)
    b["macro"].update({k: m[v] for k, v in (("rf", "sbn10"), ("bi_rate", "bi")) if m.get(v)})
    b["macro"]["note"] = "SBN 10 tahun dari PHEI, BI-Rate dari Bank Indonesia. Premi risiko dan beta adalah asumsi model."
    model.save("banks.json", b)
    return bad


def macro():
    try:
        return model.load("macro.json")
    except FileNotFoundError:
        return {}


def at(curve, tenor):
    return next((r[1] for r in curve if abs(r[0] - tenor) < .01), None)


def facts(m=None):
    """Angka kunci hasil bacaan dan turunannya."""
    m = m if m is not None else macro()
    g = lambda k: m.get(k, {}).get("data", {})
    f = {}
    for k, n in (("bi_rate", "bi"), ("jisdor", "jisdor"), ("inflasi", "infl")):
        if rows := g(k).get("rows"):
            f[n], f[n + "_date"] = rows[-1][1], rows[-1][0]
            f[n + "_prev"], f[n + "_prev_date"] = rows[-2][1], rows[-2][0]
    if c := g("sbn").get("curve"):
        f["sbn10"], f["sbn_short"], f["sbn_date"] = at(c, 10), c[0][1], m["sbn"]["fetched"][:10]
        f["sbn10_prev"] = next(r[2] for r in c if r[0] == 10)
    if c := g("ust").get("curve"):
        f["ust10"], f["ust3m"], f["ust2"], f["ust_date"] = at(c, 10), at(c, .25), at(c, 2), g("ust")["date"]
    if g("fed"):
        f["fed"], f["fed_date"] = g("fed")["rate"], g("fed")["date"]
    if g("uscpi"):
        f["us_infl"], f["us_infl_date"] = g("uscpi")["yoy"], g("uscpi")["date"]
    d = lambda a, b: f[a] - f[b] if f.get(a) is not None and f.get(b) is not None else None
    f.update(real_id=d("bi", "infl"), real_us=d("fed", "us_infl"), gap_policy=d("bi", "fed"), gap10=d("sbn10", "ust10"), slope_us=d("ust10", "ust2"))
    return f


# ---------- berita ----------
def news():
    return cached("news", 600, _news) or {"items": [], "failed": list(FEEDS)}


def _parse_feed(name, raw):
    out = []
    for it in ET.fromstring(raw).iter("item"):
        title = html.unescape((it.findtext("title") or "").strip())
        link = (it.findtext("link") or "").strip()
        try:
            when = parsedate_to_datetime(it.findtext("pubDate") or "")
        except (TypeError, ValueError):
            continue
        if not title or not link.startswith("https://"):
            continue
        when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        tags = [t for t, rx in TOPICS.items() if re.search(rx, title, re.I)]
        out.append({"title": title[:220], "url": link, "source": name, "time": when.astimezone(timezone.utc).isoformat(timespec="minutes"), "topics": tags})
    return out


def _news():
    items, failed, seen = [], [], set()
    for name, url in FEEDS.items():
        try:
            got = _parse_feed(name, fetch(url))
        except Exception:
            failed.append(name)
            continue
        for x in got:
            if x["title"].lower() not in seen and (x["topics"] or name == "Bank sentral AS"):
                seen.add(x["title"].lower())
                x["topics"] = x["topics"] or ["Bunga dan bank sentral"]
                items.append(x)
    if not items:
        raise ValueError("Tidak ada berita")
    return {"items": sorted(items, key=lambda x: x["time"], reverse=True)[:150], "failed": failed, "fetched": datetime.now().isoformat(timespec="minutes")}
