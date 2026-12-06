"""Command grammar shared by group spellings, flat aliases, root help and shell parsing."""

import argparse
from dataclasses import dataclass, field
from pathlib import Path
from .example_skills import EXAMPLE_INPUTS, EXAMPLE_SKILL_NAMES


@dataclass(frozen=True)
class Argument:
    names: tuple
    options: dict

    @property
    def destination(self):
        name = next((name for name in self.names if name.startswith("--")), self.names[0])
        return self.options.get("dest", name.lstrip("-").replace("-", "_"))

    def install(self, parser):
        parser.add_argument(*self.names, **self.options)


def arg(*names, **options):
    return Argument(names, options)


def flag(name, help=None):
    return arg(name, action="store_true", help=help)


def path_arg(*names, **options):
    return arg(*names, type=Path, **options)


def format_arg(help=None, *, default="json", choices=None):
    if choices is None:
        choices = ["text", "json"] if default == "text" else ["json", "text"]
    return arg("--format", choices=choices, default=default, help=help)


@dataclass(frozen=True)
class Exclusive:
    members: tuple
    required: bool

    def install(self, parser):
        group = parser.add_mutually_exclusive_group(required=self.required)
        for member in self.members:
            member.install(group)


def exclusive(*members, required=False):
    return Exclusive(members, required)


@dataclass(frozen=True)
class CommandOperation:
    target: str
    name: str
    positional: tuple[str, ...]
    json_files: tuple[str, ...]
    optional: tuple[str, ...]
    constants: dict
    rename: dict = field(default_factory=dict)
    success: tuple | None = None
    renderer: tuple | type[str] | None = None
    workflow_source: str = ""
    errors: str = ""

    def arguments(self, values, load_json, load_workflow=None):
        """Bind parser destinations to the operation. Optional guards retain omission semantics."""
        consumed = {"command", "func", "help", *self.positional}
        if self.target in {"control", "schedules", "executor"}:
            consumed.update(("state_dir", "storage", "credential_file"))
        if self.workflow_source:
            consumed.update(("expected_bundle_sha256", "release_action", "release_source"))
        if self.target in {"service", "sdk"}:
            consumed.update(("service_url", "auth_token_file"))
        if self.renderer:
            consumed.add("format")
        args = []
        for name in self.positional:
            if name == self.workflow_source:
                args.append(load_workflow())
            else:
                args.append(load_json(values[name]) if name in self.json_files else values[name])
        kwargs = {self.rename.get(name, name): value for name, value in values.items()
                  if name not in consumed and not (name in self.optional and value is None)}
        return args, kwargs | self.constants


def local(target, name, *positional, optional=(), json_files=(), rename=None, success=None, renderer=None,
          workflow_source="", errors="", **constants):
    return CommandOperation(target, name, positional, json_files, optional, constants, rename or {}, success, renderer,
                            workflow_source, errors)


def remote(name, *positional, **options):
    return local("service", name, *positional, **options)


@dataclass(frozen=True)
class CommandModes:
    option: str
    choices: dict[object, CommandOperation]


@dataclass(frozen=True)
class Command:
    name: str
    help: str
    arguments: tuple
    description: str | None
    defaults: dict
    operation: CommandOperation | CommandModes | None
    refusals: tuple

    @property
    def operations(self):
        if isinstance(self.operation, CommandModes):
            return self.operation.choices.values()
        return (self.operation,) if self.operation else ()

    def install(self, subparsers, handler):
        child = subparsers.add_parser(self.name, help=self.help, description=self.description)
        for argument in self.arguments:
            argument.install(child)
        child.set_defaults(**self.defaults)
        if handler:
            child.set_defaults(func=handler)


def command(name, help, *arguments, description=None, operation=None, refusals=(), **defaults):
    return Command(name, help, arguments, description, defaults, operation, refusals)


def sqlite_probe_iterations(value):
    # argparse invokes a type only when parsing that option, not for --help.
    from .sqlite_lock_probe import _iterations
    return _iterations(value)


def _bundled_example_name(value):
    if value not in EXAMPLE_SKILL_NAMES:
        raise argparse.ArgumentTypeError("unknown bundled example; run example-skill to list available names")
    return value


def _example_input_name(value):
    if value not in EXAMPLE_INPUTS:
        raise argparse.ArgumentTypeError("no bundled input sample for this name; run example-input to list available names")
    return value


def _expected_waiting_sequence_arg(value):
    message = 'expected waiting sequence must be an integer from 1 through 1000000000'
    if (not isinstance(value, str) or not value.isascii() or not value.isdigit()
            or not 1 <= len(value) <= 10):
        raise argparse.ArgumentTypeError(message)
    from .control_plane import normalize_expected_waiting_sequence
    try:
        return normalize_expected_waiting_sequence(int(value))
    except ValueError:
        raise argparse.ArgumentTypeError(message) from None


def _positive_page_decimal(value):
    if not (1 <= len(value) <= 10 and value.isascii() and value.isdigit() and value[0] != "0"):
        raise argparse.ArgumentTypeError("expected a positive decimal integer")
    return int(value)


def _workflow_checksum_arg(value):
    if len(value) != 64 or any(ch not in '0123456789abcdef' for ch in value):
        raise argparse.ArgumentTypeError("expected workflow checksum must be a lowercase SHA-256 hex digest")
    return value


def _preview_checksum_arg(value):
    from ._quickstart_preview import validate_preview_checksum
    try:
        return validate_preview_checksum(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


ALIAS = arg('--alias', default='production')
ATOMIC_OUTPUT = path_arg(
    '--atomic-output', metavar='FILE',
    help=(
        'Stage then atomically install a private artifact in an existing single-writer '
        'directory'
    ),
)
AUDIT_PAGE_SIZE = arg('--max-items', type=int, help='Page size, from 1 through 32 (default: 32)')
AUTH_TOKEN_FILE = path_arg('--auth-token-file', required=True)
BACKUP_DIR = path_arg('--backup-dir', required=True)
BUNDLE = path_arg('bundle')
CONFIG = path_arg('--config', required=True)
CONNECTOR_CONFIG = path_arg('--connector-config', help='Operator-owned native adapter profiles')
CONNECTOR_FIXTURE = path_arg(
    '--connector-fixture',
    help='Explicitly load one local connector fixture for this process',
)
CREDENTIAL_FILE = path_arg('--credential-file')
CURSOR = arg('--cursor', default='')
DISPATCH_ID = arg('dispatch_id')
DRAFT_REVIEW = flag('--draft-review', 'Read a legacy draft with an omitted HTTP request')
EVENT_TYPE = arg('--event-type', default='')
EXAMPLE = arg(
    '--example', type=_bundled_example_name, metavar='NAME',
    help='Review a bundled Skill; list Skills with example-skill and sample inputs with example-input',
)
EXECUTION_NOTES = flag('--execution-notes',
                       'Explain recording-only steps and connector dispatch (requires --format text)')
EXPECTED_BUNDLE_SHA256 = arg(
    '--expected-bundle-sha256', metavar='HEX',
    help="Require the reviewed archive's bundle_sha256 (64 lowercase hex characters)",
)
EXPECTED_CANDIDATE_CHECKSUM = arg(
    '--expected-candidate-checksum',
    help='Publish only the candidate matching this reviewed SHA-256 checksum',
)
EXPECTED_COMPLETED_AT = arg('--expected-completed-at', required=True)
EXPECTED_CURRENT_VERSION = arg(
    '--expected-current-version', default='',
    help='Require the alias to still point at this version before promotion',
)
EXPECTED_NEXT_RUN_AT = arg(
    '--expected-next-run-at',
    help='Last observed next_run_at; rejects stale enable/disable requests',
)
EXPECTED_REVISION = arg('--expected-revision', help='Observed revision from schedule-get')
FILTER_RUN_ID = arg('--run-id', default='')
FILTER_SCHEDULE_ID = arg('--schedule-id', default='')
FILTER_WORKFLOW_ID = arg('--workflow-id', default='')
FROM_VERSION = arg('--from-version', required=True)
HOST = arg('--host', default='127.0.0.1')
HTTP_MAPPING_CHECKS = flag('--http-mapping-checks', 'Opt into detailed HTTP mapping readiness checks')
HTTP_REQUEST_CHECKS = flag('--http-request-checks',
                           'Check HTTP request configuration as well as input mappings')
FORM_FILE = path_arg('--form-file', metavar='FILE', help='Use this JSON object for the observed approval form')
WAIT_MS = arg('--wait-ms', type=int, metavar='MS', help='Wait up to 30000 ms for a durable job receipt')
INPUT_FILE = path_arg('--input')
INPUT_STDIN = flag('--input-stdin',
                   'Read one non-secret UTF-8 JSON object from a pipe or redirection (at most 1 MiB)')
JSON_FORMAT = format_arg()
LEGACY_INFERENCE = flag('--legacy-inference',
                        'Compile the selected Skill with the original substring-based inference rules')
MAX_ITEMS = arg('--max-items', type=int, default=100)
MAX_PAGES = arg('--max-pages', type=int, help='Scan page budget, from 1 through 100 (default: 32)')
ONCE = flag('--once', 'Handle one request and then exit')
OPERATION_ID = arg('--operation-id', help='Fresh schedop_ identifier for read-only outcome lookup')
OPTIONAL_AUTH_TOKEN_FILE = path_arg('--auth-token-file')
OPTIONAL_SERVICE_URL = arg('--service-url')
OUTCOME = arg('--outcome', choices=['effect_confirmed', 'effect_not_observed', 'no_conclusion'], required=True)
OUTPUT_DIR = path_arg('output_dir')
OUTPUT_DIR_FLAG = path_arg('--output-dir', required=True)
OUTPUT_FILE = path_arg('-o', '--output', required=True)
OUTPUT_PATH = path_arg('--output', required=True)
PARENT_DIR = path_arg('--parent-dir', required=True)
POLICY = path_arg('policy')
PORT = arg('--port', type=int, default=8080)
REJECT = flag('--reject')
RELEASE_HTTP_CHECKS = flag('--http-request-checks',
                           'Review HTTP request readiness under the service policy without publishing')
RELEASE_INPUT = path_arg('--input', help='Non-secret trigger JSON for HTTP request checks')
REQUIRED_STATE_DIR = path_arg('--state-dir', required=True)
REVIEW_SKILL = path_arg('--skill', metavar='SKILL.md', help='Compile a local Skill in memory for review')
REVIEW_WORKFLOW = path_arg('workflow', nargs='?', help='Saved Workflow DSL JSON')
ROOT = path_arg('--root', required=True)
RUN_ID = arg('run_id')
RUN_LIMIT = arg('--limit', type=int, help='Return the newest bounded run window (1-1000)')
SCHEDULE = path_arg('schedule')
SCHEDULE_ID = arg('schedule_id')
SCHEDULE_LIMIT = arg('--limit', type=int, help='Return a compact newest window (1-1000)')
SERVICE_URL = arg('--service-url', required=True)
SKILL = path_arg('skill')
SQLITE_ONLY = arg('--storage', default='sqlite', choices=['sqlite'])
STATE_DIR = path_arg('--state-dir', default=Path('.skill2workflow'))
STORAGE = arg('--storage', default='sqlite', choices=['json', 'sqlite'])
TEST_INPUT = path_arg('--input', help='Read test input from a JSON file')
TEXT_FORMAT = format_arg(default='text')
TO_VERSION = arg('--to-version', required=True)
VERSION = arg('--version', required=True)
WORKFLOW = path_arg('workflow')
WORKFLOW_ID = arg('workflow_id')
WORKFLOW_VERSION = arg('--workflow-version', default='')

REMOTE = (SERVICE_URL, AUTH_TOKEN_FILE)
LOCAL = (STATE_DIR, STORAGE)


def service_query(name, fetch, help, *operands, options=(), json_files=(), renderer=None):
    """Bind ordered SDK operands once and append the service origin and query flags."""
    operation = remote("fetch_" + fetch, *(arg.destination for arg in operands), json_files=json_files, renderer=renderer)
    return command("service-" + name, help, *operands, *REMOTE, *options, operation=operation)


def schedule_edit_command(action, method, help, cursor_help, *documents, guards=(EXPECTED_REVISION, OPERATION_ID)):
    """Keep historical flag order and bind the edit guards to the service operation."""
    files = tuple(argument.destination for argument in documents)
    cursor = arg("--expected-next-run-at", required=True, help="Last observed next_run_at; " + cursor_help)
    binding = remote(method, SCHEDULE_ID.destination, *files, optional=tuple(guard.destination for guard in guards),
                     json_files=files)
    return command("service-recurring-schedule-" + action, help, SCHEDULE_ID, *documents, cursor, SERVICE_URL,
                   *guards, AUTH_TOKEN_FILE, operation=binding)


_REVIEW_SOURCE = (lambda a: a.legacy_inference and a.workflow is not None,
                  "--legacy-inference requires --skill or --example")
_EXECUTION_TEXT = (lambda a: a.execution_notes and a.format != "text",
                   "--execution-notes requires --format text")
_AUDIT_PAGE_CHECKS = (
    (lambda a: not (getattr(a, "page", False) or a.scan) and (a.max_items is not None or a.cursor is not None),
     "--max-items and --cursor require paging or scanning"),
    (lambda a: not a.scan and a.max_pages is not None, "--max-pages requires --scan"),
)
_DECISION_SEQUENCE = (lambda a: a.outcome_only and a.expected_waiting_sequence is None,
                      "--outcome-only requires --expected-waiting-sequence")
_RELEASE_INPUT = (lambda a: not a.http_request_checks and (a.input is not None or a.format == "text"),
                  "--input and --format text require --http-request-checks for release preflight")


def release_commands():
    sources = (
        ("service-workflow", WORKFLOW, "a Workflow DSL document", ()),
        ("authoring-service", OUTPUT_DIR, "a verified local authoring set", ()),
        ("bundle-service", BUNDLE, "a locally verified Workflow DSL bundle", (EXPECTED_BUNDLE_SHA256,)),
    )
    operations = (
        ("release-preflight", "Check", (RELEASE_HTTP_CHECKS, RELEASE_INPUT, JSON_FORMAT)),
        ("release-target-review", "Review the publication target for", ()),
        ("publish", "Publish", (EXPECTED_CANDIDATE_CHECKSUM,)),
    )
    for prefix, source, subject, pins in sources:
        for action, verb, options in operations:
            operand = source.names[0]
            operation = None
            if action != "release-preflight":
                method = "post_workflow_release" if action == "publish" else "post_workflow_release_target_review"
                operation = remote(method, operand, workflow_source=operand, optional=("expected_candidate_checksum",))
            yield command(f"{prefix}-{action}", f"{verb} {subject} through the authenticated service",
                          source, *REMOTE, *pins, *options, release_source=operand, release_action=action, operation=operation,
                          refusals=(_RELEASE_INPUT,) if action == 'release-preflight' else ())


DECLARATIONS = (
    command('example-skill', 'List bundled example Skills, or print one SKILL.md',
        arg(
            'name', nargs='?', choices=EXAMPLE_SKILL_NAMES,
            help='Example to print as UTF-8 Markdown (omit to list names)',
        ),
    ),
    command('example-input', 'List sample inputs, or print one synthetic JSON object',
        arg(
            'name', type=_example_input_name, nargs='?', metavar='NAME',
            help='Example to print as UTF-8 JSON (omit to list names)',
        ),
        description=(
            "Print synthetic input for offline preflight or the editor's Load input file. This does not run a "
            'workflow or send a request.'
        ),
    ),
    command('rehearse', 'Try an interactive example with real loopback HTTP and disposable state',
        arg(
            'example', choices=['two-stage-http', 'http-action-flow', 'http-operation-retry'],
            help='The fixed bundled rehearsal',
        ),
        arg(
            '--provider-result', choices=['ready', 'not-ready'],
            help='Synthetic GET result for http-action-flow only (default: ready)',
        ),
        refusals=((lambda a: a.provider_result is not None and a.example != "http-action-flow",
                   "--provider-result applies only to the http-action-flow rehearsal"),),
    ),
    command('parse', 'Parse SKILL.md into Skill IR', SKILL,
        operation=local('parser', 'parse_skill_file', 'skill')),
    command('compile', 'Compile SKILL.md into Workflow DSL',
        SKILL,
        arg(
            '--assist-llm', nargs='?', const='default', metavar='PROFILE',
            help='Produce a source-linked model draft for separate review',
        ),
        path_arg('--connector-config'),
        CREDENTIAL_FILE,
        flag('--legacy-inference', 'Use the original substring-based step inference rules'),
        exclusive(
            path_arg('-o', '--output', help='Write Workflow DSL to a file distinct from the Skill'),
            ATOMIC_OUTPUT,
        ),
        flag('--require-ordered-steps',
             'Refuse a Skill with no selected list items before emitting DSL or touching the output file'),
        flag('--review',
             'Emit a source-free compiler-inference review (with a file output, print only the review)'),
    ),
    command('accept-draft', 'Extract the exact reviewed assisted draft',
        path_arg('draft'),
        arg('--expected-candidate-checksum', required=True),
        exclusive(path_arg('-o', '--output', help='Write reviewed DSL'), ATOMIC_OUTPUT),
    ),
    command('authoring-export', 'Compile SKILL.md into a private workflow, review, and LiteGraph artifact set',
        SKILL, OUTPUT_DIR_FLAG,
        operation=local('authoring_artifacts', 'create_authoring_artifacts', 'skill', 'output_dir')),
    command('authoring-verify', 'Verify a private local workflow, review, and LiteGraph artifact set',
        OUTPUT_DIR,
        operation=local('authoring_artifacts', 'verify_authoring_artifacts', 'output_dir', success=('valid', True))),
    command(
        'authoring-repair', 'Rebuild a local authoring set from SKILL.md after making an explicit sibling backup',
        SKILL, OUTPUT_DIR, BACKUP_DIR,
        flag('--dry-run', 'Compile and verify a replacement without changing either directory'),
        operation=CommandModes("dry_run", {
            True: local("authoring_artifacts", "preflight_authoring_repair", "skill", "output_dir", "backup_dir"),
            False: local("authoring_artifacts", "repair_authoring_artifacts", "skill", "output_dir", "backup_dir"),
        }),
    ),
    command('authoring-bundle', 'Verify a private local authoring set, then create a portable Workflow Bundle',
        OUTPUT_DIR, OUTPUT_FILE,
        flag('--force', 'Atomically replace an existing regular output bundle'),
        operation=local("bundles", "create_authoring_bundle", "output_dir", "output", rename={"force": "overwrite"}),
    ),
    command(
        'authoring-publish', 'Verify a private local authoring set, then publish it to a local control plane',
        OUTPUT_DIR, *LOCAL, EXPECTED_CANDIDATE_CHECKSUM,
    ),
    command('validate', 'Validate a Workflow DSL JSON file',
        WORKFLOW,
        flag('--legacy-diagnostics',
             'Use legacy metadata and graph field diagnostics for the same validation result'),
        TEXT_FORMAT,
    ),
    command('diff', 'Compare two local Workflow DSL drafts or Skill revisions without publishing',
        path_arg('from_workflow', metavar='BEFORE'),
        path_arg('to_workflow', metavar='AFTER'),
        flag('--skills', 'Both files are Markdown Skills; compile in memory and show source lines in text mode'),
        JSON_FORMAT,
    ),
    command('explain', 'Explain a Workflow DSL file, local Skill or bundled example without executing it',
        LEGACY_INFERENCE,
        exclusive(REVIEW_WORKFLOW, REVIEW_SKILL, EXAMPLE, required=True),
        DRAFT_REVIEW, JSON_FORMAT, EXECUTION_NOTES,
        arg(
            '--node-page', type=_positive_page_decimal, metavar='N',
            help='Review 20 nodes in DSL order, starting with page 1; includes execution behavior',
        ),
        arg(
            '--expected-workflow-checksum', type=_workflow_checksum_arg, metavar='HEX',
            help='Require the exact DSL checksum printed by a previous --node-page review',
        ),
        description=(
            'Choose one source: saved Workflow DSL, --skill or --example. Use --format text --execution-notes '
            'to see what runs; Skill inputs also show source lines and explicit versus inferred steps.'
        ),
        refusals=(_REVIEW_SOURCE, _EXECUTION_TEXT,
                  (lambda a: a.expected_workflow_checksum is not None and a.node_page is None,
                   "--expected-workflow-checksum requires --node-page")),
    ),
    command('preflight', 'Check a local workflow, Skill or bundled example without executing it',
        LEGACY_INFERENCE,
        exclusive(REVIEW_WORKFLOW, REVIEW_SKILL, EXAMPLE, required=True),
        exclusive(TEST_INPUT, INPUT_STDIN),
        JSON_FORMAT,
        exclusive(HTTP_MAPPING_CHECKS, HTTP_REQUEST_CHECKS),
        flag('--require-ordered-steps',
             'With --skill or --example, refuse a generated fallback before reading test input'),
        description=(
            'Choose one source: a saved Workflow DSL, --skill, or --example. Add --http-request-checks to '
            'check endpoints and mappings without sending requests.'
        ),
        refusals=(_REVIEW_SOURCE,
                  (lambda a: a.require_ordered_steps and a.workflow is not None,
                   "--require-ordered-steps requires --skill or --example; saved DSL has no original Skill to check")),
    ),
    command('bundle-create', 'Create a deterministic, secret-checked Workflow DSL bundle',
        WORKFLOW, OUTPUT_FILE,
        flag('--force', 'Atomically replace an existing regular output file'),
        operation=local('bundles', 'create_workflow_bundle', 'workflow', 'output', json_files=('workflow',), rename={'force': 'overwrite'})),
    command('bundle-verify', 'Verify a Workflow DSL bundle without extracting or executing it', BUNDLE,
        operation=local('bundles', 'verify_workflow_bundle', 'bundle', success=('valid', True))),
    command('bundle-export-dsl', 'Copy the verified Workflow DSL from a bundle into a new file',
        BUNDLE,
        path_arg('-o', '--output', required=True, help='New DSL file in an existing directory'),
        EXPECTED_BUNDLE_SHA256,
        operation=local('bundles', 'export_bundle_dsl', 'bundle', 'output')),
    command('bundle-explain', 'Explain the execution plan in a verified Workflow DSL bundle without running it',
        BUNDLE, DRAFT_REVIEW, JSON_FORMAT, EXECUTION_NOTES, EXPECTED_BUNDLE_SHA256,
        refusals=(_EXECUTION_TEXT,)),
    command('bundle-publish', 'Verify a Workflow DSL bundle, then publish it to a local control plane',
        BUNDLE, *LOCAL, EXPECTED_BUNDLE_SHA256, EXPECTED_CANDIDATE_CHECKSUM),
    command('bundle-diff', 'Compare two verified Workflow DSL bundles without printing values',
        path_arg('from_bundle'),
        path_arg('to_bundle'),
        format_arg('Use text to review changed node and HTTP request fields'),
        arg('--expected-from-bundle-sha256', metavar='HEX', help='Require this reviewed baseline archive digest'),
        arg('--expected-to-bundle-sha256', metavar='HEX', help='Require this reviewed candidate archive digest'),
        flag('--include-archive-digests', "Also report each archive's SHA-256 and whether its bytes changed"),
        operation=CommandModes("format", {
            "json": local("bundles", "diff_workflow_bundles", "from_bundle", "to_bundle"),
            "text": local("bundles", "diff_workflow_bundles_text", "from_bundle", "to_bundle", renderer=str),
        }),
    ),
    command('bundle-preflight', 'Verify a Workflow DSL bundle and check trigger input without side effects',
        BUNDLE,
        exclusive(TEST_INPUT, INPUT_STDIN),
        JSON_FORMAT,
        exclusive(HTTP_MAPPING_CHECKS, HTTP_REQUEST_CHECKS),
        EXPECTED_BUNDLE_SHA256,
    ),
    command('bundle-run', 'Verify a Workflow DSL bundle, then run it through the local executor',
        BUNDLE, EXPECTED_BUNDLE_SHA256, *LOCAL, INPUT_FILE,
        flag('--require-ready-http-request',
             'Require static HTTP request and input mapping checks before starting the run; does not grant side-effect consent'),
        flag('--allow-side-effects', 'Explicitly authorize connector side effects for this local run'),
        format_arg('Format admission failures (JSON is stable for automation)', default=None),
        flag('--summary', 'Print a value-free run summary instead of the complete run state'),
        CREDENTIAL_FILE, CONNECTOR_FIXTURE, CONNECTOR_CONFIG,
    ),
    command('visualize', 'Convert Workflow DSL JSON into LiteGraph JSON',
        WORKFLOW,
        path_arg('--run-state'),
        exclusive(
            path_arg('-o', '--output', help='Write LiteGraph JSON to a file distinct from both inputs'),
            ATOMIC_OUTPUT,
        ),
    ),
    command('write-back', 'Apply safe LiteGraph edits back to Workflow DSL',
        WORKFLOW,
        path_arg('litegraph'),
        exclusive(
            path_arg(
                '-o', '--output',
                help='Write edited DSL; may update the workflow, never the LiteGraph input',
            ),
            ATOMIC_OUTPUT,
            path_arg(
                '--check-export', metavar='SAVED_DSL',
                help='Check the Save Graph and Save DSL exports against the original without writing',
            ),
        ),
        flag('--export-draft', 'Export existing ill-typed HTTP fields to a new recovery draft'),
        flag('--explain-mismatch', 'With --check-export, locate a mismatch without printing workflow values'),
        refusals=((lambda a: a.explain_mismatch and a.check_export is None, "--explain-mismatch requires --check-export"),),
    ),
    command('run', 'Run a Workflow DSL JSON file',
        WORKFLOW, *LOCAL, CREDENTIAL_FILE, CONNECTOR_FIXTURE, CONNECTOR_CONFIG),
    command('resume-from-checkpoint', 'Resume a fenced, replayable DSL 0.3 checkpoint',
        RUN_ID, STATE_DIR, CREDENTIAL_FILE, path_arg('--connector-fixture'), CONNECTOR_CONFIG),
    command('resume', 'Resume a waiting run',
        RUN_ID, *LOCAL, CREDENTIAL_FILE, REJECT,
        path_arg(
            '--reviewed-bundle-summary', metavar='FILE',
            help='Decide only the waiting local Bundle gate in this summary; print a new summary',
        ),
        exclusive(
            flag('--outcome-only', 'Read the decision at the reviewed Bundle gate without submitting it again'),
            flag('--dry-run', 'Compare both routes up to the next approval, without deciding'),
        ),
        format_arg('Format a --dry-run preview (default: json)', default=None),
        flag('--http-request-checks',
             "With --dry-run, check this gate's HTTP configurations and mappings against saved input"),
        flag('--require-ready-http-request',
             'Submit a reviewed decision only if local HTTP checks pass on its selected branch'),
        CONNECTOR_FIXTURE, CONNECTOR_CONFIG,
        refusals=(
            (lambda a: a.outcome_only and a.reviewed_bundle_summary is None,
             "--outcome-only requires --reviewed-bundle-summary for a standalone run"),
            (lambda a: a.dry_run and a.reviewed_bundle_summary is None, "--dry-run requires --reviewed-bundle-summary"),
            (lambda a: a.format is not None and not a.dry_run, "--format requires --dry-run for a standalone resume"),
            (lambda a: a.http_request_checks and not a.dry_run, "--http-request-checks requires --dry-run for a standalone resume"),
            (lambda a: a.require_ready_http_request and a.reviewed_bundle_summary is None,
             "--require-ready-http-request requires --reviewed-bundle-summary"),
            (lambda a: a.require_ready_http_request and a.dry_run,
             "use --http-request-checks for --dry-run; --require-ready-http-request guards a decision"),
        ),
    ),
    command('runs', 'List local runs', *LOCAL, RUN_LIMIT,
        operation=local('executor', 'list_runs')),
    command('show', 'Show a local run detail',
        RUN_ID, *LOCAL,
        exclusive(
            flag('--bundle-summary', "Read only the saved Bundle run's status, counts and provenance"),
            flag('--http-results', 'Read saved HTTP response and assertion outcomes without business data'),
            arg(
                '--gate-trace', type=_expected_waiting_sequence_arg, metavar='WAITING_SEQUENCE',
                help='Trace recorded connector attempts for this exact decision, up to the next gate or stop',
            ),
            flag('--list-gates',
                 "Find the waiting-event numbers and recorded choices of this run's gate visits"),
        ),
        arg(
            '--before-waiting-sequence', type=_expected_waiting_sequence_arg, metavar='N',
            help='With --list-gates, list older visits strictly before event N',
        ),
        format_arg('Format --http-results, --gate-trace or --list-gates (default: json)', default=None),
        refusals=(
            (lambda a: a.before_waiting_sequence is not None and not a.list_gates,
             "--before-waiting-sequence requires --list-gates"),
            (lambda a: a.format is not None and not (a.http_results or a.gate_trace or a.list_gates),
             "--format requires --http-results, --gate-trace or --list-gates for show"),
        ),
    ),
    command('publish', 'Publish an immutable Workflow DSL version',
        WORKFLOW, *LOCAL, EXPECTED_CANDIDATE_CHECKSUM),
    command('deprecate', 'Deprecate a published workflow version', WORKFLOW_ID, VERSION, *LOCAL,
        operation=local('control', 'deprecate_workflow', 'workflow_id', 'version')),
    command('promote', 'Point a stable alias at a published workflow version',
        WORKFLOW_ID, VERSION, ALIAS, EXPECTED_CURRENT_VERSION, *LOCAL,
        operation=local('control', 'promote_workflow', 'workflow_id', 'version')),
    command('workflows', 'List published workflow versions',
        *LOCAL, arg('--limit', type=int, help='Return a compact redacted inventory window (1-100)')),
    command('workflow-artifacts', 'Inspect published workflow registry and artifact consistency', *LOCAL,
        operation=local('control', 'inspect_workflow_artifacts')),
    command('workflow', 'Show a published workflow version', WORKFLOW_ID, VERSION, *LOCAL,
        operation=local('control', 'get_workflow', 'workflow_id', 'version')),
    command('workflow-diff', 'Compare two published workflow versions without printing values',
        WORKFLOW_ID, FROM_VERSION, TO_VERSION, *LOCAL,
        operation=local('control', 'diff_workflow_versions', 'workflow_id', 'from_version', 'to_version')),
    command('run-published', 'Run a published workflow version', WORKFLOW_ID, VERSION, *LOCAL, CREDENTIAL_FILE,
        operation=local('control', 'run_published_workflow', 'workflow_id', 'version')),
    command('trigger', 'Trigger a published workflow through the local API',
        WORKFLOW_ID, VERSION, *LOCAL,
        arg('--source', default='local-cli'),
        arg('--idempotency-key', default=''),
        path_arg('--input', help='JSON object with trigger input metadata'),
        CREDENTIAL_FILE,
    ),
    command('schedule-add', 'Add or replace a local schedule definition', SCHEDULE, *LOCAL,
        operation=local('schedules', 'add_schedule', 'schedule', json_files=('schedule',))),
    command('schedules', 'List local schedule definitions', *LOCAL, SCHEDULE_LIMIT),
    command('schedule-dispatches', 'List durable recurring-schedule dispatch records',
        *LOCAL, FILTER_SCHEDULE_ID, SCHEDULE_LIMIT,
        exclusive(
            flag('--dead-letters', 'List unacknowledged failed dispatches'),
            arg('--acknowledge', metavar='DISPATCH_ID', help='Acknowledge a failed dispatch'),
        ),
    ),
    command('schedule-dispatch-review', 'Record an explicit review of one uncertain recurring dispatch',
        DISPATCH_ID, EXPECTED_COMPLETED_AT, OUTCOME, STATE_DIR, SQLITE_ONLY,
        operation=local('schedules', 'review_uncertain_dispatch', 'dispatch_id')),
    command('schedule-dispatch-review-get', 'Read one persisted uncertain recurring dispatch review',
        DISPATCH_ID, STATE_DIR, SQLITE_ONLY,
        operation=local('schedules', 'get_dispatch_review', 'dispatch_id')),
    command('schedule-enable', 'Enable a durable recurring schedule', SCHEDULE_ID, STATE_DIR, SQLITE_ONLY,
        operation=local('schedules', 'set_recurring_enabled', 'schedule_id', enabled=True)),
    command('schedule-disable', 'Disable a durable recurring schedule', SCHEDULE_ID, STATE_DIR, SQLITE_ONLY,
        operation=local('schedules', 'set_recurring_enabled', 'schedule_id', enabled=False)),
    command('schedule-run-due', 'Run due local schedules through the trigger boundary',
        *LOCAL,
        arg('--now', required=True, help='ISO-8601 timestamp used for deterministic due checks'),
        arg('--max-items', type=int, help='Process at most this many due schedules (1-100)'),
        CREDENTIAL_FILE,
        operation=local('schedules', 'run_due', 'now'),
    ),
    command('webhook-server', 'Serve local webhook requests for published workflow triggers',
        HOST, PORT, *LOCAL, CREDENTIAL_FILE, ONCE),
    command('ui', 'Serve the static authoring and control-plane UI on loopback',
        HOST,
        arg('--port', type=int, default=4173),
        ONCE,
        arg('--service-url', help='Optional service origin for the read-only live control snapshot proxy'),
        path_arg(
            '--auth-token-file',
            help='Owner-only service Bearer token file used only by the live snapshot proxy',
        ),
    ),
    command('service', 'Run the validated self-hosted single-tenant service boundary', CONFIG),
    command('service-doctor', 'Check self-hosted service readiness without starting it',
        CONFIG,
        format_arg('Show JSON (default) or a terminal checklist'),
        operation=local('service_doctor', 'diagnose_service', 'config', success=('status', 'ready'), renderer=('service_doctor', 'render_service_doctor_text'))),
    command('sqlite-lock-probe', 'Run an advisory SQLite concurrency probe using disposable synthetic data',
        arg(
            '--iterations', type=sqlite_probe_iterations,
            help='Iterations per worker for the mixed-mode probe (default: 1000)',
        ),
        flag('--wal-read', 'Compare cold WAL access and a live read-only snapshot'),
        path_arg('--temp-dir', help='Existing writable parent for the disposable database'),
        refusals=((lambda a: a.wal_read and a.iterations is not None, "--iterations cannot be used with --wal-read"),),
    ),
    command('service-go-live-check', 'Compose local Doctor, service probe, and protected operational readiness',
        CONFIG, OPTIONAL_SERVICE_URL, OPTIONAL_AUTH_TOKEN_FILE,
        format_arg('Show JSON (default) or an operator checklist'),
        flag('--configured-instance', 'Check the configured local address, token, and running workspace'),
        flag('--require-clean-run-audit',
             'Require complete run audit coverage on the matched local SQLite workspace'),
        flag('--require-recurring-dispatch-held',
             'Require the matched running process to confirm recurring dispatch is held'),
        flag('--verify-lark-tenant-credential',
             'Explicitly perform one value-free Feishu China credential preflight after local Doctor passes'),
        refusals=(
            (lambda a: a.require_clean_run_audit and not a.configured_instance,
             "--require-clean-run-audit requires --configured-instance"),
            (lambda a: a.require_recurring_dispatch_held and not a.configured_instance,
             "--require-recurring-dispatch-held requires --configured-instance"),
            (lambda a: a.configured_instance and (a.service_url is not None or a.auth_token_file is not None),
             "--configured-instance cannot be combined with --service-url or --auth-token-file"),
            (lambda a: not a.configured_instance and (a.service_url is None or a.auth_token_file is None),
             "supply both --service-url and --auth-token-file, or use --configured-instance"),
        ),
    ),
    command(
        'service-lark-tenant-credential-check', 'Explicitly validate configured Feishu China tenant credentials',
        CONFIG,
        operation=local('tenant_credentials', 'check_lark_tenant_credential', 'config', success=('status','ready'))),
    command('service-init', 'Create a secure non-overwriting self-hosted service workspace',
        ROOT, HOST, PORT,
        arg('--lark-app-id', help='Optional Feishu China App ID; requires --lark-app-secret-handle'),
        arg(
            '--lark-app-secret-handle',
            help='Private credential filename containing the Feishu App Secret; never accepts its value',
        ),
        arg(
            '--http-allowed-origin', dest='http_allowed_origins', action='append', metavar='ORIGIN',
            help='Allow one exact built-in HTTP origin; repeat for multiple origins',
        ),
        operation=local('service_bootstrap', 'initialize_service_workspace', 'root')),
    command('service-token-rotate', 'Atomically rotate the local self-hosted service ingress token', CONFIG),
    command('systemd-unit', 'Write a hardened non-overwriting Linux systemd service unit',
        CONFIG, OUTPUT_PATH,
        arg('--service-user', required=True),
        arg('--service-group'),
        path_arg('--executable', required=True),
        operation=local('systemd_service', 'write_systemd_service_unit', 'config', 'output')),
    command('quickstart', 'Create a secure service workspace with one waiting example workflow',
        ROOT, HOST, PORT,
        exclusive(
            path_arg(
                '--skill', help='Optional local SKILL.md to compile into the new controlled workspace',
            ),
            arg(
                '--example', type=_bundled_example_name, metavar='NAME',
                help=(
                    'Use a bundled Skill by name; try approval-flow without input, or list names with '
                    'example-skill'
                ),
            ),
        ),
        exclusive(
            path_arg('--input', help='Non-secret JSON object for the initial controlled run'),
            INPUT_STDIN,
        ),
        flag('--dry-run', 'Preview input and mapping readiness without creating a workspace'),
        flag('--show-preview-checksum',
             'With --dry-run, bind a ready preview to its Skill, compiled DSL, input and workspace settings'),
        arg(
            '--expected-preview-checksum', type=_preview_checksum_arg, metavar='SHA256',
            help='Initialize only the first run matching the reviewed quickstart preview',
        ),
        format_arg('Show JSON (default) or a guided terminal handoff'),
        flag('--execution-notes', 'Explain built-in node behavior; requires --dry-run --format text'),
        refusals=(
            (lambda a: a.execution_notes and not (a.dry_run and a.format == "text"),
             "--execution-notes requires --dry-run --format text"),
            (lambda a: a.show_preview_checksum and not a.dry_run, "--show-preview-checksum requires --dry-run"),
            (lambda a: a.expected_preview_checksum is not None and a.dry_run,
             "--expected-preview-checksum is for initialization, not --dry-run"),
        ),
    ),
    command('backup', 'Create a verified offline backup of self-hosted SQLite state',
        REQUIRED_STATE_DIR, OUTPUT_DIR_FLAG,
        flag('--online', 'Snapshot a running unified SQLite database'),
        flag('--include-workspace-files', 'Include offline local schedules and connector inventory'),
        operation=local('backup', 'create_state_backup', 'state_dir', 'output_dir'),
    ),
    command('backup-readiness', 'Check local SQLite backup readiness without starting the service',
        REQUIRED_STATE_DIR,
        format_arg('Show JSON (default) or offline backup guidance', choices=('json', 'text')),
    ),
    command('backup-verify', 'Verify a self-hosted SQLite state backup', BACKUP_DIR,
        operation=local('backup', 'verify_state_backup', 'backup_dir')),
    command('backup-list', 'List bounded local SQLite backup integrity summaries',
        PARENT_DIR,
        arg('--limit', type=int, default=100, help='Return the newest backup summaries (1-1000; default 100)'),
        operation=local('backup', 'list_state_backups', 'parent_dir'),
    ),
    command('backup-retention-plan', 'Plan bounded local backup expiration without deleting backups',
        POLICY, PARENT_DIR,
        arg('--limit', type=int, default=1000, help='Inspect up to 1000 backup sets; truncation blocks the plan'),
        operation=local('backup', 'build_backup_retention_plan', 'parent_dir', 'policy', json_files=('policy',)),
    ),
    command('restore', 'Restore a verified backup into a new state directory',
        BACKUP_DIR, REQUIRED_STATE_DIR,
        flag('--require-clean-run-audit', 'Publish only if every staged SQLite run matches its audit counts'),
    ),
    command('state-import-json', 'Import JSON into a new unified workspace', REQUIRED_STATE_DIR, OUTPUT_DIR_FLAG,
        operation=local('persistence.json_exchange', 'import_json', 'state_dir', 'output_dir')),
    command('state-export-json', 'Export a stopped unified workspace as JSON', REQUIRED_STATE_DIR, OUTPUT_DIR_FLAG,
        operation=local('persistence.json_exchange', 'export_json', 'state_dir', 'output_dir')),
    command('state-upgrade-plan', 'Inspect whether self-hosted SQLite state requires an upgrade',
        REQUIRED_STATE_DIR, operation=local('migration', 'inspect_state_upgrade', 'state_dir')),
    command('state-upgrade', 'Back up and copy legacy SQLite state into the current layout',
        REQUIRED_STATE_DIR, OUTPUT_DIR_FLAG, BACKUP_DIR, operation=local('migration', 'upgrade_state', 'state_dir', 'output_dir', 'backup_dir')),
    command('state-retention-plan', 'Inspect aggregate data eligible for copy-on-write retention',
        POLICY, REQUIRED_STATE_DIR, operation=local('retention', 'inspect_state_retention', 'state_dir', 'policy', json_files=('policy',))),
    command('state-retention-apply', 'Prune eligible records or publish a retained SQLite copy',
        POLICY, exclusive(path_arg('--state-dir'), path_arg('--config'), required=True),
        exclusive(
            path_arg('--output-dir'),
            flag('--online', 'Prune the live workspace in batches'),
            required=True,
        ),
    ),
    command('resume-published', 'Resume a waiting published run',
        RUN_ID, *LOCAL, CREDENTIAL_FILE, REJECT,
        flag('--require-ready-http-request',
             'Refuse the selected branch before deciding if its saved-input HTTP checks fail (requires SQLite and the observed waiting sequence)'),
        flag('--outcome-only',
             'Look up the recorded decision for an observed SQLite waiting event without deciding'),
        flag('--summary', 'Print only a fixed, value-free result status after a successful decision'),
        arg(
            '--expected-waiting-sequence', type=_expected_waiting_sequence_arg,
            help='Require the reviewed one-based human_gate_waiting event position (1-1000000000)',
        ),
        refusals=(_DECISION_SEQUENCE,
                  (lambda a: a.outcome_only and a.storage != "sqlite", "--outcome-only requires --storage sqlite for a local run"),
                  (lambda a: a.require_ready_http_request and (a.storage != "sqlite" or a.expected_waiting_sequence is None),
                   "--require-ready-http-request requires --storage sqlite and --expected-waiting-sequence")),
    ),
    command('cancel-run', 'Request idempotent cancellation of a published run', RUN_ID, STATE_DIR, SQLITE_ONLY),
    command('service-resume', 'Approve or reject one waiting run through the authenticated service',
        RUN_ID, *REMOTE, REJECT, FORM_FILE, WAIT_MS,
        flag('--outcome-only',
             'Look up the recorded decision for the observed waiting event without submitting one'),
        arg(
            '--expected-waiting-sequence', type=_expected_waiting_sequence_arg,
            help='Require the observed human_gate_waiting sequence from service-show (1-1000000000)',
        ),
        refusals=(_DECISION_SEQUENCE,),
    ),
    command('service-cancel', 'Request cooperative cancellation through the authenticated service',
        RUN_ID, *REMOTE,
        operation=remote('post_run_cancel', 'run_id')),
    command('service-show', 'Show one redacted run detail through the authenticated service',
        RUN_ID,
        arg('--detail-version', choices=('0.1.0', '0.2.0'), help='Require this version of the run detail report'),
        *REMOTE, description='Show the latest run detail. For earlier numbered events, use service-run-events.',
        operation=remote('fetch_run_detail', 'run_id'),
    ),
    command('service-run-events', 'Read a page of redacted events for one run',
        RUN_ID, *REMOTE,
        arg('--limit', type=_positive_page_decimal, default=25, help='Events per page (1–50; default 25)'),
        arg(
            '--before-sequence', type=_positive_page_decimal,
            help='Read events strictly before this run event number',
        ),
        JSON_FORMAT,
        flag('--explain-stop',
             'Include a recorded runtime deadline or visit limit if this page contains the final failure'),
    ),
    command('service-approval-review', 'Show guarded decision commands from authenticated run evidence',
        RUN_ID, *REMOTE, FORM_FILE, TEXT_FORMAT),
    command('service-job', 'Read the state and receipt of a durable service job', arg('job_id'), *REMOTE,
        operation=local('sdk', 'job', 'job_id')),
    command('service-signal', 'Deliver a named signal to an observed waiting run',
        RUN_ID, *REMOTE, arg('--signal', required=True), path_arg('--payload-file', metavar='FILE'),
        arg('--expected-waiting-sequence', required=True, type=_expected_waiting_sequence_arg), WAIT_MS),
    command('service-resume-from-checkpoint', 'Submit a durable restart for an interrupted run', RUN_ID, *REMOTE, WAIT_MS,
        operation=local('sdk', 'resume_from_checkpoint', 'run_id', optional=('wait_ms',))),
    service_query('runs', 'run_list',
                  'List bounded redacted run summaries through the authenticated service'),
    service_query('run-page', 'run_page',
                  'List filtered cursor-paged redacted runs through the authenticated service',
                  options=(arg('--status', default=''), FILTER_WORKFLOW_ID, CURSOR, MAX_ITEMS)),
    service_query('recurring-schedules', 'recurring_schedule_list',
                  'List bounded recurring schedules through the authenticated service'),
    service_query('recurring-schedule-get', 'recurring_schedule_edit_state',
                  'Read one redacted recurring schedule and its edit revision', SCHEDULE_ID),
    service_query('recurring-schedule-update-receipt', 'recurring_schedule_update_receipt',
                  'Read a recent schedule update outcome without writing', arg('operation_id')),
    command(
        'service-recurring-dispatches',
        'List bounded recurring dispatch evidence through the authenticated service', *REMOTE, FILTER_SCHEDULE_ID,
        operation=remote('fetch_recurring_schedule_dispatches', 'schedule_id'),
    ),
    service_query('recurring-dispatch-page', 'recurring_schedule_dispatch_page',
                  'Page recurring dispatch evidence through the authenticated service',
                  options=(FILTER_SCHEDULE_ID, CURSOR, MAX_ITEMS)),
    command(
        'service-recurring-dispatch-review',
        'Record an explicit review of one uncertain recurring dispatch through the authenticated service',
        DISPATCH_ID, EXPECTED_COMPLETED_AT, OUTCOME, *REMOTE,
        operation=remote('post_recurring_schedule_dispatch_review', 'dispatch_id'),
    ),
    service_query('recurring-dispatch-review-get', 'recurring_schedule_dispatch_review',
                  'Read one persisted uncertain recurring dispatch review through the authenticated service', DISPATCH_ID),
    service_query('recurring-dispatch-find-run', 'recurring_dispatch_run_review',
                  'Find an existing recurring dispatch run without retrying', DISPATCH_ID,
                  options=(format_arg('Show JSON (default) or read-only recovery guidance'),),
                  renderer=('triggers', 'render_recurring_dispatch_run_review_text')),
    service_query('workflow-artifacts', 'workflow_artifact_report',
                  'Inspect bounded workflow artifact consistency through the authenticated service'),
    service_query('backup-readiness', 'backup_readiness',
                  'Check offline SQLite backup readiness through the authenticated service'),
    service_query('backup-inventory', 'backup_inventory',
                  'List bounded redacted offline backups through the authenticated service',
                  options=(MAX_ITEMS,)),
    service_query('backup-inventory-page', 'backup_inventory_page',
                  'Page redacted offline backups through the authenticated service',
                  options=(CURSOR, MAX_ITEMS)),
    service_query('retention-readiness', 'retention_readiness',
                  'Check retention policy readiness through the authenticated service', POLICY,
                  json_files=('policy',)),
    service_query('backup-retention-plan', 'backup_retention_plan',
                  'Plan bounded remote backup expiration without deleting backups', POLICY,
                  json_files=('policy',)),
    service_query('operational-readiness', 'operational_readiness',
                  'Show aggregate operational readiness through the authenticated service'),
    command('service-probe', 'Probe service health and readiness for deployment automation', SERVICE_URL),
    command('service-wait', 'Wait for service readiness for deployment cutover',
        exclusive(
            arg('--service-url', help='Explicit HTTPS or loopback HTTP origin'),
            path_arg('--config', help='Read the loopback target from a local service configuration'),
            required=True,
        ),
        arg(
            '--timeout-seconds', type=float, default=60.0,
            help='Readiness wait budget (up to 300 seconds; default: 60; 0 runs one probe)',
        ),
        arg(
            '--poll-interval-seconds', type=float, default=1.0,
            help='Delay between probes (greater than 0 through 10 seconds; default: 1)',
        ),
    ),
    service_query('audit-integrity', 'audit_integrity',
                  'Verify the SQLite audit chain through the authenticated service'),
    service_query('runtime-info', 'runtime_info',
                  'Show runtime version and compatibility metadata through the authenticated service'),
    service_query('workflows', 'workflow_inventory',
                  'List bounded published Workflow DSL versions through the authenticated service'),
    service_query('workflow-diff', 'workflow_diff',
                  'Compare two published Workflow DSL versions through the authenticated service', WORKFLOW_ID, FROM_VERSION, TO_VERSION),
    service_query('workflow-explain', 'workflow_explanation',
                  'Show a bounded, value-free execution plan through the authenticated service', WORKFLOW_ID, VERSION),
    command('service-workflow-preflight', 'Check trigger input and mappings through the authenticated service',
        WORKFLOW_ID, VERSION, INPUT_FILE, JSON_FORMAT,
        exclusive(
            flag('--http-mapping-checks', 'Opt into detailed HTTP mapping checks'),
            HTTP_REQUEST_CHECKS,
        ),
        *REMOTE,
    ),
    *release_commands(),
    command(
        'service-workflow-promote',
        'Promote one published Workflow DSL version through the authenticated service', WORKFLOW_ID, VERSION,
        ALIAS, EXPECTED_CURRENT_VERSION, *REMOTE,
        operation=remote('post_workflow_promotion', 'workflow_id', 'version'),
    ),
    command(
        'service-workflow-deprecate',
        'Deprecate one published Workflow DSL version through the authenticated service', WORKFLOW_ID, VERSION,
        arg(
            '--expected-checksum', default='',
            help='Require the observed published artifact checksum before deprecation',
        ),
        arg(
            '--expected-alias', dest='expected_aliases', action='append',
            help='Require the observed alias set before deprecation; repeat for multiple aliases',
        ),
        *REMOTE,
    ),
    command('service-trigger', 'Trigger one published workflow through the authenticated service',
        WORKFLOW_ID, VERSION, *REMOTE,
        arg(
            '--idempotency-key', required=True,
            help='Stable retry key; required to prevent duplicate remote runs',
        ),
        arg('--source', default='service-cli'),
        path_arg('--input', help='JSON object with bounded non-secret trigger input metadata'),
        exclusive(
            flag('--require-ready-input',
                 'Check input and HTTP mappings for the exact published version before triggering'),
            flag('--require-ready-http-request',
                 'Check input, mappings, and HTTP request configuration for the exact published version before triggering'),
            flag('--receipt-only', 'Look up a matching saved receipt without starting or replaying a run'),
            flag('--find-run', 'Find an existing run bound to the original trigger without executing it'),
        ),
        format_arg('Show JSON (default) or read-only guidance with --find-run'),
        refusals=((lambda a: a.format == "text" and not a.find_run, "--format text requires --find-run for service-trigger"),),
    ),
    *(command("service-schedule-" + action, action.title() + " one recurring schedule through the authenticated service",
              SCHEDULE_ID, EXPECTED_NEXT_RUN_AT, EXPECTED_REVISION, OPERATION_ID, *REMOTE,
              operation=remote("post_recurring_schedule_state", "schedule_id",
                               optional=("expected_next_run_at", "expected_revision", "operation_id"), enabled=enabled))
      for action, enabled in (("enable", True), ("disable", False))),
    command(
        'service-recurring-schedule-add',
        'Create or replay one recurring schedule through the authenticated service', SCHEDULE, *REMOTE,
        operation=remote('post_recurring_schedule_create', 'schedule', json_files=('schedule',)),
    ),
    schedule_edit_command("update", "put_recurring_schedule_update",
                          "Update one recurring schedule without resetting dispatch progress",
                          "prevents stale updates from overwriting progress", SCHEDULE),
    schedule_edit_command("patch", "patch_recurring_schedule",
                          "Patch recurring schedule fields or repair an unusable key prefix without replacing input",
                          "prevents stale patches from overwriting progress",
                          path_arg("schedule", help="JSON object with repair_key_prefix alone, or safe schedule fields: "
                                   "workflow_id, version, starts_at, interval_seconds, missed_run_policy, enabled")),
    schedule_edit_command("delete", "delete_recurring_schedule",
                          "Retire one disabled recurring schedule through the authenticated service",
                          "prevents stale deletion from removing a changed schedule", guards=(EXPECTED_REVISION,)),
    command(
        'service-support-bundle', 'Write a bounded redacted support bundle through the authenticated service',
        *REMOTE, OUTPUT_PATH,
    ),
    command('service-audit-consistency', 'Inspect run/audit consistency through the authenticated service',
        *REMOTE,
        exclusive(
            arg('--run-id', default='', help='Inspect one run when the global bounded report is truncated'),
            flag('--summary', 'Print only coverage and audit difference counts, without run identifiers'),
            flag('--page', 'Inspect a bounded page ordered by run ID'),
            flag('--scan', 'Check multiple pages and report their combined coverage'),
        ),
        AUDIT_PAGE_SIZE,
        arg('--cursor', help='Continue a page with its returned next_cursor'),
        MAX_PAGES,
        refusals=_AUDIT_PAGE_CHECKS,
    ),
    service_query('audit-events', 'audit_events',
                  'List bounded redacted audit events through the authenticated service',
                  options=(MAX_ITEMS, CURSOR, FILTER_WORKFLOW_ID, WORKFLOW_VERSION, FILTER_RUN_ID, EVENT_TYPE)),
    command('control-runs', 'List control-plane run summaries', *LOCAL, RUN_LIMIT,
        operation=local('control', 'list_runs')),
    command('control-run-page', 'Page redacted run summaries from existing read-only SQLite state',
        STATE_DIR,
        arg('--status', default='', help='Filter by an exact run status'),
        arg('--workflow-id', default='', help='Filter by an exact workflow ID'),
        arg('--cursor', default='', help='Continue a page with the same filters'),
        arg('--max-items', type=int, default=100, help='Maximum page size (1-100)'),
        operation=local("dashboard", "build_local_run_page", "state_dir", errors="control"),
    ),
    command('control-run', 'Show a control-plane run detail',
        RUN_ID, *LOCAL,
        flag('--redacted',
             'Read bounded status and numbered events from existing SQLite state without business payloads'),
        operation=CommandModes("redacted", {
            True: local("dashboard", "build_local_run_review", "state_dir", "run_id", errors="control"),
            False: local("control", "get_run", "run_id"),
        }),
    ),
    command('approval-review', 'Show guarded decision commands for a reviewed local SQLite gate',
        RUN_ID, STATE_DIR, TEXT_FORMAT,
        flag('--show-effects', 'Include actions, attempt limits and next gates on both saved DSL branches'),
        flag('--http-request-checks',
             'Show effects and check reachable HTTP requests against saved input offline'),
    ),
    command('audit', 'List control plane audit events',
        *LOCAL, FILTER_WORKFLOW_ID,
        arg('--version', default=''),
        FILTER_RUN_ID, EVENT_TYPE,
        arg('--limit', type=int, help='Return only the newest matching events (1-1000)'),
        operation=local('control', 'list_audit_events'),
    ),
    command('audit-consistency', 'Compare durable run state with control-plane audit evidence',
        *LOCAL,
        exclusive(
            FILTER_RUN_ID,
            flag('--scan', 'Scan stopped SQLite state without initializing it'),
        ),
        AUDIT_PAGE_SIZE,
        arg('--cursor', help='Continue a scan with its returned next_cursor'),
        MAX_PAGES,
        refusals=(*_AUDIT_PAGE_CHECKS,
                  (lambda a: a.scan and a.storage != "sqlite", "offline run audit scan requires --storage sqlite")),
    ),
    command('audit-verify', 'Verify the SQLite audit evidence chain without printing events', *LOCAL,
        operation=local("control", "verify_audit_integrity", success=("status", "valid"), errors="plain")),
    command('audit-evidence', 'Export one bounded redacted audit page after SQLite chain verification',
        STATE_DIR, OUTPUT_PATH, MAX_ITEMS, FILTER_WORKFLOW_ID, WORKFLOW_VERSION, FILTER_RUN_ID, EVENT_TYPE,
        operation=local('audit_evidence', 'export_audit_evidence', 'state_dir', 'output')),
    command(
        'audit-evidence-verify', 'Validate one private bounded audit-evidence envelope without printing events',
        path_arg('path'),
        flag('--check-page-consistency',
             'Check first-page counts and cursor against the declared chain count; not a provenance proof'),
        operation=local('audit_evidence', 'verify_audit_evidence_file', 'path')),
    command('connectors', 'List connector manifests',
        STATE_DIR,
        path_arg(
            '--connector-fixture',
            help='Explicitly load one local connector fixture for manifest inspection',
        ),
        CONNECTOR_CONFIG,
    ),
    command('control-snapshot', 'Export a read-only control-plane snapshot for the local UI',
        path_arg('--state-dir'),
        STORAGE, OPTIONAL_SERVICE_URL, OPTIONAL_AUTH_TOKEN_FILE,
        arg('--max-items', type=int, help='Bound an offline snapshot to the newest items (1-1000)'),
        path_arg('-o', '--output'),
    ),
)

COMMANDS = {item.name: item for item in DECLARATIONS}
