"""Read-only checks for the configured cluster and optional serving endpoints."""

import json
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

from k3d_smoke import GPU_CONFIG, ready
from kube_client import kubectl
from storage import read_json


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_gpu(nodes, backend):
    eligible = [n for n in nodes if ready(n) and not n["spec"].get("unschedulable")]
    slots = {n["metadata"]["name"]: int(n["status"].get("allocatable", {}).get("nvidia.com/gpu", 0))
             for n in eligible}
    require(any(v > 0 for v in slots.values()), "No Ready, schedulable node advertises GPU slots")
    if backend == "k3d":
        expected = read_json(GPU_CONFIG)["nodes"]
        available = {(n["metadata"]["labels"].get("sim/gpu"), slots[n["metadata"]["name"]]) for n in eligible}
        require(all((n["gpu"], n["replicas"]) in available for n in expected) and all(ready(n) for n in nodes),
                "Expected k3d GPU labels, slot counts or Ready nodes missing")
    return f"Advertised GPU slots: {slots}"


def check_deployment(call, namespace, name):
    obj = json.loads(call("-n", namespace, "get", "deployment", name, "-o", "json"))
    status = obj.get("status", {})
    require(status.get("observedGeneration") == obj["metadata"]["generation"]
            and status.get("updatedReplicas", 0) > 0
            and status.get("availableReplicas", 0) == status.get("replicas", 0)
            and status.get("updatedReplicas") == status.get("replicas"),
            "Scheduler Deployment rollout is not available")
    return f"{namespace}/{name} available"


def server_json(base, path):
    with urlopen(base.rstrip("/") + path, timeout=5) as response:
        return json.load(response)


def preflight(config, scheduler=None, server=None, model=None):
    if model and not server:
        raise ValueError("--model requires --server-url")
    if server:
        url = urlsplit(server)
        require(url.scheme in ("http", "https") and url.hostname and url.username is None
                and not url.query and not url.fragment, "Expected HTTP(S) server base URL without credentials")
    if scheduler:
        require(scheduler.count("/") == 1 and all(scheduler.split("/")),
                "--scheduler-deployment expects NAMESPACE/NAME")
    checks = []

    def call(*args):
        return kubectl(config.context, *args, kubeconfig=config.kubeconfig)

    def check(name, probe):
        try:
            detail = probe()
        except (ValueError, TypeError, KeyError, OSError, URLError) as exc:
            checks.append(dict(check=name, status="failed", detail=str(exc)))
            return False
        checks.append(dict(check=name, status="passed", detail=detail))
        return True

    def permission(verb, resource, ns):
        answer = call("auth", "can-i", verb, resource, "-n", ns)
        require(answer == "yes", f"Permission denied: {verb} {resource} in {ns}")
        return answer

    def namespace(ns):
        if not call("get", "namespace", ns, "--ignore-not-found", "-o", "name"):
            require(call("auth", "can-i", "create", "namespaces") == "yes", "Missing namespace and create permission")
            return "Namespace can be created during deployment"
        return ns

    def identity():
        user = call("auth", "whoami", "-o", "jsonpath={.status.userInfo.username}")
        require(user and user != "system:anonymous", "No authenticated identity")
        return user

    if check("api_identity", identity):
        check("gpu_nodes", lambda: check_gpu(json.loads(call("get", "nodes", "-o", "json"))["items"], config.backend))
        exp = config.experiment_namespace
        if config.backend == "k3d":
            check("experiment_namespace", lambda: namespace(exp))
        else:
            # RoleBindings can allow namespaced operations without access to Namespace objects.
            check("experiment_pod_list", lambda: str(len(json.loads(call("-n", exp, "get", "pods", "-o", "json"))["items"])))
        for verb, resource in (("create", "pods"), ("get", "pods"), ("list", "pods"), ("watch", "pods"),
                               ("delete", "pods"), ("list", "events"), ("get", "pods/log")):
            check(f"{exp}: {verb} {resource}", lambda: permission(verb, resource, exp))
        if config.backend == "real_gpu":
            ns = config.harness_namespace
            check(f"{ns}: create pods", lambda: permission("create", "pods", ns))
        if scheduler:
            check("scheduler_deployment", lambda: check_deployment(call, *scheduler.split("/")))
    elif scheduler:
        checks.append(dict(check="scheduler_deployment", status="skipped", detail="API authentication failed"))
    if not scheduler:
        checks.append(dict(check="scheduler_deployment", status="skipped", detail="No deployment supplied"))
    if server:
        def health():
            body = server_json(server, "/health")
            require(isinstance(body, dict) and body.get("status") == "ok", "Server did not report ok")
            return "ok"
        check("server_health", health)
    else:
        checks.append(dict(check="server_health", status="skipped", detail="No server URL supplied"))
    if model:
        def served_model():
            ids = [item["id"] for item in server_json(server, "/v1/models")["data"]]
            require(model in ids, "Expected model missing from /v1/models")
            return model
        check("served_model", served_model)
    else:
        checks.append(dict(check="served_model", status="skipped", detail="No model ID supplied"))
    return dict(**config.public_settings(), passed=all(c["status"] != "failed" for c in checks), checks=checks)
