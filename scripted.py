"""Navegação por CÓDIGO: o Playwright clica; o Ollama só responde perguntas.

Para cada vaga da lista do Indeed:
    clica no card -> painel lateral -> "Candidatar-se com o Indeed" -> nova aba smartapply.indeed.com ->
    em cada etapa: FormFiller preenche os campos vazios -> Continuar ... -> Enviar candidatura ->
    confirma o envio -> fecha a aba -> volta para a lista.
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time
import unicodedata

from form_filler import DEEP_JS, FormFiller
from models import ScriptedResult
from store import JobStore

log = logging.getLogger("bot.scripted")


def _fold(s: str) -> str:
    """minúsculas, sem acentos e com espaços normalizados ('Júnior  ' -> 'junior')."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def _has_word(folded_title: str, word: str) -> bool:
    """A palavra/expressão aparece inteira no título (já normalizado por _fold)?"""
    fw = _fold(word)
    return bool(fw) and re.search(rf"(?<!\w){re.escape(fw)}(?!\w)", folded_title) is not None


def skip_reason(title: str, company: str, title_words: list[str], companies: list[str],
                require_words: list[str] | None = None) -> str:
    """Motivo para pular a vaga pelos filtros do meu_config.py ('' = não pula)."""
    t = _fold(title)
    for w in title_words:
        if _has_word(t, w):
            return f"título contém '{w}'"
    required = [w for w in (require_words or []) if _fold(w)]
    if required and not any(_has_word(t, w) for w in required):
        return "título não contém nenhuma palavra de REQUIRE_TITLE_WORDS"
    c = _fold(company)
    for name in companies:
        if c and c == _fold(name):
            return f"empresa '{name}' está em SKIP_COMPANIES"
    return ""


class BrowserRestarted(Exception):
    """O navegador foi reiniciado (verificação humana resolvida num Chrome normal)."""


class DryRunChallenge(Exception):
    """Dry-run: verificação humana DENTRO do formulário. Resolver pode concluir o envio, então o bot para."""

SENT_RX = re.compile(
    r"sua candidatura foi enviada|candidatura enviada|your application has been submitted"
    r"|application submitted|you(?:'ve| have) applied|voc[eê] se candidatou", re.I)
POST_APPLY_RX = re.compile(r"post-apply|postapply|/applied\b", re.I)
EXTERNAL_RX = re.compile(
    r"continue (no|para o) site d[oa] (empregador|empresa)|continue to the employer'?s? (web)?site"
    r"|continue applying on|continuar no site|apply on (the )?company'?s? site", re.I)
NOT_LOGGED_RX = re.compile(r"secure\.indeed\.com/(auth|account/login)|/account/login")
# Tela "It looks like you don't meet these employer requirements" (com "Apply anyway"): pula a vaga.
# Só o TÍTULO da tela identifica: "apply anyway" sozinho aparece em textos comuns de vagas.
REQUIREMENTS_RX = re.compile(
    r"(don[’'`]?t|do not) meet (these|the) employer(?:[’'`]s)? requirements"
    r"|n[aã]o (atende|cumpre|preenche) (a |à )?(esses|estes|os|aos) requisitos", re.I)
# Itens da tela, ex.: "Work authorization: Yes (Required)". O rótulo começa depois de ".", "!", "?" ou ")".
REQUIREMENT_ITEM_RX = re.compile(r"([^.!?:()]{2,60}:\s*[^.!?:()]{1,60}?\s*\((?:required|obrigat[oó]ri[oa])\))", re.I)


def unmet_requirements(text: str) -> str | None:
    """Texto da etapa -> None se não for a tela de requisitos; senão os requisitos listados ('' se nenhum)."""
    head = REQUIREMENTS_RX.search(text or "")
    if not head:
        return None
    items = []
    for m in REQUIREMENT_ITEM_RX.finditer(text, head.end()):
        item = m.group(1).strip()
        if item and item not in items:
            items.append(item)
    return "; ".join(items)

# Botão do Indeed Apply (texto visível, ANCORADO no início) e botão externo
APPLY_RX = (r"^\s*(candidatar-se com o indeed|apply with indeed|candidatar-se|candidatura simplificada|apply now"
            r"|easily apply|continuar (a |sua )?candidatura|continue (your )?application|retomar candidatura)")
EXTERNAL_BTN_RX = r"site da empresa|company site|company's site|site do empregador|employer'?s? site"

# Classificação dos botões do formulário (texto ou aria-label)
BTN_RX = {
    "submit": r"enviar (sua )?candidatura|submit (your )?application|^\s*submit\b|^\s*enviar\b",
    "continue": r"^\s*(continuar|continue|pr[oó]ximo|next|revisar|review|verificar|conferir|check)",
    "ignore": r"^\s*(editar|edit|voltar|back|salvar|save|sair|exit|cancelar|cancel)",
}

# Acha os cards de vaga ([data-jk]) e etiqueta cada um com data-bot-card.
CARDS_JS = r"""
(selector) => {""" + DEEP_JS + r"""
  document.querySelectorAll('[data-bot-card]').forEach(e => e.removeAttribute('data-bot-card'));
  let els = [], how = '';
  if (selector) {
    els = [...document.querySelectorAll(selector)].filter(visible);
    how = selector;
  } else {
    // a partir de cada [data-jk], sobe até o "card": maior ancestral que contém só esse jk
    const seen = new Set();
    for (const a of document.querySelectorAll('[data-jk]')) {
      const jk = a.getAttribute('data-jk');
      if (!jk || seen.has(jk)) continue;
      // Card oculto (aria-hidden / invisível / fora da tela): é uma cópia-armadilha com jk falso. Ignora.
      const ar = a.getBoundingClientRect();
      if (a.closest('[aria-hidden="true"]') || !visible(a) || ar.width < 20 || ar.height < 8
          || ar.right < 0 || ar.left > innerWidth) continue;
      let card = a, p = a.parentElement;
      while (p && p !== document.body) {
        const jks = new Set([...p.querySelectorAll('[data-jk]')].map(x => x.getAttribute('data-jk')));
        if (p.getAttribute('data-jk')) jks.add(p.getAttribute('data-jk'));
        if (jks.size > 1) break;
        card = p; p = p.parentElement;
        if (card.tagName === 'LI') break;
      }
      if (!visible(card)) continue;
      seen.add(jk);
      els.push(card);
    }
    how = '[data-jk]';
  }
  els.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
  return els.map((el, i) => {
    const jkEl = el.matches('[data-jk]') ? el : el.querySelector('[data-jk]');
    const jk = jkEl ? jkEl.getAttribute('data-jk') : '';
    const titleEl = el.querySelector('h2 [title], h2, [id^="jobTitle"], a[data-jk]');
    const compEl = ['[data-testid="company-name"]', '.companyName', '[class*="companyName" i]']
      .map(sel => el.querySelector(sel)).find(Boolean);
    const raw = (el.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
    const title = (titleEl && (titleEl.getAttribute('title') || txt(titleEl))) || raw[0] || '';
    const company = (compEl && txt(compEl)) || raw[1] || '';
    el.setAttribute('data-bot-card', String(i));
    return {i, jk, title: title.replace(/^(nova|new)\s*[-–]?\s*/i, '').slice(0, 120), company: company.slice(0, 80), how,
            applied: raw.some(l => /^(candidatou-se|applied|você se candidatou|you applied)\b/i.test(l)),
            text: raw.join(' | ').slice(0, 160)};
  });
}
"""

# Procura o botão do Indeed Apply no painel de detalhes e etiqueta com data-bot-apply.
APPLY_BTN_JS = r"""
([applyRx, externalRx]) => {""" + DEEP_JS + r"""
  const A = new RegExp(applyRx, 'i'), E = new RegExp(externalRx, 'i');
  document.querySelectorAll('[data-bot-apply]').forEach(e => e.removeAttribute('data-bot-apply'));
  const pane = document.querySelector('#jobsearch-ViewjobPaneWrapper, .jobsearch-RightPane, [class*="ViewjobPane"], ' +
                                      '.jobsearch-ViewJobLayout, #viewJobSSRRoot') || document;
  const byId = pane.querySelector('#indeedApplyButton, [id^="indeedApplyButton"], .indeed-apply-button, ' +
                                  '[data-testid="indeedApplyButton"]');
  const label = el => ((el.getAttribute('aria-label') || '') + ' ' + (el.innerText || el.value || '')).replace(/\s+/g, ' ').trim();
  const btns = [...pane.querySelectorAll('button, a, [role="button"]')].filter(visible);
  const external = btns.find(b => E.test(label(b)) || (b.closest('#applyButtonLinkContainer') && !b.closest('[id^="indeedApply"]')));
  let apply = byId && visible(byId) ? byId : null;
  if (!apply) apply = btns.find(b => A.test(label(b)) && !E.test(label(b)));
  if (apply) {
    apply.setAttribute('data-bot-apply', '1');
    return {found: 'indeed', label: label(apply).slice(0, 60),
            disabled: !!apply.disabled || apply.getAttribute('aria-disabled') === 'true'};
  }
  if (external) return {found: 'external', label: label(external).slice(0, 60)};
  return {found: '', candidates: btns.map(label).filter(t => /apply|candidat/i.test(t)).slice(0, 6)};
}
"""

# Classifica os botões visíveis do formulário e etiqueta cada um com data-bot-b.
BUTTONS_JS = r"""
(rx) => {""" + DEEP_JS + r"""
  const R = {};
  for (const k in rx) R[k] = new RegExp(rx[k], 'i');
  deepAll('[data-bot-b]').forEach(e => e.removeAttribute('data-bot-b'));
  const out = [];
  let n = 0;
  for (const el of deepAll('button, [role="button"], input[type="submit"], a')) {
    if (!visible(el) || el.closest('header, nav, footer')) continue;
    const label = ((el.getAttribute('aria-label') || '') + ' ' + (el.innerText || el.value || '')).replace(/\s+/g, ' ').trim();
    if (!label) continue;
    let kind = '';
    for (const k of ['ignore', 'submit', 'continue']) if (R[k].test(label) || R[k].test(el.innerText || el.value || '')) { kind = k; break; }
    if (!kind || kind === 'ignore') continue;
    if (el.tagName === 'A' && kind !== 'continue') continue;
    el.setAttribute('data-bot-b', String(n));
    out.push({n, kind, label: label.slice(0, 70),
              disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true'});
    n++;
  }
  return out;
}
"""

# Texto da etapa atual (para saber se a etapa mudou depois do clique)
STEP_TEXT_JS = r"""
() => {""" + DEEP_JS + r"""
  const r = rootEl();
  return r ? (r.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 1500) : '';
}
"""


def mask_personal(html: str) -> str:
    """Remove dados pessoais do HTML de diagnóstico (valores de campos e e-mails)."""
    html = re.sub(r'(\svalue=)"[^"]*"', r'\1"***"', html)
    html = re.sub(r"(\svalue=)'[^']*'", r"\1'***'", html)
    html = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "***@***", html)
    return html


class ScriptedRunner:
    def __init__(self, cfg, host, filler: FormFiller, store: JobStore, stats):
        self.cfg, self.host, self.filler, self.store, self.stats = cfg, host, filler, store, stats
        self.page = None
        self.list_url = ""
        self.seen: set[str] = set()
        self.debug_dir = cfg.data_dir / "debug"

    async def _challenge(self, page) -> None:
        """Espera a verificação humana. Se o navegador foi reiniciado, a aba atual deixou de valer."""
        if await self.host.wait_challenge(page):
            ctx = self.host.context
            self.page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            raise BrowserRestarted()

    async def _form_challenge(self, page) -> None:
        """Verificação humana dentro do formulário. Em dry-run NÃO espera você resolver: depois da
        verificação o Indeed pode concluir o envio sozinho (aconteceu em th.indeed.com)."""
        if self.cfg.dry_run and await self.host.is_challenge(page):
            raise DryRunChallenge()
        await self._challenge(page)

    # ------------------------------------------------------------------ loop principal
    async def run(self) -> None:
        cfg = self.cfg
        ctx = self.host.context
        self.page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        failures = 0

        for page_idx in range(cfg.max_pages):
            url = cfg.page_url(page_idx)
            log.info("=== Página %d/%d: %s", page_idx + 1, cfg.max_pages, url)
            cards = await self._open_list(url)
            if not cards:
                await self._diagnose_no_cards()
                if page_idx == 0:
                    log.error("Nenhuma vaga encontrada. Veja data/debug/ e, se preciso, defina card_selector em EXTRA.")
                else:
                    log.info("Sem mais vagas.")
                return

            while True:
                if self.stats["applied"] + self.stats["dry_run"] >= cfg.max_applications:
                    log.info("Limite de %d candidaturas atingido.", cfg.max_applications)
                    return
                todo = [c for c in cards if self._sig(c) not in self.seen]
                if not todo:
                    break
                card = todo[0]
                self.seen.add(self._sig(card))
                label = f'{card["title"]} @ {card["company"]}'
                if card["applied"]:
                    log.info("Ignorada (Candidatou-se): %s", label)
                    self.stats["ignored_applied"] += 1
                    continue
                if self.store.known(JobStore.key(card["title"], card["company"], card["jk"])):
                    log.info("Já tratada antes: %s", label)
                    continue
                why = skip_reason(card["title"], card["company"], cfg.skip_title_words, cfg.skip_companies,
                                  cfg.require_title_words)
                if why:
                    log.info("Ignorada pelo filtro (%s): %s", why, label)
                    self.stats["ignored_filter"] += 1
                    continue

                log.info(">>> %s", label)
                result = await self._process_safely(card)
                if result.status == "login_required":
                    log.error("Sessão do Indeed expirou. Rode de novo (sem --headless) e entre na conta.")
                    self.stats["login_required"] += 1
                    return
                if result.status != "dry_run":
                    self.store.add(result)
                self.stats[result.status] += 1
                failures = failures + 1 if result.status == "failed" else 0
                log.info("[%s] %s — %s", result.status.upper(), label, result.reason)

                if failures >= cfg.max_consecutive_failures:
                    log.error("%d falhas seguidas — abortando por segurança.", failures)
                    return
                await asyncio.sleep(random.uniform(*cfg.delay_between_jobs) if result.status == "applied"
                                    else random.uniform(2, 5))

                cards = await self._scan()
                if not cards:                                      # a lista sumiu: recarrega a página
                    cards = await self._open_list(url)

    # ------------------------------------------------------------------ lista de vagas
    @staticmethod
    def _sig(card: dict) -> str:
        return card["jk"] or f'{card["title"]}|{card["company"]}'.lower()

    async def _scan(self) -> list[dict]:
        try:
            return await self.page.evaluate(CARDS_JS, self.cfg.card_selector or "")
        except Exception as e:  # noqa: BLE001
            log.debug("scan falhou: %s", e)
            return []

    async def _open_list(self, url: str) -> list[dict]:
        for attempt in range(3):
            try:
                return await self._open_list_once(url)
            except BrowserRestarted:
                log.info("Navegador reiniciado após a verificação; abrindo a lista de novo.")
        return []

    async def _open_list_once(self, url: str) -> list[dict]:
        self.list_url = url
        await self.page.goto(url, wait_until="domcontentloaded")
        await self._challenge(self.page)
        if NOT_LOGGED_RX.search(self.page.url):
            await self.host.ensure_login(force=True)
            await self.page.goto(url, wait_until="domcontentloaded")
        for _ in range(20):
            cards = await self._scan()
            if cards:
                log.info("%d cards na lista (detecção: %s)", len(cards), cards[0].get("how"))
                return cards
            await self._challenge(self.page)
            await asyncio.sleep(1)
        return []

    async def _diagnose_no_cards(self) -> None:
        await self._dump(self.page, "sem-cards", "nenhum card")
        log.error("Nenhum card [data-jk] na página %s. Se o Indeed mudou o layout, defina "
                  "EXTRA = {\"card_selector\": \"...\"} no meu_config.py.", self.page.url[:100])

    # ------------------------------------------------------------------ uma vaga
    async def _process_safely(self, card: dict) -> ScriptedResult:
        try:
            return await self._process(card)
        except SystemExit:
            raise
        except BrowserRestarted:
            await self._open_list(self.list_url)
            return self._result(card, "failed", "navegador reiniciado após verificação humana; tento de novo depois")
        except Exception as e:  # noqa: BLE001
            log.exception("Erro ao processar a vaga")
            await self._dump(self.page, "failed", "erro-vaga")
            return self._result(card, "failed", f"{type(e).__name__}: {str(e)[:120]}")

    @staticmethod
    def _result(card: dict, status: str, reason: str = "") -> ScriptedResult:
        return ScriptedResult(status=status, title=card["title"], company=card["company"],
                              job_id=card["jk"], reason=reason)

    async def _click_card(self, card: dict) -> None:
        """Clica no card. O Indeed redesenha a lista entre uma vaga e outra (o data-bot-card some),
        então localiza pelo jk (estável), com timeouts curtos e até 3 tentativas, reescaneando a lista."""
        last = ""
        for attempt in range(3):
            if card["jk"]:
                cands = self.page.locator(f'a[data-jk="{card["jk"]}"], [data-jk="{card["jk"]}"]')
            else:
                cands = self.page.locator(f'[data-bot-card="{card["i"]}"]')
            try:
                target = None
                for i in range(await cands.count()):
                    if await cands.nth(i).is_visible():
                        target = cands.nth(i)
                        break
                if target is None:
                    raise RuntimeError("card não está visível na lista")
                await target.scroll_into_view_if_needed(timeout=5000)
                await target.click(timeout=5000)
                return
            except Exception as e:  # noqa: BLE001
                last = str(e).splitlines()[0][:120]
                log.debug("clique no card falhou (%d/3): %s", attempt + 1, last)
                fresh = await self._scan()                         # lista redesenhada: acha o card de novo
                card = next((c for c in fresh if self._sig(c) == self._sig(card)), card)
                await asyncio.sleep(1)
        raise RuntimeError(f"não consegui clicar no card: {last}")

    async def _wait_pane(self, card: dict) -> None:
        """Espera o painel lateral mostrar ESTA vaga (vjk=<jk> na URL ou o título no cabeçalho do painel).
        Sem isso o bot lia o botão da vaga ANTERIOR (ex.: 'site da empresa') e pulava a vaga errada."""
        jk, title = card["jk"], _fold(card["title"])[:40]
        for _ in range(15):
            try:
                ok = await self.page.evaluate(
                    r"""([jk, title]) => {
                      if (jk && new URLSearchParams(location.search).get('vjk') === jk) return true;
                      const h = document.querySelector('#jobsearch-ViewjobPaneWrapper h2, .jobsearch-RightPane h2, ' +
                        '[data-testid="jobsearch-JobInfoHeader-title"], .jobsearch-JobInfoHeader-title');
                      const t = (h && h.innerText || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '')
                                 .replace(/\s+/g, ' ').trim().toLowerCase();
                      return !!title && t.startsWith(title);
                    }""", [jk, title])
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                await asyncio.sleep(1)                             # botões do painel terminam de renderizar
                return
            await asyncio.sleep(0.5)
        log.info("  o painel não confirmou a vaga clicada (sigo assim mesmo)")

    async def _process(self, card: dict) -> ScriptedResult:
        page = self.page
        await self._click_card(card)
        await self._wait_pane(card)

        info = {}
        for _ in range(12):                                        # espera o painel lateral carregar
            await asyncio.sleep(1)
            await self._challenge(page)
            info = await page.evaluate(APPLY_BTN_JS, [APPLY_RX, EXTERNAL_BTN_RX])
            if info.get("found"):
                break
        if info.get("found") == "external":
            return self._result(card, "skipped", f"candidatura só no site da empresa (botão: '{info.get('label', '')}')")
        if not info.get("found"):
            log.info("  botões com 'apply/candidat' no painel: %s", info.get("candidates"))
            return self._result(card, "skipped", "sem botão do Indeed Apply")
        if info.get("disabled"):
            return self._result(card, "skipped", f"botão '{info.get('label')}' desabilitado (já se candidatou?)")

        form_page, new_tab = await self._open_apply(page)
        self.filler.reset()
        try:
            status, reason = await self._run_form(form_page)
        finally:
            await self._close_form(form_page, new_tab)
        return self._result(card, status, reason)

    async def _open_apply(self, page):
        """Clica no botão do Indeed Apply. Devolve (página do formulário, abriu_em_nova_aba)."""
        btn = page.locator('[data-bot-apply="1"]').first
        try:
            async with self.host.context.expect_page(timeout=10000) as info:
                await btn.click(timeout=5000)
            form = await info.value
            await form.wait_for_load_state("domcontentloaded")
            log.info("  formulário aberto em nova aba: %s", form.url[:80])
            return form, True
        except Exception as e:  # noqa: BLE001 — abriu na mesma aba (ou em um iframe/modal)
            log.debug("sem nova aba (%s); usando a aba atual", str(e).splitlines()[0][:100])
            await page.wait_for_load_state("domcontentloaded")
            await asyncio.sleep(2)
            return page, False

    async def _close_form(self, form_page, new_tab: bool) -> None:
        """Fecha a aba do formulário e volta para a lista (sempre, inclusive em erro)."""
        try:
            if new_tab and not form_page.is_closed():
                await form_page.close()
            elif not new_tab and self.page.url != self.list_url and "indeed" in self.page.url:
                if not re.search(r"/jobs\?|/q-", self.page.url):
                    await self.page.goto(self.list_url, wait_until="domcontentloaded")
            await self.page.bring_to_front()
        except Exception as e:  # noqa: BLE001 — ex.: navegador reiniciado
            log.debug("fechar formulário: %s", e)

    # ------------------------------------------------------------------ formulário Indeed Apply
    async def _step_text(self, page) -> str:
        try:
            return page.url + " " + await page.evaluate(STEP_TEXT_JS)
        except Exception:  # noqa: BLE001
            return page.url

    async def _buttons(self, page):
        for fr in list(getattr(page, "frames", None) or [page]):
            try:
                btns = await fr.evaluate(BUTTONS_JS, BTN_RX)
            except Exception:  # noqa: BLE001
                continue
            if btns:
                return fr, btns
        return page, []

    @staticmethod
    def _pick(btns: list, kinds: tuple):
        for kind in kinds:
            for b in btns:
                if b["kind"] == kind:
                    return b
        return None

    async def _click(self, fr, b: dict) -> bool:
        loc = fr.locator(f'[data-bot-b="{b["n"]}"]').first
        try:
            await loc.scroll_into_view_if_needed()
            await loc.click(timeout=5000)
            return True
        except Exception as e:  # noqa: BLE001
            log.debug("click normal falhou (%s); tentando via JS", e)
        try:
            await loc.evaluate("e => e.click()")
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("  não consegui clicar em '%s': %s", b["label"], e)
            return False

    async def _sent(self, page) -> bool:
        if POST_APPLY_RX.search(page.url):
            return True
        return bool(SENT_RX.search(await self._step_text(page)))

    async def _external(self, page) -> bool:
        if "indeed." not in page.url and page.url.startswith("http"):
            return True
        return bool(EXTERNAL_RX.search(await self._step_text(page)))

    async def _wait_ready(self, page) -> None:
        """Espera a etapa terminar de carregar: página 'load' + botão Continuar/Enviar visível
        (ou confirmação de envio / site externo). Sem isso o bot procurava o botão cedo demais."""
        try:
            await page.wait_for_load_state("load", timeout=self.cfg.step_load_timeout * 1000)
        except Exception:  # noqa: BLE001 — páginas que nunca disparam 'load' (anúncios, trackers)
            pass
        deadline = time.monotonic() + self.cfg.step_load_timeout
        waited, seen = False, 0
        while time.monotonic() < deadline:
            await self._form_challenge(page)
            if await self._sent(page) or await self._external(page):
                break
            if unmet_requirements(await self._step_text(page)) is not None:
                break
            _, btns = await self._buttons(page)
            b = self._pick(btns, ("submit", "continue"))
            # o botão precisa aparecer em 2 leituras seguidas: logo após um clique, o botão da etapa
            # ANTERIOR ainda pode estar na tela por um instante, antes do spinner da próxima etapa.
            seen = seen + 1 if (b and not b["disabled"]) else 0
            if seen >= 2:
                break
            if not waited and not seen:
                log.info("  aguardando a etapa carregar...")
                waited = True
            await asyncio.sleep(1)
        await asyncio.sleep(0.5)                                   # campos terminam de renderizar

    async def _wait_change(self, page, before: str) -> bool:
        """Depois de clicar em Continuar: espera a etapa mudar (até step_load_timeout). True = mudou."""
        deadline = time.monotonic() + self.cfg.step_load_timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(1)
            if page.is_closed() or await self._step_text(page) != before:
                return True
        return False

    async def _run_form(self, page) -> tuple[str, str]:
        try:
            return await self._run_form_steps(page)
        except DryRunChallenge:
            await self._shot(page, "dry_run", "verificacao-no-formulario")
            return "dry_run", "verificação humana no formulário; parei sem resolver para não enviar (dry-run)"

    async def _run_form_steps(self, page) -> tuple[str, str]:
        no_button = no_change = 0                                  # contadores separados de travamento
        step = 0
        for _ in range(self.cfg.max_form_steps * 3):
            if step >= self.cfg.max_form_steps:
                break
            await self._wait_ready(page)
            await self._form_challenge(page)
            if NOT_LOGGED_RX.search(page.url):
                return "login_required", "o formulário pediu login"
            if await self._sent(page):
                return "applied", ""
            if await self._external(page):
                return "skipped", "redireciona para o site do empregador"
            unmet = unmet_requirements(await self._step_text(page))
            if unmet is not None:                                  # "you don't meet these employer requirements"
                await self._shot(page, "skipped", "requisitos-nao-atendidos")
                return "skipped", f"não atende aos requisitos obrigatórios do empregador: {unmet or '(não listados)'}"

            rep = await self.filler.fill_step(page)
            log.info("  etapa %d: %s", step + 1, rep.message()[:150])
            if rep.status in ("unknown", "stuck"):
                await self._dump(page, "needs_review", rep.detail[:30])
                return "needs_review", f"pergunta sem resposta: {rep.detail[:100]}"
            if rep.status == "error":
                await self._dump(page, "failed", "erro-preencher")
                return "failed", rep.detail

            await self.filler.ensure_resume(page)
            fr, btns = await self._buttons(page)
            b = self._pick(btns, ("submit", "continue"))

            if b is None or b["disabled"]:
                no_button += 1
                log.info("  %s (%d/3)", "nenhum botão Continuar/Enviar" if b is None
                         else f"botão '{b['label']}' desabilitado", no_button)
                if no_button >= 3:
                    await self._dump(page, "failed", "sem-botao" if b is None else "botao-desabilitado")
                    return "failed", "nenhum botão Continuar/Enviar utilizável"
                continue                                           # o _wait_ready do próximo ciclo espera
            no_button = 0
            step += 1

            if b["kind"] == "submit":
                if self.cfg.dry_run:
                    await self._shot(page, "dry_run", "chegou-em-enviar")
                    return "dry_run", "chegou em Enviar candidatura; não enviada (dry-run)"
                log.info("  clicando em '%s'", b["label"])
                await self._click(fr, b)
                for _ in range(10):                                # até 10 s pela confirmação
                    await asyncio.sleep(1)
                    if await self.host.is_challenge(page):         # Cloudflare ao enviar: pausa e espera você
                        await self._challenge(page)
                        await self._wait_ready(page)
                        if not await self._sent(page):             # o envio foi interrompido: envia de novo
                            fr2, btns2 = await self._buttons(page)
                            again = self._pick(btns2, ("submit",))
                            if again and not again["disabled"]:
                                log.info("  reenviando após a verificação: '%s'", again["label"])
                                await self._click(fr2, again)
                    if await self._sent(page):
                        return "applied", ""
                    unmet = unmet_requirements(await self._step_text(page))
                    if unmet is not None:                          # a tela de requisitos veio após o Enviar
                        await self._shot(page, "skipped", "requisitos-nao-atendidos")
                        return "skipped", ("não atende aos requisitos obrigatórios do empregador: "
                                           f"{unmet or '(não listados)'}")
                await self._dump(page, "failed", "envio-nao-confirmado")
                return "failed", "envio não confirmado"

            before = await self._step_text(page)
            log.info("  clicando em '%s'", b["label"])
            await self._click(fr, b)
            if not await self._wait_change(page, before):          # etapa não mudou (validação?)
                no_change += 1
                log.info("  a etapa não mudou após o clique (%d/3)", no_change)
                if no_change >= 3:
                    await self._dump(page, "failed", "etapa-nao-avancou")
                    return "failed", "etapa não avançou (erro de validação?)"
            else:
                no_change = 0
        await self._dump(page, "failed", "excesso-de-etapas")
        return "failed", "excesso de etapas no formulário"

    # ------------------------------------------------------------------ diagnóstico
    def _name(self, status: str, reason: str, ext: str):
        slug = re.sub(r"[^a-z0-9]+", "-", f"{status}-{reason}".lower()).strip("-")[:50]
        return self.debug_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}.{ext}"

    async def _shot(self, page, status: str, reason: str) -> None:
        try:
            self.debug_dir.mkdir(parents=True, exist_ok=True)
            path = self._name(status, reason, "png")
            await page.screenshot(path=str(path), full_page=True)
            log.info("  screenshot: %s", path)
        except Exception as e:  # noqa: BLE001
            log.debug("screenshot falhou: %s", e)

    async def _dump(self, page, status: str, reason: str) -> None:
        """Salva screenshot + HTML (com dados pessoais mascarados) em data/debug/."""
        await self._shot(page, status, reason)
        try:
            path = self._name(status, reason, "html")
            path.write_text(mask_personal(await page.content()), "utf-8")
            log.info("  HTML salvo em %s", path)
        except Exception as e:  # noqa: BLE001
            log.debug("dump falhou: %s", e)
