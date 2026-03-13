# Unpack Google Takeout .zip archives into a single merged directory
# Edit the variables below before running

$TakeoutDir = "C:\Users\bbulk\Documents\takeout"      # where takeout.ps1 downloaded to
$OutputDir  = "D:\takeout"  # merged output directory

# --- End of config ---

if (-not (Test-Path $TakeoutDir)) {
    Write-Host "ERROR: Takeout directory not found: $TakeoutDir" -ForegroundColor Red
    exit 1
}

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

$archives = @(Get-ChildItem -Path $TakeoutDir -Filter *.zip)

if ($archives.Count -eq 0) {
    Write-Host "No .zip files found in $TakeoutDir" -ForegroundColor Yellow
    exit 0
}

Write-Host "Found $($archives.Count) archive(s) to unpack"
Write-Host ""

$failed = @()
$succeeded = 0

foreach ($archive in $archives) {
    Write-Host "Unpacking: $($archive.Name) ..." -NoNewline
    try {
        Expand-Archive -Path $archive.FullName -DestinationPath $OutputDir -Force
        Write-Host " OK" -ForegroundColor Green
        $succeeded++
    } catch {
        Write-Host " FAILED" -ForegroundColor Red
        Write-Host "  $_" -ForegroundColor Red
        $failed += $archive.Name
    }
}

Write-Host ""
Write-Host "--- Summary ---"
Write-Host "Unpacked: $succeeded / $($archives.Count)"

if ($failed.Count -gt 0) {
    Write-Host "Failed:" -ForegroundColor Red
    foreach ($f in $failed) {
        Write-Host "  $f" -ForegroundColor Red
    }
    exit 1
} else {
    Write-Host "All archives unpacked successfully" -ForegroundColor Green
    Write-Host "Output: $OutputDir"
}
