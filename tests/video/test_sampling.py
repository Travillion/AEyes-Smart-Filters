from decimal import Decimal
from fractions import Fraction

import pytest

from aeyes.video.sampling import (
    ExplicitTimestampPolicy,
    SamplingSchedule,
    UniformFpsPolicy,
)
from aeyes.video.timestamps import TimeRange


@pytest.mark.parametrize("sample_rate", (2, 4, 6, 12))
def test_uniform_fps_policy_preserves_range_anchored_schedule(sample_rate):
    time_range = TimeRange(Decimal("166.007"), Decimal("181.007"))

    schedule = UniformFpsPolicy(sample_rate).build_schedule(time_range)

    assert schedule.strategy == "uniform_fps"
    assert len(schedule.targets) == 15 * sample_rate
    assert schedule.targets[0] == Fraction(166007, 1000)
    assert schedule.targets[1] == Fraction(166007, 1000) + Fraction(1, sample_rate)
    assert schedule.targets[-1] < Fraction(time_range.end)
    assert schedule.requested_timestamps[0] == Decimal("166.007")


def test_uniform_fps_policy_keeps_exact_fractional_targets_without_drift():
    schedule = UniformFpsPolicy(6).build_schedule(
        TimeRange(Decimal("166.007"), Decimal("181.007"))
    )

    assert schedule.targets[45] == Fraction(173507, 1000)


def test_uniform_fps_policy_rejects_unsupported_rates():
    with pytest.raises(ValueError, match="Unsupported sample rate"):
        UniformFpsPolicy(3)

    with pytest.raises(ValueError, match="Unsupported sample rate"):
        UniformFpsPolicy(True)


def test_explicit_timestamp_policy_accepts_irregular_timestamps():
    time_range = TimeRange(Decimal("10"), Decimal("20"))
    policy = ExplicitTimestampPolicy((Decimal("10.1"), Decimal("11.75"), Decimal("18.003")))

    schedule = policy.build_schedule(time_range)

    assert schedule.strategy == "explicit_timestamps"
    assert schedule.requested_timestamps == (
        Decimal("10.1"), Decimal("11.75"), Decimal("18.003")
    )


@pytest.mark.parametrize(
    "timestamps",
    (
        (Decimal("11"), Decimal("11")),
        (Decimal("12"), Decimal("11")),
        (Decimal("9"),),
        (Decimal("20"),),
        (Decimal("NaN"),),
        (11,),
    ),
)
def test_explicit_timestamp_policy_rejects_invalid_requests(timestamps):
    policy = ExplicitTimestampPolicy(timestamps)

    with pytest.raises(ValueError):
        policy.build_schedule(TimeRange(Decimal("10"), Decimal("20")))


def test_sampling_schedule_rejects_empty_or_non_monotonic_targets():
    time_range = TimeRange(Decimal("0"), Decimal("5"))

    with pytest.raises(ValueError, match="at least one"):
        SamplingSchedule(time_range, (), "test")

    with pytest.raises(ValueError, match="strictly increasing"):
        SamplingSchedule(
            time_range,
            (Fraction(1), Fraction(1)),
            "test",
        )
