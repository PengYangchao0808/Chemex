"""One-off patch: switch the V0.1.6 audit to the shared dummy convention."""
from __future__ import annotations

from pathlib import Path

PATH = Path(__file__).resolve().parent / "decompose.py"
text = PATH.read_text(encoding="utf-8")

OLD_LABEL = '''def _dummy_label(atom: Chem.Atom) -> str:
    if atom.GetAtomMapNum() > 0:
        return f"R{atom.GetAtomMapNum()}"
    if atom.GetIsotope() > 0:
        return f"R{atom.GetIsotope()}"
    return "R"


'''
assert OLD_LABEL in text
text = text.replace(OLD_LABEL, "")

assert "if atom.GetAtomicNum() == 0]" in text
text = text.replace(
    "markers = [atom.GetIdx() for atom in group.GetAtoms() if atom.GetAtomicNum() == 0]",
    "markers = [atom.GetIdx() for atom in group.GetAtoms() if is_dummy(atom)]",
)

OLD_SITES = '''        sites.append(
            {"index": atom.GetIdx(), "label": _dummy_label(atom), "attach": neighbours[0].GetIdx()}
        )'''
NEW_SITES = '''        sites.append(
            {
                "index": atom.GetIdx(),
                "label": dummy_label(atom),
                "attach": neighbours[0].GetIdx() if neighbours else None,
            }
        )'''
assert OLD_SITES in text
text = text.replace(OLD_SITES, NEW_SITES)

OLD_LONE = '''        if len(neighbours) != 1:
            return {"status": "dummy_not_terminal", "smiles": template_smiles}'''
NEW_LONE = '''        if len(neighbours) == 0:
            # a lone dummy: the whole template molecule is one R group
            if mol.GetNumAtoms() != 1:
                return {"status": "dummy_not_terminal", "smiles": template_smiles}
            continue
        if len(neighbours) != 1:
            return {"status": "dummy_not_terminal", "smiles": template_smiles}'''
assert OLD_LONE in text
text = text.replace(OLD_LONE, NEW_LONE)

OLD_DUMMY = '''    dummies = [atom.GetIdx() for atom in template.GetAtoms() if atom.GetAtomicNum() == 0]
    if not dummies:
        return mol_key(template)'''
NEW_DUMMY = '''    dummies = [atom.GetIdx() for atom in template.GetAtoms() if is_dummy(atom)]
    if not dummies:
        return mol_key(template)
    if template.GetNumAtoms() == 1 and len(dummies) == 1:
        # the whole template molecule is one R group: the group *is* the molecule
        value = site_groups.get(dummies[0])
        if value is None:
            return None
        payload = value.get("smiles") if isinstance(value, dict) else value
        return mol_key(mol_of(payload or ""))'''
assert OLD_DUMMY in text
text = text.replace(OLD_DUMMY, NEW_DUMMY)

text = text.replace(
    '''        for atom in sorted(
            (a.GetIdx() for a in rw.GetAtoms() if a.GetAtomicNum() == 0), reverse=True
        ):''',
    '''        for atom in sorted(
            (a.GetIdx() for a in rw.GetAtoms() if is_dummy(a)), reverse=True
        ):''',
)

PATH.write_text(text, encoding="utf-8")
print("patched", PATH)
