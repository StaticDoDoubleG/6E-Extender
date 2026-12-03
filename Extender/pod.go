package main

import (
	"fmt"
	"math"
	"path"
	"strconv"
	"strings"

	v1 "k8s.io/api/core/v1"
)

// rateAnnotation carries the Pod's planned request rate in requests per second.
// A missing annotation means no planned load.
const rateAnnotation = "fdda.io/request-rate"

type workload struct {
	model   string
	context int
	rate    float64
}

func requestRate(pod *v1.Pod) (float64, error) {
	value, ok := pod.Annotations[rateAnnotation]
	if !ok {
		return 0, nil
	}
	rate, err := strconv.ParseFloat(value, 64)
	if err != nil || math.IsNaN(rate) || math.IsInf(rate, 0) || rate < 0 {
		return 0, fmt.Errorf("invalid %s %q", rateAnnotation, value)
	}
	return rate, nil
}

func gpuRequest(pod *v1.Pod) int64 {
	var slots int64
	for _, container := range pod.Spec.Containers {
		value := container.Resources.Requests[v1.ResourceName("nvidia.com/gpu")]
		slots += value.Value()
	}
	// The serving contract has one regular GPU container. Count init requests
	// conservatively as well so recovery never treats their demand as free.
	for _, container := range pod.Spec.InitContainers {
		value := container.Resources.Requests[v1.ResourceName("nvidia.com/gpu")]
		slots += value.Value()
	}
	return slots
}

func parsePod(pod *v1.Pod) (workload, error) {
	for _, container := range pod.Spec.Containers {
		var model string
		llama := container.Name == "llama" || strings.Contains(container.Image, "llama.cpp")
		for _, command := range container.Command {
			llama = llama || path.Base(command) == "llama-server"
		}
		for i, arg := range container.Args {
			if arg != "-m" {
				continue
			}
			if i+1 >= len(container.Args) {
				break
			}
			name := strings.ToLower(path.Base(container.Args[i+1]))
			llama = llama || strings.HasSuffix(name, ".gguf")
			for id := range kvKiB {
				if name == id || name == id+".gguf" || strings.HasPrefix(name, id+"-") {
					model = id
					break
				}
			}
		}
		if !llama && model == "" {
			continue
		}
		if model == "" {
			return workload{}, fmt.Errorf("unknown model in container %s", container.Name)
		}
		context := defaultContext
		for i, arg := range container.Args {
			if arg != "-c" {
				continue
			}
			if i+1 >= len(container.Args) {
				return workload{}, fmt.Errorf("missing -c value")
			}
			n, err := strconv.Atoi(container.Args[i+1])
			if err != nil || n <= 0 {
				return workload{}, fmt.Errorf("invalid context %q", container.Args[i+1])
			}
			context = n
		}
		rate, err := requestRate(pod)
		if err != nil {
			return workload{}, err
		}
		return workload{model: model, context: context, rate: rate}, nil
	}
	return workload{}, nil
}

type gpuNode struct {
	gpu    string
	memory int
}

func parseNode(node *v1.Node) (gpuNode, bool) {
	product := strings.TrimSuffix(strings.ToLower(node.Labels["nvidia.com/gpu.product"]), "-shared")
	var gpu string
	switch product {
	case "nvidia-geforce-rtx-3070":
		gpu = "rtx3070"
	case "nvidia-geforce-rtx-3050", "nvidia-geforce-rtx-3050-6gb":
		gpu = "rtx3050-6g"
	case "nvidia-geforce-gtx-1050-ti":
		gpu = "gtx1050ti"
	}
	memory, err := strconv.Atoi(node.Labels["nvidia.com/gpu.memory"])
	return gpuNode{gpu, memory}, gpu != "" && err == nil && memory > 0
}
