"""(Re)build the retrieval index for statements already in the database.

    uv run python scripts/index_existing.py            # every statement
    uv run python scripts/index_existing.py st_abc...  # just these
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import connect, migrate
from app.retrieval.chunks import index_statement
from app.retrieval.embed import get_embedder


def main() -> None:
    emb = get_embedder()
    with connect() as conn:
        migrate(conn)
        ids = sys.argv[1:] or [r["id"] for r in conn.execute(
            "SELECT id FROM statements ORDER BY created_at")]
        for sid in ids:
            t0 = time.perf_counter()
            counts = index_statement(conn, sid, emb)
            print(f"{sid}: {counts} ({time.perf_counter() - t0:.1f}s)")


if __name__ == "__main__":
    main()
