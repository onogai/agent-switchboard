# Install Switchboard

Switchboard connects both local and cloud-based MCP clients to your tools. Install Core and Manager first, then choose the connectivity and add-ons you need. Google OAuth, a public domain, HTTPS, a reverse proxy, a VPN and a VPS are not installation prerequisites.

## 1. Install Core and Manager

Use a dedicated Linux host or VM with Git, Python 3.10+ and Docker Engine with Compose v2. Run as a non-root user with Docker access.

```bash
git clone --recurse-submodules https://github.com/onogai/agent-switchboard.git
cd agent-switchboard
./switchboard install
```

Open [http://localhost:18770/admin/](http://localhost:18770/admin/) on the Docker host. For a remote VM, use an SSH tunnel, for example:

```bash
ssh -N -L 18770:127.0.0.1:18770 user@docker-host
```

Manager and the public MCP listener bind to loopback by default. Manager starts without PIN protection: anyone who can reach it has administrative access. Keep it private; optionally set a six-digit PIN in **Security**. Do not publish Manager on the public MCP domain.

## 2. Connect tools

In Manager, open **Gateway**. The built-in Switchboard Control source is already registered. For a first test, review and approve the read-only `switchboard_status` tool, pin it so it is directly visible to clients, and grant it to the profile you intend to use.

To add an existing HTTP(S) MCP server:

1. Add a source with its full MCP endpoint URL and, if needed, a Bearer credential. The URL must be reachable from the Gateway container.
2. Refresh its tool catalog.
3. Review the desired tool contracts and explicitly grant the tools to an enabled access profile.

Profiles define which tools a client can use. The default **Interactive** and **Unattended** profiles are descriptive names, not enforcement of human supervision. You can create additional profiles. Access requires an enabled source, approved tool, enabled profile and explicit grant. Leave administrative Control tools ungranted unless you want an agent to change its own access or Gateway configuration.

## 3. Connect your agent

Choose either of these connectivity options. Both use the same tool contracts and grants.

### Private MCP access

For local agents and automation running on the trusted Switchboard Docker network, enable **Private Bearer** on the desired profile in Gateway's **Access profiles** dialog. Unattended has this enabled by default on a fresh install.

- MCP endpoint: `http://mcp:8767/mcp` (Streamable HTTP).
- Authentication: `Authorization: Bearer <profile token>`.
- Trusted managed add-ons that require Core MCP receive the Unattended token automatically in their own protected state. For an independent local client, arrange trusted network access and secure credential provisioning; the token is not displayed in Manager.
- This listener has no published host port. A client on the host or another machine does not automatically have access to Docker DNS or this port.

No Google OAuth or HTTPS is required on the trusted private Docker network. Do not expose this private HTTP listener to the Internet. For a local client outside that network, the OAuth option below is also available.

### External MCP access (including ChatGPT)

Some clients, such as ChatGPT, need a reachable remote HTTPS endpoint. ChatGPT supports different authentication modes, but Switchboard's public MCP endpoints currently require Google OAuth. This is independent of the private Bearer listener.

1. Choose a DNS name, e.g. `mcp.example.org`, and arrange a trusted HTTPS reverse proxy or tunnel reachable by your client.
2. Forward requests to the Core listener (default host endpoint `http://127.0.0.1:18766`). Preserve the original Host, protocol, all paths and streaming responses; never forward Manager. If the proxy is on a different host, set `BIND_ADDRESS` to the Docker host's reachable private address in the persistent `deployment.env` and run `./switchboard up`. Restrict access to the raw HTTP port.
3. Create a Google OAuth **Web application** client in Google Cloud, configure its consent screen and test users as needed, and register the exact redirect URI:
   `https://mcp.example.org/mcp/interactive/auth/callback`.
4. In Manager → **Security → Google OAuth**, enter `https://mcp.example.org` as the public origin (no path), the client ID, secret and allowed verified Google email. Save, then run `./switchboard restart-core`.
5. Enable Public OAuth for the desired profile and approve/grant the intended tools.

For Nginx, the repository includes [an example virtual host](deploy/nginx/switchboard.conf.example) for Debian/Ubuntu. Point DNS at the proxy, replace the example domain and upstream address, enable the configuration, and provision a trusted TLS certificate (e.g. Certbot). An existing HTTPS proxy works equally well. A VPS and Tailscale/WireGuard are optional ways of reaching a private backend, not requirements; a tailnet-only address is not directly reachable by a cloud client.

**ChatGPT:** follow the [custom MCP connection instructions](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) for your account/workspace. Create a custom MCP connection with URL `https://mcp.example.org/mcp/interactive/`, select OAuth and sign in with the allowed Google account. Custom MCP access depends on your plan and workspace settings.

Ask the agent to call `switchboard_status`. Verify that the expected tool is available and returns a result. A local health check alone does not verify external login or tool access.

For other profiles use `/mcp/unattended/` or `/mcp/profiles/PROFILE_ID/` with the corresponding Google callback URI (append `auth/callback` to the resource URL) and Public OAuth enabled.

## 4. Install optional add-ons

Add-ons are installed separately from trusted Git repositories. They may have their own prerequisites, credentials and activation steps. Review the add-on README and select a compatible revision before installation. Examples:

```bash
./switchboard addon install https://github.com/onogai/agent-switchboard-knowledge.git
./switchboard addon install https://github.com/onogai/agent-switchboard-telegram.git
./switchboard addons
```

Other add-ons include [Tasks](https://github.com/onogai/agent-switchboard-tasks), [YouTube](https://github.com/onogai/yt-dlp-mcp) and [Amazon](https://github.com/onogai/agent-switchboard-amazon). Tasks requires its documented host preparation (including AppArmor) before use. Review and grant newly discovered tools in Manager.

Only install code you trust: native add-on installers execute on the host. Switchboard is designed for a trusted operator, host and Docker daemon, not as a multi-tenant sandbox.

## 5. Update and maintain

```bash
git pull --ff-only
git submodule update --init --recursive
./switchboard up
./switchboard doctor
```

List installed add-ons and their selected Git revisions with `./switchboard addons`
(or `./switchboard addon list`). Update an add-on independently with
`./switchboard addon update NAME`. By default this follows the previously selected
branch or tag. To switch an existing instance to another ref, use
`./switchboard addon update NAME --ref main`. Add `--dry-run` to preview the
selected ref and commit without changing deployment state. A real update saves
the new ref and exact commit before deployment, retaining persistent data. If
deployment fails after that point, `./switchboard addon redeploy NAME` retries
the selected exact commit; it does not follow a moving branch.

Persistent state lives outside the checkout in a sibling directory, `switchboard-state`, by default. It contains databases, credentials, the encryption key and separate add-on state. Preserve the entire directory in private infrastructure-owned backups. Do not delete state or regenerate keys to repair an installation.

To choose another location, pass `--state-root /absolute/path` before the command and use that same path for all subsequent commands. Its parent must exist; the root must be owned by the operator, mode 0700, outside the checkout and not a symlink.

Optional deployment overrides are described in [`.env.example`](.env.example). On first install only, an optional private `.env` supplies these overrides. For retained installations, edit the private `deployment.env` in the state root and apply with `./switchboard up`. Keep credentials out of Git and logs.
