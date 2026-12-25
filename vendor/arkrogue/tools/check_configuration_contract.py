"""Check configuration, resource and diagnostic contracts without starting Player."""

import json
import os
from pathlib import Path
import subprocess
import sys

import jsonschema

ROOT = Path(__file__).resolve().parents[1]


def check_schemas():
    for name in ("cli", "assets"):
        for path in (ROOT / "schemas" / name).glob("*.schema.json"):
            jsonschema.Draft202012Validator.check_schema(json.loads(path.read_bytes()))
    jsonschema.Draft202012Validator.check_schema(
        json.loads((ROOT / "schemas/diagnostic.schema.json").read_bytes())
    )
    for path in (ROOT / "src/arkrogue/spec/topics").glob("*/topic.schema.json"):
        jsonschema.Draft202012Validator.check_schema(json.loads(path.read_bytes()))


def main():
    check_schemas()
    subprocess.run(
        [sys.executable, "-m", "unittest", "tests.spec.test_resolution"],
        cwd=ROOT,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), str(ROOT))),
        },
        check=True,
    )
    print("Configuration contract: OK")


if __name__ == "__main__":
    main()
