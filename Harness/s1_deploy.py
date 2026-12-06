"""Build experiment Pod manifests and submit them for batch deployment."""
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from core import positive_number
from pod_batch import PERFORMANCE_FIELDS, deploy_batch
from pod_template import load_pod_template
from storage import timestamp
from round_summary import gpu_set_from_plan


def matrix_round(plan):
    """Formal experiment rounds apply the B2 placement template and the B3 VRAM declaration."""
    return bool(plan.get("s1_matrix") or plan.get("s2_matrix") or plan.get("scenario") in ("S3", "S5"))


def deploy_s1(out, cluster, plan, *, run_id=None):
    if plan["scenario"] != "S1" or plan["rho"] is not None:
        raise ValueError("deploy-s1 requires scenario S1 and null rho")
    return deploy_round(out, cluster, plan, run_id=run_id)


BATCH_GATE = "fdda.io/batch"


def render_round_pod(cluster, plan, pod, run_id, name, rate=None, gated=False):
    namespace = cluster.experiment_namespace
    manifest = load_pod_template(Path(pod["template"]), namespace, name, plan["scheduler_name"])
    manifest["metadata"]["labels"]["harness-run"] = run_id
    if plan["scenario"] == "S5" and pod["ctx"] == 32768:
        args = next(c["args"] for c in manifest["spec"]["containers"] if c["name"] == "llama")
        flag = "-c" if "-c" in args else "--ctx-size"
        if args[args.index(flag) + 1] != "4096":
            raise ValueError("Expected a 4096-context base template")
        args[args.index(flag) + 1] = "32768"
    if (cluster.backend == "k3d" or matrix_round(plan)) and plan["config"] == "b2":
        model = manifest["metadata"]["labels"]["model"]
        spec = manifest["spec"]
        spec.setdefault("topologySpreadConstraints", []).append(dict(
            maxSkew=1, topologyKey="kubernetes.io/hostname", whenUnsatisfiable="DoNotSchedule",
            labelSelector={"matchLabels": {"model": model}}))
        if model == "qwen2.5-3b":
            affinity = spec.setdefault("affinity", {}).setdefault("nodeAffinity", {})
            terms = affinity.setdefault("requiredDuringSchedulingIgnoredDuringExecution",
                                        {"nodeSelectorTerms": [{}]})["nodeSelectorTerms"]
            for term in terms:
                term.setdefault("matchExpressions", []).append(dict(
                    key="nvidia.com/gpu.product", operator="In", values=[
                        "NVIDIA-GeForce-RTX-3070-SHARED", "NVIDIA-GeForce-RTX-3050-SHARED"]))
    if (cluster.backend == "k3d" or matrix_round(plan)) and plan["config"] == "b3":
        server = next((c for c in manifest["spec"]["containers"] if c["name"] == "llama"), None)
        if server is None:
            raise ValueError("The B3 model template requires a container named llama")
        for field in ("requests", "limits"):
            server.setdefault("resources", {}).setdefault(field, {})["fdda.io/vram-mib"] = str(pod["vram_mib"])
    if plan["scenario"] in ("S2", "S3", "S5"):
        # Contract C: the Extender reads each Pod's planned request rate (req/s).
        # S3 arrivals pass the rate of their create event; others use the round plan.
        rate = plan["requests_per_second"][pod["name"]] if rate is None else rate
        rate = positive_number(rate, f"rate[{pod['name']}]")
        manifest["metadata"]["annotations"] = {**manifest["metadata"].get("annotations", {}),
                                               "fdda.io/request-rate": format(Decimal(repr(float(rate))), "f")}
    if gated:
        # Hold the Pod until the whole batch exists, so P2 sees every pending Pod.
        manifest["spec"].setdefault("schedulingGates", []).append({"name": BATCH_GATE})
    if plan.get("allowed_nodes"):
        spec = manifest["spec"]
        if spec.get("nodeName"):
            raise ValueError("A node-pinned template bypasses scheduler selection")
        affinity = spec.setdefault("affinity", {}).setdefault("nodeAffinity", {})
        required_key = "requiredDuringSchedulingIgnoredDuringExecution"
        required = affinity.get(required_key)
        base_terms = [{}] if required is None else [
            term for term in required["nodeSelectorTerms"]
            if term.get("matchFields") or term.get("matchExpressions")
        ]
        # Terms are ORed. Keep the template constraints in each single-node term.
        affinity[required_key] = {"nodeSelectorTerms": [
            {**term, "matchFields": [
                *term.get("matchFields", []),
                dict(key="metadata.name", operator="In", values=[node]),
            ]}
            for term in base_terms for node in plan["allowed_nodes"]
        ]}
    return manifest


def deploy_round(out, cluster, plan, workload=None, *, run_id=None):
    scenario = plan["scenario"]
    run_id = run_id or scenario.lower() + "-" + uuid4().hex
    namespace = cluster.experiment_namespace
    manifests = []
    expected = {}
    for index, pod in enumerate(plan["pods"], start=1):
        name = f"{run_id}-{index}"
        # S2/S3/S5 initial Pods are released together for every configuration.
        manifest = render_round_pod(cluster, plan, pod, run_id, name, gated=scenario != "S1")
        manifests.append(manifest)
        expected[name] = "ready"
    meta = dict(schema_version=1, result_kind="s1_deployment" if workload is None else scenario.lower() + "_load", backend=cluster.backend,
                gpu="physical" if cluster.backend == "real_gpu" else "simulated",
                workload="pod_template", run_id=run_id, context=cluster.context,
                namespace=namespace, scheduler_name=plan["scheduler_name"], scenario=scenario, rho=plan["rho"],
                gpu_set=gpu_set_from_plan(plan),
                config=plan["config"], seed=plan["seed"], profile_sha256=plan["profile_sha256"],
                run_config=cluster.public_settings(), started_at=timestamp(),
                status="running", cleanup="not_required", errors=[], expected=expected,
                planned_pods=dict(zip(expected, plan["pods"])), pods=dict.fromkeys(expected),
                pods_planned=len(expected), observed_at=None,
                measurements=dict.fromkeys(("pods_seen", "pods_running", "pods_ready",
                                            "restarts", *PERFORMANCE_FIELDS)))
    return deploy_batch(out, manifests, expected, meta, cluster, plan=plan, workload=workload)
