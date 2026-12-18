"""Daily WLS levels. Keep each published close's training sample across rebuilds."""
import math
import numpy as np

START = "2026-12-18"
VERSION = "v5-wls15-levels-fixed-returns"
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


def activate(base, target, historical):
    archive = base.setdefault("level_fits", {})
    rows = base["rows"]
    # Lock only completed sessions. An intraday estimate may receive new SBS data.
    for row in rows:
        date = row["fecha"]
        if START <= date <= target and date not in archive:
            archive[date] = fit(rows, date)
    active = archive.get(target) or fit(rows, target)
    c = active["coefficients"]
    equation = f"VC = {c['intercept']:.10f}" + "".join(f" {c[k]:+.10f}·{k}" for k in KEYS)
    base["models"]["niveles"] = {**active, "equation": equation, "target": target,
        "historical_ols_coefficients": historical, "effective_from": START,
        "rolling_window": WINDOW, "decay_sessions": DECAY}
    base["model_version"] = VERSION
    base["methodology"].update(
        calibration_note="Niveles WLS de 15 ruedas previas con VC SBS disponible, decaimiento de 12 sesiones.",
        after_training="Niveles móvil desde el 18/12/2026. Los cierres anteriores mantienen su ecuación original. Retornos conserva la regresión del 19/08 al 30/09/2026.")


def coefficients(base, date):
    model = base["models"]["niveles"]
    if base.get("model_version") != VERSION:
        return model["coefficients"]
    if date < START:
        return model["historical_ols_coefficients"]
    return base["level_fits"][date]["coefficients"]
