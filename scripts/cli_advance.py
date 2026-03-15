#!/usr/bin/env python3
"""
cli_advance.py  -  Advance action for /vasp-pointdefect skill.

Runs one complete poll cycle: checks finished SLURM jobs (status), then
submits all newly-ready calculations (submit).  Equivalent to one iteration
of the original run.py polling loop.

Usage:
    python scripts/cli_advance.py [--infile FILE] [--partitions FILE] [--project-root DIR]

Output: single JSON object on stdout (status: ok | error).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import os


def _resolve(path: str, project_root: str) -> str:
    if os.path.isabs(path):
        return path
    abs_path = os.path.abspath(path)
    if os.path.exists(abs_path):
        return abs_path
    return os.path.join(project_root, path)


def _run_cli(script: str, extra_args: list[str]) -> dict:
    """Run a cli_*.py script as a subprocess and return its parsed JSON output."""
    cmd = [sys.executable, script] + extra_args
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return {"status": "error", "message": f"{script} timed out"}
    except Exception as exc:
        return {"status": "error", "message": f"Failed to run {script}: {exc}"}

    stdout = result.stdout.strip()
    if not stdout:
        stderr = result.stderr.strip()
        return {"status": "error", "message": f"{script} produced no output. stderr: {stderr}"}

    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        return {"status": "error", "message": f"{script} output is not valid JSON: {stdout[:200]}"}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="One poll cycle: check finished jobs then submit ready ones"
    )
    parser.add_argument("--infile", default="prepare/in.yaml")
    parser.add_argument("--partitions", default="prepare/partitions.yaml")
    parser.add_argument("--project-root", default=".")
    args = parser.parse_args()

    scripts_dir = os.path.dirname(os.path.abspath(__file__))
    common_args = [
        "--infile", args.infile,
        "--partitions", args.partitions,
        "--project-root", args.project_root,
    ]

    # Step 1: status check
    status_result = _run_cli(os.path.join(scripts_dir, "cli_status.py"), common_args)
    if status_result.get("status") == "error":
        print(json.dumps({
            "status": "error",
            "phase": "status",
            "message": status_result.get("message"),
        }, indent=2))
        sys.exit(1)

    # Step 2: submit ready jobs
    submit_result = _run_cli(os.path.join(scripts_dir, "cli_submit.py"), common_args)
    if submit_result.get("status") == "error":
        print(json.dumps({
            "status": "error",
            "phase": "submit",
            "message": submit_result.get("message"),
            "status_updates": status_result.get("updated", []),
        }, indent=2))
        sys.exit(1)

    all_complete = status_result.get("all_complete", False)

    print(json.dumps({
        "status": "ok",
        "status_updates": status_result.get("updated", []),
        "table": status_result.get("table", []),
        "submitted": submit_result.get("submitted", []),
        "skipped": submit_result.get("skipped", []),
        "budget_info": submit_result.get("budget_info", {}),
        "all_complete": all_complete,
    }, indent=2))


if __name__ == "__main__":
    main()
