# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Repo Manages

Personal homelab infrastructure across three layers:
- **K3s cluster** — Kubernetes workloads via Helmfile (`k3s/`)
- **NAS** — node `alexandria` in the K3s cluster; its disks (`/archive`, `/data`) are used through hostPath
- **Ansible** — Provisioning for nodes, VPN, K3s setup (`ansible/`)

## K3s / Helmfile

All cluster state lives in `k3s/helmfile.yaml`. Applications have values in `k3s/applications/<app>/values.yaml`. Custom charts are in `k3s/charts/`.

**Deploy a single app (preferred):**
```bash
cd k3s
helmfile -l name=<app-name> --skip-deps sync
```

**Full diff / sync:**
```bash
helmfile diff
helmfile sync   # avoid unless necessary — reconciles entire cluster
```

Always pass `--skip-deps` unless a new chart repository was added.

### Adding a new application

1. Add chart repo to `repositories` in `helmfile.yaml` (if external)
2. Add release to `releases` in `helmfile.yaml` with `needs:` dependencies
3. Create `k3s/applications/<app>/values.yaml`
4. If secrets are needed, create a sealed secret with `utils/seal-secret.sh` and add the manifest under `k3s/charts/sealed-secrets-manifests/templates/`
5. Deploy: `helmfile -l name=<app> --skip-deps sync`

### Conventions

- **Ingress domain:** `<service>.local.roggeri.com.br` (internal), `<service>.roggeri.com.br` (public)
- **Ingress class:** `traefik`
- **Primary storage class:** `longhorn` — always set the minimum viable size (disk space is scarce)
- **Namespace:** one per application, `createNamespace: true` in helmfile
- **PostgreSQL:** CNPG operator (`postgresql.cnpg.io/v1` `Cluster`) via `extraManifests` in values.yaml
- **Secrets:** Bitnami Sealed Secrets — controller runs in `kube-system` as `sealed-secrets`

### Sealed Secrets

Use `utils/seal-secret.sh` to generate sealed secrets interactively (values are never written to shell history):

```bash
bash utils/seal-secret.sh \
  -n <namespace> \
  -s <secret-name> \
  -o k3s/charts/sealed-secrets-manifests/templates/<name>.yaml \
  key1 key2
```

Leave a value empty at the prompt to auto-generate a random hex string.

### Custom Chart Structure

Custom charts follow the pattern in `k3s/charts/memos/` — minimal templates: `deployment.yaml`, `service.yaml`, `ingress.yaml`, `pvc.yaml`, `serviceaccount.yaml`, `_helpers.tpl`. Add `extramanifests.yaml` when the app needs inline CRDs (CNPG clusters, Redis instances).

## Ansible

```bash
cd ansible
make init   # run init.yml (shared + NAS setup)
make vpn    # run vpn.yml (Wireguard)
make k3s    # run k3s.orchestration.site (cluster provisioning)
```

Requires `poetry install` first. All secrets are pulled from 1Password at runtime via `community.general.onepassword` lookups — nothing sensitive is committed.

## Pharos

`pharos` (`ansible@192.168.15.5`, WireGuard `10.8.0.14`, Ryzen AI Max+ 395, 128 GB) is a k3s server that exists only to run llama.cpp / whisper.cpp. It carries the taint `roggeri.com.br/inference=true:NoSchedule` and label `roggeri.com.br/role=inference`; inference pods need the matching toleration + nodeSelector. Models live on its disk under `/home/ansible/llamacpp` and `/home/ansible/whisper.cpp` (mount via hostPath). It still runs some Docker apps (stash, scriberr, opencode-web) outside k3s — leave them alone.

llama.cpp and whisper.cpp run as the `inference` release (`k3s/charts/inference`, `k3s/applications/inference/values.yaml`). There are no host ports (the old `192.168.15.5:8080` / `:8082` are closed). Ways in:
- In-cluster apps: `http://llamacpp.inference.svc:8080`, `http://whisper.inference.svc:8080`.
- Browsers: `ai.local.roggeri.com.br` (llama) / `whisper.local.roggeri.com.br`, behind Pocket ID via tinyauth.
- Tools (scripts, opencode): `https://ai.local.roggeri.com.br/v1` with HTTP Basic auth, one login per tool (1Password: "AI API - <tool>"). Traefik checks these against the sealed secret `inference-api-users` on that host only (`templates/apiauth.yaml`), so they can't open any other app. Add a tool: append an htpasswd line to that secret and reseal. Don't use tinyauth local users for tools — those work on every tinyauth-protected app.
- Docker on pharos (opencode-web): gufo's pinned ClusterIP `http://10.43.163.52:8080` (config in `/home/andre/aquarium-27b/opencode.json`). llama's Service IP stays pinned too (`10.43.105.140`).
- llama.cpp holds no Qwen models any more (deleted 2026-12-11, along with gpt-oss-120b); Qwen4 is served only by gufo.

The llama.cpp router's model list and per-model settings are in `/home/ansible/llamacpp/models/models.ini` on pharos's disk (not in this repo; back it up before editing). MTP draft models live in `/home/ansible/llamacpp/drafts` (mounted at `/drafts`, outside the router's scan dir). gemma-4-26B-A4B uses Unsloth's Q8_0 MTP draft since 2026-12-11: +44% decode, photos unaffected.

llama.cpp and whisper.cpp both use Vulkan (official `server-vulkan` / `main-vulkan` images, pinned by digest); a benchmark on pharos had Vulkan beat ROCm. pharos runs Ubuntu's HWE kernel (7.0); the old locally built ROCm 6.4 whisper image segfaulted on it.

`gufo` (MIT, ROCm, Strix-Halo-only) in the same release serves Qwen4-35B-A3B from Unsloth's UD-Q4_K_XL GGUF + DFlash2 draft in `/home/ansible/gufo/qwen4`, on `gufo.local.roggeri.com.br` / `http://gufo.inference.svc:8080` (model `qwen4-35b-a3b`). pombo, coruja and paperless (chat only; its embeddings stay on llama.cpp) use it since 2026-12-11. Same-request benchmark: ~3,070 tok/s prompt reading at 31k (llama.cpp ~890), 100–118 tok/s writing; on real paperless photos every fact was right. ~36 GiB of GPU memory, nothing mlocked; 3 sessions of 256k context (Qwen4's native size; a 135k-token prompt reads in ~50 s). More sessions raise total throughput (4 parallel: ~163 tok/s total vs ~108 with one) but each request gets slower; its /metrics `predicted_tokens_seconds` is a per-request average since start and a 12 GiB RAM prompt cache (agent follow-up turns on a 19k context start in ~0.3 s instead of ~6 s). Both gufo apps cap thinking with `--reasoning-budget 8192` (default is unlimited at xhigh effort); verified: thinking stops at exactly 8,192 tokens, then the answer starts. Gotchas: options go after `llm` (`gufo serve llm --host ...`), it runs as root to raise memlock, `/ready` is its readiness path. llama.cpp runs with `--models-max 1` (one model loaded at a time: on 2026-12-18 several loads at once, plus gufo starting, overshot memory; with swap on, pharos was unresponsive for minutes until the OOM killer hit llama-server) and `--models-memory-margin 24576`: it sees gufo's GPU memory (not its RAM cache, hence the larger margin) and unloads its least recently used models before overfilling pharos (tested with Qwen4 Q8 next to gufo).

`gufo-flash` serves Qwen3.8 Flash-Next (125B-A6B + 51B n-gram table, UD-Q4_K_XL + DFlash2 + vision, files in `/home/ansible/gufo/flash-next`, Qwen Community License) for long agent tasks: 3 sessions of 256k, ~96 GiB (each extra session measured ~3 GiB), so it can't run beside Qwen4. To change it while in flash mode without switching back: `helmfile -l name=inference --skip-deps sync --set apps.gufo.replicas=0 --set apps.gufo-flash.replicas=1`. It's OFF by default; swap with `utils/pharos-llm-mode.sh flash|qwen4|status` (flash mode stops Qwen4, so pombo/coruja/paperless AI calls fail until you switch back). Both gufo apps have a memory guard (`waitForMemoryGiB`: an init container waits for that much host RAM) so they can never load at once, even if a helmfile sync (which returns to qwen4 mode) runs mid-swap. Measured: 58–67 tok/s writing, ~1,675 tok/s reading at 31k, 135k-token prompt in ~84 s with correct recall; same answers as Qwen4 on the apps' prompts and photos. opencode on André's Mac has it as provider `gufo-flash`.

Tried and dropped (2026-12): halogen (closed source; ~30 GiB locked froze pharos next to llama.cpp; its 4-bit Qwen4 misread facts on photos), Lemonade (auto-sized context to 1,536 tokens; Gufo/Halogen backends need Docker inside the pod; counts models, not GB), lemonnetes (alpha, no Gufo/MTP/hostPath).

Pods on pharos have no DNS: kube-dns is patched to `internalTrafficPolicy: Local` (by hand, 2026-05-24) and CoreDNS can't run on the tainted node. Download things on the host (Docker) instead of in pods.

etcd quorum is home-only: servers are alexandria, ubuntu (opi-1) and pharos; `k3s-node-01` (OCI) is an agent.

## NAS

The NAS (`alexandria`, `ansible@10.8.0.2`) no longer runs Docker Compose apps; everything moved to K3s in 2026-10. Apps that need its disks pin to it (`nodeName`/`nodeSelector` `kubernetes.io/hostname: alexandria`) and mount host paths, e.g. `/archive/media`, `/archive/torrents`, `/archive/data/immich`. Host-path data is backed up by the `restic` release (`k3s/applications/restic/values.yaml`), not Longhorn.

The Intel iGPU is shared through `intel-gpu-plugin` (`gpu.intel.com/i915`, 4 slots, all used by Plex, Jellyfin, Immich server and Immich ML). Pods holding a slot must use the `Recreate` strategy, since a rolling update needs a free slot.
