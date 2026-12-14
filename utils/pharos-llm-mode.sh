#!/usr/bin/env bash
# Usage: pharos-llm-mode.sh qwen4|flash|status
#
# Swaps the big model on pharos. Qwen4 (gufo, ~36 GiB) and Qwen3.8 Flash-Next
# (gufo-flash, ~94 GiB) don't fit in pharos's RAM together, so only one runs.
#   qwen4  normal mode: pombo, coruja, paperless chat, opencode and
#          opencode-web all use it (http://gufo.inference.svc:8080).
#   flash  long agent tasks: Qwen4 stops, so those apps' AI calls fail until
#          you switch back. Flash-Next is at http://gufo-flash.inference.svc:8080
#          and https://gufo-flash.local.roggeri.com.br (model qwen3.8-flash-next).
#
# Both apps also have a memory guard (waitForMemoryGiB in
# k3s/applications/inference/values.yaml): neither starts loading until there
# is room, so even a helmfile sync mid-swap can't hold both at once.
# A helmfile sync always returns to qwen4 mode (the values' replica counts).
set -euo pipefail

NS=inference
mode="${1:-status}"

status() {
  kubectl -n "$NS" get deploy gufo gufo-flash llamacpp \
    -o custom-columns=APP:.metadata.name,WANTED:.spec.replicas,READY:.status.readyReplicas
}

scale_down_and_wait() {
  kubectl -n "$NS" scale deploy "$1" --replicas=0 >/dev/null
  echo "waiting for $1 to stop..."
  kubectl -n "$NS" wait --for=delete pod -l "app.kubernetes.io/name=$1" --timeout=300s >/dev/null 2>&1 || true
}

case "$mode" in
  flash)
    scale_down_and_wait gufo
    # llama.cpp keeps models loaded until it needs room; drop them so
    # Flash-Next's memory guard (100 GiB free) passes.
    kubectl -n "$NS" rollout restart deploy/llamacpp >/dev/null
    kubectl -n "$NS" rollout status deploy/llamacpp --timeout=300s >/dev/null
    kubectl -n "$NS" scale deploy gufo-flash --replicas=1 >/dev/null
    echo "starting Flash-Next (loading ~111 GB takes a minute or two)..."
    kubectl -n "$NS" rollout status deploy/gufo-flash --timeout=900s
    echo "flash mode: Qwen4 is OFF; pombo, coruja and paperless AI calls fail until 'qwen4'."
    ;;
  qwen4)
    scale_down_and_wait gufo-flash
    kubectl -n "$NS" scale deploy gufo --replicas=1 >/dev/null
    kubectl -n "$NS" rollout status deploy/gufo --timeout=600s
    echo "qwen4 mode: normal."
    ;;
  status) ;;
  *) echo "Usage: $0 qwen4|flash|status" >&2; exit 1 ;;
esac
status
