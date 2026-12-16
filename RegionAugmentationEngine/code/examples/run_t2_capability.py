"""Produce and independently read T3 capability reports for both T2 fixture export purposes."""

from argparse import ArgumentParser
from pathlib import Path
import subprocess
import sys

from examples.run_t2_findings import CODE, make_finding_fixture
from region_augmentation.io import load_json, write_bytes, write_json


def run(output):
    output = Path(output).resolve()
    summary = {"engineering_only": True, "cases": {}}
    for purpose in ("preflight", "review"):
        place = output / purpose
        bundle, materials = make_finding_fixture(place / "inputs", purpose=purpose)
        result = subprocess.run([sys.executable, "-m", "region_augmentation", "capability", "--t2-handoff", str(bundle),
                                 "--t2-purpose", purpose, "--materials", str(materials), "--out", str(place)],
                                cwd=CODE, check=True, capture_output=True, text=True)
        report = Path(result.stdout.strip())
        checked = subprocess.run(["node", str(CODE / "examples/check_t2_capability.mjs"), str(report), str(bundle), str(materials)],
                                 cwd=CODE, check=True, stdout=subprocess.PIPE)
        verification = place / "official-readback.json"
        write_bytes(verification, checked.stdout)
        summary["cases"][purpose] = {"report": str(report.relative_to(output)),
                                     "official_readback": str(verification.relative_to(output)),
                                     "outcomes": load_json(report)["outcomes"]}
    write_json(output / "summary.json", summary)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    run(parser.parse_args().out)
