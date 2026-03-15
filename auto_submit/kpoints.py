"""
kpoints.py  –  Write VASP KPOINTS files.
"""

from __future__ import annotations

import os
from auto_submit.config import read_file_lines


class KpointsWriter:
    """Generates or copies KPOINTS files."""

    def __init__(
        self,
        kppa: int = 1500,
        gamma: bool = True,
        explicit_lines: list[str] | None = None,
    ):
        self.kppa = kppa
        self.gamma = gamma
        self._lines: list[str] = explicit_lines or []

    @classmethod
    def from_kpoints_file(cls, kpoints_file: str) -> "KpointsWriter":
        """Load an existing KPOINTS file verbatim."""
        lines = read_file_lines(kpoints_file)
        return cls(explicit_lines=lines)

    def write(self, paths: list[str] | str, filename: str = "KPOINTS") -> None:
        if isinstance(paths, str):
            paths = [paths]
        for path in paths:
            outfile = os.path.join(path, filename)
            if self._lines:
                with open(outfile, "w", encoding="utf-8") as f:
                    f.writelines(self._lines)
            else:
                from pymatgen.core import Structure
                from pymatgen.io.vasp.inputs import Kpoints

                struc = Structure.from_file(os.path.join(path, "POSCAR"))
                kpoints = Kpoints.automatic_density(
                    structure=struc,
                    force_gamma=self.gamma,
                    kppa=self.kppa,
                )
                kpoints.write_file(outfile)
