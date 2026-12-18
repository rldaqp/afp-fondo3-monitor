"""Daily WLS levels. Keep each published close's training sample across rebuilds."""
import math
import numpy as np

START = "2026-12-18"
VERSION = "v7-wls15-both"
WINDOW, DECAY = 15, 12
KEYS = ("SPY", "EEM", "MCHI", "QQQ", "SPBLSCUP")


def paired_rows(rows, target):
    """Both regressions train on the same dated sessions with valid prior observations."""
    pairs = [(a,b) for a,b in zip(rows, rows[1:]) if b["fecha"] < target and all(
        isinstance(r.get(k), (int, float)) and math.isfinite(r[k]) and r[k] > 0
        for r in (a,b) for k in (*KEYS, "vc_sbs"))][-WINDOW:]
    if len(pairs) != WINDOW:
        raise ValueError("Faltan 15 pares completos anteriores a " + target)
    return pairs


def fit(rows, target):
    sample = [b for _,b in paired_rows(rows, target)]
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


RETURN_WINDOW = WINDOW


def fit_returns(rows, target):
    pairs = paired_rows(rows, target)
    values = np.array([[b[k]/a[k]-1 for k in (*KEYS, "vc_sbs")] for a,b in pairs])
    x = np.c_[np.ones(WINDOW), values[:, :-1]]
    y = values[:, -1]
    w = np.exp(-np.arange(WINDOW-1, -1, -1) / DECAY)
    beta, _, rank, _ = np.linalg.lstsq(x * np.sqrt(w[:,None]), y * np.sqrt(w), rcond=None)
    if rank != len(KEYS)+1 or not np.isfinite(beta).all():
        raise ValueError("Regresión de retornos sin rango completo")
    total = w @ (y - np.average(y, weights=w))**2
    return {"coefficients": dict(zip(("intercept", *KEYS), map(float, beta))),
            "start": pairs[0][1]["fecha"], "end": pairs[-1][1]["fecha"], "n": WINDOW,
            "decay_sessions": DECAY,
            "r2": float(1 - w @ (y - x @ beta)**2 / total) if total else None}


def activate(base, target, historical, historical_returns):
    ret_archive = base.setdefault("return_fits", {})
    if target in ret_archive and ret_archive[target].get("n") != WINDOW:
        del ret_archive[target]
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
        calibration_note="Niveles y Retornos WLS de 15 ruedas previas con VC SBS disponible, decaimiento de 12 sesiones.",
        after_training="Niveles móvil desde el 18/12/2026. Los cierres anteriores mantienen su ecuación original. Retornos usa las mismas 15 sesiones y ponderaciones que Niveles.")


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
