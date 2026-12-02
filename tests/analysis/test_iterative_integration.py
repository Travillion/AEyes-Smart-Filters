from decimal import Decimal
import shutil
import subprocess

import pytest

from aeyes.analysis.frame_provider import PyAVAdditionalFrameProvider
from aeyes.analysis.iterative import AnalysisDecision
from aeyes.analysis.iterative_pipeline import analyze_windows_iteratively
from aeyes.analysis.response import AnalyzerResponseError
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import MediaSamplingError, iter_sampled_frames
from aeyes.video.timestamps import TimeRange


FRAME_RATE_NUMERATOR = 24_000
FRAME_RATE_DENOMINATOR = 1_001


@pytest.fixture(scope="module")
def short_sdr_video(tmp_path_factory):
    """Create a tiny deterministic 23.976-fps SDR clip; no movie file is needed."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is not installed.")

    output = tmp_path_factory.mktemp("iterative-integration") / "short_sdr_23976.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24000/1001:duration=6",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-g",
            "24",
            "-threads",
            "1",
            "-y",
            str(output),
        ],
        check=True,
        capture_output=True,
    )
    return output


def make_window(video_path, end="6"):
    time_range = TimeRange(Decimal("0"), Decimal(end))
    frames = tuple(
        iter_sampled_frames(
            video_path,
            TimeRange(Decimal("0"), Decimal("6")),
            sample_rate=2,
            decoder="software",
        )
    )
    assert len(frames) == 12
    return AnalysisWindow(index=0, time_range=time_range, frames=frames)


class RequestThenCompleteAnalyzer:
    def __init__(self, requested_timestamp):
        self.requested_timestamp = requested_timestamp
        self.calls = []

    def analyze(self, window, context):
        self.calls.append(
            {
                "timestamps": tuple(frame.timestamp for frame in window.frames),
                "context": context,
            }
        )
        if len(self.calls) == 1:
            return {
                "decision": "request_more",
                "requests": [
                    {
                        "timestamp": float(self.requested_timestamp),
                        "reason": "Inspect the suspected brief event more closely.",
                    }
                ],
            }

        evidence_frame = next(
            frame
            for frame in window.frames
            if frame.timestamp > self.requested_timestamp
            and frame.timestamp < Decimal("1.5")
        )
        return {
            "decision": "complete",
            "findings": [
                {
                    "category": "gore",
                    "confidence": 0.9,
                    "description": "Synthetic integration-test finding.",
                    "frame_indices": [evidence_frame.index],
                }
            ],
        }


class DuplicateRequestThenCompleteAnalyzer:
    def __init__(self, timestamp):
        self.timestamp = timestamp
        self.calls = 0

    def analyze(self, window, context):
        self.calls += 1
        if self.calls == 1:
            return {
                "decision": "request_more",
                "requests": [{
                    "timestamp": self.timestamp,
                    "reason": "Check the requested timestamp.",
                }],
            }
        return {"decision": "complete", "findings": []}


def test_real_video_iterative_pipeline_extracts_and_resubmits_additional_evidence(
    short_sdr_video,
):
    window = make_window(short_sdr_video)
    analyzer = RequestThenCompleteAnalyzer(Decimal("1.27"))
    provider = PyAVAdditionalFrameProvider(short_sdr_video)

    result = analyze_windows_iteratively([window], analyzer, provider)

    assert [len(call["timestamps"]) for call in analyzer.calls] == [12, 13]
    assert analyzer.calls[0]["context"].remaining_image_budget == 4
    assert analyzer.calls[0]["context"].request_round == 0
    assert analyzer.calls[1]["context"].remaining_image_budget == 3
    assert analyzer.calls[1]["context"].request_round == 1

    initial_timestamps = set(analyzer.calls[0]["timestamps"])
    final_timestamps = analyzer.calls[1]["timestamps"]
    added_timestamps = set(final_timestamps) - initial_timestamps
    assert len(added_timestamps) == 1
    added_timestamp = added_timestamps.pop()
    assert added_timestamp >= Decimal("1.27")
    assert added_timestamp < Decimal("1.5")

    # 1.27s falls between frames 30 and 31 at 24000/1001 fps.
    # The sampler must select frame 31, not round to a nominal 24-fps time.
    expected_timestamp = (
        Decimal(31 * FRAME_RATE_DENOMINATOR) / Decimal(FRAME_RATE_NUMERATOR)
    )
    assert added_timestamp == expected_timestamp

    assert result.windows[0].response.decision is AnalysisDecision.COMPLETE
    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.category.value == "gore"
    assert len(finding.evidence_frames) == 1
    assert finding.evidence_frames[0].timestamp == added_timestamp
    assert final_timestamps[finding.evidence_frames[0].sample_index] == added_timestamp


def test_real_video_provider_reports_timestamp_beyond_video_duration(short_sdr_video):
    # The analysis window extends beyond the six-second media file. The model's
    # request is valid for the window, but the decoder cannot satisfy it.
    window = make_window(short_sdr_video, end="8")

    with pytest.raises(MediaSamplingError, match="Video ended before a frame could be extracted"):
        analyze_windows_iteratively(
            [window],
            DuplicateRequestThenCompleteAnalyzer(Decimal("7.0")),
            PyAVAdditionalFrameProvider(short_sdr_video),
        )


def test_real_video_provider_duplicate_decoded_frame_retries_successfully(short_sdr_video):
    # 1.49s resolves to the same 23.976-fps frame selected by the initial
    # 1.5s sampling target (frame 36 at 1.5015s). The pipeline should retry
    # at a nearby timestamp and submit genuinely new evidence.
    window = make_window(short_sdr_video)
    analyzer = DuplicateRequestThenCompleteAnalyzer(Decimal("1.49"))
    result = analyze_windows_iteratively(
        [window],
        analyzer,
        PyAVAdditionalFrameProvider(short_sdr_video),
    )

    assert analyzer.calls == 2
    assert result.windows[0].response.decision is AnalysisDecision.COMPLETE
    assert result.candidates == ()


def test_initial_sample_timestamps_preserve_23976_frame_cadence(short_sdr_video):
    frames = tuple(
        iter_sampled_frames(
            short_sdr_video,
            TimeRange(Decimal("0"), Decimal("6")),
            sample_rate=2,
            decoder="software",
        )
    )

    assert len(frames) == 12
    for frame in frames:
        expected_timestamp = (
            Decimal(frame.pts * frame.time_base.numerator)
            / Decimal(frame.time_base.denominator)
        )
        assert frame.timestamp == expected_timestamp

    assert all(
        earlier.timestamp < later.timestamp
        for earlier, later in zip(frames, frames[1:])
    )
