"""Version-one ASS serialization and SubRip conversion on the original timeline."""

import codecs
import math
import re
from fractions import Fraction

SRT_ENCODINGS = ("utf-8-sig", "utf-16", "cp1252")
_CLOCK = r"([0-9]{2,}):([0-5][0-9]):([0-5][0-9])[,.]([0-9]{3})"
_TIMING = re.compile(rf"{_CLOCK}[ \t]+-->[ \t]+{_CLOCK}")
_TAG = re.compile(r"</?[a-z][^<>]*>|<\{[^<>]*\}>", re.IGNORECASE | re.ASCII)
_FORMAT = re.compile(r"</?[ib]>", re.IGNORECASE | re.ASCII)


def _milliseconds(fields):
    h, m, s, ms = map(int, fields)
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def parse_srt(raw, duration, encoding):
    """Return exact millisecond cues in file order, including overlapping cues."""
    if encoding not in SRT_ENCODINGS:
        raise ValueError(
            "Unsupported SRT encoding. Choose UTF-8, BOM-marked UTF-16 or Windows-1252."
        )
    if encoding == "utf-16" and not raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        raise ValueError("UTF-16 SRT requires a byte-order mark")
    try:
        text = raw.decode(encoding)
    except UnicodeError as exc:
        raise ValueError("Cannot decode SRT with the selected encoding") from exc
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if any(ord(c) < 32 and c not in "\n\t" or 127 <= ord(c) <= 159 for c in text):
        raise ValueError("Unexpected control character in SRT. Check its encoding.")
    if not text.strip():
        raise ValueError("No subtitle cues in this SRT")
    cues = []
    for number, block in enumerate(re.split(r"\n(?:[ \t]*\n)+", text.strip("\n \t")), 1):
        lines = block.split("\n")
        if re.fullmatch(r"[0-9]+", lines[0].strip()):
            lines.pop(0)
        try:
            match = _TIMING.fullmatch(lines[0].strip()) if lines else None
            if match is None:
                raise ValueError("Malformed timestamp or unsupported positioning")
            start = _milliseconds(match.groups()[:4])
            end = _milliseconds(match.groups()[4:])
            if not 0 <= start < end <= duration * 1000:
                raise ValueError("Cue must increase and stay within the registered movie duration")
            dialogue = "\n".join(lines[1:])
            if (
                not dialogue.strip()
                or "-->" in dialogue
                and any(_TIMING.fullmatch(line.strip()) for line in lines[1:])
            ):
                raise ValueError("Missing dialogue or missing blank line between cues")
            _dialogue(dialogue)
            if not _FORMAT.sub("", dialogue).strip():
                raise ValueError("Empty dialogue")
            cues.append([start, end, dialogue])
        except ValueError as exc:
            raise ValueError(f"SRT cue {number}: {exc}") from exc
    return cues


def _literal(text):
    # libass escapes braces but has no general escape for a literal backslash.
    # WORD JOINER preserves its glyph while separating it from ASS escape suffixes.
    return (
        text.replace("\\", "\\\u2060").replace("{", r"\{").replace("}", r"\}").replace("\n", r"\N")
    )


def _dialogue(text):
    chunks = []
    stack = []
    previous = 0
    for match in _TAG.finditer(text):
        token = match.group().lower()
        if not _FORMAT.fullmatch(token):
            raise ValueError(f"Unsupported SRT formatting {match.group()!r}. Use <i> and <b>.")
        chunks.append(_literal(text[previous : match.start()]))
        tag = token[-2]
        if token.startswith("</"):
            if not stack or stack.pop() != tag:
                raise ValueError("Unbalanced SRT formatting")
        else:
            stack.append(tag)
        chunks.append("{\\" + tag + str(int(tag in stack)) + "}")
        previous = match.end()
    if stack:
        raise ValueError("Unclosed SRT formatting")
    chunks.append(_literal(text[previous:]))
    return "".join(chunks)


def union(intervals):
    """Merge only overlaps and exact joins, retaining contributing identities."""
    merged = []
    for start, end, labels in sorted(intervals, key=lambda item: item[:2]):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(end, merged[-1][1])
            merged[-1][2].update(labels)
        else:
            merged.append([start, end, set(labels)])
    return merged


def blackout_times(exact):
    return union((math.floor(a * 100), math.ceil(b * 100), labels) for a, b, labels in exact)


def style_v1(width, height):
    return {
        "width": width,
        "height": height,
        "font": "Arial",
        "size": max(1, round(Fraction(height, 20))),
        "margin_x": max(1, round(Fraction(width, 20))),
        "margin_y": max(1, round(Fraction(height, 20))),
        "outline": max(1, round(Fraction(height, 360))),
    }


def _time(centiseconds):
    seconds, cs = divmod(centiseconds, 100)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{cs:02d}"


def render_v1(style, blackouts, cues):
    w, h = style["width"], style["height"]
    mx, my = style["margin_x"], style["margin_y"]
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "WrapStyle: 0",
        f"PlayResX: {w}",
        f"PlayResY: {h}",
        f"LayoutResX: {w}",
        f"LayoutResY: {h}",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        (
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"
        ),
        (
            "Style: Blackout,Arial,1,&H00000000,&H00000000,&H00000000,&H00000000,"
            "0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1"
        ),
        (
            f"Style: Dialogue,{style['font']},{style['size']},&H00FFFFFF,&H00FFFFFF,&H00000000,"
            f"&H00000000,0,0,0,0,100,100,0,0,1,{style['outline']},0,2,{mx},{mx},{my},1"
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    # Clip to the video canvas. A centered overscan guards against raster rounding
    # and aspect correction of the drawing in older libass versions.
    drawing = (
        rf"{{\an5\pos({w / 2:g},{h / 2:g})\clip(0,0,{w},{h})\bord0\shad0"
        rf"\1c&H000000&\alpha&H00&\p1}}m 0 0 l {2 * w} 0 {2 * w} {2 * h} 0 {2 * h}{{\p0}}"
    )
    for a, b, _ in blackouts:
        lines.append(f"Dialogue: 0,{_time(a)},{_time(b)},Blackout,,0,0,0,,{drawing}")
    for start, end, text in cues:
        a = (start + 5) // 10
        b = (end + 5) // 10
        if a == b:
            # Keep collapsed cues visible within a centisecond touching the exact cue.
            a = start // 10
            b = a + 1
        lines.append(f"Dialogue: 1,{_time(a)},{_time(b)},Dialogue,,0,0,0,,{_dialogue(text)}")
    return ("\n".join(lines) + "\n").encode("utf-8")
