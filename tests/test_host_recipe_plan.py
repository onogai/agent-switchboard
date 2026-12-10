"""The trusted recipe planner is a pinned byte-identical Host source file."""
import hashlib
import json
from pathlib import Path
import unittest

from gateway import host_recipe_plan as plan


class RecipePlanTests(unittest.TestCase):
    def test_pinned_source(self):
        path = Path(plan.__file__)
        pin = json.loads(path.with_suffix(".source.json").read_text())
        data = path.read_bytes()
        blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        self.assertEqual(blob, pin["git_blob_sha"])

    def test_metadata_does_not_change_execution(self):
        recipe = {"id": "example", "repository": "https://github.com/example/server.git",
                  "commit": "a"*40, "recipe": "python-project", "transport": "stdio", "command": ["server"]}
        kwargs = dict(app_dir="/apps/example", state_dir="/state/example", port=8100)
        decorated = {**recipe, "display_name": "Example", "description": "Description", "icon": "finance"}
        self.assertEqual(plan.render_installation_plan(recipe, **kwargs),
                         plan.render_installation_plan(decorated, **kwargs))
        for bad in ({"icon": "https://example.com/icon"}, {"display_name": "x"*81}, {"description": ""}):
            with self.assertRaises(ValueError):
                plan.validate_recipe({**recipe, **bad})

    def test_preview_uses_canonical_recipe_rendering(self):
        recipe = {
            "id": "example", "repository": "https://github.com/example/server.git",
            "commit": "a"*40, "recipe": "node-npm-unlocked", "transport": "stdio",
            "command": ["node", "${APP_DIR}/index.js"],
            "env": {"FIXTURE_STATE": "${STATE_DIR}"},
            "python_packages": ["example==1.0"],
            "migration_warning": "Irreversible state migration",
        }
        rendered = plan.render_installation_plan(recipe, app_dir="/data/apps/example-version",
                                                state_dir="/data/state/example", port=8100)
        self.assertEqual(rendered["commit"], recipe["commit"])
        self.assertEqual(rendered["checkout_argv"][1][-1], recipe["commit"])
        self.assertEqual(rendered["dependency_argv"][0], ["npm", "install", "--no-audit", "--no-fund"])
        self.assertEqual(rendered["launch_argv"][-2:], ["node", "/data/apps/example-version/index.js"])
        self.assertEqual(rendered["runtime_environment"]["FIXTURE_STATE"], "/data/state/example")
        self.assertEqual(rendered["build_environment"]["HOME"], "/data/apps/example-version/.build-state")
        self.assertIn(recipe["migration_warning"], rendered["warnings"])
        self.assertEqual(len(rendered["warnings"]), 3)


if __name__ == "__main__":
    unittest.main()
