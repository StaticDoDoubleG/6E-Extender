package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	v1 "k8s.io/api/core/v1"
	"sigs.k8s.io/yaml"
)

// The published profile and serving templates are maintained by the other team
// members. Run this check against their actual files when main is available.
func TestPublishedProfileAndServingTemplates(t *testing.T) {
	data, err := os.ReadFile("../data/profiles/profile.json")
	if os.IsNotExist(err) {
		t.Skip("published profile is absent from this checkout; run against latest main")
	}
	if err != nil {
		t.Fatal(err)
	}
	profiles, err := parseProfiles(data)
	if err != nil {
		t.Fatal(err)
	}
	var rows []profileRow
	if err := json.Unmarshal(data, &rows); err != nil {
		t.Fatal(err)
	}
	memories := map[string]int{"rtx3070": 8192, "rtx3050-6g": 6144, "gtx1050ti": 4096}
	checked := 0
	for _, row := range rows {
		if row.Context != defaultContext || row.TPS == nil || row.TPOT == nil {
			continue
		}
		c := candidate{gpuNode: gpuNode{gpu: row.GPU, memory: memories[row.GPU]}}
		if c.memory == 0 {
			t.Fatalf("unknown published GPU: %s", row.GPU)
		}
		for _, model := range row.Corunners {
			c.pods = append(c.pods, placement{workload: workload{model: model, context: defaultContext}})
		}
		_, err := rankCandidate(profiles, c, workload{model: row.Model, context: defaultContext},
			func(model, gpu string, peers []string) (performance, error) {
				value, _, err := profiles.speed(model, gpu, peers)
				return value, err
			})
		if err != nil {
			t.Fatalf("P2 profile combination %s/%s with %v: %v", row.GPU, row.Model, row.Corunners, err)
		}
		checked++
	}
	if checked == 0 {
		t.Fatal("published profile has no P2 performance rows")
	}
	for model := range kvKiB {
		filename := "model-" + model[len("qwen2.5-"):] + ".yaml"
		data, err := os.ReadFile(filepath.Join("../Profiler", filename))
		if err != nil {
			t.Fatal(err)
		}
		var pod v1.Pod
		if err := yaml.Unmarshal(data, &pod); err != nil {
			t.Fatal(err)
		}
		work, err := parsePod(&pod)
		if err != nil || work != (workload{model: model, context: defaultContext}) || gpuRequest(&pod) != 1 {
			t.Fatalf("serving template %s: workload=%v GPU=%d error=%v", filename, work, gpuRequest(&pod), err)
		}
		for gpu := range memories {
			if _, err := profiles.vram(work.model, gpu, work.context); err != nil {
				t.Fatalf("serving template %s on %s: %v", filename, gpu, err)
			}
		}
	}
	t.Logf("validated %d P2 profile combinations and 3 serving templates", checked)
}
