"""Build one experiment round without contacting Kubernetes."""
from collections import defaultdict
import random

from core import CONFIGS, MODELS, positive_number, request_rates, validate_seeds
from pod_template import load_pod_template
from storage import file_hash, read_json


def profile_capacity(rows, gpus):
    groups = defaultdict(dict)
    if not isinstance(rows, list):
        raise ValueError("Expected an array of profile rows")
    for row in rows:
        if row["gpu"] not in gpus or row["ctx"] != 4096:
            continue
        model, peers = row["model"], row["corunners"]
        if model not in MODELS or not isinstance(peers, list) or len(peers) > 3 or any(p not in MODELS for p in peers):
            raise ValueError("Invalid profile model or corunners")
        group = tuple(sorted([model, *peers]))
        speeds = groups[row["gpu"], group]
        if model in speeds:
            raise ValueError(f"Duplicate profile row for {model} in {group}")
        if row.get("cap_rps") is None:
            # No silent fallback to the old tok_per_s / 256 definition.
            raise ValueError(f"Profile lacks cap_rps: {row['gpu']} {group} {model}")
        speeds[model] = positive_number(row["cap_rps"], f"{row['gpu']} {group} {model} cap_rps")
    peaks = {}
    for gpu in gpus:
        for model in MODELS:
            if (gpu, (model,)) not in groups:
                raise ValueError(f"Missing solo profile: {gpu} {model} ctx=4096")
        for (device, group), speeds in groups.items():
            if device == gpu:
                if set(group) != set(speeds):
                    raise ValueError(f"Incomplete corunner measurements: {gpu} {group}")
                peaks[gpu] = max(peaks.get(gpu, 0), sum(speeds[m] for m in group))
    return peaks, {m: groups["rtx3070", (m,)][m] for m in MODELS}


def plan_round(cluster, path, *, config_override=None, seed_override=None, s1_matrix=False,
               s2_matrix=False, rho_override=None):
    settings = read_json(path)
    if config_override is not None:
        settings['config'] = config_override
    if seed_override is not None:
        settings['seed'] = seed_override
    if rho_override is not None:
        settings['rho'] = rho_override
    config, scenario, seed = settings["config"], settings["scenario"], settings["seed"]
    validate_seeds([seed])
    if settings.get("backend", cluster.backend) != cluster.backend:
        raise ValueError("Round settings and run config specify different backends")
    local_trial = cluster.backend == "k3d"
    if s1_matrix and (cluster.backend != "real_gpu" or scenario != "S1"):
        raise ValueError("S1 matrix measurement requires a real GPU S1 plan")
    if s2_matrix and (cluster.backend != "real_gpu" or scenario != "S2"):
        raise ValueError("S2 matrix measurement requires a real GPU S2 plan")
    if local_trial and settings.get("backend") != "k3d":
        raise ValueError("Local trials require explicit k3d round settings")
    if local_trial and scenario == "S2" and config not in ("p1", "p2"):
        raise ValueError("Local S2 round trials require p1 or p2")
    if config not in CONFIGS or scenario not in ("S1", "S2", "S3", "S5"):
        raise ValueError("Expected a known configuration and S1 or S2")
    if scenario in ("S3", "S5") and (local_trial or settings["rho"] != 0.6):
        raise ValueError("S3/S5 require real GPU settings and rho 0.6")
    scheduler = f"sched-{config}"
    if cluster.scheduler_name and cluster.scheduler_name != scheduler:
        raise ValueError("Run config scheduler conflicts with round config")
    gpus = settings["gpus"]
    if not isinstance(gpus, list) or "rtx3070" not in gpus or not all(isinstance(g, str) and g for g in gpus) or len(set(gpus)) != len(gpus):
        raise ValueError("Expected distinct profile GPU names including reference GPU rtx3070")
    allowed_nodes = settings.get("allowed_nodes")
    if allowed_nodes is not None and (
        not isinstance(allowed_nodes, list) or len(allowed_nodes) != len(gpus)
        or not all(isinstance(n, str) and n.strip() for n in allowed_nodes)
        or len(set(allowed_nodes)) != len(allowed_nodes)
    ):
        raise ValueError("allowed_nodes must list one distinct Kubernetes node per configured GPU")
    profile = (path.parent / settings["profile"]).resolve()
    rows = read_json(profile)
    peaks, solo = profile_capacity(rows, gpus)
    warmup = positive_number(settings["warmup_s"], "warmup_s", allow_zero=True)
    # S3 ends one mean interval after its last seeded event.
    measure = 0 if scenario == "S3" else positive_number(settings["measure_s"], "measure_s", allow_zero=scenario == "S1")
    pods = []
    if not isinstance(settings["models"], dict):
        raise ValueError("models must map model names to counts and templates")
    for model, spec in settings["models"].items():
        count = spec["count"]
        if model not in MODELS or type(count) is not int or count < 1:
            raise ValueError(f"Invalid model/count: {model}")
        template = (path.parent / spec["template"]).resolve()
        load_pod_template(template, cluster.experiment_namespace, "preview", scheduler)
        for index in range(1, count + 1):
            pod = dict(name=f"{model}-{index}", model=model, ctx=4096, template=str(template))
            if local_trial and config == "b3":
                pod["vram_mib"] = max(row["vram_mib"] for row in rows
                                      if row["model"] == model and row["ctx"] == 4096
                                      and not row["corunners"] and row["gpu"] in gpus)
            if (s1_matrix or s2_matrix or scenario in ("S3", "S5")) and config == "b3":
                # The formal B3 declaration uses all GPU types and the 128 MiB margin.
                pod["vram_mib"] = 128 + max(row["vram_mib"] for row in rows
                    if row["model"] == model and row["ctx"] == 4096 and not row["corunners"])
            if scenario == "S5" and model == "qwen2.5-3b":
                pod["ctx"] = 32768
            pods.append(pod)
    if not pods:
        raise ValueError("Round requires at least one Pod")
    rng = random.Random(f"pod-order:{seed}")
    pods.sort(key=lambda p: p["name"])
    rng.shuffle(pods)
    rho = settings["rho"]
    if scenario == "S1" and rho is not None:
        raise ValueError("S1 requires null rho")
    rates = request_rates(pods, solo, sum(peaks.values()), rho) if scenario != "S1" else {}
    plan = dict(execution="plan-only", **{**cluster.public_settings(), "scheduler_name": scheduler},
                config=config, scenario=scenario, seed=seed, rho=rho, **({"s1_matrix": True} if s1_matrix else {}),
                **({"s2_matrix": True} if s2_matrix else {}), warmup_s=warmup,
                measure_s=measure, profile=str(profile), profile_sha256=file_hash(profile),
                gpu_capacity_rps=peaks, capacity_rps=sum(peaks.values()), pods=pods,
                requests_per_second=rates, **({"allowed_nodes": allowed_nodes} if allowed_nodes else {}))

    if scenario in ("S3", "S5"):
        if not allowed_nodes:
            raise ValueError("S3/S5 require an allowed node for each GPU")
        plan["node_gpus"] = dict(zip(allowed_nodes, gpus))
    if scenario == "S3":
        from scenario_plan import plan_churn
        plan_churn(plan, settings, solo)
    if scenario == "S5":
        from scenario_plan import b3_overflow_example
        solo_vram = {(r["gpu"], r["model"], r["ctx"]): r["vram_mib"] for r in rows if not r["corunners"]}
        for pod in pods:
            pod["profile_vram_mib"] = {node: solo_vram[gpu, pod["model"], pod["ctx"]]
                                       for node, gpu in zip(allowed_nodes, gpus)}
        plan["b3_overflow_example"] = b3_overflow_example(plan, rows)
    return plan


def plans_for_fingerprint(plans):
    """Keep the original serialized key for hashes of resumable S1 experiments."""
    return [{("nightly_s1" if key == "s1_matrix" else key): value for key, value in plan.items()}
            for plan in plans]
