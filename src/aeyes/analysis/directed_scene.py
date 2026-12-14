from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from PIL import Image

from aeyes.analysis.directed_review import DIRECTED_RUN_SCHEMA_VERSION, frame_key_for
from aeyes.analysis.ollama import (
    DEFAULT_IMAGE_MAX_SIDE,
    DEFAULT_JPEG_QUALITY,
    DEFAULT_OLLAMA_URL,
    LocalOllamaAnalyzer,
)
from aeyes.video.probe import probe_media
from aeyes.video.sampler import iter_scheduled_frames
from aeyes.video.sampling import UniformFpsPolicy
from aeyes.video.timestamps import TimeRange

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
    if spec.get("schema_version") != "1.0.0":
        raise DirectedSceneError("Unsupported scene specification schema_version.")
    scene = spec.get("scene")
    if not isinstance(scene, dict):
        raise DirectedSceneError("Scene specification requires a scene object.")
    for field in ("id", "title", "description"):
        if not isinstance(scene.get(field), str) or not scene[field].strip():
            raise DirectedSceneError(f"Scene specification scene.{field} must be non-empty text.")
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
        if not isinstance(exclusions, list) or any(not isinstance(value, str) for value in exclusions):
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


def prepare_directed_scene_archive(
    media_path: str | Path,
    scene_spec_path: str | Path,
    experiment_directory: str | Path,
    *,
    fps: int = 4,
    decoder: str = "d3d11va",
    image_max_side: int = DEFAULT_IMAGE_MAX_SIDE,
    jpeg_quality: int = DEFAULT_JPEG_QUALITY,
) -> Path:
    """Decode the explicit scene sampling schedule once and save its canonical JPEG archive."""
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

    experiment = Path(experiment_directory).expanduser().resolve()
    archive_directory = experiment / "frame-archive"
    manifest_path = experiment / "archive-manifest.json"
    experiment.mkdir(parents=True, exist_ok=True)
    if manifest_path.exists() or archive_directory.exists():
        raise FileExistsError(
            f"Canonical frame archive already exists at {experiment}; choose a new directory."
        )

    spec = load_scene_specification(scene_spec_path)
    scene = spec["scene"]
    media_info = probe_media(media)
    if media_info.primary_video is None or media_info.duration is None:
        raise DirectedSceneError("Could not determine a video stream and duration.")
    start = Decimal(scene["start_seconds"])
    end = Decimal(scene["end_seconds"])
    if end > media_info.duration:
        raise DirectedSceneError("Scene end boundary exceeds the movie duration.")

    schedule = UniformFpsPolicy(fps).build_schedule(TimeRange(start, end))
    temporary_archive = Path(tempfile.mkdtemp(prefix=".frame-archive-", dir=experiment))
    if not schedule.targets:
        shutil.rmtree(temporary_archive, ignore_errors=True)
        raise DirectedSceneError("Scene range produced no sampling timestamps.")
    frames = []
    try:
        for frame in iter_scheduled_frames(media, schedule, decoder):
            frame_id = f"frame_{frame.index + 1:06d}"
            image_name = f"{frame_id}.jpg"
            image_path = temporary_archive / image_name
            image = Image.fromarray(frame.image).convert("RGB")
            image.thumbnail((image_max_side, image_max_side), Image.Resampling.LANCZOS)
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{frame_id}.", suffix=".jpg", dir=temporary_archive
            )
            os.close(descriptor)
            try:
                image.save(
                    temporary_name,
                    format="JPEG",
                    quality=jpeg_quality,
                    optimize=False,
                )
                os.replace(temporary_name, image_path)
            finally:
                if os.path.exists(temporary_name):
                    os.unlink(temporary_name)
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
                    "image_path": f"frame-archive/{image_name}",
                    "width": image.width,
                    "height": image.height,
                }
            )

        if len(frames) != len(schedule.targets):
            raise DirectedSceneError(
                f"Decoder returned {len(frames)} frames for {len(schedule.targets)} requested timestamps."
            )
        os.replace(temporary_archive, archive_directory)
    except Exception:
        shutil.rmtree(temporary_archive, ignore_errors=True)
        raise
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
    _atomic_json(manifest_path, archive_manifest)
    _atomic_json(experiment / "scene-specification.json", spec)
    return manifest_path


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


def run_directed_scene_assessment(
    archive_manifest_path: str | Path,
    output_directory: str | Path,
    *,
    model: str,
    batch_size: int,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    timeout_seconds: float = 900,
) -> Path:
    """Assess every archived frame once, in chronological batches, using local Ollama."""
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

    output = Path(output_directory).expanduser().resolve()
    runs_directory = experiment / "runs"
    if output.parent != runs_directory:
        raise DirectedSceneError("Run output must be a direct child of the experiment's runs directory.")
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"Run output directory is not empty: {output}")
    frames = []
    for raw in raw_frames:
        if not isinstance(raw, dict):
            raise DirectedSceneError("Canonical archive contains a malformed frame record.")
        image_path = (experiment / raw["image_path"]).resolve()
        try:
            image_path.relative_to(experiment)
        except ValueError:
            raise DirectedSceneError("Canonical archive image path escapes the experiment directory.") from None
        if not image_path.is_file():
            raise FileNotFoundError(f"Canonical frame image not found: {image_path}")
        frames.append(
            {
                **raw,
                "model_classification": "unassessed",
                "reason": "Not yet assessed.",
                "model_id": model,
                "batch_index": 0,
            }
        )

    analyzer = LocalOllamaAnalyzer(
        base_url=ollama_url,
        model=model,
        timeout_seconds=timeout_seconds,
        max_images=batch_size,
    )
    analyzer.check_available()
    output.mkdir(parents=True, exist_ok=True)
    responses_directory = output / "responses"
    responses_directory.mkdir()
    run_id = f"directed-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S.%fZ')}"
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
        },
        "archive_id": archive_manifest.get("archive_id"),
        "frames": frames,
        "batch_results": [],
    }
    manifest_path = output / "run-manifest.json"
    _atomic_json(manifest_path, manifest)

    for batch_index, offset in enumerate(range(0, len(frames), batch_size)):
        batch = frames[offset : offset + batch_size]
        system_prompt, user_prompt = _build_prompt(scene, batch)
        image_payloads = [
            base64.b64encode((experiment / frame["image_path"]).read_bytes()).decode("ascii")
            for frame in batch
        ]
        response_record: dict[str, Any] = {
            "batch_index": batch_index,
            "frame_ids": [frame["frame_id"] for frame in batch],
            "expected_assessment_count": len(batch),
            "actual_assessment_count": None,
            "response_received": False,
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
        }
        try:
            response = analyzer._request_json(
                "POST",
                "/api/chat",
                {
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
                },
            )
            response_record["response_received"] = True
            response_record["ollama_metadata"] = {
                key: value for key, value in response.items() if key != "message"
            }
            message = response.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, str):
                # Preserve the exact model output before any parsing or validation can fail.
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
            assessments = _parse_assessment(content, [frame["frame_id"] for frame in batch])
            for frame, assessment in zip(batch, assessments, strict=True):
                frame["model_classification"] = "flagged" if assessment["visible"] else "cleared"
                frame["reason"] = assessment["reason"]
                frame["batch_index"] = batch_index
        except Exception as exc:  # noqa: BLE001 - retain batch failure as explicit unassessed data.
            response_record["error"] = f"{type(exc).__name__}: {exc}"
            for frame in batch:
                frame["model_classification"] = "unassessed"
                frame["reason"] = response_record["error"]
                frame["batch_index"] = batch_index
        response_path = responses_directory / f"batch-{batch_index + 1:04d}.json"
        _atomic_json(response_path, response_record)
        manifest["batch_results"].append(
            {
                "batch_index": batch_index,
                "frame_count": len(batch),
                "status": "failed" if "error" in response_record else "completed",
                "artifact": f"responses/{response_path.name}",
                "expected_assessment_count": response_record["expected_assessment_count"],
                "actual_assessment_count": response_record["actual_assessment_count"],
                "response_received": response_record["response_received"],
                **({"error": response_record["error"]} if "error" in response_record else {}),
            }
        )
        _atomic_json(manifest_path, manifest)

    manifest["counts"] = {
        classification: sum(frame["model_classification"] == classification for frame in frames)
        for classification in ("flagged", "cleared", "unassessed")
    }
    manifest["status"] = (
        "completed_with_unassessed"
        if manifest["counts"]["unassessed"]
        else "completed"
    )
    _atomic_json(manifest_path, manifest)
    return manifest_path
