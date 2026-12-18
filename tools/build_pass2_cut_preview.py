from __future__ import annotations

import argparse
import json
import os
import tempfile
from decimal import Decimal
from pathlib import Path

from aeyes.analysis.pass2_cut_preview import write_cut_preview
from aeyes.analysis.pass2_models import Pass2Error


def _atomic_json(path: Path, payload: dict) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.stem}.",
        suffix=".tmp",
        dir=path.parent,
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


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Build or regenerate the edited MP4 preview from completed Pass 2 CUT boundaries."
        )
    )
    parser.add_argument(
        "--run-directory",
        required=True,
        type=Path,
        help="Existing Pass 2 run directory.",
    )
    parser.add_argument(
        "--padding-seconds",
        default="5",
        help="Lead-in and lead-out padding (default: 5).",
    )
    args = parser.parse_args()
    try:
        padding = Decimal(args.padding_seconds)
        if not padding.is_finite() or padding < 0:
            raise ValueError("padding must be finite and non-negative")
        run_directory = args.run_directory.expanduser().resolve()
        manifest_path = run_directory / "pass2-manifest.json"
        summary_path = run_directory / "run-summary.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or not isinstance(summary, dict):
            raise ValueError("run manifest and summary must be JSON objects")
        if manifest.get("run_id") != summary.get("run_id"):
            raise ValueError("Pass 2 manifest and summary run identities do not match")
        records = manifest.get("blocks")
        if not isinstance(records, dict) or not records:
            raise ValueError("Pass 2 manifest has no CUT block records")
        intervals = []
        source_path = None
        movie_identity = None
        for block_id, record in records.items():
            if not isinstance(record, dict) or record.get("status") != "completed":
                raise ValueError(f"{block_id} is not completed; a complete preview cannot be built")
            artifact_value = record.get("artifact")
            if not isinstance(artifact_value, str):
                raise ValueError(f"{block_id} has no artifact path")
            artifact_path = (run_directory / artifact_value).resolve()
            artifact_path.relative_to(run_directory)
            artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
            if artifact.get("block_id") != block_id:
                raise ValueError(f"Block artifact identity mismatch: {block_id}")
            interval = artifact.get("final_cut_interval", {})
            intervals.append((interval["start_seconds"], interval["end_seconds_exclusive"]))
            candidate_movie = artifact.get("input", {}).get("movie", {})
            candidate_source = candidate_movie.get("source_path")
            if not isinstance(candidate_source, str) or not candidate_source:
                raise ValueError(f"{block_id} does not identify the source movie")
            if source_path is None:
                source_path = candidate_source
                movie_identity = candidate_movie
            elif (
                Path(candidate_source).resolve() != Path(source_path).resolve()
                or candidate_movie != movie_identity
            ):
                raise ValueError("Block artifacts refer to different source movie identities")
        source = Path(source_path).expanduser().resolve()
        source_stat = source.stat()
        if (
            source_stat.st_size != movie_identity.get("file_size_bytes")
            or source_stat.st_mtime_ns != movie_identity.get("modified_time_ns")
        ):
            raise ValueError("Source movie size or modification time changed since Pass 2")
        preview = write_cut_preview(
            source_path,
            intervals,
            run_directory / "cut-preview.mp4",
            padding_seconds=padding,
        )
        payload = {
            "status": "completed",
            "path": preview.path.name,
            "preview_start_seconds": str(preview.preview_start),
            "preview_end_seconds": str(preview.preview_end),
            "duration_seconds": str(preview.duration_seconds),
            "padding_seconds": str(preview.padding_seconds),
            "cut_intervals": [
                {"start_seconds": str(start), "end_seconds_exclusive": str(end)}
                for start, end in preview.cut_intervals
            ],
            "keep_intervals": [
                {"start_seconds": str(start), "end_seconds_exclusive": str(end)}
                for start, end in preview.keep_intervals
            ],
            "container": "mp4",
            "video_mode": "edited_keep_segments_h264_aac_stereo",
            "scope": "first_cut_start_to_last_cut_end_with_padding",
            "audio": "primary_track_aac_stereo" if preview.has_audio else "none",
        }
        manifest["cut_preview"] = payload
        summary["cut_preview"] = payload
        _atomic_json(manifest_path, manifest)
        _atomic_json(summary_path, summary)
        print(f"Edited preview: {preview.path}")
        print(f"Preview window: {preview.preview_start}–{preview.preview_end} seconds")
        print(
            f"KEEP segments: {len(preview.keep_intervals)} · "
            f"CUT intervals removed: {len(preview.cut_intervals)}"
        )
        return 0
    except (
        ArithmeticError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        json.JSONDecodeError,
        Pass2Error,
    ) as exc:
        parser.exit(2, f"Unable to build edited preview: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
