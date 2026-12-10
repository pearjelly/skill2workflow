import copy
import json
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from skill2workflow.service_client import ServiceActionError, fetch_run_detail
from skill2workflow.cli import main
from skill2workflow.control_plane import LocalControlPlane
from tests.support.runtime import serving_entry
from tests.test_service import AUTH_TOKEN, _approval_workflow, _get_json, _service_config


@contextmanager
def waiting_service(root):
    config = _service_config(root)
    control = LocalControlPlane(config.state_dir, storage="sqlite")
    workflow = _approval_workflow()
    control.publish_workflow(workflow)
    run = control.run_published_workflow(workflow["workflow"]["id"], workflow["workflow"]["version"])
    with serving_entry(config, ready_timeout=5, join_timeout=5) as (runtime, _thread):
        yield "http://127.0.0.1:" + str(runtime.server_address[1]), run["run_id"]


class RunDetailVersionTests(TestCase):
    def test_default_and_explicit_versions_read_the_same_waiting_run(self):
        with TemporaryDirectory() as tmp, waiting_service(Path(tmp)) as (base, run_id):
            token = Path(tmp) / "ingress.token"
            current = fetch_run_detail(base, token, run_id)
            self.assertEqual(current["schema_version"], "skill2workflow-run-detail-0.2.0")
            self.assertEqual(fetch_run_detail(base, token, run_id, detail_version="0.2.0"), current)
            expected = copy.deepcopy(current)
            expected["schema_version"] = "skill2workflow-run-detail-0.1.0"
            for overlay in expected["run"]["node_overlays"].values():
                del overlay["execution"]
            for event in expected["events"]:
                event.pop("execution", None)
                event.pop("branch_index", None)
            self.assertEqual(fetch_run_detail(base, token, run_id, detail_version="0.1.0"), expected)
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["service-show", run_id, "--service-url", base, "--auth-token-file",
                                       str(token), "--detail-version", "0.1.0"]), 0)
            self.assertEqual(json.loads(output.getvalue()), expected)
            self.assertEqual(_get_json(base + "/runs/" + run_id + "?detail_version=0.1.0")[0], 401)
            for query in ("detail_version=", "detail_version=0.3.0", "detail_version=0.1.0&event_page=1",
                          "detail_version=0.1.0&detail_version=0.2.0"):
                with self.subTest(query=query):
                    self.assertEqual(_get_json(base + "/runs/" + run_id + "?" + query, AUTH_TOKEN)[0], 400)
            with patch("skill2workflow.service_client._get_json", return_value=expected):
                self.assertEqual(fetch_run_detail(base, token, run_id), expected)
                with self.assertRaises(ServiceActionError):
                    fetch_run_detail(base, token, run_id, detail_version="0.2.0")
