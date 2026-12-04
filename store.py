"""Memória entre execuções (data/jobs.json): evita reaplicar/reabrir a mesma vaga do Indeed.

Chave: id:<jk> (id da vaga no Indeed) ou "título|empresa" normalizado."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path


class JobStore:
    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, dict] = json.loads(path.read_text("utf-8")) if path.exists() else {}

    @staticmethod
    def key(title: str, company: str, job_id: str = "") -> str:
        if job_id:
            return f"id:{job_id}"
        return re.sub(r"\s+", " ", f"{title}|{company}".strip().lower())

    def known(self, key: str) -> bool:
        """Já tratada antes? (as que falharam são retentadas)."""
        return key in self.data and self.data[key]["status"] != "failed"

    def add(self, r) -> None:
        key = self.key(r.title, r.company, getattr(r, "job_id", ""))
        self.data[key] = {
            "title": r.title, "company": r.company, "status": r.status,
            "reason": r.reason, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), "utf-8")
