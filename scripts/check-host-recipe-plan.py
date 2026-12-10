#!/usr/bin/env python3
"""Verify the selected Host checkout matches Core's trusted recipe planner.

Run during cross-repository integration before building either image:
    python scripts/check-host-recipe-plan.py ../agent-switchboard-mcp-host
No network or runtime Host response participates in this check.
"""
import argparse
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("host_checkout", type=Path)
args = parser.parse_args()
core = Path(__file__).resolve().parents[1] / "gateway" / "host_recipe_plan.py"
host = args.host_checkout / "host" / "recipes.py"
if core.read_bytes() != host.read_bytes():
    parser.exit(1, "Host recipe planner mismatch: review and update the pinned Core copy\n")
print("Host recipe planner matches trusted Core copy")
