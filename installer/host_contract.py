"""Fixed, Installer-owned MCP Host deployment contract.

One Switchboard project per Docker daemon (same ownership policy as Core).
The image tag is an exact reviewed source revision, never latest.
"""
HOST_SERVICE = "mcp_host"
HOST_REVISION = "9aee591c65d160ecac5a5406c4bae925856cd19b"
HOST_IMAGE = "switchboard-mcp-host:" + HOST_REVISION
HOST_REPOSITORY = "https://github.com/onogai/agent-switchboard-mcp-host.git"
NETWORK = "switchboard-mcp-host"
BRIDGE = "sb-mcp-host"
SUBNET = "172.31.240.0/28"
GATEWAY = "172.31.240.1"
HOST_IP = "172.31.240.2"
PEERS = {"mcp": "172.31.240.3", "infrastructure_admin": "172.31.240.4"}
DNS = ("1.1.1.1", "9.9.9.9")
OWNER_LABEL = "io.switchboard.host-state-root"
