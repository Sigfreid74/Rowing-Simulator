#!/usr/bin/env python3
"""
PM4Erg: a Concept2 PM3/PM4/PM5 (USB, via Py3Row) that looks exactly like KeyboardErg
to the games, so the rest of the game code doesn't change.

Setup (Lubuntu)
  1. sudo apt install python3-usb python3-numpy      (numpy is only needed for --erg sim)
     or: pip install pyusb numpy
  2. Get Py3Row:  git clone https://github.com/droogmic/Py3Row
     and copy its "pyrow" folder next to these scripts (or leave the "Py3Row" folder here).
  3. USB permission (otherwise you get "Access denied"): create
       /etc/udev/rules.d/99-concept2.rules   containing one line:
       SUBSYSTEMS=="usb", ATTRS{idVendor}=="17a4", MODE="0666"
     then:  sudo udevadm control --reload-rules && sudo udevadm trigger
     and unplug/replug the erg.

Setup (Windows, experimental)
  pip install pyusb numpy hidapi libusb-package
  and the 'pyrow' folder next to the scripts. Windows normally owns the monitor through its HID driver, so
  the games try the HID route first (pm4_hid.py, no driver swap). Run pm4_diag.py to see which route reaches
  your monitor. To force a route: set the environment variable ROWING_PM_TRANSPORT to usb or hid.

Use
  python3 rowing_video.py --erg pm4      # the real erg
  python3 rowing_video.py --erg sim      # Py3Row's fake erg, no hardware needed
  python3 rowing_race.py  --erg pm4

On the PM4 just start rowing ("Just Row"). The game only counts distance from the moment
the countdown ends (GO), so strokes before that don't count.

How it works
  * A background thread polls the monitor ~10 times a second (USB reads can be slow, so
    they never run in the game loop).
  * The PM reports distance in 0.1 m steps. The game wants smooth motion, so speed is
    estimated over a ~1.5 s window and the distance shown glides between readings.
  * Distance restarting from 0 (a new piece on the PM) is detected and just carried on.
  * If the erg is unplugged mid-row the boat coasts to a stop; it reconnects on its own.

Notes / honest caveats (written without a real PM4 to hand):
  * Heart rate comes from the PM4's own receiver, so it only shows a number if the erg is
    picking up a compatible belt (0 / "--" otherwise).
  * Catch times are estimated as the midpoint between the last two readings (the state flipped
    in between), with readings stamped mid-exchange. Any remaining lag can be tuned out with
    `latency_comp` (the [ and ] keys in the 2D game, or --oar-lead).
  * Strokes are detected from the PM4's own stroke state (drive / dwell / recovery), so the
    catch time, drive time and duty cycle are real, to within the polling interval (~0.2 s).
    If a monitor can't report the stroke state, strokes are counted from the stroke rate.
  * Drag factor is read every few seconds. Force curves are cut out stroke by stroke (see
    force_curve.py): `forceplot_last` is the latest drive, `forceplot_history` the last few,
    `forceplot_serial` counts completed curves (raw monitor units, probably pounds).
  * `stroke_log` keeps each stroke's drive and recovery time (for the recovery:drive ratio).
  * Py3Row is old and "may not function as advertised"; the first real-hardware run may
    need small fixes. Send me the error text if so.
"""

# SPDX-License-Identifier: GPL-3.0-or-later
import atexit
import os
import sys
import threading
import time
import warnings
from collections import deque

from force_curve import split_stroke

# Py3Row prints "DEBUG: usb error whilst setting configuration, Resource busy" on Linux; its
# own code comments say the rest still works, so don't alarm the user with it.
warnings.filterwarnings("ignore", message="DEBUG: usb")

HERE = os.path.dirname(os.path.abspath(__file__))
STATUS_NAMES = ["Error", "Ready", "Idle", "Have ID", "N/A", "In Use",
                "Pause", "Finished", "Manual", "Offline"]


def enable_libusb_package():
    """Windows: pyusb does not find the libusb DLL that the 'libusb-package' wheel ships, so hand it over.
    Returns True when a libusb backend is now available."""
    try:
        import libusb_package
        import usb.backend.libusb1
        import usb.core
    except ImportError:
        return False
    if getattr(usb.core.find, "_rowing_patched", False):
        return True
    backend = usb.backend.libusb1.get_backend(find_library=libusb_package.find_library)
    if backend is None:
        return False
    original = usb.core.find

    def find(*args, **kwargs):
        kwargs.setdefault("backend", backend)
        return original(*args, **kwargs)

    find._rowing_patched = True
    usb.core.find = find
    return True


class _AutoBackend:
    """Tries the libusb route and the HID route and uses whichever finds the monitor.
    Windows and macOS try HID first (no driver swap needed); Linux tries libusb first."""

    def __init__(self, usb_backend, hid_backend):
        self.mods = [("usb", usb_backend), ("hid", hid_backend)]
        if sys.platform in ("win32", "darwin"):
            self.mods.reverse()
        self.active = None
        self.last_error = ""

    @property
    def transport_name(self):
        return self.active[0] if self.active else ""

    def find(self):
        for name, mod in self.mods:
            if mod is None:
                continue
            try:
                devs = list(mod.find())
            except Exception as e:                # e.g. no libusb backend: try the other route
                self.last_error = f"{name}: {type(e).__name__}: {e}"
                continue
            if devs:
                self.active = (name, mod)
                return devs
        return []

    def PyErg(self, device):
        return self.active[1].PyErg(device)


def load_backend(simulate=False, transport=None):
    """Py3Row's simulator, or the real monitor over libusb and/or HID.
    transport: 'auto' (default), 'usb' or 'hid' (the ROWING_PM_TRANSPORT environment variable also works)."""
    for base in (HERE, os.path.join(HERE, "Py3Row")):
        if os.path.isdir(os.path.join(base, "pyrow")) and base not in sys.path:
            sys.path.insert(0, base)
    try:
        if simulate:
            from pyrow import simpyrow as backend
            return backend
        from pyrow import pyrow as usb_backend
    except ImportError as e:
        raise RuntimeError(
            f"could not import Py3Row ({e}). Copy the 'pyrow' folder from "
            "https://github.com/droogmic/Py3Row next to the scripts and install pyusb "
            "(and numpy for --erg sim). See the notes at the top of pm4_erg.py.") from e
    transport = (transport or os.environ.get("ROWING_PM_TRANSPORT", "auto")).lower()
    enable_libusb_package()
    hid_backend = None
    if transport in ("auto", "hid"):
        try:
            import pm4_hid
            if pm4_hid.hid is not None:
                hid_backend = pm4_hid
        except ImportError:
            pass
    if transport == "usb":
        return usb_backend
    if transport == "hid":
        if hid_backend is None:
            raise RuntimeError("the HID route needs the hidapi package: pip install hidapi")
        return hid_backend
    return _AutoBackend(usb_backend, hid_backend)


class PM4Erg:
    is_real = True        # a real (or simulated) monitor: the games then default to its own pace figure
    WINDOW = 1.5          # seconds of distance history used for the speed estimate
    MIN_SPAN = 0.4        # need at least this much history before trusting it
    MAX_CATCHUP = 12.0    # m/s: shown distance never glides faster than this (e.g. after a USB gap)

    def __init__(self, simulate=False, poll_hz=10.0, backend=None):
        self.backend = backend or load_backend(simulate)
        self.simulate = simulate
        self.period = 1.0 / poll_hz
        self.status_text = "PM4: searching..."
        self._lock = threading.Lock()
        self._samples = deque(maxlen=300)
        self._stop = threading.Event()
        self._power = 0.0
        self._spm_raw = 0.0
        self._hr_raw = 0.0
        self._drag_raw = 0
        self.latency_comp = 0.0       # extra seconds to move catches earlier (tune with [ ] in the 2D game)
        self._use_force = True        # ask for the stroke state / force curve with each reading
        self._force_ok = False
        self._have_ss = False         # True once real stroke-state changes have been seen
        self.reset()
        self._thread = threading.Thread(target=self._poll_loop, name="pm4-poll", daemon=True)
        self._thread.start()
        atexit.register(self.close)

    # ---- the interface the games use (same names as KeyboardErg) ------------
    def reset(self):
        self.distance = 0.0
        self.velocity = 0.0
        self.smooth_velocity = 0.0
        self.spm = 0.0
        self.heartrate = 0.0          # bpm; 0 = no signal (no belt / not picked up)
        self.stroke_count = 0
        self.last_stroke = None
        self.stroke_times = deque(maxlen=5)
        self._stroke_accum = 0.0
        self.strokestate = None       # 0 wait, 1 idle/accelerating, 2 DRIVE, 3 dwell, 4 recovery
        self.dragfactor = 0
        self.forceplot_last = []
        self.forceplot_history = deque(maxlen=6)
        self.forceplot_serial = 0
        self.stroke_log = deque(maxlen=40)     # per stroke: period, drive and recovery times (s)
        self.stroke_log_serial = 0
        self.marks = deque(maxlen=4)           # (time, metres rowed) at each catch, for stroke-average pace
        self._drive_end_t = None
        self._prev_ss = None
        self._prev_t = None
        self._catch_t = None
        self._drive = None
        self._period = None
        self._curve = []
        self._events = []
        # measurement state (None = take the next reading as the new zero point)
        self._raw_last = None
        self._meas_total = 0.0
        self._meas_t = None
        self._shown = 0.0
        self._win = deque()

    def stroke(self, now):
        """Keyboard strokes are ignored: the real erg is the input."""

    @property
    def watts(self):
        return self._power if self.spm > 0 else 0.0

    @property
    def pm_pace(self):
        """The monitor's own pace figure: from the last stroke's power, as on its display."""
        return 500.0 * (2.8 / self._power) ** (1.0 / 3.0) if self._power > 0 and self.spm > 0 else None

    @property
    def stroke_period(self):
        if self._period and 1.0 <= self._period <= 8.0:      # measured between catches
            return self._period
        return 60.0 / self.spm if self.spm > 0 else 2.5

    @property
    def drive_time(self):
        return self._drive or 0.0

    @property
    def duty_cycle(self):
        """Drive time as a fraction of the stroke (RowPro default 0.33 until measured)."""
        if self._drive and self._period and 0 < self._drive < self._period:
            return self._drive / self._period
        return 0.33

    def update(self, dt, now):
        with self._lock:
            samples = list(self._samples)
            self._samples.clear()
        if self._raw_last is None and samples:
            samples = samples[-1:]            # ignore anything rowed before the countdown ended
        for s in samples:
            self._ingest(s)

        mono = time.monotonic()
        age = (mono - self._meas_t) if self._meas_t is not None else 99.0

        # speed from the recent distance history
        if age >= 1.0:
            self.velocity = 0.0               # no fresh data (stopped / unplugged)
        elif len(self._win) >= 2:
            (t0, d0), (t1, d1) = self._win[0], self._win[-1]
            if t1 - t0 >= self.MIN_SPAN:
                self.velocity = max(0.0, (d1 - d0) / (t1 - t0))

        # glide the shown distance toward the (extrapolated) measured distance; never backwards
        if self._meas_t is not None:
            target = self._meas_total + self.velocity * min(age, 0.3)
            glide = (target - self._shown) * min(1.0, dt * 6.0)
            new_shown = self._shown + max(0.0, min(glide, self.MAX_CATCHUP * dt))
            self.distance += new_shown - self._shown
            self._shown = new_shown

        self.smooth_velocity += (self.velocity - self.smooth_velocity) * min(1.0, dt * 2.0)

        self.spm = self._spm_raw if age < 1.5 else 0.0
        self.heartrate = self._hr_raw if age < 3.0 else 0.0
        self.dragfactor = self._drag_raw

        # real strokes: each catch (drive begins) seen in the monitor's stroke state
        for te in self._events:
            self.stroke_count += 1
            self.last_stroke = now - (mono - te) - self.latency_comp
            self.stroke_times.append(self.last_stroke)
        self._events.clear()
        # fallback for a monitor with no usable stroke state: integrate the stroke rate
        if not self._have_ss and self.spm > 0:
            self._stroke_accum += self.spm * dt / 60.0
            if int(self._stroke_accum) > self.stroke_count:
                self.stroke_count = int(self._stroke_accum)
                self.last_stroke = now
                self.stroke_times.append(now)

    def close(self):
        self._stop.set()

    # ---- internals ------------------------------------------------------------
    def _ingest(self, s):
        t, dist, power, spm, status, hr, ss, fp = s
        prev_total = self._meas_total
        self._power, self._spm_raw = power, spm
        self._hr_raw = hr if 30 <= hr <= 250 else 0.0      # 0 / 255 etc. mean "no heart-rate signal"
        if self._raw_last is None:            # first reading after reset: becomes the zero point
            self._raw_last, self._meas_total, self._shown = dist, 0.0, 0.0
            self._win.clear()
        else:
            delta = dist - self._raw_last
            if delta < -0.5:                  # the PM restarted its piece: counts again from ~0
                delta = dist
            elif delta < 0.0:
                delta = 0.0                   # tiny jitter
            self._meas_total += delta
            self._raw_last = dist
        if self._meas_t is not None and t - self._meas_t > 1.0:
            self._win.clear()                 # data gap (USB hiccup): don't let it distort the speed
        if ss is not None:                    # stroke phase: 2 = drive
            self.strokestate = ss
            if self._prev_ss is not None:
                if ss == 2 and self._prev_ss != 2:                  # catch
                    self._have_ss = True
                    # the state flipped somewhere between the previous reading and this one
                    tc = (self._prev_t + t) / 2.0 if self._prev_t is not None else t
                    span = (t - self._prev_t) if self._prev_t is not None else 0.0
                    frac = (tc - self._prev_t) / span if span > 0 else 1.0
                    self.marks.append((tc, prev_total + frac * (self._meas_total - prev_total)))
                    if (self._catch_t is not None and self._drive_end_t is not None
                            and self._drive_end_t > self._catch_t and 0.5 < tc - self._catch_t < 10.0):
                        drive_raw = self._drive_end_t - self._catch_t     # the stroke that just ended
                        rec_raw = (tc - self._catch_t) - drive_raw
                        if drive_raw > 0.15 and rec_raw > 0.2:
                            self.stroke_log.append({"t": self._catch_t, "period": tc - self._catch_t,
                                                    "drive": drive_raw, "recovery": rec_raw})
                            self.stroke_log_serial += 1
                    if self._catch_t is not None and 0.5 < tc - self._catch_t < 10.0:
                        p_new = tc - self._catch_t                  # smoothed: readings are ~0.2 s apart
                        self._period = p_new if self._period is None else 0.6 * self._period + 0.4 * p_new
                    self._catch_t = tc
                    self._events.append(tc)
                    curve, rest = split_stroke(self._curve)    # samples after the drive belong to this stroke
                    if curve:
                        self.forceplot_last = curve
                        self.forceplot_history.append(curve)
                        self.forceplot_serial += 1
                    self._curve = rest
                elif self._prev_ss == 2 and ss != 2 and self._catch_t is not None:
                    tf = (self._prev_t + t) / 2.0 if self._prev_t is not None else t
                    self._drive_end_t = tf
                    d_new = tf - self._catch_t                      # end of the drive (smoothed too)
                    self._drive = d_new if self._drive is None else 0.6 * self._drive + 0.4 * d_new
            self._prev_ss = ss
        self._prev_t = t
        if fp and self._catch_t is not None and len(self._curve) < 400:
            self._curve.extend(fp)
        self._meas_t = t
        self._win.append((t, self._meas_total))
        while self._win and t - self._win[0][0] > self.WINDOW:
            self._win.popleft()

    def _set_status(self, text):
        self.status_text = text

    @staticmethod
    def _explain(e):
        msg = str(e)
        if "Access denied" in msg or getattr(e, "errno", None) == 13:
            return "PM4: USB permission denied - add the udev rule (see pm4_erg.py)"
        if "backend" in msg.lower():
            return "PM4: no USB backend - install libusb / pyusb"
        if "not found" in msg.lower():
            return "PM4: no erg found - plug it in and switch it on"
        return f"PM4: {type(e).__name__}: {msg}"[:90]

    def _poll_loop(self):
        erg = None
        last_drag = 0.0
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                if erg is None:
                    devices = list(self.backend.find())
                    if not devices:
                        self._set_status("PM4: no erg found - plug it in and switch it on")
                        self._stop.wait(1.5)
                        continue
                    erg = self.backend.PyErg(devices[0])
                t_req = time.monotonic()
                try:
                    m = erg.get_monitor(forceplot=self._use_force)
                except Exception:
                    if self._use_force and not self._force_ok:
                        self._use_force = False     # this monitor can't do the stroke-state call
                        continue
                    raise
                self._force_ok = self._force_ok or self._use_force
                ss = m.get("strokestate")
                with self._lock:
                    self._samples.append(((t_req + time.monotonic()) / 2.0, float(m["distance"]),
                                          float(m["power"]), float(m["spm"]), int(m["status"]),
                                          float(m.get("heartrate", 0) or 0),
                                          int(ss) if ss is not None else None,
                                          list(m.get("forceplot") or [])))
                if hasattr(erg, "send") and time.monotonic() - last_drag > 3.0:
                    last_drag = time.monotonic()
                    try:
                        v = erg.send(["CSAFE_PM_GET_DRAGFACTOR"])["CSAFE_PM_GET_DRAGFACTOR"][0]
                        if v > 0:
                            self._drag_raw = int(v)
                    except Exception:
                        pass                        # drag factor is optional
                st = int(m["status"])
                # status 9 ("Offline") is what a PM4 reports while it is being used on its own
                name = ("connected" if st == 9
                        else STATUS_NAMES[st] if 0 <= st < len(STATUS_NAMES) else str(st))
                via = getattr(self.backend, "transport_name", "")
                tag = " (simulated)" if self.simulate else (f" ({via})" if via else "")
                self._set_status(f"PM4{tag}: " + name)
            except Exception as e:                     # unplugged, permission, busy ...
                erg = None
                self._set_status(self._explain(e))
                self._stop.wait(1.5)
                continue
            self._stop.wait(max(0.0, self.period - (time.monotonic() - t0)))
