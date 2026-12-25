import copy
import shutil
from datetime import date
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import agents, autopilot, invest, market, model, notify, reports, server, valuation


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    d = tmp_path / "data"
    shutil.copytree(model.DATA, d, ignore=shutil.ignore_patterns("status.json"))
    monkeypatch.setattr(model, "DATA", d)
    monkeypatch.setattr(notify, "ENV", tmp_path / ".env")
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    # Tes tidak menyentuh internet: riwayat harga sintetis dengan kepekaan yang diketahui, harga langsung dimatikan.
    market._mem.clear()
    rng = np.random.default_rng(1)
    n = 1300
    dy, fx = rng.normal(0, .05, n), rng.normal(0, .004, n)
    cols = {"ust10": 5 + np.cumsum(dy) * .3, "usdidr": 18000 * np.exp(np.cumsum(fx))}
    dy = np.diff(cols["ust10"], prepend=5)
    for i, k in enumerate(["ihsg", "dxy", "spx", "brent", "gold", "vix", *market.STOCKS, *market.FUNDS]):
        cols[k] = 100 * np.exp(np.cumsum(-.05 * dy - .5 * fx + rng.normal(0, .002, n)))
    hist = pd.DataFrame(cols, index=pd.bdate_range(end="2026-12-23", periods=n))

    def offline(*a, **k):
        raise OSError("offline")
    monkeypatch.setattr(market, "_history", lambda: hist)
    monkeypatch.setattr(market, "_quotes", offline)
    monkeypatch.setattr(market, "fetch", offline)
    monkeypatch.setattr(invest, "_yields", lambda: {k: {"yield": y, "pe": 10} for k, y in (("EIDO", .04), ("SPY", .01), ("EMB", .054))})


@pytest.fixture
def web():
    return TestClient(server.app, base_url="http://localhost:8765")


def test_unchanged_assumptions_reproduce_base_profit():
    banks = model.load("banks.json")
    for t in model.TICKERS:
        b = banks["banks"][t]
        a = {"growth": 0, "nim_change": 0, "coc": b["metrics"]["coc"], "efficiency": 0, "payout": 1}
        assert model.simulate(b, banks["macro"], a, 1)[0][0]["net"] == pytest.approx(b["ttm"]["net"])


@pytest.mark.parametrize("t", model.TICKERS)
def test_projection_responds_in_right_direction(t):
    v = {s: model.project(t, s)["value"] for s in model.SCENARIOS}
    assert v["pesimis"] < v["dasar"] < v["optimis"]
    a = model.project(t)["assumptions"]
    base = model.project(t)["value"]
    assert model.project(t, overrides={**a, "efficiency": a["efficiency"] + .1})["value"] > base
    assert model.project(t, overrides={**a, "coc": a["coc"] + .01})["value"] < base


def test_rejects_other_sites_and_bad_input(web):
    assert web.post("/api/send", json={"channel": "telegram"}, headers={"origin": "https://evil.example"}).status_code == 403
    assert TestClient(server.app, base_url="http://evil.example").get("/api/overview").status_code == 403
    assert web.post("/api/project", json={"ticker": "../x"}).status_code == 422
    assert web.post("/api/update", json={"ticker": "GOTO"}).status_code == 422


def test_send(web, monkeypatch):
    assert web.post("/api/send", json={"channel": "telegram"}).status_code == 400
    notify.ENV.write_text("TELEGRAM_BOT_TOKEN=t\nTELEGRAM_CHAT_ID=5\n")
    sent = []
    monkeypatch.setattr(notify, "_telegram", lambda m, p: sent.append((m, p)))
    assert web.post("/api/send", json={"channel": "telegram"}).status_code == 200
    assert sent[0][1]["chat_id"] == "5" and "BBCA" in sent[0][1]["text"]


class FakeClaude:
    """Meniru stream API: jawaban dikembalikan berurutan."""
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []
        self.beta = NS(messages=NS(stream=self._stream))

    def _stream(self, **kw):
        self.calls.append(kw)
        stop, text = self.replies.pop(0)
        res = NS(stop_reason=stop, content=[NS(type="text", text=text)])

        class Ctx:
            def __enter__(s): return NS(get_final_message=lambda: res)
            def __exit__(s, *a): return False
        return Ctx()


U = ("https://a.id/1", "https://b.id/2", "https://c.id/3")


def verdict():
    fig = lambda m, v, a, b: {"metric": m, "value": v, "period": "2026-09", "url_a": a, "url_b": b}
    return agents.Verdict(
        vision="v", mission="m", vision_check="c", scores={"moat": 14, "management": 6, "strategy": 5}, moat="x", drivers=["a"], risks=["b"], bear="z",
        promises=[{"topic": "NIM", "said": "4%", "actual": "3%", "status": "melenceng", "why": "x", "url": u} for u in (U[0], U[2])],
        sources=[{"title": "ok", "url": U[0]}, {"title": "karangan", "url": U[2]}],
        figures=[fig("nim", .036, U[0], U[1]), fig("npl", .02, U[0], U[0]), fig("car", .2, U[0], U[2]), fig("ldr", 88, U[0], U[1])]).model_dump_json()


def test_agent_filters_sources_and_figures():
    c = FakeClaude(("pause_turn", ""), ("end_turn", f"temuan {U[0]} {U[1]}"), ("end_turn", "sanggahan"), ("schema_enforcement_failed", ""), ("end_turn", verdict()))
    assert set(agents.run("BBNI", client=c)) == {"nim"}  # satu situs, URL karangan, dan persen salah satuan ditolak
    q = model.load("qualitative.json")["BBNI"]
    assert q["sources"] == [["ok", U[0]]] and q["scores"]["moat"] == 10 and len(q["promises"]) == 1 and "figures" not in q
    assert len(c.calls) == 5


def test_agent_refusal_keeps_old_notes():
    before = model.load("qualitative.json")
    with pytest.raises(agents.AgentError):
        agents.run("BBCA", client=FakeClaude(("refusal", "")))
    assert model.load("qualitative.json") == before


def test_investor_table():
    p = model.project("BBCA", "dasar", 5)
    i, b = p["investor"], model.load("banks.json")["banks"]["BBCA"]
    r = i["rows"]
    assert len(r) == 5 and r[0]["eps"] == pytest.approx(p["path"][0]["net"] / b["shares"] * 1000)
    assert r[0]["pe"] == pytest.approx(b["price"] / r[0]["eps"])
    assert r[-1]["roi"] == pytest.approx((r[-1]["price"] + sum(x["dps"] for x in r)) / b["price"] - 1)
    match = model.project("BBCA", "dasar", 5, exit_per=i["per_to_match_sbn"])["investor"]
    assert match["annual"] == pytest.approx(i["sbn"], abs=1e-6)
    assert float(model.irr(100, [10, 10], 100)) == pytest.approx(.10)


def rep(**kw):
    now = {"car": .2, "npl": .03, "nim": .06, "ldr": .88, "cir": .38, "casa": .7, "coc": .03, **kw}
    return {"period": "2026-12", "now": now, "prev": {**now, "car": .21, "nim": .061}, "page": dict.fromkeys(now, 1), "amounts": {"profit": [65.0, 60.0]}}


def test_report_check_rejects_bad_reads():
    assert reports.check(rep(), 64) == []
    assert reports.check(rep(npl=None)) and reports.check(rep(nim=5.6)) and reports.check(rep(), 40)


def test_official_update(monkeypatch):
    monkeypatch.setattr(reports, "OFFICIAL", ("BBRI",))
    monkeypatch.setattr(reports, "find", lambda *a: ("https://www.ir-bri.com/x.pdf", "2026-12"))
    monkeypatch.setattr(reports, "get", lambda u: b"%PDF")
    monkeypatch.setattr(autopilot, "_yahoo", lambda t: NS())
    old = model.load("banks.json")
    monkeypatch.setattr(reports, "parse", lambda raw: rep(nim=5.6))
    autopilot.official()
    assert model.load("banks.json") == old and not autopilot.status()["report_BBRI"]["ok"]
    monkeypatch.setattr(reports, "parse", lambda raw: rep())
    autopilot.official()
    b = model.load("banks.json")["banks"]["BBRI"]
    assert b["metrics"]["car"] == .2 and b["official"]["period"] == "2026-12" and b["ytd"]["period"] == "2026-12"


def test_only_official_https_sites():
    for u in ("http://www.bca.co.id/a.pdf", "https://bca.co.id.evil.example/a.pdf", "https://evilbca.co.id/a.pdf", "file:///c:/x"):
        with pytest.raises(reports.ReportError):
            reports.get(u)
    assert reports.last_quarter(date(2027, 2, 1)) == (2026, 12) and reports.last_quarter(date(2026, 12, 24)) == (2026, 9)


def test_yahoo_gaps_and_jumps_are_ignored():
    b = model.load("banks.json")["banks"]["BBCA"]
    cols = pd.to_datetime(["2026-12-31", "2026-09-30", "2026-06-30", "2026-03-31"])
    def frame(n): return pd.DataFrame([[n] * 4, [22e12] * 4, [18e12] * 4], index=["Net Income", "Net Interest Income", "Pretax Income"], columns=cols)
    bal = pd.DataFrame([[1.7e15], [2.9e14], [1.1e15]], index=["Total Assets", "Stockholders Equity", "Net Loan"])
    assert not autopilot.apply_yahoo(b, frame(float("nan")), bal) and not autopilot.apply_yahoo(b, frame(1.5e14), bal)
    assert autopilot.apply_yahoo(b, frame(1.5e13), bal) and b["ttm"]["net"] == 60 and b["assets"] == 1700 and b["ttm_end"] == "2026-12"


def test_lights_and_engine():
    for b in model.overview()["banks"]:
        e = b["engine"]
        assert e["nii"] + e["other"] + e["provision"] + e["tax"] == pytest.approx(e["net"])
        assert len(b["lights"]) == 7


def test_margin_of_safety_and_price_position():
    assert valuation.verdict(7000, 8000, 10000, 12000) == {"mos": pytest.approx(.3), "state": "below", "thick": True, "mos_low": pytest.approx(.125)}
    assert valuation.verdict(9000, 8000, 10000, 12000)["state"] == "around"
    assert valuation.verdict(13000, 8000, 10000, 12000)["state"] == "above"


def test_ddm_equals_gordon_when_steady():
    # Bank dengan ROE = biaya modal bernilai tepat sebesar bukunya, berapa pun pertumbuhannya.
    ke, g, eq = .14, .06, 100.0
    path = []
    for y in range(10):
        net = ke * eq
        div = net - g * eq
        eq = eq + net - div
        path.append({"year": 2027 + y, "net": net, "dividend": div, "equity": eq, "roe": ke})
    assert valuation.ddm({"shares": 1}, path, ke, g)["value"] == pytest.approx(100_000)


def test_valuation_is_consistent():
    for r in valuation.all_banks()["rows"]:
        assert r["low"] <= r["mid"] <= r["high"]
        assert r["grid"]["values"][2][2] == pytest.approx(r["ddm"]["value"])
        col = [q[2] for q in r["grid"]["values"]]
        assert col == sorted(col, reverse=True)  # biaya modal naik, nilai turun
    assert all(v < 0 for v in valuation.rate_impact().values())


def test_sensitivity_recovers_known_betas():
    s = {x["ticker"]: x for x in invest.sensitivity()}
    assert s["BBCA"]["rate"] == pytest.approx(-.05, abs=.02) and s["BBCA"]["fx"] == pytest.approx(-.5, abs=.1)


def test_drivers_and_bank_focus():
    assert set(market.STOCKS) == set(model.TICKERS) and {k for k, v in invest.ASSETS.items() if v[1] == "Saham"} == set(model.TICKERS)
    d = invest.drivers()
    assert set(d) == set(invest.DRIVERS)
    h = d["usdidr"]["hit"]
    assert h["BBCA"]["effect"] == pytest.approx(1.1 ** -.5 - 1, abs=.015) and h["BBCA"]["t"] < -2
    assert h["kas_usd"]["effect"] > h["BBCA"]["effect"] and h["bank"]["sharp"] < h["bank"]["other"]
    assert all(sum(m.values()) == pytest.approx(1) for m in invest.MIX.values())
    assert invest.shock(sbn=.01)["BBTN"] == pytest.approx(valuation.rate_impact()["BBTN"])
    assert invest.shock(sbn=.01)["sbn10"] == pytest.approx(invest.sbn_hit()["sbn10"])
    lo, hi = (invest.assumptions(erp=e)["ret"]["BBRI"] for e in (.02, .08))
    assert lo < hi and 0 < invest.togetherness()["mean"] <= 1


def test_missing_quote_keeps_last_price():
    assert market._closing("usdidr") is None
    h = market.history()
    assert market._closing("usdidr")["price"] == pytest.approx(h["usdidr"].iloc[-1])


def test_bond_table():
    r = invest.bonds()
    for x in r["rows"]:
        assert (1 + x["ust"]) * (1 + x["breakeven"]) - 1 == pytest.approx(x["sbn"])
        assert (x["idr"]["past5"] > x["sbn"]) == (r["pace"]["past5"] > x["breakeven"])
    d = [x["dur_sbn"] for x in r["rows"]]
    assert d == sorted(d)


def test_actual_impact_adds_up():
    a = invest.actual()
    for w in a["windows"].values():
        for k, total in w["total"].items():
            assert sum(p[k] for p in w["parts"].values()) == pytest.approx(total, abs=1e-9)
    h = market.history()["usdidr"]
    i = market.back(h.index, 1)
    assert a["windows"]["m1"]["move"]["usdidr"] == pytest.approx(h.iloc[-1] / h.iloc[i] - 1)
    assert str(h.index[i])[:10] <= "2026-11-23"


def test_portfolio(web):
    p = web.post("/api/portfolio", json={"weights": {"kas_idr": 1}, "years": 5}).json()
    assert p["path"][-1]["p50"] == pytest.approx(100 * (1 + p["assumptions"]["local"]["kas_idr"]) ** 5, rel=.01)
    assert web.post("/api/portfolio", json={"weights": {"kas_usd": 1}, "usd": .1}).json()["shock_total"] == pytest.approx(.1)
    assert web.post("/api/portfolio", json={"weights": {"doge": 1}}).status_code == 422
    assert web.post("/api/portfolio", json={"weights": {"kas_idr": 0}}).status_code == 503


def test_pages_work_offline(web):
    for u in ("overview", "live", "valuation", "economy", "assets", "news"):
        assert web.get("/api/" + u).status_code == 200, u


def test_macro_keeps_old_numbers_when_source_fails():
    before = market.facts()
    assert len(market.refresh_macro()) == len(market.SOURCES)
    assert market.facts()["bi"] == before["bi"] and not market.macro()["bi_rate"]["ok"]


def test_bi_table_and_feed_parsing(monkeypatch):
    monkeypatch.setattr(market, "fetch", lambda u: "<table><tr><td>1</td><td>16 Desember 2026</td><td>6,25 %</td></tr><tr><td>2</td><td>18 November 2026</td><td>6,00 %</td></tr></table>".encode())
    assert market._bi("x", .02, .2, .01) == [["2026-11-18", .06], ["2026-12-16", .0625]]
    rss = b"<rss><channel><item><title>Rupiah melemah</title><link>https://a.id/1</link><pubDate>Thu, 24 Dec 2026 21:10:00 +0700</pubDate></item><item><title>BI rate</title><link>javascript:alert(1)</link><pubDate>Thu, 24 Dec 2026 21:10:00 +0700</pubDate></item></channel></rss>"
    got = market._parse_feed("X", rss)
    assert len(got) == 1 and got[0]["topics"] == ["Rupiah dan dolar"] and got[0]["time"].startswith("2026-12-24T14:10")


def test_news_brief_drops_unsupported_themes(monkeypatch):
    monkeypatch.setattr(market, "news", lambda: {"items": [{"title": f"J{i}", "url": f"https://a.id/{i}", "source": "A", "time": "2026-12-24T10:00+00:00", "topics": []} for i in range(6)]})
    t = dict(what="w", why="w", cash="c", equity="e", bonds="b", banks="k", watch="p")
    b = agents.Brief(summary="s", themes=[agents.Theme(title="ada", ids=[1, 99], **t), agents.Theme(title="kosong", ids=[77], **t)])
    monkeypatch.setattr(agents, "ask", lambda *a, **k: b)
    agents.brief(client=object())
    out = model.load("brief.json")
    assert [x["title"] for x in out["themes"]] == ["ada"] and out["themes"][0]["links"][0]["url"] == "https://a.id/1"


def test_false_spikes_are_removed_but_trend_stays():
    s = pd.Series(np.linspace(16000, 18000, 300))
    dirty = s.copy()
    dirty[[50, 51, 200]] *= .96
    assert (market.clean(dirty) / s - 1).abs().max() < .003
    pd.testing.assert_series_equal(market.clean(s), s)


def test_assumptions_come_from_history():
    for b in model.load("banks.json")["banks"].values():
        f = model.fixed(b)
        assert model.LONG_GROWTH - .03 < f["growth"] < .15 and 0 < f["coc_cycle"] < .04 and 0 <= f["payout"] <= 1
        b["annual"]["2025"]["loans"] *= 1.2
        assert model.fixed(b)["growth"] > f["growth"]


def test_timeline_starts_in_2021_without_duplicate_years():
    for b in model.overview()["banks"]:
        t = b["timeline"]
        assert [r["year"] for r in t] == list(range(2021, 2021 + len(t)))
        assert [r["kind"] for r in t].count("12 bulan") == 1 and t[0]["kind"] == "aktual" and t[-1]["kind"] == "proyeksi"


def test_new_fiscal_year_is_added_once():
    b = model.load("banks.json")["banks"]["BBCA"]
    old, cols = b["annual"]["2025"], pd.to_datetime(["2026-12-31", "2025-12-31"])
    inc = pd.DataFrame([[60e12, old["net"] * 1e12]], index=["Net Income"], columns=cols)
    bal = pd.DataFrame([[300e12, 280e12], [1100e12, 1000e12]], index=["Stockholders Equity", "Net Loan"], columns=cols)
    div = pd.Series([50.0, 290.0], index=pd.to_datetime(["2026-12-10", "2027-03-20"]))
    for _ in range(2):
        autopilot.apply_annual(b, inc, bal, div)
    n = b["annual"]["2026"]
    assert n["net"] == 60 and n["dps"] == 340 and n["loans"] == pytest.approx(old["loans"] * 1.1, abs=.01)
    assert b["annual"]["2025"] == old and len(b["annual"]) == 6


def test_quarterly_archive_only_grows():
    b = {"quarters": {"2026-03": {"net": 5.0, "nii": None, "loans": None, "src": "berita", "url": "a"}}}
    autopilot.add_quarter(b, "2026-03", {"net": 5.1, "nii": 9.0, "loans": 100.0, "src": "resmi", "url": "b"})
    assert b["quarters"]["2026-03"] == {"net": 5.1, "nii": 9.0, "loans": 100.0, "src": "resmi", "url": "b"}
    autopilot.add_quarter(b, "2026-03", {"net": 7.0, "nii": 8.0, "loans": None, "npl": .02, "src": "yahoo", "url": "c"})
    assert b["quarters"]["2026-03"]["net"] == 5.1 and b["quarters"]["2026-03"]["src"] == "resmi" and b["quarters"]["2026-03"]["npl"] == .02


def test_new_quarter_from_yahoo_is_added_to_the_archive():
    import pandas as pd
    b = copy.deepcopy(model.load("banks.json")["banks"]["BBNI"])
    before = copy.deepcopy(b["quarters"])
    last = b["quarters"]["2026-09"]["net"]
    income = pd.DataFrame({pd.Timestamp("2026-12-31"): [5.5e12], pd.Timestamp("2027-03-31"): [5.8e12], pd.Timestamp("2026-09-30"): [99e12]}, index=["Net Income"])
    autopilot.apply_quarters(b, income, "https://x")
    assert b["quarters"]["2026-12"]["net"] == pytest.approx(last + 5.5, abs=.001)
    assert b["quarters"]["2027-03"]["net"] == 5.8
    assert all(b["quarters"][p] == r for p, r in before.items())


def test_quarters_are_complete_and_consistent():
    for t, b in model.load("banks.json")["banks"].items():
        rows = model.quarters(b)
        assert [r["period"] for r in rows][:1] == ["2021-03"] and all(r["net"] and r["net"] > 0 for r in rows), t
        for y in b["annual"]:
            total = sum(r["net"] for r in rows if r["period"].startswith(y))
            assert total == pytest.approx(b["annual"][y]["net"], abs=.01), (t, y)
        for p, r in b["quarters"].items():
            assert r["url"].startswith("https://"), (t, p)


def test_owner_profit_is_net_income_not_comprehensive():
    text = """PARENT ENTITY 28,000,000 23,000,000 30,410,000 24,460,000
    NON CONTROLLING INTEREST 2,000,000 1,900,000
    PARENT ENTITY 25,000,000 24,000,000 27,088,000 26,543,000"""
    assert reports.owners(text, False)["net"] == [30.41, 24.46]
