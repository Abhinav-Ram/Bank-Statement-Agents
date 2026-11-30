"""One-off cleanup: apply duplicate detection to statements saved before it existed.

    uv run python scripts/dedupe_existing.py          # dry run: report only
    uv run python scripts/dedupe_existing.py --apply  # delete/mark, then re-index

Oldest statement first, with the same rules as save time:
- the same statement saved twice → keep one; a digital copy wins over a scan, otherwise the newer;
- overlapping periods → rows already stored are marked duplicate_of the original.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import connect, migrate
from app.db.repo import SAME_STATEMENT_SHARE, _delete_statements, _match_existing
from app.schemas.statement import Txn


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    with connect() as conn:
        migrate(conn)
        conn.execute("UPDATE transactions SET duplicate_of = NULL")
        stmts = conn.execute("SELECT id, file_name, source_type, account_masked FROM statements "
                             "ORDER BY created_at").fetchall()
        kept: list[str] = []
        for s in stmts:
            rows = [Txn(**{k: r[k] for k in ("description", "debit", "credit", "balance")},
                        date=r["date"].isoformat() if r["date"] else None)
                    for r in conn.execute("SELECT * FROM transactions WHERE statement_id = %s "
                                          "ORDER BY idx", (s["id"],))]
            matches, per, sizes = _match_existing(conn, rows, s["account_masked"], s["id"],
                                                  only=kept)
            n = len(rows)
            same = [k for k, m in per.items() if n and m >= SAME_STATEMENT_SHARE * n
                    and m >= SAME_STATEMENT_SHARE * sizes.get(k, 0)]
            if same:
                old = next(x for x in stmts if x["id"] == same[0])
                drop = s["id"] if (old["source_type"] == "digital"
                                   and s["source_type"] != "digital") else old["id"]
                print(f"{s['file_name']} ({s['id']}, {s['source_type']}) is the same statement as "
                      f"{old['file_name']} ({old['id']}, {old['source_type']}) → remove {drop}")
                _delete_statements(conn, [drop])
                if drop == old["id"]:
                    kept.remove(old["id"])
                    kept.append(s["id"])
                continue
            dups = [(m, i) for i, m in enumerate(matches) if m is not None]
            if dups:
                print(f"{s['file_name']} ({s['id']}): {len(dups)} rows already stored → marked")
                with conn.cursor() as cur:
                    cur.executemany("UPDATE transactions SET duplicate_of = %s "
                                    "WHERE statement_id = %s AND idx = %s",
                                    [(m, s["id"], i) for m, i in dups])
            kept.append(s["id"])
        if not args.apply:
            conn.rollback()
            print("dry run: nothing changed (use --apply)")
            return
        conn.commit()
    print("applied; re-indexing…")
    import subprocess
    subprocess.run([sys.executable, str(Path(__file__).with_name("index_existing.py"))],
                   check=True)


if __name__ == "__main__":
    main()
