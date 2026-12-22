# Agent instructions — Switchboard Core

- Read the [shared engineering guidelines](https://github.com/onogai/agent-switchboard-shared/blob/main/docs/agents/engineering.md).
- Preserve the separation of Gateway, Manager, Installer and independent add-ons.
- Use the agreed brief as the implementation authority; do not reopen approved architecture without evidence.
- Unit tests: `python -m unittest discover -s tests -p 'test_*.py' -v`.
- Manager frontend (UI/API changes only): `cd admin_ui && npm ci && npm run test:matrix && npm run build`; backend integration uses real HTTP/MCP, not a browser.
- During MCP Host development use Host CI, Host firewall integration and MCP Host deployment integration; explicitly dispatch full Disposable deployment integration before final review and merge.
- Use the dedicated disposable Lima runner for destructive integration tests; see [test environment](docs/host-deployment.md#disposable-lima-runner-contract).
- Keep public and untrusted workflows off the private runner.
