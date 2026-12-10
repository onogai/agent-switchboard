# Trusted MCP Host recipe planner

The canonical pure Python planner is `host/recipes.py` in the MCP Host
repository. Core carries a byte-identical, reviewed copy in
`gateway/host_recipe_plan.py`, pinned by `host_recipe_plan.source.json`.
This avoids a new package, a new runtime service, or network access during
Core installation and approval. Do not edit the Core copy independently.

The trusted approval producer uses `render_installation_plan` to show
the exact checkout, commit verification, dependency and launch argv,
build/runtime environment and migration/lockfile warnings. It binds the
rendered plan and recipe to the immutable approval snapshot. The exact
endpoint and port are reserved before human review; the operation ID is
used for the prepared version directory. Rejected requests leave an inert
gated reservation. The executor re-renders the plan and fails closed if
it differs or is missing. No unreviewed commands or substitutions.

Update the Host source first, review it, copy the exact file and record its
commit and Git blob SHA. Core unit tests verify the pin; cross-repository
integration must call `python scripts/check-host-recipe-plan.py <host-checkout>`
against the exact Host image source revision. Do not fetch code at runtime
or trust Host-generated approval text. A deployment version with an
incompatible planner must not be used.

- Pip-based Python recipes may specify exact `python_dependencies` in the application venv (e.g. `mcp==1.26.0`). `python_packages` remains the separate auxiliary tools venv. Both are part of the immutable reviewed plan.
- Preparation uses version-local disk-backed dependency caches, removed after installation; runtime `/tmp` remains bounded.
