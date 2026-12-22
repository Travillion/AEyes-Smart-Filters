from __future__ import annotations

from decimal import Decimal

from aeyes.analysis.directed_blocks import BlockDraft
from aeyes.analysis.directed_review import DirectedReviewSession
from aeyes.analysis.pass2_handoff import Pass2Input
from aeyes.analysis.pass2_models import (
    BoundarySide,
    BoundaryTask,
    Pass2BlockPlan,
    Pass2Error,
    Pass2Plan,
    SearchEnvelope,
)


def plan_pass2_boundaries(pass2_input: Pass2Input) -> Pass2Plan:
    """Create independent start/end tasks bounded by the nearest KEEP frames.

    The KEEP frame itself is excluded from the search envelope. When no KEEP
    frame exists on a side, the directed scene boundary is the search limit.
    """
    return plan_block_boundaries(
        pass2_input.session, pass2_input.draft,
        revision=pass2_input.revision, revision_sha256=pass2_input.revision_sha256,
    )


def plan_block_boundaries(
    session: DirectedReviewSession, draft: BlockDraft, *, revision: int, revision_sha256: str,
) -> Pass2Plan:
    """Plan the shared boundary search for an explicitly identified Block Builder draft."""
    frames = draft.frames
    if not frames:
        raise Pass2Error("Cannot plan Pass 2 without assessed editorial frames.")

    frame_positions = {frame.frame_key: index for index, frame in enumerate(frames)}
    source_frames = {frame.frame_key: frame for frame in session.frames}
    plans: list[Pass2BlockPlan] = []

    for block in draft.blocks:
        try:
            positions = [frame_positions[key] for key in block.frame_keys]
        except KeyError as exc:
            raise Pass2Error(f"Block {block.block_id} references an unknown frame.") from exc
        if not positions or positions != list(range(positions[0], positions[-1] + 1)):
            raise Pass2Error(f"Block {block.block_id} is not a contiguous chronological CUT run.")

        first_index, last_index = positions[0], positions[-1]
        first_cut = frames[first_index]
        last_cut = frames[last_index]
        if any(frames[index].editorial_status != "cut" for index in positions):
            raise Pass2Error(f"Block {block.block_id} contains a non-CUT frame.")

        previous_keep = next(
            (
                frames[index]
                for index in range(first_index - 1, -1, -1)
                if frames[index].editorial_status == "keep"
            ),
            None,
        )
        following_keep = next(
            (
                frames[index]
                for index in range(last_index + 1, len(frames))
                if frames[index].editorial_status == "keep"
            ),
            None,
        )
        if previous_keep is None:
            lower = session.scene_start
            lower_inclusive = True
        else:
            lower = Decimal(previous_keep.requested_timestamp)
            lower_inclusive = False
        if following_keep is None:
            upper = session.scene_end
            upper_inclusive = False
        else:
            upper = Decimal(following_keep.requested_timestamp)
            upper_inclusive = False

        start_anchor = Decimal(first_cut.requested_timestamp)
        end_anchor = Decimal(last_cut.requested_timestamp)
        start_envelope = SearchEnvelope(
            start=lower,
            end=start_anchor,
            include_start=lower_inclusive,
            include_end=True,
            lower_keep_frame_key=previous_keep.frame_key if previous_keep else None,
        )
        end_envelope = SearchEnvelope(
            start=end_anchor,
            end=upper,
            include_start=True,
            include_end=upper_inclusive,
            upper_keep_frame_key=following_keep.frame_key if following_keep else None,
        )
        if not start_envelope.contains(start_anchor) or not end_envelope.contains(end_anchor):
            raise Pass2Error(f"Block {block.block_id} has an invalid boundary search envelope.")

        start_task = BoundaryTask(
            task_id=f"{block.block_id}:start",
            block_id=block.block_id,
            side=BoundarySide.START,
            anchor_timestamp=start_anchor,
            envelope=start_envelope,
            barrier_frame_key=previous_keep.frame_key if previous_keep else None,
            keep_reference_frame_key=previous_keep.frame_key if previous_keep else None,
            cut_reference_frame_key=first_cut.frame_key,
            keep_reference_timestamp=(
                source_frames[previous_keep.frame_key].actual_timestamp if previous_keep else None
            ),
            cut_reference_timestamp=source_frames[first_cut.frame_key].actual_timestamp,
        )
        end_task = BoundaryTask(
            task_id=f"{block.block_id}:end",
            block_id=block.block_id,
            side=BoundarySide.END,
            anchor_timestamp=end_anchor,
            envelope=end_envelope,
            barrier_frame_key=following_keep.frame_key if following_keep else None,
            keep_reference_frame_key=following_keep.frame_key if following_keep else None,
            cut_reference_frame_key=last_cut.frame_key,
            keep_reference_timestamp=(
                source_frames[following_keep.frame_key].actual_timestamp if following_keep else None
            ),
            cut_reference_timestamp=source_frames[last_cut.frame_key].actual_timestamp,
        )
        plans.append(
            Pass2BlockPlan(
                block_id=block.block_id,
                frame_keys=block.frame_keys,
                source_start=Decimal(block.start_timestamp),
                source_end=Decimal(block.end_timestamp),
                preceding_keep_frame_key=previous_keep.frame_key if previous_keep else None,
                following_keep_frame_key=following_keep.frame_key if following_keep else None,
                start_task=start_task,
                end_task=end_task,
            )
        )

    return Pass2Plan(
        archive_id=draft.archive_id,
        source_run_id=draft.source_run_id,
        scene_id=draft.scene_id,
        revision=revision,
        revision_sha256=revision_sha256,
        decision_fingerprint=draft.decision_fingerprint,
        blocks=tuple(plans),
    )
