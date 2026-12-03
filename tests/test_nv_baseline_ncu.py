"""Focused coverage for the NCU profiling arguments and report naming.

Both regressions guarded here silently produced a complete-looking baseline:
every operator kept its measured latency and lost every NCU metric, which the
workflow grades as a mere warning. The module lives in src/nv_baseline, which
is not part of the flagos_optest wheel, so it is loaded by path with torch and
triton stubbed out; nothing here needs a GPU.
"""

import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "src" / "nv_baseline" / "collect_baseline_nvidia.py"


@pytest.fixture(scope="module")
def collector():
    stubs = {
        "torch": types.ModuleType("torch"),
        "triton": types.ModuleType("triton"),
    }
    stubs["torch"].cuda = types.SimpleNamespace()
    spec = importlib.util.spec_from_file_location("_cbn_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs):
        with mock.patch.object(sys, "path", [str(MODULE_PATH.parent), *sys.path]):
            spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def source():
    return MODULE_PATH.read_text(encoding="utf-8")


class TestProfilerEnableState:
    def test_profiling_is_not_disabled_at_process_start(self, source):
        # --profile-from-start off leaves the profiler disabled until the
        # application calls cudaProfilerStart(). The generated profile script
        # never does, so ncu captured no kernel at all and wrote no report:
        # 16096 "produced no report file" lines and zero completed operators in
        # the 2026-11-25 FlagGems run. An NVTX range only filters; it cannot
        # enable profiling. Re-adding this flag requires adding
        # cudaProfilerStart/Stop to _build_profile_script_ops at the same time.
        assert "--profile-from-start" not in source

    def test_the_nvtx_range_the_filter_expects_is_the_one_the_script_pushes(
        self, collector
    ):
        script = collector._build_profile_script_ops(
            "/ops", "some_op", {"shape": [1]}, "torch.float16", warmup=3
        )
        assert 'torch.cuda.nvtx.range_push("kiro_target")' in script
        assert "torch.cuda.nvtx.range_pop()" in script


class TestReportTag:
    """key_shape() returns either a dimension sequence or an opaque string."""

    def test_a_dimension_sequence_keeps_its_readable_form(self, collector):
        tag = collector._report_tag("matmul_persistent", [2, 128, 256], "torch.float16")
        assert tag.startswith("matmul_persistent_2x128x256_")
        assert tag.endswith("_float16")

    @pytest.mark.parametrize(
        "shape",
        [
            # grouped_gemma_rmsnorm: json.dumps(binding)
            json.dumps(
                {"case": 2, "shape": [81000, [[45000, 3]]]}, separators=(",", ":")
            ),
            # triton_reshape_and_cache_flash_per_token_head_quant
            "1/1/64/64/16/contiguous/linear/int8",
            b"1/1/64",
            # Not iterable at all.
            1024,
        ],
    )
    def test_every_shape_form_yields_one_safe_path_segment(self, collector, shape):
        tag = collector._report_tag("op", shape, "torch.float8_e4m3fn")
        # A "/" made ncu export into a directory that does not exist; "{" and
        # '"' made it fail with "Unable to write to file", and both broke the
        # glob that reads the report back.
        assert all(c.isalnum() or c in "._-" for c in tag), tag
        assert len(tag) + len(".ncu-rep.gz") < 255

    def test_shapes_that_share_a_truncated_prefix_stay_distinct(self, collector):
        long_prefix = "d" * 200
        first = collector._report_tag("op", long_prefix + "A", "torch.float16")
        second = collector._report_tag("op", long_prefix + "B", "torch.float16")
        assert first != second
