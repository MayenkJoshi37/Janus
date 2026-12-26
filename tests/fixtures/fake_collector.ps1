param(
    [string]$Mode = "ok"
)

$rawInput = [Console]::In.ReadToEnd()
$req = $rawInput | ConvertFrom-Json
$cid = $req.collector_id
$now = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")

switch ($Mode) {
    "crash" {
        [Console]::Error.WriteLine("boom from powershell plugin")
        exit 2
    }
    "bad_json" {
        Write-Output "not valid json {{"
        exit 0
    }
    "wrong_id" {
        $resp = @{
            schema_version = "1"
            collector_id = "impostor"
            emitted_at = $now
            health = "ok"
            items = @()
        }
        Write-Output ($resp | ConvertTo-Json -Depth 6 -Compress)
        exit 0
    }
    "error" {
        $resp = @{
            schema_version = "1"
            collector_id = $cid
            emitted_at = $now
            health = "error"
            error = "upstream 503"
            items = @()
        }
        Write-Output ($resp | ConvertTo-Json -Depth 6 -Compress)
        exit 0
    }
    "timeout" {
        Start-Sleep -Seconds 10
        exit 0
    }
    "oversize" {
        $blob = "A" * 5000
        Write-Output $blob
        exit 0
    }
    "check_env" {
        $allowedPresent = [bool]$env:PLUGIN_TOKEN
        $leakedPresent = [bool]$env:UNRELATED_SECRET
        $resp = @{
            schema_version = "1"
            collector_id = $cid
            emitted_at = $now
            health = "ok"
            next_cursor = @{ checked = $true }
            items = @(
                @{
                    id = "env-check-1"
                    op = "upsert"
                    kind = "external_event"
                    title = "env allowed=$allowedPresent leaked=$leakedPresent"
                    summary = "env isolation probe"
                    timestamp = $now
                    tags = @("external")
                    priority_hint = 3
                }
            )
        }
        Write-Output ($resp | ConvertTo-Json -Depth 6 -Compress)
        exit 0
    }
    default {
        $prevSeq = 0
        if ($req.cursor -and $req.cursor.PSObject.Properties["seq"]) {
            $prevSeq = [int]$req.cursor.seq
        }
        $nextSeq = $prevSeq + 1
        $items = @()
        if ($prevSeq -lt 1) {
            $items = @(
                @{
                    id = "ps-item-1"
                    op = "upsert"
                    kind = "external_event"
                    title = "Hello from PowerShell collector"
                    summary = "Non-Python plugin emitted seq=$nextSeq"
                    timestamp = $now
                    tags = @("external", "powershell")
                    priority_hint = 4
                }
            )
        }
        $resp = @{
            schema_version = "1"
            collector_id = $cid
            emitted_at = $now
            health = "ok"
            next_cursor = @{ seq = $nextSeq }
            items = $items
        }
        Write-Output ($resp | ConvertTo-Json -Depth 6 -Compress)
        exit 0
    }
}
