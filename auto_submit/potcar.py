"""
potcar.py  –  Concatenate VASP POTCAR files.

Fixes:
  - Hardcoded path replaced by config / VASP_POTCAR_PATH env var.
"""

from __future__ import annotations

import logging
import os

from auto_submit.config import read_file_lines
from auto_submit.default_potcar import DEFAULT_POTCAR_MAP

logger = logging.getLogger(__name__)


class PotcarWriter:
    """Concatenates element POTCAR files in the order listed in POSCAR line 6."""

    def __init__(self, base_path: str, elem_map: dict[str, str]):
        if not base_path:
            raise ValueError(
                "POTCAR base path is not set. "
                "Set VASP_POTCAR_PATH environment variable or specify '& potcar /path' in infile."
            )
        self.base_path = base_path
        self.elem_map = elem_map

    def write(self, paths: list[str] | str, filename: str = "POTCAR") -> None:
        if isinstance(paths, str):
            paths = [paths]
        for path in paths:
            outpath = os.path.join(path, filename)
            poscar_lines = read_file_lines(os.path.join(path, "POSCAR"))
            # POSCAR line 6 (index 5) contains element symbols
            elements = poscar_lines[5].split()
            potcar_files = []
            for elem in elements:
                folder = self.elem_map.get(elem) or DEFAULT_POTCAR_MAP.get(elem)
                if folder is None:
                    raise KeyError(
                        f"No POTCAR mapping for element '{elem}'. "
                        f"Add it to the & potcar section in infile."
                    )
                if elem not in self.elem_map:
                    logger.debug(f"Using default POTCAR for {elem}: {folder}")
                pfile = os.path.join(self.base_path, folder, "POTCAR")
                if not os.path.isfile(pfile):
                    raise FileNotFoundError(f"POTCAR not found: {pfile}")
                potcar_files.append(pfile)
            with open(outpath, "wb") as out:
                for pf in potcar_files:
                    with open(pf, "rb") as src:
                        out.write(src.read())
