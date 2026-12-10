#!/usr/bin/env python3
"""
Force-curve helpers for the Concept2 PM3/PM4 (no pygame needed).

The monitor sends force samples (about 64 per second, in PM force units, probably pounds)
in chunks while you row. pm4_erg.py collects them; these functions

  split_stroke(points)  -> (curve, rest)   cut one stroke's drive out of a run of samples
  curve_metrics(curve)  -> dict            peak position, drive time, shape, match to a reference arch

The "reference arch" is only a guide: a symmetric parabola with the same drive time and the
same area (work) as your stroke. Coaches differ on the ideal shape; Concept2 advises a broad,
smooth arch without sharp peaks or wobbles, with the peak around the middle of the drive.
"""

# SPDX-License-Identifier: GPL-3.0-or-later

HZ = 64.0                  # force samples per second (matches BoatCoach's 1/64 s columns)
END_FRACTION = 0.06        # the drive has ended once force falls below this share of the peak
MIN_PEAK = 15              # ignore "strokes" with less force than this (noise)
MIN_POINTS = 20            # ...or shorter than this (about 0.3 s)
SHALLOW_DIP, DOUBLE_DIP = 0.04, 0.10
# Colour grade of a stroke (green / amber / red on screen). A real drive is never a perfect parabola,
# so these are set against real PM4 data (typical good strokes score 78-88). Tune to taste:
GOOD_MATCH, OK_MATCH = 80.0, 68.0


def split_stroke(points):
    """Take the samples collected since one catch. Returns (curve, rest): the drive itself,
    and any samples after it that already belong to the next stroke."""
    if not points:
        return [], []
    pk = max(points)
    if pk < MIN_PEAK:
        return [], []
    end = len(points)
    for i in range(points.index(pk), len(points)):
        if points[i] <= END_FRACTION * pk:
            end = i + 1
            break
    curve, rest = list(points[:end]), list(points[end:])
    while rest and rest[0] <= END_FRACTION * pk:          # drop the quiet gap before the next drive
        rest.pop(0)
    return (curve if len(curve) >= MIN_POINTS else []), rest


def smooth_curve(curve, k=3):
    """Centred moving average over k samples (k <= 1 leaves the curve untouched); same length."""
    if k <= 1:
        return list(curve)
    h = k // 2
    return [sum(curve[max(0, i - h):i + h + 1]) / len(curve[max(0, i - h):i + h + 1])
            for i in range(len(curve))]


def _smooth(c, k=5):
    h = k // 2
    return [sum(c[max(0, i - h):i + h + 1]) / len(c[max(0, i - h):i + h + 1]) for i in range(len(c))]


def dip_depth(curve):
    """Deepest valley between two real peaks, as a fraction of peak force (0 = single smooth hump)."""
    s = _smooth(curve)
    pk = max(s)
    peaks = [i for i in range(2, len(s) - 2) if s[i] >= max(s[i - 2:i + 3]) and s[i] > 0.55 * pk]
    best = 0.0
    for a, b in zip(peaks, peaks[1:]):
        if b - a >= 6:
            best = max(best, (min(s[a], s[b]) - min(s[a:b + 1])) / pk)
    return best


def reference_arch(n, area_per_sample_sum):
    """Symmetric parabola over n samples whose samples sum to the same total as the stroke."""
    shape = [1.0 - ((i / (n - 1)) * 2.0 - 1.0) ** 2 for i in range(n)]
    scale = area_per_sample_sum / sum(shape)
    return [scale * v for v in shape]


def curve_metrics(curve):
    n = len(curve)
    pk = max(curve)
    ip = curve.index(pk)
    ref = reference_arch(n, sum(curve))
    match = max(0.0, 1.0 - sum(abs(a - b) for a, b in zip(curve, ref)) / sum(curve))
    dip = dip_depth(curve)
    label = ("smooth arch" if dip < SHALLOW_DIP
             else "shallow 2nd peak" if dip < DOUBLE_DIP else "double peak")
    match_pct = 100.0 * match
    grade = ("good" if dip < SHALLOW_DIP and match_pct >= GOOD_MATCH
             else "ok" if dip < DOUBLE_DIP and match_pct >= OK_MATCH else "poor")
    return {"n": n, "drive_s": n / HZ, "peak": pk, "peak_pos": 100.0 * ip / n, "area": sum(curve) / HZ,
            "match": match_pct, "dip": dip, "label": label, "smooth": dip < SHALLOW_DIP, "grade": grade,
            "ref": ref}


# ---------------------------------------------------------------------------------------
# Rhythm: drive time, recovery time and their ratio, from the monitor's stroke states
# ---------------------------------------------------------------------------------------
def ratio_is_good(ratio, spm):
    """Rough guide only: coaches look for a recovery about 2-3 times the drive at low rates,
    tightening as the rate rises (but not reaching 1:1)."""
    return ratio >= (2.0 if spm <= 28 else 1.5)


def rhythm_stats(log, n=8, bars=12):
    """log: list of {'drive','recovery',...} dicts, one per completed stroke (seconds).
    Uses the last n strokes for the averages; the timing has ~0.1 s resolution, so only larger
    swings from stroke to stroke are meaningful."""
    recent = list(log)[-n:]
    if len(recent) < 3:
        return None
    drive = sum(r["drive"] for r in recent) / len(recent)
    rec = sum(r["recovery"] for r in recent) / len(recent)
    if drive <= 0 or rec <= 0:
        return None
    mean_rec = rec
    sd = (sum((r["recovery"] - mean_rec) ** 2 for r in recent) / len(recent)) ** 0.5
    cv = 100.0 * sd / mean_rec
    # ~0.1 s timing resolution alone gives about 5% apparent variation, so the bands are generous
    label = "steady" if cv < 10 else ("some variation" if cv < 18 else "uneven")
    return {"drive": drive, "recovery": rec, "ratio": rec / drive, "cv": cv, "label": label,
            "steady": cv < 10, "ratios": [r["recovery"] / r["drive"] for r in list(log)[-bars:]]}
