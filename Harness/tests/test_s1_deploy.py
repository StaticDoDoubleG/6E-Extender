import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from run_config import RunConfig
from s1_deploy import deploy_s1


class S1DeploymentTests(unittest.TestCase):
    def test_partial_submission_preserves_plan_and_cleans_only_round(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            template = out / "server.json"
            expression = dict(key="pool", operator="In", values=["gpu"])
            template.write_text(json.dumps({"apiVersion": "v1", "kind": "Pod", "spec": {
                "affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {
                    "nodeSelectorTerms": [{"matchExpressions": [expression]}, {}],
                }}},
                "containers": [{"name": "server", "image": "model-server"}]}}))
            cluster = RunConfig("real_gpu", "capstone", "exp", "team-eval", None)
            plan = dict(allowed_nodes=["gpu-3070", "gpu-3050"], scenario="S1", rho=None, scheduler_name="sched-b1", seed=7,
                        config="b1", profile_sha256="fixture", pods=[
                            dict(template=str(template), name=name) for name in ("second", "first")])
            submitted = []
            def call(context, ns_flag, namespace, verb, resource, *args, **kwargs):
                self.assertEqual((context, ns_flag, namespace), ("capstone", "-n", "exp"))
                if verb == "create":
                    items = json.loads(Path(args[0]).read_text())["items"]
                    for item in items:
                        affinity = item["spec"]["affinity"]["nodeAffinity"]
                        terms = affinity["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"]
                        self.assertEqual(terms, [
                            dict(matchExpressions=[expression],
                                 matchFields=[dict(key="metadata.name", operator="In", values=[node])])
                            for node in plan["allowed_nodes"]
                        ])
                    submitted.extend(items[:1])
                    submitted[0]["metadata"]["uid"] = "observed"
                    raise ValueError("partial create")
                if resource == "events":
                    return '{"items":[]}'
                label = submitted[0]["metadata"]["labels"]["harness-run"] if submitted else None
                if label:
                    self.assertIn("harness-run=" + label, args)
                if verb == "delete":
                    submitted.clear()
                    return ""
                return json.dumps({"items": submitted}) if args[-1] == "json" else ""
            with patch("pod_batch.kubectl", side_effect=call), self.assertRaisesRegex(ValueError, "partial create"):
                deploy_s1(out, cluster, plan)
            meta = json.loads(next((out / "meta").glob("*.json")).read_text())
            self.assertEqual(meta["cleanup"], "verified_absent")
            self.assertEqual(meta["measurements"]["pods_seen"], 1)
            self.assertEqual([p["name"] for p in meta["planned_pods"].values()], ["second", "first"])
            self.assertEqual(meta["scheduler_name"], "sched-b1")
