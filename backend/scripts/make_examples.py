"""Generate the bundled example statements for the UI (synthetic only) → data/demo/.

    uv run --group synth python scripts/make_examples.py

Each example: <name>.pdf + <name>.json (title, description, expect, order). Deterministic.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_review_cases import replace_cell, swap_digits

from app.config import get_settings
from app.parsing.digital import parse_pdf
from app.synthetic.generator import generate_statement
from app.synthetic.render import BANKS, render, simulate_scan


def main() -> None:
    out = get_settings().data_dir / "demo"
    out.mkdir(parents=True, exist_ok=True)

    def save(name: str, pdf: bytes, order: int, title: str, description: str, expect: str):
        (out / f"{name}.pdf").write_bytes(pdf)
        (out / f"{name}.json").write_text(json.dumps(
            {"order": order, "title": title, "description": description, "expect": expect},
            indent=1))
        print(f"{name}: {len(pdf) // 1024} KB")

    clean = generate_statement("demo_salary", "coral", BANKS["coral"], 5151, months=3)
    save("salary_account_3_months", render(clean), 1, "Salary account · 3 months",
         "A personal savings account, Jan–Mar 2025: salary, rent, groceries, subscriptions, "
         "and a few planted anomalies.",
         "Adds up cleanly → saved, categorised, anomalies flagged, summary written.")

    typo_src = generate_statement("demo_typo", "summit", BANKS["summit"], 6262, months=1)
    tmp = out / "_typo_src.pdf"
    tmp.write_bytes(render(typo_src))
    rows = parse_pdf(tmp).rows
    i = next(k for k in range(8, len(rows)) if rows[k].debit and rows[k].page == 1)
    old = rows[i].raw["debit"]
    typo = out / "statement_with_a_typo.pdf"
    replace_cell(tmp, typo, rows[i].page, rows[i].bbox, old, swap_digits(old))
    tmp.unlink()
    save("statement_with_a_typo", typo.read_bytes(), 2, "Statement with a typo · needs review",
         f"One debit on row {i + 1} is printed with two digits swapped, so the running balance "
         "breaks.",
         f"Pauses for review: the card for row {i + 1} suggests the true amount ₹{old}.")

    scan_src = generate_statement("demo_scan", "northwind", BANKS["northwind"], 7373, months=2)
    save("scanned_statement", simulate_scan(render(scan_src), 7373, quality="medium"), 3,
         "Scanned statement · 2 months",
         "An image-only scan (no text layer), slightly skewed and noisy.",
         "Read with Apple Vision OCR (about a minute); rows that don't add up are re-read.")

    od = generate_statement("demo_quick", "coral", BANKS["coral"], 9, months=1)
    save("one_month_quick", render(od), 4, "Short month · 1 month",
         "A one-month statement ending with a printed carried-forward (C/F) balance.",
         "The closing balance is read from the C/F row; a quick end-to-end run.")


if __name__ == "__main__":
    main()
