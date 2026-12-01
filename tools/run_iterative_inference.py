from __future__ import annotations

import argparse
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sys
from typing import Any

from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from aeyes.analysis.frame_provider import PyAVAdditionalFrameProvider  # noqa: E402
from aeyes.analysis.iterative import AnalysisDecision  # noqa: E402
from aeyes.analysis.iterative_pipeline import (  # noqa: E402
    IterativePipelineResult,
    analyze_windows_iteratively,
)
from aeyes.analysis.iterative_protocol import IterativeAnalysisContext  # noqa: E402
from aeyes.analysis.ollama_iterative import LocalOllamaIterativeAnalyzer  # noqa: E402
from aeyes.analysis.windows import AnalysisWindow  # noqa: E402
from aeyes.video.sampler import SampledFrame, iter_sampled_frames  # noqa: E402
from aeyes.video.timestamps import TimeRange  # noqa: E402


DEFAULT_MODEL = "gemma4:12b"
CONTACT_SHEET_THUMBNAIL_WIDTH = 480
CONTACT_SHEET_THUMBNAIL_HEIGHT = 270
CONTACT_SHEET_LABEL_HEIGHT = 42


def decimal_argument(value: str) -> Decimal:
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("Must be a valid number of seconds.") from exc
    if not result.is_finite():
        raise argparse.ArgumentTypeError("Must be a finite number.")
    return result


def save_evidence_contact_sheet(
    window: AnalysisWindow,
    destination: Path,
) -> Path:
    """Save a labeled sheet of the exact frames supplied in this model round."""
    frames = window.frames
    if not frames:
        raise ValueError("Cannot create an evidence contact sheet without frames.")

    columns = 3 if len(frames) <= 12 else 4
    rows = (len(frames) + columns - 1) // columns
    cell_height = CONTACT_SHEET_THUMBNAIL_HEIGHT + CONTACT_SHEET_LABEL_HEIGHT
    sheet = Image.new(
        "RGB",
        (columns * CONTACT_SHEET_THUMBNAIL_WIDTH, rows * cell_height),
        color=(24, 24, 24),
    )
    draw = ImageDraw.Draw(sheet)

    for position, frame in enumerate(frames):
        column = position % columns
        row = position // columns
        left = column * CONTACT_SHEET_THUMBNAIL_WIDTH
        top = row * cell_height
        thumbnail = Image.fromarray(frame.image)
        thumbnail.thumbnail(
            (CONTACT_SHEET_THUMBNAIL_WIDTH, CONTACT_SHEET_THUMBNAIL_HEIGHT),
            Image.Resampling.LANCZOS,
        )
        image_left = left + (CONTACT_SHEET_THUMBNAIL_WIDTH - thumbnail.width) // 2
        image_top = top + (CONTACT_SHEET_THUMBNAIL_HEIGHT - thumbnail.height) // 2
        sheet.paste(thumbnail, (image_left, image_top))

        label = (
            f"#{frame.index:02d}  {frame.timestamp}s  "
            f"{frame.width}x{frame.height}"
        )
        draw.text(
            (left + 8, top + CONTACT_SHEET_THUMBNAIL_HEIGHT + 8),
            label,
            fill=(255, 255, 255),
        )

    destination.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(destination, format="PNG")
    return destination


class ConsoleTrace:
    """Collect a readable console trace and an optional JSON report."""

    def __init__(self, evidence_dir: Path | None = None) -> None:
        self.rounds: list[dict[str, Any]] = []
        self.extractions: list[dict[str, Any]] = []
        self.evidence_sheets: list[str] = []
        self.evidence_dir = evidence_dir

    def record_evidence(
        self,
        window: AnalysisWindow,
        context: IterativeAnalysisContext,
    ) -> None:
        """Save exactly the frames about to be submitted to the model."""
        if self.evidence_dir is None:
            return
        destination = self.evidence_dir / f"model-round-{context.request_round + 1:02d}.png"
        saved = save_evidence_contact_sheet(window, destination)
        self.evidence_sheets.append(str(saved))
        print(f"  EVIDENCE SHEET: {saved}")

    def record_round(
        self,
        window: AnalysisWindow,
        context: IterativeAnalysisContext,
        payload: Any,
        raw_response: str,
    ) -> None:
        decision = payload.get("decision") if isinstance(payload, dict) else None
        record: dict[str, Any] = {
            "model_round": context.request_round + 1,
            "request_round": context.request_round,
            "window": [str(window.start), str(window.end)],
            "primary_region_end": str(context.primary_region_end),
            "has_successor": context.has_successor,
            "input_frame_count": len(window.frames),
            "input_frame_timestamps": [str(frame.timestamp) for frame in window.frames],
            "remaining_image_budget": context.remaining_image_budget,
            "decision": decision,
            "raw_response": raw_response,
            "frame_assessments": payload.get("frame_assessments", []) if isinstance(payload, dict) else [],
            "requests": [],
        }

        print()
        print("=" * 76)
        print(f"MODEL ROUND {context.request_round + 1}")
        print(f"Decision: {decision or 'UNREADABLE RESPONSE'}")
        assessments = payload.get("frame_assessments", []) if isinstance(payload, dict) else []
        if isinstance(assessments, list):
            print(f"Frame-by-frame assessment: {len(assessments)} entr(y/ies)")
            if len(assessments) != len(window.frames):
                print(
                    f"  WARNING: expected exactly {len(window.frames)} assessments "
                    f"for supplied images; received {len(assessments)}."
                )
            for item in assessments:
                if not isinstance(item, dict):
                    print("  FRAME ASSESSMENT: malformed entry")
                    continue
                frame_index = item.get("frame_index")
                timestamp = (
                    f" @ {window.frames[frame_index].timestamp}s"
                    if isinstance(frame_index, int)
                    and not isinstance(frame_index, bool)
                    and 0 <= frame_index < len(window.frames)
                    else ""
                )
                print(
                    f"  Frame {frame_index if frame_index is not None else '?'}"
                    f"{timestamp}: {item.get('assessment', 'UNSPECIFIED')} "
                    f"[{item.get('category') or 'no category'}] — "
                    f"{item.get('reason', '')}"
                )
        else:
            print("Frame-by-frame assessment: MISSING OR MALFORMED")
        print(
            f"Evidence supplied: {len(window.frames)} images | "
            f"additional-image budget remaining: {context.remaining_image_budget} | "
            f"request rounds used: {context.request_round}/2"
        )
        print(
            f"Window: [{window.start}, {window.end}) seconds | "
            f"primary region ends: {context.primary_region_end} | "
            f"successor: {'yes' if context.has_successor else 'no'}"
        )

        if decision == AnalysisDecision.REQUEST_MORE.value:
            requests = payload.get("requests", [])
            for index, request in enumerate(requests, start=1):
                if not isinstance(request, dict):
                    print(f"  Additional request {index}: malformed request object.")
                    continue
                if "timestamp" in request:
                    target = f"timestamp {request['timestamp']}s (one frame)"
                    frame_count = 1
                else:
                    target = (
                        f"range [{request.get('start')}, {request.get('end')})s "
                        f"({request.get('frame_count')} frames)"
                    )
                    frame_count = request.get("frame_count")
                entry = {
                    "target": target,
                    "frame_count": frame_count,
                    "reason": request.get("reason", ""),
                }
                record["requests"].append(entry)
                print(f"  Additional request {index}: {target}")
                print(f"    WHY: {entry['reason']}")
        elif decision == AnalysisDecision.COMPLETE.value:
            findings = payload.get("findings", [])
            print(f"  Completed assessment: {len(findings)} confirmed finding(s).")
        elif decision == AnalysisDecision.UNCERTAIN.value:
            candidates = payload.get("candidates", [])
            print(f"  Human-review outcome: {len(candidates)} uncertain candidate(s).")
        elif decision == AnalysisDecision.DEFER.value:
            observations = payload.get("observations", [])
            print(f"  Handoff outcome: {len(observations)} deferred observation(s).")

        if decision != AnalysisDecision.REQUEST_MORE.value:
            print("  No additional frame requests were returned in this round.")

        self.rounds.append(record)

    def record_extraction(
        self,
        request: Any,
        frames: tuple[SampledFrame, ...],
    ) -> None:
        entry = {
            "request_reason": request.reason,
            "requested_timestamp": (
                str(request.timestamp) if request.timestamp is not None else None
            ),
            "requested_range": (
                [str(request.time_range.start), str(request.time_range.end)]
                if request.time_range is not None
                else None
            ),
            "requested_frame_count": request.frame_count,
            "frames": [
                {
                    "requested_timestamp": str(frame.requested_timestamp),
                    "actual_timestamp": str(frame.timestamp),
                    "timestamp_error": str(frame.timestamp_error),
                    "width": frame.width,
                    "height": frame.height,
                }
                for frame in frames
            ],
        }
        self.extractions.append(entry)
        print(f"  EXTRACTED: {len(frames)} additional frame(s)")
        for frame in frames:
            print(
                f"    requested {frame.requested_timestamp}s -> "
                f"decoded {frame.timestamp}s "
                f"(offset {frame.timestamp_error:+}s)"
            )

    def failure_report(
        self,
        media: Path,
        model: str,
        window: AnalysisWindow,
        sample_rate: int,
        error: Exception,
    ) -> dict[str, Any]:
        """Preserve raw model responses and evidence when analysis aborts."""
        return {
            "media": str(media),
            "model": model,
            "sample_rate_fps": sample_rate,
            "window": [str(window.start), str(window.end)],
            "status": "error",
            "error": f"{type(error).__name__}: {error}",
            "rounds": self.rounds,
            "extractions": self.extractions,
            "evidence_contact_sheets": self.evidence_sheets,
        }

    def report(
        self,
        media: Path,
        model: str,
        window: AnalysisWindow,
        sample_rate: int,
        result: IterativePipelineResult,
    ) -> dict[str, Any]:
        final = result.windows[0].response
        return {
            "media": str(media),
            "model": model,
            "sample_rate_fps": sample_rate,
            "window": [str(window.start), str(window.end)],
            "rounds": self.rounds,
            "extractions": self.extractions,
            "evidence_contact_sheets": self.evidence_sheets,
            "final": {
                "decision": final.decision.value,
                "findings": [
                    {
                        "category": finding.category.value,
                        "subcategory": (
                            finding.subcategory.value if finding.subcategory else None
                        ),
                        "confidence": str(finding.confidence),
                        "description": finding.description,
                        "frame_indices": [frame.sample_index for frame in finding.evidence_frames],
                        "evidence_frames": [
                            {"sample_index": frame.sample_index, "timestamp": str(frame.timestamp)}
                            for frame in finding.evidence_frames
                        ],
                    }
                    for finding in final.findings
                ],
                "uncertain_candidates": [
                    {
                        "category": candidate.category.value,
                        "subcategory": (
                            candidate.subcategory.value if candidate.subcategory else None
                        ),
                        "reason": candidate.reason,
                        "frame_indices": [frame.sample_index for frame in candidate.evidence_frames],
                        "evidence_frames": [
                            {"sample_index": frame.sample_index, "timestamp": str(frame.timestamp)}
                            for frame in candidate.evidence_frames
                        ],
                    }
                    for candidate in final.candidates
                ],
                "deferred_observations": [
                    {
                        "reason": observation.reason,
                        "frame_indices": [frame.sample_index for frame in observation.evidence_frames],
                        "evidence_frames": [
                            {"sample_index": frame.sample_index, "timestamp": str(frame.timestamp)}
                            for frame in observation.evidence_frames
                        ],
                    }
                    for observation in final.observations
                ],
            },
        }


class TracingAnalyzer:
    def __init__(self, analyzer: LocalOllamaIterativeAnalyzer, trace: ConsoleTrace) -> None:
        self.analyzer = analyzer
        self.trace = trace

    def analyze(self, window: AnalysisWindow, context: IterativeAnalysisContext) -> str:
        self.trace.record_evidence(window, context)
        raw = self.analyzer.analyze(window, context)
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = None
            print("\nMODEL RESPONSE: invalid JSON; the pipeline will report validation details.")
        self.trace.record_round(window, context, payload, raw)
        return raw


class TracingFrameProvider:
    def __init__(self, provider: PyAVAdditionalFrameProvider, trace: ConsoleTrace) -> None:
        self.provider = provider
        self.trace = trace

    def extract(self, window: AnalysisWindow, request: Any) -> tuple[SampledFrame, ...]:
        print(f"\nEXTRACTING REQUEST: {request.reason}")
        frames = tuple(self.provider.extract(window, request))
        self.trace.record_extraction(request, frames)
        return frames


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run one real-media AEyes v2 iterative analysis window with a local "
            "Ollama vision model and a visible request/extraction trace."
        )
    )
    parser.add_argument("--media", required=True, type=Path, help="Local movie file.")
    parser.add_argument(
        "--start",
        required=True,
        type=decimal_argument,
        help="Start time in seconds on the movie timeline.",
    )
    parser.add_argument(
        "--duration",
        type=decimal_argument,
        default=Decimal("15"),
        help="Window duration in seconds (default: 15).",
    )
    parser.add_argument(
        "--sample-rate",
        type=int,
        choices=(2, 4, 6, 12),
        default=6,
        help="Initial software-decoder sampling rate (default: 6 fps).",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Ollama model (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument(
        "--timeout",
        type=float,
        default=900,
        help="Per-request timeout in seconds.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="Optional path for a JSON trace report.",
    )
    parser.add_argument(
        "--evidence-dir",
        type=Path,
        help=(
            "Optional directory for labeled PNG contact sheets of the exact "
            "images supplied in each model round."
        ),
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    media = args.media.expanduser().resolve()
    if not media.is_file():
        raise SystemExit(f"Media file not found: {media}")
    if args.start < 0:
        raise SystemExit("--start must be non-negative.")
    if args.duration <= 0 or args.duration > Decimal("15"):
        raise SystemExit("--duration must be greater than zero and no more than 15 seconds.")

    end = args.start + args.duration
    time_range = TimeRange(args.start, end)

    print("AEyes Smart Filters — real-model iterative inference test")
    print(f"Media: {media}")
    print(f"Model: {args.model}")
    print(f"Window: [{args.start}, {end}) seconds")
    print(f"Initial sampling: {args.sample_rate} fps, software decoder")
    print("Additional evidence: PyAV software decoder")
    print("This is a local-only test; no media is uploaded.")

    frames = tuple(
        iter_sampled_frames(
            media,
            time_range,
            sample_rate=args.sample_rate,
            decoder="software",
        )
    )
    if not frames:
        raise SystemExit("No frames were decoded in the requested window.")

    window = AnalysisWindow(index=0, time_range=time_range, frames=frames)
    print(
        f"Decoded {len(frames)} initial candidate frames; "
        "the iterative pipeline will select up to 12."
    )

    analyzer = LocalOllamaIterativeAnalyzer(
        base_url=args.ollama_url,
        model=args.model,
        timeout_seconds=args.timeout,
    )
    analyzer.check_available()
    provider = PyAVAdditionalFrameProvider(media)
    evidence_dir = args.evidence_dir.expanduser().resolve() if args.evidence_dir else None
    trace = ConsoleTrace(evidence_dir=evidence_dir)

    try:
        result = analyze_windows_iteratively(
            [window],
            TracingAnalyzer(analyzer, trace),
            TracingFrameProvider(provider, trace),
        )
    except Exception as exc:
        if args.report:
            report_path = args.report.expanduser().resolve()
            report_path.parent.mkdir(parents=True, exist_ok=True)
            failure_report = trace.failure_report(
                media, args.model, window, args.sample_rate, exc
            )
            report_path.write_text(
                json.dumps(failure_report, indent=2), encoding="utf-8"
            )
            print(f"\nFailure trace report written to: {report_path}")
        raise

    final = result.windows[0].response
    print()
    print("=" * 76)
    print("FINAL RESULT")
    print(f"Decision: {final.decision.value}")
    print(f"Model rounds: {len(trace.rounds)}")
    requested_frames = sum(
        request["frame_count"]
        for model_round in trace.rounds
        for request in model_round["requests"]
    )
    extracted_frames = sum(len(item["frames"]) for item in trace.extractions)
    print(f"Additional frames requested: {requested_frames}")
    print(f"Additional frames extracted: {extracted_frames}")
    print(f"Confirmed findings: {len(final.findings)}")
    print(f"Uncertain candidates for review: {len(final.candidates)}")
    print(f"Deferred observations: {len(final.observations)}")

    for finding in final.findings:
        label = finding.category.value
        if finding.subcategory:
            label += f"/{finding.subcategory.value}"
        frame_list = ", ".join(f"#{frame.sample_index} @ {frame.timestamp}s" for frame in finding.evidence_frames)
        print(f"  FINDING {label}: confidence {finding.confidence}; evidence {frame_list}")
        print(f"    {finding.description}")

    for candidate in final.candidates:
        frame_list = ", ".join(f"#{frame.sample_index} @ {frame.timestamp}s" for frame in candidate.evidence_frames)
        print(f"  REVIEW {candidate.category.value}: evidence {frame_list}")
        print(f"    WHY UNCERTAIN: {candidate.reason}")

    for observation in final.observations:
        frame_list = ", ".join(f"#{frame.sample_index} @ {frame.timestamp}s" for frame in observation.evidence_frames)
        print(f"  DEFERRED: evidence {frame_list}")
        print(f"    WHY DEFERRED: {observation.reason}")

    if args.report:
        report = trace.report(media, args.model, window, args.sample_rate, result)
        report_path = args.report.expanduser().resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\nJSON trace report written to: {report_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
