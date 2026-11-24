"""Forward a Pod port and measure streaming or non-streaming llama-server completions."""

from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile
import time


def read_stream(response, start, metrics):
    data = []
    for raw in response:
        line = raw.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            data.append(line[5:].lstrip(b" "))
        if line or not data:
            continue
        payload = b"\n".join(data)
        data.clear()
        if payload == b"[DONE]":
            break
        event = json.loads(payload)
        if not isinstance(event, dict) or "error" in event:
            raise ValueError("Invalid completion event or server-side streaming error")
        content = event.get("content")
        if isinstance(content, str) and content and metrics["ttft_raw_ms"] is None:
            raw_ms = (time.perf_counter() - start) * 1000
            metrics["ttft_raw_ms"] = raw_ms
            rtt = metrics["rtt_median_ms"]
            if rtt is not None and rtt <= raw_ms:
                metrics["ttft_ms"] = raw_ms - rtt
        if event.get("stop") is True:
            timings = event.get("timings")
            if isinstance(timings, dict) and type(timings.get("predicted_n")) is int:
                metrics["generated_tokens"] = timings["predicted_n"]
            tpot = timings.get("predicted_per_token_ms") if isinstance(timings, dict) else None
            if type(tpot) in (int, float) and math.isfinite(tpot) and tpot >= 0:
                metrics["tpot_ms"] = tpot
            break
    else:
        raise ValueError("Completion stream ended before its terminal event")
    if metrics["ttft_raw_ms"] is None:
        raise ValueError("Completion stream contained no output text")


def completion(port, stream=False, rtt_median_ms=None, *, body=None):
    conn = HTTPConnection("127.0.0.1", port, timeout=30)
    status = None
    metrics = dict(ttft_raw_ms=None, ttft_ms=None, rtt_median_ms=rtt_median_ms, tpot_ms=None) if stream else {}
    payload = json.dumps(body if body is not None else {"prompt": "Hello", "n_predict": 16 if stream else 1, "stream": stream})
    error = None
    start = time.perf_counter()
    try:
        conn.request("POST", "/completion", payload, {"Content-Type": "application/json"})
        response = conn.getresponse()
        status = response.status
        if not 200 <= status < 300:
            raise ValueError(f"HTTP {status} {response.reason}")
        if stream:
            read_stream(response, start, metrics)
        else:
            body = json.loads(response.read())
            if not isinstance(body, dict) or not isinstance(body.get("content"), str):
                raise ValueError("Missing completion content")
    except (OSError, HTTPException, ValueError) as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        elapsed = (time.perf_counter() - start) * 1000
        conn.close()
    return dict(status="failed" if error else "ok", http_status=status, elapsed_ms=elapsed, error=error, **metrics)


@contextmanager
def forward_pod(config, name, port):
    cmd = ["kubectl", "--context", config.context, "-n", config.experiment_namespace]
    if config.kubeconfig:
        cmd.extend(["--kubeconfig", str(config.kubeconfig)])
    cmd.extend(["port-forward", "--address=127.0.0.1", "pod/" + name, f":{port}"])
    # A separate reader avoids moving the child process's output file offset.
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "forward.log"
        with log.open("wb") as output:
            process = subprocess.Popen(cmd, stdout=output, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    message = log.read_text(encoding="utf-8", errors="replace")
                    if process.poll() is not None:
                        raise ValueError("port-forward failed: " + message.strip())
                    match = re.search(r"Forwarding from 127\.0\.0\.1:(\d+) ->", message)
                    if match:
                        yield int(match.group(1))
                        return
                    time.sleep(0.1)
                raise ValueError("port-forward startup timed out")
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()


def request_pod(config, name, port, stream=False, rtt_median_ms=None):
    with forward_pod(config, name, port) as local_port:
        return completion(local_port, stream, rtt_median_ms)
