"""External cluster selection for harness commands."""

from dataclasses import dataclass
from pathlib import Path
import re

from storage import read_json


@dataclass(frozen=True)
class RunConfig:
    backend: str
    context: str
    experiment_namespace: str
    harness_namespace: str
    kubeconfig: Path | None
    scheduler_name: str | None = None

    def public_settings(self):
        settings = dict(backend=self.backend, context=self.context,
                    experiment_namespace=self.experiment_namespace,
                    harness_namespace=self.harness_namespace)
        if self.scheduler_name is not None:
            settings["scheduler_name"] = self.scheduler_name
        return settings


def load_run_config(path):
    values = read_json(path)
    required = {"backend", "context", "experiment_namespace", "harness_namespace"}
    if not isinstance(values, dict) or set(values) - required - {"kubeconfig", "scheduler_name"} or required - set(values):
        raise ValueError("Expected backend, context, experiment_namespace, harness_namespace and optional kubeconfig, scheduler_name")
    scheduler = values.get("scheduler_name")
    if scheduler is not None and (not isinstance(scheduler, str) or len(scheduler) > 253 or
            not all(re.fullmatch("[a-z0-9]([-a-z0-9]*[a-z0-9])?", part) for part in scheduler.split("."))):
        raise ValueError("scheduler_name must be a Kubernetes scheduler profile name, e.g. sched-b1")
    if values["backend"] not in ("k3d", "real_gpu"):
        raise ValueError("backend must be k3d or real_gpu")
    context = values["context"]
    if not isinstance(context, str) or not context.strip() or context.strip() != context:
        raise ValueError("context must be a nonempty context name")
    for key in ("experiment_namespace", "harness_namespace"):
        name = values[key]
        if not isinstance(name, str) or len(name) > 63 or not re.fullmatch("[a-z0-9]([-a-z0-9]*[a-z0-9])?", name):
            raise ValueError(f"Invalid Kubernetes namespace in {key}")
    filename = values.get("kubeconfig")
    kubeconfig = None
    if filename is not None:
        if not isinstance(filename, str) or not filename.strip():
            raise ValueError("kubeconfig must be a file path")
        kubeconfig = (path.parent / Path(filename).expanduser()).resolve()
        if not kubeconfig.is_file():
            raise ValueError("The specified kubeconfig file does not exist")
    elif values["backend"] == "real_gpu":
        raise ValueError("Specify the kubeconfig supplied for the real GPU cluster")
    return RunConfig(values["backend"], context, values["experiment_namespace"],
                     values["harness_namespace"], kubeconfig, scheduler)
