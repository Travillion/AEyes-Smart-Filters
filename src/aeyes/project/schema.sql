-- AEyes Project Database schema v1.
-- Fresh reconstruction from the committed design contracts. Do not edit an initialized database in place.
PRAGMA foreign_keys = ON;

CREATE TABLE schema_migration (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    description TEXT NOT NULL
);

CREATE TABLE project (
    project_id TEXT PRIMARY KEY,
    format_version INTEGER NOT NULL CHECK(format_version > 0),
    name TEXT NOT NULL,
    settings_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','archived')),
    active_source_revision_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    FOREIGN KEY(active_source_revision_id) REFERENCES source_media_revision(source_revision_id)
);

CREATE TABLE source_media_revision (
    source_revision_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    revision_number INTEGER NOT NULL CHECK(revision_number > 0),
    original_path TEXT NOT NULL,
    file_size INTEGER NOT NULL CHECK(file_size >= 0),
    sampled_fingerprint TEXT,
    fingerprint_algorithm TEXT,
    full_sha256 TEXT,
    duration_num INTEGER,
    duration_den INTEGER,
    verification_status TEXT NOT NULL CHECK(verification_status IN ('unverified','verified','mismatch','missing','unreadable','unstable')),
    supersedes_revision_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(project_id, revision_number),
    UNIQUE(project_id, source_revision_id),
    FOREIGN KEY(project_id, supersedes_revision_id) REFERENCES source_media_revision(project_id, source_revision_id),
    CHECK((duration_num IS NULL AND duration_den IS NULL) OR (duration_num IS NOT NULL AND duration_den IS NOT NULL AND duration_num >= 0 AND duration_den > 0))
);

CREATE TABLE source_media_location (
    location_id TEXT PRIMARY KEY,
    source_revision_id TEXT NOT NULL REFERENCES source_media_revision(source_revision_id),
    path TEXT NOT NULL,
    is_current INTEGER NOT NULL DEFAULT 0 CHECK(is_current IN (0,1)),
    verified_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE UNIQUE INDEX one_current_source_location ON source_media_location(source_revision_id) WHERE is_current=1;
CREATE UNIQUE INDEX one_source_location_per_path ON source_media_location(source_revision_id,path);

CREATE TABLE video_stream (
    stream_id TEXT PRIMARY KEY,
    source_revision_id TEXT NOT NULL REFERENCES source_media_revision(source_revision_id),
    stream_index INTEGER NOT NULL CHECK(stream_index >= 0),
    codec_name TEXT,
    width INTEGER CHECK(width IS NULL OR width > 0),
    height INTEGER CHECK(height IS NULL OR height > 0),
    time_base_num INTEGER NOT NULL CHECK(time_base_num > 0),
    time_base_den INTEGER NOT NULL CHECK(time_base_den > 0),
    avg_rate_num INTEGER,
    avg_rate_den INTEGER,
    color_metadata_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(source_revision_id, stream_index),
    CHECK((avg_rate_num IS NULL AND avg_rate_den IS NULL) OR (avg_rate_num IS NOT NULL AND avg_rate_den IS NOT NULL AND avg_rate_num > 0 AND avg_rate_den > 0))
);

CREATE TABLE canonical_frame (
    frame_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    source_revision_id TEXT NOT NULL REFERENCES source_media_revision(source_revision_id),
    stream_id TEXT NOT NULL REFERENCES video_stream(stream_id),
    pts INTEGER NOT NULL,
    UNIQUE(stream_id, pts),
    UNIQUE(project_id, source_revision_id, frame_id)
);

CREATE TABLE artifact (
    artifact_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    source_revision_id TEXT REFERENCES source_media_revision(source_revision_id),
    role TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    media_type TEXT,
    byte_length INTEGER CHECK(byte_length IS NULL OR byte_length >= 0),
    sha256 TEXT,
    availability_status TEXT NOT NULL DEFAULT 'unknown' CHECK(availability_status IN ('unknown','available','missing','corrupt')),
    retention_class TEXT NOT NULL DEFAULT 'normal',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(project_id, artifact_id)
);

CREATE TABLE frame_acquisition (
    acquisition_id TEXT PRIMARY KEY,
    frame_id TEXT NOT NULL REFERENCES canonical_frame(frame_id),
    source_revision_id TEXT NOT NULL REFERENCES source_media_revision(source_revision_id),
    requested_time_num INTEGER,
    requested_time_den INTEGER,
    actual_pts INTEGER,
    decoder TEXT,
    normalization_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL CHECK(status IN ('pending','acquired','failed')),
    artifact_id TEXT REFERENCES artifact(artifact_id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK((requested_time_num IS NULL AND requested_time_den IS NULL) OR (requested_time_num IS NOT NULL AND requested_time_den IS NOT NULL AND requested_time_den > 0))
);

CREATE TABLE frame_set (
    frame_set_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    source_revision_id TEXT NOT NULL REFERENCES source_media_revision(source_revision_id),
    purpose TEXT NOT NULL CHECK(purpose IN ('dsa_input','pass1_window_input','handoff_input','other')),
    status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','sealed')),
    member_count INTEGER,
    semantic_hash TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK((status='draft' AND member_count IS NULL AND semantic_hash IS NULL) OR (status='sealed' AND member_count >= 0 AND semantic_hash IS NOT NULL))
);
CREATE TABLE frame_set_member (
    frame_set_id TEXT NOT NULL REFERENCES frame_set(frame_set_id),
    ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
    frame_id TEXT NOT NULL REFERENCES canonical_frame(frame_id),
    PRIMARY KEY(frame_set_id, ordinal),
    UNIQUE(frame_set_id, frame_id)
);

CREATE TABLE taxonomy (
    taxonomy_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE taxonomy_revision (
    taxonomy_revision_id TEXT PRIMARY KEY,
    taxonomy_id TEXT NOT NULL REFERENCES taxonomy(taxonomy_id),
    revision_number INTEGER NOT NULL CHECK(revision_number > 0),
    definition_json TEXT NOT NULL,
    UNIQUE(taxonomy_id, revision_number)
);
CREATE TABLE taxonomy_category (
    category_id TEXT PRIMARY KEY,
    taxonomy_revision_id TEXT NOT NULL REFERENCES taxonomy_revision(taxonomy_revision_id),
    name TEXT NOT NULL,
    UNIQUE(taxonomy_revision_id, category_id),
    UNIQUE(taxonomy_revision_id, name)
);
CREATE TABLE taxonomy_subcategory (
    subcategory_id TEXT PRIMARY KEY,
    category_id TEXT NOT NULL REFERENCES taxonomy_category(category_id),
    name TEXT NOT NULL,
    UNIQUE(category_id, subcategory_id),
    UNIQUE(category_id, name)
);

CREATE TABLE dsa_target (
    target_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    name TEXT NOT NULL
);
CREATE TABLE dsa_target_revision (
    target_revision_id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL REFERENCES dsa_target(target_id),
    revision_number INTEGER NOT NULL CHECK(revision_number > 0),
    prompt TEXT NOT NULL,
    exclusions_json TEXT NOT NULL DEFAULT '[]',
    taxonomy_revision_id TEXT REFERENCES taxonomy_revision(taxonomy_revision_id),
    category_id TEXT REFERENCES taxonomy_category(category_id),
    UNIQUE(target_id, revision_number)
);
CREATE TABLE pass1_scan_profile (
    profile_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    name TEXT NOT NULL
);
CREATE TABLE pass1_scan_profile_revision (
    profile_revision_id TEXT PRIMARY KEY,
    profile_id TEXT NOT NULL REFERENCES pass1_scan_profile(profile_id),
    revision_number INTEGER NOT NULL CHECK(revision_number > 0),
    taxonomy_revision_id TEXT NOT NULL REFERENCES taxonomy_revision(taxonomy_revision_id),
    configuration_json TEXT NOT NULL,
    UNIQUE(profile_id, revision_number)
);

CREATE TABLE project_operation (
    operation_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    operation_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','completed','failed','cancelled','interrupted')),
    lease_owner TEXT,
    lease_expires_at TEXT,
    heartbeat_at TEXT,
    attempt_number INTEGER NOT NULL DEFAULT 1 CHECK(attempt_number > 0),
    state_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT,
    completed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE dsa_request (
    dsa_request_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    source_revision_id TEXT NOT NULL REFERENCES source_media_revision(source_revision_id),
    target_revision_id TEXT NOT NULL REFERENCES dsa_target_revision(target_revision_id),
    input_frame_set_id TEXT NOT NULL REFERENCES frame_set(frame_set_id),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','running','completed','partial','failed','cancelled','interrupted')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE pass1_scan (
    pass1_scan_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    source_revision_id TEXT NOT NULL REFERENCES source_media_revision(source_revision_id),
    profile_revision_id TEXT NOT NULL REFERENCES pass1_scan_profile_revision(profile_revision_id),
    input_frame_set_id TEXT NOT NULL REFERENCES frame_set(frame_set_id),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','running','completed','partial','failed','cancelled','interrupted')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE model_run (
    model_run_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    source_revision_id TEXT NOT NULL REFERENCES source_media_revision(source_revision_id),
    workflow_type TEXT NOT NULL CHECK(workflow_type IN ('dsa','pass1','pass2')),
    input_frame_set_id TEXT NOT NULL REFERENCES frame_set(frame_set_id),
    dsa_request_id TEXT REFERENCES dsa_request(dsa_request_id),
    pass1_scan_id TEXT REFERENCES pass1_scan(pass1_scan_id),
    target_revision_id TEXT REFERENCES dsa_target_revision(target_revision_id),
    profile_revision_id TEXT REFERENCES pass1_scan_profile_revision(profile_revision_id),
    pass2_run_id TEXT REFERENCES pass2_run(pass2_run_id),
    model_name TEXT NOT NULL,
    configuration_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','running','completed','partial','failed','cancelled','interrupted')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    completed_at TEXT,
    UNIQUE(dsa_request_id),
    UNIQUE(pass1_scan_id)
);
CREATE TABLE model_invocation (
    invocation_id TEXT PRIMARY KEY,
    model_run_id TEXT NOT NULL REFERENCES model_run(model_run_id),
    attempt_number INTEGER NOT NULL CHECK(attempt_number > 0),
    status TEXT NOT NULL CHECK(status IN ('submitted','completed','invalid','execution_failed')),
    request_json TEXT NOT NULL DEFAULT '{}',
    response_text TEXT,
    error_text TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(model_run_id, attempt_number)
);
CREATE TABLE invocation_frame (
    invocation_frame_id TEXT PRIMARY KEY,
    invocation_id TEXT NOT NULL REFERENCES model_invocation(invocation_id),
    frame_id TEXT NOT NULL REFERENCES canonical_frame(frame_id),
    acquisition_id TEXT REFERENCES frame_acquisition(acquisition_id),
    processing_status TEXT NOT NULL CHECK(processing_status IN ('pending','assessed','skipped','unsupported','failed')),
    UNIQUE(invocation_id, frame_id)
);
CREATE TABLE model_assessment (
    assessment_id TEXT PRIMARY KEY,
    invocation_frame_id TEXT NOT NULL REFERENCES invocation_frame(invocation_frame_id),
    assessment_type TEXT NOT NULL CHECK(assessment_type IN ('dsa','pass1')),
    visible INTEGER CHECK(visible IN (0,1)),
    category_id TEXT REFERENCES taxonomy_category(category_id),
    subcategory_id TEXT REFERENCES taxonomy_subcategory(subcategory_id),
    description TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX one_dsa_assessment_per_invocation_frame ON model_assessment(invocation_frame_id) WHERE assessment_type='dsa';
CREATE UNIQUE INDEX one_pass1_finding_per_tuple ON model_assessment(invocation_frame_id, category_id, ifnull(subcategory_id,'')) WHERE assessment_type='pass1';
CREATE TABLE run_frame_coverage (
    coverage_id TEXT PRIMARY KEY,
    model_run_id TEXT NOT NULL REFERENCES model_run(model_run_id),
    frame_id TEXT NOT NULL REFERENCES canonical_frame(frame_id),
    invocation_frame_id TEXT REFERENCES invocation_frame(invocation_frame_id),
    status TEXT NOT NULL CHECK(status IN ('pending','completed','skipped','unsupported','failed')),
    UNIQUE(model_run_id, frame_id)
);

CREATE TABLE review_scope (
    review_scope_id TEXT PRIMARY KEY,
    scope_type TEXT NOT NULL CHECK(scope_type IN ('dsa_target','taxonomy')),
    target_revision_id TEXT REFERENCES dsa_target_revision(target_revision_id),
    taxonomy_revision_id TEXT REFERENCES taxonomy_revision(taxonomy_revision_id),
    category_id TEXT REFERENCES taxonomy_category(category_id),
    subcategory_id TEXT REFERENCES taxonomy_subcategory(subcategory_id),
    definition_hash TEXT NOT NULL
);
CREATE TABLE human_assessment (
    human_assessment_id TEXT PRIMARY KEY,
    frame_id TEXT NOT NULL REFERENCES canonical_frame(frame_id),
    review_scope_id TEXT NOT NULL REFERENCES review_scope(review_scope_id),
    decision TEXT NOT NULL,
    notes TEXT,
    supersedes_assessment_id TEXT REFERENCES human_assessment(human_assessment_id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE UNIQUE INDEX one_root_human_assessment ON human_assessment(frame_id, review_scope_id) WHERE supersedes_assessment_id IS NULL;
CREATE UNIQUE INDEX one_human_successor ON human_assessment(supersedes_assessment_id) WHERE supersedes_assessment_id IS NOT NULL;

CREATE TABLE range_selection (
    range_selection_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    source_revision_id TEXT NOT NULL REFERENCES source_media_revision(source_revision_id),
    status TEXT NOT NULL DEFAULT 'draft'
);
CREATE TABLE range_selection_revision (
    range_revision_id TEXT PRIMARY KEY,
    range_selection_id TEXT NOT NULL REFERENCES range_selection(range_selection_id),
    revision_number INTEGER NOT NULL CHECK(revision_number > 0),
    selection_semantics_version TEXT NOT NULL DEFAULT 'inclusive-pts-v1',
    semantic_hash TEXT NOT NULL,
    UNIQUE(range_selection_id, revision_number)
);
CREATE TABLE range_selection_entry (
    range_entry_id TEXT PRIMARY KEY,
    range_revision_id TEXT NOT NULL REFERENCES range_selection_revision(range_revision_id),
    ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
    stream_id TEXT NOT NULL REFERENCES video_stream(stream_id),
    start_frame_id TEXT NOT NULL REFERENCES canonical_frame(frame_id),
    end_frame_id TEXT NOT NULL REFERENCES canonical_frame(frame_id),
    leading_padding INTEGER NOT NULL DEFAULT 0 CHECK(leading_padding >= 0),
    trailing_padding INTEGER NOT NULL DEFAULT 0 CHECK(trailing_padding >= 0),
    UNIQUE(range_revision_id, ordinal)
);

CREATE TABLE handoff (
    handoff_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    source_revision_id TEXT NOT NULL REFERENCES source_media_revision(source_revision_id),
    range_revision_id TEXT NOT NULL REFERENCES range_selection_revision(range_revision_id),
    status TEXT NOT NULL DEFAULT 'preparing' CHECK(status IN ('preparing','ready')),
    semantic_hash TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE handoff_frame (
    handoff_id TEXT NOT NULL REFERENCES handoff(handoff_id),
    frame_id TEXT NOT NULL REFERENCES canonical_frame(frame_id),
    acquisition_id TEXT REFERENCES frame_acquisition(acquisition_id),
    origin_type TEXT NOT NULL CHECK(origin_type IN ('analysis','padding','gap_fill')),
    ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
    PRIMARY KEY(handoff_id, frame_id),
    UNIQUE(handoff_id, ordinal)
);
CREATE TABLE handoff_frame_range (
    handoff_id TEXT NOT NULL,
    frame_id TEXT NOT NULL,
    range_entry_id TEXT NOT NULL REFERENCES range_selection_entry(range_entry_id),
    PRIMARY KEY(handoff_id, frame_id, range_entry_id),
    FOREIGN KEY(handoff_id, frame_id) REFERENCES handoff_frame(handoff_id, frame_id)
);

CREATE TABLE block_builder_revision (
    block_builder_revision_id TEXT PRIMARY KEY,
    handoff_id TEXT NOT NULL REFERENCES handoff(handoff_id),
    revision_number INTEGER NOT NULL CHECK(revision_number > 0),
    status TEXT NOT NULL CHECK(status IN ('draft','finalized')),
    semantic_hash TEXT,
    UNIQUE(handoff_id, revision_number)
);
CREATE TABLE block_builder_decision (
    decision_id TEXT PRIMARY KEY,
    block_builder_revision_id TEXT NOT NULL REFERENCES block_builder_revision(block_builder_revision_id),
    frame_id TEXT NOT NULL REFERENCES canonical_frame(frame_id),
    decision TEXT NOT NULL CHECK(decision IN ('CUT','KEEP')),
    UNIQUE(block_builder_revision_id, frame_id)
);

CREATE TABLE pass2_run (
    pass2_run_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project(project_id),
    source_revision_id TEXT NOT NULL REFERENCES source_media_revision(source_revision_id),
    handoff_id TEXT NOT NULL REFERENCES handoff(handoff_id),
    block_builder_revision_id TEXT NOT NULL REFERENCES block_builder_revision(block_builder_revision_id),
    handoff_hash TEXT NOT NULL,
    block_builder_hash TEXT NOT NULL,
    configuration_json TEXT NOT NULL,
    configuration_hash TEXT NOT NULL,
    result_hash TEXT,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','running','completed','failed','cancelled','interrupted')),
    started_at TEXT,
    completed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE pass2_boundary_task (
    boundary_task_id TEXT PRIMARY KEY,
    pass2_run_id TEXT NOT NULL REFERENCES pass2_run(pass2_run_id),
    boundary_type TEXT NOT NULL CHECK(boundary_type IN ('start','end')),
    keep_frame_id TEXT NOT NULL REFERENCES canonical_frame(frame_id),
    cut_frame_id TEXT NOT NULL REFERENCES canonical_frame(frame_id),
    ordinal INTEGER NOT NULL DEFAULT 0 CHECK(ordinal >= 0),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','resolved','failed')),
    UNIQUE(pass2_run_id, ordinal)
);
CREATE TABLE pass2_boundary_result (
    boundary_result_id TEXT PRIMARY KEY,
    boundary_task_id TEXT NOT NULL REFERENCES pass2_boundary_task(boundary_task_id),
    method TEXT NOT NULL CHECK(method IN ('scdet','vision','block_builder_fallback')),
    selected_frame_id TEXT NOT NULL REFERENCES canonical_frame(frame_id),
    invocation_id TEXT REFERENCES model_invocation(invocation_id),
    UNIQUE(boundary_task_id)
);
CREATE TABLE pass2_cut_interval (
    cut_interval_id TEXT PRIMARY KEY,
    pass2_run_id TEXT NOT NULL REFERENCES pass2_run(pass2_run_id),
    start_result_id TEXT NOT NULL REFERENCES pass2_boundary_result(boundary_result_id),
    end_result_id TEXT NOT NULL REFERENCES pass2_boundary_result(boundary_result_id),
    start_time_num INTEGER NOT NULL,
    end_time_num INTEGER NOT NULL,
    time_base_num INTEGER NOT NULL CHECK(time_base_num > 0),
    time_base_den INTEGER NOT NULL CHECK(time_base_den > 0),
    ordinal INTEGER NOT NULL DEFAULT 0 CHECK(ordinal >= 0),
    UNIQUE(pass2_run_id, ordinal),
    UNIQUE(start_result_id),
    UNIQUE(end_result_id),
    CHECK(end_time_num > start_time_num)
);

CREATE TABLE reconstruction_recipe (
    recipe_id TEXT PRIMARY KEY,
    output_artifact_id TEXT NOT NULL REFERENCES artifact(artifact_id),
    recipe_type TEXT NOT NULL,
    configuration_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE artifact_dependency (
    recipe_id TEXT NOT NULL REFERENCES reconstruction_recipe(recipe_id),
    input_artifact_id TEXT NOT NULL REFERENCES artifact(artifact_id),
    PRIMARY KEY(recipe_id, input_artifact_id)
);


-- Durable operation lifecycle and worker lease invariants.

CREATE TRIGGER dsa_request_identity_guard
BEFORE UPDATE ON dsa_request
WHEN NEW.dsa_request_id<>OLD.dsa_request_id
  OR NEW.project_id<>OLD.project_id
  OR NEW.source_revision_id<>OLD.source_revision_id
  OR NEW.target_revision_id<>OLD.target_revision_id
  OR NEW.input_frame_set_id<>OLD.input_frame_set_id
  OR NEW.created_at<>OLD.created_at
BEGIN
  SELECT RAISE(ABORT,'DSA request identity is immutable');
END;

CREATE TRIGGER dsa_request_status_guard
BEFORE UPDATE OF status ON dsa_request
WHEN NEW.status<>OLD.status
BEGIN
  SELECT CASE WHEN NOT (
    (OLD.status='pending' AND NEW.status IN ('running','failed','cancelled'))
    OR (OLD.status='running' AND NEW.status IN ('completed','partial','failed','cancelled','interrupted'))
    OR (OLD.status='interrupted' AND NEW.status IN ('running','partial','failed','cancelled'))
  ) THEN RAISE(ABORT,'invalid DSA request status transition') END;
  SELECT CASE WHEN EXISTS (
    SELECT 1 FROM model_run m
    WHERE m.dsa_request_id=OLD.dsa_request_id AND m.status<>NEW.status
  ) THEN RAISE(ABORT,'DSA request status must match its model run') END;
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM model_run m WHERE m.dsa_request_id=OLD.dsa_request_id
  ) AND NEW.status NOT IN ('failed','cancelled')
    THEN RAISE(ABORT,'DSA request without a model run may only fail or cancel') END;
END;

CREATE TRIGGER dsa_request_delete_guard
BEFORE DELETE ON dsa_request
BEGIN
  SELECT RAISE(ABORT,'DSA request history is append-only');
END;

CREATE TRIGGER pass1_scan_identity_guard
BEFORE UPDATE ON pass1_scan
WHEN NEW.pass1_scan_id<>OLD.pass1_scan_id
  OR NEW.project_id<>OLD.project_id
  OR NEW.source_revision_id<>OLD.source_revision_id
  OR NEW.profile_revision_id<>OLD.profile_revision_id
  OR NEW.input_frame_set_id<>OLD.input_frame_set_id
  OR NEW.created_at<>OLD.created_at
BEGIN
  SELECT RAISE(ABORT,'Pass 1 scan identity is immutable');
END;

CREATE TRIGGER pass1_scan_status_guard
BEFORE UPDATE OF status ON pass1_scan
WHEN NEW.status<>OLD.status
BEGIN
  SELECT CASE WHEN NOT (
    (OLD.status='pending' AND NEW.status IN ('running','failed','cancelled'))
    OR (OLD.status='running' AND NEW.status IN ('completed','partial','failed','cancelled','interrupted'))
    OR (OLD.status='interrupted' AND NEW.status IN ('running','partial','failed','cancelled'))
  ) THEN RAISE(ABORT,'invalid Pass 1 scan status transition') END;
  SELECT CASE WHEN EXISTS (
    SELECT 1 FROM model_run m
    WHERE m.pass1_scan_id=OLD.pass1_scan_id AND m.status<>NEW.status
  ) THEN RAISE(ABORT,'Pass 1 scan status must match its model run') END;
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM model_run m WHERE m.pass1_scan_id=OLD.pass1_scan_id
  ) AND NEW.status NOT IN ('failed','cancelled')
    THEN RAISE(ABORT,'Pass 1 scan without a model run may only fail or cancel') END;
END;

CREATE TRIGGER pass1_scan_delete_guard
BEFORE DELETE ON pass1_scan
BEGIN
  SELECT RAISE(ABORT,'Pass 1 scan history is append-only');
END;

CREATE TRIGGER model_run_parent_status_sync
AFTER UPDATE OF status ON model_run
WHEN NEW.status<>OLD.status
BEGIN
  UPDATE dsa_request SET status=NEW.status
  WHERE dsa_request_id=NEW.dsa_request_id AND status<>NEW.status;
  UPDATE pass1_scan SET status=NEW.status
  WHERE pass1_scan_id=NEW.pass1_scan_id AND status<>NEW.status;
END;

CREATE TRIGGER project_operation_insert_state_guard
BEFORE INSERT ON project_operation
WHEN NEW.status<>'queued' OR NEW.lease_owner IS NOT NULL
  OR NEW.lease_expires_at IS NOT NULL OR NEW.heartbeat_at IS NOT NULL
  OR NEW.started_at IS NOT NULL OR NEW.completed_at IS NOT NULL
BEGIN
  SELECT RAISE(ABORT,'new project operations must start queued without a lease');
END;

CREATE TRIGGER project_operation_identity_guard
BEFORE UPDATE ON project_operation
WHEN NEW.operation_id<>OLD.operation_id
  OR NEW.project_id<>OLD.project_id
  OR NEW.operation_type<>OLD.operation_type
  OR NEW.created_at<>OLD.created_at
  OR (NEW.attempt_number<>OLD.attempt_number AND NOT (
      OLD.status='interrupted' AND NEW.status='running'
      AND NEW.attempt_number=OLD.attempt_number+1
  ))
BEGIN
  SELECT RAISE(ABORT,'project operation identity is immutable');
END;

CREATE TRIGGER project_operation_transition_guard
BEFORE UPDATE OF status ON project_operation
WHEN NEW.status<>OLD.status
BEGIN
  SELECT CASE WHEN NOT (
      (OLD.status='queued' AND NEW.status IN ('running','cancelled'))
      OR (OLD.status='running' AND NEW.status IN ('completed','failed','cancelled','interrupted'))
      OR (OLD.status='interrupted' AND NEW.status IN ('running','failed','cancelled'))
  ) THEN RAISE(ABORT,'invalid project operation status transition') END;
END;

CREATE TRIGGER project_operation_lease_guard
BEFORE UPDATE ON project_operation
BEGIN
  SELECT CASE WHEN NEW.status='running' AND (
      NEW.lease_owner IS NULL OR trim(NEW.lease_owner)=''
      OR NEW.lease_expires_at IS NULL OR NEW.heartbeat_at IS NULL
      OR NEW.started_at IS NULL OR NEW.completed_at IS NOT NULL
      OR NEW.lease_expires_at<=NEW.heartbeat_at
  ) THEN RAISE(ABORT,'running project operation requires a valid worker lease') END;
  SELECT CASE WHEN NEW.status<>'running' AND (
      NEW.lease_owner IS NOT NULL OR NEW.lease_expires_at IS NOT NULL
      OR NEW.heartbeat_at IS NOT NULL
  ) THEN RAISE(ABORT,'non-running project operation cannot retain a worker lease') END;
  SELECT CASE WHEN NEW.status IN ('completed','failed','cancelled')
      AND NEW.completed_at IS NULL
    THEN RAISE(ABORT,'terminal project operation requires completed_at') END;
  SELECT CASE WHEN NEW.status IN ('queued','running','interrupted')
      AND NEW.completed_at IS NOT NULL
    THEN RAISE(ABORT,'non-terminal project operation cannot have completed_at') END;
END;

CREATE TRIGGER project_operation_immutable_delete
BEFORE DELETE ON project_operation
BEGIN
  SELECT RAISE(ABORT,'project operation history is append-only');
END;

-- Model-run completion is derived from exact input-frame coverage.
CREATE TRIGGER model_run_insert_state_guard
BEFORE INSERT ON model_run
WHEN NEW.status<>'pending' OR NEW.completed_at IS NOT NULL
BEGIN
  SELECT RAISE(ABORT,'new model runs must start pending');
END;

CREATE TRIGGER model_run_identity_guard
BEFORE UPDATE ON model_run
WHEN NEW.model_run_id<>OLD.model_run_id
  OR NEW.project_id<>OLD.project_id
  OR NEW.source_revision_id<>OLD.source_revision_id
  OR NEW.workflow_type<>OLD.workflow_type
  OR NEW.input_frame_set_id<>OLD.input_frame_set_id
  OR NEW.dsa_request_id IS NOT OLD.dsa_request_id
  OR NEW.pass1_scan_id IS NOT OLD.pass1_scan_id
  OR NEW.target_revision_id IS NOT OLD.target_revision_id
  OR NEW.profile_revision_id IS NOT OLD.profile_revision_id
  OR NEW.pass2_run_id IS NOT OLD.pass2_run_id
  OR NEW.model_name<>OLD.model_name
  OR NEW.configuration_json<>OLD.configuration_json
  OR NEW.created_at<>OLD.created_at
BEGIN
  SELECT RAISE(ABORT,'model run identity and configuration are immutable');
END;

CREATE TRIGGER model_run_transition_guard
BEFORE UPDATE OF status ON model_run
WHEN NEW.status<>OLD.status
BEGIN
  SELECT CASE WHEN NOT (
      (OLD.status='pending' AND NEW.status IN ('running','failed','cancelled'))
      OR (OLD.status='running' AND NEW.status IN ('completed','partial','failed','cancelled','interrupted'))
      OR (OLD.status='interrupted' AND NEW.status IN ('running','partial','failed','cancelled'))
  ) THEN RAISE(ABORT,'invalid model run status transition') END;
END;

CREATE TRIGGER model_run_completion_guard
BEFORE UPDATE OF status ON model_run
WHEN NEW.status IN ('completed','partial')
BEGIN
  SELECT CASE WHEN NOT EXISTS (
      SELECT 1 FROM frame_set fs
      WHERE fs.frame_set_id=NEW.input_frame_set_id AND fs.status='sealed'
  ) THEN RAISE(ABORT,'model run requires a sealed input frame set') END;
  SELECT CASE WHEN NEW.status='completed' AND (
      (SELECT count(*) FROM frame_set_member m WHERE m.frame_set_id=NEW.input_frame_set_id)=0
      OR EXISTS (
        SELECT 1 FROM frame_set_member m
        LEFT JOIN run_frame_coverage c
          ON c.model_run_id=NEW.model_run_id AND c.frame_id=m.frame_id
        WHERE m.frame_set_id=NEW.input_frame_set_id
          AND (c.coverage_id IS NULL OR c.status<>'completed')
      )
  ) THEN RAISE(ABORT,'completed model run requires completed coverage for every input frame') END;
  SELECT CASE WHEN NEW.status='partial' AND (
      NOT EXISTS (
        SELECT 1 FROM run_frame_coverage c
        WHERE c.model_run_id=NEW.model_run_id AND c.status='completed'
      )
      OR NOT EXISTS (
        SELECT 1 FROM frame_set_member m
        LEFT JOIN run_frame_coverage c
          ON c.model_run_id=NEW.model_run_id AND c.frame_id=m.frame_id
        WHERE m.frame_set_id=NEW.input_frame_set_id
          AND (c.coverage_id IS NULL OR c.status<>'completed')
      )
  ) THEN RAISE(ABORT,'partial model run requires both completed and unresolved input coverage') END;
END;

CREATE TRIGGER model_run_completed_at_guard
BEFORE UPDATE ON model_run
BEGIN
  SELECT CASE WHEN NEW.status IN ('completed','partial','failed','cancelled')
      AND NEW.completed_at IS NULL
    THEN RAISE(ABORT,'terminal model run requires completed_at') END;
  SELECT CASE WHEN NEW.status IN ('pending','running','interrupted')
      AND NEW.completed_at IS NOT NULL
    THEN RAISE(ABORT,'non-terminal model run cannot have completed_at') END;
END;

CREATE TRIGGER model_run_immutable_delete
BEFORE DELETE ON model_run
BEGIN
  SELECT RAISE(ABORT,'model run history is append-only');
END;

-- An invocation is one immutable attempt; terminal attempts are never reopened.
CREATE TRIGGER model_invocation_insert_state_guard
BEFORE INSERT ON model_invocation
WHEN NEW.status<>'submitted'
BEGIN
  SELECT RAISE(ABORT,'new model invocations must start submitted');
END;

CREATE TRIGGER model_invocation_transition_guard
BEFORE UPDATE ON model_invocation
WHEN NEW.invocation_id<>OLD.invocation_id
  OR NEW.model_run_id<>OLD.model_run_id
  OR NEW.attempt_number<>OLD.attempt_number
  OR NEW.request_json<>OLD.request_json
  OR NEW.created_at<>OLD.created_at
  OR OLD.status<>'submitted'
  OR NEW.status NOT IN ('completed','invalid','execution_failed')
BEGIN
  SELECT RAISE(ABORT,'model invocation is immutable after its single terminal transition');
END;

CREATE TRIGGER model_invocation_immutable_delete
BEFORE DELETE ON model_invocation
BEGIN
  SELECT RAISE(ABORT,'model invocation history is append-only');
END;

-- Frame processing is terminal once assessed, intentionally excluded, or failed.
CREATE TRIGGER invocation_frame_transition_guard
BEFORE UPDATE ON invocation_frame
WHEN NEW.invocation_frame_id<>OLD.invocation_frame_id
  OR NEW.invocation_id<>OLD.invocation_id
  OR NEW.frame_id<>OLD.frame_id
  OR OLD.processing_status<>'pending'
  OR NEW.processing_status NOT IN ('assessed','skipped','unsupported','failed')
BEGIN
  SELECT RAISE(ABORT,'invocation frame is immutable after terminal processing');
END;

CREATE TRIGGER invocation_frame_immutable_delete
BEFORE DELETE ON invocation_frame
BEGIN
  SELECT RAISE(ABORT,'invocation frame history is append-only');
END;

CREATE TRIGGER run_coverage_transition_guard
BEFORE UPDATE ON run_frame_coverage
WHEN NEW.coverage_id<>OLD.coverage_id
  OR NEW.model_run_id<>OLD.model_run_id
  OR NEW.frame_id<>OLD.frame_id
  OR OLD.status<>'pending'
  OR NEW.status NOT IN ('completed','skipped','unsupported','failed')
BEGIN
  SELECT RAISE(ABORT,'run frame coverage is immutable after terminal outcome');
END;

CREATE TRIGGER run_coverage_immutable_delete
BEFORE DELETE ON run_frame_coverage
BEGIN
  SELECT RAISE(ABORT,'run frame coverage history is append-only');
END;


CREATE TRIGGER project_operation_terminal_update_guard
BEFORE UPDATE ON project_operation
WHEN OLD.status IN ('completed','failed','cancelled')
BEGIN
  SELECT RAISE(ABORT,'terminal project operation is immutable');
END;

CREATE TRIGGER model_run_terminal_update_guard
BEFORE UPDATE ON model_run
WHEN OLD.status IN ('completed','partial','failed','cancelled')
  AND (NEW.status<>OLD.status OR NEW.completed_at IS NOT OLD.completed_at)
BEGIN
  SELECT RAISE(ABORT,'terminal model run is immutable');
END;

CREATE TRIGGER frame_set_sealed_update_guard
BEFORE UPDATE ON frame_set
WHEN OLD.status='sealed' AND (
  NEW.frame_set_id<>OLD.frame_set_id OR NEW.project_id<>OLD.project_id
  OR NEW.source_revision_id<>OLD.source_revision_id OR NEW.purpose<>OLD.purpose
  OR NEW.status<>OLD.status OR NEW.member_count<>OLD.member_count
  OR NEW.semantic_hash<>OLD.semantic_hash OR NEW.created_at<>OLD.created_at
)
BEGIN
  SELECT RAISE(ABORT,'sealed frame set is immutable');
END;

CREATE TRIGGER frame_set_sealed_delete_guard
BEFORE DELETE ON frame_set
WHEN OLD.status='sealed'
BEGIN
  SELECT RAISE(ABORT,'sealed frame set is immutable');
END;

CREATE TRIGGER frame_acquisition_update_guard
BEFORE UPDATE ON frame_acquisition
WHEN NEW.acquisition_id<>OLD.acquisition_id
  OR NEW.frame_id<>OLD.frame_id
  OR NEW.source_revision_id<>OLD.source_revision_id
  OR NEW.requested_time_num IS NOT OLD.requested_time_num
  OR NEW.requested_time_den IS NOT OLD.requested_time_den
  OR NEW.normalization_json<>OLD.normalization_json
  OR NEW.created_at<>OLD.created_at
  OR OLD.status<>'pending'
  OR NEW.status NOT IN ('acquired','failed')
BEGIN
  SELECT RAISE(ABORT,'frame acquisition is immutable after its terminal outcome');
END;

CREATE TRIGGER frame_acquisition_delete_guard
BEFORE DELETE ON frame_acquisition
BEGIN
  SELECT RAISE(ABORT,'frame acquisition history is append-only');
END;

CREATE TRIGGER schema_migration_immutable_update_guard BEFORE UPDATE ON schema_migration BEGIN SELECT RAISE(ABORT,'schema_migration records are immutable'); END;
CREATE TRIGGER schema_migration_immutable_delete_guard BEFORE DELETE ON schema_migration BEGIN SELECT RAISE(ABORT,'schema_migration history is append-only'); END;
CREATE TRIGGER video_stream_immutable_update_guard BEFORE UPDATE ON video_stream BEGIN SELECT RAISE(ABORT,'video_stream records are immutable'); END;
CREATE TRIGGER video_stream_immutable_delete_guard BEFORE DELETE ON video_stream BEGIN SELECT RAISE(ABORT,'video_stream history is append-only'); END;
CREATE TRIGGER canonical_frame_immutable_update_guard BEFORE UPDATE ON canonical_frame BEGIN SELECT RAISE(ABORT,'canonical_frame records are immutable'); END;
CREATE TRIGGER canonical_frame_immutable_delete_guard BEFORE DELETE ON canonical_frame BEGIN SELECT RAISE(ABORT,'canonical_frame history is append-only'); END;
CREATE TRIGGER taxonomy_revision_immutable_update_guard BEFORE UPDATE ON taxonomy_revision BEGIN SELECT RAISE(ABORT,'taxonomy_revision records are immutable'); END;
CREATE TRIGGER taxonomy_revision_immutable_delete_guard BEFORE DELETE ON taxonomy_revision BEGIN SELECT RAISE(ABORT,'taxonomy_revision history is append-only'); END;
CREATE TRIGGER taxonomy_category_immutable_update_guard BEFORE UPDATE ON taxonomy_category BEGIN SELECT RAISE(ABORT,'taxonomy_category records are immutable'); END;
CREATE TRIGGER taxonomy_category_immutable_delete_guard BEFORE DELETE ON taxonomy_category BEGIN SELECT RAISE(ABORT,'taxonomy_category history is append-only'); END;
CREATE TRIGGER taxonomy_subcategory_immutable_update_guard BEFORE UPDATE ON taxonomy_subcategory BEGIN SELECT RAISE(ABORT,'taxonomy_subcategory records are immutable'); END;
CREATE TRIGGER taxonomy_subcategory_immutable_delete_guard BEFORE DELETE ON taxonomy_subcategory BEGIN SELECT RAISE(ABORT,'taxonomy_subcategory history is append-only'); END;
CREATE TRIGGER dsa_target_revision_immutable_update_guard BEFORE UPDATE ON dsa_target_revision BEGIN SELECT RAISE(ABORT,'dsa_target_revision records are immutable'); END;
CREATE TRIGGER dsa_target_revision_immutable_delete_guard BEFORE DELETE ON dsa_target_revision BEGIN SELECT RAISE(ABORT,'dsa_target_revision history is append-only'); END;
CREATE TRIGGER pass1_scan_profile_revision_immutable_update_guard BEFORE UPDATE ON pass1_scan_profile_revision BEGIN SELECT RAISE(ABORT,'pass1_scan_profile_revision records are immutable'); END;
CREATE TRIGGER pass1_scan_profile_revision_immutable_delete_guard BEFORE DELETE ON pass1_scan_profile_revision BEGIN SELECT RAISE(ABORT,'pass1_scan_profile_revision history is append-only'); END;
CREATE TRIGGER review_scope_immutable_update_guard BEFORE UPDATE ON review_scope BEGIN SELECT RAISE(ABORT,'review_scope records are immutable'); END;
CREATE TRIGGER review_scope_immutable_delete_guard BEFORE DELETE ON review_scope BEGIN SELECT RAISE(ABORT,'review_scope history is append-only'); END;
CREATE TRIGGER model_assessment_immutable_update_guard BEFORE UPDATE ON model_assessment BEGIN SELECT RAISE(ABORT,'model_assessment records are immutable'); END;
CREATE TRIGGER model_assessment_immutable_delete_guard BEFORE DELETE ON model_assessment BEGIN SELECT RAISE(ABORT,'model_assessment history is append-only'); END;
CREATE TRIGGER human_assessment_immutable_update_guard BEFORE UPDATE ON human_assessment BEGIN SELECT RAISE(ABORT,'human_assessment records are immutable'); END;
CREATE TRIGGER human_assessment_immutable_delete_guard BEFORE DELETE ON human_assessment BEGIN SELECT RAISE(ABORT,'human_assessment history is append-only'); END;
CREATE TRIGGER range_selection_revision_immutable_update_guard BEFORE UPDATE ON range_selection_revision BEGIN SELECT RAISE(ABORT,'range_selection_revision records are immutable'); END;
CREATE TRIGGER range_selection_revision_immutable_delete_guard BEFORE DELETE ON range_selection_revision BEGIN SELECT RAISE(ABORT,'range_selection_revision history is append-only'); END;
CREATE TRIGGER range_selection_entry_immutable_update_guard BEFORE UPDATE ON range_selection_entry BEGIN SELECT RAISE(ABORT,'range_selection_entry records are immutable'); END;
CREATE TRIGGER range_selection_entry_immutable_delete_guard BEFORE DELETE ON range_selection_entry BEGIN SELECT RAISE(ABORT,'range_selection_entry history is append-only'); END;
CREATE TRIGGER pass2_boundary_result_immutable_update_guard BEFORE UPDATE ON pass2_boundary_result BEGIN SELECT RAISE(ABORT,'pass2_boundary_result records are immutable'); END;
CREATE TRIGGER pass2_boundary_result_immutable_delete_guard BEFORE DELETE ON pass2_boundary_result BEGIN SELECT RAISE(ABORT,'pass2_boundary_result history is append-only'); END;
CREATE TRIGGER pass2_cut_interval_immutable_update_guard BEFORE UPDATE ON pass2_cut_interval BEGIN SELECT RAISE(ABORT,'pass2_cut_interval records are immutable'); END;
CREATE TRIGGER pass2_cut_interval_immutable_delete_guard BEFORE DELETE ON pass2_cut_interval BEGIN SELECT RAISE(ABORT,'pass2_cut_interval history is append-only'); END;
CREATE TRIGGER reconstruction_recipe_immutable_update_guard BEFORE UPDATE ON reconstruction_recipe BEGIN SELECT RAISE(ABORT,'reconstruction_recipe records are immutable'); END;
CREATE TRIGGER reconstruction_recipe_immutable_delete_guard BEFORE DELETE ON reconstruction_recipe BEGIN SELECT RAISE(ABORT,'reconstruction_recipe history is append-only'); END;
CREATE TRIGGER artifact_dependency_immutable_update_guard BEFORE UPDATE ON artifact_dependency BEGIN SELECT RAISE(ABORT,'artifact_dependency records are immutable'); END;
CREATE TRIGGER artifact_dependency_immutable_delete_guard BEFORE DELETE ON artifact_dependency BEGIN SELECT RAISE(ABORT,'artifact_dependency history is append-only'); END;


CREATE TRIGGER source_revision_identity_guard
BEFORE UPDATE ON source_media_revision
WHEN NEW.source_revision_id<>OLD.source_revision_id
  OR NEW.project_id<>OLD.project_id
  OR NEW.revision_number<>OLD.revision_number
  OR NEW.original_path<>OLD.original_path
  OR NEW.file_size<>OLD.file_size
  OR NEW.sampled_fingerprint IS NOT OLD.sampled_fingerprint
  OR NEW.fingerprint_algorithm IS NOT OLD.fingerprint_algorithm
  OR NEW.full_sha256 IS NOT OLD.full_sha256
  OR NEW.duration_num IS NOT OLD.duration_num
  OR NEW.duration_den IS NOT OLD.duration_den
  OR NEW.supersedes_revision_id IS NOT OLD.supersedes_revision_id
  OR NEW.created_at<>OLD.created_at
BEGIN
  SELECT RAISE(ABORT,'source revision identity is immutable');
END;

CREATE TRIGGER source_revision_active_status_guard
BEFORE UPDATE OF verification_status ON source_media_revision
WHEN NEW.verification_status<>'verified'
  AND (
    EXISTS (
      SELECT 1 FROM project p
      WHERE p.active_source_revision_id=OLD.source_revision_id
    )
    OR EXISTS (
      SELECT 1 FROM source_media_location l
      WHERE l.source_revision_id=OLD.source_revision_id AND l.is_current=1
    )
  )
BEGIN
  SELECT RAISE(ABORT,'active or current source revision must remain verified');
END;

CREATE TRIGGER source_revision_delete_guard
BEFORE DELETE ON source_media_revision
BEGIN
  SELECT RAISE(ABORT,'source revision history is append-only');
END;

CREATE TRIGGER source_location_identity_guard
BEFORE UPDATE ON source_media_location
WHEN NEW.location_id<>OLD.location_id
  OR NEW.source_revision_id<>OLD.source_revision_id
  OR NEW.path<>OLD.path
  OR NEW.created_at<>OLD.created_at
BEGIN
  SELECT RAISE(ABORT,'source location identity is immutable; add a new location record');
END;

CREATE TRIGGER source_location_delete_guard
BEFORE DELETE ON source_media_location
BEGIN
  SELECT RAISE(ABORT,'source location history is append-only');
END;

CREATE TRIGGER artifact_identity_guard
BEFORE UPDATE ON artifact
WHEN NEW.artifact_id<>OLD.artifact_id
  OR NEW.project_id<>OLD.project_id
  OR NEW.source_revision_id IS NOT OLD.source_revision_id
  OR NEW.role<>OLD.role
  OR NEW.relative_path<>OLD.relative_path
  OR NEW.media_type IS NOT OLD.media_type
  OR NEW.byte_length IS NOT OLD.byte_length
  OR NEW.sha256 IS NOT OLD.sha256
  OR NEW.retention_class<>OLD.retention_class
  OR NEW.created_at<>OLD.created_at
BEGIN
  SELECT RAISE(ABORT,'artifact identity and content metadata are immutable');
END;

CREATE TRIGGER artifact_delete_guard
BEFORE DELETE ON artifact
BEGIN
  SELECT RAISE(ABORT,'artifact history is append-only');
END;

-- Ownership and lifecycle invariants that are inexpensive to enforce in SQLite.
CREATE TRIGGER project_active_source_verified_insert
BEFORE UPDATE OF active_source_revision_id ON project
WHEN NEW.active_source_revision_id IS NOT NULL
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM source_media_revision s
    WHERE s.source_revision_id=NEW.active_source_revision_id
      AND s.project_id=NEW.project_id AND s.verification_status='verified'
  ) THEN RAISE(ABORT,'active source revision must be verified and belong to project') END;
END;
CREATE TRIGGER source_revision_supersession_guard
BEFORE INSERT ON source_media_revision
WHEN NEW.supersedes_revision_id IS NOT NULL
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM source_media_revision old
    WHERE old.source_revision_id=NEW.supersedes_revision_id
      AND old.project_id=NEW.project_id AND old.revision_number < NEW.revision_number
  ) THEN RAISE(ABORT,'superseded revision must be earlier and belong to same project') END;
END;
CREATE TRIGGER frame_set_member_draft_insert
BEFORE INSERT ON frame_set_member
WHEN (SELECT status FROM frame_set WHERE frame_set_id=NEW.frame_set_id) <> 'draft'
BEGIN SELECT RAISE(ABORT,'sealed frame set membership is immutable'); END;
CREATE TRIGGER frame_set_member_draft_update
BEFORE UPDATE ON frame_set_member
WHEN (SELECT status FROM frame_set WHERE frame_set_id=OLD.frame_set_id) <> 'draft'
BEGIN SELECT RAISE(ABORT,'sealed frame set membership is immutable'); END;
CREATE TRIGGER frame_set_member_draft_delete
BEFORE DELETE ON frame_set_member
WHEN (SELECT status FROM frame_set WHERE frame_set_id=OLD.frame_set_id) <> 'draft'
BEGIN SELECT RAISE(ABORT,'sealed frame set membership is immutable'); END;
CREATE TRIGGER frame_set_seal_validate
BEFORE UPDATE OF status ON frame_set
WHEN OLD.status='draft' AND NEW.status='sealed'
BEGIN
  SELECT CASE WHEN NEW.member_count <> (SELECT count(*) FROM frame_set_member WHERE frame_set_id=NEW.frame_set_id)
    THEN RAISE(ABORT,'frame set member count mismatch') END;
  SELECT CASE WHEN EXISTS (
    SELECT 1 FROM frame_set_member m JOIN canonical_frame f ON f.frame_id=m.frame_id
    WHERE m.frame_set_id=NEW.frame_set_id
      AND (f.project_id<>NEW.project_id OR f.source_revision_id<>NEW.source_revision_id)
  ) THEN RAISE(ABORT,'frame set contains foreign frame') END;
END;
CREATE TRIGGER invocation_frame_acquisition_guard
BEFORE INSERT ON invocation_frame
WHEN NEW.acquisition_id IS NOT NULL
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM frame_acquisition a
    JOIN model_invocation i ON i.invocation_id=NEW.invocation_id
    JOIN model_run r ON r.model_run_id=i.model_run_id
    WHERE a.acquisition_id=NEW.acquisition_id AND a.frame_id=NEW.frame_id
      AND a.source_revision_id=r.source_revision_id AND a.status='acquired'
  ) THEN RAISE(ABORT,'invocation frame acquisition provenance mismatch') END;
END;
CREATE TRIGGER invocation_frame_assessed_requires_acquisition
BEFORE INSERT ON invocation_frame
WHEN NEW.processing_status='assessed' AND NEW.acquisition_id IS NULL
BEGIN SELECT RAISE(ABORT,'assessed invocation frame requires acquisition'); END;
CREATE TRIGGER model_assessment_requires_assessed_frame
BEFORE INSERT ON model_assessment
WHEN (SELECT processing_status FROM invocation_frame WHERE invocation_frame_id=NEW.invocation_frame_id) <> 'assessed'
BEGIN SELECT RAISE(ABORT,'assessment requires assessed invocation frame'); END;
CREATE TRIGGER completed_coverage_guard
BEFORE INSERT ON run_frame_coverage
WHEN NEW.status='completed'
BEGIN
  SELECT CASE WHEN NEW.invocation_frame_id IS NULL OR NOT EXISTS (
    SELECT 1 FROM invocation_frame f
    JOIN model_invocation i ON i.invocation_id=f.invocation_id
    WHERE f.invocation_frame_id=NEW.invocation_frame_id
      AND f.frame_id=NEW.frame_id AND f.processing_status='assessed'
      AND i.model_run_id=NEW.model_run_id
  ) THEN RAISE(ABORT,'completed coverage requires assessed frame from same run') END;
END;
CREATE TRIGGER completed_coverage_update_guard
BEFORE UPDATE ON run_frame_coverage
WHEN NEW.status='completed'
BEGIN
  SELECT CASE WHEN NEW.invocation_frame_id IS NULL OR NOT EXISTS (
    SELECT 1 FROM invocation_frame f
    JOIN model_invocation i ON i.invocation_id=f.invocation_id
    WHERE f.invocation_frame_id=NEW.invocation_frame_id
      AND f.frame_id=NEW.frame_id AND f.processing_status='assessed'
      AND i.model_run_id=NEW.model_run_id
  ) THEN RAISE(ABORT,'completed coverage requires assessed frame from same run') END;
END;

CREATE TRIGGER review_scope_insert_guard
BEFORE INSERT ON review_scope
BEGIN
  SELECT CASE WHEN NEW.scope_type='dsa_target' AND (
      NEW.target_revision_id IS NULL OR NEW.taxonomy_revision_id IS NOT NULL
      OR NEW.category_id IS NOT NULL OR NEW.subcategory_id IS NOT NULL
  ) THEN RAISE(ABORT,'DSA review scope must pin only an exact target revision') END;
  SELECT CASE WHEN NEW.scope_type='taxonomy' AND (
      NEW.target_revision_id IS NOT NULL OR NEW.taxonomy_revision_id IS NULL
      OR (NEW.subcategory_id IS NOT NULL AND NEW.category_id IS NULL)
  ) THEN RAISE(ABORT,'taxonomy review scope must pin a taxonomy revision and valid optional category scope') END;
  SELECT CASE WHEN NEW.category_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM taxonomy_category c
    WHERE c.category_id=NEW.category_id
      AND c.taxonomy_revision_id=NEW.taxonomy_revision_id
  ) THEN RAISE(ABORT,'review category must belong to exact taxonomy revision') END;
  SELECT CASE WHEN NEW.subcategory_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM taxonomy_subcategory s
    JOIN taxonomy_category c ON c.category_id=s.category_id
    WHERE s.subcategory_id=NEW.subcategory_id
      AND c.taxonomy_revision_id=NEW.taxonomy_revision_id
      AND c.category_id=NEW.category_id
  ) THEN RAISE(ABORT,'review subcategory must belong to exact category and taxonomy revision') END;
END;

CREATE TRIGGER human_assessment_scope_project_guard
BEFORE INSERT ON human_assessment
WHEN (SELECT scope_type FROM review_scope WHERE review_scope_id=NEW.review_scope_id)='dsa_target'
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM review_scope rs
    JOIN dsa_target_revision tr ON tr.target_revision_id=rs.target_revision_id
    JOIN dsa_target t ON t.target_id=tr.target_id
    JOIN canonical_frame f ON f.frame_id=NEW.frame_id
    WHERE rs.review_scope_id=NEW.review_scope_id AND t.project_id=f.project_id
  ) THEN RAISE(ABORT,'DSA human review target must belong to frame project') END;
END;

CREATE TRIGGER human_assessment_supersession_guard
BEFORE INSERT ON human_assessment
WHEN NEW.supersedes_assessment_id IS NOT NULL
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM human_assessment old
    WHERE old.human_assessment_id=NEW.supersedes_assessment_id
      AND old.frame_id=NEW.frame_id AND old.review_scope_id=NEW.review_scope_id
      AND NOT EXISTS (SELECT 1 FROM human_assessment newer WHERE newer.supersedes_assessment_id=old.human_assessment_id)
  ) THEN RAISE(ABORT,'superseded assessment must be current and match frame/scope') END;
END;
CREATE TRIGGER handoff_ready_validate
BEFORE UPDATE OF status ON handoff
WHEN OLD.status='preparing' AND NEW.status='ready'
BEGIN
  SELECT CASE WHEN NEW.semantic_hash IS NULL THEN RAISE(ABORT,'ready handoff requires semantic hash') END;
  SELECT CASE WHEN EXISTS (
    SELECT 1 FROM handoff_frame hf
    WHERE hf.handoff_id=NEW.handoff_id AND hf.origin_type='analysis'
      AND NOT EXISTS (SELECT 1 FROM handoff_frame_range hfr WHERE hfr.handoff_id=hf.handoff_id AND hfr.frame_id=hf.frame_id)
  ) THEN RAISE(ABORT,'analysis handoff frame requires range provenance') END;
  SELECT CASE WHEN EXISTS (
    SELECT 1 FROM range_selection_entry e
    WHERE e.range_revision_id=NEW.range_revision_id
      AND NOT EXISTS (SELECT 1 FROM handoff_frame_range hfr WHERE hfr.handoff_id=NEW.handoff_id AND hfr.range_entry_id=e.range_entry_id)
  ) THEN RAISE(ABORT,'each selected range must contribute frames') END;
END;
CREATE TRIGGER handoff_frame_ready_insert
BEFORE INSERT ON handoff_frame
WHEN (SELECT status FROM handoff WHERE handoff_id=NEW.handoff_id)='ready'
BEGIN SELECT RAISE(ABORT,'ready handoff is immutable'); END;
CREATE TRIGGER handoff_range_ready_insert
BEFORE INSERT ON handoff_frame_range
WHEN (SELECT status FROM handoff WHERE handoff_id=NEW.handoff_id)='ready'
BEGIN SELECT RAISE(ABORT,'ready handoff provenance is immutable'); END;
CREATE TRIGGER block_builder_finalize_validate
BEFORE UPDATE OF status ON block_builder_revision
WHEN OLD.status='draft' AND NEW.status='finalized'
BEGIN
  SELECT CASE WHEN NEW.semantic_hash IS NULL THEN RAISE(ABORT,'finalized revision requires hash') END;
  SELECT CASE WHEN (SELECT status FROM handoff WHERE handoff_id=OLD.handoff_id)<>'ready'
    THEN RAISE(ABORT,'block builder requires ready handoff') END;
  SELECT CASE WHEN (SELECT count(*) FROM handoff_frame WHERE handoff_id=OLD.handoff_id)
    <> (SELECT count(*) FROM block_builder_decision WHERE block_builder_revision_id=OLD.block_builder_revision_id)
    THEN RAISE(ABORT,'every handoff frame requires an editorial decision') END;
  SELECT CASE WHEN EXISTS (
    SELECT 1 FROM block_builder_decision d
    WHERE d.block_builder_revision_id=OLD.block_builder_revision_id
      AND NOT EXISTS (SELECT 1 FROM handoff_frame h WHERE h.handoff_id=OLD.handoff_id AND h.frame_id=d.frame_id)
  ) THEN RAISE(ABORT,'decision frame must belong to handoff') END;
END;
CREATE TRIGGER block_builder_decision_frame_guard
BEFORE INSERT ON block_builder_decision
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM block_builder_revision b JOIN handoff_frame h ON h.handoff_id=b.handoff_id
    WHERE b.block_builder_revision_id=NEW.block_builder_revision_id AND h.frame_id=NEW.frame_id
      AND b.status='draft'
  ) THEN RAISE(ABORT,'decision must target a draft revision handoff frame') END;
END;


CREATE TRIGGER canonical_frame_stream_ownership_guard
BEFORE INSERT ON canonical_frame
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM video_stream v JOIN source_media_revision r ON r.source_revision_id=v.source_revision_id
    WHERE v.stream_id=NEW.stream_id AND v.source_revision_id=NEW.source_revision_id
      AND r.project_id=NEW.project_id
  ) THEN RAISE(ABORT,'canonical frame stream/source/project ownership mismatch') END;
END;
CREATE TRIGGER canonical_frame_stream_ownership_update_guard
BEFORE UPDATE ON canonical_frame
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM video_stream v JOIN source_media_revision r ON r.source_revision_id=v.source_revision_id
    WHERE v.stream_id=NEW.stream_id AND v.source_revision_id=NEW.source_revision_id
      AND r.project_id=NEW.project_id
  ) THEN RAISE(ABORT,'canonical frame stream/source/project ownership mismatch') END;
END;
CREATE TRIGGER frame_acquisition_identity_guard
BEFORE INSERT ON frame_acquisition
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM canonical_frame f
    WHERE f.frame_id=NEW.frame_id AND f.source_revision_id=NEW.source_revision_id
  ) THEN RAISE(ABORT,'frame acquisition source must match canonical frame') END;
END;
CREATE TRIGGER frame_set_member_ownership_guard
BEFORE INSERT ON frame_set_member
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM frame_set fs JOIN canonical_frame f
      ON f.project_id=fs.project_id AND f.source_revision_id=fs.source_revision_id
    WHERE fs.frame_set_id=NEW.frame_set_id AND f.frame_id=NEW.frame_id
      AND fs.status='draft'
  ) THEN RAISE(ABORT,'frame set member must belong to same project/source and draft set') END;
END;
CREATE TRIGGER dsa_target_revision_ownership_guard
BEFORE INSERT ON dsa_target_revision
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM dsa_target t WHERE t.target_id=NEW.target_id
  ) THEN RAISE(ABORT,'DSA target revision requires parent target') END;
  SELECT CASE WHEN NEW.category_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM taxonomy_category c
    WHERE c.category_id=NEW.category_id AND c.taxonomy_revision_id=NEW.taxonomy_revision_id
  ) THEN RAISE(ABORT,'DSA target category must belong to pinned taxonomy revision') END;
END;
CREATE TRIGGER pass1_profile_taxonomy_guard
BEFORE INSERT ON pass1_scan_profile_revision
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM taxonomy_revision t WHERE t.taxonomy_revision_id=NEW.taxonomy_revision_id
  ) THEN RAISE(ABORT,'Pass 1 profile revision requires taxonomy revision') END;
END;
CREATE TRIGGER model_run_workflow_definition_guard
BEFORE INSERT ON model_run
BEGIN
  SELECT CASE WHEN NEW.workflow_type='dsa' AND (
    NEW.target_revision_id IS NULL OR NEW.profile_revision_id IS NOT NULL
    OR NEW.dsa_request_id IS NULL OR NEW.pass1_scan_id IS NOT NULL OR NEW.pass2_run_id IS NOT NULL
  ) THEN RAISE(ABORT,'DSA model run requires exactly one DSA request and target revision') END;
  SELECT CASE WHEN NEW.workflow_type='pass1' AND (
    NEW.profile_revision_id IS NULL OR NEW.target_revision_id IS NOT NULL
    OR NEW.pass1_scan_id IS NULL OR NEW.dsa_request_id IS NOT NULL OR NEW.pass2_run_id IS NOT NULL
  ) THEN RAISE(ABORT,'Pass 1 model run requires exactly one Pass 1 scan and profile revision') END;
  SELECT CASE WHEN NEW.workflow_type='pass2' AND (
    NEW.pass2_run_id IS NULL OR NEW.target_revision_id IS NOT NULL OR NEW.profile_revision_id IS NOT NULL
    OR NEW.dsa_request_id IS NOT NULL OR NEW.pass1_scan_id IS NOT NULL
  ) THEN RAISE(ABORT,'Pass 2 model run requires parent Pass 2 run only') END;
END;

CREATE TRIGGER dsa_request_frame_set_guard
BEFORE INSERT ON dsa_request
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM frame_set fs
    WHERE fs.frame_set_id=NEW.input_frame_set_id
      AND fs.project_id=NEW.project_id AND fs.source_revision_id=NEW.source_revision_id
      AND fs.purpose='dsa_input' AND fs.status='sealed'
  ) THEN RAISE(ABORT,'DSA request requires a sealed dsa_input frame set in same project') END;
END;
CREATE TRIGGER model_run_input_frame_set_guard
BEFORE INSERT ON model_run
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM frame_set fs
    WHERE fs.frame_set_id=NEW.input_frame_set_id
      AND fs.project_id=NEW.project_id AND fs.source_revision_id=NEW.source_revision_id
      AND fs.status='sealed'
      AND fs.purpose=CASE NEW.workflow_type
        WHEN 'dsa' THEN 'dsa_input'
        WHEN 'pass1' THEN 'pass1_window_input'
        WHEN 'pass2' THEN 'handoff_input' END
  ) THEN RAISE(ABORT,'model run requires a sealed frame set with matching workflow purpose') END;
END;
CREATE TRIGGER model_assessment_shape_guard
BEFORE INSERT ON model_assessment
BEGIN
  SELECT CASE WHEN NEW.assessment_type='dsa'
    AND (NEW.visible IS NULL OR NEW.category_id IS NOT NULL OR NEW.subcategory_id IS NOT NULL)
    THEN RAISE(ABORT,'DSA assessment requires Boolean visibility and no Pass 1 taxonomy finding') END;
  SELECT CASE WHEN NEW.assessment_type='pass1'
    AND (NEW.category_id IS NULL OR NEW.visible IS NOT NULL)
    THEN RAISE(ABORT,'Pass 1 assessment requires a category finding and no DSA visibility value') END;
END;
CREATE TRIGGER run_coverage_input_guard
BEFORE INSERT ON run_frame_coverage
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM model_run r
    JOIN frame_set_member m ON m.frame_set_id=r.input_frame_set_id
    WHERE r.model_run_id=NEW.model_run_id AND m.frame_id=NEW.frame_id
  ) THEN RAISE(ABORT,'coverage frame must belong to model run input set') END;
END;
CREATE TRIGGER run_coverage_input_update_guard
BEFORE UPDATE ON run_frame_coverage
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM model_run r
    JOIN frame_set_member m ON m.frame_set_id=r.input_frame_set_id
    WHERE r.model_run_id=NEW.model_run_id AND m.frame_id=NEW.frame_id
  ) THEN RAISE(ABORT,'coverage frame must belong to model run input set') END;
END;
CREATE TRIGGER source_location_current_verified_guard
BEFORE INSERT ON source_media_location
WHEN NEW.is_current=1
BEGIN
  SELECT CASE WHEN NEW.verified_at IS NULL
    THEN RAISE(ABORT,'current source location requires a verification timestamp') END;
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM source_media_revision s
    WHERE s.source_revision_id=NEW.source_revision_id AND s.verification_status='verified'
  ) THEN RAISE(ABORT,'current source location requires verified source revision') END;
END;
CREATE TRIGGER source_location_current_verified_update_guard
BEFORE UPDATE OF is_current, source_revision_id, verified_at ON source_media_location
WHEN NEW.is_current=1
BEGIN
  SELECT CASE WHEN NEW.verified_at IS NULL
    THEN RAISE(ABORT,'current source location requires a verification timestamp') END;
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM source_media_revision s
    WHERE s.source_revision_id=NEW.source_revision_id AND s.verification_status='verified'
  ) THEN RAISE(ABORT,'current source location requires verified source revision') END;
END;
CREATE TRIGGER ready_handoff_immutable_update
BEFORE UPDATE ON handoff
WHEN OLD.status='ready'
BEGIN SELECT RAISE(ABORT,'ready handoff is immutable'); END;
CREATE TRIGGER ready_handoff_immutable_delete
BEFORE DELETE ON handoff
WHEN OLD.status='ready'
BEGIN SELECT RAISE(ABORT,'ready handoff is immutable'); END;
CREATE TRIGGER handoff_frame_ready_update
BEFORE UPDATE ON handoff_frame
WHEN (SELECT status FROM handoff WHERE handoff_id=OLD.handoff_id)='ready'
BEGIN SELECT RAISE(ABORT,'ready handoff is immutable'); END;
CREATE TRIGGER handoff_frame_ready_delete
BEFORE DELETE ON handoff_frame
WHEN (SELECT status FROM handoff WHERE handoff_id=OLD.handoff_id)='ready'
BEGIN SELECT RAISE(ABORT,'ready handoff is immutable'); END;
CREATE TRIGGER handoff_range_ready_update
BEFORE UPDATE ON handoff_frame_range
WHEN (SELECT status FROM handoff WHERE handoff_id=OLD.handoff_id)='ready'
BEGIN SELECT RAISE(ABORT,'ready handoff provenance is immutable'); END;
CREATE TRIGGER handoff_range_ready_delete
BEFORE DELETE ON handoff_frame_range
WHEN (SELECT status FROM handoff WHERE handoff_id=OLD.handoff_id)='ready'
BEGIN SELECT RAISE(ABORT,'ready handoff provenance is immutable'); END;
CREATE TRIGGER finalized_block_builder_immutable_update
BEFORE UPDATE ON block_builder_revision
WHEN OLD.status='finalized'
BEGIN SELECT RAISE(ABORT,'finalized Block Builder revision is immutable'); END;
CREATE TRIGGER finalized_block_builder_immutable_delete
BEFORE DELETE ON block_builder_revision
WHEN OLD.status='finalized'
BEGIN SELECT RAISE(ABORT,'finalized Block Builder revision is immutable'); END;
CREATE TRIGGER finalized_decision_immutable_update
BEFORE UPDATE ON block_builder_decision
WHEN (SELECT status FROM block_builder_revision WHERE block_builder_revision_id=OLD.block_builder_revision_id)='finalized'
BEGIN SELECT RAISE(ABORT,'finalized Block Builder decisions are immutable'); END;
CREATE TRIGGER finalized_decision_immutable_delete
BEFORE DELETE ON block_builder_decision
WHEN (SELECT status FROM block_builder_revision WHERE block_builder_revision_id=OLD.block_builder_revision_id)='finalized'
BEGIN SELECT RAISE(ABORT,'finalized Block Builder decisions are immutable'); END;


CREATE TRIGGER handoff_frame_acquisition_guard
BEFORE INSERT ON handoff_frame
WHEN NEW.acquisition_id IS NOT NULL
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM frame_acquisition a
    WHERE a.acquisition_id=NEW.acquisition_id AND a.frame_id=NEW.frame_id
      AND a.status='acquired'
  ) THEN RAISE(ABORT,'Handoff acquisition must be acquired for exact canonical frame') END;
END;
CREATE TRIGGER handoff_frame_range_guard
BEFORE INSERT ON handoff_frame_range
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM handoff h
    JOIN range_selection_entry e ON e.range_entry_id=NEW.range_entry_id
    JOIN canonical_frame f ON f.frame_id=NEW.frame_id
    JOIN canonical_frame sf ON sf.frame_id=e.start_frame_id
    JOIN canonical_frame ef ON ef.frame_id=e.end_frame_id
    WHERE h.handoff_id=NEW.handoff_id
      AND e.range_revision_id=h.range_revision_id
      AND f.stream_id=e.stream_id AND sf.stream_id=e.stream_id AND ef.stream_id=e.stream_id
      AND f.pts BETWEEN sf.pts AND ef.pts
  ) THEN RAISE(ABORT,'Handoff range provenance must match selected range and inclusive frame endpoints') END;
END;
CREATE TRIGGER handoff_frame_range_update_guard
BEFORE UPDATE ON handoff_frame_range
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM handoff h
    JOIN range_selection_entry e ON e.range_entry_id=NEW.range_entry_id
    JOIN canonical_frame f ON f.frame_id=NEW.frame_id
    JOIN canonical_frame sf ON sf.frame_id=e.start_frame_id
    JOIN canonical_frame ef ON ef.frame_id=e.end_frame_id
    WHERE h.handoff_id=NEW.handoff_id
      AND e.range_revision_id=h.range_revision_id
      AND f.stream_id=e.stream_id AND sf.stream_id=e.stream_id AND ef.stream_id=e.stream_id
      AND f.pts BETWEEN sf.pts AND ef.pts
  ) THEN RAISE(ABORT,'Handoff range provenance must match selected range and inclusive frame endpoints') END;
END;
CREATE TRIGGER pass2_run_input_guard
BEFORE INSERT ON pass2_run
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM handoff h
    JOIN block_builder_revision b ON b.block_builder_revision_id=NEW.block_builder_revision_id
    WHERE h.handoff_id=NEW.handoff_id AND h.project_id=NEW.project_id
      AND h.source_revision_id=NEW.source_revision_id AND h.status='ready'
      AND b.handoff_id=h.handoff_id AND b.status='finalized'
      AND b.semantic_hash=NEW.block_builder_hash AND h.semantic_hash=NEW.handoff_hash
  ) THEN RAISE(ABORT,'Pass 2 requires matching ready Handoff and finalized Block Builder hashes') END;
END;
CREATE TRIGGER pass2_boundary_task_frame_guard
BEFORE INSERT ON pass2_boundary_task
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM pass2_run p
    JOIN handoff_frame hk ON hk.handoff_id=p.handoff_id AND hk.frame_id=NEW.keep_frame_id
    JOIN handoff_frame hc ON hc.handoff_id=p.handoff_id AND hc.frame_id=NEW.cut_frame_id
    JOIN canonical_frame k ON k.frame_id=hk.frame_id
    JOIN canonical_frame c ON c.frame_id=hc.frame_id
    WHERE p.pass2_run_id=NEW.pass2_run_id AND k.stream_id=c.stream_id
  ) THEN RAISE(ABORT,'Pass 2 boundary frames must belong to the same stream in its exact Handoff') END;
END;
CREATE TRIGGER pass2_boundary_result_invocation_guard
BEFORE INSERT ON pass2_boundary_result
WHEN NEW.invocation_id IS NOT NULL
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM pass2_boundary_task t
    JOIN model_invocation i ON i.invocation_id=NEW.invocation_id
    JOIN model_run m ON m.model_run_id=i.model_run_id
    WHERE t.boundary_task_id=NEW.boundary_task_id
      AND m.workflow_type='pass2'
      AND m.pass2_run_id=t.pass2_run_id
      AND m.status='completed'
      AND i.status='completed'
  ) THEN RAISE(ABORT,'Pass 2 boundary invocation must belong to a completed vision run for same Pass 2') END;
END;
CREATE TRIGGER pass2_cut_interval_guard
BEFORE INSERT ON pass2_cut_interval
BEGIN
  SELECT CASE WHEN (SELECT status FROM pass2_run WHERE pass2_run_id=NEW.pass2_run_id)<>'running'
    THEN RAISE(ABORT,'Pass 2 cut intervals may only be committed while the run is running') END;
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM pass2_boundary_result sr
    JOIN pass2_boundary_task st ON st.boundary_task_id=sr.boundary_task_id
    JOIN canonical_frame sf ON sf.frame_id=sr.selected_frame_id
    JOIN pass2_boundary_result er ON er.boundary_result_id=NEW.end_result_id
    JOIN pass2_boundary_task et ON et.boundary_task_id=er.boundary_task_id
    JOIN canonical_frame ef ON ef.frame_id=er.selected_frame_id
    JOIN video_stream v ON v.stream_id=sf.stream_id
    WHERE sr.boundary_result_id=NEW.start_result_id
      AND st.pass2_run_id=NEW.pass2_run_id AND et.pass2_run_id=NEW.pass2_run_id
      AND st.boundary_type='start' AND et.boundary_type='end'
      AND sf.stream_id=ef.stream_id
      AND NEW.time_base_num=v.time_base_num AND NEW.time_base_den=v.time_base_den
  ) THEN RAISE(ABORT,'cut interval must use matching start/end results and stream time base from same Pass 2 run') END;
END;


CREATE TRIGGER artifact_source_project_guard
BEFORE INSERT ON artifact
WHEN NEW.source_revision_id IS NOT NULL
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM source_media_revision s
    WHERE s.source_revision_id=NEW.source_revision_id AND s.project_id=NEW.project_id
  ) THEN RAISE(ABORT,'artifact source revision must belong to artifact project') END;
END;
CREATE TRIGGER frame_acquisition_artifact_project_guard
BEFORE INSERT ON frame_acquisition
WHEN NEW.artifact_id IS NOT NULL
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM artifact a
    JOIN canonical_frame f ON f.frame_id=NEW.frame_id
    WHERE a.artifact_id=NEW.artifact_id AND a.project_id=f.project_id
  ) THEN RAISE(ABORT,'frame acquisition artifact must belong to same project') END;
END;
CREATE TRIGGER dsa_request_scope_project_guard
BEFORE INSERT ON dsa_request
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM dsa_target_revision tr
    JOIN dsa_target t ON t.target_id=tr.target_id
    WHERE tr.target_revision_id=NEW.target_revision_id AND t.project_id=NEW.project_id
  ) THEN RAISE(ABORT,'DSA target revision must belong to request project') END;
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM source_media_revision sr
    WHERE sr.source_revision_id=NEW.source_revision_id AND sr.project_id=NEW.project_id
  ) THEN RAISE(ABORT,'DSA source revision must belong to request project') END;
END;
CREATE TRIGGER pass1_scan_scope_project_guard
BEFORE INSERT ON pass1_scan
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM pass1_scan_profile_revision pr
    JOIN pass1_scan_profile p ON p.profile_id=pr.profile_id
    WHERE pr.profile_revision_id=NEW.profile_revision_id AND p.project_id=NEW.project_id
  ) THEN RAISE(ABORT,'Pass 1 profile revision must belong to scan project') END;
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM frame_set fs
    JOIN source_media_revision sr ON sr.source_revision_id=NEW.source_revision_id
    WHERE fs.frame_set_id=NEW.input_frame_set_id
      AND fs.project_id=NEW.project_id AND fs.source_revision_id=NEW.source_revision_id
      AND sr.project_id=NEW.project_id
      AND fs.purpose='pass1_window_input' AND fs.status='sealed'
  ) THEN RAISE(ABORT,'Pass 1 scan requires a sealed pass1_window_input frame set from its source revision') END;
END;
CREATE TRIGGER model_run_definition_project_guard
BEFORE INSERT ON model_run
BEGIN
  SELECT CASE WHEN NEW.workflow_type='dsa' AND NOT EXISTS (
    SELECT 1 FROM dsa_request d
    JOIN dsa_target_revision tr ON tr.target_revision_id=d.target_revision_id
    JOIN dsa_target t ON t.target_id=tr.target_id
    WHERE d.dsa_request_id=NEW.dsa_request_id
      AND d.project_id=NEW.project_id AND d.source_revision_id=NEW.source_revision_id
      AND d.target_revision_id=NEW.target_revision_id
      AND d.input_frame_set_id=NEW.input_frame_set_id
      AND d.status='pending' AND t.project_id=NEW.project_id
  ) THEN RAISE(ABORT,'DSA model run must match one pending DSA request exactly') END;
  SELECT CASE WHEN NEW.workflow_type='pass1' AND NOT EXISTS (
    SELECT 1 FROM pass1_scan p
    JOIN pass1_scan_profile_revision pr ON pr.profile_revision_id=p.profile_revision_id
    JOIN pass1_scan_profile sp ON sp.profile_id=pr.profile_id
    WHERE p.pass1_scan_id=NEW.pass1_scan_id
      AND p.project_id=NEW.project_id AND p.source_revision_id=NEW.source_revision_id
      AND p.profile_revision_id=NEW.profile_revision_id
      AND p.input_frame_set_id=NEW.input_frame_set_id
      AND p.status='pending' AND sp.project_id=NEW.project_id
  ) THEN RAISE(ABORT,'Pass 1 model run must match one pending Pass 1 scan exactly') END;
  SELECT CASE WHEN NEW.workflow_type='pass2' AND NOT EXISTS (
    SELECT 1 FROM pass2_run p
    WHERE p.pass2_run_id=NEW.pass2_run_id AND p.project_id=NEW.project_id
      AND p.source_revision_id=NEW.source_revision_id
  ) THEN RAISE(ABORT,'Pass 2 parent must belong to model run project and source') END;
END;


CREATE TRIGGER pass2_run_insert_state_guard
BEFORE INSERT ON pass2_run
WHEN NEW.status<>'pending' OR NEW.started_at IS NOT NULL
  OR NEW.completed_at IS NOT NULL OR NEW.result_hash IS NOT NULL
BEGIN
  SELECT RAISE(ABORT,'new Pass 2 runs must start pending without results');
END;

CREATE TRIGGER pass2_run_identity_guard
BEFORE UPDATE ON pass2_run
WHEN NEW.pass2_run_id<>OLD.pass2_run_id
  OR NEW.project_id<>OLD.project_id
  OR NEW.source_revision_id<>OLD.source_revision_id
  OR NEW.handoff_id<>OLD.handoff_id
  OR NEW.block_builder_revision_id<>OLD.block_builder_revision_id
  OR NEW.handoff_hash<>OLD.handoff_hash
  OR NEW.block_builder_hash<>OLD.block_builder_hash
  OR NEW.configuration_json<>OLD.configuration_json
  OR NEW.configuration_hash<>OLD.configuration_hash
  OR NEW.created_at<>OLD.created_at
  OR (NEW.result_hash IS NOT OLD.result_hash AND NOT (
      OLD.status='running' AND NEW.status='completed' AND NEW.result_hash IS NOT NULL
  ))
BEGIN
  SELECT RAISE(ABORT,'Pass 2 run identity and configuration are immutable');
END;

CREATE TRIGGER pass2_run_transition_guard
BEFORE UPDATE OF status ON pass2_run
WHEN NEW.status<>OLD.status
BEGIN
  SELECT CASE WHEN NOT (
      (OLD.status='pending' AND NEW.status IN ('running','failed','cancelled'))
      OR (OLD.status='running' AND NEW.status IN ('completed','failed','cancelled','interrupted'))
      OR (OLD.status='interrupted' AND NEW.status IN ('running','failed','cancelled'))
  ) THEN RAISE(ABORT,'invalid Pass 2 run status transition') END;
END;

CREATE TRIGGER pass2_run_completion_guard
BEFORE UPDATE OF status ON pass2_run
WHEN NEW.status='completed'
BEGIN
  SELECT CASE WHEN NEW.result_hash IS NULL OR trim(NEW.result_hash)=''
    THEN RAISE(ABORT,'completed Pass 2 run requires a result hash') END;
  SELECT CASE WHEN EXISTS (
    SELECT 1 FROM pass2_boundary_task t
    WHERE t.pass2_run_id=NEW.pass2_run_id AND t.status<>'resolved'
  ) THEN RAISE(ABORT,'completed Pass 2 run has unresolved boundary tasks') END;
  SELECT CASE WHEN (
      SELECT count(*) FROM pass2_boundary_task WHERE pass2_run_id=NEW.pass2_run_id
    ) <> 2 * (
      SELECT count(*) FROM pass2_cut_interval WHERE pass2_run_id=NEW.pass2_run_id
    ) THEN RAISE(ABORT,'completed Pass 2 run requires one start/end task pair per cut interval') END;
  SELECT CASE WHEN EXISTS (
    SELECT pass2_run_id FROM pass2_boundary_task
    WHERE pass2_run_id=NEW.pass2_run_id
    GROUP BY pass2_run_id
    HAVING min(ordinal)<>0 OR max(ordinal)<>count(*)-1
  ) THEN RAISE(ABORT,'Pass 2 boundary task ordinals must be contiguous') END;
  SELECT CASE WHEN EXISTS (
    SELECT pass2_run_id FROM pass2_cut_interval
    WHERE pass2_run_id=NEW.pass2_run_id
    GROUP BY pass2_run_id
    HAVING min(ordinal)<>0 OR max(ordinal)<>count(*)-1
  ) THEN RAISE(ABORT,'Pass 2 cut interval ordinals must be contiguous') END;
  SELECT CASE WHEN NEW.completed_at IS NULL OR NEW.started_at IS NULL
    THEN RAISE(ABORT,'completed Pass 2 run requires start and completion timestamps') END;
END;

CREATE TRIGGER pass2_run_timestamp_guard
BEFORE UPDATE ON pass2_run
BEGIN
  SELECT CASE WHEN NEW.status='running' AND (
      NEW.started_at IS NULL OR NEW.completed_at IS NOT NULL
  ) THEN RAISE(ABORT,'running Pass 2 run requires started_at and no completed_at') END;
  SELECT CASE WHEN NEW.status IN ('failed','cancelled') AND NEW.completed_at IS NULL
    THEN RAISE(ABORT,'terminal Pass 2 run requires completed_at') END;
  SELECT CASE WHEN NEW.status IN ('pending','interrupted') AND NEW.completed_at IS NOT NULL
    THEN RAISE(ABORT,'non-terminal Pass 2 run cannot have completed_at') END;
END;

CREATE TRIGGER pass2_run_terminal_update_guard
BEFORE UPDATE ON pass2_run
WHEN OLD.status IN ('completed','failed','cancelled')
BEGIN
  SELECT RAISE(ABORT,'terminal Pass 2 run is immutable');
END;

CREATE TRIGGER pass2_run_immutable_delete
BEFORE DELETE ON pass2_run
BEGIN
  SELECT RAISE(ABORT,'Pass 2 run history is append-only');
END;

CREATE TRIGGER pass2_boundary_task_insert_guard
BEFORE INSERT ON pass2_boundary_task
WHEN (SELECT status FROM pass2_run WHERE pass2_run_id=NEW.pass2_run_id)<>'pending'
BEGIN
  SELECT RAISE(ABORT,'Pass 2 boundary tasks must be defined before execution starts');
END;

CREATE TRIGGER pass2_boundary_task_identity_guard
BEFORE UPDATE ON pass2_boundary_task
WHEN NEW.boundary_task_id<>OLD.boundary_task_id
  OR NEW.pass2_run_id<>OLD.pass2_run_id
  OR NEW.boundary_type<>OLD.boundary_type
  OR NEW.keep_frame_id<>OLD.keep_frame_id
  OR NEW.cut_frame_id<>OLD.cut_frame_id
  OR NEW.ordinal<>OLD.ordinal
  OR OLD.status<>'pending'
  OR NEW.status NOT IN ('resolved','failed')
BEGIN
  SELECT RAISE(ABORT,'Pass 2 boundary task identity is immutable after resolution');
END;

CREATE TRIGGER pass2_boundary_task_delete_guard
BEFORE DELETE ON pass2_boundary_task
BEGIN
  SELECT RAISE(ABORT,'Pass 2 boundary task history is append-only');
END;


CREATE TRIGGER pass2_boundary_task_status_guard
BEFORE UPDATE OF status ON pass2_boundary_task
WHEN NEW.status<>OLD.status
BEGIN
  SELECT CASE WHEN OLD.status<>'pending' OR NEW.status NOT IN ('resolved','failed')
    THEN RAISE(ABORT,'invalid Pass 2 boundary task transition') END;
  SELECT CASE WHEN NEW.status='resolved' AND NOT EXISTS (
    SELECT 1 FROM pass2_boundary_result r
    WHERE r.boundary_task_id=NEW.boundary_task_id
  ) THEN RAISE(ABORT,'resolved Pass 2 task requires a boundary result') END;
  SELECT CASE WHEN NEW.status='failed' AND NOT EXISTS (
    SELECT 1 FROM pass2_run p
    WHERE p.pass2_run_id=NEW.pass2_run_id AND p.status='running'
  ) THEN RAISE(ABORT,'Pass 2 task may fail only while its run is running') END;
END;

CREATE TRIGGER pass2_boundary_result_method_guard
BEFORE INSERT ON pass2_boundary_result
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM pass2_boundary_task t
    JOIN pass2_run p ON p.pass2_run_id=t.pass2_run_id
    WHERE t.boundary_task_id=NEW.boundary_task_id
      AND t.status='pending' AND p.status='running'
  ) THEN RAISE(ABORT,'Pass 2 boundary result requires a pending task in a running run') END;
  SELECT CASE WHEN NEW.method='vision' AND NEW.invocation_id IS NULL
    THEN RAISE(ABORT,'vision boundary result requires its model invocation') END;
  SELECT CASE WHEN NEW.method<>'vision' AND NEW.invocation_id IS NOT NULL
    THEN RAISE(ABORT,'non-vision boundary result cannot reference a model invocation') END;
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM pass2_boundary_task t
    JOIN canonical_frame k ON k.frame_id=t.keep_frame_id
    JOIN canonical_frame c ON c.frame_id=t.cut_frame_id
    JOIN canonical_frame x ON x.frame_id=NEW.selected_frame_id
    WHERE t.boundary_task_id=NEW.boundary_task_id
      AND k.stream_id=c.stream_id AND k.stream_id=x.stream_id
      AND x.pts BETWEEN min(k.pts,c.pts) AND max(k.pts,c.pts)
  ) THEN RAISE(ABORT,'selected Pass 2 boundary frame must lie between task reference frames') END;
END;

CREATE TRIGGER pass2_boundary_result_resolves_task
AFTER INSERT ON pass2_boundary_result
BEGIN
  UPDATE pass2_boundary_task SET status='resolved'
  WHERE boundary_task_id=NEW.boundary_task_id AND status='pending';
END;


CREATE TRIGGER project_operation_started_at_guard
BEFORE UPDATE OF started_at ON project_operation
WHEN OLD.started_at IS NOT NULL AND NEW.started_at IS NOT OLD.started_at
BEGIN
  SELECT RAISE(ABORT,'project operation started_at is immutable once set');
END;

CREATE TRIGGER pass2_run_started_at_guard
BEFORE UPDATE OF started_at ON pass2_run
WHEN OLD.started_at IS NOT NULL AND NEW.started_at IS NOT OLD.started_at
BEGIN
  SELECT RAISE(ABORT,'Pass 2 run started_at is immutable once set');
END;

CREATE TRIGGER artifact_dependency_cycle_guard
BEFORE INSERT ON artifact_dependency
BEGIN
  SELECT CASE WHEN EXISTS (
    WITH RECURSIVE reachable(artifact_id) AS (
      SELECT input_artifact_id FROM artifact_dependency d
      JOIN reconstruction_recipe r ON r.recipe_id=d.recipe_id
      WHERE r.output_artifact_id=NEW.input_artifact_id
      UNION
      SELECT d.input_artifact_id FROM artifact_dependency d
      JOIN reconstruction_recipe r ON r.recipe_id=d.recipe_id
      JOIN reachable x ON r.output_artifact_id=x.artifact_id
    )
    SELECT 1 FROM reachable WHERE artifact_id=(
      SELECT output_artifact_id FROM reconstruction_recipe WHERE recipe_id=NEW.recipe_id
    )
  ) THEN RAISE(ABORT,'artifact dependency cycle') END;
END;


-- Supplemental v1 write guards. Keep existing v1 files intact on open.
CREATE TRIGGER protect_review_replacement BEFORE INSERT ON human_assessment
WHEN EXISTS (
    SELECT 1 FROM human_assessment h WHERE h.human_assessment_id=NEW.human_assessment_id
       OR (h.frame_id=NEW.frame_id AND h.review_scope_id=NEW.review_scope_id
           AND h.supersedes_assessment_id IS NULL AND NEW.supersedes_assessment_id IS NULL)
       OR h.supersedes_assessment_id=NEW.supersedes_assessment_id
)
BEGIN SELECT RAISE(ABORT,'human history is append-only, use a successor'); END;

CREATE TRIGGER project_initial_owner BEFORE INSERT ON project
WHEN NEW.project_id IS NULL OR trim(NEW.project_id)='' OR NEW.format_version<>1
 OR NEW.active_source_revision_id IS NOT NULL
BEGIN SELECT RAISE(ABORT,'invalid initial project identity or active source'); END;

CREATE TRIGGER project_fixed_identity BEFORE UPDATE ON project
WHEN NEW.project_id IS NOT OLD.project_id OR NEW.format_version<>OLD.format_version
BEGIN SELECT RAISE(ABORT,'project identity is immutable'); END;

CREATE TRIGGER target_fixed_owner BEFORE UPDATE OF project_id ON dsa_target
WHEN NEW.project_id<>OLD.project_id
BEGIN SELECT RAISE(ABORT,'target owner is immutable'); END;

CREATE TRIGGER profile_fixed_owner BEFORE UPDATE OF project_id ON pass1_scan_profile
WHEN NEW.project_id<>OLD.project_id
BEGIN SELECT RAISE(ABORT,'profile owner is immutable'); END;

CREATE TRIGGER frame_set_initial_state BEFORE INSERT ON frame_set WHEN NEW.status<>'draft'
BEGIN SELECT RAISE(ABORT,'frame set must start draft'); END;

CREATE TRIGGER frame_set_fixed_owner BEFORE UPDATE ON frame_set
WHEN NEW.project_id<>OLD.project_id OR NEW.source_revision_id<>OLD.source_revision_id
  OR (NEW.status='sealed' AND NEW.member_count IS NULL)
BEGIN SELECT RAISE(ABORT,'invalid frame set identity or count'); END;

CREATE TRIGGER frame_set_fixed_members BEFORE UPDATE ON frame_set_member
WHEN NEW.frame_set_id<>OLD.frame_set_id OR NEW.frame_id<>OLD.frame_id
BEGIN SELECT RAISE(ABORT,'frame set membership cannot be retargeted'); END;

CREATE TRIGGER selection_fixed_owner BEFORE UPDATE ON range_selection
WHEN NEW.project_id<>OLD.project_id OR NEW.source_revision_id<>OLD.source_revision_id
BEGIN SELECT RAISE(ABORT,'selection owner is immutable'); END;

CREATE TRIGGER range_entry_provenance BEFORE INSERT ON range_selection_entry
BEGIN
  SELECT CASE WHEN EXISTS (SELECT 1 FROM handoff WHERE range_revision_id=NEW.range_revision_id)
    THEN RAISE(ABORT,'range revision already in use') END;
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM range_selection_revision rr JOIN range_selection s USING(range_selection_id)
    JOIN canonical_frame a ON a.frame_id=NEW.start_frame_id
    JOIN canonical_frame b ON b.frame_id=NEW.end_frame_id
    WHERE rr.range_revision_id=NEW.range_revision_id AND a.stream_id=NEW.stream_id
      AND b.stream_id=a.stream_id AND a.pts<=b.pts AND a.project_id=s.project_id
      AND a.source_revision_id=s.source_revision_id
  ) THEN RAISE(ABORT,'invalid selection endpoints') END;
END;

CREATE TRIGGER handoff_initial_scope BEFORE INSERT ON handoff
WHEN NEW.status<>'preparing' OR NOT EXISTS (
  SELECT 1 FROM range_selection_revision r JOIN range_selection s USING(range_selection_id)
  JOIN source_media_revision m ON m.source_revision_id=s.source_revision_id
  WHERE r.range_revision_id=NEW.range_revision_id AND s.project_id=NEW.project_id
    AND m.project_id=s.project_id AND s.source_revision_id=NEW.source_revision_id
)
BEGIN SELECT RAISE(ABORT,'invalid initial handoff or selection owner'); END;

CREATE TRIGGER handoff_fixed_scope BEFORE UPDATE ON handoff
WHEN NEW.project_id<>OLD.project_id OR NEW.source_revision_id<>OLD.source_revision_id
  OR NEW.range_revision_id<>OLD.range_revision_id
BEGIN SELECT RAISE(ABORT,'handoff scope is immutable'); END;

CREATE TRIGGER handoff_member_scope BEFORE INSERT ON handoff_frame
WHEN NOT EXISTS (
    SELECT 1 FROM handoff h JOIN canonical_frame f USING(project_id,source_revision_id)
    WHERE h.handoff_id=NEW.handoff_id AND f.frame_id=NEW.frame_id
)
BEGIN SELECT RAISE(ABORT,'foreign handoff frame'); END;

CREATE TRIGGER handoff_member_identity BEFORE UPDATE ON handoff_frame
WHEN NEW.handoff_id<>OLD.handoff_id OR NEW.frame_id<>OLD.frame_id OR
 (NEW.acquisition_id IS NOT NULL AND NOT EXISTS (
   SELECT 1 FROM frame_acquisition WHERE acquisition_id=NEW.acquisition_id
    AND frame_id=NEW.frame_id AND status='acquired'))
BEGIN SELECT RAISE(ABORT,'invalid handoff member change'); END;

CREATE TRIGGER handoff_range_identity BEFORE UPDATE ON handoff_frame_range
WHEN NEW.handoff_id<>OLD.handoff_id
BEGIN SELECT RAISE(ABORT,'cannot retarget handoff provenance'); END;

CREATE TRIGGER builder_initial_state BEFORE INSERT ON block_builder_revision WHEN NEW.status<>'draft'
BEGIN SELECT RAISE(ABORT,'builder must start draft'); END;

CREATE TRIGGER builder_fixed_parent BEFORE UPDATE ON block_builder_revision
WHEN NEW.handoff_id<>OLD.handoff_id OR NEW.revision_number<>OLD.revision_number
BEGIN SELECT RAISE(ABORT,'builder parent is immutable'); END;

CREATE TRIGGER decision_fixed_member BEFORE UPDATE ON block_builder_decision
WHEN NEW.block_builder_revision_id<>OLD.block_builder_revision_id OR NEW.frame_id<>OLD.frame_id
BEGIN SELECT RAISE(ABORT,'decision member is immutable'); END;

CREATE TRIGGER dependency_scope BEFORE INSERT ON artifact_dependency
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM reconstruction_recipe r JOIN artifact a ON a.artifact_id=r.output_artifact_id
    JOIN artifact i ON i.project_id=a.project_id WHERE i.artifact_id=NEW.input_artifact_id
      AND r.recipe_id=NEW.recipe_id
  ) THEN RAISE(ABORT,'foreign artifact dependency') END;
  SELECT CASE WHEN EXISTS (SELECT 1 FROM reconstruction_recipe WHERE recipe_id=NEW.recipe_id
    AND recipe_type='pass2.cut_intervals.json.v1')
    THEN RAISE(ABORT,'Pass 2 JSON recipes cannot have artifact dependencies') END;
END;

CREATE TRIGGER acquisition_evidence_insert BEFORE INSERT ON frame_acquisition
WHEN (NEW.status='acquired' AND NOT EXISTS (
    SELECT 1 FROM canonical_frame f WHERE f.frame_id=NEW.frame_id AND f.pts=NEW.actual_pts
      AND f.source_revision_id=NEW.source_revision_id))
 OR (NEW.artifact_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM artifact a JOIN canonical_frame f USING(project_id)
    WHERE f.frame_id=NEW.frame_id AND a.artifact_id=NEW.artifact_id
      AND (a.source_revision_id IS NULL OR a.source_revision_id=NEW.source_revision_id)))
BEGIN SELECT RAISE(ABORT,'invalid acquisition PTS or artifact provenance'); END;

CREATE TRIGGER acquisition_evidence_update BEFORE UPDATE ON frame_acquisition
WHEN OLD.status='pending' AND ((NEW.status='acquired' AND NOT EXISTS (
    SELECT 1 FROM canonical_frame f WHERE f.frame_id=NEW.frame_id AND f.pts=NEW.actual_pts
      AND f.source_revision_id=NEW.source_revision_id))
 OR (NEW.artifact_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM artifact a JOIN canonical_frame f USING(project_id)
    WHERE f.frame_id=NEW.frame_id AND a.artifact_id=NEW.artifact_id
      AND (a.source_revision_id IS NULL OR a.source_revision_id=NEW.source_revision_id))))
BEGIN SELECT RAISE(ABORT,'invalid acquisition PTS or artifact provenance'); END;

CREATE TRIGGER pass2_task_editorial_scope BEFORE INSERT ON pass2_boundary_task
WHEN NOT EXISTS (
  SELECT 1 FROM pass2_run p
  JOIN handoff_frame k ON k.handoff_id=p.handoff_id AND k.frame_id=NEW.keep_frame_id
  JOIN handoff_frame c ON c.handoff_id=p.handoff_id AND c.frame_id=NEW.cut_frame_id
  JOIN block_builder_decision dk ON dk.block_builder_revision_id=p.block_builder_revision_id
    AND dk.frame_id=k.frame_id AND dk.decision='KEEP'
  JOIN block_builder_decision dc ON dc.block_builder_revision_id=p.block_builder_revision_id
    AND dc.frame_id=c.frame_id AND dc.decision='CUT'
  JOIN canonical_frame a ON a.frame_id=k.frame_id
  JOIN canonical_frame b ON b.frame_id=c.frame_id
  WHERE p.pass2_run_id=NEW.pass2_run_id AND a.stream_id=b.stream_id AND (
    (NEW.boundary_type='start' AND k.ordinal+1=c.ordinal AND a.pts<b.pts AND NEW.ordinal%2=0)
    OR (NEW.boundary_type='end' AND c.ordinal+1=k.ordinal AND b.pts<a.pts AND NEW.ordinal%2=1)
  ) AND NEW.ordinal=(
    SELECT count(*) FROM handoff_frame x
    JOIN handoff_frame y ON x.handoff_id=y.handoff_id AND y.ordinal=x.ordinal+1
    JOIN block_builder_decision dx ON dx.frame_id=x.frame_id
      AND dx.block_builder_revision_id=p.block_builder_revision_id
    JOIN block_builder_decision dy ON dy.frame_id=y.frame_id
      AND dy.block_builder_revision_id=p.block_builder_revision_id
    WHERE x.handoff_id=p.handoff_id AND x.ordinal<min(k.ordinal,c.ordinal)
      AND dx.decision<>dy.decision
  )
)
BEGIN SELECT RAISE(ABORT,'task must follow the ordered KEEP/CUT transitions'); END;

CREATE TRIGGER pass2_result_editorial_scope BEFORE INSERT ON pass2_boundary_result
WHEN NOT EXISTS (
  SELECT 1 FROM pass2_boundary_task t
  JOIN canonical_frame k ON k.frame_id=t.keep_frame_id
  JOIN canonical_frame c ON c.frame_id=t.cut_frame_id
  JOIN canonical_frame x ON x.frame_id=NEW.selected_frame_id
  WHERE t.boundary_task_id=NEW.boundary_task_id
    AND x.pts>min(k.pts,c.pts) AND x.pts<=max(k.pts,c.pts)
    AND (NEW.method<>'block_builder_fallback' OR x.frame_id=k.frame_id)
)
BEGIN SELECT RAISE(ABORT,'invalid half-open editorial boundary or fallback'); END;

CREATE TRIGGER pass2_interval_editorial_scope BEFORE INSERT ON pass2_cut_interval
WHEN NOT EXISTS (
  SELECT 1 FROM pass2_boundary_result a JOIN pass2_boundary_task s USING(boundary_task_id)
  JOIN canonical_frame x ON x.frame_id=a.selected_frame_id
  JOIN pass2_boundary_result b ON b.boundary_result_id=NEW.end_result_id
  JOIN pass2_boundary_task e ON e.boundary_task_id=b.boundary_task_id
  JOIN canonical_frame y ON y.frame_id=b.selected_frame_id
  WHERE a.boundary_result_id=NEW.start_result_id
    AND s.ordinal=2*NEW.ordinal AND e.ordinal=s.ordinal+1
    AND x.pts=NEW.start_time_num AND y.pts=NEW.end_time_num
)
BEGIN SELECT RAISE(ABORT,'interval timestamps must match ordered boundary pairs'); END;

CREATE TRIGGER pass2_complete_editorial_scope BEFORE UPDATE OF status ON pass2_run
WHEN NEW.status='completed' AND EXISTS (
  SELECT 1 FROM handoff_frame f
  JOIN block_builder_decision d ON d.block_builder_revision_id=NEW.block_builder_revision_id
    AND d.frame_id=f.frame_id
  JOIN canonical_frame c ON c.frame_id=f.frame_id
  WHERE f.handoff_id=NEW.handoff_id AND
    (d.decision='CUT') <> EXISTS (
      SELECT 1 FROM pass2_cut_interval i WHERE i.pass2_run_id=NEW.pass2_run_id
        AND c.pts>=i.start_time_num AND c.pts<i.end_time_num
    )
) AND NOT EXISTS (SELECT 1 FROM pass2_boundary_task WHERE pass2_run_id=NEW.pass2_run_id
                  AND status<>'resolved')
BEGIN SELECT RAISE(ABORT,'cut intervals conflict with editorial decisions'); END;

CREATE TRIGGER invocation_open_run BEFORE INSERT ON model_invocation
WHEN (SELECT status FROM model_run WHERE model_run_id=NEW.model_run_id)<>'running'
BEGIN SELECT RAISE(ABORT,'invocation requires a running model run'); END;

CREATE TRIGGER invocation_input_member BEFORE INSERT ON invocation_frame
WHEN NOT EXISTS (
  SELECT 1 FROM model_invocation i JOIN model_run r USING(model_run_id)
  JOIN frame_set_member m ON m.frame_set_id=r.input_frame_set_id
  WHERE i.invocation_id=NEW.invocation_id AND i.status='submitted'
    AND r.status='running' AND m.frame_id=NEW.frame_id
)
BEGIN SELECT RAISE(ABORT,'invocation frame requires an open attempt and input member'); END;

CREATE TRIGGER invocation_input_transition BEFORE UPDATE ON invocation_frame
WHEN NOT EXISTS (
  SELECT 1 FROM model_invocation i JOIN model_run r USING(model_run_id)
  WHERE i.invocation_id=NEW.invocation_id AND i.status='submitted' AND r.status='running'
    AND ((NEW.acquisition_id IS NULL AND NEW.processing_status<>'assessed') OR EXISTS (
      SELECT 1 FROM frame_acquisition a WHERE a.acquisition_id=NEW.acquisition_id
        AND a.frame_id=NEW.frame_id AND a.source_revision_id=r.source_revision_id
        AND a.status='acquired'))
)
BEGIN SELECT RAISE(ABORT,'invalid invocation frame transition or acquisition'); END;

CREATE TRIGGER assessment_open_scope BEFORE INSERT ON model_assessment
WHEN NOT EXISTS (
  SELECT 1 FROM invocation_frame f JOIN model_invocation i USING(invocation_id)
  JOIN model_run r USING(model_run_id)
  WHERE f.invocation_frame_id=NEW.invocation_frame_id AND i.status='submitted'
    AND r.status='running' AND r.workflow_type=NEW.assessment_type
    AND (r.workflow_type='dsa' OR EXISTS (
      SELECT 1 FROM pass1_scan_profile_revision pr JOIN taxonomy_category c USING(taxonomy_revision_id)
      WHERE pr.profile_revision_id=r.profile_revision_id AND c.category_id=NEW.category_id
        AND (NEW.subcategory_id IS NULL OR EXISTS (
          SELECT 1 FROM taxonomy_subcategory sub
          WHERE sub.subcategory_id=NEW.subcategory_id AND sub.category_id=c.category_id))))
)
BEGIN SELECT RAISE(ABORT,'assessment outside open invocation or taxonomy'); END;

CREATE TRIGGER invocation_close_evidence BEFORE UPDATE OF status ON model_invocation
WHEN NEW.status='completed' AND OLD.status='submitted'
  AND (SELECT workflow_type FROM model_run WHERE model_run_id=NEW.model_run_id) IN ('dsa','pass1')
BEGIN
  SELECT CASE WHEN NOT coalesce(json_valid(NEW.response_text),0)
    THEN RAISE(ABORT,'completed invocation requires a JSON response') END;
  SELECT CASE WHEN json_type(NEW.response_text,'$.frame_assessments') IS NOT 'array'
    OR json_array_length(NEW.response_text,'$.frame_assessments')=0
    OR json_array_length(NEW.response_text,'$.frame_assessments')<>(
        SELECT count(*) FROM invocation_frame WHERE invocation_id=NEW.invocation_id)
    OR EXISTS (
      SELECT 1 FROM invocation_frame f JOIN model_run r ON r.model_run_id=NEW.model_run_id
      WHERE f.invocation_id=NEW.invocation_id AND (
        f.processing_status<>'assessed' OR 1<>(
          SELECT count(*) FROM json_each(NEW.response_text,'$.frame_assessments') j
          WHERE json_extract(j.value,'$.frame_id')=f.frame_id AND (
            (r.workflow_type='dsa' AND json_type(j.value,'$.visible') IN ('true','false')
              AND EXISTS (SELECT 1 FROM model_assessment a
                WHERE a.invocation_frame_id=f.invocation_frame_id AND a.assessment_type='dsa'
                AND a.visible=json_extract(j.value,'$.visible')))
            OR (r.workflow_type='pass1' AND json_type(j.value,'$.category_assessments')='array'
              AND json_array_length(j.value,'$.category_assessments')=(
                SELECT count(*) FROM model_assessment a WHERE a.invocation_frame_id=f.invocation_frame_id)
              AND NOT EXISTS (
                SELECT 1 FROM json_each(j.value,'$.category_assessments') k
                WHERE NOT EXISTS (
                  SELECT 1 FROM model_assessment a JOIN taxonomy_category c USING(category_id)
                  WHERE a.invocation_frame_id=f.invocation_frame_id AND a.assessment_type='pass1'
                    AND c.name=json_extract(k.value,'$.category')
                    AND json_extract(k.value,'$.assessment') IN ('qualifying','suspicious')
                )))
          )
        )
      )
    ) THEN RAISE(ABORT,'invocation response does not match assessed inputs') END;
END;

CREATE TRIGGER model_evidence_complete BEFORE UPDATE OF status ON model_run
WHEN NEW.status IN ('completed','partial') AND EXISTS (
  SELECT 1 FROM model_invocation WHERE model_run_id=NEW.model_run_id AND status='submitted'
)
BEGIN SELECT RAISE(ABORT,'unresolved model invocation'); END;

CREATE TRIGGER coverage_open_run_insert BEFORE INSERT ON run_frame_coverage
WHEN NOT EXISTS (
  SELECT 1 FROM model_run r WHERE r.model_run_id=NEW.model_run_id AND r.status='running'
    AND (NEW.status<>'completed' OR EXISTS (
      SELECT 1 FROM invocation_frame f JOIN model_invocation i USING(invocation_id)
      WHERE f.invocation_frame_id=NEW.invocation_frame_id AND i.status='completed'
        AND i.model_run_id=r.model_run_id AND f.frame_id=NEW.frame_id
        AND f.processing_status='assessed' AND f.acquisition_id IS NOT NULL
        AND (r.workflow_type<>'dsa' OR EXISTS (
          SELECT 1 FROM model_assessment a WHERE a.invocation_frame_id=f.invocation_frame_id
            AND a.assessment_type='dsa'))))
)
BEGIN SELECT RAISE(ABORT,'coverage requires open run and completed assessment evidence'); END;

CREATE TRIGGER coverage_open_run_update BEFORE UPDATE ON run_frame_coverage
WHEN NOT EXISTS (
  SELECT 1 FROM model_run r WHERE r.model_run_id=NEW.model_run_id AND r.status='running'
    AND (NEW.status<>'completed' OR EXISTS (
      SELECT 1 FROM invocation_frame f JOIN model_invocation i USING(invocation_id)
      WHERE f.invocation_frame_id=NEW.invocation_frame_id AND i.status='completed'
        AND i.model_run_id=r.model_run_id AND f.frame_id=NEW.frame_id
        AND f.processing_status='assessed' AND f.acquisition_id IS NOT NULL
        AND (r.workflow_type<>'dsa' OR EXISTS (
          SELECT 1 FROM model_assessment a WHERE a.invocation_frame_id=f.invocation_frame_id
            AND a.assessment_type='dsa'))))
)
BEGIN SELECT RAISE(ABORT,'coverage requires open run and completed assessment evidence'); END;

CREATE TRIGGER reconstruction_completion BEFORE UPDATE OF status ON project_operation
WHEN NEW.operation_type GLOB 'artifact_reconstruction.*' AND NEW.status='completed'
BEGIN
  SELECT CASE WHEN NOT json_valid(NEW.state_json)
    THEN RAISE(ABORT,'invalid reconstruction checkpoint') END;
  SELECT CASE WHEN json_extract(NEW.state_json,'$.phase') IS NOT 'registered'
    OR NOT EXISTS (
      SELECT 1 FROM artifact a JOIN reconstruction_recipe r ON r.output_artifact_id=a.artifact_id
      JOIN reconstruction_recipe original ON original.recipe_id=json_extract(NEW.state_json,'$.recipe_id')
      WHERE a.project_id=NEW.project_id AND a.artifact_id=json_extract(NEW.state_json,'$.output_artifact_id')
        AND a.role=json_extract(NEW.state_json,'$.role')
        AND a.relative_path=json_extract(NEW.state_json,'$.relative_path')
        AND a.media_type=json_extract(NEW.state_json,'$.media_type')
        AND a.byte_length=json_extract(NEW.state_json,'$.byte_length')
        AND a.sha256=json_extract(NEW.state_json,'$.sha256')
        AND r.recipe_id<>original.recipe_id AND r.recipe_type=original.recipe_type
        AND r.configuration_json=original.configuration_json
    ) THEN RAISE(ABORT,'reconstruction completion requires registration') END;
END;

CREATE TRIGGER project_no_replace BEFORE INSERT ON project
WHEN EXISTS (SELECT 1 FROM project WHERE project_id=NEW.project_id)
BEGIN SELECT RAISE(ABORT,'cannot replace project'); END;

CREATE TRIGGER target_no_replace BEFORE INSERT ON dsa_target
WHEN EXISTS (SELECT 1 FROM dsa_target WHERE target_id=NEW.target_id)
BEGIN SELECT RAISE(ABORT,'cannot replace DSA target'); END;

CREATE TRIGGER profile_no_replace BEFORE INSERT ON pass1_scan_profile
WHEN EXISTS (SELECT 1 FROM pass1_scan_profile WHERE profile_id=NEW.profile_id)
BEGIN SELECT RAISE(ABORT,'cannot replace scan profile'); END;

CREATE TRIGGER selection_initial_owner BEFORE INSERT ON range_selection
WHEN EXISTS (SELECT 1 FROM range_selection WHERE range_selection_id=NEW.range_selection_id)
  OR NOT EXISTS (SELECT 1 FROM source_media_revision WHERE project_id=NEW.project_id
                  AND source_revision_id=NEW.source_revision_id)
BEGIN SELECT RAISE(ABORT,'invalid or replaced range selection'); END;

CREATE TRIGGER frame_set_initial_owner BEFORE INSERT ON frame_set
WHEN EXISTS (SELECT 1 FROM frame_set WHERE frame_set_id=NEW.frame_set_id)
  OR NOT EXISTS (SELECT 1 FROM source_media_revision WHERE project_id=NEW.project_id
                  AND source_revision_id=NEW.source_revision_id)
BEGIN SELECT RAISE(ABORT,'invalid or replaced frame set'); END;

CREATE TRIGGER handoff_no_replace BEFORE INSERT ON handoff
WHEN EXISTS (SELECT 1 FROM handoff WHERE handoff_id=NEW.handoff_id)
BEGIN SELECT RAISE(ABORT,'cannot replace Handoff'); END;

CREATE TRIGGER builder_no_replace BEFORE INSERT ON block_builder_revision
WHEN EXISTS (SELECT 1 FROM block_builder_revision WHERE block_builder_revision_id=NEW.block_builder_revision_id)
BEGIN SELECT RAISE(ABORT,'cannot replace Block Builder revision'); END;

CREATE TRIGGER handoff_order BEFORE UPDATE OF status ON handoff
WHEN NEW.status='ready' AND (
  NOT EXISTS (SELECT 1 FROM handoff_frame WHERE handoff_id=NEW.handoff_id)
  OR EXISTS (
    SELECT 1 FROM handoff_frame h JOIN canonical_frame f USING(frame_id)
    WHERE h.handoff_id=NEW.handoff_id AND (f.project_id<>NEW.project_id
      OR f.source_revision_id<>NEW.source_revision_id OR (h.ordinal>0 AND NOT EXISTS (
        SELECT 1 FROM handoff_frame prev JOIN canonical_frame pf USING(frame_id)
        WHERE prev.handoff_id=h.handoff_id AND prev.ordinal=h.ordinal-1
          AND (pf.stream_id<>f.stream_id OR pf.pts<f.pts)))))
)
BEGIN SELECT RAISE(ABORT,'invalid Handoff membership or order'); END;

CREATE TRIGGER invocation_exact_response BEFORE UPDATE OF status ON model_invocation
WHEN NEW.status='completed' AND OLD.status='submitted'
  AND (SELECT workflow_type FROM model_run WHERE model_run_id=NEW.model_run_id) IN ('dsa','pass1')
BEGIN
  SELECT CASE WHEN NOT coalesce(json_valid(NEW.response_text),0)
    THEN RAISE(ABORT,'completed invocation requires a JSON response') END;
  SELECT CASE WHEN (SELECT count(*) FROM json_each(NEW.response_text))<>1
    OR EXISTS (SELECT 1 FROM json_tree(NEW.response_text) WHERE typeof(key)='text'
               GROUP BY parent,key HAVING count(*)>1)
    OR EXISTS (
      SELECT 1 FROM json_each(NEW.response_text,'$.frame_assessments') j
      JOIN model_run r ON r.model_run_id=NEW.model_run_id
      WHERE CASE WHEN j.type<>'object' THEN 1 ELSE
        json_type(j.value,'$.frame_id') IS NOT 'text'
        OR json_extract(j.value,'$.frame_id') IS NOT (
          SELECT frame_id FROM (
            SELECT f.frame_id,row_number() OVER (ORDER BY m.ordinal)-1 AS position
            FROM invocation_frame f JOIN frame_set_member m USING(frame_id)
            WHERE f.invocation_id=NEW.invocation_id AND m.frame_set_id=r.input_frame_set_id
          ) WHERE position=j.key
        )
        OR (r.workflow_type='dsa' AND (
            (SELECT count(*) FROM json_each(j.value))<>3 OR json_type(j.value,'$.reason') IS NOT 'text'
            OR length(trim(json_extract(j.value,'$.reason'))) NOT BETWEEN 1 AND 300))
        OR (r.workflow_type='pass1' AND (
            (SELECT count(*) FROM json_each(j.value))<>2
            OR EXISTS (SELECT 1 FROM json_each(j.value,'$.category_assessments') k
              WHERE CASE WHEN k.type<>'object' THEN 1 ELSE
                (SELECT count(*) FROM json_each(k.value))<>3
                OR json_type(k.value,'$.reason') IS NOT 'text'
                OR length(trim(json_extract(k.value,'$.reason'))) NOT BETWEEN 1 AND 300
              END)
            OR EXISTS (SELECT 1 FROM json_each(j.value,'$.category_assessments') k
              GROUP BY json_extract(k.value,'$.category') HAVING count(*)>1)))
      END
    ) THEN RAISE(ABORT,'invalid or ambiguous model response mapping') END;
END;

CREATE TRIGGER artifact_locator_exclusive BEFORE INSERT ON artifact
WHEN EXISTS (
    SELECT 1 FROM artifact a WHERE a.project_id=NEW.project_id
      AND lower(replace(a.relative_path,char(92),'/'))=lower(replace(NEW.relative_path,char(92),'/'))
)
BEGIN SELECT RAISE(ABORT,'artifact locator already registered'); END;

CREATE TRIGGER invocation_terminal_parent BEFORE UPDATE ON model_invocation
WHEN (SELECT status FROM model_run WHERE model_run_id=NEW.model_run_id)
     IN ('completed','failed','cancelled','partial')
BEGIN SELECT RAISE(ABORT,'terminal model evidence is closed'); END;
