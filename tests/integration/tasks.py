#!/usr/bin/env python3
"""Tasks integration and standalone tests on disposable Docker."""
import argparse
import json
import os
import re
import subprocess
from pathlib import Path
import tempfile
import time

CHECKOUT = Path(__file__).resolve().parents[2]


import native_addons as addons
import core_acceptance as acceptance
native, core = addons.native, addons.core
run, cli = addons.run, addons.cli
URL = "https://github.com/onogai/agent-switchboard-tasks.git"
COMMIT = "40972310871a44ee0146c7ecae9fb3e01ac18b77"
NAMES = ("tasksci", "taskscisecond")
SECRETS = ("pgpassword", "mcptoken", "admintoken", "multisteptoken", "coretoken")
TASK_ID = "native-schedule"
TOOLS = {"get_task", "list_jobs", "get_job", "upsert_task", "run_task", "set_task_paused", "list_tasks", "validate_definition", "instructions"}

GATEWAY_CALL = """
import asyncio,json,sys
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from gateway.registry import Registry
p=json.load(sys.stdin)
async def main():
    headers={"Authorization":"Bearer "+Registry().private_profile_token("unattended"),
             "X-Switchboard-Tool-Mode":"direct"}
    async with Client(StreamableHttpTransport("http://mcp:8767/mcp",headers=headers),timeout=30) as client:
        names={tool.name for tool in await client.list_tools()}
        if p.get("denied"):
            assert p["tool"] not in names
            print("null")
            return
        assert p["tool"] in names
        result=await client.call_tool(p["tool"],p["arguments"])
        assert not result.is_error
        data=result.structured_content or json.loads(result.content[0].text)
        if set(data)=={"result"}: data=data["result"]
        print(json.dumps(data))
asyncio.run(main())
"""


def gateway(tool, arguments=None, *, denied=False):
    return json.loads(native.manager(GATEWAY_CALL,
        {"tool":tool,"arguments":arguments or {},"denied":denied},timeout=60))


def register_tools(name):
    records = addons.discovered(name, 15)
    assert all(t["status"]=="review" and not t["grants"] for t in records)
    tools = {t["upstream_name"]:t["public_name"] for t in records}
    assert TOOLS <= set(tools)
    gateway(tools["get_task"], denied=True)
    gateway(tools["search_execution_tools"], denied=True)
    native.manager("""
import json,sys
from gateway.registry import Registry
for tid in json.load(sys.stdin):
    Registry().set_tool(tid,{"review":True,"grants":["unattended"]})
""", [t["id"] for t in records if t["upstream_name"] in TOOLS])
    gateway(tools["search_execution_tools"], denied=True)
    native.manager("""
import json,sys
from gateway.registry import Registry
Registry().set_tool(json.load(sys.stdin),{"review":True,"grants":["unattended"]})
""", next(t["id"] for t in records if t["upstream_name"] == "search_execution_tools"))
    return tools


def services(name, state):
    rows = native.owned(name, state)
    result = {r["Config"]["Labels"]["com.docker.compose.service"]: r for r in rows}
    assert len(rows)==len(result)==3
    assert set(result)=={name,name+"worker","tasksdb"}
    for service, row in result.items():
        expected = {name+"_private"} if service=="tasksdb" else {name+"_private",native.NETWORK}
        assert set(row["NetworkSettings"]["Networks"])==expected
        assert native.container_ready(row)
        assert not row["HostConfig"].get("PortBindings")
        assert row["HostConfig"]["ReadonlyRootfs"] and "ALL" in row["HostConfig"]["CapDrop"]
        assert row["Config"]["User"]==f"{os.getuid()}:{os.getgid()}"
        assert "no-new-privileges:true" in row["HostConfig"]["SecurityOpt"]
        for secret in SECRETS:
            # Never include secret content in a failure message.
            assert (state/"secrets"/secret).read_text().strip() not in json.dumps(row["Config"]["Env"])
    for service in (name, name+"worker"):
        mount = next(m for m in result[service]["Mounts"] if m["Destination"] == "/run/secrets/coretoken")
        assert not mount["RW"]
    assert len(native.owned_networks(name,state))==1
    assert run("docker","exec",result[name+"worker"]["Id"],"cat","/proc/self/attr/current",capture=True)=="codex-security-container (enforce)"
    run("docker","exec",result["tasksdb"]["Id"],"/usr/local/bin/health.sh")
    return result


def claim(name, state, action):
    row=services(name,state)[name]
    run("docker","exec",row["Id"],"node","executor-control.js",action)


def wait_job(tools, job_id=None):
    deadline=time.monotonic()+150
    while time.monotonic()<deadline:
        if job_id is None:
            rows=gateway(tools["list_jobs"],{"task_id":TASK_ID,"limit":10})["jobs"]
            jobs=[r for r in rows if r["state"] in {"completed","failed","cancelled"}]
            if jobs: job_id=jobs[0]["job_id"]
        if job_id is not None:
            job=gateway(tools["get_job"],{"job_id":job_id})["job"]
            if job["state"] in {"completed","failed","cancelled"}:
                assert job["state"]=="completed", "deterministic job failed"
                assert "cached_registry" in json.dumps(job["output"]["result"])
                assert job["output"]["usage"]=={}
                return job
        time.sleep(2)
    raise RuntimeError("Due or manually enqueued Job did not settle")


def scenario(root, env):
    name, second=NAMES
    state=root/"addons"/name/"state"
    other=root/"addons"/second/"state"
    core_ids={k:v["Id"] for k,v in core.verify_selected_project().items()}
    cli(root,"addon","install",URL,"--ref","ci","--name",name,env=env)
    rows=services(name,state)
    identity={n:(state/"secrets"/n).read_bytes() for n in SECRETS}
    assert set(p.name for p in (state/"secrets").iterdir())==set(SECRETS)
    assert identity["coretoken"].decode().strip()==native.read_core_credential()
    initial=json.loads((state.parent/"installation.json").read_text())
    assert initial=={"repository":URL,"ref":"ci","commit":COMMIT}
    assert addons.source(name)["auth_configured"]
    tools=register_tools(name)
    native.manager("""
from gateway.registry import Registry
Registry().set_tool("switchboard/status",{"review":True,"grants":["unattended"]})
""")
    definition={"document":{"dsl":"1.0.3","namespace":"switchboard","name":"native-fixture","version":"1.0.0"},
                "do":[{"status":{"call":"switchboard.mcp","with":{"name":"switchboard_status","arguments":{}}}}]}
    args={"task_id":TASK_ID,"cron":"* * * * *","timezone":"UTC","definition":definition,
          "input":{"marker":"preserved"},"retry_limit":0}
    guidance=gateway(tools["instructions"])
    assert guidance["version"]==2
    exact=gateway(tools["search_execution_tools"],{"name":"switchboard_status"})
    assert exact["status"]=="available" and exact["tool"]["name"]=="switchboard_status"
    assert isinstance(exact["tool"]["inputSchema"],dict)
    assert gateway(tools["search_execution_tools"],{"name":"missing-fixture-tool"})["tool"] is None
    validated=gateway(tools["validate_definition"],{"definition":definition})
    assert validated["valid"] and validated["preflight"]["status"]=="passed", validated
    gateway(tools["upsert_task"],args)
    completed=wait_job(tools)
    completed_id=completed["job_id"]
    paused=gateway(tools["set_task_paused"],{"task_id":TASK_ID,"paused":True})["task"]
    detail=gateway(tools["get_task"],{"task_id":TASK_ID})["task"]
    assert paused["config"]==detail["config"] and detail["paused"]
    compact=next(t for t in gateway(tools["list_tasks"])["tasks"] if t["task_id"]==TASK_ID)
    assert "data" not in compact and "options" not in compact and "config" not in compact
    legacy=next(t for t in gateway(tools["list_tasks"],{"include_definition":True})["tasks"] if t["task_id"]==TASK_ID)
    assert legacy["data"]==detail["data"] and legacy["options"]==detail["options"]
    config=dict(detail["config"],cron="0 0 1 1 *")
    changed=gateway(tools["upsert_task"],config)["task"]
    assert changed["paused"] and changed["config"]==config
    print("PASS agent authoring tools, explicit grant, advisory validation and Task config round trip",flush=True)
    print("PASS actual due schedule and deterministic MCP step through private Core Gateway",flush=True)

    # Real Manager session/PIN/CSRF and authenticated Tasks panel.
    client=acceptance.HTTP()
    client.session(False)
    client.pin({"new_pin":acceptance.PIN1})
    panel="/admin/addon-ui/"+name+"/"
    client.request(panel,401)
    client.request(panel+"api/task/action",401,method="POST",data={"task_id":TASK_ID,"action":"resume"})
    client.login(acceptance.PIN1)
    assert {"instance":name,"title":"Tasks"} in client.request("/admin/api/addon-ui")["panels"]
    for path in ("","app.js","style.css"):
        client.request(panel+path)
    task_path=panel+"api/task?task_id="+TASK_ID
    assert client.request(task_path)["task"]["paused"]
    action={"task_id":TASK_ID,"action":"resume"}
    client.request(panel+"api/task/action",400,method="POST",data=action,csrf=False)
    assert client.request(task_path)["task"]["paused"]
    # Move the schedule away from the test window before exercising resume.
    gateway(tools["upsert_task"],dict(args,cron="0 0 1 1 *"))
    assert not client.request(panel+"api/task/action",method="POST",data=action)["task"]["paused"]
    assert client.request(panel+"api/task/action",method="POST",data=dict(action,action="pause"))["task"]["paused"]
    for path in (task_path,panel+"api/jobs",panel+"api/usage"):
        payload=client.request(path)
        assert identity["admintoken"].decode().strip() not in json.dumps(payload)
    claim(name,state,"pause")
    queued_id=gateway(tools["run_task"],{"task_id":TASK_ID})["job_id"]
    assert gateway(tools["get_job"],{"job_id":queued_id})["job"]["state"]=="created"
    # Disposable retained configuration/session/artifact sentinel, no Codex account.
    sentinels={"stepcodexhome/config.toml":b"# retained native fixture\n",
               "stepcodexhome/sessions/native-fixture.jsonl":b'{"type":"fixture"}\n',
               "stepcodexhome/archived_sessions/native-fixture.jsonl":b'{"type":"archived fixture"}\n',
               "stepcodexhome/auth.json":b'{"fixture_only":true}\n',
               "stepartifacts/native-fixture.txt":b"retained artifact\n"}
    for path,value in sentinels.items():
        (state/path).write_bytes(value)
        (state/path).chmod(0o600)
    cli(root,"addon","stop",name)
    cli(root,"addon","redeploy",name,env=env)
    services(name,state)
    assert json.loads((state.parent/"installation.json").read_text())==initial
    assert all((state/"secrets"/n).read_bytes()==v for n,v in identity.items())
    assert all((state/p).read_bytes()==v for p,v in sentinels.items())
    assert (state/"runtime/multi-step.paused").is_file()
    assert gateway(tools["get_job"],{"job_id":completed_id})["job"]==completed
    assert gateway(tools["get_job"],{"job_id":queued_id})["job"]["state"]=="created"
    task=client.request(task_path)["task"]
    assert task["paused"] and task["data"]["input"]["marker"]=="preserved"
    cli(root,"addon","stop",name)
    cli(root,"addon","start",name)
    assert gateway(tools["get_job"],{"job_id":queued_id})["job"]["state"]=="created"
    claim(name,state,"resume")
    wait_job(tools,queued_id)
    print("PASS Manager PIN/CSRF, retained schedule, history, credentials, config, artifacts and claim gate",flush=True)

    cli(root,"addon","install",URL,"--ref","ci","--name",second,env=env)
    second_rows=services(second,other)
    second_ids={r["Id"] for r in second_rows.values()}
    second_tools=register_tools(second)
    assert gateway(second_tools["get_task"],{"task_id":TASK_ID})["task"] is None
    assert all((other/"secrets"/n).read_bytes()!=identity[n] for n in SECRETS if n!="coretoken")
    assert (other/"secrets/coretoken").read_bytes()==identity["coretoken"]
    assert set(native.owned_networks(name,state)).isdisjoint(native.owned_networks(second,other))
    db_ip=services(name,state)["tasksdb"]["NetworkSettings"]["Networks"][name+"_private"]["IPAddress"]
    assert db_ip
    native.manager("""
import json,sys,socket,httpx
p=json.load(sys.stdin)
for host,token in p["wrong"]:
    assert httpx.post("http://"+host+":8776/mcp",headers={"Authorization":"Bearer "+token},
        json={},timeout=5).status_code==401
# DB service has no alias on the shared network.
try:
    socket.getaddrinfo("tasksdb",5432)
except socket.gaierror:
    pass
else:
    raise AssertionError("Tasks database visible on shared network")
try:
    with socket.create_connection((p["db_ip"],5432),timeout=3):
        raise AssertionError("Tasks database directly reachable from Manager")
except OSError:
    pass
""",{"db_ip":db_ip,"wrong":[[name,(other/"secrets/mcptoken").read_text().strip()],
              [second,identity["mcptoken"].decode().strip()]]})
    run("docker","exec",second_rows[second]["Id"],"node","-e",
        "const net=require('node:net'); const probe=(host)=>new Promise(resolve=>{"
        "const s=net.connect({host,port:5432}); const done=v=>{s.destroy();resolve(v)};"
        "s.setTimeout(3000);s.once('connect',()=>done(true));"
        "s.once('timeout',()=>done(false));s.once('error',()=>done(false))});"
        "(async()=>{if(!await probe('tasksdb')||await probe(process.argv[1]))process.exit(1)})()",
        db_ip)
    print("PASS private DB direct TCP denied from shared Manager and sibling; own DB reachable",flush=True)
    cli(root,"addon","uninstall",name,"--yes")
    archive,=(root/"addons/.archives").glob(name+"-*")
    assert all((archive/"state/secrets"/n).read_bytes()==v for n,v in identity.items())
    assert (archive/"state/postgres/pgdata/PG_VERSION").is_file()
    assert not native.check_registration(name) and not native.owned_networks(name,state)
    assert {r["Id"] for r in services(second,other).values()}==second_ids
    assert gateway(second_tools["get_task"],{"task_id":TASK_ID})["task"] is None
    assert {k:v["Id"] for k,v in core.verify_selected_project().items()}==core_ids
    cli(root,"addon","uninstall",second,"--yes")
    print("PASS second isolated database/credentials, shared-network denial, owned uninstall and archived data",flush=True)


def diagnostics(root):
    """Bounded, redacted logs from only this disposable test's owned containers."""
    for name in NAMES:
        state=root/"addons"/name/"state"
        secrets=[]
        for key in SECRETS:
            path=state/"secrets"/key
            if path.is_file() and not path.is_symlink():
                secrets.append(path.read_text().strip())
        def redact(value):
            for secret in secrets:
                if secret:
                    value=value.replace(secret,"[redacted]")
            return re.sub(r"SCRAM-SHA-256\$[^\s]+","[redacted verifier]",value)
        try:
            rows=native.owned(name,state)
            for row in rows:
                service=row["Config"]["Labels"]["com.docker.compose.service"]
                info=row["State"]
                print("Diagnostics:",name,service,info.get("Status"),"exit",info.get("ExitCode"),
                      "restarts",row.get("RestartCount"),flush=True)
                for probe in info.get("Health",{}).get("Log",[]):
                    print("Health:",probe.get("ExitCode"),redact(probe.get("Output","")),flush=True)
                result=subprocess.run(["docker","logs","--tail","60",row["Id"]],
                    capture_output=True,text=True,timeout=15,check=False)
                print(redact(result.stdout+"\n"+result.stderr),flush=True)
        except (OSError,ValueError,KeyError,subprocess.SubprocessError,native.AddonError) as exc:
            print("Diagnostic collection failed:",type(exc).__name__,flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--standalone',action='store_true',help='Run the pinned package-owned standalone suite')
    args=parser.parse_args()
    acceptance.guard()
    with tempfile.TemporaryDirectory(prefix="sb-native-tasks-") as directory:
        base=Path(directory)
        root=base/"deployment"
        mirror=base/"tasks"
        env=addons.package(mirror,URL,COMMIT)
        if args.standalone:
            # Match the Tasks CI restrictive-checkout regression, on Core's
            # dedicated prepared host. No separate runner or test machinery.
            tracked=subprocess.check_output(["git","-C",str(mirror),"ls-files","-z"])
            for item in tracked.split(b"\x00"):
                if item:
                    path=mirror/os.fsdecode(item)
                    if not path.is_symlink():
                        path.chmod(path.stat().st_mode & 0o700)
            subprocess.run(["bash","tests/standalone.sh","--full"],cwd=mirror,
                env=env | {"TASKS_DISPOSABLE_DOCKER":"1"},check=True,timeout=2700)
            assert not run("docker","ps","-aq",capture=True)
            assert not run("docker","volume","ls","-q",capture=True)
            assert native.NETWORK not in run("docker","network","ls","--format","{{.Name}}",capture=True).splitlines()
            return
        core.select_state_root(str(root))
        try:
            cli(root,"install")
            scenario(root,env)
        except Exception:
            diagnostics(root)
            raise
        finally:
            for name in NAMES:
                state=root/"addons"/name/"state"
                native.remove_rows(native.owned(name,state))
                native.remove_networks(name,state)
            if core.verify_selected_project():
                core.run("down")
            elif native.NETWORK in run("docker","network","ls","--format","{{.Name}}",capture=True).splitlines():
                run("docker","network","rm",native.NETWORK)
            assert not run("docker","ps","-aq",capture=True)
            assert not run("docker","volume","ls","-q",capture=True)


if __name__=="__main__":
    main()
