"""Run the S2 load matrix (3 GPU at three load levels, reduced 2 GPU at rho 0.9) with resumable checkpoints."""
import argparse
from pathlib import Path
import subprocess

from core import CONFIGS, validate_seeds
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--run-config", type=Path, default=ROOT / "run.remote.example.json")
    parser.add_argument("--configs", nargs="+", choices=CONFIGS, default=list(CONFIGS))
    parser.add_argument("--seeds", nargs="+", type=int, default=list(range(1, 6)))
    parser.add_argument("--http-port", type=int, default=8080, help="Model server port in the Pod template")
    parser.add_argument("--rtt-targets", type=Path, help="Node-to-IP JSON used to correct TTFT by RTT")
    parser.add_argument("--execute", action="store_true", help="Submit Pods, send load and perform node mode changes")
    mode_options = parser.add_mutually_exclusive_group()
    mode_options.add_argument("--mode-hook", type=Path, help="Operator executable accepting CONFIG ACTION")
    mode_options.add_argument("--bash-path", type=Path, help="Bash executable for the B2/B3 infrastructure scripts")
    args = parser.parse_args()
    cluster = load_run_config(args.run_config)
    if (cluster.backend, cluster.context, cluster.experiment_namespace) != ("real_gpu", "capstone", "exp"):
        raise ValueError("Expected real_gpu on capstone/exp")
    validate_seeds(args.seeds)
    targets = None
    if args.rtt_targets:
        from node_rtt import load_targets
        targets = load_targets(args.rtt_targets)
    if len(set(args.configs)) != len(args.configs):
        raise ValueError("Duplicate configuration")
    plans = [plan_round(cluster, path, config_override=config, seed_override=seed, s2_matrix=True, rho_override=rho)
             for config in args.configs for path, rho in CONDITIONS for seed in args.seeds]
    hours = sum(p["warmup_s"] + p["measure_s"] for p in plans) / 3600
    print(f"S2: {len(plans)} rounds, configs={args.configs}, seeds={args.seeds}, "
          f"load time {hours:.1f} h excluding deployment, output={args.out}", flush=True)
    for path, rho in CONDITIONS:
        sample = next(p for p in plans if p["rho"] == rho and len(p["gpu_capacity_tok_s"]) == (3 if path == FULL else 2))
        total = sum(sample["requests_per_second"].values())
        print(f"  {path.stem} rho={rho}: {len(sample['pods'])} Pods, {total:.2f} req/s", flush=True)
    templates = {pod["template"] for plan in plans for pod in plan["pods"]}
    fingerprint = digest([plans_for_fingerprint(plans), str(cluster.kubeconfig), args.http_port, targets,
                          {p: file_hash(Path(p)) for p in templates}])
    if not args.execute:
        return

    def call(*args):
        return kubectl(cluster.context, *args, kubeconfig=cluster.kubeconfig)

    out = args.out.resolve()
    prefix = "s2-matrix"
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
                for settings, rho in CONDITIONS:
                    run_series(out, cluster, settings, series_name(prefix, settings, rho, config), [config],
                               args.seeds, args.http_port, targets,
                               before_round=check_round, s2_matrix=True, rho=rho)
                    check_round()
            finally:
                restore()
            state["finished"].append(config)
            write_json(path, state)
        print(f"Completed {len(plans)} rounds: {out / 'summary.csv'}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc))
