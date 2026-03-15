#!/usr/bin/env python3
"""
run.py  –  Entry point for VASP defect calculation automation.

Expected directory layout when invoking:
    ./prepare/in.yaml           VASP + defect configuration (YAML)
    ./prepare/partitions.yaml   Per-partition SLURM config (optional)
    ./prepare/POSCAR            Perfect supercell structure

Output:
    ./defects/                  Calculation directories (POSCAR/INCAR/KPOINTS/...)
    ./output/auto_submit.log    Run log
    ./output/status.json        Job state for resume support

Usage:
    python run.py
    python run.py --infile prepare/in.yaml --partitions prepare/partitions.yaml
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys

from pymatgen.core import Structure

from auto_submit.config import load_config
from auto_submit.defect import DefectBuilder
from auto_submit.incar import IncarWriter
from auto_submit.jobscript import JobscriptWriter
from auto_submit.kpoints import KpointsWriter
from auto_submit.notify import EmailNotifier, NullNotifier
from auto_submit.potcar import PotcarWriter
from auto_submit.scheduler import SubmissionScheduler
from auto_submit.slurm import SlurmClient, SlurmUnreachableError
from auto_submit.state import StateTracker


# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

def _setup_logging(log_file: str = "auto_submit.log") -> None:
    fmt = "[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s"
    logging.basicConfig(
        level=logging.INFO,
        format=fmt,
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
    )


# ---------------------------------------------------------------------------
# Prepare-function factories
# (called by the scheduler right before each job is submitted)
# ---------------------------------------------------------------------------

def make_prepare_relax(incar: IncarWriter, kpoints: KpointsWriter, potcar: PotcarWriter, job: JobscriptWriter):
    def prepare(calc_dir: str, partition: str, nodes: int, ntasks_per_node: int) -> None:
        incar.write(calc_dir)
        kpoints.write(calc_dir)
        potcar.write(calc_dir)
        job.write(calc_dir, partition, nodes, ntasks_per_node)
    return prepare


def make_prepare_static(
    builder: DefectBuilder,
    incar: IncarWriter,
    kpoints: KpointsWriter,
    potcar: PotcarWriter,
    job: JobscriptWriter,
    copy_from_relax: bool = True,
):
    def prepare(calc_dir: str, partition: str, nodes: int, ntasks_per_node: int) -> None:
        # Only copy relax outputs when relax was actually run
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
    return prepare


def make_prepare_dfpt(
    builder: DefectBuilder,
    incar: IncarWriter,
    kpoints: KpointsWriter,
    potcar: PotcarWriter,
    job: JobscriptWriter,
    copy_from_static: bool = True,
):
    def prepare(calc_dir: str, partition: str, nodes: int, ntasks_per_node: int) -> None:
        # Only copy static outputs when static was actually run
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
    return prepare


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="VASP defect calculation automation")
    parser.add_argument("--infile", default="prepare/in.yaml", help="Input configuration YAML (default: prepare/in.yaml)")
    parser.add_argument("--partitions", default="prepare/partitions.yaml", help="Partition config YAML")
    args = parser.parse_args()

    # Resolve all paths to absolute before any os.chdir
    project_root = os.path.abspath(".")
    infile_path = os.path.abspath(args.infile)
    partitions_path = os.path.abspath(args.partitions)
    supercell_path = os.path.join(project_root, "prepare", "POSCAR")
    output_dir = os.path.join(project_root, "output")
    defects_dir = os.path.join(project_root, "defects")
    supercell_calc_dir = os.path.join(project_root, "supercell")  # alongside defects/

    os.makedirs(output_dir, exist_ok=True)
    _setup_logging(os.path.join(output_dir, "auto_submit.log"))
    logger = logging.getLogger("run")

    # -- Load configuration ------------------------------------------------
    logger.info("Loading configuration...")
    cfg = load_config(infile_path, partitions_path)

    if not cfg.partitions:
        logger.warning(
            "No partition config loaded. Create prepare/partitions.yaml to specify per-partition limits. "
            "Using unlimited cores per job as fallback."
        )

    # -- Read supercell structure -------------------------------------------
    if not os.path.isfile(supercell_path):
        logger.error(f"Supercell POSCAR not found: {supercell_path}")
        sys.exit(1)
    supercell = Structure.from_file(supercell_path)

    # -- Build input writers -----------------------------------------------
    incar = IncarWriter(cfg.incar_params)
    kpoints = KpointsWriter(kppa=cfg.kppa, gamma=cfg.gamma,
                            explicit_lines=cfg.kpoints_lines or None)
    potcar = PotcarWriter(cfg.potcar_base_path, cfg.elem_map)
    job = JobscriptWriter(cfg.job_name, cfg.exclude_nodes, cfg.modules)

    # -- Set up defect builder and state -----------------------------------
    builder = DefectBuilder(
        defects=cfg.defects,
        defect_positions=cfg.defect_positions,
        do_relax=cfg.do_relax,
        do_static=cfg.do_static,
        do_dfpt=cfg.do_dfpt,
    )
    state = StateTracker(os.path.join(output_dir, "status.json"))
    state.load()

    # -- Create directory structure ----------------------------------------
    # Supercell dirs are created BEFORE chdir so they land alongside defects/
    if cfg.do_bulk:
        logger.info("Creating supercell (bulk) directories...")
        builder.build_supercell_dirs(supercell_calc_dir, supercell_path)

    os.makedirs(defects_dir, exist_ok=True)
    os.chdir(defects_dir)
    logger.info("Creating defect directories and structures...")
    builder.make_directories()
    builder.build_structures(supercell)

    # Write KPOINTS and POTCAR for all dirs upfront (they don't change)
    all_dirs: list[str] = []
    for stage in (["relax"] if cfg.do_relax else []) + (["static"] if cfg.do_static else []) + (["dfpt"] if cfg.do_dfpt else []):
        all_dirs.extend(builder.get_stage_dirs(stage))          # relative paths inside defects/
        if cfg.do_bulk:
            all_dirs.append(os.path.join(supercell_calc_dir, stage))  # absolute path
    kpoints.write(all_dirs)
    potcar.write(all_dirs)

    # -- Build email notifier (optional) -----------------------------------
    if cfg.notify.is_valid():
        notifier = EmailNotifier(
            smtp_server=cfg.notify.smtp_server,
            smtp_port=cfg.notify.smtp_port,
            sender=cfg.notify.sender,
            password=cfg.notify.password,
            recipient=cfg.notify.recipient,
        )
        logger.info(f"Email notifications enabled → {cfg.notify.recipient}")
    else:
        notifier = NullNotifier()
        logger.info("Email notifications disabled (no 'notify' section in in.yaml).")

    # -- Set up SLURM client and scheduler ---------------------------------
    slurm = SlurmClient()
    scheduler = SubmissionScheduler(
        slurm=slurm,
        state=state,
        partition_configs=cfg.partitions,
        max_total_cores=cfg.max_total_cores,
        poll_interval=cfg.poll_interval,
        notifier=notifier,
        job_name=cfg.job_name,
        free_cores_bypass=cfg.free_cores_bypass,
    )

    # -- Signal handlers: cancel all submitted jobs on Ctrl+C or scancel --
    def _on_signal(signum, *_):
        sig_name = signal.Signals(signum).name
        logger.info(f"Received {sig_name} — cancelling all submitted jobs and exiting...")
        scheduler.cancel_all_jobs()
        sys.exit(1)

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    try:
        # Build stage list and per-stage inputs in order
        stages: list[str] = []
        stage_calc_dirs: dict[str, list[str]] = {}
        prepare_fns: dict = {}

        bulk_dirs = builder.get_supercell_stage_dirs(supercell_calc_dir) if cfg.do_bulk else {}

        if cfg.do_relax:
            stages.append("relax")
            stage_calc_dirs["relax"] = builder.get_stage_dirs("relax") + bulk_dirs.get("relax", [])
            prepare_fns["relax"] = make_prepare_relax(incar, kpoints, potcar, job)

        if cfg.do_static:
            stages.append("static")
            stage_calc_dirs["static"] = builder.get_stage_dirs("static") + bulk_dirs.get("static", [])
            prepare_fns["static"] = make_prepare_static(builder, incar, kpoints, potcar, job,
                                                          copy_from_relax=cfg.do_relax)

        if cfg.do_dfpt:
            stages.append("dfpt")
            stage_calc_dirs["dfpt"] = builder.get_stage_dirs("dfpt") + bulk_dirs.get("dfpt", [])
            prepare_fns["dfpt"] = make_prepare_dfpt(builder, incar, kpoints, potcar, job,
                                                         copy_from_static=cfg.do_static)

        logger.info("=" * 60)
        logger.info(f"PIPELINE: {' → '.join(stages)}")
        logger.info("Each defect advances to its next stage independently.")
        logger.info("=" * 60)
        scheduler.run_pipeline(stages, stage_calc_dirs, prepare_fns)

    except SlurmUnreachableError as exc:
        logger.critical(f"SLURM cluster is unreachable: {exc}")
        logger.critical("Aborting. Re-run the script to resume from the last checkpoint.")
        sys.exit(1)

    logger.info("All stages completed successfully.")
    completed_stages = (
        (["relax"] if cfg.do_relax else [])
        + (["static"] if cfg.do_static else [])
        + (["dfpt"] if cfg.do_dfpt else [])
    )
    notifier.all_stages_done(completed_stages)


if __name__ == "__main__":
    main()
