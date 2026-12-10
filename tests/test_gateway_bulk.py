"""Bulk contract approval and profile grants: preview, atomicity and API security."""

import json
import tempfile
import unittest
from pathlib import Path

import httpx

from gateway.registry import Registry, RegistryConflict, RegistryError
from gateway.source_policy import effects
from infrastructure_admin.app import AdminConfig, create_app
from infrastructure_admin.auth import initialize, set_pin


def descriptor(name):
    return {
        "name": name, "description": "School read tool",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False,
                        "openWorldHint": False},
    }


class BulkRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = Registry.provision(Path(self.temp.name) / "gateway.sqlite3", private_unattended=False)
        self.registry.set_source("school", url="http://school/mcp")
        self.registry._store_discovery({"id": "school", "bootstrap": 0},
                                       [descriptor(f"task_{i:03d}") for i in range(130)])

    def ids(self, count=130):
        return [f"school/task_{i:03d}" for i in range(count)]

    def current(self):
        return {t["id"]: t for t in self.registry.tools() if t["source_id"] == "school"}

    def test_preview_does_not_modify_and_bulk_approve_assign_is_atomic(self):
        selected = self.ids()
        preview = self.registry.bulk_tools(selected, "approve_assign", ["interactive", "unattended"])
        self.assertEqual(130, preview["counts"]["requested"])
        self.assertEqual(130, preview["counts"]["will_approve"])
        self.assertEqual(260, preview["counts"]["will_assign"])
        self.assertFalse(preview["applied"])
        self.assertEqual({"review"}, {t["status"] for t in self.current().values()})
        self.assertEqual({()}, {tuple(t["grants"]) for t in self.current().values()})
        result = self.registry.bulk_tools(
            selected, "approve_assign", ["interactive", "unattended"],
            expected_snapshot=preview["snapshot"], confirm=True, actor="bulk-test")
        self.assertTrue(result["applied"])
        self.assertEqual({"active"}, {t["status"] for t in self.current().values()})
        self.assertEqual({("interactive", "unattended")},
                         {tuple(t["grants"]) for t in self.current().values()})
        events = [e for e in self.registry.audit(200) if e["action"] == "tools_bulk"]
        self.assertEqual(1, len(events))
        self.assertEqual("bulk-test", events[0]["actor"])
        self.assertEqual(130, len(json.loads(events[0]["after_json"])["changes"]))
        unchanged = self.registry.bulk_tools(selected, "approve_assign",
                                             ["interactive", "unattended"])
        self.assertEqual(130, unchanged["counts"]["unchanged"])
        self.assertEqual(0, unchanged["counts"]["will_change"])

    def test_assign_and_revoke_preserve_other_grants_without_approval(self):
        r = self.registry
        r.set_tool(self.ids(1)[0], {"grants": ["unattended"]})
        preview = r.bulk_tools(self.ids(2), "assign", ["interactive"])
        self.assertEqual(2, preview["counts"]["will_assign"])
        r.bulk_tools(self.ids(2), "assign", ["interactive"],
                     expected_snapshot=preview["snapshot"], confirm=True)
        tools = self.current()
        self.assertEqual(["interactive", "unattended"], tools[self.ids(1)[0]]["grants"])
        self.assertEqual(["interactive"], tools[self.ids(2)[1]]["grants"])
        self.assertEqual("review", tools[self.ids(1)[0]]["status"])
        remove = r.bulk_tools(self.ids(2), "revoke", ["interactive"])
        self.assertEqual(2, remove["counts"]["will_revoke"])
        r.bulk_tools(self.ids(2), "revoke", ["interactive"],
                     expected_snapshot=remove["snapshot"], confirm=True)
        tools = self.current()
        self.assertEqual(["unattended"], tools[self.ids(1)[0]]["grants"])
        self.assertEqual([], tools[self.ids(2)[1]]["grants"])

    def test_single_review_preview_returns_snapshot_bound_tool_metadata(self):
        r = self.registry
        ids = self.ids(1)
        preview = r.bulk_tools(ids, "approve_assign", ["interactive"], include_review_tool=True)
        view = preview["review_tool"]
        self.assertEqual(self.current()[ids[0]]["observed"], view["observed"])
        self.assertEqual([], view["grants"])
        self.assertEqual("review", view["status"])
        self.assertNotIn("review_tool", r.bulk_tools(ids, "approve", []))
        r.set_tool(ids[0], {"description": "Updated description"})
        with self.assertRaises(RegistryConflict):
            r.bulk_tools(ids, "approve_assign", ["interactive"],
                         expected_snapshot=preview["snapshot"], confirm=True)
        refreshed = r.bulk_tools(ids, "approve_assign", ["interactive"], include_review_tool=True)
        self.assertEqual("Updated description", refreshed["review_tool"]["description"])
        self.assertNotEqual(preview["snapshot"], refreshed["snapshot"])
        applied = r.bulk_tools(ids, "approve_assign", ["interactive"],
                              expected_snapshot=refreshed["snapshot"], confirm=True)
        self.assertTrue(applied["applied"])
        self.assertEqual("active", self.current()[ids[0]]["status"])
        self.assertEqual(["interactive"], self.current()[ids[0]]["grants"])

    def test_stale_preview_prevents_all_writes(self):
        r = self.registry
        preview = r.bulk_tools(self.ids(3), "approve_assign", ["interactive"])
        r.set_tool(self.ids(3)[1], {"grants": ["unattended"]})
        with self.assertRaises(RegistryConflict):
            r.bulk_tools(self.ids(3), "approve_assign", ["interactive"],
                         expected_snapshot=preview["snapshot"], confirm=True)
        self.assertEqual({"review"}, {self.current()[i]["status"] for i in self.ids(3)})
        self.assertEqual([], self.current()[self.ids(3)[0]]["grants"])

    def test_ineligible_approval_blocks_whole_batch_including_grants(self):
        r = self.registry
        r.set_source("school", enabled=False)
        preview = r.bulk_tools(self.ids(2), "approve_assign", ["unattended"])
        self.assertEqual(2, preview["counts"]["blocked"])
        with self.assertRaises(RegistryError):
            r.bulk_tools(self.ids(2), "approve_assign", ["unattended"],
                         expected_snapshot=preview["snapshot"], confirm=True)
        self.assertEqual([], self.current()[self.ids(2)[0]]["grants"])
        self.assertFalse(any(e["action"] == "tools_bulk" for e in r.audit(200)))

    def test_incompatible_contract_blocks_all_approval(self):
        r = self.registry
        mismatch = descriptor("task_001")
        mismatch["inputSchema"] = {"type": "object", "properties": {
            "required_arg": {"type": "string"}}, "required": ["required_arg"]}
        r._store_discovery({"id": "school", "bootstrap": 0},
                           [descriptor("task_000"), mismatch])
        preview = r.bulk_tools(self.ids(2), "approve", [])
        self.assertEqual(1, preview["counts"]["blocked"])
        self.assertEqual(self.ids(2)[1], preview["blocked"][0]["id"])
        with self.assertRaises(RegistryError):
            r.bulk_tools(self.ids(2), "approve", [],
                         expected_snapshot=preview["snapshot"], confirm=True)
        self.assertEqual("review", self.current()[self.ids(2)[0]]["status"])

    def test_adopt_observed_contract_requires_explicit_opt_in_and_preserves_customizations(self):
        r = self.registry
        tool_id = self.ids(1)[0]
        original = descriptor("task_000")
        r.set_tool(tool_id, {"title": "Custom teacher title", "description": "My description",
                             "effects": "My effect", "aliases": ["teacher_task"],
                             "grants": ["unattended"]})
        drift = descriptor("task_000")
        drift["inputSchema"]["properties"] = {"new_required": {"type": "string"}}
        drift["inputSchema"]["required"] = ["new_required"]
        drift["outputSchema"] = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
        drift["annotations"] = {"readOnlyHint": False, "destructiveHint": True,
                                "openWorldHint": True}
        r._store_discovery({"id": "school", "bootstrap": 0}, [drift])
        blocked = r.bulk_tools([tool_id], "approve", [])
        self.assertEqual(1, blocked["counts"]["blocked"])
        self.assertEqual("review", self.current()[tool_id]["status"])
        preview = r.bulk_tools([tool_id], "approve", [], adopt_observed=True)
        self.assertEqual(0, preview["counts"]["blocked"])
        self.assertEqual(1, preview["counts"]["will_adopt"])
        self.assertEqual({"inputSchema", "outputSchema", "annotations"},
                         set(preview["changes"][0]["contract_fields"]))
        self.assertEqual(original["inputSchema"], self.current()[tool_id]["input_schema"])
        r.bulk_tools([tool_id], "approve", [], adopt_observed=True,
                     expected_snapshot=preview["snapshot"], confirm=True)
        updated = self.current()[tool_id]
        self.assertEqual("active", updated["status"])
        self.assertEqual(drift["inputSchema"], updated["input_schema"])
        self.assertEqual(drift["outputSchema"], updated["output_schema"])
        self.assertEqual(drift["annotations"], updated["annotations"])
        self.assertEqual(["unattended"], updated["grants"])
        self.assertEqual("Custom teacher title", updated["title"])
        self.assertEqual("My description", updated["description"])
        self.assertEqual("My effect", updated["effects"])
        self.assertEqual(["teacher_task"], updated["aliases"])
        record = next(event for event in r.audit(200) if event["action"] == "tools_bulk")
        self.assertIn("inputSchema", record["after_json"])
        self.assertNotIn("new_required", record["after_json"])

    def test_annotation_replacement_refreshes_only_generated_effects(self):
        r = self.registry
        generated, custom = self.ids(2)
        original = descriptor("task_000")["annotations"]
        changed = {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}
        for tool_id in (generated, custom):
            r.set_tool(tool_id, {"review": True})
        r.set_tool(custom, {"effects": "Operator description"})
        drift = [descriptor("task_000"), descriptor("task_001")]
        for item in drift:
            item["annotations"] = changed
        r._store_discovery({"id": "school"}, drift)
        preview = r.bulk_tools([generated, custom], "approve", [], adopt_observed=True)
        r.bulk_tools([generated, custom], "approve", [], adopt_observed=True,
                     expected_snapshot=preview["snapshot"], confirm=True)
        rows = self.current()
        self.assertEqual(effects(changed), rows[generated]["effects"])
        self.assertEqual(effects(changed), rows[generated]["effective_effects"])
        self.assertEqual("Operator description", rows[custom]["effects"])
        # Direct edits use the same rule unless effects are explicitly supplied.
        self.assertEqual(effects(original),
                         r.set_tool(generated, {"annotations": original})["effects"])
        self.assertEqual("Operator description",
                         r.set_tool(custom, {"annotations": original})["effects"])
        self.assertEqual("Explicit replacement",
                         r.set_tool(generated, {"annotations": changed,
                                                "effects": "Explicit replacement"})["effects"])

    def test_active_adoption_preserves_grants_and_rejects_stale_preview(self):
        r = self.registry
        tool_id = self.ids(1)[0]
        source = {"id": "school", "bootstrap": 0}
        original = descriptor("task_000")
        original["inputSchema"]["properties"]["hidden"] = {"type": "string"}
        r._store_discovery(source, [original])
        r.set_tool(tool_id, {"input_schema": descriptor("task_000")["inputSchema"],
                             "review": True, "grants": ["unattended"],
                             "description_override": "Local description", "pinned": True})
        preview = r.bulk_tools([tool_id], "approve", [], adopt_observed=True)
        self.assertEqual(1, preview["counts"]["will_adopt"])
        self.assertEqual(0, preview["counts"]["will_approve"])
        original["inputSchema"]["properties"]["extra"] = {"type": "boolean"}
        r._store_discovery(source, [original])
        with self.assertRaises(RegistryConflict):
            r.bulk_tools([tool_id], "approve", [], adopt_observed=True,
                         expected_snapshot=preview["snapshot"], confirm=True)
        preview = r.bulk_tools([tool_id], "approve", [], adopt_observed=True)
        r.bulk_tools([tool_id], "approve", [], adopt_observed=True,
                     expected_snapshot=preview["snapshot"], confirm=True)
        updated = self.current()[tool_id]
        self.assertEqual(original["inputSchema"], updated["input_schema"])
        self.assertEqual(["unattended"], updated["grants"])
        self.assertEqual("Local description", updated["description_override"])
        self.assertTrue(updated["pinned"])
        self.assertEqual("active", updated["status"])
        self.assertEqual(0, r.bulk_tools([tool_id], "approve", [],
                                        adopt_observed=True)["counts"]["will_change"])
        variant = r.create_variant(tool_id, public_name="restricted_school",
                                   description="Restricted", input_schema=descriptor("task_000")["inputSchema"],
                                   fixed_args={"hidden": "fixed"})
        self.assertEqual(1, r.bulk_tools([variant["id"]], "approve", [],
                                        adopt_observed=True)["counts"]["blocked"])

    def test_adopt_observed_contract_on_bulk_assign_is_atomic_and_stale_safe(self):
        r = self.registry
        ids = self.ids(3)
        revised = [descriptor(f"task_{i:03d}") for i in range(3)]
        for desc in revised:
            desc["inputSchema"]["minProperties"] = 1
        r._store_discovery({"id": "school", "bootstrap": 0}, revised)
        preview = r.bulk_tools(ids, "approve_assign", ["unattended"], adopt_observed=True)
        self.assertEqual(3, preview["counts"]["will_adopt"])
        self.assertEqual(3, preview["counts"]["will_assign"])
        with self.assertRaises(RegistryConflict):
            r.bulk_tools(ids, "approve_assign", ["unattended"], adopt_observed=False,
                         expected_snapshot=preview["snapshot"], confirm=True)
        self.assertTrue(all(self.current()[i]["status"] == "review" for i in ids))
        r._store_discovery({"id": "school", "bootstrap": 0},
                           [revised[0], revised[1], descriptor("task_002")])
        with self.assertRaises(RegistryConflict):
            r.bulk_tools(ids, "approve_assign", ["unattended"], adopt_observed=True,
                         expected_snapshot=preview["snapshot"], confirm=True)
        self.assertEqual([], self.current()[ids[0]]["grants"])
        refreshed = r.bulk_tools(ids, "approve_assign", ["unattended"], adopt_observed=True)
        r.bulk_tools(ids, "approve_assign", ["unattended"], adopt_observed=True,
                     expected_snapshot=refreshed["snapshot"], confirm=True)
        for tool_id in ids:
            self.assertEqual("active", self.current()[tool_id]["status"])
            self.assertEqual(["unattended"], self.current()[tool_id]["grants"])

    def test_adoption_blocks_missing_or_unavailable_sources_and_variants(self):
        r = self.registry
        tool_id = self.ids(1)[0]
        r.set_source("school", enabled=False)
        preview = r.bulk_tools([tool_id], "approve", [], adopt_observed=True)
        self.assertEqual(1, preview["counts"]["blocked"])
        with self.assertRaises(RegistryError):
            r.bulk_tools([tool_id], "approve", [], adopt_observed=True,
                         expected_snapshot=preview["snapshot"], confirm=True)
        r.set_source("school", enabled=True)
        r._store_discovery({"id": "school", "bootstrap": 0},
                           [descriptor("task_001")])
        self.assertEqual("missing", self.current()[tool_id]["status"])
        self.assertEqual("review", self.current()[tool_id]["approval_status"])
        self.assertEqual(1, r.bulk_tools([tool_id], "approve", [], adopt_observed=True)["counts"]["blocked"])
        with self.assertRaises(RegistryError):
            r.bulk_tools([tool_id], "assign", ["interactive"], adopt_observed=True)
        with self.assertRaises(RegistryError):
            r.bulk_tools([tool_id], "approve", [], adopt_observed="true")

    def test_missing_active_base_and_variant_block_all_approval_paths(self):
        r = self.registry
        tool_id, other = self.ids(2)
        r.set_tool(tool_id, {"review": True, "grants": ["interactive"]})
        variant = r.create_variant(tool_id, public_name="restricted", description="Restricted",
                                   input_schema={"type": "object", "properties": {}}, fixed_args={})
        ids = [tool_id, variant["id"], other]
        before = r.bulk_tools(ids, "approve_assign", ["unattended"])
        r._store_discovery({"id": "school"}, [descriptor("task_001")])
        with self.assertRaises(RegistryConflict):
            r.bulk_tools(ids, "approve_assign", ["unattended"],
                         expected_snapshot=before["snapshot"], confirm=True)
        for missing in ids[:2]:
            with self.assertRaises(RegistryError):
                r.set_tool(missing, {"review": True})
            self.assertEqual("active", self.current()[missing]["approval_status"])
            self.assertEqual("missing", self.current()[missing]["status"])
        for operation, profiles in (("approve", []), ("approve_assign", ["unattended"])):
            preview = r.bulk_tools(ids, operation, profiles)
            self.assertEqual(2, preview["counts"]["blocked"])
            with self.assertRaises(RegistryError):
                r.bulk_tools(ids, operation, profiles,
                             expected_snapshot=preview["snapshot"], confirm=True)
        preview = r.bulk_tools(ids[:2], "assign", ["unattended"])
        r.bulk_tools(ids[:2], "assign", ["unattended"], expected_snapshot=preview["snapshot"], confirm=True)
        r.set_grant(tool_id, "interactive", False)
        with self.assertRaises(RegistryError):
            r.create_variant(tool_id, public_name="new_variant", description="Restricted",
                             input_schema={"type": "object", "properties": {}}, fixed_args={})
        r._store_discovery({"id": "school"}, [descriptor("task_000"), descriptor("task_001")])
        self.assertEqual("active", self.current()[tool_id]["status"])
        self.assertEqual(["unattended"], self.current()[tool_id]["grants"])
        self.assertEqual(["unattended"], self.current()[variant["id"]]["grants"])
        self.assertEqual("review", self.current()[other]["status"])

    def test_bulk_grant_after_drift_never_silently_reapproves_contract(self):
        r = self.registry
        ids = self.ids(2)
        for tool_id in ids:
            r.set_tool(tool_id, {"review": True, "grants": ["interactive"]})

        # Both approved contracts drift in a way that requires review.
        drifted = [descriptor(f"task_{i:03d}") for i in range(2)]
        for tool in drifted:
            tool["inputSchema"]["minProperties"] = 1
        r._store_discovery({"id": "school", "bootstrap": 0}, drifted)
        self.assertEqual(["review", "review"],
                         [self.current()[tool_id]["status"] for tool_id in ids])

        # Bulk assignment changes only the first tool while both need review.
        preview = r.bulk_tools([ids[0]], "assign", ["unattended"])
        r.bulk_tools([ids[0]], "assign", ["unattended"],
                     expected_snapshot=preview["snapshot"], confirm=True)
        self.assertEqual("review", self.current()[ids[0]]["status"])
        self.assertEqual(["interactive", "unattended"], self.current()[ids[0]]["grants"])

        # Returning to the old upstream contract does not reactivate either tool.
        r._store_discovery({"id": "school", "bootstrap": 0},
                           [descriptor(f"task_{i:03d}") for i in range(2)])
        self.assertEqual("review", self.current()[ids[0]]["status"])
        self.assertEqual("review", self.current()[ids[1]]["status"])
        self.assertIsNone(r.public_tool("school_task_000", "unattended"))
        self.assertIsNone(r.public_tool("school_task_001", "interactive"))

    def test_rejects_bad_ids_profiles_and_missing_confirmation(self):
        r = self.registry
        with self.assertRaises(RegistryError):
            r.bulk_tools([], "assign", ["interactive"])
        with self.assertRaises(RegistryError):
            r.bulk_tools([self.ids(1)[0]] * 2, "assign", ["interactive"])
        with self.assertRaises(RegistryError):
            r.bulk_tools(self.ids(1), "assign", [])
        with self.assertRaises(RegistryError):
            r.bulk_tools(self.ids(1), "approve", ["unattended"])
        with self.assertRaises(RegistryError):
            r.bulk_tools(self.ids(1), "assign", ["unknown"])
        with self.assertRaises(RegistryError):
            r.bulk_tools(self.ids(1), ["assign"], ["interactive"])
        with self.assertRaises(RegistryError):
            r.bulk_tools(self.ids(1), "assign", ["interactive"], confirm=True)


class BulkAdminAPITests(unittest.IsolatedAsyncioTestCase):
    async def test_requires_login_csrf_and_preview_confirm(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg = AdminConfig(
                gateway_db_path=root / "gateway.sqlite3",
                                admin_db_path=root / "admin.sqlite3",
                session_secret="s" * 40, pin_pepper="p" * 40,
                static_dir=root, secure_cookie=False,
            )
            initialize(cfg.admin_db_path)
            Registry.provision(cfg.gateway_db_path, private_unattended=False)
            set_pin("123456", cfg.pin_pepper, cfg.admin_db_path)
            app = create_app(cfg)
            # Local/ping was retired with Local MCP. Use an isolated test
            # upstream contract rather than depending on built-in tools.
            app.state.registry.set_source("school", url="http://school.test/mcp")
            app.state.registry._store_discovery(
                {"id": "school", "bootstrap": 0}, [descriptor("task_000")])
            app.state.registry.set_tool("school/task_000", {"grants": ["interactive"]})
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver",
            ) as client:
                payload = {"ids": ["school/task_000"], "operation": "assign",
                           "profiles": ["unattended"]}
                endpoint = "/admin/api/gateway/tools/bulk/"
                self.assertEqual(401, (await client.post(
                    endpoint + "preview", json=payload)).status_code)
                session = (await client.get("/admin/api/session")).json()
                login = await client.post("/admin/api/login",
                                          headers={"x-csrf-token": session["csrf_token"]},
                                          json={"pin": "123456"})
                self.assertEqual(200, login.status_code)
                self.assertEqual(400, (await client.post(
                    endpoint + "preview", json=payload)).status_code)
                headers = {"x-csrf-token": login.json()["csrf_token"]}
                preview = await client.post(endpoint + "preview",
                                            headers=headers, json=payload)
                self.assertEqual(200, preview.status_code, preview.text)
                self.assertFalse(preview.json()["applied"])
                self.assertEqual(1, preview.json()["counts"]["will_assign"])
                before = next(t for t in (await client.get(
                    "/admin/api/gateway/tools")).json()["tools"] if t["id"] == "school/task_000")
                self.assertEqual(["interactive"], before["grants"])
                bad = await client.post(endpoint + "apply", headers=headers,
                                        json={**payload, "snapshot": "0" * 64, "confirm": True})
                self.assertEqual(409, bad.status_code, bad.text)
                applied = await client.post(endpoint + "apply", headers=headers,
                                            json={**payload, "snapshot": preview.json()["snapshot"],
                                                  "confirm": True})
                self.assertEqual(200, applied.status_code, applied.text)
                self.assertEqual(["interactive", "unattended"], next(t for t in
                    (await client.get("/admin/api/gateway/tools")).json()["tools"]
                    if t["id"] == "school/task_000")["grants"])


if __name__ == "__main__":
    unittest.main()
