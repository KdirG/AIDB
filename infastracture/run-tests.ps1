$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
$PythonExe = "C:\Users\kadir\.conda\envs\my_opus_env\python.exe"
$JavaHome = "C:\Program Files\Eclipse Adoptium\jdk-17.0.15.6-hotspot"
$MvnCmd = "C:\Program Files\netbeans-26-bin\netbeans\java\maven\bin\mvn.cmd"

Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  AIDB Unified Automated Test Suite" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan

# 1. Python Intelligence Service Unit Tests
Write-Host "`n[1/4] Running Python Intelligence unit tests..." -ForegroundColor Yellow
Push-Location (Join-Path $RootDir "aidb-intelligence\intelligence-service")
try {
    & $PythonExe -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw "Python tests failed!" }
} finally {
    Pop-Location
}

# 2. Java Orchestrator JUnit & MockMvc Tests
Write-Host "`n[2/4] Running Java Orchestrator tests (H2 test profile)..." -ForegroundColor Yellow
Push-Location (Join-Path $RootDir "aidb-orchestrator\aidb-orchestrator")
try {
    $env:JAVA_HOME = $JavaHome
    & $MvnCmd test --no-transfer-progress
    if ($LASTEXITCODE -ne 0) { throw "Java tests failed!" }
} finally {
    Pop-Location
}

# 3. Frontend TypeScript Typecheck
Write-Host "`n[3/4] Running Frontend TypeScript typecheck..." -ForegroundColor Yellow
Push-Location (Join-Path $RootDir "aidb-frontend\frontend\frontend")
try {
    & .\node_modules\.bin\tsc.cmd --noEmit
    if ($LASTEXITCODE -ne 0) { throw "TypeScript typecheck failed!" }
} finally {
    Pop-Location
}

# 4. Frontend Playwright E2E Tests
Write-Host "`n[4/4] Running Frontend Playwright E2E tests..." -ForegroundColor Yellow
Push-Location (Join-Path $RootDir "aidb-frontend\frontend\frontend")
try {
    & .\node_modules\.bin\playwright.cmd test
    if ($LASTEXITCODE -ne 0) { throw "Playwright E2E tests failed!" }
} finally {
    Pop-Location
}

Write-Host "`nAll AIDB automated test suites passed!" -ForegroundColor Green
