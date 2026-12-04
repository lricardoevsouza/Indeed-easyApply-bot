"""Valores padrão do bot. NÃO edite este arquivo: suas configurações ficam em meu_config.py."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit

BASE_DIR = Path(__file__).resolve().parent


@dataclass
class Config:
    # ------------------------------------------------------------ ONDE BUSCAR
    # URL da busca do Indeed (com {term} já substituído). O bot NÃO altera os filtros: só troca `start=`.
    search_url: str | None = None
    max_pages: int = 5
    results_per_page: int = 10                 # o Indeed pagina por start=0,10,20...
    card_selector: str | None = None           # seletor CSS dos cards, se a detecção automática falhar
    max_form_steps: int = 15                   # etapas máximas do formulário Indeed Apply por vaga
    skip_title_words: list[str] = field(default_factory=list)   # pula a vaga se o título contiver uma delas
    skip_companies: list[str] = field(default_factory=list)     # pula a vaga se a empresa for uma delas
    require_title_words: list[str] = field(default_factory=list)  # se preenchida, o título precisa ter uma delas
    step_load_timeout: int = 30                # segundos esperando cada etapa do formulário carregar

    # ------------------------------------------------------------ limites / segurança
    max_applications: int = 25                 # por execução (applied + dry_run)
    max_consecutive_failures: int = 4          # aborta se falhar N vagas seguidas
    delay_between_jobs: tuple[int, int] = (20, 60)   # pausa aleatória (s) após cada candidatura enviada
    dry_run: bool = False                      # True = percorre tudo mas NÃO envia
    verification_timeout: int = 0              # segundos esperando você resolver a verificação (0 = sem limite)
    verification_reminder: int = 60            # repete o aviso (som + notificação) a cada N segundos
    # Se a verificação não passar em N s no navegador do bot, abre um Chrome NORMAL (sem automação),
    # com o mesmo perfil, para você resolver lá. 0 = nunca (só espera na janela do bot).
    verification_manual_after: int = 45

    # ------------------------------------------------------------ Ollama
    ollama_host: str = "http://localhost:11434"
    qa_model: str = "llama-job-bot"
    qa_timeout: int = 120
    candidate_profile: str = ""                # texto extra com seus dados; vazio se já está no Modelfile
    # País da vaga, enviado ao modelo em toda pergunta ("Job location country: X") e usado no cache.
    # Vazio = descobre pelo domínio da SEARCH_URL (br.indeed.com -> Brazil, th.indeed.com -> Thailand...).
    job_country: str = ""
    # False: o modelo sempre tenta responder. True: pede UNKNOWN quando não souber -> vaga fica needs_review.
    allow_unknown: bool = False

    # ------------------------------------------------------------ browser
    headless: bool = False                     # o 1º login precisa de janela visível
    # "cdp"   : o bot abre o SEU Google Chrome normal (sem flags de automação) e se conecta a ele pela porta
    #           de depuração. A Cloudflare do Indeed costuma aceitar esse Chrome sem verificação (recomendado).
    # "launch": o Playwright abre e controla o Chrome (mais simples, mas a Cloudflare costuma bloquear).
    browser_mode: str = "cdp"
    cdp_port: int = 9222                       # porta de depuração do Chrome no modo "cdp"
    browser_channel: str | None = "chrome"     # "chrome" = usa o Google Chrome instalado (recomendado no Indeed)
    chrome_path: str | None = None             # ou o caminho do executável (opcional)
    profile_dir: Path = BASE_DIR / "browser_profile"   # o login do Indeed fica salvo aqui
    data_dir: Path = BASE_DIR / "data"         # jobs.json, cache, logs e debug

    def country(self) -> str:
        """País da vaga: job_country se preenchido, senão o do domínio da search_url ('' = desconhecido)."""
        return self.job_country.strip() or country_from_url(self.search_url or "")

    def page_url(self, page: int = 0) -> str:
        """URL da página `page` (0 = primeira, exatamente como colada). Só o `start` muda."""
        if not self.search_url:
            raise SystemExit("Defina SEARCH_URL no meu_config.py.")
        raw = self.search_url.strip()
        if not raw.lower().startswith(("http://", "https://")):
            raise SystemExit("SEARCH_URL deve começar com https://")
        if page == 0:
            return raw
        parts = urlsplit(raw)
        query = parse_qsl(parts.query, keep_blank_values=True)
        start0 = int(dict(query).get("start", 0) or 0)
        new_start = str(start0 + page * self.results_per_page)
        if any(k == "start" for k, _ in query):
            query = [(k, new_start if k == "start" else v) for k, v in query]
        else:
            query.append(("start", new_start))
        return urlunsplit(parts._replace(query=urlencode(query)))


# Subdomínio do Indeed -> país (nome em inglês, igual ao [COUNTRY: ...] do Modelfile)
INDEED_COUNTRIES = {
    "br": "Brazil", "th": "Thailand", "hk": "Hong Kong", "jp": "Japan", "sg": "Singapore", "my": "Malaysia",
    "ph": "Philippines", "id": "Indonesia", "vn": "Vietnam", "in": "India", "au": "Australia", "nz": "New Zealand",
    "uk": "United Kingdom", "ie": "Ireland", "ca": "Canada", "www": "United States", "us": "United States",
    "pt": "Portugal", "es": "Spain", "de": "Germany", "fr": "France", "nl": "Netherlands", "it": "Italy",
    "ae": "United Arab Emirates", "mx": "Mexico", "ar": "Argentina", "cl": "Chile", "co": "Colombia",
    "kr": "South Korea", "tw": "Taiwan",
}


def country_from_url(url: str) -> str:
    """'https://th.indeed.com/jobs?...' -> 'Thailand'. '' se não for um domínio conhecido do Indeed."""
    host = urlsplit(url.strip()).hostname or ""
    if not host.endswith("indeed.com"):
        return ""
    sub = host[: -len("indeed.com")].rstrip(".").split(".")[-1] if host != "indeed.com" else "www"
    return INDEED_COUNTRIES.get(sub, "")


def _load_user_settings() -> Config:
    try:
        import meu_config as u
    except ModuleNotFoundError:
        raise SystemExit("Falta o arquivo meu_config.py na pasta do bot (veja o README).")

    term = str(getattr(u, "SEARCH_TERM", "")).strip()
    url = getattr(u, "SEARCH_URL", None)
    kwargs: dict = dict(getattr(u, "EXTRA", {}) or {})
    if url:
        kwargs["search_url"] = url.replace("{term}", quote_plus(term))
    kwargs.setdefault("skip_title_words", list(getattr(u, "SKIP_TITLE_WORDS", []) or []))
    kwargs.setdefault("skip_companies", list(getattr(u, "SKIP_COMPANIES", []) or []))
    kwargs.setdefault("require_title_words", list(getattr(u, "REQUIRE_TITLE_WORDS", []) or []))
    kwargs.setdefault("job_country", str(getattr(u, "JOB_COUNTRY", "") or ""))
    if "delay_between_jobs" in kwargs:
        kwargs["delay_between_jobs"] = tuple(kwargs["delay_between_jobs"])
    try:
        return Config(**kwargs)
    except TypeError as e:
        valid = ", ".join(sorted(Config.__dataclass_fields__))
        raise SystemExit(f"Campo inválido em EXTRA no meu_config.py: {e}\nCampos válidos: {valid}")


CONFIG = _load_user_settings()

if __name__ == "__main__":
    print("país:", CONFIG.country() or "(desconhecido)")
    print(CONFIG.page_url(0))
    print(CONFIG.page_url(1))
