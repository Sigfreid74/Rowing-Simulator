# Linux installation

The developer has a Linux/Lubuntu system available. These instructions use Ubuntu/Debian package names; other distributions may use different names.

## System packages

```bash
sudo apt update
sudo apt install git python3 python3-venv python3-pip python3-tk libusb-1.0-0
```

`python3-tk` is only needed for the file-browse dialog. `libusb-1.0-0` is needed for the USB transport. The Python wheels provide Pygame and OpenCV in the normal case; if your distribution lacks compatible wheels, install the relevant system development packages for that distribution.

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

## Concept2 support

With the virtual environment active:

```bash
python -m pip install -r requirements-erg.txt
python pm4_diag.py
```

The monitor must be awake. Linux tries the libusb transport first. The user running the program needs permission to access the Concept2 USB device.

### USB permissions (udev)

The monitor vendor ID used by the current code is `17a4`. Confirm the actual vendor/product IDs on your system with `lsusb`, then create a udev rule matching your device. For example:

```bash
sudo nano /etc/udev/rules.d/99-concept2.rules
```

Example rule (check the product ID and group on your distribution before using):

```text
SUBSYSTEM=="usb", ATTR{idVendor}=="17a4", MODE="0660", GROUP="plugdev"
```

If your system uses the `plugdev` group, add your user to it:

```bash
sudo usermod -aG plugdev "$USER"
```

Reload rules and reconnect the monitor:

```bash
sudo udevadm control --reload-rules
sudo udevadm trigger
```

Log out and back in if you changed group membership. Do not make USB devices world-writable as a routine workaround. If your distribution does not have a `plugdev` group, use the distribution's recommended device-access group and adjust the rule accordingly.

## Known limitations

- PM4 is the developer's available monitor and Linux is a development platform.
- PM5 USB needs testing.
- PM5 Bluetooth is not implemented.
