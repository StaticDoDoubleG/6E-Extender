"""Run the two S1 GPU conditions sequentially with persistent series checkpoints."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from core import CONFIGS, validate_seeds
from extender_metrics import ledger_clear
from kube_client import kubectl
from preflight import preflight
from round_plan import plan_round, plans_for_fingerprint
from run_config import load_run_config
from series import run_series
from storage import digest, file_hash, output_lock, read_json, write_json

ROOT = Path(__file__).resolve().parent
SETTINGS = (ROOT / "round.s1.full.json", ROOT / "round.s1.reduced.json")
MODES = {"b2": ("switch-timeslicing-mode.sh", "b2", "b1"),
         "b3": ("patch-b3-vram.sh", "apply", "remove")}
SLOTS = {"gpu-3070": (4, 7936), "gpu-3050": (3, 5888), "gpu-1050ti": (2, 3840)}


def empty_namespace(call):
    if call("-n", "exp", "get", "pods", "-o", "name"):
        raise ValueError("exp contains Pods. Inspect their ownership and cleanup before resuming.")


def check_nodes(call, config):
    nodes = json.loads(call("get", "nodes", "-o", "json"))["items"]
    available = {n["metadata"]["name"]: n["status"]["allocatable"] for n in nodes}
    for name, (b2_slots, vram) in SLOTS.items():
        limits = available.get(name, {})
        if (limits.get("nvidia.com/gpu") != str(b2_slots if config == "b2" else 4)
                or limits.get("fdda.io/vram-mib", "0") != str(vram if config == "b3" else 0)):
            raise ValueError(f"{name}: advertised resources do not match {config}: {limits}")


def find_bash(explicit):
    if explicit:
        candidates = [explicit.expanduser()]
    elif sys.platform == "win32":
        roots = [Path(os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or "C:/Program Files") / "Git"]
        git = shutil.which("git")
        if git:
            roots.append(Path(git).resolve().parent.parent)
        candidates = [root / "bin" / "bash.exe" for root in roots]
    else:
        bash = shutil.which("bash")
        candidates = [Path(bash)] if bash else []
    for candidate in candidates:
        if candidate.is_file():
            executable = str(candidate.resolve())
            try:
                subprocess.run([executable, "--noprofile", "--norc", "-c", "exit 0"], check=True, timeout=10)
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError(f"Cannot start Bash: {executable}. Set --bash-path or --mode-hook.") from exc
            return executable
    raise ValueError("Bash for B2/B3 mode switches not found. Set --bash-path or --mode-hook.")


def switch(cluster, config, restore, hook, bash):
    script, enter, leave = MODES[config]
    action = leave if restore else enter
    env = dict(os.environ, KUBECONFIG=str(cluster.kubeconfig), HELM_KUBECONTEXT=cluster.context)
    if hook:
        command = [str(hook.resolve()), config, action]
    else:
        current = subprocess.check_output(["kubectl", "config", "current-context"], env=env, text=True).strip()
        if current != cluster.context:
            raise ValueError("Infrastructure scripts require the selected kubeconfig current-context to match capstone")
        command = [bash, (ROOT.parent / "Deploy" / "scripts" / script).as_posix(), action]
    subprocess.run(command, env=env, check=True, timeout=600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--run-config", type=Path, default=ROOT / "run.remote.example.json")
    parser.add_argument("--configs", nargs="+", choices=CONFIGS, default=list(CONFIGS))
    parser.add_argument("--seeds", nargs="+", type=int, default=list(range(1, 6)))
    parser.add_argument("--execute", action="store_true", help="Submit Pods and perform required node mode changes")
    mode_options = parser.add_mutually_exclusive_group()
    mode_options.add_argument("--mode-hook", type=Path, help="Operator executable accepting CONFIG ACTION")
    mode_options.add_argument("--bash-path", type=Path, help="Bash executable for the B2/B3 infrastructure scripts")
    args = parser.parse_args()
    cluster = load_run_config(args.run_config)
    if (cluster.backend, cluster.context, cluster.experiment_namespace) != ("real_gpu", "capstone", "exp"):
        raise ValueError("Expected real_gpu on capstone/exp")
    validate_seeds(args.seeds)
    if len(set(args.configs)) != len(args.configs):
        raise ValueError("Duplicate configuration")
    plans = [plan_round(cluster, path, config_override=config, seed_override=seed, s1_matrix=True)
             for config in args.configs for path in SETTINGS for seed in args.seeds]
    print(f"S1: {len(plans)} rounds, configs={args.configs}, seeds={args.seeds}, output={args.out}", flush=True)
    templates = {pod["template"] for plan in plans for pod in plan["pods"]}
    fingerprint = digest([plans_for_fingerprint(plans), str(cluster.kubeconfig), {p: file_hash(Path(p)) for p in templates}])
    if not args.execute:
        return

    def call(*args):
        return kubectl(cluster.context, *args, kubeconfig=cluster.kubeconfig)

    out = args.out.resolve()
    # Reuse existing checkpoints, locks and series IDs when resuming an older run.
    prefix = "nightly" if (out / "nightly").is_dir() else "s1-matrix"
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
                for settings in SETTINGS:
                    name = f"{prefix}-{settings.stem.split('.')[-1]}-{config}"
                    run_series(out, cluster, settings, name, [config], args.seeds,
                               s1_matrix=True, before_round=check_round)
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
