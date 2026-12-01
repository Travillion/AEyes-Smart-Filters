# Local Iterative Vision Inference v2

**Status:** Local Ollama adapter for the provider-independent iterative pipeline

The v2 adapter is separate from the existing v1 `LocalOllamaAnalyzer`. It uses
the same loopback-only Ollama transport, model defaults, image normalization,
and JPEG encoding, but follows the v2 response contract.

## Evidence handling

The iterative pipeline selects up to 12 initial images and can add up to four
more across no more than two request rounds. The adapter sends every frame in
the supplied `AnalysisWindow`, in exactly the supplied order. It does not
resample, reorder, or silently discard accumulated evidence. The maximum is
16 images per window assessment.

Frame indices in the model response refer to zero-based positions in the exact
image list sent in that call. The adapter returns raw response text;
`analyze_windows_iteratively` validates it against the strict v2 parser and
maps frame indices to AEyes frame references. The diagnostic runner preserves
the exact raw model response for every round and saves a contact sheet of the
exact submitted images.

The pipeline also supplies the primary-region boundary, successor existence, remaining image budget, and request round. The model first reasons across the complete ordered sequence, using temporal context to interpret ambiguous frames; it must not treat the images as unrelated or require each one to be independently conclusive. It then attributes confirmed evidence to the specific frames where qualifying content is actually visible. Context can clarify a frame, but it does not make neighboring or later frames evidence by association. Scene continuity must never propagate a finding across a cutaway or after the qualifying content is no longer visible.

The model must not infer event intervals, durations, or start/end times. Frames in the handoff region are deferred to the successor; the final window never defers. Ambiguous but suggestive frames should trigger a targeted request_more response when budget remains.

## Local-only behavior

The adapter inherits the v1 transport restrictions: plain HTTP loopback URLs
only, no environment-configured HTTP proxy, and no Ollama cloud model tags.
There is no hosted API fallback.

## Use

```python
from aeyes.analysis import (
    LocalOllamaIterativeAnalyzer,
    analyze_windows_iteratively,
)

analyzer = LocalOllamaIterativeAnalyzer()
analyzer.check_available()
result = analyze_windows_iteratively(windows, analyzer, frame_provider)
```

The additional-frame provider is supplied separately. The analyzer cannot
access the movie file, invoke FFmpeg, or control decoding.

## Additional-frame extraction

`PyAVAdditionalFrameProvider` is the first concrete provider for the
iterative pipeline. It accepts only validated `FrameRequest` objects from the
pipeline; the analyzer itself has no media-file or decoder access.

- A timestamp request selects the first decoded frame at or after that time.
- A range request selects the requested number of frames at evenly spaced
  targets across the half-open range.
- Returned frames retain both requested and actual movie timestamps.
- The provider fails explicitly if it cannot return the exact requested count,
  if timestamps fall outside the requested range, or if a frame falls outside
  the owning analysis window.

This initial sparse-extraction implementation uses PyAV's software decoder as
the correctness reference. It does not yet provide D3D11VA/NVDEC parity or the
HDR/SDR normalization performed by the hardware sampling path. Keep initial
and additional evidence on the same software-decoding path during integration
tests, and use SDR test clips for now. Do not use this provider for HDR movie
analysis yet. Hardware-decoder parity and consistent color normalization are
required before enabling mixed-decoder production runs.

Example:

```python
from aeyes.analysis import (
    LocalOllamaIterativeAnalyzer,
    PyAVAdditionalFrameProvider,
    analyze_windows_iteratively,
)

analyzer = LocalOllamaIterativeAnalyzer()
provider = PyAVAdditionalFrameProvider("path/to/movie.mkv")
result = analyze_windows_iteratively(windows, analyzer, provider)
```


## Detection versus temporal refinement

Pass 1 identifies specific frames containing visible objectionable content or suspicious frames requiring review. It does not estimate duration. Pass 2 will expand around those frame timestamps at higher temporal resolution to establish exact exposure boundaries for EDL output. Do not interpret adjacent detections as proof of continuous exposure.
