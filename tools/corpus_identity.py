"""Cross-check product headings locally. Results are leads, never writes to an extraction ledger."""

from __future__ import annotations
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from rdkit import Chem
from chemex.tools import hrms, tool_cli
from chemex.tools.corpus_index import lookup, _digest
from chemex.tools.util import sha256_file, write_json_atomic

LABEL = re.compile(r"\(((?:(?:exo|endo|cis|trans)-)?\d{1,3}[a-zA-Z]{0,4}(?:-[a-z])?)\)")
NAME = re.compile(
    r"((?:(?:Di|Tri)?(?:methyl|ethyl|benzyl|propyl|butyl|cyclohexyl|tert-butyl) )?[\w'′,\[\]()\-+]{14,230})\s*$",
    re.I,
)
ASSAY = re.compile(r"\bHR[ -]?MS\b.{0,145}?\bfound\s*[:,=]?\s*\d{2,4}\.\d{3,7}", re.I)


def headings(page, labels):
    """Only propose an association within one digital page and one bounded characterization."""
    if page["mode"] != "pdf":
        return
    body = page["body"]
    marks = list(LABEL.finditer(body))
    for k, m in enumerate(marks):
        label = m[1]
        if label not in labels:
            continue
        prefix = body[max(0, m.start() - 240) : m.start()].replace("‐", "-").replace("−", "-")
        match = NAME.search(re.sub(r"(?<=-)[ ]+(?=[a-zA-Z])", "", prefix))
        if not match or not re.search(r"(?:oxaz|isox|oxazin|oxat|oxath|azabicycl)", match[1], re.I):
            continue
        name = match[1]
        if name.count("(") != name.count(")") or name.count("[") != name.count("]"):
            continue
        name = re.sub(r"^\([+−-]\)-", "", name)
        row = dict(
            label=label,
            doc=page["doc"],
            sha256=page["digest"],
            page=int(page["page"]),
            offset=m.start(),
            name=name,
        )
        # A second compound heading or another HRMS clause invalidates the mass association.
        stop = min(m.end() + 2600, marks[k + 1].start() if k + 1 < len(marks) else len(body))
        part = body[m.end() : stop]
        assays = list(ASSAY.finditer(part))
        if len(assays) == 1 and len(re.findall(r"\bHR[ -]?MS\b", part, re.I)) == 1:
            clause = assays[0][0]
            parsed = hrms._scan_hrms(
                hrms._normalise_text(re.sub(r"^HR[ -]MS", "HRMS", clause, flags=re.I)), 0.001, 5, "ppm"
            )
            if len(parsed) == 1:
                a = parsed[0]
                row.update(
                    mass_offset=m.end() + assays[0].start(),
                    mass_evidence=clause,
                    formula=a["formula"],
                    adduct=a["ion_type"] if a["adduct_known"] else None,
                    found=a["found"],
                    calcd=a["calcd"],
                )
        yield row


def parse_names(root, names, jar, *, java="java"):
    """Single JVM for distinct cache misses. A blank output line is an OPSIN parse failure."""
    version = sha256_file(Path(jar))
    cache = root / "opsin"
    parsed = {}
    pending = {}
    for name in sorted(set(names)):
        if not name.strip() or any(ch in name for ch in "\n\r\x00"):
            raise ValueError("unsafe name")
        key = _digest(["opsin-smi-1", version, name])
        path = cache / (key + ".json")
        try:
            saved = json.loads(path.read_text("utf8"))
            if saved["checksum"] == _digest([key, saved["smiles"]]):
                parsed[name] = saved["smiles"]
                continue
        except (OSError, KeyError, TypeError, ValueError):
            pass
        pending[name] = (key, path)
    hits = len(parsed)
    if pending:
        with TemporaryDirectory() as temp:
            inp = Path(temp) / "names.txt"
            out = Path(temp) / "out.smi"
            inp.write_text("".join(k + "\n" for k in pending), encoding="utf8")
            subprocess.run(
                [str(java), "-Xmx512m", "-jar", str(jar), "-osmi", str(inp), str(out)],
                capture_output=True,
                timeout=180,
                check=True,
            )
            values = out.read_text("utf8").splitlines()
            if len(values) != len(pending):
                raise ValueError("OPSIN row count mismatch")
            for (name, (key, path)), smiles in zip(pending.items(), values, strict=True):
                smi = smiles.strip() or None
                if smi and Chem.MolFromSmiles(smi) is None:
                    smi = None
                write_json_atomic(path, dict(smiles=smi, checksum=_digest([key, smi])))
                parsed[name] = smi
    return parsed, hits


def compare(row, smi):
    if not smi:
        return
    mol = Chem.MolFromSmiles(smi)
    if mol is None:
        return
    if row.get("opsin"):

        def constitution(m):
            m = Chem.Mol(m)
            Chem.RemoveStereochemistry(m)
            for a in m.GetAtoms():
                a.SetAtomMapNum(0)
            return Chem.MolToSmiles(m)

        row["same_constitution"] = constitution(mol) == constitution(Chem.MolFromSmiles(row["opsin"]))
    if row.get("adduct") and row.get("found") and row.get("formula"):
        try:
            result = tool_cli._check_hrms_one(
                smi, row["found"], row["adduct"], row["formula"], 5, True, calcd_mz=row["calcd"]
            )
            row["mass_check"] = result["status"]
        except tool_cli.CliError:
            row["mass_check"] = "unsupported"
    elif "mass_evidence" in row:
        row["mass_check"] = "missing_adduct_or_formula"


def build(root, jar, *, java="java"):
    plans = json.loads((root / "plans.json").read_text("utf8"))
    headings_by_id = defaultdict(list)
    for pid, plan in plans.items():
        labels = {v if isinstance(v, str) else v["label"] for i in plan["items"] for v in i["products"]}
        for page in lookup(root, pid):
            if page["digest"] not in plan["sha256"]:
                raise ValueError("stale index")
            for h in headings(page, labels):
                headings_by_id[pid, h["label"]].append(h)
    values, hits = parse_names(
        root, [x["name"] for a in headings_by_id.values() for x in a], jar, java=java
    )
    records = []
    for pid, plan in plans.items():
        for item in plan["items"]:
            for v in item["products"]:
                label = v if isinstance(v, str) else v["label"]
                source = None if isinstance(v, str) else v.get("smiles")
                links = headings_by_id[pid, label]
                for h in links:
                    row = dict(
                        **h,
                        paper=pid,
                        id=item["id"],
                        opsin=values[h["name"]],
                        headings=len(links),
                        structure_basis="draft" if source else "opsin",
                    )
                    compare(row, source or row["opsin"])
                    if not source:
                        row.pop("same_constitution", None)
                    records.append(row)
    stats = dict(
        distinct_names=len(values),
        parsed=sum(bool(v) for v in values.values()),
        hits=hits,
        rows=len(records),
        mass=dict(Counter(i.get("mass_check", "none") for i in records)),
        compared=dict(Counter(str(i.get("same_constitution")) for i in records)),
    )
    write_json_atomic(root / "identity.json", dict(stats=stats, records=records))
    return stats


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("jar", type=Path)
    p.add_argument("--java", default="java")
    args = p.parse_args()
    print(build(args.root, args.jar, java=args.java))
