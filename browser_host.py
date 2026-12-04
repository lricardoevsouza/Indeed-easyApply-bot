"""Abre UM Chrome com perfil persistente (browser_profile/).

Modos (config.browser_mode):
- "cdp" (padrão): abre o Google Chrome NORMAL, sem as flags de automação do Playwright, com a porta de
  depuração ligada, e o Playwright se conecta a ele (connect_over_cdp). A Cloudflare do Indeed trata esse
  Chrome como um navegador comum. Se ele já estiver aberto na porta, o bot só se conecta.
- "launch": o Playwright abre e controla o Chrome (launch_persistent_context).

- O login do Indeed fica salvo no perfil: você entra UMA vez, manualmente, e nunca mais.
- O bot não lê nem guarda e-mail, senha ou valores de cookie; só verifica se o cookie de sessão EXISTE.
- Verificação humana que ainda aparecer: o bot pausa, avisa e espera você resolver na janela.
"""
from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import sys
import time
import urllib.request
from asyncio import ensure_future
from pathlib import Path

from config import Config

log = logging.getLogger("bot.browser")

LOGIN_URL = "https://secure.indeed.com/auth"
LOGIN_TIMEOUT_S = 600
MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
# Cookies que o Indeed cria só depois do login (os valores nunca são lidos/logados).
SESSION_COOKIES = {"SOCK", "SHOE", "PPID"}
# Página de verificação humana / Cloudflare / captcha
CHALLENGE_TITLE_RX = re.compile(r"just a moment|um momento|verifica|attention required|security check|captcha", re.I)
CHALLENGE_TEXT_RX = re.compile(
    r"verificando se voc[eê] [eé] humano|verify you are human|confirme que voc[eê] [eé] humano"
    r"|are you a robot|n[aã]o sou um rob[oô]|checking your browser|additional verification required", re.I)
CHALLENGE_JS = r"""
() => {
  const t = (document.body && document.body.innerText || '').slice(0, 1500);
  // Só conta captcha VISÍVEL: o Indeed embute um reCAPTCHA Enterprise invisível (size=invisible,
  // visibility:hidden) em todo formulário, e ele não é uma verificação para o usuário resolver.
  const shown = f => {
    const r = f.getBoundingClientRect(), cs = getComputedStyle(f);
    return cs.visibility !== 'hidden' && cs.display !== 'none' && r.width >= 150 && r.height >= 40
           && !/[?&]size=invisible/.test(f.src || '');
  };
  const frame = [...document.querySelectorAll('iframe')]
    .some(f => /challenges\.cloudflare\.com|hcaptcha\.com|recaptcha|captcha/i.test(f.src || '') && shown(f));
  return {title: document.title || '', text: t, frame};
}
"""


class BrowserHost:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.context = None
        self._pw = None
        self._browser = None          # modo cdp: conexão com o Chrome normal
        self._chrome = None           # modo cdp: processo do Chrome aberto pelo bot

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self.cfg.profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = await async_playwright().start()
        if self.cfg.browser_mode == "cdp":
            await self._start_cdp()
        else:
            await self._start_launch()
        # aceita diálogos nativos (ex.: "sair da página?") em todas as abas, inclusive a do formulário
        self.context.on("page", lambda p: p.on("dialog", lambda d: ensure_future(d.accept())))
        for p in self.context.pages:
            p.on("dialog", lambda d: ensure_future(d.accept()))
        log.info("Browser pronto (modo %s, perfil em %s)", self.cfg.browser_mode, self.cfg.profile_dir)

    # ------------------------------------------------------------------ modo cdp (Chrome normal)
    def _cdp_alive(self) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.cfg.cdp_port}/json/version", timeout=1) as r:
                return r.status == 200
        except Exception:  # noqa: BLE001
            return False

    async def _start_cdp(self) -> None:
        if not self._cdp_alive():
            binary = self._chrome_binary()
            if not binary:
                raise SystemExit("Não achei o Google Chrome. Instale o Chrome, defina chrome_path em EXTRA "
                                 "ou use EXTRA = {\"browser_mode\": \"launch\"}.")
            args = [binary, f"--remote-debugging-port={self.cfg.cdp_port}",
                    f"--user-data-dir={self.cfg.profile_dir}", "--no-first-run",
                    "--no-default-browser-check", "--window-size=1366,900"]
            if self.cfg.headless:
                args.append("--headless=new")
            log.info("Abrindo o Google Chrome normal (porta de depuração %d)", self.cfg.cdp_port)
            self._chrome = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(40):
                await asyncio.sleep(0.5)
                if self._cdp_alive():
                    break
            else:
                raise SystemExit(f"O Chrome não abriu a porta {self.cfg.cdp_port}. Feche janelas do Chrome que "
                                 "estejam usando a pasta browser_profile/ e rode de novo.")
        else:
            log.info("Chrome já aberto na porta %d; conectando.", self.cfg.cdp_port)
        self._browser = await self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{self.cfg.cdp_port}")
        self.context = self._browser.contexts[0] if self._browser.contexts else await self._browser.new_context()

    # ------------------------------------------------------------------ modo launch (Playwright)
    async def _start_launch(self) -> None:
        kwargs: dict = dict(
            user_data_dir=str(self.cfg.profile_dir),
            headless=self.cfg.headless,
            viewport={"width": 1366, "height": 860},
        )
        if self.cfg.chrome_path:
            kwargs["executable_path"] = self.cfg.chrome_path
        elif self.cfg.browser_channel:
            kwargs["channel"] = self.cfg.browser_channel     # "chrome" = Google Chrome instalado
        try:
            self.context = await self._pw.chromium.launch_persistent_context(**kwargs)
        except Exception as e:  # noqa: BLE001
            if "channel" not in kwargs:
                raise
            log.warning("Não abri o Google Chrome (%s). Usando o Chromium do Playwright.", str(e).splitlines()[0][:120])
            kwargs.pop("channel")
            self.context = await self._pw.chromium.launch_persistent_context(**kwargs)

    async def has_session(self) -> bool:
        """True se o perfil tem sessão do Indeed (só checa se o cookie existe)."""
        cookies = await self.context.cookies()
        return any(c["name"] in SESSION_COOKIES and c.get("value") and "indeed" in c.get("domain", "")
                   for c in cookies)

    async def ensure_login(self, force: bool = False) -> None:
        """Usa a sessão salva. Sem sessão: abre o login e espera você entrar na janela (até 10 min)."""
        if not force and await self.has_session():
            log.info("Sessão do Indeed encontrada no perfil — nenhum login necessário.")
            return
        if self.cfg.headless:
            raise SystemExit("Sem login salvo. Rode uma vez SEM --headless para entrar no Indeed.")
        if force:
            await self.context.clear_cookies(domain=re.compile(r"indeed\.com$"))

        page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        await page.goto(LOGIN_URL, wait_until="domcontentloaded")
        print("\n>> Sem login salvo. Entre no Indeed na janela do navegador (só desta vez). "
              "O bot continua sozinho assim que detectar o login...")
        deadline = time.monotonic() + LOGIN_TIMEOUT_S
        while time.monotonic() < deadline:
            if await self.has_session() and "/auth" not in page.url:
                await asyncio.sleep(3)          # deixa o Indeed terminar de gravar a sessão
                log.info("Login detectado e salvo no perfil.")
                return
            await asyncio.sleep(2)
        raise SystemExit("Tempo esgotado esperando o login (10 min).")

    # ------------------------------------------------------------------ verificação humana
    @staticmethod
    async def is_challenge(page) -> bool:
        try:
            info = await page.evaluate(CHALLENGE_JS)
        except Exception:  # noqa: BLE001 — página navegando
            return False
        if info["frame"] or CHALLENGE_TEXT_RX.search(info["text"]):
            return True
        # título de desafio + página quase vazia (ex.: "Just a moment...")
        return bool(CHALLENGE_TITLE_RX.search(info["title"]) and len(info["text"].strip()) < 300)

    async def wait_challenge(self, page) -> bool:
        """Se a página for uma verificação humana, pausa até você resolver (sem tentar burlar).

        Devolve True se o navegador foi REINICIADO (as páginas antigas deixam de valer)."""
        if not await self.is_challenge(page):
            return False
        if self.cfg.headless:
            raise SystemExit("O Indeed pediu verificação humana. Rode sem --headless e resolva na janela.")
        start = time.monotonic()
        await self._alert_user(page, first=True)
        timeout = self.cfg.verification_timeout
        manual_at = (start + self.cfg.verification_manual_after
                     if self.cfg.verification_manual_after and self.cfg.browser_mode != "cdp" else None)
        next_reminder = start + max(self.cfg.verification_reminder, 15)
        while not timeout or time.monotonic() < start + timeout:
            await asyncio.sleep(2)
            if not await self.is_challenge(page):
                mins = (time.monotonic() - start) / 60
                print(f"\n>> ✅ Verificação resolvida ({mins:.1f} min). O bot continuou sozinho.\n", flush=True)
                log.info("Verificação concluída; continuando.")
                await asyncio.sleep(2)
                return False
            if manual_at and time.monotonic() >= manual_at:
                await self.manual_verification(page.url)
                return True
            if time.monotonic() >= next_reminder:               # lembrete periódico
                await self._alert_user(page, first=False, waited=time.monotonic() - start)
                next_reminder = time.monotonic() + max(self.cfg.verification_reminder, 15)
        raise SystemExit(f"Verificação humana não resolvida em {timeout}s.")

    async def _alert_user(self, page, first: bool, waited: float = 0) -> None:
        """Avisa BEM claramente que você precisa agir: faixa no terminal, som, notificação do macOS
        e a janela do Chrome trazida para a frente. O bot fica PAUSADO (não encerra) até você resolver."""
        bar = "!" * 78
        if first:
            print(f"\n\a{bar}\n"
                  "!!  ⚠️  AÇÃO NECESSÁRIA: o Indeed/Cloudflare pediu uma VERIFICAÇÃO HUMANA.\n"
                  "!!  1) Vá até a janela do Google Chrome do bot (ela foi trazida para a frente).\n"
                  "!!  2) Marque 'Verify you are human' / resolva o desafio.\n"
                  "!!  O bot está PAUSADO (não foi encerrado) e continua sozinho assim que a página voltar.\n"
                  f"{bar}\n", flush=True)
        else:
            print(f"\a>> ⚠️  Ainda aguardando você resolver a verificação no Chrome "
                  f"({waited / 60:.0f} min). O bot segue pausado.", flush=True)
        try:
            await page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        if sys.platform == "darwin":
            msg = "Resolva a verificação humana na janela do Chrome. O bot está pausado esperando você."
            try:
                subprocess.Popen(["osascript", "-e",
                                  f'display notification "{msg}" with title "Indeed Bot: ação necessária" '
                                  'sound name "Glass"'],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:  # noqa: BLE001
                pass

    def _chrome_binary(self) -> str | None:
        if self.cfg.chrome_path:
            return self.cfg.chrome_path
        if sys.platform == "darwin" and Path(MAC_CHROME).exists():
            return MAC_CHROME
        for name in ("google-chrome", "google-chrome-stable", "chrome"):
            try:
                if subprocess.run(["which", name], capture_output=True).returncode == 0:
                    return name
            except Exception:  # noqa: BLE001
                pass
        return None

    async def manual_verification(self, url: str) -> None:
        """Fecha o navegador do bot e abre um Chrome NORMAL (sem automação) com o MESMO perfil.

        Você resolve a verificação lá e FECHA aquela janela; o bot reabre o navegador dele com o
        perfil atualizado. Nada é burlado: quem resolve é você, num navegador comum."""
        binary = self._chrome_binary()
        if not binary:
            raise SystemExit("A verificação não passa no navegador do bot e não achei o Google Chrome. "
                             "Instale o Chrome ou defina chrome_path em EXTRA.")
        await self.close()
        print("\n>> A verificação não passou no navegador do bot. Abri um Chrome NORMAL com o mesmo perfil.\n"
              "   1) Resolva a verificação nele (e confira se a lista de vagas aparece).\n"
              "   2) FECHE essa janela do Chrome (Cmd+Q). O bot continua sozinho.")
        proc = await asyncio.to_thread(
            subprocess.Popen,
            [binary, f"--user-data-dir={self.cfg.profile_dir}", "--no-first-run", url],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            await asyncio.to_thread(proc.wait, self.cfg.verification_timeout)
        except subprocess.TimeoutExpired:
            proc.terminate()
            raise SystemExit("Tempo esgotado esperando você fechar o Chrome da verificação.")
        await asyncio.sleep(2)                     # o Chrome libera o perfil
        log.info("Chrome manual fechado; reabrindo o navegador do bot.")
        await self.start()

    async def close(self) -> None:
        """Fecha tudo sem estourar erro se o navegador já foi fechado (ex.: Ctrl+C)."""
        try:
            if self._browser:
                await self._browser.close()          # cdp: só desconecta; o Chrome continua aberto
            elif self.context:
                await self.context.close()
        except Exception as e:  # noqa: BLE001
            log.debug("context.close: %s", e)
        if self._chrome and self._chrome.poll() is None:
            self._chrome.terminate()                 # fecha o Chrome que o próprio bot abriu
        self._chrome, self._browser = None, None
        try:
            if self._pw:
                await self._pw.stop()
        except Exception as e:  # noqa: BLE001
            log.debug("playwright.stop: %s", e)
        self.context, self._pw = None, None
