#!/usr/bin/env python3
"""Native add-on package and Core integration tests on disposable Docker."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

CHECKOUT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CHECKOUT))
from installer import install_cli as core
from installer import addon_deployment as native
import core_acceptance as acceptance

URL = "https://github.com/onogai/agent-switchboard-rss.git"
RSS_COMMIT = "9973611ce6594c37a312371873b32c05f1f0868c"
NAME = "rssci"
AMAZON_URL = "https://github.com/onogai/agent-switchboard-amazon.git"
AMAZON_COMMIT = "819da7abe5b51238de0360f6dbef63a3531ffcae"
AMAZON_NAME = "amazonci"
WALLAPOP_URL = "https://github.com/onogai/agent-switchboard-wallapop.git"
WALLAPOP_COMMIT = "c666b445a0ada1de3b62e73362144f650c43a583"
WALLAPOP_NAME = "wallapopci"
CHOLLO_URL = "https://github.com/onogai/agent-switchboard-chollometro.git"
CHOLLO_COMMIT = "73f33993ebe610b3e381df75c9a9b15b16cc8f6f"
CHOLLO_NAME = "cholloci"
TELEGRAM_URL = "https://github.com/onogai/agent-switchboard-telegram.git"
TELEGRAM_COMMIT = "9dec92f3cebb1c3c58297976c66d15be420f85ca"
TELEGRAM_NAME = "telegramci"
KNOWLEDGE_URL = "https://github.com/onogai/agent-switchboard-knowledge.git"
KNOWLEDGE_COMMIT = "ee320b636d90c998b8e81aaa3cfda968599e2505"
KNOWLEDGE_NAME = "knowledgeci"
KNOWLEDGE_SECOND = "knowledgecisecond"

MCP = """
import asyncio,json,sys
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry
p=json.load(sys.stdin)
r=Registry()
async def main():
    if p["direct"]:
        url="http://rssci:8775/mcp"
        token=p["token"]
        name="list_sources"
    else:
        url="http://mcp:8767/mcp"
        token=r.private_profile_token("unattended")
        name=p["public"]
    headers={"Authorization":"Bearer "+token,"X-Switchboard-Tool-Mode":"direct"}
    async with Client(StreamableHttpTransport(url,headers=headers),timeout=15) as client:
        assert name in {t.name for t in await client.list_tools()}
        if p.get("create"):
            await client.call_tool("manage_sources",{"action":"upsert","source_id":"ci",
                "kind":"google_news","query":"native RSS fixture"})
        result=await client.call_tool(name,{})
        assert [s["id"] for s in result.structured_content["sources"]]==["ci"]
asyncio.run(main())
"""


def run(*args, env=None, capture=False, fail=False):
    p = subprocess.run([str(x) for x in args], cwd=CHECKOUT, env=env,
                       text=True, capture_output=True, timeout=1800)
    if bool(p.returncode) != fail:
        # CLI errors are intentionally secret-free; do not dump arbitrary logs.
        if args[0] == CHECKOUT / "switchboard":
            print(p.stderr, file=sys.stderr)
        raise RuntimeError(f"{Path(args[0]).name} exit {p.returncode}, expected failure={fail}")
    return p.stdout.strip() if capture else None


def cli(root, *args, env=None, fail=False):
    run(CHECKOUT / "switchboard", "--state-root", root, *args, env=env, fail=fail)


def source(name=NAME):
    return json.loads(native.manager("""
import json,sys
from gateway.registry import Registry
name=json.load(sys.stdin)
print(json.dumps(next(s for s in Registry().sources() if s["id"]==name)))
""", name))


def discovered(name=NAME, count=7):
    for _ in range(45):
        rows = json.loads(native.manager("""
import json,sys
from gateway.registry import Registry
name=json.load(sys.stdin)
print(json.dumps([t for t in Registry().tools() if t["source_id"]==name]))
""", name))
        if len(rows) == count and all(t["status"] != "missing" for t in rows):
            return rows
        time.sleep(1)
    raise RuntimeError(f"{name} catalog discovery did not finish")


def scenario(root, mirror, env):
    instance = root / "addons" / NAME
    state = instance / "state"
    cli(root, "addon", "install", URL, "--ref", "ci", "--name", NAME, env=env)
    selection_path = instance / "installation.json"
    initial = json.loads(selection_path.read_text())
    assert initial == {"repository": URL, "ref": "ci", "commit": RSS_COMMIT}
    assert not (instance / "source").exists()
    assert not (state / "secrets/coretoken").exists()
    token = (state / "secrets/mcptoken").read_text()
    native.manager(MCP, {"direct": True, "token": token.strip(), "create": True})
    records = discovered()
    tool = next(t for t in records if t["upstream_name"] == "list_sources")
    native.manager("""
from gateway.registry import Registry
Registry().set_tool("rssci/list_sources", {"review":True,"grants":["unattended"]})
""")
    native.manager(MCP, {"direct": False, "public": tool["public_name"]})
    revision = source()["revision"]
    core_ids = {k: v["Id"] for k, v in core.verify_selected_project().items()}
    assert len(core_ids) == 2

    # Change package metadata only, not RSS functionality. Update from stopped
    # state, then advance branch again and prove redeploy still selects the SHA.
    manifest = mirror / "switchboard-addon.yaml"
    manifest.write_text(manifest.read_text().replace("name: RSS News", "name: RSS CI updated"))
    run("git", "-C", mirror, "add", "switchboard-addon.yaml")
    run("git", "-C", mirror, "-c", "user.name=CI", "-c", "user.email=ci@example.invalid",
        "commit", "-m", "fixture revision B")
    b = run("git", "-C", mirror, "rev-parse", "HEAD", capture=True)
    cli(root, "addon", "stop", NAME)
    cli(root, "addon", "update", NAME, env=env)
    assert json.loads(selection_path.read_text())["commit"] == b
    assert (state / "secrets/mcptoken").read_text() == token
    assert source()["revision"] == revision
    assert source()["addon"]["name"] == "RSS CI updated"
    native.manager(MCP, {"direct": False, "public": tool["public_name"]})
    manifest.write_text(manifest.read_text().replace("RSS CI updated", "RSS CI future"))
    run("git", "-C", mirror, "add", "switchboard-addon.yaml")
    run("git", "-C", mirror, "-c", "user.name=CI", "-c", "user.email=ci@example.invalid",
        "commit", "-m", "fixture revision C")
    cli(root, "addon", "redeploy", NAME, env=env)
    assert json.loads(selection_path.read_text())["commit"] == b
    assert source()["addon"]["name"] == "RSS CI updated"
    assert (state / "secrets/mcptoken").read_text() == token
    native.manager(MCP, {"direct": False, "public": tool["public_name"]})
    assert {k: v["Id"] for k, v in core.verify_selected_project().items()} == core_ids
    print("PASS real RSS install, stopped update, exact-SHA redeploy, retained bearer/catalog/grants", flush=True)

    # Disabled Registry source must not prevent deployment readiness.
    native.manager("from gateway.registry import Registry;Registry().set_source('rssci',enabled=False)")
    cli(root, "addon", "redeploy", NAME, env=env)
    assert not source()["enabled"]
    cli(root, "addon", "stop", NAME)
    cli(root, "addon", "start", NAME)
    native.manager(MCP, {"direct": True, "token": token.strip()})
    cli(root, "addon", "uninstall", NAME, "--yes")
    assert not instance.exists()
    archived = next((root / "addons" / ".archives").glob(NAME + "-*"))
    assert (archived / "state/secrets/mcptoken").read_text() == token
    assert (archived / "state/data/rss.sqlite3").is_file()
    assert not native.check_registration(NAME)
    print("PASS disabled-source redeploy, checkout-independent start/stop, retained uninstall", flush=True)



AMAZON_MCP = """
import asyncio,json,sys
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry
p=json.load(sys.stdin)
async def main():
    if p["direct"]:
        url="http://amazonci:8769/mcp"
        headers={}
        name="status"
    else:
        url="http://mcp:8767/mcp"
        headers={"Authorization":"Bearer "+Registry().private_profile_token("unattended"),
                 "X-Switchboard-Tool-Mode":"direct"}
        name=p["public"]
    async with Client(StreamableHttpTransport(url,headers=headers),timeout=15) as client:
        tools={t.name for t in await client.list_tools()}
        assert name in tools
        if p["direct"]:
            assert len(tools)==22
        result=await client.call_tool(name,{})
        assert not result.is_error and result.structured_content=={"status":"ok"}, result
asyncio.run(main())
"""


def amazon_scenario(root, env):
    name = AMAZON_NAME
    instance = root / "addons" / name
    state = instance / "state"
    core_ids = {k: v["Id"] for k, v in core.verify_selected_project().items()}
    assert len(core_ids) == 2

    cli(root, "addon", "install", AMAZON_URL, "--ref", "ci", "--name", name, env=env)
    selection_path = instance / "installation.json"
    initial = json.loads(selection_path.read_text())
    assert initial == {"repository": AMAZON_URL, "ref": "ci", "commit": AMAZON_COMMIT}
    assert not (instance / "source").exists()
    assert not (state / "secrets").exists()
    registered = source(name)
    assert registered["auth_type"] == "none" and not registered["auth_configured"]
    assert registered["addon"]["id"] == "amazon"

    native.manager(AMAZON_MCP, {"direct": True})
    records = discovered(name, 22)
    tool = next(t for t in records if t["upstream_name"] == "status")
    public = tool["public_name"]
    native.manager("""
from gateway.registry import Registry
Registry().set_tool("amazonci/status", {"review":True,"grants":["unattended"]})
""")
    native.manager(AMAZON_MCP, {"direct": False, "public": public})
    print("PASS Amazon anonymous upstream install, 22 discovered tools, direct and Gateway status call", flush=True)

    # No external Amazon requests: a retained proxy setting points to an
    # unused loopback port. Local status remains independent of egress.
    proxy = state / "config/proxy-url"
    proxy.write_text("http://127.0.0.1:9\n")
    proxy.chmod(0o600)
    cli(root, "addon", "stop", name)
    cli(root, "addon", "redeploy", name, env=env)
    assert json.loads(selection_path.read_text()) == initial
    assert proxy.read_text() == "http://127.0.0.1:9\n"
    assert not (state / "secrets").exists()
    assert source(name)["revision"] == registered["revision"]
    native.manager(AMAZON_MCP, {"direct": False, "public": public})
    cli(root, "addon", "stop", name)
    cli(root, "addon", "start", name)
    native.manager(AMAZON_MCP, {"direct": True})
    assert {k: v["Id"] for k, v in core.verify_selected_project().items()} == core_ids
    cli(root, "addon", "uninstall", name, "--yes")
    assert not instance.exists()
    archived = next((root / "addons" / ".archives").glob(name + "-*"))
    assert (archived / "state/config/proxy-url").read_text() == "http://127.0.0.1:9\n"
    assert not native.check_registration(name)
    print("PASS Amazon retained proxy and grant after redeploy, start/stop, archived uninstall", flush=True)



WALLAPOP_MCP = """
import asyncio,json,sys
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry
p=json.load(sys.stdin)
async def main():
    if p["direct"]:
        url="http://wallapopci:8768/mcp"
        headers={"Authorization":"Bearer "+p["token"]}
        names={"account_status":"account_status","tracked_search_get":"tracked_search_get"}
    else:
        url="http://mcp:8767/mcp"
        headers={"Authorization":"Bearer "+Registry().private_profile_token("unattended"),
                 "X-Switchboard-Tool-Mode":"direct"}
        names=p["public"]
    async with Client(StreamableHttpTransport(url,headers=headers),timeout=15) as client:
        tools={t.name for t in await client.list_tools()}
        assert set(names.values()) <= tools
        if p["direct"]:
            assert len(tools)==51
        async def call(name,args):
            result=await client.call_tool(name,args)
            assert not result.is_error, name
            return result.structured_content or json.loads(result.content[0].text)
        status=await call(names["account_status"],{})
        assert status["writes_enabled"] is True and status["logged_in"] is False
        if p.get("create"):
            created=await call("tracked_search_create",{"name":"Core fixture",
                "queries":[{"keywords":"offline Core fixture"}],"enabled":False})
            assert created["ok"] and not created["enabled"]
            p["id"]=created["id"]
        data=await call(names["tracked_search_get"],{"search_id":p["id"]})
        assert data["ok"] and data["id"]==p["id"] and not data["enabled"]
        assert data["queries"][0]["keywords"]=="offline Core fixture"
        print(p["id"])
asyncio.run(main())
"""


def wallapop_scenario(root, env):
    name = WALLAPOP_NAME
    instance = root / "addons" / name
    state = instance / "state"
    core_ids = {k: v["Id"] for k, v in core.verify_selected_project().items()}
    assert len(core_ids) == 2
    cli(root, "addon", "install", WALLAPOP_URL, "--ref", "ci", "--name", name, env=env)
    initial = json.loads((instance / "installation.json").read_text())
    assert initial == {"repository": WALLAPOP_URL, "ref": "ci", "commit": WALLAPOP_COMMIT}
    assert not (instance / "source").exists() and not (state / "secrets/coretoken").exists()
    token = (state / "secrets/mcptoken").read_text()
    registered = source(name)
    assert registered["auth_type"] == "bearer" and registered["auth_configured"]
    assert registered["addon"]["id"] == "wallapop"
    sid = native.manager(WALLAPOP_MCP, {"direct": True, "token": token.strip(), "create": True}).strip()
    assert sid
    records = discovered(name, 51)
    names = {"account_status", "tracked_search_get"}
    public = {t["upstream_name"]: t["public_name"] for t in records if t["upstream_name"] in names}
    assert set(public) == names
    native.manager("""
from gateway.registry import Registry
for name in ("account_status","tracked_search_get"):
    Registry().set_tool("wallapopci/"+name, {"review":True,"grants":["unattended"]})
""")
    gateway = {"direct": False, "public": public, "id": sid}
    native.manager(WALLAPOP_MCP, gateway)
    print("PASS Wallapop bearer install, 51 discovered tools, local tracked search through Gateway", flush=True)

    cli(root, "addon", "stop", name)
    session = state / "data/session.json"
    session.write_text('{"__Secure-next-auth.session-token":"offline-Core-fixture"}\n')
    session.chmod(0o600)
    saved = session.read_bytes()
    cli(root, "addon", "redeploy", name, env=env)
    assert json.loads((instance / "installation.json").read_text()) == initial
    assert (state / "secrets/mcptoken").read_text() == token and session.read_bytes() == saved
    assert source(name)["revision"] == registered["revision"]
    native.manager(WALLAPOP_MCP, gateway)
    cli(root, "addon", "stop", name)
    cli(root, "addon", "start", name)
    native.manager(WALLAPOP_MCP, gateway)
    assert {k: v["Id"] for k, v in core.verify_selected_project().items()} == core_ids
    cli(root, "addon", "uninstall", name, "--yes")
    assert not instance.exists()
    archived = next((root / "addons" / ".archives").glob(name + "-*"))
    assert (archived / "state/secrets/mcptoken").read_text() == token
    assert (archived / "state/data/session.json").read_bytes() == saved
    assert (archived / "state/data/tracked-searches.sqlite3").is_file()
    assert not native.check_registration(name)
    print("PASS Wallapop retained session, tracked DB, bearer and grants, start/stop, archived uninstall", flush=True)



CHOLLO_MCP = """
import asyncio, json, sys
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry
p=json.load(sys.stdin)
async def main():
    if p["direct"]:
        url="http://cholloci:8777/mcp"
        headers={}
        name="chollometro_get_deals"
    else:
        url="http://mcp:8767/mcp"
        headers={"Authorization":"Bearer "+Registry().private_profile_token("unattended"),
                 "X-Switchboard-Tool-Mode":"direct"}
        name=p["public"]
    async with Client(StreamableHttpTransport(url,headers=headers),timeout=15) as client:
        tools={t.name for t in await client.list_tools()}
        assert name in tools
        if p["direct"]:
            assert len(tools)==6
        # The input matches the schema but the provider rejects blank IDs
        # locally, before any external request. This exercises dispatch.
        result=await client.call_tool(name,{"threadIds":[" "]},raise_on_error=False)
        assert result.is_error, result
        assert "nonempty thread IDs" in result.content[0].text, result
asyncio.run(main())
"""


def chollo_scenario(root, env):
    name = CHOLLO_NAME
    instance = root / "addons" / name
    state = instance / "state"
    core_ids = {k: v["Id"] for k, v in core.verify_selected_project().items()}
    assert len(core_ids) == 2
    cli(root, "addon", "install", CHOLLO_URL, "--ref", "ci", "--name", name, env=env)
    initial = json.loads((instance / "installation.json").read_text())
    assert initial == {"repository": CHOLLO_URL, "ref": "ci", "commit": CHOLLO_COMMIT}
    assert not (instance / "source").exists() and not (state / "secrets").exists()
    registered = source(name)
    assert registered["auth_type"] == "none" and not registered["auth_configured"]
    assert registered["addon"]["id"] == "chollometro"
    native.manager(CHOLLO_MCP, {"direct": True})
    records = discovered(name, 6)
    public = next(t["public_name"] for t in records if t["upstream_name"] == "chollometro_get_deals")
    native.manager("""
from gateway.registry import Registry
Registry().set_tool("cholloci/chollometro_get_deals", {"review":True,"grants":["unattended"]})
""")
    gateway = {"direct": False, "public": public}
    native.manager(CHOLLO_MCP, gateway)
    print("PASS Chollometro anonymous install, six discovered tools, local provider validation via Gateway", flush=True)

    fixture = state / "config/fixture"
    fixture.write_text("retained")
    cli(root, "addon", "stop", name)
    cli(root, "addon", "redeploy", name, env=env)
    assert json.loads((instance / "installation.json").read_text()) == initial
    assert fixture.read_text() == "retained" and not (state / "secrets").exists()
    assert source(name)["revision"] == registered["revision"]
    native.manager(CHOLLO_MCP, gateway)
    cli(root, "addon", "stop", name)
    cli(root, "addon", "start", name)
    native.manager(CHOLLO_MCP, gateway)
    assert {k: v["Id"] for k, v in core.verify_selected_project().items()} == core_ids
    cli(root, "addon", "uninstall", name, "--yes")
    assert not instance.exists()
    archived = next((root / "addons" / ".archives").glob(name + "-*"))
    assert (archived / "state/config/fixture").read_text() == "retained"
    assert not native.check_registration(name)
    print("PASS Chollometro retained configuration and grants, start/stop, archived uninstall", flush=True)



TELEGRAM_MCP = """
import asyncio,json,sys
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry
p=json.load(sys.stdin)
async def main():
    if p["direct"]:
        url="http://telegramci:8781/mcp/"
        headers={}
        names={"list_chat_aliases":"list_chat_aliases","telegram_inbox_read":"telegram_inbox_read"}
    else:
        url="http://mcp:8767/mcp"
        headers={"Authorization":"Bearer "+Registry().private_profile_token("unattended"),
                 "X-Switchboard-Tool-Mode":"direct"}
        names=p["public"]
    async with Client(StreamableHttpTransport(url,headers=headers),timeout=15) as client:
        tools={t.name for t in await client.list_tools()}
        assert set(names.values()) <= tools
        if p["direct"]:
            assert len(tools)==8
        async def call(name,args):
            result=await client.call_tool(name,args)
            assert not result.is_error, name
            return result.structured_content or json.loads(result.content[0].text)
        data=await call(names["list_chat_aliases"],{})
        assert [x["alias"] for x in data["chat_aliases"]]==["fixture"]
        data=await call(names["telegram_inbox_read"],{"chat_alias":"fixture"})
        assert data["receiver"]["state"]=="disabled" and len(data["items"])==1
asyncio.run(main())
"""

TELEGRAM_SEED = """
import time
from pathlib import Path
from telegram_service.app import get_service
assert not Path("/data/receiver.enabled").exists()
store=get_service().store
store.add_bot("101","fixturebot","Fixture","fake-token")
row=store.add_chat_alias("fixture","101","123","Fixture","private")
store.set_inbox_enabled("fixture",row["binding_id"],True)
store.record_update("101",1,None,{"chat_id":"123","sender_id":"123",
    "chat_type":"private","message_id":1,"message_date":int(time.time()),"text":"offline"})
"""



TELEGRAM_SEND = """
import asyncio,json,sys
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry
p=json.load(sys.stdin)
async def main():
    headers={"Authorization":"Bearer "+Registry().private_profile_token("unattended"),
             "X-Switchboard-Tool-Mode":"direct"}
    async with Client(StreamableHttpTransport("http://mcp:8767/mcp",headers=headers),timeout=30) as client:
        names=p["public"]
        assert set(names.values()) <= {t.name for t in await client.list_tools()}
        result=[]
        for name,args in [
            ("telegram_send",{"chat_alias":"fixture","text":"<b>Deployment smoke</b>",
                             "parse_mode":"HTML","idempotency_key":"ci-plain"}),
            ("telegram_send_choices",{"chat_alias":"fixture","text":"Choose",
             "response_type":"approval","reference":"ci:choice","idempotency_key":"ci-choice",
             "choices":[{"id":"yes","label":"Yes","style":"success"},
                        {"id":"no","label":"No","style":"danger"}],"row_layout":[2]})]:
            response=await client.call_tool(names[name],args)
            assert not response.is_error, name
            value=response.structured_content or json.loads(response.content[0].text)
            assert value["status"]=="accepted", value
            assert value["chat_alias"]=="fixture"
            assert "bot_id" not in value and "chat_id" not in value
            result.append(value)
        print(json.dumps(result))
asyncio.run(main())
"""


def telegram_send_scenario(root, mirror, env, state, records, client, panel):
    # The unmodified pinned package has already passed real installer/UI tests.
    # Advance only the disposable local Git ref to a test-image overlay; never
    # add a mock switch or endpoint setting to the production runtime.
    dockerfile=mirror/"Dockerfile"
    with dockerfile.open("a") as out:
        out.write("\nCOPY tests/mock_send_entrypoint.py /app/mock_send_entrypoint.py\n"
                  "USER 0:0\nRUN chmod a+r /app/mock_send_entrypoint.py\n"
                  'USER 10001:10001\nCMD ["python","/app/mock_send_entrypoint.py"]\n')
    run("git","-C",mirror,"add","Dockerfile")
    run("git","-C",mirror,"-c","user.name=Switchboard CI","-c","user.email=ci@example.invalid",
        "commit","--no-gpg-sign","-m","Test-only local Telegram Bot API fixture")
    fixture_sha=run("git","-C",mirror,"rev-parse","HEAD",capture=True)
    assert fixture_sha!=TELEGRAM_COMMIT
    name=TELEGRAM_NAME
    selection=state.parent/"installation.json"
    initial=source(name)
    cli(root,"addon","stop",name)
    cli(root,"addon","update",name,env=env)
    assert json.loads(selection.read_text())["commit"]==fixture_sha
    assert source(name)["revision"]==initial["revision"]
    assert not (state/"database/receiver.enabled").exists()
    names={"telegram_send","telegram_send_choices"}
    public={t["upstream_name"]:t["public_name"] for t in records if t["upstream_name"] in names}
    assert set(public)==names
    native.manager("""
from gateway.registry import Registry
for name in ("telegram_send","telegram_send_choices"):
    Registry().set_tool("telegramci/"+name,{"review":True,"grants":["unattended"]})
""")
    first=json.loads(native.manager(TELEGRAM_SEND,{"public":public}))
    assert [r["message_ids"] for r in first]==[["1001"],["1002"]]
    journal=state/"database/.send-fixture.jsonl"
    original=journal.read_bytes()
    plain,choice=[json.loads(line) for line in original.splitlines()]
    assert plain=={"chat_id":"123","text":"<b>Deployment smoke</b>","parse_mode":"HTML"}
    assert choice["chat_id"]=="123" and choice["text"]=="Choose"
    keyboard=choice["reply_markup"]["inline_keyboard"]
    assert len(keyboard)==1 and len(keyboard[0])==2
    assert [(b["text"],b["style"]) for b in keyboard[0]]==[("Yes","success"),("No","danger")]
    assert all(b["callback_data"].startswith("i:"+first[1]["send_id"]+":") for b in keyboard[0])
    cli(root,"addon","redeploy",name,env=env)
    assert json.loads(selection.read_text())["commit"]==fixture_sha
    replay=json.loads(native.manager(TELEGRAM_SEND,{"public":public}))
    assert replay==first and journal.read_bytes()==original
    history=client.request(panel+"api/sends")["sends"]
    assert {r["send_id"] for r in history}=={r["send_id"] for r in first}
    assert all(r["status"]=="accepted" for r in history)
    print("PASS Telegram Gateway HTML and choice sends to local HTTP Bot API; durable idempotency after redeploy",flush=True)


def telegram_scenario(root, mirror, env):
    # Reuse the existing real Manager HTTP client (explicit cookie handling for
    # the isolated loopback test, including PIN and CSRF).
    name = TELEGRAM_NAME
    instance = root / "addons" / name
    state = instance / "state"
    core_ids = {k:v["Id"] for k,v in core.verify_selected_project().items()}
    assert len(core_ids)==2
    cli(root,"addon","install",TELEGRAM_URL,"--ref","ci","--name",name,env=env)
    initial=json.loads((instance/"installation.json").read_text())
    assert initial=={"repository":TELEGRAM_URL,"ref":"ci","commit":TELEGRAM_COMMIT}
    assert not (instance/"source").exists() and not (state/"secrets/mcptoken").exists()
    assert not (state/"secrets/coretoken").exists()
    assert not (state/"database/receiver.enabled").exists()
    keys={n:(state/"secrets"/n).read_bytes() for n in ("encryptionkey","admintoken")}
    registered=source(name)
    assert registered["auth_type"]=="none" and not registered["auth_configured"]
    assert registered["addon"]["id"]=="telegramhub"
    row,=native.owned(name,state)
    run("docker","exec",row["Id"],"python","-c",TELEGRAM_SEED)
    native.manager(TELEGRAM_MCP,{"direct":True})
    records=discovered(name,8)
    names={"list_chat_aliases","telegram_inbox_read"}
    public={t["upstream_name"]:t["public_name"] for t in records if t["upstream_name"] in names}
    assert set(public)==names
    native.manager("""
from gateway.registry import Registry
for name in ("list_chat_aliases","telegram_inbox_read"):
    Registry().set_tool("telegramci/"+name,{"review":True,"grants":["unattended"]})
""")
    gateway={"direct":False,"public":public}
    native.manager(TELEGRAM_MCP,gateway)
    # First real managed UI: catalog, authenticated HTML/API, server-side
    # bearer injection, and a local-only mutation protected by CSRF.
    client=acceptance.HTTP()
    client.session(False)
    assert {"instance":name,"title":"Telegram"} in client.request("/admin/api/addon-ui")["panels"]
    client.pin({"new_pin":acceptance.PIN1})
    panel="/admin/addon-ui/"+name+"/"
    client.request(panel,401)
    client.login(acceptance.PIN1)
    client.request(panel)
    assert client.request(panel+"api/status")=={"configured":True,"bots":1,"chat_aliases":1}
    client.request(panel+"api/chat_aliases/fixture",400,method="PUT",data={"enabled":False},csrf=False)
    client.request(panel+"api/chat_aliases/fixture",method="PUT",data={"enabled":False})
    aliases=client.request(panel+"api/chat_aliases")["chat_aliases"]
    assert len(aliases)==1 and aliases[0]["enabled"] is False
    client.request(panel+"api/chat_aliases/fixture",method="PUT",data={"enabled":True})
    native.manager(TELEGRAM_MCP,gateway)
    print("PASS Telegram 8 tools, real Gateway reads, Manager PIN/CSRF and authenticated UI proxy",flush=True)
    cli(root,"addon","stop",name)
    cli(root,"addon","redeploy",name,env=env)
    assert json.loads((instance/"installation.json").read_text())==initial
    assert all((state/"secrets"/n).read_bytes()==v for n,v in keys.items())
    assert not (state/"database/receiver.enabled").exists()
    assert source(name)["revision"]==registered["revision"]
    native.manager(TELEGRAM_MCP,gateway)
    assert client.request(panel+"api/status")["bots"]==1
    row,=native.owned(name,state)
    run("docker","exec",row["Id"],"python","-c",
        'from telegram_service.app import get_service; assert get_service().store.bot_token("101")=="fake-token"')
    cli(root,"addon","stop",name)
    cli(root,"addon","start",name)
    native.manager(TELEGRAM_MCP,gateway)
    assert client.request(panel+"api/status")["chat_aliases"]==1
    telegram_send_scenario(root, mirror, env, state, records, client, panel)
    native.manager(TELEGRAM_MCP,gateway)
    assert {k:v["Id"] for k,v in core.verify_selected_project().items()}==core_ids
    cli(root,"addon","uninstall",name,"--yes")
    assert not instance.exists()
    archived=next((root/"addons"/".archives").glob(name+"-*"))
    assert all((archived/"state/secrets"/n).read_bytes()==v for n,v in keys.items())
    assert (archived/"state/database/telegram.sqlite3").is_file()
    assert not native.check_registration(name)
    assert not any(p["instance"]==name for p in client.request("/admin/api/addon-ui")["panels"])
    client.request(panel,404)
    print("PASS Telegram retained encrypted state, receiver gate, grants, UI registration and archived uninstall",flush=True)



KNOWLEDGE_MCP = """
import asyncio,json,sys
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry
p=json.load(sys.stdin)
async def main():
    headers={"Authorization":"Bearer "+Registry().private_profile_token("unattended"),
             "X-Switchboard-Tool-Mode":"direct"}
    async with Client(StreamableHttpTransport("http://mcp:8767/mcp",headers=headers),timeout=45) as client:
        names=p["public"]
        assert set(names.values()) <= {t.name for t in await client.list_tools()}
        async def call(name,args):
            result=await client.call_tool(names[name],args)
            assert not result.is_error, name
            data=result.structured_content or json.loads(result.content[0].text)
            return data["result"] if isinstance(data,dict) and set(data)=={"result"} else data
        for space,page,body in [
            ("knowledge","Wiki/Native-Deployment","# Native deployment sentinel"),
            ("reports","News/Native-Deployment","# Native report sentinel")]:
            args={"space":space,"page":page,"content":body,"idempotent":True}
            result=await call("notes_create_wiki_page",args)
            assert result["created"] is p["fresh"]
            read=await call("notes_read_page",{"space":space,"page":page})
            assert read["content"]==body and read["etag"]
            if space=="knowledge":
                query="Native deployment sentinel"
                for _ in range(20):
                    search=await call("notes_search_ranked",{"space":space,"query":query,"mode":"phrase"})
                    if any(row["page"]==page for row in search["items"]):
                        break
                    await asyncio.sleep(1)
                else:
                    raise AssertionError("Indexed search did not return written page")
asyncio.run(main())
"""


def knowledge_scenario(root, mirror, env):
    # The unmodified package was exercised by its native and standalone smoke.
    # For this disposable Core scenario only, avoid a large model download.
    # Keep actual SilverBullet, bootstrap, authentication, and all MCP code.
    deploy_py=mirror/"deploy.py"
    source_text=deploy_py.read_text()
    default='DEFAULT_MODEL = "granite-embedding-97m-multilingual-r2"'
    assert source_text.count(default)==1
    deploy_py.write_text(source_text.replace(default,'DEFAULT_MODEL = "off"'))
    run("git","-C",mirror,"add","deploy.py")
    run("git","-C",mirror,"-c","user.name=Switchboard CI","-c","user.email=ci@example.invalid",
        "commit","--no-gpg-sign","-m","Test-only disable embedding model download")
    fixture_sha=run("git","-C",mirror,"rev-parse","HEAD",capture=True)
    name=KNOWLEDGE_NAME
    instance=root/"addons"/name
    state=instance/"state"
    core_ids={k:v["Id"] for k,v in core.verify_selected_project().items()}
    cli(root,"addon","install",KNOWLEDGE_URL,"--ref","ci","--name",name,env=env)
    initial=json.loads((instance/"installation.json").read_text())
    assert initial=={"repository":KNOWLEDGE_URL,"ref":"ci","commit":fixture_sha}
    registered=source(name)
    assert registered["auth_type"]=="bearer" and registered["auth_configured"]
    assert registered["addon"]["id"]=="silverbullet"
    assert not (instance/"source").exists()
    assert not (state/"secrets/coretoken").exists()
    assert not (state/"secrets/agentpass").exists()
    rows=native.owned(name,state)
    assert len(rows)==3 and sum(native.completed_setup(r) for r in rows)==1
    for row in rows:
        networks=set(row["NetworkSettings"]["Networks"])
        service=row["Config"]["Labels"]["com.docker.compose.service"]
        assert networks==({name+"_private",native.NETWORK} if service==name else {name+"_private"})
    assert len(native.owned_networks(name,state))==1
    identity={p:(state/p).read_bytes() for p in ("secrets/password","secrets/mcptoken","credentials/token")}
    spaces=json.loads((state/"server/spaces.json").read_text())
    names={"notes_create_wiki_page","notes_read_page","notes_search_ranked"}
    records=discovered(name,17)
    public={t["upstream_name"]:t["public_name"] for t in records if t["upstream_name"] in names}
    assert set(public)==names
    native.manager("""
from gateway.registry import Registry
for name in ("notes_create_wiki_page","notes_read_page","notes_search_ranked"):
    Registry().set_tool("knowledgeci/"+name,{"review":True,"grants":["unattended"]})
""")
    native.manager(KNOWLEDGE_MCP,{"public":public,"fresh":True},timeout=120)
    assert (state/"space/Wiki/Native-Deployment.md").read_text()=="# Native deployment sentinel"
    assert (state/"reports/News/Native-Deployment.md").read_text()=="# Native report sentinel"
    print("PASS Knowledge three-service install, real Gateway writes/reads and ranked search in official SilverBullet",flush=True)
    second=KNOWLEDGE_SECOND
    other=root/"addons"/second/"state"
    cli(root,"addon","install",KNOWLEDGE_URL,"--ref","ci","--name",second,env=env)
    other_rows=native.owned(second,other)
    assert len(other_rows)==3
    other_ids={r["Id"] for r in other_rows}
    other_networks=native.owned_networks(second,other)
    assert len(other_networks)==1
    assert other_networks!=native.owned_networks(name,state)
    other_identity={p:(other/p).read_bytes() for p in identity}
    assert all(other_identity[p]!=identity[p] for p in identity)
    other_records=discovered(second,17)
    other_public={t["upstream_name"]:t["public_name"] for t in other_records if t["upstream_name"] in names}
    native.manager("""
from gateway.registry import Registry
for name in ("notes_create_wiki_page","notes_read_page","notes_search_ranked"):
    Registry().set_tool("knowledgecisecond/"+name,{"review":True,"grants":["unattended"]})
""")
    # Same page names, different content; prove actual routing and token isolation.
    isolation="""
import asyncio,json,sys,httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry
p=json.load(sys.stdin)
async def main():
    for name,token in (("knowledgeci",p["second"]),("knowledgecisecond",p["first"])):
        async with httpx.AsyncClient(timeout=10) as http:
            response=await http.post("http://"+name+":8773/mcp",
                headers={"Authorization":"Bearer "+token,
                         "Accept":"application/json, text/event-stream"},
                json={"jsonrpc":"2.0","id":1,"method":"initialize","params":{
                    "protocolVersion":"2025-06-18","capabilities":{},
                    "clientInfo":{"name":"native-isolation","version":"1"}}})
            assert response.status_code==401
    headers={"Authorization":"Bearer "+Registry().private_profile_token("unattended"),
             "X-Switchboard-Tool-Mode":"direct"}
    async with Client(StreamableHttpTransport("http://mcp:8767/mcp",headers=headers),timeout=30) as client:
        for space,page,body in (("knowledge","Wiki/Native-Deployment","# Second knowledge sentinel"),
                                ("reports","News/Native-Deployment","# Second report sentinel")):
            result=await client.call_tool(p["public"]["notes_create_wiki_page"],
                {"space":space,"page":page,"content":body,"idempotent":True})
            assert not result.is_error
            data=result.structured_content or json.loads(result.content[0].text)
            if set(data)=={"result"}: data=data["result"]
            assert data["created"]
            read=await client.call_tool(p["public"]["notes_read_page"],{"space":space,"page":page})
            assert not read.is_error
            data=read.structured_content or json.loads(read.content[0].text)
            if set(data)=={"result"}: data=data["result"]
            assert data["content"]==body
asyncio.run(main())
"""
    native.manager(isolation,{"first":identity["secrets/mcptoken"].decode().strip(),
                              "second":other_identity["secrets/mcptoken"].decode().strip(),
                              "public":other_public},timeout=120)
    assert (other/"space/Wiki/Native-Deployment.md").read_text()=="# Second knowledge sentinel"
    assert (other/"reports/News/Native-Deployment.md").read_text()=="# Second report sentinel"
    native.manager(KNOWLEDGE_MCP,{"public":public,"fresh":False},timeout=120)
    print("PASS two integrated Knowledge instances route independently and reject each other's bearer",flush=True)
    cli(root,"addon","stop",name)
    cli(root,"addon","redeploy",name,env=env)
    assert json.loads((instance/"installation.json").read_text())==initial
    assert source(name)["revision"]==registered["revision"]
    assert all((state/p).read_bytes()==v for p,v in identity.items())
    assert json.loads((state/"server/spaces.json").read_text())==spaces
    native.manager(KNOWLEDGE_MCP,{"public":public,"fresh":False},timeout=120)
    cli(root,"addon","stop",name)
    cli(root,"addon","start",name)
    native.manager(KNOWLEDGE_MCP,{"public":public,"fresh":False},timeout=120)
    assert {k:v["Id"] for k,v in core.verify_selected_project().items()}==core_ids
    cli(root,"addon","uninstall",name,"--yes")
    assert not instance.exists() and not native.owned_networks(name,state)
    assert not native.check_registration(name)
    archived=next((root/"addons/.archives").glob(name+"-*"))/"state"
    assert all((archived/p).read_bytes()==v for p,v in identity.items())
    assert (archived/"space/Wiki/Native-Deployment.md").is_file()
    assert (archived/"reports/News/Native-Deployment.md").is_file()
    assert name+"_private" not in run("docker","network","ls","--format","{{.Name}}",capture=True).splitlines()
    assert {r["Id"] for r in native.owned(second,other)}==other_ids
    assert native.owned_networks(second,other)==other_networks
    assert all((other/p).read_bytes()==v for p,v in other_identity.items())
    native.manager("""
import asyncio,json,sys
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry
p=json.load(sys.stdin)
async def main():
    headers={"Authorization":"Bearer "+Registry().private_profile_token("unattended"),
             "X-Switchboard-Tool-Mode":"direct"}
    async with Client(StreamableHttpTransport("http://mcp:8767/mcp",headers=headers),timeout=30) as client:
        for space,page,expected in (("knowledge","Wiki/Native-Deployment","# Second knowledge sentinel"),
                                    ("reports","News/Native-Deployment","# Second report sentinel")):
            result=await client.call_tool(p["notes_read_page"],{"space":space,"page":page})
            assert not result.is_error
            data=result.structured_content or json.loads(result.content[0].text)
            if set(data)=={"result"}: data=data["result"]
            assert data["content"]==expected
asyncio.run(main())
""",other_public)
    cli(root,"addon","uninstall",second,"--yes")
    assert not native.owned_networks(second,other) and not native.check_registration(second)
    print("PASS Knowledge retained identity, spaces, pages and grants after redeploy; independent second instance survives uninstall",flush=True)


def package(mirror, url, commit):
    run("git", "init", mirror)
    run("git", "-C", mirror, "fetch", "--depth", "1", url, commit)
    run("git", "-C", mirror, "checkout", "-b", "ci", "FETCH_HEAD")
    assert run("git", "-C", mirror, "rev-parse", "HEAD", capture=True) == commit
    run("git", "-C", mirror, "submodule", "update", "--init", "--recursive")
    print("Package commit:", url, commit, flush=True)
    # Real Git checkout against a deterministic local fixture; inventory
    # retains the original HTTPS URL.
    return os.environ | {"GIT_CONFIG_COUNT": "2",
                         "GIT_CONFIG_KEY_0": "url." + mirror.as_uri() + ".insteadOf",
                         "GIT_CONFIG_VALUE_0": url,
                         "GIT_CONFIG_KEY_1": "protocol.file.allow",
                         "GIT_CONFIG_VALUE_1": "always"}


def main():
    acceptance.guard()
    with tempfile.TemporaryDirectory(prefix="sb-native-addons-") as directory:
        base = Path(directory)
        mirror, amazon, wallapop, chollo, telegram, knowledge, root = (base / n for n in ("rss", "amazon", "wallapop", "chollometro", "telegram", "knowledge", "custom-deployment"))
        rss_env = package(mirror, URL, RSS_COMMIT)
        amazon_env = package(amazon, AMAZON_URL, AMAZON_COMMIT)
        wallapop_env = package(wallapop, WALLAPOP_URL, WALLAPOP_COMMIT)
        chollo_env = package(chollo, CHOLLO_URL, CHOLLO_COMMIT)
        telegram_env = package(telegram, TELEGRAM_URL, TELEGRAM_COMMIT)
        knowledge_env = package(knowledge, KNOWLEDGE_URL, KNOWLEDGE_COMMIT)
        # Reuse the package-owned smoke tests before starting Core.
        subprocess.run([sys.executable, mirror / "tests/smoke_deployment.py"],
                       cwd=mirror, check=True, timeout=1200)
        subprocess.run([amazon / "tests/smoke.sh"], cwd=amazon, check=True, timeout=1200)
        subprocess.run([sys.executable, wallapop / "scripts/smoke_deployment.py"],
                       cwd=wallapop, check=True, timeout=1200)
        subprocess.run([sys.executable, chollo / "tests/smoke_deployment.py"],
                       cwd=chollo, check=True, timeout=1200)
        subprocess.run([sys.executable, telegram / "scripts/smoke_deployment.py"],
                       cwd=telegram, check=True, timeout=1200)
        subprocess.run([sys.executable, "-m", "scripts.silverbullet_full_addon_compose_e2e",
                        "--confirm-disposable-test"], cwd=knowledge, check=True, timeout=1800)
        assert not run("docker", "ps", "-aq", capture=True)
        assert not run("docker", "volume", "ls", "-q", capture=True)
        core.select_state_root(str(root))
        try:
            cli(root, "install")
            scenario(root, mirror, rss_env)
            amazon_scenario(root, amazon_env)
            wallapop_scenario(root, wallapop_env)
            chollo_scenario(root, chollo_env)
            telegram_scenario(root, telegram, telegram_env)
            knowledge_scenario(root, knowledge, knowledge_env)
        finally:
            for name in (NAME, AMAZON_NAME, WALLAPOP_NAME, CHOLLO_NAME, TELEGRAM_NAME, KNOWLEDGE_NAME, KNOWLEDGE_SECOND):
                state = root / "addons" / name / "state"
                native.remove_rows(native.owned(name, state))
                native.remove_networks(name,state)
            if core.verify_selected_project():
                core.run("down")
            elif native.NETWORK in run("docker", "network", "ls", "--format", "{{.Name}}", capture=True).splitlines():
                run("docker", "network", "rm", native.NETWORK)
            assert not run("docker", "ps", "-aq", capture=True)
            assert not run("docker", "volume", "ls", "-q", capture=True)


if __name__ == "__main__":
    main()
