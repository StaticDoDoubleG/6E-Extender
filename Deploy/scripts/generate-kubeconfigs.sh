#!/usr/bin/env bash
# Team kubeconfig generator (1-year duration: 8760h)
set -euo pipefail

export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
CA=$(grep certificate-authority-data /etc/rancher/k3s/k3s.yaml | awk '{print $2}')

for role in serving sched eval; do
  ns="team-$role"
  sa="member-$role"
  TOKEN=$(kubectl -n "$ns" create token "$sa" --duration=8760h)
  umask 077
  cat > "/root/kubeconfig-$role.yaml" << EOF
apiVersion: v1
kind: Config
clusters:
- name: capstone
  cluster:
    server: https://10.77.50.11:6443
    certificate-authority-data: $CA
users:
- name: $sa
  user: { token: $TOKEN }
contexts:
- name: capstone
  context: { cluster: capstone, user: $sa, namespace: $ns }
current-context: capstone
EOF
  chmod 600 "/root/kubeconfig-$role.yaml"
  echo "Verified kubeconfig for $role:"
  kubectl --kubeconfig "/root/kubeconfig-$role.yaml" auth whoami
done
unset TOKEN
