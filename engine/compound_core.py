"""Shared paper-local compound identity. No storage or review authority."""
from __future__ import annotations
import re
from functools import lru_cache
from typing import Any
from rdkit import Chem
from rdkit.Chem import rdMolDescriptors
from chemex.tools.util import sha256_json

# Match trailing salt / hydrate / solvate suffixes (NOT stereochemical prefixes).
_SALT_SUFFIX_RE = re.compile(
    r"(?:[\s·•.]*(?:HCl|HBr|HI|TFA|AcOH|HOAc|TfOH|MsOH|TsOH|H2O|MeOH|EtOH|2HCl|2TFA|1/2H2O|"
    r"hydrochloride|hydrobromide|trifluoroacetate|acetate|tosylate|mesylate|hydrate))+\s*$",
    re.I,
)
_STEREO_PREFIX_RE = re.compile(
    r"^(?:(?:\(\+\)|\(\-\)|\(±\)|\(\+/-\)|ent|rac|cis|trans|exo|endo|syn|anti|alpha|beta|α|β)[\-\s]*)+",
    re.I,
)

def normalize_compound_label(raw: Any) -> tuple[str, str]:
    """Return ``(norm_base_label, salt_form)``.

    Strips salt/hydrate suffixes (e.g. ``18b.HCl`` -> ``("18b", "HCl")``) while
    STRICTLY preserving stereochemical prefixes (``cis-``, ``trans-``, ``exo-``,
    ``endo-``, ``(+)-``, ``(-)-``, ``ent-``, ``rac-``).
    """
    text = str(raw or "").strip()
    if not text:
        return "", ""
    if "→" in text:
        text = text.split("→")[-1].strip()
    elif "->" in text:
        text = text.split("->")[-1].strip()
    text = re.sub(r"\s*\([^)]*\)\s*$", "", text).strip()
    if " / " in text:
        return "", ""
    salt_parts: list[str] = []
    m_salt = _SALT_SUFFIX_RE.search(text)
    if m_salt:
        raw_salt = m_salt.group(0).strip(" ·•.")
        if raw_salt:
            salt_parts.append(raw_salt)
        text = text[:m_salt.start()].strip(" ·•.")
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    text = re.sub(r"\s+", " ", text).strip()
    if not text or text.lower() in {
        "nr", "nd", "n.r.", "n.d.", "none", "product", "products", "aldehyde",
        "ketone", "alkene", "alkyne", "nitrone", "rcho", "substrate",
    }:
        return "", ".".join(salt_parts)
    if re.fullmatch(r"[TS]\d+-\d+[a-z]?", text, re.I) or re.fullmatch(r"route-\d+", text, re.I):
        return "", ".".join(salt_parts)
    return text.lower(), ".".join(salt_parts)


def extract_stereo_prefix(norm_label: str) -> str:
    """Extract normalized stereochemical prefix (e.g. ``cis``, ``trans``, ``exo``)."""
    m = _STEREO_PREFIX_RE.match(str(norm_label or "").strip())
    if not m:
        return ""
    return re.sub(r"[\-\s]+", "-", m.group(0).strip("- ").lower())


@lru_cache(maxsize=30000)
def plain(sm):
    if not sm:
        return None
    mol = Chem.MolFromSmiles(sm)
    Chem.RemoveStereochemistry(mol)
    return Chem.MolToSmiles(mol)


@lru_cache(maxsize=16000)
def describe(sm):
    mol = Chem.MolFromSmiles(sm)
    sites = Chem.FindPotentialStereo(mol, cleanIt=True, flagPossible=True)
    flags = [dict(type=str(x.type), index=x.centeredOn, state=str(x.specified)) for x in sites]
    return dict(
        smiles=sm,
        constitution=plain(sm),
        inchikey=Chem.MolToInchiKey(mol),
        formula=rdMolDescriptors.CalcMolFormula(mol),
        sites=flags,
        unspecified=sum(v["state"] != "Specified" for v in flags),
    )


def put(node, sm, kind, source):
    if not sm:
        return None
    v = sha256_json([node["cid"], sm])[:24]
    desc = node["versions"].setdefault(v, dict(describe(sm), version=v, sources=[]))
    if desc["smiles"] != sm:
        raise ValueError("version collision")
    val = [kind, source]
    if val not in desc["sources"]:
        desc["sources"].append(val)
    return v


def node_for(nodes, cid, lbl):
    n = nodes.setdefault(
        cid, dict(cid=cid, aliases=[], versions={}, names=[], images=[], issues=[])
    )
    if lbl and lbl not in n["aliases"]:
        n["aliases"].append(lbl)
    return n



STEREO_SCOPES = ("absolute", "relative", "racemic", "meso", "epimeric_mixture", None)
REQUIRED_FIELDS = ("id", "reactant_cids", "product_cids", "evidence")
COMPOUND_REQUIRED = ("cid", "label", "evidence")


def add_version(nodes, candidate):
    """Preserve source evidence and keep conflicting versions off already pinned edges."""
    cid, label = candidate["cid"], candidate["label"]
    node = node_for(nodes, cid, label)
    sm = candidate.get("smiles")
    base, suffix = normalize_compound_label(label)
    salt = candidate.get("salt_form") or suffix
    version = sha256_json([cid, base or label, salt, candidate.get("stereo_scope"), sm])
    record = node["versions"].setdefault(version, dict(
        version=version, smiles=sm, label=label, salt_form=salt,
        stereo_scope=candidate.get("stereo_scope"), evidence=[], evidence_ids=[]))
    for field in ("evidence", "evidence_ids"):
        for proof in candidate.get(field, []):
            if proof not in record[field]:
                record[field].append(proof)
    previous = node.get("preferred")
    if not previous:
        node["preferred"] = version
    elif previous != version:
        old = node["versions"][previous]
        if (not old["smiles"] and sm and old["label"] == label and
                old["salt_form"] == salt and old["stereo_scope"] in (None, record["stereo_scope"])):
            node["preferred"] = version
        elif "RECONCILE_COMPOUND" not in node["issues"]:
            node["issues"].append("RECONCILE_COMPOUND")
    for other in nodes.values():
        if other is node:
            continue
        for old in other["versions"].values():
            old_label = normalize_compound_label(old["label"])[0] or old["label"]
            if old_label == (base or label) and old["salt_form"] == salt and old["smiles"] != sm:
                for entry in (node, other):
                    if "RECONCILE_COMPOUND" not in entry["issues"]:
                        entry["issues"].append("RECONCILE_COMPOUND")
    return version


def participant(node, version=None):
    record = node["versions"][version or node["preferred"]]
    return dict(label=record["label"], smiles=record["smiles"], node=node["cid"], drawn=True)
