"""Bundled example statements (synthetic), so anyone can try the app without their own PDF.

Generated once by scripts/make_examples.py into data/demo/<name>.pdf + <name>.json (title,
description, expect). POST /examples/{name} uploads one exactly like a user's file.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.api.statements import start_upload
from app.config import get_settings

router = APIRouter()


class ExampleRun(BaseModel):
    use_cloud_llm: bool | None = None


def _dir():
    return get_settings().data_dir / "demo"


@router.get("/examples")
def list_examples() -> list[dict]:
    out = []
    for meta in sorted(_dir().glob("*.json")):
        pdf = meta.with_suffix(".pdf")
        if pdf.exists():
            out.append({"name": meta.stem, **json.loads(meta.read_text())})
    return sorted(out, key=lambda e: e.get("order", 99))


@router.post("/examples/{name}", status_code=202)
def run_example(name: str, request: Request, body: ExampleRun | None = None) -> dict:
    pdf = _dir() / f"{name}.pdf"
    if not name.replace("_", "").isalnum() or not pdf.exists():
        raise HTTPException(404, f"no example named {name!r} (run scripts/make_examples.py)")
    return start_upload(request, pdf.read_bytes(), f"example_{name}.pdf",
                        body.use_cloud_llm if body else None)
