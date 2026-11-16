import csv
from pathlib import Path
import tempfile
import unittest

from harness import main
from round_summary import aggregate
from storage import write_json


class RoundSummaryTests(unittest.TestCase):
    def test_cli_collects_once_and_preserves_csv_on_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "meta"
            folder.mkdir()
            meta = dict(run_id="a", config="b1", backend="real_gpu", result_kind="s1_deployment",
                        scenario="S1", status="completed", seed=1, rho=None, pods_planned=8,
                        measurements=dict(pods_running=0, requests=0, restarts=None))
            raw = root / "raw" / "a"
            raw.mkdir(parents=True)
            write_json(raw / "plan.json", {"gpu_capacity_tok_s": {"rtx3070": 2, "rtx3050-6g": 1}})
            write_json(folder / "a.json", meta)
            write_json(folder / "b.json", dict(meta, scenario="S2", result_kind="s2_load",
                                               run_id="b", rho=.6, gpu_set="3gpu"))
            write_json(folder / "other.json", dict(backend="k3d"))
            write_json(folder / "failed.json", dict(meta, status="failed", run_id="failed"))
            self.assertEqual(main(["aggregate", "--out", tmp]), 0)
            dest = root / "summary.csv"
            with dest.open(newline="") as f:
                first, second = csv.DictReader(f)
            self.assertEqual((first["gpu_set"], first["requests"], first["restarts"]), ("2gpu", "", ""))
            self.assertEqual((second["requests"], second["pods_running"]), ("0", "0"))
            before = dest.read_bytes()
            report = aggregate(root)
            self.assertEqual((report["added"], report["existing"], report["ignored"]), (0, 2, 1))
            self.assertEqual(report["incomplete"], {"failed": "failed"})
            write_json(folder / "a.json", dict(meta, seed=2))
            with self.assertRaisesRegex(ValueError, "conflicts"):
                aggregate(root)
            self.assertEqual(dest.read_bytes(), before)
