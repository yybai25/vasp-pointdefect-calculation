# vasp-pointdefect-calculation

Automated VASP point defect calculations on SLURM HPC clusters, with a **Claude Code skill** for AI-assisted workflow management.

## What it does

Given a supercell structure (`prepare/POSCAR`) and a configuration file (`prepare/in.yaml`), this tool:

- Generates defect structures: **vacancies** (`V_Cu`), **interstitials** (`Cu_i`), **substitutions** (`Zn_Sn`)
- Writes all VASP input files: `INCAR`, `KPOINTS`, `POTCAR`, `jobscript`
- Submits and monitors `relax → static → DFPT` jobs via SLURM
- Handles relax non-convergence: backs up `POSCAR`, copies `CONTCAR`, resubmits automatically
- Resumes interrupted runs from `output/status.json`
- Sends email notifications on job completion / failure (optional)

## Installation

```bash
git clone https://github.com/yybai25/vasp-pointdefect-calculation.git
cd vasp-pointdefect-calculation
pip install -e .
```

Dependencies: `pymatgen`, `pyyaml`, `numpy` (installed automatically).

**Must be run on an HPC login node** with SLURM (`sbatch`, `squeue`, `sinfo`) available.

## Quick Start

1. Copy the examples layout to your working directory on the HPC cluster:

```bash
cp -r examples/prepare /path/to/your/project/
```

2. Edit your configuration files:

```bash
# Place your supercell
cp /your/supercell/POSCAR prepare/POSCAR

# Configure defects, INCAR params, POTCAR path, SLURM partitions
vi prepare/in.yaml
vi prepare/partitions.yaml
```

3. Run (classic mode — blocking loop):

```bash
cd /path/to/your/project
python /path/to/vasp-pointdefect-calculation/run.py
```

Or with the installed console script:

```bash
vasp-defect-run
```

## Claude Code Skill Mode

Install the Claude Code skill to let Claude AI drive the workflow interactively:

```bash
# Install as a Claude Code plugin (once GitHub repo is public)
claude plugin install vasp-pointdefect@yybai25/vasp-pointdefect-calculation
```

Then invoke from your calculation directory:

```bash
# First time: generate all directories and write POSCAR/KPOINTS/POTCAR
/vasp-pointdefect setup

# Submit all ready jobs (one dispatch cycle)
/vasp-pointdefect submit

# Check which jobs finished, update status, print table
/vasp-pointdefect status

# status + submit combined (one full poll cycle)
/vasp-pointdefect advance

# Diagnose a specific calculation directory
/vasp-pointdefect debug V_Cu/q-1/relax
```

### Continuous polling

Claude cannot maintain a blocking loop. Use an external loop instead:

```bash
# Option A: shell loop on the login node
while true; do claude -p "/vasp-pointdefect advance"; sleep 60; done

# Option B: SLURM watcher job (ask Claude to generate one)
/vasp-pointdefect setup
# Claude 会帮你生成 watcher.sh SLURM 监控脚本
```

## Configuration

### `prepare/in.yaml`

```yaml
job:
  name: myrun
  exclude: node01     # nodes to exclude (optional)

bulk: true            # also calculate perfect supercell (q=0)

stages:
  relax:  true
  static: true
  dfpt:   false

defects:
  V_Cu:
    charges: [-1, 0, 1, 2]
  Cu_i:
    charges: [0, 1]
    pos: [0.25, 0.25, 0.25]   # fractional coords for interstitial

incar:
  ISPIN:  2
  ENCUT:  520
  NSW:    200
  LCHARG: true        # written as T in INCAR
  LWAVE:  true

kpoints:
  gamma: true
  kppa:  1500

potcar:
  path: /path/to/POT_GGA_PAW_PBE
  Cu: Cu
  Sn: Sn_d

notify:               # omit to disable email
  smtp_server: smtp.example.com
  smtp_port:   465
  sender:      robot@example.com
  password:    mypassword
  recipient:   user@example.com
```

### `prepare/partitions.yaml`

```yaml
global:
  max_total_cores: 320
  poll_interval_seconds: 30
  free_cores_bypass: 256

partitions:
  normal:
    max_cores_per_job: 128
    priority: 1
  gpu4090:
    max_cores_per_job: 128
    priority: -1      # excluded
```

## Directory Layout Created at Runtime

```
prepare/POSCAR          ← your input supercell
defects/
  V_Cu/q-1/
    POSCAR              ← defect structure
    relax/  INCAR KPOINTS POTCAR jobscript OUTCAR ...
    static/
    dfpt/
supercell/              ← bulk (if bulk: true)
  relax/ static/ dfpt/
output/
  auto_submit.log
  status.json           ← job state for resume
```

## NELECT Calculation

`NELECT = sum(ZVAL_i × count_i) − charge`

Charge is read from the directory name: `q-1` → −1, `q2` → +2.
Supercell always uses charge = 0.

## License

MIT — see [LICENSE](LICENSE).
