import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import k3d_deploy as deploy
import pod_batch
from storage import read_json


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        parent = Path(__file__).resolve().parents[1] / "outputs"
        parent.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.pods = []
        self.fault = None
        for target, kwargs in (
            ("k3d_deploy.wait_for_nodes", {}), ("pod_batch.kubectl", {"side_effect": self.call}),
        ):
            mock = patch(target, **kwargs)
            mock.start()
            self.addCleanup(mock.stop)

    def call(self, context, *args, **kwargs):
        self.assertEqual(context, "k3d-gpu-sim")
        if args[:2] == ("get", "namespace"):
            if self.fault == "connect":
                raise ValueError("unreachable")
            return "namespace/exp"
        self.assertEqual(args[:2], ("-n", "exp"))
        if args[2] == "create":
            for i, pod in enumerate(read_json(Path(args[-1]))["items"]):
                self.assertEqual(pod["spec"]["schedulerName"], "default-scheduler")
                pod["metadata"]["uid"] = str(i)
                resources = pod["spec"]["containers"][0]["resources"]
                slots = resources["requests"]["nvidia.com/gpu"]
                self.assertEqual(slots, resources["limits"]["nvidia.com/gpu"])
                if slots == 1:
                    pod["spec"]["nodeName"] = "agent"
                    pod["status"] = dict(phase="Running", conditions=[dict(type="Ready", status="True")],
                                         containerStatuses=[dict(restartCount=0)])
                else:
                    self.assertEqual((i, slots), (7, 5))
                    msg = "Insufficient cpu" if self.fault == "wrong_reason" else "Insufficient nvidia.com/gpu"
                    pod["status"] = dict(phase="Pending", conditions=[dict(type="PodScheduled", status="False",
                                                                          reason="Unschedulable", message=msg)])
                self.pods.append(pod)
                if self.fault == "partial":
                    raise ValueError("partial create")
        elif args[3] == "events":
            return json.dumps({"items": [{"uid_selector": args[5]}]})
        else:
            self.assertIn("-l", args)
            if self.pods:
                self.assertIn("harness-run=" + self.pods[0]["metadata"]["labels"]["harness-run"], args)
            if args[2] == "delete":
                self.pods.clear()
            elif args[-1] == "name":
                return "leftover" if self.fault == "cleanup" else ""
            else:
                return json.dumps({"items": self.pods})
        return ""

    def test_normal_and_negative_cases(self):
        for negative in (False, True):
            meta = deploy.run_deployment(self.out, negative)
            measurements = meta["measurements"]
            self.assertEqual(meta["result_kind"], "deployment_validation")
            self.assertEqual(meta["cleanup"], "verified_absent")
            self.assertEqual(measurements["pods_seen"], 8)
            self.assertEqual(measurements["pods_ready"], 7 if negative else 8)
            self.assertEqual(measurements["restarts"], None if negative else 0)
            self.assertTrue(all(measurements[k] is None for k in pod_batch.PERFORMANCE_FIELDS))
            events = read_json(self.out / "raw" / meta["run_id"] / "events.json")
            self.assertEqual(len(events), 8)
        self.assertEqual(len(list((self.out / "meta").glob("*.json"))), 2)

    def failed_run(self, fault):
        self.fault = fault
        with self.assertRaises(ValueError):
            deploy.run_deployment(self.out, True)
        meta = read_json(next((self.out / "meta").glob("*.json")))
        self.assertEqual(meta["status"], "failed")
        return meta

    def test_wrong_pending_reason_fails(self):
        with patch.object(pod_batch.time, "monotonic", side_effect=[0, 121]):
            meta = self.failed_run("wrong_reason")
        self.assertEqual(meta["measurements"]["pods_ready"], 7)
        self.assertEqual(meta["cleanup"], "verified_absent")

    def test_partial_create(self):
        meta = self.failed_run("partial")
        self.assertEqual(meta["measurements"]["pods_seen"], 1)
        self.assertEqual(list(meta["pods"].values()).count(None), 7)
        self.assertFalse(self.pods)

    def test_failure_before_observation(self):
        meta = self.failed_run("connect")
        self.assertIsNone(meta["measurements"]["pods_seen"])

    def test_failed_absence_check(self):
        self.assertEqual(self.failed_run("cleanup")["cleanup"], "unverified")
