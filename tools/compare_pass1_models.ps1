param(
    [Parameter(Mandatory = $true)]
    [string]$Media,

    [string]$Python = "python",
    [string]$OutputRoot = "",
    [string]$OllamaUrl = "http://localhost:11434",
    [int]$SampleRate = 6,
    [ValidateSet("d3d11va", "software")]
    [string]$Decoder = "d3d11va",
    [int]$Timeout = 900
)

$ErrorActionPreference = "Stop"

$start = "60"
$end = "87"
$windowSeconds = "15"
$overlapSeconds = "3"
$models = @(
    "qwen3-vl:8b-instruct",
    "gemma4:12b"
)

$scriptRoot = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $scriptRoot "tools/run_movie_pass1.py"

if (-not (Test-Path -LiteralPath $Media -PathType Leaf)) {
    throw "Media file not found: $Media"
}
if (-not (Test-Path -LiteralPath $runner -PathType Leaf)) {
    throw "Pass 1 runner not found: $runner"
}

if ([string]::IsNullOrWhiteSpace($OutputRoot)) {
    $mediaDirectory = Split-Path -Parent (Resolve-Path -LiteralPath $Media)
    $OutputRoot = Join-Path $mediaDirectory "aeyes-model-comparison"
}
New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null

Write-Host ""
Write-Host "AEyes Pass 1 model comparison" -ForegroundColor Cyan
Write-Host "Media:       $((Resolve-Path -LiteralPath $Media).Path)"
Write-Host "Range:       $start-$end seconds"
Write-Host "Sampling:    $SampleRate fps, $Decoder"
Write-Host "Windows:     $windowSeconds seconds, $overlapSeconds seconds overlap"
Write-Host "Models:      $($models -join ', ')"
Write-Host "Output:      $OutputRoot"
Write-Host ""
Write-Host "Runs are sequential. First-use model loading is included in elapsed time." -ForegroundColor Yellow

$results = @()

foreach ($model in $models) {
    $safeModel = $model -replace '[^a-zA-Z0-9._-]', '_'
    $runId = "model-compare-$safeModel-$((Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ'))"
    $outputDirectory = Join-Path $OutputRoot $runId
    $logPath = Join-Path $OutputRoot "$runId.log"

    $arguments = @(
        $runner,
        "--media", $Media,
        "--output", $outputDirectory,
        "--run-id", $runId,
        "--model", $model,
        "--ollama-url", $OllamaUrl,
        "--timeout", "$Timeout",
        "--sample-rate", "$SampleRate",
        "--decoder", $Decoder,
        "--start", $start,
        "--end", $end,
        "--window-seconds", $windowSeconds,
        "--overlap-seconds", $overlapSeconds
    )

    Write-Host ""
    Write-Host "Starting $model ..." -ForegroundColor Cyan
    $clock = [System.Diagnostics.Stopwatch]::StartNew()

    # Python writes tracebacks to stderr on failure. With Stop as the global
    # preference, PowerShell can abort on that stderr record before this script
    # captures LASTEXITCODE or proceeds to the next model. Continue only for
    # this native-process pipeline; retain Stop for the rest of the script.
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        & $Python @arguments 2>&1 | Tee-Object -FilePath $logPath
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }

    $clock.Stop()
    $summaryPath = Join-Path $outputDirectory "run-summary.json"
    $manifestPath = Join-Path $outputDirectory "run-manifest.json"

    $summary = $null
    if (Test-Path -LiteralPath $summaryPath) {
        $summary = Get-Content -LiteralPath $summaryPath -Raw | ConvertFrom-Json
    }

    $results += [pscustomobject]@{
        Model = $model
        ExitCode = $exitCode
        WallClockSeconds = [math]::Round($clock.Elapsed.TotalSeconds, 2)
        SummaryPath = $summaryPath
        ManifestPath = $manifestPath
        LogPath = $logPath
        Summary = $summary
    }

    if ($exitCode -ne 0) {
        Write-Warning "$model exited with code $exitCode. Full output was saved to: $logPath"
    }
}

$comparison = foreach ($result in $results) {
    $timing = if ($result.Summary) { $result.Summary.timing } else { $null }
    [pscustomobject]@{
        Model = $result.Model
        ExitCode = $result.ExitCode
        WallClockSeconds = $result.WallClockSeconds
        PipelineSeconds = if ($timing) { $timing.window_processing_seconds } else { $null }
        MetadataPrepassSeconds = if ($timing) { $timing.metadata_prepass_seconds } else { $null }
        WindowsCompleted = if ($result.Summary) { $result.Summary.completed_windows } else { $null }
        Findings = if ($result.Summary) { $result.Summary.findings } else { $null }
        UncertainCandidates = if ($result.Summary) { $result.Summary.uncertain_candidates } else { $null }
        SummaryPath = $result.SummaryPath
        LogPath = $result.LogPath
    }
}

$comparisonPath = Join-Path $OutputRoot "comparison-summary.json"
$comparison | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $comparisonPath -Encoding utf8

Write-Host ""
Write-Host "Comparison summary" -ForegroundColor Green
$comparison | Format-Table Model, ExitCode, WallClockSeconds, PipelineSeconds, MetadataPrepassSeconds, WindowsCompleted, Findings, UncertainCandidates -AutoSize
Write-Host "Comparison JSON: $comparisonPath"
Write-Host ""
Write-Host "Inspect each window artifact's request_round raw_response to compare whether findings was present."
