<#
.SYNOPSIS
    Validate the OpsMesh project end to end (fixed 2.2 version).
.DESCRIPTION
    OpsMesh 2.2 fix for the 2.1 failure: the old Test script ran pytest from
    the ZIP extraction folder instead of the project root, so pytest
    collected the package's partial copy of tests/ and failed with
    "ModuleNotFoundError: No module named 'opsmesh'". This version:

      - Push-Location $ProjectRoot before EVERY phase (pytest, evals, boot)
      - installs the package itself (pip install -e .) so `import opsmesh`
        works no matter how pytest is invoked
      - runs the boot smoke against the real project

    Phases:
      1. Environment  - creates .venv if missing, installs requirements + the
                        package itself (editable).
      2. Test suite   - the full pytest suite (880+ tests, mock providers,
                        no network needed).
      3. Eval suite   - the 32-scenario behavioral eval.
      4. Boot smoke   - boots uvicorn on a scratch port, checks /health,
                        creates a lead source, POSTs a lead through its
                        public hook URL, lists it, checks /stats and
                        /email/status, then stops the server.

    Exit code 0 only if every phase passes.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\scripts\ps\Test-OpsMesh.ps1 -ProjectRoot "C:\Users\Muler\Desktop\git repositories\OPSMESH"
#>

param(
    [string]$ProjectRoot = "",
    [int]$Port = 8771
)

$ErrorActionPreference = "Stop"

function Write-Step([string]$msg)  { Write-Host "[test] $msg" -ForegroundColor Cyan }
function Write-Ok([string]$msg)    { Write-Host "[ok]   $msg" -ForegroundColor Green }
function Write-Fail([string]$msg)  { Write-Host "[FAIL] $msg" -ForegroundColor Red }

function Test-NonEmpty([string]$s) { return ($null -ne $s) -and ($s.Trim().Length -gt 0) }

# --------------------------------------------------------- 0. find project --
if (-not (Test-NonEmpty $ProjectRoot)) {
    $ProjectRoot = "C:\Users\Muler\Desktop\git repositories\OPSMESH"
}
if (-not (Test-Path -LiteralPath $ProjectRoot)) {
    $cwd = (Get-Location).Path
    if ((Test-Path -LiteralPath (Join-Path $cwd "opsmesh\api\app.py")) -and
        (Test-Path -LiteralPath (Join-Path $cwd "requirements.txt"))) {
        $ProjectRoot = $cwd
    } else {
        Write-Fail "Project root '$ProjectRoot' not found. Pass -ProjectRoot."
        exit 1
    }
}
$venvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
Write-Step "Project root: $ProjectRoot"

# --------------------------------------------------------- 1. environment --
if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Step "Creating virtual environment (.venv)..."
    $py = Get-Command python -ErrorAction SilentlyContinue
    $pyArgs = @("-m", "venv", (Join-Path $ProjectRoot ".venv"))
    if ($null -ne $py) {
        & $py.Source @pyArgs | Out-Null
    } else {
        $pyl = Get-Command py -ErrorAction SilentlyContinue
        if ($null -eq $pyl) {
            Write-Fail "python not found on PATH. Install Python 3.11+ from python.org (add to PATH) and re-run."
            exit 1
        }
        & $pyl.Source "-3" @pyArgs | Out-Null
    }
    if (-not (Test-Path -LiteralPath $venvPython)) {
        Write-Fail ".venv was not created (python may be the Windows Store stub - install real Python from python.org)."
        exit 1
    }
    Write-Ok "Created .venv"
} else {
    Write-Ok ".venv exists"
}

Write-Step "Installing dependencies (first run can take a few minutes)..."
# 2.2: run everything from the PROJECT ROOT (the 2.1 bug fix)
Push-Location $ProjectRoot
try {
    & $venvPython -m pip install --disable-pip-version-check --quiet -r requirements.txt -r requirements-dev.txt
    if ($LASTEXITCODE -ne 0) { Write-Fail "pip install failed."; exit 1 }

    # 2.2: install the package itself so `import opsmesh` always works
    & $venvPython -m pip install --disable-pip-version-check --quiet -e .
    if ($LASTEXITCODE -ne 0) { Write-Fail "pip install -e . failed."; exit 1 }
    Write-Ok "Dependencies + package installed"

    # ------------------------------------------------------- 2. test suite --
    Write-Step "Running the full test suite (mock providers, no network)..."
    & $venvPython -m pytest -q
    $testsExit = $LASTEXITCODE
    if ($testsExit -ne 0) {
        Write-Fail "pytest failed (exit $testsExit). Scroll up for the failing tests."
        exit 1
    }
    Write-Ok "Test suite passed"

    # ------------------------------------------------------- 3. eval suite --
    Write-Step "Running the 32-scenario eval suite..."
    & $venvPython -m opsmesh.eval.runner
    $evalExit = $LASTEXITCODE
    if ($evalExit -ne 0) { Write-Fail "Eval suite failed (exit $evalExit)."; exit 1 }
    Write-Ok "Eval suite passed (32/32)"
} finally {
    Pop-Location
}

# ------------------------------------------------------- 4. boot smoke ------
Write-Step "Boot smoke: starting uvicorn on port $Port..."
$server = $null
$stamp2 = (Get-Date -Format "yyyyMMddHHmmss")
$stdoutLog = Join-Path $env:TEMP ("opsmesh-smoke-out-" + $stamp2 + ".log")
$stderrLog = Join-Path $env:TEMP ("opsmesh-smoke-err-" + $stamp2 + ".log")
try {
    Push-Location $ProjectRoot
    try {
        $server = Start-Process -FilePath $venvPython `
            -ArgumentList @("-m", "uvicorn", "opsmesh.api.app:create_app", "--factory", "--port", "$Port", "--host", "127.0.0.1") `
            -PassThru -NoNewWindow -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog
    } finally {
        Pop-Location
    }

    $healthy = $false
    $base = "http://127.0.0.1:$Port"
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $h = Invoke-RestMethod -Uri "$base/api/v1/health" -TimeoutSec 3
            if ($h.status) { $healthy = $true; break }
        } catch { }
        if ($server.HasExited) { break }
    }
    if (-not $healthy) {
        Write-Fail "Server did not become healthy. Log tail:"
        if (Test-Path -LiteralPath $stderrLog) { Get-Content -LiteralPath $stderrLog -Tail 30 }
        if (Test-Path -LiteralPath $stdoutLog) { Get-Content -LiteralPath $stdoutLog -Tail 20 }
        exit 1
    }
    Write-Ok "GET /api/v1/health -> $($h.status)"

    # Lead sources end-to-end smoke: create -> ingest via public hook -> list
    $srcName = "smoke-" + (Get-Date -Format "HHmmss")
    $src = Invoke-RestMethod -Method Post -Uri "$base/api/v1/lead-sources" `
        -ContentType "application/json" -Body (@{ name = $srcName; kind = "form" } | ConvertTo-Json)
    Write-Ok "POST /api/v1/lead-sources -> created '$($src.name)' (token $($src.token.Substring(0,8))...)"

    $leadBody = @{
        company = "Smoke Test Co"; contact_email = "smoke@opsmesh.example"
        submission_id = ("smoke-" + [guid]::NewGuid().ToString("N").Substring(0, 10))
    } | ConvertTo-Json
    $ing = Invoke-RestMethod -Method Post -Uri "$base/api/v1/hooks/lead/$($src.token)" `
        -ContentType "application/json" -Body $leadBody
    if ($ing.status -ne "accepted" -or -not $ing.lead_id) {
        Write-Fail "Hook ingest returned: $($ing | ConvertTo-Json -Compress)"; exit 1
    }
    Write-Ok "POST /api/v1/hooks/lead/<token> -> accepted, lead $($ing.lead_id.Substring(0,10))..."

    $leads = Invoke-RestMethod -Uri "$base/api/v1/leads?limit=5"
    $seen = $false
    foreach ($l in @($leads.leads)) { if ($l.id -eq $ing.lead_id) { $seen = $true } }
    if (-not $seen) { Write-Fail "Ingested lead not visible in /api/v1/leads"; exit 1 }
    Write-Ok "GET /api/v1/leads -> the new lead is listed"

    # Portal test button smoke
    $t = Invoke-RestMethod -Method Post -Uri "$base/api/v1/lead-sources/$($src.id)/test" -ContentType "application/json" -Body "{}"
    if ($t.status -ne "accepted") { Write-Fail "Test-lead endpoint returned $($t | ConvertTo-Json -Compress)"; exit 1 }
    Write-Ok "POST /api/v1/lead-sources/{id}/test -> accepted (test lead queued)"

    # 2.2: stats + email status surfaces
    $stats = Invoke-RestMethod -Uri "$base/api/v1/stats"
    if ($null -eq $stats.leads) { Write-Fail "/api/v1/stats missing leads block"; exit 1 }
    Write-Ok "GET /api/v1/stats -> leads=$($stats.leads.total), runs=$($stats.runs.total)"

    $emailStatus = Invoke-RestMethod -Uri "$base/api/v1/email/status"
    if ($null -eq $emailStatus.provider_effective) { Write-Fail "/api/v1/email/status malformed"; exit 1 }
    Write-Ok "GET /api/v1/email/status -> provider=$($emailStatus.provider_effective), real=$($emailStatus.real_delivery)"

    Write-Ok "BOOT SMOKE PASSED (health + lead sources + public hook + ingest + list + stats + email status)"
    exit 0
} catch {
    Write-Fail "Smoke failed: $($_.Exception.Message)"
    if (Test-Path -LiteralPath $stderrLog) { Get-Content -LiteralPath $stderrLog -Tail 30 }
    if (Test-Path -LiteralPath $stdoutLog) { Get-Content -LiteralPath $stdoutLog -Tail 20 }
    exit 1
} finally {
    if ($null -ne $server -and -not $server.HasExited) {
        try { Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue } catch { }
    }
}
