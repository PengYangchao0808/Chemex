from __future__ import annotations
import copy
import re
from collections import Counter
from collections.abc import Mapping
from typing import Any
from rdkit import Chem
from chemex.tools import hrms


__all__ = [
    "P6ToolError",
    "FORMULA_DELTA_DIRECTION",
    "ORGANIC_ABBREV_LIBRARY",
    "lookup_abbrev",
    "lookup_abbreviation",
    "list_abbrevs",
    "list_abbreviations",
    "abbrev_spec",
    "abbrev_specs",
    "formula_delta",
    "formula_delta_for_hrms",
    "bridge_check",
]


class P6ToolError(ValueError):
    """Structured error raised by P6 helpers (mapped to tool_cli error JSON)."""

    def __init__(self, code: str, message: str, extra: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = str(code)
        self.extra = dict(extra or {})


FORMULA_DELTA_DIRECTION = "observed - candidate"

_FORMULA_DELTA_CAVEAT = (
    "hints 仅基于净元素差的启发式提示，不能单独证明结构或反应机理；"
    "请结合 HRMS 精确质量、MS/MS、NMR 与反应条件判断。"
)

_HALOGENS = ("F", "Cl", "Br", "I")
_HALOGEN_CN = {"F": "氟", "Cl": "氯", "Br": "溴", "I": "碘"}
_METALS = {
    "Li", "Na", "K", "Rb", "Cs", "Be", "Mg", "Ca", "Sr", "Ba", "Sc", "Ti", "V", "Cr",
    "Mn", "Fe", "Co", "Ni", "Cu", "Zn", "Ga", "Ge", "Zr", "Nb", "Mo", "Ru", "Rh", "Pd",
    "Ag", "Cd", "In", "Sn", "Sb", "Te", "Hf", "Ta", "W", "Re", "Os", "Ir", "Pt", "Au",
    "Hg", "Tl", "Pb", "Bi", "Al",
}


# ---------------------------------------------------------------------------
# Small formula helpers
# ---------------------------------------------------------------------------

def _hill_order(elements: set[str]) -> list[str]:
    elems = {str(el) for el in elements if el}
    order: list[str] = []
    if "C" in elems:
        order.append("C")
        if "H" in elems:
            order.append("H")
    order.extend(sorted(el for el in elems if el not in order))
    return order


def _format_delta_formula(delta: Mapping[str, int]) -> str:
    """Format an element delta dict as '+C2 -H2 +O' (Hill-like order)."""
    nonzero = {str(el): int(n) for el, n in delta.items() if int(n)}
    if not nonzero:
        return ""
    parts: list[str] = []
    for el in _hill_order(set(nonzero)):
        n = nonzero[el]
        sign = "+" if n > 0 else "-"
        mag = abs(n)
        parts.append(f"{sign}{el}{mag if mag != 1 else ''}")
    return " ".join(parts)


def _format_net_formula(counts: Mapping[str, int]) -> str:
    """Format a fragment net-addition dict, e.g. 'C5H8O2' or 'CF3O2S -H'."""
    nonzero = {str(el): int(n) for el, n in counts.items() if int(n)}
    positive = {el: n for el, n in nonzero.items() if n > 0}
    out = hrms._hill_formula(positive) if positive else ""
    neg = {el: -n for el, n in nonzero.items() if n < 0}
    if neg:
        neg_txt = " ".join(f"-{el}{n if n != 1 else ''}" for el, n in sorted(neg.items()))
        out = (out + " " + neg_txt).strip()
    return out


def _atom_counts(mol: Chem.Mol) -> dict[str, int]:
    """Neutral-atom counts including implicit H, excluding dummy atoms."""
    mol_h = Chem.AddHs(Chem.Mol(mol))
    counts = Counter(a.GetSymbol() for a in mol_h.GetAtoms() if a.GetAtomicNum() != 0)
    return {el: int(n) for el, n in counts.items()}


def _mass_from_counts(counts: Mapping[str, int]) -> float:
    try:
        return float(hrms._formula_mass(counts))
    except Exception:
        total = 0.0
        for el, n in counts.items():
            if el not in hrms.ELEMENT_MASSES:
                raise P6ToolError("UNSUPPORTED_ELEMENT", f"no monoisotopic mass for element {el!r}")
            total += float(hrms.ELEMENT_MASSES[el]) * int(n)
        return total


def _parse_formula_input(raw: Any, field: str) -> tuple[dict[str, int], list[str], str]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raise P6ToolError("BAD_ARGS", f"{field} is required")
    if not isinstance(raw, str):
        raise P6ToolError("INVALID_FORMULA", f"{field} must be a molecular formula string: {raw!r}")
    text = raw.strip()
    counts = hrms.parse_formula(text)
    if counts is None:
        raise P6ToolError("INVALID_FORMULA", f"cannot parse {field}: {raw!r}")
    normalized: dict[str, int] = {}
    for el, n in counts.items():
        try:
            n_int = int(n)
        except (TypeError, ValueError):
            raise P6ToolError("INVALID_FORMULA", f"cannot parse {field}: {raw!r}")
        if n_int <= 0:
            raise P6ToolError("INVALID_FORMULA", f"cannot parse {field}: {raw!r} (non-positive element count)")
        normalized[str(el)] = n_int
    if not normalized:
        raise P6ToolError("INVALID_FORMULA", f"cannot parse {field}: {raw!r}")
    warnings: list[str] = []
    if re.search(r"(?:\[\s*[+\-]\s*\]|[+\-]\s*)$", text):
        warnings.append(
            f"{field} 含电荷标注；元素差只比较原子计数，忽略电荷/电子（{text!r}）。"
        )
    return normalized, warnings, text


def _formula_from_smiles(smiles: Any) -> tuple[str, str, dict[str, int], float]:
    """Return (hill formula, canonical isomeric SMILES, counts, exact mass)."""
    if not isinstance(smiles, str) or not smiles.strip():
        raise P6ToolError("INVALID_SMILES", "candidate SMILES must be a non-empty string", {"valid": False})
    try:
        mol = Chem.MolFromSmiles(smiles)
    except Exception as exc:
        raise P6ToolError("INVALID_SMILES", f"RDKit rejected SMILES: {type(exc).__name__}: {exc}", {"valid": False})
    if mol is None:
        raise P6ToolError("INVALID_SMILES", f"RDKit rejected SMILES: {smiles!r}", {"valid": False})
    if any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
        raise P6ToolError(
            "INVALID_SMILES",
            "candidate SMILES contains dummy atom(s) [*] and has no molecular formula; pass candidate_formula instead",
            {"valid": False},
        )
    try:
        counts = _atom_counts(mol)
        formula = hrms._hill_formula(counts)
        mass = _mass_from_counts(counts)
        canonical = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
    except P6ToolError:
        raise
    except Exception as exc:
        raise P6ToolError("INVALID_SMILES", f"RDKit failed to derive formula: {type(exc).__name__}: {exc}", {"valid": False})
    return formula, canonical, counts, mass


# ---------------------------------------------------------------------------
# Organic abbreviation / protecting-group library
# ---------------------------------------------------------------------------
# Every concrete fragment has exactly ONE attachment dummy (*), bonded to the
# correct attachment atom (Si for silyl groups, C for carbonyl/acetal/benzyl
# groups, S for sulfonyl groups, B for Bpin, N for Bt/N3, O for O-linked
# forms).  The dummy is not counted in the fragment formula; "net_addition" is
# the fragment minus one H (i.e. the delta expected when the group replaces an
# H on the parent molecule).

_RAW_ABBREV_ENTRIES: list[dict[str, Any]] = [
    # ---- silicon protecting groups ----------------------------------------
    dict(name="TBS", expansion="tert-butyldimethylsilyl", name_zh="叔丁基二甲基硅基",
         fragment="*[Si](C)(C)C(C)(C)C", category="protecting_group_silyl",
         aliases=["TBDMS", "tert-butyldimethylsilyl"],
         notes="经 Si 接在 O/N 上（TBS 醚/胺）；TBAF 或酸脱除，净引入 C6H14Si。TES 与其同分子式同质量，需 NMR/原料区分。"),
    dict(name="TES", expansion="triethylsilyl", name_zh="三乙基硅基",
         fragment="*[Si](CC)(CC)CC", category="protecting_group_silyl",
         aliases=["triethylsilyl"],
         notes="经 Si 接在 O/N 上；TBAF/酸脱除，净引入 C6H14Si，与 TBS 同分异构同质量。"),
    dict(name="TIPS", expansion="triisopropylsilyl", name_zh="三异丙基硅基",
         fragment="*[Si](C(C)C)(C(C)C)C(C)C", category="protecting_group_silyl",
         aliases=["triisopropylsilyl"],
         notes="经 Si 接在 O 上（TIPS 醚）；位阻大、耐碱，TBAF 脱除，净引入 C9H20Si。"),
    dict(name="TBDPS", expansion="tert-butyldiphenylsilyl", name_zh="叔丁基二苯基硅基",
         fragment="*[Si](c1ccccc1)(c1ccccc1)C(C)(C)C", category="protecting_group_silyl",
         aliases=["tert-butyldiphenylsilyl"],
         notes="经 Si 接在 O/N 上；对酸较稳定，TBAF 脱除，净引入 C16H18Si。"),
    dict(name="TMS", expansion="trimethylsilyl", name_zh="三甲基硅基",
         fragment="*[Si](C)(C)C", category="protecting_group_silyl",
         aliases=["trimethylsilyl"],
         notes="经 Si 接在 O/N 上；易水解/醇解（常作瞬态保护或 TMS 醚），净引入 C3H8Si。"),
    # ---- N / general protecting groups ------------------------------------
    dict(name="Boc", expansion="tert-butoxycarbonyl", name_zh="叔丁氧羰基",
         fragment="*C(=O)OC(C)(C)C", category="protecting_group_n",
         aliases=["t-Boc", "tert-butoxycarbonyl"],
         notes="经羰基 C 接 N/O（Boc 胺/碳酸酯）；TFA 或 HCl 脱除，净引入 C5H8O2；热解可放出异丁烯与 CO2。"),
    dict(name="Cbz", expansion="benzyloxycarbonyl", name_zh="苄氧羰基",
         fragment="*C(=O)OCc1ccccc1", category="protecting_group_n",
         aliases=["Z", "benzyloxycarbonyl"],
         notes="经羰基 C 接 N；Pd/C+H2 氢解或 TFA 脱除，净引入 C8H6O2；勿与 Bn（苄基）混淆。"),
    dict(name="Fmoc", expansion="9-fluorenylmethoxycarbonyl", name_zh="9-芴甲氧羰基",
         fragment="*C(=O)OCC1c2ccccc2-c2ccccc21", category="protecting_group_n",
         aliases=["9-fluorenylmethoxycarbonyl"],
         notes="经羰基 C 接 N；哌啶/DMF 脱除，净引入 C15H10O2；碱性条件敏感。"),
    dict(name="Alloc", expansion="allyloxycarbonyl", name_zh="烯丙氧羰基",
         fragment="*C(=O)OCC=C", category="protecting_group_n",
         aliases=["alloc", "allyloxycarbonyl"],
         notes="经羰基 C 接 N；Pd(0) 脱除，净引入 C4H4O2；与 All（烯丙基）不同。"),
    dict(name="Troc", expansion="2,2,2-trichloroethoxycarbonyl", name_zh="2,2,2-三氯乙氧羰基",
         fragment="*C(=O)OCC(Cl)(Cl)Cl", category="protecting_group_n",
         aliases=["2,2,2-trichloroethoxycarbonyl"],
         notes="经羰基 C 接 N；Zn/AcOH 或 Pd 脱除，净引入 C3HCl3O2；含 3 个 Cl。"),
    dict(name="Teoc", expansion="2-(trimethylsilyl)ethoxycarbonyl", name_zh="2-(三甲基硅基)乙氧羰基",
         fragment="*C(=O)OCC[Si](C)(C)C", category="protecting_group_n",
         aliases=["2-(trimethylsilyl)ethoxycarbonyl"],
         notes="经羰基 C 接 N；TBAF 或 TFA 脱除，净引入 C6H12O2Si。"),
    dict(name="Trt", expansion="triphenylmethyl (trityl)", name_zh="三苯甲基（Trityl）",
         fragment="*C(c1ccccc1)(c1ccccc1)c1ccccc1", category="protecting_group_n",
         aliases=["Tr", "trityl", "triphenylmethyl"],
         notes="经中心碳接 N/O/S；TFA 脱除，净引入 C19H14。"),
    dict(name="SES", expansion="2-(trimethylsilyl)ethanesulfonyl", name_zh="2-(三甲基硅基)乙磺酰基",
         fragment="*S(=O)(=O)CC[Si](C)(C)C", category="protecting_group_n",
         aliases=["2-(trimethylsilyl)ethanesulfonyl"],
         notes="经 S 接 N（磺酰胺）；TBAF 或酸脱除，净引入 C5H12O2SSi。"),
    # ---- acyl protecting groups -------------------------------------------
    dict(name="Tfa", expansion="trifluoroacetyl", name_zh="三氟乙酰基",
         fragment="*C(=O)C(F)(F)F", category="protecting_group_acyl",
         aliases=["trifluoroacetyl"],
         notes="经羰基 C 接 N/O；K2CO3/MeOH 或碱水解，净引入 C2F3O 并脱去 1 个 H；含 CF3。"),
    dict(name="Piv", expansion="pivaloyl", name_zh="特戊酰基",
         fragment="*C(=O)C(C)(C)C", category="protecting_group_acyl",
         aliases=["pivaloyl"],
         notes="经羰基 C 接 N/O；碱水解，净引入 C5H8O；与 THP 同净分子式。"),
    dict(name="Ac", expansion="acetyl", name_zh="乙酰基",
         fragment="*C(=O)C", category="protecting_group_acyl",
         aliases=["acetyl"],
         notes="经羰基 C 接 N/O（N-Ac/O-Ac）；碱水解，净引入 C2H2O。"),
    dict(name="Bz", expansion="benzoyl", name_zh="苯甲酰基",
         fragment="*C(=O)c1ccccc1", category="protecting_group_acyl",
         aliases=["benzoyl"],
         notes="经羰基 C 接 N/O（苯甲酰）；碱水解，净引入 C7H4O；勿与 Bn 混淆。"),
    # ---- benzyl-type protecting groups ------------------------------------
    dict(name="Bn", expansion="benzyl", name_zh="苄基",
         fragment="*Cc1ccccc1", category="protecting_group_benzyl",
         aliases=["benzyl"],
         notes="经 CH2 接 O/N（苄醚/苄胺）；Pd/C+H2 氢解或强酸脱除，净引入 C7H6；勿与 Bz 混淆。"),
    dict(name="PMB", expansion="p-methoxybenzyl", name_zh="对甲氧基苄基",
         fragment="*Cc1ccc(OC)cc1", category="protecting_group_benzyl",
         aliases=["MPM", "p-methoxybenzyl"],
         notes="经 CH2 接 O/N（对甲氧基苄醚）；DDQ 或 TFA 脱除，净引入 C8H8O；与 BOM 同净分子式。"),
    dict(name="PMP", expansion="p-methoxyphenyl", name_zh="对甲氧基苯基",
         fragment="*c1ccc(OC)cc1", category="protecting_group_benzyl",
         aliases=["p-methoxyphenyl"],
         notes="经芳环 C 接 N/O（对甲氧基苯基）；CAN/CN 或氧化脱除，净引入 C7H6O；与 OBn 同净分子式。"),
    # ---- acetal / ether protecting groups ---------------------------------
    dict(name="MOM", expansion="methoxymethyl", name_zh="甲氧甲基",
         fragment="*COC", category="protecting_group_acetal",
         aliases=["methoxymethyl"],
         notes="经 CH2 接 O/N（甲氧基甲基醚/胺）；酸脱除，净引入 C2H4O。"),
    dict(name="SEM", expansion="2-(trimethylsilyl)ethoxymethyl", name_zh="2-(三甲基硅基)乙氧甲基",
         fragment="*COCC[Si](C)(C)C", category="protecting_group_acetal",
         aliases=["2-(trimethylsilyl)ethoxymethyl"],
         notes="经 CH2 接 O/N；TBAF 或酸脱除，净引入 C6H14OSi；与 OTBS 同净分子式。"),
    dict(name="THP", expansion="tetrahydropyran-2-yl", name_zh="2-四氢吡喃基",
         fragment="*C1CCCCO1", category="protecting_group_acetal",
         aliases=["tetrahydropyranyl", "tetrahydropyran-2-yl", "THP ether"],
         notes="2-四氢吡喃基，经 C2 接 O（环内含 O，片段 *C1CCCCO1）；PPTS/酸脱除，净引入 C5H8O；C2 为手性中心，未标立体按非对映混合物处理。"),
    dict(name="BOM", expansion="benzyloxymethyl", name_zh="苄氧甲基",
         fragment="*COCc1ccccc1", category="protecting_group_acetal",
         aliases=["benzyloxymethyl"],
         notes="经 CH2 接 O/N（苄氧甲基）；氢解或酸脱除，净引入 C8H8O；与 PMB 同净分子式。"),
    # ---- sulfonyl protecting / activating groups --------------------------
    dict(name="Tf", expansion="trifluoromethanesulfonyl (triflyl)", name_zh="三氟甲磺酰基（Triflyl）",
         fragment="*S(=O)(=O)C(F)(F)F", category="protecting_group_sulfonyl",
         aliases=["triflyl", "trifluoromethanesulfonyl"],
         notes="经 S 接 O/N（OTf/NTf2）；强离去基/活化基，净引入 CF3O2S 并脱去 1 个 H。"),
    dict(name="Ts", expansion="p-toluenesulfonyl (tosyl)", name_zh="对甲苯磺酰基（Tosyl）",
         fragment="*S(=O)(=O)c1ccc(C)cc1", category="protecting_group_sulfonyl",
         aliases=["Tos", "tosyl", "p-toluenesulfonyl"],
         notes="经 S 接 O/N（Ts 酯/磺酰胺）；净引入 C7H6O2S；对甲苯磺酰基。"),
    dict(name="Ms", expansion="methanesulfonyl (mesyl)", name_zh="甲磺酰基（Mesyl）",
         fragment="*S(=O)(=O)C", category="protecting_group_sulfonyl",
         aliases=["mesyl", "methanesulfonyl"],
         notes="经 S 接 O/N（Ms 酯/磺酰胺）；净引入 C1H2O2S；甲磺酰基。"),
    dict(name="o-Ns", expansion="2-nitrobenzenesulfonyl (o-nosyl)", name_zh="邻硝基苯磺酰基（o-Ns）",
         fragment="*S(=O)(=O)c1ccccc1[N+](=O)[O-]", category="protecting_group_sulfonyl",
         aliases=["o-nosyl", "2-nitrobenzenesulfonyl"],
         notes="邻硝基苯磺酰基，经 S 接 N；与 p-Ns 同分子式但取代位不同；硫醇/碱脱除。"),
    dict(name="p-Ns", expansion="4-nitrobenzenesulfonyl (p-nosyl)", name_zh="对硝基苯磺酰基（p-Ns）",
         fragment="*S(=O)(=O)c1ccc([N+](=O)[O-])cc1", category="protecting_group_sulfonyl",
         aliases=["p-nosyl", "4-nitrobenzenesulfonyl"],
         notes="对硝基苯磺酰基，经 S 接 N；与 o-Ns 同分子式但取代位不同；硫醇/碱脱除。"),
    # ---- boron / heteroaryl / azide --------------------------------------
    dict(name="Bpin", expansion="pinacolatoboryl (pinacolboronate)", name_zh="频哪醇硼酸酯基",
         fragment="*B1OC(C)(C)C(C)(C)O1", category="boronate",
         aliases=["BPin", "pinacolboronate", "pinacolatoboryl"],
         notes="经 B 接 C（芳基/烯基硼酸酯，Suzuki 底物）；净引入 C6H11BO2；B–C 按单键处理。"),
    dict(name="Bt", expansion="benzotriazol-1-yl", name_zh="苯并三唑-1-基",
         fragment="*n1nnc2ccccc12", category="heteroaryl",
         aliases=["benzotriazolyl", "benzotriazol-1-yl", "1H-benzotriazol-1-yl"],
         notes="苯并三唑-1-基，经 N1 接 C（Bt 活化酯/醚）；净引入 C6H3N3；不同于 HOBt。"),
    dict(name="N3", expansion="azido", name_zh="叠氮基",
         fragment="*N=[N+]=[N-]", category="azide",
         aliases=["azido", "azide"],
         notes="叠氮基，经 N 接 C；Staudinger 还原/点击化学；净变化 N3 并脱去 1 个 H。"),
    # ---- simple substituent abbreviations ---------------------------------
    dict(name="Me", expansion="methyl", name_zh="甲基",
         fragment="*C", category="alkyl", aliases=["methyl"],
         notes="甲基，经 C 接 C/N/O；净引入 CH2（–H→–CH3）。"),
    dict(name="Et", expansion="ethyl", name_zh="乙基",
         fragment="*CC", category="alkyl", aliases=["ethyl"],
         notes="乙基，经 CH2 接 C/N/O；净引入 C2H4（–H→–CH2CH3）。"),
    dict(name="iPr", expansion="isopropyl", name_zh="异丙基",
         fragment="*C(C)C", category="alkyl", aliases=["i-Pr", "isopropyl"],
         notes="异丙基，经 CH 接 C/N/O；净引入 C3H6。"),
    dict(name="tBu", expansion="tert-butyl", name_zh="叔丁基",
         fragment="*C(C)(C)C", category="alkyl", aliases=["t-Bu", "tert-butyl"],
         notes="叔丁基，经季碳接 C/N/O；净引入 C4H8。"),
    dict(name="Ph", expansion="phenyl", name_zh="苯基",
         fragment="*c1ccccc1", category="aryl", aliases=["phenyl"],
         notes="苯基，经芳环 C 接 C/N/O；净引入 C6H4。"),
    dict(name="Cy", expansion="cyclohexyl", name_zh="环己基",
         fragment="*C1CCCCC1", category="aryl", aliases=["cyclohexyl"],
         notes="环己基，经 CH 接 C/N/O；净引入 C6H10。"),
    dict(name="All", expansion="allyl", name_zh="烯丙基",
         fragment="*CC=C", category="alkyl", aliases=["allyl"],
         notes="烯丙基，经 CH2 接 C/N/O；净引入 C3H4；与 Alloc 不同。"),
    # ---- O-linked drawing forms (include the linking O) ------------------
    dict(name="OAc", expansion="acetoxy (O-acetyl)", name_zh="乙酰氧基",
         fragment="*OC(C)=O", category="protecting_group_o",
         aliases=["AcO", "acetoxy"],
         notes="乙酰氧基（O-Ac），经 O 接 C；净引入 C2H2O2；碱水解为醇。"),
    dict(name="OBn", expansion="benzyloxy (O-benzyl)", name_zh="苄氧基",
         fragment="*OCc1ccccc1", category="protecting_group_o",
         aliases=["BnO", "benzyloxy"],
         notes="苄氧基（O-Bn），经 O 接 C；净引入 C7H6O；与 PMP 同净分子式；氢解脱苄。"),
    dict(name="OBz", expansion="benzoyloxy (O-benzoyl)", name_zh="苯甲酰氧基",
         fragment="*OC(=O)c1ccccc1", category="protecting_group_o",
         aliases=["BzO", "benzoyloxy"],
         notes="苯甲酰氧基（O-Bz），经 O 接 C；净引入 C7H4O2；碱水解。"),
    dict(name="OTBS", expansion="tert-butyldimethylsilyloxy (TBS ether)", name_zh="叔丁基二甲基硅氧基",
         fragment="*O[Si](C)(C)C(C)(C)C", category="protecting_group_o",
         aliases=["TBSO", "TBS ether"],
         notes="TBS 醚（TBSO–/–OTBS），经 O 接 C；净引入 C6H14OSi；与 SEM 同净分子式；TBAF 脱除。"),
    dict(name="OTIPS", expansion="triisopropylsilyloxy (TIPS ether)", name_zh="三异丙基硅氧基",
         fragment="*O[Si](C(C)C)(C(C)C)C(C)C", category="protecting_group_o",
         aliases=["TIPSO", "TIPS ether"],
         notes="TIPS 醚，经 O 接 C；净引入 C9H20OSi。"),
    dict(name="OTBDPS", expansion="tert-butyldiphenylsilyloxy (TBDPS ether)", name_zh="叔丁基二苯基硅氧基",
         fragment="*O[Si](c1ccccc1)(c1ccccc1)C(C)(C)C", category="protecting_group_o",
         aliases=["TBDPSO", "TBDPS ether"],
         notes="TBDPS 醚，经 O 接 C；净引入 C16H18OSi。"),
    dict(name="OTf", expansion="trifluoromethanesulfonate (triflate)", name_zh="三氟甲磺酸酯基",
         fragment="*OS(=O)(=O)C(F)(F)F", category="protecting_group_o",
         aliases=["TfO", "triflate"],
         notes="三氟甲磺酸酯（triflate），经 O 接 C；强离去基，净引入 CF3O3S 并脱去 1 个 H。"),
    dict(name="OTs", expansion="p-toluenesulfonate (tosylate)", name_zh="对甲苯磺酸酯基",
         fragment="*OS(=O)(=O)c1ccc(C)cc1", category="protecting_group_o",
         aliases=["TsO", "tosylate"],
         notes="对甲苯磺酸酯（tosylate），经 O 接 C；离去基，净引入 C7H6O3S。"),
    dict(name="OMs", expansion="methanesulfonate (mesylate)", name_zh="甲磺酸酯基",
         fragment="*OS(=O)(=O)C", category="protecting_group_o",
         aliases=["MsO", "mesylate"],
         notes="甲磺酸酯（mesylate），经 O 接 C；离去基，净引入 C1H2O3S。"),
    dict(name="OTHP", expansion="tetrahydropyran-2-yloxy (THP ether)", name_zh="2-四氢吡喃氧基",
         fragment="*OC1CCCCO1", category="protecting_group_o",
         aliases=["THPO", "THP ether"],
         notes="THP 醚（2-四氢吡喃基醚），经 O 接 C；净引入 C5H8O2；与 Boc/OPiv 同净分子式；酸脱除。"),
    dict(name="OMOM", expansion="methoxymethoxy (MOM ether)", name_zh="甲氧甲氧基",
         fragment="*OCOC", category="protecting_group_o",
         aliases=["MOMO", "MOM ether"],
         notes="MOM 醚，经 O 接 C；净引入 C2H4O2；酸脱除。"),
    dict(name="OPMB", expansion="p-methoxybenzyloxy (PMB ether)", name_zh="对甲氧基苄氧基",
         fragment="*OCc1ccc(OC)cc1", category="protecting_group_o",
         aliases=["PMBO", "PMB ether"],
         notes="PMB 醚，经 O 接 C；净引入 C8H8O2；DDQ/TFA 脱除。"),
    dict(name="OPiv", expansion="pivaloyloxy (O-pivaloyl)", name_zh="特戊酰氧基",
         fragment="*OC(=O)C(C)(C)C", category="protecting_group_o",
         aliases=["PivO", "pivaloyloxy"],
         notes="特戊酰氧基（O-Piv），经 O 接 C；净引入 C5H8O2；与 Boc/OTHP 同净分子式；碱水解。"),
    # ---- context-dependent placeholders (no safe single-dummy fragment) ---
    dict(name="Ns", expansion="nitrobenzenesulfonyl (o-/p- ambiguous)", name_zh="硝基苯磺酰基（邻/对位未指明）",
         fragment=None, category="generic", needs_context=True,
         aliases=["nosyl"],
         notes="Ns 可指邻硝基苯磺酰基（o-Ns）或对硝基苯磺酰基（p-Ns），二者同分子式但取代位不同，无法用单一 dummy 唯一表示；请按结构选择 o-Ns 或 p-Ns 条目。"),
    dict(name="PG", expansion="generic protecting group", name_zh="通用保护基（未指明）",
         fragment=None, category="generic", needs_context=True,
         aliases=["protecting group"],
         notes="通用保护基占位符，不指明具体结构/连接原子，无法安全展开为单一 *FRAGMENT；请按反应式或结构图选择具体保护基（Boc、TBS、Ac、Bn 等）。"),
]


def _analyze_fragment(fragment: str) -> dict[str, Any]:
    mol = Chem.MolFromSmiles(fragment)
    if mol is None:
        raise ValueError(f"invalid abbreviation fragment: {fragment!r}")
    dummies = [a.GetIdx() for a in mol.GetAtoms() if a.GetAtomicNum() == 0]
    if len(dummies) != 1:
        raise ValueError(f"abbreviation fragment must have exactly one dummy [*]: {fragment!r}")
    dummy = mol.GetAtomWithIdx(dummies[0])
    if dummy.GetDegree() != 1:
        raise ValueError(f"abbreviation dummy must have exactly one bond: {fragment!r}")
    attachment = dummy.GetNeighbors()[0]
    counts = _atom_counts(mol)
    formula = hrms._hill_formula(counts)
    net = dict(counts)
    net["H"] = int(net.get("H", 0)) - 1
    net = {el: int(n) for el, n in net.items() if int(n) != 0}
    return {
        "formula": formula,
        "net_addition": net,
        "net_addition_formula": _format_net_formula(net),
        "attachment_atom": attachment.GetSymbol(),
    }


def _build_library() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in _RAW_ABBREV_ENTRIES:
        entry = copy.deepcopy(raw)
        entry["aliases"] = list(raw.get("aliases") or [])
        entry["needs_context"] = bool(raw.get("needs_context", False))
        fragment = entry.get("fragment")
        if fragment:
            info = _analyze_fragment(fragment)
            entry.update(info)
            entry["smiles"] = fragment
            entry["abbrev"] = f"{entry['name']}={fragment}"
        else:
            entry.update({
                "formula": None,
                "net_addition": None,
                "net_addition_formula": None,
                "attachment_atom": None,
                "smiles": None,
                "abbrev": None,
            })
        out.append(entry)
    return out


ORGANIC_ABBREV_LIBRARY: list[dict[str, Any]] = _build_library()

_ABBREV_BY_EXACT: dict[str, dict[str, Any]] = {}
for _entry in ORGANIC_ABBREV_LIBRARY:
    _ABBREV_BY_EXACT.setdefault(str(_entry["name"]).casefold(), _entry)
    for _alias in _entry.get("aliases") or []:
        _ABBREV_BY_EXACT.setdefault(str(_alias).casefold(), _entry)

# Net-addition lookup used by formula-delta hints.  Simple alkyl/aryl
# abbreviations are deliberately excluded: their deltas already have dedicated
# hints (e.g. +CH2, +C2H4) and labelling them "protecting groups" would be
# misleading.  Generic/context-only entries have no net_addition and are skipped.
_HINT_INDEX_CATEGORIES = {
    "protecting_group_silyl",
    "protecting_group_n",
    "protecting_group_acetal",
    "protecting_group_acyl",
    "protecting_group_benzyl",
    "protecting_group_sulfonyl",
    "protecting_group_o",
    "boronate",
    "heteroaryl",
    "azide",
}
_ABBREV_ADDITION_INDEX: dict[tuple[tuple[str, int], ...], list[dict[str, Any]]] = {}
for _entry in ORGANIC_ABBREV_LIBRARY:
    _net = _entry.get("net_addition")
    if _net and _entry.get("category") in _HINT_INDEX_CATEGORIES:
        _ABBREV_ADDITION_INDEX.setdefault(tuple(sorted(_net.items())), []).append(_entry)


def list_abbrevs(query: str | None = None, category: str | None = None,
                 include_context: bool = True) -> list[dict[str, Any]]:
    """List library entries (deep copies), optionally filtered by text query/category.

    Query is case-insensitive and split on whitespace; every token must occur in
    the entry's name, aliases, expansion, Chinese name, category (English or
    Chinese label) or fragment.  include_context=False omits entries with
    needs_context.
    """
    entries = list(ORGANIC_ABBREV_LIBRARY)
    if category:
        cat_key = str(category).strip().casefold()
        entries = [e for e in entries if str(e.get("category", "")).casefold() == cat_key]
    if query is not None and str(query).strip():
        tokens = [t for t in str(query).casefold().split() if t]

        def haystack(entry: dict[str, Any]) -> str:
            parts = [
                entry.get("name", ""), entry.get("expansion", ""), entry.get("name_zh", ""),
                entry.get("category", ""), entry.get("fragment") or "",
                _CATEGORY_LABEL.get(str(entry.get("category", "")), ""),
            ] + list(entry.get("aliases") or [])
            return " ".join(str(p) for p in parts).casefold()

        entries = [e for e in entries if all(tok in haystack(e) for tok in tokens)]
    if not include_context:
        entries = [e for e in entries if not e.get("needs_context")]
    return [copy.deepcopy(e) for e in entries]


def lookup_abbrev(name: str) -> dict[str, Any] | None:
    """Exact (case-insensitive) lookup by canonical name or alias; deep copy or None."""
    if not isinstance(name, str):
        return None
    key = name.strip().casefold()
    if not key:
        return None
    entry = _ABBREV_BY_EXACT.get(key)
    return copy.deepcopy(entry) if entry is not None else None


def abbrev_spec(name: str) -> str | None:
    """Return the verify-chem spec 'NAME=*FRAGMENT' for a library entry, or None."""
    entry = lookup_abbrev(name)
    if entry is None or entry.get("needs_context") or not entry.get("fragment"):
        return None
    return f"{entry['name']}={entry['fragment']}"


def abbrev_specs(names: list[str] | None = None) -> list[str]:
    """Return verify-chem specs for the whole library (or the requested names)."""
    if names is None:
        entries = ORGANIC_ABBREV_LIBRARY
        return [f"{e['name']}={e['fragment']}" for e in entries
                if e.get("fragment") and not e.get("needs_context")]
    out: list[str] = []
    for name in names:
        spec = abbrev_spec(name)
        if spec is not None:
            out.append(spec)
    return out


# Convenience synonyms (same objects / behaviour).
lookup_abbreviation = lookup_abbrev
list_abbreviations = list_abbrevs


# ---------------------------------------------------------------------------
# formula_delta hints
# ---------------------------------------------------------------------------

_CATEGORY_LABEL = {
    "protecting_group_silyl": "硅基保护基",
    "protecting_group_n": "N-保护基",
    "protecting_group_acetal": "缩醛/醚类保护基",
    "protecting_group_acyl": "酰基保护基",
    "protecting_group_benzyl": "苄基型保护基",
    "protecting_group_sulfonyl": "磺酰基保护基/活化基",
    "protecting_group_o": "O-保护基/活化基",
    "boronate": "硼酸酯基",
    "heteroaryl": "杂芳基/偶联基团",
    "azide": "叠氮基",
    "alkyl": "烷基",
    "aryl": "芳基",
    "generic": "通用缩写",
}


def _abbrev_names(entries: list[dict[str, Any]]) -> str:
    return " / ".join(str(e["name"]) for e in entries)


def _abbrev_hint_text(entries: list[dict[str, Any]], delta: Mapping[str, int], positive: bool) -> str:
    names = _abbrev_names(entries)
    labels = sorted({_CATEGORY_LABEL.get(str(e.get("category")), str(e.get("category"))) for e in entries})
    label_txt = "、".join(labels)
    net_txt = entries[0].get("net_addition_formula") or _format_net_formula(delta)
    delta_txt = ("+" if positive else "-") + str(net_txt)
    is_protecting = any("protecting_group" in str(e.get("category")) for e in entries)
    if positive:
        if is_protecting:
            return (
                f"保护基提示：净 {delta_txt} 与 {names} 的净引入一致（单连接基团取代 1 个 H；类别：{label_txt}）——"
                f"检查是否发生该类保护基的引入/衍生化；若为同分异构净增量，需结合 NMR/反应条件区分。"
            )
        return (
            f"基团/缩写提示：净 {delta_txt} 与 {names}（{label_txt}）的净引入一致（单连接基团取代 1 个 H）——"
            f"检查是否为该基团引入/衍生化；同分异构净增量需结合 NMR/反应条件区分。"
        )
    if is_protecting:
        return (
            f"保护基提示：净 {delta_txt} 与 {names} 的脱除一致（脱保护后恢复 1 个 H；类别：{label_txt}）——"
            f"检查 TFA/HCl、TBAF、Pd/C 等脱保护条件或保护基是否部分脱落；"
            f"若为同分异构净增量，需结合 NMR/反应条件区分。"
        )
    return (
        f"基团/缩写提示：净 {delta_txt} 与 {names}（{label_txt}）的脱除一致（恢复 1 个 H）——"
        f"检查该基团脱除/离去或偶联后脱落；同分异构净增量需结合 NMR/反应条件区分。"
    )


def _build_hints(delta: Mapping[str, int]) -> tuple[list[str], list[str]]:
    d = {str(el): int(n) for el, n in delta.items() if int(n)}
    hints: list[str] = []
    codes: list[str] = []

    def add(code: str, text: str) -> None:
        if code in codes:
            return
        codes.append(code)
        hints.append(text)

    if not d:
        add(
            "NO_ELEMENT_CHANGE",
            "净元素差为 0：观测式与候选式元素组成一致。若 HRMS 仍判 MISMATCH，"
            "优先核对 m/z、加合物/电荷、电子校正或同位素峰选取，而不是元素组成。",
        )
        return hints, codes

    delta_txt = _format_delta_formula(d)

    # --- oxygen / oxidation state -----------------------------------------
    if d == {"O": 1}:
        add(
            "OXIDATION_OR_HYDROXYLATION",
            "净 +O：氧化态/不饱和度升高，常见于羟基化（C–H→C–OH）、环氧化、N-氧化（N→N–O）、"
            "亚砜化（S→S=O）或羰基引入（若同时 −H2 见羰基氧化提示）；也可能是 reported formula 漏写 O。",
        )
    if d == {"O": 1, "H": -2}:
        add(
            "CARBONYL_OXIDATION",
            "净 +O −H2：典型的醇→酮/醛（C–OH→C=O）或亚甲基→羰基氧化（−CH2−→−C(=O)−）；"
            "检查氧化剂/脱氢条件与产物氧化态；也可能是 reported formula 的 O/H 计数写错。",
        )
    if d == {"O": -1}:
        add(
            "DEOXYGENATION",
            "净 −O：脱氧/还原（N-氧化物→胺、亚砜→硫醚、环氧化物→烯烃、羰基→亚甲基/醇等）"
            "或 reported formula 少算 O；核对是否为脱氧/脱水/还原步骤。",
        )
    if d == {"O": -1, "H": 2}:
        add(
            "HYDRODEOXYGENATION",
            "净 −O +H2：加氢脱氧（C=O→CH2，如 Wolff–Kishner、Clemmensen、催化氢解）"
            "或环氧化物/羰基的还原脱氧；确认还原条件与 H 来源。",
        )
    if d == {"O": 2}:
        add(
            "DIOXYGENATION",
            "净 +O2：可能为双氧化/过氧化、氧化裂解或 O2 加合；也可能是两个氧化步骤合并或 "
            "reported formula 多写 O，需结合反应条件判断。",
        )

    # --- unsaturation / hydrogenation -------------------------------------
    if d == {"H": -2}:
        add(
            "UNSATURATION",
            "净 −H2：不饱和度 +1 —— 常见于成环/关环、形成双键（消除/脱氢）、氧化脱氢或芳构化；"
            "若候选是饱和中间体而观测是产物，优先检查环化/消除/氧化条件。",
        )
    if d == {"H": 2}:
        add(
            "HYDROGENATION",
            "净 +H2：不饱和度 −1 —— 加氢/还原双键或羰基、开环、去芳构化；"
            "确认是否为 H2/氢化物还原条件，或 reported formula 氢计数多算。",
        )
    if d == {"H": -4}:
        add(
            "DIUNSATURATION",
            "净 −H4：不饱和度 +2 —— 二烯/二炔形成、芳构化、双环化或两次脱氢；"
            "检查是否多步氧化/消除或 reported formula 少算 H。",
        )
    if d == {"H": 4}:
        add(
            "DIHYDROGENATION",
            "净 +H4：不饱和度 −2 —— 完全加氢/去芳构化或两次还原；确认反应条件。",
        )
    if d == {"H": 1}:
        add(
            "PROTON_GAIN",
            "净 +H：单氢差异通常提示质子化/电荷状态变化（如中性式 vs 离子式），"
            "或 reported formula 氢计数多 1；核对加合物/离子式与元素价态。",
        )
    if d == {"H": -1}:
        add(
            "PROTON_LOSS",
            "净 −H：单氢差异常见于去质子化，或观测式为中性式而 calc_formula 为 [M+H]+ 等离子式"
            "（该 −H 可能只是加合物 H 的表示差异）；请核对 formula_relation、加合物与电荷，不一定是真的脱氢。",
        )

    # --- carbon / C1 units -------------------------------------------------
    if d == {"C": 1, "H": 2}:
        add(
            "METHYLENE_OR_METHYL",
            "净 +CH2：与甲基取代（–H→–CH3）、甲酯化（–COOH→–COOCH3）或亚甲基插入（同系化）一致；"
            "在 HRMS 上也可能来自 reported formula 的 C/H 计数各差 1。",
        )
    if d == {"C": 2, "H": 4}:
        add(
            "ETHYL_OR_ETHYLENE",
            "净 +C2H4：与乙基取代（–H→–CH2CH3）、乙酯化或乙烯插入/同系化一致；"
            "检查乙基化/乙基保护基引入或 reported formula 计数误差。",
        )
    if d == {"C": 1}:
        add(
            "CARBON_INSERTION",
            "净 +C：净增一个碳且无 H/O 变化较少见；可能为碳插入/一碳转移、保护基或溶剂碎片带入，"
            "或 reported formula 的 C 计数误差。若为 CO 插入应表现为 +CO；建议用 HRMS 精确质量与 MS/MS 复核。",
        )
    if d == {"C": -1}:
        add(
            "CARBON_LOSS",
            "净 −C：脱碳（脱羰/脱羧需同时见 O 变化）、碳链降解或 reported formula 漏算 C；"
            "结合 MS/MS 与反应条件判断。",
        )
    if d == {"C": 1, "H": 2, "O": 1}:
        add(
            "HYDROXYMETHYLATION",
            "净 +CH2O：与羟甲基化（–H→–CH2OH）、甲醛/多聚甲醛加合或 reported formula 带入一碳一氧片段一致；"
            "注意与 +O、+CH2 区分。",
        )
    if d == {"C": 1, "O": 2}:
        add(
            "CARBOXYLATION",
            "净 +CO2：羧化/CO2 插入（–H 或 –M→–COOH）、CO2 加合物或碳酸酯形成；"
            "反向 −CO2 通常为脱羧。",
        )
    if d == {"C": -1, "O": -2}:
        add(
            "DECARBOXYLATION",
            "净 −CO2：脱羧（–COOH→–H）或 Boc 等保护基分解释放 CO2；完整 Boc 脱除为 −C5H8O2。",
        )
    if d == {"C": 1, "O": 1}:
        add(
            "CARBONYLATION",
            "净 +CO：与甲酰化（–H→–CHO，净 +CO）、CO 插入/羰基化或羰基源引入一致；"
            "检查 CO 氛围/羰基化条件。",
        )
    if d == {"C": 1, "O": -1}:
        add(
            "DECARBONYLATION",
            "净 −CO：脱羰（如醛→烷/烯的脱羰）或 CO 脱除；检查热/金属催化脱羰条件。",
        )
    if d == {"C": 1, "H": -2, "O": 2}:
        add(
            "METHYL_TO_CARBOXYL",
            "净 +CO2 −H2：与甲基/亚甲基氧化为羧基（–CH3→–COOH，或 –CH2–→–C(=O)OH）一致；"
            "检查强氧化条件。",
        )

    # --- water -------------------------------------------------------------
    if d == {"H": 2, "O": 1}:
        add(
            "HYDRATION",
            "净 +H2O：水合（烯烃/环氧化物/羰基水合物）、水解/加成或水合加合物；"
            "也可能是 reported formula 带入结晶水/水合物。",
        )
    if d == {"H": -2, "O": -1}:
        add(
            "DEHYDRATION",
            "净 −H2O：脱水（醇→烯、缩合/成环、酯化/酰胺化生成水）、脱结晶水或水合加合物失水；"
            "检查脱水/缩合条件。",
        )

    # --- common hydrocarbon substituents -----------------------------------
    if d == {"C": 6, "H": 4}:
        add(
            "PHENYL_SUBSTITUTION",
            "净 +C6H4：与苯基取代（–H→–Ph）或苯环引入一致；检查芳基化/苯基保护基或联苯偶联。",
        )
    if d == {"C": 3, "H": 6}:
        add(
            "ISOPROPYL_SUBSTITUTION",
            "净 +C3H6：与异丙基取代（–H→–iPr）或丙烯插入/支化一致；检查烷基化条件。",
        )
    if d == {"C": 4, "H": 8}:
        add(
            "BUTYL_OR_TBUTYL",
            "净 +C4H8：与叔丁基取代（–H→–tBu）、丁基同系化或异丁烯加合一致；检查烷基化/保护基条件。",
        )

    # --- halogens ----------------------------------------------------------
    hal = {el: int(n) for el, n in d.items() if el in _HALOGENS and int(n)}
    non_hal_other = {el: int(n) for el, n in d.items()
                     if el not in _HALOGENS and el != "H" and int(n)}
    h_delta = int(d.get("H", 0))
    if hal and not non_hal_other:
        if len(hal) == 1:
            el, n = next(iter(hal.items()))
            cn = _HALOGEN_CN[el]
            if n == 1 and h_delta == -1:
                add(
                    "HALOGENATION",
                    f"净 +{el} −H：典型的 C–H→C–{el} {cn}代（自由基/亲电{cn}代或{cn}代试剂取代）；"
                    f"检查{cn}源、引发条件与{cn}代位置。",
                )
            elif n == 1 and h_delta == 1:
                add(
                    "HYDROHALOGENATION",
                    f"净 +H{el}：H{el} 加成（如烯烃/炔烃的 {cn}化氢加成、环氧化物开环{cn}代）；"
                    f"检查酸/{cn}化试剂与区域选择性。",
                )
            elif n == 1 and h_delta == 0:
                add(
                    "HALOGEN_INTRODUCTION",
                    f"净 +{el}：净引入{cn}（{cn}代/{cn}解或{cn}代试剂取代）；"
                    f"若不伴随 H 计数变化，可能是取代了其他基团或 reported formula 氢计数有误。",
                )
            elif n == -1 and h_delta == 1:
                add(
                    "HYDRODEHALOGENATION",
                    f"净 −{el} +H：还原脱{cn}/氢解（C–{el}→C–H）或{cn}被氢取代；检查氢解/还原条件。",
                )
            elif n == -1 and h_delta == -1:
                add(
                    "DEHYDROHALOGENATION",
                    f"净 −H{el}：脱{cn}化氢（消除）或{cn}代物脱{cn}化氢成烯/炔；检查碱/加热条件。",
                )
            elif n == -1 and h_delta == 0:
                add(
                    "DEHALOGENATION",
                    f"净 −{el}：脱{cn}/还原脱{cn}，或{cn}被其他基团取代；核对 reported formula 是否漏{cn}。",
                )
            elif n == 2 and h_delta == -2:
                add(
                    "DIHALOGENATION",
                    f"净 +{el}2 −H2：二{cn}代（两次 C–H→C–{el}）或{cn}素加成；检查{cn}代当量与位置。",
                )
            elif n == 2 and h_delta == 2:
                add(
                    "DIHYDROHALOGENATION",
                    f"净 +H2{el}2：两分子 H{el} 加成（二{cn}化）；检查底物不饱和度与{cn}化条件。",
                )
            elif n == -2 and h_delta == 2:
                add(
                    "DIDEHALOGENATION",
                    f"净 −{el}2 +H2：二脱{cn}/二氢解（两个 C–{el}→C–H）；检查还原/氢解条件。",
                )
            else:
                add(
                    "HALOGEN_CHANGE",
                    f"净{cn}变化（{_format_delta_formula(hal)}，H 变化 {h_delta:+d}）：提示{cn}代/{cn}素交换/脱{cn}；"
                    f"请核对{cn}计数、H 计数与反应条件。",
                )
        else:
            if sum(hal.values()) == 0 and all(v in (1, -1) for v in hal.values()) and h_delta == 0:
                losses = [el for el, v in hal.items() if v < 0]
                gains = [el for el, v in hal.items() if v > 0]
                desc = "、".join(f"{a}→{b}" for a in losses for b in gains) or delta_txt
                add(
                    "HALOGEN_EXCHANGE",
                    f"净卤素交换（{desc}；{delta_txt}）：如 Cl→Br / F→Cl 的 Finkelstein 型或卤代试剂交换；"
                    "核对卤源、当量与反应条件。",
                )
            elif all(v > 0 for v in hal.values()):
                add(
                    "MULTI_HALOGENATION",
                    f"净 +{_format_delta_formula(hal).lstrip('+')}：多卤代/卤素加成（如 Cl2、Br2、NBS/NCS）；"
                    "检查卤素总数与位置。",
                )
            elif all(v < 0 for v in hal.values()):
                add(
                    "MULTI_DEHALOGENATION",
                    f"净 −{_format_delta_formula(hal).lstrip('-')}：多脱卤/脱卤化氢或还原脱卤；"
                    "检查还原/消除条件与 reported formula 卤素计数。",
                )
            else:
                add(
                    "HALOGEN_CHANGE",
                    f"净卤素变化（{delta_txt}）：提示卤素交换/脱卤与卤代并存，请核对各卤素计数与反应条件。",
                )
    elif hal:
        add(
            "HALOGEN_WITH_OTHER",
            f"净变化含卤素（{_format_delta_formula(hal)}）并伴随其他元素变化："
            "可能为卤代/卤素交换/脱卤与其他官能团转化叠加；请逐步核对（如先脱卤化氢再氧化）。",
        )

    # --- protecting-group / abbreviation net-addition signatures -----------
    key = tuple(sorted(d.items()))
    matched = _ABBREV_ADDITION_INDEX.get(key)
    if matched:
        add("ABBREV_GROUP_ADDITION", _abbrev_hint_text(matched, d, positive=True))
    neg = {el: -n for el, n in d.items() if n}
    matched_neg = _ABBREV_ADDITION_INDEX.get(tuple(sorted(neg.items())))
    if matched_neg:
        add("ABBREV_GROUP_LOSS", _abbrev_hint_text(matched_neg, d, positive=False))

    # --- other heteroatoms / metals ---------------------------------------
    if not matched and not matched_neg:
        if "Si" in d:
            add(
                "SILICON_CHANGE",
                "含 Si 的净变化：提示硅基保护/脱保护（TMS/TBS/TES/TIPS/TBDPS）或硅试剂残留；"
                "请对照硅基净增量（TBS/TES 同为 C6H14Si）。",
            )
        if "B" in d:
            add(
                "BORON_CHANGE",
                "含 B 的净变化：可能为 Bpin/硼酸酯引入或脱除、Suzuki 偶联转化；核对硼酸酯净增量 C6H11BO2。",
            )
        if "S" in d:
            add(
                "SULFUR_CHANGE",
                "含 S 的净变化：可能为磺酰化/磺酸酯、硫醚氧化（亚砜/砜）、磺酰胺保护或含硫试剂残留；"
                "结合氧化态与保护基净增量判断。",
            )
        if "P" in d:
            add(
                "PHOSPHORUS_CHANGE",
                "含 P 的净变化：可能为磷酸酯/膦酸酯/磷叶立德或磷试剂残留；核对反应条件与 reported formula。",
            )
        metal_hit = sorted(el for el in d if el in _METALS and el not in {"B"})
        if metal_hit:
            add(
                "METAL_OR_COUNTERION",
                f"含金属/无机元素净变化（{'、'.join(metal_hit)}）：可能为成盐、反离子、金属配位/催化残留"
                "或 reported formula 带入的无机元素；核对纯化与成盐形式。",
            )

    if not hints:
        if set(d) <= {"C", "H"}:
            add(
                "HYDROCARBON_ONLY",
                f"仅 C/H 净变化（{delta_txt}，非 CH2/C2H4/H2 等常见模式）：可能为烷基链延长/支化、"
                "脱氢/加氢或 H 计数误差；结合不饱和度（H 差）与 HRMS/MS 复核。",
            )
        else:
            add(
                "UNCLASSIFIED",
                f"净元素差 {delta_txt} 未匹配常见单步转化或保护基净增量；"
                "请结合反应条件、底物/产物结构、HRMS 精确质量与 MS/MS 复核，并警惕 reported formula 的录入/OCR 错误。",
            )
    return hints, codes
