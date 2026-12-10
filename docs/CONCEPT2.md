# Concept2 monitor setup and diagnostics

## Current connection implementation

The monitor interface is built around the upstream [Py3Row](https://github.com/droogmic/Py3Row) project, included as a Git submodule. The current application code supports USB communication through Py3Row/libusb and an experimental USB-HID transport implemented in `pm4_hid.py`.

The transport selector is `ROWING_PM_TRANSPORT`:

- `auto` (default): tries the operating-system-specific order;
- `usb`: force the libusb/USB path;
- `hid`: force the HID path (requires `hidapi`).

PM5 **Bluetooth** support is not currently implemented. The HID route described here is USB HID, not Bluetooth. A PM5 Bluetooth implementation would be a separate contribution.

## Install Python hardware dependencies

Activate the project's virtual environment and run:

```bash
python -m pip install -r requirements-erg.txt
```

Make sure the repository was cloned with `--recurse-submodules`, so `Py3Row/pyrow` exists.

## Run diagnostics

Wake the monitor by pressing a button or pulling the handle, connect it by USB, then run:

```bash
python pm4_diag.py
```

To test the software path using Py3Row's simulator:

```bash
python pm4_diag.py --sim
```

Include the complete output when reporting a problem. Remove any device identifiers you do not wish to publish.

## Select a transport

PowerShell:

```powershell
$env:ROWING_PM_TRANSPORT = 'hid'
python rowing.py
```

Linux/macOS:

```bash
export ROWING_PM_TRANSPORT=hid
python rowing.py
```

Replace `hid` with `usb` to force libusb. Close other rowing applications before testing, because they may already have the monitor open.

## Important caveats

- The project maintainer's available monitor is a PM4.
- Py3Row itself describes its documentation as incomplete and warns that the code may not function as advertised. Treat it as an experimental dependency and report reproducible problems.
- The HID transport is experimental. Windows/macOS and PM5 results are particularly valuable.
- Do not replace Windows device drivers as an initial troubleshooting step.
- Linux USB access may require a udev rule; see [Linux installation](LINUX.md).
