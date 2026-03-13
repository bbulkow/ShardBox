# rclone Google Drive Takeout Downloader
# Edit the variables below before running

$RemoteName  = "gdrive"                      # rclone remote name from config
$RemotePath  = "Takeout"                     # folder in Google Drive root
$LocalPath   = "C:\Users\bbulk\Documents\takeout"        # destination on local disk
$LogFile     = "C:\Users\bbulk\Documents\takeout\rclone.log"     # log file path

rclone copy "${RemoteName}:${RemotePath}" $LocalPath `
    --drive-chunk-size 128M `
    --bwlimit 20M `
    --transfers 4 `
    --checkers 8 `
    --tpslimit 10 `
    --tpslimit-burst 10 `
    --retries 20 `
    --retries-sleep 30s `
    --low-level-retries 10 `
    --stats 30s `
    --progress `
    --log-file $LogFile `
    --log-level INFO

Write-Host ""
Write-Host "rclone exited with code $LASTEXITCODE"
if ($LASTEXITCODE -eq 0) {
    Write-Host "SUCCESS - all files synced" -ForegroundColor Green
} else {
    Write-Host "INCOMPLETE - check $LogFile for errors" -ForegroundColor Yellow
}