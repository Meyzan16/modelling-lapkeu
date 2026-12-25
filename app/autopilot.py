"""Pembaruan otomatis: harga, laba, konsensus, laporan resmi, dan agen AI. Tidak perlu unggahan atau persetujuan."""
import math
import threading
import time
from datetime import date, datetime

from . import agents, market, model, notify, reports

LOCK = threading.Lock()       # hanya satu putaran pada satu waktu
now = {"running": False, "step": ""}
EVERY = 3600                  # cek tiap jam; tiap sumber hanya dihubungi bila sudah waktunya
AI_DAYS = 30                  # riset agen diulang tiap 30 hari, atau saat laporan baru terbit


def status():
    try:
        return model.load("status.json")
    except FileNotFoundError:
        return {}


def note(key, ok, text):
    s = status()
    s[key] = {"ok": ok, "text": text, "at": datetime.now().isoformat(timespec="minutes")}
    model.save("status.json", s)


def _due(key, hours):
    s = status().get(key)
    if not s:
        return True
    wait = hours if s["ok"] else min(hours, 3)  # yang gagal dicoba lagi lebih cepat
    return (datetime.now() - datetime.fromisoformat(s["at"])).total_seconds() >= wait * 3600


def _yahoo(t):
    import yfinance as yf
    return yf.Ticker(t + ".JK")


def _series(df, name):
    return [float(v) / 1e12 for v in df.loc[name]] if name in df.index else []


def prices():
    new, last = {}, []
    for t in model.TICKERS:
        try:
            h = _yahoo(t).history(period="7d")["Close"].dropna()
            if len(h) and h.iloc[-1] > 0:
                new[t] = float(h.iloc[-1])
                last.append(str(h.index[-1])[:10])
        except Exception as e:  # yfinance melempar banyak jenis galat; bank yang gagal dilaporkan di bawah
            print(f"harga {t} gagal: {type(e).__name__}: {str(e)[:200]}", flush=True)
    failed = [t for t in model.TICKERS if t not in new]
    if failed:  # semua atau tidak sama sekali, agar tanggal harga sama untuk semua bank
        return note("prices", False, f"Harga {', '.join(failed)} gagal diambil. Harga lama tetap dipakai.")
    b = model.load("banks.json")
    for t, v in new.items():
        b["banks"][t]["price"] = v
    b["as_of"] = min(last)
    model.save("banks.json", b)
    note("prices", True, f"Harga penutupan {b['as_of']}.")


def apply_yahoo(b, income, balance):
    """Perbarui laba 12 bulan dan neraca. Data yang bolong atau melompat tidak wajar dilewati."""
    end = str(income.columns[0])[:7]
    names = {"net": "Net Income", "nii": "Net Interest Income", "pretax": "Pretax Income"}
    ttm = {k: _series(income, n)[:4] for k, n in names.items()}
    good = all(len(v) == 4 and all(map(math.isfinite, v)) for v in ttm.values()) and end >= b.get("ttm_end", "2026-09")
    if good and all(.5 <= sum(v) / b["ttm"][k] <= 2 for k, v in ttm.items()):
        b["ttm"], b["ttm_end"] = {k: round(sum(v), 3) for k, v in ttm.items()}, end
        b["notes"].pop("ttm", None)
        bal = {k: _series(balance, n)[:1] for k, n in {"assets": "Total Assets", "equity": "Stockholders Equity", "loans": "Net Loan"}.items()}
        if all(v and math.isfinite(v[0]) and .5 <= v[0] / b[k] <= 2 for k, v in bal.items()):
            b.update({k: round(v[0], 2) for k, v in bal.items()})
        return True
    return False


def apply_annual(b, income, balance, dividends):
    """Tambahkan tahun buku baru dan dividen ke riwayat tahunan, supaya asumsi model ikut bergerak sendiri."""
    a = b["annual"]
    paid = {}
    for d, v in dividends.items():  # dividen interim dibayar Juni sampai Desember, final Januari sampai Mei tahun berikutnya
        y = str(d.year if d.month >= 6 else d.year - 1)
        paid[y] = paid.get(y, 0) + float(v)
    y, prev = str(income.columns[0])[:4], str(int(str(income.columns[0])[:4]) - 1)
    if y not in a and prev in a and str(balance.columns[0])[:4] == y:
        net, eq, nl = _series(income, "Net Income"), _series(balance, "Stockholders Equity"), _series(balance, "Net Loan")
        if net and eq and len(nl) > 1 and all(map(math.isfinite, (net[0], eq[0], nl[0], nl[1]))) and .3 <= net[0] / a[prev]["net"] <= 3 and .5 <= nl[0] / nl[1] <= 2:
            off = b.get("official") or {}
            same = off.get("period") == y + "-12"
            a[y] = {"net": round(net[0], 3), "equity": round(eq[0], 3), "loans": round(off["amounts"]["loans"][0] if same else a[prev]["loans"] * nl[0] / nl[1], 3),
                    "prov": round(off["amounts"]["impairment"][0], 3) if same else None, "dps": None}
    for y, v in a.items():
        if y in paid:
            v["dps"] = round(paid[y], 2)
        elif v["dps"] is None and date.today() >= date(int(y) + 1, 7, 1):
            v["dps"] = 0  # sampai pertengahan tahun berikutnya tidak ada pembagian


RANK = {"resmi": 3, "tahunan": 3, "pembanding": 2, "yahoo": 1, "berita": 1, "hitungan": 0}


def add_quarter(b, period, row):
    """Arsip kuartal hanya bertambah: baris lama dilengkapi, dan angkanya diganti hanya oleh sumber yang lebih kuat."""
    q = b.setdefault("quarters", {})
    old = q.get(period)
    if old is None or RANK[row["src"]] > RANK[old["src"]]:
        q[period] = {**(old or {"net": None, "nii": None, "loans": None}), **{k: v for k, v in row.items() if v is not None}}
    else:
        q[period] = {**row, **{k: v for k, v in old.items() if v is not None}}
    b["quarters"] = dict(sorted(q.items()))


def apply_quarters(b, income, url):
    """Tambahkan kuartal dari Yahoo. Yahoo memberi angka per kuartal, sedangkan arsip menyimpan jumlah sejak Januari."""
    for c in sorted(income.columns):
        p = str(c)[:7]
        q = b.get("quarters", {})
        if p[5:] not in ("03", "06", "09", "12") or p in q:
            continue
        before = {"net": 0, "nii": 0} if p[5:] == "03" else q.get(f"{p[:5]}{int(p[5:]) - 3:02d}")
        if not before:
            continue
        row = {}
        for k, n in (("net", "Net Income"), ("nii", "Net Interest Income")):
            v = float(income.loc[n, c]) / 1e12 if n in income.index else math.nan
            row[k] = round(before[k] + v, 3) if math.isfinite(v) and before.get(k) is not None else None
        if row["net"] is not None and .2 <= (row["net"] - before["net"]) / (b["ttm"]["net"] / 4) <= 3:
            add_quarter(b, p, {**row, "loans": None, "src": "yahoo", "url": url})


def financials():
    banks, stale = model.load("banks.json"), []
    for t, b in banks["banks"].items():
        try:
            y = _yahoo(t)
            if not apply_yahoo(b, y.quarterly_income_stmt, y.quarterly_balance_sheet):
                stale.append(t)
            apply_quarters(b, y.quarterly_income_stmt, f"https://finance.yahoo.com/quote/{t}.JK/financials/")
            apply_annual(b, y.income_stmt, y.balance_sheet, y.dividends)
            e = y.earnings_estimate["avg"].dropna()
            info = y.info
            cy = date.today().year
            eps = {str(cy + i): float(e[k]) for i, k in enumerate(("0y", "+1y")) if k in e and e[k] > 0}
            if eps:
                b["consensus"] = {"eps": eps, "analysts": info.get("numberOfAnalystOpinions"), "target": info.get("targetMeanPrice"),
                                  "low": info.get("targetLowPrice"), "high": info.get("targetHighPrice"), "date": str(date.today())}
        except Exception:
            stale.append(t)
    model.save("banks.json", banks)
    stale = sorted(set(stale))
    note("financials", True, "Laba, neraca, dan konsensus analis diperiksa." + (f" Data triwulan {', '.join(stale)} belum lengkap di Yahoo, jadi angka lama dipakai." if stale else ""))


def official():
    for t in reports.OFFICIAL:
        now["step"] = f"Memeriksa laporan resmi {t}"
        have = (model.load("banks.json")["banks"][t].get("official") or {}).get("period")
        try:
            hit = reports.find(t, date.today(), have)
            if not hit:
                note("report_" + t, True, f"Belum ada laporan yang lebih baru dari {have}." if have else "Laporan belum ditemukan.")
                continue
            raw = reports.get(hit[0])
            rep = reports.parse(raw)
            if have and rep["period"] <= have:
                note("report_" + t, True, f"Laporan {have} masih yang terbaru.")
                continue
            banks = model.load("banks.json")
            b = banks["banks"][t]
            net = None
            try:  # pembanding independen: jumlah laba triwulan tahun berjalan di Yahoo
                inc = _yahoo(t).quarterly_income_stmt
                q = [float(v) / 1e12 for c, v in inc.loc["Net Income"].items() if str(c)[:4] == rep["period"][:4] and str(c)[:7] <= rep["period"]]
                net = sum(q) if len(q) == int(rep["period"][5:]) // 3 and all(map(math.isfinite, q)) else None
            except Exception:
                pass
            if bad := reports.check(rep, net):
                note("report_" + t, False, f"Laporan {rep['period']} ditolak pemeriksaan otomatis: {'; '.join(bad)}. Angka lama dipakai.")
                continue
            for k in b["metrics"]:
                if k in rep["now"]:
                    b["metrics"][k] = round(rep["now"][k], 5)
                    b["notes"][k] = f"Laporan resmi {rep['period']}, halaman {rep['page'][k]}." + (" Dihitung dari pos laporan konsolidasi." if k in ("casa", "coc") else "")
            if have:  # laba berjalan hanya diganti saat laporan baru terbit
                p = rep["amounts"]["profit"]
                b["ytd"] = {"net": p[0], "yoy": p[0] / p[1] - 1, "period": rep["period"]}
            own = rep.get("owners", {})
            if own.get("net"):
                add_quarter(b, rep["period"], {"net": round(own["net"][0], 3), "nii": round(own["nii"][0], 3) if own.get("nii") else None, "loans": round(rep["amounts"]["loans"][0], 1),
                                               **{k: round(rep["now"][k], 4) for k in ("npl", "nim", "car", "ldr", "casa") if k in rep["now"]}, "src": "resmi", "url": hit[0]})
            b["official"] = {**rep, "url": hit[0], "fetched": str(date.today()), "crosschecked": net is not None}
            model.save("banks.json", banks)
            note("report_" + t, True, f"Laporan {rep['period']} dibaca dan lolos pemeriksaan.")
        except Exception as e:  # situs bank bisa berubah kapan saja; jangan hentikan bank lain
            note("report_" + t, False, f"Laporan gagal diambil: {str(e)[:140]}. Angka lama dipakai.")


def ai_ready():
    """Panggilan daftar model tidak dikenai biaya."""
    try:
        agents.anthropic.Anthropic().models.list(limit=1)
        return True
    except Exception:
        return False


def ai(force=None):
    if not ai_ready():
        return note("ai", False, "Agen AI belum login ke Claude. Riset manajemen memakai catatan terakhir.")
    done, failed = [], []
    if _due("market", 24 * 7):
        now["step"] = "Agen mencari aliran asing"
        try:
            agents.market()
            note("market", True, "Aliran asing diperiksa.")
        except Exception as e:
            note("market", False, f"Gagal: {str(e)[:140]}")
    if force is None and _due("brief", 12):
        now["step"] = "Agen menganalisis berita global"
        try:
            agents.brief()
            note("brief", True, "Analisis berita global diperbarui.")
        except Exception as e:
            note("brief", False, f"Gagal: {str(e)[:140]}")
    for t in model.TICKERS:
        q, b = model.load("qualitative.json")[t], model.load("banks.json")["banks"][t]
        off = b.get("official") or {}
        old = (date.today() - date.fromisoformat(q["date"])).days >= AI_DAYS
        if not (t == force or old or off.get("fetched", "") > q["date"]):
            continue
        try:
            pdf = None
            if off:
                try:
                    pdf = reports.get(off["url"])
                except Exception:
                    pass  # riset tetap jalan tanpa PDF
            figs = agents.run(t, pdf, lambda s: now.update(step=f"{t}: {s}"))
            if t not in reports.OFFICIAL and figs:
                banks = model.load("banks.json")
                for k, f in figs.items():
                    was = banks["banks"][t]["metrics"][k]
                    if was and not .5 <= f["value"] / was <= 2:
                        continue
                    banks["banks"][t]["metrics"][k] = f["value"]
                    banks["banks"][t]["notes"][k] = f"Periode {f['period']}, disebut dua sumber: {f['url_a']} dan {f['url_b']}"
                model.save("banks.json", banks)
            done.append(t)
        except Exception as e:
            failed.append(f"{t} ({str(e)[:90]})")
    note("ai", not failed, "Gagal: " + "; ".join(failed) if failed else f"Riset diperbarui: {', '.join(done)}." if done else "Riset masih baru, belum perlu diulang.")


def cycle(force=False, bank=None):
    if not LOCK.acquire(blocking=False):
        return False
    now.update(running=True, step="Memulai")
    try:
        if force or _due("prices", 6):
            now["step"] = "Mengambil harga"
            prices()
        if force or _due("macro", 6):
            now["step"] = "Mengambil suku bunga, kurs, dan inflasi"
            bad = market.refresh_macro()
            note("macro", not bad, f"Gagal diambil: {', '.join(bad)}. Angka terakhir tetap dipakai." if bad else "BI, PHEI, The Fed, dan Departemen Keuangan AS diperiksa.")
        if force or _due("financials", 24):
            now["step"] = "Memeriksa laba dan konsensus analis"
            financials()
        if force or any(_due("report_" + t, 24) for t in reports.OFFICIAL):
            official()
        if not model.ONLINE and notify.env("AGEN_OTOMATIS") != "0" and (force or bank or _due("ai", 24)):
            ai(bank)
    finally:
        now.update(running=False, step="")
        LOCK.release()
    return True


def start():
    def loop():
        while True:
            try:
                cycle()
            except Exception as e:  # jadwal harus tetap hidup
                note("schedule", False, str(e)[:200])
            time.sleep(EVERY)
    threading.Thread(target=loop, daemon=True).start()
