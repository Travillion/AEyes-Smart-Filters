from __future__ import annotations

import argparse
import json
from pathlib import Path

from aeyes.analysis.directed_metrics import compare_directed_runs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compare directed-scene model runs against one human-verified frame mapping."
    )
    parser.add_argument(
        "--reference", required=True, type=Path, help="Exported human-reference.json."
    )
    parser.add_argument(
        "--run",
        action="append",
        required=True,
        type=Path,
        help="Run directory; repeat once for each model/batch configuration.",
    )
    parser.add_argument("--output", type=Path, help="Optional JSON report destination.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = compare_directed_runs(args.run, args.reference)
    serialized = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output is not None:
        output = args.output.expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(serialized + "\n", encoding="utf-8")
        print(f"Comparison report: {output}")
    else:
        print(serialized)
    for result in report["results"]:
        metrics = result["metrics"]
        print(
            f"{result['model_id']} batch={result['batch_size']}: "
            f"precision={metrics['precision']} recall={metrics['recall']} "
            f"FPR={metrics['false_positive_rate']} FNR={metrics['false_negative_rate']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
