#!/usr/bin/env python3
"""Registry, grant, discovery and retained-state acceptance on disposable Docker."""
from pathlib import Path
import json
import os
import sqlite3
import sys
import tempfile
import time

import core_acceptance as acceptance
CHECKOUT = acceptance.CHECKOUT
NAME = "addon-r12-fixture"
SOURCE = "r12fixture"
GATEWAY = acceptance.GATEWAY
TOOL = SOURCE + "/read_value"
PUBLIC = SOURCE + "_read_value"
VARIANT = "r12_variant"
TOKEN = "fixture-only-r12-bearer"
TASK = "a" * 32
require, run, passed, manager = acceptance.require, acceptance.run, acceptance.passed, acceptance.manager


def refresh(client):
    return client.request(GATEWAY + "/sources/" + SOURCE + "/refresh",
                          method="POST", data={})


def records(client):
    return {t["id"]: t for t in client.request(GATEWAY + "/tools")["tools"]
            if t["source_id"] == SOURCE}


def source(client):
    return next(s for s in client.request(GATEWAY + "/sources")["sources"] if s["id"] == SOURCE)


def change_fixture(client, version):
    (FIXTURE / "version").write_text(str(version))
    run(["docker", "restart", NAME], capture=True)
    for _ in range(30):
        state = refresh(client)
        if state["status"] == "online":
            return records(client)
        time.sleep(1)
    raise RuntimeError("Fixture discovery did not complete")


def sdk(expected, name=None, arguments=None, *, deny=False, direct=False):
    """Actual private MCP HTTP using the retained profile token inside Manager."""
    code = """
import asyncio,json
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry
config = json.loads(CONFIG)
headers = {"Authorization": "Bearer " + Registry().private_profile_token("unattended")}
if config["direct"]:
    headers["X-Switchboard-Tool-Mode"] = "direct"
async def main():
    async with Client(StreamableHttpTransport("http://mcp:8767/mcp", headers=headers), timeout=15) as client:
        tools = {t.name:t for t in await client.list_tools()}
        assert set(tools) == set(config["expected"]), sorted(tools)
        if config["name"]:
            try:
                result = await client.call_tool(config["name"], config["arguments"], raise_on_error=False)
            except ToolError:
                assert config["deny"]
            else:
                assert bool(result.is_error) == config["deny"]
        print("PASS")
asyncio.run(main())
"""
    config = dict(expected=sorted(expected), name=name, arguments=arguments or {},
                  deny=deny, direct=direct)
    result = manager("CONFIG=" + repr(json.dumps(config)) + "\n" + code)
    require(result == "PASS", "Private SDK check failed")


def immutable_identity():
    # Compare digests of retained config and existing audit records; never print secrets.
    return manager("""
import hashlib,json,sqlite3,os
with sqlite3.connect(os.environ["GATEWAY_DB_PATH"]) as db:
    tables = {}
    queries = {
        "profiles":"SELECT * FROM profiles ORDER BY id",
        "grants":"SELECT * FROM grants ORDER BY tool_id,profile",
        "oauth":"SELECT * FROM oauth_config ORDER BY id",
        "sources":"SELECT id,url,enabled,auth_type,auth_secret,revision FROM sources ORDER BY id",
        "tools":"SELECT id,source_id,upstream_name,parent_id,fixed_args,public_name,title,description,effects,input_schema,output_schema,annotations,meta,aliases,status,pinned,description_override,follow_observed FROM tools ORDER BY id",
    }
    for key,query in queries.items():
        tables[key] = hashlib.sha256(json.dumps(db.execute(query).fetchall()).encode()).hexdigest()
    audit = db.execute("SELECT * FROM audit ORDER BY id").fetchall()
    tables["audit"] = [hashlib.sha256(json.dumps(row).encode()).hexdigest() for row in audit]
with sqlite3.connect(os.environ["ADMIN_DB_PATH"]) as db:
    tables["pin"] = hashlib.sha256(json.dumps(db.execute("SELECT * FROM security").fetchall()).encode()).hexdigest()
print(json.dumps(tables, sort_keys=True))
""")


def activity(client):
    return client.request(GATEWAY + "/activity?task_id=" + TASK)


def scenario():
    print("SHA:", run(["git", "-C", CHECKOUT, "rev-parse", "HEAD"], capture=True).strip(), flush=True)
    acceptance.cli("install", ROOT, CHECKOUT)
    require((ROOT / "core" / "activity.sqlite3").is_file(), "Missing Activity database")
    FIXTURE.mkdir(mode=0o700)
    (FIXTURE / "app.py").write_bytes((CHECKOUT / "tests/fixtures/registry_mcp.py").read_bytes())
    (FIXTURE / "version").write_text("1")
    (FIXTURE / "value").write_text("initial")
    uid, gid = acceptance.core.operator_identity()
    global fixture_container
    fixture_container = run(["docker", "run", "-d", "--name", NAME, "--network", acceptance.NETWORK,
         "--label", "com.docker.compose.project=r12-acceptance-fixture",
         "--user", f"{uid}:{gid}", "--read-only", "--tmpfs", "/tmp",
         "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
         "--env", "HOME=/tmp", "--mount", f"type=bind,src={FIXTURE},dst=/fixture",
         "--entrypoint", "python", "switchboard-core:local", "/fixture/app.py"], capture=True).strip()
    client = acceptance.HTTP()
    client.session(False)
    endpoint = "http://" + NAME + ":8777/mcp"
    client.request(GATEWAY + "/sources/" + SOURCE, method="PUT",
                   data={"url":endpoint, "auth_type":"bearer", "bearer_token":TOKEN})
    for _ in range(30):
        if refresh(client)["status"] == "online" and set(records(client)) == {
                TOOL, SOURCE + "/write_value"}:
            break
        time.sleep(1)
    else:
        raise RuntimeError("Initial fixture discovery failed")
    client.request(GATEWAY + "/tools/" + TOOL, method="PUT", data={
        "review":True, "grants":["unattended"], "aliases":["r12_alias"], "pinned":True})
    variant = client.request(GATEWAY + "/tools/" + TOOL + "/variants", method="POST", data={
        "public_name":VARIANT, "description":"Independent fixture variant",
        "input_schema":{"type":"object", "properties":{}}, "fixed_args":{}})
    client.request(GATEWAY + "/tools/" + variant["id"], method="PUT", data={"grants":["unattended"]})
    sdk({PUBLIC, VARIANT}, PUBLIC, {"_task_id":TASK}, direct=True)
    before_events = activity(client)["events"]
    require(len(before_events) == 1, "Missing tool-call telemetry")
    client.request(acceptance.PROFILES, method="POST", data={"id":"r12-profile","label":"R1.2 fixture"})
    client.request(acceptance.OAUTH, method="PUT", data={"public_origin":"https://mcp-a.fixture.test",
        "client_id":"fixture-client-r12","allowed_email":"ci@fixture.test","client_secret":"fixture-only"})
    client.pin({"new_pin":acceptance.PIN1})
    client.login(acceptance.PIN1)
    before = json.loads(immutable_identity())
    keys = [acceptance.file_digest(ROOT / "core" / f) for f in ("gateway-master.key", "secrets.env")]
    fixture_id = run(["docker","inspect","-f","{{.Id}} {{.State.StartedAt}}",NAME],capture=True)
    acceptance.cli("install", ROOT, CHECKOUT)
    require(run(["docker","inspect","-f","{{.Id}} {{.State.StartedAt}}",NAME],capture=True) == fixture_id,
            "Unrelated upstream was restarted")
    require(keys == [acceptance.file_digest(ROOT / "core" / f) for f in ("gateway-master.key", "secrets.env")],
            "Master key or Manager secrets changed")
    after = json.loads(immutable_identity())
    old_audit, new_audit = before.pop("audit"), after.pop("audit")
    require(before == after and new_audit[:len(old_audit)] == old_audit,
            "Retained config, credentials or audit changed")
    client = acceptance.HTTP()
    client.login(acceptance.PIN1)
    require(activity(client)["events"] == before_events, "Reinstall lost or duplicated Activity")
    require((ROOT / "core" / "activity.sqlite3").stat().st_mode & 0o777 == 0o600, "Insecure Activity file")
    with sqlite3.connect(ROOT / "core" / "gateway.sqlite3") as db:
        require(not db.execute("SELECT 1 FROM sqlite_master WHERE name='tool_calls'").fetchone(),
                "Old telemetry table remains")
    sdk({PUBLIC, VARIANT}, PUBLIC, {"_task_id":TASK}, direct=True)
    new_events = activity(client)["events"]
    require(len(new_events) == 2, "New Activity was not recorded")
    acceptance.cli("install", ROOT, CHECKOUT)
    client = acceptance.HTTP()
    client.login(acceptance.PIN1)
    require(activity(client)["events"] == new_events, "Reinstall lost or duplicated new Activity")
    passed("Retained configuration, Activity and unrelated upstream survived reinstall")

    initial = records(client)
    old_source = source(client)
    client.request(GATEWAY + "/sources/" + SOURCE, method="PUT",
                   data={"url":endpoint, "auth_type":"bearer", "bearer_token":TOKEN})
    require(source(client)["revision"] == old_source["revision"], "Identical registration changed revision")
    client.request(GATEWAY + "/sources/" + SOURCE, 400, method="PUT",
                   data={"url":"http://different.fixture.test/mcp", "bearer_token":TOKEN})
    missing = change_fixture(client, 0)
    require(set(missing) == set(initial), "Discovery deleted contracts")
    require(all(t["status"] == "missing" for t in missing.values()), "Missing status not exposed")
    require(missing[TOOL]["approval_status"] == "active" and missing[TOOL]["grants"] == ["unattended"],
            "Approval or grants lost")
    sdk(set(), PUBLIC, {}, deny=True, direct=True)
    client.request(GATEWAY + "/tools/" + TOOL, 400, method="PUT", data={"review":True})
    restored = change_fixture(client, 1)
    require(restored[TOOL]["status"] == "active", "Compatible return not active")
    sdk({PUBLIC,VARIANT}, PUBLIC, {}, direct=True)
    passed("A1/A2 actual empty catalog, return, HTTP approval denial, repeated source registration")

    changed = client.request(GATEWAY + "/sources/" + SOURCE, method="PUT", data={"trusted":True})
    require(changed["trusted"] is True and changed["revision"] == old_source["revision"],
            "Trust changed source revision")
    drifted = change_fixture(client, 4)
    require(drifted[TOOL]["status"] == "active" and drifted[TOOL]["annotations"]["readOnlyHint"] is False,
            "Trusted contract did not follow incompatible drift")
    require(drifted[variant["id"]]["annotations"] == initial[variant["id"]]["annotations"],
            "Independent variant contract was overwritten")
    client.request(GATEWAY + "/sources/" + SOURCE, method="PUT", data={"discovery_mode":"catalog"})
    names = {PUBLIC,"r12_alias","sb_catalog_" + SOURCE + "_search","sb_catalog_" + SOURCE + "_call"}
    sdk(names, "sb_catalog_" + SOURCE + "_call", {"name":PUBLIC,"arguments":{"suffix":"!"}})
    sdk(names, "sb_catalog_" + SOURCE + "_read", {"name":PUBLIC}, deny=True)
    require(client.request(GATEWAY + "/sources/" + SOURCE, method="PUT", data={"trusted":None})["trusted"] is None,
            "Trust reset did not inherit default")
    passed("A3 trusted incompatible drift, independent variant, catalog read denial and trust reset")
    acceptance.cli("doctor", ROOT, CHECKOUT)
    passed("Registry acceptance")


def main():
    global ROOT, FIXTURE, fixture_container
    acceptance.guard()
    fixture_container = None
    with tempfile.TemporaryDirectory(prefix="sb-r12-e2e-") as directory:
        base = Path(directory)
        ROOT, FIXTURE = base / "state", base / "upstream"
        acceptance.ROOT = ROOT
        acceptance.core.select_state_root(str(ROOT))
        try:
            scenario()
        finally:
            # Only resources created after the empty-daemon preflight.
            # Verify Core ownership before Compose teardown; never prune.
            if fixture_container:
                run(["docker", "rm", "-f", fixture_container], capture=True)
            owned = acceptance.core.verify_selected_project()
            if owned:
                run(acceptance.compose("down"), capture=True)
            elif acceptance.NETWORK in run(
                    ["docker", "network", "ls", "--format", "{{.Name}}"], capture=True).splitlines():
                run(["docker", "network", "rm", acceptance.NETWORK], capture=True)
            require(not run(["docker", "ps", "-aq"], capture=True).strip(),
                    "Unexpected leftover containers; inspect dedicated runner")
            require(not run(["docker", "volume", "ls", "-q"], capture=True).strip(),
                    "Unexpected leftover volumes; inspect dedicated runner")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("FAIL:", type(exc).__name__, str(exc), file=sys.stderr, flush=True)
        sys.exit(1)
