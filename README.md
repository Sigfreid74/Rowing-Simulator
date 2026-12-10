# Rowing Simulator

A Python rowing simulator built around real-world rowing footage, GPS/GPX courses and a **Concept2 indoor rowing machine**. It also includes a keyboard-driven mode, retained as a no-hardware fallback and a useful development/testing tool.

The project currently has two experiences:

- **Video rowing** – your rowing effort drives progress through real rowing footage, synchronised to a GPX track. It includes course mapping, rowing telemetry, force-curve/rhythm displays and workout export.
- **2D lane race** – race against pace boats and a personal-best ghost. A Concept2 monitor can drive the boat, or use the keyboard mode without an erg.

> **Development status:** this repository is an initial community release. The maintainer has a Concept2 PM4 and Windows and Linux computers available for testing. The exact combinations still need to be recorded as they are verified; macOS and other monitor models need community testing. PM5 Bluetooth connectivity is not implemented; please see [CONTRIBUTING.md](CONTRIBUTING.md) if you would like to help.

## Screenshots

Screenshots will be added after the repository's first public review.

## Quick start

### 1. Install Python

Use Python 3.10 or newer. Install it from [python.org](https://www.python.org/downloads/). On Windows, select **Add Python to PATH** during setup.

### 2. Get the source, including Py3Row

The Concept2 communication code uses [Py3Row](https://github.com/droogmic/Py3Row) as a Git submodule. Clone this project with its submodule:

```bash
git clone --recurse-submodules YOUR-ROWING-SIMULATOR-REPOSITORY-URL
cd Rowing-Simulator
```

If you already cloned without submodules:

```bash
git submodule update --init --recursive
```

The submodule approach is intentional: Py3Row's own README warns that the project may not function as advertised, says its documentation is incomplete, and describes importing its `pyrow` source directory (while presenting pip installation as an experimental option). The application already looks for that directory in `./Py3Row/pyrow`, so keeping the upstream source as a submodule is the most transparent and maintainable starting point.

### 3. Create a virtual environment and install the core packages

**Windows PowerShell**

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

**Linux / macOS Terminal**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### 4. Start the application

```bash
python rowing.py
```

The menu can also launch the keyboard-driven race mode without a Concept2. To use a real monitor, install the additional hardware dependencies and follow the OS-specific instructions below.

## Concept2 connection

The application currently communicates with Concept2 monitors using Py3Row's CSAFE implementation over USB, with an experimental USB-HID transport path. The application tries transports automatically; the order differs by operating system.

Install the additional Python packages:

```bash
python -m pip install -r requirements-erg.txt
```

On Windows, also install its libusb backend package:

```powershell
python -m pip install -r requirements-windows-erg.txt
```

For Py3Row simulation (`--erg sim` or `python pm4_diag.py --sim`), install the optional NumPy package:

```bash
python -m pip install -r requirements-sim.txt
```

Py3Row itself is provided by the `Py3Row` submodule (see above), not by `requirements-erg.txt`.

Before connecting from the simulator, run the diagnostic tool with the monitor awake:

```bash
python pm4_diag.py
```

To check Py3Row's simulated monitor without connecting hardware:

```bash
python pm4_diag.py --sim
```

See [Concept2 setup](docs/CONCEPT2.md) for USB permissions, transport selection and diagnostic information.

### Current hardware/platform test status

| Platform | PM4 | PM5 USB | PM5 Bluetooth |
|---|---|---|---|
| Windows | Maintainer test setup available; results to be confirmed | Needs testing | Not implemented; contributions welcome |
| Linux | Maintainer test setup available; results to be confirmed | Needs testing | Not implemented; contributions welcome |
| macOS | Needs community testing | Needs community testing | Not implemented; contributions welcome |

This is a record of testing, not a claim that every listed connection works. Please report your exact monitor model, operating system/version, connection type and diagnostic output.

## Sample course: Loch Ard

The repository includes a sample GPX track at [`courses/Loch_Ard/Loch_Ard.gpx`](courses/Loch_Ard/Loch_Ard.gpx). It contains 3,458 track points with elevation and timestamps (approximately 57 minutes of recorded track time).

The associated demonstration footage is on YouTube: [Loch Ard rowing video](https://www.youtube.com/watch?v=2VUnH_-vQYg&t=4s). The video file is **not** included in this repository. The project maintainer has permission to use the video during development only and will seek the creator's explicit permission before any public redistribution. The simulator requires a locally accessible video file; do not download or redistribute the creator's footage unless you have permission from the rights holder.

For your own courses, place a video file and its matching GPX track together in a folder. The course browser can also be used to select files elsewhere. The GPX track should ideally contain timestamps that correspond to the video recording.

## Operating-system instructions

- [Windows](docs/WINDOWS.md)
- [Linux](docs/LINUX.md)
- [macOS](docs/MACOS.md) – community testing needed
- [Concept2 connection](docs/CONCEPT2.md)

## Troubleshooting

1. Activate the project's virtual environment before running commands.
2. Confirm the Concept2 monitor is awake (pull the handle or press a monitor button).
3. Run `python pm4_diag.py` and include its complete output in a bug report.
4. On Linux, check USB permissions before trying to run the application with `sudo`.
5. On Windows, do not change the Concept2 USB driver with Zadig unless you understand how to restore the original driver. Try the HID route first and share the diagnostic output.

## Contributing

Contributions are very welcome, especially:

- PM5 USB and Bluetooth investigation/testing;
- macOS installation and hardware testing;
- Linux distribution testing;
- bug reports, documentation and usability improvements.

Please read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

## Licence

The original Rowing Simulator code in this repository is licensed under **GNU GPL version 3 or (at your option) any later version**. See [LICENSE](LICENSE).

Py3Row is a separate third-party project included as a Git submodule and retains its own BSD-2-Clause licence. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Third-party libraries retain their own licences. The sample GPX and linked video may have separate rights/permissions; see the course notes.

## Disclaimer

This is an experimental community project, supplied without warranty. Use it at your own risk. Keep your surroundings clear and follow Concept2's operating guidance while rowing.
