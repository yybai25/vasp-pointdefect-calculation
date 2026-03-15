"""
scheduler.py  –  Job submission scheduler.

Core logic:
  - 1 atom in POSCAR  ↔  1 required CPU core
  - Each partition has a max_cores_per_job cap (from partitions.yaml)
  - Submit when a partition has enough free cores
  - Cluster "full" → wait forever (not an error)
  - Cluster "unreachable" → raise SlurmUnreachableError (propagate up)
  - Relax not converged → backup POSCAR, copy CONTCAR→POSCAR, re-queue
  - Per-defect pipeline: each (defect, charge) unit advances through stages
    independently — a unit's static starts as soon as its own relax is done,
    without waiting for other units.
  - Supports resume: already-completed dirs are skipped on startup.
"""

from __future__ import annotations

import logging
import math
import os
import shutil
import time
from collections import deque
from typing import Callable

from auto_submit.config import PartitionConfig
from auto_submit.convergence import backup_poscar, is_finished, is_relax_converged
from auto_submit.notify import NullNotifier
from auto_submit.slurm import PartitionStatus, SlurmClient, SlurmUnreachableError
from auto_submit.state import StateTracker

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def count_atoms_in_poscar(calc_dir: str) -> int:
    """Read POSCAR and return total atom count.

    Handles both VASP4 (counts at line index 5) and VASP5 (counts at line index 6).
    """
    poscar_path = os.path.join(calc_dir, "POSCAR")
    with open(poscar_path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    # VASP5: line 5 = element names (non-integer), line 6 = counts
    # VASP4: line 5 = counts (all integers), no element names line
    try:
        counts = [int(x) for x in lines[5].split()]
    except ValueError:
        counts = [int(x) for x in lines[6].split()]
    return sum(counts)


def _choose_partition(
    required_cores: int,
    partition_configs: dict[str, PartitionConfig],
    statuses: dict[str, PartitionStatus],
) -> tuple[str, int, int, int] | None:
    """Choose the best partition for a job.

    Sort key: priority ascending (lower = preferred), then free_cores descending as tiebreaker.
    Returns (partition_name, nodes, ntasks_per_node, total_cores) or None
    if no partition currently has enough free cores.
    """
    def _sort_key(kv: tuple[str, PartitionStatus]) -> tuple[int, int]:
        pname, status = kv
        pcfg = partition_configs.get(pname)
        pri = pcfg.priority if pcfg else 0
        return (pri, -status.free_cores)   # negate free_cores so larger = sorted earlier

    candidates = sorted(statuses.items(), key=_sort_key)
    for pname, status in candidates:
        pcfg = partition_configs.get(pname)
        if pcfg is None or not pcfg.is_active():
            continue
        if status.cores_per_node == 0:
            continue
        cpn = status.cores_per_node
        # Max whole nodes within the per-job core cap
        max_nodes = math.floor(pcfg.max_cores_per_job / cpn)
        if max_nodes == 0:
            continue  # single node exceeds per-job cap; skip partition
        # Nodes needed to cover required_cores, clamped to max_nodes.
        # This ensures required_cores > max_cores_per_job still submits
        # (using max_nodes) rather than waiting forever.
        # Example: required=512, max=256, cpn=52 → max_nodes=4, nodes=4, total=208
        # Example: required=216, max=256, cpn=52 → nodes=min(5,4)=4,  total=208
        nodes = min(math.ceil(required_cores / cpn), max_nodes)
        ntasks_per_node = cpn
        total_cores = nodes * ntasks_per_node
        # Check free_cores against the actual allocation, not the raw required amount
        if status.free_cores < total_cores:
            continue
        return (pname, nodes, ntasks_per_node, total_cores)
    return None


def _unit_prefix(calc_dir: str) -> str:
    """Return the unit prefix by stripping the trailing stage component.

    Works with both relative and absolute paths:
      'V_Cu/q-1/relax'            → 'V_Cu/q-1'
      '/project/supercell/relax'  → '/project/supercell'
    """
    parent = os.path.dirname(calc_dir)
    return parent if parent else calc_dir


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------


class SubmissionScheduler:
    """
    Per-defect pipeline scheduler.

    Each (defect, charge) unit advances through its stages (relax → static → dfpt)
    independently: as soon as a unit's relax job converges, its static is queued
    immediately without waiting for other units to finish relax.
    """

    def __init__(
        self,
        slurm: SlurmClient,
        state: StateTracker,
        partition_configs: dict[str, PartitionConfig],
        max_total_cores: int = 320,
        poll_interval: int = 10,
        notifier=None,
        job_name: str = "vasp",
        free_cores_bypass: int = 256,
    ):
        self.slurm = slurm
        self.state = state
        self.partition_configs = partition_configs
        self.max_total_cores = max_total_cores
        self.poll_interval = poll_interval
        self.notifier = notifier if notifier is not None else NullNotifier()
        self.job_name = job_name
        self.free_cores_bypass = free_cores_bypass
        self._last_wait_msg: str = ""
        self._last_wait_time: float = 0.0
        self._all_job_ids: set[str] = set()  # every job submitted this run

    def run_pipeline(
        self,
        stages: list[str],
        stage_calc_dirs: dict[str, list[str]],
        prepare_fns: dict[str, Callable[[str, str, int, int], None]],
    ) -> None:
        """
        Run the full per-defect pipeline.

        Args:
            stages:          Ordered list, e.g. ["relax", "static", "dfpt"]
            stage_calc_dirs: {stage: [calc_dir, ...]}
            prepare_fns:     {stage: fn(calc_dir, partition, nodes, ntasks_per_node)}
        """
        # Build calc_dir → stage lookup for all dirs across all stages
        dir_to_stage: dict[str, str] = {d: stage for stage, dirs in stage_calc_dirs.items() for d in dirs}

        # Ensure all state entries exist
        for dirs in stage_calc_dirs.values():
            for d in dirs:
                self.state.ensure_entry(d)

        pending: deque[str] = deque()
        active: dict[str, dict] = {}  # calc_dir → {job_id, cores}

        # Initialise each unit: find which stage to start from (resume-aware)
        seen: set[str] = set()
        for first_dir in stage_calc_dirs[stages[0]]:
            prefix = _unit_prefix(first_dir)
            if prefix in seen:
                continue
            seen.add(prefix)
            self._init_unit(prefix, stages, pending, active)

        n_units = len(seen)
        logger.info(f"[pipeline] {n_units} units × {stages}  |  " f"{len(pending)} pending, {len(active)} resuming")

        while pending or active:
            # ------------------------------------------------------------------
            # Step A: check which active jobs have left the SLURM queue
            # ------------------------------------------------------------------
            finished = [d for d, info in active.items() if not self.slurm.is_job_active(info["job_id"])]
            for calc_dir in finished:
                active.pop(calc_dir)
                stage = dir_to_stage[calc_dir]
                self._handle_finished(stage, calc_dir, pending, stages)

            # ------------------------------------------------------------------
            # Step B: query cluster status (needed for both budget check and
            #         partition selection)
            # ------------------------------------------------------------------
            excluded = {p for p, c in self.partition_configs.items() if not c.is_active()}
            statuses = self.slurm.get_all_partition_statuses(exclude=excluded)
            total_free_cores = sum(s.free_cores for s in statuses.values())

            # ------------------------------------------------------------------
            # Step C: global core budget check
            #   - running_cores comes from squeue (real-time, by job name)
            #   - bypassed when cluster has more than free_cores_bypass idle cores
            # ------------------------------------------------------------------
            running_cores = self.slurm.get_running_cores_by_name(self.job_name)
            if total_free_cores <= self.free_cores_bypass and running_cores >= self.max_total_cores:
                self._log_wait(
                    f"[pipeline] Core budget reached ({running_cores}/{self.max_total_cores}), "
                    f"free cluster cores={total_free_cores} (bypass threshold={self.free_cores_bypass}), waiting..."
                )
                time.sleep(self.poll_interval)
                continue
            if total_free_cores > self.free_cores_bypass:
                logger.debug(
                    f"[pipeline] Cluster has {total_free_cores} free cores "
                    f"(> bypass threshold {self.free_cores_bypass}), skipping budget limit."
                )

            # ------------------------------------------------------------------
            # Step D: nothing left to submit — wait for running jobs
            # ------------------------------------------------------------------
            if not pending:
                if active:
                    time.sleep(self.poll_interval)
                continue

            # ------------------------------------------------------------------
            # Step E: determine required cores for the next pending job
            # ------------------------------------------------------------------
            calc_dir = pending[0]
            stage = dir_to_stage.get(calc_dir)
            if stage is None:
                logger.error(f"[pipeline] Unknown stage for {calc_dir}, skipping.")
                pending.popleft()
                continue

            try:
                required_cores = count_atoms_in_poscar(calc_dir)
            except Exception as exc:
                logger.error(f"[pipeline] Cannot read atom count for {calc_dir}: {exc}")
                pending.popleft()
                self.state.mark_failed(calc_dir, f"Cannot read POSCAR: {exc}")
                continue

            # ------------------------------------------------------------------
            # Step F: choose partition
            # ------------------------------------------------------------------
            result = _choose_partition(required_cores, self.partition_configs, statuses)
            if result is None:
                self._log_wait(
                    f"[{stage}] No partition has enough free cores for {calc_dir} "
                    f"({required_cores} cores needed), waiting..."
                )
                time.sleep(self.poll_interval)
                continue

            partition_name, nodes, ntasks_per_node, total_cores = result

            # ------------------------------------------------------------------
            # Step G: prepare inputs and submit
            # ------------------------------------------------------------------
            pending.popleft()
            defect, charge = self._parse_calc_dir(calc_dir)
            try:
                prepare_fns[stage](calc_dir, partition_name, nodes, ntasks_per_node)
                job_id = self.slurm.submit_job(os.path.join(calc_dir, "jobscript"))
            except Exception as exc:
                logger.error(f"[{stage}] Submission failed for {calc_dir}: {exc}")
                self.state.mark_failed(calc_dir, str(exc))
                self.notifier.job_failed(stage, defect, charge, f"提交失败: {exc}")
                continue

            self.state.mark_submitted(calc_dir, job_id, total_cores, partition_name)
            self._all_job_ids.add(job_id)
            active[calc_dir] = {"job_id": job_id, "cores": total_cores}
            logger.info(
                f"[{stage}] Submitted {calc_dir} → job {job_id} "
                f"on {partition_name} ({total_cores} cores, {nodes}×{ntasks_per_node})"
            )
            time.sleep(self.poll_interval)

        logger.info("[pipeline] All calculations finished.")

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    _WAIT_REPEAT_INTERVAL = 600  # re-log identical wait message after 10 min

    def cancel_all_jobs(self) -> None:
        """Cancel every job submitted during this run via scancel."""
        if not self._all_job_ids:
            logger.info("[cancel] No jobs to cancel.")
            return
        logger.info(f"[cancel] Cancelling {len(self._all_job_ids)} job(s): {sorted(self._all_job_ids)}")
        for job_id in sorted(self._all_job_ids):
            try:
                self.slurm.cancel_job(job_id)
            except Exception as exc:
                logger.warning(f"[cancel] Failed to cancel job {job_id}: {exc}")

    def _log_wait(self, msg: str) -> None:
        """Log a waiting message only if it changed or hasn't been logged for 10 min."""
        now = time.monotonic()
        if msg != self._last_wait_msg or (now - self._last_wait_time) >= self._WAIT_REPEAT_INTERVAL:
            logger.info(msg)
            self._last_wait_msg = msg
            self._last_wait_time = now

    def _init_unit(
        self,
        prefix: str,
        stages: list[str],
        pending: deque,
        active: dict,
    ) -> None:
        """Find the current stage for a unit and add it to pending or active."""
        for stage in stages:
            calc_dir = f"{prefix}/{stage}"
            status = self.state.get_status(calc_dir)
            if status == "completed":
                continue  # already done, check next stage
            if status == "submitted":
                entry = self.state.get(calc_dir)
                active[calc_dir] = {
                    "job_id": entry["job_id"],
                    "cores": entry["required_cores"] or 0,
                }
                logger.info(f"[pipeline] Resuming {calc_dir} (job {entry['job_id']})")
                return
            # "pending" or "failed" → queue for submission
            pending.append(calc_dir)
            return
        # All stages already completed for this unit

    @staticmethod
    def _parse_calc_dir(calc_dir: str) -> tuple[str, str]:
        """Extract (name, charge) for logging / notification purposes.

        Works with relative and absolute paths:
          'V_Cu/q-1/relax'            → ('V_Cu', 'q-1')
          '/project/supercell/relax'  → ('supercell', '')
        """
        parent = os.path.dirname(calc_dir)          # e.g. 'V_Cu/q-1' or '/project/supercell'
        charge_or_name = os.path.basename(parent)   # e.g. 'q-1'  or  'supercell'
        if charge_or_name.startswith("q"):
            defect = os.path.basename(os.path.dirname(parent))
            return defect, charge_or_name
        return charge_or_name, ""

    def _handle_finished(
        self,
        stage: str,
        calc_dir: str,
        pending: deque,
        stages: list[str],
    ) -> None:
        """Process a job that has left the SLURM queue."""
        defect, charge = self._parse_calc_dir(calc_dir)
        entry = self.state.get(calc_dir)
        job_id = entry.get("job_id", "unknown")
        partition = entry.get("partition", "unknown")
        prefix = _unit_prefix(calc_dir)
        stage_idx = stages.index(stage)

        def advance() -> None:
            """Queue the next stage for this unit."""
            if stage_idx + 1 < len(stages):
                next_dir = f"{prefix}/{stages[stage_idx + 1]}"
                pending.append(next_dir)
                logger.info(f"[pipeline] {calc_dir} done → queuing {next_dir}")

        if stage == "relax":
            if is_relax_converged(calc_dir):
                self.state.mark_completed(calc_dir, converged=True)
                logger.info(f"[relax] Converged: {calc_dir}")
                self.notifier.job_completed(stage, defect, charge, job_id, partition, converged=True)
                advance()
            elif is_finished(calc_dir):
                # Finished but not converged → continue from CONTCAR
                bak = backup_poscar(calc_dir)
                contcar = os.path.join(calc_dir, "CONTCAR")
                if os.path.isfile(contcar):
                    shutil.copy2(contcar, os.path.join(calc_dir, "POSCAR"))
                    logger.info(
                        f"[relax] Not converged, retrying {calc_dir} " f"(POSCAR backed up to {os.path.basename(bak)})"
                    )
                else:
                    logger.warning(f"[relax] Not converged and no CONTCAR in {calc_dir}, retrying anyway.")
                self.state.mark_retry(calc_dir)
                pending.append(calc_dir)
                self.notifier.job_completed(stage, defect, charge, job_id, partition, converged=False)
            else:
                # Job exited without finishing (killed/OOM?) → retry
                logger.warning(f"[relax] Job ended without finishing for {calc_dir}, retrying.")
                self.state.mark_retry(calc_dir)
                pending.appendleft(calc_dir)

        else:  # static or dfpt
            if is_finished(calc_dir):
                self.state.mark_completed(calc_dir, converged=None)
                logger.info(f"[{stage}] Completed: {calc_dir}")
                self.notifier.job_completed(stage, defect, charge, job_id, partition, converged=None)
                advance()
            else:
                reason = "Job ended without 'Total CPU time used' in OUTCAR"
                self.state.mark_failed(calc_dir, reason)
                logger.warning(f"[{stage}] {reason}: {calc_dir}")
                self.notifier.job_failed(stage, defect, charge, reason)
