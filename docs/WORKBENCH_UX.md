# Review Workbench — UX specification (v0.1.0)

Scope: the only first-generation surface a chemist touches. Optimise for **verified experiments per hour (VRPH)**, not feature count. Eight interactions only; anything else is out of scope.

## Layout (single page, one paper at a time)

```
┌ ChemData · Review ───────────────────────────────────────────────────────────┐
│ Nitrone [3+2] › p03 · Table 1   [machine: skill 0.1.0 / run B02]  8/14 ✓  ⏱ │
├──────────────┬─────────────────────────────────┬────────────────────────────┤
│ ENTRIES      │ SOURCE EVIDENCE                 │ REACTION / DATA            │
│ (paper list, │  page text or page image        │  template card (RDKit SVG) │
│  entry list, │  matched quote highlighted      │  shared conditions         │
│  status dots)│  page navigation, zoom          │  entry table + yield       │
│              │  "no anchor recorded" state     │  flags, diff vs machine    │
├──────────────┴─────────────────────────────────┴────────────────────────────┤
│ [A] confirm+next  [E] edit  [R] reject  [D] defer  [N] next  [S] add  [?]   │
└─────────────────────────────────────────────────────────────────────────────┘
```

## Required behaviours

1. **Reaction structure**: RDKit-rendered SVG from the template `reactionSmiles`, atom-map numbers visible, unmapped atoms visually flagged. Shared scaffold shown once above the entries.
2. **Source evidence**: page text (pypdf) or a crop image when available; the quote for the focused field is highlighted and scrolled into view. When a paper has no local PDF, show an explicit *"Source not attached — attach PDF in project settings"* state; never render fake evidence.
3. **Field-level evidence**: focusing a field (yield, temperature, time, solvent, product SMILES) opens its `EvidenceAnchor`; fields without an anchor show a *"no evidence recorded"* flag and require the reviewer to confirm or reject with `errorCategory: evidence_misalignment`.
4. **Template aggregation**: experiments sharing a template are grouped; editing the template warns that N entries re-enter review (`template revision bump`), matching the upstream-template rule.
5. **Horizontal comparison**: entry table columns = entry, key conditions, yield (raw + parsed), status. Sort by entry; the same conditions collapse into a group header when identical across ≥3 entries.
6. **Structure correction**: paste SMILES or Molfile into an inline editor; live validation through the Host chemistry tool (`canonicalize`), show canonical SMILES + formula + stereo summary before accepting. Ketcher/ChemDraw is optional; pasting is the supported path.
7. **Speed**: `A` confirms and advances, `E` opens the focused field editor, `R` rejects with a category picker, `D` defers, `N` advances without changing data, `S` adds a missed experiment, `?` shows the shortcut sheet. Every action is a single keystroke when the focus is not inside a text input. Sub-100 ms local response; network/host writes are async.
8. **Review feedback**: each action appends a `ReviewEvent` (`before`/`after`, `elapsedMs`, `errorCategory` where applicable) via the Host; autosave indicator; queued retry if the Host is briefly unavailable. Machine output is immutable — edits create a new review revision and keep the machine baseline retrievable.

## Truthfulness rules shown in UI

- Machine-generated fields carry a `machine` badge; only human actions produce `human_confirmed`.
- Rejected/deferred entries remain visible and counted; nothing disappears from coverage.
- Show `coverage` gaps (pages skipped, entries missing) at the top, never as a silent omission.
- Show provenance (model id, skill version, tool versions, generated tool refs) in an info popover.

## Performance targets used for acceptance

- Confirm a correct machine row with one keypress (A) — zero modal.
- Any single field correction ≤ 15 s of human time.
- A 14-entry table reviews in ≤ 6 minutes for an experienced chemist.
- VRPH is displayed live and exported with the run summary.

## Out of scope for v0.1.0

Statistics dashboard, chemical drawing tool, multi-user collaboration, RPH mechanism editing, mobile layout.
