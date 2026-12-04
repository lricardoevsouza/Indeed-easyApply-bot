#!/usr/bin/env bash
# Instala tudo do zero (venv novo + dependências) e executa. É o ÚNICO comando que você precisa.
#   bash run.sh --dry-run --max 2      teste sem enviar nada
#   bash run.sh                        execução real
#   bash run.sh qa "Você tem experiência com Java?" --options "Sim | Não" --debug     testa só o Ollama
set -euo pipefail
cd "$(dirname "$0")"
PY=${PYTHON:-python3}

"$PY" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null || {
  echo "ERRO: precisa de Python 3.11+ (encontrei: $($PY --version 2>&1)). Instale e rode: PYTHON=python3.12 bash run.sh"; exit 1; }
[ -f meu_config.py ] || { echo "ERRO: falta o meu_config.py nesta pasta. Copie o exemplo do README."; exit 1; }

# 1) ambiente virtual NOVO — criado na 1ª execução e ativado automaticamente
if [ ! -d .venv ]; then
  echo ">> Criando ambiente virtual novo (.venv)"
  "$PY" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

# 2) instalação das dependências (na 1ª execução desta pasta)
if [ ! -f .venv/.instalado ]; then
  echo ">> Instalando dependências do zero"
  pip install -U pip
  pip install -r requirements.txt
  python -m playwright install chromium
  touch .venv/.instalado
fi

# 3) Ollama no ar? (só avisa)
curl -fsS --max-time 3 http://localhost:11434/api/tags >/dev/null 2>&1 \
  || echo "AVISO: o Ollama não respondeu em localhost:11434. Abra o app do Ollama antes de rodar."

# 4) executa
if [ "${1:-}" = "qa" ]; then shift; exec python ollama_qa.py "$@"; fi
exec python main.py "$@"
