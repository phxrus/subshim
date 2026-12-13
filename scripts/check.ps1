<#
check.ps1 - one-command verification gate for Windows (make check equivalent).

Runs, in order, and stops at the first failure, printing the exit status of
every step:

  1. uv run ruff check .
  2. uv run ruff format --check .
  3. uv run mypy .
  4. uv run pytest -q
  5. uv run pytest -m conformance -q

The conformance selector is wired by item 154. Until then it matches no
tests, which is reported as a visible warning instead of a failure so the
gap is not hidden.

Works on Windows PowerShell 5.1 and PowerShell 7.
#>

$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "check.ps1: 'uv' was not found on PATH; install uv (https://docs.astral.sh/uv/) and retry" -ForegroundColor Red
    Pop-Location
    exit 1
}

# Keep tool output deterministic. rich (CLI help/version) emits ANSI styling
# whenever stdout is a terminal, which makes tests/test_cli.py's version
# assertion fail on any interactive run; NO_COLOR plus TERM=dumb disable that
# (NO_COLOR alone keeps rich's bold escapes). An explicit FORCE_COLOR always
# wins.
if (-not $env:FORCE_COLOR) {
    $env:NO_COLOR = "1"
    $env:TERM = "dumb"
}

$steps = @(
    @{ Name = "ruff check"; Arguments = @("run", "ruff", "check", ".") }
    @{ Name = "ruff format --check"; Arguments = @("run", "ruff", "format", "--check", ".") }
    @{ Name = "mypy"; Arguments = @("run", "mypy", ".") }
    @{ Name = "pytest -q"; Arguments = @("run", "pytest", "-q") }
    @{ Name = "pytest -m conformance -q"; Arguments = @("run", "pytest", "-m", "conformance", "-q") }
)

foreach ($step in $steps) {
    Write-Host ""
    Write-Host "==> $($step.Name)"
    & uv $step.Arguments
    $exitCode = $LASTEXITCODE
    Write-Host "==> $($step.Name): exit $exitCode"
    if ($step.Name -like "*conformance*" -and $exitCode -eq 5) {
        Write-Warning "uv run pytest -m conformance -q selected no tests yet; item 154 makes this selector meaningful."
        continue
    }
    if ($exitCode -ne 0) {
        Write-Host ""
        Write-Host "check.ps1: FAILED at step '$($step.Name)' (exit $exitCode)" -ForegroundColor Red
        Pop-Location
        exit $exitCode
    }
}

Write-Host ""
Write-Host "check.ps1: all steps passed" -ForegroundColor Green
Pop-Location
exit 0
