"""
convergence.py  –  Check VASP OUTCAR for completion / convergence signals.

Completion criteria:
  - relax:  OUTCAR contains 'reached required accuracy'
  - static: OUTCAR contains 'Total CPU time used'
  - dfpt:   OUTCAR contains 'Total CPU time used'
"""

from __future__ import annotations

import os


def _read_outcar(calc_dir: str) -> str:
    """Return OUTCAR contents as a string, or empty string if not found."""
    path = os.path.join(calc_dir, "OUTCAR")
    if not os.path.isfile(path):
        return ""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def is_finished(calc_dir: str) -> bool:
    """Return True if VASP finished normally (any stage).

    Signal: 'Total CPU time used' in OUTCAR.
    """
    return "Total CPU time used" in _read_outcar(calc_dir)


def is_relax_converged(calc_dir: str) -> bool:
    """Return True if ionic relaxation converged.

    Signal: 'reached required accuracy' in OUTCAR.
    Note: this implies is_finished() is also True for a properly finished run.
    """
    return "reached required accuracy" in _read_outcar(calc_dir)


def backup_poscar(calc_dir: str) -> str:
    """Backup POSCAR → POSCAR.bak.N (auto-incrementing index).

    Returns the backup path.
    """
    n = 0
    while True:
        bak = os.path.join(calc_dir, f"POSCAR.bak.{n}")
        if not os.path.exists(bak):
            break
        n += 1
    src = os.path.join(calc_dir, "POSCAR")
    import shutil
    shutil.copy2(src, bak)
    return bak
