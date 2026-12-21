from __future__ import annotations

import argparse
import json
from pathlib import Path

from aeyes.analysis.directed_scene import run_directed_scene_assessment
from aeyes.analysis.ollama import DEFAULT_MODEL, DEFAULT_OLLAMA_URL


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Assess a canonical directed-scene image archive with a local Ollama vision model."
    )
    parser.add_argument("--archive-manifest", required=True, type=Path)
    parser.add_argument(
        "--output", required=True, type=Path, help="Run directory under <experiment>/runs/."
    )
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument(
        "--batch-size",
        type=_positive_int,
        required=True,
        help="Number of images per model request (any positive integer).",
    )
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume an existing run, skipping completed batches and retrying unresolved batches.",
    )
    parser.add_argument(
        "--max-consecutive-unresolved",
        type=int,
        default=3,
        help="Stop after this many consecutive batches exhaust their attempts (default: 3).",
    )
    parser.add_argument(
        "--max-total-unresolved",
        type=int,
        default=10,
        help="Stop after this many batches exhaust their attempts in this session (default: 10).",
    )
    parser.add_argument(
        "--project-database", type=Path, help="Opt in to writing a companion .aeyes database.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.timeout <= 0:
        raise SystemExit("--timeout must be positive.")
    if args.max_consecutive_unresolved < 1 or args.max_total_unresolved < 1:
        raise SystemExit("Circuit-breaker limits must be positive.")
    manifest_path = run_directed_scene_assessment(
        args.archive_manifest,
        args.output,
        model=args.model,
        batch_size=args.batch_size,
        ollama_url=args.ollama_url,
        timeout_seconds=args.timeout,
        resume=args.resume,
        max_consecutive_unresolved=args.max_consecutive_unresolved,
        max_total_unresolved=args.max_total_unresolved,
        project_database=args.project_database,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    print(f"Directed assessment: {manifest_path}")
    print(f"Run ID: {manifest['run_id']}")
    print(f"Model: {manifest['analysis']['model_id']}")
    print(f"Sampling: {manifest['analysis']['sampling_rate']}")
    print(f"Batch size: {manifest['analysis']['batch_size']}")
    print(f"Results: {manifest['counts']}")
    print(f"Reliability: {manifest['reliability']}")
    print(f"Status: {manifest['status']}")
    print("Local-only inference; image bytes are sent only to the configured loopback Ollama API.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
