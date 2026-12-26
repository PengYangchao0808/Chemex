"""Render one Ketcher control per distinct candidate. Never assign a visual verdict here."""

from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from rdkit import Chem, rdBase
from rdkit.Chem import rdDepictor
from chemex.tools.render import _KetcherSession, DEFAULT_KETCHER_DIR
from chemex.tools.util import sha256_json, sha256_file, write_json_atomic, read_json
from functools import lru_cache
import os, tempfile


@lru_cache
def version():
    return sha256_json(
        [
            "redraw-v1",
            rdBase.rdkitVersion,
            [
                (k.relative_to(DEFAULT_KETCHER_DIR).as_posix(), sha256_file(k))
                for k in sorted(Path(DEFAULT_KETCHER_DIR).rglob("*"))
                if k.is_file()
            ],
        ]
    )


def controls(structures, dest, workers=3):
    from .sources import structure

    renderer = version()
    out = dest / "redraw"
    out.mkdir(parents=True, exist_ok=True)
    todo = []
    drawings = {}
    for sm in sorted({structure(s) for s in structures if s}):
        key = sha256_json([renderer, sm])
        path = out / (key + ".png")
        try:
            info = read_json(path.with_suffix(".json"))
            if (
                info["version"] == renderer
                and info["smiles"] == sm
                and sha256_file(path) == info["sha256"]
            ):
                drawings[sm] = info
                continue
        except (KeyError, ValueError, OSError):
            pass
        todo.append((sm, path))

    def group(jobs):
        if not jobs:
            return {}
        obj = _KetcherSession(DEFAULT_KETCHER_DIR)
        result = {}
        obj.start()
        try:
            for sm, path in jobs:
                mol = Chem.MolFromSmiles(sm)
                rdDepictor.Compute2DCoords(mol)
                png = obj.render(Chem.MolToMolBlock(mol))
                if not png.startswith(b"\x89PNG"):
                    raise ValueError("invalid Ketcher PNG")
                with tempfile.NamedTemporaryFile(delete=False, dir=out) as tmp:
                    tmp.write(png)
                os.replace(tmp.name, path)
                info = dict(
                    version=renderer,
                    smiles=sm,
                    renderer="ketcher",
                    sha256=sha256_file(path),
                    path="redraw/" + path.name,
                )
                write_json_atomic(path.with_suffix(".json"), info)
                result[sm] = info
        finally:
            obj.close()
        return result

    hits = len(drawings)
    if todo:
        with ThreadPoolExecutor(workers) as pool:
            for result in pool.map(group, [todo[i::workers] for i in range(workers)]):
                drawings.update(result)
    return drawings, dict(hits=hits, total=len(drawings))
