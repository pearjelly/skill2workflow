import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from fastapi.testclient import TestClient

from skill2workflow.api.app import create_app
from skill2workflow.service import RuntimeService
from tests.test_service import AUTH_TOKEN, _approval_workflow, _service_config


class WorkspaceAccessTests(TestCase):
    def setup_access(self, root):
        config = _service_config(root)
        access = root / "access.json"
        other = root / "work-b"
        creds = root / "credentials-b"
        other.mkdir(mode=0o700)
        creds.mkdir(mode=0o700)
        keys = []
        for role, tenant in (("viewer", "default"), ("operator", "b"), ("approver", "b")):
            path = root / (role + ".token")
            path.write_text(role * 16)
            path.chmod(0o600)
            keys.append(dict(role=role, tenant_id=tenant, actor_id=role, token_file=str(path)))
        access.write_text(json.dumps({"keys": keys, "workspaces": {
            "b": {"state_dir": str(other), "credential_dir": str(creds)}}}))
        access.chmod(0o600)
        return replace(config, access_file=access)

    def test_workspace_http_and_scheduler_share_control_stores_and_one_listener(self):
        from collections import Counter
        from unittest.mock import patch
        from skill2workflow import service
        from skill2workflow.control_plane import LocalControlPlane
        from tests.support.runtime import serving

        constructed = []
        initialize = LocalControlPlane.__init__

        def record(plane, directory, *args, **kwargs):
            initialize(plane, directory, *args, **kwargs)
            constructed.append(plane.state_dir)

        with TemporaryDirectory() as tmp, patch.object(LocalControlPlane, "__init__", record):
            root = Path(tmp)
            config = self.setup_access(root)
            with (patch.object(service, "_RuntimeListener", wraps=service._RuntimeListener) as listener,
                  patch.object(service, "read_service_bearer_token", wraps=service.read_service_bearer_token) as read,
                  serving(config)):
                self.assertEqual(Counter(constructed), Counter([config.state_dir, root / "work-b"]))
                self.assertEqual(listener.call_count, 1)
                self.assertEqual(Counter(call.args[0] for call in read.call_args_list), Counter([
                    config.auth_token_file, root / "viewer.token", root / "operator.token", root / "approver.token",
                ]))

    def test_each_registered_write_has_the_expected_workspace_roles(self):
        from skill2workflow.api.auth import Grant, permitted
        from skill2workflow.service_routes import ENDPOINTS, url_for
        public = {"workflow_preflight", "workflow_release_preflight", "workflow_release_target_review",
                  "graph_export", "graph_import", "workflow_validation", "draft_input_preflight", "skill_compile"}
        allowed = {"viewer": public, "approver": public | {"run_resume", "submit_resume"},
                   "operator": public | {"run_cancel", "workflow_trigger", "submit_trigger", "submit_signal",
                                         "submit_checkpoint", "recurring_schedule_enable", "recurring_schedule_disable"}}
        for role, writes in allowed.items():
            grant = Grant(role=role, tenant_id="default", actor_id="participant")
            for operation, route in ENDPOINTS.items():
                path = url_for(operation, **dict.fromkeys(route.fields, "sample"))
                with self.subTest(role=role, operation=operation):
                    self.assertEqual(permitted(grant, route.method, path), route.method == "GET" or operation in writes)
            self.assertFalse(permitted(grant, "POST", "/api/v1/workflow-preflights/workflow/version/unregistered"))

    def test_workspace_role_checks_template_before_binding_path_arguments(self):
        from contextlib import closing
        from http.client import HTTPConnection
        from tests.support.runtime import serving
        with TemporaryDirectory() as tmp, serving(self.setup_access(Path(tmp))) as runtime:
            for method, path, role, status, body in (
                ("POST", "/runs/ordinary/cancel", "operator", 404,
                 b'{\n  "error": "webhook path must be /webhooks/<workflow_id>/<version>"\n}'),
                ("POST", "/runs/ordinary/cancel", "viewer", 403, b'{"error":"permission denied"}'),
                ("POST", "/api/v1/trigger-receipts/wf%2Fname/v1", "admin", 404,
                 b'{\n  "error": "trigger receipt not found"\n}'),
                ("GET", "/api/v1/trigger-receipts/wf/v1", "viewer", 405,
                 b'{\n  "error": "trigger receipt lookup requires POST"\n}'),
                ("POST", "/api/v1/recurring-schedule-dispatches/absent/run", "admin", 405,
                 b'{\n  "error": "recurring dispatch run lookup requires GET"\n}'),
            ):
                with self.subTest(method=method, path=path, role=role), closing(
                    HTTPConnection(*runtime.server_address, timeout=3)
                ) as conn:
                    token = AUTH_TOKEN if role == "admin" else role * 16
                    conn.request(method, path, headers={"Authorization": "Bearer " + token})
                    reply = conn.getresponse()
                    self.assertEqual((reply.status, reply.read()), (status, body))
                    if status == 405:
                        self.assertEqual(reply.headers["Allow"], "POST" if method == "GET" else "GET")

    def test_drain_and_authentication_audit_share_write_labels_and_preserve_read_exceptions(self):
        from skill2workflow.service_routes import ENDPOINTS
        writes = {"workflow_trigger", "run_cancel", "run_resume", "run_signal", "run_checkpoint",
                  "workflow_release", "workflow_promotion", "workflow_deprecation", "recurring_schedule_action",
                  "recurring_schedule_create", "recurring_schedule_update", "recurring_schedule_patch",
                  "recurring_schedule_delete", "recurring_schedule_dispatch_review"}
        audited = writes | {"run_detail", "run_list", "run_page"}
        with TemporaryDirectory() as tmp:
            runtime = RuntimeService(_service_config(Path(tmp)))
            try:
                runtime.begin_shutdown()
                for route in ENDPOINTS.values():
                    with self.subTest(operation=route.operation):
                        self.assertEqual(runtime.rejects_during_drain(route.method, route.name),
                                         route.method != "GET" and route.name in writes)
                        runtime.control_plane.record_ingress_authentication(False, route.method, route.name, "invalid")
                events = runtime.control_plane.list_audit_events(event_type="ingress_authentication_denied")
                self.assertEqual([row["route"] for row in events],
                                 [route.name if route.name in audited else "unknown" for route in ENDPOINTS.values()])
            finally:
                runtime._abort_startup()

    def test_role_workspace_and_actor_are_bound_to_authorization(self):
        with TemporaryDirectory() as tmp:
            runtime = RuntimeService(self.setup_access(Path(tmp)))
            self.addCleanup(runtime._server.server_close)
            runtime.control_plane.publish_workflow(_approval_workflow())
            path = "/api/v1/workflow-definitions/workflow_service_approval/0.1.0"
            with TestClient(create_app(runtime)) as client:
                def headers(role):
                    return {"Authorization": "Bearer " + (AUTH_TOKEN if role == "admin" else role * 16)}
                self.assertEqual(client.get(path, headers=headers("viewer")).status_code, 200)
                self.assertEqual(client.get(path, headers={**headers("operator"), "X-Tenant-ID": "default"}).status_code, 404)
                for role in ("viewer", "operator", "approver"):
                    self.assertEqual(client.post("/api/v1/workflow-releases", json={}, headers=headers(role)).status_code, 403)
                self.assertEqual(client.post("/api/v1/runs/run_x/resume", json={}, headers=headers("operator")).status_code, 403)
                for role, denied in (("admin", 1), ("operator", 2)):
                    metrics = client.get("/metrics", headers=headers(role)).text
                    self.assertIn(f'skill2workflow_http_requests_total{{route="workflow_release",status_class="4xx"}} {denied}\n',
                                  metrics)
                self.assertEqual(client.get(path, headers=headers("admin")).status_code, 200)
                self.assertEqual(client.get(path, headers={"Authorization": "Bearer nope"}).status_code, 401)
                key = Path(tmp) / "viewer.token"
                key.write_text("replacement" * 6)
                self.assertEqual(client.get(path, headers=headers("viewer")).status_code, 401)

    def test_signed_oidc_subject_uses_operator_policy_and_pinned_issuer(self):
        try:
            import jwt
            from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
        except ImportError:
            self.skipTest("install the oidc extra")
        import time
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = self.setup_access(root)
            signing = generate_private_key(public_exponent=65537, key_size=2048)
            jwk = jwt.algorithms.RSAAlgorithm.to_jwk(signing.public_key(), as_dict=True)
            keyset = root / "jwks.json"
            keyset.write_text(json.dumps({"keys": [{**jwk, "kid": "current", "alg": "RS256"}]}))
            keyset.chmod(0o600)
            access = json.loads(config.access_file.read_bytes())
            issuer = "https://issuer.example.test"
            access["oidc"] = {"issuer": issuer, "audience": "workflow", "jwks_file": str(keyset),
                              "subjects": {"user:123": {"tenant_id": "default", "actor_id": "sam", "role": "viewer"}}}
            config.access_file.write_text(json.dumps(access))
            runtime = RuntimeService(config)
            self.addCleanup(runtime._server.server_close)
            claims = {"iss": issuer, "aud": "workflow", "sub": "user:123", "exp": int(time.time()) + 120}
            with TestClient(create_app(runtime)) as client:
                for overrides, status in (({}, 200), ({"iss": "other"}, 401), ({"exp": 1}, 401),
                                          ({"sub": "unknown"}, 401), ({"aud": "other"}, 401)):
                    token = jwt.encode({**claims, **overrides}, signing, algorithm="RS256", headers={"kid": "current"})
                    with self.subTest(claims=overrides):
                        self.assertEqual(client.get("/api/v1/workflows",
                                                    headers={"Authorization": "Bearer " + token}).status_code, status)
                token = jwt.encode(claims, signing, algorithm="RS256", headers={"kid": "current"})
                keyset.write_text("[]")
                unavailable = client.get("/api/v1/workflows", headers={"Authorization": "Bearer " + token})
                self.assertEqual(unavailable.status_code, 503)
                self.assertNotIn(str(keyset), unavailable.text)
