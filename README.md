# fabrica_api

API HTTP somente leitura que acompanha as 100 maiores criptomoedas, com dados do
CoinGecko, e calcula a correlação das 10 maiores com o Bitcoin. A spec completa está
em [docs/app_spec.md](docs/app_spec.md).

Pronto até aqui: a fundação, com `GET /health`. Ainda não há coleta de dados, então
`/health` responde `unavailable` mesmo com a chave definida.

## Instalar

Requer Python 3.14.

```sh
python3 -m venv --clear .venv
.venv/bin/pip install --only-binary :all: --require-hashes -r requirements-dev.txt
```

## Configurar

| Variável | Padrão | Para que serve |
|---|---|---|
| `COINGECKO_API_KEY` | nenhum | Chave do plano Demo do CoinGecko. Sem ela o serviço sobe e `/health` explica o que falta |
| `REFRESH_SECONDS` | `300` | Intervalo entre as coletas do top 100, em segundos inteiros. Valor inválido impede o serviço de subir. Abaixo de uns 280 s, a cota mensal do plano Demo não basta |

As variáveis são lidas do ambiente do processo; nenhum arquivo é carregado.

## Rodar

```sh
.venv/bin/uvicorn --factory fabrica_api.app:create_app_from_env
```

Depois, abra <http://127.0.0.1:8000/health>. A documentação interativa fica em `/docs`.
Use um processo só (sem `--workers`): o estado fica em memória.

## Testar

```sh
.venv/bin/pytest -c pyproject.toml
```

Os testes não acessam a rede. Os comandos de lint, formatação e tipos estão no
[CLAUDE.md](CLAUDE.md).
