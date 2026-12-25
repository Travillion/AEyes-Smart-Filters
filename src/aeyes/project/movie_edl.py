"""Movie timeline EDL v1. Keep rational inputs separate from player milliseconds."""

import re
from collections import defaultdict
from fractions import Fraction


def _seconds(token):
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", token):
        return Fraction(token)
    if re.fullmatch(r"[0-9]+:[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,3})?", token):
        hours, minutes, seconds = token.split(":")
        return int(hours) * 3600 + int(minutes) * 60 + Fraction(seconds)
    raise ValueError("Use decimal seconds or HH:MM:SS[.mmm], not frames or ambiguous times")


def parse(raw, duration):
    entries = []
    for number, line in enumerate(raw.decode("utf-8-sig").splitlines(), 1):
        fields = line.split()
        if not fields or fields[0].startswith("##"):
            continue
        try:
            if len(fields) == 2 and fields[-1] == "2":
                raise ValueError("Scene markers (2) are unsupported")
            if len(fields) != 3:
                raise ValueError("Expected start, end and action")
            start, end, action = fields
            if action not in ("0", "1"):
                raise ValueError(
                    f"Unsupported action {action}. Only cut (0) and mute (1) are safe. "
                    "Separate scene markers (2) and commercial breaks (3)."
                )
            a, b = _seconds(start), _seconds(end)
            if not 0 <= a < b <= duration:
                raise ValueError("Interval must increase and stay within the movie duration")
            entries.append([str(a), str(b), int(action), number])
        except ValueError as exc:
            raise ValueError(f"Line {number}: {exc}") from exc
    if not entries:
        raise ValueError("No cuts or mutes in this file")
    return entries


def normalize(intervals):
    """Sweep exact half-open events. Only the winning action contributes provenance."""
    events = defaultdict(list)
    for a, b, action, label in intervals:
        if action not in (0, 1) or not 0 <= a < b:
            raise ValueError("Invalid movie interval")
        events[a].append((action, label, 1))
        events[b].append((action, label, -1))
    active = [defaultdict(int), defaultdict(int)]
    exact = []
    previous = None
    for point, changes in sorted(events.items()):
        if any(active):
            action = 0 if active[0] else 1
            if exact and exact[-1][1:3] == [previous, action]:
                exact[-1][1] = point
                exact[-1][3].update(active[action])
            else:
                exact.append([previous, point, action, set(active[action])])
        for action, label, delta in changes:
            active[action][label] += delta
            if not active[action][label]:
                del active[action][label]
        previous = point

    rows = []
    warnings = []
    for a, b, action, labels in exact:
        start, end = (int(x * 1000 + Fraction(1, 2)) for x in (a, b))
        if end == start:
            raise ValueError(
                f"Below Kodi millisecond resolution at {a}s ({', '.join(sorted(labels))}). "
                "Revise or exclude this input."
            )
        if rows and rows[-1][1] == start:
            if rows[-1][2] == action:
                rows[-1][1] = end
                rows[-1][3].update(labels)
                continue
            warnings.append(
                f"Shared boundary at {start} ms. Kodi 21 may reject the next edit. "
                "Use a player supporting half-open edits or revise the inputs."
            )
        rows.append([start, end, action, labels])
    return {
        "entries": [[a, b, k, sorted(labels)] for a, b, k, labels in rows],
        "warnings": warnings,
    }


def render(preview):
    def timestamp(ms):
        seconds, millis = divmod(ms, 1000)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"

    return "".join(
        f"{timestamp(a)} {timestamp(b)} {action}\n" for a, b, action, _ in preview["entries"]
    ).encode("ascii")
