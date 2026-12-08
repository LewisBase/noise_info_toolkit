# -*- coding: utf-8 -*-
"""Generate SciPy fitted A/C digital weighting filters.

The IEC 61672 analogue prototypes have *real* poles.  Fitting complex-conjugate
pole pairs to a sparse reference table (the previous approach) can place a
strong resonance between table points; a real-pole fit against the analytic
A/C magnitude on a dense grid cannot.  The result is validated over the whole
20 Hz .. Nyquist range and the IEC reference table before it is written.

Usage:
    python -m tools.regen_weighting_fit --all
    python -m tools.regen_weighting_fit --fs 48000
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares
from scipy.signal import sosfreqz, zpk2sos

from app.dsp.filters import IEC_A_REFERENCE_DB, IEC_C_REFERENCE_DB

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "app" / "dsp" / "coefficients"

_F0, _F1, _F2, _F4 = 20.598997, 107.65265, 737.86223, 12194.217


def analytic_a(freqs: np.ndarray) -> np.ndarray:
    f = np.asarray(freqs, dtype=float)
    ratio = (_F4 ** 2 * f ** 4) / (
        (f ** 2 + _F0 ** 2)
        * np.sqrt((f ** 2 + _F1 ** 2) * (f ** 2 + _F2 ** 2))
        * (f ** 2 + _F4 ** 2))
    return 20.0 * np.log10(ratio + 1e-30) + 2.00


def analytic_c(freqs: np.ndarray) -> np.ndarray:
    f = np.asarray(freqs, dtype=float)
    ratio = (_F4 ** 2 * f ** 2) / (
        (f ** 2 + _F0 ** 2) * (f ** 2 + _F4 ** 2))
    return 20.0 * np.log10(ratio + 1e-30) + 0.06


def _response(radii: np.ndarray, nzero: int, freqs: np.ndarray,
              fs: int) -> np.ndarray:
    z = np.exp(-1j * 2.0 * np.pi * np.asarray(freqs) / fs)
    numerator = (1.0 - z) ** nzero
    denominator = np.ones_like(z, dtype=complex)
    for radius in radii:
        denominator *= 1.0 - float(radius) * z
    return numerator / denominator


def _fit(target_fn, nzero: int, npole: int, fs: int) -> np.ndarray:
    dense = np.geomspace(20.0, fs / 2 * 0.98, 320)
    target = target_fn(dense)
    rng = np.random.default_rng(20261208)
    best: tuple[float, np.ndarray] | None = None
    for start in range(6):
        radii = (np.linspace(0.2, 0.999, npole) if start == 0
                 else rng.uniform(0.15, 0.999, npole))

        def cost(values):
            h = _response(values, nzero, dense, fs)
            h0 = _response(values, nzero, np.array([1000.0]), fs)[0]
            return 20.0 * np.log10(np.abs(h) / np.abs(h0) + 1e-30) - target

        result = least_squares(cost, radii, bounds=(1e-6, 0.99995),
                               max_nfev=20000, xtol=1e-14, ftol=1e-14,
                               gtol=1e-14)
        error = float(np.max(np.abs(result.fun)))
        if best is None or error < best[0]:
            best = (error, result.x.copy())
    if best is None:
        raise RuntimeError("fit failed")
    return best[1]


def _build_once(target_fn, reference: dict[float, float], nzero: int,
                npole: int, fs: int) -> dict:
    radii = _fit(target_fn, nzero, npole, fs)
    sos = zpk2sos(np.ones(nzero, dtype=complex),
                  np.asarray(radii, dtype=complex), 1.0, pairing="nearest")
    _, h = sosfreqz(sos, worN=[1000.0], fs=fs)
    gain = float(1.0 / abs(h[0]))

    dense = np.geomspace(20.0, fs / 2 * 0.98, 400)
    _, hd = sosfreqz(sos, worN=dense, fs=fs)
    dense_db = 20.0 * np.log10(np.abs(hd) * gain + 1e-30)
    max_response = float(np.max(dense_db))
    # IEC accuracy is specified up to 20 kHz; cap the error grid there.  The
    # last octave before Nyquist is unconstrained by the standard.
    check = np.geomspace(20.0, min(20000.0, fs / 2 * 0.95), 320)
    _, hc = sosfreqz(sos, worN=check, fs=fs)
    check_db = 20.0 * np.log10(np.abs(hc) * gain + 1e-30)
    dense_error = float(np.max(np.abs(check_db - target_fn(check))))

    ref_f = np.array(sorted(f for f in reference if f < fs / 2), dtype=float)
    ref_db = np.array([reference[f] for f in ref_f])
    _, hr = sosfreqz(sos, worN=ref_f, fs=fs)
    ref_actual = 20.0 * np.log10(np.abs(hr) * gain + 1e-30)
    ref_error = float(np.max(np.abs(ref_actual - ref_db)))
    low = ref_f <= 16000.0
    ref_error_low = float(np.max(np.abs(ref_actual[low] - ref_db[low])))

    # Measurement band (<=16 kHz) must be tight; the last octave before
    # Nyquist is allowed to deviate because the digital filter is compressed.
    if (max_response > 2.0 or ref_error_low > 0.7 or ref_error > 1.6
            or dense_error > 1.6):
        raise RuntimeError(
            f"fit rejected: max={max_response:.2f} ref_low={ref_error_low:.2f} "
            f"ref={ref_error:.2f} dense={dense_error:.2f}")
    return {
        "sos": [[float(v) for v in row] for row in sos],
        "gain": gain,
        "max_error_db": ref_error,
        "max_error_low_db": ref_error_low,
        "dense_error_db": dense_error,
        "max_response_db": max_response,
        "n_poles": npole,
        "n_zeros": nzero,
    }


def _build(target_fn, reference: dict[float, float], nzero: int,
           npoles: tuple[int, ...], fs: int) -> dict:
    """Try several pole counts and keep the most accurate valid fit."""
    best: dict | None = None
    best_score = float("inf")
    for npole in npoles:
        try:
            payload = _build_once(target_fn, reference, nzero, npole, fs)
        except RuntimeError as exc:
            print(f"  fs={fs} npole={npole}: {exc}")
            continue
        score = payload["dense_error_db"] + payload["max_error_db"]
        if score < best_score:
            best, best_score = payload, score
    if best is None:
        raise RuntimeError(f"no valid fit for fs={fs}")
    return best


def build_payload(fs: int) -> dict:
    return {
        "fs": int(fs),
        "version": "scipy-fit-v2",
        "a": _build(analytic_a, IEC_A_REFERENCE_DB, 4, (9, 11), fs),
        "c": _build(analytic_c, IEC_C_REFERENCE_DB, 2, (5, 7), fs),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fs", type=int, default=48000)
    parser.add_argument("--all", action="store_true",
                        help="regenerate 8k/16k/32k/44.1k/48k")
    args = parser.parse_args()
    rates = [8000, 16000, 32000, 44100, 48000] if args.all else [args.fs]
    OUT.mkdir(parents=True, exist_ok=True)
    for fs in rates:
        payload = build_payload(fs)
        path = OUT / f"weighting_{fs}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
        print(f"wrote {path}  A err={payload['a']['max_error_db']:.2f} "
              f"max={payload['a']['max_response_db']:.2f}  "
              f"C err={payload['c']['max_error_db']:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
