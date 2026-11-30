#!/bin/bash
# Copyright 2026 FlagOS Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Verify an sglang app image (optest-managed).
#
# Ported from build-infra packaging/sglang/verify/verify-sglang-backend.sh.
# Adaptations for optest:
#   - Runtime base image passed in via --runtime-image (no config re-read).
#   - Device flags read from .github/configs/backends/<BACKEND>.yaml.
#   - Registry host: harbor.baai.ac.cn (no separate build-config.yml).
#   - No from-scratch install path; --app-image mode is primary.
#
# Usage:
#   container/verify/verify-sglang-backend.sh \
#       --app-image <image> \
#       --runtime-image <image> \
#       --vendor <vendor> \
#       --backend <backend> \
#       --stack <stack-key> \
#       [--model-path <path>] \
#       [--serve-timeout <seconds>] \
#       [--ready-timeout <seconds>] \
#       [--skip-serve] \
#       [--sglang-version <version>] \
#       [--watchdog-timeout <seconds>] \
#       [--warmup-timeout <seconds>]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

log_info()  { echo "[verify-sglang] INFO  $*"; }
log_step()  { echo ""; echo "[verify-sglang] ===== $* ====="; }
log_warn()  { echo "[verify-sglang] WARN  $*" >&2; }
log_error() { echo "[verify-sglang] ERROR $*" >&2; }

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
APP_IMAGE=""
RUNTIME_IMAGE=""
VENDOR=""
BACKEND=""
STACK=""
MODEL_PATH="/data/models/Qwen3-0.6B"
SERVE_TIMEOUT=1800
READY_TIMEOUT=1800
SKIP_SERVE=false
SGLANG_VERSION="0.5.18"
SGLANG_PORT=8032
WATCHDOG_TIMEOUT=""
WARMUP_TIMEOUT=""

# hygon needs extra serve flags (page-size / radix-cache).
SERVE_CONTROLLED_ARGS=""

# ---------------------------------------------------------------------------
# Arg parsing
# ---------------------------------------------------------------------------
while [[ $# -gt 0 ]]; do
    case "$1" in
        --app-image)       APP_IMAGE="$2";      shift 2 ;;
        --runtime-image)   RUNTIME_IMAGE="$2";  shift 2 ;;
        --vendor)          VENDOR="$2";          shift 2 ;;
        --backend)         BACKEND="$2";         shift 2 ;;
        --stack)           STACK="$2";           shift 2 ;;
        --model-path)      MODEL_PATH="$2";      shift 2 ;;
        --serve-timeout)   SERVE_TIMEOUT="$2";   shift 2 ;;
        --ready-timeout)   READY_TIMEOUT="$2";   shift 2 ;;
        --skip-serve)      SKIP_SERVE=true;      shift ;;
        --sglang-version)  SGLANG_VERSION="$2";  shift 2 ;;
        --port)            SGLANG_PORT="$2";     shift 2 ;;
        --watchdog-timeout) WATCHDOG_TIMEOUT="$2"; shift 2 ;;
        --warmup-timeout)  WARMUP_TIMEOUT="$2";  shift 2 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done

if [[ -z "${APP_IMAGE}" ]]; then
    log_error "--app-image is required"
    exit 2
fi
if [[ -z "${VENDOR}" ]]; then
    log_error "--vendor is required"
    exit 2
fi
if [[ -z "${BACKEND}" ]]; then
    log_error "--backend is required"
    exit 2
fi

# hygon needs page-size and radix-cache overrides for sglang serve stability.
[[ "${VENDOR}" == "hygon" ]] && SERVE_CONTROLLED_ARGS="--page-size 64 --disable-radix-cache"

VENDOR_BACKEND="${VENDOR}-${BACKEND}"
CONTAINER="flagos-verify-sglang-runtime-$$"
APP_CONTAINER="flagos-verify-sglang-app-$$"
WORK_DIR="/tmp/flagos-verify-sglang-$$"
SERVE_CONTAINER="${APP_CONTAINER}"

# sglang must see these switches at every install and import — exported here
# so the outer docker exec shells inherit them, and also written into the
# container exec blocks below.
SGLANG_SWITCHES="export SGLANG_IS_FLASHINFER_AVAILABLE=false TORCHINDUCTOR_COMPILE_THREADS=1 SGLANG_SKIP_SGL_KERNEL_VERSION_CHECK=1"

# Packages that must not change between BEFORE (runtime) and AFTER (app) snapshots.
WATCH_PKGS="torch triton flag_gems numpy"

# ---------------------------------------------------------------------------
# Runtime image: supplied by the caller (--runtime-image). The workflow passes
# matrix.base_image; standalone callers pass the leaf base_image directly. The
# script no longer re-reads configs.yaml (gen_matrix.py owns that resolution).
# ---------------------------------------------------------------------------
if [[ -z "${RUNTIME_IMAGE}" ]]; then
    log_error "--runtime-image is required (the runtime base image to diff against)"
    exit 2
fi

# Device run flags from backend YAML.
RUN_FLAGS=$(python3 -c "
import yaml, sys
backend_file = '${REPO_ROOT}/.github/configs/backends/${BACKEND}.yaml'
try:
    with open(backend_file) as f:
        cfg = yaml.safe_load(f)
    flags = cfg.get('docker_run_flags', '') or ''
    print(flags)
except FileNotFoundError:
    print('')
")

if [[ " ${RUN_FLAGS} " != *" --network "* ]]; then
    RUN_FLAGS="${RUN_FLAGS} --network host"
fi

# Proxy: relay name-only so values never appear in the log.
PROXY_ENV_ARGS=()
for _v in http_proxy https_proxy no_proxy HTTP_PROXY HTTPS_PROXY NO_PROXY; do
    if [[ -n "${!_v:-}" ]]; then
        PROXY_ENV_ARGS+=(-e "${_v}")
    fi
done
PROXY_RELAY_DESC="$( [[ ${#PROXY_ENV_ARGS[@]} -gt 0 ]] && echo "relaying ${#PROXY_ENV_ARGS[@]} proxy vars" || echo "none" )"

# ---------------------------------------------------------------------------
# Print header
# ---------------------------------------------------------------------------
echo "========================================"
echo "sglang Backend Verification"
echo "========================================"
echo "Vendor-Backend:   ${VENDOR_BACKEND}"
echo "Stack:            ${STACK:-<none>}"
echo "Runtime Image:    ${RUNTIME_IMAGE}"
echo "App Image:        ${APP_IMAGE}"
echo "sglang Version:   ${SGLANG_VERSION}+flagos"
echo "Model Path:       ${MODEL_PATH}"
echo "Proxy relay:      ${PROXY_RELAY_DESC}"
echo ""

# ---------------------------------------------------------------------------
# Cleanup — keep containers for audit (sglang convention from build-infra)
# ---------------------------------------------------------------------------
cleanup() {
    echo ""
    log_info "Containers kept for audit"
    local cid
    for c in "${CONTAINER}" "${APP_CONTAINER}"; do
        cid=$(docker ps --filter "name=${c}" --format '{{.ID}}' 2>/dev/null | head -1)
        echo "  Container id:   ${cid:-<not running>}  (name: ${c})"
    done
    echo "  Serve log:      /tmp/sglang-serve.log (in container) | ${WORK_DIR}/sglang-serve.log (node)"
    echo "  Debug:          docker exec -it ${SERVE_CONTAINER} bash"
    echo "  Free device:    docker rm -f ${CONTAINER} ${APP_CONTAINER}"
    docker cp "${SERVE_CONTAINER}:/tmp/sglang-serve.log" "${WORK_DIR}/sglang-serve.log" 2>/dev/null || true
}
trap cleanup EXIT

# ---------------------------------------------------------------------------
# Step 1: Start runtime container
# ---------------------------------------------------------------------------
log_step "Step 1: Starting runtime container"

mkdir -p "${WORK_DIR}"
docker rm -f "${CONTAINER}" "${APP_CONTAINER}" 2>/dev/null || true

MODEL_MOUNT=""
[[ -d "${MODEL_PATH}" ]] && MODEL_MOUNT="-v ${MODEL_PATH}:${MODEL_PATH}:ro"

# shellcheck disable=SC2086
docker run -d --name "${CONTAINER}" \
    ${RUN_FLAGS} \
    --shm-size=8g \
    -v "${WORK_DIR}:${WORK_DIR}" \
    ${MODEL_MOUNT} \
    "${RUNTIME_IMAGE}" \
    sleep infinity

log_info "Container started: ${CONTAINER}"

# snapshot() emits "<pkg>=<version>" per watched package, using importlib.metadata.
snapshot() {
    local container="${1:-${CONTAINER}}"
    docker exec "${container}" bash -c "
        ${SGLANG_SWITCHES}
        for pkg in ${WATCH_PKGS}; do
            ver=\$(python3 -c \"import importlib.metadata as m; print(m.version('\${pkg}'))\" 2>/dev/null || echo NOT_INSTALLED)
            echo \"\${pkg}=\${ver}\"
        done
    "
}

# ---------------------------------------------------------------------------
# App-image mode: matrix snapshot + import check, then serve
# ---------------------------------------------------------------------------
log_step "App-image mode: verifying ${APP_IMAGE}"

log_step "BEFORE dependency snapshot (runtime image)"
snapshot "${CONTAINER}" | tee "${WORK_DIR}/before.txt"

# shellcheck disable=SC2086
docker run -d --name "${APP_CONTAINER}" \
    ${RUN_FLAGS} \
    --shm-size=8g \
    -v "${WORK_DIR}:${WORK_DIR}" \
    ${MODEL_MOUNT} \
    "${APP_IMAGE}" \
    sleep infinity
log_info "App container started: ${APP_CONTAINER}"

log_step "AFTER dependency snapshot (app image)"
snapshot "${APP_CONTAINER}" | tee "${WORK_DIR}/after.txt"

log_step "Comparing critical-package matrix"
if diff -u "${WORK_DIR}/before.txt" "${WORK_DIR}/after.txt"; then
    log_info "✅ Matrix unchanged: the app image did not overwrite runtime packages"
else
    log_error "❌ Matrix changed: the app image overwrote a runtime package"
    exit 1
fi

log_step "Import check (sglang + sgl_kernel + sglang_fl)"
if docker exec "${APP_CONTAINER}" bash -c "
    ${SGLANG_SWITCHES}
    python3 - <<'PY'
import importlib.metadata
import sglang
import sgl_kernel
import sglang_fl

print('sglang imported:', sglang.__file__)
print('sglang version:', importlib.metadata.version('sglang'))
print('sgl_kernel imported:', sgl_kernel.__file__)
print('sglang_fl imported:', sglang_fl.__file__)
PY
"; then
    log_info "✅ sglang + sgl_kernel + sglang_fl import OK"
else
    log_error "❌ Import failed on app image"
    exit 1
fi

log_info "App-image matrix + import PASSED — proceeding to serve test"

# ---------------------------------------------------------------------------
# Step 2: E2E serve (Qwen3-0.6B, port 8032, 3× chat/completions)
# ---------------------------------------------------------------------------
if [[ "${SKIP_SERVE}" == true ]]; then
    log_info "Step 2: Skipping serve test (--skip-serve)"
else
    log_step "Step 2: E2E serve (Qwen3-0.6B, 3× chat/completions)"

    if [[ ! -d "${MODEL_PATH}" ]]; then
        log_error "Model not found at: ${MODEL_PATH}"
        log_error "Pass --skip-serve for manual debugging only."
        exit 1
    fi

    WATCHDOG_ARGS=""
    [[ -n "${WATCHDOG_TIMEOUT}" ]] && WATCHDOG_ARGS="--watchdog-timeout ${WATCHDOG_TIMEOUT}"
    WARMUP_EXPORT=""
    [[ -n "${WARMUP_TIMEOUT}" ]] && WARMUP_EXPORT="export SGLANG_WARMUP_TIMEOUT=${WARMUP_TIMEOUT}"

    docker exec "${SERVE_CONTAINER}" bash -c "
        ${SGLANG_SWITCHES}
        ${WARMUP_EXPORT}
        rm -f /root/.flaggems/config_cache/TunedConfig_*.db

        echo 'Starting serve...'
        python3 -m sglang.launch_server --model-path '${MODEL_PATH}' \
            --port ${SGLANG_PORT} \
            ${WATCHDOG_ARGS} \
            --mem-fraction-static 0.6 \
            --trust-remote-code \
            --disable-cuda-graph \
            --disable-piecewise-cuda-graph \
            ${SERVE_CONTROLLED_ARGS} \
            > /tmp/sglang-serve.log 2>&1 &

        SERVE_PID=\$!
        echo 'Waiting for serve to become ready...'
        ready=0
        for i in \$(seq 1 \$((${READY_TIMEOUT} / 5))); do
            if ! kill -0 \${SERVE_PID} 2>/dev/null; then
                echo 'serve process exited during startup'
                break
            fi
            if grep -qE 'The server is fired up and ready to roll' /tmp/sglang-serve.log 2>/dev/null; then
                ready=1
                echo \"serve ready after ~\$((i*5))s\"
                break
            fi
            sleep 5
        done
        if [ \"\$ready\" != \"1\" ]; then
            echo 'serve did not become ready in time; last 60 lines:'
            tail -60 /tmp/sglang-serve.log 2>/dev/null || true
            kill \${SERVE_PID} 2>/dev/null || true
            exit 1
        fi

        echo ''
        echo 'Sending 3x chat/completions and checking server info...'
        python3 - <<'PY'
import json, sys, urllib.request

base = 'http://127.0.0.1:${SGLANG_PORT}'
TIMEOUT = ${SERVE_TIMEOUT}

def fetch(path, payload=None, timeout=120):
    url = base + path
    if payload is not None:
        data = json.dumps(payload).encode()
        req = urllib.request.Request(url, data=data,
            headers={'Content-Type': 'application/json'})
    else:
        req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())

# 3x chat completions
for i in range(3):
    body = fetch('/v1/chat/completions', {
        'model': 'default',
        'messages': [{'role': 'user', 'content': 'What is 1+1?'}],
        'max_tokens': 32,
        'temperature': 0,
    }, timeout=TIMEOUT)
    tokens = body['usage']['completion_tokens']
    print(f'Request {i+1}: completion_tokens={tokens}')
    if tokens == 0:
        print(f'ERROR: completion_tokens=0 on request {i+1}', file=sys.stderr)
        sys.exit(1)

# Server info: sampling_backend must be pytorch
for info_path in ('/get_server_info', '/server_info'):
    try:
        info = fetch(info_path)
        backend = info.get('sampling_backend', info.get('backend', ''))
        print(f'sampling_backend={backend} (from {info_path})')
        if 'pytorch' not in backend.lower():
            print(f'ERROR: expected sampling_backend=pytorch, got {backend!r}', file=sys.stderr)
            sys.exit(1)
        break
    except Exception:
        continue

print('SERVE_TEST_PASSED')
PY
    "
    log_info "✅ Serve test passed"
fi

log_info "✅ Verification complete: ${APP_IMAGE}"
