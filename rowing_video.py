#!/usr/bin/env python3
"""
Video-synced rowing prototype (pygame + OpenCV).

Real footage from a boat is played so that the picture follows YOUR distance:
row faster and the video speeds up, stop rowing and it slows to a halt.

How the sync works
  GPX file      -> the route as a polyline, with cumulative distance (metres)
  distance (m)  -> video time -> frame shown, using ONE of these two sources:
    1. sync CSV with 2+ landmark rows (name, video timestamp, position on the route)
    2. the GPX's own timestamps, if it was recorded while filming. Then no CSV is needed:
       the film simply follows the track's clock. The only thing to tell it is where in the
       film the track starts: --video-offset 0:39 (default 0), or one CSV row
       "start,0:39" (a landmark row with dist_m/lat/lon also works).
  Use --sync none to ignore any CSV in the folder.

Files (keep these together; rowing_race.py provides the erg choice, pm4_erg.py the real erg):
  rowing_video.py, rowing_race.py, attersee_sync.csv, the .gpx and the .mp4

Run:
  python3 rowing_video.py                # keyboard strokes
  python3 rowing_video.py --erg pm4      # Concept2 PM3/PM4/PM5 over USB (see pm4_erg.py)
  python3 rowing_video.py --erg sim      # Py3Row's simulated erg
  python3 rowing_video.py --video /path/to/film.mp4 --gpx /path/to/route.gpx

Testing helpers:
  --start-m 3000   start 3000 m into the course
  --boost 5        multiply boat speed (test the sync without rowing for an hour)

Controls: SPACE = stroke (and start), R = back to start, M = map zoom,
          C = force curve on/off (green = close to the ideal arch, amber = some distortion, red = far
          from it), S = curve smoothing off/3/5, V = rhythm panel on/off,
          P = pace figure (monitor / stroke / 3 strokes / instant)
          (PM4 only: the shape of each drive; recovery:drive ratio and its steadiness),
          F or F11 = full screen on/off, ESC = leave full screen / quit
          (the window is also resizable; everything scales to fit)

Satellite map: tiles along the route are downloaded in the background (Esri World
Imagery by default) and cached in ./map_cache, so later runs work offline.
  --no-map            use the plain line map only
  --map-url URL       another tile server, e.g. one that needs your own API key:
                      "https://example.com/tiles/{z}/{x}/{y}.jpg"
  --map-zoom 16       detail zoom (the M key switches to a wider view, 2 zoom levels out)
Please check the imagery provider's terms of use before sharing the game with others.

Install: sudo apt install python3-pygame python3-opencv   (or pip install pygame opencv-python)
"""

# SPDX-License-Identifier: GPL-3.0-or-later
import argparse
import bisect
import csv
import glob
import hashlib
import io
import math
import re
import os
import queue
import sys
import threading
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import cv2
import pygame

from rowing_race import PACE_MODES, PACE_NAMES, display_pace, fmt_pace, fmt_time, make_erg, resolve_pace_mode
from force_curve import HZ, curve_metrics, ratio_is_good, rhythm_stats, smooth_curve
from workout_export import (DEFAULT_DIR, FORMAT_ORDER, FORMAT_SHORT, Recorder, formats_saved, parse_formats,
                            save_workout)

W, H = 1024, 576               # default window size; the layout scales from this
FPS = 60
HERE = os.path.dirname(os.path.abspath(__file__))

WHITE = (240, 245, 250)
DIM = (170, 185, 205)
GREEN = (70, 220, 120)
GOLD = (255, 215, 90)
RED = (232, 96, 96)
# stroke grade -> colour (bright for the current stroke, dim for the faded earlier ones)
GRADE_COL = {"good": GREEN, "ok": (255, 190, 60), "poor": RED}
GRADE_DIM = {"good": (60, 120, 85), "ok": (140, 112, 50), "poor": (130, 66, 66)}

TILE = 256
ESRI_URL = ("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/"
            "MapServer/tile/{z}/{y}/{x}")
ESRI_ATTRIBUTION = "Imagery: Esri, Maxar, Earthstar Geographics"


# --------------------------------------------------------------------------
# Route (GPX)
# --------------------------------------------------------------------------
def haversine(a, b):
    r = 6371008.8
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def parse_gpx_times(texts):
    """ISO-8601 strings -> seconds since the first point, or None unless every point has a
    valid time and the times never go backwards."""
    if not texts or any(t is None for t in texts):
        return None
    out = []
    try:
        for t in texts:
            t = t.strip().replace("Z", "+00:00")
            t = re.sub(r"(\.\d{6})\d+", r"\1", t)          # .NET-style 7 digit fractions
            dt = datetime.fromisoformat(t)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            out.append(dt.timestamp())
    except ValueError:
        return None
    out = [x - out[0] for x in out]
    if any(b < a for a, b in zip(out, out[1:])) or out[-1] <= 0:
        return None
    return out


def read_gpx_root(path):
    """Parse a GPX file, tolerating bare '&' characters (some exporters leave them unescaped in URLs)."""
    with open(path, "rb") as f:
        raw = f.read()
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        text = raw.decode("utf-8", errors="replace")
        text = re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", text)
        text = re.sub(r"^<\?xml[^>]*\?>", "", text.lstrip("\ufeff"))      # already decoded: drop the declaration
        return ET.fromstring(text)


class Route:
    def __init__(self, gpx_path):
        root = read_gpx_root(gpx_path)
        pts, texts, eles = [], [], []
        for e in root.iter():
            if e.tag.endswith("trkpt"):
                pts.append((float(e.get("lat")), float(e.get("lon"))))
                texts.append(next((c.text for c in e if c.tag.endswith("time") and c.text), None))
                try:
                    eles.append(float(next((c.text for c in e if c.tag.endswith("ele") and c.text), None)))
                except (TypeError, ValueError):
                    eles.append(None)
        self.ele = eles if eles and all(x is not None for x in eles) else None     # altitude, if every point has it
        self.pts = pts
        if len(self.pts) < 2:
            raise ValueError("GPX needs at least two track points")
        self.times = parse_gpx_times(texts)    # seconds from the first point, or None
        self.cum = [0.0]
        for a, b in zip(self.pts, self.pts[1:]):
            self.cum.append(self.cum[-1] + haversine(a, b))
        self.total = self.cum[-1]

    def position3(self, d):
        """(lat, lon, altitude) at d metres along, or (lat, lon) if the GPX has no elevation."""
        lat, lon = self.position(d)
        if not self.ele:
            return lat, lon
        d = max(0.0, min(self.total, d))
        i = min(max(bisect.bisect_right(self.cum, d), 1), len(self.cum) - 1)
        d0, d1 = self.cum[i - 1], self.cum[i]
        f = (d - d0) / (d1 - d0) if d1 > d0 else 1.0
        return lat, lon, self.ele[i - 1] + (self.ele[i] - self.ele[i - 1]) * f

    def time_at(self, d):
        """Track clock (seconds from the first point) when the boat was d metres along."""
        d = max(0.0, min(self.total, d))
        i = min(max(bisect.bisect_right(self.cum, d), 1), len(self.cum) - 1)
        d0, d1 = self.cum[i - 1], self.cum[i]
        f = (d - d0) / (d1 - d0) if d1 > d0 else 1.0
        return self.times[i - 1] + (self.times[i] - self.times[i - 1]) * f

    def position(self, d):
        d = max(0.0, min(self.total, d))
        i = min(bisect.bisect_right(self.cum, d), len(self.cum) - 1)
        if i == 0:
            return self.pts[0]
        d0, d1 = self.cum[i - 1], self.cum[i]
        t = (d - d0) / (d1 - d0) if d1 > d0 else 0.0
        (la0, lo0), (la1, lo1) = self.pts[i - 1], self.pts[i]
        return la0 + (la1 - la0) * t, lo0 + (lo1 - lo0) * t

    def snap(self, lat, lon):
        """Distance along the route of the point nearest to (lat, lon)."""
        k = math.cos(math.radians(lat))
        best = (float("inf"), 0.0)
        for i in range(len(self.pts) - 1):
            ax, ay = self.pts[i][1] * k, self.pts[i][0]
            bx, by = self.pts[i + 1][1] * k, self.pts[i + 1][0]
            px, py = lon * k, lat
            dx, dy = bx - ax, by - ay
            seg2 = dx * dx + dy * dy
            t = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
            off = math.hypot(px - (ax + t * dx), py - (ay + t * dy)) * 111_320
            if off < best[0]:
                best = (off, self.cum[i] + t * (self.cum[i + 1] - self.cum[i]))
        return best[1]


# --------------------------------------------------------------------------
# Sync data (landmarks)
# --------------------------------------------------------------------------
def parse_time(s):
    """'0:39', '2.03' or '1.03.07' -> seconds (mm:ss or h:mm:ss)."""
    parts = [int(p) for p in s.strip().replace(":", ".").split(".")]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    raise ValueError(f"bad time: {s!r}")


def parse_time_arg(s):
    """For the command line: '39' (seconds), '0:39', '1:03:07'."""
    s = s.strip()
    if ":" not in s and "." not in s:
        return float(s)
    return float(parse_time(s))


class Anchor:
    def __init__(self, name, t, d, estimated):
        self.name, self.t, self.d, self.estimated = name, t, d, estimated


def read_sync_raw(path, route):
    """Rows of the sync CSV as [name, film_seconds, route_metres_or_None], sorted by film time."""
    raw = []
    with open(path, "rb") as f:          # tolerate Excel's BOM / Windows-1252 saves
        data = f.read()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252")
    for row in csv.DictReader(io.StringIO(text)):
        if not (row.get("video_time") or "").strip():
            continue
        t = parse_time(row["video_time"])
        d = None
        if (row.get("dist_m") or "").strip():
            d = float(row["dist_m"])
        elif (row.get("lat") or "").strip() and (row.get("lon") or "").strip():
            d = route.snap(float(row["lat"]), float(row["lon"]))
        raw.append([(row.get("name") or "").strip(), t, d])
    raw.sort(key=lambda r: r[1])
    return raw


def anchors_from_landmarks(raw, route):
    if raw[0][2] is None:
        raw[0][2] = 0.0
    if raw[-1][2] is None:
        raw[-1][2] = route.total

    anchors = []
    known = [i for i, r in enumerate(raw) if r[2] is not None]
    for i, (name, t, d) in enumerate(raw):
        est = d is None
        if est:   # no position given: assume steady boat speed between known neighbours
            lo = max(k for k in known if k < i)
            hi = min(k for k in known if k > i)
            (_, t0, d0), (_, t1, d1) = raw[lo], raw[hi]
            d = d0 + (d1 - d0) * (t - t0) / (t1 - t0)
        anchors.append(Anchor(name, t, d, est))
    for a, b in zip(anchors, anchors[1:]):
        if b.d < a.d:
            raise ValueError(f"landmarks out of order: {a.name} ({a.d:.0f} m) -> {b.name} ({b.d:.0f} m)")
    return anchors


def anchors_from_timestamps(route, offset):
    """One anchor every ~2 s of track time: film time = offset + track clock."""
    anchors, last = [], None
    n = len(route.cum)
    for i, (d, tg) in enumerate(zip(route.cum, route.times)):
        if last is not None and tg - last < 2.0 and i != n - 1:
            continue
        name = "Start" if i == 0 else ("Finish" if i == n - 1 else "")
        anchors.append(Anchor(name, offset + tg, d, False))
        last = tg
    return anchors


def make_anchors(route, sync_path, offset=None, film_len=None):
    """Returns (anchors, mode): 'landmarks' (CSV), 'timestamps' (GPX clock) or 'even-speed'
    (no timing at all: a steady speed from the start of the film to its end)."""
    raw = read_sync_raw(sync_path, route) if sync_path else []
    if len(raw) >= 2:
        return anchors_from_landmarks(raw, route), "landmarks"
    if route.times:
        if offset is None:
            if raw:      # a single CSV row says where the film is at that point of the route
                _, t, d = raw[0]
                offset = t - route.time_at(0.0 if d is None else d)
            else:
                offset = 0.0
        return anchors_from_timestamps(route, offset), "timestamps"
    if film_len:
        t0 = offset or 0.0
        if t0 >= film_len:
            raise ValueError("the film offset is past the end of the video")
        return [Anchor("Start", t0, 0.0, True), Anchor("Finish", film_len, route.total, True)], "even-speed"
    raise ValueError("this GPX has no timestamps, so a sync CSV with at least a start row and a "
                     "finish row is needed (columns: name,video_time,dist_m,lat,lon)")


class SyncMap:
    def __init__(self, anchors):
        self.anchors = anchors
        self.dists = [a.d for a in anchors]

    def video_time(self, d):
        a = self.anchors
        if d <= a[0].d:
            return a[0].t
        if d >= a[-1].d:
            return a[-1].t
        i = bisect.bisect_right(self.dists, d)
        d0, d1 = a[i - 1].d, a[i].d
        if d1 <= d0:
            return a[i].t
        return a[i - 1].t + (a[i].t - a[i - 1].t) * (d - d0) / (d1 - d0)


# --------------------------------------------------------------------------
# Video
# --------------------------------------------------------------------------
class VideoPlayer:
    """Random-access-ish frame source: sequential reads when moving forward a little,
    a seek when the jump is big."""
    SKIP_LIMIT = 15

    def __init__(self, path):
        self.cap = cv2.VideoCapture(path)
        if not self.cap.isOpened():
            raise FileNotFoundError(f"could not open video: {path}")
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 25.0
        self.n = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT))
        self.cur = -1
        self.frame_idx = -1
        self.img = None

    def frame_at(self, t):
        """Returns (frame_index, BGR image) for video time t (seconds)."""
        f = max(0, int(t * self.fps))
        if self.n > 0:               # some containers (MKV/WebM) may not report a frame count
            f = min(f, self.n - 1)
        if f == self.cur and self.img is not None:
            return f, self.img
        if 0 <= self.cur < f <= self.cur + self.SKIP_LIMIT:
            for _ in range(f - self.cur - 1):
                self.cap.grab()
            ok, img = self.cap.read()
        else:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, f)
            ok, img = self.cap.read()
        if ok:
            self.cur, self.img = f, img
        return self.cur, self.img


# --------------------------------------------------------------------------
# Satellite map tiles (web-mercator "slippy map" tiles, cached on disk)
# --------------------------------------------------------------------------
def lonlat_to_px(lat, lon, z):
    """World pixel coordinates at zoom z (256 px tiles)."""
    n = TILE * 2 ** z
    x = (lon + 180.0) / 360.0 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


class TileMap:
    MAX_SURFACES = 80

    def __init__(self, route, url, cache_dir, zooms, attribution):
        self.route, self.url, self.cache_dir = route, url, cache_dir
        self.zooms, self.attribution = zooms, attribution
        self.surfaces = {}
        self.last_check = {}
        self.total = self.done = 0
        self.failed = False
        self._fails = 0
        self._lock = threading.Lock()
        self.route_px = {z: [lonlat_to_px(la, lo, z) for la, lo in route.pts] for z in zooms}

    def path(self, key):
        z, x, y = key
        return os.path.join(self.cache_dir, str(z), str(x), f"{y}.tile")

    def wanted(self):
        """Tiles needed to show a window around every point of the route, nearest start first."""
        order, seen, d = [], set(), 0.0
        while True:
            lat, lon = self.route.position(d)
            for z in self.zooms:
                px, py = lonlat_to_px(lat, lon, z)
                tx, ty = int(px // TILE), int(py // TILE)
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        key = (z, tx + dx, ty + dy)
                        if key not in seen:
                            seen.add(key)
                            order.append(key)
            if d >= self.route.total:
                return order
            d = min(self.route.total, d + 100.0)

    def start_download(self):
        keys = self.wanted()
        missing = [k for k in keys if not os.path.exists(self.path(k))]
        self.total, self.done = len(keys), len(keys) - len(missing)
        print(f"Map tiles: {len(keys)} needed, {self.done} cached, {len(missing)} to download")
        q = queue.Queue()
        for k in missing:
            q.put(k)
        for _ in range(6 if missing else 0):
            threading.Thread(target=self._worker, args=(q,), daemon=True).start()

    def _worker(self, q):
        while not self.failed:
            try:
                key = q.get_nowait()
            except queue.Empty:
                return
            ok = self._fetch(key)
            with self._lock:
                if ok:
                    self.done += 1
                    self._fails = 0
                else:
                    self._fails += 1
                    if self._fails >= 8 and not self.failed:
                        self.failed = True
                        print("Map tiles: download keeps failing (offline or blocked?); "
                              "using the plain line map. Cached tiles are kept.")

    def _fetch(self, key):
        z, x, y = key
        req = urllib.request.Request(
            self.url.format(z=z, x=x, y=y),
            headers={"User-Agent": "rowing-video-prototype/0.1 (personal use; tiles are cached)"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                data = r.read()
            if len(data) < 100:
                return False
            p = self.path(key)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p + ".part", "wb") as f:
                f.write(data)
            os.replace(p + ".part", p)
            return True
        except Exception:
            return False

    def tile(self, key, now):
        s = self.surfaces.get(key)
        if s is not None:
            return s
        if now - self.last_check.get(key, -9.0) < 1.0:
            return None
        self.last_check[key] = now
        p = self.path(key)
        if not os.path.exists(p):
            return None
        try:
            with open(p, "rb") as f:
                s = pygame.image.load(io.BytesIO(f.read())).convert()
        except Exception:
            return None
        if len(self.surfaces) >= self.MAX_SURFACES:
            self.surfaces.pop(next(iter(self.surfaces)))
        self.surfaces[key] = s
        return s


# --------------------------------------------------------------------------
# Game
# --------------------------------------------------------------------------
class Game:
    def __init__(self, args, embedded=False):
        self.args = args
        self.embedded = embedded           # True when started from the menu: quitting returns to it
        self.exit_app = False
        self.running = False
        self.route = Route(args.gpx)
        self.video = VideoPlayer(args.video)
        film_len = self.video.n / self.video.fps if self.video.n > 0 else None
        self.anchors, self.sync_mode = make_anchors(self.route, args.sync, args.video_offset, film_len)
        self.sync = SyncMap(self.anchors)
        self.check_sync()
        self.print_table()

        pygame.init()
        pygame.display.set_caption("Rowing - real footage")
        self.clock = pygame.time.Clock()
        self.erg = make_erg(args.erg)          # keyboard, real PM4 or simulator
        self.pace_mode = resolve_pace_mode(args.pace, self.erg)
        self.save_formats = parse_formats(args.save)
        self.workout_dir = args.workout_dir or DEFAULT_DIR
        self.course_title = os.path.splitext(os.path.basename(args.video))[0].replace("_", " ").strip()
        self.rec = None
        self.saved = []
        self.show_force = not args.no_force      # C key toggles the force-curve overlay
        self.show_rhythm = not args.no_rhythm    # V key toggles the rhythm panel
        self.smooth_k = args.curve_smooth        # S key cycles 0 / 3 / 5
        self._fc_key = None
        self._fc = self._fc_cur = None
        self._fc_hist, self._fc_hist_grades = [], []
        self._rh_serial = -1
        self._rh = None
        self.fullscreen = args.fullscreen
        self.apply_display()           # creates the window, fonts and layout
        self.map = None
        self.map_zi = 0
        if not args.no_map:
            cache = os.path.join(HERE, "map_cache", hashlib.md5(args.map_url.encode()).hexdigest()[:8])
            zooms = (args.map_zoom, max(10, args.map_zoom - 2))
            self.map = TileMap(self.route, args.map_url, cache, zooms, args.map_attribution)
            self.map.start_download()
        self.reset()

    def check_sync(self):
        """Catch the usual mix-ups: a CSV or offset that belongs to a different course/video."""
        if self.sync_mode == "landmarks":
            for a in self.anchors:
                if a.d > self.route.total + 50:
                    raise ValueError(
                        f"landmark '{a.name}' is at {a.d:.0f} m but the GPX is only "
                        f"{self.route.total:.0f} m long: is the sync CSV for a different course?")
        film_len = self.video.n / self.video.fps if self.video.n > 0 else None
        if film_len and self.anchors[-1].t > film_len + 2:
            print(f"  !! the sync data runs to film time {self.anchors[-1].t:.0f} s but this video is "
                  f"only {film_len:.0f} s long: wrong video, wrong CSV, or wrong --video-offset?")

    def print_table(self):
        print(f"Route: {self.route.total / 1000:.2f} km, {len(self.route.pts)} GPX points")
        if self.sync_mode == "even-speed":
            print("  Sync: this GPX has no timestamps, so the film is spread evenly over the route "
                  "(steady speed assumed; approximate)")
            return
        if self.sync_mode == "timestamps":
            a0, a1 = self.anchors[0], self.anchors[-1]
            print(f"  Sync: GPX timestamps ({self.route.times[-1] / 60:.1f} min of track), "
                  f"film offset {a0.t:.0f} s -> track ends at film time {a1.t:.0f} s")
            print("  (only meaningful if the GPX was recorded while filming, not traced on a map)")
            return
        for a in self.anchors:
            m, s = divmod(int(a.t), 60)
            h, m = divmod(m, 60)
            tag = "estimated (steady-speed guess)" if a.estimated else "set"
            print(f"  {h}:{m:02d}:{s:02d}  {a.d:7.0f} m  {tag:32s} {a.name}")
        if any(a.estimated for a in self.anchors):
            print("  -> Give the estimated ones a dist_m (or lat/lon) in the sync CSV to tighten the sync.")

    # ---- state -------------------------------------------------------------
    def reset(self):
        self.state = "ready"          # ready -> countdown -> racing -> finished
        self.erg.reset()
        self.race_time = 0.0
        self.finish_time = None
        self.rec = None
        self.saved = []
        self.summary = None
        self.countdown_end = 0.0
        self.next_anchor = 1
        self.toast = None             # (text, until_wallclock)
        self.vt = self.anchors[0].t
        self.rate = 0.0
        self.frame_idx = -1
        self.surf = None

    def distance(self):
        return min(self.erg.distance, self.route.total)

    def save_partial(self):
        """A row abandoned part-way (R or quit) is still saved if it lasted 30 s or more."""
        if self.state == "racing" and self.rec and self.save_formats and self.race_time >= 30.0:
            self.rec.finish(self.race_time, max(0.0, self.distance() - self.args.start_m))
            save_workout(self.rec, self.save_formats, self.workout_dir)
        self.rec = None

    def quit(self):
        self.save_partial()
        if hasattr(self.erg, "close"):
            self.erg.close()
        if self.embedded:
            self.running = False           # run() returns to the menu
            return
        pygame.quit()
        sys.exit()

    def on_key(self, key, now):
        if key == pygame.K_ESCAPE:
            if self.fullscreen:
                self.fullscreen = False
                self.apply_display()
                return
            self.quit()
        if key in (pygame.K_f, pygame.K_F11):
            self.fullscreen = not self.fullscreen
            self.apply_display()
        elif key == pygame.K_r:
            self.save_partial()
            self.reset()
        elif (self.state == "finished" and self.rec and self.rec.total
              and pygame.K_1 <= key < pygame.K_1 + len(FORMAT_ORDER)):
            # final screen: save this row in one more format (keys 1-5)
            self.saved += save_workout(self.rec, (FORMAT_ORDER[key - pygame.K_1],), self.workout_dir)
        elif key == pygame.K_p:                  # cycle the pace figure
            self.pace_mode = PACE_MODES[(PACE_MODES.index(self.pace_mode) + 1) % len(PACE_MODES)]
        elif key == pygame.K_c:
            self.show_force = not self.show_force
        elif key == pygame.K_v:
            self.show_rhythm = not self.show_rhythm
        elif key == pygame.K_s:
            self.smooth_k = {0: 3, 3: 5}.get(self.smooth_k, 0)
        elif key == pygame.K_m and self.map:
            self.map_zi = (self.map_zi + 1) % len(self.map.zooms)
        elif key == pygame.K_SPACE:
            if self.state == "ready":
                self.state = "countdown"
                self.countdown_end = now + 3.0
            elif self.state == "racing":
                self.erg.stroke(now)

    def update(self, dt, now):
        if self.state == "countdown" and now >= self.countdown_end:
            self.state = "racing"
            self.erg.distance = self.args.start_m
            self.rec = Recorder(self.course_title, self.route.total - self.args.start_m)
            self.rec.position_fn = lambda d: self.route.position3(self.args.start_m + d)
            while (self.next_anchor < len(self.anchors)
                   and self.anchors[self.next_anchor].d <= self.erg.distance):
                self.next_anchor += 1

        if self.state == "racing":
            self.race_time += dt
            self.erg.update(dt, now)
            if self.args.boost != 1.0:
                self.erg.distance += self.erg.velocity * dt * (self.args.boost - 1.0)
            d = self.distance()
            if self.rec:
                self.rec.update(self.race_time, max(0.0, d - self.args.start_m), self.erg)
            while (self.next_anchor < len(self.anchors)
                   and d >= self.anchors[self.next_anchor].d):
                a = self.anchors[self.next_anchor]
                if a.name:
                    self.toast = (a.name, now + 6.0)
                self.next_anchor += 1
            if self.erg.distance >= self.route.total:
                self.finish_time = self.race_time
                self.state = "finished"
                if self.rec:
                    self.rec.finish(self.finish_time, self.route.total - self.args.start_m)
                    self.summary = self.rec.summary()
                    if self.save_formats:
                        self.saved = save_workout(self.rec, self.save_formats, self.workout_dir)

        new_vt = self.sync.video_time(self.distance())
        if dt > 0:
            self.rate += ((new_vt - self.vt) / dt - self.rate) * min(1.0, dt * 3.0)
        self.vt = new_vt

    # ---- layout / display --------------------------------------------------
    def u(self, n):
        """Scale a pixel size designed for a 1024x576 window to the current window."""
        return max(1, int(round(n * self.ui)))

    def apply_display(self):
        if self.fullscreen:
            pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        else:
            pygame.display.set_mode((W, H), pygame.RESIZABLE)
        self.screen = pygame.display.get_surface()
        self.layout()

    def layout(self):
        self.W, self.H = self.screen.get_size()
        self.ui = min(self.W / 1024.0, self.H / 576.0)
        fn = "dejavusans,arial,liberationsans"
        self.f_big = pygame.font.SysFont(fn, self.u(30), bold=True)
        self.f_mid = pygame.font.SysFont(fn, self.u(22), bold=True)
        self.f_small = pygame.font.SysFont(fn, self.u(14))
        self.f_smallb = pygame.font.SysFont(fn, self.u(14), bold=True)
        self.f_tiny = pygame.font.SysFont(fn, self.u(11))
        self.f_huge = pygame.font.SysFont(fn, self.u(96), bold=True)
        size = min(self.u(self.args.map_size), 500)      # <= 500 so 3x3 tiles always cover it
        self.sat_box = (self.u(12), self.u(90), size, size)   # top-left, under the HUD
        self.build_minimap()
        self.surf = None                                   # re-scale the current video frame
        self.frame_idx = -1

    # ---- drawing -----------------------------------------------------------
    def text(self, font, s, color, pos, anchor="topleft"):
        img = font.render(s, True, color)
        self.screen.blit(img, img.get_rect(**{anchor: pos}))

    def video_surface(self):
        idx, img = self.video.frame_at(self.vt)
        if img is None:
            return None
        if idx != self.frame_idx or self.surf is None:
            h, w = img.shape[:2]
            f = min(self.W / w, self.H / h)              # fit the screen, keep the aspect ratio
            size = (max(1, int(w * f)), max(1, int(h * f)))
            if size != (w, h):                           # OpenCV's resizer is much faster than pygame's
                interp = cv2.INTER_AREA if f < 1.0 else cv2.INTER_LINEAR
                img = cv2.resize(img, size, interpolation=interp)
            rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
            self.surf = pygame.image.frombuffer(rgb.tobytes(), size, "RGB")
            self.surf_pos = ((self.W - size[0]) // 2, (self.H - size[1]) // 2)
            self.frame_idx = idx
        return self.surf

    def panel(self, rect, alpha=170):
        s = pygame.Surface((rect[2], rect[3]), pygame.SRCALPHA)
        pygame.draw.rect(s, (10, 14, 22, alpha), (0, 0, rect[2], rect[3]),
                         border_radius=self.u(10))
        self.screen.blit(s, (rect[0], rect[1]))

    def build_minimap(self):
        lat0 = sum(p[0] for p in self.route.pts) / len(self.route.pts)
        k = math.cos(math.radians(lat0))
        xs = [p[1] * k for p in self.route.pts]
        ys = [-p[0] for p in self.route.pts]
        self.mini_box = self.sat_box
        pad = self.u(18)
        sx = (self.mini_box[2] - 2 * pad) / max(1e-9, max(xs) - min(xs))
        sy = (self.mini_box[3] - 2 * pad) / max(1e-9, max(ys) - min(ys))
        sc = min(sx, sy)
        ox = self.mini_box[0] + pad + ((self.mini_box[2] - 2 * pad) - (max(xs) - min(xs)) * sc) / 2
        oy = self.mini_box[1] + pad + ((self.mini_box[3] - 2 * pad) - (max(ys) - min(ys)) * sc) / 2
        self._mini = (k, min(xs), min(ys), sc, ox, oy)

    def mini_xy(self, lat, lon):
        k, x0, y0, sc, ox, oy = self._mini
        return int(ox + (lon * k - x0) * sc), int(oy + (-lat - y0) * sc)

    def draw(self, now):
        s = self.screen
        surf = self.video_surface()
        if surf:
            if self.surf_pos != (0, 0):
                s.fill((0, 0, 0))                          # letterbox bars
            s.blit(surf, self.surf_pos)
        else:
            s.fill((0, 0, 0))
        self.draw_hud()
        self.draw_minimap()
        self.draw_toast(now)
        if self.state != "finished":                 # the summary screen replaces the live panels
            self.draw_forcecurve(now)
            self.draw_rhythm(now)
        self.draw_overlays(now)

    def draw_hud(self):
        s, u, W, H = self.screen, self.u, self.W, self.H
        hud_h = u(78)
        self.panel((0, 0, W, hud_h), 150)
        e = self.erg
        v = e.smooth_velocity
        pace_s = display_pace(e, self.pace_mode, pygame.time.get_ticks() / 1000.0)
        shown_time = self.finish_time if self.finish_time is not None else self.race_time
        boxes = [
            ("TIME", fmt_time(shown_time)),
            ("DISTANCE", f"{self.distance() / 1000:.2f} km"),
            (f"PACE /500m ({PACE_NAMES[self.pace_mode]})", fmt_pace(pace_s) if pace_s else "-:--.-"),
            ("RATE spm", f"{e.spm:.0f}" if e.spm else "--"),
            ("WATTS", f"{e.watts:.0f}" if v > 0.3 else "--"),
        ]
        hr = getattr(e, "heartrate", None)
        if hr is not None:                                  # real/simulated erg: show heart rate
            boxes.append(("HEART RATE", f"{hr:.0f}" if hr > 0 else "--"))
        bw = W // len(boxes)
        for i, (label, value) in enumerate(boxes):
            cx = i * bw + bw // 2
            self.text(self.f_small, label, DIM, (cx, u(8)), "midtop")
            self.text(self.f_big, value, WHITE, (cx, u(28)), "midtop")
        # progress along the course
        frac = self.distance() / self.route.total
        bar_h = u(4)
        pygame.draw.rect(s, (60, 70, 90), (0, hud_h - bar_h, W, bar_h))
        pygame.draw.rect(s, GREEN, (0, hud_h - bar_h, int(W * frac), bar_h))
        # debug-ish: which part of the film we're showing
        m, sec = divmod(int(self.vt), 60)
        h, m = divmod(m, 60)
        line = self.f_small.get_linesize()
        self.text(self.f_small, f"film {h}:{m:02d}:{sec:02d}  x{max(0.0, self.rate):.1f}",
                  WHITE, (u(10), H - line - u(6)))
        if self.args.boost != 1.0:
            self.text(self.f_small, f"TEST BOOST x{self.args.boost:g}", GOLD,
                      (u(10), H - 2 * line - u(10)))
        if hasattr(e, "status_text"):                       # real/simulated erg: connection status
            self.text(self.f_small, e.status_text, WHITE, (u(10), H - 3 * line - u(14)))

    def draw_satmap(self, now):
        m, s, u = self.map, self.screen, self.u
        z = m.zooms[self.map_zi]
        bx, by, w, h = self.sat_box
        d = self.distance()
        lat, lon = self.route.position(d)
        cx, cy = lonlat_to_px(lat, lon, z)
        left, top = cx - w / 2, cy - h / 2
        view = pygame.Surface((w, h))
        view.fill((18, 26, 34))
        for ty in range(int(top // TILE), int((top + h) // TILE) + 1):
            for tx in range(int(left // TILE), int((left + w) // TILE) + 1):
                t = m.tile((z, tx, ty), now)
                if t is not None:
                    view.blit(t, (round(tx * TILE - left), round(ty * TILE - top)))

        def to_view(seq):
            return [(p[0] - left, p[1] - top) for p in seq]

        pts = m.route_px[z]
        idx = bisect.bisect_right(self.route.cum, d)
        ahead = [(cx, cy)] + pts[idx:]
        behind = pts[:idx] + [(cx, cy)]
        if len(ahead) >= 2:
            pygame.draw.lines(view, (255, 255, 255), False, to_view(ahead), u(3))
        if len(behind) >= 2:
            pygame.draw.lines(view, GREEN, False, to_view(behind), u(3))
        for a in self.anchors:
            if not a.name:
                continue
            ax, ay = lonlat_to_px(*self.route.position(a.d), z)
            pygame.draw.circle(view, (20, 20, 20), (ax - left, ay - top), u(5))
            pygame.draw.circle(view, GOLD, (ax - left, ay - top), u(3))
        pygame.draw.circle(view, (20, 20, 20), (w // 2, h // 2), u(8))
        pygame.draw.circle(view, GREEN, (w // 2, h // 2), u(6))
        view.set_alpha(int(255 * self.args.map_opacity))
        s.blit(view, (bx, by))
        pygame.draw.rect(s, (10, 14, 22), (bx, by, w, h), 1)
        # attribution strip (+ download progress), wrapped to fit the panel
        note = m.attribution
        if m.done < m.total:
            note = f"loading map {m.done}/{m.total}"
        lines, cur = [], ""
        for word in note.split():
            trial = (cur + " " + word).strip()
            if self.f_tiny.size(trial)[0] <= w - u(8) or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
        lh = self.f_tiny.get_linesize()
        sh = u(4) + lh * len(lines)
        strip = pygame.Surface((w, sh), pygame.SRCALPHA)
        strip.fill((10, 14, 22, 190))
        s.blit(strip, (bx, by + h - sh))
        for i, line in enumerate(lines):
            self.text(self.f_tiny, line, DIM, (bx + u(4), by + h - sh + u(2) + lh * i))
        self.text(self.f_small, "M", WHITE, (bx + w - u(6), by + u(3)), "topright")

    def draw_minimap(self):
        if self.args.no_minimap:
            return
        if self.map and not self.map.failed:
            self.draw_satmap(pygame.time.get_ticks() / 1000.0)
            return
        s, u = self.screen, self.u
        self.panel(self.mini_box, 150)
        pts = [self.mini_xy(la, lo) for la, lo in self.route.pts]
        pygame.draw.lines(s, (150, 190, 230), False, pts, u(3))
        for a in self.anchors:
            if a.name:
                pygame.draw.circle(s, GOLD, self.mini_xy(*self.route.position(a.d)), u(3))
        pygame.draw.circle(s, (20, 20, 20), self.mini_xy(*self.route.position(self.distance())), u(8))
        pygame.draw.circle(s, GREEN, self.mini_xy(*self.route.position(self.distance())), u(6))

    def draw_forcecurve(self, now):
        """Shape of each drive (PM4 force curve): this stroke, the last few faded, a reference arch."""
        e = self.erg
        if not self.show_force or not getattr(e, "forceplot_last", None):
            return
        if e.last_stroke is None or now - e.last_stroke > 8.0:      # not rowing: hide the stale curve
            return
        key = (e.forceplot_serial, self.smooth_k)
        if key != self._fc_key:                                     # a new stroke, or smoothing changed
            self._fc_key = key
            curves = [smooth_curve(c, self.smooth_k) for c in list(e.forceplot_history)[-4:]]
            self._fc_hist, self._fc_cur = curves[:-1], curves[-1]
            self._fc = curve_metrics(self._fc_cur)
            self._fc_hist_grades = [curve_metrics(c)["grade"] for c in self._fc_hist]
        m, cur, s, u = self._fc, self._fc_cur, self.screen, self.u
        w, h = u(270), u(192)
        x, y = self.W - w - u(12), self.H - h - u(12)
        self.panel((x, y, w, h), 190)
        px0, py0, pw, ph = x + u(12), y + u(24), w - u(24), h - u(96)
        ymax = max([max(c) for c in self._fc_hist] + [m["peak"]]) * 1.12
        X = lambda i: px0 + (i / HZ) / 0.9 * pw                     # 0.9 s across the plot
        Y = lambda v: py0 + ph - v / ymax * ph
        n = m["n"]
        pygame.draw.line(s, (60, 72, 92), (px0, py0 + ph), (px0 + pw, py0 + ph), 1)
        third = pygame.Surface((max(1, int(X(n / 3) - px0)), ph), pygame.SRCALPHA)   # middle third of the drive
        third.fill((255, 255, 255, 18))
        s.blit(third, (X(n / 3), py0))
        for c, g in zip(self._fc_hist, self._fc_hist_grades):       # recent strokes, faded in their own colour
            pygame.draw.lines(s, GRADE_DIM[g], False, [(X(i), Y(v)) for i, v in enumerate(c)], 1)
        ref = [(X(i), Y(v)) for i, v in enumerate(m["ref"])]        # reference arch, dashed
        for a_, b_ in zip(ref[::2], ref[1::2]):
            pygame.draw.line(s, (170, 184, 204), a_, b_, 1)
        gcol = GRADE_COL[m["grade"]]
        pygame.draw.lines(s, gcol, False, [(X(i), Y(v)) for i, v in enumerate(cur)], u(3))
        ip = cur.index(m["peak"])
        pygame.draw.circle(s, GOLD, (int(X(ip)), int(Y(m["peak"]))), u(5))
        smoothing = "off" if self.smooth_k <= 1 else str(self.smooth_k)
        self.text(self.f_tiny, f"FORCE CURVE   smoothing {smoothing}  (S)", DIM, (x + u(12), y + u(7)))
        self.text(self.f_small, f"peak force at {m['peak_pos']:.0f}% of the drive", WHITE,
                  (x + u(12), y + h - u(68)))
        self.text(self.f_small, f"match {m['match']:.0f}%", gcol, (x + w - u(12), y + h - u(48)), "topright")
        self.text(self.f_smallb, m["label"], gcol, (x + u(12), y + h - u(48)))
        self.text(self.f_tiny, "shaded = middle third", DIM, (x + u(12), y + h - u(24)))
        self.text(self.f_tiny, f"drive {m['drive_s']:.2f} s", DIM, (x + w - u(12), y + h - u(24)), "topright")

    def draw_rhythm(self, now):
        """Recovery : drive ratio (last few strokes), the last 12 strokes as bars, and how steady."""
        e = self.erg
        log = getattr(e, "stroke_log", None)
        if not self.show_rhythm or not log or e.last_stroke is None or now - e.last_stroke > 8.0:
            return
        if e.stroke_log_serial != self._rh_serial:
            self._rh_serial = e.stroke_log_serial
            self._rh = rhythm_stats(log)
        st = self._rh
        if not st:
            return
        s, u = self.screen, self.u
        w, h = u(214), u(140)
        x, y = u(12), self.H - u(76) - h              # left column, above the status lines
        self.panel((x, y, w, h), 190)
        good = ratio_is_good(st["ratio"], e.spm)
        self.text(self.f_tiny, "RHYTHM   (V hides)", DIM, (x + u(12), y + u(7)))
        big = f"{st['ratio']:.1f} : 1"
        self.text(self.f_mid, big, GREEN if good else GOLD, (x + u(12), y + u(22)))
        self.text(self.f_tiny, "recovery : drive", DIM,
                  (x + u(12) + self.f_mid.size(big)[0] + u(8), y + u(32)))
        self.text(self.f_small, f"recovery {st['recovery']:.2f} s   drive {st['drive']:.2f} s", WHITE,
                  (x + u(12), y + u(54)))
        # the last 12 strokes as bars (height = ratio, 0..4), dashed line at 2 : 1
        bx0, bw, bh = x + u(12), (w - u(24)) // 12, u(34)
        by1 = y + u(76) + bh
        for i, r in enumerate(st["ratios"]):
            hh = max(1, int(min(r, 4.0) / 4.0 * bh))
            col = GREEN if ratio_is_good(r, e.spm) else GOLD
            pygame.draw.rect(s, col, (bx0 + i * bw + 1, by1 - hh, max(2, bw - 3), hh))
        ty = by1 - int(2.0 / 4.0 * bh)
        for dx in range(0, w - u(24), u(6)):
            pygame.draw.line(s, (170, 184, 204), (bx0 + dx, ty), (bx0 + dx + u(3), ty), 1)
        self.text(self.f_smallb, f"{st['label']}  +/-{st['cv']:.0f}%",
                  GREEN if st["steady"] else GOLD, (x + u(12), y + h - u(22)))

    def draw_toast(self, now):
        u, W, H = self.u, self.W, self.H
        if self.toast and now < self.toast[1]:
            self.panel((W // 2 - u(220), H - u(90), u(440), u(46)), 190)
            self.text(self.f_mid, self.toast[0], WHITE, (W // 2, H - u(80)), "midtop")

    def draw_overlays(self, now):
        u = self.u
        cx, cy = self.W // 2, self.H // 2
        if self.state == "ready":
            self.panel((cx - u(260), cy - u(80), u(520), u(180)), 200)
            self.text(self.f_mid, self.course_title[:42], WHITE, (cx, cy - u(62)), "midtop")
            self.text(self.f_small, f"{self.route.total / 1000:.1f} km    SPACE to start, then " + ("row on the erg" if hasattr(self.erg, "status_text") else "tap SPACE per stroke"),
                      DIM, (cx, cy - u(22)), "midtop")
            self.text(self.f_small, "R = restart    F = full screen    ESC = quit", DIM, (cx, cy + u(4)), "midtop")
        elif self.state == "countdown":
            left = self.countdown_end - now
            self.text(self.f_huge, str(max(1, math.ceil(left))), WHITE, (cx, cy), "center")
        elif self.state == "racing" and self.race_time < 1.0:
            self.text(self.f_huge, "GO!", WHITE, (cx, cy), "center")
        elif self.state == "finished":
            self.draw_finish()

    def finish_tiles(self, sm):
        """(label, value, sub-line) tiles for the summary; tiles with no data are left out."""
        T = []
        T.append(("AVG POWER", f"{sm['avg_watts']:.0f} W", f"peak {sm['peak_watts']:.0f} W"))
        T.append(("CALORIES", f"{sm['kcal']:.0f}", "kcal burnt"))
        if sm["avg_hr"] > 0:
            T.append(("HEART RATE", f"{sm['avg_hr']:.0f} bpm", f"max {sm['max_hr']:.0f}"))
        T.append(("STROKE RATE", f"{sm['avg_spm']:.1f} spm", f"{sm['strokes']} strokes"))
        if sm.get("good_pct") is not None:
            T.append(("CURVE QUALITY", f"{sm['good_pct']:.0f}% green",
                      f"{sm['ok_pct']:.0f}% amber, {sm['poor_pct']:.0f}% red"))
        if sm.get("ratio"):
            T.append(("RHYTHM", f"{sm['ratio']:.1f} : 1", f"steady +/-{sm['rhythm_cv']:.0f}%"))
        if sm.get("best_500"):
            T.append(("BEST 500 m", fmt_pace(sm["best_500"][0]), f"at {sm['best_500'][1] / 1000:.1f} km"))
        if sm.get("split_diff") is not None:
            d = sm["split_diff"]
            T.append(("2ND HALF", f"{d:+.1f} s", "faster per 500 m" if d >= 0 else "slower per 500 m"))
        return T

    def finish_highlights(self, sm):
        H = []
        if sm.get("smooth_pct") is not None and sm["smooth_pct"] >= 70:
            H.append(f"Smooth operator: {sm['smooth_pct']:.0f}% of your strokes were clean single arches")
        if sm.get("ratio") and sm.get("rhythm_cv") is not None and sm["rhythm_cv"] < 12 and sm["ratio"] >= 2.0:
            H.append(f"Steady rhythm: recovery held to +/-{sm['rhythm_cv']:.0f}% at {sm['ratio']:.1f} : 1")
        if sm.get("split_diff") is not None and sm["split_diff"] >= 1.0:
            H.append(f"Strong finish: second half {sm['split_diff']:.1f} s per 500 m faster")
        if sm.get("best_500"):
            H.append(f"Fastest 500 m: {fmt_pace(sm['best_500'][0])}")
        if sm["km"] >= 10:
            H.append(f"Long haul: {sm['km']:.1f} km in one go")
        return H[:3]

    def draw_finish(self):
        u, s = self.u, self.screen
        sm = self.summary
        cx, cy = self.W // 2, self.H // 2
        if not sm:                                              # nothing recorded: the simple panel
            self.panel((cx - u(220), cy - u(90), u(440), u(180)), 210)
            self.text(self.f_mid, "Finished!", GOLD, (cx, cy - u(74)), "midtop")
            self.text(self.f_big, fmt_time(self.finish_time), WHITE, (cx, cy - u(36)), "midtop")
            self.text(self.f_small, "Press R to row again", DIM, (cx, cy + u(50)), "midtop")
            return
        tiles = self.finish_tiles(sm)
        rows = (len(tiles) + 3) // 4
        high = self.finish_highlights(sm)
        w = u(640)
        h = u(112) + rows * u(84) + (u(22) * len(high) + u(8) if high else 0) + u(82)
        x, y = cx - w // 2, max(u(84), cy - h // 2)
        self.panel((x, y, w, h), 225)
        self.text(self.f_mid, "Finished!", GOLD, (cx, y + u(10)), "midtop")
        head = f"{fmt_time(sm['time_s'])}      {sm['km']:.2f} km      avg {fmt_pace(sm['pace'])} /500m"
        self.text(self.f_mid, head, WHITE, (cx, y + u(44)), "midtop")
        tw, gap = (w - u(40) - 3 * u(10)) // 4, u(10)
        for i, (label, value, sub) in enumerate(tiles):
            tx, ty = x + u(20) + (i % 4) * (tw + gap), y + u(92) + (i // 4) * u(84)
            pygame.draw.rect(s, (36, 46, 64), (tx, ty, tw, u(76)), border_radius=u(8))
            self.text(self.f_tiny, label, DIM, (tx + tw // 2, ty + u(6)), "midtop")
            self.text(self.f_mid, value, WHITE, (tx + tw // 2, ty + u(23)), "midtop")
            self.text(self.f_small, sub, DIM, (tx + tw // 2, ty + u(52)), "midtop")
        yy = y + u(92) + rows * u(84) + u(4)
        for line in high:
            self.text(self.f_small, "*  " + line, GOLD, (x + u(24), yy))
            yy += u(22)
        # save-as choices: press 1-5 to write that format now (green = already saved)
        done = formats_saved(self.saved)
        parts = [(f"{i + 1} {FORMAT_SHORT[f]}" + (" saved" if f in done else ""), GREEN if f in done else WHITE)
                 for i, f in enumerate(FORMAT_ORDER)]
        total_w = sum(self.f_small.size(t)[0] for t, _ in parts) + u(18) * (len(parts) - 1)
        px = cx - total_w // 2
        self.text(self.f_tiny, "SAVE THIS ROW AS  (press the number)", DIM, (cx, y + h - u(76)), "midtop")
        for t, col in parts:
            self.text(self.f_small, t, col, (px, y + h - u(58)))
            px += self.f_small.size(t)[0] + u(18)
        foot = "Press R to row again"
        if self.saved:
            shown = os.path.dirname(self.saved[0]).replace(os.path.expanduser("~"), "~")
            foot += f"     Files are in {shown}"
        self.text(self.f_small, foot, DIM, (cx, y + h - u(28)), "midtop")

    # ---- loop --------------------------------------------------------------
    def run(self):
        last = pygame.time.get_ticks() / 1000.0
        self.running = True
        while self.running:
            now = pygame.time.get_ticks() / 1000.0
            dt = min(0.05, now - last)
            last = now
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT:
                    self.exit_app = True
                    self.quit()
                if ev.type == pygame.KEYDOWN:
                    self.on_key(ev.key, pygame.time.get_ticks() / 1000.0)
                if not self.running:
                    break
            if not self.running:
                break
            surface = pygame.display.get_surface()
            if surface is not self.screen or surface.get_size() != (self.W, self.H):
                self.screen = surface            # window was resized
                self.layout()
            self.update(dt, now)
            self.draw(now)
            pygame.display.flip()
            self.clock.tick(FPS)


def find_default(pattern, what):
    """Newest file in this folder matching pattern (so exact filenames don't matter)."""
    matches = glob.glob(os.path.join(HERE, pattern))
    if not matches:
        raise FileNotFoundError(f"no {what} found next to the script (looked for {pattern}); "
                                f"put it in {HERE} or pass the path on the command line")
    return max(matches, key=os.path.getmtime)


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Rowing game synced to real footage")
    p.add_argument("--video", help="video file (default: newest .mp4 in this folder)")
    p.add_argument("--gpx", help="GPX route (default: newest .gpx in this folder)")
    p.add_argument("--sync", help="landmark CSV (default: newest *sync*.csv in this folder; 'none' = ignore it)")
    p.add_argument("--video-offset", type=parse_time_arg, default=None, metavar="TIME",
                   help="timestamped GPX only: film time of the track's first point, e.g. 0:39 or 39")
    p.add_argument("--erg", choices=["keyboard", "pm4", "sim"], default="keyboard",
                   help="keyboard = SPACE strokes (default), pm4 = Concept2 over USB, sim = Py3Row simulator")
    p.add_argument("--save", default="all", metavar="FORMATS",
                   help="workout files to save: all, none, or a list of boatcoach,rowpro,row (default all)")
    p.add_argument("--workout-dir", default=None, help=f"where to save them (default {DEFAULT_DIR})")
    p.add_argument("--pace", choices=["auto"] + list(PACE_MODES), default="auto",
                   help="pace figure: pm (monitor's own, PM4), stroke, avg3, instant; auto = pm with a PM4 (P cycles)")
    p.add_argument("--no-rhythm", action="store_true", help="hide the recovery:drive rhythm panel (V toggles it)")
    p.add_argument("--curve-smooth", type=int, default=0, choices=[0, 3, 5],
                   help="smooth the displayed force curve over this many samples (S key cycles)")
    p.add_argument("--no-force", action="store_true", help="hide the PM4 force-curve overlay (C toggles it)")
    p.add_argument("--fullscreen", action="store_true", help="start in full screen (F or F11 toggles)")
    p.add_argument("--no-minimap", action="store_true", help="hide the map panel completely")
    p.add_argument("--no-map", action="store_true", help="plain line map instead of satellite tiles")
    p.add_argument("--map-url", default=ESRI_URL, help="tile URL template with {z} {x} {y}")
    p.add_argument("--map-size", type=int, default=190, help="map panel size in pixels (max 260)")
    p.add_argument("--map-opacity", type=float, default=0.75, help="map opacity, 0.2 to 1.0")
    p.add_argument("--map-zoom", type=int, default=16, help="detail zoom level (default 16)")
    p.add_argument("--map-attribution", default=ESRI_ATTRIBUTION)
    p.add_argument("--start-m", type=float, default=0.0, help="start this far into the course (testing)")
    p.add_argument("--boost", type=float, default=1.0, help="multiply boat speed (testing)")
    args = p.parse_args(argv)
    args.map_size = max(100, min(260, args.map_size))
    args.map_opacity = max(0.2, min(1.0, args.map_opacity))
    args.video = args.video or find_default("*.mp4", "video (.mp4)")
    args.gpx = args.gpx or find_default("*.gpx", "GPX route (.gpx)")
    if args.sync and args.sync.lower() == "none":
        args.sync = None
    elif not args.sync:
        found = glob.glob(os.path.join(HERE, "*sync*.csv"))
        args.sync = max(found, key=os.path.getmtime) if found else None
    print("Using:", args.video, args.gpx, args.sync or "(no sync CSV: GPX timestamps)", sep="\n  ")
    return args


if __name__ == "__main__":
    try:
        Game(parse_args()).run()
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        sys.exit(f"Error: {e}")
