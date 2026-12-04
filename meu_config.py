"""SEU ARQUIVO DE CONFIGURAÇÃO — edite SÓ este arquivo, antes de rodar."""

# Termo de busca. É colocado onde estiver {term} na SEARCH_URL (espaços viram "+" sozinhos).
SEARCH_TERM = "Java"

# País da vaga. É enviado ao modelo em TODA pergunta ("Job location country: X") para ele usar o
# bloco [COUNTRY: X] do Modelfile (o que muda por país); o resto vem do [GENERAL].
# Vazio ("") = descobre pelo domínio da SEARCH_URL (br.indeed.com -> Brazil, th -> Thailand, hk -> Hong Kong).
# Use o nome em inglês, igual ao do bloco no Modelfile. Países sem bloco usam só o [GENERAL].
JOB_COUNTRY = "Brazil"

# URL da busca do Indeed. Faça a busca no site com os filtros que quiser, copie a URL e troque o valor de q= por {term}.
# Filtros na query string: q=termo, l=local, fromage=dias, radius=km, sc=filtros do Indeed (remoto, tipo etc.)

#Brazil
SEARCH_URL = "https://br.indeed.com/jobs?q={term}&l=Brasil&fromage=14&sc=0kf%3Aattr%28DSQF7%29%3B&iafilter=1"

#Thailand
#SEARCH_URL = "https://th.indeed.com/jobs?q={term}&l=Thailand&fromage=14&iafilter=1"

#Hong kong
#SEARCH_URL = "https://hk.indeed.com/jobs?q={term}&l=Hong+Kong&fromage=14&iafilter=1"

# Pula a vaga se o TÍTULO contiver alguma destas palavras/expressões (só o título é verificado).
# Não diferencia maiúsculas/minúsculas nem acentos, e casa a palavra inteira ("Jr" não casa com "Jrs").
SKIP_TITLE_WORDS = [
     "Estágio",
     " Jr",
     "Júnior",
     "Pleno",
     " Pl",
     "SAP",
     "SalesForce",
     ".NET",
     "Android",
     "TOPAZ",
     "Python"
]

# Pula a vaga se o nome da EMPRESA for exatamente um destes (sem diferenciar maiúsculas/minúsculas e acentos).
SKIP_COMPANIES = [
     "CI&T",
     "Crossing hurdles",
]

# Se tiver palavras, o TÍTULO da vaga precisa conter PELO MENOS UMA delas; senão a vaga é pulada.
# Vazio ([]) = não filtra nada. Mesma regra de comparação: sem maiúsculas/acentos, palavra inteira.
REQUIRE_TITLE_WORDS = ["Java", "Backend", "Back End", "Back-end", "Software Engineer", "Fullstack", "Full-stack", "Desenvolvedor", "Desenvolvedora"]

# Qualquer outro campo do Config (veja config.py). Exemplos:
EXTRA = {
    # "max_applications": 25,           # limite de candidaturas por execução
    # "max_pages": 5,                   # páginas de resultados
    # "qa_model": "llama-job-bot",      # modelo que responde as perguntas
    # "card_selector": "div.job_seen_beacon",   # só se a detecção automática dos cards falhar
    # "browser_channel": None,          # None = Chromium do Playwright em vez do Google Chrome
}
