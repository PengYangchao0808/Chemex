# Apply the ChemEx V0.1.1 benchmark composition to the `headless` DSH profile.
#
# Why this is a script and not a hand edit: the benchmark needs the shipped headless profile
# to (a) resolve a model credential from the managed store, (b) mount the `opencode-go`
# model route, and (c) mount the ChemData bundle with a working Python interpreter. All three
# are profile-layer facts; none of them is a harness bug, and all of them must be reproducible
# on another machine. This script renders benchmark/runtime/headless-benchmark.patch.yml,
# substitutes the locally resolved Python path, and writes it to
#   $DSH_HOME/profiles/headless/cordis.patch.yml
# It is idempotent and it refuses to clobber a user layer that holds unrelated entries unless
# -Force is given (the written file is always the managed block, so keep local additions in
# a separate `--patch` overlay).
#
#   pwsh scripts/benchmark/apply-headless-profile.ps1            # apply (idempotent)
#   pwsh scripts/benchmark/apply-headless-profile.ps1 -DryRun    # print the resolved file
#   pwsh scripts/benchmark/apply-headless-profile.ps1 -Python C:\path\to\python.exe
#
# Exit codes: 0 applied/printed, 1 usage or environment error.

[CmdletBinding()]
param(
  [string]$Python,
  [switch]$DryRun,
  [switch]$Force
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$templatePath = Join-Path $repo 'benchmark\runtime\headless-benchmark.patch.yml'
if (-not (Test-Path $templatePath)) { Write-Error "template not found: $templatePath"; exit 1 }

$dshHome = if ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $env:USERPROFILE '.dsh' }
$profileDir = Join-Path $dshHome 'profiles\headless'
$target = Join-Path $profileDir 'cordis.patch.yml'

function Resolve-Python {
  param([string]$Explicit)
  $candidates = @()
  if ($Explicit) { $candidates += $Explicit }
  if ($env:CHEMDATA_PYTHON) { $candidates += $env:CHEMDATA_PYTHON }
  $candidates += @(
    'C:\Anaconda\python.exe',
    (Get-Command python -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue)
  )
  foreach ($candidate in $candidates) {
    if (-not $candidate) { continue }
    if (-not (Test-Path $candidate)) { continue }
    # Resolve against the current drive so a bare `\Anaconda\python.exe` from
    # Get-Command becomes the absolute path the plugin's spawn() needs.
    $absolute = (Resolve-Path -LiteralPath $candidate).Path
    $probe = & $absolute -c "import rdkit,sys;print(rdkit.__version__)" 2>$null
    if ($LASTEXITCODE -eq 0 -and $probe) {
      return [pscustomobject]@{ Path = $absolute; Rdkit = "$probe".Trim() }
    }
  }
  return $null
}

$resolved = Resolve-Python -Explicit $Python
if ($null -eq $resolved) {
  Write-Error 'no Python interpreter with RDKit found; pass -Python <path> or set CHEMDATA_PYTHON'
  exit 1
}
# YAML single-quoted scalar: backslashes are literal, a quote would double. Windows paths
# in this profile always stay single-quoted so the loader never reads escapes.
$yamlPath = $resolved.Path.Replace("'", "''")
$rendered = (Get-Content $templatePath -Raw).Replace('__CHEMDATA_PYTHON__', $yamlPath)

if ($DryRun) {
  Write-Output "# resolved python: $($resolved.Path) (rdkit $($resolved.Rdkit))"
  Write-Output $rendered
  exit 0
}

New-Item -ItemType Directory -Force -Path $profileDir | Out-Null
if ((Test-Path $target) -and -not $Force) {
  $existing = Get-Content $target -Raw
  if ($existing -ne $rendered -and $existing -notmatch 'ChemEx V0\.1\.1 benchmark profile patch') {
    Write-Error "refusing to overwrite an unmanaged user patch layer: $target (re-run with -Force after inspecting it)"
    exit 1
  }
}
Set-Content -Path $target -Value $rendered -Encoding utf8 -NoNewline
Write-Output "wrote $target"
Write-Output "  python: $($resolved.Path) (rdkit $($resolved.Rdkit))"

# The bundle itself must be linked into the profile; `dsh plugin add` is the supported path.
$manifest = Join-Path $profileDir 'package.json'
$pluginSpec = ('link:' + ($repo -replace '\\', '/'))
if (Test-Path $manifest) {
  $profile = Get-Content $manifest -Raw | ConvertFrom-Json
  $dep = $profile.dependencies.'dsh-plugin-chemdata'
  if ($dep -ne $pluginSpec) {
    Write-Output "next: dsh plugin --profile headless add '$pluginSpec'"
  }
} else {
  Write-Output "next: dsh plugin --profile headless add '$pluginSpec'"
}
exit 0
