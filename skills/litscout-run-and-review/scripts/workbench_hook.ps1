[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet('start', 'progress', 'finish')]
    [string]$Phase,

    [string]$Task = '',
    [int]$Total = 0,
    [string[]]$Stages = @(),

    [int]$Done = -1,
    [string]$Stage = '',
    [string]$Current = '',
    [int]$Extracted = -1,
    [string]$Note = '',
    [string[]]$Errors = @(),

    [ValidateSet('success', 'failed')]
    [string]$Status = 'success',
    [string]$Summary = '',
    [ValidateSet('workbench', 'home')]
    [string]$Target = 'workbench',

    [string]$WorkspaceRoot = '',
    [string]$VaultDir = '',
    [int]$Port = 0,
    [int]$CdpPort = 9222,
    [switch]$DryRun,
    [switch]$NoObsidian,
    [switch]$SkipRefresh,
    [switch]$Json
)

$script:ProgressFileName = '00_Live_Progress.md'
$script:WorkbenchFile    = '审核工作台'        # vault 根目录 审核工作台.md（ChemEx 工作台宿主页）
$script:HomeFile         = '00_Home/Home'     # LitRxn Home（litrxn vault refresh 生成）
$script:RunKeyName       = 'ChemExReviewWorkbench'
$script:HealthTimeoutSec = 15
$script:DefaultStages    = @('准备：/health 探测 + 进度页', 'LitScout 导出 manifest', 'ChemEx P6-C 抽取', '8765 审核队列', 'litrxn vault refresh', '人工审核（用户在工作台确认）')
$ErrorActionPreference = 'Continue'

# ---------------------------------------------------------------- helpers
function Now-Iso { return (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz') }
function Now-Clock { return (Get-Date).ToString('HH:mm:ss') }

function ConvertTo-JsonLite($obj) {
    if ($null -eq $obj) { return 'null' }
    if ($obj -is [bool]) { if ($obj) { return 'true' } else { return 'false' } }
    if ($obj -is [string]) { return '"' + ($obj -replace '\\', '\\' -replace '"', '\\"' -replace "`r", '\\r' -replace "`n", '\\n' -replace "`t", '\\t') + '"' }
    if ($obj -is [datetime]) { return '"' + $obj.ToString('o') + '"' }
    if ($obj -is [ValueType] -and -not ($obj -is [bool])) { return ($obj.ToString([System.Globalization.CultureInfo]::InvariantCulture)) }
    if ($obj -is [System.Collections.IDictionary]) {
        $pairs = @(); foreach ($k in $obj.Keys) { $pairs += ((ConvertTo-JsonLite ([string]$k)) + ':' + (ConvertTo-JsonLite $obj[$k])) }
        return '{' + ($pairs -join ',') + '}'
    }
    if ($obj -is [System.Collections.IEnumerable]) {
        $items = @(); foreach ($i in $obj) { $items += (ConvertTo-JsonLite $i) }
        return '[' + ($items -join ',') + ']'
    }
    $pairs = @(); foreach ($p in $obj.PSObject.Properties) { if ($p.MemberType -eq 'NoteProperty') { $pairs += ((ConvertTo-JsonLite $p.Name) + ':' + (ConvertTo-JsonLite $p.Value)) } }
    return '{' + ($pairs -join ',') + '}'
}

function From-JsonSafe([string]$text, $default) {
    if ([string]::IsNullOrWhiteSpace($text)) { return $default }
    try { return ($text | ConvertFrom-Json) } catch { return $default }
}

function Esc-Html([string]$s) {
    if ($null -eq $s) { return '' }
    return ($s -replace '&', '&amp;' -replace '<', '&lt;' -replace '>', '&gt;' -replace '"', '&quot;')
}

function Esc-Md([string]$s) {
    if ($null -eq $s) { return '' }
    return (Esc-Html ($s -replace "`r", '' -replace "`n", '<br>'))
}

function Norm-Path([string]$p) {
    if ([string]::IsNullOrEmpty($p)) { return '' }
    try { $full = [System.IO.Path]::GetFullPath($p) } catch { $full = $p }
    return (($full -replace '/', '\').TrimEnd('\').ToLowerInvariant())
}

# ---------------------------------------------------------------- workspace / vault
function Resolve-WorkspaceRoot {
    if ($WorkspaceRoot) { return (Resolve-Path -LiteralPath $WorkspaceRoot).Path }
    $cand = $PSScriptRoot
    for ($i = 0; $i -lt 5 -and $cand; $i++) {
        if (Test-Path -LiteralPath (Join-Path $cand '03_obsidian_vault')) { return $cand }
        $cand = Split-Path -Parent $cand
    }
    if (Test-Path -LiteralPath (Join-Path (Get-Location).Path '03_obsidian_vault')) { return (Get-Location).Path }
    throw '无法定位工作区根目录（找不到 03_obsidian_vault）；请用 -WorkspaceRoot 指定。'
}

function Get-RunKeyCommand {
    $v = $null
    try { $v = (Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -ErrorAction Stop).$script:RunKeyName } catch { }
    if ([string]::IsNullOrWhiteSpace([string]$v)) { return $null }
    $v = [string]$v
    if ($v -match '^\s*"([^"]+)"\s*(.*)$') { return [pscustomobject]@{ exe = $matches[1]; args = $matches[2]; raw = $v } }
    if ($v -match '^\s*(.+?\.exe)\s*(.*)$') { return [pscustomobject]@{ exe = $matches[1]; args = $matches[2]; raw = $v } }
    return $null
}

function Get-ObsidianRegistryPath { return (Join-Path $env:APPDATA 'obsidian\obsidian.json') }

function Get-ObsidianRegistry {
    $p = Get-ObsidianRegistryPath
    if (-not (Test-Path -LiteralPath $p)) { return $null }
    try { return (Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json) } catch { return $null }
}

function Find-VaultEntry($registry, [string]$vaultDir) {
    if ($null -eq $registry -or $null -eq $registry.vaults) { return $null }
    $n = Norm-Path $vaultDir
    foreach ($prop in $registry.vaults.PSObject.Properties) {
        $path = [string]$prop.Value.path
        if ((Norm-Path $path) -eq $n) {
            $isOpen = $false; try { $isOpen = [bool]$prop.Value.open } catch { }
            return [pscustomobject]@{ id = [string]$prop.Name; name = (Split-Path $path -Leaf); path = $path; open = $isOpen }
        }
    }
    return $null
}

function New-RandomVaultId {
    $b = New-Object byte[] 8
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($b); $rng.Dispose()
    return (($b | ForEach-Object { $_.ToString('x2') }) -join '')
}

function Add-VaultRegistryEntry([string]$vaultDir) {
    # 仅在 Obsidian 未运行时直接写入 obsidian.json（Obsidian 启动时读取注册表）。
    $p = Get-ObsidianRegistryPath
    $reg = $null
    if (Test-Path -LiteralPath $p) { try { $reg = Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json } catch { $reg = $null } }
    if ($null -eq $reg) { $reg = [pscustomobject]@{ vaults = [pscustomobject]@{} } }
    if ($null -eq $reg.vaults) { $reg | Add-Member -NotePropertyName vaults -NotePropertyValue ([pscustomobject]@{}) }
    $id = New-RandomVaultId
    $ts = [int64][math]::Floor(([datetimeoffset]::UtcNow - [datetimeoffset]::new(1970, 1, 1, 0, 0, 0, [timespan]::Zero)).TotalMilliseconds)
    $reg.vaults | Add-Member -NotePropertyName $id -NotePropertyValue ([pscustomobject]@{ path = $vaultDir; ts = $ts })
    $dir = Split-Path -Parent $p
    if (-not (Test-Path -LiteralPath $dir)) { $null = New-Item -ItemType Directory -Path $dir -Force }
    [System.IO.File]::WriteAllText($p, ($reg | ConvertTo-Json -Compress -Depth 6), (New-Object System.Text.UTF8Encoding $false))
    return [pscustomobject]@{ id = $id; name = (Split-Path $vaultDir -Leaf); path = $vaultDir; open = $false }
}

function Invoke-CdpVaultOpen([string]$vaultDir) {
    # Obsidian 运行中时：通过 DevTools 协议在渲染进程里调用 Obsidian 自己的 vault-open IPC，
    # 等价于在 vault 选择器中点“打开文件夹作为 vault”，由 Obsidian 负责登记 obsidian.json。
    if ($CdpPort -le 0) { return $false }
    $ws = $null
    try {
        $ErrorActionPreference = 'Stop'
        $targets = Invoke-RestMethod -Uri ("http://127.0.0.1:" + $CdpPort + "/json") -TimeoutSec 3
        $pages = @($targets | Where-Object { $_.type -eq 'page' -and $_.webSocketDebuggerUrl })
        $t = $pages | Where-Object { $_.url -like '*index.html*' } | Select-Object -First 1
        if (-not $t) { $t = $pages | Select-Object -First 1 }
        if (-not $t) { return $false }
        $ws = New-Object System.Net.WebSockets.ClientWebSocket
        $cts = New-Object System.Threading.CancellationTokenSource
        $cts.CancelAfter(8000)
        $ct = $cts.Token
        $ws.ConnectAsync([Uri]$t.webSocketDebuggerUrl, $ct).GetAwaiter().GetResult() | Out-Null
        $pathJson = ConvertTo-Json $vaultDir -Compress
        $expr = "(() => { try { const r = require('electron').ipcRenderer.sendSync('vault-open', " + $pathJson + ", false); return JSON.stringify({ ok: r === true, result: String(r) }); } catch (e) { return JSON.stringify({ ok: false, result: String(e) }); } })()"
        $msg = '{"id":1,"method":"Runtime.evaluate","params":{"expression":' + (ConvertTo-Json $expr -Compress) + ',"returnByValue":true}}'
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($msg)
        $seg = New-Object System.ArraySegment[byte] -ArgumentList @(,$bytes)
        $ws.SendAsync($seg, [System.Net.WebSockets.WebSocketMessageType]::Text, $true, $ct).GetAwaiter().GetResult() | Out-Null
        $buf = New-Object byte[] 262144
        $sb = New-Object System.Text.StringBuilder
        $deadline = (Get-Date).AddSeconds(8)
        while ($true) {
            $segIn = New-Object System.ArraySegment[byte] -ArgumentList @(,$buf)
            $res = $ws.ReceiveAsync($segIn, $ct).GetAwaiter().GetResult()
            [void]$sb.Append([System.Text.Encoding]::UTF8.GetString($buf, 0, $res.Count))
            if ($res.EndOfMessage) {
                $s = $sb.ToString(); $sb.Clear() | Out-Null
                if ($s -match '"id":1') {
                    $resp = $s | ConvertFrom-Json
                    $val = $resp.result.result.value
                    if ($val) { $vj = $val | ConvertFrom-Json; return [bool]$vj.ok }
                    return $false
                }
            }
            if ((Get-Date) -gt $deadline) { return $false }
        }
    } catch { return $false } finally { if ($ws) { $ws.Dispose() } }
}

function Confirm-ObsidianPage([string]$vaultName, [string]$fileTitleLike) {
    # 只读核验：读取 DevTools /json 的页面标题，确认目标 vault 窗口已存在且当前页为 fileTitleLike。
    if ($CdpPort -le 0) { return $null }
    try {
        $titles = @((Invoke-RestMethod -Uri ("http://127.0.0.1:" + $CdpPort + "/json") -TimeoutSec 3) | Where-Object { $_.type -eq 'page' } | ForEach-Object { [string]$_.title })
        $vaultWin = @($titles | Where-Object { $_ -like ('* - ' + $vaultName + ' - Obsidian*') })
        if ($vaultWin.Count -eq 0) { return $false }
        if (-not $fileTitleLike) { return $true }
        return (@($vaultWin | Where-Object { $_ -like ($fileTitleLike + '* - ' + $vaultName + '*') }).Count -gt 0)
    } catch { return $null }
}

function Register-Vault([string]$vaultDir) {
    $running = [bool](Get-Process -Name Obsidian -ErrorAction SilentlyContinue)
    if ($running) {
        $null = Invoke-CdpVaultOpen $vaultDir
        $deadline = (Get-Date).AddSeconds(10)
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Milliseconds 500
            $e = Find-VaultEntry (Get-ObsidianRegistry) $vaultDir
            if ($e) { return $e }
        }
        return $null
    }
    return (Add-VaultRegistryEntry $vaultDir)
}

function Resolve-Vault([string]$root, [switch]$Register) {
    $dir = $VaultDir
    if (-not $dir) { $dir = Join-Path $root '03_obsidian_vault' }
    $dir = (Resolve-Path -LiteralPath $dir).Path
    $reg = Get-ObsidianRegistry
    $entry = Find-VaultEntry $reg $dir
    $how = 'obsidian.json'
    if (-not $entry -and $Register) { $entry = Register-Vault $dir; $how = 'auto-registered' }
    if (-not $entry) { $how = 'unregistered' }
    return [pscustomobject]@{ dir = $dir; entry = $entry; how = $how }
}

function New-ObsidianUri($entry, [string]$vaultDir, [string]$file, [string]$paneType) {
    if (-not $entry) { return $null }
    $u = 'obsidian://open?vault=' + [uri]::EscapeDataString($entry.id) + '&file=' + [uri]::EscapeDataString($file)
    if ($paneType) { $u += '&paneType=' + $paneType }
    return $u
}

function Open-Obsidian([string]$uri) {
    try { Start-Process -FilePath $uri | Out-Null; return $true } catch { return $false }
}

function Ensure-Gitignore([string]$vaultDir) {
    # 若 03_obsidian_vault 处于 Git 管理下，把实时进度页加入 .gitignore（否则不动）。
    try {
        $null = & git -C $vaultDir rev-parse --is-inside-work-tree 2>&1
        if ($LASTEXITCODE -ne 0) { return 'not-a-git-repo' }
    } catch { return 'not-a-git-repo' }
    $gi = Join-Path $vaultDir '.gitignore'
    if (Test-Path -LiteralPath $gi) {
        $c = [System.IO.File]::ReadAllText($gi)
        if ($c -match [regex]::Escape($script:ProgressFileName)) { return 'already-ignored' }
    }
    Add-Content -LiteralPath $gi -Value ("# litscout-run-and-review live progress page" + [Environment]::NewLine + $script:ProgressFileName) -Encoding UTF8
    return 'gitignore-updated'
}

# ---------------------------------------------------------------- ChemEx /health
function Get-ChemexHealth([int]$hp) {
    $base = "http://127.0.0.1:$hp"
    try {
        $resp = Invoke-WebRequest -Uri ($base + '/health') -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop
        $j = From-JsonSafe ([string]$resp.Content) $null
        $ver = ''; $svc = ''; $ok = $false
        if ($j) { $ver = [string]$j.version; $svc = [string]$j.service; $ok = [bool]$j.ok }
        return [pscustomobject]@{ online = ([int]$resp.StatusCode -eq 200 -and $ok); code = [int]$resp.StatusCode; service = $svc; version = $ver; url = ($base + '/health'); error = '' }
    } catch {
        return [pscustomobject]@{ online = $false; code = 0; service = ''; version = ''; url = ($base + '/health'); error = $_.Exception.Message }
    }
}

function Resolve-ChemexPort { return 8765 }

function Start-ChemexFromRunKey([string]$root) {
    $exe = Join-Path $root '.venv\Scripts\python.exe'
    try {
        Start-Process -FilePath $exe -ArgumentList '-m chemex editor --no-browser' -WorkingDirectory $root -WindowStyle Hidden
        return [pscustomobject]@{ launched = $true; detail = $exe }
    } catch {
        return [pscustomobject]@{ launched = $false; detail = $_.Exception.Message }
    }
}

function New-DefaultState {
    return [ordered]@{
        task = '(未命名任务)'; status = 'running'; started_at = (Now-Iso); updated_at = (Now-Iso); finished_at = ''
        total = 0; done = 0; extracted = 0; stage = ''; current = ''; note = ''; summary = ''; dry_run = [bool]$DryRun
        health = $null; vault = $null; refresh = $null; jump = $null
        stages = @(); history = @(); errors = @()
    }
}

function Read-ProgressState([string]$path) {
    $s = New-DefaultState
    if (-not (Test-Path -LiteralPath $path)) { return $s }
    $lines = @()
    try { $lines = [System.IO.File]::ReadAllLines($path, [System.Text.Encoding]::UTF8) } catch { return $s }
    if ($lines.Count -lt 2 -or $lines[0].Trim() -ne '---') { return $s }
    $end = -1
    for ($i = 1; $i -lt $lines.Count; $i++) { if ($lines[$i].Trim() -eq '---') { $end = $i; break } }
    if ($end -lt 0) { return $s }
    $map = @{}
    for ($i = 1; $i -lt $end; $i++) {
        $l = $lines[$i]; $idx = $l.IndexOf(':')
        if ($idx -gt 0) { $map[$l.Substring(0, $idx).Trim()] = $l.Substring($idx + 1).Trim() }
    }
    $strKeys = @('task', 'status', 'started_at', 'updated_at', 'finished_at', 'stage', 'current', 'note', 'summary')
    foreach ($k in $strKeys) { if ($map.ContainsKey($k)) { $v = From-JsonSafe $map[$k] $null; if ($v -is [string]) { $s[$k] = $v } } }
    foreach ($k in @('total', 'done', 'extracted')) { if ($map.ContainsKey($k)) { $n = 0; if ([int]::TryParse($map[$k], [ref]$n)) { $s[$k] = $n } } }
    if ($map.ContainsKey('dry_run')) { $s.dry_run = ($map['dry_run'] -eq 'true') }
    foreach ($k in @('health', 'vault', 'refresh', 'jump')) { if ($map.ContainsKey($k + '_json')) { $s[$k] = From-JsonSafe $map[$k + '_json'] $null } }
    foreach ($k in @('stages', 'history', 'errors')) { if ($map.ContainsKey($k + '_json')) { $v = From-JsonSafe $map[$k + '_json'] @(); $s[$k] = @($v) } }
    return $s
}

function Add-History($s, [string]$phase, [string]$msg) {
    $list = @($s.history)
    $list += [ordered]@{ t = (Now-Clock); phase = $phase; msg = $msg }
    if ($list.Count -gt 40) { $list = @($list[($list.Count - 40)..($list.Count - 1)]) }
    $s.history = $list
}

function Set-Stage($s, [string]$name) {
    if ([string]::IsNullOrWhiteSpace($name)) { return }
    $list = @($s.stages)
    $idx = -1
    for ($i = 0; $i -lt $list.Count; $i++) { if (([string]$list[$i].name) -like ('*' + $name + '*')) { $idx = $i; break } }
    if ($idx -lt 0) {
        $needle = $name.ToLowerInvariant()
        for ($i = 0; $i -lt $list.Count; $i++) { if (([string]$list[$i].name).ToLowerInvariant().Contains($needle)) { $idx = $i; break } }
    }
    if ($idx -lt 0) { $list += [ordered]@{ name = $name; status = 'active' }; $idx = $list.Count - 1 }
    for ($i = 0; $i -lt $list.Count; $i++) {
        if ($i -lt $idx) { $list[$i].status = 'done' } elseif ($i -eq $idx) { $list[$i].status = 'active' } else { $list[$i].status = 'pending' }
    }
    $s.stages = $list
}

function Format-Elapsed($s) {
    try {
        $a = [datetimeoffset]::Parse($s.started_at)
        $b = [datetimeoffset]::Now; if ($s.finished_at) { $b = [datetimeoffset]::Parse($s.finished_at) }
        $sec = [int](($b - $a).TotalSeconds)
        if ($sec -lt 0) { $sec = 0 }
        $h = [int][math]::Floor($sec / 3600); $m = [int][math]::Floor(($sec % 3600) / 60); $ss = [int]($sec % 60)
        if ($h -gt 0) { return ('{0}h {1:d2}m {2:d2}s' -f $h, $m, $ss) }
        return ('{0:d2}m {1:d2}s' -f $m, $ss)
    } catch { return 'n/a' }
}

function Render-Progress($s, [string]$vaultName, [string]$vaultId) {
    $pct = 0.0
    if ($s.total -gt 0) { $pct = [math]::Round(100.0 * $s.done / $s.total, 1) }
    $cells = 20
    $filled = 0; if ($s.total -gt 0) { $filled = [int][math]::Round($cells * $s.done / $s.total) }
    if ($filled -lt 0) { $filled = 0 }
    if ($filled -gt $cells) { $filled = $cells }
    $bar = ('█' * $filled) + ('░' * ($cells - $filled))
    $icon = '🔴'; $label = '运行中'
    if ($s.status -eq 'success') { $icon = '✅'; $label = '成功' }
    elseif ($s.status -eq 'failed') { $icon = '❌'; $label = '失败' }
    elseif ($s.status -eq 'error') { $icon = '⚠️'; $label = '环境错误' }
    $health = $s.health
    $hIcon = '⚪'; $hText = '未探测'
    if ($health) {
        if ($health.online) { $hIcon = '🟢'; $hText = ('/health ' + $health.code + ' · ' + $health.service + ' v' + $health.version + ' · ' + $health.url) }
        else { $hIcon = '🔴'; $hText = '/health 离线'; if ($health.error) { $hText += ' · ' + $health.error } }
    }
    $errs = @($s.errors)
    $errHint = '无错误'; if ($errs.Count -gt 0) { $errHint = '见下方列表' }
    $stageLines = @()
    foreach ($st in @($s.stages)) {
        $mk = '⬜'; if ($st.status -eq 'done') { $mk = '✅' } elseif ($st.status -eq 'active') { $mk = '▶️' }
        $stageLines += ('- ' + $mk + ' ' + (Esc-Md ([string]$st.name)))
    }
    if ($stageLines.Count -eq 0) { $stageLines = @('- （未声明阶段）') }
    $hist = @($s.history)
    $histLines = @(); foreach ($h in $hist) { $histLines += ('- ' + $h.t + ' [' + $h.phase + '] ' + (Esc-Md ([string]$h.msg))) }
    if ($histLines.Count -eq 0) { $histLines = @('- （无）') }
    $errLines = @(); foreach ($e in $errs) { $errLines += ('- ' + (Esc-Md ([string]$e))) }
    if ($errLines.Count -eq 0) { $errLines = @('- （无）') }
    $dry = '正式运行'; if ($s.dry_run) { $dry = '🧪 DryRun 空跑' }
    $banner = ''
    if ($s.dry_run) { $banner = '> [!warning] 空跑验收（DryRun）：不写入任何生产库；finish 仅执行 `litrxn vault refresh` 与 Obsidian 跳转。' }
    $resultBlock = ''
    if ($s.status -eq 'success' -or $s.status -eq 'failed' -or $s.status -eq 'error') {
        $rf = $s.refresh
        $rfText = '未执行'
        if ($rf) { if ($rf.ok) { $rfText = '✅ ' + $rf.text } else { $rfText = '❌ ' + $rf.text } }
        $jp = $s.jump; $jpText = '未跳转'
        if ($jp) { if ($jp.ok) { $jpText = '✅ ' + $jp.uri } else { $jpText = '❌ ' + $jp.uri } }
        $resultLines = @(
            '## 结果汇总',
            '',
            ('- **状态**：' + $icon + ' ' + $label + '（' + $s.status + '）'),
            ('- **耗时**：' + (Format-Elapsed $s) + '（' + $s.started_at + ' → ' + $s.updated_at + '）'),
            ('- **进度**：' + $s.done + ' / ' + $s.total + '（' + $pct + '%）· 新抽条目 ' + $s.extracted + ' · 错误 ' + $errs.Count),
            ('- **总结**：' + (Esc-Md ([string]$s.summary))),
            ('- **litrxn vault refresh**：' + $rfText),
            ('- **Obsidian 跳转**：' + $jpText),
            ''
        )
        $resultBlock = ($resultLines -join "`n")
    }
    $fmLines = @(
        '---',
        'type: "live-progress"',
        'generator: "litscout-run-and-review"',
        'cssclasses: ["litscout-live-progress"]',
        ('task: ' + (ConvertTo-JsonLite ([string]$s.task))),
        ('status: ' + (ConvertTo-JsonLite ([string]$s.status))),
        ('started_at: ' + (ConvertTo-JsonLite ([string]$s.started_at))),
        ('updated_at: ' + (ConvertTo-JsonLite ([string]$s.updated_at))),
        ('finished_at: ' + (ConvertTo-JsonLite ([string]$s.finished_at))),
        ('total: ' + $s.total),
        ('done: ' + $s.done),
        ('extracted: ' + $s.extracted),
        ('dry_run: ' + (ConvertTo-JsonLite ([bool]$s.dry_run))),
        ('stage: ' + (ConvertTo-JsonLite ([string]$s.stage))),
        ('current: ' + (ConvertTo-JsonLite ([string]$s.current))),
        ('note: ' + (ConvertTo-JsonLite ([string]$s.note))),
        ('summary: ' + (ConvertTo-JsonLite ([string]$s.summary))),
        ('health_json: ' + (ConvertTo-JsonLite $s.health)),
        ('vault_json: ' + (ConvertTo-JsonLite $s.vault)),
        ('refresh_json: ' + (ConvertTo-JsonLite $s.refresh)),
        ('jump_json: ' + (ConvertTo-JsonLite $s.jump)),
        ('stages_json: ' + (ConvertTo-JsonLite @($s.stages))),
        ('history_json: ' + (ConvertTo-JsonLite @($s.history))),
        ('errors_json: ' + (ConvertTo-JsonLite @($s.errors))),
        '---',
        ''
    )
    $fm = ($fmLines -join "`n")
    $tpl = @'
<div class="litrxn-dashboard">
<div class="lr-head"><div class="lr-title">__ICON__ __LABEL__ · __TASK__</div><div class="lr-meta">开始 __STARTED__ · 更新 __UPDATED__ · 耗时 __ELAPSED__</div></div>
<div class="lr-meta">__P6_COUNTS__</div>
<div class="lr-grid">
<div class="lr-card"><div class="lr-value">__PCT__%</div><div class="lr-label">进度 __DONE__ / __TOTAL__</div><div class="lr-track"><div class="lr-fill" style="width:__PCT__%"></div></div><div class="lr-sub">__BAR__</div></div>
<div class="lr-card"><div class="lr-value">__EXTRACTED__</div><div class="lr-label">新抽条目数</div><div class="lr-sub">本次任务累计（-Extracted）</div></div>
<div class="lr-card"><div class="lr-value">__ERRCOUNT__</div><div class="lr-label">错误</div><div class="lr-sub">__ERRHINT__</div></div>
<div class="lr-card"><div class="lr-value">__HICON__</div><div class="lr-label">ChemEx 回环服务</div><div class="lr-sub">__HTEXT__</div></div>
</div>
<div class="lr-sources">litscout-run-and-review · __DRY__ · vault：__VNAME__（id __VID__）</div>
</div>

__BANNER__
**当前阶段**：__STAGE__
**当前项**：__CURRENT__
**摘要**：__NOTE__

__RESULT_BLOCK__
## 阶段清单
__STAGES__

## 时间线（最近 __HISTN__ 条）
__HISTORY__

## 错误列表
__ERRORS__

---
快捷入口：[[审核工作台|打开审核工作台]] · [[00_Home/Home|LitRxn Home]] · [[60_Dashboards/Review.base|待审 Review]]
'@
    $text = $tpl
    $text = $text.Replace('__ICON__', $icon).Replace('__LABEL__', $label).Replace('__TASK__', (Esc-Html ([string]$s.task)))
    $text = $text.Replace('__STARTED__', (Esc-Html ([string]$s.started_at))).Replace('__UPDATED__', (Esc-Html ([string]$s.updated_at))).Replace('__ELAPSED__', (Format-Elapsed $s))
    $text = $text.Replace('__PCT__', ([string]$pct)).Replace('__DONE__', ([string]$s.done)).Replace('__TOTAL__', ([string]$s.total)).Replace('__BAR__', $bar)
    $text = $text.Replace('__EXTRACTED__', ([string]$s.extracted)).Replace('__ERRCOUNT__', ([string]$errs.Count)).Replace('__ERRHINT__', $errHint)
    $text = $text.Replace('__HICON__', $hIcon).Replace('__HTEXT__', (Esc-Html $hText))
    $text = $text.Replace('__DRY__', $dry).Replace('__VNAME__', (Esc-Html $vaultName)).Replace('__VID__', (Esc-Html $vaultId))
    $text = $text.Replace('__BANNER__', $banner)
    $text = $text.Replace('__STAGE__', (Esc-Md ([string]$s.stage))).Replace('__CURRENT__', (Esc-Md ([string]$s.current))).Replace('__NOTE__', (Esc-Md ([string]$s.note)))
    $text = $text.Replace('__RESULT_BLOCK__', $resultBlock)
    $text = $text.Replace('__STAGES__', ($stageLines -join "`n"))
    $text = $text.Replace('__HISTN__', ([string]$hist.Count)).Replace('__HISTORY__', ($histLines -join "`n"))
    $text = $text.Replace('__ERRORS__', ($errLines -join "`n"))
    return ($fm + $text)
}

function Write-ProgressFile([string]$path, $s, $vault) {
    $vName = ''; $vId = ''
    if ($vault) {
        if ($vault.dir) { $vName = (Split-Path $vault.dir -Leaf) }
        if ($vault.entry) { $vName = $vault.entry.name; $vId = $vault.entry.id }
    }
    $counts = 'P6-C 待审与生产库已确认数量暂不可用'
    Push-Location -LiteralPath $root
    try {
        $raw = & (Join-Path $root '.venv\Scripts\python.exe') -m chemex.workbench.progress
        if ($LASTEXITCODE -eq 0) {
            $metrics = $raw | ConvertFrom-Json
            $counts = "P6-C 待审 $($metrics.pending) 条 · 已裁决 $($metrics.reviewed) 条 · 生产库已确认 $($metrics.human_confirmed) 条"
        }
    } finally { Pop-Location }
    $text = (Render-Progress $s $vName $vId).Replace('__P6_COUNTS__', $counts)
    $dir = Split-Path -Parent $path
    if (-not (Test-Path -LiteralPath $dir)) { $null = New-Item -ItemType Directory -Path $dir -Force }
    $enc = New-Object System.Text.UTF8Encoding $false
    $tmp = $path + '.tmp'
    [System.IO.File]::WriteAllText($tmp, $text, $enc)
    try {
        if (Test-Path -LiteralPath $path) { [System.IO.File]::Replace($tmp, $path, $null) } else { [System.IO.File]::Move($tmp, $path) }
    } catch {
        [System.IO.File]::WriteAllText($path, $text, $enc)
        try { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue } catch { }
    }
}

# ---------------------------------------------------------------- litrxn vault refresh
function Invoke-LitrxnRefresh([string]$root) {
    # litrxn vault refresh 只重建 60_Dashboards/*.base 与 00_Home/Home.md（只读两库，不写生产库）。
    $out = ''; $err = ''; $code = -1
    try {
        $exe = Join-Path $root '.venv\Scripts\python.exe'
        Push-Location -LiteralPath $root
        try {
            $out = (& $exe -m litrxn vault refresh --root $root 2>&1 | Out-String)
            $code = $LASTEXITCODE
        } finally { Pop-Location }
    } catch { $err = $_.Exception.Message }
    $j = From-JsonSafe $out $null
    $summary = ''
    if ($j) {
        $summary = ('generated_at=' + $j.generated_at + ' · papers_total=' + $j.papers_total + ' · reactions_pending=' + $j.reactions_pending + ' · reactions_human_confirmed=' + $j.reactions_human_confirmed + ' · reactions_computable=' + $j.reactions_computable + ' · paper_cards=' + $j.paper_cards)
    } elseif ($out) {
        $summary = ($out.Trim() -replace "\s+", ' ')
        if ($summary.Length -gt 300) { $summary = $summary.Substring(0, 300) + '…' }
    }
    if ($err) { $summary = $summary + ' | ' + $err }
    return [pscustomobject]@{ ok = ($code -eq 0); code = $code; text = $summary }
}

# ---------------------------------------------------------------- main
$exitCode = 0
$messages = @()
$root = $null
try { $root = Resolve-WorkspaceRoot } catch { Write-Output ('ERROR: ' + $_.Exception.Message); exit 2 }
$needUri = (($Phase -eq 'start' -or $Phase -eq 'finish') -and -not $NoObsidian)
$vault = Resolve-Vault $root -Register:$needUri
$vname = (Split-Path $vault.dir -Leaf); if ($vault.entry) { $vname = $vault.entry.name }
$progressPath = Join-Path $vault.dir $script:ProgressFileName
$gitignoreState = Ensure-Gitignore $vault.dir
$uri = $null
$health = $null
$refresh = $null
$s = $null

switch ($Phase) {
    'start' {
        if ([string]::IsNullOrWhiteSpace($Task)) { $Task = 'LitScout/LitRxn/ChemEx 任务 ' + (Now-Clock) }
        $hp = Resolve-ChemexPort
        $health = Get-ChemexHealth $hp
        $launch = $null
        if (-not $health.online) {
            if ($DryRun) {
                $messages += 'DRYRUN: /health 离线，按 -DryRun 不拉起服务，仅记录'
            } else {
                $launch = Start-ChemexFromRunKey $root
                $deadline = (Get-Date).AddSeconds($script:HealthTimeoutSec)
                while ((Get-Date) -lt $deadline -and -not $health.online) { Start-Sleep -Milliseconds 500; $health = Get-ChemexHealth $hp }
            }
        }
        $s = New-DefaultState
        $s.task = $Task; $s.total = $Total; $s.done = 0; $s.extracted = 0
        $s.stage = '准备：/health 探测 + 进度页'
        $s.current = '任务启动，等待第一个 -Phase progress'
        $s.health = [ordered]@{ online = $health.online; code = $health.code; version = $health.version; service = $health.service; url = $health.url; error = $health.error }
        $vid = ''; $vname = (Split-Path $vault.dir -Leaf)
        if ($vault.entry) { $vid = $vault.entry.id; $vname = $vault.entry.name }
        $s.vault = [ordered]@{ dir = $vault.dir; id = $vid; name = $vname; registered_by = $vault.how }
        $stageList = @()
        if ($Stages -and $Stages.Count -gt 0) {
            foreach ($n in $Stages) { $stageList += [ordered]@{ name = ([string]$n).Trim(); status = 'pending' } }
        } else {
            foreach ($n in $script:DefaultStages) { $stageList += [ordered]@{ name = $n; status = 'pending' } }
            if ($stageList.Count -gt 0) { $stageList[0].status = 'done' }
        }
        $s.stages = $stageList
        $healthWord = '离线'; if ($health.online) { $healthWord = '200 在线 v' + $health.version }
        $s.note = 'Total=' + $Total + ' · /health ' + $healthWord + ' · 开始执行'
        if (-not $health.online) {
            $detail = '/health 未在 ' + $script:HealthTimeoutSec + ' 秒内返回 200（' + $health.url + '）'
            if ($launch) { $detail += ' · 拉起: ' + $launch.detail }
            if ($health.error) { $detail += ' · ' + $health.error }
            $s.errors = @($detail); $s.status = 'error'; $exitCode = 2
            Add-History $s 'start' ('❌ ' + $detail)
        } else {
            Add-History $s 'start' ('任务开始 Total=' + $Total + ' · /health 200 v' + $health.version)
        }
        if ($launch -and $launch.launched) { Add-History $s 'start' ('已按 HKCU Run ' + $script:RunKeyName + ' 拉起 ChemEx 工作台') }
        foreach ($m in $messages) { Add-History $s 'start' $m }
        $s.updated_at = Now-Iso
        Write-ProgressFile $progressPath $s $vault
        if (-not $NoObsidian) {
            $uri = New-ObsidianUri $vault.entry $vault.dir '00_Live_Progress' 'tab'
            $ok = $false; $verified = $null
            if ($uri) {
                $ok = Open-Obsidian $uri
                Start-Sleep -Milliseconds 1500
                $verified = Confirm-ObsidianPage $vname '00_Live_Progress'
            }
            $s.jump = [ordered]@{ ok = $ok; uri = $uri; target = '00_Live_Progress'; verified = $verified }
            $word = 'Obsidian 调用失败：'; if ($ok) { $word = 'Obsidian 已调用：' }
            if ($null -ne $verified) { if ($verified) { $word += ' [已核验窗口] ' } else { $word += ' [窗口未核验到] ' } }
            Add-History $s 'start' ($word + [string]$uri)
            $s.updated_at = Now-Iso
            Write-ProgressFile $progressPath $s $vault
        }
        if (-not $vault.entry -and -not $NoObsidian) { $exitCode = 2; $messages += ('vault 未注册：' + $vault.dir + '（请在 Obsidian vault 选择器中打开一次该文件夹，或关闭 Obsidian 后重跑 start）') }
    }
    'progress' {
        $s = Read-ProgressState $progressPath
        if (-not (Test-Path -LiteralPath $progressPath)) { $s.errors = @($s.errors) + '进度页原不存在，已由 progress 新建（应先调用 -Phase start）' }
        if ($DryRun) { $s.dry_run = $true }
        if ($Total -gt 0) { $s.total = $Total }
        if ($Done -ge 0) { $s.done = $Done }
        if ($Extracted -ge 0) { $s.extracted = $Extracted }
        if ($Stage) { $s.stage = $Stage; Set-Stage $s $Stage }
        if ($PSBoundParameters.ContainsKey('Current')) { $s.current = $Current }
        if ($PSBoundParameters.ContainsKey('Note')) { $s.note = $Note }
        $s.status = 'running'
        foreach ($e in @($Errors)) { if ([string]::IsNullOrWhiteSpace([string]$e)) { continue }; $s.errors = @($s.errors) + @([string]$e) }
        $s.updated_at = Now-Iso
        $hm = ([string]$s.done + '/' + $s.total + ' · ' + $s.stage + ' · ' + $s.current)
        if ($s.note) { $hm += ' · ' + $s.note }
        Add-History $s 'progress' $hm
        Write-ProgressFile $progressPath $s $vault
        # 硬性约束：progress 阶段绝不调用 obsidian://，仅静默覆盖写入，依赖 Obsidian 热加载。
    }
    'finish' {
        $s = Read-ProgressState $progressPath
        $fresh = -not (Test-Path -LiteralPath $progressPath)
        if ($DryRun) { $s.dry_run = $true }
        if ($Total -gt 0) { $s.total = $Total }
        if ($Done -ge 0) { $s.done = $Done }
        if ($Extracted -ge 0) { $s.extracted = $Extracted }
        if ($Stage) { $s.stage = $Stage; Set-Stage $s $Stage }
        foreach ($e in @($Errors)) { if ([string]::IsNullOrWhiteSpace([string]$e)) { continue }; $s.errors = @($s.errors) + @([string]$e) }
        $s.status = $Status
        $s.summary = $Summary
        $s.finished_at = Now-Iso; $s.updated_at = $s.finished_at
        if ($fresh) { $s.errors = @($s.errors) + '进度页原不存在，已由 finish 新建（应先调用 -Phase start）' }
        if ($Status -eq 'failed') {
            $hasErr = $false; foreach ($e in @($s.errors)) { if ([string]::IsNullOrWhiteSpace([string]$e)) { continue }; $hasErr = $true }
            if (-not $hasErr) { $s.errors = @($s.errors) + @('任务以 failed 结束：' + $Summary) }
        }
        foreach ($st in @($s.stages)) { if ($st.status -eq 'active') { $st.status = 'done' } }
        $s.refresh = [ordered]@{ ok = $false; code = -1; text = '等待执行' }
        Write-ProgressFile $progressPath $s $vault
        if (-not $SkipRefresh) {
            $refresh = Invoke-LitrxnRefresh $root
            $s.refresh = [ordered]@{ ok = $refresh.ok; code = $refresh.code; text = $refresh.text }
            if (-not $refresh.ok) { $exitCode = 3; $s.errors = @($s.errors) + @('litrxn vault refresh 失败：' + $refresh.text) }
            $word = 'FAILED'; if ($refresh.ok) { $word = 'OK' }
            if ($refresh.ok) { foreach ($st in @($s.stages)) { if (([string]$st.name) -like '*litrxn vault refresh*') { $st.status = 'done' } } }
            Add-History $s 'finish' ('litrxn vault refresh ' + $word + ' · ' + $refresh.text)
        } else { $s.refresh = [ordered]@{ ok = $true; code = 0; text = '已按 -SkipRefresh 跳过' } }
        $s.updated_at = Now-Iso
        Write-ProgressFile $progressPath $s $vault
        if (-not $NoObsidian) {
            $file = $script:WorkbenchFile; if ($Target -eq 'home') { $file = $script:HomeFile }
            $uri = New-ObsidianUri $vault.entry $vault.dir $file 'tab'
            $ok = $false; $verified = $null
            if ($uri) {
                $ok = Open-Obsidian $uri
                Start-Sleep -Milliseconds 1500
                $verified = Confirm-ObsidianPage $vname $file
            }
            $s.jump = [ordered]@{ ok = $ok; uri = $uri; target = $file; verified = $verified }
            $word = 'Obsidian 跳转失败：'; if ($ok) { $word = 'Obsidian 已跳转：' }
            if ($null -ne $verified) { if ($verified) { $word += ' [已核验窗口] ' } else { $word += ' [窗口未核验到] ' } }
            Add-History $s 'finish' ($word + [string]$uri)
            $s.updated_at = Now-Iso
            Write-ProgressFile $progressPath $s $vault
        }
        if (-not $vault.entry -and -not $NoObsidian) { $exitCode = 2; $messages += ('vault 未注册：' + $vault.dir + '（请在 Obsidian vault 选择器中打开一次该文件夹，或关闭 Obsidian 后重跑 start）') }
    }
}

# ---------------------------------------------------------------- output
$state = Read-ProgressState $progressPath
$vid2 = ''; $vname2 = (Split-Path $vault.dir -Leaf)
if ($vault.entry) { $vid2 = $vault.entry.id; $vname2 = $vault.entry.name }
$pctOut = 0; if ($state.total -gt 0) { $pctOut = [math]::Round(100.0 * $state.done / $state.total, 1) }
$obsidianOut = $null
if ($s -and $s.jump) { $obsidianOut = [ordered]@{ ok = [bool]$s.jump.ok; uri = [string]$s.jump.uri; verified = $s.jump.verified } }
$vtag = ''
if ($obsidianOut -and $null -ne $obsidianOut.verified) { if ($obsidianOut.verified) { $vtag = ' · 窗口已核验' } else { $vtag = ' · 窗口未核验到' } }
$refreshOut = $null
if ($s -and $s.refresh) { $refreshOut = [ordered]@{ ok = [bool]$s.refresh.ok; text = [string]$s.refresh.text } }
$result = [ordered]@{
    phase = $Phase; ok = ($exitCode -eq 0); exit_code = $exitCode; dry_run = [bool]$DryRun
    file = $progressPath; gitignore = $gitignoreState
    vault = [ordered]@{ dir = $vault.dir; id = $vid2; name = $vname2; resolved_by = $vault.how }
    health = [ordered]@{ online = [bool]$state.health.online; version = [string]$state.health.version; url = [string]$state.health.url }
    progress = [ordered]@{ done = $state.done; total = $state.total; percent = $pctOut; extracted = $state.extracted; stage = $state.stage; current = $state.current; errors = @($state.errors).Count; status = $state.status }
    uri = $uri
    obsidian = $obsidianOut
    refresh = $refreshOut
    messages = @($messages)
}
if ($Json) {
    Write-Output (ConvertTo-JsonLite $result)
} else {
    $word = 'ERROR(' + $exitCode + ')'; if ($exitCode -eq 0) { $word = 'OK' }
    Write-Output ('[' + $Phase + '] ' + $word + ' · 进度页 ' + $progressPath)
    Write-Output ('  vault: ' + $vname2 + ' (id ' + $vid2 + ') · 解析方式 ' + $vault.how + ' · .gitignore: ' + $gitignoreState)
    $hw = '离线'; if ($result.health.online) { $hw = '200 在线 v' + $result.health.version }
    Write-Output ('  /health: ' + $hw + ' · ' + $result.health.url)
    Write-Output ('  进度: ' + $state.done + '/' + $state.total + ' (' + $pctOut + '%) · 新抽 ' + $state.extracted + ' · 错误 ' + $result.progress.errors + ' · 状态 ' + $state.status)
    if ($uri) { Write-Output ('  obsidian:// → ' + $uri + $vtag) } else { Write-Output '  obsidian:// → (本阶段不调用或 vault 未注册)' }
    if ($refreshOut) { $word = 'FAILED'; if ($refreshOut.ok) { $word = 'OK' }; Write-Output ('  litrxn vault refresh: ' + $word + ' · ' + $refreshOut.text) }
    foreach ($m in $messages) { Write-Output ('  ' + $m) }
}
exit $exitCode
