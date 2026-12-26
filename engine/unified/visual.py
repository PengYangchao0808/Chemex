"""Content-addressed optical structure recognition. Results are hypotheses, never signoffs."""

from __future__ import annotations
from pathlib import Path
from time import perf_counter
import re
import math
from chemex.tools.util import sha256_json, sha256_file, read_json, write_json_atomic
from chemex.tools.corpus_index import _pdf


def verified(path, key):
    try:
        data = read_json(path)
        if data["key"] == key and data["checksum"] == sha256_json([key, data["rows"]]):
            return data["rows"]
    except (OSError, TypeError, ValueError, KeyError):
        pass
    return None


def render(page, scale, clip=None):
    from PIL import Image

    pdf = _pdf()
    pix = page.get_pixmap(matrix=pdf.Matrix(scale, scale), clip=clip, alpha=False, colorspace=pdf.csRGB)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def anchors(page):
    # Coordinates in rotated PDF points, the same frame as the rendered page.
    out = []
    pdf = _pdf()
    for w in page.get_text("words"):
        if re.fullmatch(
            r"(?:\(?[+−±-]\)?-?|cis-|trans-|exo-|endo-|ent-|rac-)?\(?\d{1,3}[a-zA-Z]{0,4}['′]*\)?[:,]?",
            w[4],
        ):
            box = pdf.Rect(w[:4]) * page.rotation_matrix
            out.append([w[4], *[round(z, 2) for z in box]])
    return out


def nearby(box, labels):
    l, t, r, b = box
    found = []
    for tag, x, y, w, h in labels:
        # Require an isolated label underneath the drawing. Return competition for review.
        if y >= b - 5 and y <= b + 19 and x < r + 4 and w > l - 4:
            dist = math.hypot((x + w - l - r) / 2, y - b)
            if dist < max(18, 0.45 * (r - l)):
                found.append([round(dist, 2), tag, [x, y, w, h]])
    return sorted(found)[:4]


def infer(doc, detector, recognizer, batch=8):
    from molparser.utils import postprocess_caption
    from PIL import ImageOps

    pdf = _pdf()
    if len(doc) == 0:
        raise ValueError("empty PDF")
    records = []
    pending = []

    def flush():
        if not pending:
            return
        predicted = recognizer.recognize([crop for crop, row in pending])
        for (_, row), raw in zip(pending, predicted, strict=True):
            row["raw"] = raw
            try:
                pred = postprocess_caption(raw)
                if (
                    not pred["markush"]
                    and not pred["sru"]
                    and not any(v in pred["smi"] for v in ("*", "<", ">", "?"))
                ):
                    row["candidate"] = pred["smi"]
            except (
                RuntimeError,
                IndexError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                AssertionError,
            ):
                row["decode_error"] = True
        pending.clear()

    for start in range(0, len(doc), batch):
        pages = [doc[i] for i in range(start, min(start + batch, len(doc)))]
        inputs = [render(p, 1160 / max(p.rect.width, p.rect.height)) for p in pages]
        for page, img, dets in zip(pages, inputs, detector.detect(inputs), strict=True):
            labels = anchors(page) if dets else []
            for det in sorted(dets, key=lambda d: (d.bbox[1], d.bbox[0])):
                box = [
                    round(v * s, 2)
                    for v, s in zip(
                        det.bbox, [page.rect.width / img.width, page.rect.height / img.height] * 2
                    )
                ]
                area = pdf.Rect(box)
                if min(area.width, area.height) < 6:
                    continue
                clip = (area + (-1.6, -1.6, 1.6, 1.6)) & page.rect
                crop = render(page, min(4.0, 900 / max(clip.width, clip.height)), clip)
                row = dict(
                    page=page.number + 1,
                    bbox=box,
                    confidence=round(det.confidence, 4),
                    nearby=nearby(box, labels),
                )
                pending.append((ImageOps.expand(crop, border=6, fill="white"), row))
                records.append(row)
                if len(pending) >= 48:
                    flush()
    flush()
    return records


def scan(papers, dest, models, device="cuda"):
    start = perf_counter()
    det = next(models.rglob("moldet_v2_yolo11n_640_general.pt"))
    recog = next((models / "models--UniParser--MolParser-Mobile-V2").rglob("model.safetensors"))
    import importlib.metadata as metadata
    import molparser

    config = dict(
        schema="chemex-optical-v1",
        device=device,
        detector=sha256_file(det),
        model={
            p.name: sha256_file(p)
            for p in recog.parent.iterdir()
            if p.suffix in {".safetensors", ".txt", ".json", ".py"}
        },
        pdf=_pdf().VersionBind,
        versions={m: metadata.version(m) for m in ("torch", "transformers", "timm", "ultralytics")},
        molparser=molparser.__version__,
    )
    engine = None
    stats = dict(hits=0, docs=0, pages=0, boxes=0)
    docs = sorted([d for p in papers for d in p["docs"]], key=lambda d: (d["doc_type"], d["page_count"]))
    for d in docs:
        key = sha256_json([config, d["sha256"]])
        path = dest / "vision" / (key + ".json")
        if sha256_file(d["pdf_path"]) != d["sha256"]:
            raise ValueError("PDF changed")
        rows = verified(path, key)
        if rows is None:
            if engine is None:
                from molparser.models.runtime import MolDetDetector, MolParserRecognizer

                engine = (
                    MolDetDetector(det, device=device, imgsz=1024, conf=0.49),
                    MolParserRecognizer(str(recog.parent), device=device, max_length=384),
                )
            with _pdf().open(d["pdf_path"]) as doc:
                if len(doc) != d["page_count"]:
                    raise ValueError("page count")
                rows = infer(doc, *engine)
            if sha256_file(d["pdf_path"]) != d["sha256"]:
                raise ValueError("PDF changed")
            write_json_atomic(path, dict(key=key, rows=rows, checksum=sha256_json([key, rows])))
        else:
            stats["hits"] += 1
        stats["docs"] += 1
        stats["boxes"] += len(rows)
        stats["pages"] += d["page_count"]
        print(stats["docs"], d["doc_id"], len(rows), round(perf_counter() - start, 2), flush=True)
    stats["seconds"] = round(perf_counter() - start, 3)
    write_json_atomic(
        dest / "optical.json",
        dict(config=config, stats=stats, digests=sorted(d["sha256"] for d in docs)),
    )
    return stats


def load_visual(paper, dest, settings):
    for d in paper["docs"]:
        if d["sha256"] not in settings["digests"]:
            raise ValueError("Optical source missing")
        key = sha256_json([settings["config"], d["sha256"]])
        rows = verified(dest / "vision" / (key + ".json"), key)
        if rows is None:
            raise ValueError("Optical cache missing or corrupt")
        for idx, row in enumerate(rows):
            yield dict(row, doc_id=d["doc_id"], visual_id=d["doc_id"] + "#" + str(idx))


if __name__ == "__main__":
    import sys
    from chemex.engine.cyclo_sources import _scope
    from chemex import paths

    print(
        scan(_scope(Path(sys.argv[1])), Path(sys.argv[2]), paths.ROOT / "data/compute/cache/molparser")
    )
