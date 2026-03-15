"""
defect.py  –  Build defect structures and manage directory layout.

Fixes:
  - shutil.copy replaces os.system("cp ...")
  - Defect metadata written to defect_info.json instead of polluting POSCAR line 1
    (POSCAR line 1 still gets the metadata for compatibility with existing tools,
     but coords are stored clearly in a JSON alongside)
"""

from __future__ import annotations

import json
import os
import shutil

import numpy as np
from pymatgen.core import Structure

from auto_submit.config import read_file_lines


class DefectBuilder:
    """
    Creates defect structures and the full directory hierarchy:

        <defect>/<qCHARGE>/relax/   (if do_relax)
        <defect>/<qCHARGE>/static/  (if do_static)
        <defect>/<qCHARGE>/dfpt/    (if do_dfpt)
    """

    def __init__(
        self,
        defects: dict[str, list[str]],
        defect_positions: dict[str, list[float]],
        do_relax: bool,
        do_static: bool,
        do_dfpt: bool,
    ):
        self.defects = defects
        self.defect_positions = defect_positions
        self.do_relax = do_relax
        self.do_static = do_static
        self.do_dfpt = do_dfpt

    # ------------------------------------------------------------------
    # Directory management
    # ------------------------------------------------------------------

    def make_directories(self) -> None:
        """Create all calc directories under the current working directory."""
        for defect, charges in self.defects.items():
            for chg in charges:
                for stage in self._active_stages():
                    os.makedirs(f"{defect}/q{chg}/{stage}", exist_ok=True)

    def _active_stages(self) -> list[str]:
        stages = []
        if self.do_relax:
            stages.append("relax")
        if self.do_static:
            stages.append("static")
        if self.do_dfpt:
            stages.append("dfpt")
        return stages

    def get_stage_dirs(self, stage: str) -> list[str]:
        """Return all calc dirs for the given stage."""
        dirs = []
        for defect, charges in self.defects.items():
            for chg in charges:
                dirs.append(f"{defect}/q{chg}/{stage}")
        return dirs

    # ------------------------------------------------------------------
    # Structure construction
    # ------------------------------------------------------------------

    def _find_nearest_site(self, structure: Structure, element: str, center: list) -> tuple[int, float]:
        cart_center = structure.lattice.get_cartesian_coords(center)
        distances = [
            site.distance_from_point(cart_center) if site.specie.symbol == element else float("inf")
            for site in structure.sites
        ]
        idx = distances.index(min(distances))
        return idx, distances[idx]

    def _has_element(self, structure: Structure, element: str) -> bool:
        return any(site.specie.symbol == element for site in structure.sites)

    def _build_one(self, defect: str, supercell: Structure) -> tuple[Structure, np.ndarray]:
        """Build a single defect structure; return (structure, fractional_site_coords)."""
        struc = supercell.copy()
        inelem, outelem = defect.split("_")
        center = [0.5, 0.5, 0.5]

        if inelem == "V":
            # Vacancy: remove the nearest atom of outelem
            if not self._has_element(struc, outelem):
                raise ValueError(f"Element {outelem} not found in supercell for defect {defect}.")
            idx, _ = self._find_nearest_site(struc, outelem, center)
            site = struc[idx].frac_coords.copy()
            struc.remove_sites([idx])

        elif outelem == "i":
            # Interstitial: find a position with sufficient separation
            site = None
            for attempt in range(10000):
                candidate = np.random.rand(3)
                _, min_dist = self._find_nearest_site(struc, inelem if self._has_element(struc, inelem) else struc[0].specie.symbol, candidate)
                threshold = 3.0 if attempt < 1000 else (1.5 if attempt < 5000 else 0.5)
                if min_dist > threshold:
                    site = candidate
                    break
            if self.defect_positions.get(defect) is not None:
                site = np.array(self.defect_positions[defect])
            if site is None:
                raise RuntimeError(f"Could not find a valid interstitial position for {defect} after 10000 attempts.")
            struc.append(inelem, site, coords_are_cartesian=False)

        else:
            # Substitution: replace nearest outelem with inelem
            if not self._has_element(struc, outelem):
                raise ValueError(f"Element {outelem} not found in supercell for defect {defect}.")
            idx, _ = self._find_nearest_site(struc, outelem, center)
            site = struc[idx].frac_coords.copy()
            struc.remove_sites([idx])
            struc.append(inelem, site, coords_are_cartesian=False)

        # Sort species if inelem already existed in host (maintains order)
        if self._has_element(supercell, inelem):
            struc.sort()

        return struc, np.array(site)

    def build_structures(self, supercell: Structure) -> None:
        """Build all defect structures and write POSCAR files."""
        for defect in self.defects:
            structure, site = self._build_one(defect, supercell)
            self._write_poscar_files(defect, structure, site)

    def _write_poscar_files(
        self, defect: str, structure: Structure, site: np.ndarray
    ) -> None:
        """Write POSCAR to charge dir and each stage dir."""
        for chg in self.defects[defect]:
            # Write base POSCAR to <defect>/q<chg>/POSCAR
            base_path = f"{defect}/q{chg}/POSCAR"
            structure.to(base_path)

            # Append defect info to first line (preserves compatibility)
            lines = read_file_lines(base_path)
            lines[0] = lines[0].rstrip("\n") + f"    {defect} q={chg}  {site}\n"
            with open(base_path, "w", encoding="utf-8") as f:
                f.writelines(lines)

            # Write defect metadata to JSON for cleaner reference
            meta = {
                "defect": defect,
                "charge": chg,
                "site_frac_coords": site.tolist(),
            }
            with open(f"{defect}/q{chg}/defect_info.json", "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2)

            # Copy to each active stage dir
            for stage in self._active_stages():
                stage_poscar = f"{defect}/q{chg}/{stage}/POSCAR"
                shutil.copy(base_path, stage_poscar)

    # ------------------------------------------------------------------
    # Supercell (bulk) directory setup
    # ------------------------------------------------------------------

    def build_supercell_dirs(self, supercell_base: str, poscar_src: str) -> None:
        """Create <supercell_base>/<stage>/ directories and copy the pristine POSCAR into each.

        supercell_base should be an absolute path (e.g. /project/supercell),
        placing it alongside the defects/ directory rather than inside it.
        """
        for stage in self._active_stages():
            stage_dir = os.path.join(supercell_base, stage)
            os.makedirs(stage_dir, exist_ok=True)
            shutil.copy2(poscar_src, os.path.join(stage_dir, "POSCAR"))

    def get_supercell_stage_dirs(self, supercell_base: str) -> dict[str, list[str]]:
        """Return {stage: [abs_path]} for all active stages under supercell_base."""
        return {stage: [os.path.join(supercell_base, stage)] for stage in self._active_stages()}

    def copy_supercell_relax_to_static(self, supercell_base: str) -> None:
        """Copy relax outputs into <supercell_base>/static; use CONTCAR as POSCAR."""
        relax_dir = os.path.join(supercell_base, "relax")
        static_dir = os.path.join(supercell_base, "static")
        for fname in os.listdir(relax_dir):
            src = os.path.join(relax_dir, fname)
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(static_dir, fname))
        contcar = os.path.join(static_dir, "CONTCAR")
        if os.path.isfile(contcar):
            shutil.copy2(contcar, os.path.join(static_dir, "POSCAR"))

    def copy_supercell_static_to_dfpt(self, supercell_base: str) -> None:
        """Copy static outputs into <supercell_base>/dfpt."""
        static_dir = os.path.join(supercell_base, "static")
        dfpt_dir = os.path.join(supercell_base, "dfpt")
        os.makedirs(dfpt_dir, exist_ok=True)
        for fname in os.listdir(static_dir):
            src = os.path.join(static_dir, fname)
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(dfpt_dir, fname))

    # ------------------------------------------------------------------
    # Pre-stage file preparation
    # ------------------------------------------------------------------

    def copy_relax_to_static(self, defect: str, chg: str) -> None:
        """Copy relax outputs to static dir; use CONTCAR as POSCAR."""
        relax_dir = f"{defect}/q{chg}/relax"
        static_dir = f"{defect}/q{chg}/static"
        # Copy all files from relax into static (WAVECAR, CHGCAR, etc.)
        for fname in os.listdir(relax_dir):
            src = os.path.join(relax_dir, fname)
            dst = os.path.join(static_dir, fname)
            if os.path.isfile(src):
                shutil.copy2(src, dst)
        # Use relaxed geometry
        contcar = os.path.join(static_dir, "CONTCAR")
        if os.path.isfile(contcar):
            shutil.copy2(contcar, os.path.join(static_dir, "POSCAR"))

    def copy_static_to_dfpt(self, defect: str, chg: str) -> None:
        """Copy static outputs to dfpt dir."""
        static_dir = f"{defect}/q{chg}/static"
        dfpt_dir = f"{defect}/q{chg}/dfpt"
        os.makedirs(dfpt_dir, exist_ok=True)
        for fname in os.listdir(static_dir):
            src = os.path.join(static_dir, fname)
            dst = os.path.join(dfpt_dir, fname)
            if os.path.isfile(src):
                shutil.copy2(src, dst)
