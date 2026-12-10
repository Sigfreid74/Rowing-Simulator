# macOS installation (community testing needed)

These instructions are a starting point, not a claim of verified macOS compatibility. The project maintainer does not currently have a Mac for testing. Please report your macOS version, Mac architecture (Intel or Apple silicon), Python version and diagnostic output.

## Install system tools

1. Install Xcode Command Line Tools:

   ```bash
   xcode-select --install
   ```

2. Install Git (for example, through the Xcode tools or https://git-scm.com/download/mac ).
3. Install Python 3.10 or newer from https://www.python.org/downloads/macos/ or Homebrew.
4. If you intend to test the USB transport, install libusb with Homebrew:

   ```bash
   brew install libusb
   ```

## Install and run

```bash
git clone --recurse-submodules YOUR-ROWING-SIMULATOR-REPOSITORY-URL
cd Rowing-Simulator
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python rowing.py
```

## Concept2 testing

With the virtual environment active:

```bash
python -m pip install -r requirements-erg.txt
python pm4_diag.py
```

The current code attempts HID first on macOS, then libusb. Both paths need real-device testing. macOS privacy permissions, architecture-specific Python wheels and USB/HID behaviour may affect the result.

## Known limitations

- No macOS installation has yet been verified by the project maintainer.
- PM4 USB/HID needs community testing.
- PM5 USB needs community testing.
- PM5 Bluetooth is not implemented.

Please open an issue with the complete diagnostic output if installation or connection fails.
