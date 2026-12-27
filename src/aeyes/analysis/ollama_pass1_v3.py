from __future__ import annotations

from base64 import b64decode
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256

from aeyes.analysis.ollama import (
    DEFAULT_IMAGE_MAX_SIDE,
    DEFAULT_JPEG_QUALITY,
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    LocalOllamaAnalyzer,
    LocalOllamaError,
    _encode_image,
)
from aeyes.analysis.pass1_manifest_v3 import (
    Pass1InputManifest,
    build_pass1_input_manifest,
)
from aeyes.analysis.pass1_prompts_v3 import (
    PASS1_V3_SYSTEM_PROMPT,
    build_pass1_v3_user_prompt,
)
from aeyes.analysis.windows import AnalysisWindow
from aeyes.video.sampler import SampledFrame

DEFAULT_PASS1_V3_MAX_IMAGES = 12
PASS1_V3_MAX_IMAGES = DEFAULT_PASS1_V3_MAX_IMAGES


@dataclass(frozen=True)
class Pass1V3AnalyzerResult:
    """Raw model output paired with the exact manifest used for its request."""

    raw_response: str
    manifest: Pass1InputManifest
    system_prompt: str | None = None
    user_prompt: str | None = None
    image_sha256: tuple[str, ...] = ()


class LocalOllamaPass1V3Analyzer(LocalOllamaAnalyzer):
    """Submit one Pass 1 v3 assessment request to a local Ollama vision model.

    This adapter is intentionally separate from the production v2 analyzer.
    It returns the raw response together with the request-scoped manifest so
    downstream validation and persistence can resolve IDs against the exact
    images that were attached to this model turn.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_OLLAMA_URL,
        model: str = DEFAULT_MODEL,
        timeout_seconds: float = 600,
        image_max_side: int = DEFAULT_IMAGE_MAX_SIDE,
        jpeg_quality: int = DEFAULT_JPEG_QUALITY,
        max_images: int = DEFAULT_PASS1_V3_MAX_IMAGES,
    ) -> None:
        if isinstance(max_images, bool) or not isinstance(max_images, int) or max_images < 1:
            raise ValueError("max_images must be a positive integer.")
        super().__init__(
            base_url=base_url,
            model=model,
            timeout_seconds=timeout_seconds,
            max_images=max_images,
            image_max_side=image_max_side,
            jpeg_quality=jpeg_quality,
        )

    def analyze(
        self,
        window: AnalysisWindow[SampledFrame],
        *,
        primary_region_end: Decimal,
    ) -> Pass1V3AnalyzerResult:
        """Submit all window images with their target/context manifest."""
        manifest = build_pass1_input_manifest(
            window,
            primary_region_end=primary_region_end,
        )
        if len(manifest.frames) > self.max_images:
            raise LocalOllamaError(
                f"Pass 1 v3 supports a maximum of {self.max_images} attached images."
            )

        encoded_images = [
            _encode_image(frame.image, self.image_max_side, self.jpeg_quality)
            for frame in manifest.frames
        ]
        user_prompt = build_pass1_v3_user_prompt(manifest)
        payload = {
            "model": self.model,
            "stream": False,
            "format": "json",
            "think": False,
            "keep_alive": "10m",
            "options": {"temperature": 0},
            "messages": [
                {"role": "system", "content": PASS1_V3_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": user_prompt,
                    "images": encoded_images,
                },
            ],
        }

        response = self._submit_assessment(payload, manifest, window.index)
        try:
            content = response["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise LocalOllamaError(
                "Ollama returned an unexpected Pass 1 v3 response: missing message content."
            ) from exc
        if not isinstance(content, str):
            raise LocalOllamaError("Ollama returned non-text Pass 1 v3 message content.")
        if not content.strip():
            message = response.get("message")
            message = message if isinstance(message, dict) else {}
            thinking = message.get("thinking")
            thinking_length = len(thinking) if isinstance(thinking, str) else 0
            details = [
                f"done_reason={response.get('done_reason', 'unknown')}",
                f"eval_count={response.get('eval_count', 'unknown')}",
                f"thinking_chars={thinking_length}",
            ]
            raise LocalOllamaError(
                "Ollama returned an empty Pass 1 v3 assistant response. " + ", ".join(details) + "."
            )

        return Pass1V3AnalyzerResult(
            raw_response=content,
            manifest=manifest,
            system_prompt=PASS1_V3_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            image_sha256=tuple(sha256(b64decode(image)).hexdigest() for image in encoded_images),
        )

    def _submit_assessment(self, payload, manifest, window_index):
        return self._request_json("POST", "/api/chat", payload)
