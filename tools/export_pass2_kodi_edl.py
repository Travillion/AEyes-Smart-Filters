from __future__ import annotations

import argparse
import json
from pathlib import Path

from aeyes.analysis.pass2_kodi_edl import write_kodi_edl


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Export a minimal Kodi EDL beside the source movie from a completed Pass 2 run."
        )
    )
    parser.add_argument("--run-directory", required=True, type=Path)
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help=(
            "Replace an existing same-basename EDL. Without this flag, "
            "existing files are protected."
        ),
    )
    args = parser.parse_args()
    try:
        run_directory = args.run_directory.expanduser().resolve()
        manifest_path = run_directory / "pass2-manifest.json"
        summary_path = run_directory / "run-summary.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or not isinstance(summary, dict):
            raise ValueError("Pass 2 manifest and summary must be JSON objects.")
        if manifest.get("run_id") != summary.get("run_id"):
            raise ValueError("Pass 2 manifest and summary run identities do not match.")
        records = manifest.get("blocks")
        if not isinstance(records, dict) or not records:
            raise ValueError("Pass 2 manifest has no CUT block records.")
        intervals = []
        source_path = None
        movie_identity = None
        for block_id, record in records.items():
            if not isinstance(record, dict) or record.get("status") != "completed":
                raise ValueError(f"{block_id} is not completed; cannot export a complete EDL.")
            artifact_value = record.get("artifact")
            if not isinstance(artifact_value, str):
                raise ValueError(f"{block_id} has no artifact path.")
            artifact_path = (run_directory / artifact_value).resolve()
            artifact_path.relative_to(run_directory)
            artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
            if not isinstance(artifact, dict) or artifact.get("block_id") != block_id:
                raise ValueError(f"Block artifact identity mismatch: {block_id}")
            interval = artifact.get("final_cut_interval")
            if not isinstance(interval, dict):
                raise ValueError(f"{block_id} has no finalized CUT interval.")
            intervals.append(
                (interval["start_seconds"], interval["end_seconds_exclusive"])
            )
            candidate_movie = artifact.get("input", {}).get("movie", {})
            candidate_source = candidate_movie.get("source_path")
            if not isinstance(candidate_source, str) or not candidate_source:
                raise ValueError(f"{block_id} does not identify the source movie.")
            if source_path is None:
                source_path, movie_identity = candidate_source, candidate_movie
            elif (
                Path(candidate_source).resolve() != Path(source_path).resolve()
                or candidate_movie != movie_identity
            ):
                raise ValueError("Block artifacts refer to different source movie identities.")
        source = Path(source_path).expanduser().resolve()
        stat = source.stat()
        if (
            stat.st_size != movie_identity.get("file_size_bytes")
            or stat.st_mtime_ns != movie_identity.get("modified_time_ns")
        ):
            raise ValueError("Source movie size or modification time changed since Pass 2.")
        output = write_kodi_edl(source, intervals, overwrite=args.overwrite)
        print(f"Kodi EDL: {output}")
        print(f"CUT intervals: {len(intervals)}")
        print("Action: 0 (Cut)")
        print("Format: HH:MM:SS.sss")
        return 0
    except (ArithmeticError, OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"Unable to export Kodi EDL: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
