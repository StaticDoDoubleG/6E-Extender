"""Run the S2 load matrix (3 GPU at three load levels, reduced 2 GPU at rho 0.9) with resumable checkpoints."""
import argparse
from pathlib import Path
import subprocess

from core import CONFIGS, plan_gpu_capacity, validate_seeds
from extender_metrics import ledger_clear
from kube_client import kubectl
from preflight import preflight
from round_plan import plan_round, plans_for_fingerprint
from run_config import load_run_config
from run_s1_matrix import MODES, check_nodes, empty_namespace, find_bash, switch
from series import run_series
from storage import digest, file_hash, output_lock, read_json, write_json

ROOT = Path(__file__).resolve().parent
FULL, REDUCED = ROOT / "round.s2.full.json", ROOT / "round.s2.reduced.json"
# Proposal 8.2: S2 at rho 0.3/0.6/0.9 on three GPUs, and rho 0.9 only on the reduced configuration.
CONDITIONS = ((FULL, 0.3), (FULL, 0.6), (FULL, 0.9), (REDUCED, 0.9))


def series_name(prefix, settings, rho, config):
    return f"{prefix}-{settings.stem.split('.')[-1]}-rho{round(rho * 10):02d}-{config}"


def main(scenario="S2"):
    conditions = CONDITIONS if scenario == "S2" else ((ROOT / f"round.{scenario.lower()}.full.json", 0.6),)
    parser = argparse.ArgumentParser(description=f"Plan or execute the {scenario} load matrix")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--run-config", type=Path, default=None)
    parser.add_argument("--configs", nargs="+", choices=CONFIGS, default=list(CONFIGS))
    parser.add_argument("--seeds", nargs="+", type=int, default=list(range(1, 6)))
    parser.add_argument("--http-port", type=int, default=8080, help="Model server port in the Pod template")
    parser.add_argument("--rtt-targets", type=Path, help="Node-to-IP JSON used to correct TTFT by RTT")
    parser.add_argument("--execute", action="store_true", help="Submit Pods, send load and perform node mode changes")
    mode_options = parser.add_mutually_exclusive_group()
    mode_options.add_argument("--mode-hook", type=Path, help="Operator executable accepting CONFIG ACTION")
    mode_options.add_argument("--bash-path", type=Path, help="Bash executable for the B2/B3 infrastructure scripts")
    args = parser.parse_args()
    if not args.execute and not args.run_config and scenario != "S2":
        from run_config import RunConfig
        cluster = RunConfig("real_gpu", "capstone", "exp", "team-eval", None)
    else:
        cluster = load_run_config(args.run_config or ROOT / "run.remote.example.json")
    if (cluster.backend, cluster.context, cluster.experiment_namespace) != ("real_gpu", "capstone", "exp"):
        raise ValueError("Expected real_gpu on capstone/exp")
    validate_seeds(args.seeds)
    targets = None
    if args.rtt_targets:
        from node_rtt import load_targets
        targets = load_targets(args.rtt_targets)
    if len(set(args.configs)) != len(args.configs):
        raise ValueError("Duplicate configuration")
    plans = [plan_round(cluster, path, config_override=config, seed_override=seed, s2_matrix=scenario == "S2", rho_override=rho)
             for config in args.configs for path, rho in conditions for seed in args.seeds]
    hours = sum(p["warmup_s"] + p["measure_s"] for p in plans) / 3600
    print(f"{scenario}: {len(plans)} rounds, configs={args.configs}, seeds={args.seeds}, "
          f"load time {hours:.1f} h excluding deployment, output={args.out}", flush=True)
    for path, rho in conditions:
        sample = next(p for p in plans if p["rho"] == rho and len(plan_gpu_capacity(p)[0]) == (2 if path == REDUCED else 3))
        total = sum(sample["requests_per_second"].values())
        print(f"  {path.stem} rho={rho}: {len(sample['pods'])} Pods, {total:.2f} req/s", flush=True)
    if scenario == "S3":
        for p in plans[:len(args.seeds)]:
            print(f"  seed={p['seed']} events={len(p['events'])} "
                  f"last event={p['events'][-1]['at_s']:.1f}s; "
                  + " ".join(f"{e['at_s']:.0f}s/{e['action']}/{e['pod']['name']}" for e in p["events"]))
    if scenario == "S5":
        print("  lifecycle events=0 (static placement)")
        example = plans[0]["b3_overflow_example"]
        print(f"  B3 feasible placement, predicted overflow: {example}")
    templates = {pod["template"] for plan in plans for pod in plan["pods"]}
    fingerprint = digest([plans_for_fingerprint(plans), str(cluster.kubeconfig), args.http_port, targets,
                          {p: file_hash(Path(p)) for p in templates}])
    if scenario in ("S3", "S5"):
        from s2_load import concurrency_limit
        fingerprint = digest([fingerprint, concurrency_limit()])
    if not args.execute:
        return

    def call(*args):
        return kubectl(cluster.context, *args, kubeconfig=cluster.kubeconfig)

    out = args.out.resolve()
    prefix = scenario.lower() + "-matrix"
    with output_lock(out / prefix) as folder:
        path = folder / "state.json"
        state = read_json(path) if path.exists() else dict(fingerprint=fingerprint, finished=[], mode=None)
        if state["fingerprint"] != fingerprint:
            raise ValueError("Inputs changed. Use a new output directory.")
        bash = None
        pending_modes = MODES.keys() & (set(args.configs) - set(state["finished"]))
        if not args.mode_hook and (state["mode"] or pending_modes):
            bash = find_bash(args.bash_path)
        write_json(path, state)
        report = preflight(cluster)
        if not report["passed"]:
            raise ValueError(f"Preflight failed: {report['checks']}")

        def restore():
            mode = state["mode"]
            if mode:
                empty_namespace(call)
                switch(cluster, mode, True, args.mode_hook, bash)
                check_nodes(call, "b1")
                state["mode"] = None
                write_json(path, state)

        restore()
        if call("-n", "exp", "get", "pvc", "model-store", "-o", "jsonpath={.status.phase}") != "Bound":
            raise ValueError("exp/model-store is not Bound")
        if any(c in ("p1", "p2") and c not in state["finished"] for c in args.configs):
            ledger_clear(call)
        for config in args.configs:
            if config in state["finished"]:
                continue

            def check_round():
                empty_namespace(call)
                check_nodes(call, config)

            try:
                if config in MODES:
                    empty_namespace(call)
                    check_nodes(call, "b1")
                    state["mode"] = config
                    write_json(path, state)
                    switch(cluster, config, False, args.mode_hook, bash)
                for settings, rho in conditions:
                    run_series(out, cluster, settings, series_name(prefix, settings, rho, config), [config],
                               args.seeds, args.http_port, targets,
                               before_round=check_round, s2_matrix=scenario == "S2", rho=rho)
                    check_round()
            finally:
                restore()
            state["finished"].append(config)
            write_json(path, state)
        if scenario == "S5":
            from s5_outcome import matrix_g3
            settings, rho = conditions[0]
            report = matrix_g3(out, {c: series_name(prefix, settings, rho, c) for c in args.configs})
            write_json(folder / "g3.json", report)
            print(f"S5 G3: {report['status']} ({folder / 'g3.json'})")
        print(f"Completed {len(plans)} rounds: {out / 'summary.csv'}")


def matrix_cli(scenario):
    try:
        main(scenario)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc))


if __name__ == "__main__":
    matrix_cli("S2")
