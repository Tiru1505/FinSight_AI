# Restore a dump made by backup.ps1 / backup.sh. This REPLACES the current database contents.
# Usage: .\scripts\restore.ps1 backups\finsight-20261127T120000Z.dump [-ComposeFile docker-compose.prod.yml]
param([Parameter(Mandatory = $true)][string]$Dump, [string]$ComposeFile = "docker-compose.yml")
$ErrorActionPreference = "Stop"
$Dump = (Resolve-Path $Dump).Path
Set-Location (Join-Path $PSScriptRoot "..")
$ok = Read-Host "Replace the database with $Dump? Type 'restore' to continue"
if ($ok -ne "restore") { Write-Output "cancelled"; exit 1 }
$cid = (docker compose -f $ComposeFile ps -q postgres).Trim()
docker cp $Dump "${cid}:/tmp/restore.dump"
docker compose -f $ComposeFile exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --single-transaction /tmp/restore.dump; rc=$?; rm -f /tmp/restore.dump; exit $rc'
if ($LASTEXITCODE -ne 0) { throw "pg_restore failed" }
Write-Output "restored. Next: run 'finsight-docs reindex' so the vector store matches the restored documents."
