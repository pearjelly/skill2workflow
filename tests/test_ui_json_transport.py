import json
import math
from pathlib import Path
from unittest import TestCase

from tests.support.http import json_peer, workspace_gateway, workspace_request


ROOT = Path(__file__).resolve().parents[1]


class UiJsonTransportTests(TestCase):
    def test_live_proxy_preserves_integer_precision_and_float_types(self):
        observed = []
        peer = json_peer('POST', {'error': 'synthetic unavailable'}, status=503, observed=observed, fields=('body',))
        with workspace_gateway(peer, once=False) as port:
            numbers = '{"large":9007199254740993,"decimal":1.0,"negative_zero":-0.0,"__proto__":{"literal":true}}'
            workflow = json.loads((ROOT / 'examples/workflows/approval-flow.workflow.json').read_text(encoding='utf-8'))
            workflow['nodes'][0].setdefault('metadata', {})['transport'] = 'NUMERIC_INPUT_CANARY'
            workflow_json = json.dumps(workflow).replace('"NUMERIC_INPUT_CANARY"', numbers)
            requests = [
                ('workflow-preflights/workflow_approval_flow/0.1.0', '{"input":' + numbers + '}', 'input'),
                ('triggers/workflow_approval_flow/0.1.0?wait_ms=3000', '{"idempotency_key":"live-ui-012345678901234567890123456789012345","input":' + numbers + '}', 'input'),
                ('workflow-release-preflights', '{"workflow":' + workflow_json + '}', 'workflow'),
                ('workflow-release-target-reviews', '{"workflow":' + workflow_json + '}', 'workflow'),
                ('workflow-releases', '{"workflow":' + workflow_json + '}', 'workflow'),
            ]
            for route, raw, field in requests:
                with self.subTest(route=route):
                    before = len(observed)
                    status, _, _ = workspace_request(port, 'POST', f'/api/v1/{route}', body=raw.encode(),
                                                     headers={'Content-Type': 'application/json'})
                    self.assertEqual(status, 503)
                    self.assertEqual(len(observed), before + 1)
                    value = observed[-1]['body'][field]
                    if field == 'workflow':
                        value = value['nodes'][0]['metadata']['transport']
                    self.assertEqual(value['large'], 9007199254740993)
                    self.assertIs(type(value['large']), int)
                    self.assertIs(type(value['decimal']), float)
                    self.assertEqual(value['decimal'], 1.0)
                    self.assertEqual(math.copysign(1, value['negative_zero']), -1)
                    self.assertEqual(value['__proto__'], {'literal': True})
