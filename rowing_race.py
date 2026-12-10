#!/usr/bin/env python3
"""
Rowing lane-race prototype (2D, pygame).

Controls
  SPACE      row a stroke (also starts the countdown from the ready screen)
  1 / 2 / 3  choose 500 m / 1000 m / 2000 m (ready screen only)
  R          back to the ready screen
  F or F11   full screen on/off (the window can also be resized)
  P          pace figure: monitor / stroke / 3 strokes / instant
  ESC        leave full screen / quit

A ghost boat replays your personal best for the chosen distance (saved in
~/rowing_ghost_<metres>.json). Beat it and the ghost updates.

The boat is driven by an "erg" object. Right now that's KeyboardErg, which
turns SPACE presses into boat speed. Later, a PM4Erg class with the same
interface (stroke-less: update() reads distance/velocity from the monitor)
can replace it without touching the rest of the game.

Install:  sudo apt install python3-pygame     (or: pip install pygame)
Run:      python3 rowing_race.py
"""

# SPDX-License-Identifier: GPL-3.0-or-later
import bisect
import csv
import json
import math
import os
import sys
from collections import deque
from datetime import datetime

import pygame

from workout_export import DEFAULT_DIR, FORMATS, Recorder, parse_formats, save_workout

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
W, H = 1000, 640
FPS = 60
PX_PER_M = 8                 # horizontal scale: pixels per metre
PLAYER_SCREEN_X = 330        # where the player's bow sits on screen
LANES = 4
LANE_TOP = 120
LANE_H = 95
BOAT_LEN = 64                # pixels (~8 m)

RACE_OPTIONS = {pygame.K_1: 500, pygame.K_2: 1000, pygame.K_3: 2000}
DEFAULT_RACE = 500

# (name, split per 500 m as "m:ss.t", colour, strokes per minute)
PACE_BOATS = [
    ("Pace 2:20", "2:20.0", (240, 200, 60), 20),
    ("Pace 2:10", "2:10.0", (230, 120, 60), 22),
    ("Pace 2:00", "2:00.0", (200, 80, 200), 26),
]
PLAYER_COLOR = (70, 220, 120)
GHOST_COLOR = (225, 230, 255)
GHOST_ALPHA = 110
COAST_DRAG = 0.3             # after the finish line: v decays like exp(-COAST_DRAG * t)
OARS_REST_TIME = 0.8         # seconds for oars to settle flat after the line

RESULTS_CSV = os.path.expanduser("~/rowing_results.csv")

# Colours
BANK = (38, 84, 52)
WATER_A = (28, 88, 148)
WATER_B = (33, 98, 160)
WHITE = (240, 245, 250)
RED = (220, 60, 60)
HUD_BG = (18, 22, 30)
HUD_BOX = (30, 38, 52)
TEXT_DIM = (150, 165, 185)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def parse_split(s):
    """'2:10.5' -> 130.5 seconds."""
    m, sec = s.split(":")
    return int(m) * 60 + float(sec)


def fmt_pace(seconds):
    """Seconds per 500 m -> 'm:ss.t'."""
    seconds = max(0.0, seconds)
    tenths = int(round(seconds * 10))
    m, rem = divmod(tenths, 600)
    return f"{m}:{rem // 10:02d}.{rem % 10}"


def fmt_time(seconds):
    return fmt_pace(seconds)


# --------------------------------------------------------------------------
# Erg sources. Anything with these attributes/methods will do.
#   .distance (m)  .velocity (m/s)  .smooth_velocity (m/s, for display)
#   .spm  .watts  .stroke_count  .last_stroke  .stroke_period
#   .stroke(now)  .update(dt, now)  .reset()
# --------------------------------------------------------------------------
PACE_MODES = ("pm", "stroke", "avg3", "instant")
PACE_NAMES = {"pm": "monitor", "stroke": "stroke", "avg3": "3 strokes", "instant": "instant"}


def pace_from_marks(marks, n):
    """marks = [(time_s, metres), ...] noted at each catch. Pace (s per 500 m) over the last n strokes."""
    if len(marks) < n + 1:
        return None
    (t0, d0), (t1, d1) = marks[-(n + 1)], marks[-1]
    dd = d1 - d0
    return 500.0 * (t1 - t0) / dd if dd > 0.5 and t1 > t0 else None


def display_pace(erg, mode, now):
    """Pace for the HUD in seconds per 500 m (None when not rowing).
    pm      = the monitor's own figure, from the last stroke's power (a PM4 only; else = stroke)
    stroke  = average over the last full stroke       avg3 = average over the last 3 strokes
    instant = current boat speed (pumps up and down within every stroke)"""
    last = getattr(erg, "last_stroke", None)
    if last is None or now - last > 6.0:
        return None
    if mode == "pm" and getattr(erg, "pm_pace", None):
        return erg.pm_pace
    marks = getattr(erg, "marks", None)
    p = None
    if marks and mode in ("pm", "stroke"):
        p = pace_from_marks(marks, 1)
    elif marks and mode == "avg3":
        p = pace_from_marks(marks, 3) or pace_from_marks(marks, 1)
    if p is None:
        v = erg.smooth_velocity
        return 500.0 / v if v > 0.3 else None
    return p


def resolve_pace_mode(mode, erg):
    return ("pm" if getattr(erg, "is_real", False) else "stroke") if mode == "auto" else mode


class KeyboardErg:
    """Simulated erg: each SPACE press is a stroke that gives the boat a push."""

    DRAG = 0.016             # quadratic drag coefficient (dominates at racing speed)
    LIN_DRAG = 0.08          # linear drag (dominates at low speed, brings the boat to rest)
    STOP_SPEED = 0.5         # below this speed (m/s) the boat is simply stopped
    IMPULSE = 1.37           # m/s added by a full-strength stroke
    FULL_POWER_INTERVAL = 1.5  # strokes closer together than this are weaker

    def __init__(self):
        self.reset()

    def reset(self):
        self.distance = 0.0
        self.velocity = 0.0
        self.smooth_velocity = 0.0
        self.stroke_count = 0
        self.last_stroke = None
        self.stroke_times = deque(maxlen=5)
        self.spm = 0.0
        self.heartrate = None        # keyboard has no heart-rate source (hides the HR box)
        self.pm_pace = None          # (only a real monitor has its own pace figure)
        self.marks = deque(maxlen=4)  # (time, metres) at each stroke, for stroke-average pace

    def stroke(self, now):
        interval = (now - self.last_stroke) if self.last_stroke is not None else 2.5
        scale = max(0.3, min(1.0, interval / self.FULL_POWER_INTERVAL))
        self.velocity += self.IMPULSE * scale
        self.last_stroke = now
        self.stroke_times.append(now)
        self.stroke_count += 1
        self.marks.append((now, self.distance))

    def update(self, dt, now):
        self.velocity -= (self.DRAG * self.velocity ** 2 + self.LIN_DRAG * self.velocity) * dt
        if self.velocity < max(0.05, self.STOP_SPEED):
            self.velocity = 0.0
        self.distance += self.velocity * dt
        self.smooth_velocity += (self.velocity - self.smooth_velocity) * min(1.0, dt * 2.0)

        # stroke rate from the last few strokes; drops to 0 if rowing stops
        if len(self.stroke_times) >= 2 and now - self.last_stroke < 5.0:
            span = self.stroke_times[-1] - self.stroke_times[0]
            self.spm = 60.0 * (len(self.stroke_times) - 1) / span if span > 0 else 0.0
        else:
            self.spm = 0.0

    @property
    def watts(self):
        # Concept2 formula: watts = 2.80 / (seconds per metre)^3
        return 2.8 * self.smooth_velocity ** 3

    @property
    def stroke_period(self):
        return 60.0 / self.spm if self.spm > 0 else 2.5


def make_erg(kind="keyboard"):
    """kind: 'keyboard' (SPACE strokes), 'pm4' (Concept2 over USB) or 'sim' (Py3Row's fake erg)."""
    if kind == "keyboard":
        return KeyboardErg()
    from pm4_erg import PM4Erg          # needs pm4_erg.py and Py3Row's pyrow folder next to the scripts
    return PM4Erg(simulate=(kind == "sim"))


# --------------------------------------------------------------------------
# Pace boats
# --------------------------------------------------------------------------
class PaceBoat:
    def __init__(self, name, split, color, spm, lane, race_dist):
        self.name = name
        self.speed = 500.0 / parse_split(split)
        self.color = color
        self.spm = spm
        self.lane = lane
        self.race_dist = race_dist
        self.distance = 0.0
        self.velocity = 0.0
        self.t = 0.0                 # boat's own clock (runs while the race runs)
        self.crossed_t = None
        self.cross_phase = 0.0

    @property
    def finish_time(self):
        return self.race_dist / self.speed

    def update(self, dt):
        self.t += dt
        if self.crossed_t is None:
            self.velocity = self.speed
            self.distance += self.velocity * dt
            if self.distance >= self.race_dist:
                self.crossed_t = self.t
                self.cross_phase = (self.t * self.spm / 60.0) % 1.0
        else:
            # past the line: oars up, drift to a stop
            self.velocity *= math.exp(-COAST_DRAG * dt)
            if self.velocity < 0.05:
                self.velocity = 0.0
            self.distance += self.velocity * dt

    def oars(self):
        if self.crossed_t is None:
            return oar_angle((self.t * self.spm / 60.0) % 1.0)
        return rest_oar_angle(self.cross_phase, self.t - self.crossed_t)


# --------------------------------------------------------------------------
# Ghost (replay of a saved row)
# --------------------------------------------------------------------------
class Ghost:
    def __init__(self, data, lane):
        self.samples = data["samples"]            # [[time_s, distance_m], ...]
        self.times = [t for t, _ in self.samples]
        self.finish_time = float(data["finish_time"])
        self.race_dist = data["distance"]
        self.spm = float(data.get("avg_spm", 24))
        self.lane = lane
        self.distance = 0.0
        self.velocity = 0.0
        # speed over the last couple of seconds, used for the post-finish drift
        window = min(2.0, self.finish_time)
        self.v_end = (self.race_dist - self._interp(self.finish_time - window)) / window

    @staticmethod
    def path(dist):
        return os.path.expanduser(f"~/rowing_ghost_{dist}.json")

    @classmethod
    def load(cls, dist, lane):
        try:
            with open(cls.path(dist)) as f:
                data = json.load(f)
            if data["distance"] != dist or len(data["samples"]) < 2:
                return None
            return cls(data, lane)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _interp(self, t):
        i = bisect.bisect_right(self.times, t)
        if i == 0:
            return 0.0
        if i >= len(self.samples):
            return float(self.race_dist)
        t0, d0 = self.samples[i - 1]
        t1, d1 = self.samples[i]
        return d0 + (d1 - d0) * (t - t0) / (t1 - t0) if t1 > t0 else d1

    def update(self, t):
        if t <= self.finish_time:
            self.distance = self._interp(t)
            self.velocity = 1.0       # "moving" (only used for the wake)
        else:
            dt = t - self.finish_time
            decay = math.exp(-COAST_DRAG * dt)
            self.distance = self.race_dist + self.v_end * (1.0 - decay) / COAST_DRAG
            self.velocity = self.v_end * decay if self.v_end * decay >= 0.05 else 0.0

    def oars(self, t):
        if t <= self.finish_time:
            return oar_angle((t * self.spm / 60.0) % 1.0)
        phase = (self.finish_time * self.spm / 60.0) % 1.0
        return rest_oar_angle(phase, t - self.finish_time)


# --------------------------------------------------------------------------
# Drawing helpers
# --------------------------------------------------------------------------
def lane_y(lane):
    return LANE_TOP + lane * LANE_H + LANE_H // 2


def oar_angle(phase, drive=0.4):
    """phase 0..1 -> blade angle in radians. +ve = toward bow (catch).
    drive = the fraction of the stroke spent driving (a real erg reports it)."""
    if phase < drive:                     # drive: catch -> finish
        a = 40 - 80 * (phase / drive)
    else:                                 # recovery: finish -> catch
        a = -40 + 80 * ((phase - drive) / (1.0 - drive))
    return math.radians(a)


def rest_oar_angle(phase_at_cross, since):
    """Oars ease from wherever they were to flat on the water after the line."""
    return oar_angle(phase_at_cross) * max(0.0, 1.0 - since / OARS_REST_TIME)


def draw_boat(surf, bow_x, y, color, phase, moving, angle=None):
    cx = bow_x - BOAT_LEN / 2
    half = BOAT_LEN / 2

    # wake
    if moving:
        for off in (-1, 1):
            pygame.draw.line(surf, (200, 225, 245),
                             (cx - half, y + off * 3), (cx - half - 26, y + off * 9), 1)

    # oars (behind the hull)
    a = oar_angle(phase) if angle is None else angle
    for side in (-1, 1):
        px, py = cx + 4, y + side * 6
        ex = px + 26 * math.sin(a)
        ey = py + side * 26 * math.cos(a)
        pygame.draw.line(surf, (235, 225, 200), (px, py), (ex, ey), 2)
        bx = ex - 6 * math.sin(a)
        by = ey - side * 6 * math.cos(a)
        pygame.draw.line(surf, (250, 250, 250), (bx, by), (ex, ey), 4)

    # hull
    pts = [
        (cx - half, y - 3), (cx - half + 6, y - 6), (cx + half - 14, y - 6),
        (cx + half, y), (cx + half - 14, y + 6), (cx - half + 6, y + 6),
        (cx - half, y + 3),
    ]
    pygame.draw.polygon(surf, color, pts)
    pygame.draw.polygon(surf, (20, 20, 20), pts, 1)


# --------------------------------------------------------------------------
# Game
# --------------------------------------------------------------------------
class Game:
    def __init__(self, erg_kind="keyboard", fullscreen=False, save_formats=FORMATS, workout_dir=None,
                 pace="auto", embedded=False, race_dist=None):
        self.embedded = embedded           # True when started from the menu: quitting returns to it
        self.exit_app = False
        self.running = False
        self.erg = make_erg(erg_kind)
        self.pace_mode = resolve_pace_mode(pace, self.erg)
        self.save_formats = save_formats       # which workout files to write after a row
        self.workout_dir = workout_dir or DEFAULT_DIR
        self.rec = None
        self.saved = []
        pygame.init()
        pygame.display.set_caption("Rowing Race Prototype")
        self.fullscreen = fullscreen
        self.screen = None             # fixed-size drawing canvas (W x H), scaled to the window
        self.apply_display()
        self.clock = pygame.time.Clock()
        font_name = "dejavusans,arial,liberationsans"
        self.f_big = pygame.font.SysFont(font_name, 40, bold=True)
        self.f_mid = pygame.font.SysFont(font_name, 24, bold=True)
        self.f_small = pygame.font.SysFont(font_name, 15)
        self.f_huge = pygame.font.SysFont(font_name, 96, bold=True)
        self.race_dist = race_dist or DEFAULT_RACE
        self.reset()

    def reset(self):
        self.state = "ready"          # ready -> countdown -> racing -> finished
        self.erg.reset()
        self.race_time = 0.0
        self.countdown_end = 0.0
        self.finish_time = None
        self.results = []
        self.boats = [
            PaceBoat(n, s, c, spm, lane, self.race_dist)
            for lane, (n, s, c, spm) in enumerate(PACE_BOATS)
        ]
        self.player_lane = LANES - 1
        self.ghost = Ghost.load(self.race_dist, LANES - 1)   # same lane as the player
        self.ghost_t = 0.0
        self.samples = [[0.0, 0.0]]
        self.last_sample_t = 0.0
        self.new_pb = False
        self.rec = None               # workout recorder for this row
        self.saved = []               # files written when the row ended
        self.finish_gt = None         # world clock at the moment the player finished
        self.finish_phase = 0.0

    # ---- input -----------------------------------------------------------
    def apply_display(self):
        if self.fullscreen:
            pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        else:
            pygame.display.set_mode((W, H), pygame.RESIZABLE)
        if self.screen is None:
            self.screen = pygame.Surface((W, H)).convert()

    def present(self):
        """Scale the canvas to the window (keeping the aspect ratio) and show it."""
        win = pygame.display.get_surface()
        ww, wh = win.get_size()
        if (ww, wh) == (W, H):
            win.blit(self.screen, (0, 0))
        else:
            f = min(ww / W, wh / H)
            size = (max(1, int(W * f)), max(1, int(H * f)))
            if size != (ww, wh):
                win.fill((0, 0, 0))
            win.blit(pygame.transform.smoothscale(self.screen, size),
                     ((ww - size[0]) // 2, (wh - size[1]) // 2))
        pygame.display.flip()

    def save_partial(self):
        """A row abandoned part-way (R or quit) is still saved if it lasted 30 s or more."""
        if self.state == "racing" and self.rec and self.race_time >= 30.0:
            self.rec.finish(self.race_time, min(self.erg.distance, float(self.race_dist)))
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
        elif key == pygame.K_p:                  # cycle the pace figure
            self.pace_mode = PACE_MODES[(PACE_MODES.index(self.pace_mode) + 1) % len(PACE_MODES)]
        elif key in (pygame.K_LEFTBRACKET, pygame.K_RIGHTBRACKET) and hasattr(self.erg, "latency_comp"):
            step = 0.025 if key == pygame.K_RIGHTBRACKET else -0.025      # ] = oars earlier, [ = later
            self.erg.latency_comp = round(max(-0.3, min(0.6, self.erg.latency_comp + step)), 3)
        elif key == pygame.K_r:
            self.save_partial()
            self.reset()
        elif key in RACE_OPTIONS and self.state == "ready":
            self.race_dist = RACE_OPTIONS[key]
            self.reset()
        elif key == pygame.K_SPACE:
            if self.state == "ready":
                self.state = "countdown"
                self.countdown_end = now + 3.0
            elif self.state == "racing":
                self.erg.stroke(now)

    # ---- update ----------------------------------------------------------
    def update(self, dt, now):
        if self.state == "countdown" and now >= self.countdown_end:
            self.state = "racing"
            self.race_time = 0.0
            if self.save_formats:
                self.rec = Recorder(f"2D lane race {self.race_dist} m", self.race_dist)

        if self.state in ("racing", "finished"):
            self.erg.update(dt, now)
            if self.state == "finished":   # coast to a stop after the line
                self.erg.velocity *= math.exp(-COAST_DRAG * dt)
                if self.erg.velocity < 0.05:
                    self.erg.velocity = 0.0
            for b in self.boats:
                b.update(dt)
            self.ghost_t += dt
            if self.ghost:
                self.ghost.update(self.ghost_t)

        if self.state == "racing":
            self.race_time += dt
            if self.rec:
                self.rec.update(self.race_time, self.erg.distance, self.erg)
            if self.race_time - self.last_sample_t >= 0.1:
                self.samples.append([self.race_time, self.erg.distance])
                self.last_sample_t = self.race_time
            if self.erg.distance >= self.race_dist:
                overshoot = self.erg.distance - self.race_dist
                self.finish_time = self.race_time - overshoot / max(self.erg.velocity, 0.5)
                self.state = "finished"
                self.finish_gt = self.ghost_t
                self.finish_phase = self.player_phase(now)
                self.build_results()
                if self.rec:
                    self.rec.finish(self.finish_time, float(self.race_dist))
                    self.saved = save_workout(self.rec, self.save_formats, self.workout_dir)

    def build_results(self):
        rows = [("YOU", self.finish_time)]
        rows += [(b.name, b.finish_time) for b in self.boats]
        if self.ghost:
            rows.append(("Ghost (PB)", self.ghost.finish_time))
        self.results = sorted(rows, key=lambda r: r[1])
        self.save_result()
        self.maybe_save_ghost()

    def maybe_save_ghost(self):
        ft = self.finish_time
        if self.ghost and ft >= self.ghost.finish_time:
            return
        samples = [[round(t, 2), round(d, 2)] for t, d in self.samples
                   if t < ft and d < self.race_dist]
        samples.append([round(ft, 2), float(self.race_dist)])
        data = {
            "distance": self.race_dist,
            "finish_time": round(ft, 2),
            "avg_spm": round(self.erg.stroke_count * 60 / ft, 1),
            "date": datetime.now().isoformat(timespec="seconds"),
            "samples": samples,
        }
        try:
            with open(Ghost.path(self.race_dist), "w") as f:
                json.dump(data, f)
            self.new_pb = True
        except OSError as e:
            print("Could not save ghost:", e)

    def save_result(self):
        new_file = not os.path.exists(RESULTS_CSV)
        try:
            with open(RESULTS_CSV, "a", newline="") as f:
                w = csv.writer(f)
                if new_file:
                    w.writerow(["datetime", "distance_m", "time_s", "avg_pace_per_500_s",
                                "avg_spm", "strokes"])
                t = self.finish_time
                w.writerow([
                    datetime.now().isoformat(timespec="seconds"), self.race_dist,
                    round(t, 1), round(t / self.race_dist * 500, 1),
                    round(self.erg.stroke_count * 60 / t, 1), self.erg.stroke_count,
                ])
        except OSError as e:
            print("Could not save result:", e)

    # ---- drawing ---------------------------------------------------------
    def text(self, font, s, color, pos, anchor="topleft"):
        img = font.render(s, True, color)
        rect = img.get_rect(**{anchor: pos})
        self.screen.blit(img, rect)

    def player_phase(self, now):
        e = self.erg
        if e.last_stroke is None:
            return 1.0
        return min(1.0, (now - e.last_stroke) / max(1.2, min(4.0, e.stroke_period)))

    def draw(self, now):
        s = self.screen
        s.fill(BANK)
        cam = self.erg.distance if self.state != "ready" else 0.0

        def sx(d):
            return PLAYER_SCREEN_X + (d - cam) * PX_PER_M

        # water lanes
        for i in range(LANES):
            pygame.draw.rect(s, WATER_A if i % 2 == 0 else WATER_B,
                             (0, LANE_TOP + i * LANE_H, W, LANE_H))

        left_m = cam - PLAYER_SCREEN_X / PX_PER_M - 2
        right_m = cam + (W - PLAYER_SCREEN_X) / PX_PER_M + 2
        bottom = LANE_TOP + LANES * LANE_H

        # lane lines + buoys (only along the course)
        x0, x1 = sx(0), sx(self.race_dist)
        for i in range(LANES + 1):
            y = LANE_TOP + i * LANE_H
            pygame.draw.line(s, (120, 170, 210), (max(0, x0), y), (min(W, x1), y), 1)
        m = int(math.floor(left_m / 10)) * 10
        while m <= right_m:
            if 0 <= m <= self.race_dist:
                x = int(sx(m))
                col = RED if (m // 10) % 2 == 0 else WHITE
                for i in range(LANES + 1):
                    pygame.draw.circle(s, col, (x, LANE_TOP + i * LANE_H), 3)
            m += 10

        # distance markers every 50 m
        m = int(math.floor(left_m / 50)) * 50
        while m <= right_m:
            if 0 <= m <= self.race_dist:
                x = int(sx(m))
                pygame.draw.line(s, (170, 205, 235), (x, LANE_TOP), (x, bottom), 1)
                self.text(self.f_small, f"{m}m", WHITE, (x, bottom + 6), "midtop")
            m += 50

        # start line and finish line
        if x0 > -10:
            pygame.draw.line(s, WHITE, (x0, LANE_TOP), (x0, bottom), 4)
        if -10 < x1 < W + 10:
            for r, y in enumerate(range(LANE_TOP, bottom, 10)):
                for c in range(2):
                    col = (20, 20, 20) if (r + c) % 2 == 0 else WHITE
                    pygame.draw.rect(s, col, (x1 - 5 + c * 5, y, 5, 10))

        # boats
        for b in self.boats:
            bx = sx(b.distance)
            y = lane_y(b.lane)
            draw_boat(s, bx, y, b.color, 0.0, b.velocity > 0.5, b.oars())
            self.text(self.f_small, b.name, WHITE, (bx - BOAT_LEN - 4, y - 24), "topright")
        py = lane_y(self.player_lane)
        draw_boat(s, sx(self.erg.distance), py, PLAYER_COLOR, 0.0,
                  self.erg.velocity > 0.5, self.player_oars(now))
        self.text(self.f_small, "YOU", WHITE,
                  (sx(self.erg.distance) - BOAT_LEN - 4, py - 24), "topright")
        if self.ghost:                # faded ghost drawn over the player, same lane
            g = self.ghost
            gx, gy = sx(g.distance), lane_y(g.lane)
            self.draw_ghost(gx, gy, g.velocity > 0.5, g.oars(self.ghost_t))
            self.text(self.f_small, "Ghost (PB)", WHITE, (gx - BOAT_LEN - 4, gy + 6), "topright")

        self.draw_hud()
        self.draw_minimap()
        self.draw_overlays()

    def player_oars(self, now):
        if self.state == "finished" and self.finish_gt is not None:
            return rest_oar_angle(self.finish_phase, self.ghost_t - self.finish_gt)
        drive = min(0.5, max(0.2, getattr(self.erg, "duty_cycle", 0.4)))
        return oar_angle(self.player_phase(now), drive)

    def draw_ghost(self, bow_x, y, moving, angle):
        pad_l, pad_r, half_h = 70, 10, 36
        tmp = pygame.Surface((BOAT_LEN + pad_l + pad_r, half_h * 2), pygame.SRCALPHA)
        draw_boat(tmp, BOAT_LEN + pad_l, half_h, GHOST_COLOR, 0.0, moving, angle)
        tmp.set_alpha(GHOST_ALPHA)
        self.screen.blit(tmp, (bow_x - BOAT_LEN - pad_l, y - half_h))

    def draw_hud(self):
        s = self.screen
        pygame.draw.rect(s, HUD_BG, (0, 0, W, 110))
        e = self.erg
        v = e.smooth_velocity
        p = display_pace(e, self.pace_mode, pygame.time.get_ticks() / 1000.0)
        pace = fmt_pace(p) if p else "-:--.-"
        shown_time = self.finish_time if self.finish_time is not None else self.race_time
        dist = min(e.distance, self.race_dist)
        boxes = [
            ("TIME", fmt_time(shown_time)),
            ("METRES", f"{int(dist)}"),
            (f"PACE /500m ({PACE_NAMES[self.pace_mode]})", pace),
            ("RATE spm", f"{e.spm:.0f}" if e.spm else "--"),
            ("WATTS", f"{e.watts:.0f}" if v > 0.3 else "--"),
        ]
        hr = getattr(e, "heartrate", None)
        if hr is not None:                                  # real/simulated erg: show heart rate
            boxes.append(("HEART RATE", f"{hr:.0f}" if hr > 0 else "--"))
        n = len(boxes)
        bw = (W - (n + 1) * 12) // n
        for i, (label, value) in enumerate(boxes):
            x = 12 + i * (bw + 12)
            pygame.draw.rect(s, HUD_BOX, (x, 12, bw, 86), border_radius=8)
            self.text(self.f_small, label, TEXT_DIM, (x + bw // 2, 20), "midtop")
            self.text(self.f_big, value, WHITE, (x + bw // 2, 44), "midtop")
        if hasattr(e, "status_text"):                       # real/simulated erg: connection status
            lead = f"   oar lead {e.latency_comp:+.3f} s  ( [ later  ] earlier )" if hasattr(e, "latency_comp") else ""
            self.text(self.f_small, e.status_text + lead, TEXT_DIM, (12, H - 22))

    def draw_minimap(self):
        s = self.screen
        y = LANE_TOP + LANES * LANE_H + 52
        x0, x1 = 60, W - 60
        pygame.draw.rect(s, (50, 60, 78), (x0, y - 3, x1 - x0, 6), border_radius=3)
        self.text(self.f_small, "0", TEXT_DIM, (x0, y + 10), "midtop")
        self.text(self.f_small, f"{self.race_dist}m", TEXT_DIM, (x1, y + 10), "midtop")

        def mx(d):
            return x0 + (x1 - x0) * min(1.0, max(0.0, d / self.race_dist))

        for b in self.boats:
            pygame.draw.circle(s, b.color, (int(mx(b.distance)), y), 6)
        if self.ghost:
            pygame.draw.circle(s, GHOST_COLOR, (int(mx(self.ghost.distance)), y), 6, 2)
        pygame.draw.circle(s, PLAYER_COLOR, (int(mx(self.erg.distance)), y), 8)
        pygame.draw.circle(s, (20, 20, 20), (int(mx(self.erg.distance)), y), 8, 1)

    def draw_overlays(self):
        s = self.screen
        cx = W // 2
        mid_y = LANE_TOP + LANES * LANE_H // 2
        if self.state == "ready":
            self.panel(cx, mid_y, 520, 180)
            self.text(self.f_mid, f"{self.race_dist} m race", WHITE, (cx, mid_y - 50), "midtop")
            self.text(self.f_small, "Press SPACE to start the countdown", WHITE,
                      (cx, mid_y - 10), "midtop")
            self.text(self.f_small, "1 = 500 m    2 = 1000 m    3 = 2000 m    F = full screen", TEXT_DIM,
                      (cx, mid_y + 18), "midtop")
            self.text(self.f_small, ("Then start rowing on the erg" if hasattr(self.erg, "status_text")
                       else "Then tap SPACE for each stroke"), TEXT_DIM,
                      (cx, mid_y + 40), "midtop")
            if self.ghost:
                gtxt = f"Ghost loaded: personal best {fmt_time(self.ghost.finish_time)}"
            else:
                gtxt = "No ghost yet - finish a race to create one"
            self.text(self.f_small, gtxt, GHOST_COLOR, (cx, mid_y + 66), "midtop")
        elif self.state == "countdown":
            left = self.countdown_end - pygame.time.get_ticks() / 1000.0
            self.text(self.f_huge, str(max(1, math.ceil(left))), WHITE, (cx, mid_y), "center")
        elif self.state == "racing" and self.race_time < 1.0:
            self.text(self.f_huge, "GO!", WHITE, (cx, mid_y), "center")
        elif self.state == "finished":
            title = "Finished!  New personal best!" if self.new_pb else "Finished!"
            title_col = (255, 215, 90) if self.new_pb else WHITE
            if self.ghost_t - self.finish_gt < 3.5:
                # let everyone drift over the line before the results cover the view
                self.text(self.f_mid, title, title_col, (cx, LANE_TOP + 14), "midtop")
                return
            self.panel(cx, mid_y, 440, 290)
            self.text(self.f_mid, title, title_col, (cx, mid_y - 125), "midtop")
            for i, (name, t) in enumerate(self.results):
                col = PLAYER_COLOR if name == "YOU" else WHITE
                y = mid_y - 78 + i * 30
                self.text(self.f_small, f"{i + 1}.  {name}", col, (cx - 190, y))
                self.text(self.f_small, fmt_time(t), col, (cx + 10, y))
                self.text(self.f_small, f"{fmt_pace(t / self.race_dist * 500)} /500m",
                          col, (cx + 190, y), "topright")
            self.text(self.f_small, "Press R to row again", TEXT_DIM,
                      (cx, mid_y + 108), "midtop")
            if self.saved:
                shown = os.path.dirname(self.saved[0]).replace(os.path.expanduser("~"), "~")
                self.text(self.f_small, f"Saved {len(self.saved)} file(s) to {shown}", TEXT_DIM,
                          (cx, mid_y + 126), "midtop")

    def panel(self, cx, cy, w, h):
        panel = pygame.Surface((w, h), pygame.SRCALPHA)
        pygame.draw.rect(panel, (10, 14, 22, 215), (0, 0, w, h), border_radius=12)
        self.screen.blit(panel, (cx - w // 2, cy - h // 2))

    # ---- main loop -------------------------------------------------------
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
            self.update(dt, now)
            self.draw(now)
            self.present()
            self.clock.tick(FPS)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="2D rowing lane race")
    ap.add_argument("--erg", choices=["keyboard", "pm4", "sim"], default="keyboard",
                    help="keyboard = SPACE strokes (default), pm4 = Concept2 over USB, sim = Py3Row simulator")
    ap.add_argument("--save", default="all", metavar="FORMATS",
                    help="workout files to save: all, none, or a list of boatcoach,rowpro,row (default all)")
    ap.add_argument("--workout-dir", default=None, help=f"where to save them (default {DEFAULT_DIR})")
    ap.add_argument("--pace", choices=["auto"] + list(PACE_MODES), default="auto",
                    help="pace figure: pm (monitor's own, PM4), stroke, avg3, instant; auto = pm with a PM4 (P cycles)")
    ap.add_argument("--oar-lead", type=float, default=0.0, metavar="SECONDS",
                    help="PM4 only: move the oar animation earlier by this much (also [ and ] keys)")
    ap.add_argument("--fullscreen", action="store_true", help="start in full screen (F or F11 toggles)")
    try:
        args = ap.parse_args()
        game = Game(args.erg, args.fullscreen, parse_formats(args.save), args.workout_dir, args.pace)
        if hasattr(game.erg, "latency_comp"):
            game.erg.latency_comp = args.oar_lead
        game.run()
    except RuntimeError as e:
        sys.exit(f"Error: {e}")
