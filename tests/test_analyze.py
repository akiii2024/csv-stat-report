"""analyze.py の最小テスト。pytest で実行。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_cli(*args: str):
    return subprocess.run([sys.executable, str(ROOT / "analyze.py"), *args], capture_output=True, text=True)


def test_sample_runs_and_writes_outputs(tmp_path):
    out = tmp_path / "out"
    r = run_cli(str(ROOT / "sample/sales_by_store.csv"), "--group", "group", "--value", "daily_sales", "--out", str(out))
    assert r.returncode == 0, r.stderr
    for name in ["report.md", "summary.csv", "tests.json", "fig_dist.png", "fig_box.png", "fig_mean_ci.png"]:
        assert (out / name).exists(), name
    report = (out / "report.md").read_text(encoding="utf-8")
    assert "Welch" in report
    assert "欠損" in report
    payload = json.loads((out / "tests.json").read_text(encoding="utf-8"))
    assert payload["qc"]["n_rows_used"] == 21  # 24行 - 欠損1 - 文字列1 - 群が空1
    assert payload["tests"]["k"] == 2
    assert 0.0 <= payload["tests"]["primary"]["p"] <= 1.0


def test_missing_column_exits_with_error(tmp_path):
    r = run_cli(str(ROOT / "sample/sales_by_store.csv"), "--group", "nope", "--value", "daily_sales", "--out", str(tmp_path))
    assert r.returncode == 2
    assert "群の列がありません" in r.stderr


def test_no_file_exits_with_error(tmp_path):
    r = run_cli(str(tmp_path / "missing.csv"), "--group", "group", "--value", "x", "--out", str(tmp_path))
    assert r.returncode == 2
