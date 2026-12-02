$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot

$names = @('DATABASE_URL', 'POSTGRES_PASSWORD', 'PYTHONPATH', 'GEMINI_ENABLED')
$environment = [System.Environment]::GetEnvironmentVariables('Process')
$previousEnvironment = @{}

foreach ($name in $names) {
    $previousEnvironment[$name] = @{
        Exists = $environment.Contains($name)
        Value = [System.Environment]::GetEnvironmentVariable($name, 'Process')
    }
}

$testDatabase = "ci_test_runner_$([guid]::NewGuid().ToString('N')).db"
$exitCode = 0
$locationPushed = $false
$primaryError = $null
$cleanupErrors = [System.Collections.Generic.List[string]]::new()

try {
    Push-Location $ProjectRoot
    $locationPushed = $true

    Write-Host "`n===== CONFIGURING TEST ENVIRONMENT =====" -ForegroundColor Cyan
    $env:DATABASE_URL = "sqlite:///./$testDatabase"
    $env:POSTGRES_PASSWORD = "ci-test-only"
    $env:PYTHONPATH = "."
    $env:GEMINI_ENABLED = "false"
    Write-Host "Test database: $testDatabase" -ForegroundColor DarkGray

    Write-Host "`n===== APPLYING DATABASE MIGRATIONS =====" -ForegroundColor Cyan
    python -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw "Database migrations failed: $LASTEXITCODE" }

    Write-Host "`n===== PREPARING TEST DATABASE =====" -ForegroundColor Cyan
    python tests/ci_setup.py
    if ($LASTEXITCODE -ne 0) { throw "Database preparation failed: $LASTEXITCODE" }

    Write-Host "`n===== CHECKING PYTHON COMPILATION =====" -ForegroundColor Cyan
    python -m compileall -q app
    if ($LASTEXITCODE -ne 0) { throw "Python compilation failed: $LASTEXITCODE" }

    Write-Host "`n===== RUNNING REGRESSION TESTS =====" -ForegroundColor Cyan
    python -m pytest -q tests --ignore-glob=*.backup_*.py
    if ($LASTEXITCODE -ne 0) { throw "Regression tests failed: $LASTEXITCODE" }
}
catch {
    $primaryError = $_
    $exitCode = 1
}
finally {
    foreach ($name in $names) {
        try {
            $snapshot = $previousEnvironment[$name]
            if ($snapshot.Exists) {
                [System.Environment]::SetEnvironmentVariable($name, $snapshot.Value, 'Process')
            }
            else {
                [System.Environment]::SetEnvironmentVariable($name, $null, 'Process')
            }
        }
        catch {
            $cleanupErrors.Add("Не удалось восстановить $name`: $($_.Exception.Message)")
        }
    }

    if ($testDatabase -match '^ci_test_runner_[0-9a-f]{32}\.db$') {
        foreach ($suffix in @('', '-wal', '-shm', '-journal')) {
            $file = Join-Path $ProjectRoot "$testDatabase$suffix"
            try {
                if (Test-Path -LiteralPath $file -PathType Leaf) {
                    Remove-Item -LiteralPath $file -Force -ErrorAction Stop
                }
            }
            catch {
                $cleanupErrors.Add("Не удалось удалить временный файл $file`: $($_.Exception.Message)")
            }
        }
    }

    if ($locationPushed) {
        try { Pop-Location -ErrorAction Stop }
        catch { $cleanupErrors.Add("Не удалось восстановить рабочую директорию: $($_.Exception.Message)") }
    }
}

if ($primaryError) {
    Write-Host "`n===== CHECK FAILED =====" -ForegroundColor Red
    Write-Host $primaryError.Exception.Message -ForegroundColor Red
}

if ($cleanupErrors.Count -gt 0) {
    foreach ($message in $cleanupErrors) { Write-Warning $message }
    $exitCode = 1
}

if ($exitCode -eq 0) {
    Write-Host "`n===== ALL CHECKS PASSED =====" -ForegroundColor Green
}

exit $exitCode
