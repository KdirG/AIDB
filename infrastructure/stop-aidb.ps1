Write-Host "AIDB servisleri durduruluyor..." -ForegroundColor Yellow

# 1. Port bazli surecleri kapat (Frontend 3000, Java 8089, Redis 6379)
foreach ($port in @(3000, 8089, 6379)) {
    $conns = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conns) {
        if ($c.OwningProcess -gt 0) {
            Write-Host "[-] Port $port (PID: $($c.OwningProcess)) kapatiliyor..."
            Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
        }
    }
}

# 2. Python worker.py surecini kapat
$Workers = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
           Where-Object { $_.CommandLine -like "*worker.py*" }
foreach ($w in $Workers) {
    Write-Host "[-] Python Worker (PID: $($w.ProcessId)) kapatiliyor..."
    Stop-Process -Id $w.ProcessId -Force -ErrorAction SilentlyContinue
}

# 3. Tauri app.exe surecini kapat
Get-Process -Name "app" -ErrorAction SilentlyContinue | ForEach-Object {
    Write-Host "[-] Tauri Desktop (PID: $($_.Id)) kapatiliyor..."
    Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
}

Write-Host "[OK] Tum AIDB servisleri durduruldu." -ForegroundColor Green
