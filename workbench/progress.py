"""Count pending graph edges and production confirmations without opening writers."""
from contextlib import closing
import json
import sqlite3

from chemex import paths
from chemex.state.audit import connect, databases, latest, metadata, edge, fingerprint


def counts(root, prod):
    pending = reviewed = papers = 0
    for db in databases(root):
        with closing(connect(db)) as conn:
            metadata(conn, db.parent.name)
            decisions = latest(conn)
            for (raw,) in conn.execute("SELECT data_json FROM units"):
                unit = json.loads(raw)
                decision = decisions.get(edge(unit), {})
                if decision.get("verdict") and not decision.get("staging") and decision.get("unit_hash") == fingerprint(unit):
                    reviewed += 1
                else:
                    pending += 1
            papers += 1
    with closing(sqlite3.connect(prod.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        confirmed, = conn.execute(
            "SELECT COUNT(*) FROM v_reactions_v1 WHERE review_status='human_confirmed'"
        ).fetchone()
    return dict(papers=papers, pending=pending, reviewed=reviewed, human_confirmed=confirmed)


if __name__ == "__main__":
    print(json.dumps(counts(paths.p6c_state_dir(), paths.prod_db())))
