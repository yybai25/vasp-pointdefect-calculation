"""
config.py  –  Load and validate all configuration.

Parses `in.yaml` (main config) and `partitions.yaml` (partition limits).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# Helper: robust file reading (kept for backward use in other modules)
# ---------------------------------------------------------------------------

def read_file_lines(path: str) -> list[str]:
    for encoding in ["utf-8", "gbk", "utf-16", "latin-1", "cp1252"]:
        try:
            with open(path, "r", encoding=encoding) as f:
                return f.readlines()
        except UnicodeDecodeError:
            continue
    raise ValueError(f"Unable to decode '{path}' with any supported encoding.")


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class PartitionConfig:
    name: str
    max_cores_per_job: int  # 0 → excluded
    priority: int = 0       # lower = higher priority; -1 → excluded; ties broken by free_cores

    def is_active(self) -> bool:
        return self.max_cores_per_job > 0 and self.priority != -1


@dataclass
class NotifyConfig:
    smtp_server: str = ""
    smtp_port: int = 465
    sender: str = ""
    password: str = ""
    recipient: str = ""

    def is_valid(self) -> bool:
        return bool(self.smtp_server and self.sender and self.password and self.recipient)


@dataclass
class AppConfig:
    # INCAR parameters (raw key→value strings, ready to write to INCAR)
    incar_params: dict[str, str] = field(default_factory=dict)

    # Job script settings
    job_name: str = "vasp"
    exclude_nodes: str = ""
    modules: list[str] = field(default_factory=lambda: ["vasp-6.3.0-cpu/", "intel/oneapi/"])

    # Defect definitions: {"V_Cu": ["-1", "0", "1"], ...}
    defects: dict[str, list[str]] = field(default_factory=dict)
    defect_positions: dict[str, list[float]] = field(default_factory=dict)
    do_relax: bool = False
    do_static: bool = False
    do_dfpt: bool = False
    do_bulk: bool = False   # also run supercell (bulk) calculation at q=0

    # KPOINTS
    kppa: int = 1500
    gamma: bool = True
    kpoints_lines: list[str] = field(default_factory=list)

    # POTCAR
    potcar_base_path: str = ""
    elem_map: dict[str, str] = field(default_factory=dict)

    # Partition configs (from partitions.yaml)
    partitions: dict[str, PartitionConfig] = field(default_factory=dict)
    max_total_cores: int = 320
    poll_interval: int = 30
    free_cores_bypass: int = 256  # bypass max_total_cores when total free cores > this

    # Email notification (optional)
    notify: NotifyConfig = field(default_factory=NotifyConfig)


# ---------------------------------------------------------------------------
# YAML value → INCAR string  (bool→T/F, numbers→str, strings→str)
# ---------------------------------------------------------------------------

def _to_incar_str(value) -> str:
    """Convert a YAML-parsed Python value to its VASP INCAR string form."""
    if isinstance(value, bool):
        return "T" if value else "F"
    return str(value)


# ---------------------------------------------------------------------------
# in.yaml parser
# ---------------------------------------------------------------------------

def _parse_in_yaml(path: str, cfg: AppConfig) -> None:
    try:
        import yaml  # type: ignore
    except ImportError:
        raise ImportError("PyYAML is required. Install with: pip install pyyaml")

    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)

    if not data:
        return

    # ---- job ----
    job = data.get("job") or {}
    cfg.job_name = str(job.get("name", cfg.job_name))
    cfg.exclude_nodes = str(job.get("exclude", cfg.exclude_nodes))
    if "modules" in job:
        cfg.modules = [str(m) for m in job["modules"]]

    # ---- stages ----
    stages = data.get("stages") or {}
    cfg.do_relax = bool(stages.get("relax", False))
    cfg.do_static = bool(stages.get("static", False))
    cfg.do_dfpt = bool(stages.get("dfpt", False))
    if not (cfg.do_relax or cfg.do_static):
        raise ValueError("'stages' must enable at least 'relax' or 'static'.")

    # ---- bulk ----
    cfg.do_bulk = bool(data.get("bulk", False))

    # ---- defects ----
    for name, ddata in (data.get("defects") or {}).items():
        charges = [str(c) for c in (ddata.get("charges") or [])]
        if not charges:
            raise ValueError(f"Defect '{name}' has no charges defined.")
        cfg.defects[name] = charges
        if "pos" in ddata:
            cfg.defect_positions[name] = [float(x) for x in ddata["pos"]]

    # ---- incar ----
    for key, value in (data.get("incar") or {}).items():
        cfg.incar_params[str(key)] = _to_incar_str(value)

    # ---- kpoints ----
    kpts = data.get("kpoints") or {}
    cfg.gamma = bool(kpts.get("gamma", cfg.gamma))
    cfg.kppa = int(kpts.get("kppa", cfg.kppa))

    # ---- potcar ----
    potcar = data.get("potcar") or {}
    cfg.potcar_base_path = str(potcar.get("path", cfg.potcar_base_path))
    for key, value in potcar.items():
        if key != "path":
            cfg.elem_map[str(key)] = str(value)

    # Fallback: POTCAR path from environment variable
    if not cfg.potcar_base_path:
        cfg.potcar_base_path = os.environ.get("VASP_POTCAR_PATH", "")

    # ---- notify ----
    notify = data.get("notify") or {}
    cfg.notify.smtp_server = str(notify.get("smtp_server", ""))
    cfg.notify.smtp_port = int(notify.get("smtp_port", 465))
    cfg.notify.sender = str(notify.get("sender", ""))
    cfg.notify.password = str(notify.get("password", ""))
    cfg.notify.recipient = str(notify.get("recipient", ""))

    # Fallback: notify password from environment variable
    if not cfg.notify.password:
        cfg.notify.password = os.environ.get("VASP_NOTIFY_PASSWORD", "")


# ---------------------------------------------------------------------------
# partitions.yaml parser
# ---------------------------------------------------------------------------

def _parse_partitions_yaml(path: str, cfg: AppConfig) -> None:
    try:
        import yaml  # type: ignore
    except ImportError:
        raise ImportError("PyYAML is required. Install with: pip install pyyaml")

    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)

    if not data:
        return

    global_cfg = data.get("global", {})
    cfg.max_total_cores = global_cfg.get("max_total_cores", cfg.max_total_cores)
    cfg.poll_interval = global_cfg.get("poll_interval_seconds", cfg.poll_interval)
    cfg.free_cores_bypass = global_cfg.get("free_cores_bypass", cfg.free_cores_bypass)

    if "modules" in global_cfg:
        cfg.modules = global_cfg["modules"]

    for pname, pdata in (data.get("partitions") or {}).items():
        cfg.partitions[pname] = PartitionConfig(
            name=pname,
            max_cores_per_job=pdata.get("max_cores_per_job", 0),
            priority=pdata.get("priority", 0),
        )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def load_config(infile: str = "prepare/in.yaml", partitions_yaml: str = "prepare/partitions.yaml") -> AppConfig:
    cfg = AppConfig()

    if not os.path.isfile(infile):
        raise FileNotFoundError(f"Config file not found: {infile}")
    _parse_in_yaml(infile, cfg)

    if os.path.isfile(partitions_yaml):
        _parse_partitions_yaml(partitions_yaml, cfg)

    return cfg
