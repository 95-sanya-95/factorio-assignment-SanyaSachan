import argparse
import json
import shlex
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "tests" / "data"


def run_case(command: str, fixture: str) -> dict:
    cmd = shlex.split(command)
    input_path = DATA_DIR / fixture
    proc = subprocess.run(
        cmd,
        input=input_path.read_text(),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run sample factory and belts cases.")
    parser.add_argument("factory_cmd", help="Command to run factory tool, e.g. 'python factory/main.py'")
    parser.add_argument("belts_cmd", help="Command to run belts tool, e.g. 'python belts/main.py'")
    args = parser.parse_args()

    factory_ok = run_case(args.factory_cmd, "factory_sample.json")
    print("Factory sample:", json.dumps(factory_ok, indent=2, sort_keys=True))

    factory_bad = run_case(args.factory_cmd, "factory_infeasible.json")
    print("Factory infeasible sample:", json.dumps(factory_bad, indent=2, sort_keys=True))

    belts_ok = run_case(args.belts_cmd, "belts_sample.json")
    print("Belts sample:", json.dumps(belts_ok, indent=2, sort_keys=True))

    belts_bad = run_case(args.belts_cmd, "belts_infeasible.json")
    print("Belts infeasible sample:", json.dumps(belts_bad, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
