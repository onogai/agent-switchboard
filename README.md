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

## Platform add-ons

| Add-on | Description |
| --- | --- |
| [Knowledge](https://github.com/onogai/agent-switchboard-knowledge) | Persistent knowledge and semantic search, powered by [SilverBullet](https://github.com/silverbulletmd/silverbullet). |
| [Tasks](https://github.com/onogai/agent-switchboard-tasks) | Scheduled and event-driven automation. |
| [Telegram](https://github.com/onogai/agent-switchboard-telegram) | Messaging, notifications and human approvals. |

## Pre-packaged MCP servers

| MCP server | Description | Upstream / reference |
| --- | --- | --- |
| [YouTube](https://github.com/onogai/yt-dlp-mcp) | Video search, metadata and transcripts. | [kevinwatt/yt-dlp-mcp](https://github.com/kevinwatt/yt-dlp-mcp) |
| [Amazon](https://github.com/onogai/agent-switchboard-amazon) | Product search, prices and offers. | [omkarcloud/amazon-scraper](https://github.com/omkarcloud/amazon-scraper) |
| [RSS](https://github.com/onogai/agent-switchboard-rss) | News aggregation and article retrieval. | [google-rss-mcp](https://github.com/ccw7463/google-rss-mcp) (reference) |
| [Wallapop](https://github.com/onogai/agent-switchboard-wallapop) | Marketplace search and listing management. | [figurophobia/wallapop-mcp](https://github.com/figurophobia/wallapop-mcp) |
| [Chollometro](https://github.com/onogai/agent-switchboard-chollometro) | Deal discovery and monitoring in Spain. | [gek0v/chollometro-cli](https://github.com/gek0v/chollometro-cli) (reference) |
| [iPasen](https://github.com/onogai/agent-switchboard-ipasen) | School information and family administration in Andalusia, Spain. | [boraita/ipasen_mcp](https://github.com/boraita/ipasen_mcp) |

## Installation

**Requirements:** Linux host or VM with Docker Engine and Docker Compose v2, Git and Python 3.10+. Run as a non-root user with Docker access.

### Install Switchboard

```bash
git clone --recurse-submodules https://github.com/onogai/agent-switchboard.git
cd agent-switchboard
./switchboard install
```

Open [Switchboard Manager](http://localhost:18770/admin/) on the Docker host to configure MCP servers, access profiles and tool permissions.

### Connect your agents

- **Local access:** private MCP endpoints with bearer authentication. No cloud account, public IP address, domain or OAuth required.
- **Remote access:** public HTTPS endpoint using a tunnel (e.g. Cloudflare Tunnel) or a reverse proxy, with Google OAuth authentication for ChatGPT and other remote MCP clients.

### Install add-ons

Add-ons are optional and can be installed independently. For example, to enable persistent knowledge:

```bash
./switchboard addon install https://github.com/onogai/agent-switchboard-knowledge.git
```

Discover and approve the new tools in Switchboard Manager.

See the [installation guide](INSTALL.md) for detailed setup, security, connectivity and maintenance instructions.

## License

No license for Switchboard's own code has been granted at this time. Third-party components retain their respective licenses.
