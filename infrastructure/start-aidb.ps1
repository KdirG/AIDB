param(
    [ValidateSet("web", "desktop")]
    [string]$Mode = "web"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$OrchestratorDir = Join-Path $ProjectRoot "aidb-orchestrator\aidb-orchestrator"
$IntelligenceDir = Join-Path $ProjectRoot "aidb-intelligence\intelligence-service"
$FrontendDir = Join-Path $ProjectRoot "aidb-frontend"

# Yerel gizli ortam degiskenlerini (.env.local - gitignored) yukle (orn. AIDB_SMTP_*)
$EnvLocalPath = Join-Path $ProjectRoot ".env.local"
if (Test-Path $EnvLocalPath) {
    Get-Content $EnvLocalPath | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
            $parts = $line.Split("=", 2)
            $k = $parts[0].Trim()
            $v = $parts[1].Trim().Trim('"').Trim("'")
            if ($k) { [Environment]::SetEnvironmentVariable($k, $v, "Process") }
        }
    }
}

function Test-PortListening {
    param([int]$Port)
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    return $null -ne $conn
}

function Wait-ForPort {
    param([int]$Port, [int]$TimeoutSeconds = 90, [string]$ServiceName)
    $elapsed = 0
    while ($elapsed -lt $TimeoutSeconds) {
        if (Test-PortListening -Port $Port) {
            Write-Host "[OK] $ServiceName hazir (Port: $Port)." -ForegroundColor Green
            return $true
        }
        Start-Sleep -Seconds 2
        $elapsed += 2
    }
    Write-Host "[UYARI] $ServiceName $TimeoutSeconds sn icinde port $Port acamadi." -ForegroundColor Yellow
    return $false
}

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "  AIDB Tek Tikla Baslatici (Mod: $($Mode.ToUpper()))" -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan

# 1. OLLAMA KONTROLU VE OTOMATIK KURULUM/BASLATMA
Write-Host "`n[1/5] Ollama kontrol ediliyor..." -ForegroundColor White
$OllamaExe = (Get-Command ollama -ErrorAction SilentlyContinue).Source
if (-not $OllamaExe) {
    $DefaultOllama = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
    if (Test-Path $DefaultOllama) { $OllamaExe = $DefaultOllama }
}

if (-not $OllamaExe) {
    Write-Host "[*] Ollama bulunamadi, winget ile otomatik kuruluyor..." -ForegroundColor Yellow
    winget install -e --id Ollama.Ollama --silent --accept-package-agreements --accept-source-agreements
    $DefaultOllama = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
    if (Test-Path $DefaultOllama) { $OllamaExe = $DefaultOllama } else { $OllamaExe = "ollama" }
}

if (-not (Test-PortListening -Port 11434)) {
    Write-Host "[*] Ollama servisi baslatiliyor..." -ForegroundColor Yellow
    Start-Process -FilePath $OllamaExe -ArgumentList "serve" -WindowStyle Hidden
    Wait-ForPort -Port 11434 -TimeoutSeconds 30 -ServiceName "Ollama" | Out-Null
} else {
    Write-Host "[OK] Ollama zaten calisiyor (Port: 11434)." -ForegroundColor Green
}

$ModelList = & $OllamaExe list 2>$null | Out-String
if ($ModelList -notmatch "qwen2\.5-coder") {
    Write-Host "[*] qwen2.5-coder:latest modeli indiriliyor (ilk acilista bir kez yapilir)..." -ForegroundColor Yellow
    & $OllamaExe pull qwen2.5-coder:latest
} else {
    Write-Host "[OK] qwen2.5-coder modeli hazir." -ForegroundColor Green
}

# 2. REDIS KONTROLU (--maxheap 100mb ile Windows 0x5AF onlemi)
Write-Host "`n[2/5] Redis kontrol ediliyor..." -ForegroundColor White
if (-not (Test-PortListening -Port 6379)) {
    $TempRedis = Get-ChildItem -Path $env:TEMP -Filter "redis-server*.exe" -Recurse -ErrorAction SilentlyContinue |
                 Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($TempRedis) {
        Write-Host "[*] Redis (--maxheap 100mb) baslatiliyor..." -ForegroundColor Yellow
        Start-Process -FilePath $TempRedis.FullName -ArgumentList "--maxheap 100mb" -WindowStyle Minimized
        Wait-ForPort -Port 6379 -TimeoutSeconds 15 -ServiceName "Redis" | Out-Null
    } else {
        Write-Host "[*] Harici Redis bulunamadi; Java Embedded Redis baslatacak." -ForegroundColor Gray
    }
} else {
    Write-Host "[OK] Redis zaten calisiyor (Port: 6379)." -ForegroundColor Green
}

# 3. JAVA ORCHESTRATOR
Write-Host "`n[3/5] Java Orchestrator kontrol ediliyor..." -ForegroundColor White
if (-not (Test-PortListening -Port 8089)) {
    $JavaHome = "C:\Program Files\Eclipse Adoptium\jdk-17.0.15.6-hotspot"
    if (-not (Test-Path $JavaHome)) { $JavaHome = $env:JAVA_HOME }
    if ($JavaHome) { $env:JAVA_HOME = $JavaHome.Trim() }

    $MvnCmd = "C:\Program Files\netbeans-26-bin\netbeans\java\maven\bin\mvn.cmd"
    if (-not (Test-Path $MvnCmd)) { $MvnCmd = "mvn" }

    $JavaLaunchCmd = "title AIDB - Java Orchestrator && cd /d `"$OrchestratorDir`" && `"$MvnCmd`" spring-boot:run -Dspring-boot.run.mainClass=com.example.BasicApplication"
    Start-Process -FilePath "cmd.exe" -ArgumentList "/k", $JavaLaunchCmd
    Wait-ForPort -Port 8089 -TimeoutSeconds 90 -ServiceName "Java Orchestrator" | Out-Null
} else {
    Write-Host "[OK] Java Orchestrator zaten calisiyor (Port: 8089)." -ForegroundColor Green
}

# 4. PYTHON INTELLIGENCE WORKER
Write-Host "`n[4/5] Python Intelligence Worker baslatiliyor..." -ForegroundColor White
Wait-ForPort -Port 6379 -TimeoutSeconds 20 -ServiceName "Redis" | Out-Null
$ExistingWorker = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
                  Where-Object { $_.CommandLine -like "*worker.py*" }
if (-not $ExistingWorker) {
    $PythonExe = "C:\Users\kadir\.conda\envs\my_opus_env\python.exe"
    if (-not (Test-Path $PythonExe)) { $PythonExe = "python" }
    Start-Process -FilePath "cmd.exe" -WorkingDirectory $IntelligenceDir -ArgumentList "/k", "title AIDB - Python Intelligence Worker && `"$PythonExe`" worker.py"
    Write-Host "[OK] Python Worker penceresi acildi." -ForegroundColor Green
} else {
    Write-Host "[OK] Python Worker zaten calisiyor." -ForegroundColor Green
}

# 5. FRONTEND (WEB VEYA TAURI DESKTOP)
Write-Host "`n[5/5] Frontend ($Mode) baslatiliyor..." -ForegroundColor White
if ($Mode -eq "desktop") {
    $VcVars = "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
    if (Test-Path $VcVars) {
        $FrontCmd = "title AIDB - Tauri Desktop && call `"$VcVars`" && cd /d `"$FrontendDir`" && npx tauri dev"
    } else {
        $FrontCmd = "title AIDB - Tauri Desktop && cd /d `"$FrontendDir`" && npx tauri dev"
    }
    Start-Process -FilePath "cmd.exe" -ArgumentList "/k", $FrontCmd
    Write-Host "[OK] Tauri Masaustu uygulamasi baslatiliyor..." -ForegroundColor Green
} else {
    if (-not (Test-PortListening -Port 3000)) {
        $FrontCmd = "title AIDB - Frontend (Next.js) && cd /d `"$FrontendDir`" && npm run dev"
        Start-Process -FilePath "cmd.exe" -ArgumentList "/k", $FrontCmd
        if (Wait-ForPort -Port 3000 -TimeoutSeconds 45 -ServiceName "Next.js Frontend") {
            Start-Process "http://localhost:3000"
        }
    } else {
        Write-Host "[OK] Frontend zaten calisiyor (Port: 3000)." -ForegroundColor Green
        Start-Process "http://localhost:3000"
    }
}

Write-Host "`nTum AIDB servisleri baslatildi!" -ForegroundColor Cyan
