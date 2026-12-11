"""Recipe validation and pure command/environment rendering."""
import re
from pathlib import PurePosixPath

DEFAULT_HOST_NAME = "mcp-host"
RECIPES = {"python-project", "python-uv", "python-requirements", "node-npm", "node-npm-unlocked"}
ID = re.compile(r"[a-z][a-z0-9]{0,31}")
REPO = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?")

def validate_installation_id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("Invalid MCP ID")
    return value


def _string_list(value, name):
    if not isinstance(value, list) or not all(isinstance(v, str) and v and "\0" not in v for v in value):
        raise ValueError("Invalid " + name)
    return value


def validate_recipe(data):
    required = {"id", "repository", "commit", "recipe", "transport", "command"}
    if not isinstance(data, dict) or not required <= data.keys() or data.keys() - required - {"env", "extras", "python_packages", "python_dependencies", "http_path", "migration_warning", "display_name", "description", "icon"}:
        raise ValueError("Invalid recipe fields")
    validate_installation_id(data["id"])
    for field, limit in (("display_name", 80), ("description", 240)):
        if field in data and (not isinstance(data[field], str) or not data[field].strip()
                              or len(data[field]) > limit or any(ord(c) < 32 for c in data[field])):
            raise ValueError("Invalid recipe " + field)
    if "icon" in data and (not isinstance(data["icon"], str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", data["icon"])):
        raise ValueError("Invalid recipe icon (local identifier expected)")
    if "migration_warning" in data and (not isinstance(data["migration_warning"], str)
            or not data["migration_warning"].strip() or len(data["migration_warning"]) > 2000):
        raise ValueError("Invalid migration warning")
    if not isinstance(data["repository"], str) or not REPO.fullmatch(data["repository"]):
        raise ValueError("Expected public GitHub HTTPS repository")
    if not isinstance(data["commit"], str) or not re.fullmatch(r"[a-f0-9]{40}", data["commit"]):
        raise ValueError("Expected exact Git commit SHA")
    if data["recipe"] not in RECIPES or data["transport"] not in ("stdio", "http"):
        raise ValueError("Unsupported recipe or transport")
    if not _string_list(data["command"], "command"):
        raise ValueError("Empty command")
    for field in ("extras", "python_packages", "python_dependencies"):
        _string_list(data.get(field, []), field)
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", x) for x in data.get("extras", [])):
        raise ValueError("Invalid extra")
    if data.get("extras") and data["recipe"] != "python-uv":
        raise ValueError("Extras require python-uv")
    if data.get("python_dependencies") and data["recipe"] not in ("python-project", "python-requirements"):
        raise ValueError("Application Python dependency pins require a pip-based recipe")
    if any(not re.fullmatch(r"[A-Za-z0-9_.-]+(?:\[[A-Za-z0-9_,.-]+\])?==[A-Za-z0-9_.+-]+", x)
           for field in ("python_packages", "python_dependencies") for x in data.get(field, [])):
        raise ValueError("Additional Python packages require exact versions")
    env = data.get("env", {})
    if not isinstance(env, dict) or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) or not isinstance(v, str) or "\0" in v for k,v in env.items()):
        raise ValueError("Invalid environment")
    if set(env) & {"PATH", "HOME", "APP_DIR", "STATE_DIR", "MCP_PORT", "PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "LD_PRELOAD", "LD_LIBRARY_PATH"}:
        raise ValueError("Reserved environment variable")
    path = data.get("http_path", "/mcp")
    if not isinstance(path, str) or not re.fullmatch(r"/[A-Za-z0-9_/-]+", path) or "//" in path or (data["transport"] == "stdio" and path != "/mcp"):
        raise ValueError("Invalid HTTP path")
    return data


def build_environment(rec, app, state):
    values = {"APP_DIR": str(app), "STATE_DIR": str(state), "MCP_PORT": str(rec["port"])}
    env = {"PATH": "/opt/host-venv/bin:/usr/local/bin:/usr/bin:/bin",
           "HOME": str(state), "LANG": "C.UTF-8", "PYTHONUNBUFFERED": "1",
           "UV_PYTHON_INSTALL_DIR": "/opt/python", "UV_PYTHON_DOWNLOADS": "never",
           "UV_CACHE_DIR": str(state / "uv-cache") if state == app / ".build-state" else "/tmp/uv-cache",
           "npm_config_cache": str(state / "npm-cache") if state == app / ".build-state" else "/tmp/npm-cache",
           "GIT_TERMINAL_PROMPT": "0", **values}
    env["PATH"] = ":".join([str(app / ".venv/bin"), str(app / ".tools/bin"), str(app / "node_modules/.bin"), env["PATH"]])
    if state == app / ".build-state":
        env["TMPDIR"] = str(state)
    env.update({k: expand_variables(v, values) for k,v in rec.get("env", {}).items()})
    return env


def expand_variables(value, values):
    return re.sub(r"\$\{([A-Z_]+)\}", lambda m: values[m.group(1)], value)


def launch_argv(rec, env, host_name=DEFAULT_HOST_NAME):
    argv = [expand_variables(x, env) for x in rec["command"]]
    if rec["transport"] == "http":
        return argv
    return ["/opt/host-venv/bin/mcp-proxy", "--host", "0.0.0.0", "--port", str(rec["port"]),
            "--allowed-host", f"{host_name}:{rec['port']}", "--initialization-timeout", "60",
            "--cwd", rec["app"], "--pass-environment", "--", *argv]


def mcp_endpoint(rec, host_name=DEFAULT_HOST_NAME):
    return f"http://{host_name}:{rec['port']}{rec.get('http_path', '/mcp')}"


def checkout_argv(recipe):
    return [
        ["git", "init", "-q"],
        ["git", "fetch", "--depth=1", recipe["repository"], recipe["commit"]],
        ["git", "checkout", "--detach", "FETCH_HEAD"],
    ]


def commit_verification_argv():
    return ["git", "rev-parse", "HEAD"]


def dependency_argv(recipe, app_dir):
    """The exact ordered dependency/build commands, without running anything."""
    app_dir = PurePosixPath(app_dir)
    kind = recipe["recipe"]
    if kind == "python-uv":
        commands = [["uv", "sync", "--locked", "--no-dev", "--no-editable",
                     *[x for extra in recipe.get("extras", []) for x in ("--extra", extra)]]]
    elif kind.startswith("python-"):
        args = ["."] if kind == "python-project" else ["-r", "requirements.txt"]
        commands = [
            ["uv", "venv", "--python", "3.12", ".venv"],
            ["uv", "pip", "install", "--python", str(app_dir / ".venv/bin/python"), *args, *recipe.get("python_dependencies", [])],
        ]
    else:
        commands = [
            ["npm", "ci" if kind == "node-npm" else "install", "--no-audit", "--no-fund"],
            ["npm", "run", "build", "--if-present"],
        ]
    if recipe.get("python_packages"):
        commands.extend([
            ["uv", "venv", "--python", "3.12", ".tools"],
            ["uv", "pip", "install", "--python", str(app_dir / ".tools/bin/python"),
             *recipe["python_packages"]],
        ])
    return commands


def render_installation_plan(recipe, *, app_dir, state_dir, port, host_name=DEFAULT_HOST_NAME):
    """Pure plan for the trusted approval UI and the Host's exact execution.

    Paths/port are supplied by Core; a review may render explicit reservation
    placeholders before allocation. No filesystem or network access.
    """
    validate_recipe(recipe)
    app_dir, state_dir = PurePosixPath(app_dir), PurePosixPath(state_dir)
    record = {**recipe, "app": str(app_dir), "port": port}
    build_env = build_environment(record, app_dir, app_dir / ".build-state")
    runtime_env = build_environment(record, app_dir, state_dir)
    warnings = []
    if recipe["recipe"] in ("python-project", "python-requirements", "node-npm-unlocked"):
        warnings.append("This recipe does not enforce a complete dependency lockfile.")
    if recipe.get("python_packages") or recipe.get("python_dependencies"):
        warnings.append("Additional Python packages pin direct versions, not necessarily transitive dependencies.")
    if recipe.get("migration_warning"):
        warnings.append(recipe["migration_warning"])
    return {
        "commit": recipe["commit"],
        "working_directory": str(app_dir),
        "checkout_argv": checkout_argv(recipe),
        "commit_verification_argv": commit_verification_argv(),
        "dependency_argv": dependency_argv(recipe, app_dir),
        "build_environment": build_env,
        "runtime_environment": runtime_env,
        "launch_argv": launch_argv(record, runtime_env, host_name),
        "endpoint": mcp_endpoint(record, host_name),
        "warnings": warnings,
    }
