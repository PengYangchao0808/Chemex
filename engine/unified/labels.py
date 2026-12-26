"""Optional local OCR layer for compound numbers rendered as outlines."""

from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
from chemex.tools.util import sha256_json, sha256_file, write_json_atomic
from .visual import verified
from chemex.tools.corpus_index import _pdf
import re


def run_doc(args):
    d, cache, td, config = args
    key = sha256_json([config, d["sha256"]])
    out = cache / "numbers" / f"{key}.json"
    if sha256_file(d["pdf_path"]) != d["sha256"]:
        raise ValueError("changed document")
    rows = verified(out, key)
    if rows is not None:
        return 1, len(rows)
    rows = {}
    with _pdf().open(d["pdf_path"]) as pdf:
        for p in pdf:
            if p.rotation:
                continue
            txt = p.get_textpage_ocr(full=True, dpi=210, tessdata=str(td))
            words = p.get_text("words", textpage=txt)
            boxes = []
            for w in words:
                if (
                    re.fullmatch(
                        r"(?:cis-|trans-|endo-|exo-|rac-|ent-)?\(?\d{1,3}[a-zA-Z]{0,4}['′]*\)?[,:]?",
                        w[4],
                    )
                    and w[3] - w[1] < 19
                ):
                    boxes.append([w[4], *[round(v, 2) for v in w[:4]]])
            rows[str(p.number + 1)] = boxes
    write_json_atomic(out, dict(key=key, rows=rows, checksum=sha256_json([key, rows])))
    return 0, len(rows)


def ocr(papers, cache, td, workers):
    config = ["ocr-number-v1", sha256_file(td / "eng.traineddata"), _pdf().VersionBind]
    docs = [d for p in papers for d in p["docs"] if d["doc_type"] == "main"]
    docs.sort(key=lambda x: -x["page_count"])
    with ProcessPoolExecutor(workers) as pool:
        results = list(pool.map(run_doc, [(d, cache, td, config) for d in docs]))
    write_json_atomic(
        cache / "numbers.json",
        dict(config=config, pages=sum(b for a, b in results), hits=sum(a for a, b in results)),
    )
    print(len(results), sum(b for a, b in results))


if __name__ == "__main__":
    import sys
    from chemex.engine.cyclo_sources import _scope

    ocr(_scope(Path(sys.argv[1])), Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4]))
