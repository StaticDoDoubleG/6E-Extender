import json
import unittest
from unittest.mock import MagicMock

from vram_check import PROMETHEUS, compare, nvml_processes, ready_pods

PROFILE = [
    dict(model="qwen2.5-3b", gpu="rtx3070", ctx=32768, vram_mib=3260, corunners=[]),
    dict(model="qwen2.5-3b", gpu="rtx3070", ctx=4096, vram_mib=2244, corunners=[]),
    dict(model="qwen2.5-0.5b", gpu="rtx3070", ctx=4096, vram_mib=638, corunners=[]),
    dict(model="qwen2.5-0.5b", gpu="rtx3070", ctx=4096, vram_mib=999, corunners=["qwen2.5-3b"]),
    dict(model="qwen2.5-1.5b", gpu="rtx3050-6g", ctx=4096, vram_mib=1210, corunners=[]),
]


def pod(name, node, model_file, ctx_flag="-c", ctx="4096", phase="Running", ready="True"):
    return dict(metadata=dict(name=name),
                spec=dict(nodeName=node, containers=[dict(name="llama", args=[
                    "-m", f"/models/{model_file}", ctx_flag, ctx, "-np", "4"])]),
                status=dict(phase=phase, conditions=[dict(type="Ready", status=ready)]))


class VramCheckTests(unittest.TestCase):
    def test_ready_pods_reads_model_and_context_from_args(self):
        pods = ready_pods([
            pod("a", "gpu-3070", "qwen2.5-3b-instruct-q4_k_m.gguf", "--ctx-size", "32768"),
            pod("b", "gpu-3070", "qwen2.5-0.5b-instruct-q4_k_m.gguf"),
            pod("c", "gpu-3050", "qwen2.5-1.5b-instruct-q4_k_m.gguf", ready="False"),
            pod("d", "gpu-3050", "qwen2.5-1.5b-instruct-q4_k_m.gguf", phase="Pending"),
        ])
        self.assertEqual([(p["name"], p["model"], p["ctx"]) for p in pods],
                         [("a", "qwen2.5-3b", 32768), ("b", "qwen2.5-0.5b", 4096)])

    def test_pairs_sorted_predictions_with_sorted_processes(self):
        pods = [dict(name="a", node="gpu-3070", model="qwen2.5-3b", ctx=32768),
                dict(name="b", node="gpu-3070", model="qwen2.5-0.5b", ctx=4096)]
        report = compare(pods, {"gpu-3070": [3300.0, 640.0]}, PROFILE)
        pairs = {p["name"]: p["error_mib"] for p in report["nodes"]["gpu-3070"]["pod_list"]}
        # Solo rows only: the co-run row of 0.5B is not a VRAM prediction.
        self.assertEqual(pairs, {"a": -40.0, "b": -2.0})
        self.assertTrue(report["passed"])
        self.assertEqual(report["max_abs_error_mib"], 40.0)

    def test_error_over_limit_fails(self):
        pods = [dict(name="a", node="gpu-3070", model="qwen2.5-3b", ctx=4096)]
        report = compare(pods, {"gpu-3070": [2400.0]}, PROFILE)
        self.assertFalse(report["passed"])

    def test_count_mismatch_or_missing_profile_is_unpaired(self):
        pods = [dict(name="a", node="gpu-3070", model="qwen2.5-3b", ctx=4096),
                dict(name="b", node="gpu-3050", model="qwen2.5-3b", ctx=4096)]
        report = compare(pods, {"gpu-3070": [2244.0, 600.0], "gpu-3050": [2158.0]}, PROFILE)
        self.assertEqual({n: e["status"] for n, e in report["nodes"].items()},
                         {"gpu-3050": "unpaired", "gpu-3070": "unpaired"})
        self.assertFalse(report["passed"])
        self.assertEqual(report["pairs"], 0)

    def test_nvml_processes_groups_by_node(self):
        call = MagicMock(return_value=json.dumps({"data": {"result": [
            {"metric": {"node": "gpu-3070", "pid": "1"}, "value": [0, "3260"]},
            {"metric": {"node": "gpu-3070", "pid": "2"}, "value": [0, "638"]},
            {"metric": {"node": "gpu-1050ti", "pid": "3"}, "value": [0, "512"]}]}}))
        self.assertEqual(nvml_processes(call), {"gpu-3070": [3260.0, 638.0], "gpu-1050ti": [512.0]})
        self.assertTrue(call.call_args.args[2].startswith(PROMETHEUS))


if __name__ == "__main__":
    unittest.main()
