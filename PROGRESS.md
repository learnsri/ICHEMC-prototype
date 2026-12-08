# PROGRESS — IChemC local demo

Phase: 6 (verify and hand over) | Completed: F01–F60 | Current: none | Build status: **verified complete** (see limitations)

Skills: preflight invoked `ponytail:ponytail` and `caveman:caveman` through the Skill tool (both returned "Launching skill"). Design reference `DOCS/design.md` confirmed to describe **IChemC** (WordPress/OceanWP, maroon `#3d0000`), not the Claude/Anthropic example.

Checks (no secrets recorded):
- `python -m pytest tests -q` → **176 passed, 0 failed, 0 skipped** (2026-10-27; run with no demo server on port 4179).
- Fresh virtualenv (runtime requirements.txt + pytest + opencv) → 176 passed; see "Fresh-venv check".
- `python scripts/browser_verify.py` (Playwright, Chromium 153, live `python app.py`) → **15 steps passed, 0 failed, 0 console/network problems**; evidence in `verify/browser-report.json` and `verify/screens/*.png`.
- Server log during the browser run: 0 tracebacks, 0 × HTTP 500 (only deliberate 400/403/404).
- Restart persistence: server stopped and restarted with `python app.py`; seeded + browser-created users, registration, published article and page all still present, login worked.
- Contrast (WCAG ratio, design colours): all text pairs ≥ 5.08:1 (e.g. white on `#3d0000` 17.5, link `#800000` on `#f1f1f1` 9.7, muted `#666` on `#f1f1f1` 5.1).

Browser: viewports 1440×1000, 1280×800, 768×1024, 390×844 (emulated touch) × 15 public pages: no horizontal overflow, no broken images. Screenshots: `verify/screens/` (home, event detail, checkout, check-in, submission, review, editor publish, article, admin reports, backups; 390px home/login/search).

Blockers: none. Not tested: physical camera, Firefox/Safari, real phones (see README "Known limitations").

Next: none.

## Feature register (ID | implementation location | test/evidence | status)

Test names are in `tests/` (`fa`=test_foundation_auth, `ev`=test_events, `pub`=test_publishing, `ops`=test_admin_ops, `lnk`=test_links); **B** = `scripts/browser_verify.py` step.

| ID | Implementation | Evidence | Status |
|---|---|---|---|
| F01 | base.html, static/css/tokens.css (design.md tokens), Assets via /media | B layout ×4 viewports + screenshots; ops `test_no_external_runtime_dependencies…` | Verified (not pixel-matched; fonts fall back locally) |
| F02 | public.home, home.html | fa `test_public_pages_render[/]`; lnk crawl ×6 roles | Verified |
| F03 | public.conference, admin events | fa `test_event_journal_article_pages…`; ops `test_event_family_crud_and_validation` (future edition) | Verified |
| F04 | public.people, people.html | ops `test_event_family_crud…`; B layout | Verified |
| F05 | public.programme / programme_pdf | pub `test_programme_pdf_is_readable_and_paged` (pypdf) | Verified |
| F06 | conference.html sponsors; admin sponsors (https-only URL) | ops `test_news_and_sponsors_validation` | Verified |
| F07 | public.contact; admin enquiries | fa `test_contact_validation_and_persistence`; ops `test_enquiry_reply_flow…` | Verified |
| F08 | base.html nav, nav.js, breadcrumbs | B desktop nav, mobile nav, keyboard focus; fa `test_nav_has_breadcrumbs…` | Verified |
| F09 | auth.py signup/login/logout/forgot/reset | fa `test_signup_validation…`, `test_login_failures_inactive_and_throttle`, `test_password_reset_generic_single_use_expiry`, `test_reset_inbox_is_owner_only` | Verified |
| F10 | auth.roles_required, user_roles | fa `test_role_matrix` (28 cases), `test_signup_cannot_choose_role`, `test_non_admin_cannot_change_roles` | Verified |
| F11 | auth.dashboard | ev `test_dashboard_is_owner_scoped`; B persona switch | Verified |
| F12 | commerce.register, events.register | ev `test_registration_non_member…`, `test_duplicate_wrong_event_closed_and_unauth`, `test_registration_deadline_enforced` | Verified |
| F13 | fee_categories, snapshot | ev `test_registration_non_member_and_price_is_server_side`, `test_snapshot_survives_fee_edit`; ops fee CRUD | Verified |
| F14 | commerce.check_membership | ev `test_member_rate_requires_valid_membership`, `test_student_declaration_required` | Verified |
| F15 | commerce.checkout/settle, registration.html | ev `test_checkout_success…`, `test_failure_cancel…`, `test_pending_resolves_once…`, `test_checkout_ownership_and_bad_input`, `test_no_card_fields…`; B attendee flow | Verified |
| F16 | events.receipt, admin payments | ev `test_receipt_pdf_and_access`, `test_ledger_totals_match_stored_amounts`; ops `test_csv_exports_match_database…` | Verified |
| F17 | commerce.request_refund/decide_refund | ev `test_refund_request_approve_once_revokes_ticket`, `test_refund_reject_keeps_ticket…` | Verified |
| F18 | db.notify, inbox, services/reminders.py | ops `test_inbox_owner_isolation…`, `test_reminders_created_once`, `test_enquiry_reply_flow…`; fa CLI test | Verified |
| F19 | guidelines table/admin, public.guidelines | ops `test_publishing_admin_family` (versioned PDF template); fa event pages | Verified |
| F20 | services/files.py | pub `test_manuscript_upload_validation` (9 cases), `test_supporting_files_allowed_types_and_limit`, `test_oversize_upload_is_413` | Verified |
| F21 | publishing.submission_new/edit | pub `test_target_picker_and_validation`, `test_draft_created_with_ordered_authors_and_version`, `test_target_consistency_db_check` | Verified |
| F22 | submission.html timeline | pub `test_review_submit_rules_and_confidential_note_privacy`, `test_revision_round…`; B research journey | Verified |
| F23 | publishing.editor_assign/extend | pub `test_assignment_conflicts_denied`, `test_assignment_deadline_validation_and_state` | Verified |
| F24 | publishing.review_* | pub `test_reviewer_access_is_scoped_and_anonymous`, `test_review_submit_rules…`; B review step | Verified |
| F25 | publishing.submission_revise | pub `test_revision_round_keeps_immutable_history`, `test_revision_requires_pdf…` | Verified |
| F26 | publishing.editor_decision | pub `test_decision_requires_review_or_documented_bypass`, `test_rejection_is_final` | Verified |
| F27 | editor_publish, issue_publish | pub `test_publish_needs_acceptance…`, `test_publish_to_draft_issue_stays_hidden…`, `test_empty_issue_cannot_be_published`; B journey | Verified |
| F28 | public.journal, journal_board | fa journal page; ops `test_publishing_admin_family` | Verified |
| F29 | public.article/article_pdf | pub `test_publish_to_draft_issue…` (PDF parsed); B journey | Verified |
| F30 | public.issue, editor.issues | fa `test_draft_issue_and_articles_hidden`; pub empty issue | Verified |
| F31 | public.search | fa `test_search_filters_and_empty_state` | Verified |
| F32 | publishing.editor_doi, doi_records | pub `test_doi_mock_state_machine` | Verified |
| F33 | public.proceedings(_pdf) | pub `test_event_abstract_published_to_proceedings_and_pdfs` | Verified |
| F34 | public.conference_archive | pub `test_archive_edition_preserves_programme_and_proceedings` | Verified |
| F35 | public.connections, admin integrations | ops `test_integrations_simulation_persisted_and_labelled` | Verified |
| F36 | commerce tickets, events.qr/ticket | ev `test_qr_decodes_to_same_token_and_ticket_pdf` (OpenCV decode), `test_tokens_are_unpredictable_and_distinct` | Verified |
| F37 | events.checkin_*, checkin.js, vendored html5-qrcode | ev `test_checkin_three_paths_share_validator…`, `test_checkin_denials`, `test_checkin_page_has_recovery_ui…`; B check-in (QR image decoded in Chromium, manual, camera-denied recovery) | Verified (no physical camera) |
| F38 | attendance table, commerce.check_in | ev duplicate/idempotency tests; B duplicate scan shows first time | Verified |
| F39 | events.certificate, verify page | ev `test_certificate_gated_readable_and_verifiable`, `test_certificate_revoked_after_refund…`; B certificate | Verified |
| F40 | admin RESOURCES engine | ops `test_pages_crud…`, `test_news_and_sponsors_validation`, `test_assets_and_services_resources`; B admin CRUD | Verified |
| F41 | admin events/tracks/sessions/slots/people/fees | ops `test_event_family_crud_and_validation`, `test_referenced_rows_cannot_be_deleted` | Verified |
| F42 | admin journals/issues/articles + publishing | ops `test_publishing_admin_family`; pub suite | Verified |
| F43 | admin.users/user_form | fa `test_last_admin_guard_and_self_protection`; ops `test_admin_user_creation_and_inactive_login` | Verified |
| F44 | admin.reports/report_csv | ops `test_csv_exports…`, `test_csv_formula_injection_neutralised`, `test_report_scope_by_role`; B CSV download | Verified |
| F45 | auth.py (scrypt, TOTP, CSRF), security headers | fa `test_totp_enrolment_login_challenge_and_no_bypass`, `test_mfa_disable…`, `test_csrf_required_on_mutations`, `test_security_headers…` | Verified (no production audit claimed) |
| F46 | services/files.py, public.media/file_download | pub `test_private_file_access_matrix`, `test_filename_sanitised…`; fa `test_missing_media_falls_back_and_traversal_blocked` | Verified |
| F47 | db.audit, append-only triggers | fa `test_audit_is_append_only`; ops `test_required_operations_are_audited_without_secrets` | Verified |
| F48 | admin.operations, /healthz | ops `test_operations_health_is_measured` | Verified |
| F49 | services/backup.py, admin backups | ops `test_backup_contents…`, `test_restore_round_trip…`, `test_malicious_and_corrupt_archives…` (10 cases), `test_zip_bomb_limits`, `test_failed_swap_rolls_back…`, `test_maintenance_lock…`; B backup/restore | Verified |
| F50 | help.html, README, DEMO_GUIDE | ops `test_help_pages_and_links_resolve` | Verified |
| F51 | app.py | fa `test_port_in_use_fails_without_fallback`, `test_server_binds_loopback_only…`; live `python app.py`, `netstat` = 127.0.0.1:4179 | Verified |
| F52 | SQLite + instance/uploads | fa `test_repeat_startup_keeps_data_and_secret`; live restart check | Verified |
| F53 | auth.demo_switch | fa `test_demo_switch_gating`, `test_non_demo_switch_persona…`; B persona switch | Verified |
| F54 | single SQLite DB, shared services | ev `test_connected_records_update_immediately` | Verified |
| F55 | services/seed.py | fa `test_seed_counts_and_valid_pdfs` | Verified |
| F56 | admin.demo_reset, `flask --app app seed` | ops `test_reset_restores_seed_and_preserves_inputs`; fa `test_flask_cli_seed_and_reminders` | Verified |
| F57 | banner, MOCK/SIMULATED labels | ops `test_demo_banner_and_service_labels_everywhere`; pub DOI page labels | Verified |
| F58 | pdfs.py, CSV | receipt/ticket/certificate/programme/proceedings/article PDFs parsed with pypdf; CSV parsed; B PDF fetches | Verified |
| F59 | templates, error handlers | lnk `test_every_reachable_link_and_asset_resolves` ×6 roles; ops `test_no_placeholder_code_in_source`; B error pages | Verified |
| F60 | tests/ + scripts/browser_verify.py | 176 pytest + 15 browser steps (this file) | Verified |

## Defects found and fixed during verification
- `base.html` reused variable `p` and blanked page bodies (caught by escaping test) → renamed.
- QR decode needed the Aruco detector in OpenCV 5; app QR codes are valid.
- Backup copy kept redacted MFA secret in free pages → `secure_delete` + `VACUUM`.
- Windows file lock on staged DB blocked cleanup → connection closed in `finally`.
- Author/editor pages linked to articles in draft issues (404) → links only when public.
- Issues created in admin lacked default `state` → default `draft`.
- Check-in denials returned 422 (console noise) → 200 with status in JSON.

## Fresh-venv check
New venv on a short path: `pip install -r requirements.txt pytest==9.1.1 opencv-python-headless==5.0.0.93` → exact pins in requirements.txt resolved; `python -m pytest tests -q` → **176 passed** (one flaky assertion, a bare `str(fid)` substring match, was fixed). Playwright was not installed in that venv (path-length limit of the scratch directory); browser steps ran in the main environment (playwright 1.63.0). Live demo reset to clean seed after verification.

## Performance patch (2026-10-27)
- Cause: `/media` served raw originals (hero 1.3 MB, conference banner 3.7 MB, photo 2.2 MB; Assets up to 15 MB) from a single-threaded server, so each big transfer blocked other requests.
- Fix: `ichemc/public.py` `_web_copy()` serves cached downscaled copy (max 1600 px, JPEG q82) of images >250 KB from `instance/media-cache/`; originals untouched, public static only, falls back to original on error. Backup: `public.py.bak-perf` in %TEMP%.
- Before/after (HTTP): home image bytes 7.2 MB -> 0.66 MB (1320/3696/2184 KB -> 117/275/265 KB); warm image fetch 100-220 ms.
- Tests: 175 passed, 1 skipped (port-4179-busy test, live demo running).
- Not done: real browser trace/scroll profiling, layout-shift (img width/height) fixes, mobile/desktop visual recheck. The ~2 s first-request delay seen from PowerShell is its localhost IPv6 fallback, not the app.
