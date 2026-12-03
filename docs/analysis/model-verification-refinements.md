# Model Verification Refinements

> **Status: Deferred — reference notes only.**
>
> This document captures observations from real-model verification that may be useful
> in a later refinement pass. It is deliberately outside the active implementation
> roadmap. Do not interrupt the current movie-orchestration work to revise prompts,
> model instructions, or assessment policy based on these notes.

## Purpose

Preserve model-verification findings and potential improvements so they can be revisited
deliberately after the current pipeline milestones are complete.

## Deja Vu verification observations

**Test context**

- Movie: *Deja Vu*
- Tested range: 39:40–40:10
- Sampling: 6 FPS, D3D11VA, 15-second windows with 3-second overlap
- Models: Qwen 3 VL 8B Instruct and Gemma 4 12B

### Shower scene displayed on a monitor

Both models initially treated the shower footage as suspicious and sought or considered
additional visual evidence.

Gemma subsequently cleared the suspicion because it recognized that the shower footage
was being viewed on a monitor in a control room. That is not a valid reason to clear the
underlying content. Whether objectionable material appears directly in the scene or is
displayed on a television, monitor, photograph, or another medium must not change the
content assessment.

Qwen's decision to retain the scene as suspicious was preferable in this case.

**What worked:** Gemma noticed the potentially relevant content and requested additional
frames. The iterative sampling behavior was appropriate.

**What did not:** Gemma treated presentation context as an exonerating criterion rather
than using it only to understand what was depicted.

### Towel scene

Gemma emitted a confirmed nudity finding at approximately 40:09.866, describing a
visible, uncovered breast. On visual review, the apparent anatomy was actually the
actor's hand holding the towel in place.

This is a false positive caused by a plausible visual misinterpretation. Such errors
are expected and should be evaluated as part of normal model verification; this
observation alone does not justify a broader change to the pipeline.

## Ideas to revisit later

These are potential refinements, not current tasks.

1. **Separate depicted content from presentation context.** Content shown on a screen,
   monitor, television, photograph, or other medium should be assessed using the same
   content criteria as directly depicted content.
2. **Treat context as interpretive, not exculpatory.** Presentation context may help the
   model identify the source of an image or distinguish people in the foreground from
   people shown on a display. It must not independently reduce the classification or
   clear otherwise suspicious content.
3. **Preserve uncertainty when evidence is inconclusive.** If potentially qualifying
   content remains visible but cannot be confidently assessed, retain the suspicious
   classification or request additional evidence. Do not clear it solely because the
   setting explains why the content is present.
4. **Keep the iterative sampling behavior.** Gemma's initial decision to flag the
   shower scene and request more frames was useful. A future refinement should preserve
   that behavior while addressing the subsequent reasoning error.
5. **Clarify the objective of follow-up-frame requests.** Follow-up frames are requested
   to establish whether objectionable content is present and to gather better visual
   evidence about it. They are not requested to search for contextual explanations
   that would excuse, justify, or dismiss a suspicious observation. Context may help
   identify and interpret what is depicted, but the model must continue to apply the
   content criteria to the depicted material itself. In the shower example, recognizing
   that the footage appears on a control-room monitor does not resolve whether the
   displayed footage contains qualifying nudity.
6. **Evaluate visual misinterpretations separately.** The towel/hand confusion is a
   useful false-positive example. Revisit whether targeted guidance can reduce this
   type of error without making the model less sensitive to brief genuine exposure.

### Candidate follow-up-frame instruction

A possible future instruction to test specifically when asking the model to inspect
additional frames:

> The purpose of requesting or examining follow-up frames is to determine whether
> objectionable content is present and to improve the visual evidence available for
> that determination. Do not search for contextual explanations that would excuse,
> justify, or dismiss content that otherwise appears objectionable. Use temporal and
> scene context only to help identify and interpret what is actually depicted. Apply
> the content criteria to the depicted material itself, whether it appears directly
> in the scene or on a screen, monitor, television, photograph, or other medium.
> Presentation context is not an exemption. If the additional frames do not clearly
> resolve whether the content is present, preserve the uncertainty or request further
> evidence rather than clearing the concern based only on an explanation of the
> setting.

This is intentionally a candidate for testing, not a prompt change approved for
immediate implementation. It should be evaluated against both the shower-on-monitor
case and false-positive cases such as the towel/hand confusion. The goal is to correct
the direction of follow-up reasoning without making the model indiscriminately retain
every suspicion.

## Revisit criteria

When model-prompt and instruction refinement becomes an intentional roadmap activity:

- Use the shower-on-monitor scene as a regression case: the model may recognize the
  monitor context, but must not clear the content for that reason alone.
- Use the towel/hand scene as a false-positive case: the model should not infer exposed
  anatomy from the hand holding the towel.
- Confirm that follow-up sampling and the ability to resolve genuine ambiguity are
  preserved.
- Test the follow-up-frame instruction separately from broader content-prompt changes,
  so its effect can be evaluated in isolation.
- Compare model decisions against the actual visual evidence, not just the model's
  written rationale.

Until that work is explicitly scheduled, leave the current prompts and assessment
instructions unchanged.
