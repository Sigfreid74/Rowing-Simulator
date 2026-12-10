# Contributing

Thank you for helping improve Rowing Simulator. Hardware testing from people with different Concept2 monitors and operating systems is particularly valuable.

## Most useful contributions

1. Test a PM4 or PM5 connection and report the exact result.
2. Investigate PM5 Bluetooth support (not currently implemented).
3. Test installation and use on macOS.
4. Test on additional Linux distributions and Windows versions.
5. Improve the documentation or fix reproducible bugs.

## Hardware test report

Please include:

- Concept2 monitor model (PM3, PM4 or PM5) and firmware version if known;
- computer operating system and version;
- Python version (`python --version`);
- connection type (USB cable or Bluetooth);
- whether the monitor was awake;
- whether `python pm4_diag.py` succeeded;
- the complete diagnostic output (remove any personal information first);
- which application mode you tested and what happened.

Do not post serial numbers or other personal/device identifiers unless they are necessary and you are comfortable sharing them.

## Development setup

Clone with the Py3Row submodule:

```bash
git clone --recurse-submodules YOUR-ROWING-SIMULATOR-REPOSITORY-URL
cd Rowing-Simulator
python -m venv .venv
```

Activate the environment, then install `requirements.txt`. For monitor work, also install `requirements-erg.txt`.

## Pull requests

- Keep changes focused and explain the problem they solve.
- Include steps to reproduce and test the change.
- Do not commit personal workout files, map caches, local videos or private course data.
- Preserve third-party copyright and licence notices.
- By submitting a contribution, you agree that it may be distributed under this project's GPL-3.0-or-later licence, unless you and the maintainer agree otherwise in writing.

## Code of conduct

Be welcoming and constructive. Hardware configurations vary, and a failed test is useful information rather than a criticism of the tester.
