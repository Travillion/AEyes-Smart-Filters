# Local Vision Inference v1

**Status:** Initial local inference integration

AEyes uses Ollama as a local inference server and Qwen3-VL 8B Instruct as its
initial vision-language model. Movie frames are sent only to the Ollama API on
the same computer. The AEyes adapter accepts loopback URLs only, disables
environment-configured HTTP proxies, and rejects Ollama cloud model tags. There
is no hosted API fallback.

## Requirements

- Windows with a supported NVIDIA driver.
- NVIDIA GPU with sufficient VRAM. The initial target is an RTX 4070 Ti Super
  with 16 GB VRAM.
- Ollama 0.12.7 or newer. Qwen3-VL requires this minimum version.
- Python 3.12 or newer.
- The AEyes Python dependencies, including Pillow.

## Install Ollama and the model

Install Ollama for Windows from [ollama.com/download](https://ollama.com/download).
Open PowerShell and check the installed version:

```powershell
ollama --version
```

Download the local 8B Instruct model:

```powershell
ollama pull qwen3-vl:8b-instruct
```

The Ollama library currently lists this quantized model at approximately 6.2 GB
(Q4_K_M). The initial download requires internet access; subsequent inference
requests use the locally installed model.

Confirm the model is installed:

```powershell
ollama list
```

Confirm that the Ollama server is running and the model is loaded:

```powershell
ollama ps
```

While a request is running, NVIDIA's `nvidia-smi` can be used to confirm that
the Ollama process is using GPU memory. If inference appears to be CPU-only,
check the NVIDIA driver and Ollama installation before changing AEyes settings.

Leave Ollama on its default local listener. Do not expose its API to the LAN or
the public internet.

## Install AEyes dependencies

From the repository root, with the project's virtual environment active:

```powershell
python -m pip install -e ".[dev]"
```

## Adapter defaults

The `LocalOllamaAnalyzer` defaults to:

| Setting | Default |
|---|---|
| Local API | `http://127.0.0.1:11434` |
| Model | `qwen3-vl:8b-instruct` |
| Maximum images per window | 12 |
| Maximum image dimension | 1280 pixels |
| Image encoding | JPEG, quality 90 |
| Request timeout | 600 seconds |

A window may contain many more sampled frames than the model request should
receive. The adapter therefore selects up to 12 frames at even intervals,
preserving the first and last samples. It resizes images before encoding to
limit request size and GPU memory pressure. This cap is configurable; it is an
initial performance/coverage tradeoff to evaluate with real movie samples.

The prompt includes each submitted frame's absolute movie timestamp. Evidence
indices refer to the submitted image list, and the adapter gives that exact
reduced frame list to the existing response parser. The parser then maps those
indices back to AEyes' stable sampled-frame references.

## Use from Python

```python
from aeyes.analysis import LocalOllamaAnalyzer

analyzer = LocalOllamaAnalyzer()
analyzer.check_available()

findings = analyzer.analyze(window)
```

The analyzer returns validated `Finding` objects. Ollama connectivity errors,
unexpected response shapes, and responses rejected by the AEyes contract raise
`LocalOllamaError`.

The adapter accepts only loopback HTTP addresses. Model names ending in
`-cloud` or `:cloud` are rejected. Do not configure a cloud model or change
Ollama's server configuration to route inference remotely.

## Initial validation plan

Before running a full movie:

1. Confirm Ollama reports the model in `ollama list`.
2. Confirm the model loads and GPU memory is used.
3. Run a small set of representative windows containing clear positive and
   negative examples for nudity, sexual activity, violence, and gore.
4. Review both missed detections and false positives against the v1 taxonomy.
5. Adjust frame count, image size, and prompt wording only after reviewing
   those results.

A successful API response is not proof of detection quality. The model must be
evaluated against actual AEyes examples before it is treated as production-ready.
