"""
jobscript.py  –  Write SLURM job scripts.

The partition, nodes and ntasks-per-node are passed at write time
(determined by the scheduler), not hard-coded in config.
"""

from __future__ import annotations

import os


class JobscriptWriter:
    """Writes SLURM batch scripts for VASP calculations."""

    def __init__(
        self,
        job_name: str = "vasp",
        exclude_nodes: str = "",
        modules: list[str] | None = None,
    ):
        self.job_name = job_name
        self.exclude_nodes = exclude_nodes
        self.modules = modules or ["vasp-6.3.0-cpu/", "intel/oneapi/"]

    def write(
        self,
        calc_dir: str,
        partition: str,
        nodes: int,
        ntasks_per_node: int,
        filename: str = "jobscript",
    ) -> str:
        """Write jobscript and return its full path."""
        ntasks = nodes * ntasks_per_node
        outpath = os.path.join(calc_dir, filename)
        with open(outpath, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n")
            f.write(f"#SBATCH --partition={partition}\n")
            f.write(f"#SBATCH --job-name={self.job_name}\n")
            f.write(f"#SBATCH --nodes={nodes}\n")
            f.write(f"#SBATCH --ntasks={ntasks}\n")
            f.write(f"#SBATCH --ntasks-per-node={ntasks_per_node}\n")
            if self.exclude_nodes:
                f.write(f"#SBATCH -x {self.exclude_nodes}\n")
            f.write("#SBATCH --mem=0\n")
            f.write("#SBATCH --cpus-per-task=1\n")
            f.write("\n")
            f.write("ulimit -s unlimited\n")
            f.write("module purge\n")
            for mod in self.modules:
                f.write(f"module load {mod}\n")
            f.write("\n")
            f.write(f"mpirun -np {ntasks} vasp_std > {self.job_name}.out 2>&1\n")
        return outpath
