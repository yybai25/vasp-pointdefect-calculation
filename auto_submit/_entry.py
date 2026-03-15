"""Entry point for the vasp-defect-run console script."""
import sys
import os

# Ensure the project root (containing run.py) is on the path
_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _root not in sys.path:
    sys.path.insert(0, _root)


def main() -> None:
    import run  # noqa: F401
    run.main()
