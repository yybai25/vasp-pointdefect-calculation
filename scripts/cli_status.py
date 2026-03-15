#!/usr/bin/env python3
"""
cli_status.py  -  Status action for /vasp-pointdefect skill.

Checks which submitted SLURM jobs have finished, updates output/status.json,
handles relax convergence / retry logic, and returns a status table.

Usage:
    python scripts/cli_status.py [--infile FILE] [--partitions FILE] [--project-root DIR]

Output: single JSON object on stdout (status: ok | error).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from auto_submit.config import load_config
from auto_submit.convergence import backup_poscar, is_finished, is_relax_converged
from auto_submit.slurm import SlurmClient, SlurmUnreachableError
from auto_submit.state import StateTracker


def _resolve(path: str, project_root: str) -> str:
    if os.path.isabs(path):
        return path
    abs_path = os.path.abspath(path)
    if os.path.exists(abs_path):
        return abs_path
    return os.path.join(project_root, path)


def _stage_of(calc_dir: str) -> str:
    """Extract stage name (last path component) from a calc dir."""
    return os.path.basename(calc_dir.rstrip("/\\"))


def _parse_calc_dir(calc_dir: str) -> tuple[str, str]:
    """Return (defect_or_name, charge) for display purposes."""
    parent = os.path.dirname(calc_dir)
    charge_or_name = os.path.basename(parent)
    if charge_or_name.startswith("q"):
        defect = os.path.basename(os.path.dirname(parent))
        return defect, charge_or_name
    return charge_or_name, ""


def check_finished_jobs(
    state: StateTracker,
    slurm: SlurmClient,
    stages: list[str],
) -> list[dict]:
    """
    Check all submitted jobs. For each that has left the SLURM queue:
      - relax converged → mark_completed
      - relax finished but not converged → backup POSCAR, copy CONTCAR, mark_retry
      - relax did not finish → mark_retry
      - static/dfpt finished → mark_completed
      - static/dfpt not finished → mark_failed
    Returns list of update dicts for reporting.
    """
    active_jobs = state.get_active_jobs()  # {calc_dir: job_id}
    updates = []

    for calc_dir, job_id in active_jobs.items():
        try:
            still_active = slurm.is_job_active(job_id)
        except SlurmUnreachableError:
            raise
        except Exception:
            still_active = True  # assume still running on error

        if still_active:
            continue

        stage = _stage_of(calc_dir)
        defect, charge = _parse_calc_dir(calc_dir)
        entry = state.get(calc_dir)
        partition = entry.get("partition", "unknown")

        if stage == "relax":
            if is_relax_converged(calc_dir):
                state.mark_completed(calc_dir, converged=True)
                updates.append({
                    "calc_dir": calc_dir, "event": "converged",
                    "defect": defect, "charge": charge, "job_id": job_id,
                })
            elif is_finished(calc_dir):
                bak = backup_poscar(calc_dir)
                contcar = os.path.join(calc_dir, "CONTCAR")
                if os.path.isfile(contcar):
                    shutil.copy2(contcar, os.path.join(calc_dir, "POSCAR"))
                state.mark_retry(calc_dir)
                updates.append({
                    "calc_dir": calc_dir, "event": "retry_not_converged",
                    "defect": defect, "charge": charge, "job_id": job_id,
                    "poscar_backup": os.path.basename(bak),
                })
            else:
                # Job killed / OOM — retry without changing POSCAR
                state.mark_retry(calc_dir)
                updates.append({
                    "calc_dir": calc_dir, "event": "retry_did_not_finish",
                    "defect": defect, "charge": charge, "job_id": job_id,
                })

        else:  # static or dfpt
            if is_finished(calc_dir):
                state.mark_completed(calc_dir, converged=None)
                updates.append({
                    "calc_dir": calc_dir, "event": "completed",
                    "defect": defect, "charge": charge, "job_id": job_id,
                })
            else:
                reason = f"Job {job_id} ended without 'Total CPU time used' in OUTCAR"
                state.mark_failed(calc_dir, reason)
                updates.append({
                    "calc_dir": calc_dir, "event": "failed",
                    "defect": defect, "charge": charge, "job_id": job_id,
                    "reason": reason,
                })

    return updates


def build_table(state: StateTracker) -> list[dict]:
    """Build a status table from all entries in state."""
    rows = []
    for calc_dir, entry in state._data.items():
        # Parse components
        stage = _stage_of(calc_dir)
        defect, charge = _parse_calc_dir(calc_dir)
        rows.append({
            "defect": defect,
            "charge": charge,
            "stage": stage,
            "calc_dir": calc_dir,
            "status": entry.get("status", "pending"),
            "job_id": entry.get("job_id"),
            "retry_count": entry.get("retry_count", 0),
            "partition": entry.get("partition"),
            "converged": entry.get("converged"),
        })
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Check SLURM job status and update state")
    parser.add_argument("--infile", default="prepare/in.yaml")
    parser.add_argument("--partitions", default="prepare/partitions.yaml")
    parser.add_argument("--project-root", default=".")
    args = parser.parse_args()

    project_root = os.path.abspath(args.project_root)
    infile_path = _resolve(args.infile, project_root)
    partitions_path = _resolve(args.partitions, project_root)
    output_dir = os.path.join(project_root, "output")
    state_file = os.path.join(output_dir, "status.json")

    if not os.path.isfile(state_file):
        print(json.dumps({
            "status": "error",
            "message": "output/status.json not found. Run 'setup' first.",
        }))
        sys.exit(1)

    try:
        cfg = load_config(infile_path, partitions_path)
    except Exception as exc:
        print(json.dumps({"status": "error", "message": f"Failed to load config: {exc}"}))
        sys.exit(1)

    stages = (
        (["relax"] if cfg.do_relax else [])
        + (["static"] if cfg.do_static else [])
        + (["dfpt"] if cfg.do_dfpt else [])
    )

    state = StateTracker(state_file)
    state.load()

    slurm = SlurmClient()

    try:
        updates = check_finished_jobs(state, slurm, stages)
    except SlurmUnreachableError as exc:
        print(json.dumps({"status": "error", "message": f"SLURM unreachable: {exc}"}))
        sys.exit(1)

    table = build_table(state)

    # Check if everything is done
    all_complete = all(
        row["status"] in ("completed", "failed") for row in table
    ) and bool(table)

    print(json.dumps({
        "status": "ok",
        "updated": updates,
        "table": table,
        "all_complete": all_complete,
    }, indent=2))


if __name__ == "__main__":
    main()
