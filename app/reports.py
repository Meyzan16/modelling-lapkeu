"""Mengambil laporan keuangan resmi dari situs bank dan membacanya dengan kode, tanpa AI.

BNI dan BTN menolak akses otomatis, jadi tidak ada di sini. Keduanya memakai data Yahoo dan riset agen.
"""
import io
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

import pypdf

MAX = 40_000_000
DOMAINS = ("bca.co.id", "ir-bri.com", "bankmandiri.co.id")
MONTHS = {3: ("maret", "march"), 6: ("juni", "june"), 9: ("september",) * 2, 12: ("desember", "december")}
OFFICIAL = ("BBCA", "BBRI", "BMRI")
NUM = r"(\(?-?[\d][\d.,]*\)?|-)"

# Rasio: dua angka (tahun ini, tahun lalu). BCA berbahasa Indonesia, BRI dan Mandiri berbahasa Inggris.
RATIO = {"car": r"(?:Capital Adequacy Ratio \(CAR\)|\(KPMM\))", "npl": r"(?:Gross\s+NPL|NPL\s+gross)", "npl_net": r"(?:Net\s+NPL|NPL\s+net)",
         "lar": r"(?:\(LaR\)|\(KKR\))", "roe": r"(?:Return on (?:Asset|Equity)\s*\(ROE\))", "nim": r"\(NIM\)",
         "bopo": r"(?:Operating Expenses to Operating Income|Operasional \(BOPO\))", "cir": r"\(CIR\)", "ldr": r"\(LDR\)"}
# Pos laporan: empat angka (bank saja kini, lalu; konsolidasi kini, lalu). Yang dipakai konsolidasi.
ITEMS = {"loans": r"\b9\.\s+(?:Loans|Kredit dan pembiayaan yang diberikan)", "giro": r"\b1\.\s+(?:Demand deposits|Giro)", "savings": r"\b2\.\s+(?:Saving(?:s)? deposits|Tabungan)",
         "time": r"\b3\.\s+(?:Time deposits|Deposito)", "fee": r"\b8\.\s+(?:Comissions/provisions/fees and administrative|Pendapatan komisi/provisi/fee\s+dan administrasi)",
         "impairment": r"\b10\.\s+(?:Impairment (?:for|loss \(reversal\) on) (?:/f_i|fi)nancial assets|Beban \(pemulihan\) kerugian penurunan nilai aset keuangan \(impairment\s*\))",
         "staff": r"\b12\.\s+(?:Salaries and employee bene(?:/f_i|fi)ts|Beban tenaga kerja)",
         "profit": r"(?:PROFIT \(LOSS\) CURRENT PERIOD(?!\s+BEFORE)|LABA \(RUGI\) BERSIH PERIODE BERJALAN)"}
NII = r"(?:Net Interest Income(?: and Sharia Income)? \(Expenses\)|Pendapatan \(Beban\) Bunga Bersih(?:/Imbal Hasil Bersih)?)"
RANGES = {"nim": (.01, .15), "npl": (0, .15), "coc": (0, .12), "car": (.08, .6), "ldr": (.4, 1.5), "casa": (.1, 1), "cir": (.1, 1), "bopo": (.2, 1.3), "roe": (-.2, .5)}


class ReportError(RuntimeError):
    pass


def _allowed(url):
    u = urllib.parse.urlsplit(url)
    return u.scheme == "https" and any(u.hostname == d or (u.hostname or "").endswith("." + d) for d in DOMAINS)


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed(newurl):
            raise ReportError("Situs bank mengalihkan ke alamat lain, jadi unduhan dihentikan.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def get(url):
    if not _allowed(url):
        raise ReportError("Alamat laporan bukan situs resmi bank.")
    req = urllib.request.Request(url, headers={"User-Agent": "TelaahBank/1.0"})
    with urllib.request.build_opener(_Redirect).open(req, timeout=90) as r:
        raw = r.read(MAX + 1)
    if len(raw) > MAX:
        raise ReportError("Berkas laporan terlalu besar.")
    return raw


def last_quarter(today):
    """Akhir triwulan terakhir yang sudah lewat."""
    y, m = (today.year, (today.month - 1) // 3 * 3) if today.month > 3 else (today.year - 1, 12)
    return y, m


def find(ticker, today, have=None):
    """Alamat laporan publikasi terbaru sebagai (url, 'YYYY-MM'), atau None bila belum ada yang lebih baru dari `have`."""
    y, m = last_quarter(today)
    period = f"{y}-{m:02d}"
    if have and have >= period:
        return None
    if ticker == "BBRI":
        for yr in (y, y - 1):
            html = urllib.parse.unquote(get(f"https://www.ir-bri.com/financials.html/year/{yr}").decode("utf-8", "replace"))
            hits = [(f"{b}-{int(a) * 3:02d}", p) for p, a, b in re.findall(r"(misc/QR/\d{4}/BRI-Lapkeu-Q([1-4])-(\d{4})-Eng\.pdf)", html)]
            if hits:
                p, path = max(hits)
                return None if have and p <= have else ("https://www.ir-bri.com/" + path, p)
    elif ticker == "BMRI":
        html = get("https://www.bankmandiri.co.id/en/web/ir/quarterly-financials").decode("utf-8", "replace")
        links = [(int(t), u) for u, t in re.findall(r'href="(/documents/[^"]*?(?:Publikasi|Lap\+?Keu)[^"]*?Eng[^"]*?\?t=(\d+))"', html)]
        if links:  # periode sebenarnya dibaca dari isi PDF
            return "https://www.bankmandiri.co.id" + max(links)[1], None
    elif ticker == "BBCA":
        # Daftar laporan BCA dimuat lewat JavaScript, tetapi nama berkasnya tetap: tanggal terbit lalu bulan laporan.
        first = date(y + (m == 12), m % 12 + 1, 18)
        for i in range(24):
            d = first + timedelta(i)
            if d.weekday() > 4 or d > today:
                continue
            u = f"https://www.bca.co.id/-/media/Feature/Report/File/S8/Laporan-Triwulan/{d.year}/{d:%Y%m%d}-laporan-keuangan-{MONTHS[m][0]}-{y}.pdf"
            try:
                if get(u).startswith(b"%PDF"):
                    return u, period
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
    return None


def _num(s, id_style):
    s = s.strip()
    if s == "-":
        return 0.0
    neg = s.startswith(("(", "-"))
    s = s.strip("()-")
    s = s.replace(".", "").replace(",", ".") if id_style else s.replace(",", "")
    return -float(s) if neg else float(s)


def owners(text, idn, profit=None):
    """Laba untuk pemilik bank (tanpa bagian nonpengendali) dan bunga bersih, konsolidasi, sejak Januari: [tahun ini, tahun lalu]."""
    two, four, out = r"\s+" + NUM + r"\s+" + NUM, (r"\s+" + NUM) * 4, {}
    val = lambda m, i, j: [_num(m[k], idn) / 1e6 for k in (i, j)]
    # Hanya kemunculan pertama: yang kedua adalah laba komprehensif, bukan laba bersih.
    head = re.search(r"(?m)(?:^\s*(?:PEMILIK|-\s*Parent company)|\bPARENT ENTITY)(?=\s+\(?-?\d)", text)
    if head and (m := re.compile(four).match(text, head.end())):
        out["net"] = val(m, 3, 4)
    elif profit and (m := re.search(r"(?im)^(?!\s*1\.3).*?\bnon.controlling interest" + two + r"(?=\s|$)", text)):
        out["net"] = [p - v for p, v in zip(profit, val(m, 1, 2))]
    if out.get("net") and profit and not all(.8 <= n / p <= 1.03 for n, p in zip(out["net"], profit)):
        del out["net"]  # selisihnya hanya bagian nonpengendali, jadi harus kecil
    if m := re.search(NII + four, text):
        out["nii"] = val(m, 3, 4)
    elif (a := re.search(r"1\.\s+Interest and Sharia Income" + four, text)) and (c := re.search(r"2\.\s+Interest and Sharia Expenses" + four, text)):
        out["nii"] = [x - y for x, y in zip(val(a, 3, 4), val(c, 3, 4))]
    return out


def parse(raw):
    if not raw.startswith(b"%PDF"):
        raise ReportError("Berkas dari situs bank bukan PDF.")
    pages = [p.extract_text(extraction_mode="layout") or "" for p in pypdf.PdfReader(io.BytesIO(raw)).pages]
    text = "\n".join(pages)
    idn = "LAPORAN RASIO KEUANGAN" in text
    m = re.search(r"(?:As of|Pada Tanggal)\s+(?:(\d{1,2})\s+)?([A-Za-z]+)\s+(?:\d{1,2},\s*)?(20\d\d)", text)
    mon = next((k for k, v in MONTHS.items() if m and m[2].lower() in v), None)
    if not mon:
        raise ReportError("Periode laporan tidak terbaca.")
    out = {"period": f"{m[3]}-{mon:02d}", "now": {}, "prev": {}, "page": {}}
    for k, pat in RATIO.items():
        rx = re.compile(pat + r"[^\d\n]*(?:\d\))?\s+" + NUM + r"\s*%?\s+" + NUM)
        for i, p in enumerate(pages):
            if hit := rx.search(p):
                out["now"][k], out["prev"][k] = (round(_num(hit[j], idn) / 100, 6) for j in (1, 2))
                out["page"][k] = i + 1
                break
    amt = {}
    for k, pat in ITEMS.items():
        rx = re.compile(pat + r"[^\d\n(]*" + r"\s+".join([NUM] * 4))
        for i, p in enumerate(pages):
            if hit := rx.search(p):
                amt[k] = [_num(hit[j], idn) / 1e6 for j in (3, 4)]  # juta ke triliun
                out["page"][k] = i + 1
                break
    out["amounts"] = amt
    out["owners"] = owners(text, idn, amt.get("profit"))
    if all(k in amt for k in ("giro", "savings", "time")):
        for j, side in enumerate(("now", "prev_year_end")):
            cheap = amt["giro"][j] + amt["savings"][j]
            out.setdefault(side, {})["casa"] = cheap / (cheap + amt["time"][j])
        out["page"]["casa"] = out["page"]["giro"]
    if "impairment" in amt and "loans" in amt:
        out["now"]["coc"] = amt["impairment"][0] * 12 / mon / (sum(amt["loans"]) / 2)
        out["page"]["coc"] = out["page"]["impairment"]
    return out


def check(rep, yahoo_net=None):
    """Pemeriksaan pengganti persetujuan manusia. Mengembalikan alasan penolakan, kosong bila lolos."""
    bad = [f"{k.upper()} tidak terbaca" for k in ("car", "npl", "nim", "ldr", "cir", "casa") if rep["now"].get(k) is None]
    for k, (lo, hi) in RANGES.items():
        v, old = rep["now"].get(k), rep["prev"].get(k)
        if v is None:
            continue
        if not lo <= v <= hi:
            bad.append(f"{k.upper()} {v:.2%} di luar kisaran wajar")
        elif old and k != "roe" and not .5 <= v / old <= 2:
            bad.append(f"{k.upper()} berubah terlalu jauh dari tahun lalu")
    p = rep["amounts"].get("profit")
    if not p:
        bad.append("laba bersih tidak terbaca")
    elif yahoo_net and abs(p[0] / yahoo_net - 1) > .06:  # selisih kecil wajar: kepentingan nonpengendali
        bad.append("laba bersih tidak cocok dengan Yahoo")
    return bad
