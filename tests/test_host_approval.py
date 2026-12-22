"""Real Manager HTTP approval boundaries and immutable trusted plans."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from gateway.registry import Registry
from gateway.host_management import HostManagement
from gateway.host_operations import OperationStore
from infrastructure_admin import auth
from infrastructure_admin.app import AdminConfig, create_app


RECIPE = {"repository": "https://github.com/example/server.git", "commit": "a"*40,
          "recipe": "node-npm-unlocked", "transport": "stdio", "command": ["node", "index.js"]}


class HostApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.config = AdminConfig(gateway_db_path=root/"gateway.sqlite3", admin_db_path=root/"admin.sqlite3",
                                  session_secret="s"*40, pin_pepper="p"*40, static_dir=root,
                                  secure_cookie=False)
        auth.initialize(self.config.admin_db_path)
        registry = Registry.provision(self.config.gateway_db_path, private_unattended=False)
        self.store = OperationStore.for_registry(registry)
        self.store.provision()
        self.store.set_runtime_intent(True)
        self.app = create_app(self.config)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def csrf(self):
        return {"x-csrf-token": (await self.client.get("/admin/api/session")).json()["csrf_token"]}

    async def login(self):
        result = await self.client.post("/admin/api/login", json={"pin": "123456"}, headers=await self.csrf())
        self.assertEqual(result.status_code, 200, result.text)
        return {"x-csrf-token": result.json()["csrf_token"]}

    async def create(self, headers):
        result = await self.client.put("/admin/api/host/recipes/example", json=RECIPE, headers=headers)
        self.assertEqual(result.status_code, 200, result.text)
        result = await self.client.post("/admin/api/host/operations",
                                        json={"action": "install", "target": "target", "recipe_id": "example"},
                                        headers=headers)
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    async def decision(self, op, headers, **overrides):
        return await self.client.post("/admin/api/host/operations/"+op["id"]+"/decision",
                                      json={"digest": op["digest"], "approve": True, **overrides},
                                      headers=headers)

    async def test_cli_recipe_visible_in_manager_and_create_only_does_not_replace(self):
        import io
        from gateway import host_cli
        registry = self.app.state.registry
        decorated = {**RECIPE, "display_name": "Example", "icon": "finance"}
        with patch.object(host_cli, "Registry", return_value=registry), patch("sys.stdin", io.StringIO(json.dumps(decorated))), patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(0, host_cli.main(["recipe-put", "example"]))
        response = await self.client.get("/admin/api/host/recipes")
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual("Example", response.json()["recipes"]["example"]["display_name"])
        response = await self.client.put("/admin/api/host/recipes/example?create_only=1",
                                         json={**RECIPE, "display_name": "Replacement"}, headers=await self.csrf())
        self.assertEqual(400, response.status_code, response.text)
        response = await self.client.get("/admin/api/host/recipes")
        self.assertEqual("Example", response.json()["recipes"]["example"]["display_name"])

    async def test_recipe_identity_is_separate_from_registry_target(self):
        self.app.state.registry.set_source("youtube", url="https://example.test/mcp")
        headers = await self.csrf()
        result = await self.client.put("/admin/api/host/recipes/youtube", json=RECIPE, headers=headers)
        self.assertEqual(200, result.status_code, result.text)
        existing = await self.client.post("/admin/api/host/operations",
                                          json={"action": "install", "target": "youtube", "recipe_id": "youtube"}, headers=headers)
        self.assertEqual(400, existing.status_code, existing.text)
        self.assertIn("existing source", existing.json()["error"])
        created = await self.client.post("/admin/api/host/operations",
                                         json={"action": "install", "target": "youtube2", "recipe_id": "youtube"}, headers=headers)
        self.assertEqual(201, created.status_code, created.text)
        self.assertEqual("youtube", created.json()["snapshot"]["recipe_id"])
        self.assertEqual("youtube2", created.json()["snapshot"]["recipe"]["id"])

    async def test_pin_off_rejected_and_snapshot_immutable(self):
        headers = await self.csrf()
        op = await self.create(headers)
        self.assertEqual(403, (await self.decision(op, headers)).status_code)
        plan = op["snapshot"]["plan"]
        self.assertEqual(plan["working_directory"], "/data/apps/target-"+op["id"])
        self.assertEqual(plan["endpoint"], "http://mcp-host:8100/mcp")
        self.assertEqual(plan["commit"], "a"*40)
        self.assertTrue(plan["warnings"])
        auth.set_pin("123456", self.config.pin_pepper, self.config.admin_db_path)
        headers = await self.login()
        edited = await self.client.put("/admin/api/host/recipes/example",
                                       json={**RECIPE, "commit": "b"*40}, headers=headers)
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(400, (await self.decision(op, {})).status_code)
        self.assertEqual(400, (await self.decision(op, headers, digest="wrong")).status_code)
        self.assertEqual(400, (await self.decision(op, headers, actor="local-operator")).status_code)
        approved = await self.decision(op, headers)
        self.assertEqual(200, approved.status_code, approved.text)
        self.assertEqual(approved.json()["snapshot"], op["snapshot"])
        self.assertEqual(400, (await self.decision(op, headers)).status_code)

    async def test_pin_rotation_between_guard_and_decision(self):
        auth.set_pin("123456", self.config.pin_pepper, self.config.admin_db_path)
        headers = await self.login()
        op = await self.create(headers)
        actual = auth.with_current_pin_session
        def rotated(path, version, decide):
            auth.set_pin("654321", self.config.pin_pepper, path)
            return actual(path, version, decide)
        with patch.object(auth, "with_current_pin_session", side_effect=rotated):
            self.assertEqual(409, (await self.decision(op, headers)).status_code)
        self.assertEqual("pending", self.store.get_operation(op["id"])["status"])
        self.assertEqual(401, (await self.decision(op, headers)).status_code)

    async def test_retained_running_observation_is_not_backend_reachability(self):
        path = self.config.gateway_db_path.with_name("host-physical.json")
        path.write_text(json.dumps({"desired_running": True, "observed": "running",
                                    "boot_id": "previous-boot", "observed_at": 1}))
        path.chmod(0o600)
        with patch("gateway.host_management.HostBackend.status", side_effect=OSError("unreachable")):
            response = await self.client.get("/admin/api/host/runtime")
        self.assertEqual(200, response.status_code)
        status = response.json()
        self.assertTrue(status["physical_execution_permitted"])
        self.assertEqual("running", status["physical"]["observed"])
        self.assertFalse(status["observed"]["reachable"])
        self.assertEqual("unavailable", status["observed"]["phase"])

    async def test_lifecycle_and_unreachable_status(self):
        headers = await self.csrf()
        with patch("gateway.host_management.HostBackend.status", side_effect=OSError("unreachable")):
            status = await self.client.get("/admin/api/host/runtime")
        self.assertEqual(200, status.status_code)
        self.assertEqual("unavailable", status.json()["observed"]["phase"])
        self.assertFalse(status.json()["observed"]["reachable"])
        self.assertTrue(status.json()["activation_requested"])
        self.assertEqual(400, (await self.client.post("/admin/api/host/lifecycle",
                                                     json={"action": "disable"})).status_code)
        queued = await self.client.post("/admin/api/host/lifecycle", json={"action": "disable"}, headers=headers)
        self.assertEqual(202, queued.status_code, queued.text)
        self.assertEqual("queued", queued.json()["status"])
        self.assertTrue(self.store.runtime_activation_requested())
        self.assertEqual(queued.json()["id"], self.store.claim_lifecycle()["id"])

    async def test_invalid_recipe_returns_400(self):
        headers = await self.csrf()
        for recipe in ({**RECIPE, "recipe": []}, {**RECIPE, "env": {"CUSTOM": "${UNKNOWN}"}}):
            response = await self.client.put("/admin/api/host/recipes/example", json=recipe, headers=headers)
            self.assertEqual(400, response.status_code, response.text)

    async def test_local_human_same_request_and_reject(self):
        op = await self.create(await self.csrf())
        service = HostManagement(self.app.state.registry)
        result = service.decide_human(op["id"], op["digest"], approve=False, actor="local-operator")
        self.assertEqual("rejected", result["status"])
        self.assertIsNone(self.store.claim_approved_request())
