"""Preenche as perguntas do Indeed Apply (smartapply.indeed.com) de forma DETERMINÍSTICA.

Para cada pergunta VAZIA da etapa atual:
    1. lê o texto da pergunta (+ opções) direto do DOM  -> nenhum LLM lê a página
    2. envia SÓ esse texto ao Ollama e espera a resposta
    3. escreve/seleciona a resposta no campo (Playwright)
Campos já preenchidos pelo Indeed (nome, e-mail, telefone, cidade...) NUNCA são sobrescritos.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from dataclasses import dataclass, field

from ollama_qa import MULTI_SEP, NONE, UNKNOWN, OllamaAnswerer

log = logging.getLogger("bot.form")

# Campos que NÃO são perguntas: o próprio currículo, carta de apresentação ou upload de arquivo.
# Só casa quando o rótulo É isso ("Currículo", "Carta de apresentação (opcional)", "Anexe seu currículo"),
# e não quando a pergunta apenas CITA o currículo ("...conforme declarado em seu currículo?").
SKIP_QUESTION = re.compile(
    r"^\W*(curr[ií]culo|resume|cv|cover letter|carta de apresenta[çc][aã]o|carta)\b[^?]{0,40}$"
    r"|^\W*(cover letter|carta de apresenta)"
    r"|\b(anex[ea]r?|envie|enviar|fa[çc]a upload|upload|carregue|carregar|attach|upload your)\b.{0,30}"
    r"\b(curr[ií]culo|resume|\bcv\b|carta|arquivo|documento|file)", re.I)
# Autoidentificação (dados sensíveis): se a pergunta for OPCIONAL, o bot não responde (fica em branco).
SENSITIVE_Q = re.compile(r"\bpcd\b|defici[eê]ncia|disabilit|ra[çc]a\b|etnia|\bcor\b|g[eê]nero|orienta[çc][aã]o sexual"
                         r"|identidade de g|\brace\b|ethnic|gender|sexual orientation|veteran|pronome|pronoun", re.I)
# Pergunta que só vale se a anterior foi "sim" ("Em caso positivo, informe..."). Se for opcional, fica em branco.
CONDITIONAL_Q = re.compile(r"^\W*(em caso (positivo|afirmativo)|caso (sim|positivo|afirmativo)|se (sim|positivo|afirmativo)"
                           r"|if (yes|so|applicable)|if you answered yes)\b", re.I)
FILE_RX = re.compile(r"\.(pdf|docx?|rtf|txt)\b", re.I)
NUMBER_HINT = re.compile(r"number|decimal|numeric|n[uú]mero|num[eé]rico", re.I)
YES = {"yes", "sim", "true"}

# Trechos de JS reaproveitados
DEEP_JS = r"""
  const deepAll = (sel, root = document) => {          // atravessa shadow roots abertos
    const out = [...root.querySelectorAll(sel)];
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) out.push(...deepAll(sel, el.shadowRoot));
    return out;
  };
  const visible = el => !!(el && (el.offsetWidth || el.offsetHeight || el.getClientRects().length));
  const txt = el => ((el && (el.innerText || el.textContent)) || '').replace(/\s+/g, ' ').trim();
  const rootEl = () => document.querySelector('main') || document.querySelector('form') || document.body;
"""

# Roda dentro da página do formulário. Etiqueta cada campo com data-bot-id para localizá-lo depois.
EXTRACT_JS = r"""
() => {""" + DEEP_JS + r"""
  const root = rootEl();
  if (!root) return null;
  const all = deepAll('input, select, textarea').filter(e => root.contains(e) || !document.contains(e));
  const labels = deepAll('label');
  const dedupe = t => {                                 // rótulo repetido ("Pergunta? Pergunta?")
    t = (t || '').trim();
    for (const sep of [' ', '']) {
      const n = (t.length - sep.length) / 2;
      if (Number.isInteger(n) && n > 0 && t.slice(0, n) === t.slice(n + sep.length)) return t.slice(0, n).trim();
    }
    return t;
  };
  const lines = el => (el.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
  const star = s => /\*\s*$/.test(s || '');
  const strip = s => (s || '').replace(/\s*(obrigat[óo]rio|required)\s*$/i, '').replace(/\s*\*+\s*$/, '').replace(/\s*\((required|obrigat[óo]rio|optional|opcional)\)\s*$/i, '').trim();
  const optionalTxt = s => /\((optional|opcional)\)/i.test(s || '');
  const junkLine = l => /^\d+\s*\/\s*\d+(\s*\S+)?$/.test(l) || /^\*+$/.test(l) || l.length < 2
                        || /^\((optional|opcional)\)$/i.test(l);
  const junk = l => junkLine(l) || /^(select|selecione|choose|escolha)\b/i.test(l);
  const fieldsIn = p => p.querySelectorAll('input:not([type=hidden]), select, textarea').length;

  const labelOf = el => {
    const ids = el.getAttribute('aria-labelledby');
    if (ids) {
      const rt = el.getRootNode();
      const t = ids.split(/\s+/).map(i => txt((rt.getElementById ? rt : document).getElementById(i))).join(' ').trim();
      if (t) return dedupe(t);
    }
    if (el.id) {
      const l = labels.find(l => l.htmlFor === el.id);
      if (l && txt(l)) return dedupe(txt(l));
    }
    const al = el.getAttribute('aria-label');
    if (al && al.trim()) return dedupe(al);
    const wl = el.closest('label');
    if (wl && txt(wl)) return dedupe(txt(wl));
    return '';
  };
  const nearLabel = el => {
    const own = el.tagName === 'SELECT' ? new Set([...el.options].map(o => txt(o))) : new Set();
    let p = el.parentElement;
    for (let i = 0; i < 6 && p && p !== root; i++, p = p.parentElement) {
      if (fieldsIn(p) !== 1) break;
      const first = lines(p).find(l => !junk(l) && !own.has(l));
      if (first) return dedupe(first);
    }
    return '';
  };
  const legendText = el => {
    const fs = el.closest('fieldset');
    if (!fs) return '';
    const lg = fs.querySelector('legend');
    return lg && txt(lg) ? dedupe(txt(lg)) : '';
  };
  const rowOf = m => {                                  // "linha" da opção: maior ancestral com UM só campo
    let best = m.parentElement, p = m.parentElement;
    for (let i = 0; i < 4 && p && p !== root; i++, p = p.parentElement) {
      if (fieldsIn(p) !== 1 || txt(p).length > 160) break;
      best = p;
    }
    return best;
  };
  const optText = m => strip(dedupe(labelOf(m) || txt(rowOf(m))));
  const esc = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const isOptLine = optTexts => l => {
    let rest = ' ' + l + ' ';
    for (const o of [...optTexts].sort((a, b) => b.length - a.length))
      if (o) rest = rest.replace(new RegExp('(?<![\\w])' + esc(o) + '(?![\\w])', 'gi'), ' ');
    return rest.replace(/[\s,;|\/*•·-]+/g, '').length === 0;
  };
  const groupFallback = (members, optTexts) => {
    let p = members[0].parentElement;
    for (let i = 0; i < 8 && p && p !== root; i++, p = p.parentElement) {
      if (!members.every(m => p.contains(m))) continue;
      if (fieldsIn(p) > members.length) break;
      const ls = lines(p);
      const idx = ls.findIndex(isOptLine(optTexts));
      const pre = (idx === -1 ? ls : ls.slice(0, idx)).filter(l => !junkLine(l));
      if (pre.length) return dedupe(pre.join(' '));
    }
    return '';
  };
  const prevText = members => {
    let el = rowOf(members[0]);
    for (let up = 0; up < 5 && el && el !== root; up++, el = el.parentElement) {
      const blocks = [];
      for (let s = el.previousElementSibling; s; s = s.previousElementSibling) {
        if (s.querySelector('input, select, textarea')) break;
        const t = lines(s).filter(l => !junkLine(l));
        if (t.length) blocks.unshift(t.join(' '));
      }
      if (blocks.length) return dedupe(blocks.join(' '));
    }
    return '';
  };
  // Erro de validação DESTE campo: só procura em ancestrais que não contêm outros campos
  // (senão o erro de um campo vizinho era atribuído a todos os campos da etapa).
  const errorOf = (el, n = 1) => {
    let p = el.parentElement;
    for (let i = 0; i < 5 && p && p !== root && fieldsIn(p) <= n; i++, p = p.parentElement) {
      const e = p.querySelector('[role="alert"], [id$="-error"], [id*="errorText"], [data-testid*="error" i]');
      if (e && visible(e) && txt(e)) return dedupe(txt(e));
    }
    const d = el.getAttribute('aria-describedby');
    if (d) for (const id of d.split(/\s+/)) {
      const e = document.getElementById(id);
      if (e && visible(e) && /erro|error|obrigat|required|inv[aá]lid/i.test(txt(e))) return txt(e);
    }
    return '';
  };
  const placeholder = s => /^(select|selecione|choose|escolha)\b/i.test((s || '').trim());
  const resumeLike = el => !!el.closest('[data-testid*="resume" i], [class*="resume" i], [id*="resume" i], ' +
                                        '[data-testid*="cover" i], [class*="coverLetter" i]');
  const isReq = (els, raw) => !optionalTxt(raw) && (
    els.some(e => e.required || e.getAttribute('aria-required') === 'true') || star(raw) || /\brequired\b|obrigat/i.test(raw || ''));
  const snippet = el => el.outerHTML.replace(/\s+/g, ' ').slice(0, 200);
  const fileRx = /\.(pdf|docx?|rtf|txt)\b|\b(pdf|docx?)\b/i;

  // Popup (role=dialog/listbox) aberto por um combobox: o que tem dentro é parte do combobox, não pergunta.
  const insidePopup = el => {
    if (/filter-input$/i.test(el.getAttribute('data-testid') || '')) return true;
    const pop = el.closest('[role="dialog"][id], [role="listbox"][id]');
    return !!(pop && document.querySelector('[aria-controls="' + CSS.escape(pop.id) + '"]'));
  };

  const out = [];
  const groups = new Map();
  const fieldsets = deepAll('fieldset');
  let n = 0, solo = 0;

  for (const el of all) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || (tag === 'input' ? 'text' : tag)).toLowerCase();
    if (['hidden', 'file', 'submit', 'button', 'image', 'reset', 'search', 'password'].includes(type) || el.disabled) continue;
    if (resumeLike(el)) continue;
    if (insidePopup(el)) continue;                     // campo de busca do popup de um combobox

    if (type === 'radio' || type === 'checkbox') {
      const fs = el.closest('fieldset');
      if (!visible(fs || el.parentElement) && !visible(el.closest('label'))) continue;
      const key = type + ':' + (fs ? 'fs' + fieldsets.indexOf(fs) : (el.name || 'solo' + (solo++)));
      if (!groups.has(key)) groups.set(key, {type, members: []});
      groups.get(key).members.push(el);
      continue;
    }
    if (!visible(el)) continue;

    const id = 't' + (n++);
    el.setAttribute('data-bot-id', id);
    const isSelect = tag === 'select';
    let options = [], current = (el.value || '').trim();
    if (isSelect) {
      options = [...el.options].filter(o => o.value !== '' && !placeholder(txt(o))).map(o => ({text: txt(o), value: o.value}));
      const sel = el.options[el.selectedIndex];
      current = sel && sel.value !== '' && !placeholder(txt(sel)) ? txt(sel) : '';
    }
    const raw = labelOf(el) || nearLabel(el) || legendText(el) || prevText([el]);
    out.push({
      id, kind: isSelect ? 'select' : (tag === 'textarea' ? 'textarea' : 'text'), inputType: type,
      question: strip(raw), options, current, required: isReq([el], raw),
      typeahead: el.getAttribute('role') === 'combobox' || !!el.getAttribute('aria-autocomplete'),
      invalid: el.getAttribute('aria-invalid') === 'true', error: errorOf(el), html: snippet(el),
      maxlen: el.maxLength > 0 ? el.maxLength : 0, resume: false,
    });
  }

  // Dropdown customizado: <div role="combobox"> + popup com lista [role="option"] (preenchida ao abrir)
  for (const el of deepAll('[role="combobox"]')) {
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName) || !visible(el) || resumeLike(el)) continue;
    if (el.getAttribute('aria-disabled') === 'true') continue;
    const id = 'c' + (n++);
    el.setAttribute('data-bot-id', id);
    const shown = txt(el);
    const raw = labelOf(el) || nearLabel(el) || prevText([el]);
    out.push({
      id, kind: 'combo', inputType: 'combobox', question: strip(raw), options: [],
      current: placeholder(shown) ? '' : shown, required: isReq([el], raw), typeahead: false,
      popup: el.getAttribute('aria-controls') || '',
      invalid: el.getAttribute('aria-invalid') === 'true', error: errorOf(el), html: snippet(el),
      maxlen: 0, resume: false,
    });
  }

  for (const [, g] of groups) {
    const gid = 'g' + (n++);
    const first = g.members[0];
    const options = g.members.map((m, i) => {
      const mid = gid + '-' + i;
      m.setAttribute('data-bot-id', mid);
      const lab = (m.id && labels.find(l => l.htmlFor === m.id)) || m.closest('label') || rowOf(m);
      if (lab) lab.setAttribute('data-bot-label', mid);
      return {text: optText(m), id: mid, checked: m.checked};
    });
    // Grupo de checkboxes = pergunta (legenda do bloco) + opções (cada checkbox), mesmo com UMA só opção
    // (ex.: "Olá, solicitaremos os dados... Obrigada!" + ["Combinado, estou de acordo."]).
    const soloLegend = g.members.length === 1 && g.type === 'checkbox' ? legendText(first) : '';
    const multi = g.members.length > 1 || !!soloLegend;
    const optTexts = options.map(o => o.text);
    const raw = (g.type === 'radio' || multi)
      ? (legendText(first) || groupFallback(g.members, optTexts) || prevText(g.members))
      : (labelOf(first) || nearLabel(first));
    out.push({
      id: gid, kind: g.type === 'radio' ? 'radio' : (multi ? 'checkbox_group' : 'checkbox'), inputType: g.type,
      question: strip(raw), options, current: options.filter(o => o.checked).map(o => o.text).join(', '),
      required: isReq(g.members, soloLegend || raw), typeahead: false,
      invalid: g.members.some(m => m.getAttribute('aria-invalid') === 'true'), error: errorOf(first, g.members.length), html: snippet(first),
      maxlen: 0, resume: options.some(o => fileRx.test(o.text)),
    });
  }
  return out;
}
"""

# Etapa de currículo: mantém o que já está selecionado. Se nada estiver, escolhe o currículo EXISTENTE
# (currículo do Indeed ou arquivo já enviado). Nunca faz upload.
RESUME_JS = r"""
() => {""" + DEEP_JS + r"""
  const resumeRx = /curr[ií]culo|resume|\.(pdf|docx?|rtf|txt)\b/i;
  const uploadRx = /enviar (um )?(novo )?(arquivo|curr)|upload|carregar|anexar/i;
  const cands = [];
  for (const r of deepAll('input[type=radio], [role="radio"]')) {
    let best = r.parentElement, p = r.parentElement;
    while (p && p !== document.body) {
      if (p.querySelectorAll('input[type=radio], [role="radio"]').length !== 1) break;
      best = p; p = p.parentElement;
    }
    const text = txt(best) + ' ' + (r.getAttribute('aria-label') || '');
    const inResume = !!r.closest('[data-testid*="resume" i], [class*="resume" i], [id*="resume" i]');
    if (!(inResume || resumeRx.test(text)) || uploadRx.test(text)) continue;
    cands.push({r, best, text: text.slice(0, 70),
                checked: !!r.checked || r.getAttribute('aria-checked') === 'true'});
  }
  // Variante em "cards" sem radio (aria-pressed / aria-selected)
  if (!cands.length) {
    for (const c of deepAll('[data-testid*="resume" i][aria-pressed], [data-testid*="resume" i][aria-selected]')) {
      if (!visible(c) || uploadRx.test(txt(c))) continue;
      cands.push({r: c, best: c, text: txt(c).slice(0, 70),
                  checked: c.getAttribute('aria-pressed') === 'true' || c.getAttribute('aria-selected') === 'true'});
    }
  }
  if (!cands.length) return {found: 0};
  const sel = cands.find(c => c.checked);
  if (sel) return {found: cands.length, selected: true, text: sel.text};
  const c = cands[0];
  c.r.click();
  if (!(c.r.checked || c.r.getAttribute('aria-checked') === 'true')) c.best.click();
  return {found: cands.length, clicked: true, text: c.text};
}
"""


@dataclass
class FillReport:
    status: str  # ok | unknown | stuck | error | no_form
    filled: list[tuple[str, str]] = field(default_factory=list)
    detail: str = ""

    def message(self) -> str:
        if self.status == "ok":
            if not self.filled:
                return "nada para preencher"
            return "preenchi " + " | ".join(f"{q[:45]} => {a.replace(MULTI_SEP, ', ')[:40]}" for q, a in self.filled)
        if self.status == "unknown":
            return f'sem resposta para a pergunta obrigatória "{self.detail[:100]}"'
        if self.status == "stuck":
            return f'a pergunta "{self.detail[:100]}" continua falhando na validação'
        if self.status == "no_form":
            return "nenhum campo encontrado na página"
        return f"erro: {self.detail}"


class FormFiller:
    def __init__(self, answerer: OllamaAnswerer, cfg):
        self.answerer = answerer
        self.cfg = cfg
        self.attempts: Counter[str] = Counter()

    def reset(self) -> None:
        """Chamar ao começar cada vaga."""
        self.attempts.clear()

    async def fill_step(self, page) -> FillReport:
        try:
            return await self._fill_step(page)
        except Exception as e:  # noqa: BLE001
            log.exception("Falha ao preencher o formulário")
            return FillReport("error", detail=f"{type(e).__name__}: {str(e)[:160]}")

    async def ensure_resume(self, page) -> None:
        """Mantém o currículo selecionado; se nenhum estiver, escolhe o já existente na conta."""
        for fr in self._frames(page):
            try:
                info = await fr.evaluate(RESUME_JS)
            except Exception:  # noqa: BLE001
                continue
            if info.get("clicked"):
                log.info("  currículo: nenhum estava selecionado; escolhi '%s'", info.get("text", "")[:50])
            if info.get("found"):
                return

    # ------------------------------------------------------------------ interno
    @staticmethod
    def _frames(page) -> list:
        return list(getattr(page, "frames", None) or [page])

    async def _read(self, page):
        """(frame, campos) do primeiro frame (página ou iframe) que tem campos; senão (page, [])."""
        first = None
        for fr in self._frames(page):
            try:
                fields = await fr.evaluate(EXTRACT_JS)
            except Exception:  # noqa: BLE001
                continue
            if fields:
                return fr, fields
            if fields is not None and first is None:
                first = fr
        return first, [] if first is not None else None

    async def _fill_step(self, page) -> FillReport:
        fr, fields = await self._read(page)
        if fr is None:
            return FillReport("no_form")

        report = FillReport("ok")
        for f in fields:
            q, kind = f["question"].strip(), f["kind"]
            if not q:
                if not f["current"] and f["required"]:
                    log.warning("  campo obrigatório sem rótulo (ignorado): %s",
                                re.sub(r'(\svalue=)"[^"]*"', r'\1"***"', f.get("html", ""))[:170])
                continue
            if f.get("resume") or SKIP_QUESTION.search(q) or any(FILE_RX.search(o["text"]) for o in f["options"]):
                continue                                         # currículo / carta / upload: não é pergunta
            if f["current"] and not f["invalid"] and not f["error"]:
                continue                                         # já preenchido pelo Indeed: não sobrescreve
            if CONDITIONAL_Q.search(q) and not f["required"] and not f["invalid"]:
                continue                                         # condicional e opcional: deixa em branco
            if SENSITIVE_Q.search(q) and not f["required"] and not f["invalid"]:
                log.info("  autoidentificação opcional deixada em branco: %s", q[:60])
                continue

            self.attempts[q] += 1
            if self.attempts[q] > 3:
                return FillReport("stuck", detail=q)

            if kind == "combo":
                f["options"] = await self._combo_options(fr, f)
                if not f["options"]:
                    log.warning("  não consegui ler as opções de '%s'", q[:60])
                    if f["required"]:
                        return FillReport("unknown", detail=q)
                    continue
            options = [o["text"] for o in f["options"]]
            if kind == "checkbox":
                options = ["Yes", "No"]

            answer = await asyncio.to_thread(self.answerer.answer, q, self._field_type(f), options)
            log.info("  Pergunta: %s | Resposta: %s", q[:90], answer[:90])

            if answer == NONE:                                   # nenhuma opção se aplica: deixa vazio
                continue
            if answer == UNKNOWN:
                if f["required"] or f["invalid"]:
                    return FillReport("unknown", detail=q)
                continue

            try:
                await self._apply(fr, f, answer)
            except Exception as e:  # noqa: BLE001 — um campo que falha NÃO derruba a vaga
                log.warning("  não consegui preencher '%s': %s", q[:60], str(e)[:140])
                if f["required"] or f["invalid"]:
                    return FillReport("unknown", detail=q)
                continue
            report.filled.append((q, answer))
            await fr.wait_for_timeout(250)
        return report

    @staticmethod
    def _field_type(f: dict) -> str:
        if f["kind"] == "text" and (f.get("inputType") == "number" or NUMBER_HINT.search(f.get("error", ""))):
            return "number"
        if f["kind"] == "text" and f.get("inputType") == "date":
            return "date"
        if f["kind"] == "combo":
            return "multi" if f.get("multi") else "dropdown"
        return {"select": "dropdown", "checkbox_group": "multi"}.get(f["kind"], f["kind"])

    async def _apply(self, fr, f: dict, answer: str) -> None:
        kind = f["kind"]
        loc = fr.locator(f'[data-bot-id="{f["id"]}"]').first
        if kind in ("text", "textarea") and f.get("maxlen"):
            answer = answer[: f["maxlen"]]

        if kind in ("text", "textarea"):
            await loc.scroll_into_view_if_needed()
            if f["typeahead"]:                                   # ex.: cidade -> escolhe a 1ª sugestão
                await loc.fill("")
                await loc.press_sequentially(answer, delay=35)
                try:
                    opt = fr.locator('[role="option"]').first
                    await opt.wait_for(state="visible", timeout=4000)
                    await opt.click()
                except Exception:  # noqa: BLE001
                    log.debug("Sem lista de sugestões para %s", f["question"])
            else:
                await loc.fill(answer)
            await loc.evaluate("e => e.blur()")                  # dispara a validação

        elif kind == "select":
            opt = self._option(f, answer)
            await loc.select_option(value=opt["value"])

        elif kind == "radio":
            await self._set_checked(fr, self._option(f, answer)["id"], True)

        elif kind == "combo" and f.get("multi"):                # várias opções: "A || B"
            wanted = [o["text"] for w in answer.split(MULTI_SEP) if w.strip()
                      if (o := self._option(f, w.strip(), required=False))]
            if not wanted:
                raise ValueError(f"nenhuma das opções '{answer[:60]}' existe na lista")
            await self._combo_pick_multi(fr, f, wanted)

        elif kind == "combo":
            await self._combo_pick(fr, f, self._option(f, answer)["text"])

        elif kind == "checkbox_group":                           # várias caixas: "A || B || C"
            marked = 0
            for wanted in (w.strip() for w in answer.split(MULTI_SEP) if w.strip()):
                opt = self._option(f, wanted, required=False)
                if opt is not None:
                    await self._set_checked(fr, opt["id"], True)
                    marked += 1
            if not marked:
                raise ValueError(f"nenhuma das opções '{answer[:60]}' existe no grupo")

        elif kind == "checkbox":
            await self._set_checked(fr, f["options"][0]["id"], answer.strip().lower() in YES)

    # ------------------------------------------------------------------ combobox customizado
    # Duas variantes no Indeed:
    #   escolha única   : popup com <ul role="listbox"> e itens [role="option"]
    #   múltipla escolha: popup com <ul role="menu"> e itens [role="menuitemcheckbox"] (aria-checked)
    ITEM_ROLES = ("option", "menuitemcheckbox", "menuitemradio", "menuitem")

    def _combo_list(self, fr, f: dict):
        """Itens do popup deste combobox (ou de qualquer lista aberta, como plano B)."""
        scope = f'[id="{f["popup"]}"] ' if f.get("popup") else ""
        return fr.locator(", ".join(f'{scope}[role="{r}"]' for r in self.ITEM_ROLES))

    def _combo_item(self, fr, f: dict, text: str):
        return self._combo_list(fr, f).filter(has_text=re.compile(rf"^\s*{re.escape(text)}\s*$", re.I)).first

    async def _combo_open(self, fr, f: dict) -> None:
        box = fr.locator(f'[data-bot-id="{f["id"]}"]').first
        if await box.get_attribute("aria-expanded") != "true":
            await box.scroll_into_view_if_needed()
            await box.click(timeout=4000)
        await self._combo_list(fr, f).first.wait_for(state="visible", timeout=5000)

    async def _combo_close(self, fr, f: dict) -> None:
        box = fr.locator(f'[data-bot-id="{f["id"]}"]').first
        try:
            if await box.get_attribute("aria-expanded") == "true":
                await box.press("Escape")
        except Exception:  # noqa: BLE001
            pass

    async def _combo_options(self, fr, f: dict) -> list[dict]:
        """Abre o combobox, lê o texto e o tipo de cada item e fecha de novo. Marca f["multi"]."""
        try:
            await self._combo_open(fr, f)
            items = await self._combo_list(fr, f).evaluate_all(
                "els => els.map(e => ({t: (e.innerText || e.textContent || '').replace(/\\s+/g, ' ').trim(),"
                " r: e.getAttribute('role'), m: e.closest('[aria-multiselectable=\"true\"]') !== null}))")
        except Exception as e:  # noqa: BLE001
            log.debug("abrir combobox falhou: %s", e)
            items = []
        await self._combo_close(fr, f)
        f["multi"] = any(i["r"] == "menuitemcheckbox" or i["m"] for i in items)
        seen, out = set(), []
        for i in items:
            t = i["t"]
            if t and t.lower() not in seen and not re.match(r"^(selecione|select|choose|escolha)\b", t, re.I):
                seen.add(t.lower())
                out.append({"text": t})
        return out

    async def _combo_pick(self, fr, f: dict, text: str) -> None:
        """Escolha única: abre, clica na opção e confere se o combobox passou a mostrá-la."""
        await self._combo_open(fr, f)
        opt = self._combo_item(fr, f, text)
        await opt.scroll_into_view_if_needed()
        await opt.click(timeout=4000)
        await fr.wait_for_timeout(300)
        await self._combo_close(fr, f)
        shown = " ".join((await fr.locator(f'[data-bot-id="{f["id"]}"]').first.inner_text()).split())
        if text.lower() not in shown.lower():
            raise RuntimeError(f"combobox mostra '{shown[:40]}' em vez de '{text[:40]}'")

    async def _combo_pick_multi(self, fr, f: dict, texts: list[str]) -> None:
        """Múltipla escolha: marca cada item (aria-checked=true) e fecha o popup no fim."""
        await self._combo_open(fr, f)
        marked = 0
        for text in texts:
            item = self._combo_item(fr, f, text)
            if await item.get_attribute("aria-checked") != "true":
                await item.scroll_into_view_if_needed()
                await item.click(timeout=4000)
                await fr.wait_for_timeout(250)
                if not await self._combo_list(fr, f).first.is_visible():   # popup fechou após o clique
                    await self._combo_open(fr, f)
            if await item.get_attribute("aria-checked") == "true":
                marked += 1
        await self._combo_close(fr, f)
        if not marked:
            raise RuntimeError(f"não consegui marcar nenhuma de {texts}")

    @staticmethod
    def _option(f: dict, text: str, required: bool = True):
        opt = next((o for o in f["options"] if o["text"] == text), None) or next(
            (o for o in f["options"] if o["text"].lower() == text.lower()), None)
        if opt is None and required:
            raise ValueError(f"opção '{text[:60]}' não existe")
        return opt

    async def _set_checked(self, fr, oid: str, want: bool) -> None:
        """Marca/desmarca radio ou checkbox: clique no rótulo -> clique nativo via JS -> force."""
        inp = fr.locator(f'[data-bot-id="{oid}"]').first
        target = fr.locator(f'[data-bot-label="{oid}"]').first
        if await inp.is_checked() == want:
            return
        for how in ("rótulo", "js", "force"):
            try:
                if how == "rótulo":
                    if not await target.count():
                        continue
                    await target.click(timeout=3000)
                elif how == "js":
                    await inp.evaluate("e => e.click()")
                else:
                    await (inp.check(force=True) if want else inp.uncheck(force=True))
            except Exception as e:  # noqa: BLE001
                log.debug("marcar via %s falhou: %s", how, e)
            if await inp.is_checked() == want:
                return
        raise RuntimeError("não consegui marcar/desmarcar a opção")
