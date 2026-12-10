"""R1.3 host-side integration contract. No application or Compose topology."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

from gateway.addon_icon import icon_data_uri
from switchboard_shared.deployment import (
    DeploymentError as ContractError, OWNERSHIP_LABEL, instance_name,
    private_directory, private_file, read_bearer, deployment_environment,
    owned_container, shared_aliases,
)

REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
COMMIT = re.compile(r"[0-9a-f]{40}")
FIELDS = {"id", "name", "icon", "mcp_port", "mcp_path", "mcp_auth",
          "ui_port", "ui_path", "ui_auth", "requires_core_mcp"}
REQUIRED = {"id", "name", "mcp_port", "mcp_path"}


def title(value: str) -> str:
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 80
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ContractError("Invalid add-on display name")
    return value.strip()


def repository_url(value: str) -> str:
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise ContractError("Invalid Git repository URL")
    if value.startswith(("https://", "ssh://")):
        try:
            parsed = urlsplit(value)
            if (not parsed.hostname or not parsed.path.strip("/")
                    or parsed.password is not None or parsed.query or parsed.fragment
                    or (parsed.scheme == "https" and parsed.username is not None)
                    or (parsed.scheme == "ssh" and parsed.username not in (None, "git"))):
                raise ValueError
            _ = parsed.port
        except ValueError:
            raise ContractError("Invalid Git HTTPS/SSH repository URL") from None
    elif not re.fullmatch(r"git@[A-Za-z0-9._-]+:[A-Za-z0-9_./-]+", value):
        raise ContractError("Expected a Git HTTPS or SSH repository URL")
    return value


def selected_ref(value: str) -> str:
    if (not isinstance(value, str) or not REF.fullmatch(value)
            or ".." in value or "//" in value or value.endswith(("/", "."))
            or any(p.startswith(".") or p.endswith(".lock") for p in value.split("/"))):
        raise ContractError("Invalid Git ref")
    return value


def selected_commit(value: str) -> str:
    if not isinstance(value, str) or not COMMIT.fullmatch(value):
        raise ContractError("Invalid selected Git commit")
    return value


def read_manifest(checkout: Path) -> dict:
    path = checkout / "switchboard-addon.yaml"
    if path.is_symlink() or not path.is_file():
        raise ContractError("Missing or unsafe switchboard-addon.yaml")
    values = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[:1].isspace() or ":" not in line:
            raise ContractError(f"Unsupported manifest syntax on line {number}")
        key, value = (part.strip() for part in line.split(":", 1))
        if key not in FIELDS or key in values or not value:
            raise ContractError(f"Invalid or repeated manifest field on line {number}")
        if value.startswith(("'", '"')):
            if len(value) < 2 or not value.endswith(value[0]):
                raise ContractError(f"Invalid scalar on line {number}")
            value = value[1:-1]
        if not value or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ContractError(f"Invalid scalar on line {number}")
        values[key] = value
    if not REQUIRED <= values.keys():
        raise ContractError("Manifest requires id, name and MCP endpoint")
    instance_name(values["id"])
    values["name"] = title(values["name"])
    ui = {"ui_port", "ui_path", "ui_auth"} & values.keys()
    if ui and not {"ui_port", "ui_path"} <= ui:
        raise ContractError("UI requires port and path together")
    for prefix in ("mcp", "ui") if ui else ("mcp",):
        port = values[prefix + "_port"]
        endpoint = values[prefix + "_path"]
        mode = values.setdefault(prefix + "_auth", "none")
        if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
            raise ContractError("Invalid integration port")
        if (not re.fullmatch(r"/[A-Za-z0-9/_-]*", endpoint)
                or "//" in endpoint or (prefix == "ui" and endpoint == "/")):
            raise ContractError("Invalid integration path")
        if mode not in {"none", "bearer"}:
            raise ContractError("Invalid integration authentication mode")
    dependency = values.get("requires_core_mcp", "false")
    if dependency not in {"true", "false"}:
        raise ContractError("requires_core_mcp must be true or false")
    values["requires_core_mcp"] = dependency == "true"
    if "icon" in values:
        try:
            icon_data_uri(checkout, values["icon"])
        except ValueError as exc:
            raise ContractError(str(exc)) from exc
    return values


def instance_directory(root: Path, name: str, *, create: bool = False) -> Path:
    """Root is already validated by deployment_config.state_root."""
    instance_name(name)
    private_directory(root)
    parent = private_directory(root / "addons", create=create)
    return private_directory(parent / name, create=create)


def state_directory(instance: Path, *, create: bool = False) -> Path:
    private_directory(instance)
    return private_directory(instance / "state", create=create)


def validate_selection(data: dict) -> dict:
    if (not isinstance(data, dict) or set(data) - {"repository", "ref", "commit", "ui_title"}
            or not {"repository", "ref", "commit"} <= data.keys()):
        raise ContractError("Invalid installation selection")
    result = {"repository": repository_url(data["repository"]),
              "ref": selected_ref(data["ref"]), "commit": selected_commit(data["commit"])}
    if "ui_title" in data:
        result["ui_title"] = title(data["ui_title"])
    return result


def load_selection(instance: Path) -> dict:
    private_directory(instance)
    path = private_file(instance / "installation.json")
    try:
        return validate_selection(json.loads(path.read_text(encoding="utf-8")))
    except (UnicodeError, json.JSONDecodeError):
        raise ContractError("Invalid installation selection") from None


def save_selection(instance: Path, data: dict) -> None:
    """Persist the exact desired revision before deployment changes state."""
    private_directory(instance)
    data = validate_selection(data)
    path = instance / "installation.json"
    if path.exists() or path.is_symlink():
        private_file(path)
    fd, temporary = tempfile.mkstemp(prefix=".selection-", dir=instance)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(instance, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_token(state: Path, name: str) -> str:
    if name not in {"mcptoken", "admintoken", "coretoken"}:
        raise ContractError("Unknown integration credential")
    private_directory(state)
    path = private_directory(state / "secrets") / name
    return read_bearer(path, min_length=32 if name == "admintoken" else 1)
