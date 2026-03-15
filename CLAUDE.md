# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Project Does

Automates VASP defect calculations on a Linux HPC cluster with SLURM. Given a supercell structure and an `in.yaml` config, it generates defect structures (vacancy / interstitial / substitution), writes all VASP input files, and submits relax → static → dfpt jobs to SLURM with intelligent per-defect pipeline scheduling.

## How to Run

```bash
python run.py                                             # reads prepare/in.yaml + prepare/partitions.yaml
python run.py --infile prepare/in.yaml --partitions prepare/partitions.yaml
```

Must be run **on the HPC login node** with SLURM (`sbatch`, `squeue`, `sinfo`) available.

## Key Dependencies

- `pymatgen` — structure I/O, KPOINTS generation, POTCAR reading (ZVAL for NELECT)
- `pyyaml` — parse `in.yaml` and `partitions.yaml`
- `numpy`

## Project Structure

```
run.py                       Entry point; orchestrates the pipeline
auto_submit/                 Core library (no user-editable files)
  config.py                  Parses in.yaml + partitions.yaml → AppConfig dataclass
  incar.py                   IncarWriter: writes INCAR with NELECT via pymatgen Potcar.ZVAL
  kpoints.py                 KpointsWriter: auto-density or explicit KPOINTS
  potcar.py                  PotcarWriter: concatenates element POTCARs; falls back to default_potcar.py
  default_potcar.py          DEFAULT_POTCAR_MAP: built-in PBE pseudopotential recommendations
  jobscript.py               JobscriptWriter: writes SLURM batch scripts
  defect.py                  DefectBuilder: generates defect structures, manages dirs
  slurm.py                   SlurmClient: subprocess-based SLURM wrappers
  convergence.py             is_relax_converged / is_finished / backup_poscar
  state.py                   StateTracker: atomic JSON persistence for resume
  scheduler.py               SubmissionScheduler: per-defect pipeline dispatch loop
  notify.py                  EmailNotifier / NullNotifier: SMTP email notifications
examples/                    Example calculation (also used for local testing)
  prepare/
    in.yaml                  VASP + defect configuration (YAML)
    partitions.yaml          Per-partition SLURM scheduling config
    POSCAR                   Perfect supercell structure (input)
  defects/                   Auto-generated calculation directories
  output/
    auto_submit.log          Run log
    status.json              Job state for resume support
  test_setup.py              Local test: verifies directory/POSCAR generation
```

When deploying a real calculation, copy the `examples/` layout to your working directory on the HPC cluster, place your supercell in `prepare/POSCAR`, edit `prepare/in.yaml` and `prepare/partitions.yaml`, then run `python /path/to/run.py` from that directory.

## in.yaml Format

```yaml
job:
  name: myrun
  exclude: node01,node02   # comma-separated nodes to exclude

bulk: true                 # also run supercell (bulk) at q=0; dirs: supercell/<stage>/

stages:
  relax:  true             # run relax stage
  static: true             # run static stage
  dfpt:   false            # run DFPT stage (optional)

defects:
  V_Cu:
    charges: [-1, 0, 1, 2]
  Cu_i:
    charges: [0, 1]
    pos: [0.25, 0.25, 0.25]  # fractional coords for interstitial

incar:
  ISPIN:  2
  ENCUT:  400
  NSW:    200
  LCHARG: true             # written as T in INCAR
  LWAVE:  false            # written as F in INCAR

kpoints:
  gamma: true
  kppa:  1500

potcar:
  path: /path/to/POT_GGA_PAW_PBE   # or set VASP_POTCAR_PATH env var
  # Element overrides (optional); built-in defaults cover all elements.
  Cu: Cu
  Sn: Sn_d

notify:                    # omit entire section to disable email
  smtp_server: smtp.example.com
  smtp_port:   465
  sender:      robot@example.com
  password:    mypassword  # or use env var VASP_NOTIFY_PASSWORD
  recipient:   user@example.com
```

YAML booleans (`true`/`false`) are automatically written as `T`/`F` in INCAR.
Set `VASP_POTCAR_PATH` environment variable as an alternative to `potcar.path`.
Most elements have built-in POTCAR defaults (`default_potcar.py`); only override when needed.

## partitions.yaml Format

```yaml
global:
  max_total_cores: 320        # max cores this script may occupy simultaneously
  poll_interval_seconds: 30
  free_cores_bypass: 256      # bypass max_total_cores when cluster idle cores exceed this

partitions:
  normal:
    max_cores_per_job: 128
    priority: 1               # lower = preferred; -1 = excluded
  compute2:
    max_cores_per_job: 256
    priority: 2
  gpu4090:
    max_cores_per_job: 128
    priority: -1              # excluded: never submit here
```

**Partition exclusion**: set `priority: -1` OR `max_cores_per_job: 0`.
**Partition selection**: sorted by `priority` ascending, ties broken by `free_cores` descending.

## Architecture: Per-Defect Pipeline Scheduling

The core loop in `scheduler.py:SubmissionScheduler.run_pipeline()`:

1. **Required cores** = total atom count from POSCAR (1 atom = 1 core), clamped to partition's `max_cores_per_job`. If atom count exceeds every partition's limit, the job is submitted at the partition's maximum rather than waiting forever.
2. **Node/core allocation** — `nodes = ceil(required_cores / cores_per_node)`, then clamped so `nodes × cpn ≤ max_cores_per_job`. The free-core check uses the actual allocation (`nodes × cpn`), not the raw atom count, to avoid spurious waits.
3. **Global budget check** — `running_cores` queried live from `squeue --name <job_name>`:
   - If total idle cores across all active partitions > `free_cores_bypass` → skip budget limit
   - Otherwise, wait if `running_cores >= max_total_cores`
4. **Partition selection** — `sinfo` polled each cycle; partition chosen by priority then free cores
5. Cluster **full** → waits; repeated "waiting" log lines are **deduplicated** (same message printed only once until it changes). Cluster **unreachable** → raises `SlurmUnreachableError` → script exits

**Per-defect pipeline**: each `(defect, charge)` unit advances through its stages independently. As soon as one unit's relax converges, its static is immediately queued — without waiting for other units to finish relax.

```
V_Cu/q-1:  relax ──────────────► static ──► dfpt
V_Cu/q0:   relax ──► static ──────────────► dfpt
Zn_Sn/q0:  relax ──► static ──► dfpt
           (each unit advances independently)
```

**Relax convergence**: if a relax job finishes without `reached required accuracy` in OUTCAR, the script backs up POSCAR (`POSCAR.bak.N`), copies CONTCAR → POSCAR, and resubmits automatically until converged.

**Static/DFPT completion**: detected by `Total CPU time used` in OUTCAR.

**Resume**: on restart, `output/status.json` is loaded; each unit resumes from its current stage.

**Skipping stages**: stages can be enabled/disabled independently. If `relax: false`, the static stage writes its own INCAR/KPOINTS/POTCAR/jobscript directly from `prepare/POSCAR` — no copy from a relax dir is attempted. Same logic applies when `static: false` and only `dfpt` runs.

**Graceful shutdown**: SIGINT (Ctrl+C) and SIGTERM both trigger `scheduler.cancel_all_jobs()`, which runs `scancel` for every job ID submitted in this script run, then exits. This ensures cluster resources are freed when the script is killed via `scancel <run_job_id>` or keyboard interrupt.

## Email Notifications

Configured via `notify` section in `in.yaml`. Sends one email per job event:
- Job completed (relax: converged or retrying; static/dfpt: finished)
- Job failed (submission error or OUTCAR incomplete)
- All stages done (summary)

Password can be stored in the `VASP_NOTIFY_PASSWORD` environment variable instead of plaintext in `in.yaml`. If `notify` section is absent, notifications are silently skipped.

## NELECT Calculation

`incar.py:_calc_nelect(calc_dir)` reads `POTCAR` (must exist before INCAR is written) and `POSCAR`, computes `sum(ZVAL_i * count_i)`, then subtracts the charge from the parent directory name (`q-1`, `q0`, `q2`, etc.). For supercell (bulk) paths where the parent dir is not `q…`, charge defaults to 0.

**VASP4 vs VASP5 POSCAR**: VASP5 has element names at line index 5 and atom counts at index 6; VASP4 has atom counts at index 5 (no element-name line). Both `_calc_nelect` and `count_atoms_in_poscar` auto-detect the format by attempting to parse line 5 as integers and falling back to line 6 on `ValueError`.

## Directory Layout Created at Runtime

```
defects/
  <defect>/q<charge>/POSCAR          # defect structure
  <defect>/q<charge>/defect_info.json
  <defect>/q<charge>/relax/          # INCAR KPOINTS POTCAR jobscript OUTCAR ...
  <defect>/q<charge>/static/
  <defect>/q<charge>/dfpt/
supercell/                           # bulk (if bulk: true); alongside defects/, not inside
  relax/
  static/
  dfpt/
```

`run.py` resolves all paths to absolute before calling `os.chdir(defects_dir)`; modules use absolute paths for `output/` and relative paths inside `defects/`.
