from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from aeyes.analysis.cutsheet import write_window_cutsheet
from aeyes.analysis.iterative_pipeline import WindowAnalysisResult
from aeyes.video.sampler import SampledFrame


def _frame(index: int, timestamp: str) -> SampledFrame:
    return SampledFrame(
        index=index,
        requested_timestamp=Decimal(timestamp),
        timestamp=Decimal(timestamp),
        pts=index * 100,
        time_base=Fraction(1, 2400),
        width=4,
        height=3,
        image=np.zeros((3, 4, 3), dtype=np.uint8),
    )


def _interaction(round_number, frames, assessments):
    return SimpleNamespace(
        window=SimpleNamespace(frames=tuple(frames)),
        context=SimpleNamespace(request_round=round_number),
        payload={"frame_assessments": assessments},
    )


def _assessments(statuses):
    return [
        {
            "frame_index": index,
            "assessment": status,
            "category": "nudity" if status in {"suspicious", "qualifying"} else None,
            "reason": f"Assessment {index}",
        }
        for index, status in enumerate(statuses)
    ]


def test_cutsheet_saves_only_flagged_baseline_frames_and_new_followups(tmp_path):
    baseline = [_frame(0, "1.0"), _frame(1, "2.0"), _frame(2, "3.0")]
    followup = _frame(3, "2.5")
    interactions = [
        _interaction(0, baseline, _assessments(["clear", "suspicious", "qualifying"])),
        _interaction(
            1,
            [*baseline, followup],
            _assessments(["clear", "clear", "clear", "clear"]),
        ),
    ]

    write_window_cutsheet(
        tmp_path,
        interactions,
        WindowAnalysisResult(window_index=0, response=None),
    )

    manifest = __import__("json").loads(
        (tmp_path / "cutsheet" / "manifest.json").read_text(encoding="utf-8")
    )
    frames = manifest["frames"]
    assert [item["timestamp_seconds"] for item in frames] == ["2.0", "3.0", "2.5"]
    assert [item["sample_reasons"] for item in frames] == [
        ["suspicious"], ["qualifying"], ["follow_up"]
    ]
    assert len(list((tmp_path / "cutsheet" / "frames").glob("*.png"))) == 3
    assert (tmp_path / "cutsheet" / "index.html").is_file()


def test_cutsheet_uses_fraction_for_time_base_and_rejects_non_rgb_arrays(tmp_path):
    bad = _frame(0, "1.0")
    object.__setattr__(bad, "image", np.zeros((3, 4), dtype=np.uint8))
    interactions = [_interaction(0, [bad], _assessments(["suspicious"]))]

    import pytest
    with pytest.raises(ValueError, match="uint8 RGB"):
        write_window_cutsheet(
            tmp_path,
            interactions,
            WindowAnalysisResult(window_index=0, response=None),
        )
