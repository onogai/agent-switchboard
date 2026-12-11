#!/usr/bin/env python3
"""Verify the selected Host checkout matches Core's trusted recipe planner.

Run during cross-repository integration before building either image:
    python scripts/check-host-recipe-plan.py ../agent-switchboard-mcp-host
No network or runtime Host response participates in this check.
"""
import argparse
import json
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("host_checkout", type=Path)
args = parser.parse_args()
core = Path(__file__).resolve().parents[1] / "gateway" / "host_recipe_plan.py"
host = args.host_checkout / "host" / "recipes.py"
if core.read_bytes() != host.read_bytes():
    parser.exit(1, "Host recipe planner mismatch: review and update the pinned Core copy\n")
bundled = json.loads((core.parents[1] / "admin_ui/src/hostBundledRecipes.json").read_text())
for recipe_id, recipe in bundled.items():
    if recipe != json.loads((args.host_checkout / "recipes" / (recipe_id + ".json")).read_text()):
        parser.exit(1, "Bundled recipe differs from pinned Host: " + recipe_id + "\n")
print("Host recipe planner and bundled recipes match trusted Core copies")
