-- Optional isolated Pass 2 editorial records. Core v1 tables remain readable.
CREATE TABLE pass2_decode_evidence (
    decode_id TEXT PRIMARY KEY NOT NULL,
    stream_id TEXT NOT NULL REFERENCES video_stream(stream_id),
    evidence_json TEXT NOT NULL CHECK(json_valid(evidence_json)),
    UNIQUE(stream_id, decode_id)
);

CREATE TABLE pass2_ambiguous_pts (
    stream_id TEXT NOT NULL,
    pts INTEGER NOT NULL,
    decode_id TEXT NOT NULL,
    PRIMARY KEY(stream_id, pts),
    FOREIGN KEY(stream_id, decode_id) REFERENCES pass2_decode_evidence(stream_id, decode_id)
);

CREATE TABLE pass2_ambiguous_evidence (
    evidence_id TEXT PRIMARY KEY NOT NULL,
    stream_id TEXT NOT NULL,
    pts INTEGER NOT NULL,
    decode_id TEXT NOT NULL,
    occurrence INTEGER CHECK(occurrence >= 0),
    acquisition BLOB,
    submission BLOB,
    model BLOB,
    CHECK(acquisition IS NOT NULL OR submission IS NOT NULL OR model IS NOT NULL),
    FOREIGN KEY(stream_id, pts) REFERENCES pass2_ambiguous_pts(stream_id, pts),
    FOREIGN KEY(stream_id, decode_id) REFERENCES pass2_decode_evidence(stream_id, decode_id)
);

CREATE TABLE pass2_editorial_result (
    result_id TEXT PRIMARY KEY NOT NULL,
    block_builder_revision_id TEXT NOT NULL REFERENCES block_builder_revision(block_builder_revision_id),
    decode_id TEXT NOT NULL REFERENCES pass2_decode_evidence(decode_id),
    -- A single sealed payload ties the requested range, selected references,
    -- executable boundaries and ordered exact intervals together atomically.
    result_json TEXT NOT NULL CHECK(json_valid(result_json))
);
