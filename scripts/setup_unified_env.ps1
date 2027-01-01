# ChemEx V2 single-environment bootstrap (Stage 2, PowerShell 7+ / Windows).
# One .venv = ChemEx + LitRxn + RDKit + Docling 2.159.1 + CUDA PyTorch + MolParser.
# Run from the workspace root:
#   powershell -NoProfile -ExecutionPolicy Bypass -File code\chemex\scripts\setup_unified_env.ps1
# CPU fallback: replace the CUDA torch/torchvision source in pyproject.toml with the
# CPU index (https://download.pytorch.org/whl/cpu) and re-run `python -m uv lock` then this script.
param([switch]$SkipSmoke)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
Set-Location $root
python -m uv --version *> $null
if ($LASTEXITCODE -ne 0) { python -m pip install --disable-pip-version-check uv }
if (-not (Test-Path ".venv\Scripts\python.exe")) { python -m uv venv .venv --python 3.12 }
python -m uv sync --locked
$env:HF_HOME = Join-Path $root "data\compute\cache\docling_hf"
New-Item -ItemType Directory -Force -Path $env:HF_HOME, (Join-Path $root "data\compute\cache\molparser") | Out-Null
if (-not $SkipSmoke) {
    & ".venv\Scripts\python.exe" -c "import torch,torchvision,docling,rdkit,molparser,chemex,litrxn; print('single .venv OK', torch.__version__, torch.cuda.is_available(), docling.__version__, molparser.__version__, rdkit.__version__)"
    if ($LASTEXITCODE -ne 0) { throw "unified environment smoke check failed" }
}
Write-Output "Unified .venv ready: $root\.venv\Scripts\python.exe"
Write-Output "HF_HOME=$env:HF_HOME; MolParser cache=$root\data\compute\cache\molparser"
Write-Output "Retired old .venv-docling; do not create per-model virtualenvs or local HTTP OCSR services."
