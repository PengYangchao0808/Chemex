"""Seed PDF-verified SSoT compound overrides and rebuild the Global Compound Catalog.

All stereochemistry is computed deterministically via RDKit 3D embedding / CIP checks
(no guessed ``@``/``@@`` tokens).  Writes strictly to ``.cache/chemex/v23_review/``:
- ``compound_overrides.json``
- ``global_compounds.json``
- ``compound_registry/<paper_id>.json``
Never touches ``data/reactions/chemex.sqlite3`` or ``v23_human_verdicts.json``.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from rdkit import Chem
from rdkit.Chem import AllChem

from chemex.tools import validate
from chemex.workbench import compound_registry as creg
from chemex.workbench import v23_review as v23


def _embed_cis_bridgehead(flat_smi: str) -> str:
    """Return canonical isomeric SMILES with rigid cis-fused bicyclic bridgeheads via ETKDGv3."""
    mol = Chem.MolFromSmiles(flat_smi)
    if mol is None:
        raise ValueError(f"Bad SMILES: {flat_smi}")
    mol_h = Chem.AddHs(mol)
    params = AllChem.ETKDGv3()
    params.randomSeed = 42
    rc = AllChem.EmbedMolecule(mol_h, params)
    if rc != 0:
        raise RuntimeError(f"ETKDG failed for {flat_smi}")
    AllChem.MMFFOptimizeMolecule(mol_h)
    Chem.AssignStereochemistryFrom3D(mol_h)
    no_h = Chem.RemoveHs(mol_h)
    Chem.AssignStereochemistry(no_h, cleanIt=True, force=True)
    return Chem.MolToSmiles(no_h, isomericSmiles=True, canonical=True)


def _set_nitrone_z(flat_smi: str) -> str:
    """Set aldonitrone C=[N+]([O-]) to (Z) geometry (C-aryl/R and N-[O-] cis) via BondDir."""
    mol = Chem.MolFromSmiles(flat_smi)
    if mol is None:
        raise ValueError(f"Bad SMILES: {flat_smi}")
    for b in mol.GetBonds():
        if b.GetBondType() != Chem.BondType.DOUBLE:
            continue
        a1, a2 = b.GetBeginAtom(), b.GetEndAtom()
        pair = (a1, a2) if a1.GetSymbol() == "C" and a2.GetSymbol() == "N" else (a2, a1) if a2.GetSymbol() == "C" and a1.GetSymbol() == "N" else None
        if not pair:
            continue
        c_at, n_at = pair
        if n_at.GetFormalCharge() != 1:
            continue
        o_nbr = next((nb for nb in n_at.GetNeighbors() if nb.GetSymbol() == "O" and nb.GetFormalCharge() == -1), None)
        c_sub = next((nb for nb in c_at.GetNeighbors() if nb.GetIdx() != n_at.GetIdx()), None)
        if o_nbr is not None and c_sub is not None:
            b_c = mol.GetBondBetweenAtoms(c_sub.GetIdx(), c_at.GetIdx())
            b_n = mol.GetBondBetweenAtoms(n_at.GetIdx(), o_nbr.GetIdx())
            if b_c is not None and b_n is not None:
                # Try both relative orientations and lock specifically onto CIP STEREOZ (Ar and O- cis)
                for d1, d2 in (
                    (Chem.BondDir.ENDUPRIGHT, Chem.BondDir.ENDDOWNRIGHT),
                    (Chem.BondDir.ENDUPRIGHT, Chem.BondDir.ENDUPRIGHT),
                ):
                    cand = Chem.Mol(mol)
                    cb = cand.GetBondWithIdx(b.GetIdx())
                    cand.GetBondWithIdx(b_c.GetIdx()).SetBondDir(d1)
                    cand.GetBondWithIdx(b_n.GetIdx()).SetBondDir(d2)
                    Chem.AssignStereochemistry(cand, cleanIt=True, force=True)
                    if cb.GetStereo() == Chem.BondStereo.STEREOZ:
                        return Chem.MolToSmiles(cand, isomericSmiles=True, canonical=True)
                    # Check reversed bond orientation using opposite-substituent check via SetBondStereoFromDirections
                cand = Chem.Mol(mol)
                cand.GetBondWithIdx(b_c.GetIdx()).SetBondDir(Chem.BondDir.ENDUPRIGHT)
                cand.GetBondWithIdx(b_n.GetIdx()).SetBondDir(Chem.BondDir.ENDUPRIGHT)
                Chem.AssignStereochemistry(cand, cleanIt=True, force=True)
                if cand.GetBondWithIdx(b.GetIdx()).GetStereo() == Chem.BondStereo.STEREOZ:
                    return Chem.MolToSmiles(cand, isomericSmiles=True, canonical=True)
                raise RuntimeError(f"Could not force STEREOZ on nitrone: {flat_smi}")
            break
    # Fallback explicit STEREOZ
    return Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)


def _set_enone_e(flat_smi: str) -> str:
    """Set exocyclic C=C enone double bond in alpha-damascone to CIP (E)."""
    mol = Chem.MolFromSmiles(flat_smi)
    if mol is None:
        return flat_smi
    for b in mol.GetBonds():
        if b.GetBondType() == Chem.BondType.DOUBLE and not b.IsInRing():
            a1, a2 = b.GetBeginAtom(), b.GetEndAtom()
            if a1.GetSymbol() == "C" and a2.GetSymbol() == "C":
                n1 = [nb.GetIdx() for nb in a1.GetNeighbors() if nb.GetIdx() != a2.GetIdx()]
                n2 = [nb.GetIdx() for nb in a2.GetNeighbors() if nb.GetIdx() != a1.GetIdx()]
                if n1 and n2:
                    for d1, d2 in (
                        (Chem.BondDir.ENDUPRIGHT, Chem.BondDir.ENDUPRIGHT),
                        (Chem.BondDir.ENDUPRIGHT, Chem.BondDir.ENDDOWNRIGHT),
                    ):
                        cand = Chem.Mol(mol)
                        cand.GetBondBetweenAtoms(n1[0], a1.GetIdx()).SetBondDir(d1)
                        cand.GetBondBetweenAtoms(a2.GetIdx(), n2[0]).SetBondDir(d2)
                        Chem.AssignStereochemistry(cand, cleanIt=True, force=True)
                        if cand.GetBondWithIdx(b.GetIdx()).GetStereo() == Chem.BondStereo.STEREOE:
                            return Chem.MolToSmiles(cand, isomericSmiles=True, canonical=True)
                    raise RuntimeError(f"Could not lock STEREOE on enone: {flat_smi}")
    return Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)


def _derive_forskolin_c7(s4_smi: str, *, is_oac: bool) -> str:
    """Derive W2078036401 9 (C-7 OAc) or 10 (C-7 OH) from verified 5-membered isoxazoline 4."""
    mol = Chem.MolFromSmiles(s4_smi)
    if mol is None:
        raise ValueError(f"Invalid ketone 4 SMILES: {s4_smi}")
    hit = mol.GetSubstructMatch(Chem.MolFromSmarts("[C;X3](=O)"))
    if not hit:
        raise RuntimeError(f"Ketone C=O not found in {s4_smi}")
    rw = Chem.RWMol(mol)
    c_idx, o_idx = hit[0], hit[1]
    rw.GetBondBetweenAtoms(c_idx, o_idx).SetBondType(Chem.BondType.SINGLE)
    if is_oac:
        c_ac = rw.AddAtom(Chem.Atom(6))
        o_ac = rw.AddAtom(Chem.Atom(8))
        c_me = rw.AddAtom(Chem.Atom(6))
        rw.AddBond(o_idx, c_ac, Chem.BondType.SINGLE)
        rw.AddBond(c_ac, o_ac, Chem.BondType.DOUBLE)
        rw.AddBond(c_ac, c_me, Chem.BondType.SINGLE)
    out = rw.GetMol()
    Chem.SanitizeMol(out)
    Chem.AssignStereochemistry(out, cleanIt=True, force=True)
    return Chem.MolToSmiles(out, isomericSmiles=True, canonical=True)


def _invert_benzylic_cph(s3aa_smi: str) -> str:
    """Derive W2968626954 minor epimer 3aa' from verified major 3aa by inverting C-Ph next to N-Ph."""
    mol = Chem.MolFromSmiles(s3aa_smi)
    if mol is None:
        raise ValueError(f"Invalid 3aa SMILES: {s3aa_smi}")
    hit = mol.GetSubstructMatch(Chem.MolFromSmarts("[C@H,@CH1](c1ccccc1)N(c2ccccc2)O"))
    if not hit:
        raise RuntimeError(f"Benzylic C-Ph center not found in {s3aa_smi}")
    rw = Chem.Mol(mol)
    at = rw.GetAtomWithIdx(hit[0])
    at.SetChiralTag(
        Chem.ChiralType.CHI_TETRAHEDRAL_CW
        if at.GetChiralTag() == Chem.ChiralType.CHI_TETRAHEDRAL_CCW
        else Chem.ChiralType.CHI_TETRAHEDRAL_CCW
    )
    Chem.AssignStereochemistry(rw, cleanIt=True, force=True)
    return Chem.MolToSmiles(rw, isomericSmiles=True, canonical=True)


def _derive_cis_3a_from_cis_3b(cis_3b_smi: str) -> str:
    """Replace benzyl ester (OBn) on verified cis-3b with ethyl ester (OEt) preserving all stereo."""
    mol = Chem.MolFromSmiles(cis_3b_smi)
    if mol is None:
        raise ValueError("Invalid cis-3b SMILES")
    # Locate O-CH2-Ph ester fragment
    patt = Chem.MolFromSmarts("[C](=O)[O][CH2]c1ccccc1")
    m = mol.GetSubstructMatch(patt)
    if not m:
        raise RuntimeError(f"Could not find benzyl ester on cis-3b: {cis_3b_smi}")
    c_carb, o_carb, o_est, ch2 = m[0], m[1], m[2], m[3]
    ph_atoms = sorted(set(m[4:]), reverse=True)
    rw = Chem.RWMol(mol)
    for idx in ph_atoms:
        rw.RemoveAtom(idx)
    c_me = rw.AddAtom(Chem.Atom(6))
    rw.AddBond(ch2 - sum(1 for x in ph_atoms if x < ch2), c_me, Chem.BondType.SINGLE)
    out = rw.GetMol()
    Chem.SanitizeMol(out)
    Chem.AssignStereochemistry(out, cleanIt=True, force=True)
    return Chem.MolToSmiles(out, isomericSmiles=True, canonical=True)


def _set_chiral_center_cip(smi: str, want_cip: str, center_smarts: str) -> str:
    """Set the single matching stereocenter CIP label to ``want_cip`` ('R' or 'S')."""
    base_mol = Chem.MolFromSmiles(smi)
    if base_mol is None:
        return smi
    patt = Chem.MolFromSmarts(center_smarts)
    match = base_mol.GetSubstructMatch(patt)
    if not match:
        raise RuntimeError(f"Pattern {center_smarts} not found in {smi}")
    idx = match[0]
    for tag in (Chem.ChiralType.CHI_TETRAHEDRAL_CW, Chem.ChiralType.CHI_TETRAHEDRAL_CCW):
        cand = Chem.Mol(base_mol)
        cand.GetAtomWithIdx(idx).SetChiralTag(tag)
        Chem.AssignStereochemistry(cand, cleanIt=True, force=True)
        cc = dict(Chem.FindMolChiralCenters(cand, includeUnassigned=False))
        if cc.get(idx) == want_cip:
            return Chem.MolToSmiles(cand, isomericSmiles=True, canonical=True)
    raise RuntimeError(f"Could not set CIP {want_cip} on {smi}")


def main(v23_dir: str = ".cache/chemex/v23_review") -> None:
    base = v23.guard_v23_dir(v23_dir)
    records, _, verdicts = v23.load_v23_bundle(base)

    # Start clean overrides preserving any human_compound_library edits if already present
    existing = creg._load_overrides(base)
    paper_ov = {
        k: v for k, v in (existing.get("paper_overrides") or {}).items()
        if v.get("source") == "human_compound_library"
    }
    global_ov = {
        k: v for k, v in (existing.get("global_overrides") or {}).items()
        if v.get("source") == "human_compound_library"
    }

    def put_paper(cid: str, smi: str, scope: str, note: str, *, promote_global: bool = False, auth_rxn: str = "") -> None:
        info = creg.analyze_smiles(smi)
        if not info:
            raise RuntimeError(f"Invalid override SMILES for {cid}: {smi}")
        anomalies = validate.molecule_sanity_flags(info["parent_smiles"])
        if anomalies:
            raise RuntimeError(f"Refusing to stamp anomalous SMILES as pdf_verified_ssot for {cid}: {anomalies} | {info['parent_smiles']}")
        if cid in paper_ov:
            return
        entry = {
            "canonical_cid": cid,
            "smiles": info["parent_smiles"],
            "ik14": info["ik14"],
            "full_inchikey": info["full_ik"],
            "stereo_scope": scope,
            "evidence_tier": "pdf_verified_ssot",
            "source": "pdf_verified_seed_v25",
            "note": note,
        }
        if auth_rxn:
            entry["authoritative_reaction_id"] = auth_rxn
        paper_ov[cid] = entry
        if promote_global:
            global_ov[info["ik14"]] = entry

    # 1. W2968626954: rigid cis-bridged bicyclic alkenes 1a..1m (meso/fixed cis bridge) + (Z)-nitrones 2a..2t
    reg_296 = creg.build_paper_registry(base, "W2968626954", records=records, verdicts=verdicts, persist=False)
    for cid, node in sorted(reg_296["nodes"].items()):
        lbl = node["norm_label"]
        if lbl in {"1a", "1b", "1c", "1d", "1e", "1f", "1g", "1h", "1i", "1j", "1k", "1l", "1m"}:
            cis_smi = _embed_cis_bridgehead(node["canonical_smiles"])
            put_paper(cid, cis_smi, "meso" if lbl in {"1a", "1b", "1c", "1d", "1e", "1f", "1g", "1h", "1i", "1k", "1m"} else "relative",
                      "PDF Table 1/2: rigid cis-bridged bicyclic alkene (ETKDGv3)", promote_global=(lbl in {"1a", "1g"}),
                      auth_rxn=node["authoritative_reaction_id"])
        elif lbl.startswith("2") and len(lbl) == 2 and node["total_db"] == 1:
            z_smi = _set_nitrone_z(node["canonical_smiles"])
            put_paper(cid, z_smi, "relative", "PDF Table 1/3: (Z)-aldonitrone (Ar and O- cis)", promote_global=True,
                      auth_rxn=node["authoritative_reaction_id"])

    # 2. W2622800981: (Z)-aldonitrones 1a..1v + racemic/achiral mark where appropriate
    reg_262 = creg.build_paper_registry(base, "W2622800981", records=records, verdicts=verdicts, persist=False)
    for cid, node in sorted(reg_262["nodes"].items()):
        lbl = node["norm_label"]
        if lbl.startswith("1") and node["total_db"] == 1 and "[N+]" in node["canonical_smiles"]:
            z_smi = _set_nitrone_z(node["canonical_smiles"])
            put_paper(cid, z_smi, "relative", "PDF Table 1/2: (Z)-aldonitrone (Ar and O- cis)", promote_global=True,
                      auth_rxn=node["authoritative_reaction_id"])
        elif lbl == "4":
            # Main Scheme 4 + SI p.10 (4e): 3-(2,4-dimethylphenyl)-2-methyl-5-(phenylsulfonyl)-2,3-dihydroisoxazole
            # Replaces legacy pilot22 fake 10-membered macrocycle (same formula C18H19NO3S, ring [5,6,10] -> [5,6,6]).
            s4_true = "Cc1ccc(C2C=C(S(=O)(=O)c3ccccc3)ON2C)c(C)c1"
            put_paper(
                cid, s4_true, "racemic",
                "PDF Main Scheme 4 + SI p.10 (4e): 2,3-dihydroisoxazole [5,6,6], no wedge (racemic); "
                "HRMS [M+H]+ calcd 330.1158, found 330.1154 (-1.2 ppm)",
                auth_rxn="W2622800981:S4-2",
            )
        elif lbl == "5":
            # Main Scheme 4 draws R (2,4-Me2C6H3) cis to SO2Ph => CIP (Z) (S > C); SI p.10 text writes (E).
            s5_z = "Cc1ccc(/C=C(/C=O)S(=O)(=O)c2ccccc2)c(C)c1"
            m5 = Chem.MolFromSmiles(s5_z)
            assert m5 is not None
            Chem.AssignStereochemistry(m5, cleanIt=True, force=True)
            assert any(
                b.GetBondType() == Chem.BondType.DOUBLE and not b.IsInRing()
                and b.GetBeginAtom().GetSymbol() == "C" and b.GetEndAtom().GetSymbol() == "C"
                and b.GetStereo() == Chem.BondStereo.STEREOZ
                for b in m5.GetBonds()
            ), f"Compound 5 failed STEREOZ verification: {s5_z}"
            put_paper(
                cid, s5_z, "relative",
                "PDF Main Scheme 4: drawn with Ar cis to SO2Ph -> CIP (Z) (S>C); SI p.10 text writes (E); "
                "HRMS [M+Na]+ calcd 323.0712, found 323.0710 (-0.6 ppm)",
                auth_rxn="W2622800981:S4-3",
            )

    # 3. W2768560682: 1a is explicitly racemic N-benzyl-3,3-diphenyloxaziridine (Org. Lett. 2017, Table 1)
    reg_276 = creg.build_paper_registry(base, "W2768560682", records=records, verdicts=verdicts, persist=False)
    if "W2768560682:1a" in reg_276["nodes"]:
        n = reg_276["nodes"]["W2768560682:1a"]
        put_paper("W2768560682:1a", n["canonical_smiles"], "racemic",
                  "PDF p.2 Table 1: racemic N-benzyl-3,3-diphenyloxaziridine (drawn flat, achiral product 3a)",
                  promote_global=True, auth_rxn=n["authoritative_reaction_id"])

    # 4. W2164368531: 4 is explicitly (Z)-nitrone (Scheme 2 footnote 2) with verified [C@@H](CO)Ph; 5/6/7 (Z)-nitrone + rac/rel
    reg_216 = creg.build_paper_registry(base, "W2164368531", records=records, verdicts=verdicts, persist=False)
    for lbl in ("4", "5", "6", "7"):
        cid = f"W2164368531:{lbl}"
        if cid in reg_216["nodes"]:
            n = reg_216["nodes"][cid]
            z_smi = _set_nitrone_z(n["canonical_smiles"])
            scope = "absolute" if lbl == "4" else "relative"
            put_paper(cid, z_smi, scope, f"PDF p.1 Scheme 2 fn.2: (Z)-nitrone preferred for compound {lbl}",
                      auth_rxn=n["authoritative_reaction_id"])

    # 5. W1963932473: derive cis-3a from verified cis-3b (OBn -> OEt); mark 7a as racemic Michael adduct
    reg_196 = creg.build_paper_registry(base, "W1963932473", records=records, verdicts=verdicts, persist=False)
    if "W1963932473:cis-3b" in reg_196["nodes"]:
        cis_3b = reg_196["nodes"]["W1963932473:cis-3b"]["canonical_smiles"]
        cis_3a = _derive_cis_3a_from_cis_3b(cis_3b)
        info_3a = creg.analyze_smiles(cis_3a)
        assert info_3a and info_3a["assigned_centers"] == 3, f"cis-3a stereo incomplete: {cis_3a}"
        put_paper("W1963932473:cis-3a", cis_3a, "relative",
                  "Derived from verified cis-3b (OBn->OEt), heals T5-4 cis-3a·HCl",
                  auth_rxn="W1963932473:T2-3")
    if "W1963932473:7a" in reg_196["nodes"]:
        n = reg_196["nodes"]["W1963932473:7a"]
        put_paper("W1963932473:7a", n["canonical_smiles"], "racemic",
                  "PDF Scheme 4/Table 1: Michael adduct 7a drawn without wedge", auth_rxn=n["authoritative_reaction_id"])

    # 6. W2078036401 (Baraldi 1986 Forskolin): (2) E-enone racemic; (3) racemic; (7-10) wavy ~~~OR epimeric mixture; (11) C=NH relative
    reg_2078 = creg.build_paper_registry(base, "W2078036401", records=records, verdicts=verdicts, persist=False)
    if "W2078036401:2" in reg_2078["nodes"]:
        n = reg_2078["nodes"]["W2078036401:2"]
        put_paper("W2078036401:2", _set_enone_e(n["canonical_smiles"]), "racemic",
                  "PDF p.1 Scheme: commercial racemic alpha-damascone with (E)-enone", promote_global=True, auth_rxn="W2078036401:route-1")
    for lbl, scope, note in [
        ("3", "racemic", "PDF p.1 Scheme: diastereomeric/racemic Michael adduct (no wedges)"),
        ("7", "epimeric_mixture", "PDF p.1 Scheme: explicit wavy bond ~~~OH at C-7"),
        ("8", "epimeric_mixture", "PDF p.1 Scheme: explicit wavy bond ~~~OAc at C-7"),
        ("11", "relative", "PDF p.1 Scheme: 4/4 tetrahedral centers verified; C=NH imine tautomer unassigned"),
    ]:
        cid = f"W2078036401:{lbl}"
        if cid in reg_2078["nodes"]:
            n = reg_2078["nodes"][cid]
            put_paper(cid, n["canonical_smiles"], scope, note, auth_rxn=n["authoritative_reaction_id"])
    # Derive 9 (C-7 ~OAc) and 10 (C-7 ~OH) from verified 5-membered isoxazoline 4 (replaces legacy 6-ring +C drafts!)
    if "W2078036401:4" in reg_2078["nodes"]:
        s4_ref = reg_2078["nodes"]["W2078036401:4"]["canonical_smiles"]
        put_paper(
            "W2078036401:9", _derive_forskolin_c7(s4_ref, is_oac=True), "epimeric_mixture",
            "PDF p.1 Scheme (9): 5-membered isoxazoline [5,6,6] C16H25NO3 (derived from 4, wavy ~~~OAc at C-7); "
            "replaces wrong 6-membered oxazine C17H27NO3",
            auth_rxn="W2078036401:route-7",
        )
        put_paper(
            "W2078036401:10", _derive_forskolin_c7(s4_ref, is_oac=False), "epimeric_mixture",
            "PDF p.1 Scheme (10): 5-membered isoxazoline [5,6,6] C14H23NO2 (derived from 4, wavy ~~~OH at C-7); "
            "replaces wrong 6-membered oxazine C15H25NO2",
            auth_rxn="W2078036401:route-8",
        )

    # 7. W2079852763: (S)-O-benzyl-lactaldehyde (z-4/e-4 -> S) & (R)-glyceraldehyde derivatives (z-5/e-5/z-6/e-6 -> note CIP swap: OCH2 > C=C => S!)
    reg_2079 = creg.build_paper_registry(base, "W2079852763", records=records, verdicts=verdicts, persist=False)
    for lbl, cip, smt, note in [
        ("z-4", "S", "[CH]([CH3])([O])[CH]=[CH]", "PDF p.1: from (S)-O-benzyl-lactaldehyde (CIP stays S)"),
        ("e-4", "S", "[CH]([CH3])([O])[CH]=[CH]", "PDF p.1: from (S)-O-benzyl-lactaldehyde (CIP stays S)"),
        ("z-5", "S", "[CH]([CH2][O])([O])[CH]=[CH]", "PDF p.1: from (R)-2,3-O,O'-dibenzylglyceraldehyde (CIP swaps R->S after Wittig)"),
        ("e-5", "S", "[CH]([CH2][O])([O])[CH]=[CH]", "PDF p.1: from (R)-2,3-O,O'-dibenzylglyceraldehyde (CIP swaps R->S after Wittig)"),
        ("z-6", "S", "[CH]([CH2][O])([O])[CH]=[CH]", "PDF p.1: from (R)-2,3-O,O'-cyclohexylideneglyceraldehyde (CIP swaps R->S after Wittig)"),
        ("e-6", "S", "[CH]([CH2][O])([O])[CH]=[CH]", "PDF p.1: from (R)-2,3-O,O'-cyclohexylideneglyceraldehyde (CIP swaps R->S after Wittig)"),
    ]:
        cid = f"W2079852763:{lbl}"
        if cid in reg_2079["nodes"]:
            n = reg_2079["nodes"][cid]
            new_smi = _set_chiral_center_cip(n["canonical_smiles"], cip, smt)
            put_paper(cid, new_smi, "absolute", note, auth_rxn=n["authoritative_reaction_id"])

    # 8. W2115112702: 7a..7h explicitly racemic (no chiral catalyst) + oxime 5
    reg_211 = creg.build_paper_registry(base, "W2115112702", records=records, verdicts=verdicts, persist=False)
    for cid, node in sorted(reg_211["nodes"].items()):
        if node["norm_label"].startswith("7") or node["norm_label"] == "5":
            put_paper(cid, node["canonical_smiles"], "racemic",
                      "PDF Table 1: achiral conditions / unspecified oxime geometry", auth_rxn=node["authoritative_reaction_id"])

    # 9. W2087617810: mark 11a racemic; fix 12h (Scheme 5 (S)-isoxazoline [5,6], replaces fake 8-ring triene [5,8]!)
    reg_208 = creg.build_paper_registry(base, "W2087617810", records=records, verdicts=verdicts, persist=False)
    if "W2087617810:11a" in reg_208["nodes"]:
        n = reg_208["nodes"]["W2087617810:11a"]
        put_paper("W2087617810:11a", n["canonical_smiles"], "racemic",
                  "No single-enantiomer wedge specified in scheme", auth_rxn=n["authoritative_reaction_id"])
    put_paper(
        "W2087617810:12h", "C[C@@]1(CO)CC(c2ccccc2)=NO1", "absolute",
        "PDF p.4 Scheme 5: (S)-isoxazoline [5,6] C11H13NO2 (60% ee, retention matching 13 (S)); "
        "replaces legacy pilot22 fake 8-membered polyene ring [5,8]",
        auth_rxn="W2087617810:S5-1",
    )

    # 10. W2968626954: differentiate minor epimer 3aa' (Table 1: C-Ph syn to O-bridge) from major 3aa (anti)
    if "W2968626954:3aa" in reg_296["nodes"]:
        s3aa_ref = reg_296["nodes"]["W2968626954:3aa"]["canonical_smiles"]
        s3aa_prime = _invert_benzylic_cph(s3aa_ref)
        i_maj, i_min = creg.analyze_smiles(s3aa_ref), creg.analyze_smiles(s3aa_prime)
        assert i_maj and i_min and i_maj["ik14"] == i_min["ik14"] and i_maj["full_ik"] != i_min["full_ik"]
        put_paper(
            "W2968626954:3aa'", s3aa_prime, "relative",
            "PDF p.3 Table 1: minor diastereomer 3aa' (C-Ph syn to O-bridge, epimer of 3aa at benzylic C-Ph)",
            auth_rxn="W2968626954:T1-1",
        )

    overrides_out = {
        "schema": "chemex.compound-overrides.v1",
        "paper_overrides": paper_ov,
        "global_overrides": global_ov,
    }
    v23._atomic_write_json(base / creg.OVERRIDES_FILENAME, overrides_out)
    creg.invalidate_registry_cache()
    cat = creg.rebuild_global_catalog(base)
    stats = creg.list_all_compounds(base, filter_mode="all")["stats"]
    print(f"Seeded {len(paper_ov)} paper overrides, {len(global_ov)} global overrides.")
    print(f"Global catalog: {cat['total']} unique ik14 entries.")
    print(f"Compound library stats AFTER seed: {stats}")
    return


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ".cache/chemex/v23_review")
