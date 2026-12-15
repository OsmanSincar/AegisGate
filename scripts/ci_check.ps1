[CmdletBinding()]
param(
    [string]$PythonVersion = "3.12",
    [string]$UvPath = "",
    [switch]$Offline
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $RepoRoot

$ReportPath = Join-Path $RepoRoot ".pytest-ci-report.xml"

try {
    # Enforce zero live LLM provider calls or real API keys during CI checks.
    $env:AEGISGATE_RUN_LIVE_TESTS = "0"
    $env:GEMINI_API_KEY = ""
    $env:GROQ_API_KEY = ""
    $env:OPENAI_API_KEY = ""

    if ([string]::IsNullOrWhiteSpace($UvPath)) {
        $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
        if ($null -eq $uvCmd) {
            throw "uv not found in PATH. Install uv==0.13.15 or pass -UvPath."
        }
        $UvExe = $uvCmd.Source
    }
    else {
        if (-not (Test-Path $UvPath)) {
            throw "Provided -UvPath does not exist: $UvPath"
        }
        $UvExe = $UvPath
    }

    function Invoke-Step {
        param(
            [Parameter(Mandatory = $true)][string]$Label,
            [Parameter(Mandatory = $true)][scriptblock]$Action
        )
        Write-Host "==> $Label"
        & $Action
        if ($LASTEXITCODE -ne 0) {
            throw "Step failed ($Label) with exit code $LASTEXITCODE"
        }
    }

    Invoke-Step "Verify uv.lock integrity" {
        & $UvExe lock --check --offline
    }

    Invoke-Step "Sync locked Python $PythonVersion environment" {
        if ($Offline) {
            & $UvExe sync --locked --offline --python $PythonVersion
        }
        else {
            & $UvExe sync --locked --default-index https://pypi.org/simple --python $PythonVersion
        }
    }

    Invoke-Step "Run Ruff lint" {
        & $UvExe run --locked --offline ruff check app tests infra scripts
    }

    Invoke-Step "Run Ruff format check" {
        & $UvExe run --locked --offline ruff format --check app tests infra scripts
    }

    Invoke-Step "Verify Docker Engine and Compose configuration" {
        docker info --format "Docker Engine {{.ServerVersion}}" | Out-Host
        if ($LASTEXITCODE -ne 0) {
            throw "Docker Engine is not reachable. Integration tests must not be skipped."
        }
        docker compose -f compose.yaml --profile app config -q
    }

    Invoke-Step "Run full pytest suite (unit + isolated PostgreSQL/pgvector + Redis Compose)" {
        & $UvExe run --locked --offline python -m pytest -ra --junitxml=$ReportPath
    }

    Write-Host "==> Enforce zero skipped tests"
    [xml]$junitXml = Get-Content -Raw -Path $ReportPath
    $suites = @()
    if ($junitXml.DocumentElement.Name -eq "testsuite") {
        $suites = @($junitXml.DocumentElement)
    }
    else {
        $suites = @($junitXml.SelectNodes("//testsuite"))
    }
    $totalTests = 0
    $skippedTests = 0
    $failedTests = 0
    $errorTests = 0
    foreach ($suite in $suites) {
        if ($suite.Attributes["tests"]) { $totalTests += [int]$suite.Attributes["tests"].Value }
        if ($suite.Attributes["skipped"]) { $skippedTests += [int]$suite.Attributes["skipped"].Value }
        if ($suite.Attributes["failures"]) { $failedTests += [int]$suite.Attributes["failures"].Value }
        if ($suite.Attributes["errors"]) { $errorTests += [int]$suite.Attributes["errors"].Value }
    }
    Write-Host "pytest summary: total=$totalTests skipped=$skippedTests failures=$failedTests errors=$errorTests"
    if ($totalTests -eq 0 -or $skippedTests -gt 0 -or $failedTests -gt 0 -or $errorTests -gt 0) {
        throw "Test enforcement failed: total=$totalTests skipped=$skippedTests failures=$failedTests errors=$errorTests"
    }

    Write-Host "All local CI checks passed."
}
finally {
    if (Test-Path $ReportPath) {
        Remove-Item -Force $ReportPath -ErrorAction SilentlyContinue
    }
    Pop-Location
}
