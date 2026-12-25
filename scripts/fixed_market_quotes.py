"""Dated regular-session quotes; never infer a quote date from a fallback price."""
from __future__ import annotations

import math
import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
from bs4 import BeautifulSoup

NY = ZoneInfo("America/New_York")
LIMA = ZoneInfo("America/Lima")
# BVL: aviso oficial 02/12/2026, sesión continua especial del 24 y 31.
# https://documents.bvl.com.pe/empresas/alertas/Aviso%20Horario%20Diciembre%202026.pdf
BVL_SHORT_SESSIONS = {"2026-12-24", "2026-12-31"}
MARKETSCREENER_SPBLSCUP_URL = "https://www.marketscreener.com/quote/index/S-P-PERU-SELECT-20-CAPPED-196411057/quotes/"
SPBLSCUP_LABEL = r"S&P(?:\s*/\s*BVL)?\s+Per[uú]\s+Select\s+20\s*%\s+Capped(?:\s+Index)?\s*\(USD\)"


def session_context(now):
    now = now.astimezone(NY)
    local_now = now.astimezone(LIMA)
    cal = xcals.get_calendar("XNYS")
    session = cal.date_to_session(now.date().isoformat(), direction="previous")
    if now < cal.session_open(session):
        session = cal.previous_session(session)
    session_date = session.date()
    opening = cal.session_open(session).to_pydatetime().astimezone(NY)
    closing = cal.session_close(session).to_pydatetime().astimezone(NY)
    following = cal.next_session(session)

    # La BVL tiene un horario propio: negociación continua 09:30–15:50,
    # subasta de cierre 15:50–15:59 y after-market condicional 16:00–16:05.
    # No se debe mantener la BVL abierta hasta el cierre de Nueva York.
    from fixed_model_contract import BVL_HOLIDAYS
    bvl_holiday = session_date.isoformat() in BVL_HOLIDAYS or session_date.weekday() >= 5
    # Lima does not change clocks; the BVL schedule shifts with US DST.
    shift = timedelta(hours=1) if opening.astimezone(NY).dst() else timedelta(0)
    def bvl_time(hour, minute):
        return (datetime.combine(session_date, time(hour, minute)) - shift).time()
    short = session_date.isoformat() in BVL_SHORT_SESSIONS
    # Horario especial publicado en hora de Lima; no depende del DST de NY.
    regular_end = time(11, 50) if short else bvl_time(15, 50)
    auction_end = time(11, 59) if short else bvl_time(15, 59)
    after_end = time(12, 5) if short else bvl_time(16, 5)
    bvl_close = datetime.combine(session_date, auction_end, tzinfo=LIMA)
    same_bvl_day = local_now.date() == session_date
    local_time = local_now.timetz().replace(tzinfo=None)
    if bvl_holiday or not same_bvl_day:
        bvl_phase = "FERIADO / SIN RUEDA"
    elif local_time < bvl_time(9, 15):
        bvl_phase = "PREAPERTURA NO INICIADA"
    elif local_time < bvl_time(9, 30):
        bvl_phase = "SUBASTA DE APERTURA"
    elif local_time < regular_end:
        bvl_phase = "NEGOCIACIÓN REGULAR"
    elif local_time < auction_end:
        bvl_phase = "SUBASTA DE CIERRE"
    elif local_time < after_end:
        bvl_phase = "AFTER MARKET (CONDICIONAL)"
    else:
        bvl_phase = "CERRADA"
    bvl_market_open = (
        not bvl_holiday and same_bvl_day
        and bvl_time(9, 15) <= local_time < auction_end
    )
    return {"date": session_date.isoformat(), "open": opening, "close": closing,
            "next_open": cal.session_open(following).to_pydatetime().astimezone(NY),
            "next_close": cal.session_close(following).to_pydatetime().astimezone(NY),
            "market_open": opening <= now < closing,
            "bvl_market_open": bvl_market_open, "bvl_phase": bvl_phase,
            "bvl_close": bvl_close, "bvl_close_lima": bvl_close.isoformat()}


def positive(value):
    return value is not None and math.isfinite(float(value)) and float(value) > 0


def yahoo_chart_quote(payload, ticker, now):
    """Keep Yahoo's 16:00 closing print, which yfinance's 5m cleanup can remove."""
    result = (payload.get("chart", {}).get("result") or [None])[0]
    if not result or result.get("meta", {}).get("symbol") != ticker:
        raise ValueError(f"Yahoo: instrumento inesperado para {ticker}")
    ctx = session_context(now)
    meta = result["meta"]
    quotes = (result.get("indicators", {}).get("quote") or [{}])[0].get("close", [])
    bars = []
    for ts, value in zip(result.get("timestamp", []), quotes):
        stamp = datetime.fromtimestamp(ts, tz=NY)
        if positive(value) and ctx["open"] <= stamp <= min(now, ctx["close"]):
            bars.append((stamp, float(value)))
    regular_time = meta.get("regularMarketTime")
    if regular_time and positive(meta.get("regularMarketPrice")):
        stamp = datetime.fromtimestamp(regular_time, tz=NY)
        # regularMarketPrice is not the post-market quote. Require its own time.
        if ctx["close"] <= stamp <= min(now, ctx["close"] + timedelta(minutes=10)):
            return float(meta["regularMarketPrice"]), stamp, True
    if not bars:
        raise ValueError(f"Yahoo: {ticker} sin cotización de {ctx['date']}")
    stamp, price = max(bars)
    return price, stamp, now >= ctx["close"] and stamp == ctx["close"]


def visible_google_stamp(text, now):
    match = re.search(
        r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{1,2}),?\s+"
        r"(?:(\d{4}),?\s+)?(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)\s+"
        r"(?:GMT|UTC)\s*([+−-]\d{1,2})(?::(\d{2}))?", text, re.I,
    )
    if not match:
        spanish = re.search(
            r"\b(\d{1,2})\s+(ene|feb|mar|abr|may|jun|jul|ago|sep|sept|oct|nov|dic)\.?\s*,?\s+"
            r"(?:(\d{4}),?\s+)?(\d{1,2}):(\d{2})(?::(\d{2}))?\s*"
            r"(?:GMT|UTC)\s*([+−-]\d{1,2})(?::(\d{2}))?", text, re.I)
        if not spanish:
            return None
        day, month, year, hour, minute, second, offset, offminute = spanish.groups()
        months_es = {"ene":"Jan","feb":"Feb","mar":"Mar","abr":"Apr","may":"May","jun":"Jun","jul":"Jul","ago":"Aug","sep":"Sep","sept":"Sep","oct":"Oct","nov":"Nov","dic":"Dec"}
        month = months_es[month.lower()]
        h = int(hour)
        if h > 23:
            return None
        ampm = "PM" if h >= 12 else "AM"
        hour = str(h % 12 or 12)
    else:
        month, day, year, hour, minute, second, ampm, offset, offminute = match.groups()
    months = "jan feb mar apr may jun jul aug sep oct nov dec".split()
    hours = int(offset.replace("−", "-"))
    tz = timezone(timedelta(minutes=hours * 60 + (1 if hours >= 0 else -1) * int(offminute or 0)))
    hour = int(hour) % 12 + (12 if ampm.upper() == "PM" else 0)
    years = [int(year)] if year else [now.year - 1, now.year, now.year + 1]
    candidates = [datetime(y, months.index(month.lower()) + 1, int(day), hour,
                           int(minute), int(second or 0), tzinfo=tz).astimezone(NY) for y in years]
    stamp = min(candidates, key=lambda d: abs((now - d).total_seconds()))
    return stamp if stamp <= now + timedelta(minutes=1) else None


def google_number(value):
    value = re.sub(r"[^\d.,+-]", "", value)
    if "," in value and ("." not in value and len(value.rsplit(",", 1)[1]) <= 2 or "." in value and value.rfind(",") > value.rfind(".")):
        value = value.replace(".", "").replace(",", ".")
    else:
        value = value.replace(",", "")
    return float(value)


def google_beta_spblscup_quote(main, now):
    """Read Google beta's regular quote and time from its own instrument header."""
    for heading in main.select('h1, [role="heading"]'):
        title = re.sub(r"\s+", " ", heading.get_text(" ", strip=True))
        if not re.fullmatch(SPBLSCUP_LABEL, title, re.I):
            continue
        saw_price = False
        for panel in list(heading.parents)[:5]:
            if panel is main or panel.name in ("body", "html", "[document]"):
                break
            prices = panel.select('[jsname="Pdsbrc"]') or panel.select(".N6SYTe")
            dates = panel.select(".jZZ2de")
            if len(prices) > 1 or len(dates) > 1:
                break
            if prices:
                saw_price = True
            if len(prices) == len(dates) == 1:
                price = google_number(prices[0].get_text(" ", strip=True))
                stamp = visible_google_stamp(dates[0].get_text(" ", strip=True), now)
                if not positive(price) or stamp is None:
                    raise ValueError("Google beta: SPBLSCUP sin precio y hora propios verificables")
                return price, stamp
        if saw_price:
            raise ValueError("Google beta: SPBLSCUP sin hora propia en cabecera")
    return None


def google_html_quote(html, ticker, exchange, now):
    soup = BeautifulSoup(html, "lxml")
    # Canonical URL identifies the page; sidebar instruments must never be used.
    canonical = soup.find("meta", attrs={"property": "og:url"})
    if canonical and f"/quote/{ticker}:{exchange}" not in canonical.get("content", ""):
        raise ValueError("Google Finance devolvió otro instrumento")
    main = soup.select_one('main') or soup.select_one('[role="main"]') or soup
    beta = google_beta_spblscup_quote(main, now) if ticker == "SPBLSCUP" else None
    # Structured quote metadata is independent of Google visual layout.
    if beta is None and ticker == "SPBLSCUP":
        for owner in main.select('[data-last-price][data-last-normal-market-timestamp]'):
            if owner.get("data-symbol") != ticker or owner.get("data-exchange") != exchange:
                continue
            try:
                candidate = float(owner["data-last-price"])
                sec = int(owner["data-last-normal-market-timestamp"])
                dated = datetime.fromtimestamp(sec / 1000 if sec > 10_000_000_000 else sec, tz=NY)
                if positive(candidate) and dated.date().isoformat() == session_context(now)["date"] and dated <= now + timedelta(minutes=1):
                    beta = (candidate, dated)
                    break
            except (ValueError, TypeError, OverflowError, OSError):
                continue
    price_node = main.select_one('.YMlKec.fxKbKc')
    if beta is not None:
        price, stamp = beta
    elif price_node:
        price_text = price_node.get_text(" ", strip=True)
        price = google_number(price_text)
        owner = price_node.find_parent(attrs={"data-last-price": True})
        if owner and owner.get("data-exchange") not in (None, exchange):
            raise ValueError("Google: precio principal de otra bolsa")
        raw_stamp = owner.get("data-last-normal-market-timestamp") if owner else None
        stamp = None
        if raw_stamp:
            sec = int(raw_stamp)
            stamp = datetime.fromtimestamp(sec / 1000 if sec > 10_000_000_000 else sec, tz=NY)
        # Scope visible date to the quote header, ending before chart/sidebar.
        text = main.get_text(" ", strip=True)
        start = text.find(price_text)
        header = text[start:start + 700] if start >= 0 else ""
        visible = visible_google_stamp(header, now)
        if visible is not None:
            stamp = visible
    else:
        # Google also serves a text-first layout without the legacy data attrs.
        text = re.sub(r"\s+", " ", main.get_text(" ", strip=True))
        if ticker == "SPBLSCUP":
            label = SPBLSCUP_LABEL
        else:
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
            marker = f" ({ticker})"
            if marker not in title or f"{ticker}:{exchange}" not in text:
                raise ValueError(f"Google: {ticker} sin identidad principal verificable")
            label = re.escape(title.split(marker)[0])
        # The FIRST price next to the instrument name is the regular quote;
        # the second may be after-hours and must not replace it.
        match = re.search(label + r"\s+(?:(?:Seguir|Following|Follow|Añadir a la lista(?: de seguimiento)?)\s+)*\$?([\d.,]+)", text, re.I)
        if not match:
            raise ValueError(f"Google: {ticker} sin precio principal")
        price = google_number(match.group(1))
        stamp = visible_google_stamp(text[match.end():match.end() + 700], now)
    if not positive(price) or stamp is None or stamp > now + timedelta(minutes=1):
        raise ValueError(f"Google: {ticker} sin precio y hora propios verificables")
    ctx = session_context(now)
    close_threshold = ctx["bvl_close"] if ticker == "SPBLSCUP" else ctx["close"]
    confirmed = stamp.date().isoformat() == ctx["date"] and now >= close_threshold and stamp >= close_threshold
    return price, stamp, confirmed



def marketscreener_close_quote(html, now, baseline):
    """Accept only the dated USD price-return close, never a sidebar, TR or stale quote."""
    ctx = session_context(now)
    # The source is a daily historical table, not an intraday feed.
    # Allow the local closing auction its published extension of 60 seconds.
    if now < max(ctx["close"], ctx["bvl_close"] + timedelta(minutes=1)):
        raise ValueError("MarketScreener: solo cierre posterior a ambas sesiones")
    soup = BeautifulSoup(html, "lxml")
    heading = soup.find("h1")
    if not heading or not re.fullmatch(r"Quotes\s+S&P\s+Peru\s+Select\s+20%\s+Capped\s+\(USD\)\s+PR",
                                       " ".join(heading.get_text(" ", strip=True).split()), re.I):
        raise ValueError("MarketScreener: instrumento distinto de USD PR")
    # Use the exact date, time and timezone printed next to the primary quote.
    # The historical OHLC row and the five-day table must agree.
    text = " ".join(soup.get_text(" ", strip=True).split())
    section = text.split(heading.get_text(" ", strip=True), 1)[-1][:1200]
    match = re.search(r"(?:Real-time USA|Market Closed\s*-\s*USA)\s+(\d{2}:\d{2}:\d{2})\s+(\d{4}-\d{2}-\d{2})\s+(am|pm)\s+(EST|EDT)\b", section, re.I)
    if not match:
        raise ValueError("MarketScreener: sin fecha, hora y zona propias del índice")
    clock, quote_date, ampm, zone = match.groups()
    stamp = datetime.strptime(f"{quote_date} {clock} {ampm.upper()}", "%Y-%m-%d %I:%M:%S %p").replace(tzinfo=NY)
    if (quote_date != ctx["date"] or stamp.tzname() != zone.upper()
            or not ctx["bvl_close"] + timedelta(minutes=1) <= stamp <= now):
        raise ValueError("MarketScreener: cotización fuera de fecha/hora de cierre")
    header_price = re.search(r"([\d,]+\.\d+)\s+PTS\b", section[match.end():], re.I)
    if not header_price:
        raise ValueError("MarketScreener: sin precio principal")
    price = float(header_price.group(1).replace(",", ""))

    hist = soup.select_one("table.hdt, table#hdt")
    if not hist:
        raise ValueError("MarketScreener: sin histórico OHLC")
    hist_rows = {}
    for tr in hist.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
        if len(cells) >= 5 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[0]):
            hist_rows[cells[0]] = float(cells[4].replace(",", ""))
    five = soup.select_one("table.cotation-5days-table, table#cotation-5days-table")
    if not five:
        raise ValueError("MarketScreener: sin tabla de cinco días")
    table_rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])] for tr in five.find_all("tr")]
    dates = next((r for r in table_rows if quote_date in r), None)
    lasts = next((r for r in table_rows if r and r[0].lower() == "last"), None)
    if dates is not None and lasts is not None and len(dates) + 1 == len(lasts):
        dates = [""] + dates
    if dates is None or lasts is None or len(dates) != len(lasts):
        raise ValueError("MarketScreener: fecha no asociada a precio")
    # Previous close must be the same instrument as the validated baseline.
    if baseline["date"] not in hist_rows or abs(hist_rows[baseline["date"]] - float(baseline["price"])) > 0.011:
        raise ValueError("MarketScreener: cierre previo no coincide con la base")
    if (not positive(price) or abs(hist_rows.get(quote_date, float("inf")) - price) > 1e-6
            or abs(float(lasts[dates.index(quote_date)].replace(",", "")) - price) > 1e-6):
        raise ValueError("MarketScreener: cierre no coincide entre tablas")
    return price, stamp, True
