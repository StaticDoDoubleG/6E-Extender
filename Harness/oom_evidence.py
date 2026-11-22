"""Collect pre-deletion evidence for the serving containers of an S1 round."""
import json
import re

from storage import write_json, write_text


CUDA_OOM = re.compile(
    r"cudaErrorMemoryAllocation|CUDA_ERROR_OUT_OF_MEMORY|"
    r"(?:\bcuda\b|cudaMalloc\w*|ggml_backend_cuda\w*)[^\n]{0,180}"
    r"(?:out of memory|failed to allocate|memory allocation (?:failed|error))", re.I)


def serving_names(pod):
    containers = pod["spec"]["containers"]
    names = [c["name"] for c in containers if c["name"] == "llama" or
             c.get("resources", {}).get("limits", {}).get("nvidia.com/gpu")]
    if not names and len(containers) == 1:
        return [containers[0]["name"]]
    return names


def collect_oom(scoped, folder, meta):
    evidence = folder / "oom"
    evidence.mkdir()
    selector = "harness-run=" + meta["run_id"]

    def snapshot():
        items = json.loads(scoped("get", "pods", "-l", selector, "-o", "json"))["items"]
        return {p["metadata"]["name"]: p for p in items}

    pods = snapshot()
    records = {}
    observed = 0
    complete = True
    for name in meta["expected"]:
        pod = pods.get(name)
        record = records[name] = dict(containers={}, issues=[])
        if not pod or not serving_names(pod):
            record["issues"].append("Pod or identifiable serving container missing")
            complete = False
            continue
        record["uid"] = pod["metadata"]["uid"]
        statuses = {c["name"]: c for c in pod["status"].get("containerStatuses", [])}
        for container in serving_names(pod):
            status = statuses.get(container, {})
            count = status.get("restartCount")
            state = status.get("state", {})
            last = status.get("lastState", {})
            detail = record["containers"][container] = dict(
                restart_count=count, state=state, last_state=last, logs={},
                oom_killed=any(s.get("terminated", {}).get("reason") == "OOMKilled" for s in (state, last)))
            if count is None or count > 1:
                record["issues"].append(f"{container}: incomplete container history")
            instances = []
            if count:
                instances.append(("previous", ["--previous"]))
            if "running" in state or "terminated" in state:
                instances.append(("current", []))
            else:
                record["issues"].append(f"{container}: current instance has not started")
            for instance, flags in instances:
                try:
                    log = scoped("logs", name, "-c", container, "--timestamps=true", *flags)
                except (ValueError, OSError) as exc:
                    record["issues"].append(f"{container}/{instance}: {exc}")
                    continue
                path = evidence / f"{name}.{container}.{instance}.log"
                write_text(path, log)
                matches = [line for line in log.splitlines() if CUDA_OOM.search(line)]
                detail["logs"][instance] = dict(file=path.name, matching_lines=matches)
                observed += bool(matches)
                if not log.strip():
                    record["issues"].append(f"{container}/{instance}: empty log")
        complete = complete and not record["issues"]
    final = snapshot()
    for name, pod in pods.items():
        if name not in records:
            continue
        def identity(p):
            return (p.get("metadata", {}).get("uid"),
                    [(s["name"], s.get("containerID"), s.get("restartCount"), s.get("state"))
                     for s in p.get("status", {}).get("containerStatuses", [])])
        if identity(pod) != identity(final.get(name, {})):
            records[name]["issues"].append("Container changed during log collection")
            complete = False
    report = dict(complete=complete, observed_cuda_oom_instances=observed, pods=records)
    write_json(evidence / "evidence.json", report)
    meta["oom_evidence"] = dict(file="oom/evidence.json", complete=complete,
                                observed_cuda_oom_instances=observed)
    if complete and meta["backend"] == "real_gpu":
        meta["measurements"]["cuda_oom"] = observed
