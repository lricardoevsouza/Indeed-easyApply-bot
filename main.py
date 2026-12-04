"""Bot de candidaturas no Indeed (Indeed Apply / "Candidatar-se com o Indeed").

    python main.py              # roda com a URL de meu_config.py
    python main.py --dry-run    # percorre as vagas e preenche as perguntas, mas NÃO envia
    python main.py --max 3      # para após 3 candidaturas (vale também no --dry-run)
    python main.py --headless   # sem janela (só depois de já ter feito login)
"""
from __future__ import annotations

import argparse
import asyncio
import logging
from collections import Counter
from dataclasses import replace

from browser_host import BrowserHost
from config import CONFIG, Config
from form_filler import FormFiller
from ollama_qa import OllamaAnswerer
from scripted import ScriptedRunner
from store import JobStore
from version import VERSION

log = logging.getLogger("bot")


async def run(cfg: Config) -> None:
    log.info("Indeed Bot versão %s | dry-run: %s | máx.: %d", VERSION, cfg.dry_run, cfg.max_applications)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)

    # 1) Ollama (só responde perguntas) — falha cedo se o modelo não existir
    answerer = OllamaAnswerer(cfg)
    answerer.warmup()
    log.info("País da vaga enviado ao modelo: %s", answerer.country or "(nenhum — defina JOB_COUNTRY no meu_config.py)")

    # 2) Browser com o login salvo; só pede login se não houver
    store = JobStore(cfg.data_dir / "jobs.json")
    stats: Counter = Counter()
    host = BrowserHost(cfg)
    await host.start()
    try:
        await host.ensure_login()
        filler = FormFiller(answerer, cfg)
        await ScriptedRunner(cfg, host, filler, store, stats).run()
    finally:
        await host.close()
        log.info("Resumo: %s", dict(stats) or "nenhuma vaga processada")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="não envia candidaturas")
    ap.add_argument("--max", type=int, help="máximo de candidaturas nesta execução")
    ap.add_argument("--headless", action="store_true", help="browser sem janela (só após já ter logado)")
    args = ap.parse_args()

    cfg = CONFIG
    if args.dry_run:
        cfg = replace(cfg, dry_run=True)
    if args.max:
        cfg = replace(cfg, max_applications=args.max)
    if args.headless:
        cfg = replace(cfg, headless=True)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    try:
        asyncio.run(run(cfg))
    except KeyboardInterrupt:
        log.info("Interrompido pelo usuário.")


if __name__ == "__main__":
    main()
