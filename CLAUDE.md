# fabrica_api: guia para agentes

## O produto

API HTTP somente leitura, para um único usuário, que acompanha as 100 maiores
criptomoedas (dados do CoinGecko) e calcula a correlação das 10 maiores com o Bitcoin.

A fonte da verdade é `docs/app_spec.md`. Leia a seção da sua tarefa antes de começar.
**Não altere a spec**: ela só muda por PR aprovado pelo operador. Se a tarefa e a spec
discordarem, siga a spec e diga isso na resposta.

Pronto: épico 1 (fundação). Coleta, seleção, correlação e `Dockerfile` ainda não
existem. Ao concluir um épico, atualize esta linha, o mapa abaixo e o README.

## Mapa

| Caminho | O que é |
|---|---|
| `fabrica_api/app.py` | Monta o FastAPI. `create_app` recebe tudo pronto; `create_app_from_env` é a entrada do uvicorn |
| `fabrica_api/config.py` | `Settings` e a validação das variáveis de ambiente |
| `fabrica_api/state.py` | `CollectionState`: o que a coleta escreve e as rotas leem |
| `fabrica_api/health.py` | Modelos e montagem da resposta de `/health` |
| `tests/` | Um arquivo de teste por módulo ou rota |
| `conftest.py` (raiz) | Trava de rede de todos os testes. Não altere |
| `pyproject.toml` | Só configuração de ruff, mypy e pytest. Não altere; não há dependências aqui |
| `requirements*.in` | Dependências diretas, editadas à mão |
| `requirements*.txt` | Locks com hashes, gerados. Nunca edite à mão |

O projeto não é um pacote instalável: os comandos rodam da raiz do repositório, e é
assim que `import fabrica_api` funciona.

Fixtures compartilhadas novas vão em `tests/conftest.py` (crie quando precisar), não
no `conftest.py` da raiz.

## Comandos

Sempre a partir da raiz. São os mesmos que a fábrica usa para verificar um commit.

```sh
# instalar (o único que precisa de rede)
python3 -m venv --clear .venv && .venv/bin/pip install --disable-pip-version-check --only-binary :all: --require-hashes -r requirements-dev.txt

# conferir
.venv/bin/ruff format --config pyproject.toml --check .
.venv/bin/ruff check --config pyproject.toml .
.venv/bin/mypy --config-file pyproject.toml
.venv/bin/pytest -c pyproject.toml

# corrigir formatação e o que o lint souber corrigir
.venv/bin/ruff format --config pyproject.toml .
.venv/bin/ruff check --config pyproject.toml --fix .

# um teste só
.venv/bin/pytest -c pyproject.toml tests/test_health.py -k without_key

# rodar o serviço
.venv/bin/uvicorn --factory fabrica_api.app:create_app_from_env
```

Os quatro comandos de conferência precisam passar em cada commit.

### Mudar dependências

Precisa de rede e de autorização na tarefa. Edite o `.in` e gere os dois locks, nesta
ordem, porque o de desenvolvimento inclui o de execução:

```sh
.venv/bin/pip-compile --generate-hashes --strip-extras --output-file=requirements.txt requirements.in
.venv/bin/pip-compile --generate-hashes --strip-extras --allow-unsafe --output-file=requirements-dev.txt requirements-dev.in
```

- Sem `--allow-unsafe`, o lock de desenvolvimento sai sem `pip` e `setuptools`, e a
  instalação com hashes falha.
- O `pip-compile` mantém as versões já travadas. Para subir uma, acrescente
  `--upgrade-package nome` aos dois comandos.
- Só entram pacotes com wheel: o ambiente não tem compilador.

O cliente HTTP assíncrono de que a coleta precisa (`httpx2`) já está instalado.

## Convenções

### Idioma

Identificadores, rotas e campos JSON em inglês. Comentários, docstrings, mensagens ao
usuário, documentação e commits em português.

### Dependências entram por parâmetro

Nada de estado global nem leitura de ambiente espalhada. `create_app` recebe o que usa,
e as rotas são funções internas que enxergam esses parâmetros:

```python
def create_app(settings: Settings, state: CollectionState) -> FastAPI:
    app = FastAPI(title="fabrica_api")

    @app.get("/health")
    async def health() -> Health:
        return build_health(settings, state)

    return app
```

A rota só delega; a lógica fica em função comum, no módulo do assunto. Relógio, espera
e cliente HTTP seguem a mesma regra quando chegarem: parâmetros, nunca `datetime.now()`
ou `asyncio.sleep()` chamados direto no meio da lógica.

### Configuração

Variável nova: campo em `Settings`, leitura em `Settings.from_env`, teste em
`tests/test_config.py` e linha na tabela do README. Não crie arquivos `.env*`, nem de
exemplo.

`from_env` recebe um `Mapping`, então o teste passa um `dict` e não mexe no ambiente:

```python
settings = Settings.from_env({"REFRESH_SECONDS": "600"})
```

Valor inválido levanta `ConfigError` e o serviço não sobe. A chave ausente é a exceção:
a spec manda subir e explicar em `/health`.

### Respostas

Modelos Pydantic, com o tipo de retorno anotado na rota (é dele que o FastAPI tira o
esquema). Quando um valor é `null` por um motivo, o motivo vai em um campo ao lado, como
`reason` em `Health`. Nunca troque `null` por zero ou texto vazio.

### Datas

Sempre com fuso, em UTC: `datetime(2026, 12, 31, tzinfo=UTC)`. O lint recusa datas sem
fuso, e os modelos usam `AwareDatetime`, que também recusa.

### Tipos

`mypy --strict`, testes incluídos. JSON do CoinGecko deve virar modelo Pydantic na
entrada, em vez de circular como `Any`. `type: ignore` e `noqa` só com o código da regra
e um comentário com a razão.

### Testes

O nome diz o comportamento (`test_without_key_the_service_is_up_and_explains`).
Teste pela borda pública: rota ou função pública, não função com `_`.

### Escopo

Só o que a tarefa pede. Sem módulo vazio "para depois", sem parâmetro que ninguém usa.
A seção "Fora do escopo" da spec vale como proibição.

## Como testar sem rede

A trava em `conftest.py` derruba qualquer teste que tente resolver um nome ou abrir uma
conexão, até em `127.0.0.1`. Não a contorne: se ela disparou, falta substituir algo.

**Rotas:** `TestClient` conversa com a aplicação em memória, sem socket. Monte o estado
que interessa e chame:

```python
state = CollectionState()
client = TestClient(create_app(WITH_KEY, state))
state.markets_at = datetime(2026, 12, 31, 12, 5, tzinfo=UTC)

assert client.get("/health").json()["status"] == "ok"
```

**CoinGecko:** use `httpx2.MockTransport`, que troca só o transporte e deixa testar URL,
cabeçalhos, status e `Retry-After`:

```python
def reply(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(429, headers={"Retry-After": "7"})


client = httpx2.AsyncClient(transport=httpx2.MockTransport(reply))
```

**Funções assíncronas:** marque com `@pytest.mark.anyio`; o plugin já vem com o `anyio`.
Não instale `pytest-asyncio`. Exemplo em `tests/test_network_block.py`.

**Tempo:** nenhum teste espera de verdade. Injete um relógio e uma espera falsos.

**Chave:** use sempre `"chave-falsa"`. Nunca uma chave real, nem em resposta gravada.

## Armadilhas

- **É `httpx2`, não `httpx`.** O `TestClient` do Starlette pede `httpx2` e avisa que
  `httpx` está obsoleto. A API é quase a mesma; o import e o nome do pacote mudam.
- **Aviso é erro nos testes** (`filterwarnings = ["error"]`). Corrija a causa: um
  cliente que não foi fechado ou uma corrotina sem `await` costuma aparecer assim.
- **`TestClient(app)` sem `with` não executa o `lifespan`.** É bom para testar rotas
  sem disparar tarefas de fundo. Para testar a inicialização, use
  `with TestClient(app) as client:`.
- **Altere os campos do estado, não troque o objeto.** As rotas guardam a referência
  recebida em `create_app`; um `CollectionState` novo não seria visto por elas.
- **A chave é `SecretStr`.** Só chame `get_secret_value()` ao montar o cabeçalho
  `x-cg-demo-api-key`. Não registre cabeçalhos da requisição em log.
- **`last_error` sai em `/health` como está.** Escreva uma mensagem própria e curta
  ("top 100: HTTP 503"), não o texto cru de uma exceção.
- **`/health` responde 200 mesmo com `unavailable`.** Ele diz a situação dos dados; o
  503 da spec é para `/coins` e `/correlations`.
- **`status` ainda não conhece todas as falhas.** Hoje só trata chave ausente e falta da
  primeira coleta do top 100. A chave recusada pelo CoinGecko (épico 2) precisa entrar
  em `_unavailable_reason`.
- **`REFRESH_SECONDS` ainda não é usado por ninguém.** É lido e validado; quem o consome
  é a coleta periódica do épico 2.
- **A cota é apertada.** O uso previsto é 9.300 das 10.000 chamadas por mês. Tentativa
  repetida conta; não acrescente chamada que a spec não prevê.
- **Um processo só.** Com `--workers`, cada processo teria seu estado e sua coleta, e a
  cota estouraria.
- **O ruff também confere os blocos `python` dos arquivos `.md`**, inclusive deste.

## Git

- Commits pequenos, com mensagem em português que diz o que mudou.
- `/.factory/` é da fábrica e nunca vai para o Git.
- Não crie nem altere `.github`, `.claude`, `.mcp.json` nem `.env*`.
