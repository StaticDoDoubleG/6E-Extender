package main

import (
	"encoding/json"
	"fmt"
	"math"
	"slices"
	"strings"
)

const defaultContext = 4096

var kvKiB = map[string]int{"qwen2.5-0.5b": 12, "qwen2.5-1.5b": 28, "qwen2.5-3b": 36}

type profileRow struct {
	Model     string   `json:"model"`
	GPU       string   `json:"gpu"`
	Context   int      `json:"ctx"`
	VRAM      int      `json:"vram_mib"`
	Corunners []string `json:"corunners"`
	TPS       *float64 `json:"tok_per_s"`
	TPOT      *float64 `json:"tpot_ms"`
	CapRPS    *float64 `json:"cap_rps"`
}

type profileKey struct{ model, gpu string }
type profiles map[profileKey][]profileRow

func parseProfiles(data []byte) (profiles, error) {
	var rows []profileRow
	if err := json.Unmarshal(data, &rows); err != nil {
		return nil, err
	}
	if len(rows) == 0 {
		return nil, fmt.Errorf("empty profile table")
	}
	table := make(profiles)
	seen := make(map[struct {
		profileKey
		context int
		runners string
	}]bool)
	for _, row := range rows {
		validGPU := row.GPU == "rtx3070" || row.GPU == "rtx3050-6g" || row.GPU == "gtx1050ti"
		validContext := slices.Contains([]int{2048, 4096, 8192, 16384, 32768}, row.Context)
		if kvKiB[row.Model] == 0 || !validGPU || !validContext || row.VRAM <= 0 ||
			row.Corunners == nil || len(row.Corunners) > 3 ||
			(row.TPS != nil && *row.TPS <= 0) || (row.TPOT != nil && *row.TPOT <= 0) || (row.CapRPS != nil && *row.CapRPS <= 0) {
			return nil, fmt.Errorf("invalid profile row for %s on %s at ctx %d", row.Model, row.GPU, row.Context)
		}
		for _, model := range row.Corunners {
			if kvKiB[model] == 0 {
				return nil, fmt.Errorf("unknown corunner %q", model)
			}
		}
		slices.Sort(row.Corunners)
		key := profileKey{row.Model, row.GPU}
		identity := struct {
			profileKey
			context int
			runners string
		}{key, row.Context, strings.Join(row.Corunners, ",")}
		if seen[identity] {
			return nil, fmt.Errorf("duplicate profile row: %v", identity)
		}
		seen[identity] = true
		table[key] = append(table[key], row)
	}
	return table, nil
}

func (p profiles) vram(model, gpu string, context int) (int, error) {
	var lower, upper profileRow
	for _, row := range p[profileKey{model, gpu}] {
		// VRAM anchors come from the isolated measurements.
		if len(row.Corunners) != 0 {
			continue
		}
		if row.Context == context {
			return row.VRAM, nil
		}
		if row.Context < context && row.Context > lower.Context {
			lower = row
		}
		if row.Context > context && (upper.Context == 0 || row.Context < upper.Context) {
			upper = row
		}
	}
	if lower.Context == 0 || upper.Context == 0 {
		return 0, fmt.Errorf("no VRAM measurement or bracketing measurements for %s on %s at ctx %d", model, gpu, context)
	}
	slope := float64(kvKiB[model]) / 1024
	fromLower := float64(lower.VRAM) + slope*float64(context-lower.Context)
	fromUpper := float64(upper.VRAM) - slope*float64(upper.Context-context)
	return int(math.Ceil(max(fromLower, fromUpper))), nil
}

// cap is the saturated request rate for the experiment request shape; zero when unmeasured.
type performance struct{ tps, tpot, cap float64 }

func capOf(row profileRow) float64 {
	if row.CapRPS == nil {
		return 0
	}
	return *row.CapRPS
}

func (p profiles) speed(model, gpu string, corunners []string) (performance, bool, error) {
	sorted := slices.Clone(corunners)
	slices.Sort(sorted)
	worst := performance{tps: math.Inf(1), cap: math.Inf(1)}
	for _, row := range p[profileKey{model, gpu}] {
		if row.Context != defaultContext || row.TPS == nil || row.TPOT == nil || len(row.Corunners) != len(sorted) {
			continue
		}
		if slices.Equal(sorted, row.Corunners) {
			return performance{*row.TPS, *row.TPOT, capOf(row)}, false, nil
		}
		worst.tps = min(worst.tps, *row.TPS)
		worst.tpot = max(worst.tpot, *row.TPOT)
		// An unmeasured capacity in any fallback row leaves the worst case unknown.
		worst.cap = min(worst.cap, capOf(row))
	}
	if math.IsInf(worst.tps, 1) {
		return performance{}, false, fmt.Errorf("no performance profile for %s on %s with %v", model, gpu, corunners)
	}
	return worst, true, nil
}
