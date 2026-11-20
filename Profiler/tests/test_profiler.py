"""클러스터 없이: 가짜 백엔드로 sweep 전체 -> profile.json -> 스키마·하네스·Extender 파서 검증.

실행: python -m unittest discover -s Profiler/tests -v   (저장소 루트에서)
"""
import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import yaml  # noqa: E402

import cluster  # noqa: E402
import fake  # noqa: E402
import sweep  # noqa: E402


def fast_cfg():
    cfg = yaml.safe_load((HERE / "config.yaml").read_text(encoding="utf-8"))
    cfg = copy.deepcopy(cfg)
    cfg["gpus"][2]["profile_gpu"] = "gtx1050ti"  # 테스트에서만 세 GPU를 모두 표에 넣어 본다
    cfg["prometheus"]["scrape_interval_s"] = 0.01
    cfg["sweep"].update(repeats=2, vram_settle_s=0)
    cfg["load"].update(secs=0.3, warmup_requests=1, n_predict=16)
    return cfg


class PodTemplate(unittest.TestCase):
    def test_contract_a_args_and_resources(self):
        cfg = yaml.safe_load((HERE / "config.yaml").read_text(encoding="utf-8"))
        b = cluster.KubeBackend(cfg, HERE / "pod-template.yaml")
        pod = yaml.safe_load(b.render("p", "gpu-3070", "qwen2.5-3b", 4096))
        c = pod["spec"]["containers"][0]
        self.assertEqual(c["args"][:15], ["-m", "/models/qwen2.5-3b-instruct-q4_k_m.gguf", "-c", "4096",
                                          "-np", "4", "-ngl", "all", "--fit", "off", "-fa", "on",
                                          "-ub", "512", "--metrics"])
        self.assertEqual(c["resources"], {"requests": {"cpu": "500m", "memory": "1Gi", "nvidia.com/gpu": 1},
                                          "limits": {"memory": "2Gi", "nvidia.com/gpu": 1}})
        self.assertEqual(pod["spec"]["restartPolicy"], "Never")
        self.assertEqual(pod["metadata"]["namespace"], "team-serving")
        self.assertEqual(pod["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"], "model-store")
        self.assertNotIn("hostPath", json.dumps(pod))

    def test_extra_args_appended_after_contract_args(self):
        cfg = yaml.safe_load((HERE / "config.yaml").read_text(encoding="utf-8"))
        cfg["kube"]["extra_args"] = ["--cache-ram", "0"]
        b = cluster.KubeBackend(cfg, HERE / "pod-template.yaml")
        args = yaml.safe_load(b.render("p", "gpu-3070", "qwen2.5-3b", 4096))["spec"]["containers"][0]["args"]
        self.assertEqual(args[:4], ["-m", "/models/qwen2.5-3b-instruct-q4_k_m.gguf", "-c", "4096"])
        self.assertEqual(args[-2:], ["--cache-ram", "0"])

    def test_harness_can_load_template(self):
        sys.path.insert(0, str(sweep.REPO / "Harness"))
        from pod_template import load_pod_template
        cfg = yaml.safe_load((HERE / "config.yaml").read_text(encoding="utf-8"))
        b = cluster.KubeBackend(cfg, HERE / "pod-template.yaml")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "pod.yaml"
            p.write_text(b.render("p", "gpu-3050", "qwen2.5-0.5b", 2048), encoding="utf-8")
            pod = load_pod_template(p, "exp", "x", "sched-p1")
        self.assertEqual(pod["spec"]["schedulerName"], "sched-p1")

    def test_offload_and_oom_detection(self):
        self.assertEqual(cluster.offload_status("load_tensors: offloaded 37/37 layers to GPU"), "37/37")
        self.assertTrue(cluster.OOM_RE.search("ggml_backend_cuda_buffer_type_alloc_buffer: allocating 900 MiB on device 0: cudaMalloc failed: out of memory"))


class FullSweep(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.cfg = fast_cfg()
        sw = sweep.Sweep(cls.cfg, fake.FakeBackend(cls.cfg, time_scale=0.002), cls.tmp, log=False)
        sw.run()
        cls.sw = sw
        cls.rows, cls.warnings = sw.export()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_valid_against_schema_and_harness(self):
        self.assertEqual(sweep.validate(self.rows, ["rtx3070", "rtx3050-6g", "gtx1050ti"]), [])

    def test_vram_rows_cover_all_contexts_and_oom_is_skipped(self):
        solo = {(r["gpu"], r["model"], r["ctx"]) for r in self.rows if not r["corunners"]}
        self.assertIn(("rtx3070", "qwen2.5-3b", 32768), solo)
        for r in self.rows:
            self.assertEqual(r["vram_mib"], fake.fake_vram(r["model"], r["ctx"] if not r["corunners"] else 4096,
                                                           {"rtx3070": "gpu-3070", "rtx3050-6g": "gpu-3050",
                                                            "gtx1050ti": "gpu-1050ti"}[r["gpu"]]))

    def test_groups_respect_capacity(self):
        for g in self.cfg["gpus"]:
            vram = self.sw.solo_vram(g["node"])
            for grp in self.sw.speed_groups(g):
                self.assertLessEqual(sum(vram[m] + 128 for m in grp), g["memory_mib"] - 256)
        self.assertTrue(any(len(r["corunners"]) == 3 for r in self.rows))

    def test_resume_skips_done_tasks(self):
        class Boom(fake.FakeBackend):
            def launch(self, pods):
                raise AssertionError("이미 끝난 항목을 다시 띄움")
        sweep.Sweep(self.cfg, Boom(self.cfg), self.tmp, log=False).run()

    def test_extender_parses_profile(self):
        go = shutil.which("go")
        if not go:
            self.skipTest("go 없음")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            shutil.copy(sweep.REPO / "Extender" / "profile.go", tmp / "profile.go")
            (tmp / "go.mod").write_text("module p\n\ngo 1.22\n", encoding="utf-8")
            (tmp / "profile.json").write_text(json.dumps(self.rows), encoding="utf-8")
            (tmp / "main.go").write_text('''package main
import ("fmt";"os")
func main(){ d,_:=os.ReadFile("profile.json"); p,err:=parseProfiles(d); if err!=nil{fmt.Println(err);os.Exit(1)}
 v,err:=p.vram("qwen2.5-3b","rtx3070",6000); if err!=nil{fmt.Println(err);os.Exit(1)}
 s,_,err:=p.speed("qwen2.5-3b","rtx3070",[]string{"qwen2.5-0.5b"}); if err!=nil{fmt.Println(err);os.Exit(1)}
 fmt.Println(len(p),v,s.tps>0)}''', encoding="utf-8")
            r = subprocess.run([go, "run", "."], cwd=tmp, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(r.stdout.strip().endswith("true"), r.stdout)


if __name__ == "__main__":
    unittest.main()
