"""Runtime preflight: prove the declared capabilities actually exist before a live run.

A benchmark config *declares* capabilities (``capabilities.skill``, ``fixedTools``,
``toolsAllowed``, ...). Those declarations are only honest if the running environment can
actually provide them: the DSH profile must mount the model route, a credential must resolve,
the ChemData bundle must be present, RDKit must import, and each declared tool must answer.
This module checks exactly that and writes a machine-readable report; ``benchmark/run.py``
refuses a live run whose declarations the report does not confirm.

    python benchmark/preflight.py                       # full check incl. one model call per tool
    python benchmark/preflight.py --no-tool-probes      # fast: environment + profile + credentials
    python benchmark/preflight.py --profile headless --out benchmark/reports/runtime-preflight.json

Nothing here invents a capability: an unprobed tool is reported as ``unverified``, never as
available, and a missing probe is a *blocker* for any config that declares that tool.

Exit codes: 0 every checked capability is confirmed, 2 at least one declared capability is
unconfirmed (report still written), 1 usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "benchmark"

from benchmark.common import REPO_ROOT, ensure_dir, rel, resolve, save_json, utc_now  # noqa: E402

SCHEMA_VERSION = "runtime-preflight/0.1.0"

# The Host tools this plugin can expose. A config may declare a subset; preflight probes the
# union of every declared tool across the configs it can see, so one report serves them all.
CHEMDATA_TOOLS = (
    "chemdata_chem",
    "chemdata_normalize",
    "chemdata_render",
    "chemdata_rgroup",
    "chemdata_document",
    "chemdata_ocsr",
    "chemdata_import",
    "chemdata_review",
    "chemdata_export",
    "chemdata_task",
)

# One deterministic prompt per tool. Each asks for the tool's JSON result verbatim, so the
# probe can assert on structure instead of trusting prose. Keep these cheap: they are part of
# every live-run gate.
TOOL_PROBES = {
    "chemdata_chem": "Call the tool chemdata_chem with command=canonicalize and smiles='OC(=O)C'. "
    "Then reply with the tool's JSON output verbatim and nothing else.",
    "chemdata_normalize": "Call the tool chemdata_normalize with command=yield and text='<10%'. "
    "Then reply with the tool's JSON output verbatim and nothing else.",
    "chemdata_render": "Call the tool chemdata_render with kind=molecule and smiles='CCO'. "
    "Then reply with the tool's JSON output verbatim and nothing else.",
    "chemdata_rgroup": "Call the tool chemdata_rgroup with command=detect-dummies and smiles='c1ccccc1[*:1]'. "
    "Then reply with the tool's JSON output verbatim and nothing else.",
    "chemdata_document": "Call the tool chemdata_document with command=pages and pdf='{pdf}'. "
    "Then reply with the tool's JSON output verbatim and nothing else.",
    "chemdata_ocsr": "Call the tool chemdata_ocsr with command=detect dryRun=true and image='{image}'. "
    "Then reply with the tool's JSON output verbatim and nothing else.",
    "chemdata_import": "Call the tool chemdata_import with path='{package}'. Then reply with the tool's JSON output verbatim and nothing else.",
    "chemdata_review": "Call the tool chemdata_review with command=stats and paperId='p05'. Then reply with the tool's JSON output verbatim and nothing else.",
    "chemdata_export": "Call the tool chemdata_export with format=experiments and paperId='{export_paper}'. "
    "Then reply with the tool's JSON output verbatim and nothing else.",
    "chemdata_task": "Call the tool chemdata_task with folder='{folder}', kind=extract_text, paperId='preflight-p05' "
    "and goal='Preflight probe: build a TaskSpec from this folder and report it verbatim.' "
    "Then reply with the tool's JSON output verbatim and nothing else.",
}

# Probe fixtures: real files from this repo/workspace, never synthetic stubs, so a pass proves
# the tool read something real.
PDF_HINT = "Phobol研究和行文思路.pdf"
IMAGE_HINT = "shots"
PACKAGE_FIXTURE = "benchmark/fixtures/nitrone-3plus2/paper-p05.review-package.json"
EXPORT_PAPER = "p05"
TASK_FOLDER = "benchmark/fixtures/nitrone-3plus2"


class PreflightError(RuntimeError):
    pass


def _run(command: list[str], timeout: int, stdin_text: str | None = None, cwd: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=cwd,
    )


def resolve_cli(explicit: str | None) -> str | None:
    for candidate in (explicit, os.environ.get("DSH_CLI")):
        if candidate and Path(candidate).is_file():
            return str(Path(candidate))
    found = shutil.which("dsh")
    if found:
        return found
    default = Path(r"C:\Users\彭扬超\AppData\Local\Programs\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd")
    return str(default) if default.is_file() else None


def probe_environment(cli: str | None) -> dict:
    """Interpreter, RDKit and launcher facts. Never a guess: every value is measured."""
    env = {
        "platform": platform.platform(),
        "python": {
            "executable": sys.executable,
            "version": platform.python_version(),
        },
        "rdkit": {"available": False, "version": None, "error": None},
        "node": None,
        "git": shutil.which("git"),
        "dshCli": {"path": cli, "available": cli is not None, "version": None, "error": None},
        "chemdataPython": os.environ.get("CHEMDATA_PYTHON"),
        "dshHome": os.environ.get("DSH_HOME") or str(Path.home() / ".dsh"),
        "dshProfile": os.environ.get("DSH_PROFILE"),
    }
    try:
        import rdkit  # noqa: F401

        env["rdkit"]["available"] = True
        env["rdkit"]["version"] = getattr(rdkit, "__version__", None)
    except Exception as exc:  # noqa: BLE001 - absence is the fact being measured
        env["rdkit"]["error"] = f"{type(exc).__name__}: {exc}"
    if shutil.which("node"):
        try:
            env["node"] = _run(["node", "--version"], timeout=30).stdout.strip()
        except Exception:  # noqa: BLE001
            env["node"] = None
    if cli:
        try:
            result = _run([cli, "--version"], timeout=120)
            env["dshCli"]["version"] = (result.stdout or result.stderr or "").strip().splitlines()[0] if (result.stdout or result.stderr) else None
        except Exception as exc:  # noqa: BLE001
            env["dshCli"]["error"] = f"{type(exc).__name__}: {exc}"
            env["dshCli"]["available"] = False
    return env


PROFILE_ROW = re.compile(r"^\s*(?:-\s*)?id:\s*([A-Za-z0-9_.@/-]+)\s*$")
NAME_ROW = re.compile(r"^\s*name:\s*'?([^'\n]+)'?\s*$")


def parse_dump_config(text: str) -> dict:
    """Extract the rows the benchmark cares about from `dsh <profile> --dump-config`.

    The dump is YAML, but the project cannot take a YAML dependency for configuration; this
    scanner reads only top-level rows (`- id: ...` at indent 0 or 2) plus their `name:` and
    `disabled:` lines, which is all the gate needs. Anything unexpected yields fewer rows and
    therefore an explicit "unverified" result rather than a false pass.
    """
    rows: dict[str, dict] = {}
    current = None
    for line in text.splitlines():
        match = PROFILE_ROW.match(line)
        if match and (not line.startswith(" ") or line.startswith("  - ") or line.startswith("    - ")):
            row_id = match.group(1)
            # Only treat a row as top-level when its `- id:` is the list marker itself.
            if re.match(r"^\s*-\s*id:", line):
                current = {"id": row_id, "name": None, "disabled": False, "raw": [line]}
                rows[row_id] = current
                continue
        if current is None:
            continue
        current["raw"].append(line)
        name = NAME_ROW.match(line)
        if name and current["name"] is None:
            current["name"] = name.group(1).strip()
            continue
        if re.match(r"^\s*disabled:\s*(true|false)\s*$", line):
            current["disabled"] = line.strip().endswith("true")
    return rows


def probe_profile(cli: str, profile: str) -> dict:
    """Compose the profile and report which rows the benchmark depends on."""
    report = {
        "profile": profile,
        "composed": False,
        "rows": {},
        "modelRouteMounted": False,
        "credentialStoreEnabled": False,
        "chemdataMounted": False,
        "agentDefaultModel": None,
        "providerApiKeyRefs": {},
        "errors": [],
    }
    if not cli:
        report["errors"].append("dsh CLI not found")
        return report
    try:
        result = _run([cli, profile, "--dump-config"], timeout=180)
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(f"dump-config failed: {type(exc).__name__}: {exc}")
        return report
    if result.returncode != 0:
        report["errors"].append(f"dump-config exited {result.returncode}: {(result.stderr or '').strip()[:400]}")
        return report
    rows = parse_dump_config(result.stdout)
    report["composed"] = bool(rows)
    for row_id in ("credentials", "llm-pi-ai", "agent-default-model", "chemdata", "sandbox-policy", "tools", "tool-executor-native"):
        row = rows.get(row_id)
        report["rows"][row_id] = None if row is None else {"name": row["name"], "disabled": row["disabled"]}
    credentials = rows.get("credentials")
    report["credentialStoreEnabled"] = bool(credentials and not credentials["disabled"])
    chemdata = rows.get("chemdata")
    report["chemdataMounted"] = bool(chemdata and not chemdata["disabled"])
    llm = rows.get("llm-pi-ai")
    report["modelRouteMounted"] = bool(llm and not llm["disabled"])
    if llm:
        body = "\n".join(llm["raw"])
        for match in re.finditer(r"apiKeyEnv:\s*([A-Z0-9_]+)", body):
            report["providerApiKeyRefs"][match.group(1)] = True
        for match in re.finditer(r"^\s{4,}([a-z0-9-]+):\s*$", body, re.MULTILINE):
            provider = match.group(1)
            if provider not in ("providers",) and provider not in report["providerApiKeyRefs"]:
                report["providerApiKeyRefs"].setdefault(provider, False)
    default_model = rows.get("agent-default-model")
    if default_model:
        body = "\n".join(default_model["raw"])
        provider = re.search(r"provider:\s*'?([^'\s]+)'?", body)
        model = re.search(r"model:\s*'?([^'\s]+)'?", body)
        effort = re.search(r"reasoningEffort:\s*'?([^'\s]+)'?", body)
        report["agentDefaultModel"] = {
            "provider": provider.group(1) if provider else None,
            "model": model.group(1) if model else None,
            "reasoningEffort": effort.group(1) if effort else None,
        }
    return report


def probe_credentials(profile: dict, dsh_home: str) -> dict:
    """Report which credential refs the profile needs and whether the store or env supplies them.

    Values are never read into the report: only presence.
    """
    needed = [ref for ref, _ in profile.get("providerApiKeyRefs", {}).items() if ref.isupper()]
    report = {"needed": needed, "storePath": None, "storePresent": False, "refsPresentInStore": [], "refsPresentInEnv": [], "ready": False}
    store = Path(dsh_home) / ".credentials.yaml"
    report["storePath"] = str(store)
    if store.is_file():
        report["storePresent"] = True
        text = store.read_text(encoding="utf-8", errors="replace")
        for ref in needed:
            if re.search(rf"^\s*{re.escape(ref)}:\s*\S", text, re.MULTILINE):
                report["refsPresentInStore"].append(ref)
    for ref in needed:
        if os.environ.get(ref):
            report["refsPresentInEnv"].append(ref)
    resolved = set(report["refsPresentInStore"]) | set(report["refsPresentInEnv"])
    report["ready"] = bool(needed) and set(needed) <= resolved
    return report


def _extract_json_object(text: str) -> dict | None:
    """Same tolerant extraction the DshRunner uses, without importing it (keeps this standalone)."""
    if not text:
        return None
    decoder = json.JSONDecoder()
    index = text.find("{")
    best = None
    while index != -1:
        try:
            value, end = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            index = text.find("{", index + 1)
            continue
        if isinstance(value, dict):
            best = value
            index = text.find("{", end)
        else:
            index = text.find("{", index + 1)
    return best


def probe_tool(cli: str, profile: str, tool: str, prompt: str, timeout: int) -> dict:
    """Run one model call per tool and assert on the tool's own JSON envelope."""
    started = time.perf_counter()
    record = {"tool": tool, "status": "unverified", "ok": False, "responded": False, "error": None, "durationSeconds": None, "envelope": None}
    if not cli:
        record["error"] = "dsh CLI not found"
        return record
    try:
        result = _run([cli, profile, "--approval-policy", "never", "--json", "-"], timeout=timeout, stdin_text=prompt, cwd=str(REPO_ROOT))
    except subprocess.TimeoutExpired:
        record["status"] = "timeout"
        record["error"] = f"probe exceeded {timeout}s"
        record["durationSeconds"] = round(time.perf_counter() - started, 3)
        return record
    record["durationSeconds"] = round(time.perf_counter() - started, 3)
    events = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    final = next((event for event in reversed(events) if event.get("type") == "final"), {})
    reason = (final.get("reason") or {}) if isinstance(final, dict) else {}
    error = reason.get("error") if isinstance(reason, dict) else None
    if isinstance(error, dict):
        record["status"] = "model_error"
        record["error"] = f"{error.get('code')}: {error.get('message')}"
        return record
    text = final.get("text") if isinstance(final, dict) else None
    envelope = _extract_json_object(text or "")
    if envelope is None:
        record["status"] = "no_json"
        record["error"] = "final message contained no JSON object"
        return record
    record["envelope"] = envelope
    if "ok" in envelope:
        # `responded` is the capability fact (the Host tool exists, was routed the arguments and
        # produced its own envelope); `ok` is only whether this particular probe operation
        # succeeded. `chemdata_ocsr` with no provider configured answers
        # {"ok":false,"error":{"code":"provider_not_configured"}}: the tool is present and
        # honest, and conflating that with "tool missing" would report a false blocker.
        record["responded"] = True
        record["ok"] = bool(envelope["ok"])
        record["status"] = "ok" if record["ok"] else "tool_error"
        if not record["ok"]:
            error = envelope.get("error") or {}
            record["error"] = f"{error.get('code')}: {error.get('message')}"
    elif "error" in envelope:
        record["status"] = "tool_error"
        record["error"] = str(envelope.get("error"))[:400]
    else:
        record["status"] = "unexpected_envelope"
        record["error"] = "JSON object was not a tool envelope"
    return record


def find_probe_inputs() -> dict:
    """Locate real probe inputs. A missing input is recorded, never faked."""
    inputs: dict[str, str | None] = {"pdf": None, "image": None, "package": None, "folder": None, "exportPaper": EXPORT_PAPER}

    def first_pdf() -> str | None:
        for base in (REPO_ROOT.parent, REPO_ROOT):
            for candidate in sorted(base.glob("*.pdf")):
                return str(candidate)
        return None

    def first_image() -> str | None:
        root = REPO_ROOT / IMAGE_HINT
        if root.is_dir():
            for candidate in sorted(root.rglob("*.png")):
                return str(candidate)
        return None

    inputs["pdf"] = first_pdf()
    inputs["image"] = first_image()
    package = REPO_ROOT / PACKAGE_FIXTURE
    inputs["package"] = str(package) if package.is_file() else None
    folder = REPO_ROOT / TASK_FOLDER
    inputs["folder"] = str(folder) if folder.is_dir() else None
    return inputs


def probe_tools(cli: str, profile: str, timeout: int, inputs: dict) -> dict:
    results = {}
    for tool, template in TOOL_PROBES.items():
        prompt = template.format(
            pdf=inputs["pdf"] or "",
            image=inputs["image"] or "",
            package=inputs["package"] or "",
            export_paper=inputs["exportPaper"],
            folder=inputs["folder"] or "",
        )
        missing = []
        if "{pdf}" in template and not inputs["pdf"]:
            missing.append("pdf")
        if "{image}" in template and not inputs["image"]:
            missing.append("image")
        if "{package}" in template and not inputs["package"]:
            missing.append("package")
        if "{folder}" in template and not inputs["folder"]:
            missing.append("folder")
        if missing:
            results[tool] = {
                "tool": tool,
                "status": "missing_probe_input",
                "ok": False,
                "error": f"no real probe input for: {', '.join(missing)}",
                "durationSeconds": None,
                "envelope": None,
            }
            continue
        results[tool] = probe_tool(cli, profile, tool, prompt, timeout)
    return results


def load_configs(paths: list[str] | None = None) -> list[dict]:
    config_dir = REPO_ROOT / "benchmark" / "configs"
    files = [Path(p) for p in paths] if paths else sorted(config_dir.glob("*.json"))
    configs = []
    for path in files:
        try:
            configs.append({"path": rel(path), "config": json.loads(Path(path).read_text(encoding="utf-8"))})
        except Exception as exc:  # noqa: BLE001
            configs.append({"path": rel(path), "config": None, "error": str(exc)})
    return configs


def derive_capability_gates(configs: list[dict], tools: dict, profile: dict, credentials: dict, environment: dict, dsh_home: str | None = None) -> list[dict]:
    """Turn measurements into per-config gates: what the config declares vs what was proven."""
    gates = []
    tool_ok = {name: bool(record.get("responded")) for name, record in tools.items()}
    store = Path(dsh_home or (Path.home() / ".dsh")) / ".credentials.yaml"
    store_text = store.read_text(encoding="utf-8", errors="replace") if store.is_file() else ""

    def ref_configured(ref: str | None) -> bool:
        if not ref:
            return False
        if os.environ.get(ref):
            return True
        return re.search(rf"^\s*{re.escape(ref)}:\s*\S", store_text, re.MULTILINE) is not None

    for entry in configs:
        config = entry.get("config")
        if not config or config.get("mode") != "live":
            continue
        caps = config.get("capabilities") or {}
        runner = config.get("runner") or {}
        declared_tools = [tool for tool in caps.get("toolsAllowed") or [] if tool.startswith("chemdata_")]
        unconfirmed = [tool for tool in declared_tools if not tool_ok.get(tool)]
        requirements = []
        if config.get("status") == "blocked":
            requirements.append({"requirement": "config.status", "satisfied": False, "detail": config.get("blockedBy")})
        requirements.append({"requirement": "dshCli", "satisfied": bool(environment["dshCli"]["available"]), "detail": environment["dshCli"]["version"]})
        if runner.get("type") == "direct":
            ref = runner.get("apiKeyEnv")
            requirements.append(
                {
                    "requirement": "directRoute",
                    "satisfied": ref_configured(ref),
                    "detail": {"baseURL": runner.get("baseURL"), "model": runner.get("model"),
                               "apiKeyRef": ref, "apiKeyPresent": ref_configured(ref)},
                }
            )
        if (caps.get("directLlm") or caps.get("skill") or caps.get("fixedTools")) and runner.get("type") != "direct":
            requirements.append({"requirement": "modelRoute", "satisfied": profile["modelRouteMounted"] and credentials["ready"],
                                 "detail": {"mounted": profile["modelRouteMounted"], "credentialReady": credentials["ready"],
                                            "provider": (profile.get("agentDefaultModel") or {}).get("provider"),
                                            "model": (profile.get("agentDefaultModel") or {}).get("model")}})
        if caps.get("fixedTools"):
            if declared_tools:
                requirements.append({"requirement": "fixedTools", "satisfied": not unconfirmed,
                                     "detail": {"declared": declared_tools, "unconfirmed": unconfirmed}})
            else:
                # A config that declares no ChemData tool still declares the general tool set
                # (file/shell/Python). That is a profile fact, not a ChemData capability.
                rows = profile.get("rows") or {}
                general = all((rows.get(name) or {}).get("disabled") is False for name in ("tools", "tool-executor-native"))
                requirements.append({"requirement": "generalTools", "satisfied": general,
                                     "detail": {"tools": rows.get("tools"), "tool-executor-native": rows.get("tool-executor-native")}})
        if caps.get("skill"):
            requirements.append({"requirement": "chemdataBundle (skill)", "satisfied": profile["chemdataMounted"],
                                 "detail": "chemdata row present and enabled in the composed profile"})
        if caps.get("generatedTools"):
            requirements.append({"requirement": "generatedTools", "satisfied": bool(caps.get("generatedTools")) and profile["chemdataMounted"],
                                 "detail": "permission flag only; unverified by design (measured in the run itself)"})
        if caps.get("validatedToolReuse"):
            registry = REPO_ROOT / "benchmark" / "tool-registry" / "validated.json"
            requirements.append({"requirement": "validatedToolReuse", "satisfied": registry.is_file(), "detail": rel(registry)})
        if caps.get("humanFeedback"):
            requirements.append({"requirement": "humanFeedback", "satisfied": False,
                                 "detail": "needs a human-reviewed run corpus; never auto-satisfied by preflight"})
        gates.append(
            {
                "configId": config.get("configId"),
                "configRef": entry["path"],
                "mode": config.get("mode"),
                "declaredBlocked": config.get("status") == "blocked",
                "declaredTools": declared_tools,
                "unconfirmedTools": unconfirmed,
                "requirements": requirements,
                "satisfied": all(item["satisfied"] for item in requirements if item["requirement"] != "config.status"),
                "runnable": all(item["satisfied"] for item in requirements),
            }
        )
    return gates


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prove the benchmark's declared capabilities against the real runtime.")
    parser.add_argument("--out", default="benchmark/reports/runtime-preflight.json")
    parser.add_argument("--profile", default="headless")
    parser.add_argument("--dsh-cli", default=None)
    parser.add_argument("--no-tool-probes", action="store_true", help="skip the one-model-call-per-tool probes")
    parser.add_argument("--tool-timeout", type=int, default=600)
    parser.add_argument("--tools", nargs="*", default=None, help="probe only these tool names")
    parser.add_argument("--configs", nargs="*", default=None, help="config files feeding the capability gates")
    args = parser.parse_args(argv)

    cli = resolve_cli(args.dsh_cli)
    environment = probe_environment(cli)
    profile = probe_profile(cli, args.profile) if cli else {"errors": ["no CLI"], "profile": args.profile}
    dsh_home = environment.get("dshHome") or str(Path.home() / ".dsh")
    credentials = probe_credentials(profile, dsh_home) if profile.get("providerApiKeyRefs") is not None else {}
    inputs = find_probe_inputs()
    if args.no_tool_probes:
        tools = {tool: {"tool": tool, "status": "skipped", "ok": False, "error": "tool probes skipped (--no-tool-probes)",
                        "durationSeconds": None, "envelope": None} for tool in CHEMDATA_TOOLS}
    else:
        selected = args.tools or list(CHEMDATA_TOOLS)
        tools = probe_tools(cli, args.profile, args.tool_timeout, inputs)
        tools = {name: tools[name] for name in tools if name in selected}
    configs = load_configs(args.configs)
    gates = derive_capability_gates(configs, tools, profile, credentials, environment, dsh_home=dsh_home)

    unconfirmed = sorted(name for name, record in tools.items() if record["status"] != "skipped" and not record.get("responded"))
    blocked_gates = [gate["configId"] for gate in gates if not gate["satisfied"]]
    report = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": utc_now(),
        "generatedBy": "benchmark/preflight.py",
        "profile": args.profile,
        "environment": environment,
        "profileComposition": profile,
        "credentials": credentials,
        "probeInputs": {key: (rel(value) if value and str(value).startswith(str(REPO_ROOT)) else value) for key, value in inputs.items()},
        "tools": tools,
        "summary": {
            "toolsProbed": len([record for record in tools.values() if record["status"] not in ("skipped", "missing_probe_input")]),
            "toolsAvailable": sorted(name for name, record in tools.items() if record.get("responded")),
            "toolsOperationalOk": sorted(name for name, record in tools.items() if record.get("ok")),
            "toolsUnconfirmed": unconfirmed,
            "modelRouteReady": bool(profile.get("modelRouteMounted") and credentials.get("ready")),
            "chemdataBundleMounted": bool(profile.get("chemdataMounted")),
            "runnableConfigs": [gate["configId"] for gate in gates if gate["runnable"]],
            "blockedConfigs": blocked_gates,
        },
        "capabilityGates": gates,
        "notes": [
            "A tool is available only when a real model call returned that tool's own JSON envelope.",
            "A tool that answered {\"ok\":false,...} is still available: that is a real capability answer (for example chemdata_ocsr without a configured OCSR provider, or a probe operation that hit a business rule).",
            "toolsOperationalOk additionally requires the probe operation itself to succeed.",
            "Credentials are reported by presence only; values are never read into this report.",
            "Unconfirmed is not the same as broken: a skipped probe leaves a config non-runnable by design.",
        ],
    }
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = REPO_ROOT / out_path
    ensure_dir(out_path.parent)
    save_json(out_path, report)

    summary = report["summary"]
    print(f"preflight: modelRouteReady={summary['modelRouteReady']} chemdataBundleMounted={summary['chemdataBundleMounted']}")
    print(f"  tools available: {', '.join(summary['toolsAvailable']) or '(none)'}")
    if summary["toolsUnconfirmed"]:
        print(f"  tools unconfirmed: {', '.join(summary['toolsUnconfirmed'])}")
    print(f"  runnable configs: {', '.join(summary['runnableConfigs']) or '(none)'}")
    if summary["blockedConfigs"]:
        print(f"  non-runnable configs: {', '.join(summary['blockedConfigs'])}")
    print(f"report: {rel(out_path)}")
    return 0 if not unconfirmed else 2


if __name__ == "__main__":
    raise SystemExit(main())
