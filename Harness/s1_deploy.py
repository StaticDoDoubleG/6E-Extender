"""Submit one planned S1 round and capture its placement observations."""
from pathlib import Path
from uuid import uuid4

from k3d_deploy import PERFORMANCE_FIELDS, deploy_batch
from pod_template import load_pod_template
from storage import timestamp
from round_summary import gpu_set_from_plan


def deploy_s1(out, cluster, plan, *, run_id=None):
    if plan["scenario"] != "S1" or plan["rho"] is not None:
        raise ValueError("deploy-s1 requires scenario S1 and null rho")
    return deploy_round(out, cluster, plan, run_id=run_id)


def deploy_round(out, cluster, plan, workload=None, *, run_id=None):
    scenario = plan["scenario"]
    run_id = run_id or scenario.lower() + "-" + uuid4().hex
    namespace = cluster.experiment_namespace
    manifests = []
    expected = {}
    for index, pod in enumerate(plan["pods"], start=1):
        name = f"{run_id}-{index}"
        manifest = load_pod_template(Path(pod["template"]), namespace, name, plan["scheduler_name"])
        manifest["metadata"]["labels"]["harness-run"] = run_id
        manifests.append(manifest)
        expected[name] = "ready"
    meta = dict(schema_version=1, result_kind="s1_deployment" if workload is None else "s2_load", backend=cluster.backend,
                gpu="physical", workload="pod_template", run_id=run_id, context=cluster.context,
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
