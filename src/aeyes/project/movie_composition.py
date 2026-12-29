"""Append-only dashboard extension for movie EDL recipes, evidence and products."""

import json
import os
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .dashboard_trash import dashboard_catalog
from .database import read_snapshot
from .dsa_evidence import original
from .dsa_native import scene_display_names
from .movie_edl import normalize, parse, render
from .native_exports import export_target, imported_edl_path, publish_export
from .pass2_outputs import _load_intervals
from .source import _write_scope
from .staging_files import pinned_root


def _install(db):
    definitions = {
        "movie_import": """source TEXT REFERENCES source_media_revision(source_revision_id),
            digest TEXT, path TEXT, raw BLOB, parsed TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(source,digest)""",
        "movie_import_location": """source TEXT NOT NULL, digest TEXT NOT NULL, path TEXT NOT NULL,
            created TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(source,digest,path),
            FOREIGN KEY(source,digest) REFERENCES movie_import(source,digest)""",
        "movie_revision": """revision INTEGER PRIMARY KEY, source TEXT REFERENCES source_media_revision(source_revision_id),
            recipe TEXT, digest TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP""",
        "movie_product": """revision INTEGER REFERENCES movie_revision(revision),
            path TEXT, relative INTEGER, digest TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP""",
    }
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='pass2_editorial_result'").fetchone():
        definitions["movie_result_pin"] = """revision INTEGER REFERENCES movie_revision(revision),
            result TEXT REFERENCES pass2_editorial_result(result_id), PRIMARY KEY(revision,result)"""
    for table, fields in definitions.items():
        db.execute(f"CREATE TABLE IF NOT EXISTS {table} ({fields})")
        for verb in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_{verb} BEFORE {verb} ON {table}
                        BEGIN SELECT RAISE(ABORT,'Immutable movie EDL evidence'); END""")


def _source(db, source, suffix=".edl"):
    row = db.execute(
        """SELECT duration_num,duration_den,path FROM source_media_revision r
        LEFT JOIN source_media_location l ON l.source_revision_id=r.source_revision_id AND is_current=1
        WHERE r.source_revision_id=?""",
        (source,),
    ).fetchone()
    if not row or not row[0]:
        raise ValueError("Select a registered source revision with known duration")
    return Fraction(row[0], row[1]), Path(row[2]).with_suffix(suffix) if row[2] else None


def _read(path, format_name="EDL"):
    with pinned_root(path.parent) as tree, tree.root.open_read(path.name) as stream:
        initial = os.fstat(stream.fileno())
        tree.root.check_file(initial, path.name)
        if initial.st_size > 8 * 1024 * 1024:
            raise ValueError(f"{format_name} exceeds 8 MiB")
        raw = stream.read(initial.st_size + 1)
        tree.check()
        tree.root.check_file(initial, path.name)
        if (
            len(raw) != initial.st_size
            or initial.st_mtime_ns != os.fstat(stream.fileno()).st_mtime_ns
        ):
            raise ValueError(f"{format_name} changed while reading")
        return raw


def _import(db, source, duration, body):
    if body.get("associate") is not True:
        raise ValueError("Confirm the EDL belongs to this movie revision")
    path = export_target(body["path"], ".edl", True)
    raw = _read(path)
    parsed = parse(raw, duration)
    digest = sha256(raw).hexdigest()
    db.execute(
        """INSERT INTO movie_import(source,digest,path,raw,parsed) VALUES (?,?,?,?,?)
               ON CONFLICT(source,digest) DO NOTHING""",
        (source, digest, str(path), raw, json.dumps(parsed)),
    )
    db.execute(
        """INSERT INTO movie_import_location(source,digest,path) VALUES (?,?,?)
           ON CONFLICT(source,digest,path) DO NOTHING""",
        (source, digest, str(path)),
    )
    return dict(
        db.execute(
            "SELECT digest,path,created FROM movie_import WHERE source=? AND digest=?",
            (source, digest),
        ).fetchone()
    )


def _family(db, preparation):
    """A revised time range gets a new review scope but remains an alternative."""
    visited = set()
    while preparation not in visited:
        visited.add(preparation)
        parent = original(db, preparation, "scene", "revised-from")
        if not parent:
            return preparation
        preparation = json.loads(parent)["preparation_id"]
    raise ValueError("Cycle in saved scene revisions")


def _choices(db, data, source):
    revisions = {r["block_builder_revision_id"]: r for r in data["block_builder_revisions"]}
    groups, families, ranges, names = {}, {}, {}, {}
    completed = {
        r["block_builder_revision_id"] for r in data["pass2_results"] if r["schema_version"] == 2
    }
    scopes = {r.get("review_scope_id") for r in revisions.values()}
    unfinished = {
        r["review_scope_id"]
        for key, r in revisions.items()
        if r.get("review_scope_id") and key not in completed
    }
    for scene in data["directed_scenes"]:
        if scene["source_revision_id"] != source:
            continue
        scope = scene["scene_id"]
        preparation = scene.get("preparation_id")
        family = _family(db, preparation) if preparation else scope
        families[scope] = family
        spec = scene["scene"] or {}
        ranges[scope] = (
            f"{spec['start_seconds']}–{spec['end_seconds']} s"
            if "start_seconds" in spec and "end_seconds" in spec
            else ""
        )
        title = spec.get("title") or scene["target"]
        name = names[scope] = scene.get("display_name")
        group = groups.setdefault(family, _scene_choice(title, name))
        if scope in unfinished or any(run["status"] != "completed" for run in scene["runs"]):
            group["unfinished"] = True
        if scope not in scopes:
            group["unfinished"] = True
    for pending in data["scene_preparations"]:
        if pending["source_revision_id"] == source:
            key = _family(db, pending["preparation_id"])
            group = groups.setdefault(
                key, _scene_choice(pending["specification"]["scene"]["title"], pending.get("display_name"))
            )
            group["unfinished"] = True

    windows = {
        w["model_run_id"]: w["window_index"]
        for scan in data["native_pass1"]
        for w in scan.get("projected_windows", [])
    }
    for result in data["pass2_results"]:
        if result["source_revision_id"] != source or result["schema_version"] != 2:
            continue
        revision = revisions[result["block_builder_revision_id"]]
        scope = revision.get("review_scope_id")
        window = revision.get("pass1_window")
        key = families.get(scope) or scope or window or revision["handoff_id"]
        title = f"Pass 1 window {windows.get(window, '')}" if window else "Editorial range"
        group = groups.setdefault(key, {"title": title, "options": []})
        number = revision.get("legacy_revision", revision["revision_number"])
        label = f"Revision {number} · {len(result['intervals'])} cuts · {result['created']}"
        if ranges.get(scope):
            label = f"{ranges[scope]} · {label}"
        if revision.get("review_is_current") is False:
            label += " · review changed"
        group["options"].append(
            {"id": result["result_id"], "label": label, "created": result["created"],
             "display_name": names.get(scope)}
        )
    for group in groups.values():
        group["options"].sort(key=lambda o: (o["created"], o["id"]))
    return list(groups.values())


def _scene_choice(title, display_name):
    return {"title": display_name or title, "analytical_title": title, "options": []}


def _display_labels(groups):
    return {
        option["id"]: f"{option['display_name']} · {option['label']}"
        for group in groups for option in group["options"] if option["display_name"]
    }


def _draft(groups, source, body):
    requested = body["results"]
    if any(
        not isinstance(items, list) or any(not isinstance(item, str) for item in items)
        for items in (requested, body["imports"])
    ):
        raise ValueError("Choose result and import lists")
    pins = _selection_pins(groups, requested)
    imports = sorted(set(body["imports"]))
    if not pins and not imports:
        raise ValueError("Include at least one result or import")
    return {"version": 1, "source": source, "results": pins, "imports": imports}


def _selection_pins(groups, requested):
    pins = {}
    for group in groups:
        chosen = [o for o in group["options"] if o["id"] in requested]
        if len(chosen) > 1:
            raise ValueError("Choose one alternative per scene")
        if chosen:
            option = chosen[0]
            title = group.get("analytical_title", group["title"])
            pins[option["id"]] = f"{title} · {option['label']}"
    if sorted(pins) != sorted(requested):
        raise ValueError("Result unavailable or from a different source revision")
    return pins


def _build(db, recipe, duration, *, display_labels=None):
    if recipe["version"] != 1:
        raise ValueError("Unsupported movie EDL version")
    source = recipe["source"]
    intervals = []
    origins = set()
    for identity, label in recipe["results"].items():
        label = (display_labels or {}).get(identity, label)
        result, origin, cuts = _load_intervals(db, identity)
        origins.add(origin)
        if result["source_revision_id"] != source or len(origins) > 1:
            raise ValueError("Incompatible movie timelines")
        intervals.extend((a, b, 0, f"{label} · cut {i}") for i, (a, b) in enumerate(cuts, 1))
    if (
        recipe["imports"]
        and not db.execute("SELECT 1 FROM sqlite_master WHERE name='movie_import'").fetchone()
    ):
        raise ValueError("No imported evidence in this project")
    for digest in recipe["imports"]:
        row = db.execute(
            "SELECT raw,parsed,path FROM movie_import WHERE source=? AND digest=?", (source, digest)
        ).fetchone()
        if (
            not row
            or sha256(row[0]).hexdigest() != digest
            or parse(row[0], duration) != json.loads(row[1])
        ):
            raise ValueError("Missing or changed import for this source revision")
        intervals.extend(
            (Fraction(a), Fraction(b), k, f"{Path(row[2]).name} · line {n} · {digest[:8]}")
            for a, b, k, n in json.loads(row[1])
        )
    return normalize(intervals)


def _digest(recipe, preview):
    return sha256(json.dumps(recipe, sort_keys=True).encode() + b"\0" + render(preview)).hexdigest()


def _export(db, assets, body, recipe, preview, sidecar):
    if preview["warnings"] and body.get("half_open") is not True:
        raise ValueError("Confirm your player supports touching edits")
    payload = render(preview)
    if not payload:
        raise ValueError("No effective edits to export")
    target = export_target(body["output"], ".edl", True)
    for (path,) in db.execute("SELECT path FROM source_media_location"):
        if Path(path).resolve() == target.resolve() or (
            target.exists() and Path(path).exists() and target.samefile(path)
        ):
            raise ValueError("Cannot replace source media")
    with pinned_root(target.parent) as tree:
        exists = target.exists()
        if exists:
            original = sha256(_read(target)).hexdigest()
            if target != sidecar and imported_edl_path(db, target):
                raise ValueError("Preserve the imported file. Choose a different destination.")
            if body.get("replace_digest") != original:
                return {
                    "confirm": original,
                    "included": original in recipe["imports"],
                    "path": str(target),
                }
        with TemporaryDirectory(prefix=".aeyes-export-", dir=target.parent) as temp:
            staged = Path(temp) / "movie.edl"
            staged.write_bytes(payload)
            if staged.read_bytes() != payload or (
                exists and sha256(_read(target)).hexdigest() != original
            ):
                raise ValueError("File changed. Review the destination again.")
            tree.check()
            publish_export(staged, target, overwrite=exists)
    relative = target.is_relative_to(assets)
    path = target.relative_to(assets) if relative else target
    db.execute(
        "INSERT INTO movie_product(revision,path,relative,digest) VALUES (?,?,?,?)",
        (body["revision"], str(path), int(relative), sha256(payload).hexdigest()),
    )
    return {"path": str(target)}


def movie_action(db, assets, body):
    action = body["action"]
    if action in ("open", "preview", "inspect"):
        return _dispatch(db, assets, body)
    with _write_scope(db):
        return _dispatch(db, assets, body)


@read_snapshot
def _dispatch(db, assets, body):
    source, action = body["source"], body["action"]
    duration, sidecar = _source(db, source)
    installed = db.execute("SELECT 1 FROM sqlite_master WHERE name='movie_revision'").fetchone()
    if action == "open":
        return {
            "groups": _choices(db, dashboard_catalog(db, assets), source),
            "output": str(sidecar or ""),
            "existing": bool(sidecar and sidecar.is_file()),
            "imports": [
                dict(r)
                for r in db.execute(
                    "SELECT digest,path,created FROM movie_import WHERE source=? ORDER BY rowid",
                    (source,),
                )
            ]
            if installed
            else [],
            "revisions": [
                dict(revision=r[0], created=r[1], **json.loads(r[2]))
                for r in db.execute(
                    "SELECT revision,created,recipe FROM movie_revision WHERE source=? ORDER BY revision DESC",
                    (source,),
                )
            ]
            if installed
            else [],
        }
    if action == "import":
        _install(db)
        return _import(db, source, duration, body)
    if action in ("preview", "save"):
        groups = _choices(db, dashboard_catalog(db, assets), source)
        recipe = _draft(groups, source, body)
        preview = _build(db, recipe, duration, display_labels=_display_labels(groups))
        if action == "save":
            _install(db)
            revision = db.execute(
                "INSERT INTO movie_revision(source,recipe,digest) VALUES (?,?,?)",
                (source, json.dumps(recipe), _digest(recipe, preview)),
            ).lastrowid
            for result in recipe["results"]:
                db.execute("INSERT INTO movie_result_pin VALUES (?,?)", (revision, result))
            preview["revision"] = revision
        return preview
    if action not in ("export", "inspect") or not installed:
        raise ValueError("Select a saved movie EDL")
    row = db.execute(
        "SELECT recipe,digest FROM movie_revision WHERE revision=? AND source=?",
        (body["revision"], source),
    ).fetchone()
    if not row:
        raise ValueError("Revision unavailable for this movie")
    recipe = json.loads(row[0])
    if recipe["results"]:
        pins = {
            r[0]
            for r in db.execute(
                "SELECT result FROM movie_result_pin WHERE revision=?", (body["revision"],)
            )
        }
        if pins != set(recipe["results"]):
            raise ValueError("Saved result dependencies do not match the movie revision")
    labels = None
    if action == "inspect" and recipe["results"]:
        project_id = db.execute("SELECT project_id FROM source_media_revision WHERE source_revision_id=?",
                                (source,)).fetchone()[0]
        if scene_display_names(db, project_id):
            labels = _display_labels(_choices(db, dashboard_catalog(db, assets), source))
    preview = _build(db, recipe, duration, display_labels=labels)
    if recipe["source"] != source or _digest(recipe, preview) != row[1]:
        raise ValueError("Saved composition differs from its pins")
    if action == "inspect":
        return preview
    return _export(db, assets, body, recipe, preview, sidecar)
