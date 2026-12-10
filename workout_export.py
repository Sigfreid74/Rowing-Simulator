#!/usr/bin/env python3
"""
Record a row and save it afterwards in three formats:

  boatcoach_YYYY-MM-DD__HH-MM-SS.txt   BoatCoach CSV   (one row per second)
  rowpro_YYYY-MM-DD__HH-MM-SS.csv      RowPro CSV      (per-stroke table + split log)
  rowpro_YYYY-MM-DD__HH-MM-SS.row      RowPro "Rowfile" (XML, can be imported into RowPro)
  gc_YYYY-MM-DD__HH-MM-SS.json         GoldenCheetah's own ride format (opens in GC with date, duration,
                                       distance, power, heart rate, stroke rate, splits and, for video
                                       courses, the GPS track already filled in)
  workout_YYYY-MM-DD__HH-MM-SS.tcx     TCX (GoldenCheetah, Strava, TrainingPeaks, Garmin Connect ...)

GoldenCheetah has no BoatCoach or RowPro CSV reader, which is why those two ask for the date, time,
duration and distance by hand; use the .json (or .tcx) for GC.

Files go to ~/Rowing/workouts/ (change with --workout-dir). Your name, club, weight etc.
for the file headers live in ~/Rowing/profile.json, which is created the first time with
placeholders for you to edit.

The formats were reproduced from real sample files (a BoatCoach export and a RowPro
Rowfile) plus RowPro CSV samples from the open-source "rowingdata" project, and checked
with rowingdata's own BoatCoach and RowPro parsers. They have NOT been opened in
BoatCoach or RowPro themselves. See the notes in each writer for fields that are filled
with placeholders because the game has no data for them (drag factor, force curve, ...).
"""

# SPDX-License-Identifier: GPL-3.0-or-later
import csv
import io
import json
import os
import time

from force_curve import curve_metrics, ratio_is_good
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

APP_DIR = os.path.join(os.path.expanduser("~"), "Rowing")
DEFAULT_DIR = os.path.join(APP_DIR, "workouts")
DEFAULT_PROFILE = {
    "name": "Rower",
    "club": "",
    "gender": "M",
    "weight_kg": 75.0,
    "birth_date": "1980-01-01",
    "oar": "USA.jpg",          # RowPro oar graphic (a flag image name)
    "gc_trainer": False,       # add GoldenCheetah's "Trainer" tag, so its Strava upload sets the indoor flag
}
FORMATS = ("boatcoach", "rowpro", "row", "gc", "tcx")
FORMAT_ORDER = ("gc", "tcx", "boatcoach", "rowpro", "row")          # the order shown in the menus
FORMAT_NAMES = {"gc": "GoldenCheetah JSON (.json)", "tcx": "TCX (.tcx)", "boatcoach": "BoatCoach CSV (.txt)",
                "rowpro": "RowPro CSV (.csv)", "row": "RowPro Rowfile (.row)"}
FORMAT_SHORT = {"gc": "GC JSON", "tcx": "TCX", "boatcoach": "BoatCoach", "rowpro": "RowPro CSV", "row": "Rowfile"}
FORMAT_EXT = {"gc": ".json", "tcx": ".tcx", "boatcoach": ".txt", "rowpro": ".csv", "row": ".row"}
KG_TO_LB = 2.2046226


def load_profile():
    path = os.path.join(APP_DIR, "profile.json")
    prof = dict(DEFAULT_PROFILE)
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                prof.update(json.load(f))
        else:
            os.makedirs(APP_DIR, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(DEFAULT_PROFILE, f, indent=2)
    except (OSError, ValueError):
        pass
    return prof


# --------------------------------------------------------------------------
# small formatting helpers
# --------------------------------------------------------------------------
def hms(sec, tenths=False):
    """Seconds -> 'h:mm:ss' or 'h:mm:ss.t' (BoatCoach style)."""
    sec = max(0.0, sec)
    if tenths:
        n = int(round(sec * 10))
        h, rem = divmod(n, 36000)
        m, rem = divmod(rem, 600)
        s, t = divmod(rem, 10)
        return f"{h}:{m:02d}:{s:02d}.{t}"
    n = int(round(sec))
    h, rem = divmod(n, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


def iso_tenths(dt):
    """2020-05-06T11:30:59.1-04:00 (BoatCoach style: one decimal, colon in the offset)."""
    z = dt.strftime("%z") or "+0000"
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + f".{dt.microsecond // 100000}" + z[:3] + ":" + z[3:]


def iso_seconds(dt):
    z = dt.strftime("%z") or "+0000"
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + z[:3] + ":" + z[3:]


def iso_dotnet(dt):
    """.NET style used inside Rowfiles: 2008-10-25T11:38:57.0000000+13:00"""
    z = dt.strftime("%z") or "+0000"
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + f".{dt.microsecond:06d}0" + z[:3] + ":" + z[3:]


def num(x, nd=6):
    r = round(float(x), nd)
    return repr(int(r)) if r == int(r) else repr(r)


def cal_per_hour(watts):
    """Concept2's calorie rate: 3.4416 x watts + 300 (matches the BoatCoach sample)."""
    return 3.4416 * watts + 300.0 if watts > 0 else 0.0


# --------------------------------------------------------------------------
# Recorder: call update() every frame while rowing, finish() at the end
# --------------------------------------------------------------------------
class Recorder:
    def __init__(self, title, target_m, split_m=None):
        self.title = title
        self.target_m = float(target_m)
        self.split_m = split_m or (100 if self.target_m <= 2000 else 500)
        self.start_dt = datetime.now().astimezone()
        self.rowfile_id = int(time.time()) % 1_000_000_000
        self.position_fn = None             # distance (m rowed) -> (lat, lon), set for video courses
        self.curve_stats, self.rhythm = [], []     # per-stroke force-curve shape and recovery:drive
        self._fp_serial = 0
        self._rl_serial = 0
        self._good_spm = 0.0
        self.samples, self.strokes, self.splits = [], [], []
        self.kcal = 0.0
        self.total = None
        self._t = self._d = 0.0
        self._next_sample = 1.0
        self._sc = 0
        self._stroke_t = self._stroke_d = 0.0
        self._watts_sum = 0.0
        self._last_stroke_pace = 0.0
        self._last_stroke_w = 0.0
        self._boundary = float(self.split_m)
        self._reset_split(0.0, 0.0)

    def _reset_split(self, t, d):
        self._sp_t0, self._sp_d0, self._sp_kcal0 = t, d, self.kcal
        self._sp_dt = self._sp_w = self._sp_spm = 0.0

    def update(self, t, d, erg):
        """t = seconds since GO, d = metres rowed (from the start of this row)."""
        dt = t - self._t
        if dt <= 0:
            return
        w = float(getattr(erg, "watts", 0) or 0)
        spm = float(getattr(erg, "spm", 0) or 0)
        if spm > 60:                       # the monitor's start-of-row rate spikes: keep the last sensible value
            spm = self._good_spm
        else:
            self._good_spm = spm
        hr = float(getattr(erg, "heartrate", 0) or 0)
        if w > 0:
            self.kcal += cal_per_hour(w) * dt / 3600.0
        self._sp_dt += dt
        self._sp_w += w * dt
        self._sp_spm += spm * dt

        while d >= self._boundary:                      # distance splits (interpolated)
            frac = (self._boundary - self._d) / (d - self._d) if d > self._d else 1.0
            self._push_split(self._t + frac * dt, self._boundary, spm, hr)
            self._boundary += self.split_m

        fps = getattr(erg, "forceplot_serial", 0) or 0       # a new force curve (PM4)
        if fps > self._fp_serial:
            self._fp_serial = fps
            try:
                m = curve_metrics(erg.forceplot_last)
                self.curve_stats.append({"dip": m["dip"], "pos": m["peak_pos"], "smooth": m["smooth"],
                                         "peak": m["peak"], "drive_s": m["drive_s"], "grade": m["grade"],
                                         "match": m["match"]})
            except (ValueError, ZeroDivisionError, AttributeError):
                pass
        rls = getattr(erg, "stroke_log_serial", 0) or 0       # new drive/recovery timings (PM4)
        if rls > self._rl_serial:
            for r in list(erg.stroke_log)[-(rls - self._rl_serial):]:
                self.rhythm.append({"ratio": r["recovery"] / r["drive"], "drive": r["drive"],
                                    "recovery": r["recovery"], "spm": spm})
            self._rl_serial = rls

        sc = int(getattr(erg, "stroke_count", 0) or 0)
        if sc > self._sc:                               # a new stroke
            interval, dd = t - self._stroke_t, d - self._stroke_d
            speed = dd / interval if interval > 0 else 0.0
            pace = interval / dd if dd > 0.01 else 0.0                    # seconds per metre
            if pace > 0.6 or (0 < pace < 0.12):      # slower than 20:00 /500 m or faster than 8 m/s: not a real stroke
                pace, speed = 0.0, 0.0
            sw = 2.8 * speed ** 3
            duty = float(getattr(erg, "duty_cycle", 0.33) or 0.33)
            self.strokes.append((int(round(t * 1000)), d, pace, sw, self.kcal, spm, hr, round(duty, 3)))
            self._watts_sum += sw
            self._last_stroke_pace, self._last_stroke_w = pace, sw
            self._stroke_t, self._stroke_d, self._sc = t, d, sc

        while t >= self._next_sample:                   # one row per second (BoatCoach)
            n = max(1, len(self.strokes))
            pos = None
            if self.position_fn:
                try:
                    pos = self.position_fn(d)
                except Exception:
                    pos = None
            self.samples.append({
                "pos": pos,
                "t": self._next_sample, "spm": spm, "hr": hr, "dist": d,
                "pace_s500": self._last_stroke_pace * 500.0,
                "avg_pace_s500": (t / d * 500.0) if d > 1 else 0.0,
                "power": self._last_stroke_w, "avg_power": self._watts_sum / n if self.strokes else 0.0,
                "cal_hr": cal_per_hour(self._last_stroke_w), "strokes": self._sc,
                "stroke_len": (d / self._sc) if self._sc else 0.0,
                "drag": float(getattr(erg, "dragfactor", 0) or 0),
            })
            self._next_sample += 1.0
        self._t, self._d = t, d

    def _push_split(self, t, d, spm, hr):
        seg_t, seg_d = t - self._sp_t0, d - self._sp_d0
        if seg_d <= 0 or seg_t <= 0:
            return
        avg_w = self._sp_w / self._sp_dt if self._sp_dt > 0 else 0.0
        avg_spm = self._sp_spm / self._sp_dt if self._sp_dt > 0 else 0.0
        self.splits.append((int(round(t * 1000)), d, seg_t / seg_d, avg_w,
                            self.kcal - self._sp_kcal0, avg_spm, hr))
        self._reset_split(t, d)

    def finish(self, t_end, d_end):
        if d_end - self._sp_d0 > 1.0:                   # last partial split
            self._push_split(t_end, d_end, self.samples[-1]["spm"] if self.samples else 0.0,
                             self.samples[-1]["hr"] if self.samples else 0.0)
        hrs = [s["hr"] for s in self.samples if s["hr"] > 0]
        self.total = {
            "ms": int(round(t_end * 1000)), "m": d_end,
            "pace": (t_end / d_end) if d_end > 0 else 0.0,          # seconds per metre
            "kcal": self.kcal,
            "avg_hr": (sum(hrs) / len(hrs)) if hrs else 0.0,
            "last_hr": hrs[-1] if hrs else 0.0,
            "avg_watts": (self._watts_sum / len(self.strokes)) if self.strokes else 0.0,
            "avg_spm": (len(self.strokes) * 60.0 / t_end) if t_end > 0 else 0.0,
            "strokes": len(self.strokes),
        }


    def best_500(self):
        """Fastest 500 m inside the row: (seconds, metres into the row where it ended) or None."""
        pts = [(0.0, 0.0)] + [(s["t"], s["dist"]) for s in self.samples]
        if self.total:
            pts.append((self.total["ms"] / 1000.0, self.total["m"]))
        best, j = None, 0
        for i in range(len(pts)):
            while j < len(pts) and pts[j][1] - pts[i][1] < 500.0:
                j += 1
            if j >= len(pts):
                break
            (t0, d0), (t1, d1) = pts[j - 1], pts[j]
            frac = (500.0 - (pts[j - 1][1] - pts[i][1])) / (d1 - d0) if d1 > d0 else 0.0
            tt = (t0 + frac * (t1 - t0)) - pts[i][0]
            if best is None or tt < best[0]:
                best = (tt, d1)
        return best

    def summary(self):
        """Numbers for the end-of-row screen (and the Notes tag of the Golden Cheetah file)."""
        tot = self.total
        if not tot or tot["m"] <= 0:
            return None
        out = {"time_s": tot["ms"] / 1000.0, "km": tot["m"] / 1000.0, "pace": tot["pace"] * 500.0,
               "kcal": tot["kcal"], "avg_watts": tot["avg_watts"], "avg_hr": tot["avg_hr"],
               "max_hr": max([s["hr"] for s in self.samples] + [0]), "avg_spm": tot["avg_spm"],
               "strokes": tot["strokes"], "peak_watts": max([st[3] for st in self.strokes] + [0])}
        out["best_500"] = self.best_500()
        half = len(self.samples) // 2                       # negative split: second half versus first
        if half > 30:
            a, b = self.samples[half - 1], self.samples[-1]
            first = a["t"] / a["dist"] * 500.0 if a["dist"] > 0 else None
            second = (b["t"] - a["t"]) / (b["dist"] - a["dist"]) * 500.0 if b["dist"] > a["dist"] else None
            out["split_diff"] = (first - second) if first and second else None   # + = second half faster
        cs = self.curve_stats
        if cs:
            out["smooth_pct"] = 100.0 * sum(1 for c in cs if c["smooth"]) / len(cs)
            out["peak_pos"] = sum(c["pos"] for c in cs) / len(cs)
            out["mid_pct"] = 100.0 * sum(1 for c in cs if 33 <= c["pos"] <= 66) / len(cs)
            out["good_pct"] = 100.0 * sum(1 for c in cs if c.get("grade") == "good") / len(cs)
            out["ok_pct"] = 100.0 * sum(1 for c in cs if c.get("grade") == "ok") / len(cs)
            out["poor_pct"] = 100.0 * sum(1 for c in cs if c.get("grade") == "poor") / len(cs)
            out["avg_match"] = sum(c.get("match", 0.0) for c in cs) / len(cs)
            out["curves"] = len(cs)
        rl = self.rhythm
        if rl:
            drive = sum(r["drive"] for r in rl)
            rec = sum(r["recovery"] for r in rl)
            out["ratio"] = rec / drive if drive else None
            out["ratio_good_pct"] = 100.0 * sum(1 for r in rl if ratio_is_good(r["ratio"], r["spm"] or 24)) / len(rl)
            m = rec / len(rl)
            sd = (sum((r["recovery"] - m) ** 2 for r in rl) / len(rl)) ** 0.5
            out["rhythm_cv"] = 100.0 * sd / m if m else None
        return out


def summary_text(sm):
    """One readable paragraph, used for GoldenCheetah's Notes tag."""
    def pace(x):
        return f"{int(x // 60)}:{x % 60:04.1f}"
    bits = [f"{sm['km']:.2f} km in {hms(sm['time_s'])}, average {pace(sm['pace'])} /500m, "
            f"{sm['avg_watts']:.0f} W, {sm['kcal']:.0f} kcal, {sm['avg_spm']:.1f} spm"]
    if sm.get("best_500"):
        bits.append(f"best 500 m {pace(sm['best_500'][0])}")
    if sm.get("smooth_pct") is not None:
        bits.append(f"{sm['smooth_pct']:.0f}% smooth force curves (peak at {sm['peak_pos']:.0f}% of the drive)")
    if sm.get("ratio"):
        bits.append(f"recovery:drive {sm['ratio']:.1f}:1")
    return "; ".join(bits)


# --------------------------------------------------------------------------
# Writers
# --------------------------------------------------------------------------
BOATCOACH_COLUMNS = (
    "DateTime,workoutType,intervalType,intervalCount,strokeRate,currentHeartRate,workTime,"
    "restTime,lastSplitTime,workDistance,lastSplitDistance,stroke500MPace,splitAvg500MPace,"
    "totalAvg500MPace,strokePower,splitAvgPower,totalAvgPower,strokeCaloricBurnRate,"
    "strokeCount,strokeLength,strokeDriveTime,strokeSpeed,strokeAverageForce,"
    "strokePeakForce,dragFactor,,PowerCurve,Each column is a 1/64th of a second increment "
    "from the catch.  Values are instantaneous force in Kg")


def write_boatcoach(path, rec, profile):
    """One row per second. Columns the game has no data for (stroke drive time, speed,
    force, power curve) are written as 0 / empty; drag factor is filled when the monitor reports it, as BoatCoach does when a
    monitor doesn't provide them."""
    first = (f"Workout data for: {profile['name']}    Club: {profile['club']}    "
             f"Date: {rec.start_dt.strftime('%Y-%m-%d %H:%M')}" + "," * 27)
    lines = [first, BOATCOACH_COLUMNS]
    for s in rec.samples:
        when = rec.start_dt + timedelta(seconds=s["t"])
        f = [iso_tenths(when), "JustRowSplits", "Distance", "0",
             str(int(round(s["spm"]))), str(int(round(s["hr"]))),
             hms(s["t"]), "0:00:00", "0:00:00.0",
             str(int(s["dist"])), "0",
             hms(s["pace_s500"]), hms(s["avg_pace_s500"], True), hms(s["avg_pace_s500"], True),
             str(int(round(s["power"]))), str(int(round(s["avg_power"]))),
             str(int(round(s["avg_power"]))), str(int(round(s["cal_hr"]))),
             str(s["strokes"]), f"{s['stroke_len']:.2f}",
             "0", "0", "0", "0", str(int(round(s["drag"]))), "", "", ""]
        lines.append(",".join(f))
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write("\n".join(lines) + "\n")


def _pace_str(x):
    return num(x, 6)


def write_rowpro_csv(path, rec, profile):
    """RowPro's CSV export: the Rowfile's tables written one after another."""
    rid, tot = rec.rowfile_id, rec.total
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["Date", "Comment", "Password", "ID", "Version", "Rowfile_Id"])
    w.writerow([iso_seconds(rec.start_dt), rec.title, "", 0, "", rid])
    w.writerow([])
    w.writerow(["Type", "Name", "BirthDate", "Gender", "Weight", "TBA", "C2UID", "Rowfile_Id"])
    w.writerow([1, profile["name"], profile["birth_date"], profile["gender"],
                int(round(profile["weight_kg"] * KG_TO_LB)), "", 0, rid])
    w.writerow([])
    w.writerow(["Hair", "skin", "shirt", "shorts", "boat", "oar", "Rowfile_Id"])
    w.writerow([-4679816, -138040, -8355712, -16777216, -256, profile["oar"], rid])
    w.writerow([])
    w.writerow(["Date", "TotalTime", "TotalDistance", "AvgPace", "Unit", "Origin", "TotalCals",
                "DutyCycle", "Type", "Format", "Slide", "AvgHR", "LastHR", "Offset", "Rowfile_Id"])
    w.writerow([iso_seconds(rec.start_dt), tot["ms"], num(tot["m"]), num(tot["pace"]), 1,
                rec.title, num(tot["kcal"]), 0.33, 0, f"{int(rec.target_m)}m", "false",
                int(round(tot["avg_hr"])), int(round(tot["last_hr"])), 0, rid])
    w.writerow([])
    w.writerow(["Offset", "Session_Id"])
    w.writerow([])
    w.writerow(["Time", "Distance", "Pace", "Watts", "Cals", "SPM", "HR", "DutyCycle", "Rowfile_Id"])
    for ms, d, pace, watts, cals, spm, hr, duty in rec.strokes:
        w.writerow([ms, num(d), _pace_str(pace), num(watts), num(cals), num(spm, 1),
                    num(hr, 1), duty, rid])
    w.writerow([])
    w.writerow([])
    w.writerow(["Type", "Time", "Distance", "AvgPace", "AvgWatts", "Cals", "SPM", "EndHR",
                "AvgHR", "Rowfile_Id"])
    for ms, d, pace, avg_w, cals, spm, hr in rec.splits:
        w.writerow([1, ms, num(d), _pace_str(pace), num(avg_w), num(cals), num(spm, 1),
                    num(hr, 1), int(round(tot["avg_hr"])), rid])
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(buf.getvalue())


def write_rowfile(path, rec, profile):
    """RowPro Rowfile (.row): the same tables as XML, same element order as a real file."""
    rid, tot = rec.rowfile_id, rec.total
    e = lambda tag, val: f"<{tag}>{escape(str(val))}</{tag}>"
    parts = ['<dsRowFile xmlns="http://tempuri.org/dsRowFile.xsd"><rowfile>',
             "<Rowfile>" + e("Date", iso_dotnet(rec.start_dt)) + "<Password />" + e("ID", 0)
             + e("RowfileId", rid) + "</Rowfile>",
             "<Rower>" + e("Type", 1) + e("Name", profile["name"])
             + e("BirthDate", profile["birth_date"] + "T00:00:00.0000000+00:00")
             + e("Gender", profile["gender"])
             + e("Weight", int(round(profile["weight_kg"] * KG_TO_LB))) + e("C2UID", 0) + "</Rower>",
             "<Visual>" + e("Hair", -4679816) + e("skin", -138040) + e("shirt", -8355712)
             + e("shorts", -16777216) + e("boat", -256) + e("oar", profile["oar"]) + "</Visual>",
             "<Session>" + e("Date", iso_dotnet(rec.start_dt)) + e("TotalTime", tot["ms"])
             + e("TotalDistance", int(round(tot["m"]))) + e("AvgPace", num(tot["pace"], 3))
             + e("Unit", 1) + e("Origin", rec.title) + e("TotalCals", int(round(tot["kcal"])))
             + e("DutyCycle", 33) + e("Type", 0) + e("Format", int(rec.target_m))
             + e("Slide", "false") + e("Offset", 0) + "</Session>"]
    for ms, d, pace, watts, cals, spm, hr, duty in rec.strokes:
        parts.append("<Stroke>" + e("Time", ms) + e("Distance", num(d)) + e("Pace", num(pace, 3))
                     + e("Watts", num(watts)) + e("Cals", num(cals)) + e("SPM", int(round(spm)))
                     + e("HR", int(round(hr))) + e("DutyCycle", duty) + "</Stroke>")
    for ms, d, pace, avg_w, cals, spm, hr in rec.splits:
        parts.append("<Log>" + e("Type", 1) + e("Time", ms) + e("Distance", int(round(d)))
                     + e("AvgPace", num(pace)) + e("AvgWatts", num(avg_w)) + e("Cals", num(cals))
                     + e("SPM", int(round(spm))) + e("EndHR", int(round(hr))) + "</Log>")
    parts.append("</rowfile></dsRowFile>")
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write("".join(parts))


def write_gcjson(path, rec, profile):
    """GoldenCheetah's native ride file: opens with date, duration, distance and the samples filled in."""
    utc = rec.start_dt.astimezone(timezone.utc)
    start = json.dumps(utc.strftime("%Y/%m/%d %H:%M:%S UTC")).replace("/", "\\/")
    sm = rec.summary()
    tags = {"Sport": "Row", "Device": "Rowing game", "Source": "Rowing game", "Workout Code": rec.title}
    if profile.get("gc_trainer"):
        tags["Trainer"] = "1"
    if sm:
        tags["Notes"] = summary_text(sm)
    ints = []
    prev_s = 0
    for k, (ms, d, pace, avg_w, cals, spm, hr) in enumerate(rec.splits):
        end_s = int(round(ms / 1000.0))
        if end_s > prev_s:
            ints.append('{ "NAME":%s, "START": %d, "STOP": %d, "COLOR":"#000000", "PTEST":"false" }'
                        % (json.dumps(f"Split {k + 1} ({int(d)} m)"), prev_s, end_s))
            prev_s = end_s
    first = '{ "SECS":0, "KM":0, "WATTS":0, "CAD":0, "KPH":0, "HR":0'
    if rec.position_fn:
        try:
            p0 = rec.position_fn(0.0)
            if len(p0) > 2:
                first += f', "ALT":{p0[2]:.1f}'
            first += f', "LAT":{p0[0]:.6f}, "LON":{p0[1]:.6f}'
        except Exception:
            pass
    rows = [first + " }"]
    for s in rec.samples:
        kph = 1800.0 / s["pace_s500"] if s["pace_s500"] > 0 else 0.0
        parts = [f'"SECS":{int(s["t"])}', f'"KM":{s["dist"] / 1000.0:.6f}', f'"WATTS":{int(round(s["power"]))}',
                 f'"CAD":{int(round(s["spm"]))}', f'"KPH":{kph:.2f}', f'"HR":{int(round(s["hr"]))}']
        if s.get("pos"):
            if len(s["pos"]) > 2:                                  # altitude, when the GPX has it
                parts.append(f'"ALT":{s["pos"][2]:.1f}')
            parts += [f'"LAT":{s["pos"][0]:.6f}', f'"LON":{s["pos"][1]:.6f}']
        rows.append("{ " + ", ".join(parts) + " }")
    text = ('{\n"RIDE":{\n"STARTTIME":' + start + ',\n"RECINTSECS":1,\n'
            '"DEVICETYPE":"Rowing game",\n"IDENTIFIER":"",\n'
            '"TAGS":' + json.dumps(tags, ensure_ascii=False) + ',\n'
            + ('"INTERVALS":[\n' + ",\n".join(ints) + "\n],\n" if ints else "")
            + '"SAMPLES":[\n' + ",\n".join(rows) + "\n]\n}\n}\n")
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def write_tcx(path, rec, profile):
    """TCX (Garmin Training Center): one lap, one trackpoint per second, watts in the extension."""
    tot = rec.total
    z = lambda dt: dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    t0 = rec.start_dt
    hrs = [s["hr"] for s in rec.samples if s["hr"] > 0]
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2" '
           'xmlns:ns3="http://www.garmin.com/xmlschemas/ActivityExtension/v2" '
           'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">',
           "<Activities>", '<Activity Sport="Other">', f"<Id>{z(t0)}</Id>",
           f'<Lap StartTime="{z(t0)}">',
           f"<TotalTimeSeconds>{tot['ms'] / 1000.0:.1f}</TotalTimeSeconds>",
           f"<DistanceMeters>{tot['m']:.1f}</DistanceMeters>",
           f"<Calories>{int(round(tot['kcal']))}</Calories>"]
    if hrs:
        out += [f"<AverageHeartRateBpm><Value>{int(round(sum(hrs) / len(hrs)))}</Value></AverageHeartRateBpm>",
                f"<MaximumHeartRateBpm><Value>{int(max(hrs))}</Value></MaximumHeartRateBpm>"]
    out += ["<Intensity>Active</Intensity>", "<TriggerMethod>Manual</TriggerMethod>", "<Track>"]
    start = None
    if rec.position_fn:
        try:
            start = rec.position_fn(0.0)
        except Exception:
            start = None
    for s in [{"t": 0.0, "dist": 0.0, "hr": 0.0, "spm": 0.0, "power": 0.0, "pos": start}] + rec.samples:
        out.append("<Trackpoint>")
        out.append(f"<Time>{z(t0 + timedelta(seconds=s['t']))}</Time>")
        if s.get("pos"):
            out.append(f"<Position><LatitudeDegrees>{s['pos'][0]:.6f}</LatitudeDegrees>"
                       f"<LongitudeDegrees>{s['pos'][1]:.6f}</LongitudeDegrees></Position>")
            if len(s["pos"]) > 2:
                out.append(f"<AltitudeMeters>{s['pos'][2]:.1f}</AltitudeMeters>")
        out.append(f"<DistanceMeters>{s['dist']:.1f}</DistanceMeters>")
        if s["hr"] > 0:
            out.append(f"<HeartRateBpm><Value>{int(round(s['hr']))}</Value></HeartRateBpm>")
        out.append(f"<Cadence>{min(254, int(round(s['spm'])))}</Cadence>")
        out.append(f"<Extensions><ns3:TPX><ns3:Watts>{int(round(s['power']))}</ns3:Watts></ns3:TPX></Extensions>")
        out.append("</Trackpoint>")
    sm = rec.summary()
    out += ["</Track>"]
    if sm:
        out.append(f"<Notes>{escape(rec.title + ': ' + summary_text(sm))}</Notes>")
    out += ["</Lap>", "</Activity>", "</Activities>", "</TrainingCenterDatabase>"]
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write("\n".join(out) + "\n")


def save_workout(rec, formats=FORMATS, out_dir=None):
    """Write the chosen formats; returns the list of files written (errors are printed)."""
    if rec is None or rec.total is None or not rec.strokes and not rec.samples:
        return []
    out_dir = out_dir or DEFAULT_DIR
    profile = load_profile()
    stamp = getattr(rec, "stamp", None)         # set by the first save of this row, so later saves match
    if stamp is None:
        base = rec.start_dt.strftime("%Y-%m-%d__%H-%M-%S")
        stamp, n = base, 1
        while any(os.path.exists(os.path.join(out_dir, f"{pre}_{stamp}.{ext}"))
                  for pre, ext in (("boatcoach", "txt"), ("rowpro", "csv"), ("rowpro", "row"),
                                   ("gc", "json"), ("workout", "tcx"))):
            n += 1                              # never overwrite an earlier row
            stamp = f"{base}_{n}"
        rec.stamp = stamp
    plan = {"boatcoach": (f"boatcoach_{stamp}.txt", write_boatcoach),
            "rowpro": (f"rowpro_{stamp}.csv", write_rowpro_csv),
            "row": (f"rowpro_{stamp}.row", write_rowfile),
            "gc": (f"gc_{stamp}.json", write_gcjson),
            "tcx": (f"workout_{stamp}.tcx", write_tcx)}
    written = []
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as e:
        print("Could not create workout folder:", e)
        return written
    for fmt in formats:
        if fmt not in plan:
            continue
        name, writer = plan[fmt]
        if os.path.exists(os.path.join(out_dir, name)):      # this row already saved in that format
            continue
        try:
            writer(os.path.join(out_dir, name), rec, profile)
            written.append(os.path.join(out_dir, name))
        except OSError as e:
            print(f"Could not save {name}: {e}")
    return written


def formats_saved(paths):
    """Which formats a list of saved files covers."""
    return {f for f, ext in FORMAT_EXT.items() if any(p.endswith(ext) for p in paths)}


def parse_formats(text):
    """'all' / 'none' / 'boatcoach,row' -> tuple of format names."""
    text = (text or "all").strip().lower()
    if text in ("none", "off", "no"):
        return ()
    if text == "all":
        return FORMATS
    if text == "gc":                      # the files Golden Cheetah can open
        return ("gc", "tcx")
    return tuple(f.strip() for f in text.split(",") if f.strip() in FORMATS)
