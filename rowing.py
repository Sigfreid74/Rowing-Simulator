#!/usr/bin/env python3
"""
Rowing: startup screen for the real-footage mode and the 2D lane race.

    python3 rowing.py            # open the menu
    python3 rowing.py --reset    # forget saved settings first

Keys:  Up/Down = select   Left/Right = change   Enter = edit / start   Esc = quit
       (the mouse works too: click a row to select it and step its value; right-click steps back)

Courses
  A course is a video plus its GPX track (a track recorded while filming, with timestamps).
  The menu lists every video that has a matching GPX in:
     this folder,  ./courses,  ~/Rowing/courses,  and any folder you add with "Browse".
  "Browse" asks for the video, then the GPX (needs tkinter: sudo apt install python3-tk).
  A GPX without timestamps still works: the film is spread evenly over the route (approximate).

Settings are saved in ~/Rowing/settings.json. In a game, ESC returns here.
"""

# SPDX-License-Identifier: GPL-3.0-or-later
import glob
import json
import os
import re
import sys

import pygame

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.join(os.path.expanduser("~"), "Rowing")
SETTINGS_PATH = os.path.join(APP_DIR, "settings.json")
VIDEO_EXT = (".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v")

ESRI_URL = ("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/"
            "MapServer/tile/{z}/{y}/{x}")
ESRI_ATTRIB = "Imagery: Esri, Maxar, Earthstar Geographics"

DEFAULTS = {
    "mode": "footage", "course": None, "offset": 0, "race_dist": 500,
    "erg": "keyboard", "pace": "auto",
    "force": True, "smooth": 0, "rhythm": True,
    "map": "satellite", "map_url": ESRI_URL, "map_attrib": ESRI_ATTRIB,
    "formats": ["gc", "tcx", "boatcoach", "rowpro", "row"], "fullscreen": False,
    "course_dirs": [], "recent": [],
}

BG, PANEL, SEL = (18, 22, 30), (30, 38, 52), (44, 66, 96)
TXT, DIM, GREEN, GOLD, RED = (240, 245, 250), (150, 165, 185), (70, 220, 120), (255, 215, 90), (230, 100, 100)


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
class Settings:
    def __init__(self, reset=False):
        self.d = json.loads(json.dumps(DEFAULTS))
        if not reset:
            try:
                with open(SETTINGS_PATH, encoding="utf-8") as f:
                    saved = json.load(f)
                self.d.update({k: v for k, v in saved.items() if k in DEFAULTS})
            except (OSError, ValueError):
                pass
        old = None                                           # older settings files stored one on/off or preset value
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                old = json.load(f).get("save")
        except (OSError, ValueError):
            pass
        if old is not None and not reset:
            self.d["formats"] = (["gc", "tcx", "boatcoach", "rowpro", "row"] if old in (True, "all")
                                 else ["gc", "tcx"] if old == "gc" else [])

    def save(self):
        try:
            os.makedirs(APP_DIR, exist_ok=True)
            with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
                json.dump(self.d, f, indent=2)
        except OSError as e:
            print("Could not save settings:", e)


# --------------------------------------------------------------------------
# Course discovery: a video + its GPX
# --------------------------------------------------------------------------
def norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def pair_in_folder(folder):
    out = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return out
    videos = [n for n in names if n.lower().endswith(VIDEO_EXT) and not n.startswith(".")]
    gpxs = [n for n in names if n.lower().endswith(".gpx") and not n.startswith(".")]
    for v in videos:
        vs = norm(os.path.splitext(v)[0])
        match = next((g for g in gpxs if norm(os.path.splitext(g)[0]) == vs), None)
        if not match:
            cand = [g for g in gpxs if norm(os.path.splitext(g)[0]).startswith(vs)
                    or vs.startswith(norm(os.path.splitext(g)[0]))]
            match = cand[0] if len(cand) == 1 else None
        if not match and len(gpxs) == 1:
            match = gpxs[0]
        if match:
            out.append({"name": os.path.splitext(v)[0].replace("_", " ").strip(),
                        "video": os.path.join(folder, v), "gpx": os.path.join(folder, match)})
    return out


def discover(settings):
    roots = [HERE, os.path.join(HERE, "courses"), os.path.join(APP_DIR, "courses")]
    roots += [d for d in settings.d.get("course_dirs", []) if isinstance(d, str)]
    folders = []
    for r in roots:
        if os.path.isdir(r):
            folders.append(r)
            try:
                folders += [os.path.join(r, n) for n in sorted(os.listdir(r))[:200]
                            if os.path.isdir(os.path.join(r, n)) and not n.startswith(".")]
            except OSError:
                pass
    courses, seen = [], set()
    for f in folders + []:
        for c in pair_in_folder(f):
            key = (os.path.abspath(c["video"]), os.path.abspath(c["gpx"]))
            if key not in seen:
                seen.add(key)
                courses.append(c)
    for c in settings.d.get("recent", []):               # courses picked by hand with "Browse"
        try:
            key = (os.path.abspath(c["video"]), os.path.abspath(c["gpx"]))
            if key not in seen and os.path.exists(c["video"]) and os.path.exists(c["gpx"]):
                seen.add(key)
                courses.append({"name": os.path.splitext(os.path.basename(c["video"]))[0].replace("_", " "),
                                "video": c["video"], "gpx": c["gpx"]})
        except (KeyError, TypeError):
            pass
    return courses


_info_cache = {}


def course_info(course):
    """(km, has_timestamps, film_seconds) for a course, cached; None if it can't be read."""
    key = (course["video"], course["gpx"])
    if key not in _info_cache:
        try:
            import cv2
            import rowing_video as rv
            route = rv.Route(course["gpx"])
            cap = cv2.VideoCapture(course["video"])
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            n = cap.get(cv2.CAP_PROP_FRAME_COUNT)
            cap.release()
            _info_cache[key] = (route.total / 1000.0, route.times is not None, (n / fps) if n > 0 else None)
        except Exception:
            _info_cache[key] = None
    return _info_cache[key]


def pick_file(title, patterns, initialdir=None):
    """Native file dialog via tkinter; returns a path, '' if cancelled, None if tkinter is missing."""
    try:
        import tkinter
        from tkinter import filedialog
    except ImportError:
        return None
    try:
        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(title=title, filetypes=patterns, initialdir=initialdir)
        root.destroy()
        return path or ""
    except Exception:
        return None


def fmt_clock(sec):
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# --------------------------------------------------------------------------
# The menu
# --------------------------------------------------------------------------
ERGS = [("keyboard", "Keyboard (SPACE = stroke)"), ("pm4", "Concept2 PM3/PM4 (USB)"), ("sim", "Simulator (Py3Row)")]
PACES = [("auto", "Auto"), ("pm", "Monitor's own"), ("stroke", "Last stroke"), ("avg3", "3 strokes"),
         ("instant", "Instant")]
MODES = [("footage", "Real footage  (video + GPX)"), ("race", "2D lane race")]
MAPS = [("satellite", "Satellite"), ("line", "Line map"), ("off", "Hidden")]
SMOOTH = [(0, "Off"), (3, "Light (3)"), (5, "More (5)")]
DISTS = [(500, "500 m"), (1000, "1000 m"), (2000, "2000 m")]
from workout_export import FORMAT_NAMES, FORMAT_ORDER, FORMAT_SHORT


class Menu:
    def __init__(self, settings):
        self.s = settings
        pygame.init()
        pygame.display.set_caption("Rowing")
        self.screen = pygame.display.set_mode((960, 780), pygame.RESIZABLE)
        self.clock = pygame.time.Clock()
        self.courses = discover(settings)
        self.course_i = self.find_course()
        self.sel_key = "start"
        self.editing = None          # key of a text row being edited
        self.buf = ""
        self.message, self.message_until, self.message_col = "", 0, GOLD
        self.rects = []
        self.popup = None            # {"sel": index} while the file-format checklist is open
        self.popup_rects = []
        self.running = True
        self.fonts()

    # ---- helpers ------------------------------------------------------------------
    def fonts(self):
        self.ui = max(0.6, self.screen.get_height() / 780.0)
        fn = "dejavusans,arial,liberationsans"
        self.f_title = pygame.font.SysFont(fn, int(40 * self.ui), bold=True)
        self.f_row = pygame.font.SysFont(fn, int(19 * self.ui))
        self.f_rowb = pygame.font.SysFont(fn, int(19 * self.ui), bold=True)
        self.f_small = pygame.font.SysFont(fn, int(14 * self.ui))

    def say(self, text, colour=GOLD, secs=7.0):
        self.message, self.message_col = text, colour
        self.message_until = pygame.time.get_ticks() / 1000.0 + secs

    def find_course(self):
        c = self.s.d.get("course")
        if c:
            for i, k in enumerate(self.courses):
                if k["video"] == c.get("video") and k["gpx"] == c.get("gpx"):
                    return i
            if os.path.exists(c.get("video", "")) and os.path.exists(c.get("gpx", "")):
                self.courses.append({"name": os.path.splitext(os.path.basename(c["video"]))[0].replace("_", " "),
                                     "video": c["video"], "gpx": c["gpx"]})
                return len(self.courses) - 1
        return 0 if self.courses else -1

    def current_course(self):
        return self.courses[self.course_i] if 0 <= self.course_i < len(self.courses) else None

    def rows(self):
        d = self.s.d
        footage, pm = d["mode"] == "footage", d["erg"] != "keyboard"
        R = [{"key": "mode", "label": "Mode", "kind": "choice", "opts": MODES}]
        if footage:
            R += [{"key": "course", "label": "Course", "kind": "course"},
                  {"key": "offset", "label": "Film offset (s)", "kind": "number", "step": 1, "lo": 0, "hi": 7200}]
        else:
            R += [{"key": "race_dist", "label": "Race distance", "kind": "choice", "opts": DISTS}]
        R += [{"key": "erg", "label": "Erg", "kind": "choice", "opts": ERGS},
              {"key": "pace", "label": "Pace display", "kind": "choice", "opts": PACES},
              {"key": "_s1", "label": "ON-SCREEN", "kind": "section"}]
        if footage:
            R += [{"key": "force", "label": "Force curve", "kind": "toggle"},
                  {"key": "smooth", "label": "Curve smoothing", "kind": "choice", "opts": SMOOTH},
                  {"key": "rhythm", "label": "Rhythm panel", "kind": "toggle"},
                  {"key": "map", "label": "Map", "kind": "choice", "opts": MAPS}]
            if d["map"] == "satellite":
                R += [{"key": "map_url", "label": "  Tile URL", "kind": "text"},
                      {"key": "map_attrib", "label": "  Credit text", "kind": "text"}]
        R += [{"key": "_s2", "label": "OTHER", "kind": "section"},
              {"key": "formats", "label": "Save workout files", "kind": "multi"},
              {"key": "fullscreen", "label": "Full screen", "kind": "toggle"},
              {"key": "start", "label": "START", "kind": "action"},
              {"key": "quit", "label": "Quit", "kind": "action"}]
        return R

    def selectable(self):
        return [r for r in self.rows() if r["kind"] != "section"]

    # ---- changing values ------------------------------------------------------------
    def step(self, row, direction):
        d, k, kind = self.s.d, row["key"], row["kind"]
        if kind == "choice":
            vals = [v for v, _ in row["opts"]]
            i = vals.index(d[k]) if d[k] in vals else 0
            d[k] = vals[(i + direction) % len(vals)]
        elif kind == "toggle":
            d[k] = not d[k]
        elif kind == "number":
            mult = 10 if pygame.key.get_mods() & pygame.KMOD_SHIFT else 1
            d[k] = max(row["lo"], min(row["hi"], int(d[k]) + direction * row["step"] * mult))
        elif kind == "course" and self.courses:
            self.course_i = (self.course_i + direction) % len(self.courses)
            c = self.courses[self.course_i]
            d["course"] = {"video": c["video"], "gpx": c["gpx"]}
        self.s.save()

    def browse(self):
        start = os.path.dirname(self.courses[self.course_i]["video"]) if self.courses else HERE
        video = pick_file("Choose the video", [("Video", "*.mp4 *.mkv *.webm *.mov *.avi *.m4v"), ("All", "*.*")], start)
        if video is None:
            self.say("File dialogs need tkinter (sudo apt install python3-tk). Or put the video and GPX in "
                     "~/Rowing/courses and they will be listed here.", RED, 12)
            return
        if not video:
            return
        gpx = pick_file("Now choose its GPX track", [("GPX", "*.gpx"), ("All", "*.*")], os.path.dirname(video))
        if not gpx:
            return
        entry = {"video": video, "gpx": gpx}
        rec = [e for e in self.s.d["recent"] if e != entry] + [entry]
        self.s.d["recent"] = rec[-20:]
        self.s.d["course"] = entry
        self.courses = discover(self.s)
        self.course_i = self.find_course()
        self.s.save()
        self.say("Course added.", GREEN, 4)

    # ---- starting a game ----------------------------------------------------------------
    def start(self):
        d = self.s.d
        self.s.save()
        game = None
        try:
            if d["mode"] == "footage":
                c = self.current_course()
                if not c:
                    raise ValueError("No course yet: put a video and its GPX in ~/Rowing/courses (or next to "
                                     "this program), or press Enter on Course to browse.")
                import rowing_video as rv
                argv = ["--video", c["video"], "--gpx", c["gpx"], "--sync", "none",
                        "--erg", d["erg"], "--pace", d["pace"], "--curve-smooth", str(d["smooth"]),
                        "--save", ",".join(d["formats"]) or "none"]
                if d["offset"]:
                    argv += ["--video-offset", str(d["offset"])]
                if not d["force"]:
                    argv.append("--no-force")
                if not d["rhythm"]:
                    argv.append("--no-rhythm")
                if d["map"] == "line":
                    argv.append("--no-map")
                elif d["map"] == "off":
                    argv += ["--no-map", "--no-minimap"]
                else:
                    argv += ["--map-url", d["map_url"], "--map-attribution", d["map_attrib"]]
                if d["fullscreen"]:
                    argv.append("--fullscreen")
                game = rv.Game(rv.parse_args(argv), embedded=True)
            else:
                import rowing_race as rr
                game = rr.Game(d["erg"], d["fullscreen"], rr.parse_formats(",".join(d["formats"]) or "none"),
                               None, d["pace"], embedded=True, race_dist=d["race_dist"])
            game.run()
        except (ValueError, FileNotFoundError, RuntimeError, OSError, SystemExit) as e:
            self.say(f"Could not start: {e}", RED, 14)
        finally:
            if game is not None and getattr(game, "exit_app", False):
                self.running = False
            self.restore()

    def restore(self):
        pygame.display.set_caption("Rowing")
        self.screen = pygame.display.set_mode((960, 780), pygame.RESIZABLE)
        self.fonts()

    # ---- events ---------------------------------------------------------------------------
    def popup_toggle(self, i):
        if i < len(FORMAT_ORDER):
            f = FORMAT_ORDER[i]
            fm = self.s.d["formats"]
            self.s.d["formats"] = [x for x in FORMAT_ORDER if (x in fm) != (x == f)]
            self.s.save()
        else:
            self.popup = None

    def on_key(self, ev):
        if self.popup is not None:
            n = len(FORMAT_ORDER) + 1
            if ev.key in (pygame.K_ESCAPE,):
                self.popup = None
            elif ev.key == pygame.K_UP:
                self.popup["sel"] = (self.popup["sel"] - 1) % n
            elif ev.key == pygame.K_DOWN:
                self.popup["sel"] = (self.popup["sel"] + 1) % n
            elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                self.popup_toggle(self.popup["sel"])
            return
        rows = self.selectable()
        keys = [r["key"] for r in rows]
        if self.editing:
            if ev.key == pygame.K_RETURN:
                self.s.d[self.editing] = self.buf.strip() or DEFAULTS[self.editing]
                self.editing = None
                self.s.save()
            elif ev.key == pygame.K_ESCAPE:
                self.editing = None
            elif ev.key == pygame.K_BACKSPACE:
                self.buf = self.buf[:-1]
            elif ev.unicode and ev.unicode.isprintable():
                self.buf += ev.unicode
            return
        i = keys.index(self.sel_key) if self.sel_key in keys else len(keys) - 2
        row = rows[i]
        if ev.key == pygame.K_ESCAPE:
            self.running = False
        elif ev.key == pygame.K_UP:
            self.sel_key = keys[(i - 1) % len(keys)]
        elif ev.key == pygame.K_DOWN:
            self.sel_key = keys[(i + 1) % len(keys)]
        elif ev.key in (pygame.K_LEFT, pygame.K_RIGHT):
            self.step(row, -1 if ev.key == pygame.K_LEFT else 1)
        elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
            self.activate(row)

    def activate(self, row, direction=1):
        kind = row["kind"]
        if row["key"] == "start":
            self.start()
        elif row["key"] == "quit":
            self.running = False
        elif kind == "multi":
            self.popup = {"sel": 0}
        elif kind == "text":
            self.editing, self.buf = row["key"], self.s.d[row["key"]]
        elif kind == "course":
            self.browse()
        else:
            self.step(row, direction)

    def on_click(self, pos, button):
        if self.popup is not None:
            for rect, i in self.popup_rects:
                if rect.collidepoint(pos):
                    self.popup["sel"] = i
                    self.popup_toggle(i)
                    return
            return
        for rect, row in self.rects:
            if rect.collidepoint(pos) and row["kind"] != "section":
                self.sel_key = row["key"]
                self.editing = None
                if button == 3:
                    self.step(row, -1)
                else:
                    self.activate(row)
                return

    # ---- drawing ----------------------------------------------------------------------------
    def course_line(self):
        c = self.current_course()
        if not c:
            return "no courses found: put a video and its GPX in ~/Rowing/courses"
        info = course_info(c)
        if not info:
            return "could not read this video / GPX"
        km, times, film = info
        sync = "GPX timestamps" if times else "no timestamps: film spread evenly (approximate)"
        return f"{km:.1f} km   |   video {fmt_clock(film) if film else '?'}   |   {sync}"

    def value_text(self, row):
        d, k, kind = self.s.d, row["key"], row["kind"]
        if kind == "choice":
            return next((lab for v, lab in row["opts"] if v == d[k]), str(d[k]))
        if kind == "toggle":
            return "On" if d[k] else "Off"
        if kind == "number":
            return f"{d[k]} s"
        if kind == "multi":
            chosen = [f for f in FORMAT_ORDER if f in d[k]]
            if not chosen:
                return "Off (you can still save from the final screen)"
            return "All 5" if len(chosen) == len(FORMAT_ORDER) else ", ".join(FORMAT_SHORT[f] for f in chosen)
        if kind == "course":
            c = self.current_course()
            return c["name"] if c else "(none)"
        if kind == "text":
            return self.buf + "|" if self.editing == k else str(d[k])
        return ""

    def draw(self):
        s = self.screen
        W, H = s.get_size()
        if self.ui != max(0.6, H / 780.0):
            self.fonts()
        u = self.ui
        s.fill(BG)
        s.blit(self.f_title.render("Rowing", True, TXT), (int(48 * u), int(26 * u)))
        s.blit(self.f_small.render("real-footage rowing and a 2D lane race  -  Up/Down select, Left/Right change, "
                                   "Enter edit/start, Esc quit", True, DIM), (int(50 * u), int(76 * u)))
        y = int(104 * u)
        rh = int(30 * u)
        self.rects = []
        x0, x1 = int(60 * u), int(330 * u)
        for row in self.rows():
            kind = row["kind"]
            if kind == "section":
                y += int(8 * u)
                s.blit(self.f_small.render(row["label"], True, DIM), (x0, y))
                y += int(22 * u)
                continue
            h = rh + (int(18 * u) if kind == "course" else 0)
            rect = pygame.Rect(int(40 * u), y, W - int(80 * u), h - int(4 * u))
            sel = row["key"] == self.sel_key
            if sel:
                pygame.draw.rect(s, SEL, rect, border_radius=int(8 * u))
            if row["key"] == "start":
                pygame.draw.rect(s, (40, 110, 70) if sel else (30, 80, 55), rect, border_radius=int(8 * u))
                s.blit(self.f_rowb.render("START", True, TXT), (rect.centerx - self.f_rowb.size("START")[0] // 2,
                                                                  rect.y + int(5 * u)))
            elif row["key"] == "quit":
                s.blit(self.f_row.render("Quit", True, DIM), (x0, rect.y + int(5 * u)))
            else:
                s.blit(self.f_row.render(row["label"], True, TXT), (x0, rect.y + int(5 * u)))
                val = self.value_text(row)
                arrows = kind in ("choice", "toggle", "number", "course")
                txt = (f"<  {val}  >" if arrows else val)
                maxw = W - x1 - int(70 * u)
                while self.f_rowb.size(txt)[0] > maxw and len(txt) > 8:
                    txt = txt[:-2]
                col = GREEN if (kind == "toggle" and self.s.d[row["key"]]) else (GOLD if self.editing == row["key"] else TXT)
                s.blit(self.f_rowb.render(txt, True, col), (x1, rect.y + int(5 * u)))
                if kind == "course":
                    s.blit(self.f_small.render(self.course_line(), True, DIM), (x1, rect.y + int(29 * u)))
            self.rects.append((rect, row))
            y += h
        # notes
        notes = []
        d = self.s.d
        if d["mode"] == "footage" and d["offset"] and self.current_course():
            notes.append("Film offset = where in the video the GPX track starts (timestamped tracks).")
        if d["erg"] == "pm4":
            notes.append("PM4: needs pm4_erg.py, the pyrow folder and the udev rule (see pm4_diag.py).")
        ny = y + int(8 * u)                                  # notes sit just below the last row
        for n in notes[:2]:
            if ny + int(20 * u) < H - int(60 * u):
                s.blit(self.f_small.render(n, True, DIM), (x0, ny))
            ny += int(20 * u)
        if self.popup is not None:
            self.draw_popup()
        if self.message and pygame.time.get_ticks() / 1000.0 < self.message_until:
            for i, line in enumerate(self.wrap(self.message, W - int(100 * u))):
                s.blit(self.f_small.render(line, True, self.message_col), (x0, H - int(30 * u) - 18 * (2 - i)))

    def draw_popup(self):
        s, u = self.screen, self.ui
        W, H = s.get_size()
        shade = pygame.Surface((W, H), pygame.SRCALPHA)
        shade.fill((0, 0, 0, 150))
        s.blit(shade, (0, 0))
        w, h = int(560 * u), int(330 * u)
        x, y = (W - w) // 2, (H - h) // 2
        pygame.draw.rect(s, PANEL, (x, y, w, h), border_radius=int(12 * u))
        s.blit(self.f_rowb.render("Save these files after each row", True, TXT), (x + int(24 * u), y + int(16 * u)))
        s.blit(self.f_small.render("Space/Enter ticks a format. You can also save more from the final screen.",
                                   True, DIM), (x + int(24 * u), y + int(46 * u)))
        self.popup_rects = []
        yy = y + int(76 * u)
        for i, f in enumerate(FORMAT_ORDER + ("_done",)):
            rect = pygame.Rect(x + int(16 * u), yy, w - int(32 * u), int(34 * u))
            if i == self.popup["sel"]:
                pygame.draw.rect(s, SEL, rect, border_radius=int(8 * u))
            if f == "_done":
                s.blit(self.f_rowb.render("Done", True, GREEN), (rect.centerx - self.f_rowb.size("Done")[0] // 2, rect.y + int(6 * u)))
            else:
                on = f in self.s.d["formats"]
                s.blit(self.f_rowb.render("[x]" if on else "[ ]", True, GREEN if on else DIM), (rect.x + int(12 * u), rect.y + int(6 * u)))
                s.blit(self.f_row.render(FORMAT_NAMES[f], True, TXT), (rect.x + int(70 * u), rect.y + int(6 * u)))
            self.popup_rects.append((rect, i))
            yy += int(36 * u)
        s.blit(self.f_small.render("Golden Cheetah opens the .json and .tcx files; the BoatCoach and RowPro files are "
                                   "for those programs.", True, DIM), (x + int(24 * u), y + h - int(26 * u)))

    def wrap(self, text, width):
        words, lines, cur = text.split(), [], ""
        for w in words:
            t = (cur + " " + w).strip()
            if self.f_small.size(t)[0] <= width:
                cur = t
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
        return lines[:3]

    def run(self):
        while self.running:
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT:
                    self.running = False
                elif ev.type == pygame.KEYDOWN:
                    self.on_key(ev)
                elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button in (1, 3):
                    self.on_click(ev.pos, ev.button)
            surface = pygame.display.get_surface()
            if surface is not self.screen:
                self.screen = surface
            self.draw()
            pygame.display.flip()
            self.clock.tick(30)
        self.s.save()
        pygame.quit()


def main():
    if "--reset" in sys.argv:
        print("Settings reset.")
    Menu(Settings(reset="--reset" in sys.argv)).run()


if __name__ == "__main__":
    main()
