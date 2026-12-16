"""The one-command demo and the benchmark entry points."""

from __future__ import annotations

from pathlib import Path

import pytest

from thermolab import cli
from thermolab.benchmark import run_case, to_markdown


def test_one_command_demo_measures_presets(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cli.main(["demo", "--presets", "glass,brass", "--compression", "0", "--quiet", "--data", str(tmp_path)])
    out = capsys.readouterr().out
    assert out.count("completed") == 2


def test_benchmark_case_and_table() -> None:
    import asyncio

    row = asyncio.run(run_case("glass", 0.002, 0.0, 1))
    assert abs(row["error_pct"]) < 3
    table = to_markdown([row, {"preset": "x", "true": 1.0, "noise_mk": 1, "drift": 0, "error": "power_ceiling"}])
    assert "| glass |" in table and "failed: power_ceiling" in table
