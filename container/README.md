# Container Images

This directory contains optest-managed application container images for
vLLM, Megatron, and sglang across all supported vendor stacks.

## Directory layout

```
container/
├── configs.yaml             Central config: platforms (vendor → backend → runtime); apps overlay
├── vllm/
│   ├── Dockerfile           Single Dockerfile for all vllm stacks
│   └── vllm-serve           Launcher script (sources vendor env, execs vllm)
├── megatron/
│   └── Dockerfile           Single Dockerfile for all megatron stacks
├── sglang/
│   ├── Dockerfile           Single Dockerfile for all sglang stacks
│   └── sglang-serve         Launcher script (execs sglang.launch.server)
├── scripts/
│   ├── gen_matrix.py        Generate GitHub Actions matrix from configs.yaml
│   └── verify_image.py      Op gate: per-operator check against verify/<repo>/<stack>.json
└── verify/
    ├── verify-vllm-backend.sh     Serve test + dependency matrix check for vllm
    ├── verify-sglang-backend.sh   Serve test + dependency matrix check for sglang
    └── <repo>/
        └── <stack>.json           Per-operator passing ops list
```

`<repo>` is the target repository name (e.g. `flaggems`).
`<stack>` is the stack key (e.g. `ascend-910b-cann9.0.0`, `nvidia-h800-cuda13.0`).
Example: `container/verify/flaggems/ascend-910b-cann9.0.0.json`.

## Workflow

`.github/workflows/app-image.yaml` builds, verifies, and optionally pushes
images. Trigger via workflow_dispatch with:

| Input | Description |
| --- | --- |
| `app` | `vllm`, `megatron`, `sglang`, or `all` |
| `stack` | Comma-separated stack keys (empty = all stacks for the app) |
| `push` | `true` to push to Harbor after the verify gate passes |

`image_version` is auto-computed as `YYYYMMDD-sha8` from the optest checkout;
it is not a manual input so every build is distinct and traceable.

## Stack key convention

Pattern: `{vendor}-{backend}-{runtime}{version}`, synced to the three fields
`flagos-gpu-check` reports: vendor, device (hardware model = backend), and
runtime + runtime_version. The backend segment is lowercased (Docker repo
paths must be lowercase); `matrix.backend` keeps its original case for the
backend-YAML lookup.

Embedding the backend keeps two hardware models that share one runtime
distinct — e.g. ascend 910B and a future 910C both on `cann9.0.0`, or enflame
S60 now and L600 later. Add a sibling backend under the same vendor.

Examples: `ascend-910b-cann9.0.0`, `metax-c550-maca3.10.1.11`,
`nvidia-h800-cuda13.0`

## Platform hierarchy in configs.yaml

The config is **platform-first**: a single `platforms` tree describes each
hardware runtime image once, and each app is an overlay admitted at a leaf.

```yaml
platforms:
  ascend:                              # L1 vendor = gpu-check vendor key
    910B:                              # L2 backend = gpu-check device
      cann9.0.0:                       #              = backends/910B.yaml stem
        base_image: harbor.baai.ac.cn/flagos-runtime/...   # L3 runtime+version
        flagtree_package: flagtree-ascend-cann9.0.0
        # optional platform-wide: env, apt, pip, flagtree_version,
        #                         flaggems_version, skip_build, existing_image
        apps:                          # key presence admits (app, platform)
          vllm:
            plugin_fl_version: "0.5.0.dev0_g814b6d3.d20261117"
          megatron: {}
          sglang: {}
```

The L2 backend key **must** equal the `.github/configs/backends/<backend>.yaml`
stem exactly — `gen_matrix.py` reads that file for the job's `runner_labels`
and `output_base_dir`, so each build reuses the backend's own runner.

App admission is by key presence: an app listed under a leaf's `apps:` map is
built for that platform; omit it to skip (e.g. thead builds `megatron` only).
`gen_matrix.py` merges leaf + per-app overlay field-by-field (overlay wins);
`env` is newline-joined (leaf then app), and `apt`/`uv` maps are merged with
overlay keys winning.

Field placement:

| Field | Level | Notes |
| --- | --- | --- |
| `base_image`, `flagtree_package` | leaf | identical across apps on that platform |
| `flagtree_version`, `flaggems_version` | leaf | override the global `components` defaults |
| `env` | leaf and/or `apps.<app>` | leaf = all apps; app = app-specific |
| `apt`, `uv` | leaf and/or `apps.<app>` | leaf = shared; app = app additions |
| `plugin_fl_version` | `apps.<app>` | vllm/sglang only |
| `flagcx_version` | `apps.vllm` | vllm only |
| `sgl_kernel_shim_version` | `apps.sglang` | sglang only |

Adding a second backend for the same vendor (e.g. a 910C leaf alongside 910B)
only requires a new entry under that vendor with its own `apps:` map.

## apt / uv escape hatch

`apt` and `uv` are **additive** escape hatches — they install on top of the
specialized FlagTree/FlagGems/app steps without reordering them. Both accept a
map (name → `null` for latest, or `{...}`) or a plain list of bare names. Every
Python install runs through `uv pip install`.

```yaml
        apt:                      # system packages via apt-get
          libgomp1:               # latest
          libopenblas-dev: {version: "0.3.21+ds-4"}
        uv:                       # extra Python packages via uv pip install
          some-helper:            # no index_url -> public pip mirrors
          extra-pkg: {version: "1.2.3", index_url: "https://..."}  # that index
```

apt packages install before the `uv` step; the Dockerfiles try Chinese mirrors
in order (tsinghua → aliyun → tencent → 163) and fall back to the image default
sources if all fail (mirrors are hardcoded in the Dockerfile, not configured
here). uv packages install after every specialized step, with
`-c /tmp/protect.txt` so the torch/runtime matrix stays pinned. Index routing
follows `index_url`:

- **No `index_url`** → installed from the public pip mirrors (same
  tsinghua → aliyun → tencent → 163 fallback order); the first mirror that
  resolves the package wins.
- **With `index_url`** → installed directly from that index (tencent as a
  dependency fallback). Use this for wheels not on the public mirrors — a
  vendor index (`flagos-pypi-<vendor>`) or the daily index.

Put `apt`/`uv` at the leaf for all apps on a platform, or under `apps.<app>`
for one app. Omit both when no extras are needed.

## Two-layer version model

- **Baked**: FlagTree / FlagGems / plugin-fl versions in `configs.yaml`
  are installed at docker build time. Update by rebuilding the image.
- **Hot-patch**: `ops-test.yaml`'s "Upgrade configured packages" step
  reinstalls a newer daily version at test time without a full rebuild.
  Use for minor bumps; bake a new image for breaking changes.

## Torch / runtime protection

The Dockerfiles generate `/tmp/protect.txt` from
`/etc/flagos/flaggems-constraints.txt` (written by the runtime base image)
plus a live `uv pip freeze` snapshot. Every `uv pip install` passes
`-c /tmp/protect.txt` so torch, triton, and other pinned runtime packages
are never replaced.

## BuildKit cache

Each `RUN --mount=type=cache` block is keyed by vendor package name and
points to `/root/.cache/uv` inside the container. Docker manages this
cache under the BuildKit storage on the runner host.

The `--cache-from/--cache-to type=local` layer cache is stored at
`<output_base_dir>/docker-build-cache/<vendor>` on the runner.

## Verify process

The verify step runs in two stages:

**Stage 1 — Serve test + dependency matrix check** (vllm and sglang only):
`container/verify/verify-<app>-backend.sh` starts the app container, waits
for the server readiness signal, sends a sample inference request, and
checks that the dependency matrix (torch, triton, flagtree, flag_gems,
numpy) is byte-identical between the runtime base and the app image. Megatron
has no serve launcher so this stage is skipped.

**Stage 2 — Op gate**:
`container/scripts/verify_image.py` runs a temporary container from the
just-built image, installs flagos-optest, and runs FlagGems tests. Results
are parsed **per individual operator** from `summary.json` — the overall
flagos-optest exit code is not used. All operators listed in
`container/verify/<repo>/<stack>.json` must have `result == "passed"` for
the image to be pushed.

If no `.json` file exists for a stack, the gate is skipped and the image is
pushed unconditionally (useful when onboarding a new stack before a baseline
has been confirmed).

## Updating passing_ops lists

After a successful run on known-good hardware:

```bash
python - <<'EOF'
import json, sys
with open("output/FlagGems/summary.json") as f:
    s = json.load(f)
passed = [op for op, d in s.get("ops", {}).items() if d.get("result") == "passed"]
print(json.dumps({"ops": sorted(passed)}, indent=2))
EOF
```

Write the output to `container/verify/<repo>/<stack>.json` and commit it.
Example: `container/verify/flaggems/ascend-910b-cann9.0.0.json`.

## Published image location

`harbor.baai.ac.cn/flaggems/<app><app_version>-<stack>:<image_version>`

Example: `harbor.baai.ac.cn/flaggems/vllm0.32.0-ascend-910b-cann9.0.0:20261127-c0f9bdc8`

## Updating backend container_image references

After publishing a new image, update the `container_image` field in the
relevant backend YAML:

```yaml
# .github/configs/backends/910B.yaml
container_image: harbor.baai.ac.cn/flaggems/vllm0.32.0-ascend-910b-cann9.0.0:20261127-c0f9bdc8
```

For repos that override per-backend images in `repos.yaml`
(FlagGems-sglang, FlagTrain), update their `container_images:` block.
