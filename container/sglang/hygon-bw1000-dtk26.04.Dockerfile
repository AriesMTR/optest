# image-tag: sglang0.5.18-hygon-bw1000-dtk26.04
# runner-backend: BW1000
# SPDX-License-Identifier: Apache-2.0
#
# Standalone Hygon BW1000 SGLang image (FlagOS repacked wheels).
#
# Mirrors build-infra app/sglang/Containerfile for hygon: install the FlagOS
# repacked srt_empty wheel `sglang==0.5.18+flagos` from flagos-pypi-hygon. That
# wheel is audited torch-free and sgl-kernel-free, so it leaves the runtime's
# vendor torch / triton (FlagTree) / flag_gems matrix untouched. On top of it go
# the backend-agnostic sgl_kernel import-face shim (`sgl-kernel-shim==0.5.18`,
# the module sglang imports unconditionally) and the vendor `compressed-tensors`
# dep (build-infra deps_app.sglang0.5.18 for hygon). torch/triton/flag_gems/
# flagcx come from the dtk26.04 runtime base and are NOT reinstalled. The
# sglang-fl plugin is intentionally omitted for now (per request).
#
# The `+flagos` pin is mandatory: a bare `sglang==0.5.18` would fall through to
# the official wheel on the public fallback and pull a generic torch over the
# vendor torch. `scipy<1.18` rides the sglang install because the wheel's
# unconstrained scipy dep otherwise resolves 1.18+ and drags numpy>=2 over the
# runtime's numpy==1.26.4. PYTHONPATH=/opt/triton keeps the side-dir vendor
# triton dist-info visible so pip does not install a fresh generic triton.
#
# Runtime base: flagos-runtime-hygon-dtk26.04 (Python 3.10) — the sglang wheel is
# published cp310, the shim and compressed-tensors are py3-none-any, and
# build-infra ships this image on dtk26.04 (published sglang0.5.18-hygon-dtk26.04).
#
# Verify goal: `import torch` and `import sglang` with no error.
#
# See container/README.md "Standalone per-vendor Dockerfiles".

ARG BASE_IMAGE=harbor.baai.ac.cn/flagos-runtime/flagos-runtime-hygon-dtk26.04:2.3.0
FROM ${BASE_IMAGE}

# Proxy relayed from CI as --build-arg. ARG (not ENV) keeps it out of the image.
ARG http_proxy=
ARG https_proxy=
ARG no_proxy=

SHELL ["/bin/bash", "-c"]

# DTK environment. ROCM_PATH/HIP_PATH/PATH are baked as ENV so a non-login
# `docker run ... python3` (the import-only verify) sees them without a login
# shell. LD_LIBRARY_PATH is NOT baked here: the base image sets it only for login
# shells, so instead we register the DTK runtime libraries with ldconfig below,
# which puts them on the loader path for every process.
ENV ROCM_PATH=/opt/dtk \
    DTKROOT=/opt/dtk \
    HIP_PATH=/opt/dtk/hip \
    HYHAL_PATH=/opt/hyhal
ENV PATH=/opt/dtk/bin:/opt/dtk/hip/bin:/opt/dtk/llvm/bin:/opt/hyhal/bin:${PATH}

# Put the DTK runtime SMI libraries on the loader path for the non-login
# import-only verify. torch's ROCm build dlopens librocm_smi64.so.2 at
# `import torch`, and on the HIP path torch also imports the amdsmi Python
# package, whose C extension dlopens libamd_smi.so; neither is on the default
# loader path in a non-login `docker run`. Register the directories of both
# (from the base image's own login-shell LD_LIBRARY_PATH plus a direct lookup),
# and, if libamd_smi.so lives outside /opt/dtk/lib (amdsmi's absolute fallback),
# symlink it there too. Diagnostics are printed to the build log. The build
# still fails loudly if librocm_smi64.so.2 stays unresolved. Re-check after a
# DTK package bump.
RUN set -eux; \
    { bash -lc 'printf "%s\n" "${LD_LIBRARY_PATH:-}"' | tr ':' '\n'; \
      find / -xdev \( -name 'librocm_smi64.so*' -o -name 'libamd_smi.so*' \) \
        -printf '%h\n' 2>/dev/null; } \
      | grep -vE '^[[:space:]]*$' | sort -u > /etc/ld.so.conf.d/zz-dtk-runtime.conf; \
    cat /etc/ld.so.conf.d/zz-dtk-runtime.conf; \
    ldconfig; \
    real_amd="$(find / -xdev -name 'libamd_smi.so' 2>/dev/null | head -n1 || true)"; \
    if [ -n "${real_amd}" ] && [ ! -e /opt/dtk/lib/libamd_smi.so ]; then \
      mkdir -p /opt/dtk/lib; ln -s "${real_amd}" /opt/dtk/lib/libamd_smi.so; ldconfig; fi; \
    echo "=== diag libamd_smi.so ==="; find / -xdev -name 'libamd_smi.so*' 2>/dev/null || true; \
    echo "=== diag ldconfig smi ==="; ldconfig -p | grep -iE 'amd_smi|rocm_smi' || true; \
    echo "=== diag torch amdsmi import ==="; grep -rn 'import amdsmi' /flagos/lib/python3.*/site-packages/torch/ 2>/dev/null | head || true; \
    ldconfig -p | grep -q 'librocm_smi64\.so\.2'

ARG SGLANG_VERSION=0.5.18
ARG FLAGOS_PYPI=https://resource.flagos.net/repository/flagos-pypi-hygon/simple
ARG EXTRA_PYPI=https://mirrors.cloud.tencent.com/pypi/simple

# SGLang: the FlagOS repacked srt_empty wheel (+flagos), with scipy pinned below
# the numpy-2 boundary.
RUN PYTHONPATH=/opt/triton \
    pip install --no-cache-dir \
        --index-url "${FLAGOS_PYPI}" --extra-index-url "${EXTRA_PYPI}" \
        "sglang==${SGLANG_VERSION}+flagos" \
        "scipy<1.18"

# sgl_kernel import-face shim (distribution sgl-kernel-shim, module sgl_kernel).
# Its version matches sglang 0.5.18, so no SGLANG_SKIP_SGL_KERNEL_VERSION_CHECK
# is required. Zero deps.
RUN pip install --no-cache-dir \
        --index-url "${FLAGOS_PYPI}" --extra-index-url "${EXTRA_PYPI}" \
        "sgl-kernel-shim==${SGLANG_VERSION}"

# Vendor-conditional app dep (build-infra deps_app.sglang0.5.18 for hygon).
RUN PYTHONPATH=/opt/triton \
    pip install --no-cache-dir \
        --index-url "${FLAGOS_PYPI}" --extra-index-url "${EXTRA_PYPI}" \
        "compressed-tensors==0.17.0+flagos"

WORKDIR /workspace
