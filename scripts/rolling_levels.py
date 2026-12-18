"""Daily WLS levels. Keep each published close's training sample across rebuilds."""
import math
import numpy as np

START = "2026-12-18"
VERSION = "v6-wls15-ols60"
WINDOW, DECAY = 15, 12
KEYS = ("SPY", "EEM", "MCHI", "QQQ", "SPBLSCUP")


def fit(rows, target):
    sample = [r for r in rows if r["fecha"] < target and all(
        isinstance(r.get(k), (int, float)) and math.isfinite(r[k]) and r[k] > 0
        for k in (*KEYS, "vc_sbs"))][-WINDOW:]
    if len(sample) != WINDOW:
        raise ValueError("Faltan 15 sesiones completas anteriores a " + target)
    x = np.array([[r[k] for k in KEYS] for r in sample], dtype=float)
    y = np.array([r["vc_sbs"] for r in sample], dtype=float)
    mu, sd = x.mean(0), x.std(0)
    if np.any(sd < 1e-12):
        raise ValueError("Factor constante en ventana WLS")
    design = np.c_[np.ones(WINDOW), (x - mu) / sd]
    w = np.exp(-np.arange(WINDOW - 1, -1, -1) / DECAY)
    b, _, rank, _ = np.linalg.lstsq(design * np.sqrt(w[:, None]), y * np.sqrt(w), rcond=None)
    if rank != len(KEYS) + 1:
        raise ValueError("Ventana WLS sin rango completo")
    slopes = b[1:] / sd
    c = dict(zip(("intercept", *KEYS), map(float, [b[0] - mu @ slopes, *slopes])))
    total = w @ (y - np.average(y, weights=w)) ** 2
    return {"coefficients": c, "start": sample[0]["fecha"], "end": sample[-1]["fecha"],
            "n": WINDOW, "r2": float(1 - w @ (y - design @ b)**2 / total) if total else None}


RETURN_WINDOW = 60


def fit_returns(rows, target):
    """OLS using paired consecutive rows, both with official VC, strictly before target."""
    sample = []
    for prev, row in zip(rows, rows[1:]):
        if row["fecha"] >= target:
            break
        if not all(isinstance(r.get(k), (float, int)) and math.isfinite(r[k]) and r[k] > 0
                   for r in (prev, row) for k in (*KEYS, "vc_sbs")):
            continue
        sample.append((row["fecha"], [row[k] / prev[k] - 1 for k in (*KEYS, "vc_sbs")]))
    sample = sample[-RETURN_WINDOW:]
    if len(sample) != RETURN_WINDOW:
        raise ValueError("Faltan 60 retornos válidos anteriores a " + target)
    values = np.array([point for _, point in sample])
    x = np.c_[np.ones(RETURN_WINDOW), values[:, :-1]]
    y = values[:, -1]
    beta, _, rank, _ = np.linalg.lstsq(x, y, rcond=None)
    if rank != len(KEYS) + 1 or not np.isfinite(beta).all():
        raise ValueError("Regresión de retornos sin rango completo")
    total = np.sum((y - y.mean()) ** 2)
    return {"coefficients": dict(zip(("intercept", *KEYS), map(float, beta))),
            "start": sample[0][0], "end": sample[-1][0], "n": RETURN_WINDOW,
            "r2": float(1 - np.sum((y - x @ beta) ** 2) / total) if total else None}


def activate(base, target, historical, historical_returns):
    ret_archive = base.setdefault("return_fits", {})
    archive = base.setdefault("level_fits", {})
    rows = base["rows"]
    # Lock only completed sessions. An intraday estimate may receive new SBS data.
    for row in rows:
        date = row["fecha"]
        if START <= date <= target and date not in archive:
            archive[date] = fit(rows, date)
        if START <= date <= target and date not in ret_archive:
            ret_archive[date] = fit_returns(rows, date)
    active = archive.get(target) or fit(rows, target)
    c = active["coefficients"]
    equation = f"VC = {c['intercept']:.10f}" + "".join(f" {c[k]:+.10f}·{k}" for k in KEYS)
    base["models"]["niveles"] = {**active, "equation": equation, "target": target,
        "historical_ols_coefficients": historical, "effective_from": START,
        "rolling_window": WINDOW, "decay_sessions": DECAY}
    active_returns = ret_archive.get(target) or fit_returns(rows, target)
    rc = active_returns["coefficients"]
    equation = f"RVC = {rc['intercept']:.10f}" + "".join(f" {rc[k]:+.10f}·R{k}" for k in KEYS)
    base["models"]["retornos"] = {**active_returns, "equation": equation, "target": target,
        "historical_ols_coefficients": historical_returns, "effective_from": START,
        "rolling_window": RETURN_WINDOW}
    base["model_version"] = VERSION
    base["methodology"].update(
        calibration_note="Niveles WLS de 15 ruedas previas con VC SBS disponible, decaimiento de 12 sesiones.",
        after_training="Niveles móvil desde el 18/12/2026. Los cierres anteriores mantienen su ecuación original. Retornos usa los últimos 60 retornos diarios con VC SBS disponible desde el 18/12/2026.")


def return_coefficients(base, date):
    model = base["models"]["retornos"]
    if base.get("model_version") != VERSION:
        return model["coefficients"]
    if date < START:
        return model["historical_ols_coefficients"]
    return base["return_fits"][date]["coefficients"]


def coefficients(base, date):
    model = base["models"]["niveles"]
    if base.get("model_version") != VERSION:
        return model["coefficients"]
    if date < START:
        return model["historical_ols_coefficients"]
    return base["level_fits"][date]["coefficients"]


def experimental_returns15(rows, target, ticks):
    # Match the exact 15 training dates and exponential weights of Levels.
    # Reconstruct missing VC from the latest prior SBS, never from the OLS60 estimate.
    past = [r for r in rows if r["fecha"] < target]
    def valid(row, keys):
        return all(isinstance(row.get(k), (float, int)) and math.isfinite(row[k])
                   and row[k] > 0 for k in keys)
    ix = [i for i, r in enumerate(past) if valid(r, (*KEYS, "vc_sbs"))][-WINDOW:]
    if len(ix) != WINDOW or ix[0] == 0 or any(not valid(past[i-1], (*KEYS, "vc_sbs")) for i in ix):
        return None
    def changes(a, b):
        return [b[k] / a[k] - 1 for k in KEYS]
    x = np.array([changes(past[i-1], past[i]) for i in ix])
    y = np.array([past[i]["vc_sbs"] / past[i-1]["vc_sbs"] - 1 for i in ix])
    w = np.exp(-np.arange(WINDOW-1, -1, -1) / DECAY)
    design = np.c_[np.ones(WINDOW), x]
    beta, _, rank, _ = np.linalg.lstsq(design * np.sqrt(w[:, None]), y * np.sqrt(w), rcond=None)
    if rank != len(KEYS)+1 or not np.isfinite(beta).all():
        return None
    anchor = past[ix[-1]]
    vc = anchor["vc_sbs"]
    for i in range(ix[-1]+1, len(past)):
        if not valid(past[i], KEYS) or valid(past[i], ("vc_sbs",)):
            return None
        vc *= 1 + float(np.r_[1., changes(past[i-1], past[i])] @ beta)
    current = {t["ticker"]: t["price_current"] for t in ticks}
    if not valid(current, KEYS):
        return None
    rate = float(np.r_[1., changes(past[-1], current)] @ beta)
    return {"start": past[ix[0]]["fecha"], "end": anchor["fecha"], "n": WINDOW,
            "decay_sessions": DECAY, "base_date": past[-1]["fecha"], "base_vc": vc,
            "vc_intraday": vc*(1+rate), "return_intraday": rate,
            "coefficients": dict(zip(("intercept", *KEYS), map(float, beta)))}
