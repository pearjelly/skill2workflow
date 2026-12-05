import json
import http.client
import os
import sys
import unittest
import urllib.error
import zipfile
from contextlib import ExitStack, closing, redirect_stderr
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from scripts import package_smoke
from tests.wheel_source_fixtures import seed_wheel_sources
from scripts.package_smoke import (
    REQUIRED_CONSOLE_COMMANDS,
    _inspect_wheel,
    _run,
    run_package_smoke,
)


class PackageSmokeTests(TestCase):
    def test_standalone_package_stages_are_silent_by_default(self):
        with TemporaryDirectory() as tmp, redirect_stderr(StringIO()) as log, \
                patch.object(package_smoke, '_create_package_venvs', side_effect=RuntimeError('synthetic stop')):
            with self.assertRaisesRegex(RuntimeError, '^synthetic stop$'):
                run_package_smoke(Path(__file__).resolve().parents[1], Path(tmp) / 'work')
            self.assertEqual(log.getvalue(), '')

    def test_installed_runtime_partitions_cover_the_actual_inventory_exactly_once(self):
        root = Path(__file__).resolve().parents[1]
        isolated = Path('/synthetic/isolation')
        observed = []

        def inventory(suite):
            ids = [test.id() for test in suite]
            observed.append(ids)
            return SimpleNamespace(testsRun=len(ids), skipped=[], wasSuccessful=lambda: True)

        for extra in ((), (0,), (1,)):
            with patch.object(package_smoke, '_run') as run:
                package_smoke._qualify_installed_http_execution_boundary(root, Path('installed-python'), isolated, *extra)
            command = run.call_args.args[0]
            self.assertEqual(command[:3], ['installed-python', '-I', '-c'])
            self.assertEqual(command[4:], [str(root), *(str(index) for index in extra)])
            self.assertEqual(run.call_args.kwargs['cwd'], isolated)
            with patch.object(sys, 'path', sys.path[:]), patch.object(sys, 'argv', command[3:]), \
                    patch.object(unittest, 'TextTestRunner') as runner, self.assertRaises(SystemExit) as status:
                runner.return_value.run.side_effect = inventory
                exec(command[3], {})
            self.assertEqual(status.exception.code, 0)

        complete, first, second = observed
        self.assertIn('bundle-export-dsl', REQUIRED_CONSOLE_COMMANDS)
        self.assertIn('tests.test_editor_export_check.EditorExportCheckTests.'
                      'test_hidden_connector_disagreement_fails_even_if_legacy_write_back_would_inherit', complete)
        self.assertIn('tests.test_reviewed_bundle_diff.ReviewedBundleDiffTests.'
                      'test_each_pin_digest_and_change_set_use_the_same_verified_read', complete)
        self.assertIn('tests.test_bundle_publication.BundlePublicationTests.'
                      'test_simultaneous_default_deliveries_publish_one_complete_verified_archive', complete)
        self.assertIn('tests.test_bundle_export_dsl.BundleDslExportTests.'
                      'test_verified_noncanonical_bytes_and_pin_come_from_one_read', complete)
        self.assertGreater(len(complete), 100)
        self.assertEqual(len(complete), len(set(complete)))
        self.assertEqual(first, complete[::2])
        self.assertEqual(second, complete[1::2])
        self.assertFalse(set(first).intersection(second))
        self.assertCountEqual(first + second, complete)

    def test_installed_runtime_partition_refuses_missing_or_skipped_results(self):
        root = Path(__file__).resolve().parents[1]
        with patch.object(package_smoke, '_run') as run:
            package_smoke._qualify_installed_http_execution_boundary(root, Path('installed-python'), root, 0)
        command = run.call_args.args[0]
        for missing, skipped in ((1, []), (0, ['skipped'])):
            with self.subTest(missing=missing, skipped=skipped), patch.object(sys, 'path', sys.path[:]), \
                    patch.object(sys, 'argv', command[3:]), patch.object(unittest, 'TextTestRunner') as runner, \
                    self.assertRaises(SystemExit) as status:
                runner.return_value.run.side_effect = lambda suite, missing=missing, skipped=skipped: SimpleNamespace(
                    testsRun=suite.countTestCases() - missing, skipped=skipped, wasSuccessful=lambda: True,
                )
                exec(command[3], {})
            self.assertEqual(status.exception.code, 1)

    def test_installed_http_assertions_require_all_numeric_journey_cases(self):
        root, isolated = Path('/synthetic/repository'), Path('/synthetic/isolation')
        executable = Path('/synthetic/installed/skill2workflow')
        with patch('scripts.package_smoke._run', return_value=json.dumps(
                {'ok': True, 'installed': True, 'cases_verified': 10, 'precision_refusals_verified': 3})) as run:
            self.assertTrue(package_smoke._qualify_installed_http_assertions(root, executable, isolated))
        self.assertEqual(run.call_args.args[0][1:],
                         [str(root / 'scripts/http_assertion_smoke.py'), '--executable', str(executable)])
        self.assertEqual(run.call_args.kwargs['cwd'], isolated)
        for count in (2, 8, 10):
            with patch('scripts.package_smoke._run', return_value=json.dumps(
                    {'ok': True, 'installed': True, 'cases_verified': count})):
                with self.assertRaisesRegex(RuntimeError, '^installed HTTP assertion qualification failed$'):
                    package_smoke._qualify_installed_http_assertions(root, executable, isolated)

    def test_installed_ui_cursor_qualification_uses_isolated_interpreter(self):
        root, isolated = Path('/synthetic/repository'), Path('/synthetic/isolation')
        with patch('scripts.package_smoke._run', return_value='') as run:
            self.assertTrue(package_smoke._qualify_installed_ui_cursor_boundary(root, Path('installed-python'), isolated))
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ['installed-python', '-I', '-c'])
        self.assertEqual(command[-1], str(root))
        for name in ('test_live_run_page_cursor_matches_service_length_without_relaxing_audit',
                     'test_live_run_page_proxy_forwards_service_generated_long_cursor_unchanged',
                     'test_live_run_page_cursor_parser_accepts_only_one_opaque_cursor',
                     'test_live_audit_page_cursor_parser_accepts_only_one_opaque_cursor'):
            self.assertTrue(name in command[3], 'installed CLI startup case missing: ' + name)
        self.assertEqual(run.call_args.kwargs['cwd'], isolated)

    def test_installed_skill_comment_qualification_uses_isolated_interpreter(self):
        root, isolated = Path('/synthetic/repository'), Path('/synthetic/isolation')
        with patch('scripts.package_smoke._run', return_value='') as run:
            self.assertTrue(package_smoke._qualify_installed_skill_comment_boundary(root, Path('installed-python'), isolated))
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ['installed-python', '-I', '-c'])
        self.assertEqual(command[-1], str(root))
        self.assertIn('test_standalone_html_comment_blocks_do_not_create_workflow_steps_or_hints', command[3])
        self.assertIn('test_adjacent_standalone_comments_cannot_expose_later_hidden_steps', command[3])
        self.assertIn('test_standalone_comment_trailing_text_is_refused_without_disclosure', command[3])
        self.assertIn('test_html_comment_compile_boundary_is_value_free_and_compatible', command[3])
        self.assertIn('test_list_prefixed_html_comments_are_not_steps_or_guidance', command[3])
        self.assertIn('test_list_comment_compile_boundary_is_value_free_and_compatible', command[3])
        self.assertIn('test_inline_comment_compile_boundary_is_value_free', command[3])
        self.assertIn('test_comment_diagnostics_are_opt_in_bounded_and_source_free', command[3])
        self.assertEqual(run.call_args.kwargs['cwd'], isolated)

    def test_installed_release_preflight_qualification_uses_isolated_interpreter(self):
        root, isolated = Path('/synthetic/repository'), Path('/synthetic/isolation')
        with patch('scripts.package_smoke._run', return_value='') as run:
            self.assertTrue(package_smoke._qualify_installed_release_preflight(root, Path('installed-python'), isolated))
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ['installed-python', '-I', '-c'])
        self.assertEqual(command[-1], str(root))
        self.assertIn('test_skipped_checks_are_visibly_partial_and_optionally_fail_closed', command[3])
        self.assertIn('test_git_stdout_limit_is_byte_bounded_and_fails_closed', command[3])
        self.assertIn('test_git_output_is_drained_in_bounded_chunks_after_overflow', command[3])
        self.assertIn('test_git_failures_do_not_echo_private_output', command[3])
        self.assertIn('test_git_runner_discards_stderr_but_retains_status_stdout', command[3])
        self.assertIn('test_git_runner_preserves_fallback_without_posix_group_support', command[3])
        self.assertIn('test_fail_on_skipped_keeps_complete_pass_and_failed_preflight_status', command[3])
        self.assertIn('test_tag_check_fails_closed_on_local_git_errors_before_remote_query', command[3])
        self.assertIn('test_verification_failures_do_not_echo_child_output', command[3])
        self.assertIn('test_default_verification_runner_discards_large_child_output', command[3])
        self.assertIn('test_release_preflight_uses_discarding_runner_for_real_verification', command[3])
        self.assertIn('test_git_timeout_reaps_owned_process_group_even_after_parent_exits', command[3])
        self.assertIn('test_git_remote_timeout_against_real_unresponsive_loopback', command[3])
        self.assertIn('test_release_preflight_checks_real_local_and_remote_git_tags', command[3])
        self.assertIn('test_git_late_success_is_not_reported_as_pass_and_reaped_pid_is_not_signaled', command[3])
        self.assertIn('test_unconfirmed_git_cleanup_stops_release_before_verification', command[3])
        self.assertEqual(run.call_args.kwargs['cwd'], isolated)

    def test_installed_trigger_recovery_qualification_uses_isolated_interpreter(self):
        root, isolated = Path('/synthetic/repository'), Path('/synthetic/isolation')
        with patch('scripts.package_smoke._run', return_value='') as run:
            self.assertTrue(package_smoke._qualify_installed_trigger_recovery_boundary(root, Path('installed-python'), isolated))
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ['installed-python', '-I', '-c'])
        self.assertEqual(command[-1], str(root))
        self.assertIn('from tests.test_guarded_service_trigger import GuardedServiceTriggerTests', command[3])
        self.assertIn('suite.addTests(guarded_triggers)', command[3])
        self.assertIn('from tests.test_trigger_receipt_review import TriggerReceiptReviewTests', command[3])
        self.assertIn('suite.addTests(receipt_reviews)', command[3])
        self.assertIn('from tests.test_trigger_outcome_recovery import TriggerOutcomeRecoveryTests', command[3])
        self.assertIn('suite.addTests(outcome_reviews)', command[3])
        self.assertIn('from tests.test_trigger_run_review import TriggerRunReviewTests', command[3])
        self.assertIn('suite.addTests(run_reviews)', command[3])
        self.assertIn('from tests.test_recurring_dispatch_run_recovery import RecurringDispatchRunRecoveryTests', command[3])
        self.assertIn('suite.addTests(dispatch_reviews)', command[3])
        self.assertIn('from tests.test_schedule_trigger_key_admission import ScheduleTriggerKeyAdmissionTests', command[3])
        self.assertIn('suite.addTests(key_admission)', command[3])
        self.assertIn('from tests.test_schedule_key_prefix_repair import ScheduleKeyPrefixRepairTests', command[3])
        self.assertIn('suite.addTests(key_repairs)', command[3])
        self.assertIn('from tests.test_recurring_schedule_revision import RecurringScheduleRevisionTests', command[3])
        self.assertIn('suite.addTests(schedule_revisions)', command[3])
        self.assertIn('from tests.test_recurring_schedule_write_lease import RecurringScheduleWriteLeaseTests', command[3])
        self.assertIn('suite.addTests(schedule_write_leases)', command[3])
        self.assertIn('from tests.test_recurring_schedule_update_receipt import RecurringScheduleUpdateReceiptTests', command[3])
        self.assertIn('suite.addTests(schedule_update_receipts)', command[3])
        self.assertIn('service-recurring-schedule-update-receipt', REQUIRED_CONSOLE_COMMANDS)
        self.assertIn('service-recurring-schedule-get', REQUIRED_CONSOLE_COMMANDS)
        self.assertIn('service-recurring-dispatch-find-run', REQUIRED_CONSOLE_COMMANDS)
        self.assertIn('backup-readiness', REQUIRED_CONSOLE_COMMANDS)
        for name in ('test_trigger_rejects_unencodable_input_and_metadata_without_disclosure',
                     'test_trigger_accepts_valid_international_utf8_unchanged',
                     'test_unencodable_webhook_input_is_rejected_before_control_plane',
                     'test_webhook_invalid_unicode_is_rejected_without_claiming_idempotency',
                     'test_webhook_rejects_corrupt_idempotency_receipt_without_exposing_it',
                     'test_webhook_alias_replays_after_incompatible_input_contract_promotion',
                     'test_sqlite_trigger_rejects_structurally_corrupt_receipts_without_second_http_effect',
                     'test_sqlite_valid_receipt_replays_legacy_unicode_and_whitespace_metadata',
                     'test_workflow_alias_promotion_resolves_triggers_and_pins_replays',
                     'test_sqlite_alias_lookup_and_promotion_skip_unrelated_versions',
                     'test_sqlite_alias_index_rolls_back_with_failed_promotion_audit',
                     'test_sqlite_alias_index_backfills_once_and_preserves_exact_and_ambiguous_resolution',
                     'test_sqlite_exact_precedence_and_alias_lookup_use_one_read_snapshot',
                     'test_local_backup_readiness_checks_real_lease_without_writing_state',
                     'test_local_backup_readiness_refuses_missing_or_damaged_state_and_handles_interrupt',
                     'test_local_backup_readiness_text_explains_real_lease_and_preserves_state',
                     'test_local_backup_readiness_text_retains_refusal_and_interrupt_exits',
                     'test_local_backup_readiness_explicit_json_and_legacy_text_keep_read_only_boundary',
                     'test_backup_never_recreates_database_removed_after_preflight',
                     'test_backup_preserves_a_claimed_but_unsaved_waiting_decision',
                     'test_backup_source_open_does_not_create_database_in_lock_or_copy_race',
                     'test_backup_rejects_source_replacement_even_when_database_bytes_match',
                     'test_backup_refuses_legacy_scheduler_appearing_during_copy',
                     'test_backup_refuses_source_layout_change_during_copy',
                     'test_backup_does_not_replace_destination_created_after_verification',
                     'test_restore_does_not_replace_destination_created_after_verification',
                     'test_created_backup_report_does_not_reopen_published_manifest',
                     'test_verified_backup_report_is_from_the_manifest_checked_not_a_second_read',
                     'test_backup_manifest_byte_limit_applies_to_create_verify_restore_and_inventory',
                     'test_bad_manifest_shape_and_ambiguous_json_do_not_break_inventory',
                     'test_backup_manifest_open_does_not_accept_replaced_file_or_block_on_fifo',
                     'test_backup_manifest_growth_is_bounded_during_the_read',
                     'test_restore_refuses_member_or_parent_link_replaced_after_verification',
                     'test_backup_member_open_cannot_block_on_a_fifo_replacement',
                     'test_restore_reads_at_most_one_extra_byte_if_a_member_grows_during_copy',
                     'test_undeclared_tree_entries_are_invalid_without_following_them',
                     'test_restore_rechecks_each_copied_file_and_remains_atomic_on_race',
                     'test_backup_inventory_page_is_authenticated_redacted_and_cursor_paged',
                     'test_apply_does_not_replace_destination_created_after_verification',
                     'test_upgrade_does_not_replace_destination_created_after_verification',
                     'test_alias_replay_ignores_new_input_contract_but_new_keys_still_validate',
                     'test_json_alias_trigger_still_validates_current_input_contract',
                     'test_validation_failure_rechecks_completed_claim_created_during_validation',
                     'test_waiting_deadline_scan_advances_past_future_deadlines_and_ignores_input_keys',
                     'test_deadline_sweep_does_not_decode_future_unrelated_or_already_audited_states',
                     'test_deadline_audit_recovery_advances_after_a_committed_batch_loses_audit',
                     'test_deadline_recovery_does_not_duplicate_an_existing_terminal_audit',
                     'test_deadline_repair_budget_survives_a_full_new_expiry_batch',
                     'test_deadline_repair_and_initial_publisher_share_terminal_evidence',
                     'test_sqlite_deadline_projection_backfills_once_and_follows_state_transitions',
                     'test_deadline_backlog_is_bounded_and_uses_only_eligible_index_rows',
                     'test_deadline_sweep_age_uses_monotonic_time_since_success',
                     'test_scheduler_deadline_cadence_and_success_signal_are_monotonic',
                     'test_deadline_expires_while_recurring_connector_is_still_in_flight',
                     'test_shutdown_drains_admitted_deadline_sweep_before_releasing_lease',
                     'test_deadline_admission_rejects_stale_generation_standby_and_shutdown',
                     'test_old_lease_probe_cannot_clear_new_scheduler_recovery',
                     'test_deadline_worker_start_failure_drains_started_workers_and_lease',
                     'test_trigger_idempotency_lookup_is_read_only_and_does_not_claim',
                     'test_trigger_idempotency_lookup_never_recreates_removed_database',
                     'test_oversized_trigger_receipts_are_rejected_before_python_decoding',
                     'test_trigger_receipt_at_byte_limit_remains_readable',
                     'test_service_startup_corrupt_stale_claim_releases_listener_and_lease_without_replay',
                     'test_standby_recovery_failure_stays_not_ready_and_releases_lease',
                     'test_shutdown_does_not_start_later_claims_in_admitted_batch',
                     'test_shutdown_batch_gate_prevents_second_real_http_effect',
                     'test_service_batch_stops_after_lease_takeover_during_real_http',
                     'test_service_batch_stops_after_renewal_error_during_real_http',
                     'test_service_old_batch_stays_fenced_after_same_process_reacquires',
                     'test_service_failed_lease_renewal_clears_recovery_admission',
                     'test_remote_recurring_create_rejects_corrupt_one_shot_name_collision',
                     'test_remote_recurring_create_serializes_with_local_one_shot_write',
                     'test_one_shot_retry_after_schedule_save_failure_respects_storage_boundary',
                     'test_manual_due_renews_lease_during_slow_http_trigger',
                     'test_manual_due_stops_after_losing_lease_during_http_trigger',
                     'test_manual_due_stops_when_lease_renewal_fails',
                     'test_manual_recurring_batch_stops_after_losing_lease_during_http_trigger',
                     'test_corrupt_one_shot_lookup_and_cross_kind_add_fail_closed',
                     'test_sqlite_cross_kind_creates_serialize_in_both_orders',
                     'test_cross_kind_lock_releases_on_failed_one_shot_write',
                     'test_corrupt_recurring_row_cannot_be_shadowed_by_one_shot_add',
                     'test_cross_kind_checks_keep_valid_lookup_and_one_shot_update_behavior',
                     'test_cross_kind_checks_do_not_treat_path_access_failure_as_absence',
                     'test_dangling_one_shot_link_blocks_cross_kind_collision',
                     'test_corrupt_one_shot_documents_fail_closed_without_source_details',
                     'test_corrupt_one_shot_schedule_cli_refuses_without_traceback',
                     'test_one_shot_fifo_or_swapped_file_fails_without_blocking',
                     'test_one_shot_fifo_write_or_swapped_file_fails_without_blocking',
                     'test_fifo_at_post_trigger_save_keeps_sqlite_receipt_for_manual_recovery',
                     'test_one_shot_write_preserves_inode_permissions_and_links',
                     'test_due_runner_releases_owned_lease_after_stale_recovery_failure',
                     'test_unadmitted_claim_preserves_previous_run_and_is_not_replayed',
                     'test_existing_recurring_retry_survives_historical_one_shot_collision',
                     'test_due_runner_recovery_failure_never_releases_new_owner_lease',
                     'test_due_runner_releases_lease_after_real_corrupt_stale_claim_then_recovers',
                     'test_unresolved_trigger_claim_blocks_one_shot_retry_without_second_effect',
                     'test_ascii_one_shot_id_at_default_key_byte_limit_runs_with_sqlite'):
            self.assertIn(name, command[3])
        self.assertEqual(run.call_args.kwargs['cwd'], isolated)

    def test_installed_http_execution_qualification_uses_isolated_interpreter(self):
        self.assertIn('explain', REQUIRED_CONSOLE_COMMANDS)
        self.assertIn('bundle-explain', REQUIRED_CONSOLE_COMMANDS)
        root, isolated = Path('/synthetic/repository'), Path('/synthetic/isolation')
        with patch('scripts.package_smoke._run', return_value='') as run:
            self.assertTrue(package_smoke._qualify_installed_http_execution_boundary(root, Path('installed-python'), isolated))
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ['installed-python', '-I', '-c'])
        self.assertEqual(command[-1], str(root))
        self.assertIn('test_http_protocol_and_invalid_url_errors_are_value_free', command[3])
        self.assertIn('test_retention_removes_timeout_projection_only_from_retained_copy', command[3])
        self.assertIn('test_opt_in_remote_http_preflight_is_bounded_read_only_and_versioned', command[3])
        self.assertIn('test_remote_detailed_preflight_explains_non_object_root_body', command[3])
        self.assertIn('test_detailed_preflight_redacts_undeclared_input_names_but_preserves_legacy_path', command[3])
        self.assertIn('test_http_preflight_schema_preserves_legacy_shape_and_codes', command[3])
        self.assertIn('test_preflight_text_escapes_controls_and_preserves_unicode_metadata', command[3])
        self.assertIn('from tests.test_explain import WorkflowExplanationTests', command[3])
        self.assertIn('from tests.test_execution_notes import ExecutionNotesTests', command[3])
        self.assertIn('from tests.test_cli_startup import CliStartupTests', command[3])
        self.assertTrue('from tests.test_workflow_structure import WorkflowStructureTests' in command[3],
                        'installed graph-shape checks missing')
        self.assertTrue('loadTestsFromTestCase(WorkflowStructureTests)' in command[3],
                        'installed graph-shape checks not admitted')
        self.assertTrue('from tests.test_workflow_metadata import WorkflowMetadataTests' in command[3],
                        'installed metadata checks missing')
        self.assertTrue('loadTestsFromTestCase(WorkflowMetadataTests)' in command[3],
                        'installed metadata checks not admitted')
        self.assertTrue('from tests.test_cli_publication_admission import CliPublicationAdmissionTests' in command[3],
                        'installed publication admission checks missing')
        self.assertTrue('loadTestsFromTestCase(CliPublicationAdmissionTests)' in command[3],
                        'installed publication admission checks not admitted')
        self.assertTrue('from tests.test_cli_json_files import CliJsonFileTests' in command[3],
                        'installed JSON file-boundary checks missing')
        self.assertTrue('loadTestsFromTestCase(CliJsonFileTests)' in command[3],
                        'installed JSON file-boundary checks not admitted')
        self.assertTrue('from tests.test_json_value_boundaries import JsonValueBoundaryTests' in command[3],
                        'installed finite JSON checks missing')
        self.assertTrue('loadTestsFromTestCase(JsonValueBoundaryTests)' in command[3],
                        'installed finite JSON checks not admitted')
        self.assertTrue('from tests.test_json_duplicate_admission import JsonDuplicateAdmissionTests' in command[3],
                        'installed unique JSON object checks missing')
        self.assertTrue('loadTestsFromTestCase(JsonDuplicateAdmissionTests)' in command[3],
                        'installed unique JSON object checks not admitted')
        self.assertTrue('from tests.test_http_json_admission import HttpJsonAdmissionTests' in command[3],
                        'installed HTTP JSON admission checks missing')
        self.assertTrue('loadTestsFromTestCase(HttpJsonAdmissionTests)' in command[3],
                        'installed HTTP JSON admission checks not admitted')
        self.assertIn('from tests.test_http_request_preflight import HttpRequestPreflightTests', command[3])
        self.assertIn('from tests.test_draft_release_preflight import DraftReleasePreflightTests', command[3])
        self.assertIn('from tests.test_guarded_workflow_publication import GuardedWorkflowPublicationTests', command[3])
        self.assertIn('from tests.test_configured_go_live import ConfiguredGoLiveTests', command[3])
        self.assertIn('http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ConfiguredGoLiveTests))',
                      command[3])
        self.assertIn('http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(GuardedWorkflowPublicationTests))',
                      command[3])
        self.assertIn('http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DraftReleasePreflightTests))',
                      command[3])
        self.assertIn('http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(HttpRequestPreflightTests))',
                      command[3])
        self.assertIn('http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(PreflightStdinTests))',
                      command[3])
        self.assertIn('http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(BundleHttpPreflightTests))',
                      command[3])
        self.assertIn('http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(BundleServiceReleaseTests))',
                      command[3])
        self.assertIn('http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ReviewedBundleTests))',
                      command[3])
        self.assertIn('http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(BundleExplainTests))',
                      command[3])
        self.assertIn('http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(WorkflowDiffValueTests))',
                      command[3])
        self.assertIn('http_json.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ExampleSkillTests))',
                      command[3])
        self.assertTrue('from tests.test_approval_concurrency import ApprovalConcurrencyTests' in command[3],
                        'installed approval concurrency checks missing')
        self.assertTrue('loadTestsFromTestCase(ApprovalConcurrencyTests)' in command[3],
                        'installed approval concurrency checks not admitted')
        self.assertTrue('from tests.test_approval_preconditions import ApprovalPreconditionTests' in command[3],
                        'installed observed-gate approval checks missing')
        self.assertTrue('loadTestsFromTestCase(ApprovalPreconditionTests)' in command[3],
                        'installed observed-gate approval checks not admitted')
        self.assertIn('from tests.test_console_approval_preconditions import ConsoleApprovalPreconditionTests', command[3])
        self.assertIn('loadTestsFromTestCase(ConsoleApprovalPreconditionTests)', command[3])
        self.assertIn('from tests.test_quickstart_approval_preconditions import QuickstartApprovalPreconditionTests', command[3])
        self.assertIn('loadTestsFromTestCase(QuickstartApprovalPreconditionTests)', command[3])
        self.assertIn('from tests.test_quickstart_handoff import QuickstartHandoffTests', command[3])
        self.assertIn('quickstart_guards.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(QuickstartHandoffTests))',
                      command[3])
        self.assertIn('from tests.test_quickstart_execution_notes import QuickstartExecutionNotesTests', command[3])
        self.assertIn('quickstart_guards.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(QuickstartExecutionNotesTests))',
                      command[3])
        self.assertIn('from tests.test_approval_review import ApprovalReviewTests', command[3])
        self.assertIn('loadTestsFromTestCase(ApprovalReviewTests)', command[3])
        self.assertIn('approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ApprovalEffectsTests))', command[3])
        self.assertIn('approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(GateTraceTests))', command[3])
        self.assertIn('approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(GateHistoryTests))', command[3])
        self.assertIn('approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ExecutionVisitLimitTests))', command[3])
        self.assertIn('approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DeadlineCheckpointTests))', command[3])
        self.assertIn('approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(RunEventPageTests))', command[3])
        self.assertIn('from tests.test_local_approval_lease import LocalApprovalLeaseTests', command[3])
        self.assertIn('approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(LocalApprovalLeaseTests))',
                      command[3])
        self.assertIn('from tests.test_service_approval_lease import ServiceApprovalLeaseTests', command[3])
        self.assertIn('approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ServiceApprovalLeaseTests))',
                      command[3])
        self.assertIn('from tests.test_cancellation_lease import CancellationLeaseTests', command[3])
        self.assertIn('approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(CancellationLeaseTests))',
                      command[3])
        self.assertIn('from tests.test_scheduler_run_write_lease import SchedulerRunWriteLeaseTests', command[3])
        self.assertIn('scheduler_run_writes=unittest.defaultTestLoader.loadTestsFromTestCase(SchedulerRunWriteLeaseTests)',
                      command[3])
        self.assertIn('from tests.test_scheduler_transaction_clock import SchedulerTransactionClockTests', command[3])
        self.assertIn('scheduler_run_writes.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SchedulerTransactionClockTests))',
                      command[3])
        self.assertIn('from tests.test_sqlite_mode_isolation import SQLiteModeIsolationTests', command[3])
        self.assertIn('scheduler_run_writes.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SQLiteModeIsolationTests))',
                      command[3])
        self.assertIn('suite.addTests(scheduler_run_writes)', command[3])
        self.assertIn('suite.addTests(approval_review)', command[3])
        self.assertIn('from tests.test_service_approval_review import ServiceApprovalReviewTests', command[3])
        self.assertIn('approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ServiceApprovalReviewTests))',
                      command[3])
        self.assertIn('from tests.test_secret_file_reads import SecretFileReadTests', command[3])
        self.assertIn('approval_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(SecretFileReadTests))',
                      command[3])
        self.assertIn('from tests.test_service_bootstrap import ServiceBootstrapTests', command[3])
        for name in (
            'test_concurrent_cli_rotation_cannot_both_commit_after_the_final_check',
            'test_rotate_refuses_same_inode_rewrite_and_preserves_the_changed_value',
            'test_rotate_does_not_remove_a_temporary_name_that_it_did_not_create',
            'test_rotate_refuses_to_publish_a_value_the_reader_would_reject',
            'test_rotate_sync_failure_reports_that_the_new_token_is_already_visible',
            'test_rotate_uses_the_pinned_directory_if_the_visible_parent_changes_at_commit',
            'test_rotate_has_no_unlocked_fallback',
            'test_workspace_replaced_before_descriptor_open_is_not_adopted_for_cleanup',
            'test_service_init_interrupt_cleans_a_pinned_workspace_and_returns_130',
        ):
            self.assertIn(f"(ServiceBootstrapTests,'{name}')", command[3])
        self.assertIn('from tests.test_quickstart import InstalledQuickstartTests', command[3])
        self.assertIn('from tests.test_service_doctor import ServiceDoctorTests', command[3])
        for name in (
            'test_bind_check_agrees_with_runtime_on_a_recently_closed_listener',
            'test_bind_check_detects_listen_failure_and_closes_the_socket',
            'test_text_doctor_has_fixed_guidance_and_the_same_exit_as_json',
            'test_text_doctor_explains_skipped_checks_without_echoing_invalid_config',
        ):
            self.assertIn(f"(ServiceDoctorTests,'{name}')", command[3])
        for name in (
            'test_quickstart_refuses_a_replacement_at_the_service_bootstrap_handoff',
            'test_quickstart_does_not_report_success_if_initial_run_moves_the_root',
            'test_quickstart_interrupt_preserves_unverified_root_and_prints_fixed_warning',
            'test_quickstart_is_backup_ready_before_service_or_decision',
            'test_quickstart_waiting_gate_survives_guarded_backup_before_first_service',
            'test_quickstart_scheduler_initialization_failure_cleans_owned_workspace',
            'test_quickstart_refuses_workspace_replaced_during_scheduler_initialization',
        ):
            self.assertIn(f"(InstalledQuickstartTests,'{name}')", command[3])
        self.assertIn('from tests.test_two_stage_http_example import TwoStageHttpExampleTests', command[3])
        self.assertIn('loadTestsFromTestCase(TwoStageHttpExampleTests)', command[3])
        self.assertIn('approvals.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(LegacyWaitingAuditTests))', command[3])
        self.assertIn('from tests.test_local_run_review import LocalRunReviewTests', command[3])
        self.assertIn('loadTestsFromTestCase(LocalRunReviewTests)', command[3])
        self.assertIn('local_review.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(RunHttpResultTests))', command[3])
        self.assertIn('from tests.test_production_baseline_workspace import ProductionBaselineWorkspaceTests', command[3])
        self.assertIn('loadTestsFromTestCase(ProductionBaselineWorkspaceTests)', command[3])
        self.assertIn('from tests.test_service_soak_workspace import ServiceSoakWorkspaceTests', command[3])
        self.assertIn('loadTestsFromTestCase(ServiceSoakWorkspaceTests)', command[3])
        self.assertTrue('from tests.test_interrupted_workspace import InterruptedWorkspaceTests' in command[3],
                        'recovery workspace entrypoint checks missing')
        self.assertTrue('loadTestsFromTestCase(InterruptedWorkspaceTests)' in command[3],
                        'recovery workspace entrypoint checks not admitted')
        for name in ('test_purge_explicitly_enables_uri_and_keeps_attached_runs_read_only',
                     'test_apply_publishes_verified_copy_and_preserves_protected_and_source_state',
                     'test_v2_policy_disposes_cancelled_runs_and_their_cancellation_ledger',
                     'test_v3_policy_disposes_interrupted_runs_and_execution_ledger'):
            self.assertIn(name, command[3], 'installed retention compatibility case missing: ' + name)
        self.assertTrue('test_authoring_publish_refuses_tampered_artifact_before_state_initialization' in command[3],
                        'installed live-directory assertion missing')
        for name in (
            'test_validate_json_non_object_roots_keep_structured_refusal_and_input',
            'test_validate_json_object_reports_preserve_schema_and_validator_results',
        ):
            self.assertTrue(name in command[3], 'installed validation case missing: ' + name)
        self.assertIn('loadTestsFromTestCase(ExecutionNotesTests)', command[3])
        self.assertIn('test_execution_notes_require_text_before_loading_runtime_or_workflow', command[3])
        for name in (
            'test_offline_authoring_commands_do_not_load_service_execution_or_state_modules',
            'test_offline_authoring_file_refusals_remain_light_and_create_no_state',
            'test_real_execution_after_offline_authoring_loads_the_runtime_and_still_waits',
            'test_bindings_remain_patchable_after_partial_loading_and_full_transition',
            'test_help_and_version_do_not_load_execution_or_service_modules',
            'test_argument_refusals_do_not_load_execution_or_service_modules',
            'test_execution_still_works_after_help_in_the_same_process',
            'test_existing_runtime_bindings_remain_patchable_before_first_command',
            'test_repeat_invocations_reuse_the_grammar_but_reparse_help_options_and_errors',
            'test_console_builds_only_the_requested_command_and_keeps_complete_diagnostics',
            'test_concurrent_callers_have_separate_grammars_and_fresh_repeatable_options',
        ):
            self.assertIn(name, command[3])
        self.assertIn('test_text_preserves_existing_plain_output_exactly', command[3])
        self.assertIn('test_text_escapes_every_displayed_identifier_without_mutating_report', command[3])
        self.assertIn('test_cli_text_escapes_valid_dsl_metadata_but_json_and_source_stay_literal', command[3])
        self.assertIn('test_detailed_preflight_reports_non_object_root_body_as_mapping_parent_error', command[3])
        self.assertIn('test_detailed_remote_preflight_omits_undeclared_input_names', command[3])
        self.assertIn('test_detailed_cli_preflight_omits_undeclared_input_names', command[3])
        self.assertIn('test_http_preflight_version_and_value_free_response_are_strict', command[3])
        self.assertIn('test_preflight_rejects_malformed_status_and_nonboolean_safety', command[3])
        self.assertIn('test_remote_preflight_malformed_response_is_value_free', command[3])
        self.assertIn('test_remote_preflight_text_format_matches_local_and_preserves_exit_codes', command[3])
        self.assertIn('test_remote_preflight_text_cannot_inject_terminal_control_characters', command[3])
        self.assertIn('test_cli_service_workflow_preflight_uses_optional_input', command[3])
        self.assertIn('from tests.test_workflow_explanation_remote import WorkflowExplanationClientTests', command[3])
        self.assertIn('test_malformed_provider_status_is_a_value_free_connector_failure', command[3])
        self.assertIn('test_hostname_encoding_error_is_a_value_free_failure', command[3])
        for name in (
            'test_wire_invalid_static_host_and_header_fail_before_credentials_and_transport',
            'test_wire_header_check_preserves_replacements_casing_order_and_latin1',
            'test_wire_invalid_resolved_header_is_redacted_and_not_sent',
            'test_origin_allowlists_admit_long_targets_without_relaxing_either_boundary',
            'test_service_origin_policy_normalizes_and_rejects_ambiguous_values',
            'test_static_wire_failure_is_durable_without_credentials_or_http',
        ):
            self.assertIn(name, command[3])
        self.assertIn('test_http_protocol_failure_completes_failure_path_without_leaking_error', command[3])
        self.assertIn('test_unescaped_http_path_is_a_durable_failed_run', command[3])
        self.assertIn('test_hostname_encoding_failure_is_a_durable_value_free_failure', command[3])
        self.assertIn('test_http_protocol_failure_obeys_existing_retry_policy', command[3])
        self.assertIn('test_protocol_failure_is_value_free_and_follows_failure_transition', command[3])
        self.assertIn('test_cancel_during_malformed_http_response_prevents_retry', command[3])
        self.assertIn('test_array_mapping_indices_are_bounded_and_consistent', command[3])
        self.assertIn('test_opt_in_http_mapping_preflight_catches_deterministic_failures', command[3])
        self.assertIn('test_cli_opt_in_http_mapping_preflight_is_value_free', command[3])
        self.assertIn('test_http_preflight_bounds_issues_without_losing_blocked_node_count', command[3])
        self.assertIn('test_http_assertion_mapping_is_checked_without_altering_workflow_or_input', command[3])
        self.assertIn('test_opt_in_preflight_does_not_evaluate_aliased_python_request', command[3])
        self.assertIn('test_very_long_array_indices_do_not_require_large_integer_conversion', command[3])
        self.assertIn('test_array_mapping_indices_match_preflight_without_unbounded_conversion', command[3])
        self.assertIn('test_query_mapping_rejects_unencodable_text_without_network_or_disclosure', command[3])
        self.assertIn('test_oversized_repeated_query_mappings_stop_before_full_url_encoding', command[3])
        self.assertIn('test_query_mapping_url_limit_and_final_overwrite_match_runtime', command[3])
        self.assertIn('test_bounded_query_encoding_matches_standard_library', command[3])
        self.assertIn('test_single_oversized_query_value_is_not_encoded', command[3])
        self.assertIn('test_unescaped_request_target_fails_before_credential_resolution', command[3])
        self.assertIn('test_raw_tab_in_url_is_rejected_before_query_normalization_or_credentials', command[3])
        self.assertIn('test_tab_in_unsent_fragment_and_encoded_tab_query_remain_usable', command[3])
        self.assertIn('test_raw_tab_cannot_silently_change_a_real_loopback_destination', command[3])
        self.assertIn('test_raw_tab_in_authority_is_refused_before_credentials', command[3])
        self.assertIn('test_query_mapping_encoding_and_percent_encoded_paths_remain_usable', command[3])
        self.assertIn('test_percent_encoded_target_reaches_real_loopback_server', command[3])
        self.assertIn('test_action_rejects_unescaped_path_before_compilation', command[3])
        self.assertIn('test_assertion_rejects_unescaped_path_before_compilation', command[3])
        self.assertIn('test_unescaped_http_path_is_refused_before_preview_or_workspace', command[3])
        self.assertIn('test_invalid_http_body_does_not_resolve_credentials', command[3])
        self.assertIn('test_oversized_repeated_body_mapping_fails_before_copying_values', command[3])
        self.assertIn('test_overwritten_large_mappings_are_not_copied_before_final_body', command[3])
        self.assertIn('test_python_api_preserves_aliased_body_and_input_mapping_semantics', command[3])
        self.assertIn('test_bounded_body_mapping_preserves_overwrites_and_input_ownership', command[3])
        self.assertIn('test_mapped_body_accepts_exact_limit_and_rejects_one_more_byte', command[3])
        self.assertIn('test_bounded_body_mapping_matches_legacy_output_and_error_order', command[3])
        self.assertIn('test_json_body_mapping_matches_legacy_across_seeded_cases', command[3])
        self.assertIn('test_mixed_body_and_query_mapping_reaches_loopback_unchanged', command[3])
        self.assertIn('test_valid_http_body_keeps_credential_content_type_precedence', command[3])
        self.assertIn('test_malformed_later_credential_is_rejected_before_any_resolution', command[3])
        self.assertIn('test_valid_multiple_credentials_keep_resolution_order_and_overwrite_behavior', command[3])
        self.assertIn('test_invalid_credential_descriptor_fails_durably_before_any_resolution', command[3])
        self.assertIn('test_oversized_http_body_fails_durably_without_credential_resolution', command[3])
        self.assertIn('test_repeated_large_body_mapping_fails_durably_before_credentials_and_network', command[3])
        self.assertIn('test_missing_digit_like_array_mapping_follows_failure_path', command[3])
        self.assertIn('test_query_mapping_encoding_failure_is_a_durable_failed_run', command[3])
        self.assertIn('test_repeated_large_query_fails_durably_before_credentials_and_network', command[3])
        self.assertIn('test_array_mapping_indices_are_preflighted_before_workspace_creation', command[3])
        self.assertIn('test_invalid_query_mapping_is_refused_before_preview_or_bootstrap', command[3])
        self.assertIn('test_oversized_mapped_query_is_refused_before_workspace', command[3])
        self.assertIn('test_quickstart_query_size_uses_final_overwrite', command[3])
        self.assertIn('test_http_assertion_oversized_query_refuses_before_workspace', command[3])
        self.assertIn('test_body_mapping_parent_conflicts_are_refused_before_workspace', command[3])
        self.assertIn('test_oversized_mapped_body_is_refused_before_workspace_or_credentials', command[3])
        self.assertIn('test_body_mapping_size_limit_matches_runtime_json_bytes', command[3])
        self.assertIn('test_cli_refuses_oversized_mapped_body_without_disclosing_input', command[3])
        self.assertIn('test_body_overlay_json_matches_runtime_serialization', command[3])
        self.assertIn('test_oversized_body_size_check_stops_before_serializing_all_repeated_values', command[3])
        self.assertIn('test_body_mapping_preview_matches_runtime_overwrites_without_mutating_input', command[3])
        self.assertIn('test_body_mapping_preview_matches_runtime_across_nested_overwrites', command[3])
        self.assertIn('test_cli_refuses_static_body_parent_conflict_without_private_values', command[3])
        self.assertIn('test_valid_nested_body_mapping_executes_only_after_approval', command[3])
        self.assertIn('test_cli_and_http_assertion_refuse_invalid_query_values_without_disclosure', command[3])
        self.assertIn('test_valid_query_input_reaches_http_only_after_approval', command[3])
        self.assertIn('test_cli_reports_missing_array_mapping_without_echoing_input', command[3])
        self.assertEqual(run.call_args.kwargs['cwd'], isolated)

    def test_installed_skill_read_qualification_uses_isolated_interpreter(self):
        root, isolated = Path('/synthetic/repository'), Path('/synthetic/isolation')
        with patch('scripts.package_smoke._run', return_value='') as run:
            self.assertTrue(package_smoke._qualify_installed_skill_read_boundary(root, Path('installed-python'), isolated))
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ['installed-python', '-I', '-c'])
        self.assertEqual(command[-1], str(root / 'tests/test_parser.py'))
        self.assertIn('test_skill_path_swapped_to_fifo_does_not_block_reader', command[3])
        self.assertIn('test_skill_cli_entries_reject_a_swapped_fifo_without_output_or_workspace', command[3])
        self.assertEqual(run.call_args.kwargs['cwd'], isolated)

    def test_installed_audit_snapshot_qualification_uses_isolated_python_and_named_cases(self):
        root = Path("/synthetic/repository")
        isolated = Path("/synthetic/isolation")
        with patch("scripts.package_smoke._run", return_value="") as run:
            self.assertTrue(package_smoke._qualify_installed_audit_snapshot(root, Path("installed-python"), isolated))
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ["installed-python", "-I", "-c"])
        self.assertEqual(command[4:], [str(root)])
        for import_line in ("from tests.test_audit_integrity import AuditIntegrityTests",
                            "from tests.test_audit_evidence import AuditEvidenceExportTests",
                            "from tests.test_audit_evidence_cli import AuditEvidenceCliTests"):
            self.assertIn(import_line, command[3])
        self.assertNotIn("spec_from_file_location", command[3])
        self.assertNotIn(str(root / "src"), command[3])
        self.assertIn("test_audit_verification_uses_one_snapshot_across_concurrent_append", command[3])
        self.assertIn("test_audit_verification_retains_caller_uncommitted_writes", command[3])
        self.assertIn("test_export_chain_and_page_share_snapshot_during_concurrent_append", command[3])
        self.assertIn("test_legacy_unsealed_audit_is_rejected_without_migration", command[3])
        self.assertIn("test_optional_page_consistency_checks_counts_and_cursor_without_breaking_legacy", command[3])
        self.assertIn("test_deep_or_parser_limited_json_fails_with_fixed_private_error", command[3])
        self.assertIn("test_huge_integer_verification_is_bounded_and_private", command[3])
        self.assertIn("test_large_integer_comparisons_match_native_integers", command[3])
        self.assertIn("test_huge_counts_and_sequences_preserve_numeric_comparisons", command[3])
        self.assertIn("test_deep_evidence_json_fails_without_traceback_or_source_disclosure", command[3])
        self.assertIn("test_cli_verifies_large_integer_without_echoing_it", command[3])
        self.assertEqual(run.call_args.kwargs["cwd"], isolated)

    def test_installed_backup_path_qualification_runs_all_checks_without_source_import(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            commands = []
            def run(command, cwd):
                commands.append(command)
                self.assertEqual(cwd, root)
                if "publish" in command:
                    Path(command[command.index("--state-dir") + 1]).mkdir()
                    return json.dumps({"status":"published"})
                if "backup" in command:
                    Path(command[command.index("--output-dir") + 1]).mkdir()
                    return json.dumps({"status":"created"})
                if "backup-verify" in command:
                    return json.dumps({"status":"valid"})
                if "restore" in command:
                    Path(command[command.index("--state-dir") + 1]).mkdir()
                    return json.dumps({"status":"restored"})
                if "workflows" in command:
                    return json.dumps([{"workflow_id":"workflow_approval_flow"}])
                return ""
            with patch("scripts.package_smoke._run", side_effect=run):
                self.assertTrue(package_smoke._qualify_installed_backup_uri_paths(
                    Path("installed-python"), Path("installed-cli"), Path("fixture"), root))
            self.assertEqual([next((arg for arg in command if arg in {"publish", "backup", "backup-verify", "restore", "workflows"}), "initialize")
                              for command in commands], ["publish", "initialize", "backup", "backup-verify", "restore", "workflows"])
            self.assertEqual(list(root.iterdir()), [])

    def test_installed_sqlite_probe_qualification_accepts_both_reported_outcomes(self):
        with TemporaryDirectory() as temporary:
            for outcome, code in (("no_failure_observed", 0), ("error_observed", 1)):
                def run(command, *, code=code, outcome=outcome, **kwargs):
                    parent = Path(command[command.index("--temp-dir") + 1])
                    self.assertEqual(parent.parent, Path(temporary))
                    self.assertNotIn("PYTHONPATH", kwargs["env"])
                    if "--wal-read" in command:
                        report = {"schema_version": "skill2workflow-sqlite-wal-read-probe-0.1.0", "outcome": outcome,
                                  "python_version": "3.9.6", "sqlite_version": "3.54.0", "sqlite_source_id": None,
                                  "cold_read": {"status": "passed" if code == 0 else "failed",
                                                "wal_present_before": False, "shm_present_before": False,
                                                "failure": None if code == 0 else {"operation": "cold_read",
                                                    "category": "sqlite_operational_error", "sqlite_errorcode": None,
                                                    "indicator": "other_or_unknown", "indicator_source": "unavailable"}},
                                  "live_snapshot": {"status": "passed", "snapshot_stable": True,
                                                    "fresh_read_sees_commit": True, "integrity": "ok", "failure": None},
                                  "failure": None}
                        return SimpleNamespace(returncode=code, stdout=json.dumps(report), stderr="")
                    report = {"schema_version":"skill2workflow-sqlite-lock-probe-0.1.0", "outcome":outcome,
                              "python_version":"3.9.6", "sqlite_version":"3.0", "sqlite_source_id":None,
                              "iterations_per_worker":3, "readers":2, "writers":2,
                              "reads_completed":6 if code == 0 else 1, "writes_completed":6 if code == 0 else 1,
                              "integrity":"ok", "committed_writes_match":True,
                              "failure":None if code == 0 else {"operation":"write", "category":"sqlite_operational_error",
                                    "sqlite_errorcode":None, "indicator":"sqlite_io_error", "indicator_source":"standard_message"}}
                    return SimpleNamespace(returncode=code, stdout=json.dumps(report), stderr="")
                with self.subTest(outcome=outcome), patch("scripts.package_smoke.subprocess.run", side_effect=run):
                    self.assertTrue(package_smoke._qualify_installed_sqlite_probe(Path("installed-cli"), Path(temporary)))
            self.assertEqual(list(Path(temporary).iterdir()), [])

    def test_installed_sqlite_probe_qualification_rejects_false_or_private_reports(self):
        with TemporaryDirectory() as temporary:
            for outcome, code, extra in (("no_failure_observed", 1, ""), ("probe_unavailable", 1, ""),
                                         ("no_failure_observed", 0, "private-parent")):
                report = {"schema_version":"skill2workflow-sqlite-lock-probe-0.1.0", "outcome":outcome,
                          "python_version":"3.9.6", "sqlite_version":"3.0", "sqlite_source_id":None,
                          "iterations_per_worker":3, "readers":2, "writers":2,
                          "reads_completed":6, "writes_completed":6, "integrity":"ok", "committed_writes_match":True,
                          "failure":None, "unexpected":extra}
                with self.subTest(outcome=outcome, code=code, extra=extra), patch("scripts.package_smoke.subprocess.run",
                        return_value=SimpleNamespace(returncode=code, stdout=json.dumps(report), stderr="")):
                    with self.assertRaises(RuntimeError):
                        package_smoke._qualify_installed_sqlite_probe(Path("installed-cli"), Path(temporary))

    def test_live_snapshot_fixture_does_not_require_reverse_dns(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            token = root / 'token'
            token.write_text('test-token', encoding='utf-8')

            def fake_run(command, cwd):
                url = command[command.index('--service-url') + 1]
                port = int(url.rsplit(':', 1)[1])
                with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=2)) as connection:
                    connection.request('GET', '/api/v1/control-snapshot', headers={'Authorization': 'Bearer test-token'})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    content = response.read()
                output = Path(command[command.index('--output') + 1])
                output.write_bytes(content)
                output.chmod(0o600)
                return ''

            with patch('socket.getfqdn', side_effect=AssertionError('unexpected reverse DNS')), patch(
                'scripts.package_smoke._run', side_effect=fake_run
            ):
                self.assertTrue(package_smoke._qualify_live_snapshot(Path('installed-cli'), root, token))

    def test_wheel_rejects_checkout_tool_modules(self):
        for name in ("demo", "pilot", "quickstart_smoke", "controlled_lark_pilot",
                     "_controlled_lark_pilot_evidence_writer", "lark_task_live_validation"):
            with self.subTest(module=name), TemporaryDirectory() as temporary:
                wheel = Path(temporary) / "skill2workflow-0.1.0-py3-none-any.whl"
                _write_test_wheel(wheel, extra={"skill2workflow/" + name + ".py": ""})
                with self.assertRaisesRegex(RuntimeError, "checkout tooling"):
                    _inspect_wheel(wheel)

    def test_smoke_builds_and_installs_a_wheel_without_editable_source(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            work = root / "work"
            schema = repo / "schemas/service-config-0.2.0.schema.json"
            schema.parent.mkdir(parents=True)
            schema.write_text("{}", encoding="utf-8")
            fixture = repo / "examples" / "workflows" / "approval-flow.workflow.json"
            fixture.parent.mkdir(parents=True)
            fixture.write_text("{}", encoding="utf-8")
            skill_fixture = repo / "examples" / "skills" / "approval-flow" / "SKILL.md"
            skill_fixture.parent.mkdir(parents=True)
            skill_fixture.write_text("## Checklist\n\n1. Review draft\n", encoding="utf-8")
            payload = seed_wheel_sources(repo)
            commands = []
            builders = []

            class FakeEnvBuilder:
                def __init__(self, **kwargs):
                    builders.append(kwargs)

                def create(self, target):
                    binary_dir = Path(target) / ("Scripts" if os.name == "nt" else "bin")
                    binary_dir.mkdir(parents=True)
                    (binary_dir / ("python.exe" if os.name == "nt" else "python")).touch()
                    (binary_dir / ("skill2workflow.exe" if os.name == "nt" else "skill2workflow")).touch()

            def fake_run(command, cwd):
                command = [str(value) for value in command]
                commands.append((command, Path(cwd)))
                if "wheel" in command:
                    wheel_dir = Path(command[command.index("--wheel-dir") + 1])
                    wheel_dir.mkdir(parents=True, exist_ok=True)
                    wheel = wheel_dir / "skill2workflow-0.1.0-py3-none-any.whl"
                    with zipfile.ZipFile(wheel, "w") as archive:
                        for name, data in payload.items():
                            archive.writestr(name, data)
                        archive.writestr(
                            "skill2workflow-0.1.0.dist-info/licenses/LICENSE",
                            (
                                Path(__file__).resolve().parents[1] / "LICENSE"
                            ).read_text(encoding="utf-8"),
                        )
                        archive.writestr(
                            "skill2workflow-0.1.0.dist-info/METADATA",
                            _valid_metadata(),
                        )
                if "importlib.metadata" in " ".join(command):
                    return (
                        '{"version": "0.1.0", "classifiers": '
                        '["Development Status :: 4 - Beta"]}\n'
                    )
                if command[-1:] == ["--help"]:
                    if "service-go-live-check" in command:
                        return "usage: skill2workflow service-go-live-check --verify-lark-tenant-credential\n"
                    return "usage: skill2workflow\n" + "\n".join(
                        REQUIRED_CONSOLE_COMMANDS
                    )
                if command[-1:] == ["--version"]:
                    return "skill2workflow 0.1.0\n"
                if "service-init" in command:
                    bootstrap_root = Path(command[command.index("--root") + 1])
                    secret_path = bootstrap_root / "secrets" / "ingress-token"
                    config_path = bootstrap_root / "config" / "service.json"
                    state_path = bootstrap_root / "state"
                    credential_path = bootstrap_root / "secrets" / "connectors"
                    secret_path.parent.mkdir(parents=True)
                    config_path.parent.mkdir(parents=True)
                    state_path.mkdir(parents=True)
                    credential_path.mkdir(parents=True)
                    secret_path.write_text("s" * 48 + "\n", encoding="utf-8")
                    config_path.write_text(
                        json.dumps(
                            {
                                "schema_version": "skill2workflow-service-0.2.0",
                                "service": {"host": "127.0.0.1", "port": 0},
                                "runtime": {
                                    "state_dir": str(state_path),
                                    "storage": "sqlite",
                                },
                                "auth": {
                                    "provider": "bearer_token_file",
                                    "token_file": str(secret_path),
                                },
                                "credentials": {
                                    "provider": "directory",
                                    "directory": str(credential_path),
                                },
                            }
                        ),
                        encoding="utf-8",
                    )
                    return json.dumps(
                        {
                            "status": "initialized",
                            "config_file": str(config_path),
                            "token_file": str(secret_path),
                            "state_dir": str(state_path),
                            "credential_directory": str(credential_path),
                        }
                    )
                if "service-doctor" in command:
                    if "--format" in command and command[command.index("--format") + 1] == "text":
                        return "Service pre-start checks: READY\nThe listener check does not reserve the port.\n"
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-service-doctor-result-0.1.0",
                            "status": "ready",
                            "checks": [
                                {"id": check_id, "status": "passed", "code": "ready"}
                                for check_id in (
                                    "config",
                                    "auth",
                                    "credentials",
                                    "state",
                                    "bind",
                                )
                            ],
                        }
                    )
                if "service-token-rotate" in command and "--help" not in command:
                    config_path = Path(command[command.index("--config") + 1])
                    config = json.loads(config_path.read_text(encoding="utf-8"))
                    secret_path = Path(config["auth"]["token_file"])
                    secret_path.write_text("r" * 48 + "\n", encoding="utf-8")
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-service-token-rotation-result-0.1.0",
                            "status": "rotated",
                            "token_file": str(secret_path),
                        }
                    )
                if "systemd-unit" in command:
                    output_path = Path(command[command.index("--output") + 1])
                    config_path = Path(command[command.index("--config") + 1])
                    config = json.loads(config_path.read_text(encoding="utf-8"))
                    output_path.write_text(
                        "StandardOutput=journal\nProtectSystem=strict\n"
                        f"ReadWritePaths={config['runtime']['state_dir']}\n",
                        encoding="utf-8",
                    )
                    return json.dumps(
                        {"status": "written", "unit_name": output_path.name}
                    )
                if "authoring-export" in command:
                    output_dir = Path(command[command.index("--output-dir") + 1])
                    output_dir.mkdir()
                    for filename in (
                        "workflow.json",
                        "workflow.litegraph.json",
                        "compile-review.json",
                        "manifest.json",
                    ):
                        (output_dir / filename).write_text("{}", encoding="utf-8")
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-authoring-artifacts-result-0.1.0",
                            "status": "created",
                            "valid": True,
                            "files": [
                                "workflow.json",
                                "workflow.litegraph.json",
                                "compile-review.json",
                                "manifest.json",
                            ],
                        }
                    )
                if "authoring-verify" in command:
                    return json.dumps(
                        {
                            "schema_version": (
                                "skill2workflow-authoring-artifacts-verification-0.1.0"
                            ),
                            "valid": True,
                            "files": 4,
                            "errors": [],
                        }
                    )
                if "authoring-repair" in command:
                    output_dir = Path(command[3])
                    backup_dir = Path(command[command.index("--backup-dir") + 1])
                    if "--dry-run" in command:
                        return json.dumps(
                            {
                                "schema_version": (
                                    "skill2workflow-authoring-artifacts-repair-preflight-0.1.0"
                                ),
                                "status": "ready",
                                "valid": True,
                                "previous_valid": True,
                            }
                        )
                    output_dir.rename(backup_dir)
                    output_dir.mkdir()
                    for filename in (
                        "workflow.json",
                        "workflow.litegraph.json",
                        "compile-review.json",
                        "manifest.json",
                    ):
                        (output_dir / filename).write_text("{}", encoding="utf-8")
                    return json.dumps(
                        {
                            "schema_version": (
                                "skill2workflow-authoring-artifacts-repair-result-0.1.0"
                            ),
                            "status": "repaired",
                            "valid": True,
                            "previous_valid": False,
                        }
                    )
                if "authoring-bundle" in command:
                    output_path = Path(command[command.index("--output") + 1])
                    output_path.write_bytes(b"bundle")
                    return json.dumps(
                        {
                            "schema_version": (
                                "skill2workflow-workflow-bundle-verification-0.1.0"
                            ),
                            "status": "created",
                            "valid": True,
                        }
                    )
                if "authoring-publish" in command:
                    state_dir = Path(command[command.index("--state-dir") + 1])
                    state_dir.mkdir(parents=True, exist_ok=True)
                    return json.dumps(
                        {
                            "workflow_id": "workflow_demo",
                            "version": "0.1.0",
                            "status": "published",
                        }
                    )
                if "compile" in command:
                    output_path = Path(command[command.index("--output") + 1])
                    output_path.write_text("{}", encoding="utf-8")
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-skill-compile-review-0.1.0",
                            "ordered_step_count": 1,
                            "executable_node_count": 1,
                            "human_gate_count": 0,
                            "verification_node_count": 0,
                            "hard_gate_count": 0,
                            "notices": [
                                "human_gate_not_inferred",
                                "verification_not_inferred",
                            ],
                        }
                    )
                if "validate" in command:
                    return '{"valid": true}\n'
                if "bundle-create" in command:
                    output_path = Path(command[command.index("--output") + 1])
                    output_path.write_bytes(b"bundle")
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-workflow-bundle-verification-0.1.0",
                            "status": "created",
                            "valid": True,
                        }
                    )
                if "bundle-verify" in command:
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-workflow-bundle-verification-0.1.0",
                            "valid": True,
                            "errors": [],
                        }
                    )
                if "bundle-publish" in command:
                    return json.dumps(
                        {
                            "workflow_id": "workflow_demo",
                            "version": "0.1.0",
                            "status": "published",
                        }
                    )
                if "bundle-diff" in command:
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-workflow-bundle-diff-0.1.0",
                            "workflow_id": "workflow_demo",
                            "changed": False,
                            "changes": {"sections": []},
                        }
                    )
                if "bundle-preflight" in command:
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-workflow-preflight-0.1.0",
                            "ready": True,
                            "safety": {"side_effect_free": True},
                        }
                    )
                if "audit-evidence-verify" in command:
                    return json.dumps(
                        {
                            "schema_version": "skill2workflow-audit-evidence-verification-0.1.0",
                            "valid": True,
                            "event_count": 3,
                            "truncated": False,
                            "head_digest": "a" * 64,
                        }
                    )
                if "audit-evidence" in command:
                    output_path = Path(command[command.index("--output") + 1])
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_text("{}", encoding="utf-8")
                    return json.dumps(
                        {
                            "output": str(output_path),
                            "event_count": 3,
                            "truncated": False,
                            "head_digest": "a" * 64,
                        }
                    )
                if "bundle-run" in command:
                    if "--summary" in command:
                        return json.dumps(
                            {
                                "schema_version": "skill2workflow-workflow-bundle-summary-0.1.0",
                                "run_id": "run_bundle_summary",
                                "workflow_id": "workflow_demo",
                                "workflow_version": "0.1.0",
                                "status": "waiting",
                                "current_node": "approval",
                                "event_count": 3,
                                "node_result_count": 1,
                                "bundle_run": {
                                    "bundle_verified": True,
                                    "side_effects_authorized": False,
                                    "bundle_sha256": "a" * 64,
                                },
                            }
                        )
                    return json.dumps(
                        {
                            "run_id": "run_bundle",
                            "workflow_id": "workflow_demo",
                            "status": "waiting",
                        }
                    )
                return "ok\n"

            with patch("scripts.package_smoke.venv.EnvBuilder", FakeEnvBuilder), patch(
                "scripts.package_smoke._run", side_effect=fake_run
            ), patch(
                "scripts.package_smoke._qualify_installed_sqlite_probe", return_value=True,
            ), patch(
                "scripts.package_smoke._qualify_installed_backup_uri_paths", return_value=True,
            ), patch(
                "scripts.package_smoke._qualify_installed_audit_snapshot", return_value=True,
            ), patch(
                "scripts.package_smoke._qualify_live_snapshot",
                return_value=True,
            ) as qualify_live_snapshot, patch(
                "scripts.package_smoke._qualify_installed_ui",
                return_value=True,
            ) as qualify_installed_ui, patch(
                "scripts.package_smoke._qualify_installed_skill_compiles",
                return_value=True,
            ) as qualify_installed_skill_compiles, patch(
                "scripts.package_smoke._qualify_installed_skill_read_boundary", return_value=True,
            ), patch.multiple(
                "scripts.package_smoke",
                _qualify_installed_ui_cursor_boundary=lambda *args: True,
                _qualify_installed_http_execution_boundary=lambda *args: True,
                _qualify_installed_release_preflight=lambda *args: True,
                _qualify_installed_skill_comment_boundary=lambda *args: True,
            ), patch(
                "scripts.package_smoke._qualify_installed_trigger_recovery_boundary", return_value=True,
            ), patch(
                "scripts.package_smoke._qualify_installed_http_assertions", return_value=True,
            ) as qualify_installed_http_assertions, patch(
                "scripts.package_smoke._qualify_installed_skill_http_actions", return_value=True,
            ) as qualify_installed_skill_http_actions:
                with patch.dict(payload, {"skill2workflow/removed.py": b"# previous build"}):
                    with self.assertRaisesRegex(RuntimeError, "inventory differs from checkout"):
                        run_package_smoke(repo, work)
                self.assertFalse((work / "release-artifact-manifest.json").exists())
                self.assertFalse(any("install" in cmd and "--no-index" in cmd for cmd, _ in commands))
                commands.clear()
                builders.clear()
                with ExitStack() as stack:
                    def mock_check(name):
                        return stack.enter_context(patch.object(package_smoke, name, return_value=True))

                    qualify_quickstart_inputs = mock_check('_qualify_installed_quickstart_inputs')
                    qualify_draft_input = mock_check('_qualify_installed_draft_input_ui')
                    qualify_ui_static = mock_check('_qualify_installed_ui_static')
                    qualify_compile_recovery = mock_check('_qualify_installed_skill_compile_recovery')
                    qualify_skill_versions = mock_check('_qualify_installed_skill_versions')
                    qualify_preflight_inputs = mock_check('_qualify_installed_preflight_inputs')
                    progress = stack.enter_context(redirect_stderr(StringIO()))
                    result = run_package_smoke(repo, work, stage_progress=True)

        lines = progress.getvalue().splitlines()
        self.assertEqual([line.rsplit(' ', 1)[-1] for line in lines], [
            'workspace', 'environments', 'build-tools', 'wheel-build', 'wheel-inspection', 'wheel-install',
            'cli-help', 'sqlite-and-readers', 'service-bootstrap', 'live-ui', 'runtime-and-recovery',
            'authoring-and-input', 'static-ui', 'artifact-round-trip', 'report-ready',
        ])
        for line in lines:
            self.assertRegex(line, r'^package-stage [0-9]+ms [a-z-]+$')
        times = [int(line.split()[1][:-2]) for line in lines]
        self.assertEqual(times, sorted(times))

        self.assertEqual(builders, [dict(with_pip=True, clear=True, symlinks=os.name != 'nt')] * 2)
        flattened = [part for command, _cwd in commands for part in command]
        self.assertNotIn("-e", flattened)
        self.assertIn("wheel", flattened)
        self.assertEqual(result["install_mode"], "wheel")
        self.assertTrue(result["isolated_from_source"])
        self.assertTrue(result["version_matches_metadata"])
        self.assertTrue(result["service_bootstrap_status"])
        self.assertTrue(result["service_token_rotation_status"])
        self.assertTrue(result["service_doctor_status"])
        self.assertTrue(result["sqlite_lock_probe_status"])
        self.assertTrue(result["sqlite_literal_path_status"])
        self.assertTrue(result["audit_snapshot_status"])
        self.assertTrue(result["systemd_unit_status"])
        self.assertTrue(result["live_snapshot_status"])
        self.assertTrue(result["release_manifest_status"])
        self.assertTrue(result["release_sbom_status"])
        self.assertEqual(
            result["release_sbom_file_count"], result["release_manifest_file_count"]
        )
        self.assertEqual(
            result["release_sbom_wheel_sha256"], result["release_artifact_sha256"]
        )
        systemd_commands = [
            command
            for command, _cwd in commands
            if "systemd-unit" in command and "--output" in command
        ]
        self.assertEqual(len(systemd_commands), 1)
        executable_index = systemd_commands[0].index("--executable") + 1
        self.assertTrue(systemd_commands[0][executable_index].endswith("skill2workflow"))
        qualify_live_snapshot.assert_called_once()
        qualify_installed_ui.assert_called_once()
        qualify_installed_http_assertions.assert_called_once()
        qualify_installed_skill_http_actions.assert_called_once()
        qualify_quickstart_inputs.assert_called_once()
        qualify_draft_input.assert_called_once()
        qualify_ui_static.assert_called_once()
        qualify_compile_recovery.assert_called_once()
        qualify_skill_versions.assert_called_once()
        qualify_preflight_inputs.assert_called_once()
        qualify_installed_skill_compiles.assert_called_once_with(
            Path(result["console_script"]), (work / "isolated").resolve()
        )
        self.assertTrue(result["ui_status"])
        self.assertTrue(result["ui_cursor_boundary_status"])
        self.assertTrue(result["license_included"])
        self.assertTrue(result["private_artifacts_excluded"])
        self.assertTrue(result["bundle_status"])
        self.assertTrue(result["bundle_publish_status"])
        self.assertTrue(result["bundle_diff_status"])
        self.assertTrue(result["bundle_preflight_status"])
        self.assertTrue(result["bundle_run_status"])
        self.assertTrue(result["bundle_summary_status"])
        self.assertTrue(result["audit_evidence_status"])
        self.assertTrue(result["audit_evidence_verification_status"])
        self.assertTrue(any("audit-evidence-verify" in command and "--check-page-consistency" in command
                            for command, _cwd in commands))
        self.assertTrue(result["compile_review_status"])
        self.assertTrue(result["authoring_artifact_status"])
        self.assertTrue(result["authoring_repair_preflight_status"])
        self.assertTrue(result["authoring_repair_status"])
        self.assertTrue(result["authoring_bundle_status"])
        self.assertTrue(result["authoring_publish_status"])
        self.assertTrue(result["wheel_metadata_valid"])
        self.assertTrue(result["project_urls_valid"])
        self.assertTrue(result["python_classifiers_valid"])
        self.assertEqual(
            result["maturity_classifier"], "Development Status :: 4 - Beta"
        )
        self.assertEqual(
            result["required_console_commands"], list(REQUIRED_CONSOLE_COMMANDS)
        )
        runtime_cwds = [cwd for command, cwd in commands if "skill2workflow" in Path(command[0]).name]
        self.assertTrue(runtime_cwds)
        self.assertTrue(
            all(cwd == (work / "isolated").resolve() for cwd in runtime_cwds)
        )

    def test_installed_skill_compiles_cover_cli_ui_and_ambiguity(self):
        commands = []
        requests = []
        with TemporaryDirectory() as temporary:
            isolated = Path(temporary)
            console = isolated / "bin" / "skill2workflow"

            def fake_run(command, cwd):
                self.assertEqual(command[0], str(console))
                self.assertEqual(cwd, isolated)
                commands.append(command)
                if command[1] == "compile":
                    source = Path(command[2])
                    markdown = source.read_text(encoding="utf-8")
                    self.assertIn('等待负责人审核 <!-- skill2workflow: human_gate -->', markdown)
                    self.assertIn('~~~~markdown', markdown)
                    self.assertIn('private fenced example', markdown)
                    self.assertIn('private nested example', markdown)
                    section = next(name for name in ('Checklist', 'Workflow', 'Steps') if '## ' + name in markdown)
                    return json.dumps(_process_compile_result(section, str(source)))
                self.assertEqual(command[1], "validate")
                self.assertTrue(Path(command[2]).is_file())
                return json.dumps({"valid": True})

            def fake_request(_console, _isolated, path, payload):
                self.assertEqual((_console, _isolated), (console, isolated))
                self.assertEqual(path, "/api/v1/skill-compiles")
                markdown = payload["skill_markdown"]
                requests.append(markdown)
                if "## Workflow" in markdown and "## Steps" in markdown:
                    return 400, {"error": "skill compile rejected"}
                section = next(name for name in ('Checklist', 'Workflow', 'Steps') if '## ' + name in markdown)
                return 200, _process_compile_result(section, "SKILL.md")

            with patch("scripts.package_smoke._run", side_effect=fake_run), patch(
                "scripts.package_smoke._installed_ui_json_request",
                side_effect=fake_request,
            ):
                self.assertTrue(package_smoke._qualify_installed_skill_compiles(console, isolated))

        self.assertEqual([command[1] for command in commands].count("compile"), 3)
        self.assertEqual([command[1] for command in commands].count("validate"), 6)
        self.assertEqual(len(requests), 4)

    def test_installed_skill_compiles_reject_fallback_missing_gates_and_bad_sources(self):
        for defect in ("fallback", "human_gate", "verification", "section", "line", "identity", "description", "fenced_guard", "nested_example"):
            with self.subTest(defect=defect), TemporaryDirectory() as temporary:
                isolated = Path(temporary)

                def fake_run(command, cwd, defect=defect):
                    result = _process_compile_result("Workflow", str(command[2]))
                    if defect == "fallback":
                        result["review"]["ordered_step_count"] = 0
                        result["workflow"]["nodes"] = [
                            {"type": "step", "title": "Review skill guidance"}
                        ]
                    elif defect in ("human_gate", "verification"):
                        index = 2 if defect == "human_gate" else 3
                        result["workflow"]["nodes"][index]["type"] = "step"
                    elif defect == "section":
                        result["workflow"]["nodes"][1]["metadata"]["source"]["section"] = "Checklist"
                    elif defect in ("identity", "description"):
                        result['workflow']['workflow']['id' if defect == 'identity' else 'description'] = 'private-metadata-canary'
                    elif defect == 'fenced_guard':
                        result['workflow']['guards'] = [{'description': 'private fenced example'}]
                    elif defect == 'nested_example':
                        result['workflow']['guards'] = [{'description': 'private nested example'}]
                    else:
                        result["workflow"]["nodes"][1]["metadata"]["source"]["line"] = 99
                    return json.dumps(result)

                with patch("scripts.package_smoke._run", side_effect=fake_run), patch(
                    "scripts.package_smoke._installed_ui_json_request"
                ) as ui_request, self.assertRaisesRegex(RuntimeError, "Skill compile"):
                    package_smoke._qualify_installed_skill_compiles(Path("installed-cli"), isolated)
                ui_request.assert_not_called()

    def test_installed_skill_compiles_reject_invalid_dsl_and_unsafe_ambiguity_results(self):
        for defect in ("invalid_dsl", "accepted_ambiguity", "echoed_source"):
            with self.subTest(defect=defect), TemporaryDirectory() as temporary:
                isolated = Path(temporary)

                def fake_run(command, cwd, defect=defect):
                    if command[1] == "compile":
                        source = Path(command[2])
                        markdown = source.read_text()
                        section = next(name for name in ('Checklist', 'Workflow', 'Steps') if '## ' + name in markdown)
                        return json.dumps(_process_compile_result(section, str(source)))
                    return json.dumps({"valid": defect != "invalid_dsl"})

                def fake_request(_console, _isolated, _path, payload, defect=defect):
                    markdown = payload["skill_markdown"]
                    if "## Workflow" in markdown and "## Steps" in markdown:
                        if defect == "accepted_ambiguity":
                            return 200, _process_compile_result("Workflow", "SKILL.md")
                        return 400, {"error": markdown}
                    section = next(name for name in ('Checklist', 'Workflow', 'Steps') if '## ' + name in markdown)
                    return 200, _process_compile_result(section, "SKILL.md")

                with patch("scripts.package_smoke._run", side_effect=fake_run), patch(
                    "scripts.package_smoke._installed_ui_json_request",
                    side_effect=fake_request,
                ), self.assertRaisesRegex(RuntimeError, "Skill compile"):
                    package_smoke._qualify_installed_skill_compiles(Path("installed-cli"), isolated)

    def test_installed_ui_json_request_handles_rejection_once_and_isolates_python(self):
        response = urllib.error.HTTPError(
            "http://127.0.0.1/test", 400, "Bad Request",
            {"Cache-Control": "no-store"}, BytesIO(b'{"error":"skill compile rejected"}'),
        )
        with patch.dict(os.environ, {"PYTHONPATH": "/source/leak"}), patch(
            "scripts.package_smoke.subprocess.Popen"
        ) as popen, patch(
            "scripts.package_smoke.urllib.request.urlopen", side_effect=response
        ) as urlopen:
            process = popen.return_value
            process.returncode = 0
            process.poll.return_value = 0
            status, payload = package_smoke._installed_ui_json_request(
                Path("installed-cli"), Path("/tmp"), "/api/v1/skill-compiles",
                {"skill_markdown": "## Workflow\n1. Step"},
            )

        self.assertEqual((status, payload), (400, {"error": "skill compile rejected"}))
        urlopen.assert_called_once()
        environment = popen.call_args.kwargs["env"]
        self.assertNotIn("PYTHONPATH", environment)
        self.assertEqual(environment["PYTHONNOUSERSITE"], "1")
        self.assertNotIn("--service-url", popen.call_args.args[0])
        self.assertNotIn("--auth-token-file", popen.call_args.args[0])
        process.wait.assert_called_once_with(timeout=5)
        process.communicate.assert_called_once_with(timeout=5)

    def test_installed_ui_json_request_cleans_up_failed_response(self):
        with patch("scripts.package_smoke.subprocess.Popen") as popen, patch(
            "scripts.package_smoke.urllib.request.urlopen", side_effect=RuntimeError("failed response")
        ):
            process = popen.return_value
            process.poll.return_value = None
            with self.assertRaisesRegex(RuntimeError, "failed response"):
                package_smoke._installed_ui_json_request(
                    Path("installed-cli"), Path("/tmp"), "/api/v1/skill-compiles", {}
                )

        process.kill.assert_called_once()
        process.communicate.assert_called_once_with(timeout=5)

    def test_run_removes_pythonpath_and_disables_user_site_packages(self):
        with patch.dict(os.environ, {"PYTHONPATH": "/source/leak"}, clear=False), patch(
            "scripts.package_smoke.subprocess.run"
        ) as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "ok"
            run.return_value.stderr = ""

            _run(["python", "-V"], Path("/tmp"))

        environment = run.call_args.kwargs["env"]
        self.assertNotIn("PYTHONPATH", environment)
        self.assertEqual(environment["PYTHONNOUSERSITE"], "1")

    def test_wheel_inspection_rejects_private_or_state_artifacts(self):
        with TemporaryDirectory() as temporary:
            wheel = Path(temporary) / "skill2workflow-0.1.0-py3-none-any.whl"
            _write_test_wheel(
                wheel,
                extra={"docs/pilot-evidence/loop-40/run.json": "{}"},
            )

            with self.assertRaisesRegex(RuntimeError, "unexpected top-level"):
                _inspect_wheel(wheel)

    def test_wheel_inspection_requires_license_and_matching_metadata(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            missing_license = root / "missing-license.whl"
            _write_test_wheel(missing_license, include_license=False)
            bad_metadata = root / "bad-metadata.whl"
            _write_test_wheel(
                bad_metadata,
                metadata=(
                    "Metadata-Version: 2.4\n"
                    "Name: skill2workflow\n"
                    "Version: 0.1.0\n"
                    "License-Expression: Proprietary\n"
                    "Requires-Python: >=3.10\n"
                ),
            )

            with self.assertRaisesRegex(RuntimeError, "license"):
                _inspect_wheel(missing_license)
            with self.assertRaisesRegex(RuntimeError, "metadata"):
                _inspect_wheel(bad_metadata)

    def test_wheel_inspection_rejects_modified_license_text(self):
        with TemporaryDirectory() as temporary:
            wheel = Path(temporary) / "modified-license.whl"
            official = (
                Path(__file__).resolve().parents[1] / "LICENSE"
            ).read_text(encoding="utf-8")
            _write_test_wheel(
                wheel,
                license_text=official + "\nmodified\n",
            )

            with self.assertRaisesRegex(RuntimeError, "license"):
                _inspect_wheel(wheel)


def _process_compile_result(section, source_file):
    steps = [
        ("step", "Prepare output"),
        ("human_gate", "等待负责人审核"),
        ("verification", "Verify completion"),
    ]
    return {
        "workflow": {
            "workflow": {'id': 'workflow_installed_process', 'name': 'installed-process',
                         'description': 'Compile reviewed input. Keep the intended identity.'},
            "guards": [],
            "nodes": [{"type": "start"}] + [
                {
                    "type": node_type,
                    "title": title,
                    "metadata": {"source": {
                        "file": source_file, "kind": "ordered_step", "index": index,
                        "section": section, "line": index + 12,
                        **({"inferred_type": "step", "matched_term": None} if index == 1 else
                           {"inferred_type": "verification", "matched_term": "verify"} if index == 3 else {}),
                    }},
                }
                for index, (node_type, title) in enumerate(steps, 1)
            ] + [{"type": "failure"}, {"type": "end"}],
        },
        "review": {
            "schema_version": "skill2workflow-skill-compile-review-0.1.0",
            "ordered_step_count": 3, "executable_node_count": 3,
            "human_gate_count": 1, "verification_node_count": 1,
            "hard_gate_count": 0, "notices": ["inferred_node:1:step:", "inferred_node:3:verification:verify"],
        },
    }


def _write_test_wheel(
    path: Path,
    *,
    include_license: bool = True,
    license_text: str = "",
    metadata: str = "",
    extra=None,
) -> None:
    metadata = metadata or _valid_metadata()
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("skill2workflow/__init__.py", "")
        archive.writestr(
            "skill2workflow-0.1.0.dist-info/METADATA", metadata
        )
        if include_license:
            archive.writestr(
                "skill2workflow-0.1.0.dist-info/licenses/LICENSE",
                license_text
                or (Path(__file__).resolve().parents[1] / "LICENSE").read_text(
                    encoding="utf-8"
                ),
            )
        for name, value in (extra or {}).items():
            archive.writestr(name, value)


def _valid_metadata() -> str:
    classifiers = "".join(
        f"Classifier: Programming Language :: Python :: {version}\n"
        for version in ("3.9", "3.10", "3.11", "3.12", "3.13", "3.14")
    )
    return (
        "Metadata-Version: 2.4\n"
        "Name: skill2workflow\n"
        "Version: 0.1.0\n"
        "License-Expression: Apache-2.0\n"
        "License-File: LICENSE\n"
        "Requires-Python: >=3.9\n"
        "Project-URL: Homepage, https://github.com/pearjelly/skill2workflow\n"
        "Project-URL: Repository, https://github.com/pearjelly/skill2workflow\n"
        "Project-URL: Issues, https://github.com/pearjelly/skill2workflow/issues\n"
        "Project-URL: Documentation, https://github.com/pearjelly/skill2workflow/tree/main/docs\n"
        "Project-URL: Changelog, https://github.com/pearjelly/skill2workflow/blob/main/CHANGELOG.md\n"
        "Project-URL: Security, https://github.com/pearjelly/skill2workflow/blob/main/SECURITY.md\n"
        + classifiers
    )
