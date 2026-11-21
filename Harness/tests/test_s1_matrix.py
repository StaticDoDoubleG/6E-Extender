from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import run_s1_matrix as matrix
from pod_batch import record_s1_outcome
from run_config import RunConfig
from storage import read_json, write_json


class S1MatrixTests(unittest.TestCase):
    def test_matrix_restores_modes_and_resumes_after_error(self):
        cluster = RunConfig("real_gpu", "capstone", "exp", "team-eval", Path("evaluation"))
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as patches:
            out = Path(tmp)
            patches.enter_context(patch("sys.argv", ["run_s1_matrix", "--out", tmp, "--execute"]))
            for name, result in [("load_run_config", cluster), ("empty_namespace", None),
                                 ("preflight", {"passed": True}), ("check_nodes", None),
                                 ("ledger_clear", None), ("kubectl", "Bound")]:
                patches.enter_context(patch.object(matrix, name, return_value=result))
            mode = patches.enter_context(patch.object(matrix, "switch"))
            series = patches.enter_context(patch.object(matrix, "run_series"))
            series.side_effect = [None, None, ValueError("API unavailable")]
            with self.assertRaisesRegex(ValueError, "API unavailable"):
                matrix.main()
            self.assertEqual([c.args[1:3] for c in mode.call_args_list], [("b3", False), ("b3", True)])
            self.assertEqual(read_json(out / "s1-matrix/state.json")["finished"], ["b1"])
            series.side_effect = None
            series.reset_mock()
            matrix.main()
            self.assertEqual(series.call_count, 8)
            self.assertTrue(all(c.args[5] == [1, 2, 3, 4, 5] for c in series.call_args_list))
            series.reset_mock()
            matrix.main()
            series.assert_not_called()

    def test_unassigned_pod_requires_measured_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            write_json(folder / "oom.json", {"pods": {"pod": {"uid": "uid", "containers": {}}}})
            row = dict(uid="uid", ready=False, reason="Unschedulable", message="Insufficient nvidia.com/gpu")
            meta = dict(errors=[], pods={"pod": row}, oom_evidence={"file": "oom.json", "complete": False})
            record_s1_outcome(folder, meta, True)
            self.assertEqual(meta.pop("placement_outcome"), "observed_failure")
            row["message"] = 'persistentvolumeclaim "model-store" not found'
            record_s1_outcome(folder, meta, True)
            self.assertTrue(meta["errors"])
            self.assertNotIn("placement_outcome", meta)

    def test_extender_filter_rejections_at_s1_deadline(self):
        capacity = "requires 8064 MiB including existing pods and margins, GPU budget 7936 MiB"
        slots = "GPU node unavailable or slots occupied by confirmed placements or reservations"
        reservation = "existing reservation restricts this UID to its original node, or requires review"
        profile = "performance profile unavailable: no performance profile for model"
        cases = [
            (capacity, True), (slots, True), ("[fdda:capacity] translated detail", True),
            ("[fdda:gpu_slots] changed detail", True),
            (reservation, False), (profile, False), (f"{slots}, 1 {reservation}", False),
            (f"Insufficient nvidia.com/gpu, 1 {profile}", False),
            ("[fdda:capacity] full, 1 [fdda:reservation] requires review", False),
            ("[fdda:performance_profile] missing", False), ("[fdda:gpu_slots_other] unknown", False),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            write_json(folder / "oom.json", {"pods": {"pod": {"uid": "uid", "containers": {}}}})
            for scheduler in ("sched-p1", "sched-p2", "sched-b1"):
                for message, capacity_failure in cases:
                    for reason in ("Unschedulable", None):
                        with self.subTest(scheduler=scheduler, reason=reason, message=message):
                            row = dict(uid="uid", ready=False, reason=reason,
                                       message=f"0/3 nodes are available: 2 {message}.")
                            meta = dict(errors=[], scheduler_name=scheduler, pods={"pod": row},
                                        oom_evidence={"file": "oom.json", "complete": False})
                            record_s1_outcome(folder, meta, True)
                            # Baselines retain their native insufficient-GPU rule.
                            native = scheduler == "sched-b1" and "Insufficient nvidia.com/gpu" in message
                            saved = reason == "Unschedulable" and (native or
                                    (scheduler in ("sched-p1", "sched-p2") and capacity_failure))
                            self.assertEqual(meta.get("placement_outcome") == "observed_failure", saved)
                            self.assertEqual(bool(meta["errors"]), not saved)
