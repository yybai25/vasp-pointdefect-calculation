---
name: vasp-pointdefect
description: >
  Drive VASP point defect calculations on a SLURM HPC cluster. Generates defect
  structures (vacancy / interstitial / substitution), writes VASP input files
  (INCAR, KPOINTS, POTCAR, jobscript), submits and monitors SLURM jobs, handles
  relax convergence retries, and reports calculation status.
  TRIGGER when: user asks about vacancy / interstitial / substitution defect setup,
  NELECT calculation, VASP INCAR parameters for charged defects, SLURM scheduling,
  or when working in a directory containing prepare/in.yaml and prepare/POSCAR.
allowed-tools: Read, Grep, Bash, Write, Edit
argument-hint: setup | status | submit | advance | debug [calc_dir]
---

# VASP Point Defect Calculation Skill

You are an expert assistant for VASP point defect calculations on SLURM HPC clusters.
This skill drives the full workflow through five discrete actions that users invoke
on demand or in an external loop.

---

## Workflow Overview

```
/vasp-pointdefect setup    → generate all defect directories, write POSCAR/KPOINTS/POTCAR
/vasp-pointdefect submit   → write INCAR/jobscript and sbatch all ready jobs (one cycle)
/vasp-pointdefect status   → detect finished SLURM jobs, update status.json, print table
/vasp-pointdefect advance  → status + submit combined (one full poll cycle)
/vasp-pointdefect debug V_Cu/q-1/relax  → diagnose a specific calc dir
```

For continuous polling, use an external loop (do NOT loop inside a single invocation):

```bash
# Option A: manual shell loop on the login node
while true; do claude -p "/vasp-pointdefect advance"; sleep 60; done

# Option B: submit a lightweight SLURM watcher job
sbatch watcher.sh   # see "Creating a watcher job" section below
```

---

## Step 0: Context Gathering (always do this first)

Before executing any action:

1. Read `prepare/in.yaml` with the Read tool to understand the defect configuration.
2. If `output/status.json` exists, read it to understand current state.
3. Identify the project root: the directory containing `prepare/` and `output/`.

```bash
# Verify required files exist
ls prepare/POSCAR prepare/in.yaml prepare/partitions.yaml
```

---

## Action: setup

**Purpose**: Create all defect directories, write POSCAR/KPOINTS/POTCAR for every
directory, and initialize `output/status.json`.

**Prerequisites**: `prepare/POSCAR`, `prepare/in.yaml`, `prepare/partitions.yaml` all exist.

**Run**:
```bash
python scripts/cli_setup.py --infile prepare/in.yaml --partitions prepare/partitions.yaml --project-root .
```

**Interpret output**:
- `status: ok` → report `n_defects`, `n_units`, `stages` to the user.
- `status: error` → read `message`, diagnose and guide the user.

**Common errors and fixes**:
- `POSCAR not found` → user must place their supercell in `prepare/POSCAR`.
- `POTCAR path missing` → set `potcar.path` in `in.yaml` or export `VASP_POTCAR_PATH`.
- `Element X not found in supercell` → check that the defect name matches elements in POSCAR.

---

## Action: status

**Purpose**: Check which SLURM jobs have finished since the last check, update
`output/status.json`, handle relax re-convergence, and print a status table.

**Run**:
```bash
python scripts/cli_status.py --infile prepare/in.yaml --partitions prepare/partitions.yaml --project-root .
```

**Interpret output**:
- `updated` list → newly completed, failed, or retried entries.
- `table` → render as a markdown table for the user:

| Defect | Charge | Stage | Status | Job ID | Retries |
|--------|--------|-------|--------|--------|---------|
| V_Cu   | q-1    | relax | completed | 12345 | 0 |
| V_Cu   | q0     | relax | submitted | 12346 | 0 |

- If `all_complete: true` → report "All calculations finished!"

---

## Action: submit

**Purpose**: For every pending calculation whose previous stage is complete (or
which is the first enabled stage), write INCAR + jobscript and call `sbatch`.

**Run**:
```bash
python scripts/cli_submit.py --infile prepare/in.yaml --partitions prepare/partitions.yaml --project-root .
```

**Interpret output**:
- `submitted` list → show the user what was submitted (calc_dir, job_id, partition, cores).
- `skipped` list → explain why each was skipped (waiting for predecessor, no free cores,
  budget limit).
- `status: error` → SLURM unreachable; tell user to check cluster connectivity.

---

## Action: advance

**Purpose**: One complete poll cycle — runs `status` then `submit` atomically.
Use this when polling externally.

**Run**:
```bash
python scripts/cli_advance.py --infile prepare/in.yaml --partitions prepare/partitions.yaml --project-root .
```

Interpret and present the combined output (status updates + new submissions).
If `all_complete: true`, advise the user to stop the polling loop.

---

## Action: debug

**Purpose**: Inspect a specific calculation directory and diagnose failures.

**Usage**: `/vasp-pointdefect debug V_Cu/q-1/relax`

**Run**:
```bash
python scripts/cli_debug.py --calc-dir V_Cu/q-1/relax --project-root .
```

**Interpret output** — `diagnosis` field contains one of:

| Diagnosis | Meaning | Suggested fix |
|-----------|---------|---------------|
| `converged` | Relax finished successfully | No action needed |
| `not_converged_retrying` | NSW steps used up, CONTCAR copied for retry | Check EDIFFG / IBRION |
| `did_not_finish` | Job killed before completion (OOM / walltime) | Increase memory / walltime |
| `static_finished` | Static/DFPT completed | No action needed |
| `static_failed` | Static/DFPT no `Total CPU time used` | Check OUTCAR for error |
| `missing_outcar` | OUTCAR absent entirely | Job may not have started |
| `nelect_mismatch` | NELECT in INCAR vs computed differ | Check POTCAR / charge dirs |

Additionally read the actual OUTCAR tail:
```bash
# Read last 50 lines of OUTCAR for details
python -c "
import os
f = 'V_Cu/q-1/relax/OUTCAR'
if os.path.isfile(f):
    lines = open(f).readlines()
    print(''.join(lines[-50:]))
else:
    print('OUTCAR not found')
"
```

---

## Safety Rules

- **Never cancel jobs** unless the user explicitly says "cancel all jobs".
- **Never delete** `output/status.json` — it is the single source of truth for resume.
- **Always backup POSCAR** before overwriting on relax retry (cli_status.py does this automatically).
- Do not re-run `setup` if `output/status.json` already has submitted/completed entries
  (it would overwrite directories). Warn the user.
- If SLURM is unreachable, stop and tell the user — do not retry in a loop.

---

## Creating a Watcher Job

Generate a SLURM watcher script that runs the advance loop automatically:

```bash
# Write watcher.sh
cat > watcher.sh << 'EOF'
#!/bin/bash
#SBATCH --job-name=watcher
#SBATCH --partition=normal
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --mem=2G
#SBATCH --time=48:00:00

# Activate your Python environment
# source ~/miniconda3/bin/activate myenv

CALC_DIR=$(pwd)
while true; do
    cd "$CALC_DIR"
    result=$(python scripts/cli_advance.py --infile prepare/in.yaml --partitions prepare/partitions.yaml --project-root .)
    echo "[$(date)] advance result: $result"

    # Check if all complete
    if echo "$result" | python -c "import sys,json; d=json.load(sys.stdin); sys.exit(0 if d.get('all_complete') else 1)"; then
        echo "All calculations complete. Watcher exiting."
        break
    fi
    sleep 60
done
EOF
sbatch watcher.sh
```

---

## Configuration Quick Reference

**`prepare/in.yaml`** key fields:
- `defects`: `V_X` (vacancy), `X_i` (interstitial), `X_Y` (substitution)
- `stages.relax / static / dfpt`: enable/disable stages
- `incar`: VASP parameters (booleans → T/F automatically)
- `kpoints.kppa`: k-points per reciprocal atom (1500 typical for defects)
- `potcar.path`: path to POT_GGA_PAW_PBE directory
- `notify`: SMTP settings for email notifications

**`prepare/partitions.yaml`** key fields:
- `global.max_total_cores`: total core budget for this job name
- `global.free_cores_bypass`: bypass budget when cluster is mostly idle
- `partitions.<name>.priority`: lower = preferred; `-1` = excluded

**NELECT calculation**: `sum(ZVAL_i * count_i) - charge`
- Charge is read from the directory name: `q-1` → charge=-1, `q2` → charge=2
- Supercell (bulk) always uses charge=0

---

## Requirements

- Python with `pymatgen`, `pyyaml`, `numpy` installed
- SLURM (`sbatch`, `squeue`, `sinfo`) available on the current node (HPC login node)
- `prepare/POSCAR`, `prepare/in.yaml`, `prepare/partitions.yaml` present
- POTCAR directory accessible (set `potcar.path` in `in.yaml` or `VASP_POTCAR_PATH` env var)
