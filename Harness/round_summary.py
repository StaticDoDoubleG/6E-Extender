"""Collect completed physical GPU rounds into the shared results CSV."""
import csv

from core import plan_gpu_capacity
from storage import output_lock, read_json, write_csv

FIELDS = ("run_id", "config", "scenario", "seed", "rho", "gpu_set", "pods_planned",
          "pods_running", "cuda_oom", "restarts", "requests", "slo_violation_rate",
          "ttft_p95_ms", "tpot_p95_ms", "util_max_min_ratio", "extender_p95_ms")
SCENARIOS = {"s1_deployment": "S1", "s2_load": "S2", "s3_load": "S3", "s5_load": "S5"}


def gpu_set_from_plan(plan):
    devices, _ = plan_gpu_capacity(plan)
    if isinstance(devices, dict) and len(devices) in (2, 3):
        return f"{len(devices)}gpu"
    return None


def summary_row(out, path, meta):
    if meta["run_id"] != path.stem or SCENARIOS[meta["result_kind"]] != meta["scenario"]:
        raise ValueError(f"Inconsistent round identity in {path}")
    gpu_set = meta.get("gpu_set")
    if gpu_set is None:
        plan = out / "raw" / path.stem / "plan.json"
        if plan.is_file():
            gpu_set = gpu_set_from_plan(read_json(plan))
    row = {key: meta[key] for key in ("run_id", "config", "scenario", "seed", "rho", "pods_planned")}
    row["gpu_set"] = gpu_set
    row.update({key: meta["measurements"].get(key) for key in FIELDS[7:]})
    if row["scenario"] == "S3":
        row["pods_running"] = meta["measurements"]["pods_ever_running"]
    if row["scenario"] == "S1":
        for key in ("rho", "requests", "slo_violation_rate", "ttft_p95_ms", "tpot_p95_ms"):
            row[key] = None
    return {key: "" if value is None else str(value) for key, value in row.items()}


def aggregate(out):
    with output_lock(out, create=False):
        folder = out / "meta"
        if not folder.is_dir():
            raise ValueError(f"Missing metadata directory: {folder}")
        dest = out / "summary.csv"
        rows = {}
        if dest.exists():
            with dest.open(encoding="utf-8-sig", newline="") as source:
                reader = csv.DictReader(source)
                if reader.fieldnames != list(FIELDS):
                    raise ValueError(f"Unexpected summary header in {dest}")
                for row in reader:
                    identifier = row["run_id"]
                    if not identifier or identifier in rows or None in row or None in row.values():
                        raise ValueError(f"Invalid or duplicate summary row: {identifier!r}")
                    rows[identifier] = row
        added = existing = ignored = 0
        incomplete = {}
        for path in sorted(folder.glob("*.json")):
            meta = read_json(path)
            if not isinstance(meta, dict):
                raise ValueError(f"Expected metadata object in {path}")
            if meta.get("backend") != "real_gpu" or meta.get("result_kind") not in SCENARIOS:
                ignored += 1
                continue
            if meta["status"] != "completed":
                incomplete[path.stem] = meta["status"]
                continue
            row = summary_row(out, path, meta)
            if path.stem in rows:
                if row != rows[path.stem]:
                    raise ValueError(f"Existing summary conflicts with metadata: {path.stem}")
                existing += 1
            else:
                rows[path.stem] = row
                added += 1
        if added or not dest.exists():
            write_csv(dest, rows.values(), FIELDS)
        return dict(summary=str(dest), added=added, existing=existing, total=len(rows),
                    ignored=ignored, incomplete=incomplete)
