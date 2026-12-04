"""Modelos de dados compartilhados."""
from __future__ import annotations

from pydantic import BaseModel, Field


class JobResult(BaseModel):
    """Resultado de uma vaga."""
    status: str = Field(description="applied | skipped | needs_review | failed | dry_run | login_required")
    title: str = Field(default="", description="Título da vaga como aparece no Indeed")
    company: str = Field(default="", description="Nome da empresa como aparece no Indeed")
    reason: str = Field(default="", description="Frase curta explicando o status")


class ScriptedResult(JobResult):
    """Igual ao JobResult + id da vaga no Indeed (parâmetro jk)."""
    job_id: str = ""
