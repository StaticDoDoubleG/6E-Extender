"""Prepare the initial eight-Pod and insufficient-GPU validation cases for k3d."""

from uuid import uuid4

from core import dummy_manifest, initial_pods
from k3d_smoke import GPU_CONFIG, ensure_namespace, wait_for_nodes
from pod_batch import PERFORMANCE_FIELDS, deploy_batch
from storage import read_json, timestamp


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
