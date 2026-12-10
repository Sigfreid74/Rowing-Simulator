# Windows installation

These instructions target Windows 10/11 with 64-bit Python. The developer has Windows available, but the public release still needs repeatable testing on clean Windows installations.

## Install and run

1. Install Python 3.10 or newer from https://www.python.org/downloads/windows/ . Enable **Add Python to PATH** in the installer.
2. Install Git for Windows from https://git-scm.com/download/win .
3. Open PowerShell and clone the repository with its Py3Row submodule:

   ```powershell
   git clone --recurse-submodules YOUR-ROWING-SIMULATOR-REPOSITORY-URL
   cd Rowing-Simulator
   ```

4. Create and activate a virtual environment, then install the core packages:

   ```powershell
   py -m venv .venv
   .venv\Scripts\Activate.ps1
   python -m pip install --upgrade pip
   python -m pip install -r requirements.txt
   ```

5. Start the menu:

   ```powershell
   python rowing.py
   ```

## Concept2 support

With the virtual environment active:

```powershell
python -m pip install -r requirements-erg.txt
python -m pip install -r requirements-windows-erg.txt
python pm4_diag.py
```

Wake the monitor before running diagnostics. The current code tries the HID transport first on Windows, then the USB/libusb route. HID is experimental and needs community validation across monitor models and Windows versions.

**Driver caution:** Do not use Zadig or replace the normal Windows HID driver as a first troubleshooting step. Driver replacement can affect access to the monitor from other software. Share the complete diagnostic output before attempting any driver changes.

## Tkinter

Tkinter is normally included with the standard python.org Windows installer. It is used for the file-selection dialog; the application can still use course folders without browsing.

## Known limitations

- PM4 is the developer's available monitor, but Windows connection behaviour should be reported with diagnostic output.
- PM5 USB needs testing.
- PM5 Bluetooth is not implemented.
