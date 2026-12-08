-- IChemC demo schema (D1/SQLite), migrated unchanged from ../../schema.sql. Timestamps UTC ISO-8601; money INTEGER minor units.
CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
CREATE TABLE assets (id INTEGER PRIMARY KEY, relative_path TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, alt_text TEXT NOT NULL DEFAULT '', source_url TEXT, licensing_status TEXT NOT NULL DEFAULT 'unknown');
CREATE TABLE users (
  id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, display_name TEXT NOT NULL, affiliation TEXT NOT NULL DEFAULT '',
  password_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, is_seeded_persona INTEGER NOT NULL DEFAULT 0,
  mfa_secret TEXT, mfa_enabled INTEGER NOT NULL DEFAULT 0, persona_label TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE user_roles (user_id INTEGER NOT NULL REFERENCES users(id), role TEXT NOT NULL CHECK (role IN ('participant','author','reviewer','editor','admin')), UNIQUE(user_id, role));
CREATE INDEX ix_user_roles_user ON user_roles(user_id);
CREATE TABLE password_resets (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), token_hash TEXT NOT NULL UNIQUE, expires_at TEXT NOT NULL, used_at TEXT, created_at TEXT NOT NULL);
CREATE INDEX ix_pwreset_user ON password_resets(user_id);
CREATE TABLE auth_attempts (id INTEGER PRIMARY KEY, identity_digest TEXT NOT NULL, action TEXT NOT NULL, failed_at TEXT NOT NULL);
CREATE INDEX ix_auth_attempts ON auth_attempts(identity_digest, action, failed_at);
CREATE TABLE memberships (id INTEGER PRIMARY KEY, member_number TEXT NOT NULL UNIQUE, email TEXT NOT NULL, category TEXT NOT NULL, valid_until TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE events (
  id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '', theme TEXT NOT NULL DEFAULT '',
  start_at TEXT NOT NULL, end_at TEXT NOT NULL, venue TEXT NOT NULL, address TEXT NOT NULL DEFAULT '', contact_email TEXT NOT NULL,
  registration_open_at TEXT NOT NULL, registration_close_at TEXT NOT NULL, abstract_deadline TEXT NOT NULL, paper_deadline TEXT NOT NULL,
  archived INTEGER NOT NULL DEFAULT 0, published INTEGER NOT NULL DEFAULT 1, banner_asset_id INTEGER REFERENCES assets(id),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE tracks (id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES events(id), name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', UNIQUE(event_id, name));
CREATE INDEX ix_tracks_event ON tracks(event_id);
CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT NOT NULL, affiliation TEXT NOT NULL DEFAULT '', bio TEXT NOT NULL DEFAULT '', image_asset_id INTEGER REFERENCES assets(id), active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE event_people (id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES events(id), person_id INTEGER NOT NULL REFERENCES people(id), kind TEXT NOT NULL CHECK (kind IN ('speaker','organiser','committee')), committee_name TEXT NOT NULL DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0);
CREATE INDEX ix_event_people_event ON event_people(event_id); CREATE INDEX ix_event_people_person ON event_people(person_id);
CREATE TABLE sessions (id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES events(id), title TEXT NOT NULL, location TEXT NOT NULL DEFAULT '', start_at TEXT NOT NULL, end_at TEXT NOT NULL);
CREATE INDEX ix_sessions_event ON sessions(event_id);
CREATE TABLE presentation_slots (id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL REFERENCES sessions(id), submission_id INTEGER REFERENCES submissions(id), person_id INTEGER REFERENCES people(id), title TEXT NOT NULL, start_at TEXT NOT NULL, end_at TEXT NOT NULL);
CREATE INDEX ix_slots_session ON presentation_slots(session_id);
CREATE TABLE fee_categories (id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES events(id), label TEXT NOT NULL, amount_minor INTEGER NOT NULL CHECK (amount_minor >= 0), currency TEXT NOT NULL DEFAULT 'LKR', requires_membership INTEGER NOT NULL DEFAULT 0, requires_student_confirmation INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1);
CREATE INDEX ix_fees_event ON fee_categories(event_id);
CREATE TABLE registrations (
  id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES events(id), user_id INTEGER NOT NULL REFERENCES users(id), fee_category_id INTEGER NOT NULL REFERENCES fee_categories(id),
  member_id INTEGER REFERENCES memberships(id), student_confirmed INTEGER NOT NULL DEFAULT 0, amount_minor_snapshot INTEGER NOT NULL, currency TEXT NOT NULL DEFAULT 'LKR',
  state TEXT NOT NULL CHECK (state IN ('pending_payment','confirmed','cancelled','refunded')), created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(event_id, user_id));
CREATE INDEX ix_reg_user ON registrations(user_id); CREATE INDEX ix_reg_state ON registrations(state);
CREATE TABLE payments (
  id INTEGER PRIMARY KEY, registration_id INTEGER NOT NULL REFERENCES registrations(id), attempt_key TEXT NOT NULL UNIQUE, amount_minor INTEGER NOT NULL, currency TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('pending','succeeded','failed','cancelled')), provider TEXT NOT NULL DEFAULT 'mock', receipt_number TEXT UNIQUE, completed_at TEXT, created_at TEXT NOT NULL);
CREATE INDEX ix_pay_reg ON payments(registration_id);
CREATE TABLE refunds (id INTEGER PRIMARY KEY, payment_id INTEGER NOT NULL REFERENCES payments(id), requested_by INTEGER NOT NULL REFERENCES users(id), reason TEXT NOT NULL, amount_minor INTEGER NOT NULL, state TEXT NOT NULL CHECK (state IN ('requested','approved','rejected')), decided_by INTEGER REFERENCES users(id), decided_at TEXT, created_at TEXT NOT NULL);
CREATE INDEX ix_refund_pay ON refunds(payment_id);
CREATE TABLE tickets (id INTEGER PRIMARY KEY, registration_id INTEGER NOT NULL UNIQUE REFERENCES registrations(id), token_hash TEXT NOT NULL UNIQUE, nonce TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
CREATE TABLE attendance (id INTEGER PRIMARY KEY, registration_id INTEGER NOT NULL UNIQUE REFERENCES registrations(id), checked_in_by INTEGER NOT NULL REFERENCES users(id), checked_in_at TEXT NOT NULL);
CREATE TABLE certificates (id INTEGER PRIMARY KEY, registration_id INTEGER NOT NULL UNIQUE REFERENCES registrations(id), verification_code TEXT NOT NULL UNIQUE, issued_at TEXT NOT NULL, revoked_at TEXT);
CREATE TABLE files (id INTEGER PRIMARY KEY, storage_name TEXT NOT NULL UNIQUE, original_name TEXT NOT NULL, mime TEXT NOT NULL, byte_size INTEGER NOT NULL, sha256 TEXT NOT NULL, owner_id INTEGER REFERENCES users(id), purpose TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE journals (id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', editorial_policy TEXT NOT NULL DEFAULT '', ethics_policy TEXT NOT NULL DEFAULT '', review_policy TEXT NOT NULL DEFAULT '', licensing_policy TEXT NOT NULL DEFAULT '', publication_fee_text TEXT NOT NULL DEFAULT '', cover_asset_id INTEGER REFERENCES assets(id), published INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE journal_board (journal_id INTEGER NOT NULL REFERENCES journals(id), person_id INTEGER NOT NULL REFERENCES people(id), position TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0, UNIQUE(journal_id, person_id, position));
CREATE TABLE issues (id INTEGER PRIMARY KEY, journal_id INTEGER NOT NULL REFERENCES journals(id), volume INTEGER NOT NULL, number INTEGER NOT NULL, title TEXT NOT NULL DEFAULT '', publication_year INTEGER NOT NULL, publication_date TEXT, state TEXT NOT NULL CHECK (state IN ('draft','published')), cover_asset_id INTEGER REFERENCES assets(id), created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(journal_id, volume, number));
CREATE INDEX ix_issues_journal ON issues(journal_id);
CREATE TABLE submissions (
  id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id), event_id INTEGER REFERENCES events(id), journal_id INTEGER REFERENCES journals(id), track_id INTEGER REFERENCES tracks(id),
  kind TEXT NOT NULL DEFAULT 'full_paper' CHECK (kind IN ('abstract','full_paper')),
  title TEXT NOT NULL, abstract TEXT NOT NULL, keywords TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL CHECK (state IN ('draft','submitted','under_review','revision_requested','revised','accepted','rejected','published')),
  current_version_id INTEGER, accepted_version_id INTEGER, submitted_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  CHECK ((event_id IS NULL) <> (journal_id IS NULL)));
CREATE INDEX ix_sub_owner ON submissions(owner_id); CREATE INDEX ix_sub_state ON submissions(state);
CREATE TABLE submission_authors (id INTEGER PRIMARY KEY, submission_id INTEGER NOT NULL REFERENCES submissions(id), user_id INTEGER REFERENCES users(id), name TEXT NOT NULL, email TEXT NOT NULL, affiliation TEXT NOT NULL DEFAULT '', is_corresponding INTEGER NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL, UNIQUE(submission_id, sort_order));
CREATE TABLE manuscript_versions (id INTEGER PRIMARY KEY, submission_id INTEGER NOT NULL REFERENCES submissions(id), version_number INTEGER NOT NULL, file_id INTEGER REFERENCES files(id), author_note TEXT NOT NULL DEFAULT '', created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL, UNIQUE(submission_id, version_number));
CREATE TABLE supporting_files (id INTEGER PRIMARY KEY, submission_id INTEGER NOT NULL REFERENCES submissions(id), version_id INTEGER NOT NULL REFERENCES manuscript_versions(id), file_id INTEGER NOT NULL REFERENCES files(id));
CREATE INDEX ix_supp_version ON supporting_files(version_id);
CREATE TABLE review_assignments (id INTEGER PRIMARY KEY, submission_id INTEGER NOT NULL REFERENCES submissions(id), version_id INTEGER NOT NULL REFERENCES manuscript_versions(id), reviewer_id INTEGER NOT NULL REFERENCES users(id), assigned_by INTEGER NOT NULL REFERENCES users(id), due_at TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ('invited','accepted','declined','completed')), created_at TEXT NOT NULL, UNIQUE(version_id, reviewer_id));
CREATE INDEX ix_assign_reviewer ON review_assignments(reviewer_id);
CREATE TABLE reviews (id INTEGER PRIMARY KEY, assignment_id INTEGER NOT NULL UNIQUE REFERENCES review_assignments(id), rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5), recommendation TEXT NOT NULL CHECK (recommendation IN ('accept','revise','reject')), author_feedback TEXT NOT NULL, editor_note TEXT NOT NULL DEFAULT '', submitted_at TEXT NOT NULL);
CREATE TABLE decisions (id INTEGER PRIMARY KEY, submission_id INTEGER NOT NULL REFERENCES submissions(id), version_id INTEGER NOT NULL REFERENCES manuscript_versions(id), editor_id INTEGER NOT NULL REFERENCES users(id), decision TEXT NOT NULL CHECK (decision IN ('revision_requested','accepted','rejected')), reason TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE articles (id INTEGER PRIMARY KEY, submission_id INTEGER NOT NULL UNIQUE REFERENCES submissions(id), issue_id INTEGER REFERENCES issues(id), event_id INTEGER REFERENCES events(id), slug TEXT NOT NULL UNIQUE, title TEXT NOT NULL, abstract TEXT NOT NULL, keywords TEXT NOT NULL DEFAULT '', approved_file_id INTEGER REFERENCES files(id), publication_date TEXT, state TEXT NOT NULL CHECK (state IN ('draft','published')), created_at TEXT NOT NULL, updated_at TEXT NOT NULL, CHECK ((issue_id IS NULL) <> (event_id IS NULL)));
CREATE INDEX ix_art_issue ON articles(issue_id); CREATE INDEX ix_art_event ON articles(event_id);
CREATE TABLE doi_records (id INTEGER PRIMARY KEY, article_id INTEGER NOT NULL UNIQUE REFERENCES articles(id), local_identifier TEXT NOT NULL UNIQUE, state TEXT NOT NULL CHECK (state IN ('not_requested','queued','registered','failed')), error_text TEXT, is_mock INTEGER NOT NULL DEFAULT 1 CHECK (is_mock = 1), updated_at TEXT NOT NULL);
CREATE TABLE sponsors (id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '', logo_asset_id INTEGER REFERENCES assets(id), active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE event_sponsors (event_id INTEGER NOT NULL REFERENCES events(id), sponsor_id INTEGER NOT NULL REFERENCES sponsors(id), tier TEXT NOT NULL DEFAULT 'Supporter', sort_order INTEGER NOT NULL DEFAULT 0, UNIQUE(event_id, sponsor_id));
CREATE TABLE pages (id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, title TEXT NOT NULL, plain_body TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'page', published INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL);
CREATE TABLE announcements (id INTEGER PRIMARY KEY, title TEXT NOT NULL, plain_body TEXT NOT NULL, published INTEGER NOT NULL DEFAULT 1, published_at TEXT NOT NULL, image_asset_id INTEGER REFERENCES assets(id));
CREATE TABLE guidelines (id INTEGER PRIMARY KEY, event_id INTEGER REFERENCES events(id), journal_id INTEGER REFERENCES journals(id), title TEXT NOT NULL, version TEXT NOT NULL, plain_body TEXT NOT NULL, file_id INTEGER REFERENCES files(id), published INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
CREATE TABLE enquiries (id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL, subject TEXT NOT NULL, message TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'new' CHECK (state IN ('new','replied','closed')), reply_text TEXT, handled_by INTEGER REFERENCES users(id), created_at TEXT NOT NULL);
CREATE TABLE notifications (id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id), enquiry_id INTEGER REFERENCES enquiries(id), kind TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, is_mock INTEGER NOT NULL DEFAULT 1, read_at TEXT, created_at TEXT NOT NULL, dedupe_key TEXT UNIQUE, CHECK ((user_id IS NULL) <> (enquiry_id IS NULL)));
CREATE INDEX ix_notif_user ON notifications(user_id);
CREATE TABLE external_services (id INTEGER PRIMARY KEY, service_key TEXT NOT NULL UNIQUE, label TEXT NOT NULL, url TEXT NOT NULL DEFAULT '', mode TEXT NOT NULL CHECK (mode IN ('link','mock')), enabled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE integration_runs (id INTEGER PRIMARY KEY, service_id INTEGER NOT NULL REFERENCES external_services(id), entity_type TEXT NOT NULL, entity_id INTEGER, state TEXT NOT NULL CHECK (state IN ('queued','completed','failed')), summary TEXT NOT NULL, is_mock INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE audit_events (id INTEGER PRIMARY KEY, actor_id INTEGER, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT, result TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TABLE maintenance_records (id INTEGER PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', performed_by INTEGER REFERENCES users(id), performed_at TEXT NOT NULL, is_illustrative INTEGER NOT NULL DEFAULT 0);
CREATE TABLE backup_runs (id INTEGER PRIMARY KEY, filename TEXT NOT NULL, checksum TEXT NOT NULL, state TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '', created_by INTEGER, created_at TEXT NOT NULL);
