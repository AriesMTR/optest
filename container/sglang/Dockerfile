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

# ============================================================
# FlagOS sglang app image (optest-managed)
#
# Build args drive all per-vendor configuration; this single
# Dockerfile builds every sglang stack listed in configs.yaml.
#
# Two-layer model:
#   baked:    FlagTree / FlagGems / plugin-fl baked here.
#   hot-patch: ops-test.yaml upgrade step reinstalls a newer
#              daily at test time without a full image rebuild.
#
# Torch / runtime protection:
#   /tmp/protect.txt generated from base constraints + live freeze.
#   Every uv pip install passes -c /tmp/protect.txt.
#
# scipy guard:
#   sglang's unconstrained scipy dep resolves 1.18+ (numpy>=2.0.0)
#   since 2026-08. scipy<1.18 rides the same uv pip install line to
#   prevent the runtime numpy pin from being upgraded.
#
# PYTHONPATH:
#   /opt/triton prepended so xgrammar resolution sees the vendor
#   triton dist-info rather than pulling a generic triton wheel.
#
# Proxy:
#   http_proxy / https_proxy / no_proxy are ARG (not ENV).
# ============================================================

ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# --- Build arguments ------------------------------------------

ARG SGLANG_VERSION=0.5.18
ARG FLAGOS_PYPI=""
ARG FLAGOS_PYPI_DAILY="https://resource.flagos.net/repository/flagos-pypi-daily/simple"
ARG EXTRA_PYPI="https://mirrors.cloud.tencent.com/pypi/simple"
# sglang-fl wheel version on the vendor index (full PEP 440, local segment
# included, e.g. 0.1.dev1+g440208beb). Empty = skip.
ARG SGLANG_FL_VERSION=""
ARG SGL_KERNEL_SHIM_VERSION=""
ARG FLAGTREE_VERSION=""
ARG FLAGTREE_PACKAGE="flagtree"
ARG FLAGGEMS_VERSION=""
ARG APP_ENV=""

# Space-separated list of apt packages to install before uv pip installs.
# Chinese mirrors tried in order; falls back to image default sources.
# Empty = skip apt install entirely.
ARG APT_PACKAGES=""

# Additive uv escape hatch: extra packages installed on top of every
# specialized step below, pinned by -c /tmp/protect.txt. Empty = skip.
#   UV_PACKAGES:         space-separated 'name' / 'name==version' with no
#                        configured index; installed from the public pip
#                        mirrors (tsinghua -> aliyun -> tencent -> 163).
#   UV_INDEXED_PACKAGES: space-separated 'spec|index_url' tokens; each spec is
#                        installed directly from its own index (for wheels not
#                        on the public mirrors, e.g. a vendor or daily index).
ARG UV_PACKAGES=""
ARG UV_INDEXED_PACKAGES=""

ARG http_proxy=
ARG https_proxy=
ARG no_proxy=

# --- Runtime switches baked as ENV ----------------------------
# Must be exported before every sglang install and import to prevent
# flashinfer gate failures and version-check aborts.
ENV SGLANG_IS_FLASHINFER_AVAILABLE=false \
    TORCHINDUCTOR_COMPILE_THREADS=1 \
    SGLANG_SKIP_SGL_KERNEL_VERSION_CHECK=1

# --- Constraint file (torch / runtime protection) -------------

RUN set -e; \
    protect=/tmp/protect.txt; \
    if [ -f /etc/flagos/flaggems-constraints.txt ]; then \
        cp /etc/flagos/flaggems-constraints.txt "${protect}"; \
    else \
        : > "${protect}"; \
    fi; \
    uv pip freeze --python /flagos/bin/python >> "${protect}" 2>/dev/null || true

# --- APT packages (optional system-library dependencies) -------
#
# APT_PACKAGES: space-separated list supplied via --build-arg. Empty = skip.
# Tries Chinese mirrors in order (tsinghua → aliyun → tencent → 163);
# falls back to the image default sources on all-mirror failure.
RUN --mount=type=cache,id=flagos-apt-sglang,target=/var/cache/apt \
    if [ -n "${APT_PACKAGES}" ]; then \
        set -e; \
        _CODENAME="$(. /etc/os-release && echo "${VERSION_CODENAME:-focal}")"; \
        _ORIG="$(cat /etc/apt/sources.list 2>/dev/null || true)"; \
        _INSTALLED=0; \
        for _MIRROR in \
            "http://mirrors.tuna.tsinghua.edu.cn/ubuntu/" \
            "http://mirrors.aliyun.com/ubuntu/" \
            "http://mirrors.cloud.tencent.com/ubuntu/" \
            "http://mirrors.163.com/ubuntu/"; do \
            printf 'deb %s %s main restricted universe multiverse\ndeb %s %s-updates main restricted universe multiverse\ndeb %s %s-security main restricted universe multiverse\n' \
                   "${_MIRROR}" "${_CODENAME}" \
                   "${_MIRROR}" "${_CODENAME}" \
                   "${_MIRROR}" "${_CODENAME}" \
                > /etc/apt/sources.list 2>/dev/null || true; \
            if apt-get update -qq 2>/dev/null && \
               DEBIAN_FRONTEND=noninteractive apt-get install -y \
                   --no-install-recommends ${APT_PACKAGES} 2>/dev/null; then \
                _INSTALLED=1; break; \
            fi; \
            printf '%s\n' "${_ORIG}" > /etc/apt/sources.list 2>/dev/null || true; \
        done; \
        if [ "${_INSTALLED}" -eq 0 ]; then \
            printf '%s\n' "${_ORIG}" > /etc/apt/sources.list 2>/dev/null || true; \
            apt-get update -qq && \
            DEBIAN_FRONTEND=noninteractive apt-get install -y \
                --no-install-recommends ${APT_PACKAGES}; \
        fi; \
    fi

# --- FlagTree (staging-swap) ----------------------------------

RUN --mount=type=cache,id=flagos-uv-${FLAGTREE_PACKAGE},target=/root/.cache/uv \
    set -e; \
    if [ -n "${FLAGTREE_VERSION}" ] && [ -n "${FLAGTREE_PACKAGE}" ]; then \
        rm -rf /opt/flagtree.new; \
        uv pip install \
            --python /flagos/bin/python \
            --index-url "${FLAGOS_PYPI_DAILY}" \
            --extra-index-url "${EXTRA_PYPI}" \
            --no-deps \
            --target /opt/flagtree.new \
            -c /tmp/protect.txt \
            "${FLAGTREE_PACKAGE}==${FLAGTREE_VERSION}"; \
        rm -rf /opt/flagtree; \
        mv /opt/flagtree.new /opt/flagtree; \
    fi

ENV PYTHONPATH=/opt/flagtree:${PYTHONPATH}

# --- FlagGems --------------------------------------------------

RUN --mount=type=cache,id=flagos-uv-flaggems,target=/root/.cache/uv \
    if [ -n "${FLAGGEMS_VERSION}" ]; then \
        uv pip install \
            --python /flagos/bin/python \
            --index-url "${FLAGOS_PYPI_DAILY}" \
            --extra-index-url "${EXTRA_PYPI}" \
            --no-deps \
            -c /tmp/protect.txt \
            "flag-gems==${FLAGGEMS_VERSION}"; \
    fi

# --- sglang (repacked wheel + scipy guard) --------------------
#
# PYTHONPATH prepend ensures xgrammar's triton resolution sees the vendor
# triton dist-info in /opt/triton rather than pulling generic triton.
# scipy<1.18 rides the same install line: sglang's unconstrained scipy
# dep resolves 1.18+ (numpy>=2.0.0) since 2026-08 and would upgrade the
# runtime numpy pin when resolved separately.
RUN --mount=type=cache,id=flagos-uv-sglang,target=/root/.cache/uv \
    PYTHONPATH=/opt/triton${PYTHONPATH:+:${PYTHONPATH}} \
    uv pip install \
        --python /flagos/bin/python \
        --index-url "${FLAGOS_PYPI}" \
        --extra-index-url "${EXTRA_PYPI}" \
        -c /tmp/protect.txt \
        "sglang==${SGLANG_VERSION}+flagos" \
        "scipy<1.18"

# --- sgl-kernel-shim ------------------------------------------
#
# sglang imports sgl_kernel unconditionally; the repacked +flagos wheel
# ships no sgl-kernel dep. The shim provides the import-face; version
# tracks the sglang version on the vendor index.
RUN --mount=type=cache,id=flagos-uv-sgl-kernel-shim,target=/root/.cache/uv \
    if [ -n "${SGL_KERNEL_SHIM_VERSION}" ]; then \
        uv pip install \
            --python /flagos/bin/python \
            --index-url "${FLAGOS_PYPI}" \
            --extra-index-url "${EXTRA_PYPI}" \
            -c /tmp/protect.txt \
            "sgl-kernel-shim==${SGL_KERNEL_SHIM_VERSION}"; \
    fi

# --- sglang-fl (published wheel on the vendor index) ----------
#
# The FL acceleration layer ships as the sglang-fl wheel on the vendor index.
# The full version (local segment included) is pinned — PEP 440 ignores the
# local label in a bare == so a shortened pin would match another build.
RUN --mount=type=cache,id=flagos-uv-sglang-fl,target=/root/.cache/uv \
    if [ -n "${SGLANG_FL_VERSION}" ]; then \
        uv pip install \
            --python /flagos/bin/python \
            --index-url "${FLAGOS_PYPI}" \
            --extra-index-url "${EXTRA_PYPI}" \
            -c /tmp/protect.txt \
            "sglang-fl==${SGLANG_FL_VERSION}"; \
    fi

# --- Extra uv packages (additive escape hatch) ----------------
#
# Installed after every specialized step so extra packages layer on top
# without reordering FlagTree/FlagGems/sglang/sgl-kernel/sglang-fl.
# -c /tmp/protect.txt keeps the torch/runtime matrix pinned.
#   UV_PACKAGES         -> public pip mirrors (tsinghua -> aliyun -> tencent
#                          -> 163); the first mirror that resolves wins.
#   UV_INDEXED_PACKAGES -> each 'spec|index_url' installed from that index.
RUN --mount=type=cache,id=flagos-uv-extra-sglang,target=/root/.cache/uv \
    set -e; \
    if [ -n "${UV_PACKAGES}" ]; then \
        _ok=0; \
        for _m in \
            "https://pypi.tuna.tsinghua.edu.cn/simple" \
            "https://mirrors.aliyun.com/pypi/simple" \
            "https://mirrors.cloud.tencent.com/pypi/simple" \
            "https://mirrors.163.com/pypi/simple"; do \
            if uv pip install \
                    --python /flagos/bin/python \
                    --index-url "${_m}" \
                    -c /tmp/protect.txt \
                    ${UV_PACKAGES}; then \
                _ok=1; break; \
            fi; \
        done; \
        if [ "${_ok}" -eq 0 ]; then \
            echo "uv: all public mirrors failed for: ${UV_PACKAGES}" >&2; \
            exit 1; \
        fi; \
    fi; \
    if [ -n "${UV_INDEXED_PACKAGES}" ]; then \
        for _tok in ${UV_INDEXED_PACKAGES}; do \
            _spec="${_tok%%|*}"; \
            _url="${_tok#*|}"; \
            uv pip install \
                --python /flagos/bin/python \
                --index-url "${_url}" \
                --extra-index-url "${EXTRA_PYPI}" \
                -c /tmp/protect.txt \
                "${_spec}"; \
        done; \
    fi

# --- App env ---------------------------------------------------

RUN if [ -n "${APP_ENV}" ]; then \
        printf '%s\n' "${APP_ENV}" | sed 's/^/export /' \
            > /etc/profile.d/app_env.sh; \
    fi

# --- Serve launcher -------------------------------------------

COPY sglang/sglang-serve /usr/local/bin/sglang-serve
RUN chmod +x /usr/local/bin/sglang-serve

WORKDIR /workspace
CMD ["sglang-serve", "--model-path", "/data/models/Qwen3-0.6B", "--port", "8032", \
    "--mem-fraction-static", "0.6", "--trust-remote-code", \
    "--disable-cuda-graph", "--disable-piecewise-cuda-graph"]
