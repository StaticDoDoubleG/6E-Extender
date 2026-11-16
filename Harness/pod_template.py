"""Load a team's Pod or the Pod template from a Kubernetes Deployment."""

import json


def load_pod_template(path, namespace, name, scheduler_name=None):
    source = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError as exc:
            raise ValueError("YAML templates require PyYAML: python -m pip install PyYAML") from exc
        try:
            obj = yaml.safe_load(source)
        except yaml.YAMLError as exc:
            raise ValueError("Invalid single-document YAML template") from exc
    else:
        obj = json.loads(source)
    if not isinstance(obj, dict):
        raise ValueError("Expected one Pod or Deployment manifest")
    if (obj.get("apiVersion"), obj.get("kind")) == ("apps/v1", "Deployment"):
        obj = obj["spec"]["template"]
    elif (obj.get("apiVersion"), obj.get("kind")) != ("v1", "Pod"):
        raise ValueError("Expected v1 Pod or apps/v1 Deployment")
    spec = obj["spec"]
    containers = spec.get("containers") if isinstance(spec, dict) else None
    if not isinstance(containers, list) or not containers or not all(
        isinstance(c, dict) and c.get("name") and c.get("image") for c in containers
    ):
        raise ValueError("Template must include named containers with images")
    spec["schedulerName"] = scheduler_name or spec.get("schedulerName") or "default-scheduler"
    metadata = obj.get("metadata", {})
    if not isinstance(metadata, dict) or not all(isinstance(metadata.get(k, {}), dict)
                                                for k in ("labels", "annotations")):
        raise ValueError("Expected template metadata with label and annotation mappings")
    labels = dict(metadata.get("labels", {}))
    labels["harness-run"] = name
    return dict(apiVersion="v1", kind="Pod", spec=spec, metadata=dict(
        name=name, namespace=namespace, labels=labels, annotations=metadata.get("annotations", {})))
