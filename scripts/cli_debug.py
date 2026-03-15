#!/usr/bin/env python3
"""
cli_debug.py  -  Debug action for /vasp-pointdefect skill.

Inspects a specific calculation directory and provides a heuristic diagnosis
of the current state or failure reason.

Usage:
    python scripts/cli_debug.py --calc-dir V_Cu/q-1/relax [--project-root DIR]

Output: single JSON object on stdout (status: ok | error).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from auto_submit.convergence import is_finished, is_relax_converged
from auto_submit.state import StateTracker


def _tail(path: str, n: int = 60) -> str:
    """Return last n lines of a file, or empty string if file missing."""
    if not os.path.isfile(path):
        return ""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    return "".join(lines[-n:])


def _read_incar(calc_dir: str) -> dict:
    incar_path = os.path.join(calc_dir, "INCAR")
    if not os.path.isfile(incar_path):
        return {}
    params = {}
    with open(incar_path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, _, val = line.partition("=")
                params[key.strip()] = val.strip().split("#")[0].strip()
    return params


def _stage_of(calc_dir: str) -> str:
    return os.path.basename(calc_dir.rstrip("/\\"))


def _check_nelect(calc_dir: str, incar: dict) -> dict | None:
    """Check if NELECT in INCAR matches what the POTCAR+POSCAR implies."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from auto_submit.incar import _calc_nelect  # internal function
        expected = _calc_nelect(calc_dir)
        actual = incar.get("NELECT")
        if actual is not None and abs(float(actual) - expected) > 0.5:
            return {"expected": expected, "actual": float(actual)}
    except Exception:
        pass
    return None


def diagnose(calc_dir: str, stage: str) -> dict:
    """Run heuristic diagnosis on a calc dir."""
    outcar_path = os.path.join(calc_dir, "OUTCAR")
    contcar_path = os.path.join(calc_dir, "CONTCAR")

    incar = _read_incar(calc_dir)
    outcar_tail = _tail(outcar_path)
    outcar_exists = os.path.isfile(outcar_path)

    nelect_check = _check_nelect(calc_dir, incar)

    if not outcar_exists:
        return {
            "diagnosis": "missing_outcar",
            "explanation": "OUTCAR does not exist. The job may not have started, or VASP crashed immediately.",
            "suggestions": [
                "Check that POTCAR and KPOINTS are present.",
                "Check that the SLURM job was actually submitted (status = submitted in status.json).",
                "Look at the .out log file in the calc dir for VASP startup errors.",
            ],
            "incar": incar,
            "outcar_tail": "",
            "nelect_check": nelect_check,
        }

    if stage == "relax":
        if is_relax_converged(calc_dir):
            return {
                "diagnosis": "converged",
                "explanation": "Relax has converged successfully.",
                "suggestions": [],
                "incar": incar,
                "outcar_tail": outcar_tail,
                "nelect_check": nelect_check,
            }
        elif is_finished(calc_dir):
            nsw = int(incar.get("NSW", 0))
            return {
                "diagnosis": "not_converged_retrying",
                "explanation": (
                    f"Relax finished all NSW={nsw} ionic steps but did not reach "
                    "required accuracy. CONTCAR copied to POSCAR for retry."
                ),
                "suggestions": [
                    f"Consider increasing NSW (currently {nsw}).",
                    "Check EDIFFG — make sure it is tight enough for your system.",
                    "If geometry oscillates, try reducing POTIM or using IBRION=1.",
                    "Check CONTCAR to verify the structure is evolving correctly.",
                ],
                "incar": incar,
                "outcar_tail": outcar_tail,
                "has_contcar": os.path.isfile(contcar_path),
                "nelect_check": nelect_check,
            }
        else:
            return {
                "diagnosis": "did_not_finish",
                "explanation": "Relax job ended without 'Total CPU time used' in OUTCAR (likely killed by SLURM).",
                "suggestions": [
                    "Check walltime limit in partitions.yaml or SLURM job history.",
                    "Check for OOM: look for 'Out of memory' in .out file.",
                    "Reduce NPAR / increase memory request if available.",
                ],
                "incar": incar,
                "outcar_tail": outcar_tail,
                "nelect_check": nelect_check,
            }
    else:  # static or dfpt
        if is_finished(calc_dir):
            return {
                "diagnosis": f"{stage}_finished",
                "explanation": f"{stage.capitalize()} calculation completed successfully.",
                "suggestions": [],
                "incar": incar,
                "outcar_tail": outcar_tail,
                "nelect_check": nelect_check,
            }
        else:
            return {
                "diagnosis": f"{stage}_failed",
                "explanation": f"{stage.capitalize()} job ended without 'Total CPU time used' in OUTCAR.",
                "suggestions": [
                    "Check for VASP errors in the .out file in the calc dir.",
                    "Check OUTCAR for error messages near the end.",
                    "For static: ensure WAVECAR / CHGCAR were copied from relax.",
                    "For dfpt: ensure IBRION=8 and LEPSILON=T are set in INCAR.",
                ],
                "incar": incar,
                "outcar_tail": outcar_tail,
                "nelect_check": nelect_check,
            }


def main() -> None:
    parser = argparse.ArgumentParser(description="Diagnose a VASP calculation directory")
    parser.add_argument("--calc-dir", required=True,
                        help="Calc dir relative to defects/, e.g. V_Cu/q-1/relax")
    parser.add_argument("--project-root", default=".")
    args = parser.parse_args()

    project_root = os.path.abspath(args.project_root)
    output_dir = os.path.join(project_root, "output")
    state_file = os.path.join(output_dir, "status.json")

    # Resolve calc_dir: try relative to defects/, then absolute
    calc_dir = args.calc_dir
    defects_dir = os.path.join(project_root, "defects")
    candidate = os.path.join(defects_dir, calc_dir)
    if os.path.isdir(candidate):
        calc_dir = candidate
    elif os.path.isdir(os.path.join(project_root, calc_dir)):
        calc_dir = os.path.join(project_root, calc_dir)
    elif not os.path.isdir(calc_dir):
        print(json.dumps({
            "status": "error",
            "message": f"Calc dir not found: {args.calc_dir} (tried {candidate})",
        }))
        sys.exit(1)

    stage = _stage_of(calc_dir)
    if stage not in ("relax", "static", "dfpt"):
        print(json.dumps({
            "status": "error",
            "message": f"Expected stage (relax/static/dfpt) as last path component, got: '{stage}'",
        }))
        sys.exit(1)

    # Load state entry
    state_entry = {}
    if os.path.isfile(state_file):
        state = StateTracker(state_file)
        state.load()
        # Try to find the entry (may be stored with relative or absolute key)
        for key in state._data:
            if os.path.abspath(key) == os.path.abspath(calc_dir) or key == args.calc_dir:
                state_entry = state.get(key)
                break

    result = diagnose(calc_dir, stage)

    print(json.dumps({
        "status": "ok",
        "calc_dir": calc_dir,
        "stage": stage,
        "state_entry": state_entry,
        **result,
    }, indent=2))


if __name__ == "__main__":
    main()
