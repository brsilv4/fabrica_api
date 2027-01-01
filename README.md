# fabrica_api

API HTTP somente leitura que acompanha as 100 maiores criptomoedas, com dados do
CoinGecko, e calcula a correlação das 10 maiores com o Bitcoin. A spec completa está
em [docs/app_spec.md](docs/app_spec.md).

Pronto até aqui: a fundação, com `GET /health`, `GET /coins`, `GET /correlations` e as coletas do top 100,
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
CoinGecko a deixar fora da seleção para a correlação: moedas embrulhadas ou em staking e
ativos do mundo real tokenizados (crédito, fundos, títulos, ouro). A lista é fixa: um ativo
novo desse tipo precisa ser acrescentado à mão. O serviço lê o arquivo ao subir, com ou sem a chave; se ele estiver ausente ou
for inválido, o serviço não sobe.

## Rodar

```sh
.venv/bin/uvicorn --factory fabrica_api.app:create_app_from_env
```

Depois, abra <http://127.0.0.1:8000/health>. A documentação interativa fica em `/docs`.
Use um processo só (sem `--workers`): o estado fica em memória.

## Correlações

`GET /correlations?window=30` traz a correlação com o Bitcoin das moedas selecionadas
(as 10 maiores, sem o BTC, as stablecoins e os ids excluídos). `window` é a quantidade de
retornos diários: `30` (padrão, se omitido) ou `90`. Qualquer outro valor, inclusive
vazio, dá **422**, no formato de erro do FastAPI, mesmo sem dados. A rota responde só com
o que está em memória: não chama o CoinGecko.

Campos da resposta:

| Campo | O que é |
|---|---|
| `window` | A janela usada, `30` ou `90` |
| `coins` | As moedas da seleção, em ordem de valor de mercado, da maior para a menor |
| `updated_at` | Horário (UTC) da última busca de histórico bem-sucedida |
| `stale` | `true` se o top 100 tem mais de 3 × `REFRESH_SECONDS`, ou se o histórico tem mais de 3 dias |
| `attribution` | `Powered by CoinGecko` |

Campos de cada moeda:

| Campo | O que é |
|---|---|
| `rank` | Posição no CoinGecko, como em `/coins` |
| `id`, `symbol`, `name` | Identificação no CoinGecko |
| `correlation` | Coeficiente de Pearson dos retornos logarítmicos diários, de -1 a 1, ou `null` |
| `returns_used` | Quantidade de retornos usados no cálculo |
| `reason` | Por que `correlation` é `null`; `null` quando há correlação |

Uma moeda sem correlação continua na lista, com um destes valores em `reason`:

- `no_history`: o histórico da moeda ainda não foi obtido;
- `invalid_history`: o histórico tem um fechamento inválido;
- `insufficient_data`: menos de 80% dos retornos da janela (24 de 30, ou 72 de 90);
- `zero_variance`: uma das séries não varia na janela.

Sem dados para calcular, a resposta é **503**, com `{"detail": "…"}` e o primeiro motivo
que valer, nesta ordem:

1. `Chave ausente: defina a variável COINGECKO_API_KEY e reinicie.`
2. `Chave recusada pelo CoinGecko: confira a variável COINGECKO_API_KEY e reinicie.`
3. `Aguardando a primeira coleta do top 100.`
4. `Aguardando a primeira coleta da lista de stablecoins.`
5. `Aguardando a primeira coleta do histórico do BTC.`

Os motivos 1, 2 e 3 valem também para `GET /coins`, e em `/health` aparecem em `reason`,
com `status` `unavailable`. O motivo 2 vale quando a coleta do top 100 recebe HTTP 401
ou 403, mesmo já havendo dados; eles são mantidos e voltam a ser servidos após uma coleta
com sucesso. As stablecoins e os históricos não geram esse motivo.

Fora a chave recusada no top 100, depois das primeiras coletas um erro não gera 503: a
rota serve o último dado bom.

## Testar

```sh
.venv/bin/pytest -c pyproject.toml
```

Os testes não acessam a rede. Os comandos de lint, formatação e tipos estão no
[CLAUDE.md](CLAUDE.md).
