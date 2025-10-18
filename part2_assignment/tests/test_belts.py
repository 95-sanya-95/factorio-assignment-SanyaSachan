import json
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
BELTS_MAIN = ROOT / "belts" / "main.py"
DATA_DIR = Path(__file__).resolve().parent / "data"


def run_belts(case: str) -> dict:
    input_path = DATA_DIR / case
    proc = subprocess.run(
        [sys.executable, str(BELTS_MAIN)],
        input=input_path.read_text(),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout)


def test_belts_success_max_flow():
    result = run_belts("belts_sample.json")
    assert result["status"] == "ok"
    assert pytest.approx(result["max_flow_per_min"], rel=1e-6) == 1500.0
    flows = {(edge["from"], edge["to"]): edge["flow"] for edge in result["flows"]}
    assert pytest.approx(flows[("s1", "a")], rel=1e-6) == 900.0
    assert pytest.approx(flows[("s2", "a")], rel=1e-6) == 600.0
    assert pytest.approx(flows[("b", "sink")], rel=1e-6) == 900.0
    assert pytest.approx(flows[("c", "sink")], rel=1e-6) == 600.0


def test_belts_infeasible_reports_cut():
    result = run_belts("belts_infeasible.json")
    assert result["status"] == "infeasible"
    assert result["max_flow_per_min"] < 1500.0
    assert result["deficit"]["demand_balance"] > 0
    assert result["deficit"]["tight_edges"], "expected tight edges in certificate"
