#!/usr/bin/env python3
"""
EXPERIMENTAL: talk to a Concept2 PM3/PM4/PM5 as a USB HID device instead of through libusb.

Why: on Windows (and macOS) the monitor normally belongs to the system's HID driver, which
libusb cannot open unless you swap the driver (Zadig). HID access needs no driver change.

How: Py3Row builds each CSAFE frame as raw bytes whose first byte is the HID report ID and
whose length is the report size (21, 63 or 121 bytes). Over libusb those bytes go to the
interrupt endpoint; over HID they are exactly what hid.write() expects, and the reply comes
back the same way. So this module keeps all of Py3Row's command building and decoding and
only replaces the reading and writing.

It exposes find() and PyErg(device) like Py3Row's own pyrow module, so PM4Erg can use it.

    pip install hidapi

Status: written from Py3Row's framing and untested on a real monitor (no PM4 was available
while writing it). If it fails on your machine, run pm4_diag.py and send me the output.
"""

# SPDX-License-Identifier: GPL-3.0-or-later
import datetime
import os
import sys
import time

try:
    import hid                      # pip install hidapi
except ImportError:
    hid = None

HERE = os.path.dirname(os.path.abspath(__file__))
C2_VENDOR_ID = 0x17A4
MIN_FRAME_GAP = 0.050              # seconds between frames, as in Py3Row
transport_name = "hid"
_cls = None


def _load_pyrow():
    for base in (HERE, os.path.join(HERE, "Py3Row")):
        if os.path.isdir(os.path.join(base, "pyrow")) and base not in sys.path:
            sys.path.insert(0, base)
    from pyrow import pyrow
    from pyrow.csafe import csafe_cmd
    return pyrow, csafe_cmd


def find():
    """HID interfaces of Concept2 devices (a list of hidapi info dicts, one per distinct path)."""
    if hid is None:
        raise ImportError("the 'hid' module is missing: pip install hidapi")
    out, seen = [], set()
    for d in hid.enumerate(C2_VENDOR_ID, 0):
        if d["path"] not in seen:
            seen.add(d["path"])
            out.append(d)
    return out


def _make_class():
    pyrow, csafe_cmd = _load_pyrow()

    class HidErg(pyrow.PyErg):
        """Py3Row's PyErg with the USB reads and writes replaced by HID ones."""

        def __init__(self, info):                     # (deliberately not calling PyErg.__init__: no libusb)
            dev = hid.device()
            dev.open_path(info["path"])
            self.erg = dev
            self.info = info
            self._hid_last = datetime.datetime.now()

        def send(self, message):
            delta = (datetime.datetime.now() - self._hid_last).total_seconds()
            if delta < MIN_FRAME_GAP:
                time.sleep(MIN_FRAME_GAP - delta)
            frame = csafe_cmd.write(message)            # [report id, 0xF1 ... 0xF2, padding]
            if not frame:
                raise ValueError("CSAFE message too long to send")
            written = self.erg.write(bytes(frame))
            self._hid_last = datetime.datetime.now()
            if written is None or written < 0:
                raise ConnectionError(f"HID write failed: {self.erg.error()}")
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                data = self.erg.read(128, 200)          # up to 128 bytes, 200 ms at a time
                if not data:
                    continue
                data = list(data)
                if data[0] in (0xF1, 0xF0):            # some systems strip the report id: put it back
                    data.insert(0, frame[0])
                response = csafe_cmd.read(data)
                if response:
                    return response
            raise TimeoutError("the monitor did not answer over HID within 2 s")

        def close(self):
            try:
                self.erg.close()
            except Exception:
                pass

    return HidErg


def PyErg(info):
    """Open a Concept2 HID interface (from find()) and return a Py3Row-style erg object."""
    global _cls
    if _cls is None:
        _cls = _make_class()
    return _cls(info)
