"""Run kubectl commands and verify cleanup of run-scoped Pods."""

import subprocess


def kubectl(context, *args, timeout=20, kubeconfig=None):
    flags = ["--kubeconfig", str(kubeconfig)] if kubeconfig else []
    cmd = ["kubectl", *flags, "--context", context, *args]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"Timed out after {timeout}s: {args}") from exc
    if result.returncode:
        raise ValueError(result.stderr.strip() or result.stdout.strip() or f"kubectl failed: {args}")
    return result.stdout.strip()


def delete_run_pods(call, scope, selector):
    call(*scope, "delete", "pods", *selector, "--ignore-not-found", "--timeout=60s", timeout=70)
    if call(*scope, "get", "pods", *selector, "-o", "name"):
        raise ValueError("Run Pod still present after deletion")
