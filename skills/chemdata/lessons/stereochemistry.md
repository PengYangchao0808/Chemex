# Lesson: stereochemistry

Observed failure classes from the nitrone-3plus2 corpus and the package demo. Each entry states what
went wrong, how to detect it, the deterministic fix, and the check that catches a regression. Read the
matching reference (`references/visual-extraction.md`, `references/rgroup-reconstruction.md`,
`references/nitrone-3plus2.md`) before applying a fix.

## 1. Stereo silently dropped when only a dr value is reported

**Observed.** Entries 25–28 of the corpus carry a value in the `dr` column while the product SMILES is
flat. An extractor that trusts the SMILES alone produces a product with no stereochemistry at all,
and the `dr` fact then has nowhere to live.

**Detection.** For every entry with a reported ratio, count stereo descriptors in the product SMILES.
A ratio with zero descriptors is a red flag unless the drawing also lacks wedges.

**Deterministic fix.** Keep the ratio verbatim in `conditions.other.dr` with a flag. Leave the SMILES
without stereo when the drawing is flat. Never encode a single stereoisomer to "represent" the ratio.

**Regression check.** For each entry, assert that (a) the ratio string appears in the package exactly
as reported, and (b) the number of `@`/`/`/`\` descriptors in the product equals the number of stereo
features actually drawn. A ratio must never increase that count.

## 2. Stereo flipped by an OCSR or expansion step

**Observed.** A hashed wedge becomes a solid wedge after recognition, or an expanded template places
a substituent on the wrong face of a ring, producing the enantiomer of the drawn product.

**Detection.** Render the accepted structure with `render.py molecule` and compare it to the crop,
bond by bond at every marked centre. Compare CIP labels when the structure is unambiguous.

**Deterministic fix.** Reject the recognition result, re-crop with margin, and re-run the provider.
For an expansion, keep the template's stereo and treat any new centre as unspecified. Do not "repair"
a centre by hand.

**Regression check.** A rendered SVG whose wedge direction disagrees with the source crop fails the
entry; the package keeps the drawing and flags `STEREO_UNRESOLVED` until it is resolved.

## 3. Absolute configuration invented from a relative drawing

**Observed.** A product drawn with relative ring-junction stereo (cis/trans) is stored with absolute
`@`/`@@` descriptors chosen by the extractor, as if the paper had determined the configuration.

**Detection.** Ask where each descriptor came from: source drawing, source text, or nothing. If the
paper reports only `dr` or "cis/trans", no absolute configuration was determined.

**Deterministic fix.** Store relative stereo only as far as the drawing fixes it, and add
`STEREO_ABSOLUTE_UNDETERMINED`. Prefer an undefined centre over a chosen enantiomer.

**Regression check.** No product may carry more defined centres than the drawing shows plus the text
states. A reviewer can reject the entry if a single enantiomer is implied without evidence.

## 4. E/Z nitrone geometry lost on transcription

**Observed.** A nitrone drawn with a defined C=N geometry is copied into SMILES without the `/` or
`\` descriptors, so the template no longer distinguishes the two starting materials.

**Detection.** The nitrone SMILES has a C=N bond but no directional descriptor, while the drawing or
the name distinguishes the isomer.

**Deterministic fix.** Re-read the drawing, encode the geometry, and validate with
`chemistry.py canonicalize`. If the drawing is ambiguous, do not add a descriptor; flag instead.

**Regression check.** For each nitrone drawn with a defined geometry, the starting-material SMILES
must carry a directional descriptor; a flat nitrone in a paper that distinguishes E/Z fails review.

## 5. Shared-scaffold substituent placed at the wrong dummy

**Observed.** A series lists substituent values in one order while the scaffold's dummies are labelled
in another (`R1`/`R2`). Expanding by column order puts the first value on the wrong position, and the
result is a valid molecule of the wrong compound.

**Detection.** `rgroup.py reverse-rgroup` with the template against the product reports which R labels
the product implies. A mismatch between the implied labels and the intended ones exposes the swap.

**Deterministic fix.** Map each printed value to its printed R label before expanding. Never map by
column position. Re-expand and re-render.

**Regression check.** Expanding the value map in a permuted order must not change any concrete
structure. If it does, the mapping was positional and must be rebuilt from labels.
