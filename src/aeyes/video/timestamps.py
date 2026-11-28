from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def parse_timestamp(value: str | float | Decimal) -> Decimal:
    """Convert seconds or HH:MM:SS[.fraction] into Decimal seconds."""
    if isinstance(value, bool):
        raise TypeError("Boolean values are not valid timestamps.")

    if isinstance(value, str) and ":" in value:
        parts = value.strip().split(":")
        if len(parts) not in (2, 3):
            raise ValueError(f"Invalid timestamp: {value}")

        try:
            numbers = [Decimal(part) for part in parts]
        except InvalidOperation as exc:
            raise ValueError(f"Invalid timestamp: {value}") from exc

        if any(not number.is_finite() or number < 0 for number in numbers):
            raise ValueError("Timestamp components must be finite and non-negative.")

        if len(parts) == 3:
            hours, minutes, seconds = numbers
            if minutes >= 60 or seconds >= 60:
                raise ValueError(f"Invalid timestamp: {value}")
            result = hours * 3600 + minutes * 60 + seconds
        else:
            minutes, seconds = numbers
            if seconds >= 60:
                raise ValueError(f"Invalid timestamp: {value}")
            result = minutes * 60 + seconds
    else:
        try:
            result = Decimal(str(value).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid timestamp: {value}") from exc

    if not result.is_finite() or result < 0:
        raise ValueError("Timestamp must be finite and non-negative.")

    return result


def format_timestamp(seconds: str | float | Decimal) -> str:
    """Format seconds as HH:MM:SS.mmm."""
    value = parse_timestamp(seconds)
    milliseconds = int((value * 1000).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, millis = divmod(remainder, 1000)

    return f"{hours:02}:{minutes:02}:{whole_seconds:02}.{millis:03}"


def format_ffmpeg_timestamp(seconds: str | float | Decimal) -> str:
    """Format seconds for FFmpeg without unnecessarily rounding precision."""
    value = parse_timestamp(seconds)

    hours = int(value // 3600)
    remainder = value - hours * 3600
    minutes = int(remainder // 60)
    remainder -= minutes * 60

    whole_seconds = int(remainder)
    fraction = remainder - whole_seconds

    result = f"{hours:02}:{minutes:02}:{whole_seconds:02}"

    if fraction:
        fractional_digits = format(fraction, "f").split(".")[1].rstrip("0")
        result += f".{fractional_digits}"

    return result


@dataclass(frozen=True)
class TimeRange:
    """A half-open interval on a movie timeline: start <= time < end."""

    start: Decimal
    end: Decimal

    def __post_init__(self):
        if self.start < 0:
            raise ValueError("Range start cannot be negative.")
        if self.end <= self.start:
            raise ValueError("Range end must be greater than range start.")

    @property
    def duration(self) -> Decimal:
        return self.end - self.start


def centered_window(
    timestamp: str | float | Decimal,
    movie_duration: str | float | Decimal,
    window_seconds: str | float | Decimal = 10,
) -> TimeRange:
    """Build a window centered on a timestamp, clamped to the movie."""
    center = parse_timestamp(timestamp)
    duration = parse_timestamp(movie_duration)
    window = parse_timestamp(window_seconds)

    if window <= 0:
        raise ValueError("Window duration must be positive.")
    if duration <= 0 or center >= duration:
        raise ValueError("Timestamp must be inside the movie.")

    half_window = window / 2
    start = max(Decimal(0), center - half_window)
    end = min(duration, center + half_window)

    return TimeRange(start, end)


def add_context(
    start: str | float | Decimal,
    end: str | float | Decimal,
    movie_duration: str | float | Decimal,
    margin_seconds: str | float | Decimal = 3,
) -> TimeRange:
    """Expand a selected range with context, clamped to the movie."""
    start_value = parse_timestamp(start)
    end_value = parse_timestamp(end)
    duration = parse_timestamp(movie_duration)
    margin = parse_timestamp(margin_seconds)

    if end_value <= start_value:
        raise ValueError("Range end must be greater than range start.")
    if duration <= 0 or end_value > duration:
        raise ValueError("Selected range must fit inside the movie.")

    expanded_start = max(Decimal(0), start_value - margin)
    expanded_end = min(duration, end_value + margin)

    return TimeRange(expanded_start, expanded_end)
