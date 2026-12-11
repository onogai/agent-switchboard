"""Real pinned Host + Core deployment integration in a disposable local Linux VM.

Requires a trusted local checkout containing the pinned private Host source.
Never run this harness on a retained/production daemon. Fixture app artifacts
are pre-seeded for lifecycle/fault tests; a separate scenario runs real Git
checkout and dependency installation, plus deterministic worker crashes at
the actual Registry transaction boundary. Third-party compatibility and performance acceptance are separate checks.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from installer import install_cli as core, host_deployment as host, host_container as containers
from installer.host_contract import HOST_SERVICE, HOST_IP, NETWORK, PEERS


def require(value, message):
    if not value:
        raise AssertionError(message)

FIXTURE = """
import os
from pathlib import Path
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("fixture", host="0.0.0.0", port=int(os.environ["MCP_PORT"]),
              stateless_http=True)
counter = Path(os.environ["STATE_DIR"]) / "counter"

@mcp.tool()
def increment() -> str:
    n = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(n))
    return os.environ["FIXTURE_VERSION"] + ":" + str(n)

mcp.run(transport=os.environ["FIXTURE_TRANSPORT"])
"""
SEED = """
import json, sys
from pathlib import Path
from host import state, installations, recipes
value = json.load(sys.stdin)
recipe = recipes.validate_recipe(value["recipe"])
app = state.ROOT / "apps" / (recipe["id"] + "-" + value["version"])
app.mkdir()
(app / "fixture.py").write_text(value["fixture"])
state.write_json_atomic(installations.prepared_path(recipe["id"], value["version"]),
    {**recipe, "app": str(app), "port": value["port"], "version": value["version"]})
"""
CALL = """
import asyncio, json, sys
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry

async def main():
    headers = {"Authorization": "Bearer " + Registry().private_profile_token("unattended")}
    async with Client(StreamableHttpTransport("http://127.0.0.1:8767/mcp", headers=headers), timeout=15) as client:
        try:
            result = await client.call_tool(sys.argv[1] + "_increment", json.loads(sys.argv[3]))
        except ToolError:
            if sys.argv[2] != "denied":
                raise
            print(json.dumps("denied"))
        else:
            assert sys.argv[2] == "call", "Unavailable tool executed"
            print(json.dumps(result.content[0].text))

asyncio.run(main())
"""
GRANT = """
import sys
from gateway.registry import Registry
Registry().set_tool(sys.argv[1]+"/increment", {"review":True,"grants":["unattended"]})
"""


def command(*args, input_text=None, check=True):
    result = subprocess.run([str(x) for x in args], text=True, input=input_text,
                            capture_output=True, check=False, timeout=180)
    if check and result.returncode:
        # All fixture commands use disposable test data. Report the actual
        # child error instead of hiding it in CalledProcessError.
        raise RuntimeError(f"{args[0]} exited {result.returncode}: {result.stderr[-2000:]}")
    return result


def container(service):
    return containers.owned(core.STATE)[service]["Id"]


def manage(*args, body=None, service="mcp"):
    result = command("docker", "exec", "-i", container(service), "python", "-m",
                     "gateway.host_cli", *args,
                     input_text=json.dumps(body) if body is not None else None)
    return json.loads(result.stdout)


def wait_for(predicate, seconds=100):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(.5)
    raise AssertionError("Trusted operation or runtime transition did not complete")


def wait_operation(id, expected="succeeded", seconds=100):
    def done():
        op = manage("inspect", id)
        if op["status"] == expected:
            return op
        if op["status"] in ("succeeded", "failed", "cancelled", "rejected", "deferred"):
            raise AssertionError(f"Expected {expected}: {op['status']} {op['outcome']}")
        return None
    return wait_for(done, seconds=seconds)


def lifecycle(action, target=None):
    args = ("lifecycle", action) if target is None else ("lifecycle", action, target)
    request = manage(*args)
    def done():
        row = next(r for r in manage("runtime-status")["requests"] if r["id"] == request["id"])
        if row["status"] in ("failed", "cancelled"):
            raise AssertionError(row["outcome"])
        return row if row["status"] == "succeeded" else None
    return wait_for(done)


def runtime(phase):
    return wait_for(lambda: (s if (s := manage("runtime-status"))["observed"]["phase"] == phase else None))


def request_version(target, label, transport, action, *, expected="succeeded", broken=False):
    recipe = {"repository": "https://github.com/example/fixture.git",
              "commit": chr(ord("a") + int(label[1:]) - 1)*40,
              "recipe": "python-project", "transport": transport,
              "command": ["python", "${APP_DIR}/fixture.py"],
              "env": {"FIXTURE_TRANSPORT": "stdio" if transport == "stdio" else "streamable-http",
                      "FIXTURE_VERSION": label}}
    manage("recipe-put", target, body=recipe)
    request = manage("request", action, target, "--recipe", target)
    require(request["status"] == "pending", "Expected independent approval")
    snapshot = request["snapshot"]
    port = int(snapshot["plan"]["endpoint"].split(":")[-1].split("/")[0])
    # Fixture-only pre-seeding uses the exact immutable recipe and version.
    # No public provider network/build is substituted for acceptance evidence.
    command("docker", "exec", "-i", container(HOST_SERVICE), "python", "-c", SEED,
            input_text=json.dumps({"recipe": snapshot["recipe"], "version": request["id"],
                                   "port": port, "fixture": "raise RuntimeError('fixture candidate fails')\n" if broken else FIXTURE}))
    manage("approve", request["id"], "--digest", request["digest"])
    return wait_operation(request["id"], expected)


def grant(target):
    command("docker", "exec", container("mcp"), "python", "-c", GRANT, target)


def call_tool(target, expected, arguments=None):
    value = command("docker", "exec", container("mcp"), "python", "-c", CALL,
                    target, "call", json.dumps(arguments or {}))
    require(json.loads(value.stdout) == expected, "Unexpected actual Gateway MCP result")
    print("PASS: real Gateway dispatch " + target + " -> " + expected, flush=True)


def unavailable_tool(target, arguments=None):
    value = command("docker", "exec", container("mcp"), "python", "-c", CALL,
                    target, "denied", json.dumps(arguments or {}))
    require(json.loads(value.stdout) == "denied", "Unavailable call was not denied")
    print("PASS: real Gateway dispatch blocked for " + target, flush=True)


def require_removed(target):
    require(not any(row["installation"]["id"] == target for row in manage("installed")),
            "Uninstalled MCP remains in Host management")
    command("docker", "exec", container("mcp"), "python", "-c",
            "from gateway.registry import Registry; import sys; "
            "assert not any(s['id']==sys.argv[1] for s in Registry().sources())", target)
    command("docker", "exec", container(HOST_SERVICE), "python", "-c",
            "from host import state; import sys; "
            "assert not state.installation_path(sys.argv[1]).exists()", target)


def denied(target):
    row = manage("inspect-installation", target)
    require(row["deployment"]["gate_closed"] == 1, "Unavailable source gate open")
    unavailable_tool(target)


def logical_lifecycle():
    target = "httpfixture"
    old = manage("inspect-installation", target)
    lifecycle("stop", target)
    denied(target)
    call_tool("stdiofixture", "v1:4")
    deferred = request_version(target, "v3", "http", "update", expected="deferred")
    staged = manage("inspect-installation", target)
    require(staged["deployment"]["committed_version"] == old["deployment"]["committed_version"],
            "Deferred candidate replaced authoritative version")
    require(staged["installation"]["deferred_operation"] == deferred["id"], "Deferred request missing")
    denied(target)
    lifecycle("start", target)
    wait_operation(deferred["id"])
    call_tool(target, "v3:4")
    lifecycle("restart", target)
    call_tool(target, "v3:5")
    lifecycle("stop", "stdiofixture")
    lifecycle("disable")
    runtime("passive")
    denied(target)
    denied("stdiofixture")
    lifecycle("enable")
    runtime("active")
    call_tool(target, "v3:6")
    denied("stdiofixture")
    require(not manage("inspect-installation", "stdiofixture")["installation"]["enabled"],
            "Global activation changed individual stop intent")
    lifecycle("start", "stdiofixture")
    call_tool("stdiofixture", "v1:5")
    print("PASS: individual stop/start/restart, deferred update and global activation intent", flush=True)

    old = manage("inspect-installation", target)
    started = time.monotonic()
    failed = request_version(target, "v4", "http", "update", expected="failed", broken=True)
    print("MEASURE: " + json.dumps({"scenario": "failed update through verified rollback",
          "seconds": round(time.monotonic() - started, 3)}), flush=True)
    require("previous deployment restored and verified" in failed["outcome"],
            "Candidate failure did not verify rollback: " + str(failed["outcome"]))
    restored = manage("inspect-installation", target)
    for field in ("committed_version", "committed_operation", "committed_generation"):
        require(restored["deployment"][field] == old["deployment"][field],
                "Rollback changed authoritative marker: " + field)
    require(restored["endpoint"] == old["endpoint"], "Rollback changed endpoint")
    call_tool(target, "v3:7")
    call_tool("stdiofixture", "v1:6")
    print("PASS: failed candidate rolled back to authoritative version with state and grants", flush=True)

    request = manage("request", "uninstall", target)
    manage("approve", request["id"], "--digest", request["digest"])
    wait_operation(request["id"])
    require_removed(target)
    unavailable_tool(target)
    request_version(target, "v5", "http", "install")
    unavailable_tool(target)
    grant(target)
    call_tool(target, "v5:8")
    print("PASS: uninstall removed registration; reinstall retained data but not grants", flush=True)


# Public test-only branch in Shared, not a production dependency.
GIT_FIXTURE_REPO = "https://github.com/onogai/agent-switchboard-shared.git"
GIT_FIXTURE_V1 = "7aff1a3cf9f531dce890975aa03c75a0b8f76242"
GIT_FIXTURE_V2 = "6be3407190ac34c96080113ef2abb5993550b7ba"
GIT_FIXTURE_V3 = "c2aa1d73838032191509c9472b05619e36986f51"


def git_version(target, revision, transport, action, *, expected="succeeded"):
    recipe = {"repository": GIT_FIXTURE_REPO, "commit": revision,
              "recipe": "python-requirements", "transport": transport,
              "command": ["python", "${APP_DIR}/mcp_fixture.py"],
              "env": {"FIXTURE_TRANSPORT": "stdio" if transport == "stdio" else "streamable-http"}}
    manage("recipe-put", target, body=recipe)
    request = manage("request", action, target, "--recipe", target)
    require(request["status"] == "pending", "Expected independent approval")
    # No prepared directory, dependency injection, seed or Git credentials.
    manage("approve", request["id"], "--digest", request["digest"])
    result = wait_operation(request["id"], expected, seconds=240)
    if expected == "succeeded":
        app = request["snapshot"]["plan"]["working_directory"]
        actual = command("docker", "exec", container(HOST_SERVICE), "git", "-C", app, "rev-parse", "HEAD")
        require(actual.stdout.strip() == revision, "Installed Git checkout differs from approved revision")
        require(manage("inspect-installation", target)["commit"] == revision, "Registry commit differs")
    return result


def git_installation():
    for target, transport in (("githttp", "http"), ("gitstdio", "stdio")):
        git_version(target, GIT_FIXTURE_V1, transport, "install")
        grant(target)
        call_tool(target, "v1:1")
    old = manage("inspect-installation", "githttp")
    failed = git_version("githttp", "0"*40, "http", "update", expected="failed")
    require("no uncommitted cutover to recover" in failed["outcome"],
            "Failed Git preparation reached cutover: " + str(failed["outcome"]))
    require(manage("inspect-installation", "githttp")["deployment"] == old["deployment"],
            "Failed preparation altered deployment marker or gate")
    call_tool("githttp", "v1:2")
    git_version("githttp", GIT_FIXTURE_V2, "http", "update")
    require(manage("inspect-installation", "githttp")["endpoint"] == old["endpoint"],
            "Git update changed endpoint")
    call_tool("githttp", "v2:3")
    call_tool("gitstdio", "v1:2")
    request = manage("request", "uninstall", "githttp")
    manage("approve", request["id"], "--digest", request["digest"])
    wait_operation(request["id"])
    require_removed("githttp")
    unavailable_tool("githttp")
    git_version("githttp", GIT_FIXTURE_V2, "http", "install")
    unavailable_tool("githttp")
    grant("githttp")
    call_tool("githttp", "v2:4")
    print("PASS: actual public Git checkout, isolated dependency install, both transports, "
          "failed preparation, update and reinstall with retained state but fresh grants", flush=True)


# Test-only execution in the trusted Manager container after stopping
# Gateway. The production worker lock is acquired normally; there is never
# a second executing worker. os._exit bypasses all exception recovery.
CRASH_WORKER = """
import asyncio
import os
import sys
from gateway.registry import Registry
from gateway.host_management import HostManagement
from gateway.host_worker import HostWorker
from gateway import host_deployments as hd

registry = Registry()
store = HostManagement(registry).store
worker = HostWorker(registry, store)
boundary, operation_id = sys.argv[1:]
if boundary == "before":
    original = hd.commit_candidate_marker
    def crash(db, source_id, deployment):
        original(db, source_id, deployment)
        print("CRASH: marker written inside uncommitted SQLite transaction", flush=True)
        os._exit(73)
    hd.commit_candidate_marker = crash
elif boundary == "after":
    def crash(*args, **kwargs):
        print("CRASH: committed marker, before opening gate", flush=True)
        os._exit(74)
    hd.open_committed_gate = crash
else:
    raise ValueError(boundary)

with store.worker_lock():
    op = store.claim_approved_request()
    assert op is not None and op["id"] == operation_id
    asyncio.run(worker.execute(op))
raise AssertionError("Expected crash boundary was not reached")
"""


def crash_recovery():
    target = "githttp"
    manager = "infrastructure_admin"
    core_id = container("mcp")
    recipe = {"repository": GIT_FIXTURE_REPO, "commit": GIT_FIXTURE_V3,
              "recipe": "python-requirements", "transport": "http",
              "command": ["python", "${APP_DIR}/mcp_fixture.py"],
              "env": {"FIXTURE_TRANSPORT": "streamable-http"}}
    for boundary, exit_code, status, result in (
        ("before", 73, "failed", "v2:5"),
        ("after", 74, "succeeded", "v3:6"),
    ):
        old = manage("inspect-installation", target)
        manage("recipe-put", target, body=recipe)
        request = manage("request", "update", target, "--recipe", target)
        require(request["status"] == "pending", "Expected independent approval")
        command("docker", "stop", "-t", "15", core_id)
        try:
            # Approval only after Gateway is stopped, so the real worker
            # cannot race with the fault-injected worker in Manager.
            manage("approve", request["id"], "--digest", request["digest"], service=manager)
            crash = command("docker", "exec", container(manager), "python", "-c",
                            CRASH_WORKER, boundary, request["id"], check=False)
            require(crash.returncode == exit_code,
                    f"Crash boundary {boundary} not reached: {crash.stdout} {crash.stderr}")
            print(crash.stdout.strip(), flush=True)
            interrupted = manage("inspect", request["id"], service=manager)
            state = manage("inspect-installation", target, service=manager)["deployment"]
            require(interrupted["status"] == "running", "Journal outcome recorded before crash")
            require(state["gate_closed"] == 1, "Gate opened before recovery")
            expected = old["deployment"]["committed_version"] if boundary == "before" else request["id"]
            require(state["committed_version"] == expected, "Wrong durable marker after crash")
            require(state["committed_operation"] == expected, "Wrong committed operation after crash")
            # Verify recovery does not rebuild the authoritative app.
            app = "/data/apps/" + target + "-" + expected
            inode = command("docker", "exec", container(HOST_SERVICE), "stat", "-c", "%i", app).stdout.strip()
        finally:
            command("docker", "start", core_id)
        recovered = wait_operation(request["id"], status)
        require("restored and verified" in recovered["outcome"] if boundary == "before"
                else "recovered and verified" in recovered["outcome"],
                "Unexpected recovery outcome: " + str(recovered["outcome"]))
        row = wait_gate(target)
        require(row["deployment"]["committed_version"] == expected and row["endpoint"] == old["endpoint"],
                "Recovery changed authoritative identity")
        require(command("docker", "exec", container(HOST_SERVICE), "stat", "-c", "%i", app).stdout.strip() == inode,
                "Recovery rebuilt authoritative application")
        if boundary == "after":
            # The incompatible candidate has committed, but its old approval
            # must not authorize the changed schema, even with the gate open.
            command("docker", "exec", container("mcp"), "python", "-c",
                           "from gateway.registry import Registry; "
                           "assert Registry().public_tool('githttp_increment','unattended') is None")
            unavailable_tool(target, {"amount": 1})
            # Explicitly adopt the observed schema using the normal review API.
            command("docker", "exec", container("mcp"), "python", "-c",
                    "from gateway.registry import Registry; r=Registry(); "
                    "args=(['githttp/increment'],'approve_assign',['unattended']); "
                    "p=r.bulk_tools(*args,adopt_observed=True); "
                    "assert not p['blocked'], p['blocked']; "
                    "r.bulk_tools(*args,adopt_observed=True,confirm=True,expected_snapshot=p['snapshot'])")
            call_tool(target, result, {"amount": 1})
            print("PASS: incompatible contract requires normal review after commit", flush=True)
        else:
            call_tool(target, result)  # original contract and grant survive rollback
        for peer in ("httpfixture", "stdiofixture", "gitstdio"):
            wait_gate(peer)
        print("PASS: abrupt worker exit " + boundary + " SQLite commit; normal Gateway startup recovery", flush=True)
    call_tool("gitstdio", "v1:3")


def manager_acceptance():
    from core_acceptance import HTTP, PIN1
    api = "/admin/api/host"
    client = HTTP()
    client.session(False)
    recipe = {"repository": GIT_FIXTURE_REPO, "commit": GIT_FIXTURE_V1,
              "recipe": "python-requirements", "transport": "http",
              "command": ["python", "${APP_DIR}/mcp_fixture.py"],
              "env": {"FIXTURE_TRANSPORT": "streamable-http"}}
    client.request(api + "/recipes/uifixture", method="PUT", data=recipe)
    op = client.request(api + "/operations", 201, method="POST",
                        data={"action": "install", "target": "uifixture", "recipe_id": "uifixture"})
    decision = api + "/operations/" + op["id"] + "/decision"
    body = {"digest": op["digest"], "approve": True}
    client.request(decision, 403, method="POST", data=body)
    require(manage("inspect", op["id"])["status"] == "pending", "PIN-off decision changed request")
    client.pin({"new_pin": PIN1})
    client.login(PIN1)
    client.request(decision, 400, method="POST", data=body, csrf=False)
    client.request(decision, 400, method="POST", data=body, origin="http://other.test")
    client.request(decision, 400, method="POST", data={**body, "digest": "wrong"})
    HTTP().request(decision, 401, method="POST", data=body)
    client.request(decision, method="POST", data=body)
    approved = wait_operation(op["id"], seconds=240)
    require(approved["decided_by"] == "manager-pin", "Wrong approval actor")
    require(approved["snapshot"] == op["snapshot"], "Manager changed reviewed snapshot")
    client.request(decision, 400, method="POST", data=body)
    grant("uifixture")
    call_tool("uifixture", "v1:1")
    client.pin({"current_pin": PIN1, "new_pin": None, "confirm": True})
    print("PASS: live Manager immutable PIN approval, CSRF, digest and actual installation", flush=True)

    # Operator source policy is not the deployment gate or process intent.
    def source_enabled(enabled):
        command("docker", "exec", container("mcp"), "python", "-c",
                "import sys; from gateway.registry import Registry; "
                "Registry().set_source('uifixture', enabled=sys.argv[1]=='true')",
                str(enabled).lower())
    source_enabled(False)
    unavailable_tool("uifixture")
    git_version("uifixture", GIT_FIXTURE_V2, "http", "update")
    row = wait_gate("uifixture")
    require(not row["source_enabled"] and row["installation"]["enabled"],
            "Update changed independent operator source policy")
    unavailable_tool("uifixture")
    source_enabled(True)
    call_tool("uifixture", "v2:2")
    print("PASS: operator-disabled Registry source remains disabled after verified update", flush=True)


def resource_sample(label):
    ids = [container(service) for service in ("mcp", "infrastructure_admin", HOST_SERVICE)]
    samples = []
    for _ in range(3):
        data = command("docker", "stats", "--no-stream", "--format", "{{json .}}", *ids).stdout
        samples.append([{"name": row["Name"], "cpu": row["CPUPerc"], "memory": row["MemUsage"]}
                        for line in data.splitlines() if (row := json.loads(line))])
    print("MEASURE: " + json.dumps({"phase": label, "docker_stats": samples}), flush=True)


PROBE = """
import asyncio, json, sys, time
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry
from gateway.host_operations import OperationStore
from gateway.host_deployments import get_deployment

async def main():
    registry = Registry()
    store = OperationStore.for_registry(registry)
    target = sys.argv[1]
    headers = {"Authorization": "Bearer " + registry.private_profile_token("unattended")}
    name = target + "_increment"
    samples = []
    first_new = None

    def observe():
        op = store.running_operation()
        phase = op["phase"] if op and op["target"] == target else "idle"
        row = get_deployment(registry._connect, target)
        return {"phase": phase, "gate": bool(row["gate_closed"]),
                "generation": row["generation"], "committed": row["committed_version"]}

    async with Client(StreamableHttpTransport("http://127.0.0.1:8767/mcp", headers=headers), timeout=10) as client:
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            before = observe()
            start = time.monotonic()
            error = None
            try:
                result = await client.call_tool(name, {})
                version = result.content[0].text.split(":")[0]
            except ToolError as exc:
                error = str(exc).lower()
                version = None
            end = time.monotonic()
            after = observe()
            if error is not None:
                crossed_gate = (before["gate"] or after["gate"]
                                or before["generation"] != after["generation"])
                denied = any(message in error for message in (
                    "unknown tool", "not found", "unavailable for this access profile",
                    "tool is not available"))
                if not crossed_gate or not denied:
                    raise RuntimeError("Unexpected call failure during cutover: " + error[:300])
                version = "gated"
            samples.append({"start": start, "end": end, "result": version,
                            "before": before, "after": after})
            if len(samples) == 1:
                assert version == "v1"
                print("READY", flush=True)
            if version == "v2" and first_new is None:
                first_new = end
            if first_new is not None and end - first_new >= 2:
                print(json.dumps(samples), flush=True)
                return
            await asyncio.sleep(.2)
    raise RuntimeError("Probe never observed a stable committed candidate")

asyncio.run(main())
"""

def measure_cutover():
    target = "perf"
    git_version(target, GIT_FIXTURE_V1, "http", "install")
    grant(target)
    with subprocess.Popen(["docker", "exec", container("mcp"), "python", "-c", PROBE, target],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as probe:
        try:
            import select
            require(bool(select.select([probe.stdout], [], [], 30)[0]), "Cutover probe did not start")
            require(probe.stdout.readline().strip() == "READY", "Cutover probe failed")
            started = time.monotonic()
            git_version(target, GIT_FIXTURE_V2, "http", "update")
            elapsed = time.monotonic() - started
            out, err = probe.communicate(timeout=30)
            require(probe.returncode == 0, "Cutover probe failed: " + err[-500:])
            samples = json.loads(out.strip().splitlines()[-1])
        finally:
            if probe.poll() is None:
                probe.kill()
                probe.communicate()
    old = [x for x in samples if x["result"] == "v1"]
    gated = [x for x in samples if x["result"] == "gated"]
    new = next(x for x in samples if x["result"] == "v2")
    preparation = [x for x in samples if x["before"]["phase"] == "preparing"
                   and x["after"]["phase"] == "preparing"
                   and not x["before"]["gate"] and not x["after"]["gate"]]
    require(preparation and all(x["result"] == "v1" for x in preparation),
            "Old version was not continuously available during observed preparation")
    require(len(old) >= 2, "No live predecessor during update")
    require(all(x["result"] in ("v1", "gated", "v2") for x in samples), "Unexpected candidate result")
    require(all(x["result"] == "v2" for x in samples[samples.index(new):]),
            "Old version or unavailable tool returned after committed switch")
    require(new["after"]["committed"] == manage("inspect-installation", target)["deployment"]["committed_version"]
            and not new["after"]["gate"], "Candidate result did not match committed open gate")
    print("MEASURE: " + json.dumps({"scenario": "successful cutover",
          "update_seconds": round(elapsed, 3), "old_successes": len(old),
          "preparation_successes": len(preparation), "gated_calls": len(gated),
          "last_old_to_first_new_seconds": round(new["end"]-old[-1]["end"], 3),
          "probe_interval_seconds": .2, "samples": samples}), flush=True)
    print("PASS: real calls during Git preparation and unchanged-contract cutover", flush=True)


THIRD_PARTY_CALL = r"""
import asyncio, json, re, sys
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry

def safe_error(value):
    # Public provider fixtures have no user credentials. Still suppress URLs,
    # credential-like fields, long token-like strings and control characters.
    if isinstance(value, dict):
        value = " ".join(str(value[k]) for k in ("code", "status", "message", "detail") if k in value)
    value = str(value)[:4096]
    value = re.sub(r"https?://\S+", "[URL]", value, flags=re.I)
    value = re.sub(r"(?i)\b(?:authorization|token|api[_-]?key|password|cookie|secret)\b\s*[:=]\s*\S+", "[credential]", value)
    value = re.sub(r"(?i)\bbearer\s+\S+", "[credential]", value)
    value = re.sub(r"[A-Za-z0-9_=-]{32,}", "[token]", value)
    return " ".join(value.split())[:300] or "no safe detail"

async def main():
    target, tool, args = sys.argv[1:]
    registry = Registry()
    registry.set_tool(target + "/" + tool, {"review":True, "grants":["unattended"]})
    headers = {"Authorization": "Bearer " + registry.private_profile_token("unattended")}
    async with Client(StreamableHttpTransport("http://127.0.0.1:8767/mcp", headers=headers), timeout=60) as client:
        try:
            result = await client.call_tool(target + "_" + tool, json.loads(args))
        except ToolError as exc:
            raise RuntimeError("Provider MCP error: " + safe_error(exc)) from None
        structured = getattr(result, "structured_content", None)
        if isinstance(structured, dict) and structured.get("error"):
            raise RuntimeError("Provider returned structured error: " + safe_error(structured["error"]))
        assert result.content, "Empty tool response"
        for item in result.content:
            if not hasattr(item, "text"):
                continue
            try:
                value = json.loads(item.text)
            except ValueError:
                if item.text.lower().startswith("error"):
                    raise RuntimeError("Provider returned error: " + safe_error(item.text))
            else:
                if isinstance(value, dict) and value.get("error"):
                    raise RuntimeError("Provider returned structured error: " + safe_error(value["error"]))
        print("PASS: representative Gateway tool call " + target + "/" + tool)

asyncio.run(main())
"""


def third_party_recipes(checkout):
    from core_acceptance import HTTP, PIN1
    api = "/admin/api/host"
    client = HTTP()
    client.session(False)
    client.pin({"new_pin": PIN1})
    client.login(PIN1)
    # Represent an existing ordinary YouTube source without touching a real account.
    command("docker", "exec", container("mcp"), "python", "-c",
            "from gateway.registry import Registry; "
            "Registry().set_source('youtube', url='https://example.test/mcp', enabled=False)")

    def ordinary_youtube():
        # Public Registry responses intentionally redact HTTP URL paths.
        # Compare the exact fixture endpoint and configuration via trusted
        # local inspection; never expose actual upstream credentials.
        result = command("docker", "exec", container("mcp"), "python", "-c",
                         "import json; from gateway.registry import Registry; "
                         ""
                         "r=Registry(); db=r._connect(); "
                         "row=db.execute(\"SELECT url,enabled,revision,kind,auth_type FROM sources WHERE id='youtube'\").fetchone(); "
                         "print(json.dumps(dict(row))); db.close()")
        return json.loads(result.stdout)

    before = ordinary_youtube()
    require(before["url"] == "https://example.test/mcp" and not before["enabled"],
            "Ordinary YouTube fixture was not initialized correctly")

    def decide(op):
        return client.request(api + "/operations/" + op["id"] + "/decision", method="POST",
                              data={"digest": op["digest"], "approve": True})

    def request(action, target, recipe_id=None):
        data = {"action": action, "target": target}
        if recipe_id is not None:
            data["recipe_id"] = recipe_id
        return client.request(api + "/operations", 201, method="POST", data=data)

    failures = []
    for name, tool, arguments in (
        ("youtube", "ytdlp_get_video_metadata_summary", {"url": "https://www.youtube.com/watch?v=jNQXAC9IVRw"}),
        ("finance", "portfolio_watchlist_list", {}),
    ):
        installed = False
        target = name + "2"
        stage = "CLI recipe import and Manager listing"
        try:
            recipe = json.loads((checkout / "recipes" / (name + ".json")).read_text())
            cli = (core.ROOT / "switchboard", "--state-root", core.STATE, "host", "manage")
            result = command(*cli, "recipe-put", name, input_text=json.dumps(recipe))
            require(json.loads(result.stdout) == recipe, "CLI recipe-put did not print the saved recipe")
            listing = json.loads(command(*cli, "recipes").stdout)
            require(listing[name] == recipe, "CLI listing does not contain saved recipe")
            require(client.request(api + "/recipes")["recipes"][name] == recipe,
                    "Manager and CLI are not reading the same recipe store")
            print("PASS: recipe-put, CLI listing and Manager listing " + name, flush=True)
            if name == "youtube":
                collision = client.request(api + "/operations", 400, method="POST",
                                           data={"action": "install", "target": name, "recipe_id": name})
                require("existing source" in collision["error"], "Occupied target did not explain collision")
            stage = "Manager install and discovery"
            op = request("install", target, name)
            require(op["status"] == "pending" and op["snapshot"]["recipe_id"] == name,
                    "Expected pending immutable request with distinct recipe identity")
            require(op["snapshot"]["recipe"]["commit"] == recipe["commit"], "Wrong reviewed revision")
            decide(op)
            done = wait_operation(op["id"], seconds=900)
            require(done["snapshot"] == op["snapshot"] and done["decided_by"] == "manager-pin",
                    "Manager changed immutable snapshot or bypassed human decision")
            installed = True
            row = wait_gate(target)
            require(row["commit"] == recipe["commit"] and row["recipe_id"] == name,
                    "Wrong third-party revision or recipe association")
            require(row["recipe"]["display_name"] == recipe["display_name"] and
                    row["recipe"]["icon"] == recipe["icon"], "Installed metadata is missing")
            require(row["source_enabled"] and row["source_status"] == "online" and row["last_discovery"],
                    "Source is not ready after installation")
            print("PASS: Manager install and discovery " + target, flush=True)
            stage = "representative call"
            result = command("docker", "exec", container("mcp"), "python", "-c",
                             THIRD_PARTY_CALL, target, tool, json.dumps(arguments), check=False)
            require(result.returncode == 0, "Provider call failed: " + result.stderr[-700:])
            print(result.stdout.strip(), flush=True)
            stage = "committed metadata is independent of recipe editing"
            client.request(api + "/recipes/" + name, method="PUT",
                           data={**recipe, "display_name": "Edited saved recipe"})
            require(client.request(api + "/installed/" + target)["recipe"]["display_name"] ==
                    recipe["display_name"], "Editing saved recipe changed installed metadata")
            stage = "lifecycle stop/start/restart"
            lifecycle("stop", target)
            require(not manage("inspect-installation", target)["installation"]["enabled"], "Stop did not persist intent")
            lifecycle("start", target)
            wait_gate(target)
            lifecycle("restart", target)
            wait_gate(target)
        except Exception as exc:
            failures.append(name + " " + stage + ": " + str(exc)[:900])
            print("FAIL: " + failures[-1], flush=True)
            logs = command("docker", "logs", "--tail", "200", container(HOST_SERVICE), check=False)
            print("HOST BUILD LOG:\n" + (logs.stdout + logs.stderr)[-16000:], flush=True)
            for suffix in (".log", ".previous.log"):
                log = command("docker", "exec", container(HOST_SERVICE), "tail", "-n", "80",
                              "/data/logs/" + target + suffix, check=False)
                if log.returncode == 0:
                    print("HOST PROCESS LOG " + target + suffix + ":\n" + log.stdout[-12000:], flush=True)
        finally:
            if installed:
                # The reported UX defect was uninstalling an already stopped installation.
                row = manage("inspect-installation", target)
                if row["installation"]["enabled"]:
                    lifecycle("stop", target)
                op = request("uninstall", target)
                require("persistent data" in op["snapshot"]["plan"]["preserve"],
                        "Uninstall plan does not explain retained state")
                decide(op)
                wait_operation(op["id"])
                require_removed(target)
                sources = client.request("/admin/api/gateway/sources")["sources"]
                require(not any(s["id"] == target for s in sources), "Uninstalled upstream remains in Gateway")
                print("PASS: Manager uninstall of stopped " + target + " removed installation and registration", flush=True)
    sources = client.request("/admin/api/gateway/sources")["sources"]
    youtube = next(s for s in sources if s["id"] == "youtube")
    require(youtube["url"] == "https://example.test/[hidden]" and not youtube["enabled"],
            "Manager did not preserve the masked ordinary YouTube source")
    require(ordinary_youtube() == before,
            "Hosted install altered the ordinary YouTube source configuration")
    print("PASS: ordinary YouTube source unchanged (exact endpoint, enabled state and revision)", flush=True)
    client.pin({"current_pin": PIN1, "new_pin": None, "confirm": True})
    require(not failures, "Third-party compatibility failures: " + "; ".join(failures))

def network_checks(*, extended=False):
    row = containers.owned(core.STATE)[HOST_SERVICE]
    containers.verify_container(row, containers.image(), core.STATE, running=True)
    for service in PEERS:
        command("docker", "exec", container(service), "python", "-c",
                "import socket, sys; socket.create_connection((sys.argv[1], 8099), timeout=3).close()",
                HOST_IP)
    for scope in ("all", "default"):
        require(command("docker", "exec", row["Id"], "cat",
                        "/proc/sys/net/ipv6/conf/" + scope + "/disable_ipv6").stdout.strip() == "1",
                "IPv6 enabled in actual Host image")
    if extended:
        qualified = "mcp-host." + NETWORK
        command("docker", "exec", container("mcp"), "python", "-c",
                "import socket, sys; from gateway.host_deployments import reserved_endpoint; "
                "assert socket.gethostbyname(sys.argv[1]) == sys.argv[2]; "
                "assert reserved_endpoint('http://' + sys.argv[1] + ':8100/mcp')",
                qualified, HOST_IP)
        print("PASS: actual Gateway resolves and reserves network-qualified Host alias", flush=True)
    command("docker", "exec", row["Id"], "python", "-c",
            "import urllib.request; assert urllib.request.urlopen('https://example.com',timeout=12).status==200")
    print("PASS: actual Host container contract, peer connectivity and public HTTPS", flush=True)


def physical_stop():
    with host.lifecycle_lock(core.STATE):
        host.stop_for_reconcile(core.STATE, explicit=True)
    require(host.status(core.STATE)["observed"] == "stopped", "Physical stop not confirmed")


def physical_start():
    with host.lifecycle_lock(core.STATE):
        host.set_desired(core.STATE, True)
        require(host.reconcile(core.STATE, core.run)["observed"] == "running", "Physical start failed")


def wait_gate(target):
    return wait_for(lambda: (row if (row := manage("inspect-installation", target))
                             ["deployment"]["gate_closed"] == 0 else None))


def daemon_restart():
    # Only explicit opt-in, in the dedicated disposable VM.
    subprocess.run(["sudo", "-n", "systemctl", "restart", "docker"], check=True, timeout=120)
    wait_for(lambda: containers.docker("info", check=False).returncode == 0)
    require(not containers.owned(core.STATE)[HOST_SERVICE]["State"]["Running"],
            "Host restarted autonomously")
    print("PASS: Host did not auto-start after Docker daemon restart", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host-checkout", required=True, type=Path)
    parser.add_argument("--restart-docker", action="store_true")
    parser.add_argument("--third-party-only", action="store_true")
    args = parser.parse_args()
    require(os.environ.get("SWITCHBOARD_TEST_HOST_DEPLOYMENT_DOCKER") == "1",
            "Explicit disposable daemon opt-in required")
    require(not containers.docker("ps", "-aq").stdout.strip(), "Docker daemon must have no containers")
    require(not containers.docker("volume", "ls", "-q").stdout.strip(), "Docker daemon must have no volumes")
    require(containers.inspect("network", NETWORK, missing=True) is None, "Host network already exists")
    containers.verify_local_daemon()
    with tempfile.TemporaryDirectory(prefix="sb-host-integration-") as root:
        core.select_state_root(root)
        core.USER_ENV = Path(root) / "unused-bootstrap.env"
        try:
            image_id = containers.build_image(core.ROOT, args.host_checkout)
            print("Pinned image ID: " + image_id, flush=True)
            core.install()
            require(host.status(core.STATE)["observed"] == "running", "Pinned Host not started")
            passive = runtime("passive")
            require(not passive["activation_requested"], "Fresh Host must be passive")
            network_checks(extended=not args.third_party_only)
            if not args.third_party_only:
                resource_sample("fresh passive")
            manage("lifecycle", "enable")
            runtime("active")
            if args.third_party_only:
                third_party_recipes(args.host_checkout)
                return
            resource_sample("active empty")
            for target, transport in (("httpfixture", "http"), ("stdiofixture", "stdio")):
                request_version(target, "v1", transport, "install")
                grant(target)
                call_tool(target, "v1:1")
            old = manage("inspect-installation", "httpfixture")
            request_version("httpfixture", "v2", "http", "update")
            new = manage("inspect-installation", "httpfixture")
            require(old["endpoint"] == new["endpoint"], "Stable endpoint changed")
            call_tool("httpfixture", "v2:2")  # unchanged contract, no grant reapproval
            call_tool("stdiofixture", "v1:2")
            physical_stop()
            core.start_services()
            require(host.status(core.STATE)["observed"] == "stopped", "Reconciliation ignored stop intent")
            require(manage("runtime-status")["activation_requested"], "Physical stop altered runtime intent")
            physical_start()
            runtime("active")
            wait_gate("httpfixture")
            wait_gate("stdiofixture")
            call_tool("httpfixture", "v2:3")
            call_tool("stdiofixture", "v1:3")
            network_checks()
            logical_lifecycle()
            git_installation()
            crash_recovery()
            manager_acceptance()
            measure_cutover()
            resource_sample("active installed")
            lifecycle("disable")
            runtime("passive")
            resource_sample("passive installed")
            lifecycle("enable")
            runtime("active")
            if args.restart_docker:
                daemon_restart()
                core.start_services()
                runtime("active")
                wait_gate("httpfixture")
                call_tool("httpfixture", "v5:9")
                wait_gate("githttp")
                call_tool("githttp", "v3:7", {"amount": 1})
                network_checks()
                physical_stop()
                daemon_restart()
                core.start_services()
                require(host.status(core.STATE)["observed"] == "stopped", "Daemon restart lost stop intent")
                require(manage("runtime-status")["activation_requested"], "Daemon restart lost logical intent")
                print("PASS: Docker daemon restart with both running and stopped physical intents", flush=True)
            print("PASS: real pinned Host + Core/Manager deployment and physical lifecycle", flush=True)
        finally:
            # Remove only the explicitly disposable owned project, including Host.
            try:
                if core.STATE.exists() and containers.owned(core.STATE):
                    physical_stop()
                    core.run("--profile", "host-managed", "down", "-v")
            finally:
                require(not containers.docker("ps", "-aq").stdout.strip(), "Containers remain")
                containers.docker("network", "rm", NETWORK, check=False)


if __name__ == "__main__":
    main()
