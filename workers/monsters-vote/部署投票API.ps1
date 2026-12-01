$ErrorActionPreference = "Stop"
$env:CLOUDFLARE_API_TOKEN = [System.Environment]::GetEnvironmentVariable("CLOUDFLARE_API_TOKEN", "User")
$env:TG_BOT_TOKEN = [System.Environment]::GetEnvironmentVariable("TG_BOT_TOKEN", "User")
if (-not $env:CLOUDFLARE_API_TOKEN) { throw "MISSING_CF_TOKEN" }
if (-not $env:TG_BOT_TOKEN) { throw "MISSING_TG_TOKEN" }
Write-Host ("CF token head: " + $env:CLOUDFLARE_API_TOKEN.Substring(0,8))

function Invoke-Wrangler {
    param([string]$Arguments, [string]$Stdin = $null)
    if ($Stdin) {
        return ($Stdin | cmd /c "wrangler $Arguments 2>&1" | Out-String)
    } else {
        return (cmd /c "wrangler $Arguments 2>&1" | Out-String)
    }
}

Write-Host "=== [1/5] create KV production ==="
$kvOut = Invoke-Wrangler "kv namespace create VOTES"
Write-Host $kvOut
$m = [regex]::Match($kvOut, 'id\s*=\s*"([a-f0-9]+)"')
if (-not $m.Success) { throw "no prod kv id" }
$kvId = $m.Groups[1].Value
Write-Host ("PROD_KV_ID=" + $kvId)

Write-Host "=== [2/5] create KV preview ==="
$kvPrevOut = Invoke-Wrangler "kv namespace create VOTES --preview"
Write-Host $kvPrevOut
$kvPrevId = $null
$m2 = [regex]::Match($kvPrevOut, 'preview_id\s*=\s*"([a-f0-9]+)"')
if ($m2.Success) { $kvPrevId = $m2.Groups[1].Value }
if (-not $kvPrevId) {
    $m3 = [regex]::Match($kvPrevOut, 'id\s*=\s*"([a-f0-9]+)"')
    if ($m3.Success) { $kvPrevId = $m3.Groups[1].Value }
}
if (-not $kvPrevId) { throw "no preview kv id" }
Write-Host ("PREVIEW_KV_ID=" + $kvPrevId)

Write-Host "=== [3/5] write wrangler.toml ==="
$tomlLines = @(
    'name = "stonevast-monsters-vote"',
    'main = "worker.js"',
    'compatibility_date = "2025-01-01"',
    '',
    '[[kv_namespaces]]',
    'binding = "VOTES"',
    ('id = "' + $kvId + '"'),
    ('preview_id = "' + $kvPrevId + '"'),
    '',
    '[vars]',
    'TG_CHAT_ID = "-1004425841910"'
)
$tomlText = [string]::Join("`n", $tomlLines)
[System.IO.File]::WriteAllText((Join-Path $PWD "wrangler.toml"), $tomlText, (New-Object System.Text.UTF8Encoding $false))
Write-Host "toml written"

Write-Host "=== [4/5] set TG_BOT_TOKEN secret ==="
$secretOut = Invoke-Wrangler "secret put TG_BOT_TOKEN" -Stdin $env:TG_BOT_TOKEN
Write-Host $secretOut

Write-Host "=== [5/5] deploy ==="
$deployOut = Invoke-Wrangler "deploy"
Write-Host $deployOut

$m4 = [regex]::Match($deployOut, 'https://[a-zA-Z0-9\.\-]+\.workers\.dev')
if ($m4.Success) { Write-Host ("WORKER_URL=" + $m4.Value) } else { Write-Host "WORKER_URL_NOT_FOUND" }
Write-Host "=== DONE ==="
