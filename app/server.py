"""Server aplikasi. Di komputer hanya melayani 127.0.0.1; di Vercel versi publiknya hanya bisa dibaca."""
import threading
from datetime import date
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import autopilot, invest, market, model, notify, valuation

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
PORT = 8765
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
Ticker = Literal["BBCA", "BBRI", "BMRI", "BBNI", "BBTN"]


@app.middleware("http")
async def local_only(request: Request, call_next):
    # Menolak situs lain yang mencoba memakai server ini lewat browser pengguna.
    origin, host = request.headers.get("origin"), request.headers.get("host")
    if model.ONLINE and request.url.path in ("/api/update", "/api/send"):  # berbiaya atau mengirim pesan atas nama pemilik
        return JSONResponse({"detail": "Tombol ini hanya bisa dipakai di aplikasi pada komputer pemilik."}, 403)
    hosts = {host} if model.ONLINE else HOSTS
    if host not in hosts or (origin and origin.split("://")[-1] not in hosts) \
            or request.headers.get("sec-fetch-site") == "cross-site":
        return JSONResponse({"detail": "Akses ditolak."}, 403)
    return await call_next(request)


@app.get("/")
def index():
    return FileResponse(Path(__file__).parent / "static" / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/overview")
def overview():
    return {**model.overview(market.live_banks()), "connections": {} if model.ONLINE else notify.status(), "status": status()}


class Assumptions(BaseModel):
    growth: float = Field(ge=-.1, le=.3)
    nim_change: float = Field(ge=-.05, le=.05)
    coc: float = Field(ge=0, le=.15)
    efficiency: float = Field(ge=-.5, le=.5)
    payout: float = Field(ge=0, le=1)


class ProjectIn(BaseModel):
    ticker: Ticker
    scenario: Literal["pesimis", "dasar", "optimis"] = "dasar"
    years: Literal[5, 10] = 10
    assumptions: Optional[Assumptions] = None
    exit_per: Optional[float] = Field(None, ge=1, le=40)


@app.post("/api/project")
def project(p: ProjectIn):
    return model.project(p.ticker, p.scenario, p.years, p.assumptions.model_dump() if p.assumptions else None, banks=market.live_banks(), exit_per=p.exit_per)


@app.exception_handler(RuntimeError)
def unavailable(_, e):
    return JSONResponse({"detail": str(e)}, 503)


@app.get("/api/live")
def live():
    return {"quotes": market.quotes(), "names": {k: v[1:] for k, v in market.LIVE.items()}}


@app.get("/api/valuation")
def value():
    out = valuation.all_banks()
    if not market.ready("history"):  # unduh di belakang layar agar beta terukur tersedia pada pembacaan berikutnya
        threading.Thread(target=market.history, daemon=True).start()
    return out


@app.get("/api/economy")
def economy():
    m = market.macro()
    return {"facts": market.facts(m), "sources": {k: {"name": v[0], "source": v[1], "url": v[2], **{x: m[k].get(x) for x in ("ok", "fetched", "data")}} for k, v in market.SOURCES.items() if k in m},
            "moves": {k: market.moves(k) for k in market.LIVE}, "series": {k: market.series(k)[-756:][::-1][::3][::-1] for k in market.LIVE},
            "rate_impact": valuation.rate_impact()}


@app.get("/api/assets")
def assets():
    s = invest.sensitivity()
    if s is None:
        raise RuntimeError("Riwayat harga belum bisa diambil. Coba lagi sebentar lagi.")
    return {"sensitivity": s, "drivers": invest.drivers(), "actual": invest.actual(), "bonds": invest.bonds(), "together": invest.togetherness(), "sbn_hit": invest.sbn_hit(), "moves": {k: market.moves(k) for k in market.LIVE}, "assumptions": invest.assumptions(), "assets": invest.ASSETS, "mix": invest.MIX, "facts": market.facts(),
            "curves": {k: market.macro()[k]["data"]["curve"] for k in ("sbn", "ust")}}


class PortfolioIn(BaseModel):
    weights: dict[str, float]
    years: Literal[1, 3, 5, 10] = 10
    fx: Optional[float] = Field(None, ge=-.1, le=.2)
    us: float = Field(0, ge=-.03, le=.03)
    sbn: float = Field(0, ge=-.03, le=.03)
    usd: float = Field(0, ge=-.3, le=.5)
    erp: Optional[float] = Field(None, ge=0, le=.12)


@app.post("/api/portfolio")
def portfolio(p: PortfolioIn):
    if any(k not in invest.ASSETS or not 0 <= v <= 1 for k, v in p.weights.items()):
        raise HTTPException(422, "Bobot aset tidak valid.")
    return invest.portfolio(p.weights, p.years, 100.0, p.fx, p.us, p.sbn, p.usd, p.erp)


@app.get("/api/news")
def news():
    try:
        brief = model.load("brief.json")
    except FileNotFoundError:
        brief = None
    return {**market.news(), "topics": list(market.TOPICS), "brief": brief, "moves": {k: market.moves(k) for k in market.LIVE}}


class UpdateIn(BaseModel):
    ticker: Optional[Ticker] = None  # bila diisi, riset agen untuk bank ini diulang


@app.post("/api/update")
def update(u: UpdateIn):
    """Jalankan pembaruan sekarang, tanpa menunggu jadwal."""
    if autopilot.now["running"]:
        raise HTTPException(409, "Pembaruan sedang berjalan.")
    threading.Thread(target=autopilot.cycle, args=(u.ticker is None, u.ticker), daemon=True).start()
    return {"ok": True}


@app.get("/api/status")
def status():
    return {**autopilot.now, "log": autopilot.status()}


@app.get("/api/summary")
def summary():
    return {"text": model.summary_text()}


class SendIn(BaseModel):
    channel: Literal["telegram", "gmail"]


@app.post("/api/send")
def send(s: SendIn):
    try:
        if s.channel == "telegram":
            notify.send_telegram(model.summary_text())
        else:
            notify.send_gmail(f"Telaah Bank {date.today()}", model.summary_text())
    except notify.NotifyError as e:
        raise HTTPException(400, str(e)) from None
    return {"ok": True}


if __name__ == "__main__":
    import webbrowser

    import uvicorn
    import yfinance.data  # noqa: F401  dimuat sebelum ada thread, agar impor tidak saling mendahului
    autopilot.start()
    threading.Thread(target=lambda: (market.quotes(), market.news(), invest.sensitivity(), invest.drivers(), invest.actual()), daemon=True).start()  # siapkan data berat lebih dulu
    threading.Timer(1.5, webbrowser.open, [f"http://localhost:{PORT}"]).start()
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
