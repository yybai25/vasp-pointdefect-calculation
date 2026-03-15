"""
incar.py  –  Write VASP INCAR files.

Fixes:
  - Type annotation syntax (: list | str, not =list | str)
  - Immutable write methods (don't mutate self.params between stages)
  - NELECT computed via pymatgen (no mydefect dependency)
"""

from __future__ import annotations

import os

from pymatgen.io.vasp.inputs import Potcar


def _calc_nelect(calc_dir: str) -> int:
    """Compute NELECT from POSCAR + POTCAR using pymatgen.

    Strategy:
      - Read the POTCAR (already written to calc_dir) to get ZVAL per element.
      - POTCAR entries are in the same order as elements in POSCAR line 6.
      - NELECT_neutral = sum(count_i * ZVAL_i).
      - Subtract the defect charge encoded in the parent directory name (q<charge>).
    """
    potcar_path = os.path.join(calc_dir, "POTCAR")
    poscar_path = os.path.join(calc_dir, "POSCAR")

    potcar = Potcar.from_file(potcar_path)

    # Detect VASP4 vs VASP5: VASP5 has element names at line 5, counts at line 6.
    # VASP4 has counts at line 5 (no element names line).
    with open(poscar_path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    try:
        elem_counts = [int(x) for x in lines[5].split()]
        # VASP4 format: line 5 is counts
    except ValueError:
        # VASP5 format: line 5 is element names, line 6 is counts
        elem_counts = [int(x) for x in lines[6].split()]

    if len(potcar) != len(elem_counts):
        raise ValueError(
            f"POTCAR has {len(potcar)} species but POSCAR line 7 has {len(elem_counts)} counts "
            f"in {calc_dir}"
        )

    nelect_neutral = sum(pot.ZVAL * count for pot, count in zip(potcar, elem_counts))

    # Parent dir name is q<charge> for defects (e.g. "q-1", "q0"); for supercell it's not.
    parent_name = os.path.basename(os.path.dirname(calc_dir))
    if parent_name.startswith("q"):
        charge_str = parent_name.lstrip("q")
        charge = int(charge_str) if charge_str else 0
    else:
        charge = 0  # supercell / bulk: charge = 0

    return int(nelect_neutral) - charge


class IncarWriter:
    """Writes INCAR files for relax / static / dfpt stages."""

    def __init__(self, params: dict[str, str]):
        # Store a clean copy; callers should not mutate this directly
        self._params: dict[str, str] = dict(params)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_nelect(self, calc_dir: str) -> int:
        return _calc_nelect(calc_dir)

    def _write(self, calc_dir: str, params: dict[str, str], filename: str = "INCAR") -> None:
        nelect = self._get_nelect(calc_dir)
        outpath = os.path.join(calc_dir, filename)
        with open(outpath, "w", encoding="utf-8") as f:
            f.write(f"NELECT = {nelect}\n")
            for key, value in params.items():
                f.write(f"{key} = {value}\n")

    # ------------------------------------------------------------------
    # Public write methods  (do NOT mutate self._params)
    # ------------------------------------------------------------------

    def write(self, paths: list[str] | str, filename: str = "INCAR") -> None:
        """Write standard relax INCAR."""
        if isinstance(paths, str):
            paths = [paths]
        for p in paths:
            self._write(p, self._params, filename)

    def write_static(self, paths: list[str] | str, filename: str = "INCAR") -> None:
        """Write static INCAR: adds NEDOS/ICORELEVEL/LVHAR; drops NSW/IBRION/ISIF."""
        if isinstance(paths, str):
            paths = [paths]
        static_params = {k: v for k, v in self._params.items()
                         if k not in ("NSW", "IBRION", "ISIF")}
        static_params["NEDOS"] = "3000"
        static_params["ICORELEVEL"] = "1"
        static_params["LVHAR"] = "T"
        static_params["ISTART"] = "1"
        static_params["ICHARG"] = "1"
        for p in paths:
            self._write(p, static_params, filename)

    def write_dfpt(self, paths: list[str] | str, filename: str = "INCAR") -> None:
        """Write DFPT INCAR: static base + LEPSILON/IBRION=8; drops LWAVE/LCHARG/NPAR."""
        if isinstance(paths, str):
            paths = [paths]
        dfpt_params = {k: v for k, v in self._params.items()
                       if k not in ("NSW", "ISIF", "NPAR", "NELM")}
        dfpt_params["NEDOS"] = "3000"
        dfpt_params["ICORELEVEL"] = "1"
        dfpt_params["LVHAR"] = "T"
        dfpt_params["ISTART"] = "1"
        dfpt_params["ICHARG"] = "1"
        dfpt_params["LEPSILON"] = "T"
        dfpt_params["IBRION"] = "8"
        dfpt_params["LWAVE"] = "F"
        dfpt_params["LCHARG"] = "F"
        dfpt_params["LPRA"] = "T"
        for p in paths:
            self._write(p, dfpt_params, filename)
