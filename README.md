# Switchboard

**Connect ChatGPT or any other MCP-compatible agent to your own tools, services and data.**

Give your agents access to self-hosted and external tools, including YouTube and Amazon, persistent memory, unlimited scheduled tasks, and Telegram connectivity.

Automate monitoring, data collection and notifications with little or no LLM token consumption.

Self-hosted. Modular. Under your control.

## Architecture overview

![Switchboard MCP Gateway and modular add-ons](Overview.png)

## What you can do

- Connect MCP servers through one gateway, manage their tool contracts and control which tools each agent can use.
- Give agents persistent, shared knowledge with the Knowledge add-on.
- Schedule tasks or trigger them via webhooks with the Tasks add-on. Collect data and check conditions in code; invoke an LLM only when needed.
- Send messages and notifications through the Telegram add-on.
- Extend your installation with independent add-ons and external MCP servers.

Switchboard was built and extensively used with ChatGPT. Other compatible agent environments can use the same gateway via MCP.

## Get started

Switchboard runs on Linux with Docker. Core and its web-based Manager can be installed without a cloud account, public address or OAuth. Add-ons and remote access are optional.

See the [installation guide](INSTALL.md) to install Switchboard, connect your first agent and add the tools you need.

## License

No license for Switchboard's own code has been granted at this time. Third-party components retain their respective licenses.
