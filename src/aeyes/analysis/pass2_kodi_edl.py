from __future__ import annotations

import os
import tempfile
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

from aeyes.analysis.pass2_models import Pass2Error


def _decimal(value: Decimal | int | float | str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise Pass2Error("Kodi EDL timestamps must be decimal numbers.") from None
    if not result.is_finite() or result < 0:
        raise Pass2Error("Kodi EDL timestamps must be finite and non-negative.")
    return result


def merge_cut_intervals(
    intervals: Iterable[tuple[Decimal | int | float | str, Decimal | int | float | str]],
) -> tuple[tuple[Decimal, Decimal], ...]:
    """Validate, sort, and merge overlapping or adjacent half-open CUT intervals."""
    normalized: list[tuple[Decimal, Decimal]] = []
    for start_value, end_value in intervals:
        start, end = _decimal(start_value), _decimal(end_value)
        if start >= end:
            raise Pass2Error("Kodi EDL CUT intervals must have start before end.")
        normalized.append((start, end))
    if not normalized:
        raise Pass2Error("Cannot create a Kodi EDL without finalized CUT intervals.")

    normalized.sort()
    merged: list[tuple[Decimal, Decimal]] = []
    for start, end in normalized:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _millisecond_timestamp(value: Decimal | int | float | str) -> Decimal:
    milliseconds = int(
        (_decimal(value) * 1000).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )
    return Decimal(milliseconds) / 1000


def format_kodi_timestamp(value: Decimal | int | float | str) -> str:
    """Format a non-negative source timestamp as Kodi HH:MM:SS.sss."""
    milliseconds = int(_millisecond_timestamp(value) * 1000)
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def render_kodi_edl(
    intervals: Iterable[tuple[Decimal | int | float | str, Decimal | int | float | str]],
) -> str:
    """Render minimal Kodi MPlayer EDL: timestamps and action 0 only.

    AEyes intervals are half-open [start, end); their boundaries are rounded
    to Kodi's millisecond precision before merging and rendering. Endpoint
    behavior for decimal-time entries should be verified in Kodi.
    """
    quantized = (
        (_millisecond_timestamp(start), _millisecond_timestamp(end))
        for start, end in intervals
    )
    merged = merge_cut_intervals(quantized)
    lines = [
        f"{format_kodi_timestamp(start)} {format_kodi_timestamp(end)} 0"
        for start, end in merged
    ]
    return "\n".join(lines) + "\n"


def write_kodi_edl(
    source_movie_path: str | Path,
    intervals: Iterable[tuple[Decimal | int | float | str, Decimal | int | float | str]],
    *,
    overwrite: bool = False,
) -> Path:
    """Write a minimal same-basename .edl beside the source movie.

    Existing user EDLs are protected unless overwrite=True is explicit.
    """
    source = Path(source_movie_path).expanduser().resolve()
    destination = source.with_suffix(".edl")
    destination.parent.mkdir(parents=True, exist_ok=True)
    content = render_kodi_edl(intervals)
    if destination.is_file() and not overwrite:
        try:
            if destination.read_text(encoding="utf-8") == content:
                return destination
        except OSError as exc:
            raise Pass2Error(f"Unable to inspect existing Kodi EDL {destination}: {exc}") from exc
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.stem}.", suffix=".edl.tmp", dir=destination.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(temporary, destination)
        else:
            # A hard-link create is atomic and fails rather than replacing an existing file.
            os.link(temporary, destination)
    except FileExistsError:
        raise Pass2Error(
            f"An EDL already exists and was left untouched: {destination}. "
            "Use the export tool's --overwrite option to replace it."
        ) from None
    except OSError as exc:
        raise Pass2Error(f"Unable to write Kodi EDL {destination}: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)
    return destination
