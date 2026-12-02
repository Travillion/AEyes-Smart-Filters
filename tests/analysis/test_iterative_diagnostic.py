from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import numpy as np
from PIL import Image

from aeyes.analysis.iterative_protocol import IterativeAnalysisContext
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame
from aeyes.video.timestamps import TimeRange
from tools.run_iterative_inference import ConsoleTrace, save_evidence_contact_sheet


def make_window(frame_count: int = 12) -> AnalysisWindow:
    frames = tuple(
        SampledFrame(
            index=index,
            requested_timestamp=Decimal(index) / 2,
            timestamp=Decimal(index) / 2,
            pts=index,
            time_base=Fraction(1, 24),
            width=8,
            height=6,
            image=np.full((6, 8, 3), index * 10, dtype=np.uint8),
        )
        for index in range(frame_count)
    )
    return AnalysisWindow(0, TimeRange(Decimal(0), Decimal(15)), frames)


def test_contact_sheet_contains_exact_model_evidence_frames(tmp_path):
    window = make_window()
    destination = tmp_path / "evidence" / "round-01.png"

    saved = save_evidence_contact_sheet(window, destination)

    assert saved == destination
    assert saved.is_file()
    with Image.open(saved) as sheet:
        assert sheet.size == (3 * 480, 4 * (270 + 42))
        assert sheet.format == "PNG"


def test_trace_saves_a_separate_sheet_for_each_model_round(tmp_path):
    trace = ConsoleTrace(evidence_dir=tmp_path)
    window = make_window()
    context = IterativeAnalysisContext(
        primary_region_end=Decimal(12),
        has_successor=True,
        remaining_image_budget=4,
        request_round=0,
    )

    trace.record_evidence(window, context)

    assert trace.evidence_sheets == [
        str(tmp_path / "model-round-01.png")
    ]
    assert (tmp_path / "model-round-01.png").is_file()


def test_contact_sheet_rejects_empty_evidence(tmp_path):
    window = AnalysisWindow(0, TimeRange(Decimal(0), Decimal(15)), ())

    try:
        save_evidence_contact_sheet(window, tmp_path / "empty.png")
    except ValueError as exc:
        assert "without frames" in str(exc)
    else:
        raise AssertionError("Expected an empty evidence set to be rejected.")


def test_trace_retains_exact_raw_model_response(tmp_path):
    trace = ConsoleTrace(evidence_dir=tmp_path)
    window = make_window(2)
    context = IterativeAnalysisContext(
        primary_region_end=Decimal(12),
        has_successor=True,
        remaining_image_budget=4,
        request_round=0,
    )
    raw = '{ "decision" : "complete", "findings" : [] }'
    trace.record_round(window, context, {"decision": "complete", "findings": []}, raw)
    assert trace.rounds[0]["raw_response"] == raw
