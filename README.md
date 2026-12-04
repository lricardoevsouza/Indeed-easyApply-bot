# Indeed Apply Bot (Playwright + Ollama)

Candidata-se automaticamente às vagas do **Indeed** que têm o botão **"Candidatar-se com o Indeed"**.

- **O código navega** (Playwright): abre as vagas, o formulário, lê as perguntas e escreve as respostas.
- **O Ollama só responde perguntas**: recebe apenas o texto da pergunta e as opções. Nunca vê a página.
- Usa o **currículo que já está na sua conta do Indeed**. Nunca faz upload.
- Não sobrescreve o que o Indeed já preencheu (nome, e-mail, telefone, cidade...).

## Passo a passo

### 1. Requisitos
- Python **3.11+**
- [Ollama](https://ollama.com) instalado e **aberto**
- Google Chrome (recomendado: o Indeed confia mais nele que no Chromium)

### 2. Clonar o repositório
```bash
git clone <url-deste-repositorio> Indeed-easyApply-bot
cd Indeed-easyApply-bot
```

### 3. Baixar o modelo base
```bash
ollama pull qwen3.5:9b
```

### 4. Criar o seu Modelfile
```bash
cp Modelfile.sample Modelfile
```
Abra o `Modelfile` e troque cada campo `[example.*]` (`[example.nome]`, `[example.telefone]`,
`[example.pretensao_salarial_clt]`...) pelos seus dados. No topo do arquivo, antes do `FROM`, há
comentários `# example.campo = [...]` com valores de exemplo de cada campo (fora do `SYSTEM`, o modelo não os vê). É desse arquivo que o Ollama tira as respostas
das perguntas dos formulários. O exemplo é só um ponto de partida: pode alterar o texto por inteiro.

O `Modelfile` tem duas partes:
- **`[GENERAL]`**: todos os seus dados e respostas padrão (perfil, habilidades, formação, salário
  internacional, visto, aviso prévio, telefone...). Vale sempre, a não ser que o país tenha a mesma informação.
- **Por país** (`[COUNTRY: Brazil]`, `[COUNTRY: Hong Kong]`...): **só o que muda** naquele país, como salário
  e moeda, visto/autorização de trabalho, presencial, aviso prévio e telefone. O modelo procura primeiro no
  bloco do país e, se não achar, usa o `[GENERAL]`. Países sem bloco usam só o `[GENERAL]`.

O país decide o **conteúdo** da resposta; a pergunta decide o **idioma**: pergunta em português é respondida
em português, em qualquer outro idioma é respondida em inglês.

O bot envia o país em toda pergunta (`Job location country: X`; veja `JOB_COUNTRY` no passo 6).
O `Modelfile` está no `.gitignore`, então seus dados não vão para o Git.

> Se você já usa o bot do LinkedIn, o modelo `llama-job-bot` é o mesmo: pule os passos 3 a 5.

### 5. Criar o modelo no Ollama
```bash
ollama create llama-job-bot -f Modelfile
```
Repita este comando **sempre** que alterar o `Modelfile`.

### 6. Configurar a busca (`meu_config.py`)
1. Faça a busca no [Indeed](https://br.indeed.com) com os filtros que quiser.
2. Copie a URL da barra de endereço.
3. Cole em `SEARCH_URL` e troque o valor de `q=` por `{term}`. Coloque o termo em `SEARCH_TERM`.

```python
SEARCH_TERM = "Desenvolvedor Java"
SEARCH_URL = "https://br.indeed.com/jobs?q={term}&l=Brasil&fromage=14&iafilter=1"
EXTRA = {"max_applications": 25}
```

Os filtros de busca vêm da URL; o bot só muda o `start=` para paginar. Além disso, no `meu_config.py`:

```python
SKIP_TITLE_WORDS = ["Estágio", "SAP"]      # pula se o TÍTULO contiver uma delas (palavra inteira)
SKIP_COMPANIES = ["Empresa X"]             # pula se a EMPRESA for exatamente uma delas
REQUIRE_TITLE_WORDS = ["Java", "Backend"]  # se preenchida, o TÍTULO precisa ter ao menos uma ([] = não filtra)
```
Maiúsculas/minúsculas e acentos não importam (`"junior"` pula "Júnior"). A vaga pulada não é aberta.

```python
JOB_COUNTRY = ""     # país da vaga, enviado ao modelo em toda pergunta ("" = descobre pela SEARCH_URL)
```
Com `JOB_COUNTRY` vazio, o país vem do domínio da busca: `br.indeed.com` → Brazil, `th.indeed.com` → Thailand,
`hk.indeed.com` → Hong Kong, `jp.indeed.com` → Japan. Use o mesmo nome (em inglês) do bloco `[COUNTRY: ...]`
do seu `Modelfile` (sem bloco próprio, vale o `[GENERAL]`). O cache de respostas é separado por país.

| Parâmetro | O que faz | Exemplo |
|---|---|---|
| `q` | termo de busca (use `{term}`) | `q={term}` |
| `l` | local | `l=São Paulo, SP` ou `l=Brasil` |
| `fromage` | publicadas nos últimos N dias | `fromage=7` |
| `radius` | raio em km a partir do local | `radius=25` |
| `iafilter` | **só vagas com "Candidatar-se com o Indeed"** (as únicas em que o bot se candidata): mantenha sempre | `iafilter=1` |
| `sc` | filtros do Indeed (remoto, tipo de vaga etc.) — copie da URL após aplicar o filtro no site | `sc=0kf%3Aattr(DSQF7)%3B` |
| `start` | paginação (o bot controla sozinho) | `start=10` |

Outros campos do `EXTRA` estão em [config.py](config.py) (ex.: `max_pages`, `max_applications`,
`delay_between_jobs`, `card_selector`, `browser_mode`, `cdp_port`).

### 7. Rodar
Primeiro um teste, **sem enviar nada** (para em "Enviar candidatura"; se aparecer uma verificação humana
dentro do formulário, o dry-run para ali sem esperar você, porque resolvê-la pode concluir o envio):
```bash
bash run.sh --dry-run --max 2
```
Depois, para valer:
```bash
bash run.sh
```
- A 1ª execução cria o `.venv` e instala tudo sozinha.
- Na 1ª execução abre a tela de login do Indeed: **entre na sua conta na janela** (só desta vez).
  O login fica salvo em `browser_profile/`. O bot nunca lê nem guarda e-mail, senha ou cookies.
- O bot abre o seu **Google Chrome normal** (não o Chrome "controlado por software de teste") e o controla
  pela porta de depuração 9222. Assim a Cloudflare do Indeed trata a janela como um navegador comum.
  Não use essa janela para outras coisas enquanto o bot roda.
- Se aparecer uma **verificação humana** da Cloudflare ("Verify you are human"), inclusive ao enviar a
  candidatura, o bot **pausa sem encerrar** e avisa com destaque: faixa "AÇÃO NECESSÁRIA" no terminal, som,
  notificação do macOS e a janela do Chrome trazida para a frente (o aviso se repete a cada minuto).
  Resolva na janela e o bot continua sozinho. Ajuste em `EXTRA`: `verification_reminder` (s entre avisos)
  e `verification_timeout` (0 = espera sem limite).
- Se der erro de porta ocupada, feche as janelas do Chrome abertas com a pasta `browser_profile/` e rode de novo.

Testar só o Ollama:
```bash
bash run.sh qa "Quantos anos de experiência com Java?" --type number --debug
bash run.sh qa "Você fala inglês?" --options "Sim | Não" --debug
bash run.sh qa "What is your expected salary?" --country "Hong Kong" --debug   # testa outro país
```

### 8. Resultados
| Arquivo | Conteúdo |
|---|---|
| `data/jobs.json` | cada vaga tratada e o status (`applied`, `skipped`, `needs_review`, `failed`). Evita reaplicar; as `failed` são tentadas de novo. |
| `data/qa_log.jsonl` | cada pergunta, a resposta, o país e se veio do `cache`, do `ollama` ou de uma `regra` fixa |
| `data/answers_cache.json` | respostas já dadas (apague uma linha para o modelo responder de novo) |
| `data/debug/` | screenshot e HTML (com dados pessoais mascarados) quando algo falha |

**Status:** `applied` enviada · `skipped` sem Indeed Apply, vai para o site da empresa ou o Indeed avisou que você não atende a um requisito obrigatório ("you don't meet these employer requirements") ·
`needs_review` pergunta obrigatória sem resposta · `failed` erro/travou · `dry_run` teste.
