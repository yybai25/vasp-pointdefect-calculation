#!/usr/bin/env python3
"""
cli_setup.py  -  Setup action for /vasp-pointdefect skill.

Creates all defect directories, writes POSCAR / KPOINTS / POTCAR upfront
for every calculation directory, and initializes output/status.json.

Usage:
    python scripts/cli_setup.py [--infile FILE] [--partitions FILE] [--project-root DIR]

Output: single JSON object on stdout (status: ok | error).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

# Allow imports from the project root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pymatgen.core import Structure

from auto_submit.config import load_config
from auto_submit.defect import DefectBuilder
from auto_submit.kpoints import KpointsWriter
from auto_submit.potcar import PotcarWriter
from auto_submit.state import StateTracker


def _resolve(path: str, project_root: str) -> str:
    """Return absolute path; if relative, resolve against project_root."""
    if os.path.isabs(path):
        return path
    abs_path = os.path.abspath(path)
    if os.path.exists(abs_path):
        return abs_path
    return os.path.join(project_root, path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Setup VASP defect calculation directories")
    parser.add_argument("--infile", default="prepare/in.yaml")
    parser.add_argument("--partitions", default="prepare/partitions.yaml")
    parser.add_argument("--project-root", default=".")
    args = parser.parse_args()

    project_root = os.path.abspath(args.project_root)
    infile_path = _resolve(args.infile, project_root)
    partitions_path = _resolve(args.partitions, project_root)
    supercell_path = os.path.join(project_root, "prepare", "POSCAR")
    output_dir = os.path.join(project_root, "output")
    defects_dir = os.path.join(project_root, "defects")
    supercell_calc_dir = os.path.join(project_root, "supercell")

    # --- Load config ---
    try:
        cfg = load_config(infile_path, partitions_path)
    except Exception as exc:
        print(json.dumps({"status": "error", "message": f"Failed to load config: {exc}"}))
        sys.exit(1)

    # --- Check POSCAR ---
    if not os.path.isfile(supercell_path):
        print(json.dumps({"status": "error", "message": f"POSCAR not found: {supercell_path}"}))
        sys.exit(1)

    try:
        supercell = Structure.from_file(supercell_path)
    except Exception as exc:
        print(json.dumps({"status": "error", "message": f"Failed to read POSCAR: {exc}"}))
        sys.exit(1)

    os.makedirs(output_dir, exist_ok=True)

    kpoints = KpointsWriter(kppa=cfg.kppa, gamma=cfg.gamma,
                            explicit_lines=cfg.kpoints_lines or None)
    potcar = PotcarWriter(cfg.potcar_base_path, cfg.elem_map)

    builder = DefectBuilder(
        defects=cfg.defects,
        defect_positions=cfg.defect_positions,
        do_relax=cfg.do_relax,
        do_static=cfg.do_static,
        do_dfpt=cfg.do_dfpt,
    )

    state = StateTracker(os.path.join(output_dir, "status.json"))
    state.load()

    # Create supercell dirs before chdir (so they land alongside defects/)
    if cfg.do_bulk:
        try:
            builder.build_supercell_dirs(supercell_calc_dir, supercell_path)
        except Exception as exc:
            print(json.dumps({"status": "error", "message": f"Failed to build supercell dirs: {exc}"}))
            sys.exit(1)

    os.makedirs(defects_dir, exist_ok=True)
    os.chdir(defects_dir)

    try:
        builder.make_directories()
        builder.build_structures(supercell)
    except Exception as exc:
        print(json.dumps({"status": "error", "message": f"Failed to build defect structures: {exc}"}))
        sys.exit(1)

    # Collect all calc dirs (relative inside defects/ for defects, absolute for supercell)
    all_dirs: list[str] = []
    stages = (
        (["relax"] if cfg.do_relax else [])
        + (["static"] if cfg.do_static else [])
        + (["dfpt"] if cfg.do_dfpt else [])
    )
    for stage in stages:
        all_dirs.extend(builder.get_stage_dirs(stage))
        if cfg.do_bulk:
            all_dirs.append(os.path.join(supercell_calc_dir, stage))

    try:
        kpoints.write(all_dirs)
        potcar.write(all_dirs)
    except Exception as exc:
        print(json.dumps({"status": "error", "message": f"Failed to write KPOINTS/POTCAR: {exc}"}))
        sys.exit(1)

    # Initialize state entries for all dirs
    for d in all_dirs:
        state.ensure_entry(d)
    state.save()

    n_units = sum(len(charges) for charges in cfg.defects.values())
    if cfg.do_bulk:
        n_units += 1  # supercell counts as one unit

    print(json.dumps({
        "status": "ok",
        "n_defects": len(cfg.defects),
        "n_units": n_units,
        "n_dirs": len(all_dirs),
        "stages": stages,
        "defects": {name: charges for name, charges in cfg.defects.items()},
        "do_bulk": cfg.do_bulk,
    }, indent=2))


if __name__ == "__main__":
    main()
