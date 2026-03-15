"""
test_setup.py  –  Verify defect/supercell directory setup and POSCAR format
                  detection WITHOUT requiring POTCAR files or a SLURM cluster.

Tests covered:
  1. Config loading (in.yaml + partitions.yaml)
  2. Supercell (bulk) directory creation and POSCAR copy
  3. count_atoms_in_poscar with VASP5 format (element-name line present)
  4. Defect structure generation and POSCAR writing
  5. KPOINTS writing for defect and supercell dirs

Run with:
    conda run -n pydefect python test_setup.py
"""

import os
import shutil
import sys

# examples/ is the working directory; auto_submit/ lives one level up (repo root)
examples_dir = os.path.dirname(os.path.abspath(__file__))
repo_root = os.path.dirname(examples_dir)
os.chdir(examples_dir)
sys.path.insert(0, repo_root)

from pymatgen.core import Structure
from auto_submit.config import load_config
from auto_submit.defect import DefectBuilder
from auto_submit.kpoints import KpointsWriter
from auto_submit.scheduler import count_atoms_in_poscar


def tree(root, prefix=""):
    """Print a simplified directory/file tree."""
    try:
        entries = sorted(os.listdir(root))
    except NotADirectoryError:
        return
    for i, entry in enumerate(entries):
        connector = "└── " if i == len(entries) - 1 else "├── "
        path = os.path.join(root, entry)
        print(prefix + connector + entry)
        if os.path.isdir(path):
            extension = "    " if i == len(entries) - 1 else "│   "
            tree(path, prefix + extension)


def cleanup():
    for d in ("defects", "supercell", "output"):
        path = os.path.join(examples_dir, d)
        if os.path.exists(path):
            shutil.rmtree(path)
            print(f"  Removed stale {d}/")


def main():
    # ------------------------------------------------------------------
    # 0. Clean up from previous runs
    # ------------------------------------------------------------------
    print("=" * 60)
    print("Cleaning up previous test output...")
    cleanup()
    print()

    # ------------------------------------------------------------------
    # 1. Config loading
    # ------------------------------------------------------------------
    print("=" * 60)
    print("Loading config from prepare/in.yaml...")
    cfg = load_config("prepare/in.yaml", "prepare/partitions.yaml")

    print(f"  do_relax  = {cfg.do_relax}")
    print(f"  do_static = {cfg.do_static}")
    print(f"  do_dfpt   = {cfg.do_dfpt}")
    print(f"  do_bulk   = {cfg.do_bulk}")
    print(f"  defects   = {list(cfg.defects.keys())}")
    print(f"  INCAR params ({len(cfg.incar_params)}): {list(cfg.incar_params.keys())}")
    print(f"  partitions: {list(cfg.partitions.keys())}")
    print(f"  max_total_cores: {cfg.max_total_cores}")
    print(f"  free_cores_bypass: {cfg.free_cores_bypass}")
    assert cfg.do_bulk, "Expected do_bulk=True from in.yaml"
    print()

    # ------------------------------------------------------------------
    # 2. Load supercell structure
    # ------------------------------------------------------------------
    print("=" * 60)
    print("Loading supercell from prepare/POSCAR ...")
    supercell = Structure.from_file("prepare/POSCAR")
    print(f"  Formula : {supercell.formula}")
    print(f"  Natoms  : {len(supercell)}")
    print()

    # ------------------------------------------------------------------
    # 3. Build supercell dirs and test count_atoms_in_poscar (VASP5 fix)
    # ------------------------------------------------------------------
    print("=" * 60)
    print("Creating supercell (bulk) directories alongside defects/ ...")
    supercell_calc_dir = os.path.join(examples_dir, "supercell")
    builder = DefectBuilder(
        defects=cfg.defects,
        defect_positions=cfg.defect_positions,
        do_relax=cfg.do_relax,
        do_static=cfg.do_static,
        do_dfpt=cfg.do_dfpt,
    )
    builder.build_supercell_dirs(supercell_calc_dir, "prepare/POSCAR")
    print("  Done.")

    # Verify POSCAR was copied into each stage dir
    for stage in (["relax"] if cfg.do_relax else []) + \
                 (["static"] if cfg.do_static else []) + \
                 (["dfpt"] if cfg.do_dfpt else []):
        p = os.path.join(supercell_calc_dir, stage, "POSCAR")
        assert os.path.isfile(p), f"Missing: {p}"
        print(f"  OK supercell/{stage}/POSCAR exists")
    print()

    print("=" * 60)
    print("Testing count_atoms_in_poscar (VASP5 format detection) ...")
    # The POSCAR has element-names line (VASP5): lines[5]="Zn Cu Sn S", lines[6]="16 32 16 64"
    # The fix must detect VASP5 (ValueError on lines[5]) and fall back to lines[6].
    relax_dir = os.path.join(supercell_calc_dir, "relax")
    n_atoms = count_atoms_in_poscar(relax_dir)
    expected = len(supercell)
    assert n_atoms == expected, f"count_atoms_in_poscar returned {n_atoms}, expected {expected}"
    print(f"  OK count_atoms_in_poscar = {n_atoms}  (expected {expected})")
    print()

    # Verify VASP5 detection manually
    with open(os.path.join(relax_dir, "POSCAR"), encoding="utf-8") as f:
        lines = f.readlines()
    line5_tokens = lines[5].split()
    is_vasp5 = not all(t.lstrip("-").isdigit() for t in line5_tokens)
    print(f"  POSCAR format: {'VASP5' if is_vasp5 else 'VASP4'}")
    print(f"  Line 5 tokens: {line5_tokens}")
    print(f"  Line 6 tokens: {lines[6].split()}")
    print()

    # ------------------------------------------------------------------
    # 4. Create defect directories and structures
    # ------------------------------------------------------------------
    print("=" * 60)
    print("Creating defect directories and POSCAR files ...")
    os.makedirs("defects", exist_ok=True)
    os.chdir("defects")
    builder.make_directories()
    builder.build_structures(supercell)
    print("  Done.")
    print()

    # ------------------------------------------------------------------
    # 5. Write KPOINTS for all dirs
    # ------------------------------------------------------------------
    print("=" * 60)
    print("Writing KPOINTS for all directories ...")
    os.chdir(examples_dir)  # back to examples/ for absolute path consistency
    kpoints = KpointsWriter(kppa=cfg.kppa, gamma=cfg.gamma)
    all_dirs = []
    for stage in (["relax"] if cfg.do_relax else []) + \
                 (["static"] if cfg.do_static else []) + \
                 (["dfpt"] if cfg.do_dfpt else []):
        defect_dirs = [os.path.join("defects", d) for d in builder.get_stage_dirs(stage)]
        all_dirs.extend(defect_dirs)
        all_dirs.append(os.path.join(supercell_calc_dir, stage))
    kpoints.write(all_dirs)
    print(f"  Written KPOINTS to {len(all_dirs)} directories.")
    print()

    # ------------------------------------------------------------------
    # 6. Directory tree
    # ------------------------------------------------------------------
    print("=" * 60)
    print("Directory tree (supercell/):")
    tree("supercell")
    print()
    print("Directory tree (defects/ — first defect only):")
    first_defect = list(cfg.defects.keys())[0]
    tree(os.path.join("defects", first_defect))

    # ------------------------------------------------------------------
    # 7. Spot-checks
    # ------------------------------------------------------------------
    print()
    print("=" * 60)
    charge = cfg.defects["V_Cu"][0]
    poscar_path = os.path.join("defects", f"V_Cu/q{charge}/relax/POSCAR")
    print(f"Spot-check: {poscar_path} first 8 lines:")
    with open(poscar_path, encoding="utf-8") as f:
        for i, line in enumerate(f):
            if i >= 8:
                break
            print(" ", line.rstrip())

    print()
    kpoints_path = os.path.join("defects", f"V_Cu/q{charge}/relax/KPOINTS")
    print(f"Spot-check: V_Cu/q{charge}/relax/KPOINTS:")
    with open(kpoints_path, encoding="utf-8") as f:
        print(f.read().strip())

    print()
    print("Spot-check: supercell/relax/KPOINTS:")
    with open(os.path.join(supercell_calc_dir, "relax", "KPOINTS"), encoding="utf-8") as f:
        print(f.read().strip())

    print()
    meta_path = os.path.join("defects", f"V_Cu/q{charge}/defect_info.json")
    print(f"Spot-check: V_Cu/q{charge}/defect_info.json:")
    with open(meta_path, encoding="utf-8") as f:
        print(f.read().strip())

    # ------------------------------------------------------------------
    # 8. Static-only scenario: verify no relax-copy error (do_relax=False)
    # ------------------------------------------------------------------
    print()
    print("=" * 60)
    print("Testing static-only scenario (do_relax=False, do_static=True) ...")
    shutil.rmtree(os.path.join(examples_dir, "defects"), ignore_errors=True)
    shutil.rmtree(os.path.join(examples_dir, "supercell"), ignore_errors=True)

    builder_static_only = DefectBuilder(
        defects=cfg.defects,
        defect_positions=cfg.defect_positions,
        do_relax=False,
        do_static=True,
        do_dfpt=False,
    )
    os.makedirs("defects", exist_ok=True)
    os.chdir("defects")
    builder_static_only.make_directories()
    builder_static_only.build_structures(supercell)
    os.chdir(examples_dir)

    # POSCAR must exist in static dirs (not relax — relax dirs don't exist)
    for defect, charges in cfg.defects.items():
        for chg in charges:
            p = os.path.join("defects", defect, f"q{chg}", "static", "POSCAR")
            assert os.path.isfile(p), f"Missing POSCAR for static-only: {p}"
            no_relax = os.path.join("defects", defect, f"q{chg}", "relax")
            assert not os.path.exists(no_relax), f"relax dir should not exist: {no_relax}"
    print("  OK: POSCAR present in static dirs, no relax dirs created")

    # Simulate make_prepare_static with copy_from_relax=False — must not raise
    sys.path.insert(0, repo_root)
    import importlib
    import run as run_module
    importlib.reload(run_module)  # ensure fresh import

    # Build minimal stubs (only need to verify no FileNotFoundError from copy)
    class _NoopWriter:
        def write(self, *a, **kw): pass
        def write_static(self, *a, **kw): pass

    prepare_fn = run_module.make_prepare_static(
        builder=builder_static_only,
        incar=_NoopWriter(),
        kpoints=_NoopWriter(),
        potcar=_NoopWriter(),
        job=_NoopWriter(),
        copy_from_relax=False,
    )
    first_defect = list(cfg.defects.keys())[0]
    first_charge = cfg.defects[first_defect][0]
    test_calc_dir = os.path.join(examples_dir, "defects", first_defect, f"q{first_charge}", "static")
    prepare_fn(test_calc_dir, "normal", 1, 32)  # must not raise FileNotFoundError
    print("  OK: make_prepare_static(copy_from_relax=False) did not raise")
    print()

    print("=" * 60)
    print("All checks passed.")


if __name__ == "__main__":
    main()
