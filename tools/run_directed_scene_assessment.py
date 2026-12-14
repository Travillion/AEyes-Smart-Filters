from __future__ import annotations

import argparse
import json
from pathlib import Path

from aeyes.analysis.directed_scene import run_directed_scene_assessment
from aeyes.analysis.ollama import DEFAULT_MODEL, DEFAULT_OLLAMA_URL


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Assess a canonical directed-scene image archive with a local Ollama vision model."
    )
    parser.add_argument("--archive-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path, help="Run directory under <experiment>/runs/.")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--batch-size", type=int, required=True, choices=(4, 8, 12, 16))
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--timeout", type=float, default=900)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.timeout <= 0:
        raise SystemExit("--timeout must be positive.")
    manifest_path = run_directed_scene_assessment(
        args.archive_manifest,
        args.output,
        model=args.model,
        batch_size=args.batch_size,
        ollama_url=args.ollama_url,
        timeout_seconds=args.timeout,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    print(f"Directed assessment: {manifest_path}")
    print(f"Run ID: {manifest['run_id']}")
    print(f"Model: {manifest['analysis']['model_id']}")
    print(f"Sampling: {manifest['analysis']['sampling_rate']}")
    print(f"Batch size: {manifest['analysis']['batch_size']}")
    print(f"Results: {manifest['counts']}")
    print("Local-only inference; image bytes are sent only to the configured loopback Ollama API.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
