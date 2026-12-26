"""PyInstaller & direct launcher script for SKYTV HD RED Studio."""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from skytv.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
