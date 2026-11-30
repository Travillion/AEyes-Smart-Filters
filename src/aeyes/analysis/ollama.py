from __future__ import annotations

import base64
import io
import ipaddress
import json
import math
from dataclasses import replace
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from PIL import Image

from aeyes.analysis.models import Finding
from aeyes.analysis.response import AnalyzerResponseError, parse_analyzer_response
from aeyes.analysis.selection import FrameSelector
from aeyes.analysis.windows import AnalysisWindow

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen3-vl:8b-instruct"
DEFAULT_MAX_IMAGES = 12
DEFAULT_IMAGE_MAX_SIDE = 1280
DEFAULT_JPEG_QUALITY = 90

SYSTEM_PROMPT = """You are the visual content analyzer for AEyes Smart Filters.
Analyze only the supplied movie frames. Do not infer events that are not visibly
supported. The attached images are ordered exactly as the frame list in the user
message; use its zero-based frame indices for evidence_frame_indices.

Classify each category independently:

NUDITY: Flag qualifying intimate anatomy on an actual person: visible male or
female genitalia, bare buttocks, majority-visible female breast, nipple/areola
discernible through sheer covering, or pubic hair discernible through sheer
covering. Brief exposure counts. Exclude artistic representations, swimwear,
ordinary underwear, cleavage alone, ordinary side-boob below the majority-visible
threshold, and implied nudity.

SEXUAL_ACTIVITY: Flag clearly depicted sexual behavior, including intercourse,
oral sex, masturbation, sexual touching/fondling, or deliberate touching of
intimate areas over or under clothing. Nudity is neither required nor sufficient.
Exclude ordinary kissing, hugging, cuddling, flirting, suggestive atmosphere,
revealing clothing, and sensual dancing without a sexual act. Exception:
romantic or passionate kissing between people who appear to be the same sex.
Use subcategory same_sex_kissing only for that narrow exception; do not infer
sexual orientation.

VIOLENCE: Use a narrow threshold. Flag significant physical destruction of a
person's or creature's body, especially decapitation, major amputation,
dismemberment, or similarly catastrophic bodily destruction. These count even
when clean or bloodless. Exclude ordinary fights, punches, kicks, threats,
displayed weapons, gunshots alone, and ordinary action combat.

GORE: Flag graphic visual presentation of blood release, wounds, exposed tissue,
or bodily injury. Include gushing/squirting blood, injury-related spray or
splatter, graphic throat wounds, deep wounds exposing muscle/tendons/bone/organs,
evisceration, severe tissue damage, mangling, excessive blood, graphic surgery,
and graphic animal injuries or slaughter. Fictional blood colors count equally.
Exclude minor bleeding, small amounts of blood, ordinary cuts/scratches/bruises,
clean skeletons, and stylized violence without graphic injury. A bloodless
decapitation or amputation is violence, not gore unless graphic tissue/blood
criteria are also visible.

Do not create findings merely because a category is plausible. When uncertain,
abstain rather than guess. Do not duplicate the same event within this response.
Use only these category labels: nudity, sexual_activity, violence, gore.
Allowed subcategories: female_breast, male_genitalia, female_genitalia, buttocks,
pubic_hair (nudity); same_sex_kissing (sexual_activity). No other subcategories.

Return exactly one JSON object with a single "findings" array. Each finding must
contain category, start, end, confidence, and description. It may also contain
subcategory and evidence_frame_indices. start/end are absolute movie-timeline
seconds, not offsets; ranges are half-open and must fit inside the supplied
analysis window. Estimate the visible event's interval from the frame timestamps
provided; do not invent precision. evidence_frame_indices are zero-based
positions in the attached image list and must cite only images that support the
finding. Confidence must be between 0 and 1. Return {"findings": []} when nothing
qualifies. Do not include markdown or any text outside the JSON object."""

USER_PROMPT = """Analyze this movie window.

Window: {start} to {end} seconds on the original movie timeline.
The following {frame_count} images are attached in this exact order:
{frame_list}

Use the frame indices above when citing evidence. Return only the required JSON
object."""


class LocalOllamaError(RuntimeError):
    """Raised when the local Ollama service cannot complete an analysis request."""


class LocalOllamaAnalyzer:
    """Analyze sampled movie frames using a strictly local Ollama vision model."""

    def __init__(
        self,
        base_url: str = DEFAULT_OLLAMA_URL,
        model: str = DEFAULT_MODEL,
        timeout_seconds: float = 600,
        max_images: int = DEFAULT_MAX_IMAGES,
        image_max_side: int = DEFAULT_IMAGE_MAX_SIDE,
        jpeg_quality: int = DEFAULT_JPEG_QUALITY,
        frame_selector: FrameSelector | None = None,
        context_length: int | None = None,
    ) -> None:
        self.base_url = _validate_local_url(base_url)
        model = model.strip()
        if not model:
            raise ValueError("Ollama model name cannot be empty.")
        if model.lower().endswith("-cloud") or model.lower().endswith(":cloud"):
            raise ValueError("Cloud-hosted Ollama model tags are not permitted.")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("Ollama timeout must be positive.")
        if isinstance(max_images, bool) or not isinstance(max_images, int) or max_images < 1:
            raise ValueError("Maximum images per request must be a positive integer.")
        if (
            isinstance(image_max_side, bool)
            or not isinstance(image_max_side, int)
            or image_max_side < 1
        ):
            raise ValueError("Maximum image side must be a positive integer.")
        if isinstance(jpeg_quality, bool) or not isinstance(jpeg_quality, int):
            raise ValueError("JPEG quality must be an integer.")
        if not 1 <= jpeg_quality <= 100:
            raise ValueError("JPEG quality must be between 1 and 100.")
        if context_length is not None and (
            isinstance(context_length, bool)
            or not isinstance(context_length, int)
            or context_length < 1
        ):
            raise ValueError("Ollama context length must be a positive integer.")

        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_images = max_images
        self.image_max_side = image_max_side
        self.jpeg_quality = jpeg_quality
        self.context_length = context_length
        self.frame_selector = frame_selector or _select_frames
        # Bypass environment-configured HTTP proxies. Requests must stay on loopback.
        self._opener = build_opener(ProxyHandler({}))

    def check_available(self) -> None:
        """Raise LocalOllamaError unless the local Ollama API responds."""
        self._request_json("GET", "/api/tags")

    def analyze(self, window: AnalysisWindow) -> tuple[Finding, ...]:
        """Analyze a window and return validated findings on the movie timeline."""
        if not window.frames:
            return ()

        selected_frames = self.frame_selector(window.frames, self.max_images)
        prompt_lines = [
            f"- Frame {index}: timestamp {frame.timestamp} seconds"
            for index, frame in enumerate(selected_frames)
        ]
        user_prompt = USER_PROMPT.format(
            start=window.start,
            end=window.end,
            frame_count=len(selected_frames),
            frame_list="\n".join(prompt_lines),
        )
        encoded_images = [
            _encode_image(frame.image, self.image_max_side, self.jpeg_quality)
            for frame in selected_frames
        ]

        options: dict[str, int | float] = {"temperature": 0}
        if self.context_length is not None:
            options["num_ctx"] = self.context_length

        payload = {
            "model": self.model,
            "stream": False,
            "format": "json",
            "keep_alive": "10m",
            "options": options,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": user_prompt,
                    "images": encoded_images,
                },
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

        # The parser's evidence indices must refer to the exact image list sent
        # to Ollama, not to every frame retained by the original analysis window.
        submitted_window = replace(window, frames=tuple(selected_frames))
        try:
            return parse_analyzer_response(content, submitted_window)
        except AnalyzerResponseError as exc:
            raise LocalOllamaError(f"Ollama response failed AEyes validation: {exc}") from exc

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
    ) -> dict[str, object]:
        url = f"{self.base_url}{path}"
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(
            url,
            data=data,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            method=method,
        )
        try:
            with self._opener.open(request, timeout=self.timeout_seconds) as result:
                decoded = json.loads(result.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace").strip()
            raise LocalOllamaError(
                f"Local Ollama returned HTTP {exc.code}: {detail or exc.reason}"
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise LocalOllamaError(
                f"Could not reach local Ollama at {self.base_url}. "
                "Start Ollama and confirm its local API is available."
            ) from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LocalOllamaError("Local Ollama returned an invalid JSON response.") from exc

        if not isinstance(decoded, dict):
            raise LocalOllamaError("Local Ollama returned an unexpected JSON response.")
        return decoded


def _validate_local_url(base_url: str) -> str:
    """Accept only plain-HTTP loopback URLs; reject remote hosts and credentials."""
    parsed = urlsplit(base_url)
    if parsed.scheme != "http" or not parsed.hostname:
        raise ValueError("Ollama must use a local HTTP URL such as http://127.0.0.1:11434.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Ollama URL must not contain credentials.")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("Ollama base URL must not contain a path, query, or fragment.")

    hostname = parsed.hostname.lower()
    is_loopback = hostname == "localhost"
    try:
        is_loopback = is_loopback or ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        pass
    if not is_loopback:
        raise ValueError("Remote Ollama hosts are disabled; AEyes only supports loopback URLs.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Ollama URL contains an invalid port.") from exc

    netloc = f"[{hostname}]" if ":" in hostname else hostname
    netloc = f"{netloc}:{11434 if port is None else port}"
    return f"http://{netloc}"


def _select_frames(frames: tuple, maximum: int) -> tuple:
    """Select evenly spaced frames while preserving the first and last samples."""
    if len(frames) <= maximum:
        return tuple(frames)
    if maximum == 1:
        return (frames[len(frames) // 2],)

    last_index = len(frames) - 1
    indices = tuple(index * last_index // (maximum - 1) for index in range(maximum))
    return tuple(frames[index] for index in indices)


def _encode_image(image, max_side: int, quality: int) -> str:
    """Resize an RGB sample if needed and encode it as a base64 JPEG."""
    if image.ndim != 3 or image.shape[2] != 3 or image.dtype.name != "uint8":
        raise ValueError("Sampled images must be uint8 RGB arrays.")

    height, width = image.shape[:2]
    if width < 1 or height < 1:
        raise ValueError("Sampled images must not be empty.")

    with Image.fromarray(image) as frame:
        frame.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        frame.save(output, format="JPEG", quality=quality, optimize=True)
    return base64.b64encode(output.getvalue()).decode("ascii")
