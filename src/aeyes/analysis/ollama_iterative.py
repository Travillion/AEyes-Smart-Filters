from __future__ import annotations

from aeyes.analysis.iterative import (
    ADDITIONAL_IMAGE_BUDGET,
    INITIAL_IMAGE_BUDGET,
    MAX_ADDITIONAL_ROUNDS,
)
from aeyes.analysis.iterative_protocol import IterativeAnalysisContext
from aeyes.analysis.ollama import (
    DEFAULT_IMAGE_MAX_SIDE,
    DEFAULT_JPEG_QUALITY,
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    LocalOllamaAnalyzer,
    LocalOllamaError,
    _encode_image,
)
from aeyes.analysis.windows import AnalysisWindow

MAX_ITERATIVE_IMAGES = INITIAL_IMAGE_BUDGET + ADDITIONAL_IMAGE_BUDGET

ITERATIVE_SYSTEM_PROMPT = """You are the visual content analyzer for AEyes Smart Filters.
Analyze only the supplied movie frames. The images are attached in exactly the
same order as the numbered frame list in the user message. Evidence indices are
zero-based positions in that exact list. All timestamps are absolute seconds on
the original movie timeline.

Classify each category independently:
NUDITY: Flag visible male or female genitalia, bare buttocks, majority-visible
female breast, nipple/areola discernible through sheer covering, or pubic hair
discernible through sheer covering. Brief exposure counts. Exclude artistic
representations, swimwear, ordinary underwear, cleavage alone, side-boob below
the majority-visible threshold, and implied nudity.
SEXUAL_ACTIVITY: Flag clearly depicted sexual behavior including intercourse,
oral sex, masturbation, sexual touching/fondling, or deliberate touching of
intimate areas over or under clothing. Exclude ordinary kissing, hugging,
cuddling, flirting, suggestive atmosphere, revealing clothing, and sensual
dancing without a sexual act. Exception: romantic or passionate kissing
between people who appear to be the same sex; use subcategory same_sex_kissing.
Do not infer anyone's sexual orientation.
VIOLENCE: Flag significant physical destruction of a person's or creature's
body, especially decapitation, major amputation, or dismemberment, even if
clean or bloodless. Exclude ordinary fights, punches, kicks, threats, weapons,
gunshots alone, and ordinary action combat.
GORE: Flag graphic blood release, wounds, exposed tissue, or bodily injury:
gushing/squirting blood, injury-related spray or splatter, graphic throat
wounds, deep wounds exposing muscle/tendons/bone/organs, evisceration, severe
tissue damage, mangling, excessive blood, graphic surgery, or graphic animal
injuries/slaughter. Exclude minor bleeding, small amounts of blood, ordinary
cuts/scratches/bruises, clean skeletons, and stylized violence without graphic
injury. Bloodless decapitation/amputation is violence, not gore unless graphic
tissue/blood is visible. Fictional blood colors count equally.

Use only category labels: nudity, sexual_activity, violence, gore.
Allowed subcategories: female_breast, male_genitalia, female_genitalia, buttocks,
pubic_hair (nudity); same_sex_kissing (sexual_activity). Do not invent other
subcategories. Do not duplicate the same event. Do not guess when uncertain.

The pipeline supplies the exact primary-region boundary and whether a successor
window exists. A finding or uncertain candidate may begin only before the
primary-region boundary. If a possible event begins at or after that boundary,
return defer with an observation instead. The final window has no successor and
its entire interval is primary; never defer in the final window. Findings,
candidates, observations, and frame requests must stay within the current
window. Finding/candidate start times must be in the primary region.

Return exactly one JSON object and no markdown or surrounding text. Use exactly
one of these shapes:
1. Complete: {"decision":"complete","findings":[...]}
Each finding has category, start, end, confidence, description; optional
subcategory and evidence_frame_indices. Use half-open absolute movie times.
2. Request more: {"decision":"request_more","requests":[...]}
Each request is either {"timestamp":SECONDS,"reason":"..."} or
{"start":SECONDS,"end":SECONDS,"frame_count":INTEGER,"reason":"..."}.
Request only useful additional evidence not already sampled. Stay within the
remaining image budget stated in the user message. The pipeline permits at most
two additional request rounds and four additional images total. Do not request
more when no budget remains. Do not include findings/candidates with this decision.
3. Uncertain: {"decision":"uncertain","candidates":[...]}
Each candidate has category, start, end, reason; optional subcategory and
evidence_frame_indices. These are review candidates, not confirmed findings.
Use an empty list only when no specific candidate interval can be identified;
never use uncertain as a confident negative.
4. Defer: {"decision":"defer","observations":[...]}
Each observation has start, end, reason; optional category, subcategory, and
evidence_frame_indices. It must begin in the handoff region. Do not use defer
when the pipeline says there is no successor.

Evidence indices must refer only to the attached image list. Do not invent
timestamps, frame indices, or evidence. Return {"decision":"complete","findings":[]}
for a confident negative assessment. JSON only."""

ITERATIVE_USER_PROMPT = """Assess this movie window using the v2 response contract.

Window: {start} to {end} seconds (half-open).
Primary region ends at: {primary_end} seconds.
Successor window exists: {has_successor}.
Images supplied: {frame_count}.
Additional-image budget remaining: {remaining_budget}.
Additional request round: {request_round}.
Additional request rounds remaining: {rounds_remaining}.
The attached images are in this exact order:
{frame_list}

Use the exact frame indices above for evidence_frame_indices. Assess all
accumulated images together; do not disregard earlier evidence. Return only the
required JSON object."""


class LocalOllamaIterativeAnalyzer(LocalOllamaAnalyzer):
    """Local Ollama adapter that sends all accumulated v2 evidence unchanged."""

    def __init__(
        self,
        base_url: str = DEFAULT_OLLAMA_URL,
        model: str = DEFAULT_MODEL,
        timeout_seconds: float = 600,
        image_max_side: int = DEFAULT_IMAGE_MAX_SIDE,
        jpeg_quality: int = DEFAULT_JPEG_QUALITY,
    ) -> None:
        super().__init__(
            base_url=base_url,
            model=model,
            timeout_seconds=timeout_seconds,
            max_images=MAX_ITERATIVE_IMAGES,
            image_max_side=image_max_side,
            jpeg_quality=jpeg_quality,
        )

    def analyze(
        self,
        window: AnalysisWindow,
        context: IterativeAnalysisContext,
    ) -> str:
        """Submit every supplied frame and return the raw v2 JSON response."""
        if not window.frames:
            raise ValueError("Iterative analysis requires at least one evidence frame.")
        if len(window.frames) > MAX_ITERATIVE_IMAGES:
            raise LocalOllamaError(
                f"Iterative analysis received {len(window.frames)} frames; "
                f"the maximum is {MAX_ITERATIVE_IMAGES}."
            )
        if (
            isinstance(context.remaining_image_budget, bool)
            or not isinstance(context.remaining_image_budget, int)
            or not 0 <= context.remaining_image_budget <= ADDITIONAL_IMAGE_BUDGET
            or len(window.frames) + context.remaining_image_budget > MAX_ITERATIVE_IMAGES
        ):
            raise LocalOllamaError(
                "Iterative analysis context budget is inconsistent with the supplied evidence."
            )

        frame_lines = [
            f"- Frame {index}: timestamp {frame.timestamp} seconds"
            for index, frame in enumerate(window.frames)
        ]
        user_prompt = ITERATIVE_USER_PROMPT.format(
            start=window.start,
            end=window.end,
            primary_end=context.primary_region_end,
            has_successor=str(context.has_successor).lower(),
            frame_count=len(window.frames),
            remaining_budget=context.remaining_image_budget,
            request_round=context.request_round,
            rounds_remaining=max(0, MAX_ADDITIONAL_ROUNDS - context.request_round),
            rounds_remaining=max(0, MAX_ADDITIONAL_ROUNDS - context.request_round),
            frame_list="\n".join(frame_lines),
        )
        encoded_images = [
            _encode_image(frame.image, self.image_max_side, self.jpeg_quality)
            for frame in window.frames
        ]
        payload = {
            "model": self.model,
            "stream": False,
            "format": "json",
            "keep_alive": "10m",
            "options": {"temperature": 0},
            "messages": [
                {"role": "system", "content": ITERATIVE_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt, "images": encoded_images},
            ],
        }

        response = self._request_json("POST", "/api/chat", payload)
        try:
            content = response["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise LocalOllamaError(
                "Ollama returned an unexpected response: missing message content."
            ) from exc
        if not isinstance(content, str):
            raise LocalOllamaError("Ollama returned non-text message content.")
        return content
