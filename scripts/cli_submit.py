#!/usr/bin/env python3
"""
cli_submit.py  -  Submit action for /vasp-pointdefect skill.

Identifies pending calculations whose previous stage is complete (or which
are the first enabled stage), selects a partition, writes INCAR + jobscript,
and calls sbatch for each.

Usage:
    python scripts/cli_submit.py [--infile FILE] [--partitions FILE] [--project-root DIR]

Output: single JSON object on stdout (status: ok | error).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from auto_submit.config import load_config
from auto_submit.defect import DefectBuilder
from auto_submit.incar import IncarWriter
from auto_submit.jobscript import JobscriptWriter
from auto_submit.kpoints import KpointsWriter
from auto_submit.potcar import PotcarWriter
from auto_submit.scheduler import _choose_partition, count_atoms_in_poscar
from auto_submit.slurm import SlurmClient, SlurmUnreachableError
from auto_submit.state import StateTracker


def _resolve(path: str, project_root: str) -> str:
    if os.path.isabs(path):
        return path
    abs_path = os.path.abspath(path)
    if os.path.exists(abs_path):
        return abs_path
    return os.path.join(project_root, path)


def _unit_prefix(calc_dir: str) -> str:
    parent = os.path.dirname(calc_dir)
    return parent if parent else calc_dir


def _parse_calc_dir(calc_dir: str) -> tuple[str, str]:
    parent = os.path.dirname(calc_dir)
    charge_or_name = os.path.basename(parent)
    if charge_or_name.startswith("q"):
        defect = os.path.basename(os.path.dirname(parent))
        return defect, charge_or_name
    return charge_or_name, ""


# ---------------------------------------------------------------------------
# Prepare functions (write INCAR + jobscript right before sbatch)
# ---------------------------------------------------------------------------

def _prepare_relax(
    calc_dir: str, partition: str, nodes: int, ntasks_per_node: int,
    incar: IncarWriter, kpoints: KpointsWriter, potcar: PotcarWriter,
    job: JobscriptWriter,
) -> None:
    incar.write(calc_dir)
    kpoints.write(calc_dir)
    potcar.write(calc_dir)
    job.write(calc_dir, partition, nodes, ntasks_per_node)


def _prepare_static(
    calc_dir: str, partition: str, nodes: int, ntasks_per_node: int,
    incar: IncarWriter, kpoints: KpointsWriter, potcar: PotcarWriter,
    job: JobscriptWriter, builder: DefectBuilder, copy_from_relax: bool,
) -> None:
    if copy_from_relax:
        charge_or_name = os.path.basename(os.path.dirname(calc_dir))
        if charge_or_name.startswith("q"):
            defect = os.path.basename(os.path.dirname(os.path.dirname(calc_dir)))
            builder.copy_relax_to_static(defect, charge_or_name.lstrip("q"))
        else:
            builder.copy_supercell_relax_to_static(os.path.dirname(calc_dir))
    incar.write_static(calc_dir)
    kpoints.write(calc_dir)
    potcar.write(calc_dir)
    job.write(calc_dir, partition, nodes, ntasks_per_node)


def _prepare_dfpt(
    calc_dir: str, partition: str, nodes: int, ntasks_per_node: int,
    incar: IncarWriter, kpoints: KpointsWriter, potcar: PotcarWriter,
    job: JobscriptWriter, builder: DefectBuilder, copy_from_static: bool,
) -> None:
    if copy_from_static:
        charge_or_name = os.path.basename(os.path.dirname(calc_dir))
        if charge_or_name.startswith("q"):
            defect = os.path.basename(os.path.dirname(os.path.dirname(calc_dir)))
            builder.copy_static_to_dfpt(defect, charge_or_name.lstrip("q"))
        else:
            builder.copy_supercell_static_to_dfpt(os.path.dirname(calc_dir))
    incar.write_dfpt(calc_dir)
    kpoints.write(calc_dir)
    potcar.write(calc_dir)
    job.write(calc_dir, partition, nodes, ntasks_per_node)


# ---------------------------------------------------------------------------
# Core logic
# ---------------------------------------------------------------------------

def find_ready_pending(
    state: StateTracker,
    stages: list[str],
    stage_calc_dirs: dict[str, list[str]],
) -> list[tuple[str, str]]:
    """
    Return list of (calc_dir, stage) that are ready to submit:
      - status is "pending" or "failed"
      - AND their predecessor stage (if any) is "completed"
    """
    dir_to_stage: dict[str, str] = {
        d: stage for stage, dirs in stage_calc_dirs.items() for d in dirs
    }

    # Group all dirs by unit prefix
    all_dirs = [d for dirs in stage_calc_dirs.values() for d in dirs]
    prefixes: dict[str, set[str]] = {}
    for d in all_dirs:
        prefix = _unit_prefix(d)
        prefixes.setdefault(prefix, set()).add(d)

    ready = []
    for prefix in sorted(prefixes.keys()):
        for stage in stages:
            calc_dir = f"{prefix}/{stage}" if not prefix.endswith(stage) else prefix
            # Reconstruct the expected path
            candidate = os.path.join(prefix, stage)
            if candidate not in dir_to_stage:
                continue
            status = state.get_status(candidate)
            if status == "completed":
                continue  # move to next stage
            if status in ("pending", "failed"):
                ready.append((candidate, stage))
                break  # only queue first non-completed stage per unit
            # "submitted" → unit is busy, don't advance
            break

    return ready


def main() -> None:
    parser = argparse.ArgumentParser(description="Submit ready VASP jobs to SLURM")
    parser.add_argument("--infile", default="prepare/in.yaml")
    parser.add_argument("--partitions", default="prepare/partitions.yaml")
    parser.add_argument("--project-root", default=".")
    args = parser.parse_args()

    project_root = os.path.abspath(args.project_root)
    infile_path = _resolve(args.infile, project_root)
    partitions_path = _resolve(args.partitions, project_root)
    output_dir = os.path.join(project_root, "output")
    state_file = os.path.join(output_dir, "status.json")
    supercell_calc_dir = os.path.join(project_root, "supercell")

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

    stages: list[str] = (
        (["relax"] if cfg.do_relax else [])
        + (["static"] if cfg.do_static else [])
        + (["dfpt"] if cfg.do_dfpt else [])
    )

    # Build writer objects
    incar = IncarWriter(cfg.incar_params)
    kpoints = KpointsWriter(kppa=cfg.kppa, gamma=cfg.gamma,
                            explicit_lines=cfg.kpoints_lines or None)
    potcar = PotcarWriter(cfg.potcar_base_path, cfg.elem_map)
    job = JobscriptWriter(cfg.job_name, cfg.exclude_nodes, cfg.modules)
    builder = DefectBuilder(
        defects=cfg.defects,
        defect_positions=cfg.defect_positions,
        do_relax=cfg.do_relax,
        do_static=cfg.do_static,
        do_dfpt=cfg.do_dfpt,
    )

    # Build stage_calc_dirs — must chdir to defects_dir for relative paths
    defects_dir = os.path.join(project_root, "defects")
    os.chdir(defects_dir)

    stage_calc_dirs: dict[str, list[str]] = {}
    bulk_dirs: dict[str, list[str]] = {}
    if cfg.do_bulk:
        bulk_dirs = builder.get_supercell_stage_dirs(supercell_calc_dir)

    for stage in stages:
        dirs = builder.get_stage_dirs(stage)
        if cfg.do_bulk and stage in bulk_dirs:
            dirs = dirs + bulk_dirs[stage]
        stage_calc_dirs[stage] = dirs

    state = StateTracker(state_file)
    state.load()

    slurm = SlurmClient()

    # Get cluster status
    try:
        excluded = {p for p, c in cfg.partitions.items() if not c.is_active()}
        statuses = slurm.get_all_partition_statuses(exclude=excluded)
    except SlurmUnreachableError as exc:
        print(json.dumps({"status": "error", "message": f"SLURM unreachable: {exc}"}))
        sys.exit(1)

    # Check global core budget
    total_free_cores = sum(s.free_cores for s in statuses.values())
    running_cores = slurm.get_running_cores_by_name(cfg.job_name)
    budget_ok = (
        total_free_cores > cfg.free_cores_bypass
        or running_cores < cfg.max_total_cores
    )

    submitted = []
    skipped = []

    if not budget_ok:
        ready = find_ready_pending(state, stages, stage_calc_dirs)
        for calc_dir, stage in ready:
            skipped.append({
                "calc_dir": calc_dir,
                "reason": f"global budget reached ({running_cores}/{cfg.max_total_cores} cores used)",
            })
        print(json.dumps({
            "status": "ok",
            "submitted": submitted,
            "skipped": skipped,
            "budget_info": {
                "running_cores": running_cores,
                "max_total_cores": cfg.max_total_cores,
                "total_free_cores": total_free_cores,
            },
        }, indent=2))
        return

    ready = find_ready_pending(state, stages, stage_calc_dirs)

    for calc_dir, stage in ready:
        # Get atom count for partition selection
        try:
            required_cores = count_atoms_in_poscar(calc_dir)
        except Exception as exc:
            state.mark_failed(calc_dir, f"Cannot read POSCAR: {exc}")
            skipped.append({"calc_dir": calc_dir, "reason": f"Cannot read POSCAR: {exc}"})
            continue

        # Choose partition
        result = _choose_partition(required_cores, cfg.partitions, statuses)
        if result is None:
            skipped.append({
                "calc_dir": calc_dir,
                "reason": f"No partition has enough free cores ({required_cores} needed)",
            })
            continue

        partition_name, nodes, ntasks_per_node, total_cores = result

        # Prepare input files
        try:
            if stage == "relax":
                _prepare_relax(calc_dir, partition_name, nodes, ntasks_per_node,
                               incar, kpoints, potcar, job)
            elif stage == "static":
                _prepare_static(calc_dir, partition_name, nodes, ntasks_per_node,
                                incar, kpoints, potcar, job, builder, cfg.do_relax)
            elif stage == "dfpt":
                _prepare_dfpt(calc_dir, partition_name, nodes, ntasks_per_node,
                              incar, kpoints, potcar, job, builder, cfg.do_static)
        except Exception as exc:
            state.mark_failed(calc_dir, f"Prepare failed: {exc}")
            skipped.append({"calc_dir": calc_dir, "reason": f"Prepare failed: {exc}"})
            continue

        # Submit
        try:
            job_id = slurm.submit_job(os.path.join(calc_dir, "jobscript"))
        except Exception as exc:
            state.mark_failed(calc_dir, f"sbatch failed: {exc}")
            skipped.append({"calc_dir": calc_dir, "reason": f"sbatch failed: {exc}"})
            continue

        state.mark_submitted(calc_dir, job_id, total_cores, partition_name)
        submitted.append({
            "calc_dir": calc_dir,
            "stage": stage,
            "job_id": job_id,
            "partition": partition_name,
            "cores": total_cores,
            "nodes": nodes,
            "ntasks_per_node": ntasks_per_node,
        })

    print(json.dumps({
        "status": "ok",
        "submitted": submitted,
        "skipped": skipped,
        "budget_info": {
            "running_cores": running_cores,
            "max_total_cores": cfg.max_total_cores,
            "total_free_cores": total_free_cores,
        },
    }, indent=2))


if __name__ == "__main__":
    main()
