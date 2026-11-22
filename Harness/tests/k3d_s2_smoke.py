"""Live S2 transport check against two CPU-only fixtures in local k3d."""
import json
from pathlib import Path
import sys

HARNESS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HARNESS))

from run_config import RunConfig
from k3d_smoke import ensure_namespace
from kube_client import kubectl
from s2_load import run_s2


def main():
    cluster = RunConfig("k3d", "k3d-gpu-sim", "exp", "team-eval", None)
    ensure_namespace(lambda *args: kubectl(cluster.context, *args), cluster.experiment_namespace)
    template = Path(__file__).with_name("k3d_s2_server.yaml").resolve()
    names = ["fixture-1", "fixture-2"]
    plan = dict(scenario="S2", config="smoke", seed=1, rho=0.5,
                scheduler_name="default-scheduler", warmup_s=2, measure_s=5,
                profile_sha256=None, requests_per_second={name: 2 for name in names},
                pods=[dict(name=name, template=str(template)) for name in names])
    out = HARNESS / "outputs/k3d-s2-smoke"
    meta = run_s2(out, cluster, plan, 8080)
    folder = out / "raw" / meta["run_id"]
    trace = json.loads((folder / "trace.json").read_text())
    rows = [json.loads(line) for line in (folder / "requests.jsonl").read_text().splitlines()]
    measured = [r for r in rows if r["stage"] == "measure"]
    if (meta["cleanup"] != "verified_absent" or meta["measurements"]["pods_ready"] != 2
            or sorted(r["request_id"] for r in rows) != list(range(len(trace)))
            or not 0 < len(measured) < len(rows)
            or {r["pod"] for r in measured} != set(names)
            or meta["measurements"]["requests"] != len(measured)
            or any(r["status"] != "ok" or r["http_status"] != 200
                   or r["ttft_raw_ms"] is None or r["tpot_ms"] != 1 for r in rows)):
        raise SystemExit(f"S2 smoke failed. Inspect {folder}")
    print(f"PASS: {len(rows)} responses, {len(measured)} measured, two Pods cleaned up")


if __name__ == "__main__":
    main()
