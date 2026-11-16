"""Run one BusyBox Pod against the cluster managed by dev/k3d/k3d.py."""

import json
from pathlib import Path
import subprocess
import time
from uuid import uuid4

from core import dummy_manifest, initial_pods
from storage import read_json, timestamp, write_json

GPU_CONFIG = Path(__file__).resolve().parents[1] / "dev" / "k3d" / "gpus.json"


def kubectl(context, *args, timeout=20, kubeconfig=None):
    flags = ["--kubeconfig", str(kubeconfig)] if kubeconfig else []
    cmd = ["kubectl", *flags, "--context", context, *args]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"Timed out after {timeout}s: {args}") from exc
    if result.returncode:
        raise ValueError(result.stderr.strip() or result.stdout.strip() or f"kubectl failed: {args}")
    return result.stdout.strip()


def ready(resource):
    return any(c["type"] == "Ready" and c["status"] == "True"
               for c in resource.get("status", {}).get("conditions", []))


def wait_for_nodes(call, config, folder):
    expected = {n["gpu"]: str(n["replicas"]) for n in config["nodes"]}
    deadline = time.monotonic() + 120
    while True:
        nodes = json.loads(call("get", "nodes", "-o", "json"))["items"]
        available = {n["metadata"]["labels"].get("sim/gpu"):
                     n["status"].get("allocatable", {}).get("nvidia.com/gpu")
                     for n in nodes if ready(n) and not n["spec"].get("unschedulable")}
        write_json(folder / "nodes.json", nodes)
        if nodes and all(ready(n) for n in nodes) and expected.items() <= available.items():
            return
        if time.monotonic() >= deadline:
            raise ValueError(f"Nodes or simulated GPU slots not ready; see {folder / 'nodes.json'}")
        time.sleep(2)


def ensure_namespace(call, namespace):
    query = ("get", "namespace", namespace, "--ignore-not-found", "-o", "name")
    if not call(*query):
        try:
            call("create", "namespace", namespace)
        except ValueError:
            if not call(*query):
                raise


def delete_run_pods(call, scope, selector):
    call(*scope, "delete", "pods", *selector, "--ignore-not-found", "--timeout=60s", timeout=70)
    if call(*scope, "get", "pods", *selector, "-o", "name"):
        raise ValueError("Run Pod still present after deletion")


def run_smoke(out, run_config=None, template=None, http_port=None, stream=False, rtt_median_ms=None,
              rtt_targets=None):
    backend = run_config.backend if run_config else "k3d"
    config = read_json(GPU_CONFIG) if backend == "k3d" else None
    context = run_config.context if run_config else "k3d-" + config["cluster"]
    namespace = run_config.experiment_namespace if run_config else "exp"
    run_id = ("template-" if template else "smoke-") + uuid4().hex
    if template:
        from pod_template import load_pod_template
        manifest = load_pod_template(template, namespace, run_id, run_config.scheduler_name if run_config else None)
    else:
        manifest = dummy_manifest(initial_pods()[0], "default-scheduler", run_id, namespace)
    name = manifest["metadata"]["name"]
    folder = out / "raw" / run_id
    folder.mkdir(parents=True)
    meta_path = out / "meta" / (run_id + ".json")
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta = dict(run_id=run_id, backend=backend, workload="pod_template" if template else "busybox",
                gpu="simulated" if backend == "k3d" else "physical",
                context=context, namespace=namespace, pod=name,
                scheduler_name=manifest["spec"]["schedulerName"],
                started_at=timestamp(), status="running", cleanup="not_required", errors=[])
    if template:
        meta.update(result_kind="deployment_validation", template_name=template.name)
    if run_config:
        meta["run_config"] = run_config.public_settings()
    if http_port is not None:
        meta["http_request"] = dict(port=http_port, method="POST", path="/completion",
                                    status="not_attempted", http_status=None, elapsed_ms=None, error=None)
        if stream:
            meta["http_request"].update(stream=True, ttft_raw_ms=None, ttft_ms=None,
                                        tpot_ms=None, rtt_median_ms=rtt_median_ms)
    write_json(folder / "manifest.json", manifest)
    write_json(meta_path, meta)
    print(f"Smoke run: {meta_path}", flush=True)

    def call(*args, **kwargs):
        return kubectl(context, *args, kubeconfig=run_config.kubeconfig if run_config else None, **kwargs)

    scope = ("-n", namespace)
    # UUID label also handles a create request whose server reply was lost.
    selector = ("-l", f"harness-run={run_id}")
    attempted = False
    try:
        if backend == "k3d":
            wait_for_nodes(call, config, folder)
            ensure_namespace(call, namespace)
        attempted = True
        call(*scope, "create", "-f", str(folder / "manifest.json"))
        call(*scope, "wait", "--for=condition=Ready", "pod/" + name, "--timeout=120s", timeout=130)
        if http_port is not None:
            from model_request import request_pod
            record = meta["http_request"]
            if rtt_targets is not None:
                from node_rtt import measure_node
                record["rtt_measurement"] = measure_node(call, scope, name, rtt_targets)
                rtt_median_ms = record["rtt_measurement"]["median_ms"]
                record["rtt_median_ms"] = rtt_median_ms
            try:
                record.update(request_pod(run_config, name, http_port, stream, rtt_median_ms))
            except (ValueError, OSError, KeyboardInterrupt) as exc:
                record.update(status="failed", error=str(exc) or type(exc).__name__)
            if record["error"]:
                raise ValueError(record["error"])
    except (OSError, ValueError, KeyError, KeyboardInterrupt) as exc:
        meta["errors"].append(str(exc) or type(exc).__name__)
    finally:
        if http_port is not None and meta["http_request"]["status"] == "not_attempted":
            meta["http_request"]["error"] = "Pod readiness not confirmed: " + " | ".join(meta["errors"])
        if attempted:
            try:
                pods = json.loads(call(*scope, "get", "pods", *selector, "-o", "json"))["items"]
                write_json(folder / "pods.json", pods)
                if len(pods) != 1 or pods[0]["metadata"]["name"] != name:
                    raise ValueError("Expected one matching Pod at observation time")
                pod = pods[0]
                uid = pod["metadata"]["uid"]
                meta.update(uid=uid, phase=pod["status"]["phase"], ready=ready(pod),
                            node=pod["spec"].get("nodeName"))
                events = call(*scope, "get", "events", "--field-selector",
                              f"involvedObject.uid={uid}", "-o", "json")
                write_json(folder / "events.json", json.loads(events))
                if meta["phase"] != "Running" or not meta["ready"] or not meta["node"]:
                    raise ValueError("Pod was not running, ready and assigned to a node")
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
