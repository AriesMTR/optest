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
# FlagOS Megatron app image (optest-managed)
#
# Single Dockerfile builds every megatron stack in configs.yaml.
# megatron-core provides the training framework; FlagTree/FlagGems
# provide vendor acceleration.
# ============================================================

ARG BASE_IMAGE
FROM ${BASE_IMAGE}

ARG MEGATRON_VERSION=0.18.2+0.3.0

ARG FLAGOS_PYPI=""
ARG FLAGOS_PYPI_DAILY="https://resource.flagos.net/repository/flagos-pypi-daily/simple"
ARG EXTRA_PYPI="https://mirrors.cloud.tencent.com/pypi/simple"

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
RUN --mount=type=cache,id=flagos-apt-megatron,target=/var/cache/apt \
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

# --- Megatron-Core --------------------------------------------

RUN --mount=type=cache,id=flagos-uv-megatron,target=/root/.cache/uv \
    uv pip install \
        --python /flagos/bin/python \
        --index-url "${FLAGOS_PYPI}" \
        --extra-index-url "${EXTRA_PYPI}" \
        -c /tmp/protect.txt \
        "megatron-core==${MEGATRON_VERSION}"

# --- Extra uv packages (additive escape hatch) ----------------
#
# Installed after every specialized step so extra packages layer on top
# without reordering FlagTree/FlagGems/megatron-core. -c /tmp/protect.txt
# keeps the torch/runtime matrix pinned.
#   UV_PACKAGES         -> public pip mirrors (tsinghua -> aliyun -> tencent
#                          -> 163); the first mirror that resolves wins.
#   UV_INDEXED_PACKAGES -> each 'spec|index_url' installed from that index.
RUN --mount=type=cache,id=flagos-uv-extra-megatron,target=/root/.cache/uv \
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

WORKDIR /workspace
