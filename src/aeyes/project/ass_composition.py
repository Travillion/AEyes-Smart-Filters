"""Database-native Movie ASS revisions and explicit publication."""

import json
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

from .dashboard_trash import dashboard_catalog
from .database import read_snapshot
from .movie_ass import blackout_times, parse_srt, render_v1, style_v1, union
from .movie_composition import (
    _build as build_edl,
)
from .movie_composition import (
    _choices,
    _read,
    _selection_pins,
    _source,
)
from .movie_composition import (
    _digest as digest_edl,
)
from .native_exports import export_target
from .pass2_outputs import _load_intervals
from .reconstruction_publication import publish_verified_sidecar
from .source import _write_scope

_RENDER_POLICY = "ass-v1"
_QUANTIZATION_POLICY = "blackout-outward-union-dialogue-nearest-v1"


def _has_table(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)
    ).fetchone()


def _install(db):
    definitions = {
        "ass_import": """id INTEGER PRIMARY KEY, source TEXT NOT NULL
            REFERENCES source_media_revision(source_revision_id), path TEXT NOT NULL,
            digest TEXT NOT NULL, encoding TEXT NOT NULL, raw BLOB NOT NULL, cues TEXT NOT NULL,
            created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(source,path,digest,encoding)""",
        "ass_revision": """revision INTEGER PRIMARY KEY, source TEXT NOT NULL
            REFERENCES source_media_revision(source_revision_id), track INTEGER REFERENCES ass_import(id),
            recipe TEXT NOT NULL, digest TEXT NOT NULL,
            created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP""",
        "ass_product": """revision INTEGER NOT NULL REFERENCES ass_revision(revision),
            path TEXT NOT NULL, relative INTEGER NOT NULL, digest TEXT NOT NULL,
            created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP""",
    }
    if _has_table(db, "pass2_editorial_result"):
        definitions[
            "ass_result_pin"
        ] = """revision INTEGER NOT NULL REFERENCES ass_revision(revision),
            result TEXT NOT NULL REFERENCES pass2_editorial_result(result_id),
            PRIMARY KEY(revision,result)"""
    for table, fields in definitions.items():
        db.execute(f"CREATE TABLE IF NOT EXISTS {table} ({fields})")
        for verb in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_{verb} BEFORE {verb} ON {table}
                           BEGIN SELECT RAISE(ABORT,'Immutable movie ASS evidence'); END""")


def _import(db, source, duration, body):
    if body.get("associate") is not True:
        raise ValueError("Confirm the SRT belongs to this movie revision and timeline")
    path = export_target(body["path"], ".srt", True)
    raw = _read(path, "SRT")
    encoding = body.get("encoding", "utf-8-sig")
    cues = parse_srt(raw, duration, encoding)
    digest = sha256(raw).hexdigest()
    _install(db)
    db.execute(
        """INSERT INTO ass_import(source,path,digest,encoding,raw,cues) VALUES (?,?,?,?,?,?)
           ON CONFLICT(source,path,digest,encoding) DO NOTHING""",
        (source, str(path), digest, encoding, raw, json.dumps(cues)),
    )
    return dict(
        db.execute(
            """SELECT id,path,digest,encoding,created FROM ass_import
           WHERE source=? AND path=? AND digest=? AND encoding=?""",
            (source, str(path), digest, encoding),
        ).fetchone()
    )


def _track(db, source, duration, track):
    row = (
        db.execute(
            "SELECT digest,encoding,raw,cues FROM ass_import WHERE source=? AND id=?",
            (source, track),
        ).fetchone()
        if _has_table(db, "ass_import")
        else None
    )
    if not row:
        raise ValueError("SRT import unavailable for this source revision")
    digest, encoding, raw, stored = row
    cues = parse_srt(raw, duration, encoding)
    if sha256(raw).hexdigest() != digest or cues != json.loads(stored):
        raise ValueError("Saved SRT evidence differs from its pins")
    return digest, cues


def _result(db, source, duration, identity, *, replay=False):
    result, origin, intervals = _load_intervals(db, identity, check_known_ambiguity=not replay)
    if result["source_revision_id"] != source:
        raise ValueError("Result belongs to a different source revision")
    exact = {}
    for item, (a, b) in zip(result["intervals"], intervals, strict=True):
        if not 0 <= a < b <= duration:
            raise ValueError("Pass 2 interval lies outside the registered movie duration")
        exact[item["ordinal"]] = [str(a), str(b)]
    return {"stream": result["stream_id"], "origin": str(origin), "intervals": exact}


def _geometry(db, source, stream):
    if stream is None:
        row = db.execute(
            """SELECT stream_id,width,height FROM video_stream WHERE source_revision_id=?
               AND width IS NOT NULL AND height IS NOT NULL ORDER BY stream_index LIMIT 1""",
            (source,),
        ).fetchone()
    else:
        row = db.execute(
            "SELECT stream_id,width,height FROM video_stream WHERE source_revision_id=? AND stream_id=?",
            (source, stream),
        ).fetchone()
    if not row or not row[1] or not row[2]:
        raise ValueError("Movie ASS requires registered video dimensions")
    return tuple(row)


def _evidence(db, source, duration, results, *, replay=False):
    exact, timelines = {}, set()
    for identity, choice in results.items():
        result = _result(db, source, duration, identity, replay=replay)
        timelines.add((result["stream"], result["origin"]))
        ordinals = choice["ordinals"]
        if any(i not in result["intervals"] for i in ordinals):
            raise ValueError("Selected interval unavailable in this Pass 2 result")
        exact[identity] = [[i, *result["intervals"][i]] for i in ordinals]
    if len(timelines) > 1:
        raise ValueError("Select Pass 2 results on the same registered video timeline and stream")
    stream, origin = next(iter(timelines), (None, None))
    stream, width, height = _geometry(db, source, stream)
    timeline = {
        "stream": stream,
        "origin": origin,
        "duration": str(duration),
        "width": width,
        "height": height,
    }
    return timeline, exact


def _draft(db, source, duration, groups, body):
    requested = body["results"]
    if not isinstance(requested, dict):
        raise TypeError("Choose Pass 2 results and their interval ordinals")
    labels = _selection_pins(groups, requested)
    results = {}
    for identity, label in labels.items():
        ordinals = requested[identity]
        if (
            not isinstance(ordinals, list)
            or not ordinals
            or any(type(i) is not int or i < 0 for i in ordinals)
            or len(set(ordinals)) != len(ordinals)
        ):
            raise ValueError("Select at least one distinct interval per selected result")
        results[identity] = {"label": label, "ordinals": sorted(ordinals)}
    timeline, exact = _evidence(db, source, duration, results)
    track, include = body.get("track"), body.get("include_dialogue", False)
    if (
        (track is not None and (type(track) is not int or track < 1))
        or type(include) is not bool
        or (include and track is None)
    ):
        raise ValueError("Choose an imported SRT to include dialogue")
    digest, cues = _track(db, source, duration, track) if track is not None else (None, [])
    if not results and not include:
        raise ValueError("Select at least one blackout interval or include SRT dialogue")
    recipe = {
        "source": source,
        "results": results,
        "timeline": timeline,
        "exact": exact,
        "track": track,
        "track_digest": digest,
        "cue_indices": list(range(len(cues))) if include else [],
        "include_dialogue": include,
        "style": style_v1(timeline["width"], timeline["height"]),
        "serialization": _RENDER_POLICY,
        "quantization": _QUANTIZATION_POLICY,
    }

    return recipe, cues


def _replay(db, recipe, duration):
    if recipe["serialization"] != _RENDER_POLICY or recipe["quantization"] != _QUANTIZATION_POLICY:
        raise ValueError("Unsupported saved ASS policy")
    source, results, track = recipe["source"], recipe["results"], recipe["track"]
    # Check the sealed evidence without folding in observations from later runs.
    timeline, exact = _evidence(db, source, duration, results, replay=True)
    if timeline != recipe["timeline"] or exact != recipe["exact"]:
        raise ValueError("Saved blackout boundaries or timeline differ from their pins")
    digest, cues = _track(db, source, duration, track) if track is not None else (None, [])
    if digest != recipe["track_digest"]:
        raise ValueError("Saved SRT import differs from its pin")
    return cues


def _build(recipe, cues):
    exact, results = recipe["exact"], recipe["results"]
    cues = [cues[i] for i in recipe["cue_indices"]]
    intervals = [
        (Fraction(a), Fraction(b), [f"{results[key]['label']} · interval {i + 1} · {key}"])
        for key, rows in exact.items()
        for i, a, b in rows
    ]
    effective = union(intervals)
    quantized = blackout_times(effective)
    preview = {
        "exact": [[str(a), str(b), sorted(labels)] for a, b, labels in effective],
        "entries": [[a, b, sorted(labels)] for a, b, labels in quantized],
        "exact_duration": str(sum((b - a for a, b, _ in effective), Fraction(0))),
        "total_centiseconds": sum(b - a for a, b, _ in quantized),
        "cue_count": len(cues),
    }
    return preview, render_v1(recipe["style"], quantized, cues)


def _digest(recipe, payload):
    return sha256(json.dumps(recipe, sort_keys=True).encode() + b"\0" + payload).hexdigest()


def _edl_diagnostics(db, source, duration, blackouts):
    if not blackouts or not _has_table(db, "movie_revision"):
        return None
    row = db.execute(
        """SELECT revision,recipe,digest FROM movie_revision WHERE source=?
           ORDER BY revision DESC LIMIT 1""",
        (source,),
    ).fetchone()
    if not row:
        return None
    revision, recipe_text, digest = row
    details = {"revision": revision, "cuts": 0, "mutes": 0, "duplicates": 0}
    try:
        recipe = json.loads(recipe_text)
        edl = build_edl(db, recipe, duration)
        if recipe["source"] != source or digest_edl(recipe, edl) != digest:
            raise ValueError("Movie EDL differs from its pins")
    except ValueError as exc:
        return {**details, "warning": f"Could not compare saved Movie EDL: {exc}"}
    edits = edl["entries"]
    first = 0
    for a, b, _ in blackouts:
        start, end = a * 10, b * 10
        while first < len(edits) and edits[first][1] <= start:
            first += 1
        for i in range(first, len(edits)):
            lo, hi, action, _ = edits[i]
            if lo >= end:
                break
            details["mutes" if action else "cuts"] += 1
            if not action and (lo, hi) == (start, end):
                details["duplicates"] += 1
    return details


def _export(db, assets, body, payload):
    # New destinations use the same atomic no-clobber publication as scene exports.
    try:
        target = export_target(body["output"], ".ass", False)
    except FileExistsError as exc:
        raise FileExistsError("Destination exists. Choose an unused ASS filename.") from exc
    for table in ("source_media_location", "ass_import"):
        if any(
            Path(path).resolve() == target.resolve()
            for (path,) in db.execute(f"SELECT path FROM {table}")
        ):
            raise ValueError("Choose a destination outside the registered inputs")
    digest = sha256(payload).hexdigest()
    publish_verified_sidecar(target, payload, digest)
    relative = target.is_relative_to(assets)
    path = target.relative_to(assets) if relative else target
    db.execute(
        "INSERT INTO ass_product(revision,path,relative,digest) VALUES (?,?,?,?)",
        (body["revision"], str(path), int(relative), digest),
    )
    return {"path": str(target)}


def ass_action(db, assets, body):
    if body["action"] in {"open", "intervals", "preview", "inspect"}:
        return _dispatch(db, assets, body)
    with _write_scope(db):
        return _dispatch(db, assets, body)


@read_snapshot
def _dispatch(db, assets, body):
    source, action = body["source"], body["action"]
    duration, sidecar = _source(db, source, ".en.forced.ass")
    installed = _has_table(db, "ass_revision")
    if action in {"open", "intervals", "preview", "save"}:
        groups = _choices(db, dashboard_catalog(db, assets), source)
    if action == "open":
        return {
            "groups": groups,
            "output": str(sidecar or ""),
            "imports": [
                dict(r)
                for r in db.execute(
                    "SELECT id,path,digest,encoding,created FROM ass_import WHERE source=? ORDER BY id",
                    (source,),
                )
            ]
            if installed
            else [],
            "revisions": [
                dict(revision=r[0], created=r[1], **json.loads(r[2]))
                for r in db.execute(
                    "SELECT revision,created,recipe FROM ass_revision WHERE source=? ORDER BY revision DESC",
                    (source,),
                )
            ]
            if installed
            else [],
        }
    if action == "intervals":
        _selection_pins(groups, [body["result"]])
        return _result(db, source, duration, body["result"])
    if action == "import":
        return _import(db, source, duration, body)
    if action in {"preview", "save"}:
        recipe, cues = _draft(db, source, duration, groups, body)
        preview, payload = _build(recipe, cues)
        if action == "save":
            _install(db)
            revision = db.execute(
                "INSERT INTO ass_revision(source,track,recipe,digest) VALUES (?,?,?,?)",
                (source, recipe["track"], json.dumps(recipe), _digest(recipe, payload)),
            ).lastrowid
            for identity in recipe["results"]:
                db.execute("INSERT INTO ass_result_pin VALUES (?,?)", (revision, identity))
            preview["revision"] = revision
    elif action in {"inspect", "export"} and installed:
        row = db.execute(
            "SELECT track,recipe,digest FROM ass_revision WHERE revision=? AND source=?",
            (body["revision"], source),
        ).fetchone()
        if not row:
            raise ValueError("Saved ASS revision unavailable for this movie")
        recipe = json.loads(row["recipe"])
        pins = (
            {
                r[0]
                for r in db.execute(
                    "SELECT result FROM ass_result_pin WHERE revision=?",
                    (body["revision"],),
                )
            }
            if _has_table(db, "ass_result_pin")
            else set()
        )
        if (
            recipe["source"] != source
            or recipe["track"] != row["track"]
            or pins != set(recipe["results"])
        ):
            raise ValueError("Saved ASS dependencies differ from their pins")
        preview, payload = _build(recipe, _replay(db, recipe, duration))
        if _digest(recipe, payload) != row["digest"]:
            raise ValueError("Saved ASS composition differs from its digest")
        if action == "export":
            return _export(db, assets, body, payload)
    else:
        raise ValueError("Select a saved Movie ASS revision")
    preview["edl"] = _edl_diagnostics(db, source, duration, preview["entries"])
    return preview
