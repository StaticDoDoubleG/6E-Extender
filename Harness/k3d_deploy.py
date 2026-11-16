"""Validate the initial eight-Pod deployment on the simulated GPU cluster."""

import json
import time
from uuid import uuid4

from core import dummy_manifest, initial_pods
from k3d_smoke import GPU_CONFIG, delete_run_pods, ensure_namespace, kubectl, wait_for_nodes
from storage import read_json, timestamp, write_json

PERFORMANCE_FIELDS = ("cuda_oom", "requests", "slo_violation_rate", "ttft_p95_ms",
                      "tpot_p95_ms", "util_max_min_ratio", "extender_p95_ms")


def pod_observation(pod):
    status = pod.get("status", {})
    conditions = {c["type"]: c for c in status.get("conditions", [])}
    scheduled = conditions.get("PodScheduled", {})
    readiness = conditions.get("Ready", {}).get("status")
    containers = status.get("containerStatuses", [])
    return dict(uid=pod["metadata"]["uid"], phase=status.get("phase"),
                node=pod["spec"].get("nodeName"),
                ready={"True": True, "False": False}.get(readiness),
                scheduled=scheduled.get("status"), reason=scheduled.get("reason"),
                message=scheduled.get("message"),
                restarts=sum(c["restartCount"] for c in containers) if containers else None)


def snapshot(call, selector, folder, meta, expected):
    pods = json.loads(call("get", "pods", *selector, "-o", "json"))["items"]
    write_json(folder / "pods.json", pods)
    rows = {p["metadata"]["name"]: pod_observation(p) for p in pods}
    if rows.keys() - expected.keys():
        raise ValueError("Unexpected Pod in run label selection")
    meta["pods"] = {name: rows.get(name) for name in expected}
    metrics = meta["measurements"]
    metrics.update(pods_seen=len(rows), pods_running=sum(r["phase"] == "Running" for r in rows.values()),
                   pods_ready=sum(r["ready"] is True for r in rows.values()))
    metrics["restarts"] = (sum(r["restarts"] for r in rows.values())
                           if rows.keys() == expected.keys() and
                           all(r["restarts"] is not None for r in rows.values()) else None)
    meta["observed_at"] = timestamp()
    for name, target in expected.items():
        row = rows.get(name)
        if not row:
            return False
        if target == "ready":
            if not (row["ready"] and row["phase"] == "Running" and row["node"]):
                return False
        elif not (row["phase"] == "Pending" and row["node"] is None and row["scheduled"] == "False"
                  and row["reason"] == "Unschedulable" and "Insufficient nvidia.com/gpu" in (row["message"] or "")):
            return False
    return True


def run_deployment(out, insufficient_gpu=False, run_config=None):
    config = read_json(GPU_CONFIG)
    context = run_config.context if run_config else "k3d-" + config["cluster"]
    run_id = "deploy-" + uuid4().hex
    namespace = run_config.experiment_namespace if run_config else "exp"
    manifests = [dummy_manifest(pod, "default-scheduler", run_id, namespace) for pod in initial_pods()]
    expected = {m["metadata"]["name"]: "ready" for m in manifests}
    if insufficient_gpu:
        # A single Pod must fit on one node, even when the cluster has more slots in total.
        limit = 1 + max(n["replicas"] for n in config["nodes"])
        resources = manifests[-1]["spec"]["containers"][0]["resources"]
        for key in ("requests", "limits"):
            resources[key]["nvidia.com/gpu"] = limit
        expected[manifests[-1]["metadata"]["name"]] = "insufficient_gpu"
    meta = dict(schema_version=1, result_kind="deployment_validation", backend="k3d",
                gpu="simulated", workload="busybox", run_id=run_id, context=context,
                namespace=namespace, scheduler_name="default-scheduler",
                case="insufficient_gpu" if insufficient_gpu else "initial_eight",
                started_at=timestamp(), status="running", cleanup="not_required", errors=[],
                expected=expected, pods=dict.fromkeys(expected), pods_planned=len(expected),
                observed_at=None, measurements=dict.fromkeys(("pods_seen", "pods_running",
                "pods_ready", "restarts", *PERFORMANCE_FIELDS)))
    if run_config:
        meta["run_config"] = run_config.public_settings()
    def prepare(call, folder):
        wait_for_nodes(call, config, folder)
        ensure_namespace(call, namespace)

    return deploy_batch(out, manifests, expected, meta, run_config, prepare=prepare)


def deploy_batch(out, manifests, expected, meta, run_config, prepare=None, plan=None, workload=None):
    run_id, namespace, context = meta["run_id"], meta["namespace"], meta["context"]
    folder = out / "raw" / run_id
    folder.mkdir(parents=True)
    meta_path = out / "meta" / (run_id + ".json")
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    scope = ("-n", namespace)
    selector = ("-l", "harness-run=" + run_id)
    if plan is not None:
        write_json(folder / "plan.json", plan)
    manifest_path = folder / "manifest.json"
    write_json(manifest_path, dict(apiVersion="v1", kind="List", items=manifests))
    write_json(meta_path, meta)
    print(f"Deployment run: {meta_path}", flush=True)

    def call(*args, **kwargs):
        return kubectl(context, *args, kubeconfig=run_config.kubeconfig if run_config else None, **kwargs)

    def scoped(*args):
        return call(*scope, *args)

    attempted = False
    try:
        if prepare:
            prepare(call, folder)
        attempted = True
        scoped("create", "-f", str(manifest_path))
        deadline = time.monotonic() + 120
        while not snapshot(scoped, selector, folder, meta, expected):
            if time.monotonic() >= deadline:
                if workload is not None:
                    break
                raise ValueError("Expected Pod conditions not observed within 120s")
            time.sleep(2)
        if workload is not None:
            workload(folder, meta, call, scope)
            snapshot(scoped, selector, folder, meta, expected)
    except (OSError, ValueError, KeyError, KeyboardInterrupt) as exc:
        meta["errors"].append(str(exc) or type(exc).__name__)
    finally:
        if attempted:
            try:
                if meta["errors"]:
                    snapshot(scoped, selector, folder, meta, expected)
                events = []
                for row in meta["pods"].values():
                    if row:
                        result = scoped("get", "events", "--field-selector",
                                        "involvedObject.uid=" + row["uid"], "-o", "json")
                        events.extend(json.loads(result)["items"])
                write_json(folder / "events.json", events)
            except (OSError, ValueError, KeyError, KeyboardInterrupt) as exc:
                meta["errors"].append(str(exc) or type(exc).__name__)
            finally:
                try:
                    delete_run_pods(call, scope, selector)
                    meta["cleanup"] = "verified_absent"
                except (OSError, ValueError, KeyboardInterrupt) as exc:
                    meta["cleanup"] = "unverified"
                    meta["errors"].append(str(exc) or type(exc).__name__)
        meta.update(status="failed" if meta["errors"] else "completed", finished_at=timestamp())
        write_json(meta_path, meta)
    if meta["errors"]:
        raise ValueError(f"{meta_path}: " + " | ".join(meta["errors"]))
    return meta
