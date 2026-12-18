# ChemEx V2 Phase 1 - create the isolated Docling environment (PowerShell).
# Run from the workspace root (E:\Calculations\AI4S_ML_Studys\Phobol).
# The main ChemEx Python environment stays untouched; Docling is called in a
# subprocess or as a standalone worker.  Requires network access to PyPI/Hugging Face.
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $root
$venv = Join-Path $root ".venv-docling"
if (-not (Test-Path (Join-Path $venv "Scripts\python.exe"))) {
    python -m venv $venv --system-site-packages
}
# uv resolves Docling 2.159.1 quickly; install uv into the main env once if absent.
python -m uv --version *> $null
if ($LASTEXITCODE -ne 0) { python -m pip install --disable-pip-version-check uv }
python -m uv pip install --python (Join-Path $venv "Scripts\python.exe") "docling==2.159.1"
# The system-site NumPy 1.x optional acceleration modules conflict with Docling's NumPy 2.x;
# refresh these optional modules in the venv (Docling itself still imports without them).
python -m uv pip install --python (Join-Path $venv "Scripts\python.exe") --upgrade bottleneck numexpr pyarrow
$env:HF_HOME = (Join-Path $root "40_data\cache\docling_hf")
New-Item -ItemType Directory -Force -Path $env:HF_HOME | Out-Null
# First run downloads the Docling layout/TableFormer models into 40_data/cache/docling_hf (~0.5 GB).
Write-Output "Docling venv ready: $venv"
Write-Output "HF_HOME: $env:HF_HOME"