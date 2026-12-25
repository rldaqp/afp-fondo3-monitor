"""Publish SBS, history and the confirmed close as one consistent generation."""
from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fixed_model_contract import FACTORS, BVL_HOLIDAYS, confirmed_close, recalculate, validate_snapshot
from build_fixed_levels_returns_monitor import (
    LEVEL_COEFF, RETURN_COEFF, TRAIN_R2_LEVEL, TRAIN_R2_RETURN,
    TRAIN_ADJ_R2_LEVEL, TRAIN_ADJ_R2_RETURN,
    TRAIN_STDERR_LEVEL, TRAIN_STDERR_RETURN,
)

ROOT = Path(__file__).resolve().parents[1]


def read_official(root=ROOT):
    with (root / "data/rolling90/sbs_profuturo_f3.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == len({r["fecha"] for r in rows}), "SBS con fechas duplicadas"
    return {r["fecha"]: float(r["valor_cuota"]) for r in rows}


def write_rows(path, rows):
    fields = list(rows[0])
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def cache_close(root, snap):
    prices = {t["ticker"]: t["price_current"] for t in snap["tickers"]}
    for name, factors in (("yahoo_levels_2026.csv", FACTORS[:-1]), ("spblscup_levels_2026.csv", ["SPBLSCUP"])):
        path = root / "data/fixed_models" / name
        with path.open(encoding="utf-8") as f:
            rows = {r["fecha"]: r for r in csv.DictReader(f)}
        rows[snap["signal_date"]] = {"fecha": snap["signal_date"], **{f: prices[f] for f in factors},
                                    "source": ("FERIADO BVL · ARRASTRE CIERRE 2026-12-07; NO COTIZACIÓN NUEVA"
                                               if factors == ["SPBLSCUP"] and snap["signal_date"] in BVL_HOLIDAYS
                                               else next((t["source"] for t in snap["tickers"] if t["ticker"] == "SPBLSCUP" and any(label in t["source"] for label in ("CAPTURA APORTADA", "OBSERVACIÓN VERIFICADA", "MARKETSCREENER USD PR"))), "CIERRE REGULAR VERIFICADO · TIMESTAMP PROPIO") if factors == ["SPBLSCUP"]
                                               else "CIERRE REGULAR VERIFICADO · TIMESTAMP PROPIO")}
        write_rows(path, [rows[k] for k in sorted(rows)])


def synchronize_calibration(base, target=None):
    from fixed_market_quotes import session_context
    from rolling_levels import START, activate
    # Keep the original OLS reference for historical closes and returns.
    base["model_version"] = "v3-30vc-through-20260930"
    base["training"].update({
        "start": "2026-08-19", "end": "2026-09-30", "n": 30,
        "levels_r2": TRAIN_R2_LEVEL, "returns_r2": TRAIN_R2_RETURN,
        "levels_adjusted_r2": TRAIN_ADJ_R2_LEVEL,
        "returns_adjusted_r2": TRAIN_ADJ_R2_RETURN,
        "levels_standard_error": TRAIN_STDERR_LEVEL,
        "returns_standard_error": TRAIN_STDERR_RETURN,
    })
    base["models"]["niveles"] = {
        "coefficients": LEVEL_COEFF,
        "equation": "VC = 13.88935016 - 0.03515844·SPY + 0.74157875·EEM - 0.10681725·MCHI + 0.03592193·QQQ + 0.03329520·SPBLSCUP",
    }
    base["models"]["retornos"] = {
        "coefficients": RETURN_COEFF,
        "equation": "RVC = 0.0001081555 - 0.63026640·RSPY + 0.55404242·REEM - 0.01280332·RMCHI + 0.53713071·RQQQ + 0.27871670·RSPBLSCUP",
    }
    base["methodology"].update({
        "calibration_note": "OLS de las últimas 30 sesiones con VC SBS antes del 01/10/2026 (19/08–30/09).",
        "before_training": "RETROSPECTIVO: fechas anteriores al 19/08/2026; no son validación fuera de muestra.",
        "after_training": "VALIDACIÓN/PROYECCIÓN: coeficientes congelados desde el 01/10/2026.",
    })

    target = target or session_context(datetime.now(ZoneInfo("America/Lima")))["date"]
    if target >= START:
        activate(base, target, LEVEL_COEFF, RETURN_COEFF)


def main(sbs_only=False, root=ROOT):
    base_path, snap_path = (root / "public/data" / n for n in ("fixed_models_2026.json", "fixed_models_intraday.json"))
    base = json.loads(base_path.read_text(encoding="utf-8"))
    official = read_official(root)
    if root == ROOT:
        for row in base["rows"]:
            row["vc_sbs"] = official.get(row["fecha"])
        target_date = None if sbs_only else json.loads(snap_path.read_text(encoding="utf-8"))["signal_date"]
        synchronize_calibration(base, target_date)
    # Google Finance displayed a revised previous close, corroborated by MarketScreener.
    # Apply the dated correction only to the known old value; preserve later revisions.
    if root == ROOT and sbs_only:
        row = next((r for r in base["rows"] if r["fecha"] == "2026-12-15"), None)
        if row and abs(row["SPBLSCUP"] - 346.37) < 1e-8:
            row["SPBLSCUP"] = 346.43
            row["source"] += " · SPBLSCUP: CIERRE ANTERIOR GOOGLE FINANCE 16/12 Y MARKETSCREENER"
            path = root / "data/fixed_models/spblscup_levels_2026.csv"
            with path.open(encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            for saved in rows:
                if saved["fecha"] == "2026-12-15" and abs(float(saved["SPBLSCUP"]) - 346.37) < 1e-8:
                    saved.update(SPBLSCUP=346.43, source="GOOGLE FINANCE CIERRE ANTERIOR 16/12 · CORROBORADO MARKETSCREENER")
            write_rows(path, rows)
    recalculate(base, official)
    if sbs_only and snap_path.exists():
        old = json.loads(snap_path.read_text(encoding="utf-8"))
        target = old["signal_date"]
        if target in BVL_HOLIDAYS and target > base["latest"]["market_date"] and confirmed_close(old):
            # Rebuild the missing holiday row from the previously published, dated close.
            old["close_consolidated"] = True
            old["base_revision"] = base["data_revision"]
            # SBS may have reanchored the historical base since publication.
            prior = base["rows"][-1]
            anchor = prior["vc_sbs"] if prior["vc_sbs"] is not None else prior["vc_retornos"]
            old["models"]["retornos"]["base_vc"] = anchor
            old["models"]["retornos"]["vc_intraday"] = anchor * (1 + old["models"]["retornos"]["return_intraday"])
            old["latest_sbs_date"] = base["latest"]["latest_sbs_date"]
            old["latest_sbs_vc"] = base["latest"]["latest_sbs_vc"]
            validate_snapshot(base, old)
            row = {k: None for k in prior}
            row.update({"fecha": target, "source": "CIERRE NY VERIFICADO · FERIADO BVL · SPBLSCUP 2026-12-07"})
            row.update({t["ticker"]: t["price_current"] for t in old["tickers"]})
            base["rows"].append(row)
            cache_close(root, old)
            recalculate(base, official)
    if not sbs_only:
        snap = json.loads(snap_path.read_text(encoding="utf-8"))
        validate_snapshot(base, snap)
        if snap["close_consolidated"]:
            target = snap["signal_date"]
            row = next((r for r in base["rows"] if r["fecha"] == target), None)
            if row is None:
                row = {k: None for k in base["rows"][-1]}
                row["fecha"] = target
                base["rows"].append(row)
                base["rows"].sort(key=lambda r: r["fecha"])
            row.update({t["ticker"]: t["price_current"] for t in snap["tickers"]})
            row["source"] = ("CIERRE NY VERIFICADO · FERIADO BVL · SPBLSCUP 2026-12-07" if target in BVL_HOLIDAYS else "CIERRE REGULAR VERIFICADO · 5/5 CON FECHA PROPIA")
            cache_close(root, snap)
            if root == ROOT:
                synchronize_calibration(base, target)
            recalculate(base, official)
        snap["base_revision"] = base["data_revision"]
        validate_snapshot(base, snap)
        snap_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    base["generated_at_lima"] = datetime.now(ZoneInfo("America/Lima")).isoformat()
    base_path.write_text(json.dumps(base, ensure_ascii=False, indent=2), encoding="utf-8")
    write_rows(root / "public/data/fixed_models_2026.csv", base["rows"])
    print("SBS/serie reconciliados:", base["latest"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sbs-only", action="store_true")
    main(parser.parse_args().sbs_only)

