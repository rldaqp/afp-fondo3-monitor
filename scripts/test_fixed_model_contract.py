import copy
import json
import unittest
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from build_fixed_models_intraday import build_snapshot, quote_record
from fixed_market_quotes import (google_html_quote, session_context, visible_google_stamp, yahoo_chart_quote,
                                 marketscreener_close_quote)
from fixed_model_contract import FACTORS, history_revision, recalculate, validate_history, validate_snapshot
from reconcile_fixed_history import main as reconcile_files, write_rows

ROOT = Path(__file__).resolve().parents[1]
NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 9, 3, 18, 30, tzinfo=NY)
PRICES = {"SPY": 773.17, "EEM": 67.47, "MCHI": 54.37, "QQQ": 717.67, "SPBLSCUP": 455.91}


def fixture():
    base = json.loads((ROOT / "public/data/fixed_models_2026.json").read_text(encoding="utf-8"))
    # Historical contract fixtures use the original fixed OLS coefficients.
    # The published base may instead describe a rolling levels model with
    # coefficients=null; never mutate the published calibration in this test.
    base["model_version"] = "historical-fixture"
    ret = base["models"]["retornos"]
    ret["coefficients"] = ret.get("historical_ols_coefficients", ret["coefficients"])
    if "historical_ols_coefficients" in base["models"]["niveles"]:
        base["models"]["niveles"]["coefficients"] = base["models"]["niveles"]["historical_ols_coefficients"]
    base["rows"] = [r for r in base["rows"] if r["fecha"] <= "2026-09-02"]
    official = {r["fecha"]: r["vc_sbs"] for r in base["rows"] if r.get("vc_sbs") is not None and r["fecha"] < "2026-09-01"}
    recalculate(base, official)
    return base, official


def provider(ticker, now, baseline):
    stamp = datetime(2026, 9, 3, 16, 0, tzinfo=NY)
    return quote_record(ticker, PRICES[ticker], stamp, True, baseline, now, "TEST")


class ModelTests(unittest.TestCase):
    def test_returns_matches_levels_dates(self):
        from rolling_levels import fit_returns, fit
        import numpy as np
        rows = json.loads((ROOT / "public/data/fixed_models_2026.json").read_text())["rows"]
        history = [dict(r) for r in rows if r["fecha"] <= "2026-12-16"]
        target = history[-1]["fecha"]
        model = fit_returns(history, target)
        levels = fit(history, target)
        for key in ("start", "end", "n"):
            self.assertEqual(model[key], levels[key])
        self.assertEqual(model["decay_sessions"], 12)
        data = np.array([[row[k] for k in [*FACTORS, "vc_sbs"]] for row in history[-17:]])
        changes = data[1:]/data[:-1]-1
        design = np.c_[np.ones(16), changes[:,:5]]
        w = np.exp(np.arange(-14,1)/12)
        x = design[:-1]
        beta = np.linalg.solve(x.T @ (w[:,None]*x), x.T @ (w*changes[:-1,5]))
        coeff = model["coefficients"]
        predicted = coeff["intercept"] + sum(coeff[k]*changes[-1,j] for j,k in enumerate(FACTORS))
        self.assertAlmostEqual(predicted, float(design[-1] @ beta))
        history[-1]["vc_sbs"] = 999
        history[-2]["vc_retornos"] = 888
        self.assertEqual(model, fit_returns(history, target))
        history[-2]["vc_sbs"] = None
        chained = fit_returns(history, target)
        self.assertEqual(chained["end"], fit(history, target)["end"])
        self.assertEqual(chained["end"], history[-3]["fecha"])

    def test_wls15_uses_only_past_paired_vc(self):
        from rolling_levels import fit_returns
        rows = json.loads((ROOT / "public/data/fixed_models_2026.json").read_text())["rows"]
        sample = [r for r in rows if r["fecha"] <= "2026-12-16"]
        expected = fit_returns(sample, "2026-12-17")
        self.assertEqual(expected["n"], 15)
        self.assertEqual(expected["end"], "2026-12-16")
        self.assertEqual(expected, fit_returns(sample+[dict(sample[-1], fecha="2026-12-17", vc_sbs=500)], "2026-12-17"))
        sample[-2]["vc_sbs"] = None
        self.assertEqual(fit_returns(sample,"2026-12-17")["end"], sample[-3]["fecha"])
        with self.assertRaises(ValueError):
            fit_returns(sample[-15:], "2026-12-17")

    def test_rolling_levels_survive_reconciliation(self):
        from reconcile_fixed_history import synchronize_calibration
        from rolling_levels import fit, START
        base = json.loads((ROOT / "public/data/fixed_models_2026.json").read_text())
        base["rows"] = [r for r in base["rows"] if r["fecha"] < START]
        base["level_fits"] = {}
        vals = {r["fecha"]: r["vc_sbs"] for r in base["rows"] if r.get("vc_sbs")}
        from rolling_levels import fit_returns
        base["return_fits"] = {}
        returns = fit_returns(base["rows"], START)["coefficients"]
        for _ in range(2):
            synchronize_calibration(base, START)
            recalculate(base, vals)
            model = base["models"]["niveles"]
            self.assertEqual(model["coefficients"], fit(base["rows"], START)["coefficients"])
            self.assertNotEqual(model["coefficients"], model["historical_ols_coefficients"])
            self.assertEqual(returns, base["models"]["retornos"]["coefficients"])
        point = dict(base["rows"][-1], fecha=START, vc_sbs=900)
        base["rows"].append(point)
        self.assertEqual(fit(base["rows"], START)["coefficients"], model["coefficients"])
        synchronize_calibration(base, START)
        recalculate(base, vals)
        locked = point["vc_niveles"]
        locked_rate = point["ret_vc_estimado"]
        self.assertAlmostEqual(locked_rate, returns["intercept"])
        vals[START] = 62
        recalculate(base, vals)
        synchronize_calibration(base, "2026-12-21")
        recalculate(base, vals)
        self.assertEqual(point["vc_niveles"], locked)
        self.assertEqual(point["ret_vc_estimado"], locked_rate)
        self.assertEqual(base["return_fits"][START]["coefficients"], returns)
        self.assertEqual(base["models"]["niveles"]["end"], base["models"]["retornos"]["end"])

    def test_new_sbs_reanchors_without_freezing_prediction(self):
        base, official = fixture()
        old = base["rows"][-1]["vc_retornos"]
        levels = base["rows"][-1]["vc_niveles"]
        official["2026-09-01"] = 70.8600385
        recalculate(base, official)
        self.assertNotAlmostEqual(old, base["rows"][-1]["vc_retornos"])
        self.assertAlmostEqual(base["rows"][-1]["vc_retornos"], 71.35135408080643)
        self.assertEqual(base["rows"][-1]["vc_niveles"], levels)
        self.assertEqual(base["latest"]["latest_sbs_date"], "2026-09-01")
        validate_history(base, official)

    def test_later_sbs_reanchors_again(self):
        base, official = fixture()
        official["2026-09-01"] = 70.8600385
        official["2026-09-02"] = 71.2  # Synthetic arrival, not a published VC.
        recalculate(base, official)
        with patch("build_fixed_models_intraday.liquid_snapshot", provider), patch("build_fixed_models_intraday.google_finance_snapshot", provider):
            snap = build_snapshot(base, NOW)
        self.assertEqual(snap["models"]["retornos"]["base_vc"], 71.2)

    def test_stale_anchor_rejected(self):
        base, official = fixture()
        official["2026-09-01"] = 70.8600385
        recalculate(base, official)
        base["rows"][-1]["vc_retornos"] = 72.03148401873725
        with self.assertRaises(AssertionError):
            validate_history(base, official)

    def test_duplicate_date_rejected(self):
        base, official = fixture()
        base["rows"].append(copy.deepcopy(base["rows"][-1]))
        with self.assertRaises(AssertionError):
            validate_history(base, official)

    def test_full_snapshot_and_invariants(self):
        base, official = fixture()
        official["2026-09-01"] = 70.8600385
        recalculate(base, official)
        with patch("build_fixed_models_intraday.liquid_snapshot", provider), patch("build_fixed_models_intraday.google_finance_snapshot", provider):
            snap = build_snapshot(base, NOW)
        self.assertTrue(snap["close_consolidated"])
        self.assertEqual(snap["fresh_factors"], 5)
        self.assertAlmostEqual(snap["models"]["niveles"]["vc_intraday"], 71.89226492138391)
        self.assertAlmostEqual(snap["models"]["retornos"]["vc_intraday"], 71.56739607989294, places=4)
        for change in ("return", "price_previous", "timestamp", "quote_timestamp"):
            bad = copy.deepcopy(snap)
            bad["tickers"][0][change] = {"return": .99, "price_previous": 1, "timestamp": "2026-09-02", "quote_timestamp": "2026-09-03T15:55:00-04:00"}[change]
            with self.assertRaises(AssertionError, msg=change):
                validate_snapshot(base, bad)
        bad = copy.deepcopy(snap)
        bad["base_revision"] = "old"
        with self.assertRaises(AssertionError):
            validate_snapshot(base, bad)
        bad = copy.deepcopy(snap)
        bad["tickers"].append(copy.deepcopy(bad["tickers"][0]))
        with self.assertRaises(AssertionError):
            validate_snapshot(base, bad)

    def test_missing_quote_cannot_become_current_close(self):
        base, _ = fixture()
        with patch("build_fixed_models_intraday.liquid_snapshot", provider), patch("build_fixed_models_intraday.google_finance_snapshot", side_effect=ValueError("missing")), patch("build_fixed_models_intraday.google_browser_snapshot", side_effect=ValueError("missing")), patch("build_fixed_models_intraday.marketscreener_snapshot", side_effect=ValueError("missing")):
            snap = build_snapshot(base, NOW)
        self.assertEqual(snap["fresh_factors"], 4)
        self.assertFalse(snap["close_consolidated"])
        self.assertEqual(snap["tickers"][-1]["timestamp"], "2026-09-02")

    def test_night_retry_keeps_four_confirmed_factors(self):
        base, _ = fixture()
        with patch("build_fixed_models_intraday.liquid_snapshot", provider), patch("build_fixed_models_intraday.google_finance_snapshot", side_effect=ValueError("missing")), patch("build_fixed_models_intraday.google_browser_snapshot", side_effect=ValueError("missing")), patch("build_fixed_models_intraday.marketscreener_snapshot", side_effect=ValueError("missing")):
            partial = build_snapshot(base, NOW)
        from datetime import timedelta
        with patch("build_fixed_models_intraday.liquid_snapshot", side_effect=AssertionError("already confirmed")) as liquid, patch("build_fixed_models_intraday.google_finance_snapshot", provider):
            recovered = build_snapshot(base, NOW + timedelta(hours=10), partial)
        liquid.assert_not_called()
        self.assertTrue(recovered["close_consolidated"])
        self.assertEqual(recovered["signal_date"], partial["signal_date"])
        self.assertEqual(recovered["fresh_factors"], 5)

    def test_bvl_rendered_fallback_confirms_same_session(self):
        base, _ = fixture()
        with patch("build_fixed_models_intraday.liquid_snapshot", provider), patch("build_fixed_models_intraday.google_finance_snapshot", side_effect=ValueError("missing")), patch("build_fixed_models_intraday.google_browser_snapshot", provider):
            snap = build_snapshot(base, NOW)
        self.assertTrue(snap["close_consolidated"])
        self.assertEqual(snap["fresh_factors"], 5)

    def test_bvl_holiday_preserves_real_date_and_consolidates_four(self):
        base, official = fixture()
        prior = base["rows"][-1]
        prior["fecha"] = "2026-12-07"
        recalculate(base, official)
        now = datetime(2026, 12, 8, 18, 30, tzinfo=NY)
        def holiday_provider(ticker, now, baseline):
            return quote_record(ticker, baseline["price"] * 1.001,
                                datetime(2026, 12, 8, 16, 0, tzinfo=NY), True, baseline, now, "TEST")
        with patch("build_fixed_models_intraday.liquid_snapshot", holiday_provider), patch("build_fixed_models_intraday.google_finance_snapshot", side_effect=AssertionError("BVL closed")):
            snap = build_snapshot(base, now)
        self.assertEqual(snap["fresh_factors"], 4)
        self.assertTrue(snap["close_consolidated"])
        self.assertEqual(snap["tickers"][-1]["timestamp"], "2026-12-07")
        self.assertEqual(snap["tickers"][-1]["return"], 0)

    def test_same_inputs_reproduce_sheet(self):
        base, official = fixture()
        official["2026-09-01"] = 70.8600385
        recalculate(base, official)
        prices = {**PRICES, "SPY": 773.11, "EEM": 67.48, "QQQ": 717.61}
        lc, rc = (base["models"][k]["coefficients"] for k in ("niveles", "retornos"))
        prev = {"SPY": 765.16, "EEM": 67.15, "MCHI": 54.54, "QQQ": 709.24, "SPBLSCUP": 455.17}
        level = lc["intercept"] + sum(lc[f]*prices[f] for f in FACTORS)
        ret = rc["intercept"] + sum(rc[f]*(prices[f]/prev[f]-1) for f in FACTORS)
        value = base["rows"][-1]["vc_retornos"]*(1+ret)
        self.assertEqual(f"{level:.4f}", "71.8996")
        self.assertEqual(f"{value:.4f}", "71.5736")

    def test_confirmed_close_saved_once_and_repeated_run_is_idempotent(self):
        base, official = fixture()
        official["2026-09-01"] = 70.8600385
        recalculate(base, official)
        with patch("build_fixed_models_intraday.liquid_snapshot", provider), patch("build_fixed_models_intraday.google_finance_snapshot", provider):
            snap = build_snapshot(base, NOW)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in ("public/data", "data/rolling90", "data/fixed_models"):
                (root/path).mkdir(parents=True)
            (root/"public/data/fixed_models_2026.json").write_text(json.dumps(base))
            (root/"public/data/fixed_models_intraday.json").write_text(json.dumps(snap))
            write_rows(root/"data/rolling90/sbs_profuturo_f3.csv", [{"fecha": k, "valor_cuota": official[k]} for k in sorted(official)])
            for name, factors in (("yahoo_levels_2026.csv", FACTORS[:-1]), ("spblscup_levels_2026.csv", ["SPBLSCUP"])):
                write_rows(root/"data/fixed_models"/name, [{"fecha": "2026-09-02", **{f: base["rows"][-1][f] for f in factors}, "source": "TEST"}])
            reconcile_files(root=root)
            first = json.loads((root/"public/data/fixed_models_2026.json").read_text())
            reconcile_files(root=root)
            second = json.loads((root/"public/data/fixed_models_2026.json").read_text())
            self.assertEqual(first["data_revision"], second["data_revision"])
            self.assertEqual([r["fecha"] for r in second["rows"]].count("2026-09-03"), 1)
            self.assertAlmostEqual(second["rows"][-1]["vc_retornos"], snap["models"]["retornos"]["vc_intraday"])


class QuoteTests(unittest.TestCase):
    def chart(self, last_hour=16, last_minute=0):
        last = datetime(2026, 9, 3, last_hour, last_minute, tzinfo=NY)
        first = datetime(2026, 9, 3, 15, 55, tzinfo=NY)
        return {"chart": {"result": [{"meta": {"symbol": "SPY", "regularMarketPrice": 773.17, "regularMarketTime": int(last.timestamp())},
                "timestamp": [int(first.timestamp()), int(last.timestamp())], "indicators": {"quote": [{"close": [773.11, 773.17]}]}}]}}

    def test_yahoo_keeps_1600_closing_print(self):
        price, stamp, confirmed = yahoo_chart_quote(self.chart(), "SPY", NOW)
        self.assertEqual(price, 773.17)
        self.assertEqual(stamp.hour, 16)
        self.assertTrue(confirmed)

    def test_1555_bar_is_not_final_close(self):
        _, _, confirmed = yahoo_chart_quote(self.chart(15, 55), "SPY", NOW)
        self.assertFalse(confirmed)

    def test_wrong_yahoo_symbol_rejected(self):
        with self.assertRaises(ValueError):
            yahoo_chart_quote(self.chart(), "EEM", NOW)

    def test_spblscup_intraday_observation_expires_and_never_closes(self):
        from build_fixed_models_intraday import observed_google_snapshot
        item = dict(price=354.35, timestamp="2026-12-18T12:46:33-05:00",
                    kind="intraday", verification="direct_browser",
                    url="https://www.google.com/finance/quote/SPBLSCUP:INDEXSP?hl=es&gl=pe")
        def read_at(clock):
            now = datetime.fromisoformat("2026-12-18T" + clock + "-05:00")
            with patch.object(Path, "read_text", return_value=json.dumps({"2026-12-18": item})):
                return observed_google_snapshot("SPBLSCUP", now, {"price":352.71, "date":"2026-12-17"})
        quote = read_at("12:58:33")
        self.assertTrue(quote["fresh"])
        self.assertFalse(quote["close_confirmed"])
        self.assertAlmostEqual(quote["retorno"], 354.35 / 352.71 - 1)
        for clock in ("12:46:32", "12:58:34", "16:01:00"):
            with self.assertRaises(ValueError):
                read_at(clock)
        item["url"] = item["url"].replace("SPBLSCUP", "SPBLSCUT")
        with self.assertRaises(ValueError):
            read_at("12:47:00")

    def test_google_visible_price_date_without_attributes(self):
        html = '<main>S&amp;P Peru Select 20% Capped Index (USD) 455.91 +0.16% 1D Sep 3, 4:57:49 PM GMT-4</main>'
        price, stamp, confirmed = google_html_quote(html, "SPBLSCUP", "INDEXSP", NOW)
        self.assertEqual(price, 455.91)
        self.assertEqual(stamp.isoformat(), "2026-09-03T16:57:49-04:00")
        self.assertTrue(confirmed)

    def test_google_utc_and_accented_index_label(self):
        html = "<main>S&amp;P Perú Select 20% Capped (USD) 455.91 Sep 3, 4:57:49 PM UTC-4</main>"
        price, stamp, confirmed = google_html_quote(html, "SPBLSCUP", "INDEXSP", NOW)
        self.assertEqual(price, 455.91)
        self.assertTrue(confirmed)
        self.assertEqual(stamp.isoformat(), "2026-09-03T16:57:49-04:00")

    def test_bvl_summer_close_and_reject_preclose(self):
        ctx = session_context(NOW)
        self.assertEqual((ctx["bvl_close"].hour, ctx["bvl_close"].minute), (14, 59))
        html = "<main>S&amp;P Peru Select 20% Capped Index (USD) 455.91 Sep 3, 3:55 PM GMT-4</main>"
        self.assertFalse(google_html_quote(html, "SPBLSCUP", "INDEXSP", NOW)[2])

    def test_google_spanish_mobile_header(self):
        now = datetime(2026, 12, 16, 21, 0, tzinfo=NY)
        html = "<main>SPBLSCUP:INDEXSP S&amp;P Peru Select 20% Capped Index (USD) Seguir 345,42 ↓ -0,29% (-1,01) 1 d 16 dic, 20:49:33 UTC-5 Precio: 344,96 Cierre ant 346,43</main>"
        price, stamp, confirmed = google_html_quote(html, "SPBLSCUP", "INDEXSP", now)
        self.assertEqual(price, 345.42)
        self.assertEqual(stamp.isoformat(), "2026-12-16T20:49:33-05:00")
        self.assertTrue(confirmed)


    def test_google_beta_spblscup_own_header(self):
        now = datetime(2026, 12, 17, 16, 21, tzinfo=NY)
        # Structure observed directly on Google Finance on December 17, 2026.
        html = """<meta property="og:url" content="https://www.google.com/finance/quote/SPBLSCUP:INDEXSP?hl=es">
        <aside><span jsname="Pdsbrc">1.026,27</span><div class="jZZ2de">16 dic, 16:00 UTC-5</div></aside>
        <main>SPBLSCUP:INDEXSP Añadir a la lista
        <div class="KycIzb"><div class="YTGvuc"><h1>S&amp;P Peru Select 20% Capped Index (USD)</h1></div>
        <div class="LhDNu"><div class="zhtAvb"><div class="ujg0He"><div class="N6SYTe">
        <span jsname="Pdsbrc"><span>352,71</span></span></div><div class="DAicsd">+2,18% (+7,51) Hoy</div>
        </div><div class="jZZ2de">17 dic , 16:19:18 UTC-5</div></div></div></div>
        </main>"""
        price, stamp, confirmed = google_html_quote(html, "SPBLSCUP", "INDEXSP", now)
        self.assertEqual(price, 352.71)
        self.assertEqual(stamp.isoformat(), "2026-12-17T16:19:18-05:00")
        self.assertTrue(confirmed)
        stale = html.replace("17 dic , 16:19:18", "16 dic , 16:19:18")
        self.assertFalse(google_html_quote(stale, "SPBLSCUP", "INDEXSP", now)[2])
        missing = html.replace('<div class="jZZ2de">17 dic , 16:19:18 UTC-5</div>', '')
        with self.assertRaises(ValueError):
            google_html_quote(missing, "SPBLSCUP", "INDEXSP", now)
        wrong = html.replace("SPBLSCUP:INDEXSP", "SPBLSCUT:INDEXSP", 1)
        with self.assertRaises(ValueError):
            google_html_quote(wrong, "SPBLSCUP", "INDEXSP", now)

    def test_google_beta_text_fallback(self):
        now = datetime(2026, 12, 17, 16, 21, tzinfo=NY)
        html = "<main>SPBLSCUP:INDEXSP S&amp;P Peru Select 20% Capped Index (USD) Añadir a la lista 352,71 +2,18% (+7,51) Hoy 17 dic , 16:19:18 UTC-5</main>"
        price, stamp, confirmed = google_html_quote(html, "SPBLSCUP", "INDEXSP", now)
        self.assertEqual(price, 352.71)
        self.assertTrue(confirmed)

    def test_google_spanish_legacy_price_node(self):
        now = datetime(2026, 12, 16, 21, 0, tzinfo=NY)
        html = '<main><div class="YMlKec fxKbKc">345,42</div>16 dic, 20:49:33 UTC-5</main>'
        self.assertEqual(google_html_quote(html, "SPBLSCUP", "INDEXSP", now)[0], 345.42)

    def test_google_scopes_timestamp_to_main_quote(self):
        stamp = int(datetime(2026, 9, 2, 16, 0, tzinfo=NY).timestamp())
        html = f'<main><div data-exchange="INDEXSP" data-last-price="455.91" data-last-normal-market-timestamp="{stamp}"><div class="YMlKec fxKbKc">455.91</div></div></main><aside data-last-normal-market-timestamp="1788469069">other</aside>'
        _, date, confirmed = google_html_quote(html, "SPBLSCUP", "INDEXSP", NOW)
        self.assertEqual(date.date().isoformat(), "2026-09-02")
        self.assertFalse(confirmed)

    def test_google_missing_own_date_rejected(self):
        with self.assertRaises(ValueError):
            google_html_quote('<main><div class="YMlKec fxKbKc">455.91</div></main><aside data-last-normal-market-timestamp="1788469069">other</aside>', "SPBLSCUP", "INDEXSP", NOW)

    def test_google_etf_text_layout_excludes_after_hours(self):
        html = '<title>iShares MSCI China ETF (MCHI) Price &amp; News - Google Finance</title><main>MCHI:NASDAQ iShares MSCI China ETF $54.37 -0.31% 1D $55.99 After hours Closed: Sep 3, 4:00:00 PM GMT-4</main>'
        price, stamp, confirmed = google_html_quote(html, "MCHI", "NASDAQ", NOW)
        self.assertEqual(price, 54.37)
        self.assertEqual(stamp.hour, 16)
        self.assertTrue(confirmed)

    def test_year_rollover(self):
        now = datetime(2027, 1, 2, 9, 0, tzinfo=NY)
        self.assertEqual(visible_google_stamp("Dec 31, 4:00 PM GMT-5", now).year, 2026)

    def test_preopen_weekend_and_holiday_use_previous_session(self):
        for value, expected in [("2026-09-04T08:00", "2026-09-03"), ("2026-09-05T14:00", "2026-09-04"), ("2026-09-07T14:00", "2026-09-04")]:
            ctx = session_context(datetime.fromisoformat(value).replace(tzinfo=NY))
            self.assertEqual(ctx["date"], expected)
            self.assertFalse(ctx["market_open"])

    def test_early_close_and_dst(self):
        ctx = session_context(datetime(2026, 11, 27, 14, 0, tzinfo=NY))
        self.assertEqual(ctx["close"].hour, 13)
        self.assertFalse(ctx["market_open"])
        self.assertEqual(ctx["close"].utcoffset().total_seconds(), -5*3600)

    def test_bvl_has_independent_local_close(self):
        # 15:55 Lima: la BVL sigue en subasta de cierre, aunque NYSE no ha cerrado.
        auction = session_context(datetime(2026, 12, 16, 15, 55, tzinfo=NY))
        self.assertTrue(auction["market_open"])
        self.assertTrue(auction["bvl_market_open"])
        self.assertEqual(auction["bvl_phase"], "SUBASTA DE CIERRE")
        # 15:59 Lima: termina la sesión regular/subasta BVL; NYSE sigue abierta un minuto.
        closed = session_context(datetime(2026, 12, 16, 15, 59, tzinfo=NY))
        self.assertTrue(closed["market_open"])
        self.assertFalse(closed["bvl_market_open"])
        self.assertEqual(closed["bvl_phase"], "AFTER MARKET (CONDICIONAL)")
        self.assertEqual(closed["bvl_close"].hour, 15)
        self.assertEqual(closed["bvl_close"].minute, 59)
        # Tras 16:05 ya terminó también el after-market.
        after = session_context(datetime(2026, 12, 16, 16, 6, tzinfo=NY))
        self.assertFalse(after["bvl_market_open"])
        self.assertEqual(after["bvl_phase"], "CERRADA")



    def test_bvl_short_sessions_dec24_dec31(self):
        for day, ny_close in ((24, 13), (31, 16)):
            with self.subTest(day=day):
                auction = session_context(datetime(2026, 12, day, 11, 55, tzinfo=NY))
                self.assertEqual(auction["bvl_phase"], "SUBASTA DE CIERRE")
                self.assertTrue(auction["bvl_market_open"])
                closed = session_context(datetime(2026, 12, day, 12, 1, tzinfo=NY))
                self.assertEqual(closed["bvl_close"].strftime("%H:%M"), "11:59")
                self.assertFalse(closed["bvl_market_open"])
                self.assertEqual(closed["bvl_phase"], "AFTER MARKET (CONDICIONAL)")
                self.assertEqual(closed["close"].hour, ny_close)
                self.assertTrue(closed["market_open"])
                self.assertEqual(session_context(datetime(2026, 12, day, 12, 6, tzinfo=NY))["bvl_phase"], "CERRADA")
        self.assertEqual(session_context(datetime(2026, 12, 28, 16, 10, tzinfo=NY))["bvl_close"].strftime("%H:%M"), "15:59")

    def test_marketscreener_exact_dated_close(self):
        # Minimal fixture matching the actual observed USD Price Return quote and two tables.
        html = """<h1>Quotes S&amp;P Peru Select 20% Capped (USD) PR</h1>
          <div>Real-time USA 04:47:19 2026-12-24 pm EST</div><div>357.76 PTS</div>
          <table id="cotation-5days-table"><tr><th></th><th>2026-12-23</th><th>2026-12-24</th></tr>
          <tr><td>Last</td><td>357.18</td><td>357.76</td></tr></table>
          <table id="hdt"><tr><th>Date</th><th>Opening</th><th>High</th><th>Low</th><th>Close</th></tr>
          <tr><td>2026-12-24</td><td>356.89</td><td>359.03</td><td>356.89</td><td>357.76</td></tr>
          <tr><td>2026-12-23</td><td>352.73</td><td>357.63</td><td>351.74</td><td>357.18</td></tr></table>"""
        now = datetime(2026, 12, 25, 16, 30, tzinfo=NY)
        prev = {"date":"2026-12-23", "price":357.17999267578125}
        price, stamp, confirmed = marketscreener_close_quote(html, now, prev)
        self.assertEqual(price, 357.76)
        self.assertEqual(stamp.isoformat(), "2026-12-24T16:47:19-05:00")
        self.assertTrue(confirmed)
        for bad in (html.replace("(USD) PR", "(USD) TR"), html.replace("(USD) PR", "(PEN) PR"),
                    html.replace("04:47:19 2026-12-24 pm EST","11:47:19 2026-12-24 am EST"),
                    html.replace("04:47:19 2026-12-24 pm EST","04:47:19 2026-12-23 pm EST"),
                    html.replace("357.76 PTS","357.75 PTS"),
                    html.replace("<td>357.18</td></tr></table>","<td>350.00</td></tr></table>")):
            with self.assertRaises(ValueError):
                marketscreener_close_quote(bad, now, prev)
        with self.assertRaises(ValueError):
            marketscreener_close_quote(html, datetime(2026,12,24,12,30,tzinfo=NY),prev)



class PeruQuoteTests(unittest.TestCase):
    @patch("build_fixed_models_intraday.requests.get")
    def test_peru_identity_and_freshness(self, get):
        from build_fixed_models_intraday import yahoo_peru_snapshot
        now = datetime(2026, 12, 18, 13, 8, tzinfo=NY)
        baseline = {"price": 352.71, "date": "2026-12-17"}
        meta = {"symbol": "^SPBLSCUP", "instrumentType": "INDEX", "currency": "USD"}
        item = {"meta": meta, "timestamp": [int(now.timestamp()) - 60],
                "indicators": {"quote": [{"close": [353.98]}]}}
        get.return_value.json.return_value = {"chart": {"result": [item]}}
        quote = yahoo_peru_snapshot(now, baseline)
        self.assertTrue(quote["fresh"])
        self.assertFalse(quote["close_confirmed"])
        self.assertAlmostEqual(quote["retorno"], 353.98 / 352.71 - 1)
        for key, wrong in (("symbol", "^SPBLSCUT"), ("currency", "PEN"), ("instrumentType", "ETF")):
            with patch.dict(meta, {key: wrong}), self.assertRaises(ValueError):
                yahoo_peru_snapshot(now, baseline)
        item["timestamp"] = [int(now.timestamp()) - 721]
        self.assertFalse(yahoo_peru_snapshot(now, baseline)["fresh"])
        item["timestamp"] = [int(now.timestamp()) - 86400]
        with self.assertRaises(ValueError):
            yahoo_peru_snapshot(now, baseline)


if __name__ == "__main__":
    unittest.main()

