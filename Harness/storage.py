"""Write harness artifacts atomically and verify provenance when resuming offline demo runs."""

from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path

from core import CONFIGS, METRICS, validate_settings

SCHEMA_VERSION = 1
ARTIFACTS = ("trace.json", "requests.jsonl", "summary.json")
SUMMARY_FIELDS = ("run_id", "config", "scenario", "gpu_set", "rho", "seed", "backend",
                  "synthetic", "pods_planned", "pods_running", "requests", *METRICS,
                  "cuda_oom", "restarts", "gpu_utilization", "extender_ms")


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_text(path, text):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    temporary.replace(path)


def write_json(path, value):
    write_text(path, json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def read_json(path):
    # utf-8-sig also accepts files saved with a BOM by Windows editors.
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_csv(path, rows, fields):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    write_text(path, buffer.getvalue())


@contextmanager
def output_lock(out, create=True):
    out = Path(out).resolve()
    if create:
        out.mkdir(parents=True, exist_ok=True)
    if not out.is_dir():
        raise ValueError(f"Output directory does not exist: {out}")
    lock = out / ".harness.lock"
    try:
        handle = lock.open("x", encoding="utf-8")
    except FileExistsError as exc:
        raise ValueError(f"Output is locked: {lock}; check for a running process before removing a stale lock") from exc
    try:
        with handle:
            handle.write(timestamp())
        yield out
    finally:
        lock.unlink()


def run_id(config, seed):
    return f"mock-{config}-s2-{seed}"


def expected_runs(settings):
    return [(run_id(config, seed), config, seed)
            for config in CONFIGS for seed in settings["seeds"]]


def read_experiment(out):
    manifest = read_json(out / "experiment.json")
    if (manifest.get("schema_version") != SCHEMA_VERSION
            or manifest.get("backend") != "mock" or manifest.get("synthetic") is not True):
        raise ValueError("Only this harness's synthetic experiment format is supported")
    validate_settings(manifest["settings"])
    provenance = manifest["provenance"]
    if (provenance["settings"] != manifest["settings"]
            or digest(provenance) != manifest["fingerprint"]):
        raise ValueError("Experiment manifest fingerprint is invalid")
    return manifest


def completed_summary(out, manifest, identifier, config, seed):
    """Return None for an incomplete run; never silently replace a damaged completed run."""
    folder = out / identifier
    if not (folder / "meta.json").exists():
        return None
    meta = read_json(folder / "meta.json")
    identity = dict(run_id=identifier, config=config, seed=seed,
                    fingerprint=manifest["fingerprint"], backend="mock", synthetic=True)
    if any(meta.get(key) != value for key, value in identity.items()):
        raise ValueError(f"Run identity mismatch: {identifier}")
    if meta.get("status") != "completed":
        if meta.get("status") not in ("running", "failed"):
            raise ValueError(f"Unknown run status: {identifier}")
        return None
    checks = meta.get("files", {})
    if set(checks) != set(ARTIFACTS) or any(
        not (folder / name).is_file() or file_hash(folder / name) != checks[name]
        for name in ARTIFACTS
    ):
        raise ValueError(f"Completed run is corrupt: {identifier}; preserve it and choose a new output directory")
    summary = read_json(folder / "summary.json")
    expected = dict(run_id=identifier, config=config, seed=seed, scenario="S2", gpu_set="3gpu",
                    rho=manifest["settings"]["rho"], backend="mock", synthetic=True)
    if set(summary) != set(SUMMARY_FIELDS) or any(summary.get(k) != v for k, v in expected.items()):
        raise ValueError(f"Summary identity/schema mismatch: {identifier}")
    return summary


def load_summaries(out, manifest):
    rows = []
    expected = expected_runs(manifest["settings"])
    unexpected = {p.name for p in out.glob("mock-*") if p.is_dir()} - {r[0] for r in expected}
    if unexpected:
        raise ValueError(f"Unexpected run folders: {sorted(unexpected)}")
    for identifier, config, seed in expected:
        row = completed_summary(out, manifest, identifier, config, seed)
        if row is None:
            raise ValueError(f"Run is incomplete: {identifier}; rerun demo with the original sources/settings")
        rows.append(row)
    return rows
