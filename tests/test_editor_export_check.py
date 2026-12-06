"""Read-only agreement checks for the two downloads from an editor session."""
import copy
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from skill2workflow import cli
from skill2workflow.visualizer import workflow_to_litegraph


ROOT = Path(__file__).resolve().parents[1]


class EditorExportCheckTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.base, self.graph, self.export = [self.root / ('private-' + f) for f in ('base', 'graph', 'export')]
        self.original = json.loads((ROOT / 'examples/workflows/sales-follow-up.workflow.json').read_bytes())
        self.corrected = copy.deepcopy(self.original)
        node = next(n for n in self.corrected['nodes'] if n.get('connector', {}).get('id') == 'http')
        self.node_id = node['id']
        node['connector']['request'].update({'url': 'https://example.invalid/private-correction',
                                        'body': {'private-key': True}})
        self.visual = workflow_to_litegraph(self.corrected)
        self.props = next(n['properties'] for n in self.visual['nodes']
                          if n['properties']['workflow_node_id'] == self.node_id)
        self.save()

    def save(self):
        for path, doc in ((self.base, self.original), (self.graph, self.visual), (self.export, self.corrected)):
            path.write_text(json.dumps(doc, indent=2 if path == self.graph else None), encoding='utf-8')

    def invoke(self, *options):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = cli.main(['write-back', str(self.base), str(self.graph), *map(str, options)])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def check(self):
        return self.invoke('--check-export', self.export)

    def explain(self):
        return self.invoke('--check-export', self.export, '--explain-mismatch')

    def test_explains_verified_mapping_difference_in_both_file_orders_without_values_or_writes(self):
        self.original = json.loads((ROOT / 'examples/workflows/http-action-flow.workflow.json').read_bytes())
        self.corrected = copy.deepcopy(self.original)
        self.visual = workflow_to_litegraph(self.corrected)
        self.visual['nodes'].reverse()
        i, props = next((i, n['properties']) for i, n in enumerate(self.visual['nodes'])
                        if (n['properties'].get('connector') or {}).get('id') == 'http')
        j = next(j for j, n in enumerate(self.corrected['nodes']) if n['id'] == props['workflow_node_id'])
        self.assertNotEqual(i, j)
        props['connector']['request']['input_mapping'][1]['from'] = '/input/private-canary'
        self.save()
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        with patch.object(cli, '_load_json', wraps=cli._load_json) as read:
            code, out, err = self.explain()
        self.assertEqual((code, out), (1, ''))
        self.assertIn(f'Graph: /nodes/{i}/properties/connector/request/input_mapping/1/from\n', err)
        self.assertIn(f'Saved DSL: /nodes/{j}/connector/request/input_mapping/1/from\n', err)
        self.assertIn('review this connector in Source', err)
        self.assertNotIn('private-', err)
        self.assertNotIn(props['workflow_node_id'], err)
        self.assertCountEqual(read.call_args_list, [call(p) for p in before])
        self.assertEqual({p: p.read_bytes() for p in self.root.iterdir()}, before)
        self.assertEqual(self.check(), (1, '', 'graph connector configuration differs from the saved DSL\n'))

    def test_explanation_distinguishes_absence_and_stops_before_sensitive_keys(self):
        self.original = copy.deepcopy(self.corrected)
        req = self.props['connector']['request']
        del req['url']
        self.save()
        code, _, err = self.explain()
        self.assertEqual(code, 1)
        self.assertIn("/connector/request/url (absent)", err)
        self.assertIn('review this connector in Source', err)
        req['url'] = 'https://example.invalid/private-correction'
        # The replay and embedded draft disagree only inside opaque JSON body data.
        req['body'] = {'private-key': 1}
        self.save()
        _, _, err = self.explain()
        self.assertIn('Replayed DSL: /nodes/', err)
        self.assertIn('/connector/request/body\n', err)
        self.assertNotIn('private-', err)
        self.visual['extra']['source_workflow']['nodes'][0]['private-extension'] = ['private-canary']
        self.save()
        _, _, err = self.explain()
        self.assertIn('Graph: /extra/source_workflow/nodes/0\n', err)
        self.assertNotIn('private-', err)

    def test_explanation_is_for_read_only_checks_and_does_not_change_a_match(self):
        self.assertEqual(self.explain(), self.check())
        for extra in ([], ['-o', self.export]):
            with patch.object(cli, '_load_json', side_effect=AssertionError('unexpected read')):
                code, out, err = self.invoke('--explain-mismatch', *extra)
            self.assertEqual((code, out), (2, ''))
            self.assertIn('--explain-mismatch requires --check-export', err)

    def test_wiring_explanations_locate_the_checked_row_or_unmatched_port_not_its_value(self):
        baseline = copy.deepcopy(self.visual)
        for issue in ('missing input', 'extra output', 'unknown branch'):
            with self.subTest(issue=issue):
                self.visual = copy.deepcopy(baseline)
                link = self.visual['links'][1]
                i, node = next((i, n) for i, n in enumerate(self.visual['nodes']) if n['id'] == link[1])
                port = node['outputs'][link[2]]
                if issue == 'missing input':
                    target = next(n for n in self.visual['nodes'] if n['id'] == link[3])
                    target['inputs'][link[4]]['link'] = None
                    location = '/links/1'
                elif issue == 'extra output':
                    port['links'].append('private-stray')
                    location = f'/nodes/{i}/outputs/{link[2]}/links'
                else:
                    port['name'] = 'private-branch'
                    location = f'/nodes/{i}/outputs/{link[2]}'
                self.save()
                code, out, err = self.explain()
                self.assertEqual((code, out), (1, ''))
                self.assertIn('Graph: ' + location + '\n', err)
                self.assertIn('review its connections in Topology', err)
                self.assertNotIn('private-', err)

    def test_edited_pair_matches_without_writing_even_when_layout_differs(self):
        self.visual['nodes'].reverse()
        self.visual['nodes'][0]['pos'] = [345, 678]
        self.save()
        files = {p: p.read_bytes() for p in self.root.iterdir()}
        with patch.object(cli, '_load_json', wraps=cli._load_json) as read:
            self.assertEqual(self.check(), (0, 'Editor exports match.\n', ''))
        self.assertCountEqual(read.call_args_list, [call(p) for p in files])
        self.assertEqual({p: p.read_bytes() for p in self.root.iterdir()}, files)

    def test_checks_exported_link_table_against_both_ends_without_changing_legacy_write_back(self):
        baseline = copy.deepcopy(self.visual)
        for problem in ('dangling', 'wrong source slot', 'wrong target slot', 'bool slot',
                        'duplicate id', 'unknown branch', 'missing input', 'missing output',
                        'phantom output', 'repeated output', 'short row', 'extra scalar row'):
            with self.subTest(problem=problem):
                self.visual = copy.deepcopy(baseline)
                links = self.visual['links']
                row = links[0]
                nodes = {n['id']: n for n in self.visual['nodes']}
                output = nodes[row[1]]['outputs'][row[2]]
                target = nodes[row[3]]['inputs'][row[4]]
                if problem == 'dangling':
                    links.append(['private-stray', row[1], row[2], 'private-missing-node', 0, 'flow'])
                elif problem == 'wrong source slot':
                    row[2] = 19000
                elif problem == 'wrong target slot':
                    row[4] = -1
                elif problem == 'bool slot':
                    row[4] = False
                elif problem == 'duplicate id':
                    links.append(list(row))
                elif problem == 'unknown branch':
                    output['name'] = 'private-unknown-branch'
                elif problem == 'missing input':
                    target['link'] = None
                elif problem == 'missing output':
                    output['links'] = None
                elif problem == 'phantom output':
                    output['links'].append('private-undeclared-link')
                elif problem == 'repeated output':
                    output['links'].append(row[0])
                elif problem == 'short row':
                    links.append([100, 1])
                else:
                    links.append('private-stray')
                self.save()
                self.assertEqual(json.loads(self.invoke()[1]), self.corrected)
                self.assertEqual(self.check(), (1, '', 'graph wiring is inconsistent; check link IDs, endpoints and ports\n'))

    def test_parallel_links_match_dsl_multiplicity_not_just_a_set_of_branches(self):
        extra = dict(self.corrected['edges'][0], id='another_edge')
        for doc in (self.original, self.corrected):
            doc['edges'].append(extra.copy())
        self.visual = workflow_to_litegraph(self.corrected)
        self.save()
        self.assertEqual(self.check(), (0, 'Editor exports match.\n', ''))
        # Keep the visual wiring internally consistent but remove one of the two edges.
        row = self.visual['links'].pop()
        nodes = {n['id']: n for n in self.visual['nodes']}
        nodes[row[1]]['outputs'][row[2]]['links'].remove(row[0])
        nodes[row[3]]['inputs'][row[4]]['link'] = None
        self.save()
        self.assertEqual(json.loads(self.invoke()[1]), self.corrected)
        self.assertEqual(self.check(), (1, '', 'graph branch connections differ from the saved DSL\n'))

    def test_numeric_and_string_canvas_identity_collisions_refuse_even_with_consistent_port_references(self):
        baseline = self.visual
        for number, spelling in ((1, '1'), (-0.0, '0'), (1e-6, '0.000001'), (1e-7, '1e-7'),
                                 (1e20, '100000000000000000000'), (1e21, '1e+21')):
            with self.subTest(number=number):
                self.visual = copy.deepcopy(baseline)
                rows = self.visual['links'][:2]
                renumber = {rows[0][0]: number, rows[1][0]: spelling}
                for row in rows:
                    row[0] = renumber[row[0]]
                for node in self.visual['nodes']:
                    for out in node['outputs']:
                        out['links'] = [renumber.get(key, key) for key in out['links']]
                    for port in node['inputs']:
                        port['link'] = renumber.get(port['link'], port['link'])
                self.save()
                self.assertEqual(self.check(), (1, '', 'graph wiring is inconsistent; check link IDs, endpoints and ports\n'))

    def test_object_links_renumbering_and_shared_fallback_target_do_not_create_false_mismatches(self):
        for doc in (self.original, self.corrected):
            node = next(n for n in doc['nodes'] if n['id'] == self.node_id)
            node['on_fallback'] = node['on_success']
            edge = next(e for e in doc['edges'] if e['from'] == node['id'] and e['to'] == node['on_success'])
            edge['label'] = 'success'
            doc['edges'].append(dict(edge, id='fallback_edge', label='fallback'))
        self.visual = workflow_to_litegraph(self.corrected)
        for node in self.visual['nodes']:
            node['id'] = 'node-' + str(node['id'])
            for out in node['outputs']:
                out['links'] = ['wire-' + str(key) for key in out['links']]
            for port in node['inputs']:
                if port['link'] is not None:
                    port['link'] = 'wire-' + str(port['link'])
        self.visual['links'] = [
            dict(id='wire-' + str(row[0]), origin_id='node-' + str(row[1]), origin_slot=row[2],
                 target_id='node-' + str(row[3]), target_slot=row[4], type='flow')
            for row in reversed(self.visual['links'])
        ]
        self.save()
        self.assertEqual(self.check(), (0, 'Editor exports match.\n', ''))

    def test_requires_both_a_matching_embedded_dsl_and_replay_from_the_original(self):
        self.visual['extra']['source_workflow'] = self.original
        self.save()
        self.assertEqual(self.check(), (1, '', 'embedded Workflow DSL differs from the saved DSL\n'))
        self.visual['extra']['source_workflow'] = copy.deepcopy(self.corrected)
        self.original['private-extension'] = True
        self.corrected['private-extension'] = 1
        self.visual['extra']['source_workflow']['private-extension'] = 1
        self.save()
        self.assertEqual(self.check(), (1, '', 'graph write-back differs from the saved DSL\n'))

    def test_export_check_refuses_mislabeled_graphs_even_when_ordinary_replay_matches(self):
        header = self.visual['workflow'].copy()
        for field in ('id', 'version', 'name', 'status', 'entry', 'description'):
            for change in ('conflict', 'missing'):
                with self.subTest(field=field, change=change):
                    self.visual['workflow'] = dict(header)
                    if change == 'conflict':
                        self.visual['workflow'][field] = 'private-graph-value'
                    else:
                        del self.visual['workflow'][field]
                    self.save()
                    before = self.graph.read_bytes()
                    code, out, err = self.check()
                    self.assertEqual((code, out), (1, ''))
                    self.assertIn('graph workflow.' + field, err)
                    self.assertNotIn('private-', err)
                    self.assertEqual(self.graph.read_bytes(), before)
                    self.assertEqual(json.loads(self.invoke()[1]), self.corrected)

    def test_header_extensions_and_an_unset_empty_description_do_not_change_the_contract(self):
        for document in (self.original, self.corrected, self.visual['extra']['source_workflow']):
            document['workflow'].pop('description', None)
        self.visual['workflow'].pop('description', None)
        self.visual['workflow']['x-display'] = {'retained': True}
        self.save()
        self.assertEqual(self.check(), (0, 'Editor exports match.\n', ''))
        for header in (None, [], 'private-header', {}):
            with self.subTest(header=header):
                self.visual['workflow'] = header
                self.save()
                code, out, err = self.check()
                self.assertEqual((code, out), (1, ''))
                self.assertNotIn('private-', err)

    def test_checked_handoff_requires_the_editor_format_marker_not_just_a_matching_workflow_version(self):
        self.visual.pop('version')
        for change in ({}, {'version': 'private-format'}, {'version': self.corrected['workflow']['version']}):
            self.visual.update(change)
            self.save()
            self.assertEqual(json.loads(self.invoke()[1]), self.corrected)
            code, out, err = self.check()
            self.assertEqual((code, out), (1, ''))
            self.assertIn('graph format version', err)
            self.assertNotIn('private-', err)

    def test_hidden_connector_disagreement_fails_even_if_legacy_write_back_would_inherit(self):
        self.original = copy.deepcopy(self.corrected)
        req = self.props['connector']['request']
        del req['url']
        self.save()
        self.assertEqual(json.loads(self.invoke()[1]), self.corrected)
        self.assertEqual(self.check(), (1, '', 'graph connector configuration differs from the saved DSL\n'))
        req['url'] = 'https://example.invalid/private-correction'
        req['private-graph-only'] = True
        self.save()
        self.assertEqual(self.check(), (1, '', 'graph connector configuration differs from the saved DSL\n'))

    def test_reviewed_graph_cannot_hide_inherited_approval_text_instruction_or_deadline(self):
        for kind, hidden, error in (('human_gate', 'action', 'action'), ('human_gate', 'prompt', 'action'),
                                    ('step', 'instruction', 'action'), ('human_gate', 'timeout_ms', 'node timeout')):
            with self.subTest(hidden=hidden):
                node = next(n for n in self.original['nodes'] if n['type'] == kind)
                node['timeout_ms'] = 0  # A declared zero is not an absent deadline field.
                self.corrected = copy.deepcopy(self.original)
                self.visual = workflow_to_litegraph(self.original)
                props = next(n['properties'] for n in self.visual['nodes']
                             if n['properties']['workflow_node_id'] == node['id'])
                if hidden in ('prompt', 'instruction'):
                    del props['action'][hidden]
                else:
                    del props[hidden]
                self.save()
                self.assertEqual(json.loads(self.invoke()[1]), self.corrected)
                self.assertEqual(self.check(), (1, '', f'graph {error} differs from the saved DSL\n'))

    def test_reviewed_pair_accepts_explicit_empty_text_and_cleared_timeout(self):
        gate = next(n for n in self.original['nodes'] if n['type'] == 'human_gate')
        gate['timeout_ms'] = 4200
        self.corrected = copy.deepcopy(self.original)
        edited = next(n for n in self.corrected['nodes'] if n['id'] == gate['id'])
        del edited['timeout_ms']
        edited['action']['prompt'] = ''
        self.visual = workflow_to_litegraph(self.corrected)
        props = next(n['properties'] for n in self.visual['nodes'] if n['properties']['workflow_node_id'] == gate['id'])
        props['timeout_ms'] = None
        # Extension-only visual metadata on an actionless node hides no declared action.
        start = next(n['properties'] for n in self.visual['nodes'] if n['properties']['node_type'] == 'start')
        start['action'] = {'x-view': 'decoration'}
        self.save()
        self.assertEqual(self.check(), (0, 'Editor exports match.\n', ''))

    def test_unused_visual_retry_is_not_a_reviewed_override(self):
        node = next(n for n in self.original['nodes'] if n['id'] == self.node_id)
        node.pop('retry', None)
        self.original['policies']['default_retry'] = {'max_attempts': 2, 'backoff_ms': 125}
        self.corrected = copy.deepcopy(self.original)
        self.visual = workflow_to_litegraph(self.original)
        self.visual['nodes'].reverse()
        i, props = next((i, n['properties']) for i, n in enumerate(self.visual['nodes'])
                        if n['properties']['workflow_node_id'] == self.node_id)
        j = self.original['nodes'].index(node)
        for key, value in [('max_attempts', 0), ('backoff_ms', 125), ('backoff_ms', 'private-canary')]:
            with self.subTest(key=key, value=value):
                props.update(retry={key: value}, declare_retry='true')  # not a first declaration
                self.save()
                self.assertEqual(json.loads(self.invoke()[1]), self.corrected)
                self.assertEqual(self.check(), (1, '', 'graph shows an unused node retry override\n'))
                code, out, err = self.explain()
                self.assertEqual((code, out), (1, ''))
                self.assertIn(f'Graph: /nodes/{i}/properties/retry/{key}\n', err)
                self.assertIn(f'Saved DSL: /nodes/{j}/retry (absent)\n', err)
                self.assertIn('regenerate its inherited retry policy', err)
                self.assertNotIn('private-', err)

    def test_null_sparse_and_explicit_retry_declarations_keep_their_meanings(self):
        node = next(n for n in self.original['nodes'] if n['id'] == self.node_id)
        for original, visual, saved, declare in [
            (None, {'backoff_ms': None, 'x-view': 7}, None, False),
            ({'max_attempts': 3, 'backoff_ms': 0}, {}, {'max_attempts': 3, 'backoff_ms': 0}, False),
            ({'max_attempts': 3}, {'max_attempts': None}, {}, False),
            (None, {'max_attempts': 0}, {'max_attempts': 0}, True),
        ]:
            with self.subTest(original=original, visual=visual):
                node['retry'] = original
                self.corrected = copy.deepcopy(self.original)
                next(n for n in self.corrected['nodes'] if n['id'] == self.node_id)['retry'] = saved
                self.visual = workflow_to_litegraph(self.corrected)
                props = next(n['properties'] for n in self.visual['nodes']
                             if n['properties']['workflow_node_id'] == self.node_id)
                props.update(retry=visual, declare_retry=declare)
                self.save()
                self.assertEqual(self.explain(), (0, 'Editor exports match.\n', ''))

    def test_cli_only_integer_spellings_remain_writable_but_are_not_portable_editor_pairs(self):
        node = next(n for n in self.original['nodes'] if n['id'] == self.node_id)
        node.update(timeout_ms=10, retry={'max_attempts': 10, 'backoff_ms': 10})
        self.corrected = copy.deepcopy(self.original)
        self.visual = workflow_to_litegraph(self.corrected)
        self.visual['nodes'].reverse()
        i, props = next((i, n['properties']) for i, n in enumerate(self.visual['nodes'])
                        if n['properties']['workflow_node_id'] == self.node_id)
        j = self.corrected['nodes'].index(node)
        for holder, key, path in [(props, 'timeout_ms', '/timeout_ms'),
                                  (props['retry'], 'max_attempts', '/retry/max_attempts'),
                                  (props['retry'], 'backoff_ms', '/retry/backoff_ms')]:
            for value in ['1_0', '１０', '+10', '10\n', '0' * 256 + '10']:
                with self.subTest(key=key, value=value):
                    holder[key] = value
                    self.save()
                    self.assertEqual(json.loads(self.invoke()[1]), self.corrected)
                    self.assertEqual(self.check(), (1, '', 'graph numeric field is not a portable editor integer\n'))
                    code, _, err = self.explain()
                    self.assertEqual(code, 1)
                    self.assertIn(f'Graph: /nodes/{i}/properties{path}\n', err)
                    self.assertIn(f'Saved DSL: /nodes/{j}{path}\n', err)
                    self.assertNotIn('private-', err)
                    holder[key] = 10
        props['retry']['max_attempts'] = '0.1e2'
        props['timeout_ms'] = '10.0'
        self.save()
        self.assertEqual(self.check(), (0, 'Editor exports match.\n', ''))

    def test_legacy_graph_without_embedded_dsl_still_works_in_normal_write_back(self):
        del self.visual['extra']
        self.save()
        self.assertEqual(self.check(), (1, '', 'graph has no embedded Workflow DSL; use a Save Graph export\n'))
        self.assertEqual(json.loads(self.invoke()[1]), self.corrected)

    def test_read_only_assertion_binding_must_match_even_when_replay_ignores_its_contents(self):
        self.original = json.loads((ROOT / 'examples/workflows/http-action-flow.workflow.json').read_bytes())
        self.corrected = copy.deepcopy(self.original)
        self.visual = workflow_to_litegraph(self.original)
        connector = next(n['properties']['connector'] for n in self.visual['nodes']
                         if (n['properties'].get('connector') or {}).get('id') == 'http_assert')
        connector['credentials'][0]['handle'] = 'private-other-handle'
        self.save()
        self.assertEqual(json.loads(self.invoke()[1]), self.original)
        self.assertEqual(self.check(), (1, '', 'graph connector configuration differs from the saved DSL\n'))
        code, out, err = self.explain()
        self.assertEqual((code, out), (1, ''))
        self.assertIn('/connector/credentials/0/handle\n', err)
        self.assertIn('review this connector in Source', err)
        self.assertNotIn('task_api_token', err)
        self.assertNotIn('private-', err)
        self.assertNotIn('Use DSL mappings', err)

    def test_explained_difference_in_a_long_equal_prefix_does_not_guess_an_index(self):
        self.original = copy.deepcopy(self.corrected)
        source = next(n for n in self.original['nodes'] if n['id'] == self.node_id)
        source['connector']['request']['input_mapping'] = [
            {'from': '/input/title', 'to': '/body/item'} for _ in range(2049)]
        self.corrected = copy.deepcopy(self.original)
        self.visual = workflow_to_litegraph(self.corrected)
        props = next(n['properties'] for n in self.visual['nodes'] if n['properties']['workflow_node_id'] == self.node_id)
        props['connector']['request']['input_mapping'][-1]['to'] = '/body/private-key'
        self.save()
        code, out, err = self.explain()
        self.assertEqual((code, out), (1, ''))
        self.assertIn('/connector/request/input_mapping\n', err)
        self.assertNotIn('input_mapping/', err)
        self.assertNotIn('private-', err)

    def test_check_refuses_to_write_and_redacts_unreadable_or_malformed_inputs(self):
        with patch.object(cli, '_load_json', side_effect=AssertionError('unexpected read')):
            code, out, err = self.invoke('--check-export', self.export, '-o', self.base)
        self.assertEqual((code, out), (2, ''))
        self.assertIn('not allowed', err)
        for path, label in ((self.base, 'original Workflow DSL'), (self.graph, 'LiteGraph'), (self.export, 'saved DSL')):
            for bad in (None, '{"private-key":true,"private-key":false}', 'null'):
                self.save()
                if bad is None:
                    path.unlink()
                else:
                    path.write_text(bad, encoding='utf-8')
                self.assertEqual(self.check(), (1, '', 'could not read ' + label + ' as a bounded JSON object\n'))
                self.assertEqual(self.explain(), self.check())

    def test_invalid_workflow_and_graph_never_echo_validation_errors(self):
        self.original['entry'] = 'private-missing-node'
        self.save()
        self.assertEqual(self.check(), (1, '', 'original Workflow DSL is not valid; use validate for details\n'))
        self.original['entry'] = self.corrected['entry']
        self.corrected['workflow']['status'] = 'private-invalid-state'
        self.save()
        self.assertEqual(self.check(), (1, '', 'saved DSL is not valid; use validate for details\n'))
        self.corrected['workflow']['status'] = self.original['workflow']['status']
        self.visual['nodes'].pop()
        self.save()
        self.assertEqual(self.check(), (1, '', 'graph cannot be written back to the original Workflow DSL\n'))
