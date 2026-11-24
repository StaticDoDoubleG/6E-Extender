import unittest

from tpot_mape import p95, predicted_tpot, round_errors


def row(model, gpu, corunners, tpot, ctx=4096):
    return dict(model=model, gpu=gpu, ctx=ctx, corunners=corunners, tpot_ms=tpot)


PROFILE = [
    row("3b", "rtx3070", [], 9.0),
    row("3b", "rtx3070", ["0.5b"], 12.0),
    row("3b", "rtx3070", ["0.5b"], 14.0),
    row("3b", "rtx3070", ["1.5b"], 20.0),
    row("3b", "rtx3070", ["0.5b", "1.5b"], None),
    row("3b", "rtx3070", ["0.5b"], 99.0, ctx=2048),
    row("0.5b", "rtx3070", ["3b"], 5.0),
]


def request(pod, tpot, stage="measure", status="ok"):
    return dict(actual_pod=pod, tpot_ms=tpot, stage=stage, status=status)


class TpotMapeTests(unittest.TestCase):
    def test_p95_interpolates(self):
        self.assertEqual(p95([10.0]), 10.0)
        self.assertAlmostEqual(p95(list(range(101))), 95.0)
        self.assertAlmostEqual(p95([0.0, 10.0]), 9.5)

    def test_exact_corun_set_averages_repeats_and_ignores_order_and_ctx(self):
        self.assertEqual(predicted_tpot(PROFILE, "3b", "rtx3070", ["0.5b"]), (13.0, False))
        self.assertEqual(predicted_tpot(PROFILE, "3b", "rtx3070", []), (9.0, False))

    def test_missing_corun_set_uses_largest_tpot_with_same_count(self):
        self.assertEqual(predicted_tpot(PROFILE, "3b", "rtx3070", ["3b"]), (20.0, True))
        # The only two-corunner row has no TPOT, so no prediction is possible.
        self.assertEqual(predicted_tpot(PROFILE, "3b", "rtx3070", ["1.5b", "0.5b"]), (None, True))

    def test_round_errors_use_running_pods_on_the_same_node(self):
        meta = dict(
            pods={"a": dict(phase="Running", node="gpu-3070"), "b": dict(phase="Running", node="gpu-3070"),
                  "c": dict(phase="Failed", node="gpu-3070"), "d": None},
            planned_pods={"a": {"model": "3b"}, "b": {"model": "0.5b"}, "c": {"model": "1.5b"},
                          "d": {"model": "3b"}})
        requests = [request("a", 26.0), request("a", 26.0), request("a", 1.0, stage="warmup"),
                    request("a", 1.0, status="timeout"), request("a", None), request("b", 5.0),
                    request("c", 50.0)]
        result = {name: rest for name, *rest in round_errors(meta, requests, PROFILE)}
        # The failed Pod c is not a co-runner, so a is predicted with ["0.5b"] only.
        self.assertEqual(result, {"a": [13.0, 26.0, False], "b": [5.0, 5.0, False]})


if __name__ == "__main__":
    unittest.main()
