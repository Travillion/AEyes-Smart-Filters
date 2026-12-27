from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import shutil
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PIL import Image

from aeyes.analysis.directed_review import DIRECTED_RUN_SCHEMA_VERSION, frame_key_for
from aeyes.analysis.ollama import (
    DEFAULT_IMAGE_MAX_SIDE,
    DEFAULT_JPEG_QUALITY,
    DEFAULT_OLLAMA_URL,
    LocalOllamaAnalyzer,
)
from aeyes.video.probe import probe_media
from aeyes.video.sampler import iter_scheduled_frames, scheduled_source_timing
from aeyes.video.sampling import UniformFpsPolicy
from aeyes.video.timestamps import TimeRange, parse_timestamp

if TYPE_CHECKING:
    from aeyes.project.dsa_writer import DsaWriter

_LOG = logging.getLogger(__name__)

DIRECTED_PROMPT_VERSION = "directed-scene-frame-assessment-v1"
MAX_REASON_LENGTH = 300


class DirectedSceneError(ValueError):
    """Raised when a directed-scene specification or assessment is invalid."""


def _decimal(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise DirectedSceneError(f"{field} must be a finite decimal value.") from None
    if not result.is_finite():
        raise DirectedSceneError(f"{field} must be a finite decimal value.")
    return result


def _read_json(path: Path, description: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DirectedSceneError(f"Unable to read {description}: {exc}") from exc
    if not isinstance(payload, dict):
        raise DirectedSceneError(f"{description} must contain a JSON object.")
    return payload


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def load_scene_specification(path: str | Path) -> dict[str, Any]:
    spec_path = Path(path).expanduser().resolve()
    spec = _read_json(spec_path, "scene specification")
    return validate_scene_specification(spec)


def validate_scene_specification(spec: dict[str, Any]) -> dict[str, Any]:
    if spec.get("schema_version") != "1.0.0":
        raise DirectedSceneError("Unsupported scene specification schema_version.")
    scene = spec.get("scene")
    if not isinstance(scene, dict):
        raise DirectedSceneError("Scene specification requires a scene object.")
    for field in ("id", "title", "description"):
        if not isinstance(scene.get(field), str) or not scene[field].strip():
            raise DirectedSceneError(f"Scene specification scene.{field} must be non-empty text.")
    for key in ("start_seconds", "end_seconds"):
        value = scene.get(key)
        if isinstance(value, str) and ":" in value:
            scene[key] = str(parse_timestamp(value))
    start = _decimal(scene.get("start_seconds"), "scene.start_seconds")
    end = _decimal(scene.get("end_seconds"), "scene.end_seconds")
    if start < 0 or end <= start:
        raise DirectedSceneError("Scene time range must be non-negative and non-empty.")
    filters = scene.get("filters")
    if not isinstance(filters, list) or not filters:
        raise DirectedSceneError("Scene specification requires at least one filter.")
    for index, item in enumerate(filters):
        if not isinstance(item, dict):
            raise DirectedSceneError(f"Filter {index} must be an object.")
        if not isinstance(item.get("category"), str) or not item["category"].strip():
            raise DirectedSceneError(f"Filter {index} requires a category.")
        if not isinstance(item.get("instructions"), str) or not item["instructions"].strip():
            raise DirectedSceneError(f"Filter {index} requires instructions.")
        exclusions = item.get("exclusions", [])
        if not isinstance(exclusions, list) or any(
            not isinstance(value, str) for value in exclusions
        ):
            raise DirectedSceneError(f"Filter {index} exclusions must be a list of strings.")
    scene["start_seconds"] = str(start)
    scene["end_seconds"] = str(end)
    return spec


def _movie_fingerprint(path: Path) -> str:
    """Hash file size plus the first and last MiB for a quick local identity check."""
    stat = path.stat()
    digest = hashlib.sha256()
    digest.update(str(stat.st_size).encode("ascii"))
    with path.open("rb") as stream:
        digest.update(stream.read(1024 * 1024))
        if stat.st_size > 1024 * 1024:
            stream.seek(max(0, stat.st_size - 1024 * 1024))
            digest.update(stream.read(1024 * 1024))
    return digest.hexdigest()


def _verify_archive_image_hash(frame: Mapping[str, Any], image_path: Path) -> None:
    """Verify an archived image when its manifest includes a hash.

    Archives created before per-image hashes were introduced remain supported:
    a missing hash is treated as legacy metadata, not as an integrity failure.
    """
    expected_hash = frame.get("image_sha256")
    if expected_hash is None:
        return
    if not isinstance(expected_hash, str) or len(expected_hash) != 64:
        raise DirectedSceneError(
            f"Frame {frame.get('frame_id', '<unknown>')} has an invalid image_sha256."
        )
    actual_hash = hashlib.sha256(image_path.read_bytes()).hexdigest()
    if actual_hash != expected_hash.lower():
        raise DirectedSceneError(
            f"Archived image integrity check failed for {frame.get('frame_id', '<unknown>')}: "
            "the JPEG bytes do not match archive-manifest.json."
        )


def _archive_image(pixels, max_side):
    image = Image.fromarray(pixels).convert("RGB")
    image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return image


def prepare_directed_scene_archive(
    media_path: str | Path,
    scene_spec_path: str | Path,
    experiment_directory: str | Path,
    *,
    fps: int = 4,
    decoder: str = "d3d11va",
    image_max_side: int = DEFAULT_IMAGE_MAX_SIDE,
    jpeg_quality: int = DEFAULT_JPEG_QUALITY,
    qualify_database: bool = False,
    video_stream_index: int | None = None,
) -> Path:
    """Decode the explicit scene sampling schedule once and save its canonical JPEG archive."""
    experiment = Path(experiment_directory).expanduser().resolve()
    archive_directory = experiment / "frame-archive"
    manifest_path = experiment / "archive-manifest.json"
    experiment.mkdir(parents=True, exist_ok=True)
    if manifest_path.exists() or archive_directory.exists():
        raise FileExistsError(
            f"Canonical frame archive already exists at {experiment}; choose a new directory."
        )
    spec = load_scene_specification(scene_spec_path)
    temporary_archive = Path(tempfile.mkdtemp(prefix=".frame-archive-", dir=experiment))
    try:
        archive = acquire_directed_scene(
            media_path, spec, fps=fps, decoder=decoder, image_max_side=image_max_side,
            jpeg_quality=jpeg_quality, qualify_database=qualify_database,
            video_stream_index=video_stream_index,
            store_image=lambda name, raw: (temporary_archive / name).write_bytes(raw),
        )
        os.replace(temporary_archive, archive_directory)
    except BaseException:
        shutil.rmtree(temporary_archive, ignore_errors=True)
        raise
    _atomic_json(manifest_path, archive)
    _atomic_json(experiment / "scene-specification.json", spec)
    return manifest_path


def acquire_directed_scene(
    media_path: str | Path,
    spec: dict[str, Any],
    *,
    fps: int,
    decoder: str,
    image_max_side: int,
    jpeg_quality: int,
    qualify_database: bool,
    video_stream_index: int | None,
    store_image: Callable[[str, bytes], Any] | None = None,
    verified_source=None,
    qualified_pts=None,
    check_stop: Callable[[], None] | None = None,
    cache_image: Callable[[bytes], None] | None = None,
) -> dict[str, Any]:
    """Acquire the legacy sampling schedule and encode each frame with the shared JPEG settings."""
    media = Path(media_path).expanduser().resolve()
    if not media.is_file():
        raise FileNotFoundError(f"Movie file not found: {media}")
    if isinstance(fps, bool) or not isinstance(fps, int) or fps < 1:
        raise ValueError("fps must be a positive integer.")
    if decoder not in {"d3d11va", "software"}:
        raise ValueError("decoder must be 'd3d11va' or 'software'.")
    if (
        isinstance(image_max_side, bool)
        or not isinstance(image_max_side, int)
        or image_max_side < 1
    ):
        raise ValueError("image_max_side must be a positive integer.")
    if (
        isinstance(jpeg_quality, bool)
        or not isinstance(jpeg_quality, int)
        or not 1 <= jpeg_quality <= 100
    ):
        raise ValueError("jpeg_quality must be between 1 and 100.")

    if video_stream_index is not None and (
        type(video_stream_index) is not int or video_stream_index < 0 or not qualify_database
    ):
        raise DirectedSceneError("Explicit stream selection requires a database-qualified archive.")

    source_pin = None
    database_sampling = None
    if qualify_database:
        from aeyes.project.fingerprint import fingerprint_file

        if decoder == "d3d11va" and video_stream_index is not None:
            raise DirectedSceneError("D3D11VA qualification requires the primary video stream.")
        source_pin = (verified_source[1] if verified_source is not None
                      else fingerprint_file(media, include_full_sha256=True))
        index, base, origin = scheduled_source_timing(media, video_stream_index)
        database_sampling = {
            "stream_index": index, "time_base": [base.numerator, base.denominator],
            "movie_timeline_origin_seconds": str(origin),
            "explicit_stream_selection": video_stream_index is not None,
        }
        if decoder == "d3d11va":
            from aeyes.video.d3d11va_occurrences import ffmpeg_build

            database_sampling["ffmpeg_build"] = ffmpeg_build()

    scene = spec["scene"]
    media_info = probe_media(media)
    if media_info.primary_video is None or media_info.duration is None:
        raise DirectedSceneError("Could not determine a video stream and duration.")
    if database_sampling is not None:
        database_sampling["primary_video"] = database_sampling["stream_index"] == media_info.primary_video.index
    start = Decimal(scene["start_seconds"])
    end = Decimal(scene["end_seconds"])
    if end > media_info.duration:
        raise DirectedSceneError("Scene end boundary exceeds the movie duration.")

    schedule = UniformFpsPolicy(fps).build_schedule(TimeRange(start, end))
    if not schedule.targets:
        raise DirectedSceneError("Scene range produced no sampling timestamps.")
    frames = []
    stream_options = {"stream_index": video_stream_index} if video_stream_index is not None else {}
    if qualified_pts is not None:
        stream_options["qualified_pts"] = qualified_pts
    for frame in iter_scheduled_frames(media, schedule, decoder, **stream_options):
        if check_stop is not None:
            check_stop()
        frame_id = f"frame_{frame.index + 1:06d}"
        image_name = f"{frame_id}.jpg"
        image = _archive_image(frame.image, image_max_side)
        encoded = io.BytesIO()
        image.save(encoded, format="JPEG", quality=jpeg_quality, optimize=False)
        raw = encoded.getvalue()
        if store_image:
            store_image(image_name, raw)
        if cache_image is not None:
            cache_image(raw)
        requested = frame.requested_timestamp
        time_base_numerator = frame.time_base.numerator
        time_base_denominator = frame.time_base.denominator
        frames.append(
            {
                "frame_id": frame_id,
                "frame_key": frame_key_for(
                    requested,
                    frame.pts,
                    time_base_numerator,
                    time_base_denominator,
                ),
                "requested_timestamp": str(requested),
                "actual_timestamp": str(frame.timestamp),
                "pts": frame.pts,
                "time_base_numerator": time_base_numerator,
                "time_base_denominator": time_base_denominator,
                **({"image_path": f"frame-archive/{image_name}"} if store_image else {}),
                "image_sha256": hashlib.sha256(raw).hexdigest(),
                **({"image_byte_length": len(raw)} if store_image is None else {}),
                "width": image.width,
                "height": image.height,
            }
        )

    if len(frames) != len(schedule.targets):
        raise DirectedSceneError(
            f"Decoder returned {len(frames)} frames for {len(schedule.targets)} requested timestamps."
        )
    if verified_source is None and source_pin is not None and (
        fingerprint_file(media, include_full_sha256=True) != source_pin
    ):
        raise DirectedSceneError("Source fingerprint changed during database-qualified sampling.")
    if (decoder == "d3d11va" and database_sampling is not None
            and ffmpeg_build() != database_sampling["ffmpeg_build"]):
        raise DirectedSceneError("FFmpeg build changed during database-qualified sampling.")
    stat = media.stat()
    movie = {
        "source_path": str(media),
        "file_size_bytes": stat.st_size,
        "modified_time_ns": stat.st_mtime_ns,
        "fingerprint": _movie_fingerprint(media),
        "duration_seconds": str(media_info.duration),
    }
    archive_manifest = {
        "schema_version": DIRECTED_RUN_SCHEMA_VERSION,
        "archive_id": f"directed-archive-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S.%fZ')}",
        "movie": movie,
        "scene": scene,
        "sampling": {
            "sampling_rate": f"{fps}fps",
            "decoder": decoder,
            "image_format": "jpeg",
            "image_max_side": image_max_side,
            "jpeg_quality": jpeg_quality,
            "time_range": {"start_seconds": str(start), "end_seconds": str(end)},
        },
        "frames": frames,
    }
    if source_pin is not None:
        archive_manifest["database_source_sha256"] = source_pin.full_sha256
        archive_manifest["database_sampling"] = database_sampling
    return archive_manifest


def _build_prompt(scene: Mapping[str, Any], frames: list[Mapping[str, Any]]) -> tuple[str, str]:
    system = (
        "You are a frame-level visual assessor. Examine each supplied image independently. "
        "The scene description and filter instructions tell you what to look for; they are not "
        "evidence that the content is present. Determine only whether the specified target is "
        "visibly present in each individual image. Do not transfer observations, objects, camera "
        "angles, or classifications from one frame to another. A target visible in one image "
        "does not imply it is visible in adjacent images. Assess every image and return exactly "
        "one result for every supplied frame ID, in the same order. Return JSON only, with this "
        'shape: {"frame_assessments":[{"frame_id":"...","visible":true,"reason":"..."}]}. '
        "The visible field must be a JSON boolean. Reasons must be concise and specific to the "
        "current image. If the target is not visible, return visible=false."
    )
    filter_lines = []
    for item in scene["filters"]:
        filter_lines.append(f"Category: {item['category']}")
        filter_lines.append(f"Target instructions: {item['instructions']}")
        exclusions = item.get("exclusions", [])
        if exclusions:
            filter_lines.append("Explicit exclusions:")
            filter_lines.extend(f"- {value}" for value in exclusions)
    frame_lines = [
        f"- frame_id={frame['frame_id']}; requested_timestamp={frame['requested_timestamp']}s"
        for frame in frames
    ]
    user = (
        f"Scene title: {scene['title']}\n"
        f"Scene description: {scene['description']}\n\n"
        f"Target filters:\n" + "\n".join(filter_lines) + "\n\n"
        "Assess each image independently. Flag a frame only when at least one requested target "
        "is actually visible in that image. Do not infer visibility from the scene description "
        "or another frame.\n\n"
        "Submitted images in exact order:\n" + "\n".join(frame_lines)
    )
    return system, user


def _parse_assessment(content: str, expected_frame_ids: list[str]) -> list[dict[str, Any]]:
    try:
        payload = json.loads(content)
    except json.JSONDecodeError as exc:
        raise DirectedSceneError(f"Model response is not valid JSON: {exc.msg}.") from exc
    if not isinstance(payload, dict) or set(payload) != {"frame_assessments"}:
        raise DirectedSceneError("Model response must contain only frame_assessments.")
    assessments = payload["frame_assessments"]
    if not isinstance(assessments, list):
        raise DirectedSceneError("Model response frame_assessments must be a list.")
    if len(assessments) != len(expected_frame_ids):
        raise DirectedSceneError(
            f"Model response contains {len(assessments)} frame assessments; "
            f"expected {len(expected_frame_ids)}."
        )
    parsed = []
    for index, item in enumerate(assessments):
        if not isinstance(item, dict) or set(item) != {"frame_id", "visible", "reason"}:
            raise DirectedSceneError(f"Frame assessment {index} has an invalid field set.")
        if item["frame_id"] != expected_frame_ids[index]:
            raise DirectedSceneError(f"Frame assessment {index} has an unexpected frame_id.")
        if not isinstance(item["visible"], bool):
            raise DirectedSceneError(f"Frame assessment {index} visible must be a boolean.")
        reason = item["reason"]
        if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_REASON_LENGTH:
            raise DirectedSceneError(f"Frame assessment {index} has an invalid reason.")
        parsed.append(item)
    return parsed


def _batch_summary(batch_result: Mapping[str, Any]) -> dict[str, Any]:
    attempts = batch_result.get("attempts", [])
    first_success = any(
        item.get("session_number") == 1
        and item.get("attempt_number") == 1
        and item.get("status") == "completed"
        for item in attempts
    )
    automatic_retry_success = any(
        item.get("session_number") == 1
        and item.get("attempt_number", 0) > 1
        and item.get("status") == "completed"
        for item in attempts
    )
    resume_retry_success = any(
        item.get("session_number", 1) > 1 and item.get("status") == "completed" for item in attempts
    )
    return {
        "first_attempt_success": first_success,
        "automatic_retry_success": automatic_retry_success,
        "resume_retry_success": resume_retry_success,
        "attempt_count": len(attempts),
    }


def _update_run_counts(manifest: dict[str, Any]) -> None:
    frames = manifest["frames"]
    manifest["counts"] = {
        classification: sum(frame["model_classification"] == classification for frame in frames)
        for classification in ("flagged", "cleared", "unassessed")
    }
    batches = manifest["batch_results"]
    manifest["reliability"] = {
        "batch_count": len(batches),
        "completed_batch_count": sum(item["status"] == "completed" for item in batches),
        "unresolved_batch_count": sum(item["status"] != "completed" for item in batches),
        "first_attempt_success_count": sum(
            _batch_summary(item)["first_attempt_success"] for item in batches
        ),
        "automatic_retry_success_count": sum(
            _batch_summary(item)["automatic_retry_success"] for item in batches
        ),
        "resume_retry_success_count": sum(
            _batch_summary(item)["resume_retry_success"] for item in batches
        ),
        "total_attempts": sum(len(item.get("attempts", [])) for item in batches),
        "response_failure_count": sum(
            attempt.get("failure_kind") == "request"
            for item in batches
            for attempt in item.get("attempts", [])
        ),
        "validation_failure_count": sum(
            attempt.get("failure_kind") == "validation"
            for item in batches
            for attempt in item.get("attempts", [])
        ),
    }


def directed_request(model, system_prompt, user_prompt, image_payloads):
    return {
        "model": model,
        "stream": False,
        "format": "json",
        "think": False,
        "keep_alive": "10m",
        "options": {"temperature": 0},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt, "images": image_payloads},
        ],
    }


def submit_directed_batch(analyzer, request, response_record, *, capture_body=None):
    try:
        if capture_body is None:
            response = analyzer._request_json("POST", "/api/chat", request)
        else:
            response = analyzer._request_json("POST", "/api/chat", request, capture_body=capture_body)
        response_record["response_received"] = True
        response_record["ollama_metadata"] = {
            key: value for key, value in response.items() if key != "message"
        }
        message = response.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            response_record["raw_response_content"] = content
            try:
                decoded_content = json.loads(content)
                assessments_value = (
                    decoded_content.get("frame_assessments")
                    if isinstance(decoded_content, dict)
                    else None
                )
                if isinstance(assessments_value, list):
                    response_record["actual_assessment_count"] = len(assessments_value)
            except json.JSONDecodeError:
                pass
        if not isinstance(content, str) or not content.strip():
            raise DirectedSceneError("Ollama returned an empty or non-text response.")
        assessments = _parse_assessment(
            content,
            response_record["frame_ids"],
        )
        response_record["validation_status"] = "passed"
        return assessments
    except Exception as exc:  # noqa: BLE001 - preserve each complete batch attempt.
        failure_kind = "validation" if response_record["response_received"] else "request"
        error = f"{type(exc).__name__}: {exc}"
        response_record["error"] = error
        response_record["failure_kind"] = failure_kind
        response_record["validation_status"] = "failed"
        return None


def run_directed_scene_assessment(
    archive_manifest_path: str | Path,
    output_directory: str | Path,
    *,
    model: str,
    batch_size: int,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    timeout_seconds: float = 900,
    resume: bool = False,
    max_consecutive_unresolved: int = 3,
    max_total_unresolved: int = 10,
    project_database: str | Path | None = None,
) -> Path:
    """Run or resume a deterministic directed-scene batch plan using one local model.

    Every batch receives at most two attempts per invocation: the initial request
    plus one fresh same-model retry. Resume skips completed batches and gives
    unresolved batches another two attempts. Archive, movie/scene identity,
    model, sampling, prompt version, and batch size are immutable; timeout
    settings may be adjusted and are recorded per session.
    """
    archive_path = Path(archive_manifest_path).expanduser().resolve()
    archive_manifest = _read_json(archive_path, "canonical archive manifest")
    if archive_manifest.get("schema_version") != DIRECTED_RUN_SCHEMA_VERSION:
        raise DirectedSceneError("Unsupported canonical archive manifest schema.")
    experiment = archive_path.parent
    raw_frames = archive_manifest.get("frames")
    scene = archive_manifest.get("scene")
    movie = archive_manifest.get("movie")
    sampling = archive_manifest.get("sampling")
    if not isinstance(raw_frames, list) or not raw_frames:
        raise DirectedSceneError("Canonical archive contains no frame records.")
    if not isinstance(scene, dict) or not isinstance(movie, dict) or not isinstance(sampling, dict):
        raise DirectedSceneError("Canonical archive is missing movie, scene, or sampling metadata.")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("model must be non-empty text.")
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer.")
    if max_consecutive_unresolved < 1 or max_total_unresolved < 1:
        raise ValueError("Circuit-breaker limits must be positive integers.")

    output = Path(output_directory).expanduser().resolve()
    runs_directory = experiment / "runs"
    if output.parent != runs_directory:
        raise DirectedSceneError(
            "Run output must be a direct child of the experiment's runs directory."
        )
    manifest_path = output / "run-manifest.json"
    expected_frames = []
    for raw in raw_frames:
        if not isinstance(raw, dict):
            raise DirectedSceneError("Canonical archive contains a malformed frame record.")
        image_path = (experiment / raw["image_path"]).resolve()
        try:
            image_path.relative_to(experiment)
        except ValueError:
            raise DirectedSceneError(
                "Canonical archive image path escapes the experiment directory."
            ) from None
        if not image_path.is_file():
            raise FileNotFoundError(f"Canonical frame image not found: {image_path}")
        _verify_archive_image_hash(raw, image_path)
        expected_frames.append(raw)

    expected_batches = [
        [frame["frame_id"] for frame in expected_frames[offset : offset + batch_size]]
        for offset in range(0, len(expected_frames), batch_size)
    ]
    if resume:
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Cannot resume; run manifest does not exist: {manifest_path}")
        manifest = _read_json(manifest_path, "existing directed run manifest")
        if manifest.get("schema_version") != DIRECTED_RUN_SCHEMA_VERSION:
            raise DirectedSceneError("Unsupported existing directed run manifest schema.")
        analysis = manifest.get("analysis")
        if not isinstance(analysis, dict):
            raise DirectedSceneError("Existing run manifest has invalid analysis metadata.")
        immutable = {
            "model_id": model,
            "sampling_rate": sampling["sampling_rate"],
            "batch_size": batch_size,
            "prompt_version": DIRECTED_PROMPT_VERSION,
            "ollama_url": ollama_url,
        }
        if any(analysis.get(key) != value for key, value in immutable.items()):
            raise DirectedSceneError(
                "Cannot resume: model, batch size, sampling, prompt, or Ollama URL differs "
                "from the original run."
            )
        if manifest.get("archive_id") != archive_manifest.get("archive_id"):
            raise DirectedSceneError("Cannot resume with a different canonical archive.")
        if manifest.get("movie") != movie or manifest.get("scene") != scene:
            raise DirectedSceneError("Cannot resume with different movie or scene metadata.")
        saved_frames = manifest.get("frames")
        if not isinstance(saved_frames, list) or len(saved_frames) != len(expected_frames):
            raise DirectedSceneError("Existing run frame list differs from the canonical archive.")
        identity_fields = (
            "frame_id",
            "frame_key",
            "requested_timestamp",
            "actual_timestamp",
            "pts",
            "time_base_numerator",
            "time_base_denominator",
            "image_path",
            "image_sha256",
            "width",
            "height",
        )
        for saved, expected in zip(saved_frames, expected_frames, strict=True):
            if any(saved.get(key) != expected.get(key) for key in identity_fields):
                raise DirectedSceneError("Existing run frame identity differs from the archive.")
            if saved.get("model_id") != model:
                raise DirectedSceneError("Existing run contains a different model identity.")
        frames = saved_frames
        batch_results = manifest.get("batch_results")
        if not isinstance(batch_results, list) or len(batch_results) != len(expected_batches):
            raise DirectedSceneError(
                "Existing run batch plan differs from the requested batch size."
            )
        # The first experimental runs predate persisted batch frame_ids and
        # attempt histories. Reconstruct membership from each frame's original
        # batch_index, then validate it against the canonical sequential plan.
        legacy_frame_ids_by_batch: dict[int, list[str]] = {
            index: [] for index in range(len(expected_batches))
        }
        for frame in frames:
            saved_batch_index = frame.get("batch_index")
            if (
                isinstance(saved_batch_index, bool)
                or not isinstance(saved_batch_index, int)
                or saved_batch_index not in legacy_frame_ids_by_batch
            ):
                raise DirectedSceneError("Existing run frame has an invalid batch_index.")
            legacy_frame_ids_by_batch[saved_batch_index].append(frame["frame_id"])

        for index, (result, frame_ids) in enumerate(
            zip(batch_results, expected_batches, strict=True)
        ):
            if not isinstance(result, dict) or result.get("batch_index") != index:
                raise DirectedSceneError(
                    "Existing run batch boundaries differ from the original plan."
                )
            saved_frame_ids = result.get("frame_ids")
            if saved_frame_ids is None:
                saved_frame_ids = legacy_frame_ids_by_batch[index]
                result["frame_ids"] = saved_frame_ids
            if (
                saved_frame_ids != frame_ids
                or result.get("frame_count") != len(frame_ids)
                or legacy_frame_ids_by_batch[index] != frame_ids
            ):
                raise DirectedSceneError(
                    "Existing run batch boundaries differ from the original plan."
                )
            # Legacy batch records did not persist per-attempt metadata. Completed
            # batches remain untouched and skipped; unresolved batches start a
            # new attempt history without altering their original response artifact.
            attempts = result.setdefault("attempts", [])
            if not isinstance(attempts, list):
                raise DirectedSceneError("Existing run batch attempt history is malformed.")
        manifest.setdefault("sessions", [])
    else:
        if output.exists() and any(output.iterdir()):
            raise FileExistsError(f"Run output directory is not empty: {output}")
        frames = [
            {
                **raw,
                "model_classification": "unassessed",
                "reason": "Not yet assessed.",
                "model_id": model,
                "batch_index": index // batch_size,
            }
            for index, raw in enumerate(expected_frames)
        ]
        run_id = f"directed-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S.%fZ')}"
        batch_results = [
            {
                "batch_index": index,
                "frame_count": len(frame_ids),
                "frame_ids": frame_ids,
                "status": "pending",
                "attempts": [],
                "artifact": None,
                "error": None,
            }
            for index, frame_ids in enumerate(expected_batches)
        ]
        manifest = {
            "schema_version": DIRECTED_RUN_SCHEMA_VERSION,
            "run_id": run_id,
            "status": "running",
            "movie": movie,
            "scene": scene,
            "analysis": {
                "model_id": model,
                "sampling_rate": sampling["sampling_rate"],
                "batch_size": batch_size,
                "prompt_version": DIRECTED_PROMPT_VERSION,
                "timeout_seconds": timeout_seconds,
                "ollama_url": ollama_url,
                "automatic_retries": 1,
                "fallback_model": None,
            },
            "archive_id": archive_manifest.get("archive_id"),
            "frames": frames,
            "batch_results": batch_results,
            "sessions": [],
        }

    writer: DsaWriter | None = None
    if project_database is not None:
        from aeyes.project.dsa_writer import DsaWriter

        if not resume:
            manifest["database_writer_version"] = 1
        if manifest.get("database_writer_version") == 1:
            writer = DsaWriter(project_database, archive_path, output)
        else:
            _LOG.warning("DSA database projection unavailable: run predates writer opt-in")
    if resume and writer is not None and manifest["status"] == "completed":
        writer.checkpoint()
        return manifest_path

    # Validate every image before opening the model connection. A resumed run
    # always reads the same canonical JPEG bytes; no movie decoding is involved.
    analyzer = LocalOllamaAnalyzer(
        base_url=ollama_url,
        model=model,
        timeout_seconds=timeout_seconds,
        max_images=batch_size,
    )
    analyzer.check_available()
    output.mkdir(parents=True, exist_ok=True)
    responses_directory = output / "responses"
    responses_directory.mkdir(exist_ok=True)

    session_number = len(manifest.get("sessions", [])) + 1
    session_record = {
        "session_number": session_number,
        "started_at": datetime.now(UTC).isoformat(),
        "resumed": resume,
        "model_id": model,
        "batch_size": batch_size,
        "timeout_seconds": timeout_seconds,
        "ollama_url": ollama_url,
        "completed_batch_indices": [],
        "unresolved_batch_indices": [],
    }
    manifest.setdefault("sessions", []).append(session_record)
    manifest["status"] = "running"
    manifest["last_session_started_at"] = session_record["started_at"]
    _update_run_counts(manifest)
    _atomic_json(manifest_path, manifest)

    if writer is not None:
        writer.checkpoint()

    consecutive_unresolved = 0
    total_unresolved_this_session = 0
    circuit_breaker_triggered = False

    for batch_index, batch_result in enumerate(batch_results):
        if batch_result.get("status") == "completed":
            session_record["completed_batch_indices"].append(batch_index)
            continue

        offset = batch_index * batch_size
        batch = frames[offset : offset + batch_size]
        system_prompt, user_prompt = _build_prompt(scene, batch)
        images = [(experiment / frame["image_path"]).read_bytes() for frame in batch]
        image_payloads = [base64.b64encode(image).decode("ascii") for image in images]
        submitted_hashes = (
            [hashlib.sha256(image).hexdigest() for image in images] if writer is not None else None
        )
        succeeded = False
        last_error = None

        # A normal invocation performs an initial request and one automatic
        # retry. A resumed invocation gives only unresolved batches a new pair
        # of attempts; completed batches are never resubmitted.
        for _session_attempt in range(2):
            recorded_attempts = len(batch_result.get("attempts", []))
            existing_attempt_files = responses_directory.glob(
                f"batch-{batch_index + 1:04d}-attempt-*.json"
            )
            file_attempt_numbers = [
                int(path.stem.rsplit("-attempt-", 1)[1])
                for path in existing_attempt_files
                if path.stem.rsplit("-attempt-", 1)[-1].isdigit()
            ]
            attempt_number = max(
                recorded_attempts + 1,
                max(file_attempt_numbers, default=0) + 1,
            )
            response_record: dict[str, Any] = {
                "batch_index": batch_index,
                "attempt_number": attempt_number,
                "session_number": session_number,
                "frame_ids": [frame["frame_id"] for frame in batch],
                "expected_assessment_count": len(batch),
                "actual_assessment_count": None,
                "response_received": False,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
            }
            if submitted_hashes is not None:
                response_record["submitted_image_sha256"] = submitted_hashes
            request = directed_request(model, system_prompt, user_prompt, image_payloads)
            assessments = submit_directed_batch(analyzer, request, response_record)
            failure_kind = response_record.get("failure_kind")
            if assessments is not None:
                for frame, assessment in zip(batch, assessments, strict=True):
                    frame["model_classification"] = (
                        "flagged" if assessment["visible"] else "cleared"
                    )
                    frame["reason"] = assessment["reason"]
                    frame["batch_index"] = batch_index
                succeeded = True
            else:
                last_error = response_record["error"]

            response_name = f"batch-{batch_index + 1:04d}-attempt-{attempt_number:04d}.json"
            response_path = responses_directory / response_name
            _atomic_json(response_path, response_record)
            attempt_summary = {
                "attempt_number": attempt_number,
                "session_number": session_number,
                "status": "completed" if succeeded else "failed",
                "artifact": f"responses/{response_name}",
                "response_received": response_record["response_received"],
                "expected_assessment_count": response_record["expected_assessment_count"],
                "actual_assessment_count": response_record["actual_assessment_count"],
                "failure_kind": failure_kind,
                **({"error": last_error} if last_error else {}),
            }
            batch_result.setdefault("attempts", []).append(attempt_summary)
            batch_result["artifact"] = attempt_summary["artifact"]
            batch_result["last_attempt_number"] = attempt_number
            batch_result["expected_assessment_count"] = response_record["expected_assessment_count"]
            batch_result["actual_assessment_count"] = response_record["actual_assessment_count"]
            batch_result["response_received"] = response_record["response_received"]
            batch_result["last_failure_kind"] = failure_kind
            batch_result["status"] = "completed" if succeeded else "retrying"
            batch_result["error"] = None if succeeded else last_error
            if succeeded:
                batch_result["successful_attempt_number"] = attempt_number
            _update_run_counts(manifest)
            _atomic_json(manifest_path, manifest)
            if writer is not None:
                writer.checkpoint()
            if succeeded:
                break

        if succeeded:
            consecutive_unresolved = 0
            session_record["completed_batch_indices"].append(batch_index)
        else:
            batch_result["status"] = "failed"
            batch_result["error"] = last_error
            for frame in batch:
                frame["model_classification"] = "unassessed"
                frame["reason"] = last_error or "Batch exhausted its attempts."
                frame["batch_index"] = batch_index
            consecutive_unresolved += 1
            total_unresolved_this_session += 1
            session_record["unresolved_batch_indices"].append(batch_index)
            _update_run_counts(manifest)
            _atomic_json(manifest_path, manifest)
            if (
                consecutive_unresolved >= max_consecutive_unresolved
                or total_unresolved_this_session >= max_total_unresolved
            ):
                circuit_breaker_triggered = True
                break

    session_record["ended_at"] = datetime.now(UTC).isoformat()
    pending = sum(item.get("status") == "pending" for item in batch_results)
    unresolved = any(item.get("status") != "completed" for item in batch_results)
    _update_run_counts(manifest)
    if circuit_breaker_triggered or pending:
        manifest["status"] = "interrupted_with_unassessed"
        manifest["circuit_breaker_triggered"] = circuit_breaker_triggered
    elif unresolved:
        manifest["status"] = "completed_with_unassessed"
        manifest["circuit_breaker_triggered"] = False
    else:
        manifest["status"] = "completed"
        manifest["circuit_breaker_triggered"] = False
    manifest["last_session_ended_at"] = session_record["ended_at"]
    _atomic_json(manifest_path, manifest)
    if writer is not None:
        writer.checkpoint()
    return manifest_path
