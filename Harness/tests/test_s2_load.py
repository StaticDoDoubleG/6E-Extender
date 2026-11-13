from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from run_config import RunConfig
from s2_load import run_s2


class S2Tests(unittest.TestCase):
    def test_partial_readiness_warmup_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            template = out / "pod.json"
            template.write_text(json.dumps(dict(apiVersion="v1", kind="Pod", spec={
                "containers": [{"name": "server", "image": "qwen"}]})))
            plan = dict(scenario="S2", config="b1", seed=1, rho=.6, scheduler_name="sched-b1",
                        warmup_s=.01, measure_s=.02, profile_sha256="test",
                        requests_per_second={"a": 1, "b": 1},
                        pods=[dict(name=n, template=str(template)) for n in ("a", "b")])
            pods = []
            def call(context, flag, namespace, verb, resource, *args, **kwargs):
                if verb == "create":
                    pods.extend(json.loads(Path(args[0]).read_text())["items"])
                    for i, pod in enumerate(pods):
                        pod["metadata"]["uid"] = str(i)
                    pods[0]["spec"]["nodeName"] = "gpu"
                    pods[0]["status"] = dict(phase="Running", conditions=[dict(type="Ready", status="True")])
                elif verb == "delete":
                    pods.clear()
                elif args[-1] == "json":
                    return json.dumps(dict(items=pods if resource == "pods" else []))
                return ""
            trace = [dict(pod=n, at_s=t, input_tokens=128, output_tokens=256)
                     for n, t in [("a", 0), ("a", .011), ("b", .012)]]
            def complete(port, stream, rtt, body):
                self.assertEqual(len(body["prompt"]), 128)
                self.assertTrue(body["ignore_eos"])
                self.assertEqual(body["n_predict"], 256)
                return dict(status="ok", ttft_ms=12, tpot_ms=2)
            with (patch("s2_load.arrival_trace", return_value=trace),
                  patch("k3d_deploy.kubectl", side_effect=call),
                  patch("k3d_deploy.time", **{"monotonic.side_effect": [0, 121]}),
                  patch("s2_load.forward_pod", return_value=nullcontext(9000)),
                  patch("s2_load.completion", side_effect=complete)):
                meta = run_s2(out, RunConfig("real_gpu", "ctx", "exp", "eval", None), plan, 8080)
            self.assertEqual(meta["measurements"]["requests"], 2)
            self.assertEqual(meta["measurements"]["slo_violation_rate"], .5)
            self.assertEqual(meta["cleanup"], "verified_absent")
            rows = (out / "raw" / meta["run_id"] / "requests.jsonl").read_text().splitlines()
            self.assertEqual(len(rows), 3)
