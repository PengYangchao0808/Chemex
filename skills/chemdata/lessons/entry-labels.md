# Lesson: entry labels — the cheapest way to lose a correct extraction

Source: the first real live runs on the ChEMU dev tier (`benchmark/runs/B00-chemu-dev*`, 2026-12-03).
After the contract-projection revision made every package valid, the remaining largest error class was
**label alignment**: 5 of 8 documents lost one or more experiments because the predicted `entryLabel`
did not equal the reference label, even where the conditions and yields were right. Matching reference:
`references/reaction-association.md`.

## 1. `Example 194` is not the label; `194` is
**Failure.** The paragraph starts `Example 194` and the model wrote `entryLabel: "Example 194"`, while
the human annotation marks the label token `194`. The field scorer keys a record by
`<paperId>:<entryLabel>`, so a correct extraction under `"Example 194"` scores as a missing experiment.
**Detect.** `entryLabel` contains a leading word (`Example`, `Compound`, `Step`, `Entry`, `Table`) or a
trailing unit.
**Fix.** `entryLabel` is the bare identifier exactly as a reader would cite it: `194`, `51-5`, `16D`,
`3`. Put the phrase in `evidence[].quote`, not in the label.
**Check.** The predicted and reference label strings are equal after `.strip()`.

## 2. Multi-step paragraphs carry more than one label
**Failure.** A paragraph with two `Step 1` / `Step 2` headings was emitted as one experiment labelled
`Step 3` (the last heading seen), collapsing two stages; the reference keeps one experiment per
document-level example label and records the extra headings as step markers.
**Detect.** The text contains more than one label-like heading but the package has a single experiment
whose `entryLabel` is a heading phrase.
**Fix.** Anchoring the extraction on the *document-level* example label (the `Example N` heading) is the
documented convention for this corpus; step headings belong in `experiments[].section` or in the
evidence quote. When the document has no example label at all, use the source id as the label and say
so in `coverage[].note`.
**Check.** One experiment per document-level example label; every step heading appears in a quote.

## 3. A missing label is not a missing experiment — do not "fix" it by inventing one
**Failure.** To satisfy an expected count, a run emitted an extra empty experiment whose label matched
a guess. That is worse than the omission: it silently changes the denominator.
**Detect.** An experiment with no conditions, no outcomes and no evidence.
**Fix.** Emit only what the text supports. An honest omission is a wrong recall number, which the
benchmark reports; a fabricated entry corrupts the reference comparison.
**Check.** Every experiment has at least one evidence ref whose quote exists in the source.

## What this lesson says about attribution
Label alignment is a **Skill** failure, not a model-capability failure: the information was in the text
and was extracted. It is cheap to fix (a normalisation rule), and it is fixed once for every arm. Fix it
before reading any recall number as a capability signal.
