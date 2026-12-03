from __future__ import annotations

import html
import json
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from aeyes.analysis.iterative_pipeline import WindowAnalysisResult


def write_window_cutsheet(
    output_directory: Path,
    interactions: list[Any],
    result: WindowAnalysisResult,
) -> None:
    """Save suspicious, qualifying, and newly sampled follow-up images."""
    root = output_directory / "cutsheet"
    frames_dir = root / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    entries: dict[Decimal, dict[str, Any]] = {}
    baseline_timestamps = {
        frame.timestamp
        for interaction in interactions
        if interaction.context.request_round == 0
        for frame in interaction.window.frames
    }

    for interaction in interactions:
        frames = interaction.window.frames
        assessments = interaction.payload.get("frame_assessments", [])
        by_index = {
            item.get("frame_index"): item
            for item in assessments
            if isinstance(item, dict) and isinstance(item.get("frame_index"), int)
        } if isinstance(assessments, list) else {}
        for index, frame in enumerate(frames):
            assessment = by_index.get(index, {})
            status = assessment.get("assessment")
            is_followup = (
                interaction.context.request_round > 0
                and frame.timestamp not in baseline_timestamps
            )
            if not (is_followup or status in {"suspicious", "qualifying"}):
                continue

            entry = entries.setdefault(frame.timestamp, {
                "timestamp_seconds": str(frame.timestamp),
                "window_index": result.window_index,
                "frame_number": frame.index,
                "pts": frame.pts,
                "time_base_numerator": Fraction(frame.time_base).numerator,
                "time_base_denominator": Fraction(frame.time_base).denominator,
                "requested_timestamp_seconds": str(frame.requested_timestamp),
                "width": frame.width,
                "height": frame.height,
                "observation_ids": [],
                "image": None,
                "assessments": [],
                "sample_reasons": [],
            })
            if is_followup and "follow_up" not in entry["sample_reasons"]:
                entry["sample_reasons"].append("follow_up")
            if status in {"suspicious", "qualifying"}:
                record = {
                    "request_round": interaction.context.request_round,
                    "assessment": status,
                    "category": assessment.get("category"),
                    "subcategory": assessment.get("subcategory"),
                    "reason": assessment.get("reason"),
                    "frame_index": index,
                }
                if record not in entry["assessments"]:
                    entry["assessments"].append(record)
                observation_id = (
                    f"w{result.window_index:06d}-"
                    f"r{interaction.context.request_round:02d}-f{index:03d}"
                )
                if observation_id not in entry["observation_ids"]:
                    entry["observation_ids"].append(observation_id)
                if status not in entry["sample_reasons"]:
                    entry["sample_reasons"].append(status)

            if entry["image"] is None:
                image_array = np.asarray(frame.image)
                if (
                    image_array.dtype != np.uint8
                    or image_array.ndim != 3
                    or image_array.shape[2] != 3
                    or image_array.shape[1] != frame.width
                    or image_array.shape[0] != frame.height
                ):
                    raise ValueError(
                        "Cutsheet frames must be uint8 RGB arrays matching their recorded dimensions."
                    )
                seconds = int(frame.timestamp)
                hours, remainder = divmod(seconds, 3600)
                minutes, seconds_part = divmod(remainder, 60)
                filename = (
                    f"window{result.window_index:03d}_"
                    f"{hours:02d}_{minutes:02d}_{seconds_part:02d}_"
                    f"frame{frame.index}.png"
                )
                Image.fromarray(image_array).save(frames_dir / filename, format="PNG")
                entry["image"] = f"frames/{filename}"

    manifest_path = root / "manifest.json"
    previous = []
    if manifest_path.exists():
        previous = json.loads(manifest_path.read_text(encoding="utf-8")).get("frames", [])
    previous.extend(entries.values())
    previous.sort(key=lambda item: (item["window_index"], Decimal(item["timestamp_seconds"])))
    manifest = {"schema_version": "1.0", "frames": previous}
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )

    cards = []
    for item in previous:
        labels = ", ".join(item["sample_reasons"])
        details = "; ".join(
            f'{a["assessment"]}: {a.get("category") or "uncategorized"} — {a.get("reason") or ""}'
            for a in item["assessments"]
        )
        cards.append(
            f'<figure><img src="{html.escape(item["image"])}" loading="lazy">'
            f'<figcaption><b>{html.escape(item["image"].split("/")[-1])}</b><br>'
            f'{html.escape(labels)}<br>{html.escape(details)}</figcaption></figure>'
        )
    page = ("<!doctype html><meta charset=\"utf-8\"><title>AEyes cutsheet</title>"
            "<style>body{font:14px sans-serif;background:#181818;color:#eee}"
            "main{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:16px}"
            "figure{margin:0;background:#292929;padding:8px}img{width:100%;height:auto}"
            "figcaption{overflow-wrap:anywhere;padding-top:8px}</style><h1>Pass 1 evidence cutsheet</h1>"
            f"<main>{''.join(cards)}</main>")
    (root / "index.html").write_text(page, encoding="utf-8")
