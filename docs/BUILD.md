# Windows preview build

## Build the installer

Use [Inno Setup 6.7](https://jrsoftware.org/isdl.php) or later. The preview wizard was compiled with 6.7.4. The build looks for ISCC.exe in the standard Inno Setup 6 installation folders and on PATH. For a portable compiler, set `$env:ISCC` to its full executable path in PowerShell.

From the repository root, choose one of these builds.

| PowerShell command | Output |
| --- | --- |
| `.\build_windows.bat installer` | Verify the existing portable executable against its checksum and build `setup\ReclaimSetup.exe`. |
| `.\build_windows.bat` | Rebuild icons, portable application, installer and SHA-256 files. Requires 64-bit Python 3.10+ on PATH and internet access for build dependencies. |

The [wizard script](../setup/build/Reclaim.iss) embeds the [MIT License](../LICENSE.txt) and installs it in the application folder. The wizard requires interactive acceptance, so silent installation is disabled. The fixed AppId identifies Reclaim across upgrades. When updating the application version, update AppVersion in the wizard script and review the [dependency notices](licenses/NOTICE.txt).

To check the installer hash in PowerShell, run the following from the repository root. The result should be `True`.

```powershell
(Get-FileHash .\setup\ReclaimSetup.exe).Hash -eq (Get-Content .\setup\checksums\ReclaimSetup.exe.sha256).Split(' ')[0]
```

## Installer verification

On Windows, the wizard disabled **Next** until acceptance, disabled it again after declining and blocked silent installation. A test install to a separate folder produced byte-identical copies of Reclaim.exe and LICENSE.txt. After the downloaded test installer was deleted, the Start menu shortcut launched the installed app and it closed with exit code 0. Uninstall removed the program, shortcut and Windows Apps entry.

![Reclaim wizard showing the MIT License before acceptance](setup-license.png)

## Portable application

Built for Windows x64 with CPython 3.12.16, PySide6 Essentials and Shiboken 6.12.1, and PyInstaller 6.22.3. The build uses the modular 0.1.0 source. The original archive is expanded here, with updated packaging and documentation.

The executable opened a responsive main window twice. The first shutdown exceeded five seconds and the test process was stopped. The second launch was allowed to initialize and closed normally with exit code 0.

## Known limitations

Use disposable test folders only. After the Overview update, a Windows run with pytest 9.2.0 and Qt offscreen produced 146 passes, 5 skips and 6 failures. The six checks also failed on the previous commit. They cover hidden folders, window sizing, and test filenames that Windows cannot create. The Overview fits at the minimum width in both themes. The all-page sizing check now stops at Storage.

An earlier run produced 131 passes, 5 skips and 21 failures, including missing merge outputs. Both runs redirected trash operations to temporary storage. Real Recycle Bin behavior remains unverified.

## Failures in the earlier Windows run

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
