# fabrica_api: spec do produto

Situação: **aprovada pelo operador em 30/12/2026 (Gate A0)**; regra 4 da seleção ampliada em 31/12/2026. Mudança só por PR aprovado por ele.

## O que é

API HTTP em Python e FastAPI que acompanha as 100 maiores criptomoedas por valor de mercado, com dados do CoinGecko, e calcula a correlação das 10 maiores com o Bitcoin. Uso pessoal, somente leitura, um usuário.

## Fonte dos dados

- API oficial do CoinGecko, plano Demo (gratuito). Nunca a leitura das páginas do site.
- Chave lida da variável `COINGECKO_API_KEY`, enviada no cabeçalho `x-cg-demo-api-key`. Nunca em log, resposta ou repositório.
- Cota do plano: 10.000 chamadas por mês e 100 por minuto.

| Coleta | Endpoint | Frequência | Chamadas em 31 dias |
|---|---|---|---|
| Top 100 | `/coins/markets` | a cada 5 minutos | 8.928 |
| Lista de stablecoins | `/coins/markets` com a categoria de stablecoins | 1 por dia | 31 |
| Histórico diário do BTC e das 10 moedas | `/coins/{id}/market_chart` | 1 por dia | 341 |
| **Total** | | | **9.300** |

"Tempo real" aqui significa preço com até cerca de 5 minutos de atraso, mais o cache do CoinGecko. O intervalo é configurável (`REFRESH_SECONDS`, padrão 300).

## Regras

### Seleção das 10 moedas

1. Partir do top 100 em ordem de valor de mercado, em USD.
2. Retirar o BTC, que é a referência (a correlação dele consigo mesmo é sempre 1).
3. Retirar as stablecoins, pela categoria do CoinGecko, não por lista escrita à mão nem por preço perto de 1 dólar.
4. Retirar, por uma lista de ids em arquivo de configuração:
   - versões embrulhadas ou em staking de outra moeda (WBTC, stETH e semelhantes);
   - ativos do mundo real tokenizados (crédito, fundos, títulos, ouro), como `figure-heloc`. Referência para montar a lista: categoria `tokenized-products` do CoinGecko. Não usar `real-world-assets-rwa`, que inclui moedas comuns, como Chainlink e Stellar.
5. Ficar com as 10 primeiras.

Se a lista de stablecoins nunca tiver sido obtida, a correlação responde como indisponível. Nunca calcula sem o filtro.

### Correlação

- Coeficiente de Pearson entre os **retornos logarítmicos diários** da moeda e do BTC. Não entre preços: duas séries que apenas sobem juntas pareceriam correlacionadas.
- Fechamento diário às 00:00 UTC. O ponto parcial do dia corrente é descartado.
- Janelas de 30 e 90 retornos. Padrão: 30.
- As séries são alinhadas por data. Dia ausente em uma delas não é preenchido; só entram retornos entre dias consecutivos presentes nas duas.
- Com menos de 80% dos retornos da janela, ou com variância zero, o resultado é `null` com o motivo. Nunca zero.

A correlação muda uma vez por dia; preço e posição no ranking mudam a cada coleta. Moeda que entra no top 10 durante o dia tem o histórico buscado nesse momento.

## Endpoints

| Rota | Resposta |
|---|---|
| `GET /coins` | As 100 moedas: posição, id, símbolo, nome, preço em USD, valor de mercado, variação em 24 h, se é stablecoin |
| `GET /correlations?window=30` | As 10 moedas com a correlação, a quantidade de retornos usados e o motivo quando for `null`. `window` aceita 30 ou 90; outro valor dá 422 |
| `GET /health` | Situação do serviço, horário da última coleta de cada tipo e último erro, sem segredos |

- `/coins` e `/correlations` trazem `updated_at`, `stale` e a atribuição "Powered by CoinGecko".
- Requisição de cliente nunca dispara chamada ao CoinGecko: a resposta sai do que está em memória.
- Antes da primeira coleta: 503.

## Falhas

- CoinGecko fora do ar: serve o último dado bom, com `stale: true` após 3 intervalos sem coleta.
- 429 ou 5xx: nova tentativa com espera crescente, respeitando `Retry-After`. Sem laço apertado, porque erro também conta no limite por minuto.
- Chave ausente ou recusada: o serviço sobe, `/health` explica e as demais rotas dão 503.

## Técnica

- Python 3.14, FastAPI, cliente HTTP assíncrono, tipos verificados. Poucas dependências, com versões travadas.
- Estado em memória, um processo só, sem banco.
- **Os testes não acessam a rede.** O CoinGecko é substituído por respostas gravadas; relógio e espera são injetados.
- O cálculo de correlação é função pura, testada contra valores conhecidos.
- Entrega com `Dockerfile`. Roda na máquina do operador ou em outro servidor, não na VPS da fábrica.

## Fora do escopo

Interface web, login, banco de dados, WebSocket, outras referências além do BTC, alertas, recomendação de compra ou venda.

## Mapa de épicos

1. **Fundação:** estrutura, `/health`, configuração, testes, lint e tipos.
2. **Coleta:** cliente do CoinGecko, atualização periódica, falhas, `GET /coins`.
3. **Seleção:** stablecoins, embrulhadas, as 10 moedas.
4. **Correlação:** históricos, cálculo, `GET /correlations`.
5. **Acabamento:** `Dockerfile`, documentação de uso.

## A confirmar com a chave em mãos

- Id exato da categoria de stablecoins.
- Se `interval=daily` funciona no plano Demo. Se não, 90 dias vêm por hora e o app reduz a um ponto por dia.
