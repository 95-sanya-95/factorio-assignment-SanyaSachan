import json
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
FACTORY_MAIN = ROOT / "factory" / "main.py"
DATA_DIR = Path(__file__).resolve().parent / "data"


def run_factory(case: str) -> dict:
    input_path = DATA_DIR / case
    proc = subprocess.run(
        [sys.executable, str(FACTORY_MAIN)],
        input=input_path.read_text(),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout)


def load_payload(case: str) -> dict:
    return json.loads((DATA_DIR / case).read_text())


def test_factory_success():
    payload = load_payload("factory_sample.json")
    result = run_factory("factory_sample.json")
    assert result["status"] == "ok"
    crafts = result["per_recipe_crafts_per_min"]
    modules = payload.get("modules", {})
    target_recipe = payload["recipes"]["green_circuit"]
    machine = target_recipe["machine"]
    prod = 1.0 + float(modules.get(machine, {}).get("prod", 0.0))
    actual_output = crafts["green_circuit"] * prod
    assert pytest.approx(actual_output, rel=1e-6) == payload["target"]["rate_per_min"]

    raw = result["raw_consumption_per_min"]
    for item, cap in payload["limits"]["raw_supply_per_min"].items():
        assert raw[item] <= cap + 1e-6


def test_factory_infeasible_reports_caps():
    payload = load_payload("factory_infeasible.json")
    result = run_factory("factory_infeasible.json")
    assert result["status"] == "infeasible"
    assert result["max_feasible_target_per_min"] < payload["target"]["rate_per_min"]
    hints = set(result["bottleneck_hint"])
    assert "copper_ore supply" in hints
