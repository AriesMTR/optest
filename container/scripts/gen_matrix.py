#!/usr/bin/env python3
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

"""Generate a GitHub Actions matrix for the app-image workflow.

Reads container/configs.yaml and .github/configs/backends/<BACKEND>.yaml
and writes a JSON matrix to stdout (one include entry per app/stack).

Usage:
    python container/scripts/gen_matrix.py \\
        --app vllm \\
        --stack ascend-910b-cann9.0.0 \\
        --backends-dir .github/configs/backends

Pass --app all to include every app. Omit --stack to include every stack
for the selected app(s). Omit --image-version to auto-compute YYYYMMDD-sha8
from the current git checkout. The workflow uses the JSON to populate
matrix.include.

Config is platform-first: container/configs.yaml carries a `platforms` tree
(vendor -> backend -> runtime+version leaf) and each app is an overlay admitted
under a leaf's `apps:` map. See that file's header for the full contract.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("PyYAML is required: uv pip install PyYAML")


# ---------------------------------------------------------------------------
# flagos-gpu-check vocabulary (keep in sync with src/flagos_optest/
# gpu_metadata.py VENDOR_NAMES and RUNTIMES). The set-matrix job runs on a bare
# checkout with no optest install, so this is mirrored here rather than
# imported. The guard rejects a platform whose vendor key or runtime name does
# not match what flagos-gpu-check reports and supports.
# ---------------------------------------------------------------------------
_GPU_CHECK_VENDORS = frozenset(
    {
        "nvidia",
        "ascend",
        "cambricon",
        "amd",
        "enflame",
        "hygon",
        "iluvatar",
        "kunlunxin",
        "metax",
        "mthreads",
        "sunrise",
        "thead",
        "tsingmicro",
    }
)
_GPU_CHECK_RUNTIMES = frozenset(
    {
        "cuda",
        "cann",
        "neuware",
        "rocm",
        "tops",
        "dtk",
        "corex",
        "xre",
        "maca",
        "musa",
        "tangrt",
        "ppu",
        "tsm",
    }
)

# Split an L3 runtime key into (runtime_name, runtime_version), e.g.
# "cann9.0.0" -> ("cann", "9.0.0"), "cuda13.0" -> ("cuda", "13.0").
_RUNTIME_KEY_RE = re.compile(r"^([a-z]+)(\d.*)$")


def default_image_version() -> str:
    """Return YYYYMMDD-<sha8> from the current git checkout, or YYYYMMDD-unknown."""
    today = date.today().strftime("%Y%m%d")
    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "--short=8", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        sha = "unknown"
    return f"{today}-{sha}"


def load_yaml(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def backend_runner_labels(backend_name: str, backends_dir: Path) -> list[str]:
    """Return runner_labels list from the backend YAML, or [] if not found."""
    backend_file = backends_dir / f"{backend_name}.yaml"
    if not backend_file.exists():
        return []
    data = load_yaml(backend_file)
    labels = data.get("runner_labels", "")
    if isinstance(labels, list):
        return labels
    return [str(labels)] if labels else []


def backend_output_base_dir(backend_name: str, backends_dir: Path) -> str:
    backend_file = backends_dir / f"{backend_name}.yaml"
    if not backend_file.exists():
        return "/data/github-outputs"
    data = load_yaml(backend_file)
    return data.get("output_base_dir", "/data/github-outputs")


def _app_build_args(app_name: str, app_version: str, stack_cfg: dict) -> dict:
    """Return per-app Dockerfile ARG name → value mapping for docker build."""
    if app_name == "vllm":
        return {
            "VLLM_VERSION": app_version,
            "PLUGIN_FL_VERSION": stack_cfg.get("plugin_fl_version", ""),
            "FLAGCX_VERSION": stack_cfg.get("flagcx_version", ""),
        }
    if app_name == "megatron":
        return {
            "MEGATRON_VERSION": app_version,
        }
    if app_name == "sglang":
        return {
            "SGLANG_VERSION": app_version,
            # plugin_fl_version in configs.yaml is the sglang-fl wheel version
            # on the vendor index.
            "SGLANG_FL_VERSION": stack_cfg.get("plugin_fl_version", ""),
            "SGL_KERNEL_SHIM_VERSION": stack_cfg.get("sgl_kernel_shim_version", ""),
        }
    return {}


def _split_runtime(rt_key: str) -> tuple[str, str]:
    """Split an L3 runtime key into (runtime_name, runtime_version).

    e.g. "cann9.0.0" -> ("cann", "9.0.0"); "cuda13.0" -> ("cuda", "13.0").
    """
    match = _RUNTIME_KEY_RE.match(rt_key)
    if not match:
        sys.exit(
            f"Invalid runtime key {rt_key!r}: expected <runtime-name><version> "
            "such as cann9.0.0 or cuda13.0."
        )
    return match.group(1), match.group(2)


def _validate_gpu_check(vendor: str, runtime: str, where: str) -> None:
    """Fail if vendor/runtime drift from the flagos-gpu-check vocabulary."""
    if vendor not in _GPU_CHECK_VENDORS:
        sys.exit(
            f"Unknown vendor {vendor!r} at {where}: not a flagos-gpu-check "
            f"vendor key. Allowed: {', '.join(sorted(_GPU_CHECK_VENDORS))}."
        )
    if runtime not in _GPU_CHECK_RUNTIMES:
        sys.exit(
            f"Unknown runtime {runtime!r} at {where}: not a flagos-gpu-check "
            f"runtime name. Allowed: {', '.join(sorted(_GPU_CHECK_RUNTIMES))}."
        )


def _join_env(leaf_env: str, app_env: str) -> str:
    """Concatenate platform-level and app-level env, newline-separated."""
    parts = [p for p in (leaf_env or "", app_env or "") if p]
    return "\n".join(parts)


def _normalize_pkg_map(raw) -> dict:
    """Normalize an apt/uv entry into {name: {} | {version?, index_url?}}.

    Accepts a mapping (name -> null | {version, index_url}) or a plain list of
    bare names. Returns an ordered dict preserving declaration order.
    """
    if not raw:
        return {}
    if isinstance(raw, list):
        return {str(name): {} for name in raw}
    normalized: dict = {}
    for name, spec in raw.items():
        normalized[str(name)] = dict(spec) if isinstance(spec, dict) else {}
    return normalized


def _apt_packages_arg(pkgs: dict) -> str:
    """Space-joined APT_PACKAGES value: 'name' or 'name=version' per entry."""
    out = []
    for name, spec in pkgs.items():
        version = spec.get("version")
        out.append(f"{name}={version}" if version else name)
    return " ".join(out)


def _uv_packages_arg(pkgs: dict) -> tuple[str, str]:
    """Return (UV_PACKAGES, UV_INDEXED_PACKAGES) build-arg values.

    Packages split by index routing (user contract):
      * no index_url  -> UV_PACKAGES: space-joined 'name' / 'name==version',
        installed from the public pip mirrors (tsinghua/aliyun/tencent/163).
      * with index_url -> UV_INDEXED_PACKAGES: space-joined 'spec|index_url'
        tokens, each installed directly from that index (for wheels not on the
        public mirrors, e.g. a vendor or daily index). The '|' separator is
        safe: neither a PEP 440 requirement nor a URL contains it.
    """
    public_specs: list[str] = []
    indexed_specs: list[str] = []
    for name, spec in pkgs.items():
        version = spec.get("version")
        req = f"{name}=={version}" if version else name
        index_url = spec.get("index_url")
        if index_url:
            indexed_specs.append(f"{req}|{index_url}")
        else:
            public_specs.append(req)
    return " ".join(public_specs), " ".join(indexed_specs)


def _merge_leaf_overlay(leaf: dict, overlay: dict) -> dict:
    """Merge a platform leaf with a per-app overlay.

    Scalars in the overlay win. `env` is newline-joined (leaf then app). `apt`
    and `uv` maps are merged with overlay keys winning. The leaf's `apps` map
    is dropped — it is the admission list, not a stack field.
    """
    merged = {k: v for k, v in leaf.items() if k != "apps"}
    for key, value in overlay.items():
        if key == "env":
            continue  # handled explicitly below
        if key in ("apt", "uv"):
            base = _normalize_pkg_map(merged.get(key))
            base.update(_normalize_pkg_map(value))
            merged[key] = base
        else:
            merged[key] = value
    merged["env"] = _join_env(leaf.get("env", ""), overlay.get("env", ""))
    merged["apt"] = _normalize_pkg_map(merged.get("apt"))
    merged["uv"] = _normalize_pkg_map(merged.get("uv"))
    return merged


def build_matrix(
    images_yaml: Path,
    backends_dir: Path,
    apps_filter: list[str],
    stacks_filter: list[str],
    image_version: str,
) -> list[dict]:
    config = load_yaml(images_yaml)
    registry_host = config["registry"]["host"]
    registry_project = config["registry"]["project"]
    global_components = config.get("components", {})
    apps_meta = config.get("apps", {})

    matrix = []
    platforms = config.get("platforms", {})

    # Traverse platform-first: vendor (L1) -> backend (L2) -> runtime (L3) leaf,
    # then the apps admitted at that leaf.
    for vendor, backends in platforms.items():
        for backend, runtimes in (backends or {}).items():
            for rt_key, leaf in (runtimes or {}).items():
                leaf = leaf or {}
                runtime, runtime_version = _split_runtime(rt_key)
                _validate_gpu_check(
                    vendor, runtime, f"platforms.{vendor}.{backend}.{rt_key}"
                )

                # Stack key embeds the backend so two hardware models sharing a
                # runtime stay distinct. Lowercased: it is a Docker repo path.
                stack_key = f"{vendor}-{backend.lower()}-{rt_key}"

                # Runner labels and output dir come from the backend YAML; the
                # L2 key equals the backend-YAML stem so each entry reuses that
                # backend's own runner (never a build-infra runner).
                runner_labels = backend_runner_labels(backend, backends_dir)
                output_base_dir = backend_output_base_dir(backend, backends_dir)

                # docker build cache dir lives under output_base_dir, separate
                # from ops-test's uv-cache/<vendor> so the two don't conflict.
                docker_cache_dir = f"{output_base_dir}/docker-build-cache/{vendor}"

                # Vendor PyPI index.
                vendor_pypi = (
                    f"https://resource.flagos.net/repository/flagos-pypi-{vendor}/simple"
                )

                for app_name, overlay in (leaf.get("apps") or {}).items():
                    if apps_filter and app_name not in apps_filter:
                        continue
                    if stacks_filter and stack_key not in stacks_filter:
                        continue

                    merged = _merge_leaf_overlay(leaf, overlay or {})
                    app_version = str(apps_meta.get(app_name, {}).get("version", ""))
                    skip_build = merged.get("skip_build", False)

                    # Published image tag:
                    #   <app><app_version>-<stack>:<image_version>
                    image_tag = (
                        f"{registry_host}/{registry_project}/"
                        f"{app_name}{app_version}-{stack_key}:{image_version}"
                    )

                    # FlagTree: leaf override or global default.
                    ft_global = global_components.get("flagtree", {})
                    flagtree_version = merged.get(
                        "flagtree_version", ft_global.get("version", "")
                    )
                    flagtree_package = merged.get("flagtree_package", "flagtree")

                    # FlagGems: leaf override or global default.
                    fg_global = global_components.get("flaggems", {})
                    flaggems_version = merged.get(
                        "flaggems_version", fg_global.get("version", "")
                    )

                    # apt_packages: space-joined for --build-arg APT_PACKAGES.
                    apt_packages = _apt_packages_arg(merged["apt"])
                    # uv: additive escape hatch -> public packages (public pip
                    # mirrors) + indexed packages (each from its own index).
                    uv_packages, uv_indexed_packages = _uv_packages_arg(
                        merged["uv"]
                    )

                    entry: dict = {
                        "app": app_name,
                        "app_version": app_version,
                        "stack": stack_key,
                        "backend": backend,
                        "vendor": vendor,
                        "runtime": runtime,
                        "runtime_version": runtime_version,
                        "image_tag": image_tag,
                        "runner_labels": runner_labels,
                        "docker_cache_dir": docker_cache_dir,
                        "skip_build": skip_build,
                        "flagos_pypi": vendor_pypi,
                        "flagtree_version": flagtree_version,
                        "flagtree_package": flagtree_package,
                        "flaggems_version": flaggems_version,
                        "apt_packages": apt_packages,
                        "uv_packages": uv_packages,
                        "uv_indexed_packages": uv_indexed_packages,
                        # Flat fields used by per-app verify scripts.
                        "plugin_fl_version": merged.get("plugin_fl_version", ""),
                        "flagcx_version": merged.get("flagcx_version", ""),
                        "sgl_kernel_shim_version": merged.get(
                            "sgl_kernel_shim_version", ""
                        ),
                        "app_env": merged.get("env", ""),
                        # Per-app build args: passed as --build-arg by the workflow.
                        # vllm    → VLLM_VERSION / PLUGIN_FL_VERSION / FLAGCX_VERSION
                        # megatron → MEGATRON_VERSION
                        # sglang  → SGLANG_VERSION / SGLANG_FL_VERSION / SGL_KERNEL_SHIM_VERSION
                        "build_args": _app_build_args(
                            app_name, app_version, merged
                        ),
                    }

                    if skip_build:
                        entry["existing_image"] = merged.get("existing_image", "")
                    else:
                        entry["base_image"] = merged.get("base_image", "")

                    matrix.append(entry)

    return matrix


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate app-image workflow matrix.")
    parser.add_argument(
        "--app",
        default="all",
        help="App to build (vllm|megatron|sglang|all). Default: all.",
    )
    parser.add_argument(
        "--stack",
        default="",
        help="Comma-separated stack keys to build. Empty = all stacks for the app.",
    )
    parser.add_argument(
        "--image-version",
        default=None,
        help=(
            "Image tag version suffix (YYYYMMDD-sha8). "
            "Defaults to auto-computed value from the current git checkout."
        ),
    )
    parser.add_argument(
        "--images-yaml",
        default="container/configs.yaml",
        help="Path to container/configs.yaml.",
    )
    parser.add_argument(
        "--backends-dir",
        default=".github/configs/backends",
        help="Path to backends directory.",
    )
    args = parser.parse_args()

    apps_filter = [] if args.app == "all" else [args.app]
    stacks_filter = [s.strip() for s in args.stack.split(",") if s.strip()]

    image_version = args.image_version or default_image_version()

    repo_root = Path(
        os.environ.get("GITHUB_WORKSPACE", Path(__file__).resolve().parents[2])
    )
    images_yaml = repo_root / args.images_yaml
    backends_dir = repo_root / args.backends_dir

    if not images_yaml.exists():
        sys.exit(f"configs.yaml not found: {images_yaml}")

    matrix = build_matrix(
        images_yaml=images_yaml,
        backends_dir=backends_dir,
        apps_filter=apps_filter,
        stacks_filter=stacks_filter,
        image_version=image_version,
    )

    if not matrix:
        sys.exit("No matching stacks found for the given app/stack filters.")

    print(json.dumps({"include": matrix}, ensure_ascii=False))


if __name__ == "__main__":
    main()
