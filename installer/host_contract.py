"""Fixed, Installer-owned MCP Host deployment contract.

One Switchboard project per Docker daemon (same ownership policy as Core).
The image tag is an exact reviewed source revision, never latest.
"""
HOST_SERVICE = "mcp_host"
HOST_REVISION = "7e709adeac58e8c248ffdc805a05ec0b53bb7856"
HOST_IMAGE = "switchboard-mcp-host:" + HOST_REVISION
HOST_REPOSITORY = "https://github.com/onogai/agent-switchboard-mcp-host.git"
NETWORK = "switchboard-mcp-host"
BRIDGE = "sb-mcp-host"
# Outside Docker's standard automatically allocated IPv4 pools.
SUBNET = "10.253.240.0/28"
GATEWAY = "10.253.240.1"
HOST_IP = "10.253.240.2"
PEERS = {"mcp": "10.253.240.3", "infrastructure_admin": "10.253.240.4"}
DNS = ("1.1.1.1", "9.9.9.9")
OWNER_LABEL = "io.switchboard.host-state-root"
