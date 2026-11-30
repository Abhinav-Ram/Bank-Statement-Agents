"""Phase 4b: the one LLM-inclusive evaluation run (Groq), ground-truth parts only.

    uv run python -m evals.suite_4b --smoke    # a few calls: checks every part end to end
    uv run python -m evals.suite_4b            # full run (~90 calls, ~20 min) — run in background

Parts (each a separate process with its own hard request cap; every response is cached in
data/cache/llm, so a rerun re-scores for free and an interrupted run resumes where it stopped):
  1 extraction   LLM metadata (+ row repair) vs JSON truth: AgamiAI digital 5+5, scanned 3+3,
                 synthetic 3
  2 categories   rules + LLM for leftovers, and LLM only (rules off), vs generator labels
  3 qa           LLM router + LLM answer on the golden set (+ held-out), vs computed answers
Not here (seen in normal use: every upload/chat streams timings, tokens, llm/template source):
API end-to-end latency, summary/explanation number-check rates, forced SQL/RAG-only modes.
Output: data/evals/<ts>_suite4b.json + eval_runs rows; logs in data/evals/logs/.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime

from app.config import get_settings

FULL = [
    ("extraction_digital", ["evals.extraction", "--mode", "pipeline", "--datasets",
                            "agami_digital_t1,agami_digital_t2", "--limit", "5"], 20, "pipeline"),
    ("extraction_scanned", ["evals.extraction", "--mode", "pipeline", "--datasets",
                            "agami_scanned_t1,agami_scanned_t2", "--limit", "3"], 20, "pipeline"),
    ("extraction_synthetic", ["evals.extraction", "--mode", "pipeline", "--datasets",
                              "synthetic", "--limit", "3"], 8, "pipeline"),
    ("categories_rules_llm", ["evals.phase2", "--llm", "--statements", "6"], 8, "phase2_llm."),
    ("categories_llm_only", ["evals.phase2", "--llm-only", "--statements", "6"], 15,
     "phase2_llm_only"),
    ("qa_llm", ["evals.qa", "--llm"], 110, "qa_llm"),
]
SMOKE = [
    ("extraction_digital", ["evals.extraction", "--mode", "pipeline", "--datasets",
                            "agami_digital_t1", "--limit", "1"], 3, "pipeline"),
    ("categories_llm_only", ["evals.phase2", "--llm-only", "--statements", "1"], 4,
     "phase2_llm_only"),
    ("qa_llm", ["evals.qa", "--llm", "--only", "q01,q13"], 6, "qa_llm"),
]


def latest(prefix_kind: str, since: float) -> dict | None:
    d = get_settings().data_dir / "evals"
    files = [f for f in d.glob("*.json") if f.stat().st_mtime >= since
             and prefix_kind.rstrip(".") in f.stem
             and (not prefix_kind.endswith(".") or f.stem.endswith(prefix_kind[:-1]))]
    return json.loads(max(files, key=lambda f: f.stat().st_mtime).read_text()) if files else None


def brief(name: str, r: dict | None) -> dict:
    if r is None:
        return {"error": "no result file (see log)"}
    if name.startswith("extraction"):
        out = {"aggregate": r["aggregate"]}
    elif name.startswith("categories"):
        out = {k: r[k] for k in ("category_accuracy", "transactions", "category_sources",
                                 "top_confusions")}
    else:
        out = {"summary": r["summary"]}
    calls = r.get("llm_network_calls")
    out["llm_calls"] = calls.get("network") if isinstance(calls, dict) else calls
    out["rate_limits"] = (calls or {}).get("rate_limits") if isinstance(calls, dict) \
        else r.get("rate_limits")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--parts", default=None, help="comma-separated part names to run")
    args = ap.parse_args()
    s = get_settings()
    plan = SMOKE if args.smoke else FULL
    if args.parts:
        plan = [p for p in plan if p[0] in args.parts.split(",")]
    logs = s.data_dir / "evals" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    results, t_all = {}, time.time()
    for name, cmd, cap, kind in plan:
        t0 = time.time()
        log = logs / f"{stamp}_{name}.log"
        print(f"▶ {name}: cap {cap} calls … log {log.name}", flush=True)
        env = {**os.environ, "LLM_MAX_REQUESTS": str(cap), "LLM_DISABLED": "false"}
        with open(log, "w") as fh:
            rc = subprocess.run([sys.executable, "-m", *cmd], check=False, env=env, stdout=fh,
                                stderr=subprocess.STDOUT).returncode
        res = brief(name, latest(kind, t0))
        res |= {"exit_code": rc, "minutes": round((time.time() - t0) / 60, 1)}
        results[name] = res
        print(f"  done in {res['minutes']} min, exit {rc}, calls {res.get('llm_calls')}",
              flush=True)
    out = {"smoke": args.smoke, "model": s.chat_model, "minutes": round((time.time() - t_all) / 60,
                                                                        1), "parts": results}
    path = s.data_dir / "evals" / f"{stamp}_suite4b{'_smoke' if args.smoke else ''}.json"
    path.write_text(json.dumps(out, indent=1, default=str))
    if not args.smoke:
        from psycopg.types.json import Jsonb

        from app.db import connect
        with connect() as conn:
            for name, r in results.items():
                conn.execute("INSERT INTO eval_runs (model, ocr_engine, dataset_tier, metrics) "
                             "VALUES (%s, %s, %s, %s)",
                             (s.chat_model, s.ocr_engine, name, Jsonb(json.loads(
                                 json.dumps(r, default=str)))))
            conn.commit()
    print(f"→ data/evals/{path.name}")


if __name__ == "__main__":
    main()
