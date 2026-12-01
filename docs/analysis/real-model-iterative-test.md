# Real-model iterative inference test

This is an opt-in diagnostic for the v2 iterative analysis pipeline. It runs
one selected movie window through the local Ollama vision model and prints
whether the model asks for more evidence, exactly what it requests, and its
stated reason. Detection is frame-level: the model identifies individual
frames with visible content or suspicious clues and never estimates scene
start/end times or duration. The diagnostic saves contact sheets of the exact
frames submitted to each model round and preserves each unmodified raw model response in the JSON report.

## Safety and scope

- Uses the local Ollama API at http://127.0.0.1:11434 by default.
- Defaults to gemma4:12b for the controlled experiment.
- Does not upload movie frames or use a cloud fallback.
- Uses PyAV software decoding for both initial and additional frames.
- Intended for SDR test material only. Sparse additional-frame extraction
  does not yet have the HDR/SDR normalization or hardware-decoder parity
  required for HDR testing.
- Runs one final 15-second-or-shorter window. Since it is treated as the final
  window, its full duration is primary and it will not return a handoff defer.
- Does not change the production Qwen3-VL default or the existing v1 analyzer.

## Start Ollama

In a separate PowerShell window, start Ollama using the environment that has
worked for the local Gemma test:

    $env:OLLAMA_VULKAN = "0"
    $env:OLLAMA_FLASH_ATTENTION = "0"
    $env:OLLAMA_CONTEXT_LENGTH = "32768"
    & "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" serve

Leave that window running. In another PowerShell window, confirm the model is
available:

    ollama ps
    ollama list

## Run a test

First, from the repository root with the virtual environment active, verify
that the script starts and displays its options:

    python tools/run_iterative_inference.py --help

Then replace the example movie path below with the actual local file path.
This example also saves the evidence images sent to Gemma:

    python tools/run_iterative_inference.py --media "D:\Movies\Deja Vu (2006).mkv" --start 2379.0505 --duration 15 --model gemma4:12b --report "test-results\deja-vu-iterative.json" --evidence-dir "test-results\deja-vu-evidence"

The selected window is [2379.0505, 2394.0505) seconds, matching the earlier
Deja Vu shower-scene investigation.

Other previously examined SDR test windows can be run separately:

| Movie / scene | Suggested window start | Duration |
|---|---:|---:|
| Jaws beach scene | 166.007 | 15 s |
| Edge of Tomorrow scene | 892 | 15 s |
| Robin Hood (2010) scene | 607 | 15 s |
| Adrift first scene | 3447.370 | 15 s |
| Adrift second scene | 3464.425 | 15 s |

Use one command per window, changing --start and --media as appropriate.
The paths above are examples of test windows, not guarantees that the model
will request additional evidence or return a finding.

## Evidence contact sheets

When --evidence-dir is supplied, the diagnostic writes one PNG contact sheet
per model round. Each sheet contains the exact accumulated frames passed to
that round's Ollama request—not every decoded candidate frame. Each thumbnail
is labeled with its evidence index, actual movie timestamp, and source image
dimensions. If the model requests more frames, the next round's sheet includes
the original frames plus the newly extracted frames.

The JSON report lists the generated contact-sheet paths under
evidence_contact_sheets. The images remain on the local machine and are not
uploaded. Without --evidence-dir, no image files are written.

## What the console trace shows

For every model turn, the script prints:

- The number and timestamps of images supplied to the model.
- Remaining image budget and request-round count.
- The model's decision: complete, request_more, uncertain, or defer.
- For every request_more response, the exact requested timestamp or range,
  requested frame count, and the model's reason text.
- For each extraction, requested timestamp, actual decoded timestamp, and
  timestamp offset.
- Final frame-level findings, review candidates, and deferred observations, with exact frame indices and timestamps.

If the model returns complete on its first turn, the trace explicitly shows
that no additional frames were requested. If it asks for more, the request
reason is printed before extraction.

The optional JSON report records the exact raw model response for every
round, model decisions, requests, extraction timestamps, contact-sheet paths,
and final frame-level outcome. It does not embed movie images.

## Initial test configuration

The default 6 fps software sampling supplies a denser candidate set to the
pipeline. The pipeline then selects its initial 12 images. The model can request
up to four additional images across at most two request rounds. Every
reassessment receives all accumulated images, not only the newly extracted
ones.


## Interpreting detection results

A confirmed finding must cite only frames where qualifying content is directly visible. Suggestive silhouettes, obscured shapes, and other inconclusive clues should trigger a targeted request_more response when useful budget remains; otherwise they belong in uncertain candidates for human review. Later cutaways or shots where the subject is no longer visible must not inherit the earlier frame's finding. The later temporal-refinement pass—not this diagnostic—will determine exact exposure boundaries.
