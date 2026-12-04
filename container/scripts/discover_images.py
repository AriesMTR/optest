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

"""Discover standalone per-vendor Dockerfiles and emit a build matrix.

This is the discovery half of the standalone container build (see
container/README.md, "Standalone per-vendor Dockerfiles").

Each standalone Dockerfile is self-describing: it carries a greppable header

    # image-tag: vllm0.29.0-metax-c550-maca3.10.1.11
    # runner-backend: C550

and defaults its own base image with `ARG BASE_IMAGE=... / FROM ${BASE_IMAGE}`.
This script globs container/<app>/*.Dockerfile, reads those two header lines,
resolves the runner labels and output base dir from
.github/configs/backends/<backend>.yaml (the single source of truth for
runners), and prints a GitHub Actions matrix as {"include": [...]} on stdout.

Usage:
    python container/scripts/discover_images.py \\
        --app all \\
        --target '' \\
        --backends-dir .github/configs/backends \\
        --image-version 20260101-deadbeef

--app filters by the app directory (vllm|sglang|megatron|all). --target is a
substring matched against the Dockerfile stem (e.g. metax, c550, nvidia); empty
matches every discovered file. --image-version defaults to the
YYYYMMDD-<sha8> computed from the current git checkout.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("PyYAML is required: uv pip install PyYAML")


# Backend-YAML + version helpers. The set-matrix job runs on a bare checkout
# with no optest install, so these stay self-contained here (stdlib + PyYAML).
# They read only .github/configs/backends/<backend>.yaml, never any central
# config.
def default_image_version() -> str:
    """Return YYYYMMDD-<sha8> from the current git checkout, or -unknown."""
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
    """Return runner_labels from the backend YAML as a list, or [] if absent."""
    backend_file = backends_dir / f"{backend_name}.yaml"
    if not backend_file.exists():
        return []
    data = load_yaml(backend_file) or {}
    labels = data.get("runner_labels", "")
    if isinstance(labels, list):
        return labels
    return [str(labels)] if labels else []


def backend_output_base_dir(backend_name: str, backends_dir: Path) -> str:
    """Return output_base_dir from the backend YAML, or the default root."""
    backend_file = backends_dir / f"{backend_name}.yaml"
    if not backend_file.exists():
        return "/data/github-outputs"
    data = load_yaml(backend_file) or {}
    return data.get("output_base_dir", "/data/github-outputs")


# Published image prefix: harbor.baai.ac.cn/flaggems/<image-tag>:<image-version>.
REGISTRY_HOST = "harbor.baai.ac.cn"
REGISTRY_PROJECT = "flaggems"

APPS = ("vllm", "sglang", "megatron")

# Header keys every standalone Dockerfile must carry.
IMAGE_TAG_KEY = "# image-tag:"
RUNNER_BACKEND_KEY = "# runner-backend:"


def _read_header(dockerfile: Path) -> dict:
    """Return {'image_tag': ..., 'runner_backend': ...} from the header lines.

    Scans the leading comment block only; stops at the first `FROM`. A missing
    key is a hard error so a malformed Dockerfile cannot silently drop out of
    the matrix.
    """
    image_tag = ""
    runner_backend = ""
    with open(dockerfile, encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if line.startswith("FROM "):
                break
            if line.startswith(IMAGE_TAG_KEY):
                image_tag = line[len(IMAGE_TAG_KEY) :].strip()
            elif line.startswith(RUNNER_BACKEND_KEY):
                runner_backend = line[len(RUNNER_BACKEND_KEY) :].strip()
    if not image_tag or not runner_backend:
        missing = []
        if not image_tag:
            missing.append(IMAGE_TAG_KEY)
        if not runner_backend:
            missing.append(RUNNER_BACKEND_KEY)
        sys.exit(
            f"{dockerfile}: missing required header key(s): {', '.join(missing)}. "
            "Every standalone Dockerfile needs '# image-tag:' and "
            "'# runner-backend:' before its FROM line."
        )
    return {"image_tag": image_tag, "runner_backend": runner_backend}


def _backend_container_options(backend_name: str, backends_dir: Path) -> str:
    """Return the backend's `container_options` as a single-line string.

    Used by the opt-in import-only verify step for device access (--device,
    --privileged, ...). Empty when the backend YAML is absent or omits it.
    """
    backend_file = backends_dir / f"{backend_name}.yaml"
    if not backend_file.exists():
        return ""
    data = load_yaml(backend_file) or {}
    opts = data.get("container_options", "")
    # A YAML folded scalar (>-) already collapses to one line; normalize any
    # stray whitespace so it drops cleanly into a `docker run` command.
    return " ".join(str(opts).split())


def _backend_container_volumes(backend_name: str, backends_dir: Path) -> str:
    """Return the backend's `container_volumes` as `-v SRC:DST ...` flags.

    The opt-in verify must run the image the same way ops-test does, so the
    host driver stack overlays the image at run time. On Hygon this is how
    /opt/hyhal (which supplies libamd_smi.so, absent from the image itself)
    reaches the container. Empty when the backend YAML is absent or omits the
    key.
    """
    backend_file = backends_dir / f"{backend_name}.yaml"
    if not backend_file.exists():
        return ""
    data = load_yaml(backend_file) or {}
    volumes = data.get("container_volumes", []) or []
    flags: list[str] = []
    for vol in volumes:
        spec = " ".join(str(vol).split())
        if spec:
            flags.append(f"-v {spec}")
    return " ".join(flags)


def discover(
    container_dir: Path,
    backends_dir: Path,
    apps_filter: list[str],
    target: str,
    image_version: str,
) -> list[dict]:
    apps = apps_filter or list(APPS)
    matrix: list[dict] = []

    for app in apps:
        app_dir = container_dir / app
        if not app_dir.is_dir():
            continue
        for dockerfile in sorted(app_dir.glob("*.Dockerfile")):
            stem = dockerfile.name[: -len(".Dockerfile")]
            # The shared ARG-driven Dockerfile is named exactly "Dockerfile"
            # (no .Dockerfile suffix) so it never matches this glob; guard
            # anyway in case a stem is empty.
            if not stem or dockerfile.name == "Dockerfile":
                continue
            if target and target not in stem:
                continue

            header = _read_header(dockerfile)
            backend = header["runner_backend"]
            # Vendor is the first filename segment (lowercase by convention),
            # matching the docker-cache keying the shared system uses.
            vendor = stem.split("-", 1)[0]

            runner_labels = backend_runner_labels(backend, backends_dir)
            if not runner_labels:
                sys.exit(
                    f"{dockerfile}: backend '{backend}' resolved no runner_labels. "
                    f"Check the '# runner-backend:' header against the stems in "
                    f"{backends_dir}/ (e.g. C550, H800, BW1000)."
                )
            output_base_dir = backend_output_base_dir(backend, backends_dir)
            docker_cache_dir = f"{output_base_dir}/docker-build-cache/{vendor}"

            image_tag = (
                f"{REGISTRY_HOST}/{REGISTRY_PROJECT}/"
                f"{header['image_tag']}:{image_version}"
            )

            matrix.append(
                {
                    "app": app,
                    "vendor": vendor,
                    "backend": backend,
                    # Repo-relative path for `docker build --file`.
                    "dockerfile": f"container/{app}/{dockerfile.name}",
                    "image_tag": image_tag,
                    "runner_labels": runner_labels,
                    "docker_cache_dir": docker_cache_dir,
                    # Device/privilege flags for the opt-in verify step.
                    "container_options": _backend_container_options(
                        backend, backends_dir
                    ),
                    # Host bind-mounts (-v ...) so the verify runs the image the
                    # same way ops-test does (e.g. Hygon's /opt/hyhal driver
                    # libs). Empty string when the backend declares none.
                    "container_volumes": _backend_container_volumes(
                        backend, backends_dir
                    ),
                }
            )

    return matrix


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Discover standalone per-vendor Dockerfiles into a build matrix."
    )
    parser.add_argument(
        "--app",
        default="all",
        choices=[*APPS, "all"],
        help="App directory to scan (vllm|sglang|megatron|all). Default: all.",
    )
    parser.add_argument(
        "--target",
        default="",
        help="Substring filter on the Dockerfile stem (e.g. metax, nvidia). "
        "Empty = every discovered file.",
    )
    parser.add_argument(
        "--image-version",
        default=None,
        help="Image tag version suffix (YYYYMMDD-sha8). "
        "Defaults to the git-derived value.",
    )
    parser.add_argument(
        "--container-dir",
        default="container",
        help="Path to the container/ directory holding the app subdirectories.",
    )
    parser.add_argument(
        "--backends-dir",
        default=".github/configs/backends",
        help="Path to the backends directory.",
    )
    args = parser.parse_args()

    apps_filter = [] if args.app == "all" else [args.app]
    image_version = args.image_version or default_image_version()

    repo_root = Path(
        os.environ.get("GITHUB_WORKSPACE", Path(__file__).resolve().parents[2])
    )
    container_dir = repo_root / args.container_dir
    backends_dir = repo_root / args.backends_dir

    if not container_dir.is_dir():
        sys.exit(f"container dir not found: {container_dir}")

    matrix = discover(
        container_dir=container_dir,
        backends_dir=backends_dir,
        apps_filter=apps_filter,
        target=args.target,
        image_version=image_version,
    )

    if not matrix:
        sys.exit("No standalone Dockerfiles matched the given --app/--target filters.")

    print(json.dumps({"include": matrix}, ensure_ascii=False))


if __name__ == "__main__":
    main()
