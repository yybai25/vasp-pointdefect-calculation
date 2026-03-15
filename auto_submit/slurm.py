"""
slurm.py  –  SLURM interaction layer.

Fixes:
  - os.popen / os.system → subprocess.run (no shell injection)
  - os.chdir before sbatch → subprocess cwd parameter
  - Distinguishes "cluster busy" (normal) from "cluster unreachable" (error)
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Timeout for a single SLURM CLI call (seconds)
_CMD_TIMEOUT = 60


class SlurmUnreachableError(RuntimeError):
    """Raised when SLURM commands fail due to network/daemon issues (not full queue)."""


def _run(args: list[str], cwd: str | None = None) -> str:
    """Run a SLURM command and return stdout.  Raises SlurmUnreachableError on failure."""
    try:
        result = subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=_CMD_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise SlurmUnreachableError(f"SLURM command timed out: {' '.join(args)}") from exc
    except FileNotFoundError as exc:
        raise SlurmUnreachableError(f"SLURM command not found: {args[0]}") from exc

    if result.returncode != 0:
        stderr = result.stderr.strip()
        # Distinguish "no jobs" (empty squeue) from real failure
        if result.returncode == 1 and not stderr:
            return result.stdout
        raise SlurmUnreachableError(
            f"SLURM command failed (rc={result.returncode}): {' '.join(args)}\n{stderr}"
        )
    return result.stdout


# ---------------------------------------------------------------------------
# Partition status
# ---------------------------------------------------------------------------

@dataclass
class PartitionStatus:
    name: str
    cores_per_node: int
    idle_nodes: int

    @property
    def free_cores(self) -> int:
        return self.cores_per_node * self.idle_nodes


# ---------------------------------------------------------------------------
# SlurmClient
# ---------------------------------------------------------------------------

class SlurmClient:
    """Thin wrapper around SLURM CLI commands."""

    # ---- partition queries ------------------------------------------------

    def get_partition_status(self, partition: str) -> PartitionStatus:
        """Return cores_per_node and idle_nodes for a partition."""
        # sinfo output per row: cores_per_node  num_nodes  state
        # We sum idle node counts and take first cores_per_node value.
        stdout = _run(["sinfo", "-p", partition, "-h", "--noheader", "-o", "%c %D %t"])
        cores_per_node = 0
        idle_nodes = 0
        for line in stdout.splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            try:
                cpn = int(parts[0])
                n = int(parts[1])
                state = parts[2].lower()
            except ValueError:
                continue
            if cores_per_node == 0:
                cores_per_node = cpn
            if "idle" in state:
                idle_nodes += n
        return PartitionStatus(name=partition, cores_per_node=cores_per_node, idle_nodes=idle_nodes)

    def get_all_partition_statuses(self, exclude: set[str] | None = None) -> dict[str, PartitionStatus]:
        """Return status for every partition visible to sinfo."""
        stdout = _run(["sinfo", "-h", "--noheader", "-o", "%P %c %D %t"])
        statuses: dict[str, PartitionStatus] = {}
        for line in stdout.splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            pname = parts[0].rstrip("*")
            if exclude and pname in exclude:
                continue
            try:
                cpn = int(parts[1])
                n = int(parts[2])
                state = parts[3].lower()
            except ValueError:
                continue
            if pname not in statuses:
                statuses[pname] = PartitionStatus(name=pname, cores_per_node=cpn, idle_nodes=0)
            if "idle" in state:
                statuses[pname].idle_nodes += n
        return statuses

    # ---- job submission ---------------------------------------------------

    def submit_job(self, script_path: str) -> str:
        """Submit a jobscript via sbatch; return the SLURM job ID string."""
        import os
        calc_dir = os.path.dirname(os.path.abspath(script_path))
        script_name = os.path.basename(script_path)
        stdout = _run(["sbatch", script_name], cwd=calc_dir)
        # sbatch prints: "Submitted batch job 12345"
        tokens = stdout.strip().split()
        if tokens:
            return tokens[-1]
        raise SlurmUnreachableError(f"sbatch returned unexpected output: {stdout!r}")

    # ---- job status queries ----------------------------------------------

    def is_job_active(self, job_id: str) -> bool:
        """Return True if job is still in the SLURM queue (running or pending)."""
        try:
            stdout = _run(["squeue", "-j", job_id, "-h", "--noheader", "-o", "%i"])
        except SlurmUnreachableError:
            raise
        return job_id in stdout

    def get_job_cores(self, job_id: str) -> int:
        """Return number of CPUs allocated to job (0 if not found)."""
        try:
            stdout = _run(["squeue", "-j", job_id, "-h", "--noheader", "-o", "%C"])
        except SlurmUnreachableError:
            return 0
        line = stdout.strip()
        if line.isdigit():
            return int(line)
        return 0

    def get_running_cores_by_name(self, job_name: str) -> int:
        """Return total CPUs currently allocated to all running/pending jobs with the given name.

        Uses squeue --name to filter by job name, then sums the %C (allocated CPUs) column.
        Returns 0 on any SLURM error so the caller can continue safely.
        """
        try:
            stdout = _run(["squeue", "--name", job_name, "-h", "--noheader", "-o", "%C"])
        except SlurmUnreachableError:
            return 0
        total = 0
        for line in stdout.splitlines():
            line = line.strip()
            if line.isdigit():
                total += int(line)
        return total

    def cancel_job(self, job_id: str) -> None:
        _run(["scancel", job_id])
        logger.info(f"Cancelled job {job_id}")
