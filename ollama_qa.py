"""Responde perguntas de formulário com o Ollama (modelo llama-job-bot).

Este módulo NÃO conhece o browser: recebe texto e devolve texto.
Teste isolado (use --debug para ver o prompt enviado e a resposta CRUA do modelo):
    python ollama_qa.py "Do you have experience with Python?" --options "Yes | No" --debug
    python ollama_qa.py "How many years of experience with SQL?" --type number --debug
"""
from __future__ import annotations

import difflib
import json
import logging
import re
import time
from pathlib import Path

from config import CONFIG, Config

log = logging.getLogger("bot.qa")

VERSION = "2026-12-02-i"   # impressa ao rodar o teste: confirma qual arquivo está em uso
UNKNOWN = "UNKNOWN"
NONE = "NONE"           # múltipla escolha: nenhuma opção se aplica -> campo fica vazio
KEEP_ALIVE = "30m"
MULTI_SEP = " || "      # separador das várias opções escolhidas em campos de checkbox

_PLACEHOLDER = re.compile(r"^(select|selecione|choose|escolha)\b", re.I)
_NUMERIC_Q = re.compile(
    r"how many years|years of|quantos anos|anos de experi|number of|quantidade"
    r"|salar|sal[aá]rio|pretens[aã]o|remunera|compensation|expected pay",
    re.I,
)
# "Onde você encontrou a vaga?": o bot se candidata pelo Indeed, então a resposta verdadeira é o Indeed.
_SOURCE_Q = re.compile(
    r"onde (voc[eê] )?(encontrou|viu|achou|soube)|como (voc[eê] )?(soube|conheceu|encontrou|chegou)"
    r"|por onde (voc[eê] )?(soube|conheceu)|how did you (hear|find|learn)|where did you (find|hear|see|learn)"
    r"|source of (this )?application|canal (de|pelo qual)", re.I)
_SOURCE_OPT = (re.compile(r"\bindeed\b", re.I),
               re.compile(r"portai?s? de (vagas|emprego)|sites? de (vagas|emprego)|plataformas? de (vagas|emprego)"
                          r"|job (board|site|portal)s?|an[uú]ncio de vaga", re.I))
# O PRÓPRIO modelo disse que não sabe
_UNSURE = re.compile(r"^\W*(unknown\b|i (do not|don'?t) know\b|n[ãa]o sei\b|i cannot answer\b)", re.I)


# --------------------------------------------------------------------- helpers puros
def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())


def _core(s: str) -> str:
    """Texto normalizado sem marcador de lista no início nem pontuação final ('- Opção A.' -> 'opção a')."""
    return _norm(s).lstrip("-•*· ").rstrip(" .;:!?")


def parse_options(raw: str | list[str] | None) -> list[str]:
    """'Yes | No' -> ['Yes', 'No'] (remove placeholders como 'Select an option')."""
    if not raw:
        return []
    parts = raw if isinstance(raw, list) else re.split(r"\||\n", raw)
    out, seen = [], set()
    for p in parts:
        p = p.strip()
        if p and not _PLACEHOLDER.match(p) and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return out


def match_option(answer: str, options: list[str]) -> str | None:
    """Devolve a opção do formulário que corresponde à resposta do modelo."""
    a = _core(answer)
    if not a:
        return None
    by_norm = {_core(o): o for o in options}
    if a in by_norm:                               # 1) exato (ignorando pontuação final)
        return by_norm[a]

    if len(a) >= 12:                               # 2) "começa com": resposta cortada ou com algo a mais
        starts = [o for n, o in by_norm.items() if n.startswith(a) or a.startswith(n) and len(n) >= 12]
        if len(starts) == 1:
            return starts[0]

    hits = []                                      # opção citada inteira na resposta (a mais cedo vence)
    for n, o in by_norm.items():
        m = re.search(rf"(?<!\w){re.escape(n)}(?!\w)", a)
        if m:
            hits.append((m.start(), -len(n), o))
    if hits:
        return min(hits)[2]

    close = difflib.get_close_matches(a, list(by_norm), n=1, cutoff=0.6)
    return by_norm[close[0]] if close else None


def _clean(raw: str) -> str:
    t = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S | re.I).strip()
    t = t.replace("**", "").replace("__", "")                   # markdown
    t = re.sub(r"^(answer|resposta)\s*[:\-]\s*", "", t, flags=re.I)
    return t.strip().strip("`*_#>\"' \n").strip()


_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "um": 1, "uma": 1, "dois": 2, "duas": 2,
          "três": 3, "tres": 3, "quatro": 4, "cinco": 5}
_LIMIT_RX = re.compile(
    r"(?:top|up to|at most|maximum(?: of)?|max\.?|select|choose|pick|escolha|selecione|até|no máximo)\s+(?:the\s+)?(?:top\s+)?"
    r"(\d+|one|two|three|four|five|um|uma|dois|duas|três|tres|quatro|cinco)\b", re.I)


def max_choices(question: str) -> int:
    """'(Please select top 3 options)' -> 3 ; sem limite no texto -> 0."""
    m = _LIMIT_RX.search(question or "")
    if not m:
        return 0
    v = m.group(1).lower()
    return int(v) if v.isdigit() else _WORDS.get(v, 0)


def parse_multi(text: str, options: list[str], limit: int = 0) -> list[str]:
    """Opções citadas na resposta do modelo, na ordem em que ele as escreveu (a 1ª é a prioridade dele)."""
    work, hits = text, []
    for o in sorted(options, key=len, reverse=True):          # "Go-Lang" antes de "Go": evita contar duas vezes
        core = o.strip().rstrip(" .;:!?")                     # o modelo costuma omitir o ponto final da opção
        m = re.search(rf"(?<!\w){re.escape(core)}(?!\w)", work, re.I)
        if m:
            hits.append((m.start(), o))
            work = work[:m.start()] + " " * (m.end() - m.start()) + work[m.end():]
    # Pedaços que sobraram (resposta cortada ou levemente diferente): casa cada um com a opção mais próxima.
    used = {o for _, o in hits}
    for m in re.finditer(r"[^;\n|]+", work):
        piece = m.group(0).strip(" -•*\t.,")
        if len(piece) < 4:
            continue
        o = match_option(piece, [x for x in options if x not in used])
        if o:
            hits.append((m.start(), o))
            used.add(o)
    chosen = [o for _, o in sorted(hits)]
    return chosen[:limit] if limit else chosen


def infer_kind(question: str, field_type: str, options: list[str]) -> str:
    if options:
        return "multi" if (field_type or "").lower() == "multi" else "choice"
    ft = (field_type or "").lower()
    if "textarea" in ft:                       # caixa de texto longa: resposta é texto
        return "text"
    if any(k in ft for k in ("num", "int", "decimal")) or _NUMERIC_Q.search(question):
        return "number"
    return "text"


def parse_number(text: str) -> str | None:
    """'R$ 8.000,00' -> '8000' | '8,000.50' -> '8000.5' | '3.5' -> '3.5' | '2,5' -> '2.5' | '5 anos' -> '5'."""
    m = re.search(r"\d[\d.,]*", text)
    if not m:
        return None
    tok = m.group(0).rstrip(".,")
    if "." in tok and "," in tok:                        # o ÚLTIMO separador é o decimal
        dec = "," if tok.rfind(",") > tok.rfind(".") else "."
        thou = "." if dec == "," else ","
        tok = tok.replace(thou, "").replace(dec, ".")
    elif "." in tok or "," in tok:
        sep = "." if "." in tok else ","
        head, _, tail = tok.rpartition(sep)
        if tok.count(sep) > 1 or len(tail) == 3:         # 8.000 / 1.234.567 -> milhar
            tok = tok.replace(sep, "")
        else:                                            # 3.5 / 2,5 -> decimal
            tok = tok.replace(sep, ".")
    n = float(tok)
    return str(int(n)) if n.is_integer() else str(n)


def source_answer(question: str, options: list[str]) -> str | None:
    """Pergunta 'onde encontrou a vaga' com opções: devolve a opção do Indeed (ou de portais de vagas)."""
    if not options or not _SOURCE_Q.search(question or ""):
        return None
    for rx in _SOURCE_OPT:
        for o in options:
            if rx.search(o):
                return o
    return None


def normalize_answer(raw: str, kind: str, options: list[str], limit: int = 0) -> str | None:
    """None = resposta inválida (tentar de novo). UNKNOWN = o modelo disse que não sabe."""
    t = _clean(raw)
    if not t:
        return None
    if _UNSURE.match(t):
        return UNKNOWN
    if kind == "multi" and re.match(r"^\W*(none|nenhuma?|n[aã]o se aplica|not applicable)\b", t, re.I):
        return NONE
    if kind == "multi":
        chosen = parse_multi(t, options, limit)
        return MULTI_SEP.join(chosen) if chosen else None
    if kind == "choice":
        return match_option(t, options)
    if kind == "number":
        return parse_number(t)
    return t[:600]


# --------------------------------------------------------------------- classe principal
class OllamaAnswerer:
    def __init__(self, cfg: Config = CONFIG):
        import ollama  # import tardio: facilita testar as funções puras acima

        self.cfg = cfg
        self.client = ollama.Client(host=cfg.ollama_host, timeout=cfg.qa_timeout)
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        self._cache_path: Path = cfg.data_dir / "answers_cache.json"
        self._log_path: Path = cfg.data_dir / "qa_log.jsonl"
        self._cache: dict[str, str] = (
            json.loads(self._cache_path.read_text("utf-8")) if self._cache_path.exists() else {}
        )
        self._raw: list[str] = []
        self.country = cfg.country()            # país da vaga ("" = desconhecido): vai em toda pergunta

    # -- API pública ---------------------------------------------------
    def warmup(self) -> None:
        """Carrega o modelo na memória e falha cedo se o Ollama/modelo não existir."""
        import ollama

        try:
            self.client.chat(
                model=self.cfg.qa_model,
                messages=[{"role": "user", "content": "ping"}],
                options=self._options(1),
                keep_alive=KEEP_ALIVE,
            )
        except ollama.ResponseError as e:
            raise SystemExit(f"Modelo '{self.cfg.qa_model}' indisponível ({e}). Rode `ollama list`.")
        except Exception as e:  # conexão recusada etc.
            raise SystemExit(f"Não consegui falar com o Ollama em {self.cfg.ollama_host}: {e}")

    def answer(self, question: str, field_type: str = "text", options: str | list[str] = "") -> str:
        """Devolve o valor a preencher no campo (ou 'UNKNOWN')."""
        question = " ".join(question.split())
        opts = parse_options(options)
        key = _norm(question) + "||" + "|".join(sorted(_norm(o) for o in opts))
        if self.country:                        # a mesma pergunta pode ter respostas diferentes por país
            key = f"[{_norm(self.country)}] " + key

        self._raw = []
        answer, source = None, ""
        if (fixed := source_answer(question, opts)) is not None:      # regra fixa (não usa o modelo)
            answer, source = fixed, "regra"
        if answer is None and key in self._cache:
            answer, source = self._cache[key], "cache"
        if answer is None:
            answer, source = self._ask_model(question, field_type, opts), "ollama"
            if answer != UNKNOWN:
                self._cache[key] = answer
                self._cache_path.write_text(json.dumps(self._cache, ensure_ascii=False, indent=1), "utf-8")

        self._log(question, field_type, opts, answer, source)
        return answer

    # -- internos ------------------------------------------------------
    def _ask_model(self, question: str, field_type: str, opts: list[str]) -> str:
        kind = infer_kind(question, field_type, opts)
        for attempt in range(2):
            prev = self._raw[-1] if self._raw else ""
            prompt = self._prompt(question, kind, opts, strict=attempt > 0, prev=prev)
            raw = self._chat(prompt, num_predict=1024 if attempt == 0 else 4096)
            self._raw.append(raw)
            ans = normalize_answer(raw, kind, opts, max_choices(question) if kind == "multi" else 0)
            log.debug("tentativa %d | tipo=%s\n--- PROMPT ---\n%s\n--- RESPOSTA CRUA ---\n%r\n--- NORMALIZADA ---\n%r",
                      attempt + 1, kind, prompt, raw, ans)
            if ans:
                return ans
        return UNKNOWN

    def _prompt(self, question: str, kind: str, opts: list[str], strict: bool, prev: str = "") -> str:
        # Começa pela pergunta pura (como você digitaria no `ollama run`) e só acrescenta o formato.
        # Tudo vai na mensagem do usuário (sem role=system) para não sobrescrever o SYSTEM/perfil
        # que já está no Modelfile do llama-job-bot.
        lines: list[str] = []
        if self.country:                        # o Modelfile usa o bloco [COUNTRY: X] (salário, visto, telefone...)
            lines.append(f"Job location country: {self.country}")
        if self.cfg.candidate_profile.strip():
            lines += ["Candidate profile:", self.cfg.candidate_profile.strip(), ""]
        lines += [question, ""]
        if kind == "choice":
            lines.append("This is a form field. Reply with EXACTLY one of these options, copied verbatim, and nothing else:")
            lines += [f"- {o}" for o in opts]
        elif kind == "multi":
            n = max_choices(question)
            lines.append("This is a form field with checkboxes: you may select several options."
                         + (f" Select AT MOST {n}." if n else ""))
            lines.append("Reply with ONLY the chosen options, copied verbatim, on a single line separated by semicolons:")
            lines += [f"- {o}" for o in opts]
            lines.append(f"Select only options that are TRUE for the candidate. If none applies, reply exactly {NONE}.")
        elif kind == "number":
            lines.append("This is a numeric form field. Reply with a single number only.")
        elif len(question.split()) <= 4 and "?" not in question:
            # rótulo curto ("Bairro", "Estado", "CEP"): pede só o valor DAQUELE campo
            lines.append(f'This is a form field labeled "{question}". Reply with only the value to type in this '
                         "specific field, nothing else.")
        else:
            lines.append("")
            #lines.append("This is a text form field. Reply with only the text to type, in at most 3 short sentences, "
            #            "in the same language as the question.")
        if self.cfg.allow_unknown:
            lines.append(f"If you cannot answer from what you know about the candidate, reply exactly {UNKNOWN}.")
        if strict:
            lines.append("Your previous reply did not follow this format. Reply again, following the format exactly.")
            if opts and _clean(prev):
                lines.append(f'Your previous reply "{_clean(prev)[:120]}" is NOT one of the options. '
                             "Choose the option from the list above that is closest to it (or most appropriate), "
                             "copied verbatim.")
        return "\n".join(lines)

    def _chat(self, prompt: str, num_predict: int = 1024) -> str:
        kwargs = dict(
            model=self.cfg.qa_model,
            messages=[{"role": "user", "content": prompt}],
            options=self._options(num_predict),
            keep_alive=KEEP_ALIVE,
        )
        try:
            # think=False: modelos de raciocínio gastam todos os tokens "pensando" e devolvem content vazio
            resp = self.client.chat(think=False, **kwargs)
        except TypeError:                           # biblioteca ollama antiga, sem o parâmetro `think`
            resp = self.client.chat(**kwargs)
        except Exception as e:                      # servidor/modelo que não aceita `think`
            if "think" not in str(e).lower():
                raise
            resp = self.client.chat(**kwargs)

        msg = resp["message"]
        thinking = getattr(msg, "thinking", None) or ""
        log.debug("done_reason=%s eval_count=%s thinking_chars=%d",
                  getattr(resp, "done_reason", None), getattr(resp, "eval_count", None), len(thinking))
        if thinking:
            log.debug("RACIOCÍNIO (início): %r", thinking[:300])
        content = msg["content"] or ""
        if not content.strip() and getattr(resp, "done_reason", None) == "length" and num_predict < 8192:
            # o modelo gastou o limite de tokens só "pensando": mesma pergunta, 4x mais espaço
            log.debug("resposta vazia por limite de tokens (%d) -> repetindo com %d", num_predict, num_predict * 4)
            return self._chat(prompt, num_predict=min(num_predict * 4, 8192))
        return content

    def _options(self, num_predict: int = 1024) -> dict:
        return {"temperature": 0.1, "num_predict": num_predict}

    def _log(self, question, field_type, opts, answer, source) -> None:
        entry = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "question": question, "field_type": field_type,
            "options": opts, "answer": answer, "source": source, "country": self.country,
        }
        if source == "ollama" and answer == UNKNOWN:
            entry["raw_replies"] = self._raw          # para diagnosticar por que virou UNKNOWN
        with self._log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Testa o llama-job-bot respondendo uma pergunta")
    ap.add_argument("question")
    ap.add_argument("--options", default="", help="opções separadas por |")
    ap.add_argument("--type", default="text")
    ap.add_argument("--debug", action="store_true", help="mostra o prompt e a resposta crua do modelo")
    ap.add_argument("--country", default=None, help="país da vaga (padrão: JOB_COUNTRY ou o da SEARCH_URL)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    if args.debug:
        log.setLevel(logging.DEBUG)

    print(f"[ollama_qa versão {VERSION}]")
    qa = OllamaAnswerer(CONFIG)
    if args.country is not None:
        qa.country = args.country.strip()
    print("país:", qa.country or "(nenhum)")
    qa.warmup()
    result = qa.answer(args.question, args.type, args.options)
    print("RESULTADO:", result)
    if result == UNKNOWN:
        print("\nRespostas cruas do modelo:", qa._raw)
        if qa._raw and all(not r.strip() for r in qa._raw):
            print("-> O modelo devolveu texto VAZIO (modelo de raciocínio sem tokens? veja `ollama show` e rode com --debug).")
        else:
            print("-> O modelo disse que NÃO SABE (ele não tem essa informação no perfil/Modelfile).\n"
                  "   Resolva informando o dado no Modelfile do seu modelo ou em EXTRA = {\"candidate_profile\": \"...\"} no meu_config.py.")
