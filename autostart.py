from __future__ import annotations
import os, sys
from pathlib import Path
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "ChemExReviewWorkbench"
def _winreg():
    if os.name != "nt": raise RuntimeError("Windows current-user autostart is available only on Windows")
    import winreg
    return winreg
def registration_command(workspace: str | Path | None = None, port: int = 8765) -> str:
    root = Path(workspace).resolve() if workspace else Path(__file__).resolve().parent.parent
    exe = Path(sys.executable).resolve(); pw = exe.with_name("pythonw.exe"); exe = pw if pw.is_file() else exe
    return f'"{exe}" -m chemex editor --port {int(port)} --data-dir "{root / "02_reactions"}" --vault-dir "{root / "03_obsidian_vault"}" --no-browser'
def status() -> dict:
    try:
        winreg = _winreg()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, VALUE_NAME)
        return {"registered": True, "name": VALUE_NAME, "key": "HKCU\\" + RUN_KEY, "value": value}
    except FileNotFoundError:
        return {"registered": False, "name": VALUE_NAME, "key": "HKCU\\" + RUN_KEY}
def install(workspace: str | Path | None = None, port: int = 8765) -> dict:
    winreg = _winreg(); value = registration_command(workspace, port)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, value)
    result = status(); result["installed_value"] = value; return result
def uninstall() -> dict:
    try:
        winreg = _winreg()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, VALUE_NAME)
    except FileNotFoundError:
        pass
    return status()
