#!/usr/bin/env python3
"""
PM4 connection check. Run this with the erg plugged in AND switched on
(pull the handle or press a button so the monitor is awake):

    python3 pm4_diag.py          # real erg
    python3 pm4_diag.py --sim    # Py3Row's simulator (checks the script and libraries only)

On Windows also run:  pip install hidapi libusb-package   first. The script then tries two routes to
the monitor: libusb (steps 1-7) and HID (steps 2b and 8, experimental). Send me the whole output: it
shows which route can reach your PM4 there.

It tests each step in turn and tells you where it stops. Paste the whole output back if
you need help. If it works with `sudo python3 pm4_diag.py` but not without sudo, the
problem is the USB permission rule (step 4).
"""

# SPDX-License-Identifier: GPL-3.0-or-later
import glob
import os
import platform
import sys
import traceback
import warnings

warnings.filterwarnings("ignore", message="DEBUG: usb")   # "Resource busy" at set_configuration is normal on Linux

HERE = os.path.dirname(os.path.abspath(__file__))
C2_VENDOR = 0x17A4
SIM = "--sim" in sys.argv
problems = []
usb_worked = False


def step(n, title):
    print(f"\n[{n}] {title}")


def ok(msg):
    print(f"    OK   {msg}")


def bad(msg, hint=None):
    print(f"    FAIL {msg}")
    problems.append(msg)
    if hint:
        for line in hint.strip().splitlines():
            print(f"         -> {line.strip()}")


step(0, "System")
print(f"    {platform.platform()}  |  Python {sys.version.split()[0]}")
if sys.platform == "win32":
    print("    Note: Windows first tries the USB-HID route, which should not require a driver swap.\n"
          "    Do not use Zadig or replace the normal HID driver unless troubleshooting proves it is\n"
          "    necessary. Share this diagnostic output before changing drivers.")

# ---- 1. pyusb ---------------------------------------------------------------
step(1, "pyusb installed and a libusb backend available")
usb = None
try:
    import usb.backend.libusb1
    import usb.core
    import usb.util
    usb_mod = usb
    ok(f"pyusb {getattr(sys.modules['usb'], '__version__', '?')}")
    backend = usb.backend.libusb1.get_backend()
    if backend is None:
        try:
            from pm4_erg import enable_libusb_package
            if enable_libusb_package():
                ok("libusb found through the libusb-package wheel (handed to pyusb for this run)")
                backend = True
        except Exception:
            pass
    if backend is None:
        bad("pyusb found no libusb backend",
            "Linux:  sudo apt install libusb-1.0-0\nWindows: pip install libusb-package")
    elif backend is not True:
        ok("libusb backend found")
    usb = sys.modules["usb"]
except ImportError as e:
    bad(f"cannot import pyusb ({e})", "sudo apt install python3-usb   (or: pip install pyusb)")

# ---- 2. what USB devices does the computer see? ------------------------------
step(2, "USB devices (looking for Concept2 = vendor 0x17a4)")
c2_devices = []
if usb is None:
    print("    (skipped: pyusb missing)")
else:
    try:
        seen = list(usb.core.find(find_all=True))
        print(f"    {len(seen)} USB devices visible")
        for d in seen:
            if d.idVendor == C2_VENDOR:
                c2_devices.append(d)
                ok(f"Concept2 device: vendor 0x{d.idVendor:04x} product 0x{d.idProduct:04x}")
        if not c2_devices and not SIM:
            bad("no Concept2 device (vendor 0x17a4) visible",
                "Is the PM4 switched on? Pull the handle / press a button, then run again.\n"
                "Try another USB port or cable (some cables are charge-only).\n"
                "Compare with the terminal command:  lsusb | grep -i 17a4")
    except Exception as e:
        bad(f"USB scan failed: {type(e).__name__}: {e}")

# ---- 2b. the HID view of the same device (relevant on Windows / macOS) -----------------------
step("2b", "HID view of Concept2 devices (exploring Windows/macOS: no driver swap needed for HID)")
try:
    import hid
    seen_hid = [d for d in hid.enumerate(C2_VENDOR, 0)]
    if seen_hid:
        for d in seen_hid:
            ok(f"HID: product 0x{d['product_id']:04x} '{d.get('product_string')}' "
               f"interface {d.get('interface_number')} usage page 0x{d.get('usage_page', 0):04x} "
               f"usage 0x{d.get('usage', 0):04x}")
    else:
        print("    (the 'hid' module works but sees no Concept2 device: wake the monitor / check the cable)")
except ImportError:
    print("    (python 'hid' module not installed; only needed to explore Windows/macOS:  pip install hidapi)")
except Exception as e:
    print(f"    (HID scan failed: {type(e).__name__}: {e})")

# ---- 3. Py3Row import ----------------------------------------------------------
step(3, "Py3Row (the 'pyrow' folder) importable")
backend_mod = None
for base in (HERE, os.path.join(HERE, "Py3Row")):
    if os.path.isdir(os.path.join(base, "pyrow")) and base not in sys.path:
        sys.path.insert(0, base)
try:
    if SIM:
        from pyrow import simpyrow as backend_mod
    else:
        from pyrow import pyrow as backend_mod
    ok(f"imported from {os.path.dirname(os.path.abspath(backend_mod.__file__))}")
except Exception as e:
    if getattr(e, "name", "") == "usb":
        bad("Py3Row needs pyusb, which is not installed",
            "sudo apt install python3-usb   (or: pip install pyusb)   (the simulator also needs numpy)")
    elif getattr(e, "name", "") == "numpy":
        bad("the simulator needs numpy", "sudo apt install python3-numpy   (or: pip install numpy)")
    else:
        bad(f"cannot import Py3Row: {type(e).__name__}: {e}",
            "Copy the 'pyrow' folder from https://github.com/droogmic/Py3Row next to this script.")
        traceback.print_exc(limit=2)

# ---- 4. permissions ------------------------------------------------------------
step(4, "USB permission rule (Linux)")
if sys.platform.startswith("linux"):
    rules = [f for f in glob.glob("/etc/udev/rules.d/*") if os.path.isfile(f)
             and "17a4" in open(f, errors="ignore").read().lower()]
    if rules:
        ok(f"a udev rule mentions 17a4: {', '.join(rules)}")
    else:
        print("    (no udev rule for 17a4 found; this only matters if step 6 says 'Access denied')")
        print('         -> to add it:  echo \'SUBSYSTEMS=="usb", ATTRS{idVendor}=="17a4", MODE="0666"\' | '
              "sudo tee /etc/udev/rules.d/99-concept2.rules")
        print("         -> then:  sudo udevadm control --reload-rules && sudo udevadm trigger   (and replug the erg)")
    print(f"    running as {'root' if os.geteuid() == 0 else 'a normal user'}")
else:
    print("    (skipped: not Linux)")

# ---- 5. Py3Row's own find() ------------------------------------------------------
step(5, "Py3Row find()")
ergs = []
if backend_mod is None:
    print("    (skipped: Py3Row not imported)")
else:
    try:
        ergs = list(backend_mod.find())
        if ergs:
            ok(f"{len(ergs)} erg(s) found")
        else:
            bad("Py3Row find() returned nothing",
                "Same causes as step 2: monitor asleep, cable, or USB port.")
    except Exception as e:
        bad(f"find() raised {type(e).__name__}: {e}")
        traceback.print_exc(limit=2)

# ---- 6. open the erg -----------------------------------------------------------
step(6, "Open the erg (claim the USB interface)")
erg = None
if not ergs:
    print("    (skipped: no erg found)")
else:
    try:
        erg = backend_mod.PyErg(ergs[0])
        ok("connected")
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        hint = None
        low = msg.lower()
        if "access denied" in low or "permission" in low or getattr(e, "errno", None) == 13:
            hint = ("USB permission problem: add the udev rule from step 4, unplug/replug the erg,\n"
                    "or test quickly with:  sudo python3 pm4_diag.py")
        elif "busy" in low:
            hint = "Another program (or the kernel's HID driver) has the erg. Close other rowing software and replug."
        elif "entity not found" in low or "no such device" in low:
            hint = "The erg went away while connecting: wake the monitor and try again."
        bad(f"could not open the erg: {msg}", hint)
        traceback.print_exc(limit=3)

# ---- 7. read data --------------------------------------------------------------
step(7, "Read the monitor 5 times (move the handle / row a few strokes while this runs)")
if erg is None:
    print("    (skipped: erg not opened)")
else:
    import time
    for i in range(5):
        try:
            m = erg.get_monitor()
            print(f"    {i + 1}: time={m.get('time')}  distance={m.get('distance')}  spm={m.get('spm')}  "
                  f"power={m.get('power')}  pace={m.get('pace')}  heartrate={m.get('heartrate')}  "
                  f"status={m.get('status')}")
        except Exception as e:
            bad(f"get_monitor failed: {type(e).__name__}: {e}")
            traceback.print_exc(limit=3)
            break
        time.sleep(0.7)
    else:
        ok("data is coming through")
        usb_worked = True
        print("    (status: 1 Ready, 2 Idle, 5 In Use, 7 Finished; heartrate 0 = no belt picked up)")

# ---- 8. the HID route (experimental; Windows / macOS) -------------------------------
hid_worked = False
if not usb_worked or "--hid" in sys.argv:
    step(8, "HID route: find, open and read the monitor (experimental; for Windows/macOS)")
    try:
        import pm4_hid
    except ImportError as e:
        pm4_hid = None
        print(f"    (pm4_hid.py not found next to this script: {e})")
    if pm4_hid is not None and pm4_hid.hid is None:
        print("    (the 'hid' module is missing:  pip install hidapi   then run this again)")
    elif pm4_hid is not None:
        try:
            infos = pm4_hid.find()
        except Exception as e:
            infos = []
            bad(f"HID scan failed: {type(e).__name__}: {e}")
        if not infos:
            bad("no Concept2 HID device found", "Wake the monitor (pull the handle), try another port or cable.")
        for d in infos:
            ok(f"HID interface: product 0x{d['product_id']:04x} '{d.get('product_string')}' "
               f"usage page 0x{d.get('usage_page', 0):04x}  path {d['path']!r}")
        herg = None
        if infos:
            try:
                herg = pm4_hid.PyErg(infos[0])
                ok("opened over HID")
            except Exception as e:
                bad(f"could not open the HID device: {type(e).__name__}: {e}",
                    "Close other programs that may be using the monitor (RowPro, ErgData, ...) and try again.")
                traceback.print_exc(limit=3)
        if herg is not None:
            import time
            good = 0
            for i in range(5):
                try:
                    m = herg.get_monitor()
                    good += 1
                    print(f"    {i + 1}: time={m.get('time')}  distance={m.get('distance')}  spm={m.get('spm')}  "
                          f"power={m.get('power')}  pace={m.get('pace')}  heartrate={m.get('heartrate')}  "
                          f"status={m.get('status')}")
                except Exception as e:
                    bad(f"get_monitor over HID failed: {type(e).__name__}: {e}")
                    traceback.print_exc(limit=3)
                    break
                time.sleep(0.7)
            if good == 5:
                try:
                    m = herg.get_monitor(forceplot=True)
                    print(f"    with stroke state: strokestate={m.get('strokestate')}  "
                          f"force samples={len(m.get('forceplot') or [])}")
                except Exception as e:
                    print(f"    (stroke state / force curve call failed: {type(e).__name__}: {e})")
                hid_worked = True
                ok("data is coming through over HID")
            herg.close()

print("\n" + "=" * 60)
if usb_worked:
    print("RESULT: the libusb route works. Try:  python3 rowing_video.py --erg pm4")
elif hid_worked:
    print("RESULT: the HID route works. The games pick it automatically on Windows/macOS;\n"
          "        to force it anywhere:  set ROWING_PM_TRANSPORT=hid   (PowerShell: $env:ROWING_PM_TRANSPORT='hid')\n"
          "        then:  python rowing.py   and choose the PM4 erg.")
elif problems:
    print("RESULT: no route reached the monitor. Paste this whole output back and I will work from it.")
else:
    print("RESULT: everything worked. Try:  python3 rowing_video.py --erg pm4")
