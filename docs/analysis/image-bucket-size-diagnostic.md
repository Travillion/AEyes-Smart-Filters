# Pass 1 image bucket-size diagnostic

This diagnostic compares different initial image-bucket sizes using the
actual Pass 1 v3 system prompt, user prompt, and target/context manifest.
It is benchmark-only: it does not change the production image cap, window
planner, movie manifest, or any existing run.

## What it tests

Default bucket sizes are 4, 8, 12, 16, 20, and 24 attached images. Two context
images are held constant, so the target counts are 2, 6, 10, 14, 18, and 22.
The exact same movie interval and candidate-frame pool are used for every
bucket size. Target frames are selected with a nested, temporally spread
strategy: every smaller bucket's target frames are retained in larger buckets,
and new frames are added in the largest temporal gaps. The final two sampled
frames are held out as context.

For each request the script records:

- Wall-clock request duration.
- Ollama total, load, prompt-evaluation, and generation durations.
- Prompt and generation token counts reported by Ollama.
- Approximate base64 image payload size.
- Whether the response passes the strict Pass 1 v3 parser.
- Number of returned target records and qualifying/suspicious category
  assessments.
- The exact contact sheet and raw model response for manual comparison.

The script sends requests sequentially and rotates bucket order across repeats.
It uses software decoding for this isolated diagnostic and only contacts the
loopback Ollama API. It does not invoke a cloud service.

## Run

From the repository root with the project's virtual environment active:

    python tools/diagnose_image_bucket_sizes.py --help

Example using an SDR test segment:

    python tools/diagnose_image_bucket_sizes.py --media "E:\Movies\Ant-Man\Marvel's Ant-Man - Lossless.mkv" --start 60 --duration 15 --sample-rate 4 --model gemma4:12b --repeats 2

The default output directory is a timestamped folder under test-results.
You can choose another directory with --output.

For a shorter run:

    python tools/diagnose_image_bucket_sizes.py --media "E:\Movies\Ant-Man\Marvel's Ant-Man - Lossless.mkv" --start 60 --duration 15 --sample-rate 4 --model gemma4:12b --repeats 1 --bucket-sizes 8,12,16,20

If the largest bucket cannot be filled from the decoded candidates, increase
--duration or --sample-rate. Keep both identical when comparing runs.

## Interpretation

Use the results in three separate ways:

1. Capacity / reliability: look for timeouts, empty responses, malformed
   responses, or strict-parser failures as bucket size grows.
2. Inference cost: compare warm total_duration_ms, prompt_eval_count,
   and eval_duration_ms. Keep load_duration_ms separate because the first
   request may include model loading.
3. Detection behavior: compare contact sheets and raw responses. A larger
   bucket is useful only if it contributes meaningful temporal coverage or
   improves category assessments without causing missed target records or
   degraded explanations.

A single movie segment cannot establish detection accuracy. Run the same bucket
matrix on several known SDR segments: a clean/ordinary scene, a known nudity
segment, and a known violence/gore segment. Keep the model, sampling rate,
window, context count, image dimensions, and JPEG quality fixed across each
matrix. Compare raw responses and contact sheets manually; do not interpret
higher qualifying/suspicious counts as automatically better.

The benchmark intentionally tests initial attached-image capacity only.
Pass 1 v3 follow-up extraction is a separate model turn and should be measured
as a separate experiment rather than counted as extra images in this bucket.
