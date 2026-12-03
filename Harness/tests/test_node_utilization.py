import unittest

from node_utilization import round_utilization

PLAN = dict(measure_s=100, gpu_capacity_tok_s={"rtx3070": 100.0, "rtx3050-6g": 50.0})
META = dict(run_id="s2-x", pods={"a": {"node": "gpu-3070"}, "b": {"node": "gpu-3050"}, "c": None})


def request(pod, stage="measure", status="ok", tokens=1000):
    return dict(actual_pod=pod, stage=stage, status=status, output_tokens=tokens)


class NodeUtilizationTests(unittest.TestCase):
    def test_counts_only_measured_ok_requests(self):
        rows = [request("a"), request("a"), request("b"), request("a", stage="warmup"),
                request("b", status="timeout")]
        ratio, util = round_utilization(META, PLAN, rows)
        self.assertEqual(util, {"rtx3070": 0.2, "rtx3050-6g": 0.2})
        self.assertEqual(ratio, 1.0)

    def test_req_per_s_plan_counts_requests(self):
        plan = dict(measure_s=100, gpu_capacity_rps={"rtx3070": .04, "rtx3050-6g": .01})
        _, util = round_utilization(META, plan, [request("a"), request("a"), request("b")])
        self.assertEqual(util, {"rtx3070": 0.5, "rtx3050-6g": 1.0})

    def test_idle_gpu_leaves_ratio_empty(self):
        ratio, util = round_utilization(META, PLAN, [request("a")])
        self.assertIsNone(ratio)
        self.assertEqual(util["rtx3050-6g"], 0)

    def test_rejects_request_outside_planned_gpus(self):
        with self.assertRaisesRegex(ValueError, "outside"):
            round_utilization(dict(META, pods={"a": {"node": "gpu-1050ti"}}), PLAN, [request("a")])


if __name__ == "__main__":
    unittest.main()
