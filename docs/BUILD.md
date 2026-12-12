# Windows preview build

Built for Windows x64 with CPython 3.12.16, PySide6 Essentials and Shiboken 6.12.1, and PyInstaller 6.22.3. The build uses the modular 0.1.0 source. The original archive is expanded here, with updated packaging and documentation.

The executable opened a responsive main window twice. The first shutdown exceeded five seconds and the test process was stopped. The second launch was allowed to initialize and closed normally with exit code 0.

## Known limitations

Use disposable test folders only. Windows testing with pytest 9.2.0 and Qt offscreen produced 131 passes, 5 skips and 21 failures. These include missing merge outputs, scan results, interface sizing and filename handling. The tests redirected trash operations to temporary storage. Real Recycle Bin behavior remains unverified.

## Failed Windows tests

- `tests/test_phase2_engine.py::test_hidden_and_excluded_folders`
- `tests/test_phase3_ui.py::test_merge_copy_through_the_interface`
- `tests/test_phase3_ui.py::test_every_page_fits_the_smallest_window`
- `tests/test_phase4_management.py::test_merge_copy_keeps_one_copy_of_each_identical_file_and_every_unique_file`
- `tests/test_phase4_management.py::test_merge_copy_leaves_the_sources_untouched_and_preserves_timestamps`
- `tests/test_phase4_management.py::test_merge_never_overwrites_a_different_file_with_the_same_path`
- `tests/test_phase4_management.py::test_merge_flat_mode_renames_colliding_names`
- `tests/test_phase4_management.py::test_merge_prefer_option_decides_which_copy_is_carried_over`
- `tests/test_phase4_management.py::test_merge_into_a_destination_that_already_has_content`
- `tests/test_phase4_management.py::test_source_changed_after_scan_is_reported_and_the_rest_continue`
- `tests/test_phase4_management.py::test_skipped_groups_and_files_are_not_merged`
- `tests/test_phase4_management.py::test_disk_full_mid_copy_stops_cleanly_and_can_resume`
- `tests/test_phase4_management.py::test_resume_cleans_stale_partial_files_and_skips_finished_items`
- `tests/test_phase4_management.py::test_resume_after_a_crash_between_copy_and_bookkeeping`
- `tests/test_phase4_management.py::test_progress_reports_speed_phase_and_counts`
- `tests/test_phase4_management.py::test_history_lifetime_stats`
- `tests/test_phase5_intelligence.py::test_duplicates_csv_has_one_row_per_copy_and_survives_awkward_names`
- `tests/test_phase6_production.py::test_a_complete_session_never_opens_a_connection`
- `tests/test_phase6_production.py::test_awkward_file_names_survive_scan_delete_and_merge_untouched`
- `tests/test_phase6_production.py::test_awkward_file_names_merge_exactly`
- `tests/test_phase6_production.py::test_exports_do_not_let_file_names_run_as_spreadsheet_formulas`
