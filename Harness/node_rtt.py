"""Measure a fresh ICMP RTT sample set for the scheduled node."""

import ipaddress
import os
import re
import statistics
import subprocess

from storage import read_json, timestamp


def load_targets(path):
    values = read_json(path)
    if not isinstance(values, dict) or not values or not all(isinstance(v, str) for v in values.values()):
        raise ValueError("Expected a JSON object mapping Kubernetes node names to WireGuard IPs")
    targets = {}
    for node, value in values.items():
        # Accept only numeric addresses, including for the PowerShell command below.
        if "%" in value:
            raise ValueError("Use an unscoped WireGuard IP")
        targets[node] = str(ipaddress.ip_address(value))
    return targets


def ping_samples(address):
    if os.name == "nt":
        script = ("$p = New-Object System.Net.NetworkInformation.Ping; "
                  f"1..5 | ForEach-Object {{ $r = $p.Send('{address}', 1000); "
                  "if ($r.Status -eq 'Success') { $r.RoundtripTime } }; $p.Dispose()")
        result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, timeout=12)
        return [float(line) for line in result.stdout.splitlines() if line.strip().isdigit()]
    result = subprocess.run(["ping", "-n", "-c", "5", address], capture_output=True,
                            timeout=12, env={**os.environ, "LC_ALL": "C"})
    return [float(v) for v in re.findall(rb"time=([0-9.]+) ms", result.stdout)]


def measure_node(call, scope, pod_name, targets):
    record = dict(source="icmp", node=None, samples_ms=[], median_ms=None, measured_at=timestamp(), error=None)
    try:
        node = call(*scope, "get", "pod", pod_name, "-o", "jsonpath={.spec.nodeName}")
        record["node"] = node
        if node not in targets:
            raise ValueError(f"No RTT target for node {node!r}")
        samples = ping_samples(targets[node])
        record["samples_ms"] = samples
        if len(samples) < 3:
            raise ValueError("Fewer than three replies to five ICMP probes")
        record["median_ms"] = statistics.median(samples)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        record["error"] = str(exc)
    return record
