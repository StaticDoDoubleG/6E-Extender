from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from harness import main
from storage import read_json


class RunConfigTests(unittest.TestCase):
    def setUp(self):
        parent = Path(__file__).resolve().parents[1] / "outputs"
        parent.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.settings = self.folder / "run.json"
        self.credentials = self.folder / "cluster.yaml"
        self.credentials.touch()
        self.values = dict(backend="k3d", context="local-test", kubeconfig="cluster.yaml",
                           experiment_namespace="validation", harness_namespace="team-eval")

    def run_cli(self, command):
        self.settings.write_text(json.dumps(self.values), encoding="utf-8")
        with redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            return main([command, "--run-config", str(self.settings), "--out", str(self.folder)])

    def test_cli_passes_connection_and_records_namespace_on_failure(self):
        with patch("kube_client.subprocess.run", side_effect=OSError("offline")) as run:
            self.assertEqual(self.run_cli("k3d-deploy"), 1)
        self.assertEqual(run.call_args.args[0][:5],
                         ["kubectl", "--kubeconfig", str(self.credentials), "--context", "local-test"])
        meta = read_json(next((self.folder / "meta").glob("*.json")))
        self.assertEqual(meta["namespace"], "validation")
        self.assertNotIn("kubeconfig", meta["run_config"])
        manifest = read_json(next((self.folder / "raw").glob("*/manifest.json")))
        self.assertTrue(all(p["metadata"]["namespace"] == "validation" for p in manifest["items"]))

    def test_remote_settings_validate_without_contacting_cluster(self):
        self.values["backend"] = "real_gpu"
        with patch("kube_client.subprocess.run") as run:
            self.assertEqual(self.run_cli("show-config"), 0)
            self.assertEqual(self.run_cli("k3d-smoke"), 1)
            self.credentials.unlink()
            self.assertEqual(self.run_cli("show-config"), 1)
            run.assert_not_called()
