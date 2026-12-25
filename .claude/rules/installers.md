---
paths:
  - "install.*"
  - "scripts/build_pyz.py"
  - "tests/test_install.py"
  - "vendor/**"
  - "pyproject.toml"
---

# Installing

- `install.sh` runs with any POSIX `sh`, also dash and busybox, and `install.ps1` with Windows PowerShell 5.1.
- No admin rights, no internet if Python 3.11+ is there, and nothing outside the user's own folders.
- An update replaces the program only after the new one has passed its self-check. Uninstalling removes all of it,
  and nothing it did not create.
- Test with a throwaway home folder, never with the user's own installation.
- `vendor/` holds the original wheels from PyPI. To update one, compare its SHA-256 with the one PyPI publishes,
  change the version in the README if it is named there, and test on Python 3.11 and Windows.
- A new subpackage of `logdetective` must be added to `packages` in `pyproject.toml`.
