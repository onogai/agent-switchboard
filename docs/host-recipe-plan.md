# Trusted MCP Host recipe planner

The canonical pure Python planner is `host/recipes.py` in the MCP Host
repository. Core carries a byte-identical, reviewed copy in
`gateway/host_recipe_plan.py`, pinned by `host_recipe_plan.source.json`.
This avoids a new package, a new runtime service, or network access during
Core installation and approval. Do not edit the Core copy independently.

The trusted approval producer will use `render_installation_plan` to show
the exact checkout, commit verification, dependency and launch argv,
build/runtime environment and migration/lockfile warnings. It must bind the
rendered plan and recipe to the immutable approval snapshot. If port/version
allocation follows preparation of a request, only explicit Core-owned
reservation placeholders may be resolved later; no unreviewed command,
environment or recipe changes. The final binding belongs to the management
API increment, not this source-sharing refactor.

Update the Host source first, review it, copy the exact file and record its
commit and Git blob SHA. Core unit tests verify the pin; cross-repository
integration must call `python scripts/check-host-recipe-plan.py <host-checkout>`
against the exact Host image source revision. Do not fetch code at runtime
or trust Host-generated approval text. A deployment version with an
incompatible planner must not be used.
