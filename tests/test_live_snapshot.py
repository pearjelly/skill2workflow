import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tests.support.http import LoopbackServer, authenticated_peer, bearer_file, json_peer

from skill2workflow.live_snapshot import (
    MAX_LIVE_SNAPSHOT_BYTES,
    fetch_live_control_snapshot,
    write_private_snapshot,
)


AUTH_TOKEN = "live-snapshot-test-token-0123456789abcdef"


def _empty_snapshot():
    sections = ("workflows", "runs", "audit_events", "connectors", "version_comparisons")
    return {
        "schema_version": "skill2workflow-control-snapshot-0.1.0",
        "summary": {
            "workflow_count": 0, "run_count": 0, "audit_event_count": 0, "connector_count": 0,
            "status_counts": {}, "run_status_counts": {},
        },
        **{name: [] for name in sections},
        "operator_insights": {},
        "window": {
            "max_items": 100,
            **{name: {"total": 0, "returned": 0, "truncated": False} for name in sections},
        },
    }


class LiveSnapshotClientTests(TestCase):
    def test_private_output_replaces_symlink_without_touching_target(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            victim = root / "victim.json"
            output = root / "snapshot.json"
            victim.write_text("private-victim", encoding="utf-8")
            output.symlink_to(victim)

            write_private_snapshot(output, {"status": "safe"})

            written = json.loads(output.read_text(encoding="utf-8"))
            victim_value = victim.read_text(encoding="utf-8")
            output_mode = output.stat().st_mode & 0o777
            output_is_symlink = output.is_symlink()

        self.assertEqual(written, {"status": "safe"})
        self.assertEqual(victim_value, "private-victim")
        self.assertFalse(output_is_symlink)
        self.assertEqual(output_mode, 0o600)

    def test_private_output_failure_preserves_existing_file_and_cleans_temp(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "snapshot.json"
            output.write_text("previous", encoding="utf-8")

            for target in ("json.dump", "os.fsync", "os.replace"):
                with self.subTest(call=target):
                    with patch("skill2workflow.live_snapshot." + target, side_effect=OSError("disk")):
                        with self.assertRaisesRegex(OSError, "^disk$"):
                            write_private_snapshot(output, {"status": "new"})
                    self.assertEqual(output.read_text(encoding="utf-8"), "previous")
                    self.assertEqual(list(root.iterdir()), [output])

    def test_fetch_uses_protected_token_and_accepts_fixed_snapshot_contract(self):
        payload = _empty_snapshot()
        observed = {}
        with authenticated_peer(json_peer("GET", payload, observed=observed), AUTH_TOKEN) as (url, token):
            snapshot = fetch_live_control_snapshot(url, token)

        self.assertEqual(snapshot, payload)
        self.assertEqual(observed["path"], "/api/v1/control-snapshot")
        self.assertEqual(observed["authorization"], f"Bearer {AUTH_TOKEN}")

    def test_fetch_rejects_insecure_remote_or_ambiguous_base_urls(self):
        with bearer_file(AUTH_TOKEN) as token_file:
            invalid_urls = (
                "http://example.com",
                "ftp://127.0.0.1:8080",
                "http://127.0.0.1:8080/path",
                "http://127.0.0.1:8080?query=private",
                "https://user:password@example.com",
            )
            for url in invalid_urls:
                with self.subTest(url=url):
                    with self.assertRaisesRegex(ValueError, "service URL"):
                        fetch_live_control_snapshot(url, token_file)

    def test_fetch_rejects_oversized_or_wrong_schema_response_without_echo(self):
        wrong_schema = json.dumps({"schema_version": "private-wrong-schema"}).encode()
        for body, headers in (
            (b"x" * (MAX_LIVE_SNAPSHOT_BYTES + 1), {"Cache-Control": None}),
            (wrong_schema, {"Cache-Control": None}),
            (wrong_schema, {}),
        ):
            with self.subTest(size=len(body), headers=headers):
                handler = json_peer("GET", body, headers=headers)
                with authenticated_peer(handler, AUTH_TOKEN) as (url, token):
                    with self.assertRaisesRegex(ValueError, "live control snapshot unavailable") as caught:
                        fetch_live_control_snapshot(url, token)
                self.assertNotIn("private", str(caught.exception))

    def test_fetch_rejects_semantically_inconsistent_window(self):
        payload = _empty_snapshot()
        payload["summary"].update(workflow_count=1, status_counts={"published": 1})
        payload["window"]["workflows"].update(total=1, returned=1)
        with authenticated_peer(json_peer("GET", payload), AUTH_TOKEN) as (url, token):
            with self.assertRaisesRegex(ValueError, "live control snapshot unavailable"):
                fetch_live_control_snapshot(url, token)

    def test_fetch_refuses_redirect_without_contacting_the_target(self):
        contacted = []
        with LoopbackServer(json_peer("GET", _empty_snapshot(), observed=contacted)) as target:
            handler = json_peer("GET", b"", status=302, headers={"Location": target.url("/capture")})
            with authenticated_peer(handler, AUTH_TOKEN) as (url, token):
                with self.assertRaisesRegex(ValueError, "live control snapshot unavailable"):
                    fetch_live_control_snapshot(url, token)
            self.assertEqual(contacted, [])
