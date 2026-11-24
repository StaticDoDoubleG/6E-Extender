"""Assess S5 G3 from serving-container evidence and the matrix's selected attempts."""
from storage import read_json


def assess_round(meta, records):
    pods = {}
    for name in meta["planned_pods"]:
        state = meta["pods"].get(name) or {}
        record = records.get(name, {})
        uid = state.get("uid")
        matched = (bool(uid) and record.get("uid") == uid
                   and "Container changed during log collection" not in record.get("issues", []))
        containers = record.get("containers", {}) if matched else {}
        ready = meta["ever_ready"].get(name, False)
        log_matches = []
        failures = []
        for container, detail in containers.items():
            log_matches.extend(bool(log["matching_lines"]) for log in detail["logs"].values())
            for instance in ("last_state", "state"):
                ended = detail.get(instance, {}).get("terminated", {})
                reason = ended.get("reason")
                if reason in ("ContainerCannotRun", "StartError") or (
                    not ready and state.get("phase") == "Failed" and instance == "state"
                    and ended.get("exitCode", 0) != 0 and reason not in ("Unknown", "ContainerStatusUnknown")
                ):
                    failures.append(dict(container=container, instance=instance, reason=reason,
                                         exit_code=ended.get("exitCode")))
        complete = (bool(containers) and not record.get("issues")
                    and all("current" in detail["logs"] for detail in containers.values()))
        pods[name] = dict(uid=uid, ever_ready=ready, oom_evidence_complete=complete,
                          observed_cuda_oom_instances=sum(log_matches) if log_matches else None,
                          startup_failures=failures)
    affected = [name for name, p in pods.items() if p["observed_cuda_oom_instances"] or p["startup_failures"]]
    if affected:
        observation = "failure_observed"
    elif (pods and meta["status"] == "completed" and meta.get("oom_evidence", {}).get("complete")
          and meta["measurements"].get("cuda_oom") == 0
          and all(p["ever_ready"] and p["oom_evidence_complete"] for p in pods.values())):
        observation = "zero_confirmed"
    else:
        observation = "inconclusive"
    return dict(observation=observation, affected_pods=affected, pods=pods)


def matrix_g3(out, series_by_config):
    """Use only the latest checkpoint attempt for each formal G3 policy/seed."""
    rounds = {}
    for config in ("b3", "p1", "p2"):
        series = series_by_config.get(config)
        path = out / "series" / (series + ".json") if series else None
        attempts = read_json(path)["rounds"] if path and path.is_file() else {}
        for seed in range(1, 6):
            key = f"{config}-seed-{seed}"
            ids = attempts.get(key, [])
            run_id = ids[-1] if ids else None
            result = "missing"
            if run_id:
                path_meta = out / "meta" / (run_id + ".json")
                meta = read_json(path_meta) if path_meta.is_file() else {}
                result = "incomplete_round"
                if (meta.get("run_id") == run_id and meta.get("scenario") == "S5"
                        and meta.get("backend") == "real_gpu" and meta.get("config") == config
                        and meta.get("seed") == seed and meta.get("status") == "completed"
                        and meta.get("cleanup") == "verified_absent"):
                    result = meta.get("g3", {}).get("observation", "inconclusive")
            rounds[key] = dict(run_id=run_id, observation=result)
    b3 = [r["observation"] for k, r in rounds.items() if k.startswith("b3-")]
    controls = [r["observation"] for k, r in rounds.items() if not k.startswith("b3-")]
    if "failure_observed" in controls or all(r == "zero_confirmed" for r in b3):
        status = "failed"
    elif ("failure_observed" in b3 and all(r in ("failure_observed", "zero_confirmed", "inconclusive") for r in b3)
          and all(r == "zero_confirmed" for r in controls)):
        status = "passed"
    else:
        status = "inconclusive"
    return dict(status=status, rounds=rounds)
