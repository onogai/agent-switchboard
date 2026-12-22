#!/usr/bin/env python3
"""Core/Manager acceptance using a dedicated, empty local Docker daemon."""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from http.cookies import SimpleCookie

CHECKOUT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CHECKOUT))
from installer import install_cli as core
from installer import addon_deployment as native

ROOT = None
PIN1, PIN2 = "271831", "593127"
GATEWAY = "/admin/api/gateway"
SESSION = "/admin/api/session"
PIN = "/admin/api/security/pin"
PROFILES = GATEWAY + "/profiles"
OAUTH = GATEWAY + "/oauth"
PANEL = "/admin/addon-ui/r11-fixture/"
NETWORK = "agent-switchboard_default"


def require(condition, label):
    if not condition:
        raise RuntimeError(label)


def passed(label):
    print("PASS:", label, flush=True)


def run(argv, *, expected=0, input_text=None, capture=False):
    p = subprocess.run([str(x) for x in argv], text=True, input=input_text,
                       stdin=subprocess.DEVNULL if input_text is None else None,
                       stdout=subprocess.PIPE if capture or expected else None,
                       stderr=subprocess.STDOUT if capture or expected else None)
    if p.returncode != expected:
        # Never dump arbitrary child output (may include a test credential).
        raise RuntimeError(f"Command failed: {Path(str(argv[0])).name}, exit {p.returncode}, expected {expected}")
    return p.stdout if capture or expected else ""


def cli(action, root=None, checkout=CHECKOUT, reject=False):
    root = ROOT if root is None else root
    require(root is not None, "Missing disposable state root")
    print(f"CHECK: {action} {root.name}" + (" (expect rejection)" if reject else ""), flush=True)
    return run([checkout / "switchboard", "--state-root", root, action],
               expected=1 if reject else 0)


def compose(*args):
    core.select_state_root(str(ROOT))
    return core.compose(*args)


def manager(code):
    return run(compose("exec", "-T", "infrastructure_admin", "python", "-c", code),
               capture=True).strip()


class HTTP:
    """Explicit independent cookie contexts for trusted loopback HTTP.
    This checks the Secure attribute, not real browser cookie enforcement."""
    def __init__(self, port=18770):
        self.port = port
        self.cookie = ""
        self.csrf = ""

    def request(self, path, status=200, *, method="GET", data=None,
                csrf=True, origin=None, extra=None):
        headers = dict(extra or {})
        if self.cookie:
            headers["Cookie"] = self.cookie
        if data is not None:
            headers["Content-Type"] = "application/json"
            if csrf:
                headers["X-CSRF-Token"] = self.csrf
            headers["Origin"] = origin or f"http://127.0.0.1:{self.port}"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.request(method, path, None if data is None else json.dumps(data), headers)
            reply = conn.getresponse()
            body = reply.read()
            require(reply.status == status, f"{method} {path}: HTTP {reply.status}, expected {status}")
            for name, value in reply.getheaders():
                if name.lower() == "set-cookie":
                    cookies = SimpleCookie()
                    cookies.load(value)
                    for key, morsel in cookies.items():
                        if key == "infrastructure_admin_session":
                            if morsel.value and morsel.value != "null":
                                require(bool(morsel["secure"]), "Session missing Secure attribute")
                                self.cookie = key + "=" + morsel.value
                            else:
                                self.cookie = ""
            try:
                return json.loads(body)
            except ValueError:
                return None
        finally:
            conn.close()

    def session(self, required, authenticated=False):
        data = self.request(SESSION)
        require(data["pin_required"] is required and data["authenticated"] is authenticated,
                f"Unexpected PIN/session mode: required={data['pin_required']}, "
                f"authenticated={data['authenticated']}; expected {required}/{authenticated}")
        self.csrf = data["csrf_token"]
        return data

    def login(self, pin, status=200):
        # Always exercise a fresh login, independent of any previous cookie.
        self.cookie = ""
        self.session(True)
        self.request("/admin/api/login", status, method="POST", data={"pin": pin})
        if status == 200:
            self.session(True, True)

    def pin(self, data, status=200):
        self.request(PIN, status, method="POST", data=data)


def fixture_proxy(client, required, version=None):
    spoof = {"X-Switchboard-Session-ID": "spoofed", "X-Switchboard-Pin-Version": "999"}
    first = client.request(PANEL, extra=spoof)
    require(len(first["session"]) >= 20 and first["session"] != "spoofed"
            and first["version"] != "999", "Proxy trusted browser identity")
    if version is not None:
        require(first["version"] == version, "Incorrect proxy PIN version")
    client.session(required, required)
    client.request(PANEL, 400, method="POST", data={}, csrf=False)
    client.request(PANEL, 400, method="POST", data={}, origin="http://other.test")
    second = client.request(PANEL, method="POST", data={}, extra=spoof)
    require(first == second, "Proxy session identity not preserved")


ECHO = """from http.server import BaseHTTPRequestHandler, HTTPServer
import json
class H(BaseHTTPRequestHandler):
    def reply(self):
        value = json.dumps({"session": self.headers.get("X-Switchboard-Session-ID"),
                            "version": self.headers.get("X-Switchboard-Pin-Version")}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(value)))
        self.end_headers()
        self.wfile.write(value)
    def do_GET(self): self.reply()
    def do_POST(self): self.reply()
    def log_message(self, *args): pass
HTTPServer(("0.0.0.0", 8799), H).serve_forever()
"""

SDK = """import asyncio, sys
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.client.transports import StreamableHttpTransport
url = "http://mcp:8767/mcp"
token = sys.stdin.read().strip()
for headers in ({}, {"Authorization": "Bearer invalid"}):
    try:
        urlopen(Request(url, headers=headers), timeout=5)
    except HTTPError as exc:
        assert exc.code == 401
    else:
        raise AssertionError("Private authentication bypass")
async def main():
    transport = StreamableHttpTransport(url, headers={
        "Authorization": "Bearer " + token,
        "X-Switchboard-Tool-Mode": "direct"})
    async with Client(transport, timeout=15) as client:
        assert {t.name for t in await client.list_tools()} == {"switchboard_status"}
        assert not (await client.call_tool("switchboard_status", {})).is_error
        try:
            denied = await client.call_tool("switchboard_set_tool_grant", {
                "tool_id":"switchboard/status","profile_id":"interactive","enabled":True})
        except ToolError:
            pass
        else:
            assert denied.is_error
asyncio.run(main())
"""


def private_sdk(token):
    require(native.read_core_credential() == token,
            "Private token changed")
    uid, gid = core.operator_identity()
    run(["docker", "run", "--rm", "-i", "--network", NETWORK,
         "--label", "com.docker.compose.project=r11-acceptance-fixture",
         "--user", f"{uid}:{gid}", "--entrypoint", "python",
         "switchboard-core:local", "-c", SDK], input_text=token, capture=True)


def file_digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def identity():
    return (file_digest(ROOT / "core" / "gateway-master.key"), file_digest(ROOT / "core" / "secrets.env"),
            manager("""import hashlib,json,sqlite3,os
from gateway.registry import Registry
r=Registry()
c=r.oauth_config()
with sqlite3.connect(os.environ["ADMIN_DB_PATH"]) as db:
    pin=db.execute("SELECT pin_salt,pin_verifier,pin_version FROM security WHERE id=1").fetchone()
print(json.dumps({"pin":hashlib.sha256(json.dumps(pin).encode()).hexdigest(),"key":hashlib.sha256(c.signing_key.encode()).hexdigest() if c else None,
"secret":hashlib.sha256(c.client_secret.encode()).hexdigest() if c else None,
"profiles":sorted((p["id"],p["label"],p["enabled"],p["public_oauth_enabled"],p["private_token_enabled"]) for p in r.profiles()),
"grants":sorted((t["id"],sorted(t["grants"])) for t in r.tools() if t["grants"])},sort_keys=True))
"""))


def metadata(profile, origin):
    path = "/mcp/" + profile if profile == "interactive" else "/mcp/profiles/" + profile
    http = HTTP(18766)
    auth = http.request("/.well-known/oauth-authorization-server" + path)
    resource = http.request("/.well-known/oauth-protected-resource" + path + "/")
    require(auth["issuer"] == origin + path, "Wrong OAuth issuer")
    require(resource["resource"] == origin + path + "/", "Wrong protected resource")
    http.request(path + "/", 401)


def pin_lifecycle(redeploy=False):
    a, b = HTTP(), HTTP()
    # Normalize disposable test PIN only; never ask the operator for it.
    manager("""import os
from infrastructure_admin import auth
required, version = auth.security_state()
if required:
    auth.set_pin(None, os.environ["ADMIN_PIN_PEPPER"], expected=(required, version))
""")
    a.session(False)
    b.session(False)
    run(["docker", "run", "--rm", "-d", "--name", "addon-r11-fixture",
         "--network", NETWORK, "--label", "com.docker.compose.project=r11-acceptance-fixture",
         "--user", "65534:65534", "--entrypoint", "python",
         "switchboard-core:local", "-c", ECHO], capture=True)
    try:
        core.verify_selected_project()
        # Wait for the local echo server before sending the first proxy request.
        manager("""import time,urllib.request
for attempt in range(20):
    try:
        urllib.request.urlopen("http://addon-r11-fixture:8799/ui/",timeout=1).close()
        break
    except OSError:
        if attempt == 19: raise
        time.sleep(0.25)
""")
        manager("""from gateway.registry import Registry
Registry().set_ui_panel("r11-fixture","Acceptance fixture","http://addon-r11-fixture:8799/ui")
""")
        direct = HTTP()
        fixture_proxy(direct, False)
        a.request(PROFILES, 400, method="POST", data={"id":"r11-denied","label":"Denied"}, csrf=False)
        a.request(PROFILES, 400, method="POST", data={"id":"r11-denied","label":"Denied"}, origin="http://other.test")
        a.pin({"new_pin": PIN1})
        direct.request(PANEL, 401)
        b.request(PROFILES, 401)
        b.login(PIN2, 401)
        b.login(PIN1)
        a.login(PIN1)
        fixture_proxy(a, True)
        a.request(PROFILES, 400, method="POST", data={"id":"r11-denied","label":"Denied"}, csrf=False)
        a.request(PROFILES, 400, method="POST", data={"id":"r11-denied","label":"Denied"}, origin="http://other.test")
        a.pin({"current_pin": PIN1, "new_pin": PIN2})
        b.request(PROFILES, 401)
        b.login(PIN1, 401)
        b.login(PIN2)
        stale_cookie = b.cookie
        if redeploy:
            original = identity()
            cli("install")
            require(identity() == original, "PIN-enabled reinstall changed identity")
            previous = b.request(SESSION)
            require(previous["pin_required"] is True, "PIN disabled by reinstall")
            print("INFO: previous authenticated session after reinstall:",
                  previous["authenticated"], flush=True)
            b = HTTP()
            b.login(PIN1, 401)
            b.login(PIN2)
            passed("PIN-enabled reinstall preserved correct PIN")
        b.session(True, True)
        b.pin({"current_pin": PIN2, "new_pin": None}, 400)
        b.pin({"current_pin": PIN1, "new_pin": None, "confirm": True}, 401)
        b.pin({"current_pin": PIN2, "new_pin": None, "confirm": True})
        b.session(False)
        if redeploy:
            original = identity()
            cli("install")
            require(identity() == original, "PIN-disabled reinstall changed identity")
            b = HTTP()
            passed("PIN-disabled reinstall preserved disabled state")
        b.session(False)
        b.pin({"new_pin": PIN1})
        stale = HTTP()
        stale.cookie = stale_cookie
        stale.request(PROFILES, 401)
        b.login(PIN1)
        b.pin({"current_pin": PIN1, "new_pin": None, "confirm": True})
        b.session(False)
        passed("S5 HTTP PIN lifecycle, stale sessions, CSRF and live proxy" +
               (", enabled/disabled reinstall" if redeploy else ""))
    finally:
        manager('from gateway.registry import Registry; Registry().remove_ui_panel("r11-fixture")')
        run(["docker", "rm", "-f", "addon-r11-fixture"], capture=True)

def public_state():
    """Check current public state without changing saved OAuth or restarting."""
    health = HTTP(18766).request("/healthz")
    require(health["ready"] is True, "Core not ready")
    b = HTTP()
    b.session(False)
    saved = b.request(OAUTH)
    require("client_secret" not in saved and "signing_key" not in saved, "OAuth secret exposed")
    require(health["oauth_configured"] == saved["configured"], "Saved/runtime OAuth differ")
    if saved["configured"]:
        metadata("interactive", saved["public_origin"])
        metadata("acceptance-test", saved["public_origin"])
        HTTP(18766).request("/mcp/unattended/", 404)
    else:
        for path in ("/mcp/interactive/", "/mcp/unattended/",
                     "/mcp/profiles/acceptance-test/",
                     "/.well-known/oauth-authorization-server/mcp/interactive",
                     "/.well-known/oauth-protected-resource/mcp/interactive/",
                     "/.well-known/oauth-authorization-server/mcp/profiles/acceptance-test",
                     "/.well-known/oauth-protected-resource/mcp/profiles/acceptance-test/"):
            HTTP(18766).request(path, 404)
    invalid = {"public_origin":"http://bad.fixture.test","client_id":"fixture-client",
               "allowed_email":"a@fixture.test","client_secret":"fixture-invalid"}
    b.request(OAUTH, 400, method="PUT", data=invalid)
    require(b.request(OAUTH) == saved, "Invalid OAuth update changed state")
    passed("Public MCP gating, OAuth redaction and invalid update rejection")
    return saved


def oauth_lifecycle(token):
    b = HTTP()
    b.session(False)
    initial = public_state()
    cfg = {"public_origin": "https://mcp-a.fixture.test", "client_id": "fixture-client-a",
           "allowed_email": "a@fixture.test"}
    if not initial["configured"]:
        b.request(OAUTH, 400, method="PUT", data=cfg)
        cfg["client_secret"] = secrets.token_urlsafe(32)
    else:
        # Keep the existing signing identity and client secret on repeat runs.
        require(initial["public_origin"] in ("https://mcp-a.fixture.test", "https://mcp-b.fixture.test"),
                "Refusing to overwrite non-fixture OAuth")
    saved = b.request(OAUTH, method="PUT", data=cfg)
    require("client_secret" not in saved and "signing_key" not in saved
            and ("client_secret" not in cfg or cfg["client_secret"] not in json.dumps(b.request(OAUTH))),
            "OAuth secret exposed")
    require(HTTP(18766).request("/healthz")["oauth_configured"] == initial["configured"],
            "OAuth applied without restart")
    if initial["configured"]:
        metadata("interactive", initial["public_origin"])
    else:
        HTTP(18766).request("/mcp/interactive/", 404)
    private_sdk(token)
    cli("restart-core")
    metadata("interactive", cfg["public_origin"])
    HTTP(18766).request("/mcp/unattended/", 404)
    metadata("acceptance-test", cfg["public_origin"])
    before = json.loads(identity()[2])
    update = {"public_origin":"https://mcp-b.fixture.test","client_id":"fixture-client-b","allowed_email":"b@fixture.test"}
    b.request(OAUTH, method="PUT", data=update)
    # A fresh unique name proves lazy construction after saving B.
    dynamic = "r11-dynamic-" + secrets.token_hex(4)
    b.request(PROFILES, method="POST", data={"id":dynamic,"label":"R1.1 dynamic"})
    metadata("interactive", cfg["public_origin"])
    metadata(dynamic, cfg["public_origin"])
    private_sdk(token)
    cli("restart-core")
    metadata("interactive", update["public_origin"])
    metadata(dynamic, update["public_origin"])
    after = json.loads(identity()[2])
    require((before["key"],before["secret"]) == (after["key"],after["secret"]), "OAuth identity changed")
    b.request(PROFILES + "/" + dynamic, method="PUT", data={"public_oauth_enabled":False})
    HTTP(18766).request("/mcp/profiles/" + dynamic + "/", 404)
    b.request(PROFILES + "/" + dynamic + "/delete", method="POST", data={})
    private_sdk(token)
    passed("S6 OAuth redaction, invalid update, A/B startup snapshot, signing identity, private SDK")


def negative(root, work, label, mutate):
    copy = work / ("bad-" + label)
    shutil.copytree(root, copy)
    data = copy / "core"
    mutate(data)
    before = {p.name:file_digest(p) for p in data.iterdir() if p.is_file()}
    output = cli("init", copy, reject=True)
    require("ERROR:" in output, f"{label}: missing rejection diagnostic")
    # SQLite may create/remove WAL/SHM in a validation attempt. Only durable
    # required files and marker must remain byte-identical.
    for name in (".initialized","gateway-master.key","secrets.env","deployment.env"):
        require((data / name).exists() == (name in before), f"{label}: regenerated {name}")
        if name in before:
            require(file_digest(data / name) == before[name], f"{label}: changed {name}")
    for name in ("gateway.sqlite3","admin.sqlite3","activity.sqlite3"):
        require((data / name).exists() == (name in before), f"{label}: recreated DB")
    require(not core.deployment.verify_project(data), "Unexpected services after failed init")
    passed("S4 " + label)


def change_db(path, sql):
    with sqlite3.connect(path) as db:
        db.execute(sql)


def redeploy(token, work):
    baseline = identity()
    wrong = work / "wrong-root"
    cli("install", wrong, reject=True)
    require(not wrong.exists(), "Mismatched root created")
    core.select_state_root(str(wrong))
    try:
        native.read_core_credential()
    except core.InstallError:
        pass
    else:
        raise RuntimeError("Credential helper accepted wrong root")
    finally:
        core.select_state_root(str(ROOT))
    cli("init", CHECKOUT / "unsafe-state", reject=True)
    unsafe = work / "unsafe-mode"
    unsafe.mkdir(mode=0o755)
    unsafe.chmod(0o755)
    cli("init", unsafe, reject=True)
    link = work / "symlink"
    link.symlink_to(ROOT)
    cli("init", link, reject=True)
    other = work / "checkout"
    run(["git", "clone", "--local", "--no-hardlinks", CHECKOUT, other], capture=True)
    sha = run(["git","-C",CHECKOUT,"rev-parse","HEAD"],capture=True).strip()
    run(["git","-C",other,"checkout","--detach",sha],capture=True)
    run(["git", "-C", other, "submodule", "update", "--init", "--recursive"], capture=True)
    require(not (other / ".env").exists(), "Unexpected bootstrap file")
    run(compose("stop","mcp","infrastructure_admin"))
    cli("install", wrong, reject=True)
    require(not wrong.exists(), "Stopped project mismatch created root")
    cli("install", ROOT, other)
    require(identity() == baseline, "Persistent identity or grants changed across checkout")
    HTTP().session(False)
    private_sdk(token)
    passed("S2 running/stopped mismatch, unsafe roots, new checkout and retained identities")
    provider = ROOT / "core" / "provider"
    print("INFO: provider files:", sum(p.is_file() for p in provider.rglob("*")), flush=True)
    require(manager('import os; print(os.environ.get("GATEWAY_MASTER_KEY_FILE"))') == "/data/gateway-master.key", "Manager canonical key path changed")
    return other


def negative_and_bootstrap(token, work, other):
    baseline = identity()
    run(compose("stop","mcp","infrastructure_admin"))
    run(compose("rm","-f","mcp","infrastructure_admin"))
    # Only the owned Core/Manager project was removed. Original state remains.
    for filename in ("gateway.sqlite3","admin.sqlite3","activity.sqlite3","gateway-master.key","secrets.env",".initialized"):
        negative(ROOT, work, "missing-" + filename.lstrip("."), lambda p,n=filename:(p/n).unlink())
    negative(ROOT, work,"malformed-key",lambda p:(p/"gateway-master.key").write_text("bad\n"))
    negative(ROOT, work,"wrong-key",lambda p:(p/"gateway-master.key").write_bytes(base64.urlsafe_b64encode(secrets.token_bytes(32))+b"\n"))
    negative(ROOT, work,"malformed-manager-secret",lambda p:(p/"secrets.env").write_text("ADMIN_PIN_PEPPER=x\nADMIN_SESSION_SECRET=x\n"))
    negative(ROOT, work,"missing-security-row",lambda p:change_db(p/"admin.sqlite3","DELETE FROM security"))
    negative(ROOT, work,"bad-verifier",lambda p:change_db(p/"admin.sqlite3","UPDATE security SET pin_verifier='bad'"))
    negative(ROOT, work,"invalid-override",lambda p:write_private(p/"deployment.env","MCP_PORT=invalid\n"))
    partial = work / "partial"
    partial.mkdir(mode=0o700)
    write_private(partial/"gateway-master.key","partial\n")
    cli("init",partial,reject=True)
    require(not (partial/".initialized").exists(), "Partial state initialized")
    passed("S4 partial initialization")

    fresh = work / "bootstrap-state"
    bootstrap = other / ".env"
    write_private(bootstrap, f"MCP_PORT=18766\nMANAGER_PORT=18771\nADMIN_PIN={PIN1}\n")
    cli("install",fresh,other)
    c = HTTP(18771)
    c.login(PIN1)
    overrides = fresh/"core"/"deployment.env"
    require(core.env_file(overrides)=={"MCP_PORT":"18766","MANAGER_PORT":"18771"}, "Wrong explicit overrides")
    for row in core.deployment.verify_project(fresh/"core").values():
        env = "\n".join(row["Config"]["Env"])
        require("ADMIN_PIN=" not in env and "GATEWAY_ENCRYPTION_KEY=" not in env
                and (fresh/"core"/"gateway-master.key").read_text().strip() not in env, "Secret exposed in env")
    for name in ("secrets.env", "deployment.env"):
        require("ADMIN_PIN=" not in (fresh/"core"/name).read_text(), "Plaintext PIN persisted")
    write_private(bootstrap, f"MCP_PORT=19999\nMANAGER_PORT=18772\nADMIN_PIN={PIN2}\n")
    cli("install",fresh,other)
    require(core.env_file(overrides)=={"MCP_PORT":"18766","MANAGER_PORT":"18771"}, "Stale bootstrap applied")
    c.login(PIN1)
    write_private(overrides,"MCP_PORT=18766\n")
    cli("install",fresh,other)
    HTTP().login(PIN1)
    passed("S3 initial PIN, explicit overrides, stale bootstrap ignored, override reset")
    core.select_state_root(str(fresh))
    run(core.compose("stop","mcp","infrastructure_admin"))
    run(core.compose("rm","-f","mcp","infrastructure_admin"))
    bootstrap.unlink()
    cli("install",ROOT,other)
    core.select_state_root(str(ROOT))
    require(identity() == baseline, "Original persistent identity changed")
    private_sdk(token)
    passed("Original root restored and private MCP operational")


def write_private(path, value):
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    path.write_text(value)


def guard():
    require(os.environ.get("SWITCHBOARD_TEST_DEPLOYMENT_DOCKER") == "1",
            "Explicit disposable Docker test opt-in required")
    require(os.getuid() > 0 and os.getgid() > 0 and not (CHECKOUT / ".env").exists(),
            "Use a non-root clean checkout without .env")
    endpoint = os.environ.get("DOCKER_HOST") or run(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        capture=True).strip()
    require(endpoint.startswith("unix://"), "Refusing a non-local Docker endpoint")
    require(not run(["docker", "ps", "-aq"], capture=True).strip(),
            "Docker daemon must have no existing containers")
    require(not run(["docker", "volume", "ls", "-q"], capture=True).strip(),
            "Docker daemon must have no existing volumes")
    require(NETWORK not in run(
        ["docker", "network", "ls", "--format", "{{.Name}}"], capture=True).splitlines(),
        "Core network already exists; refusing to adopt it")


def clean_install():
    require(not ROOT.exists(), "Test root not empty")
    cli("install")
    require(core.initialized()==core.deployment.DEFAULTS, "Unexpected initial settings")
    for filename in (".initialized","gateway.sqlite3","admin.sqlite3","activity.sqlite3","gateway-master.key","secrets.env"):
        require((ROOT/"core"/filename).stat().st_mode & 0o777 == 0o600, "Insecure required file mode")
    require(not (ROOT/"core"/"deployment.env").exists() and not (ROOT/"core"/"runtime.env").exists(),
            "Unexpected initial deployment files")
    c = HTTP()
    c.session(False)
    c.request(PROFILES, method="POST", data={"id":"acceptance-test","label":"Acceptance Test"})
    require(any(p["id"]=="acceptance-test" for p in c.request(PROFILES)["profiles"]),
            "Manager profile not persisted")
    c.request(GATEWAY+"/tools/switchboard/status", method="PUT", data={"review":True,"grants":["unattended"]})
    require(not public_state()["configured"], "Fresh install unexpectedly configured OAuth")
    passed("S1 clean noninteractive install, root and Manager HTTP mutation")


def check_fixture():
    require(core.initialized()==core.deployment.DEFAULTS, "Expected default acceptance settings")
    owned = core.verify_selected_project()
    require(set(owned)=={"mcp","infrastructure_admin"}, "Expected only owned Core/Manager")
    require(all(row["State"]["Running"] for row in owned.values()), "Core and Manager must be running")
    require(manager('from gateway.registry import Registry; print(sorted(s["id"] for s in Registry().sources()))')=="['switchboard']",
            "Unexpected external sources; refusing test")
    require(manager('from gateway.registry import Registry; print(len(Registry().ui_panels()))')=="0", "Existing UI panels")
    require(manager("""from gateway.registry import Registry
r=Registry()
c=r.oauth_config()
print(c is None or (c.public_origin in ("https://mcp-a.fixture.test","https://mcp-b.fixture.test") and c.client_id.startswith("fixture-client-")))
""") == "True", "Non-fixture OAuth: refusing test")
    require(manager("""from gateway.registry import Registry
r=Registry()
print(any(p["id"]=="acceptance-test" and p["enabled"] and p["public_oauth_enabled"] for p in r.profiles()))
""")=="True", "Missing enabled acceptance-test profile")


def cleanup(roots):
    # The preflight required an empty daemon. Still verify the specific
    # state-root ownership before removing the Core/Manager project.
    for root in roots:
        if not root.exists():
            continue
        try:
            core.select_state_root(str(root))
            owned = core.verify_selected_project()
        except core.InstallError:
            continue
        if owned:
            core.run("down")
            break
    require(not run(["docker", "ps", "-aq"], capture=True).strip(),
            "Unexpected leftover containers; inspect dedicated runner")
    if NETWORK in run(["docker", "network", "ls", "--format", "{{.Name}}"],
                      capture=True).splitlines():
        run(["docker", "network", "rm", NETWORK], capture=True)
    require(not run(["docker", "volume", "ls", "-q"], capture=True).strip(),
            "Unexpected leftover volumes; inspect dedicated runner")


def main():
    global ROOT
    guard()
    print("SHA:", run(["git", "-C", CHECKOUT, "rev-parse", "HEAD"], capture=True).strip(), flush=True)
    with tempfile.TemporaryDirectory(prefix="sb-core-acceptance-") as directory:
        work = Path(directory)
        ROOT = work / "state"
        core.select_state_root(str(ROOT))
        try:
            clean_install()
            check_fixture()
            token = native.read_core_credential()
            cli("doctor")
            private_sdk(token)
            passed("Private SDK initialization/list/call and token/grant denial")
            pin_lifecycle(redeploy=True)
            oauth_lifecycle(token)
            other = redeploy(token, work)
            negative_and_bootstrap(token, work, other)
            passed("Core acceptance")
            print("NOT TESTED: real Google login, browser cookie enforcement and foreign-owner VM fixture.", flush=True)
        finally:
            cleanup((ROOT, work / "bootstrap-state"))


if __name__ == "__main__":
    main()
