# fabrica_api

API HTTP somente leitura que acompanha as 100 maiores criptomoedas, com dados do
CoinGecko, e calcula a correlação das 10 maiores com o Bitcoin. A spec completa está
em [docs/app_spec.md](docs/app_spec.md).

Pronto até aqui: a fundação, com `GET /health`, `GET /coins` e as coletas do top 100,
das stablecoins e dos históricos diários. Com a
chave definida, o serviço busca o top 100 em segundo plano e `/health` passa a `ok`;
depois espera `REFRESH_SECONDS` e busca de novo, até ser encerrado. Se uma busca falhar,
`last_error` diz o motivo, os últimos dados bons são mantidos e a próxima tentativa vem
após o intervalo. Isso vale também para um erro inesperado: `last_error` fica
`top 100: erro inesperado` e o log (stderr) traz o tipo da exceção e a pilha, sem a
mensagem.

As stablecoins são coletadas em outra tarefa, independente da do top 100: logo na
subida e depois uma vez por dia, sem usar `REFRESH_SECONDS`. Após uma falha, a nova
tentativa vem em 1 h, dobrando até 24 h, e os dados anteriores são mantidos. O horário
da última coleta sai em `last_collections.stablecoins` no `/health`, e o erro em
`last_error`, como `stablecoins: …` (depois do erro do top 100, separados por `; `), sem
mudar o `status`. Depois da primeira coleta bem-sucedida, `is_stablecoin` em `/coins`
passa de `null` a `true` ou `false`.

Os históricos diários são coletados em uma terceira tarefa, que não segura as outras
duas. Ela não tem temporizador próprio: roda quando uma coleta do top 100 ou das
stablecoins termina, com ou sem falha, e só se já houver o top 100 e a lista de
stablecoins. Busca, uma moeda por vez, o histórico do BTC e o das moedas selecionadas
para a correlação (as 10 maiores, sem stablecoins nem ids excluídos) que ainda não têm
o fechamento do dia (UTC). A falha de uma moeda não impede as outras; a nova tentativa
espera 1 h, dobrando até 24 h, e só acontece quando chega um aviso depois desse prazo.
Os erros de histórico também saem em `last_error` no `/health`, depois dos do top 100 e
das stablecoins, em ordem de id e separados por `; `, sem mudar o `status`. A cada
rodada, são apagados os erros de moedas que saíram da seleção (o do BTC fica sempre). O
horário da última busca de histórico bem-sucedida sai em `last_collections.histories`.
Os históricos ficam só em memória: os fechamentos não aparecem em rota alguma.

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
| `REFRESH_SECONDS` | `300` | Intervalo entre as coletas do top 100, em segundos inteiros, contado do fim de uma coleta ao início da seguinte. Valor inválido impede o serviço de subir. Abaixo de uns 280 s, a cota mensal do plano Demo não basta |

As variáveis são lidas do ambiente do processo; nenhum arquivo `.env` é carregado.

O arquivo [fabrica_api/excluded_ids.json](fabrica_api/excluded_ids.json) lista os ids do
CoinGecko de moedas embrulhadas ou em staking, a deixar fora da seleção para a
correlação. O serviço lê o arquivo ao subir, com ou sem a chave; se ele estiver ausente ou
for inválido, o serviço não sobe.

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
