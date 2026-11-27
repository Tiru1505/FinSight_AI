# Back up the FinSight Postgres database (Windows). See backup.sh for details.
# Usage: .\scripts\backup.ps1 [-ComposeFile docker-compose.prod.yml]
param([string]$ComposeFile = "docker-compose.yml", [int]$Keep = 14)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
New-Item -ItemType Directory -Force backups | Out-Null
$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$out = "backups/finsight-$stamp.dump"
# Dump inside the container, then copy out: PowerShell 5.1 pipes would corrupt binary output.
docker compose -f $ComposeFile exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --no-owner -f /tmp/finsight.dump'
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed" }
$cid = (docker compose -f $ComposeFile ps -q postgres).Trim()
docker cp "${cid}:/tmp/finsight.dump" $out
docker compose -f $ComposeFile exec -T postgres rm -f /tmp/finsight.dump
Write-Output ("wrote {0} ({1:N1} MB)" -f $out, ((Get-Item $out).Length / 1MB))
Get-ChildItem backups -Filter "finsight-*.dump" | Sort-Object LastWriteTime -Descending | Select-Object -Skip $Keep | Remove-Item
