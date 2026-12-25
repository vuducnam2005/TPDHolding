<#
.SYNOPSIS
    TANPHAT ONE — Guarded Two-Environment Operations Controller (PAC-PC / server-pc).
    Supports: status, backup, deploy-dev, release-prod, refresh-dev, rollback.

.DESCRIPTION
    Enforces strict physical & logical separation between:
      - PRODUCTION (https://tpdholding.vn -> 127.0.0.1:8069, C:\TANPHAT-prod, DB tp_tanphat_dev on tp-postgres:5433)
      - DEV/REVIEW (http://127.0.0.1:8079 [internal loopback], C:\TANPHAT-dev + C:\Projects\TANPHAT-ONE, DB tp_tanphat_review on tp-dev-postgres:5434)
    Never logs secrets. Blocks cross-environment contamination.
#>
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet('status', 'backup', 'deploy-dev', 'release-prod', 'refresh-dev', 'rollback')]
    [string]$Command,

    [ValidateSet('prod', 'dev')]
    [string]$Target = 'dev',

    [string]$Ref = 'origin/dev',
    [string]$ReleaseTag = '',
    [string]$CommitSha = '',
    [string]$ApprovedBy = '',
    [string]$Modules = '',
    [string]$InstallModules = '',
    [string]$DumpPath = '',
    [switch]$AnonymizePii,

    [ValidateSet('app', 'config', 'data')]
    [string]$Mode = 'app',
    [string]$ToRelease = '',
    [string]$FromBackup = '',
    [string]$ConfirmDataLoss = ''
)

$ErrorActionPreference = 'Continue'

$PROD_ROOT = 'C:\TANPHAT-prod'
$DEV_ROOT  = 'C:\TANPHAT-dev'
$DEV_REPO  = 'C:\Projects\TANPHAT-ONE'
$BK_BASE   = 'C:\TANPHAT-backups'
$env:DOCKER_BUILDKIT = '0'

function Write-Banner([string]$EnvName, [string]$Action) {
    Write-Host "=========================================================="
    Write-Host " TANPHAT ONE OPS :: TARGET = [$EnvName] :: ACTION = $Action"
    Write-Host " Timestamp: $((Get-Date).ToString('o'))"
    Write-Host "=========================================================="
}

function Test-HealthUrl([string]$Url) {
    try {
        $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 5
        return @{ ok = ($r.StatusCode -eq 200); status = $r.StatusCode; env = $r.Headers['X-TP-Env']; release = $r.Headers['X-TP-Release']; body = $r.Content }
    } catch {
        return @{ ok = $false; status = 0; error = $_.Exception.Message }
    }
}

function Wait-OriginHealthy([string]$Url, [int]$MaxAttempts = 40) {
    for ($i = 0; $i -lt $MaxAttempts; $i++) {
        $h = Test-HealthUrl $Url
        if ($h.ok) { return $h }
        Start-Sleep -Seconds 1
    }
    throw "Healthcheck failed at $Url after $MaxAttempts seconds."
}

function Invoke-EnvBackup([string]$EnvTarget) {
    Write-Banner $EnvTarget.ToUpper() "BACKUP"
    $ts = (Get-Date).ToString('yyyyMMddTHHmmss')
    $outDir = Join-Path $BK_BASE "$EnvTarget-env\$ts"
    $privDir = Join-Path $outDir "private"
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null
    New-Item -ItemType Directory -Path $privDir -Force | Out-Null
    icacls (Join-Path $BK_BASE "$EnvTarget-env") /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" "$($env:USERNAME):(OI)(CI)F" | Out-Null

    if ($EnvTarget -eq 'prod') {
        $odooContainer = 'tp-prod-odoo'
        $pgContainer   = 'tp-postgres'
        $pgUser        = 'tp_odoo'
        $dbName        = 'tp_tanphat_dev'
        $fsParent      = Join-Path $PROD_ROOT 'data\filestore'
        $healthUrl     = 'http://127.0.0.1:8069/web/health'
        if (Test-Path (Join-Path $PROD_ROOT '.env')) { Copy-Item (Join-Path $PROD_ROOT '.env') (Join-Path $privDir 'dot-env') -Force }
        if (Test-Path (Join-Path $PROD_ROOT 'config\odoo.conf')) { Copy-Item (Join-Path $PROD_ROOT 'config\odoo.conf') (Join-Path $privDir 'odoo.conf') -Force }
    } else {
        $odooContainer = 'tp-dev-odoo'
        $pgContainer   = 'tp-dev-postgres'
        $pgUser        = 'tp_dev_pgadmin'
        $dbName        = 'tp_tanphat_review'
        $fsParent      = Join-Path $DEV_ROOT 'data\filestore'
        $healthUrl     = 'http://127.0.0.1:8079/web/health'
        if (Test-Path (Join-Path $DEV_ROOT '.env')) { Copy-Item (Join-Path $DEV_ROOT '.env') (Join-Path $privDir 'dot-env') -Force }
        if (Test-Path (Join-Path $DEV_ROOT 'config\odoo.conf')) { Copy-Item (Join-Path $DEV_ROOT 'config\odoo.conf') (Join-Path $privDir 'odoo.conf') -Force }
    }

    $dumpFile = Join-Path $outDir "$dbName.dump"
    $fsTar    = Join-Path $outDir "filestore.tar.gz"
    $wasRunning = ((docker ps --filter "name=^/${odooContainer}$" --format "{{.Names}}") -eq $odooContainer)
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        if ($wasRunning) { docker stop -t 15 $odooContainer | Out-Null }
        docker exec $pgContainer pg_dump -U $pgUser -Fc --no-owner --no-privileges -f "/tmp/$dbName.dump" $dbName
        docker cp "${pgContainer}:/tmp/$dbName.dump" $dumpFile
        docker exec $pgContainer rm -f "/tmp/$dbName.dump"
        if (Test-Path (Join-Path $fsParent $dbName)) {
            tar -czf $fsTar -C $fsParent $dbName
        }
    } finally {
        if ($wasRunning) {
            docker start $odooContainer | Out-Null
            Wait-OriginHealthy $healthUrl | Out-Null
        }
        $sw.Stop()
    }

    $tocLines = (docker run --rm --network none -v "${outDir}:/bk:ro" postgres:16-bullseye pg_restore -l "/bk/$dbName.dump" | Measure-Object -Line).Lines
    $dumpSha = (Get-FileHash $dumpFile -Algorithm SHA256).Hash
    $fsSha   = if (Test-Path $fsTar) { (Get-FileHash $fsTar -Algorithm SHA256).Hash } else { '' }
    $manifest = [ordered]@{
        target = $EnvTarget
        database = $dbName
        backup_dir = $outDir
        created_utc = (Get-Date).ToUniversalTime().ToString('o')
        pause_seconds = [math]::Round($sw.Elapsed.TotalSeconds, 2)
        dump_bytes = (Get-Item $dumpFile).Length
        dump_sha256 = $dumpSha
        toc_lines = $tocLines
        filestore_sha256 = $fsSha
    }
    $manifest | ConvertTo-Json -Depth 5 | Set-Content -Path (Join-Path $outDir 'manifest.json') -Encoding UTF8
    Write-Output ($manifest | ConvertTo-Json -Depth 5)
    return $outDir
}

switch ($Command) {
    'status' {
        Write-Banner 'ALL' 'STATUS'
        Write-Output "=== CONTAINERS ==="
        docker ps -a --format "table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"
        Write-Output "=== PROD HEALTH (127.0.0.1:8069) ==="
        (Test-HealthUrl 'http://127.0.0.1:8069/web/health') | ConvertTo-Json
        Write-Output "=== DEV HEALTH (127.0.0.1:8079) ==="
        (Test-HealthUrl 'http://127.0.0.1:8079/web/health') | ConvertTo-Json
        Write-Output "=== CLOUDFLARE TUNNEL ACTIVE INGRESS ==="
        try {
            $cf = Invoke-RestMethod -Uri 'http://127.0.0.1:20241/config' -TimeoutSec 3
            $cf.config.ingress | Select-Object hostname, service | Format-Table -AutoSize
        } catch {
            Write-Output "Cloudflared metrics unavailable: $($_.Exception.Message)"
        }
        Write-Output "=== DISK FREE SPACE ==="
        Get-PSDrive -PSProvider FileSystem | Select-Object Name, @{N='UsedGB';E={[math]::Round($_.Used/1GB,2)}}, @{N='FreeGB';E={[math]::Round($_.Free/1GB,2)}} | Format-Table -AutoSize
    }

    'backup' {
        Invoke-EnvBackup -EnvTarget $Target | Out-Null
    }

    'deploy-dev' {
        Write-Banner 'DEV/REVIEW' "DEPLOY ($Ref)"
        if ($DEV_REPO -like '*TANPHAT-prod*') { throw "FATAL: DEV_REPO points to PROD!" }
        Set-Location $DEV_REPO
        $dirty = git status --porcelain=v1
        if ($dirty) {
            throw "BLOCKED: Working tree in $DEV_REPO has uncommitted changes. Refusing to deploy dirty tree:`n$dirty"
        }
        git fetch origin
        git checkout dev
        git merge --ff-only $Ref
        $sha = (git rev-parse HEAD).Trim()
        $shortSha = $sha.Substring(0, 8)

        # Update TP_DEV_SHA & TP_DEV_VERSION in C:\TANPHAT-dev\.env without touching secrets
        $envFile = Join-Path $DEV_ROOT '.env'
        $lines = Get-Content $envFile | Where-Object { $_ -notmatch '^TP_DEV_(SHA|VERSION)=' }
        $lines += "TP_DEV_SHA=$sha"
        $lines += "TP_DEV_VERSION=dev-$shortSha"
        [System.IO.File]::WriteAllText($envFile, (($lines -join "`n") + "`n"), [System.Text.UTF8Encoding]::new($false))

        Set-Location $DEV_ROOT
        if ($Modules -or $InstallModules) {
            docker stop -t 15 tp-dev-odoo | Out-Null
            $moduleArgs = @()
            if ($InstallModules) { $moduleArgs += @('-i', $InstallModules) }
            if ($Modules) { $moduleArgs += @('-u', $Modules) }
            docker compose run --rm --no-deps -T odoo python3 odoo-bin -c /etc/odoo/odoo.conf -d tp_tanphat_review @moduleArgs --without-demo=True --no-http --stop-after-init --max-cron-threads=0
            if ($LASTEXITCODE -ne 0) { throw "DEV module upgrade failed ($LASTEXITCODE)" }
        }
        docker compose up -d odoo
        $h = Wait-OriginHealthy 'http://127.0.0.1:8079/web/health'
        if ($h.env -ne 'dev-review') { throw "Unexpected X-TP-Env on 8079: $($h.env)" }
        Write-Output "DEV DEPLOYED OK: sha=$sha health=200 env=$($h.env) release=$($h.release)"
    }

    'release-prod' {
        if (-not $ReleaseTag -or -not $CommitSha -or -not $ApprovedBy) {
            throw "BLOCKED: Production release requires explicit -ReleaseTag, -CommitSha, and -ApprovedBy."
        }
        Write-Banner 'PRODUCTION' "RELEASE $ReleaseTag ($CommitSha)"

        Set-Location $DEV_REPO
        git fetch origin --tags
        $resolvedSha = (git rev-parse "$CommitSha^{commit}").Trim()
        if (-not $resolvedSha.StartsWith($CommitSha.Trim())) {
            throw "CommitSha $CommitSha did not resolve cleanly (got $resolvedSha)."
        }

        # 1. Mandatory Production Backup before any change
        $bkDir = Invoke-EnvBackup -EnvTarget 'prod'

        # 2. Export immutable clean archive into C:\TANPHAT-prod\releases\<ReleaseTag>
        $relDir = Join-Path $PROD_ROOT "releases\$ReleaseTag"
        $srcDir = Join-Path $relDir 'source'
        if (Test-Path $relDir) { Remove-Item $relDir -Recurse -Force }
        New-Item -ItemType Directory -Path $srcDir -Force | Out-Null

        $tarPath = Join-Path $relDir 'release-source.tar'
        git archive --format=tar -o $tarPath $resolvedSha
        tar -xf $tarPath -C $srcDir
        $tarSha256 = (Get-FileHash $tarPath -Algorithm SHA256).Hash
        Remove-Item $tarPath -Force
        Copy-Item (Join-Path $srcDir 'ops\config\Dockerfile.prod.dockerignore') (Join-Path $srcDir '.dockerignore') -Force

        # 3. Build immutable image tanphat-one-prod:<ReleaseTag> (isolated DOCKER_CONFIG + explicit desktop pipe avoids SSH wincred error)
        $tmpBuildCfg = Join-Path $env:TEMP 'tp_docker_nocreds'
        New-Item -ItemType Directory -Path $tmpBuildCfg -Force | Out-Null
        '{}' | Set-Content -Path (Join-Path $tmpBuildCfg 'config.json') -Encoding ASCII
        $prevCfg = $env:DOCKER_CONFIG
        $prevHost = $env:DOCKER_HOST
        try {
            $env:DOCKER_CONFIG = $tmpBuildCfg
            $env:DOCKER_HOST = 'npipe:////./pipe/dockerDesktopLinuxEngine'
            docker build -f (Join-Path $srcDir 'ops\config\Dockerfile.prod') `
                --build-arg "TP_BUILD_VERSION=$ReleaseTag" `
                --build-arg "TP_GIT_SHA=$resolvedSha" `
                -t "tanphat-one-prod:$ReleaseTag" `
                $srcDir
            $buildRc = $LASTEXITCODE
        } finally {
            $env:DOCKER_CONFIG = $prevCfg
            $env:DOCKER_HOST = $prevHost
        }
        if ($buildRc -ne 0) { throw "Docker image build failed for tanphat-one-prod:$ReleaseTag" }

        $relManifest = [ordered]@{
            release_tag = $ReleaseTag
            commit_sha = $resolvedSha
            archive_sha256 = $tarSha256
            image = "tanphat-one-prod:$ReleaseTag"
            approved_by = $ApprovedBy
            pre_release_backup = $bkDir
            released_utc = (Get-Date).ToUniversalTime().ToString('o')
        }
        $relManifest | ConvertTo-Json -Depth 5 | Set-Content -Path (Join-Path $relDir 'release-manifest.json') -Encoding UTF8

        # 3b. Clean intermediate extracted source build context now that immutable image + release-manifest.json exist
        #     (rollback -Mode app only reads release-manifest.json + tanphat-one-prod:<tag>; avoids ~1.1 GB/release C: bloat)
        if (Test-Path -LiteralPath $srcDir) {
            Remove-Item -LiteralPath $srcDir -Recurse -Force -ErrorAction SilentlyContinue
        }

        # 4. Update C:\TANPHAT-prod\.env & run migration (if requested) + switch container
        $prodEnv = Join-Path $PROD_ROOT '.env'
        $prevLines = Get-Content $prodEnv
        $newLines = $prevLines | Where-Object { $_ -notmatch '^(TP_RELEASE_TAG|TP_GIT_SHA)=' }
        $newLines += "TP_RELEASE_TAG=$ReleaseTag"
        $newLines += "TP_GIT_SHA=$resolvedSha"
        [System.IO.File]::WriteAllText($prodEnv, (($newLines -join "`n") + "`n"), [System.Text.UTF8Encoding]::new($false))

        Set-Location $PROD_ROOT
        if ($Modules -or $InstallModules) {
            docker stop -t 15 tp-prod-odoo | Out-Null
            $moduleArgs = @()
            if ($InstallModules) { $moduleArgs += @('-i', $InstallModules) }
            if ($Modules) { $moduleArgs += @('-u', $Modules) }
            docker compose run --rm --no-deps -T odoo python3 odoo-bin -c /etc/odoo/odoo.conf -d tp_tanphat_dev @moduleArgs --without-demo=True --no-http --stop-after-init --max-cron-threads=0
            if ($LASTEXITCODE -ne 0) { throw "PROD module upgrade failed ($LASTEXITCODE). Run rollback immediately!" }
        }
        docker compose up -d odoo
        $h = Wait-OriginHealthy 'http://127.0.0.1:8069/web/health'
        if ($h.env -ne 'production') { throw "Unexpected X-TP-Env on 8069: $($h.env)" }

        ($relManifest | ConvertTo-Json -Compress) | Add-Content -Path (Join-Path $PROD_ROOT 'releases\release-history.jsonl') -Encoding UTF8
        Write-Output "PRODUCTION RELEASED OK: tag=$ReleaseTag sha=$resolvedSha backup=$bkDir health=200"
    }

    'refresh-dev' {
        Write-Banner 'DEV/REVIEW' 'REFRESH ISOLATED DATA'
        if ($Target -ne 'dev') { throw "BLOCKED: refresh-dev can ONLY target dev!" }

        if (-not $DumpPath) {
            # Take zero-downtime MVCC online snapshot from tp-postgres + read-only filestore archive (never stops tp-prod-odoo!)
            $ts = (Get-Date).ToString('yyyyMMddTHHmmss')
            $snapDir = Join-Path $BK_BASE "dev-refresh\$ts"
            New-Item -ItemType Directory -Path $snapDir -Force | Out-Null
            icacls (Join-Path $BK_BASE 'dev-refresh') /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" "$($env:USERNAME):(OI)(CI)F" | Out-Null
            $DumpPath = Join-Path $snapDir 'tp_tanphat_dev.dump'
            $FsTarPath = Join-Path $snapDir 'filestore.tar.gz'
            docker exec tp-postgres pg_dump -U tp_odoo -Fc --no-owner --no-privileges -f /tmp/tp_dev_online_snap.dump tp_tanphat_dev
            $dumpRc = $LASTEXITCODE
            docker cp "tp-postgres:/tmp/tp_dev_online_snap.dump" $DumpPath
            docker exec tp-postgres rm -f /tmp/tp_dev_online_snap.dump
            if ($dumpRc -ne 0) { throw "Online pg_dump of tp_tanphat_dev failed ($dumpRc)" }
            $prodFsParent = Join-Path $PROD_ROOT 'data\filestore'
            if (Test-Path (Join-Path $prodFsParent 'tp_tanphat_dev')) {
                tar -czf $FsTarPath -C $prodFsParent tp_tanphat_dev
            }
        } else {
            $FsTarPath = Join-Path (Split-Path $DumpPath -Parent) 'filestore.tar.gz'
        }
        if (-not (Test-Path $DumpPath)) { throw "Dump file not found: $DumpPath" }

        # Stop tp-dev-odoo BEFORE restoring or neutralizing so zero un-neutralized requests/crons ever run!
        Set-Location $DEV_ROOT
        docker stop -t 15 tp-dev-odoo 2>$null | Out-Null
        docker compose up -d db

        # Clear DEV sessions completely
        $devSessDir = Join-Path $DEV_ROOT 'data\sessions'
        if (Test-Path $devSessDir) { Get-ChildItem $devSessDir -Force | Remove-Item -Recurse -Force }

        # Recreate tp_tanphat_review owned by tp_dev_app inside tp-dev-postgres ONLY
        docker exec tp-dev-postgres psql -U tp_dev_pgadmin -d postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='tp_tanphat_review' AND pid <> pg_backend_pid();" | Out-Null
        docker exec tp-dev-postgres psql -U tp_dev_pgadmin -d postgres -c "DROP DATABASE IF EXISTS tp_tanphat_review;"
        docker exec tp-dev-postgres psql -U tp_dev_pgadmin -d postgres -c "CREATE DATABASE tp_tanphat_review OWNER tp_dev_app ENCODING 'UTF8';"

        docker cp $DumpPath "tp-dev-postgres:/tmp/dev_refresh.dump"
        docker exec tp-dev-postgres pg_restore -U tp_dev_app -d tp_tanphat_review --no-owner --no-privileges --exit-on-error /tmp/dev_refresh.dump
        $rc = $LASTEXITCODE
        docker exec tp-dev-postgres rm -f /tmp/dev_refresh.dump
        if ($rc -ne 0) { throw "pg_restore into tp_tanphat_review failed ($rc)" }

        # Copy filestore into C:\TANPHAT-dev\data\filestore\tp_tanphat_review
        $devFsBase = Join-Path $DEV_ROOT 'data\filestore'
        $devFsDb   = Join-Path $devFsBase 'tp_tanphat_review'
        $tmpFs     = Join-Path $DEV_ROOT 'data\filestore_tmp'
        if (Test-Path $devFsDb) { Remove-Item $devFsDb -Recurse -Force }
        if (Test-Path $tmpFs)   { Remove-Item $tmpFs -Recurse -Force }
        if (Test-Path $FsTarPath) {
            New-Item -ItemType Directory -Path $tmpFs -Force | Out-Null
            tar -xzf $FsTarPath -C $tmpFs
            Move-Item (Join-Path $tmpFs 'tp_tanphat_dev') $devFsDb
            Remove-Item $tmpFs -Recurse -Force
        } else {
            New-Item -ItemType Directory -Path $devFsDb -Force | Out-Null
        }

        # Run official Odoo 20 CLI neutralize in offline mode
        docker compose run --rm --no-deps -T odoo python3 odoo-bin neutralize -c /etc/odoo/odoo.conf -d tp_tanphat_review
        if ($LASTEXITCODE -ne 0) { throw "Odoo neutralize failed!" }

        # Run TANPHAT ONE DEV isolation (default: mirror data & accounts while neutralizing external side effects; optional -AnonymizePii)
        $pyAnon = if ($AnonymizePii.IsPresent) { 'True' } else { 'False' }
        $pyCmd = "import json; from scripts.tp_dev_refresh import run_dev_sanitization_in_odoo; res = run_dev_sanitization_in_odoo(env, filestore_root='/var/lib/odoo/filestore', accounts_out_path='/var/lib/odoo/sessions/_review_accounts.json', build_version=env['ir.config_parameter'].sudo().get_param('tp_env.build_version') or 'dev', anonymize_pii=$pyAnon); print('SANITIZE_RESULT=' + json.dumps(res))"
        $sanOut = $pyCmd | docker compose run --rm --no-deps -T -e PYTHONPATH=/workspace odoo python3 odoo-bin shell -c /etc/odoo/odoo.conf -d tp_tanphat_review --no-http --max-cron-threads=0
        if ($LASTEXITCODE -ne 0) { throw "DEV isolation/sanitization failed!" }

        $tmpAcc = Join-Path $DEV_ROOT 'data\sessions\_review_accounts.json'
        $secAcc = Join-Path $DEV_ROOT 'secrets\review_accounts.json'
        if ($AnonymizePii.IsPresent -and (Test-Path $tmpAcc)) {
            Move-Item $tmpAcc $secAcc -Force
        } else {
            if (Test-Path $tmpAcc) { Remove-Item $tmpAcc -Force }
            if (Test-Path $secAcc) { Remove-Item $secAcc -Force }
        }

        # Upgrade custom modules if DEV repo is ahead of dump schema & pre-warm web asset bundles, then start tp-dev-odoo
        docker compose run --rm --no-deps -T odoo python3 odoo-bin -c /etc/odoo/odoo.conf -d tp_tanphat_review -u tp_branding,tp_hr_attendance,tp_enterprise_ops --without-demo=True --no-http --stop-after-init --max-cron-threads=0
        if ($LASTEXITCODE -ne 0) { throw "Post-refresh DEV module sync failed!" }

        $warmCmd = "env['ir.attachment'].regenerate_assets_bundles(); env['ir.qweb']._get_asset_content('web.assets_web'); env['ir.qweb']._get_asset_content('web.assets_frontend'); env.cr.commit(); print('DEV_ASSETS_WARMED=1')"
        $warmCmd | docker compose run --rm --no-deps -T odoo python3 odoo-bin shell -c /etc/odoo/odoo.conf -d tp_tanphat_review --no-http --max-cron-threads=0 | Out-Null

        docker compose up -d odoo
        $h = Wait-OriginHealthy 'http://127.0.0.1:8079/web/health'
        Write-Output ($sanOut | Select-String 'SANITIZE_RESULT=')
        Write-Output "DEV MIRROR REFRESH COMPLETE (anonymize=$pyAnon): health=200 env=$($h.env)"
    }

    'rollback' {
        Write-Banner $Target.ToUpper() "ROLLBACK ($Mode)"
        $rootDir = if ($Target -eq 'prod') { $PROD_ROOT } else { $DEV_ROOT }
        $healthUrl = if ($Target -eq 'prod') { 'http://127.0.0.1:8069/web/health' } else { 'http://127.0.0.1:8079/web/health' }

        if ($Mode -eq 'app') {
            if ($Target -ne 'prod' -or -not $ToRelease) {
                throw "App image rollback requires -Target prod and -ToRelease <previous_release_tag>."
            }
            $relManPath = Join-Path $PROD_ROOT "releases\$ToRelease\release-manifest.json"
            if (-not (Test-Path $relManPath)) { throw "Release manifest not found: $relManPath" }
            $relMan = Get-Content $relManPath | ConvertFrom-Json
            $prodEnv = Join-Path $PROD_ROOT '.env'
            $lines = Get-Content $prodEnv | Where-Object { $_ -notmatch '^(TP_RELEASE_TAG|TP_GIT_SHA)=' }
            $lines += "TP_RELEASE_TAG=$($relMan.release_tag)"
            $lines += "TP_GIT_SHA=$($relMan.commit_sha)"
            $lines | Set-Content -Path $prodEnv -Encoding UTF8
            Set-Location $PROD_ROOT
            docker compose up -d odoo
            Wait-OriginHealthy $healthUrl | Out-Null
            Write-Output "ROLLED BACK PROD APP TO: $ToRelease ($($relMan.commit_sha))"
        } elseif ($Mode -eq 'data') {
            if (-not $FromBackup -or -not (Test-Path $FromBackup)) {
                throw "Data rollback requires valid -FromBackup <backup_dir>."
            }
            if ($Target -eq 'prod' -and -not $ConfirmDataLoss) {
                throw "BLOCKED: Production DB restore requires pre-restore backup AND explicit -ConfirmDataLoss '<approved_reason>' after auditing records created since backup."
            }
            # Always take pre-restore snapshot of current state first!
            $preRestoreBk = Invoke-EnvBackup -EnvTarget $Target
            Write-Output "Pre-restore safety backup saved at: $preRestoreBk"
            if ($Target -eq 'prod') {
                Set-Location $PROD_ROOT
                docker stop -t 15 tp-prod-odoo | Out-Null
                docker exec tp-postgres psql -U tp_odoo -d postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='tp_tanphat_dev' AND pid <> pg_backend_pid();" | Out-Null
                docker exec tp-postgres psql -U tp_odoo -d postgres -c "DROP DATABASE tp_tanphat_dev;"
                docker exec tp-postgres psql -U tp_odoo -d postgres -c "CREATE DATABASE tp_tanphat_dev OWNER tp_odoo ENCODING 'UTF8';"
                docker cp (Join-Path $FromBackup 'tp_tanphat_dev.dump') "tp-postgres:/tmp/restore_prod.dump"
                docker exec tp-postgres pg_restore -U tp_odoo -d tp_tanphat_dev --no-owner --no-privileges --exit-on-error /tmp/restore_prod.dump
                docker exec tp-postgres rm -f /tmp/restore_prod.dump
                $fsDst = Join-Path $PROD_ROOT 'data\filestore'
                if (Test-Path (Join-Path $fsDst 'tp_tanphat_dev')) { Remove-Item (Join-Path $fsDst 'tp_tanphat_dev') -Recurse -Force }
                tar -xzf (Join-Path $FromBackup 'filestore.tar.gz') -C $fsDst
                docker start tp-prod-odoo | Out-Null
                Wait-OriginHealthy $healthUrl | Out-Null
                Write-Output "PROD DATA RESTORED FROM $FromBackup (pre-restore backup at $preRestoreBk)"
            } else {
                throw "For DEV data reset, use 'refresh-dev -DumpPath <dump>' so neutralization & anonymization are always enforced."
            }
        } else {
            throw "For config rollback, restore private/odoo.conf from backup $FromBackup and restart only the target container."
        }
    }
}
