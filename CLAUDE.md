> # REGRA ZERO — NUNCA CHUTE NADA
>
> Endereço, porta, nome de campo, nome de tabela, versão, caminho de arquivo,
> parâmetro de API, comando de terceiro: **verifique antes de usar**. Ler o
> código, consultar o banco, bater na URL e ver o que responde custa segundos;
> um chute custa o tempo de quem depende do resultado, e o erro chega disfarçado
> de "quase certo".
>
> O que já aconteceu por chute, neste conjunto de projetos:
>
> * `api.meuplano.solar` — na época (antes de 17/10/2026) era inventado: não existia, e o login do TermoVision morria
>   em `getaddrinfo failed` DEPOIS de a pessoa já ter autorizado no site. O endereço real de então
>   (`meuplano.up.railway.app`) estava escrito no repositório. Hoje é o contrário: com a saída do Railway (commit
>   `1e695a9`, 17/10/2026), `api.meuplano.solar` é o padrão de `meuplano_api_url` em `bff/app/core/config.py`, e o
>   endereço do Railway é o histórico. A lição é a mesma: confira no código, não na memória.
> * O comando do RealityScan, escrito de memória: faltava um argumento
>   obrigatório, e a falha só aparecia no fim, após horas de reconstrução.
> * "0 erros de tipo" repetido a tarde inteira rodando um comando que não
>   checava arquivo nenhum. O certo era `npm run typecheck`.
>
> Não sabendo, a resposta é **"vou verificar"** — nunca a versão plausível.
> Verificado, diga como verificou.

# CLAUDE.md — Gestão Solar

Guia para qualquer assistente de IA que trabalhe neste repositório. Descreve o que existe
**de fato no código**, não o que está planejado. Quando código e este arquivo divergirem, o
código vence — e este arquivo deve ser atualizado.

> ⚠️ **O projeto ESTÁ em produção** (Coolify da KingHost desde 22/10/2026, `api.gestao.solar`; ver
> "Desde 22/10/2026 a produção é o COOLIFY"). Há usuários e dados reais: push na `main` publica sozinho e a
> migration roda no banco de produção na subida da API. Mudança grande (dropar tabela, reescrever tela) pede o
> mesmo cuidado de qualquer produção. Continue validando tecnicamente: `tsc --noEmit`, lint, a migration aplica.

---

## REGRA 0 — todo dado vem da API ou do banco. Sem exceção.

**É explicitamente PROIBIDO** exibir qualquer dado que não tenha vindo (a) de uma resposta
da API — meuWatt ou meuPlano, via BFF — ou (b) do banco do Gestão Solar, que é a fonte das
partes que só existem aqui, como o financeiro.

Está proibido, e não há caso de uso que justifique:

- array de exemplo, fixture, seed ou `MOCK_*` alimentando tela;
- valor literal de negócio no JSX (nome de usina, potência, tensão, coordenada, percentual
  de referência, tarifa, contagem de equipamento);
- série, curva ou barra gerada em código (`Math.random`, senoide, LCG, "distribuir o total");
- número derivado de outro e apresentado como medição independente (`medido × 0,98x`
  rotulado como leitura de medidor);
- default de configuração exibido como se fosse propriedade do equipamento;
- **`?? 0` / `|| 0` num campo que vai à tela.**

**Ausência não é zero.** Zero é medição — usina parada gerou 0 kWh, e isso é verdade. Campo
que a API não devolveu é `null`, e a tela mostra **"—"** ou **"sem dados"**. Trocar um pelo
outro faz o dono da usina ler "não medimos" como "não gerou", que é o erro mais caro que
este app pode cometer.

**Ponto sem leitura não vira barra rasteira.** Ele não entra na série; o espaço fica vazio.

**Corolário do dado morto:** linha no banco que aponta para upstream inexistente é fantasma
— a usina aparece na lista e todas as telas dela vêm vazias. Vínculo em `gs_plant_links`
tem de casar com uma usina real (`mw_plant_slug` no meuWatt, `mp_usina_id` no meuPlano); ter
só um dos dois é legítimo, ter nenhum não é.

---

## 1. O que é

App mobile para o **proprietário de usina solar fotovoltaica**. É a camada simples por cima
de dois produtos que já existem e são de outros repositórios:

- **meuWatt** (`C:\dev\meuWatt` — `mw-api` + `mw-fe`) — monitoramento de geração.
- **meuPlano** (`C:\dev\meuPlano`) — gestão de manutenção (O&M).

Idioma do produto e da UI: **português do Brasil**.

**Glossário (não confundir):**

- **Gestão Solar** — este repositório. O app do dono da usina.
- **meuWatt** — plataforma de monitoramento. Consumida via API, não é este projeto.
- **meuPlano** — plataforma de manutenção. Consumida via API, não é este projeto.
- **BFF** — o backend deste projeto (`bff/`). Agrega os dois upstreams e hospeda o
  financeiro de mensalidades, que não existe em nenhum dos dois.

---

## 2. Estrutura

Monorepo com cinco aplicações:

```
Gestao Solar/            ← o repositório Git é aqui, na raiz
├── bff/          BACK  — FastAPI. A API, e só a API. Agrega mw-api + meuPlano, gera PDF
├── painel/       FRONT — React + Vite servido por nginx. O gestor (time interno)
├── portal/       FRONT — React + Vite servido por nginx. O cliente, no navegador
├── app/          APP   — Expo / React Native. O dono da usina, no celular
├── whatsapp/     BACK  — FastAPI. Gateway do WhatsApp: recebe da Meta e envia pela Meta.
│                 O pacote Python chama-se `gateway`, NUNCA `app` (ver §6)
├── testes-ia/    banco de perguntas do bot contra a IA real (`testar.sh`, `rodar.py`, `banco.json`)
├── dev.ps1       sobe back + painel + portal (e, sob demanda, o aplicativo)
├── COMO_CONTINUAR.md   retrato de 16/09/2026 (histórico; o código vence)
└── docs/         ARQUITETURA · CONTRATO_API · TELAS · DECISAO_IDENTIDADE · PROMPT_DESIGNER
                  entre sistemas: CONTRATO_SISTEMAS · CONTRATO_PASSE · CONTRATO_FICHAS (fichas dos
                  dispositivos, fase 6) · USINA_NASCE_NO_GS (GS = cadastro mestre) · MULTIEMPRESA ·
                  CADASTRO_UNICO_EQUIPAMENTOS (plano de 03/12/2026, não implementado)
                  por assunto: BAIXAR_DADOS (exportação .xlsx: `api/v1/exportacao.py`, tela
                  `/usinas/:id/energia/dados` do portal) · LIVRO_DO_BOT · PLANO_ASSISTENTE_GS ·
                  PLANO_WHATSAPP_* · ROTEIRO_DE_TESTES · PENDENCIAS_GABRIEL
```

**São aplicações independentes, não um monolito em pastas.** Cada uma tem seu deploy: desde
22/10/2026 são apps separados no Coolify da KingHost, cada um construído do `Dockerfile` da sua
pasta (a pasta `painel/` gera dois apps, um por `PORTAO`), e push na `main` publica sozinho; o app
vai para as lojas via EAS. A tabela dos apps e endereços está em "Desde 22/10/2026 a produção é o
COOLIFY da KingHost", mais abaixo; a tabela do Railway no [`README.md`](README.md#deploy) e os
`railway.json` de cada pasta são históricos.

O **Talk Solar** (o mensageiro da equipe) morou aqui entre 04 e 11/09/2026 e **voltou para o repositório do meuPlano**, que é de quem ele é: a ferramenta é do corpo técnico, aparece em Ferramentas → Talk Solar, e a integração inteira já vivia lá. Ver `meuPlano/talksolar/`.

Consequências que o código carrega, e que não devem ser "simplificadas" de volta:

- **A API não serve tela.** Já serviu o painel em `/painel`; não serve mais. Um deploy de
  tela não reinicia o processo que atende o aplicativo de ninguém.
- **Toda chamada do painel e do portal é origem cruzada.** Daí `GS_CORS_ORIGENS`, com lista
  explícita — nunca `*`, porque as respostas carregam sessão. **Front que sobe sem a origem
  dele nessa lista abre em tela branca**: o erro fica no console do navegador e nada no
  servidor acusa. Em produção, `ENVIRONMENT=production` desliga o regex de localhost, que é
  a rede de segurança do desenvolvimento — não há a que recorrer.
- **O endereço da API não é compilado no bundle.** Vem de `API_URL` em tempo de execução (o
  `entrypoint.sh` de cada front escreve `config.js`), para o mesmo artefato servir qualquer
  ambiente.
- **As fontes moram no front** (`painel/public/fontes/`, `portal/public/fontes/`), que é
  quem as usa.

O `bff/` continua sendo o único que fala com os upstreams **em nome do app e do portal**:
nenhum dos dois conhece o endereço do meuWatt ou do meuPlano.

**Painel, portal e app repetem a mesma camada, e não há lugar compartilhado.** Não existe
workspace nem pacote comum: `portal/src/lib/api.ts` é uma reescrita do
`painel/src/lib/api.ts` (o cabeçalho de lá lista as diferenças deliberadas) e as fontes
estão duplicadas byte a byte. As divergências já começaram — o portal roda a regra 0 dentro
do `build` e o painel não. Ao corrigir defeito nessa camada, procure os irmãos antes de dar
o trabalho por encerrado.

**O painel são duas portas (o mesmo bundle, `PORTAO`), no modelo do dono (23/10/2026):**

- **adm-gs (plataforma)** — os clientes da plataforma são as EMPRESAS de O&M, e as empresas
  têm USUÁRIOS. Menu: **Empresas** (entrada; ao abrir uma, os usuários dela — gerentes,
  técnicos e donos —, as usinas e as últimas mensagens do bot), **Usuários** (o inverso:
  todo mundo, com a(s) empresa(s) de cada um, a equipe da plataforma marcada), **Usinas**
  (inventário por empresa, só leitura), **Log do bot**, **Registro de acessos**, e em Sistema WhatsApp, Rotas e
  Diagnóstico. ⛔ **O adm não tem token** (regra do dono): não há tela de conexão da
  plataforma nem de token de cliente aqui; da pessoa só se vê SE ela tem o token dela. O
  cliente nasce DENTRO da empresa (não existe mais "Novo cliente" solto, que criava órfão).
- **oem-gs (gerente da O&M)** — vê um passo abaixo: só os usuários e as usinas da empresa
  dele. Menu: Usinas, **Proprietárias** (as donas das usinas), Usuários (cadastro puxado do
  meuPlano, token de cada pessoa, usinas, senha), **Bot do WhatsApp** (por pessoa: celular,
  token dela e as partes meuWatt/meuPlano/helper), **Meu WhatsApp** (o WhatsApp pessoal de
  quem está logado), **Automações**, **Registro de acessos**, Conexões (a conta DA EMPRESA
  nos produtos) e Vínculos. O técnico entra por esta mesma porta (`escopo=tecnico`) e o menu
  dele é só Meu WhatsApp (`MENU_TECNICO` em `painel/src/shell/Layout.tsx`).

**Um usuário em mais de uma empresa** (`gs_usuario_empresas`, como o `enterprise_employees`
do meuWatt): a conta tem a empresa de ORIGEM (`gs_users.empresa_id`, quem cuida de senha,
celular, tokens e bot) e pode ser também de outras, com o mesmo papel. As duas empresas a
listam (`services/empresas.contas_da_empresa`); a outra só concede as usinas DELA
(`clientes.definir_usinas(..., empresa_id=)`, que não toca nas da origem). O gerente de duas
empresas troca no oem-gs (`POST /api/sessao/empresa` → token com a claim `empresa`, conferida
a cada requisição por `gestor_empresa_atual`; `empresas.empresa_exigida` lê a empresa da
SESSÃO). Limite conhecido: o dono em duas empresas SEM token próprio lê, no aplicativo, com a
conta da empresa de origem — a usina da outra só tem dado com o token dele.

**O portal é o mesmo cliente, no navegador.** Mesma conta e mesmo login do app
(`POST /api/v1/auth/login`, com `apelido` e `senha`) — o BFF é que recusa a sessão de
painel nas rotas de cliente, porque ela carrega `escopo: "painel"`. Cada front guarda a
sessão sob a sua própria chave no `localStorage` (`gs_painel_sessao`, `gs_portal_sessao`),
para as duas conviverem no mesmo navegador sem uma derrubar a outra.

Leia [`docs/ARQUITETURA.md`](docs/ARQUITETURA.md) antes de mexer em qualquer coisa — é lá
que está o desenho, o modelo de autenticação e o mapa de qual dado vem de onde.

---

## 3. Como rodar

O caminho normal é o `dev.ps1` da raiz, que sobe cada parte na própria janela:

```powershell
.\dev.ps1 -Instalar    # primeira vez: venv, dependências, migrations
.\dev.ps1              # back + painel + portal
.\dev.ps1 -App         # + aplicativo (Expo)
```

**Cada porta é de um dono, e nenhuma se repete.** Porta ocupada não dá erro claro: o
segundo servidor recusa subir, ou — pior — quem chama encontra o programa errado atendendo
no endereço certo.

| Porta | Quem | Onde está escrito |
|---|---|---|
| **8100** | back (API) · Swagger em `/docs` | `dev.ps1`, `Dockerfile` |
| **5180** | painel (gestor) | `painel/vite.config.ts` |
| **5181** | portal (cliente) | `portal/vite.config.ts` |
| **8081** | Metro, do Expo | padrão do Expo |
| **8120** | gateway do WhatsApp (`whatsapp/`) — padrão do contêiner quando `PORT` não vem; o `dev.ps1` não o sobe | `whatsapp/Dockerfile` |

A 8110 era do Talk Solar, que voltou para o repositório do meuPlano (11/09/2026); não é mais
porta deste repositório.

Em desenvolvimento os fronts chamam a API por **proxy do Vite**, não por CORS — a origem
fica a mesma e o caminho exercitado é o mesmo de produção (`/api/painel/...` no painel,
`/api/v1/...` no portal). Para reproduzir produção de verdade, `docker build` na pasta e
rodar com `API_URL` e `GS_CORS_ORIGENS`.

À mão, se precisar de uma parte só:

```powershell
# bff/ — o PYTHONPATH é obrigatório: os módulos são importados como `app.*`
$env:PYTHONPATH = "$PWD"
.\venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8100
.\venv\Scripts\python.exe -m pytest
.\venv\Scripts\python.exe -m alembic upgrade head

# painel/ · portal/ · app/
npm run dev  ·  npm start  ·  npm run check  ·  npx tsc --noEmit
```

⚠ **No Windows, rode a suíte com `$env:PYTHONUTF8 = "1"`.** Três testes leem o código e o `docs/LIVRO_DO_BOT.md` com
`read_text()` sem `encoding` (`test_assistente_whatsapp.py`, `test_diagnostico.py`); sem a variável o Python usa cp1252
e eles falham por causa dos acentos, o que parece defeito do branch e não é. A suíte inteira leva uns 10 minutos: rode
o arquivo de teste da mudança primeiro e a suíte toda antes do push.

**O gateway (`whatsapp/`) não sobe pelo `dev.ps1`.** À mão, de dentro de `whatsapp/`:
`python -m uvicorn gateway.main:app --port 8120` e `python -m pytest` (pacote `gateway`, não `app`; as variáveis vêm de
`whatsapp/.env`, modelo em `.env.example`).

**Scripts de operação do BFF** (`bff/scripts/`, rodados de dentro de `bff/`): `criar_gestor.py <apelido> "<Nome>"` cria
a primeira conta de um ambiente novo (o painel não tem cadastro aberto; a senha é pedida no terminal ou vem de
`GS_SENHA`); `smoke.py [email-do-dono]` confere as credenciais de serviço (e, com o e-mail, o escopo daquele
proprietário) contra os sistemas de verdade; `conferir_exportacao.py` e `conferir_relatorio_mensal.py` conferem o
"Baixar dados" e o relatório mensal contra o upstream real. `dar_acesso.py` dá acesso a uma pessoa às usinas em TODOS os sistemas de uma vez (GS, meuWatt, meuPlano, meuGuarda, helper; só leitura, `--atuacao` dá a senha; sem e-mail; idempotente; roda DENTRO do contêiner da API, o comando está no cabeçalho do script; o Renan, 18/12/2026: "vai ser frequente, precisaria ter isso mapeado"). `conferir_entrada_sem_login.py` confere, num Chromium sem tela, o padrão de
entrada pelo GS nos sistemas (`docs/CONTRATO_PASSE.md` §2c: nada de tela de login ao vir do GS). Nenhum deles é teste automatizado: todos batem em API de
verdade.

O banco é um **Postgres próprio na KingHost desde 09/12/2026** (contêiner `gestaosolar-db`, postgres:17, fora do
Coolify, rede `coolify`, apelido `gestaosolar-db:5432`; sem porta na internet), configurado em `bff/.env` (não
versionado; modelo em `.env.example`). ⛔ **Na VM srvclaude NÃO existe `.env`** (regra do Renan, 09/12/2026: "não
quero env, é tudo cofre"): as variáveis do BFF moram no item `.env Gestao Solar/Gestao-Solar/bff/.env` do cofre, e
tudo roda por `cofre com "<item>" <comando>` (ex.: `cd bff && cofre com ".env Gestao Solar/Gestao-Solar/bff/.env" env
PYTHONPATH=. venv/bin/python …`); a suíte de testes não precisa dele. A `DATABASE_URL` de lá chega ao banco pelo túnel
`gestaosolar-db-tunel.service` (`127.0.0.1:54332`): **é a produção**, o que se grava daqui vale. Mudou um valor,
edite o item no cofre; nunca recrie o arquivo. Credenciais:
`/root/.segredos/gestaosolar-db-kinghost` (e no cofre). Backup: `gestaosolar-backup-banco.timer` na srvclaude (a cada 6 h,
cifrado com age, `/root/backups/gestaosolar-banco/` da srvclaude). O Supabase BR (`heqlrgoyzeibnsbdrrwb`, de 04/11 a 09/12)
ficou CONGELADO, sem gravação, como volta (`gestaosolar-supabase-acordado.timer` lê uma vez por dia para ele não pausar).
API e gateway usam a URL direta (sem pooler), inclusive o `DATABASE_URL_MIGRACAO` do gateway.

- A senha vai **url-encoded** na `DATABASE_URL` (`#` → `%23`), senão chega truncada.
- Histórico do Supabase: lá a porta era a **5432** (session pooler), não a 6543 (o transaction pooler não mantém a
  sessão entre comandos e o Alembic precisa disso).

---

## 4. Stack

**BFF:** Python 3.12+ · FastAPI · SQLAlchemy 2 · Pydantic v2 · Alembic · httpx (clientes dos
upstreams) · Playwright (Chromium headless para PDF) · PostgreSQL 17 (próprio, na KingHost).

**App:** Expo SDK 57 · React Native 0.86 · expo-router · zustand · TanStack Query 5 · axios ·
expo-secure-store · expo-notifications · react-native-webview · expo-updates.

---

## 5. Regras de trabalho

### O dado vem dos upstreams, a regra mora no BFF

O app **nunca** fala direto com a mw-api nem com o meuPlano. Tudo passa pelo BFF, que
autoriza, agrega e traduz. Se uma tela precisa de um dado novo, o caminho é: endpoint no
BFF → cliente do upstream em `bff/app/clients/` → tela.

### O vocabulário é traduzido UMA vez, no BFF — e cada coisa tem UM nome

Duas telas que traduzem por conta própria acabam discordando, e o cliente vê duas verdades
sobre o mesmo fato. Foi o que aconteceu na integração do portal (04/09/2026):

- **a mesma OS com três identidades.** `OrdemOut.numero` vinha de `container_numero`, que é o
  número do **contrato** — o drawer da pendência imprimia "OS #665", a lista chamava a mesma
  ordem de "OS 1016" e o cabeçalho do relatório escrevia "CONTRATO #665". O campo passou a se
  chamar `contrato_numero`, e a OS se identifica pelo `id`, que é o único número que ela tem
  no meuPlano;
- **código de banco na tela.** A aba Ordens traduzia a classificação com uma função própria e
  a de Relatórios imprimia `SERVICOS_ADICIONAIS`, com underscore. O cronograma mostrava
  `INSPECAO`, `ensaio` e `6/MONTH`. A tradução desceu para `manutencao.py`, onde já moram
  `SITUACAO` e `PARECER`, e sai pronta em `classificacao`, `categoria` e `periodicidade` —
  com o código cru ao lado (`*_codigo`) para auditoria, no mesmo par de `situacao`/`status`.

Regra: **rótulo que o cliente lê é dado da API.** A tela nunca monta o texto a partir do
código, e um mapa de tradução no front é dívida a mover para cá.

### Quem entra é o apelido, não o e-mail

A identidade de uma conta é o `apelido` (`gs_users.apelido`, único). O e-mail é contato —
opcional, não único — e serve para achar a conta da pessoa no meuWatt e no meuPlano.

O motivo é concreto e não deve ser desfeito por parecer estranho: **a mesma pessoa pode
ter duas contas aqui**, com poderes diferentes — foi assim que `renanmarquezini` (gestor
do sistema) e `renan.marquezini` (dono de usina) conviveram até 28/09/2026, quando o dono
juntou tudo numa conta só. A regra não caiu com o exemplo: dois clientes DIFERENTES podem
compartilhar o mesmo e-mail (sócios, casal, o contador de dois), e com o e-mail como chave
o segundo seria recusado como duplicado. Quem precisa de papéis separados hoje tem o
agrupamento de `gs_pessoas` — ver [`docs/MULTIEMPRESA.md`](docs/MULTIEMPRESA.md) §3.7.

Três consequências:

- Validação e normalização em `bff/app/core/apelido.py`, num lugar só. O front sugere
  (`sugerir` em `painel/src/features/empresas/Empresa.tsx`), o servidor decide.
- `svc.criar` recusa e-mail repetido **entre clientes** — dois clientes com o mesmo e-mail
  são quase sempre o mesmo cadastrado duas vezes. Cliente e gestor podem dividi-lo.
- A senha provisória é entregue com o apelido, nunca com o e-mail: mandar o e-mail junto
  convida o cliente a tentar entrar com ele, que é exatamente o que não funciona.

### Tela nova do painel nasce com uma ÁREA, nos dois lados

Quem do staff abre qual tela é `gs_painel_acessos`, uma linha por par (pessoa, área). O
catálogo mora em `bff/app/services/areas_painel.py`, a guarda é `exige_area` em
`core/security.py`, e quem concede é adm-gs → **Usuários** (só administrador).

Ao criar tela de painel, três lugares mudam juntos, e faltar um é silencioso:

- a **área no catálogo** do BFF — sem ela, `exige_area` estoura na importação, que é
  deliberado: uma área digitada errada seria uma porta que nem o administrador abre;
- a **guarda em cada rota** daquela tela (`Depends(EXIGE_X)`), no lugar de `gestor_atual`;
- o **item do menu** com a mesma chave, em `painel/src/shell/Layout.tsx`, e o `SoArea` na
  rota do `App.tsx`. Área no servidor sem item no menu é acesso concedido que não aparece.

Duas regras do desenho, que não devem ser "simplificadas":

- **Administrador abre tudo por perfil, e não tem linha gravada.** Se ele dependesse de
  concessão, um clique errado trancaria o painel para todo mundo e a saída seria linha de
  comando.
- **Usuários não é uma área concedível.** Continua em `administrador_atual`.
  Conceder "mexer em quem administra" a quem não administra é conceder tudo: a pessoa se
  promove a administrador no primeiro clique.

O front é conforto — esconde o que a conta não abre e explica o que falta. Quem decide é o
servidor, que confere a área a cada requisição.

### Toda rota de upstream entra no catálogo da sonda

`bff/app/services/sonda.py` lista as rotas do meuWatt e do meuPlano de que este sistema
depende, e o adm-gs (Rotas → *Sondar*) exercita uma a uma com a conexão da EMPRESA escolhida
(a plataforma não tem token).

Ao adicionar uma chamada em `bff/app/clients/`, **adicione a rota ao catálogo**. Sem isso
ela vira ponto cego: quebra num deploy do produto de origem e ninguém sabe até um cliente
reclamar de tela vazia. Há um teste que compara o catálogo com o código dos clientes.

Duas regras do catálogo:

- **A sonda só lê.** Rota com efeito colateral (gerar PDF, abrir conversa no assistente)
  entra com `sonda=False` e o motivo escrito — declarada e não chamada. Omitir daria a
  impressão de que a lista está completa.
- **Ordem é funcional.** As rotas que capturam parâmetro (`/plants` devolve o slug) vêm
  antes das que o consomem. Quem depende de um parâmetro que não apareceu é reportada
  como *pulada*, jamais como falha — ela não falhou, não foi chamada.

### Autorização é do BFF, não do app

O BFF lê os upstreams com um **token pessoal** por produto — o gerente cola o da EMPRESA em
oem-gs → Conexões e o de cada PESSOA em oem-gs → Usuários/Bot — e filtra pelo escopo
capturado no login (`gs_user_plant_access`). Nunca confie num `plant_id` que veio do
cliente sem checar contra o escopo do usuário.

O token vale exatamente o que a conta de quem o gerou vale: se aquela pessoa não enxerga
uma usina no produto de origem, o Gestão Solar também não. Detalhe do desenho — formato,
validação, revogação — em [`docs/DECISAO_IDENTIDADE.md`](docs/DECISAO_IDENTIDADE.md) § 2b;
contrato das rotas em [`docs/CONTRATO_API.md`](docs/CONTRATO_API.md).

Três coisas a respeitar ao mexer nisso:

- **O formato é acordo de três repositórios** (`bff/app/core/tokens_produto.py` e os dois
  produtos). Mudá-lo em um lado exige mudar nos outros — os testes falham em vermelho se
  divergir, e é para isso que existem.
- **Verificar antes de gravar.** `integracoes.salvar_token` só persiste depois de o token
  passar por formato, identidade e alcance. Gravar primeiro e testar depois deixaria o
  gestor com a conexão nova quebrada *e* a antiga perdida.
- **Desconectar não é revogar.** Remover o token no painel só faz o BFF parar de usá-lo;
  ele continua válido no produto de origem, e é lá que a porta se fecha.

A conta de serviço com senha (`usuario_servico`/`senha_cifrada`) é o caminho **antigo**:
segue funcionando para o que já está gravado, mas a tela não oferece mais criar assim, e
conectar por token apaga a senha guardada.

### Usina existe em três formatos, e os três aparecem

O inventário de usinas (`services/conciliacao.montar` + Painel → Usinas) trata igualmente:
nos dois produtos, só no meuWatt, e **só no meuPlano**. O terceiro caso é comum —
manutenção contratada sem monitoramento — e a primeira versão da tela o omitia por
percorrer apenas o meuWatt procurando par. Onze das dezessete usinas reais eram invisíveis.

Duas regras que não devem ser "simplificadas":

- **Existir num produto ≠ estar no aplicativo.** `PlantLink.ativo` é o interruptor, e ele
  é do gestor. Só uma usina ligada pode ser concedida a um cliente. Desligar preserva
  vínculos e concessões; apagar é recusado enquanto houver cliente com ela.
- **Usina não casada aparece duas vezes, uma em cada grupo.** O sistema não *sabe* que são
  a mesma; esconder uma delas seria decidir no lugar de quem decide. O que se oferece é o
  apontamento (`par_provavel_*`) e o botão que casa as duas.

**E a micro usina, que não é um quarto formato.** `PlantLink.mw_micro_plant_id` casa uma
usina daqui (que existe no meuWatt e/ou no meuPlano) com uma micro usina do MICRO do
meuWatt — usinas dos portais dos fabricantes (Solis, Canadian, TSUN). Serve a UMA coisa: o
motor avisar **usina parada** dela (`motor._coletar_parada_micro`, tipo `parada`). É a
segunda leitura com credencial de serviço, e pelo mesmo motivo do catálogo: o MICRO só é
legível por administrador no meuWatt, nenhum token de cliente o enxerga. Se a conta de
serviço não for admin lá, a sonda pinta `mw.micro_*` de vermelho e o aviso cala.

### A empresa de O&M é o inquilino, e o recorte tem UM dono

Desde 28/09/2026 o sistema é multiempresa. O desenho inteiro — camadas, portões, migração
e os perigos — está em [`docs/MULTIEMPRESA.md`](docs/MULTIEMPRESA.md); o que não pode ser
esquecido ao mexer em qualquer consulta é isto:

- **Toda consulta que toca dado de empresa passa por `services/empresas.no_escopo`.** Uma
  que esqueça funciona perfeitamente em desenvolvimento, onde só existe uma empresa, e
  entrega o dado do vizinho no dia em que entra a segunda. Não dá erro, não dá log.
- **`empresa_id` nulo é conta da PLATAFORMA, nunca "todas as empresas".** Quem decide o
  alcance é o perfil, e o nulo é lido num lugar só — o mesmo módulo.
- **O prefixo diz de quem é a rota:** `/api/painel/*` é da plataforma, `/api/empresa/*` é
  do gerente da O&M, `/api/tecnico/*` é do técnico da O&M (sessão `escopo=tecnico`, guarda
  `tecnico_atual`; entra pelo oem-gs; as rotas do "Meu WhatsApp" em `api/v1/tecnico.py` usam `pessoa_do_oem` e
  aceitam também a sessão do gerente) e `/api/v1/*` é do dono de usina. O token de um portão é recusado nos
  outros, e a claim `escopo` é testada por PRESENÇA — portão novo nasce recusado.
- **Nenhuma rota de `/api/empresa/*` aceita `empresa_id` de quem chama.** O recorte sai da
  sessão. Parâmetro de empresa numa rota de empresa é a definição de vazamento.
- **Autenticar é uma coisa só:** `POST /api/painel/entrar` emite o token do portão certo
  conforme o perfil. Não nasce uma segunda porta de login.
- **Uma conta é um PAPEL; a pessoa é o agrupamento.** `gs_pessoas` junta as contas do mesmo
  humano (gestor da plataforma, gerente da O&M, dono de usina) só para a troca de papel
  sem sair e entrar — ela **não carrega poder**, e nenhuma guarda a consulta. A sessão
  continua sendo de uma conta, com um perfil e um escopo. **Descer é livre; subir para a
  plataforma pede a senha**: sem isso, uma sessão de app roubada viraria sessão de
  administrador sem ninguém saber nenhuma senha (`services/pessoas.py`).
- **A empresa daqui não é um terceiro cadastro: é o VÍNCULO.** O meuWatt tem
  `enterprises` e o meuPlano tem `tenants`, independentes um do outro — dá para contratar
  só a manutenção. `gs_empresas.mw_enterprise_id` e `.mp_tenant_id` dizem que as duas são
  a mesma, como `gs_plant_links` faz com usina. Empresa sem nenhum dos dois é fantasma.
- **Quem CASA a empresa com a do meuWatt/meuPlano é o gerente dela, não a plataforma.** A
  plataforma cadastra empresa e usuário e **vê tudo**, mas não tem token nos produtos —
  montar a lista com a credencial de serviço mostraria a carteira de quem a gerou. Por isso
  `/api/empresa/vinculos*`, com a empresa saindo da SESSÃO.
- **O cliente NÃO precisa de conta nos produtos.** O dono de usina costuma não ter, e
  exigir um token dele tornaria impossível cadastrar quem só existe aqui. `token_do_cliente`
  usa o dele quando houver e cai no da EMPRESA que o atende; nunca no da plataforma. O que
  ele vê continua sendo o concedido (`gs_user_plant_access`) — o token só diz com que
  credencial a leitura acontece, nunca o que ela devolve.
- **Cada empresa tem a conta DELA no meuWatt e no meuPlano, e a plataforma não tem
  nenhuma** (regra do dono, 23/10/2026: "adm não tem token"). `integracoes.obter` devolve
  só a linha da empresa — sem ela, não há leitura (o atalho para a credencial da plataforma
  acabou junto com a credencial; a migração `a8e4f2c61b90` limpou o token da linha sem
  empresa). O endereço dos produtos vem da configuração (`MEUWATT_API_URL`,
  `MEUPLANO_API_URL`). O MICRO (só admin lê no meuWatt) é lido com a conta da empresa dona
  da usina (`integracoes.micro_alertas_das_usinas`). O token de cada CLIENTE é dele.

#### O que a revisão de 30/09/2026 corrigiu, e não pode voltar

Cinco leituras independentes do código (becos, invariantes, isolamento, contrato
front×back e adversarial de autorização) acharam os mesmos pontos por caminhos diferentes.
Os testes de `tests/test_escalada_e_isolamento.py` são um por achado.

- ⛔ **Conta da PLATAFORMA não se administra pelo portão da empresa.** Conferir
  `empresa_id` não basta: `PUT /api/painel/empresas/{id}/carteira` gravava empresa em
  qualquer conta marcada, inclusive administrador — e aí `PATCH /api/empresa/usuarios/{id}`
  trocava a senha dele e o gerente entrava no painel da plataforma. Toda rota de
  `/api/empresa/*` que recebe id de conta passa por `_conta_da_empresa`, que recusa
  `pessoas.DA_PLATAFORMA` com **404 sem nome**. Em 24/10/2026 a `carteira` (e o
  `PUT /gerente/{apelido}`, o `POST /gerente` e o `/contas-livres`) SAÍRAM: nenhuma tela as
  usava, e elas furavam a trava do último gerente. Gente entra na empresa só pelas rotas de
  `/usuarios`; há um teste que falha se alguma delas voltar.
- ⛔ **Desativar a empresa PARA a leitura, em todos os portões.** A conferência de
  `Empresa.ativa` mora em `core/security.py` (`_empresa_ativa`), chamada por
  `usuario_atual` e `gestor_empresa_atual` — ali passam todas as requisições
  autenticadas, inclusive as de token emitido antes da desativação. Antes só
  `painel.entrar` conferia, e `auth.login` emitia token de app de 30 dias para a mesma
  conta: desativar escondia o botão e não parava nada.
- **Usina SEM dono deixou de existir** (migration `a1b4e7c20d36`). A herdada que uma
  empresa já concede é ADOTADA por ela ao salvar; a que ninguém dela recebe continua 404
  sem nome. A frase "Esta usina ainda não é da sua empresa" foi apagada do código: ela
  aparecia no clique mais comum da tela e mandava "trazer em Usinas", onde a usina não
  estava — o catálogo sai do upstream, e uma herdada só do meuPlano não tem `mw_slug`.
- **Concessão a GERENTE foi apagada e é recusada.** Ele vê a carteira da empresa por ser
  gerente; a concessão era o caminho por onde a herdada chegava à tela dele.
- **Identificador do corpo é conferido contra o SEU token** (`_o_seu_token_enxerga`), e só
  quando ENTRA — renomear, ligar e desligar não pagam ida ao upstream, e um produto fora
  do ar não trava o gerente. Sem isso, um `mw_slug` digitado à mão ocupava o identificador
  da usina de outra empresa, que passava a receber "já pertence a outra empresa" ao trazer
  a própria.
- **`integracoes.listar` recebe a empresa.** Era `select(Integracao)` inteiro chaveado por
  produto: a última linha vencia por acaso, e o aplicativo de um cliente da empresa A lia
  o estado da ponte da B. Numa listagem, a trava do atalho vira "não configurada" em vez
  de derrubar a tela.
- **A tela de Conexões não entrega QUEM gerou a credencial da plataforma** — nome, e-mail
  e prefixo são identidade de outra conta. O estado, sim: é o que a empresa precisa saber.
- **Modal de concessão: UM só.** A tela de Clientes tinha uma segunda cópia que abria com
  tudo desmarcado e gravava a lista vazia — a gravação é substituição total, então o
  primeiro "Salvar" revogava todas as usinas do cliente. Hoje a tela de Clientes da
  empresa não existe mais (`/minha-empresa/clientes` redireciona para Usuários) e a concessão mora
  só em `UsinasDoUsuario` (`painel/src/features/empresa/Usuarios.tsx`), que carrega o que a pessoa
  já recebe antes de desenhar.
- **Cliente criado pelo painel da plataforma nasce com a empresa que o atende.** Sem ela a
  conta é órfã: nenhum gerente a enxerga e as telas dela vêm vazias para sempre.

### Mudança no prompt ou nas ferramentas do bot passa pelo banco de perguntas

A IA escolhe a ferramenta lendo texto (o prompt `_sistema` e a descrição de cada ferramenta), e a suíte usa uma IA de
mentira: ela não vê a escolha. Em 29/10/2026, "nunca escreva uma senha" fez a IA recusar a senha do cadeado sem
perguntar ao meuPlano, e o cadastro de pessoas levou "Cadastre o eletricista Thiago" para conta de acesso. Por isso,
antes de publicar mudança em `assistente*.py`: `testes-ia/testar.sh --banco` (IA REAL e banco da produção, com o
código desta pasta; nada vai ao WhatsApp nem ao Log do bot) tem de dar tudo certo. O banco (`testes-ia/banco.json`) é
feito dos casos REAIS do Log do bot; o terminal `testes` (Haiku, pasta `Gestao Solar/Testes`) colhe os novos todo
dia (`--colher`) e roda o banco contra o que está no ar.

**Fora da VM do Renan o `testar.sh` não roda** (ele entra na KingHost com `/root/.ssh/kinghost_ed25519`). Da máquina do
Gabriel o banco vai pela **bancada** (`http://10.200.20.32:8092`, pela VPN, Basic auth do cofre):
`POST /api/testes {ref, banco, frases}` roda o branch publicado, `GET /api/trabalhos` traz o resultado. Limites de
27/11/2026 (fato operacional dessa data): o banco inteiro só **3 vezes por dia** e a rodada por frases leva até 20
frases, então ataque os casos por frases e guarde o banco inteiro para o fim. A bancada só mostra o fim do log (o
resultado chega quando a rodada termina); por isso o `rodar.py` repete no fim a lista das erradas. A regra: mudança em
`assistente*.py` só vai à main depois do banco inteiro no branch.

### O conector do Claude é UM só, aqui, e lê o que o bot lê (17/11/2026)

O dono: "E se fizer isso como se fosse mcp do gestao solar ai fica um so para todos sistemas. Igual é o bot hoje".
`https://api.gestao.solar/mcp` (`bff/app/api/v1/mcp.py`): a pessoa conecta no Claude dela e entra com a conta do GS
(página daqui, OAuth + PKCE; token `gs_mcp_…`, 90 dias, só o hash em `gs_mcp_tokens`). Lê os produtos que o bot
responde a ela (`User.bot_ativo`: liberado pelo gerente E com o token próprio), repassando ao `/mcp` de cada produto
com o token PESSOAL dela; as ferramentas ganham o prefixo do SERVIÇO (`monitoramento_` / `manutencao_` / `termovision_`), e o texto de lá
perde o nome do produto (`_sem_marca`; regra do vocabulário do cliente). A lista de cada produto mora lá
(no meuWatt, o gate `tests/test_mcp_cobertura.py` do mw-api): aqui não se copia ferramenta. Só consulta; ação segue no
bot. Produto novo no conector = linha em `SERVICOS` + o `/mcp` dele aceitando o token pessoal. A exceção é o
TermoVision (24/11/2026), que não tem token: entra em `SERVICOS` com produto `None`, vale para quem
`assistente_termovision.disponivel` e a consulta vai com a sessão da pessoa pela asserção
(`assistente_termovision.ClienteMcp`); o conector só lista e só roda as ferramentas de leitura de lá (`so_le`), o que
muda algo segue no bot, com o Sim. O meuGuarda ("quero
conector do meuguarda também, nesse do GS") não tem conector próprio: as LEITURAS do bot moram em `MEUGUARDA`
(estado e alarmes abertos, eventos de um período, a foto de agora como imagem), com o acesso ao meuGuarda; o link ao
vivo fica de fora (abre a câmera sem login).

### A IA do app GS meuWatt (14/12/2026)

`POST /api/v1/app/meuwatt/perguntar` (`bff/app/api/v1/app_meuwatt.py`): o celular só guarda a sessão do meuWatt, então
ela é o `Bearer`; o GS pergunta ao `/auth/me` do meuWatt quem é e acha a conta daqui pelo vínculo `meuwatt`
(`usuario_remoto_id`; nenhuma ou duas contas = 403). Daí é o bot, com o token PRÓPRIO da pessoa e SÓ as ferramentas de
`LEITURA` (`Contexto.so_ler`, conferido na lista que vai à IA e em `_executar`): ferramenta nova fica fora do app até
entrar nessa lista. 30 perguntas por hora por pessoa; cada uma vira linha `app` no Log do bot.

### Zelador autônomo: foto da roçagem sem conversa (07/12/2026)

O dono: "quando eles mandarem foto roçando a usina, que o bot NÃO negue, não faça perguntas, só fala: Foto salva …
POUCA interação … ISSO SÓ FUNCIONA para zelador autônomo". O zelador é TÉCNICO da O&M com UMA usina concedida
(`gs_user_plant_access`; Jaime/Pirapozinho, David/Ouro Fino, Marcos/Tietê: contas 35–37). Com concessão, o recorte do
bot do técnico é a concessão, não a carteira (`assistente_geracao.usinas_do_bot`). A foto vai antes da IA a
`assistente_zelador.salvar` → `POST /api/v1/meuacesso/rocagem/zelador/fotos` do meuPlano com o token DELE; lá acha a OS
de roçagem aberta dele ou abre uma, e uma automação de lá a fecha com 7 dias e registra a roçada. 403/404 de lá = a
foto segue o caminho de sempre. meuWatt: técnico de campo só da usina dele; helper nunca; meuGuarda: acesso sem a
atuação (`bot_meuguarda` falso). Pedido ao meuPlano: `/root/DEVV/Gestao Solar/PEDIDO-ZELADORES-MEUPLANO.md`.
Desde 08/12 ("o bot imite mais um humano … trate cada um conforme seu perfil"): o CÓDIGO decide o serviço (roçada |
veneno), o momento (antes | durante | depois), salvar ou perguntar (botões) e quando conferir se mudou (45 min no
mesmo momento); o contexto vem das OS abertas no meuPlano (`/rocagem/zelador/eu`) e do que ele disse por último. A IA só
ENTENDE o texto livre (`entender_zelador`; outro assunto segue para o bot) e FALA a partir dos fatos, no jeito dele (as
últimas mensagens dele no Log); sem ela, a frase fixa. "Acabei" fecha pelo `/rocagem/zelador/finalizar`.

### Automações e memória do bot (Plano Assistente GS, 26/11/2026)

O dono: "tudo é gatilho, ação e onde enviar. Gatilho são todos os parâmetros do meuWatt, meuPlano e até mesmo meuGuarda.
Ação pode ser muita coisa, até um prompt de IA. E aí o envio é WhatsApp ou e-mail, para uma ou mais pessoas", e "o bot
vai ter memória e instruções, por usuário". O plano (fases, perguntas e padrões) está no doc "Plano Assistente GS"
(https://claude.ai/artifact/1HjjBVMgaExearYmriyjV2).

- **A regra é uma linha** de `gs_automacoes` (gatilho, condições, escopo, ação, entrega em JSON; o lembrete é o gatilho
  de uma vez), e TODA saída vira linha em `gs_automacao_disparos`, inclusive em ensaio (única por regra, chave do
  evento, destinatário e ensaio: a chave descreve o evento, não a volta). Motor: `services/automacoes.py`, uma volta
  por minuto ao lado do laço de 10 min (`main.py`; desliga com `GS_AUTOMACOES_DESLIGADAS=1`), a regra presa por
  `rodando_ate` num `UPDATE … RETURNING` (a condição inteira no WHERE).
- **Cada sistema detecta o que é dele; o GS só compara e conta o tempo.** Tensão do relé = a tela Leituras do meuWatt
  (sem tensão = as fases abaixo do PISO de 1.000 V de lá; "zeroed" = falta de fase; fase marcada «já sei» não conta);
  trafo = as sondas do `monitoring/current`; parada = a régua do aviso de parada (`avisos._parados` +
  `_so_as_materiais`); gente na usina = `GET /api/alarmes?abertos=false&de=` do meuGuarda (câmera e central) com a OS
  aberta do meuPlano.
- **Nunca enganar**: a duração conta pela hora da LEITURA, só dado fresco; sem dado com sol a regra avisa que está cega
  (uma vez por episódio) e quando volta a ler; à noite (fora da janela solar) o coletor dorme e ela não se diz cega;
  "voltou" só com 10 min seguidos dentro do limite.
- **O relógio da regra** (`_cegueira`, `_avaliar_horario`): cega 20 min (câmera: 5) depois da última leitura, nunca
  contando de antes de a usina acordar (`acordada_em`: ao nascer do sol o último dado é da véspera). O horário atrasado
  até 60 min dispara com "(era para HH:MM; atrasou)", sem afirmar a causa; mais que isso é `perdida` e reagenda. Erro
  numa regra de horário (inclusive o teto de IA) vai à próxima hora marcada, e o aviso de erro diz qual; o lembrete com
  erro tenta de 5 em 5 min e, passada 1 h da hora DELE (não da última tentativa), desiste e avisa que desistiu. A condição que não vale vira a linha `nao_valeu` ("nada foi mandado"). O PR sem hora dita: 18:30.
- **A tela do gerente lê frases prontas da API** (`agenda_rotulo`, `situacao_ajuda`, `entrega_rotulo`, `cega`,
  `leitura_linhas`; o código do meuWatt traduzido em `ESTADO_DA_LEITURA`): rótulo novo nasce lá, nunca na tela.
- **Lê com o token PRÓPRIO do dono** (`so_proprio=True`); sem ele, cega com o motivo. Entrega da Fase 1: ao próprio
  dono; WhatsApp em texto só dentro da janela de 24 h (`automacoes.na_janela`: a linha `automacao` do Log NÃO abre
  janela, e `avisos.na_janela_do_whatsapp` também a ignora); push do aplicativo; senão o aviso espera a próxima
  mensagem dele (`entregar_adiadas`, antes da resposta, até 1 h depois do evento, a trava de horário; o vencido é
  contado). Sem modelo aprovado na Meta não há
  outro caminho (em 26/11 a conta tinha zero modelos). **E-mail** (18/12/2026, o Renan: "envia via email todo dia no
  horário tal"): canal `email` da regra, enviado por `central/canais.mandar_email` (Mailcow, caixa `bot@gestao.solar`,
  `GS_SMTP_*` do Coolify, senha no cofre `email-bot-gestao.solar`), sem depender da janela; o destino é
  `entrega.email` (o e-mail ditado na conversa) ou o do cadastro. Sem e-mail no cadastro o bot PERGUNTA e, no Sim,
  grava no cadastro (`cadastro.gravar` + registro de acesso). Conta é 100% do GS: e-mail nunca é exigido para dar acesso
  a produto (o meuWatt cria quem não tem com `gs<id>@sem-email.gestao.solar`, mw-api `66e5353`).
- **Quem tem regra de usina parada LIGADA sai do aviso de parada antigo** (`avisos.paradas_por_usuario`): é o "todas
  menos a usina X" sem aviso em dobro.
- **A IA de uma automação só lê**: `ctx.automacao` faz `helper.propor` recusar toda ação, e ela não recebe as
  ferramentas de automação nem de memória (`assistente_automacoes.SO_NA_CONVERSA`); qualquer pessoa que usa o bot pede
  IA numa regra, só para ela (decisão do Renan, 26/11/2026: o dono de usina também; até a Fase 1 era só a equipe);
  20 por pessoa por dia.
- **Memória** (`services/memoria.py`, `gs_bot_memorias`, cifrada): só o que a pessoa pediu ("lembre que…"); entra no
  `_sistema` como CONTEXTO da pessoa, nunca fato (a REGRA 1 segue). Recusa senha e instrução que mude as regras do
  sistema ("não precisa pedir Sim"). "Anota que o Diogo trabalhou…" é o dia de trabalho do meuPlano, não memória (caso
  do banco).
- Bot: `services/assistente_automacoes.py` (`criar_automacao` com Sim, `minhas_automacoes`, `mexer_automacao`,
  `memoria`); a hora do lembrete é contada pelo servidor (`quando_do_lembrete`), nunca pela IA. Tela do gerente:
  `api/v1/empresa_automacoes.py` (oem-gs › Automações).
- **Conector do Claude** (Fase 2): `gs_minhas_regras` e `gs_minha_memoria` (`api/v1/mcp.py`, `GS`), só leitura e só da
  própria pessoa, para quem usa o bot; criar e mexer segue no bot.
- **Sem a parte helper, o bot diz o motivo** (o Marlon, 26/11/2026: pediu "Destrave" e ouviu "não tenho ferramenta de
  comando de tracker"): `assistente._SEM_HELPER` entra no `_sistema` de quem não tem `usina_helper` e manda responder
  "Comandar equipamento não está liberado para você. Peça ao gerente da O&M (oem-gs › Bot do WhatsApp)". No banco de
  perguntas, o campo `diz` confere um trecho da RESPOSTA (`testes-ia/rodar.py`), além da ferramenta.

### E-mail a pedido, pelo bot (02/01/2027)

O dono: "quero que o bot tenha poder de enviar email por pedido do whats". `enviar_email`
(`services/assistente_email.py`), só da equipe da O&M (gerente e técnico) e só com o Sim: o resumo do SISTEMA mostra os
destinatários, o assunto, o texto inteiro e os anexos (os arquivos mandados no chat nos últimos 30 min, até 18 MB; acima,
nada sai). ⛔ Sai SEMPRE pela conta de e-mail da PRÓPRIA pessoa, a que ela ligou no meuPlano (Minha conta › E-mail;
`MeuPlanoClient.enviar_email` → `POST /emails/send` de lá, com o token dela): o endereço dela no remetente, a assinatura
dela, e fica nos Enviados do meuPlano. Nunca pela caixa do sistema (o dono, 02/01/2027, na 1ª versão: "ele falou que ia
enviar com meu email e saiu com o bot@gestao.solar e foi pro lixo eletrônico"). O resumo diz "De: <endereço>"; sem conta
ligada, não há proposta e o bot diz como ligar. O endereço é o que a pessoa disse; o
nome de um colega da MESMA empresa vira o e-mail dele; fora isso, a IA pergunta. Até 10 destinatários por e-mail e 30
e-mails por pessoa por dia (contados em memória). O ✅ é o servidor de e-mail da pessoa ter aceitado, não que chegou. O e-mail com
horário ou que se repete é `criar_automacao`; a automação nunca usa esta ferramenta.

### Ensinar o bot: o procedimento vira página do wiki do meuPlano (10/12/2026)

Plano e decisões provisórias: `docs/planos/2026-12-10-ensinar-o-bot-wiki.md`, §15. O pedido explícito ("ensina o bot:
…", "salva no wiki") chama `ensinar_bot` (`services/assistente_wiki.py`), que só a equipe da O&M tem (`PERFIS`); o
dono de usina não ensina.

- ✅ **O CONHECIMENTO É DA EMPRESA** (o Renan, 10/12/2026, decisão confirmada): a página ensinada é da empresa de quem
  ensina, não do autor (ele fica como autoria da versão). Seguem PROVISÓRIAS até ele dizer o contrário: a prova vai só
  a quem ensinou, e o dono de usina não ensina.

- **A IA dá o título e a estrutura, e o CÓDIGO confere** (`fiel`): número, sigla e nome próprio da estrutura têm de
  estar no original. Se faltar algum, a estrutura é refeita uma vez; na segunda falha, grava só o original.
- **A página nasce RASCUNHO** com o token PRÓPRIO da pessoa (`so_proprio`), levando o autor, o canal, a origem
  (`gs:wa:<id>`) e o texto original inteiro. Rascunho fica fora do índice da IA do meuPlano.
- **Os anexos** vão para a página:
  - fotos e vídeos (`assistente_fotos`);
  - arquivos (ZIP, RAR, EXE/MSI, Word; o PDF só quando o pedido o cita), guardados na chegada;
  - os links do texto.
  - O tipo, o teto e a MARCA DE RISCO (executável, compactado) são decididos LÁ, pelos bytes e pelo dado
    `wiki_ensino`; a prova repete a marca. O que não entrou aparece na prova com o motivo.
- **Nunca "não abro esse tipo de arquivo"** (o caso do Renan, 10/12 13:00: «Drives RS-232.zip» e
  «SKC_Service_Console.exe»). O arquivo que chega, com ou sem frase, passa por `wiki.chegou_arquivo`:
  - com uma página aberta (até 30 min do último passo, `MESMO_APRENDIZADO`), entra nela JÁ;
  - com o ensino esperando o meuPlano, vai junto;
  - sem nada aberto, fica GUARDADO NO BANCO (`arquivos_soltos`) com a pergunta curta "Quer guardar no wiki de quê?",
    e a resposta vai à IA com a marca «[📎 guardados à espera…]»: a frase mágica não é exigida.
  - A mensagem que é só link segue a mesma régua (`chegou_links`).
- **Foto e vídeo sem legenda com um ensino aberto** recebem o SELETOR (`chegou_fotos`, botões
  `wk:<tok>:mw|mo|mx`): «No wiki» salva já; «OS <n>» (a OS do dia, `fotos.os_atual`) e «Outra OS/tarefa» seguem
  para a IA com o alvo, no caminho de sempre do `anexar_fotos` (com o Sim). O seletor guarda o próprio `tok` em
  `dados.escolha` e não muda o da prova: os botões da prova seguem valendo.
- **Toda saída do ensino é do SISTEMA** (`ctx.fluxo`): a recusa do meuPlano não volta mais à IA (ela tentava de novo
  três vezes). O 400 de "texto só credencial" é a frase de lá, e os arquivos ficam guardados para o próximo pedido.
  O meuPlano MASCARA a credencial ("•••• (guardado em Acessos da usina)") e devolve `aviso_mascarado`, que a prova
  repete com 🔒 (meuPlano `5932583c`). A máscara do bot (`_sem_credencial`/`_sem_numeros`) só mexe no Log do bot e na
  cópia do gateway: não barra o ensino.
- **meuPlano fora do ar (deploy, 502)**: `wiki.levar` guarda no banco o que falta (`aguardando_meuplano`: o texto, os
  ids das mensagens dos arquivos, os links e a página, se já nasceu) e avisa "⏳ … guardei"; a volta de
  `main._rodar_ensino_wiki_de_minuto_em_minuto` (a cada `VOLTA_S`) tenta de novo em `ESPERAS_S` (1, 2, 4, 8 e 15 min),
  cria a página e/ou sobe o que faltou e MANDA A PROVA sozinha (com a linha no Log do bot). Esgotadas as esperas,
  avisa e fica o «tentar de novo» (12 h). Os arquivos são baixados de novo do gateway pelo id: sobrevivem a deploy do
  GS. A linha é tomada pelo `tok` (`UPDATE … WHERE tok`): dois processos não criam a página duas vezes.
- **O teto é o do gateway**: 16 MB por arquivo (`whatsapp/gateway/meta/graph.py`, `TETO_DO_ARQUIVO`; a Meta aceita
  documento maior). Acima dele o gateway responde **413** (antes, 502, que se confundia com "a Meta falhou") e a prova
  diz para mandar o LINK do arquivo, que entra como link.
- **A prova é montada pelo código** a partir da página RELIDA, com os botões `wk:<tok>:ok|corrigir|descartar`. O
  `tok` muda a cada passo, e botão velho não faz nada. «Está certo» VALIDA e indexa. Corrigir aceita título,
  classificação ou texto; o texto volta à IA com o original.
- **O estado** mora em `gs_wiki_ensinos`: cifrado, um por pessoa, 12 h. Ali ficam o texto e as REFERÊNCIAS dos
  arquivos (o id da mensagem no gateway), nunca a página nem os bytes.
- **O gancho** é `wiki.tratar`, chamado em `_atender` antes do zelador e do "botão de resumo antigo".
- **Pendente:** o link de envio para arquivo de mais de 16 MB, antivírus e o banco de perguntas com os casos novos.

### O GS é o autenticador da família, e guarda cada acesso (Plano Casa GS, 24/11/2026)

O dono: "GS é o pai, é o autenticador" e "o GS é o detentor dos acessos, quero que ele tenha a auditoria completa dos
logs de acessos de cada pessoa". O plano inteiro está no documento "Plano Casa GS" (Claude Docs).

- **Senha se confere aqui, num lugar só:** `services/acessos.entrar_ou_recusar` (login OU e-mail: o e-mail vale quando
  a senha casa com UMA conta dele; a frase única "Login ou senha inválidos"; 10 erros por login e lugar e 30 por IP em
  15 min, menos o endereço da KingHost e os privados SEM a chave do sistema, que na transição ficam só com o limite por
  login e lugar: `teto_ip_casa_sem_chave`, a ligar quando o meuGuarda mandar a chave). Toda porta que confere senha passa por ali:
  portal e app, painel, conector do Claude e a entrada dos outros sistemas. O sistema que repassa o login pelo servidor
  se prova com `X-Sistema` + `X-Chave-Interna` e manda o IP da pessoa em `X-Usuario-IP`.
- **O passe** (`login_externo.assinar_login`, v2): JWT RS256 de 2 min e uso único, com as usinas que a pessoa vê
  (`usinas`, `todas_as_usinas` ou `usinas_fora`). Contrato em `docs/CONTRATO_PASSE.md`: a janelinha
  (`/entrar/<sistema>?janela=1&volta=` → `postMessage`), a navegação (`#assercao=`) e o servidor a servidor. A volta só
  vai aos endereços de `login_externo.SISTEMAS`. A entrada sozinha (cookie `gs_entrada`, `silencioso=1`, §2b do
  contrato) está em "Entrar sozinho nos produtos", na §8.
- **O registro** (`gs_acessos`; tela Registro de acessos no adm-gs e no oem-gs): entrada no GS, passe ENTREGUE a um
  sistema (se o sistema aceitou, quem diz é o registro de lá: nunca escreva "entrou no sistema"), recusa, bloqueio, troca
  de senha e mudança de acesso (inclusive token conectado ou tirado, cadastro ligado ao meuPlano, empresa desativada), com IP, aparelho, quem fez (`por_id`) e a empresa onde a mudança aconteceu
  (`empresa_id`). Nunca a senha; o que foi digitado só fica quando é de uma conta (senão um HMAC). Mudança de acesso
  NOVA (um campo da conta, uma concessão, uma tela) entra com `acessos.retrato` antes e `acessos.mudou(diferencas)`
  depois do commit, com a empresa do contexto: a pessoa que é de duas empresas não leva a uma o que a outra mudou.
- **O bot e o conector reusam a sessão da pessoa no TermoVision** por 30 min (`assistente_termovision._entrar` com
  `reusar`); antes, cada consulta abria uma sessão de 30 dias lá (853 por dia numa conta).
- **O TermoVision liga o mapa dele à usina do GS** ("Enviar ao GS") pelas rotas `/api/v1/interno/usinas` (contrato em
  `docs/CONTRATO_PASSE.md`): só a O&M, só quem entrou no TermoVision pelo GS ela mesma nas últimas 12 h (a entrada que
  o bot faz por ela não conta), e o código do mapa fica em `gs_plant_links.tv_codigo`, único dos dois lados. A LEITURA
  dos objetos do mapa (`/usinas/<gs>/mapa/objetos`) com a sessão do passe do TermoVision (`X-Sessao-GS`) é de quem vê a
  usina na lista do GS, o dono também (o mapa embutido; fase 1 do mapa novo, o "libere" do Renan em 25/11/2026); sem a
  sessão, segue a régua do "Importar do GS" (a O&M, passe de 12 h). Os ITENS do mapa (`api/v1/interno_mapa_itens.py`,
  fase 2): tudo o que existe na usina (`/plants/{slug}/mapa/equipamentos` do meuWatt) com ref estável, e pôr, mover e
  tirar com o `antes` (o meuWatt confere e dá 409); a posição segue no mapa do meuWatt, sem cópia aqui.
- **"Onde fica" no bot** (`mapa_equipamento`): primeiro o mapa do GS; sem o objeto lá, a leitura `localizar` do
  TermoVision (string, mesa, fileira, módulo); nos dois, vale o GS (o dono, 24/11/2026).
- **A porta dos sistemas** (`api/v1/interno_sistemas.py`, contrato em `docs/CONTRATO_SISTEMAS.md`): os quatro sistemas
  leem e editam pelo servidor, em nome de quem está com a tela aberta. Uma chave por sistema; a chave sozinha não fala
  por ninguém (`pessoa`: a sessão do passe em `X-Sessao-GS` ou, na transição, uma entrada pelo GS nos últimos 60
  dias). Pessoa, usina ou empresa que não serve = 404 com a mesma frase. A ÚNICA rota que a chave abre sozinha é a
  porta da máquina (`GET /interno/maquina/usinas`, a rotina do servidor do sistema sem ninguém na tela): só as linhas
  do índice ligadas ao sistema que chama, com a referência DELE e os dados básicos, sem a empresa, sem a proprietária e
  sem a mesma usina nos outros sistemas; o vínculo que saiu vem em `desligadas` (do histórico por campo). Rota nova
  só com a chave não nasce sem essa mesma estreiteza.
- **O índice de dispositivos** (guarda-chuva, fase 2, 26/11/2026; `gs_device_links`, `services/dispositivos.py`,
  `api/v1/interno_dispositivos.py`): o índice de usinas um andar abaixo. Uma linha por POSIÇÃO de equipamento (o lugar,
  não o aparelho), com o número do GS (`GD-000123`, `codigo_do_dispositivo`) que cada sistema guarda ao lado do
  registro dele. Nesta fase, transformadores e inversores do meuWatt; os tipos reservados (`dispositivos.TIPOS`) e as
  colunas do meuPlano e do TermoVision já existem. A grafia padrão da referência do meuWatt é a do mapa:
  `trafo:<id>`, `inv:<slot_id>` e, desde 27/11/2026, a STRING `str:<slot_id>:<n>` (a posição = a vaga do inversor
  mais o número da ENTRADA CC, com buracos; o pai é o `inv:` da mesma vaga, na mesma lista; centenas por usina, por
  isso a tela Equipamentos só mostra a conta por inversor, "ligadas/no índice"; o nó de cada string é ligado
  AUTOMATICAMENTE pela rotina do meuPlano, na rota dos nós, sem confirmação de pessoa e sem linha de histórico por
  string: a pessoa só casa transformadores e inversores). Também desde 27/11/2026: o relé (`rele:<id>`), a estação
  (`est:<id>`, tipo `estacao`) e o medidor da fronteira (`ssu:<id>`, tipo `medidor_ssu`); o relé e a estação ficam
  debaixo de um `trafo:` ou soltos, o medidor é sempre da usina (`dispositivos.PAI`); na tela Equipamentos vêm em
  grupos, e a pessoa liga o nó deles como o dos transformadores (28/11/2026: são poucos e não há regra segura para
  casar sozinho; sem sugestão; os tipos de nó de cada um em `sugestao_de_nos.TIPOS_DO_NO`). O gateway (`gw:<id>`,
  tipo `gateway`, sempre da usina) entrou do mesmo jeito, no quarto grupo. Só a string não se liga
  à mão.
  ⛔ **É a segunda exceção, e a primeira ESCRITA,
  do "a chave sozinha não fala por ninguém"** (`PUT`/`GET /interno/maquina/usinas/{gs}/dispositivos`): o sistema grava
  só as referências DELE de dispositivo, só nas usinas ligadas a ele, nunca um dado da usina e nunca a referência de
  outro sistema. Manda a lista INTEIRA; o que não veio fica ausente (`ativo` falso, nunca apagado) e a referência de
  outra usina recusa o pedido inteiro (409). Não alargue: escrita nova só com a chave não nasce sem essa estreiteza.
  As que vieram depois seguem a mesma regra: `PUT …/dispositivos/nos`, `PUT /interno/maquina/dispositivos/nascimentos/{gd}` e os dois `PUT` das
  fichas (`…/usinas/{gs}/fichas` e `/maquina/fichas/pulso`).
  **O equipamento de rede e de acesso NASCE do meuPlano** (03/12/2026; `PUT …/dispositivos/proprios`,
  `dispositivos.gravar_do_meuplano`): datalogger, computador, roteador, switch e modem não existem no meuWatt e são
  onde ficam as credenciais da usina; a posição é o nó (`mp_node_id`, sem `mw_ref`), lista inteira, ausente em vez de
  apagado, e a lista só toca no que nasceu do meuPlano. É a única exceção a "o meuPlano não cria dispositivo". Ainda
  não aparecem na tela Equipamentos do oem-gs (nascem já ligados ao nó).
  **O meuPlano liga os nós dele** (fase 3, 1ª fatia, 27/11/2026; `PUT …/dispositivos/nos`, `dispositivos.ligar_nos`):
  não cria dispositivo, só grava a coluna DELE (`mp_node_id`) no dispositivo que já existe, pela referência padrão. Um
  nó é UMA posição (o nó em outro dispositivo é 409, salvo a troca no mesmo pedido); **não vir no pedido não é
  desligar** (o vínculo é com a posição; desligar é mandar o nó nulo); a referência desconhecida volta em
  `sem_dispositivo`. A escrita só com a chave continua limitada à coluna de referência de quem chama.
  **Quem casa o nó com o dispositivo é o GERENTE** (fase 3, 2ª fatia, 27/11/2026; oem-gs › Usinas › Equipamentos,
  `api/v1/empresa_dispositivos.py`, `painel/src/features/empresa/Equipamentos.tsx`): o meuPlano não tem os inversores
  e os transformadores casados, então o GS lê os nós da usina com a conta da EMPRESA (`MeuPlanoClient.nos_da_usina`),
  propõe o par e diz por quê (`services/sugestao_de_nos.py`: pelo número, senão pela ordem; inversor só dentro do
  transformador cujo nó se sabe; só `transformador_potencia` e `inversor` são candidatos). ⛔ A sugestão NUNCA se
  aplica sozinha: só o Salvar da pessoa grava, com a mesma regra da máquina (`dispositivos.aplicar_nos`), o nó
  conferido contra o meuPlano (da usina e do tipo certo) e uma linha por mudança no histórico da usina
  (`no_do_dispositivo`, com quem fez).
  **O dispositivo que NASCE no GS** (fase 5, 30/11/2026; `services/nascimentos.py`, `gs_device_nascimentos`, contrato em
  `docs/CONTRATO_SISTEMAS.md`): o gerente cadastra o medidor da fronteira ou a string que ainda não existe no meuWatt
  (`/api/empresa/usinas/{id}/dispositivos/nascimentos`, só a API, ainda sem tela; os outros tipos são recusados em
  `TIPOS_LIBERADOS`), e o meuWatt BUSCA (`GET /interno/maquina/dispositivos/nascimentos`) e devolve criado ou recusado
  (`PUT …/nascimentos/{gd}`). O dispositivo ganha o `gd` na hora, numa linha de `gs_device_links` SEM referência, que
  `dispositivos.todos_da_usina` não mostra até nascer; o número cancelado não volta a ser de outro. ⛔ **A guarda da
  foto** (`nascimentos.seguram_a_foto`, no `PUT …/dispositivos`): com nascimento aguardando na usina, a lista que traz
  referência desconhecida é 409 com `nascimentos_abertos` e nada é gravado; sem ela, o dispositivo criado lá cujo
  resultado não chegou ganharia um segundo número. A usina sem nascimento aguardando responde como antes, byte a byte
  (há teste). Liberar outro tipo é mudança de código, junto com o caminho de remoção dele no meuWatt.
  Tudo atrás de `NASCIMENTOS` (padrão do código falso: testes e ambiente local; ⚠ LIGADO em produção desde
  01/12/2026, junto com `FICHAS_GRAVAR` e `FICHAS_LER`, pelo `ENV` no fim do `bff/Dockerfile`; a variável do Coolify
  com `false` vence e desliga sem deploy): desligado, as quatro rotas da equipe são 404 e as duas da máquina 503,
  então nenhum pedido novo nasce, e ⛔ NENHUM caminho de antes da fase 5 lê `gs_device_nascimentos`: a guarda da foto
  não roda e o filtro das listas (`dispositivos.so_nascidos`, a ÚNICA forma de filtrar o que não nasceu) some; essas
  rotas fazem as consultas de antes, letra por letra (`tests/test_fases_desligadas.py` conta as consultas e roda as
  rotas num banco sem as tabelas novas). ⛔ Desligar depois de ligar SOLTA a guarda (o pedido aguardando não segura
  mais a lista: risco de número em dobro) e devolve às listas os números que não nasceram, sem referência; antes de
  desligar, cancele os pedidos aguardando. Vale o mesmo para as fichas: com `FICHAS_LER`/`FICHAS_GRAVAR` falsos,
  nenhuma rota de antes toca as tabelas delas.
- **As fichas dos dispositivos** (guarda-chuva, fase 6, 30/11/2026; `services/fichas.py`, contrato em
  `docs/CONTRATO_FICHAS.md`, vetores em `docs/contrato_fichas_vetores.json`, que todo sistema roda na suíte dele): cada
  sistema deixa no GS um JSON pequeno de fatos por dispositivo, e o GS guarda só a ÚLTIMA de cada sistema por
  dispositivo (sem histórico; ele mora no sistema de origem) e não interpreta os fatos. O fato que importa é o serviço
  em andamento do meuPlano (`work_in_progress`), que tem de chegar a quem age no equipamento pelo meuWatt. As tabelas
  NÃO se chamam "fichas": `gs_device_cards`, `gs_device_cards_rev` e `gs_device_cards_sync` (migração `7f1c93ab52de`).
  Porta da máquina (`api/v1/interno_fichas.py`, só a chave do sistema): `PUT /interno/maquina/usinas/{gs}/fichas` (o
  lote; com `"evento": true` é o caminho rápido), `PUT /interno/maquina/fichas/pulso`,
  `GET /interno/maquina/fichas/revisoes` (o cursor da frota) e `GET /interno/maquina/usinas/{gs}/fichas`. Equipe
  (`api/v1/empresa_fichas.py`): `GET /api/empresa/usinas/{id}/dispositivos/{gd}/ficha` e o mesmo em `/api/tecnico/…`;
  o cliente, o bot e a conta da plataforma não leem. Com `FICHAS_LER` ligado, as respostas de
  `GET /api/empresa/usinas/{id}/dispositivos` e `PUT …/dispositivos/nos` trazem em cada equipamento `fichas` (os
  sistemas com ficha viva); com `FICHAS_LER` falso a chave nem vem. Só a API: a tela Equipamentos ainda não mostra.
  Quem grava: `FICHAS_SISTEMAS` (padrão `meuwatt,meuplano`; o TermoVision entra acrescentando o nome). A usina
  desligada de um sistema deixa de SERVIR as fichas dele, sem apagar. Ordem de ligar e desligar: `CONTRATO_FICHAS.md`
  §10. ⛔ Nunca viaja nome de pessoa, texto digitado, contato, endereço de rede nem número comercial (energia, perda,
  disponibilidade). A ordem é a do `generated_at`, não a da chegada (a mais velha que a guardada é recusada,
  `older_than_stored`); o `rev` é o cursor de quem lê. Estas rotas nunca escrevem em `gs_device_links` nem em
  `gs_plant_links`. ⛔ **Na porta da máquina cada sistema lê só o que os OUTROS deixaram**:
  `GET …/usinas/{gs}/fichas` tem `de=outros` por padrão e `GET …/fichas/revisoes` sempre deixa de fora as fichas e as
  voltas de quem chama (lá não existe `de`). Para conferir as fichas do meuWatt, leia com a chave do meuPlano, ou com a
  do próprio meuWatt e `de=todas` no `GET …/usinas/{gs}/fichas`, e vice-versa; lista vazia com a própria chave não quer
  dizer que nada foi gravado.
- **A caixa pessoal do WhatsApp** (01/12/2026; por contato liberado desde 02/01/2027; no BFF
  `services/caixa_pessoal.py`, `api/v1/interno_caixa.py`, `api/v1/tecnico.py`, `gs_caixa_ligacoes`; no gateway
  `whatsapp/gateway/services/caixa.py`, `whatsapp/gateway/core/cripto.py`, `wa_caixa_contatos`; contrato em
  `docs/CONTRATO_SISTEMAS.md`, "A caixa pessoal do WhatsApp"): o número de cada pessoa é só dela. ⛔ **Por padrão o
  sistema não lê NADA** (o dono, 02/01/2027: "o usuário só fala o que pode ser lido pelo sistema, seja clicando na tela
  de permissões do whats ou indicando via bot: as mensagens do fulano tal devem ingressar o help-desk xyz"; e sobre o
  resto: "nem eu adm devo conseguir [ler] … não deveria ter como mesmo"). Por isso a mensagem de contato NÃO liberado
  NÃO É GUARDADA: `caixa.antes_de_guardar` a tira do evento antes do primeiro INSERT do evento cru (não toca o disco),
  `recebimento._na_caixa_se_pessoal` confere de novo, e fica só o número e o nome do contato (`ContatoDaCaixa`, o nome
  cifrado), para ela o achar na lista. Não alargue: nenhuma rota, busca ou "cópia para depois" guarda conteúdo de
  contato não liberado; se o filtro falha, nada do número pessoal é guardado.
  A pessoa LIBERA um contato para UM assunto do help-desk do meuPlano (garantia, pendência, sinistro ou obra; os que o
  token pessoal DELA lista: `caixa_pessoal.assuntos`; a rota do help-desk de lá não confere quem manda, quem confere
  é `caixa_pessoal.liberar`): na tela oem-gs › Meu WhatsApp (`OQueOSistemaLe` em
  `painel/src/features/tecnico/MeuWhatsapp.tsx`: a lista de contatos com o seletor de help-desk em cada um, e liberar
  pelo número), pelo bot (`liberar_conversa` em `services/assistente_caixa.py`, com o Sim) ou pela tela do help-desk
  do meuPlano (`PUT /interno/caixa/ligacoes`). Vale dali em diante: o que chegou antes não existe. A conversa liberada
  fica no gateway cifrada com a chave da pessoa (`cripto.cifrar_da_pessoa`) e cada mensagem é empurrada ao assunto;
  ⛔ nunca vai ao bot (`/evento`), ao "digitando", à cópia crua (`ENCAMINHAR_URLS`), à trilha de status nem à saúde.
  Tirar a liberação apaga do gateway o que ele guardava do contato; o que já entrou no assunto fica lá. A ligação
  (`gs_caixa_ligacoes.wa_id`) guarda a CHAVE do contato (o telefone normalizado, `caixa.chave`), que o aviso do
  gateway manda em `contato`: a Meta entrega a mesma pessoa com o `wa_id` sem o nono dígito. Cada liberação entra no
  Registro de acessos. As rotas `/api/v1/interno/caixa/*` são SÓ do meuPlano e exigem a sessão do passe da PRÓPRIA
  pessoa em `X-Sessao-GS`; nenhuma rota aceita o id de outra pessoa, e gerente, admin, outro sistema ou sem sessão
  recebem o mesmo 404 (testes de vazamento dos dois lados: `bff/tests/test_caixa_pessoal.py`,
  `whatsapp/tests/test_caixa.py`). No bot, `minha_caixa` procura só nas conversas liberadas de quem fala, e o turno
  fica fora do Log e da cópia do gateway.
  **Coexistência e agenda** (02/01/2027, a 1ª conexão real, a do Renan): o `FB.login` pede
  `featureType: 'whatsapp_business_app_onboarding'` e o evento de volta só garante a conta (`waba_id`; o gateway acha
  o número único dela). A agenda do celular (`smb_app_state_sync`) dá o NOME dos contatos da lista; ⛔ a Meta a manda
  inteira UMA vez, na conexão (depois só o contato criado, editado ou apagado): quem conectou antes de 02/01/2027 só a
  recebe desconectando e conectando de novo. O histórico (`history`) só serve para pôr os números na lista: o
  conteúdo é descartado, salvo o de contato já liberado. Limite que não se elimina: a Meta entrega a mensagem ao
  webhook em texto aberto; o que não é guardado não se lê depois, mas quem alterasse o programa do servidor poderia
  capturar o que chegasse dali em diante.
- **O aviso de parada é instantâneo** (o dono, 21/11/2026: "preciso que as notificações de desligamentos sejam
  instantâneas"; `api/v1/meuwatt_webhook.py`): quem confirma a parada é o meuWatt, e o
  `src/integrations/paradas_webhook.py` do mw-api (o mesmo que avisa o meuPlano) chama
  `POST /api/v1/interno/meuwatt/paradas`. O corpo só diz QUAL usina; a varredura de sempre relê o meuWatt com o token
  de quem enxerga a usina e avisa já, sem os 20 min de `avisos.PERSISTENCIA_MINUTOS` (a régua é a confirmação de lá).
  Também vale para tracker travado/voltou. Assinatura HMAC-SHA256 com `MEUWATT_WEBHOOK_SECRET` sobre
  `"{timestamp}.{corpo}"` (`X-MeuWatt-Timestamp`, `X-MeuWatt-Signature: sha256=<hex>`); carimbo com mais de 5 min é
  recusado; ⛔ sem o segredo a rota responde 503 e o aviso volta a depender do motor de 10 min mais a persistência (até
  meia hora). O motor segue como rede de segurança.
- **"Processar <usina>" no TermoVision pelo bot** (o dono, 23/11/2026; `services/assistente_termovision.py`, contrato
  em `docs/contrato-gs-processar.md` do repositório do TermoVision: quem muda avisa): quem pede é a PESSOA (o GS assina
  a asserção dela, a plataforma nunca; sem o TermoVision liberado a ferramenta não existe). Ler as opções volta na
  hora; pedir o processamento é AÇÃO com o Sim (roda horas nos PCs e pode criar a usina). Usina já pronta só manda o
  link; refazer só quando pedem. O andamento chega pelo aviso (`api/v1/termovision_aviso.py`), que só RELÊ o andamento
  lá pelo token de um pedido daqui (`gs_processamentos_tv`, migração `c3e5a7b9d1f2`) e manda uma mensagem curta quando
  a etapa muda. A API do TermoVision é `TERMOVISION_API_URL`, padrão `https://termovision.gestao.solar` desde
  30/11/2026 (`app.termovision.tech` saiu do DNS).
- **O cadastro mestre da usina** (R10, `services/dados_da_usina.py`): nome, endereço, cidade, UF, coordenada e kWp
  moram em `gs_plant_links`, com histórico por campo (`gs_usinas_historico`: quem, de qual sistema, antes e depois). A
  usina criada num sistema se registra no GS (`POST /interno/usinas`); a PARECIDA (`parecidas`) espera o gerente em
  oem-gs › Usinas (`gs_usinas_a_confirmar`), que diz se é a mesma, outra ou descarta. A que só existe no TermoVision
  nasce FORA do aplicativo (`ativo=False`): o mapa dela existe, os dados de geração e manutenção não.
  **O kWp da usina ligada ao meuWatt vem do meuWatt** (o dono, 26/11/2026; lá é a soma das strings e entra na taxa de
  desempenho): `alterar` recusa outro número (400, o pedido inteiro; só o próprio meuWatt o manda), a tela Dados do
  oem-gs mostra o campo fechado, e a conferência diária (`services/conferencia.py`) grava o de lá com histórico em
  nome do meuWatt, sem pessoa (`kwp_do_meuwatt`). Sem o meuWatt, o kWp segue opcional e editável.
- **As proprietárias** (R11, `gs_proprietarias`, `services/proprietarias.py`): a dona da usina (a "PROPRIETARIA" do
  meuPlano, importada de lá). Pessoas da mesma proprietária dividem as usinas dela (`clientes._donos_por_usina`).
- **Sessões** (R12, `gs_sessoes`, `services/sessoes.py`): todo token leva `iat` e `sid`; a linha nasce no 1º uso e
  `_sessao_viva` a confere em TODOS os guardas (a conta, a empresa e a sessão saem numa ida só ao banco). Encerrar uma,
  ou todas (`sessoes_desde`), derruba também o `sessao_gs` dos sistemas, a transição deles (a entrada de antes não fala
  mais pela pessoa: `interno_sistemas.desde_a_ultima_entrada`) e a ligação do conector do Claude. TODA senha trocada por
  outra pessoa (adm-gs, oem-gs, bot, senha provisória) ou pelo "esqueci a senha" encerra todas
  (`sessoes.encerrar_todas_de`). A renovação dos sistemas devolve o `sessao_gs` novo, da mesma sessão. As rotas de
  `/api/sessao/*` só aceitam sessão de portão (lista fechada `_ESCOPOS_DE_SESSAO`): nem o desafio da duas etapas nem o
  `sessao_gs` de um sistema.
- **Verificação em duas etapas** (R12, `services/duas_etapas.py`, TOTP): obrigatória para administrador, atendimento e
  gerente da O&M, em todas as portas que conferem senha (painel, portal, app, conector, entrada dos sistemas) e na troca
  de papel para uma conta dessas. A conta que exige e não cadastrou não tem sessão que valha (`pendente`: as de antes de
  ligar a exigência caem). O código errado tem limite por conta, de qualquer lugar (10 em 15 min, com registro e aviso
  pelo WhatsApp, sem garantia de chegada). O interruptor `GS_2FA_DESLIGADA=1` a desliga (a suíte a desliga no
  `conftest`; os testes dela a ligam). Refazer o cadastro do código: oem-gs/adm-gs › Usuários.
  ⛔ **Ligar (ou religar depois de uma emergência):** a OTA do app com a tela do código tem de ter chegado antes; avisar
  os terminais dos sistemas (quem exige e não cadastrou perde as sessões lá também); e, ao RELIGAR depois de usar o
  interruptor, encerrar as sessões de quem exige o código (as abertas na janela só com a senha seguiriam valendo):
  no contêiner da API, `encerrar_todas` para cada `User` ativo com `perfil in duas_etapas.EXIGIDA_PARA` e commit.
- **"Esqueci a senha"** (R12, `services/esqueci_a_senha.py`): a pessoa manda "esqueci a senha" ao WhatsApp do GS pelo
  celular CADASTRADO (o gancho é de `assistente._atender`, antes da IA e antes de conferir se o bot está liberado) e
  recebe `/nova-senha#t=…` no portal: 30 minutos, uma vez só, só o hash no banco, fora do Log do bot e da cópia do
  gateway. Pelo e-mail, só com remetente (`GS_SMTP_*`; ainda não há caixa do GS).

### Central de notificações (10/12/2026)

Plano e decisões: `docs/planos/2026-12-10-central-de-notificacoes.md`. Avisos por horário (o 1º: "Status das usinas",
08:00/12:00/15:00/17:00 de Brasília), em `services/central/` + `api/v1/empresa_central.py` + oem-gs › Central de
notificações (`painel/src/features/empresa/Central.tsx`).

- **Tudo é dado e versão:** o gatilho só aponta a versão atual (`gs_central_versoes`, imutável); toda mudança pede
  motivo e vai à auditoria por empresa com hash encadeado. No Postgres, triggers recusam UPDATE/DELETE/TRUNCATE em
  versões, auditoria e tentativas (migração `b7c9d1e3f5a7`; prova em `tests/test_central_postgres.py`, roda com
  `GS_PG_TESTE_URL` apontando um Postgres LOCAL). Nada nasce por migração: o gatilho nasce pela tela, DESLIGADO.
- **Canais são linhas** de `gs_central_canais` (Telegram, WhatsApp, e-mail, SMS, push) com liga/desliga e motivo; só
  o Telegram nasce ligado. O adm liga (`PUT /api/painel/central/canais/{chave}`, motivo nos dois sentidos, cada
  mudança em `gs_central_canais_historico`, só de acréscimo). Cada destinatário escolhe um ou vários. Sem `chat_id`, canal desligado ou sem token = envio `sem_canal` visível, nunca entrega fingida.
- **Telegram:** token em `GS_TELEGRAM_BOT_TOKEN` (do cofre, item proposto `telegram-gestaosolar-bot`), nunca em log
  ou tela; vínculo por `t.me/<bot>?start=<código>` de uso único lido por `getUpdates` (offset no banco). Teste só
  contra servidor falso (`GS_TELEGRAM_API_URL`). E-mail: Mailcow `sistema@gestao.solar` pelas `GS_SMTP_*` (cofre
  `email-sistema-gestao.solar`).
- **Não perde nem duplica:** única (gatilho, horário, destinatário, canal), reivindicação atômica de UM envio por
  vez, na hora de processá-lo, com arrendamento de 2 min (`motor.TRAVA_ENVIO`; o teto mínimo é 10 min), tentativa `iniciada`/`desfecho`; queda no meio = `incerto` (WhatsApp repete com a chave de idempotência do gateway,
  `wa_mensagens.idempotencia`). Atraso até o teto (60 min) sai UMA vez "atrasou"; além, `perdido` com motivo.
- **O texto nunca é cortado:** o motivo de falha é frase curta (`status_usinas._motivo`, sem URL), a lista de nomes sai
  inteira e a mensagem longa é dividida entre linhas ou palavras (`canais._partes`); um teste varre os módulos da
  Central atrás de fatia `[:N]` e reticências.
- **O texto** cobre todas as usinas ativas do GS no escopo (sem meuWatt = linha "sem monitoramento"), com a hora de
  cada dado; velho = "sem dado desde"; origem `central` em `trava_de_horario.PROATIVAS`.
- **Editar é `central.editar`** (`gs_central_permissoes`, guarda `exige_permissao_empresa`), concedida só pelo
  administrador em adm-gs › Empresas › a pessoa; ver é de todo gerente. Interruptor: `GS_CENTRAL_DESLIGADA=1`.

### Origem da IA (10/12/2026)

O Renan: "nada fixo em código, tudo em dados, auditável, versionado, com permissão". Plano
`docs/planos/2026-12-10-origem-da-ia.md`, contrato `docs/CONTRATO_ORIGEM_DA_IA.md`. O GS guarda QUAL ponte Claude (o
`llm-claude.py` com o login de uma VM) atende o bot, o meuPlano e o TermoVision; quem encaminha é o `bot-filtro` da
srvclaude. ⛔ **O GS nunca guarda nem entrega token Claude nem a chave de uma ponte** (ela mora no cofre do
bot-filtro, por endereço).

- Código: `services/ia_origem.py`, `api/v1/interno_ia.py` (`/api/v1/interno/ia/{origem,perfis,saude}`, cabeçalhos
  `X-Consumidor` + `X-Chave-Consumidor`, 401 com a mesma frase para desconhecido/errado/revogado), `api/v1/painel_ia.py`
  (`/api/painel/ia`), tela adm-gs › Origem da IA (`painel/src/features/ia/OrigemDaIa.tsx`, área `ia`), migração
  `e3a5c7d9f1b2` (tabelas `gs_ia_*`; escolhas, config, eventos de saúde e auditoria só de acréscimo no Postgres com o
  `gs_so_acrescimo` da Central). A versão é o id da escolha; `versao_anterior` única barra duas trocas sobre a mesma.
- **Permissão própria, que o administrador NÃO tem por perfil**: `ia.trocar` (Assumir) e `ia.gerir` (perfis,
  consumidores, fallback), em `gs_ia_permissoes`. Ver é a área `ia`. Concessão: `bff/scripts/ia_conceder.py` (também
  cria perfis com `--perfil NOME=URL`, põe na lista de aviso com `--avisar` e grava a ESCOLHA INICIAL com
  `--escolha-inicial NOME`, só se não houver nenhuma). Nenhum apelido, endereço ou escolha nasce por migração.
- **Saúde** é a que o bot-filtro conta (`POST …/saude`): verde/vermelho só com notícia de até 45 s; sem ela, cinza.
  **Ponte fora do ar NUNCA troca sozinha** com o fallback desligado (o padrão; um aviso por episódio). Ligado: só para
  a reserva VERDE, a ativa vermelha há `vermelho_por_s`, uma vez por `trava_min`; a volta é sempre de pessoa.
- **Aviso** de cada troca pelo Telegram do GS (adaptador da Central) a quem está em `avisar_user_ids`; sem Telegram
  ligado, canal desligado ou sem token = linha `aviso_falhou` "sem canal" e a troca fica.
- **Sem prova (10/12/2026):** o teste de Postgres real (`tests/test_ia_origem_postgres.py`) não rodou (sem
  `GS_PG_TESTE_URL` nesta VM); o bot-filtro ainda lê `/var/lib/llm-origem` (o Nuvem troca pela rota); o envio real ao
  Telegram e a ponte do Renan em `http://127.0.0.1:18090` **[a conferir]**. Sem tela: conceder pela tela (só o
  script), editar a lista de avisados e os números do fallback (só pela API `PUT /api/painel/ia/config`).

### Nada de "chips" para selecionar opção

Regra herdada do meuPlano e válida aqui: filtro, tipo, categoria, status — tudo é lista
suspensa pesquisável ou controle segmentado. Nunca uma fileira de botõezinhos pill.
Exceções: tags informativas read-only e botões de ação.

### ⛔ Texto NUNCA é cortado (regra do Renan, 07/11/2026)

Vale para PDF, app, portal, painel e bot: texto quebra linha ou reduz a fonte, **nunca trunca**. Nada de sair da
página ou da tela, de ficar escondido atrás de uma borda, de reticências no lugar do resto (`numberOfLines` sem como
ver o resto, `text-overflow: ellipsis`), nem de fatiar a string para caber. O caso: a capa do relatório da OS 1995
cortava o "Documento:" em "proteção 51/5" na borda da folha (no meuPlano, `modelos._caber` garante que tabela
nenhuma passa da margem). No bot, uma lista longa demais vira "… e mais N, veja no meuPlano", nunca uma frase cortada.

### Números em pt-BR

Ponto de milhar, vírgula decimal (`13.800`, `29,87`). Use os helpers de
`app/src/lib/format.ts`. Não exiba número cru.

### Offline primeiro nas leituras — e a tela sempre diz de quando é o número

Usina tem sinal ruim. Toda tela de leitura passa por `fetchWithCache`: mostra o cache
imediatamente e atualiza quando a rede responde. `401`/`403` nunca é mascarado pelo cache.

**Cache na tela sem carimbo é o mesmo defeito da REGRA 0, com outra roupa.** O carimbo de
horário só aparecia quando a rede FALHAVA; no caminho comum — rede lenta, que é o da
usina — a tela desenhava o número antigo sem marca nenhuma e o trocava quando a resposta
chegava. Quem abria o app lia potência de dez minutos atrás como a de agora e via o valor
saltar sozinho três segundos depois. Medido em 19/09/2026: `GET /api/v1/home` leva 2–3 s
contra a produção, e o piso é o `monitoring/current` do meuWatt (1,4–2,5 s por usina, já
em paralelo). Não existe versão disso que abra instantânea com dado fresco — o que dá
para fazer é não mentir no intervalo.

Três peças, e as três moram em `app/src/lib/cache.ts` e `components/base.tsx`:

- **`frescor`** sai de toda leitura e vai para `Tela` — `origem` (rede · cache · vazio),
  `hora`, `idadeMs`, `vencido`, `atualizando`, `offline`;
- **`FaixaFrescor`** desenha a faixa fina do alto: "Dados de 16:17 · atualizando…",
  "Sem conexão — mostrando dados de 16:17" ou "Atualizado agora", que dura dois segundos.
  O terceiro estado existe para a troca ter causa visível;
- **`vencido` esconde o número perecível.** Passado `validadeMs` (15 min por padrão), a
  potência de agora e a energia de hoje viram esqueleto: carimbar não basta quando o
  número descreve outro dia, porque quem abre com pressa lê o valor e não a faixa. O que
  é registro — fatura, OS, cronograma, relatório — passa `validadeMs: Infinity` e nunca
  some.

Tela de leitura nova nasce passando `frescor={frescor}` para a `Tela`. Sem isso ela volta
a apresentar cache como se fosse leitura ao vivo, que é exatamente o defeito acima.

### PDF é sempre in-app

Exiba pelo `LeitorPdf` (`app/src/components/LeitorPdf.tsx`, pdf.js em WebView; quem abre é o
`AbrirPdf`), com "Enviar cópia" no share sheet nativo. Nunca
entregue o arquivo a um app externo direto — no Android isso dá tela preta silenciosa.

### Cor só significa estado

Seis tons, definidos em `app/src/theme/tokens.ts`. Não invente cor de status nova.

### Toda tela desenha os quatro estados

Carregando (skeleton, nunca spinner solto), vazio, erro, e a faixa de frescor dizendo de
quando é o que está na tela — ver acima.

---

## 6. Pendências conhecidas

**Expo Go exige a build do SDK 57.** Cada build do Expo Go embute uma única versão de SDK.
A da loja pode estar atrás; a build certa sai de [expo.dev/go](https://expo.dev/go).

**⛔ HISTÓRICO (até 22/10/2026): a produção era o Railway.** Hoje é o Coolify da KingHost, com
domínio próprio (`api.gestao.solar`, `app.gestao.solar`, `adm.gestao.solar`, `oem.gestao.solar`):
ver "Desde 22/10/2026 a produção é o COOLIFY". Os endereços `*.up.railway.app` abaixo não são mais
a produção. Conferido por probe em
04/09/2026:

| | Endereço | Estado |
|---|---|---|
| back (API) | `https://gestao-solar-production.up.railway.app` | **no ar** — `/health` → 200 |
| painel | `https://gestaosolar.up.railway.app` | **no ar** — 200 |
| portal (cliente) | `https://appgestao-production-15cb.up.railway.app` | **no ar** — 200, servindo `config.js` |
| Talk Solar | — | serviço ainda não criado |

O `api-gestaosolar.meuwatt.com.br` que o `eas.json` trazia responde **404** — é um domínio
que nunca foi apontado, e apontá-lo é trabalho pendente no DNS.

✅ **O portal do cliente foi publicado em 04/09/2026** e é o **terceiro serviço** do projeto
(`appgestao`), separado do painel de gestão por decisão do dono: gestão vai para
`adm.gestao.solar` e o cliente para `app.gestao.solar` (os dois domínios ainda a comprar e
apontar). O endereço que o código declarava (`appgestao.up.railway.app`) nunca existiu — o
domínio real que o Railway gerou é `appgestao-production-15cb.up.railway.app`.

⛔ **HISTÓRICO (Railway, até 22/10/2026):** o serviço `appgestao` não era ligado ao GitHub e o
portal subia com `railway up` à mão. Desde o Coolify, **push na `main` publica os apps sozinho,
inclusive o portal e o painel** (ver "Desde 22/10/2026 a produção é o COOLIFY"); o aviso abaixo, o
passo a passo "Publicar o portal" e as "Três armadilhas do deploy" só valem como registro.

⚠ **O serviço `appgestao` não está ligado ao GitHub**, então **não há deploy automático no
push**: cada mudança do portal exige um `railway up` à mão. Quem tiver acesso de conta deve
conectar o repositório e apagar este aviso. Enquanto isso, **um push que mexe só em `portal/`
não muda nada em produção** — e a armadilha não dá erro: o site continua no ar, com o código
antigo. Pior, o BFF SOBE no push (é o único serviço ligado ao GitHub), então numa mudança que
atravessa os dois o servidor anda e a tela não.

**Publicar o portal, em 12/09/2026 — três armadilhas, nesta ordem:**

1. **NÃO exporte `RAILWAY_TOKEN`.** A máquina já tem login de conta
   (`railway whoami` → `Paulo Renan Marquezini`), e é ele que enxerga os quatro serviços do
   projeto. O token do `.env.txt` é de escopo menor: com ele exportado, `railway status`
   mostra só `Gestao-Solar` e `gs-teste-permissao` — o `front` (painel) e o `appgestao`
   (portal) **somem da lista**, e `railway list`/`railway whoami` respondem `Unauthorized`.
   Isso parece "o portal está em outro projeto" e não está: está no mesmo, escondido pelo
   escopo do token.

2. **O `railway up` novo (CLI 5.45.7) sobe o REPOSITÓRIO INTEIRO, não a pasta atual.** Era
   assim que o portal ia ao ar (`cd portal && railway up`), e deixou de funcionar: o contexto
   passa a ter a raiz no topo, o `Dockerfile` do portal não está lá, o builder cai no
   **Railpack** e o deploy morre em ~25 s com `railpack prepare exited with an error` — o log
   mostra o builder listando `bff/`, `painel/`, `docs/`… O `Root Directory` do serviço não
   salva: ele vale para build vindo do GitHub, não para upload do CLI, em que o arquivo
   enviado É o contexto. Passar a pasta como argumento também não resolve
   (`railway up portal` → `prefix not found`).

   O que funciona: **montar o contexto fora do repositório** e subir de lá —

   ```bash
   CTX=/tmp/ctx-portal && rm -rf $CTX && mkdir -p $CTX
   cd "/c/Dev/Gestao Solar/portal"
   tar --exclude=node_modules --exclude=dist -cf - . | (cd $CTX && tar -xf -)
   cd $CTX && railway up --project ae0386b7-5b51-44fe-bb74-d41ac885903a \
       --service appgestao --environment production --detach
   ```

   Fora de um repositório git, o CLI sobe a pasta e o `Dockerfile` volta a ficar na raiz do
   contexto — que é o que o cabeçalho do `portal/Dockerfile` sempre disse que ele precisa.

3. **Confirme por ARQUIVO NOVO, nunca por status.** O SPA devolve 200 em qualquer caminho, e
   o deploy falho deixa a versão antiga no ar respondendo tudo. A prova é um arquivo que só
   existe na versão nova, conferido pelo tipo e pelo tamanho, com um caminho inexistente ao
   lado como controle:

   ```bash
   P=https://appgestao-production-15cb.up.railway.app
   curl -s -o /dev/null -w '%{http_code} %{content_type} %{size_download}
' $P/favicon.svg
   #   200 image/svg+xml 1966   ← o arquivo
   curl -s -o /dev/null -w '%{http_code} %{content_type} %{size_download}
' $P/marca/nao-existe.svg
   #   200 text/html 1602       ← o controle: 200 aqui é só o index.html
   ```

**Como provar o portal AO VIVO, sem a senha do dono.** Uma tela do portal só responde com
sessão: sem ela toda rota devolve 401, e o SPA devolve 200 em qualquer caminho — o que faz um
`curl` na rota parecer prova quando não é (200 ali é só o `index.html`). O caminho que funciona:

```python
# de dentro de bff/, com PYTHONPATH=.
from app.core.security import criar_token
token, expira = criar_token(2, minutos=20)   # usuário 2 = a conta do dono; CURTO e sem `sid`: não fica sessão aberta
                                             # (sem `minutos` nasce uma sessão de 30 dias na lista dele; 09/12/2026)
```

Para a API, `Authorization: Bearer <token>`. Para a TELA, Playwright (o chromium já está no venv
do bff) com a sessão gravada **antes do primeiro render** — o store a lê de forma síncrona, então
injetar depois do `goto` da rota final não adianta:

```python
pag.goto(f'{PORTAL}/entrar', wait_until='domcontentloaded')
pag.evaluate("([k,v]) => localStorage.setItem(k,v)",
             ['gs_portal_sessao', json.dumps({'token': token, 'expira_em': expira.isoformat(),
                                              'usuario': <GET /api/v1/auth/eu>})])
```

O valor do token nunca é impresso: ele nasce e morre dentro do processo. Sem esse caminho, a
conferência de uma entrega no portal para na porta — foi o que aconteceu numa leva de 04/09/2026,
em que os gates automatizados passaram e ninguém tinha aberto a tela.

Três armadilhas do deploy, todas já pagas:

- **`railway up` roda da raiz do repositório**, nunca de dentro de `bff/`. O serviço tem
  *Root Directory* em `bff/`, então subir de lá faz o Railway procurar `bff/bff/Dockerfile`
  e o deploy falha — sem derrubar o que está no ar, o que torna a falha fácil de não notar:
  o `/health` continua respondendo 200 pela versão antiga.
- **`railwayConfigFile` é ajuste de painel do Railway, invisível no repositório**, e o
  caminho dele é relativo à **raiz** (`portal/railway.json`), não ao Root Directory. Sem
  ele, o builder cai no Railpack, **ignora o `Dockerfile`** e o `entrypoint.sh` nunca
  escreve o `config.js`: o front sobe sem `window.__GS_API__`, chama a si mesmo, recebe o
  próprio HTML e o console diz `Unexpected token '<'` — longe da causa. A tabela de deploy
  do [`README.md`](README.md#deploy) traz o valor de cada serviço.
- ⛔ **NÃO exporte o token do Railway para publicar.** Esta linha já disse o contrário, e
  custou uma investigação inteira em 12/09/2026. O `.env.txt` traz um token de escopo
  estreito: exportado em `RAILWAY_TOKEN`, ele **esconde metade do projeto** — `railway
  status` passa a listar só `Gestao-Solar` e `gs-teste-permissao`, o `front` (painel) e o
  `appgestao` (portal) somem, e `railway list`/`railway whoami` respondem `Unauthorized`.
  O sintoma engana com perfeição: parece que os dois serviços estão em OUTRO projeto e que
  a máquina não tem credencial para eles. Estão no mesmo projeto, e ela tem.

  **A máquina já está logada na conta** (`railway whoami` → `Paulo Renan Marquezini`), e é
  esse login que enxerga os quatro serviços. Então, para qualquer coisa de Railway:
  `unset RAILWAY_TOKEN` primeiro, e só use o token do `.env.txt` se algum comando pedir
  explicitamente um escopo de projeto. Ver o passo a passo de publicação em §6.

**A carteira depende de duas ondas para não abrir em cinza.** `GET /api/v1/resumo` compõe
energia, paradas, cronograma, ordens e pendências de TODAS as usinas: contra os upstreams
reais isso levava 22 s, e a Visão geral tem um esqueleto só — a primeira tela do portal
ficava perto de meio minuto cinza, enquanto as outras respondiam entre 1 e 8 s. A rota
passou a aceitar `?blocos=energia|manutencao|tudo` e a tela faz as duas leituras em
paralelo, desenhando com a energia. **Ausente = tudo**, então qualquer chamador antigo
continua funcionando. Se uma onda nova precisar entrar, ela entra em `TODOS_OS_BLOCOS` —
bloco desconhecido é 400 com a frase, nunca coluna vazia sem explicação.

**A lentidão do relatório de manutenção era o pooler, não a consulta.** O gate
`validate_relatorio_manutencao.py` (no repositório do meuPlano, `backend/scripts/`; não existe
neste) mede o tempo numa usina real: com o pooler do Supabase
saturado (teto de 15 clientes em modo sessão), cada uma das 12 idas custava ~1,5 s e o
relatório levava 18–23 s; com o pooler livre, as MESMAS 12 idas custam ~200 ms e o total é
2,4 s. Antes de investigar consulta lenta, confira quantas sessões estão abertas contra o
banco — o erro `EMAXCONNSESSION` aparece nos logs quando o teto estoura.

**Não há CI: nada roda os gates além de quem desenvolve.** Não existe `.github/` neste
repositório. Os únicos automáticos são os que moram dentro do `docker build`, e eles não
cobrem todo mundo: o `build` do portal é `npm run check && vite build` (`check` = `tsc --noEmit &&
node scripts/regra0.mjs`), o do painel é `tsc -b && vite build && node scripts/classes.mjs` — o painel não passa pela regra 0, mas passa pelo `classes.mjs`: `className` com classe própria que não existe no CSS gerado (`botao` em vez de `btn-primario`, 28/09/2026) derruba o build. ⚠ Os testes do portal (`npm test`, vitest, `src/**/*.test.{ts,tsx}`) NÃO rodam no `check` nem no `build`: rode à mão. No app, `npm run check` já inclui o `npm test` (`node --test`). Um push
com tipo quebrado não é barrado em lugar nenhum: vira um deploy que falha no build e deixa
a versão antiga no ar, em silêncio. Front novo nasce com o `regra0.mjs` no `build`, ou
nasce sem gate.

**O healthcheck do painel mentia no Railway (histórico: a produção é o Coolify desde
22/10/2026), e o do portal não.** `painel/railway.json` aponta para
`/`, que devolve o `index.html` mesmo com o bundle quebrado — o Railway declarava saudável um
painel que não abre. O portal corrigiu isso com `location = /saude { return 200 "ok"; }` no
nginx e `healthcheckPath: "/saude"`. Os dois `railway.json` seguem no repositório com esses
valores. Ao criar serviço de front novo, copie o **portal**;
copiar o painel reintroduz o defeito.

**Testar contra o BFF local a partir do celular não funciona sem preparo.** O firewall do
Windows não tem regra para a porta 8100 — o `python.exe` do venv não é o `node.exe`, que já
tem permissão e por isso o Metro na 8081 funciona —, e o Android recusa HTTP em claro num
build release.

**O aplicativo deixou de ser maquete — e o `docs/TELAS.md` ainda não acompanhou.** O texto
que estava aqui dizia que só o login e a lista de Usinas liam do BFF, e que as demais telas
desenhavam `src/features/exemplo.ts`: **esse arquivo não existe.** Conferido em 04/09/2026,
os módulos de `app/src/features/` leem do BFF por `fetchWithCache` (`app/src/lib/cache.ts`,
e não o `lib/offline.ts` que a documentação citava), nas chaves `home`, `plants`,
`plants/{id}`, `billing`, `documents`, `notifications`, `manutencao`,
`manutencao/cronograma-{id}`, `manutencao/ordem-{id}` e `me/permissoes`.

O que **de fato** está desatualizado é o inventário de telas: a árvore de rotas do
`docs/TELAS.md` lista sete que não existem (`(tabs)/financeiro`, `usina/[id]/geracao`,
`usina/[id]/mapa`, `usina/[id]/manutencao`, `paradas/[usinaId]`, `pdf`, `config`) e não
lista quatro que existem (`(tabs)/manutencao`, `cronograma/[usinaId]`, `documento/[id]`,
`tarefa/[id]`). Reescrevê-lo contra as rotas reais é trabalho pendente, anotado lá.

---

## 7. O que NÃO existe (não invente)

- Não há gateway de pagamento. As mensalidades são cadastradas à mão no BFF.
- Não há endpoint `/equipment/{id}/history` no mw-api. O histórico de paradas do
  equipamento, quando for montado, sai do detector novo (`/shadow-breakdowns/queue`, linhas
  pelo `slot_id`) — nunca do coletor antigo (`breakdowns/range`).
- Não há junção automática entre a usina do meuWatt e a do meuPlano. O vínculo é a tabela
  `gs_plant_links`: a usina criada num sistema se registra sozinha, ligada só ao id de lá; dizer que
  duas são a mesma é sempre decisão do gerente (a parecida fica "a confirmar" — ver "O cadastro
  mestre da usina", §5). O gerente também cria a usina aqui ("usina nasce no GS", o dono, 25/11/2026; plano
  e estado das fases em `docs/USINA_NASCE_NO_GS.md`): oem-gs › Proprietárias › "Nova usina"
  (`POST /api/empresa/usinas/nova`: nasce no GS e, com o token da EMPRESA, no meuPlano; parecida = 409 com
  a lista; o meuWatt só entra quando a usina ganha coletor).
- O motor de PDF vetorial **não roda em React Native** — depende de DOM. Roda no Chromium
  headless do BFF.

---

## 8. Dependências fora deste repositório

Trabalho que precisa acontecer no meuWatt e no meuPlano:

| Onde | O quê | Estado |
|---|---|---|
| `mw-fe` | Rota de impressão headless: `?relatorio_pdf=<doc>&usina=<slug>&mes=AAAA-MM`, com `<doc>` = `geracao` ou `paradas` (`RelatorioPdfBot.tsx`); o PDF sai em `window.__mwRelatorioPdf` | **feito** — é o que `bff/app/services/relatorio_pdf.py` abre |
| `mw-api` | Token pessoal para o BFF (`/auth/tokens`, migration 133) | **feito e no ar** (13/08/2026) |
| `meuPlano` | Token pessoal equivalente (migration `jt00pat11ok0`) | **feito e no ar** (13/08/2026) |
| `meuPlano` | `_TETO_NIVEL_CLIENTE` respeitar `nivel_acesso` (teto 2) | **feito** (`tools_consulta.teto_do_cliente`: o nível da conta, limitado ao teto 2) |

As duas pontes apontam para produção: `api.meuwatt.com.br` e `api.meuplano.solar` (padrões de
`meuwatt_api_url` e `meuplano_api_url` em `bff/app/core/config.py`; até 17/10/2026 a do meuPlano era
`meuplano.up.railway.app`, e foi contra ela que a ponte foi testada).

**Paradas vêm do detector NOVO do meuWatt** (`GET /shadow-breakdowns/queue?plantId=`, o da
tela de Paradas de lá), desde 24/10/2026 — `bff/app/api/v1/paradas.py`. O coletor antigo
(`/plants/{slug}/breakdowns/range`, que respondia 500 em todas as usinas) saiu do cliente e
da sonda; regra da casa: não volta. O detector pede o id NUMÉRICO da usina (vem de
`GET /plants/{slug}`); só a linha `material` é parada; e a `run` da resposta diz que período
ele analisou — "não analisado" sai nulo, nunca "nenhuma parada". A régua é UMA
(`paradas.ler_do_detector`): a tela e o bot do WhatsApp (`assistente_geracao.paradas`) contam a
mesma parada, a mesma perda (nula onde o detector não fez a conta) e o mesmo "não analisado".

**Classificar paradas pelo WhatsApp** (dono, 07/11/2026: "caíram várias usinas hoje, quero um fluxo HIPER COMPLETO e
DIDÁTICO no WhatsApp para eu classificar as paradas sem precisar ir no site"; `bff/app/services/assistente_paradas.py`).
O passo a passo é do SISTEMA, não da IA: só o pedido CLARO começa sem ela ("classificar paradas", "classificar as
paradas de ontem/da semana", "paradas de hoje", "o que caiu hoje", com a usina exata no fim); pergunta ("quantas faltam
classificar?", "a de ontem já foi classificada?") e data que não se lê com certeza ("anteontem", "do dia 03/11", "mês
passado") vão à IA, que chama `classificar_paradas` ou `paradas_a_classificar` (só conta) com as datas. Com a
classificação aberta, o texto que não é resposta da pergunta de agora vai à IA; o título do botão, a opção exata e
«parar» valem as 12 h (o toque no botão também), o TEXTO LIVRE (observação, OS, motivo) só até 30 min depois da
pergunta, e o sim/não SOLTO só dentro desses 30 min e se NADA mais saiu para a pessoa depois da pergunta do fluxo
(`_saiu_outra_coisa`: a última linha dela no Log do bot, `gs_bot_registros`, é do fluxo, e nenhum aviso do motor em
`gs_notificacoes_enviadas`, pela conta ou pelo número, saiu depois) — senão o «sim» que respondia a IA, ou o «ok» ao
aviso «Tietê parou», gravava a classificação. O "Enviar teste" do adm-gs só fica no gateway e não é olhado. Com uma ação na fila (vencida inclusive), o texto solto é dela. Na observação só desvia a pergunta («?») ou o pedido de começar a classificar, nunca a 1ª palavra; na OS vale
o número dito numa frase («a OS é a 1638», «nº 1638»; «1638 e 1640» guarda as duas) e sim/ok não viram observação. O
fluxo lê o texto MASCARADO (sem a senha de atuação; o número de 6 a 8 dígitos que NÃO é a senha é resposta, não
tentativa) e a cópia do gateway passa pelo `_guardado`, cortada no teto de 4.096 dele. Resumo
por usina → cartão de cada parada → motivo › origem › causa › causa raiz (o `/breakdown-options`, o filho pelo
`parent_ids` do pai; até 3 opções botões, até 10 LISTA interativa — tipo `lista` do gateway, o toque volta no `botao` —,
mais o Flow `gs_escolha_uma`; uma opção só é escolhida sozinha e dita) → "afeta a disponibilidade contratual?" (Passo 5 de 5, botões Sim, afeta / Não afeta = o "Causa externa" do meuWatt; a sugestão do motivo vai no texto — dono, 07/11: o «Causa externa? … Confere?» não dizia que era a disponibilidade) → observação
→ OS → confere → Confirmar. Grava com o token DA PESSOA em `POST /breakdowns/classify-bulk`, nos `live_id` da parada AO
VIVO casada (nunca no id do detector), relendo o `/compare` antes para não sobrescrever o que o site classificou (sem
conseguir reler, NÃO grava; e a usina tem de seguir no alcance da pessoa — a janela de segundos entre reler e gravar só
fecha no meuWatt, que não exige `classified_at IS NULL`);
"Não foi parada" é o `suppress` com a nota; depois de gravar oferece "Aplicar às N" do mesmo dia e usina. O que é "a
classificar" e o que é UMA parada (os inversores que caíram juntos) é a porta de `build_shadow_units`/`a_classificar`
do mw-api (`src/shadow_breakdowns/units.py`) sobre `/queue` + `/compare` — mudou lá, muda aqui. Estado no banco
(`gs_fluxos_paradas`, um por pessoa, 12 h desde o último passo); botões `pc:<tok>:<ação>`, o `tok` muda a cada pergunta
e o toque `pc:` é tratado ANTES do "botão de resumo antigo" do helper; só o toque VÁLIDO (o fluxo andou) derruba a
ação que esperava o Sim, e a ação que a IA arma junto com o começo da classificação não fica esperando. 403 do
meuWatt = o papel da pessoa na usina não classifica (só admin, admin do sistema e operador): o bot diz e encerra.

**OS do meuPlano pelo bot: sem GERENTE, não há proposta** (o Renan, 10/12/2026: pediu a OS de Ibitinga, o meuPlano a
propôs sem ele de gerente, a IA escreveu "O Renan (gerente) não apareceu na proposta" e o Sim, logo embaixo, a criou
assim; diagnóstico em `docs/planos/2026-12-10-os-sem-gerente.md`). A prévia das ações que CRIAM OS
(`assistente.CRIAM_OS`, `bff/app/services/assistente.py:388`: `criar_ordem_servico` e `analisar_relato_de_campo`)
tem de trazer a linha `kind="gerente"`; sem ela, `_proposta_do_meuplano` (`:394`) NÃO propõe e devolve à IA o erro
`SEM_GERENTE` (pergunte à pessoa quem é o gerente), também no próximo passo de um pedido em vários Sim
(`_seguir_no_meuplano`). É o contrato com o meuPlano (lá, `tools_om._resolve_gerente`: o gerente dito, senão quem
pede se gere OS, senão o gerente dele ou o padrão da empresa, senão a pergunta; a prévia traz sempre as linhas
`gerente`, `lider` e `auxiliares`); mudar o `kind` lá cala a criação de OS aqui. Nada lê a prosa da IA; a instrução
da proposta só pede que ela não escreva aviso no lugar de pedir a correção. Teste: `tests/test_assistente_os_gerente.py`.

**Relatório mensal NÃO REVISADO** (dono, 11/11/2026: "somente quando pedir por WhatsApp ou bot … será enviado, porém,
com marca 'relatório não revisado'"): `relatorio_pdf` com o mês SEM relatório emitido pela equipe (geração ou
paradas; o resumo executivo não tem) não diz mais "não há": pede o PDF não revisado ao gerador
(`helper_bot.relatorio_nao_revisado`; nos dois caminhos o navegador sem tela usa o token do meuWatt DA PESSOA): desde
26/11/2026, com `RELATORIO_PDF_URL=interno`, é a própria API do GS (`bff/app/services/relatorio_pdf.py`: abre
`app.meuwatt.com.br/?relatorio_pdf=…` num Chromium sem tela, um por vez, fila de 3); com outra URL, ou vazia (cai no
`HELPER_BOT_URL`), segue o caminho de antes (`POST /relatorio/pdf` pelo MESMO túnel e chave do helper →
`meuwatt-relatorio-pdf` do srvclaude), com carimbo em toda folha e, no de geração, os comentários da IA
do relatório (mw-analise) marcados como dela. O de geração leva ~3 min quando a IA ainda não comentou o mês: o bot avisa
antes. Mês com relatório emitido segue mandando o arquivo de sempre. Teste: `tests/test_relatorio_nao_revisado.py`.

**Conta de energia pelo WhatsApp** (dono, 17/11/2026: "enviar uma conta de energia, falar a usina, o bot analisar e
enviar a prova, mostrando os valores lado a lado, da conta e o que ele retirou; se o usuário aceitar, o bot salva a conta
de energia no projeto e o relatório já é atualizado"; `bff/app/services/assistente_conta.py`, ferramenta
`conta_de_energia` da parte meuWatt). O PDF é o que a pessoa mandou (o mesmo guardado do `assinar_pdf`, escolhido por
`assistente_pdf.escolher`) e abre com o pypdfium2, numa thread só e fechando tudo o que abre (o PDFium não aguenta duas
threads, e o erro derrubaria a API); com senha, a que ela escreveu (vai a `ctx.segredos`): a do meuWatt não se lê, a
trava de 30/09 continua (o cliente não tem as rotas `/pdf` nem `/password` da fatura). As linhas de cada página são
remontadas pela posição das letras (o texto corrido da Elektro solta os rótulos de um lado e os números do outro) e a IA
(a ponte, `_llm(..., teto_s=170)`; na conta digitalizada, a imagem da página) copia cada valor como impresso. Quem
confere e soma é o código, e nada se salva sem: a UC que a usina JÁ tem no meuWatt, impressa na conta (a IA trocava pelo
"Seu código" do boleto); cada número numa linha de energia INJETADA com o rótulo; a leitura do medidor × a constante
fechando o consumo em 1 kWh, SEMPRE, com as leituras lado a lado numa linha de injetada e a constante impressas (a
coluna "Faturado" da CEMIG está na mesma linha da "Registrado", e as leituras da energia ATIVA fechavam com ela; na
digitalizada é a única conferência); nenhum posto repetido nem esquecido (par andando na "kWh Injet." da CEMIG sem posto;
o registro total "ENERGIA INJETADA" da Elektro batendo com a soma); e as duas datas do período lado a lado na conta, de
20 a 40 dias (na Elektro os rótulos das datas são desenho: o par deslocado também tinha 31 dias). A regra veio das contas que já
estavam no meuWatt (5 usinas): o MWh é a energia INJETADA medida (ponta + fora ponta; na CEMIG, HFP + HP), nunca a
compensada; o mês é o do MEIO do período de leitura (a Elektro "Outubro/2026" lê de 31/08 a 30/09 = setembro; a que lê
no dia 1º, de 31/08 a 01/10, também). A prova é UMA imagem por conta: a UC, o titular, o período e cada energia (só o
rótulo e o número, no tamanho da conta) recortados ao lado do que o bot leu, com a conta do medidor; na digitalizada, a
página inteira. A proposta só sai com a prova no chat, avisa mudança de mais de 5% no valor e conta "N conta(s)" (com
duas, "Salva o TR-01" pergunta de novo em vez de gravar as duas); o Sim (para quem o meuWatt deixa gravar valores: admin da
plataforma ou admin O&M da usina; o dono vê a prova, mas não salva) relê a conta do mês NA HORA e grava pelo salvar de lá
(o upsert de UC × mês, que troca TODOS os campos: vai o que a conta já tem, o MWh novo, a UC se faltava; titular e
tarifa nunca vêm da IA), com o PDF em base64 como nova versão e a senha que o abriu. A resposta relê o que o relatório de
geração mostra (a conta do `ReportView` do mw-fe: a soma das UCs do mês, as que faltam e o Δ com a fronteira SSU,
"conciliado" abaixo de 1%) e, se o PDF mensal já foi emitido (`/reports/existing`), avisa que ele fica com o valor
antigo até a equipe gerar de novo. "Salva" confirma (a família "salvar" do `assistente_helper._FAMILIAS`). Achado nos
exemplos: Ouro Fino 09/2026 está com 143,5 MWh no meuWatt e a conta diz 144,9 (o HP ficou de fora).

**Câmeras pelo bot: o meuGuarda** (dono, 11/11/2026: "integrar já, criar rotina de teste e ligar para todos"; spec em
`/root/DEVV/CFTV/docs/bot-gs.md`, dúvida do meuGuarda é do terminal CFTV; `bff/app/services/assistente_meuguarda.py`):
`cameras` (online, alarme ligado ou desligado até quando e por quem, alarmes abertos em resumo), `ver_camera` (link
pessoal de 15 min que abre a câmera ao vivo SEM login: vai pelo `ctx.rodape` e entra em `ctx.segredos`, então some do
Log do bot e da cópia do gateway), `foto_camera` (a foto de agora, ~6 s; 504 = o PC da usina não respondeu) e
`alarme_cameras` (ligar ou desligar a detecção: ação com o Sim, motivo obrigatório para desligar, sem prazo volta no
horário de religar da usina) e `classificar_eventos` (classificação EM MASSA dos eventos: o resumo diz quantos e de
quais câmeras pelo `/api/alarmes/contar`, o Sim roda o `/api/alarmes/classificar-lote` com o MESMO filtro; a classe
sai do motivo — gente trabalhando = manutenção, mesmo dito "desclassificar" —, sem período é o dia de hoje de
Brasília, só os sem classificação). O nome falado casa com a lista de lá (`escolher`: "perímetro 3" → "Perímetro 03"; "3"
sozinho é ambíguo e a IA pergunta). Identidade: a SESSÃO do GS da própria pessoa (`criar_token_empresa`/`_tecnico`/
`criar_token`, portão no `X-Portao`), conferida lá no `/eu` daqui; nenhuma chave nova, e a plataforma não usa. ⛔ **Modelo do
dono (11/11/2026, mockup aprovado): o GS libera o ACESSO, o meuGuarda dá as permissões, e aqui se liga só a ATUAÇÃO pelo
WhatsApp.** `gs_users.meuguarda_liberado` é o acesso (oem-gs → Usuários, linha meuGuarda; vai no `/eu` dos três portões
e na asserção como `meuguarda`, e o meuGuarda recusa o falso — "desligar no GS = fica fora"; a plataforma sempre
entra; quem existia em 11/11 ficou liberado, conta nova nasce sem). Consultar câmeras pelo WhatsApp vem com o acesso
(`assistente_meuguarda.LEITURA`). `bot_meuguarda` passa a ser só a atuação (`ATUACAO`: desarmar, rearmar, classificar
eventos), sem token (`BOT_TOKEN` = `None`) e só com o acesso (`cadastro.liberar_bot` recusa sem ele; tirar o acesso
tira a atuação). O que a pessoa tem LÁ (papel, usinas, permissões, Telegram) a tela Usuários lê com a sessão do
próprio gerente (`GET /api/empresa/meuguarda/pessoas` → `/api/pessoas` e `/api/papeis` de lá; usinas vazio = todas,
menos no papel Cliente; quem não está lá ainda não entrou), só para conferir. O cadastro pelo bot liga o acesso e a
atuação junto com as outras partes. Além disso, valem as permissões da pessoa NO meuGuarda (`cameras.aovivo.ver`,
`alarmes.tratar`): a recusa de lá vai como veio. Rotas no catálogo da sonda (`MEUGUARDA`, todas
`sonda=False`: exigem a sessão de uma pessoa) e na tela Rotas do adm, com o `/api/saude` no alto. Base:
`MEUGUARDA_API_URL`, padrão `http://meuguarda-api:8000` (apelido fixo na rede interna, como o gateway). **"Entrar com o
Gestão Solar" no meuGuarda e no TermoVision** (o TermoVision "igual meuguarda", pedido do dono, 11/11/2026: o login de
lá, que era pelo meuPlano, passa a ser pelo GS): a página `/entrar/<produto>?volta=` do portal, do oem-gs e do adm-gs
(sem sessão, entra e volta para ela) chama `POST /api/sessao/<produto>`, que confere a sessão pela GUARDA do próprio
portão e devolve a `volta` com a asserção no fragmento (`login_externo.assinar_login`: audiência = o produto, mais
apelido, perfil, portão, empresa e se o gerente liberou — `meuguarda`/`termovision`; o do TermoVision leva também o
`meuplano_id`, como ele reconhecia quem já entrava). A `volta` só vai para `sessao.VOLTAS` (lista fixa por produto:
senão, redirecionamento aberto); a rota genérica é a ÚLTIMA do arquivo (há teste de que as fixas vêm antes). A tela de
entrar do PRÓPRIO produto também aceita o apelido e a senha do GS, servidor a servidor: `POST
/api/v1/auth/produtos/<produto>/assercao` devolve a mesma asserção. Botões "Abrir o meuGuarda/TermoVision" nos três
portões (`GET /api/sessao/produtos`: só os liberados). **Botão do helper** (28/11/2026): o mesmo
`GET /api/sessao/produtos` devolve `helper` para quem tem o helper liberado no bot (`usuario.bot_helper`) e entra no
meuWatt (`usuario.entra_no_meuwatt`); sem o `bot_helper`, `POST /api/sessao/helper` (a rota genérica
`/api/sessao/{produto}`) é 403. O helper não tem passe próprio: entra com o passe do MEUWATT
(`login_externo.assinar(usuario, Produto.MEUWATT, …)`), que vai no fragmento (`#assercao=`). É a ÚNICA volta em `http`
(`login_externo.SO_HTTP`): o helper (`HELPER_WEB_URL`, padrão `http://helper.gestao.solar`; `dev-helper.gestao.solar`
também é aceito) só existe pela VPN e ainda não tem certificado; o fragmento não sai do navegador. Do lado de lá, é o
helper 2.52.1 que entra com esse passe sem pedir a senha (commit `b142c30` deste repositório); desde a 2.56.2 a aba nova não mostra a tela de login enquanto troca o passe, só "Entrando pelo Gestão Solar…" (a recusa reabre o login com o motivo). Os botões dos sistemas, no portal e no oem, abrem a aba NO clique e só depois a mandam ao endereço com o passe (o Renan, 02/12/2026: "preciso clicar umas 10x em helper"; aberta depois da resposta, o bloqueador de pop-up pode barrá-la). Não "corrija" para https. A entrada ÚNICA, para qualquer conta ("no final é tudo o mesmo login",
o dono): `gestao.solar/entrar/<produto>` (portal) segue direto com a sessão de dono de usina e, sem sessão, pede o apelido
e a senha do GS de qualquer conta (`POST /api/sessao/<produto>/com-senha`, a volta conferida antes da senha); é o botão
do TermoVision. **O GS é o autenticador** (o dono, 12/11/2026: "não quero fazer login, já estou autenticado via Gestão"):
a senha digitada ali deixa a sessão de ENTRADA (`security.criar_token_entrada`, escopo `entrada`, 30 dias, renovada a cada
uso), guardada no navegador em gestao.solar (`gs_entrada`); as próximas entradas e o "Importar do TermoVision" do meuGuarda
passam sem senha. Ela SÓ gera asserção: `_sessao` a recusa fora de `_conta_do_portao` (trocar de papel com ela emitiria
a sessão inteira de um portão) e nenhuma guarda de portão aceita o escopo. A delegação de 90 dias que o meuGuarda propôs
(o servidor de lá obtendo sessões do GS em nome da pessoa) NÃO foi feita: daria ao meuGuarda as sessões de gerente. A sessão do meuGuarda aberta pelo GS não vence (decisão do dono lá): desligar o acesso aqui chama o
`/api/pessoas/{apelido}/encerrar-sessoes` de lá com a sessão do gerente (`empresa._tirar_do_meuguarda`). Exceção consciente
(12/11/2026): a asserção do TermoVision pode voltar também ao MEUGUARDA (o botão "Importar do TermoVision" do mapa: o
servidor de lá a usa uma vez para copiar o orto e sai), para o dono não digitar senha; só nesta direção. O acesso ao TermoVision é `gs_users.termovision_liberado`
(migração `e4a6c8d0f2b4`, linha TermoVision na tela Usuários; quem existia ficou liberado). Os dois não são `Produto`
daqui (não têm token nem conexão), só recebem o login.
Banco de perguntas: os casos com `origem`
"meuGuarda"; `"sem": ["bot_meuguarda"]` (a atuação) ou `["meuguarda_liberado"]` (o acesso) num caso tira só naquele
processo (`testes-ia/rodar.py`).

**Comprovante de pagamento pelo bot: o minhaFatura decide** (15/12/2026; plano em claude.ai/artifact/5q6KEwvKByV3kq2EGtCZb1): a
foto/PDF, o texto e o botão de quem NÃO é da equipe (número sem conta, ou conta de portão cliente:
`assistente_minhafatura._e_cliente`) passam primeiro por `mf.comprovante`, logo antes do ramo `user is None` de
`assistente._atender`: a mídia vai a `POST /api/interno/bot/comprovante` de lá (base64; no máximo 6 arquivos por hora por
número) e o texto/botão a `/resposta`. `atende: true` traz a frase pronta (e até 3 botões `mf:…`), que sai como veio e fica
no Log do bot com a ferramenta `minhafatura_comprovante`; `atende: false`, erro ou o minhaFatura fora = o turno segue como
sempre. Nenhuma decisão nem frase do comprovante mora aqui. E `POST /api/v1/interno/minhafatura/avisar` (chave do
minhaFatura) avisa o gerente de lá pelo push do aplicativo do GS (sempre que há aparelho) e pelo WhatsApp (na janela de 24
h), dizendo o que saiu.

**Faturas pelo bot: o minhaFatura** (13/12/2026; plano em `docs/plano-bot.md` do repositório `gestaosolar/minhafatura`;
`bff/app/services/assistente_minhafatura.py`, cliente em `clients/minhafatura.py`): a porta de lá
(`<MINHAFATURA_WEB_URL>/api/interno/bot/{catalogo,quem,consulta}`, só leitura, com a `MINHAFATURA_CHAVE_INTERNA` em
`X-Chave-Interna`) recebe QUEM pergunta e decide o que a pessoa vê; aqui só se repassa. ⛔ **Vocabulário (regra do dono,
13/12/2026): por lei não se vende energia, é LOCAÇÃO DE USINA.** O cliente ALUGA a usina, a geração dela vira CRÉDITO na
conta de energia dele e ele paga a LOCAÇÃO (o aluguel): "fatura da locação da usina", "créditos da usina", "economia na
conta de energia"; nunca "fatura de energia solar", "pagar/comprar/vender energia" nem preço por kWh. A regra vai ao
modelo nos dois prompts e na descrição da ferramenta (`assistente_minhafatura.VOCABULARIO`), as descrições do catálogo
de lá são repassadas como vêm, e um teste varre as frases do módulo. Duas ferramentas: `minhafatura`
(roda UMA consulta do catálogo de lá, que entra no prompt e fica guardado 10 min; a lista não é fixada aqui) e
`duvida_de_fatura` (dúvida, reclamação, negociação e pedido de desconto não são com o bot: o sistema põe ao pé da
resposta o contato `duvidas_com` de lá, em texto com o link `wa.me`, porque o gateway ainda não manda cartão de
contato). O PDF da conta de energia vai como documento (só endereço https do minhaFatura, a régua de
`interno_minhafatura._do_minhafatura`); o link da fatura vai pelo `ctx.rodape` e entra em `ctx.segredos` (abre a fatura
sem login); o PIX copia e cola vai numa mensagem só dele. Quem: (1) a conta do GS com `gs_users.bot_minhafatura`
(migração `e5a7c9d1f3b6`; nasce desligada, sem token, `BOT_TOKEN` = `None`; só liga com `minhafatura_liberado`, e tirar o
acesso tira a parte: `cadastro.liberar_minhafatura`; oem-gs › Bot do WhatsApp e a linha minhaFatura da tela Usuários),
identificada com os MESMOS dados do passe de entrada (`assistente_minhafatura.identidade`; um teste compara com
`login_externo.assinar_login`); (2) o número que o GS NÃO conhece: antes do aviso de número não cadastrado, o bot
pergunta `POST /quem {"telefone"}` (`de_fora`; o "sim" vale 5 min, o "não" 10 min e a falha 1 min, em memória) e, se
for cliente ou vendedor de lá, atende só com as duas ferramentas e a identidade `{"telefone"}`
(`assistente._atender_de_fora`: só texto, só leitura, conversa guardada pelo número com `gs_user_id` nulo, linha no
Log do bot sem conta). O minhaFatura fora do ar, ou sem a chave neste servidor, não muda nada para ninguém: o número
desconhecido recebe o aviso de sempre. Rotas declaradas em `sonda.MINHAFATURA` (não sondadas). Fora do conector do
Claude (`api/v1/mcp.py`) e do banco de perguntas por enquanto.

**Entrar sozinho nos produtos** (01/12/2026, o dono: "se eu estiver logado no gestão solar, quando eu entrar em qualquer
produto é para entrar automaticamente"; contrato em `docs/CONTRATO_PASSE.md`, 2b): além do navegador em gestao.solar, a
sessão de ENTRADA vai num COOKIE `gs_entrada` para todo `*.gestao.solar` (HttpOnly, SameSite=Lax, Secure, só no caminho
`/api/sessao`; `api/v1/sessao.py`), porque a sessão de cada portão mora no localStorage do endereço dele e a página de
entrar não a enxerga. Nasce no login de qualquer portão (`POST /api/sessao/lembrar`, chamado por `painel/src/lib/api.ts`
e `portal/src/lib/api.ts`) e morre no "sair" e no "encerrar". A página `gestao.solar/entrar/<produto>` tenta o cookie
antes do formulário; com `&silencioso=1` nunca mostra o formulário: sem sessão no GS, volta ao produto com
`#gs=sem_sessao`, e ele mostra a tela de entrar dele. Fora de `gestao.solar` (localhost, sslip) o cookie fica sem
domínio. Teste: `bff/tests/test_entrada_automatica.py`.

**Tracker travado** (dono, 08/11/2026; push do aplicativo, `services/avisos.trackers_por_usuario`): o meuWatt detecta
o travamento (bit de falha do controlador 10 min seguidos) e guarda os comandos do helper (mw-api 4b9fadb); daqui se
lê `GET /plants/{slug}/trackers/incidents` com o token de quem enxerga a usina (e `…/trackers/events` só com tracker
travado) e sai um toque por aviso: travou, "não voltou" (o comando do helper não destravou, agir manualmente) e a
volta (automática, pelo helper por X, ou sem comando: falta classificar no meuWatt). Só para quem o gestor deu
`notificacao.tracker_travado` (adm-gs → permissões do cliente); a volta só sai para quem recebeu o "travou", menos a
pendência de classificar, que sempre sai. Trava de repetição em `gs_avisos_enviados`, como as paradas.

**Diagnóstico: a CAUSA do que parou** (dono, 13/11/2026: Pirapozinho teve 47 e 27 de madrugada, os oito inversores dos
TR-01/TR-02 não ligaram e o aviso dizia só "parado": "uma varredura de rotina … uma matriz"). `services/matriz.py` é a
fonte única: cada função ANSI do relé (27, 59, 59N, 47, 81, 50/51, 67, 32, 46, 49, 26, 63, 86, 50BF) e as condições
(NAO_LIGOU, relé sem comunicação, fase zerada na medição) com o que é, as causas em ordem, o que conferir e o que fazer;
`do_codigo` lê o código como o relé escreve ("27A", "51G"). `services/diagnostico.py` cruza as paradas de HOJE do
detector (por skid) com os trips dos relés de proteção do skid (12 h antes; o mesmo trip em 2+ relés no mesmo minuto =
REDE), o trip ativo (skid desarmado agora), o relé mudo e a fase zerada, que a tela Leituras do meuWatt
julga (`GET /plants/{slug}/readings`, mw-api `readings/`: 15 min sem leitura válida E duas voltas do coletor sem
medida dele, porque o `comm` sozinho fica falso numa leitura vazia de um minuto, Tietê 13/11, e o tempo sozinho dava
alarme falso de madrugada; uma fase abaixo de 10% das outras nas duas últimas leituras). Se a tela Leituras não
responde, a reserva (`_da_reserva`) usa a regra de antes pelo monitoramento e o bot diz isso. O X "já sei" de lá (dono, 14/11/2026:
"coisas que eu já sei", o relé do Skid 3 de Pirapozinho que não lê a fase A) deixa o achado `conhecido`: a varredura não
o avisa e o bot diz que é sabido, com a observação; `leituras_usina` lê a tela e `marcar_leitura` marca (ação com Sim,
com o token do meuWatt DA PESSOA: só o papel de operação na usina grava); parada por falha de comunicação sem
trip não vira achado (faltou o dado, não a energia: Pereiras 13/11); `com_helper` lê ao vivo pelo helper (só
leitura) o relé mudo (o helper também não alcança = o relé/barramento; alcança = o coletor do meuWatt) e os inversores
do skid (estado, hora da partida, falha, alarme). A varredura é o motor de 10 min (`api/v1/avisos._diagnosticos`): vai
a quem tem "Usina parada", por push e, para quem falou com o bot nas últimas 24 h, a mensagem inteira no WhatsApp
(fora da janela a Meta pede template aprovado, que o diagnóstico não tem: só push); a trava é a chave do achado em
`gs_avisos_enviados` (estado sem começo, como o relé mudo, avisa uma vez por dia) e o WhatsApp entra em
`gs_notificacoes_enviadas` (tipo `diagnostico`). O bot tem `diagnostico_usina` (a mesma régua; com `codigo`, a matriz).
**Livro do bot** (`docs/LIVRO_DO_BOT.md`, pedido do dono em 24/11/2026: "precisamos de um livro de aprendizado para
esse bot"): cada lição com as palavras dele, o caso, a regra que a aplica e o teste; lição nova entra lá JUNTO com a
regra e o teste (`test_livro_do_bot_tem_as_licoes_que_o_diagnostico_cita` reprova a citação sem lição). A 1ª: dois
DJ BT não desligam juntos de manhã; sem trip à vista e sem comunicação, o provável é trip.

**Fonte, hora da leitura e hora do acontecimento** (o dono, 02/12/2026, depois do falso "SKID-02 desarmado" de Porto
Ferreira: "quero comprovação que o bot NUNCA irá enviar informações antigas … além do horário da leitura e fonte, o
horário do acontecimento; se foi trip, o horário do trip"): a última linha de toda resposta do bot e da automação com IA
é do SISTEMA (`assistente.linha_da_fonte`): a fonte pelo módulo da ferramenta (`FONTE_DO_MODULO`; módulo novo sem lugar
ali reprova `test_fonte_do_bot.py`) e a hora da `coleta` que a ferramenta devolve (sem ela, a da consulta; o helper "ao
vivo"); sem consulta e com número, "nenhuma consulta nesta mensagem". O valor pontual vai com a hora da leitura e o
acontecimento com a hora em que aconteceu (o prompt); a medida do relé com mais de 20 min sai nula, com a hora dela. Os
avisos do diagnóstico seguem a lição 2 do livro: "🕒 Aconteceu" e "Fonte" em toda mensagem, o trip só explica a parada
do dia se aconteceu junto dela (`JANELA_TRIP_DIA`), "desarmado agora" só com o relé lido agora sem energia, o "parado"
que uma leitura fresca desmente não sai (`Achado.contradito`), um aviso por evento e nada do que voltou há mais de 30 min
(`avisos.VOLTA_RECENTE`, `um_por_evento`). Prova: `tests/test_nunca_dado_velho.py`, o dia 02/12 volta a volta.

**A trava de horário** (o dono, 02/12/2026, depois de três "skid DESARMADO agora" às 18:56 com os trips da manhã: "toda
mensagem da IA passará por um filtro de horário, o gestão pede: qual horário do evento, se for superior a 1 hr não será
entregue"; `services/trava_de_horario.py`, lição 3 do livro do bot, com o fluxograma): toda mensagem que o sistema manda
SOZINHO leva a hora do EVENTO (`evento_em`) e, sem ela ou com mais de 1 h, não sai. Duas camadas: quem monta o aviso
pula o velho (`barrados`), e os envios recusam de novo: `push.enviar` e `whatsapp.enviar_template` EXIGEM `evento_em`;
`whatsapp.enviar_conteudo` exige quando a `origem` é de aviso (`trava_de_horario.PROATIVAS`). Aviso novo passa a hora do
evento; origem nova de aviso entra em `PROATIVAS` (`tests/test_trava_de_horario.py` varre o código e reprova). A resposta
ao que a pessoa perguntou não passa pela trava. O aviso que esperava a próxima mensagem da pessoa (automações) vence em
1 h, não mais em 24 h. E "skid DESARMADO agora", de dia ou de noite, só com o skid sem gerar desde o trip (o histórico de
5 min do relé, `diagnostico._gerou_depois`): o que gerou depois foi religado, mesmo sem a linha de limpeza; a tensão do
relé não prova nada (ele mede do lado da rede).

**Strings que a equipe já conhece** (dono, 25/11/2026: "o inversor 13 possui uma string a menos … a resposta da
diferença de geração entre inversores seria a mesma, porém ele ia dizer que falta uma string e, se tivesse, geraria X e
estaria ok"): o «já sei» da string é o MESMO X da tela Leituras do meuWatt (`PUT /readings/marks` com `equipment`
"inverter", a VAGA e `string_<n>`). `marcar_strings` marca com o Sim e o token da pessoa; sem `strings`, as que o meuWatt
dá com problema, e se a pessoa disse quantas (`quantas`) e o meuWatt mede outro número, a lista volta para ela escolher
(o Inv 13 de Pirapozinho tinha DUAS zeradas, a 6S27 e a 6S28). `geracao` põe em cada inversor as strings com problema
(`readings/strings`, a regra é de lá, `texto_da_string`) e o que ele geraria com elas: num dia, a energia mais a perda
que o meuWatt conta; em vários dias, só com as strings paradas o período todo, pela potência delas. `leituras_usina`
mostra as strings junto dos relés. Sem a resposta das strings, a comparação diz que não as leu.

**Unifilar num link só de ver** (dono, 25/11/2026: "me dê o diagrama unifilar da usina X … um link público e temporário
do diagrama que a gente fez pelo helper Splendor … nesse link não posso atuar, apenas ver; para atuar, eu envio pelo
WhatsApp e vejo ao vivo pelo link"): `diagrama_unifilar` (parte helper) põe ao pé da resposta
`https://api.gestao.solar/publico/unifilar/<link>/` (`ctx.rodape` e `ctx.segredos`: fora do Log do bot e do gateway). O
desenho é o do helper no modo "somente ver" (2.51.0, meta `mw-uf-ver`): `api/v1/unifilar_publico.py` serve a página e os
dois arquivos dela, buscados pelo túnel (o filtro do srvclaude deixa passar só `GET /static/unifilar.{html,js,css}`,
com a chave do chamador), e o documento pela porta do bot (`/api/religa/documento` com `publico`: sem IP, porta,
endereço Modbus nem série, helper 2.51.2) com o token do meuWatt de
quem pediu. O link é assinado aqui, sem tabela (`services/unifilar_publico.py`): a pessoa, a usina e a hora; vale 2 h,
cai com o "encerrar todas" e, a cada leitura, confere de novo o helper liberado no bot e a usina no recorte dela. Nada
ali comanda: atuar continua pelo WhatsApp, com a senha de atuação. A API serve essa página como serve a do login do
conector (exceção ao "a API não serve tela": ela é do helper, aqui só passa). Se o helper perder o modo "somente ver",
`pronto()` falha e o bot não manda link quebrado.

---

## 9. Git e deploy

Trabalhar em `main`. Repositório: `https://github.com/plataforma-meuwatt/Gestao-Solar`.

**Sempre commitar, sempre publicar, sempre mandar o OTA.** Não deixar trabalho parado no
working tree. Um push que muda o `app/` sem OTA correspondente não chegou em ninguém.

### ⛔ Desde 22/10/2026 a produção é o COOLIFY da KingHost, não o Railway

Tudo o que este arquivo diz sobre Railway abaixo é HISTÓRICO (o projeto do Railway vai ser
apagado). Projeto "Gestão Solar" no Coolify (`https://coolify.squeezefit.com.br`), quatro
apps com Dockerfile, e **push na `main` publica os quatro sozinho** (webhook do GitHub,
`watch_paths` por pasta — acabou o `railway up` à mão do portal e do painel):

| App | Pasta | Endereço |
|---|---|---|
| `gestaosolar-api` | `bff/` | `https://api.gestao.solar` |
| `gestaosolar-portal` | `portal/` | `https://app.gestao.solar` (e `gestao.solar`; `www` vai para ele) — o CLIENTE (dono de usina) |
| `gestaosolar-painel` | `painel/`, `PORTAO=plataforma` | `https://adm.gestao.solar` — SÓ a administração da plataforma |
| `gestaosolar-adm-oem` | `painel/`, `PORTAO=empresa` | `https://oem.gestao.solar` — SÓ o gerente (e o técnico) da O&M |
| `gestaosolar-whatsapp` | `whatsapp/` | `https://wa.gestao.solar` (callback da Meta: `/webhook`; a Meta ainda chama o sslip `https://xkbj6oglr7ge4ggl9wptuoai.177.153.20.214.sslip.io`) |

**Domínio próprio `gestao.solar` desde 11/11/2026** (DNS na Hostinger, todos A → 177.153.20.214; CAA só Let's Encrypt;
SPF `-all` e DMARC `reject`, porque o domínio não manda e-mail). Os endereços `*.meuplano.solar` e os sslip SEGUEM
valendo em cada app (o Coolify aceita vários): ninguém cai na troca. A API, os fronts (`API_URL`), as origens do CORS
(`GS_CORS_ORIGENS`) e os `ENDERECO_GS`/`ENDERECO_OEM` do painel já são os novos; o aplicativo também, pela OTA
(`app/app.json` → `apiUrl`). Falta o callback da Meta (o painel da Meta, não o código).

Status do deploy: API do Coolify (`/root/bin/coolify-api.sh GET /deployments/<uuid>` na VM
srvclaude). Variáveis: `/root/bin/coolify-envs.py`. O banco é o Postgres próprio `gestaosolar-db` na KingHost desde 09/12/2026 (`/root/bin/gestaosolar-migra-banco-kinghost.sh`; ver §3); antes, o Supabase BR (04/11 a 09/12, hoje congelado como volta) e o de us-west-1 (só leitura).
**O assistente do WhatsApp é do Gestão Solar (o guardião)** — `bff/app/services/assistente.py`. ⛔ **REGRA 1 do bot (dono, 07/11/2026: "ele jamais pode dizer algo sem consultar, erro grave… a regra 1 é essa")**: todo fato dos produtos sai de uma ferramenta chamada NAQUELA mensagem; a conversa de antes é só contexto. Está no topo do prompt e no código: a resposta que cita um registro pelo número (OS, tarefa, relatório, contrato, serviço) que a pessoa não escreveu nesta mensagem, ou diz que algo "já existe", sem nenhuma consulta na mensagem, não sai; a IA é obrigada a consultar (`de_memoria` + `CONSULTE` em `responder`, uma vez por mensagem).
O número casa com UMA conta daqui (`gs_users.telefone`); sem conta, não há conversa. Um
orquestrador (DeepSeek, `DEEPSEEK_API_KEY`) usa as ferramentas de GERAÇÃO
(`assistente_geracao.py`: API do meuWatt, só usinas concedidas) e a de MANUTENÇÃO (o assistente
do meuPlano, falando como a pessoa). **Gêmeo digital** (06/11/2026, pedido do dono: "o bot sabe tudo dos gêmeos"):
`gemeo` (o mês: placar real × previsto × PVsyst, cascata, hora a hora com o padrão tracker × sujeira, limites lidos nos
inversores), `gemeo_dia`, `gemeo_regua` e `gemeo_config`, no mesmo módulo; leem o módulo de análise do meuWatt
(`MEUWATT_ANALISE_URL`, padrão `https://analise.meuwatt.com.br`) com o token da pessoa — só a equipe da plataforma
passa lá (os outros ouvem que o gêmeo é da plataforma). As rotas estão na sonda com `sonda=False` (outro endereço). ⛔ **Regra do dono (23/10/2026): cada um usa o bot com o
SEU token** (`gs_vinculos_produto`, `so_proprio=True`) — nunca o da empresa nem o da plataforma.
O administrador da plataforma não usa o bot (não tem token); o do Renan responde à conta de
gerente dele (`renan.marquezini`). Liberar uma parte exige o token dela (`cadastro.liberar_bot`),
e liberada sem token fica parada (`User.bot_ativo`). **O helper** (`assistente_helper.py`,
porta `/api/bot/*` do mw-modbus-helper pelo túnel `HELPER_BOT_URL`, chave `HELPER_BOT_CHAVE`):
leitura volta na hora; AÇÃO vira proposta e só executa com a **SENHA DE ATUAÇÃO** da pessoa
(pedido do dono, 24/10/2026: "o bot peça senha para qualquer ação que envolva atuação —
desligar, ligar, gravar; ler não precisa"). `gs_users.senha_atuacao_hash`: 6 a 8 números,
definida pelo gerente em oem-gs → Bot do WhatsApp, nunca a de login. Conferida antes do modelo
(`assistente_helper.confirmar_por_mensagem`: a IA não vê a senha nem tem ferramenta de
confirmar), uma vez; 5 erros com ação esperando bloqueiam por 15 min, e sem ação esperando a
resposta é a mesma com senha certa ou errada (não vira oráculo). A mensagem da senha sai do log,
do histórico e do gateway (`POST /interno/mensagens/{id}/ocultar`, que limpa também a entrega
crua da Meta). Ao helper vai `confirmado_por: "pin"` (o contrato dele: quem pede a senha é o
chamador). O ajuste em massa do helper (2.26.0) volta item por item com a conferência da
leitura final; a confirmação espera até 190 s, e sem resposta é "PODE ter chegado", nunca
"falhou"; comando único volta com o MOTIVO da falha e a releitura do equipamento. A ferramenta
`usina_helper` tem `metodo` (GET é leitura no helper: `/api/devices`, `/api/healthcheck/state?id=`
— POST ali virava "escrita", pedia senha e dava 404) e respeita o recorte de usinas do GS
(`usinas_do_usuario`), inclusive filtrando o `/api/registry/plants`. **Com a VPN das usinas parada** (mais de 5 min sem
contato, conferido no filtro do túnel uma vez por minuto, `_vpn_parada`), `usina_helper` responde na hora "VPN das
usinas sem contato desde …", sem ir ao equipamento (menos `/api/registry/` e `/api/audit/`, que o helper guarda): em
26/10/2026, com a VPN parada desde 23/10, a IA tentou 18 rotas em 4 minutos e a pessoa leu "a pergunta ficou grande
demais". E, esgotadas as `MAX_RODADAS`, uma última volta SEM ferramenta (`tool_choice="none"`) responde com o que a IA
já leu; a frase antiga só sai se essa volta falhar. **Skid parado, trip, religar** (31/10/2026, Pirapozinho: com 3 dos 4 relés sem resposta e o religamento sem skid configurado, o bot respondeu "não há trip ativo" e o Skid 2 estava parado): a ferramenta `reles` (meuWatt) traz o histórico de trips e se cada relé de proteção comunica; no `usina_helper`, a leitura que não respondeu volta como estado DESCONHECIDO, a lista de trips ativos vem com a nota de que não traz relé sem comunicação nem trip que já limpou, e o religamento sem skid diz que pelo bot não dá. Com ação esperando, a senha
escrita numa frase também é tentativa. **Desde a 8ª avaliação: SÓ a mensagem que é APENAS a
senha executa** ("482913", "senha 482-913" — espaço, ponto e hífen entre dígitos são juntados
antes). Toda outra mensagem DESARMA a ação esperando, antes de "limpar" e de áudio/imagem
(o bloco promete "qualquer outra mensagem cancela", e "não faça! senha 482913" executava).
Numa FRASE, o que pode ser a senha é conferido e SÓ a senha some ("[senha oculta]", com aviso à
pessoa e à IA): UC, protocolo e IP seguem legíveis (avaliação 9). Um leitor
só de números (`assistente_helper.NUMERO`, avaliações 10 e 11) acha a senha escrita de qualquer
jeito: colada em pontuação ("Senha:482913", "senha/482913"), em grupos com espaço (inclusive o
não separável) ou UMA pontuação ("482 913", "482/913", "482 9 13"), soletrada ("4 8 2 9 1 3",
"4, 8, 2, 9, 1, 3" — o ditado por voz), por extenso ("quatro oito dois…") e em dígitos de
largura cheia ou de emoji ("4️⃣8️⃣2️⃣…", avaliação 21; o enfeite do último sai junto); misturada
("quatro 8 dois 9 um 3") e com parênteses ("(482) 913"). Data, IP e o que a senha não pode ser (repetido, em sequência) nem são
conferidos; "vírgula + espaço" separa itens de lista, não grupos. Sozinha, qualquer dessas
formas é tentativa. Até 3 números distintos por mensagem (os de depois de "senha" primeiro) e
20 por pessoa por hora; o que passa disso vira "[número oculto]" sem conferir. Frase nunca conta erro nem bloqueia; passado o
teto da hora, todo candidato vira "[número oculto]" sem conferir (o oráculo para ali). O
gateway guarda a frase SEM a senha (não a mensagem inteira). A tentativa (a mensagem que é só o
número, com até 3 grupos separados por espaço, ponto, vírgula, hífen ou sublinhado) é conferida
com `to_thread`; cada erro conta; 5 em 15 min bloqueiam. O número que ganha conta leva para ela
as mensagens que mandou antes (`cadastro.adotar_mensagens`, quando o celular MUDA — dentro da
gravação de quem chama; as que já estavam soltas passaram uma vez na migração `c6d8e0f2a4b6`). O log mascara "senha … é/:/= X",
"senha … para X", "PIN 1234" e o NÚMERO inteiro (3 dígitos ou mais, lido pelo MESMO leitor da senha —
"(482) 913" e "quatro 8 dois 9 um 3" ficavam pela metade, avaliação 21) depois de senha/pin, com
qualquer pontuação ou "do cadeado" no meio ("senha,482913", "pin 482 913", "senha do cadeado
3262"; "código" e "combinação" só de portão/porta/cadeado/cofre — "código de erro 2043",
"PIN 3 do conector" e "combinação de strings 12" ficam; o número do IDENTIFICADOR — "senha da OS 1638", "senha do
IP 10.1.130.2" —, data e IP também ficam, e o trecho "do inversor 13" não esconde mais o segredo que vem depois:
"senha do inversor 13 é 4821" passava em claro — avaliação 22; o ":" depois do número do equipamento, com espaço,
também: "Senha do inversor 13: 4821", "PIN do ABS 3: 1234" — avaliação 23. A prosa fica: a palavra minúscula que
continua a frase — "é definida no oem-gs", "desta mensagem: ela é só para equipamento", o aviso do próprio bot que
saía comido — e as de `_COMUNS`, "é pessoal, não a passe" — `_e_prosa`; avaliação 24: adivinhar a prosa pela forma
da palavra deixava em claro "a senha do SmartLogger é changeme para o usuário admin", e a prosa passou a ser uma lista
POSITIVA — o resto some; também a seta e o travessão logo depois da palavra, "a senha nova ficou X", a lista de
credenciais "admin / senha X" e o segundo segredo da frase "… e do 4 é Y"; "código" só de porta/cadeado: "Código do
alarme: 2043" fica). ⛔ **Senha de equipamento: pelo VALOR, e o assunto de acesso fora do log** (avaliações 26 e 27:
a máscara pelo formato sempre deixava um formato escapar). (1) O meuPlano devolve, no run do assistente, as senhas que o
turno revelou do cofre (`segredos`, em memória, só a quem pediu, só na 1ª leitura; lá o histórico enviado NÃO é mais
gravado e o conteúdo do run de mais de um dia sai na próxima conversa; o campo comum com nome de senha passou a ter a
régua de nível e o registro do segredo — meuPlano `tools_consulta.coletar_reveladas`), e a proposta de gravar/alterar
acesso traz o valor (`_valores_secretos`): esses valores somem do Log do bot (inclusive das linhas da pessoa nas 24 h de
antes, `_apagar_os_valores_de_antes`), da cópia do gateway (`/interno/conteudo` com `guardar`; `/interno/mensagens/{id}/
ocultar` — também para a que SAIU — e `/interno/mensagens/mascarar`) e do histórico que vai ao meuPlano e à IA nos turnos
seguintes (`_para_fora` — só as REVELADAS; as digitadas seguem, porque "é L2" refaz a proposta com elas). A conversa
guardada fica com todas, CIFRADA (`_ler_conversa`/`_gravar_conversa`, com as listas "s" e "d"). (2) **O texto LIVRE do turno que passou pelo meuPlano fica fora do log e da cópia do gateway**
(`RESPOSTA_OMITIDA`), trate ou não de acesso: a senha de texto livre (wiki, OS, relato) vem com qualquer pergunta ("Como
acesso o SmartLogger de Pereiras?", "Qual o código do portão?": 10 de 14 ficavam em claro pela regra de palavras,
avaliação 28) e pode ser só de letras ("admin / ufvtiete"). Os blocos do sistema (✅, o resumo da ação) ficam; no resto
do pedido, o texto que a IA escreveu (o motivo, a pergunta) também fica fora, com uma linha do sistema no lugar. Também
fica fora o turno que TRATA de
acesso (`_e_de_credencial` na mensagem da pessoa, na pergunta da IA ao meuPlano ou na resposta: senha, PIN, credencial,
login, cadeado, Wi-Fi, "chave do/da rede|portão…", "dados de acesso", "acesso" como rótulo ("Acessos:") ou com o que
se acessa com senha — SmartLogger, roteador, sistema, web, SSH… (`_SISTEMA`) —, "entre com" usuário/login/"admin /",
"entrar no <equipamento>", "usuário <nome>," — sem o "senha de atuação" do bot; NÃO contam os "Acessos" da ficha de
roçagem — a estrada: "tempo por local (Corredores, Perímetro, Acessos)" —, "usuário 92, técnico", "entra na fila",
"entra com a equipe", "by-pass") deixa o texto LIVRE (da IA ou do meuPlano) fora do log e da cópia do gateway (`RESPOSTA_OMITIDA`),
com ou sem a lista do meuPlano — a senha de texto livre (wiki, OS, relato: "o cadeado abre com 3262") não está nela; os
blocos do sistema (✅, o resumo da ação) ficam. A mensagem da pessoa, nesse turno, passa toda pela máscara do assunto.
(3) A máscara do assunto (`_sem_credencial`, na linha que fala de acesso): depois de CADA separador (":", "=", "→", "—",
"|", ",", " / ", "é", "continua", "virou"…) e de cada palavra de senha ("a senha changeme", "chave X", "login admin"),
some o VALOR — as palavras fora de `_COMUNS` (lista fechada de palavras comuns e do assunto) até a primeira comum,
pulando UM enchimento ("é a X", "é sempre X") —, e também o número solto de 3 dígitos ou mais (menos identificador,
data, hora, IP e medida) e a palavra com letra e número; o endereço e o e-mail ficam; a prosa fica ("Senha: você não
tem nível", "Senha — fale com o Kewyn"); valor de menos de 3 caracteres ou data não é senha ("PIN 3 do conector",
"senha 24/10"). Há teste que passa por TODA frase fixa dos módulos do bot e exige que nenhuma seja mascarada. (4) Em
qualquer texto, some a palavra com MINÚSCULA, número e símbolo @#$&*! ("Huawei@123"); o dado técnico fica ("S3=139,5",
"PR=82,5%", "MPPT1+MPPT2", "2043@INV-13", "CB-03#2", avaliação 27). (5) **Em todo texto guardado, o NÚMERO com cara de
segredo some, sem palavra-chave** (`_sem_numeros`, avaliação 28: "o código novo do portão é 4455, anota no wiki" e
"admin / ufvtiete9" ficavam em claro): o de 3 dígitos ou mais e a palavra com minúscula e número de 6 caracteres ou
mais. Fica o identificador depois do nome dele (`_NOMES_DE_NUMERO`: "OS 1638", "inversor 13", "a UC é 1234567"), o
número que o próprio turno mostra como identificador (`publicos_do_turno`: o "1638 pode fechar" do resumo "Fechar a OS
1638"), data, hora, IP, ano, versão, medida e contagem ("4821 kWh", "5670 módulos"), dinheiro, número formatado
("1.234", "82,5"), o código de equipamento ("INV-13", "SUN2000-100KTL") e o endereço. A lista de nomes é de
legibilidade: errar nela só esconde um número a mais. A cópia da mensagem da pessoa no gateway sai assim já na chegada
(também quando o turno para antes: sem conta, mídia, atrasada) e é refeita no fim do turno. Na mensagem que trata de
acesso, só a linha de UMA palavra fora das comuns é o valor ("changeme"); "Pereiras também" e "Michel avisou" ficam. Os marcadores do bot ("[senha oculta]")
nunca são mascarados. Na hora da senha, a parte do bot da ação é conferida de novo. O
bloco diz a hora-limite ("até as 14:32"). **A senha só vale DEPOIS de o resumo chegar**
(avaliação 10: "desliga o 13" e a senha logo atrás executavam um resumo que a pessoa nunca
leu): `_atender` marca a saída do bloco (`assistente_helper.mostrada`, só se o gateway disse
`ok`; se não saiu, a ação é desarmada) na hora do BANCO (`_agora_do_banco` — o relógio da
KingHost anda ~17 s atrás e a senha é comparada com a hora da Meta), e a senha que entrou na
fila do número antes disso — ou cuja hora da Meta é anterior — recebe "não vale, mande outra
vez" e a ação continua esperando. Senha depois do prazo recebe "venceu às HH:MM" (a mesma frase
certa ou errada). **O gateway avisa o BFF na HORA** em que grava a mensagem (antes, só a
varredura de 60 s avisava: até um minuto de espera); a varredura ficou como rede de segurança,
com uma trava para os dois não avisarem a mesma mensagem, e o BFF ignora a entrega repetida. **Mensagens seguidas são UM pedido** (04/11/2026: com 20 a 60 s por volta, o bot respondia 2 ou 3 mensagens atrás e a correção derrubava o resumo certo): a que vai à IA com outro texto ou foto já na fila atrás dela fica no histórico sem resposta (log "[respondida junto com a mensagem seguinte]", ferramenta `junto`), e a seguinte responde todas; antes da IA, o texto espera 4 s pela seguinte e a foto sem legenda 15 s (`ESPERA_*`); o resumo de ação montado com mensagem nova na fila não sai. Não junta com ação esperando o Sim ou a senha, nem com o número que pode ser a senha
(`assistente._ATENDIDAS`). **A FILA** (16/11/2026, o dono: "monta uma fila decente… se auto cancela conforme vou falando"): com uma ação esperando o Sim (já mostrada e no prazo), a foto, o vídeo e a frase que não começa por sim, não, cancela, troca, correção ou ciência, não pergunta e não é só número ESPERAM A VEZ (`helper.espera_a_vez`, `assistente._na_fila`): não derrubam a ação nem vão à IA, recebem um aviso só ("📥 Anotado. Faço depois do Sim ou do Não…") e entram de novo, juntas como um pedido, no fim do turno em que nada mais espera o Sim (feita ou cancelada; o próximo passo do pedido também segura) ou quando a ação vence (`_soltar_a_fila`). A ação da senha (equipamento) segue caindo com qualquer mensagem. O toque no Sim de um resumo velho diz o resumo de agora, com os botões dele (`helper._o_de_agora`). Uma leva nova de fotos mais de 10 min depois da anterior começa do zero (`fotos.NOVA_LEVA_S`: as 2 da roçagem de Tietê entraram na tarefa de Pirapozinho). Reação (👍 no resumo), figurinha e avisos do WhatsApp são ignorados:
não respondem nem cancelam a ação. **Áudio:** a nota de voz é baixada pelo gateway
(`GET /interno/mensagens/{id}/midia`, a coluna `wa_mensagens.midia` guarda o id da Meta) e
transcrita pelo meuPlano (`/assistant/transcribe`, o Whisper do app de campo) com o token do
meuPlano DA PESSOA; o bot devolve "🎙️ _o que entendeu_" e segue como texto — a senha dita em voz
alta vale e nunca volta em claro. **Foto** (26/10/2026, pedido do dono): uma ou mais fotos vão para uma TAREFA do meuPlano (`assistente_fotos.py`). O álbum chega como uma mensagem por foto: cada uma é guardada na CHEGADA, antes da fila do número, e só a última responde (`e_a_ultima`); a IA lê «[📷 N foto(s) recebida(s)…] legenda» (não vê a imagem) e chama `anexar_fotos` com a tarefa ou a OS (OS com mais de uma tarefa possível: pergunta qual). O sistema propõe "Anexar N foto(s) na tarefa #X" com o Sim; confirmada, cada foto sai do gateway e entra na FICHA da tarefa, em Fotos e anexos (`POST /tasks/{id}/open-session` com `review` e o anexo da sessão, as rotas do app de campo; 04/11/2026: nos Anexos da tarefa, outra janela, a foto parecia perdida), com o token DA PESSOA; sem ficha que receba (coletiva, sem equipamento, emitida), nos Anexos da tarefa, e o ✅ diz onde ficou. Depois do Sim, o resto do pedido ("…e lança ontem e hoje para o Thiago") segue no meuPlano como nas outras ações. Regra do dono: técnico só em tarefa EM ABERTO (prevista, planejada, programada, em andamento); o gestor da O&M (`gestor_empresa`) também em análise (REALIZADA) e concluída (APROVADA); cancelada nunca. A situação é conferida de novo no Sim. As fotos ficam 30 min em memória (no máximo 20). **Vídeo** (06/11/2026, pedido do dono: "aceitar vídeo para anexar nas tarefas e OS") segue o MESMO caminho da foto (`e_foto` cobre os dois; a IA lê «[📷 1 foto(s) e 1 vídeo(s) recebido(s)…]»), até 16 MB (o teto do WhatsApp e do gateway); e o pedido NA OS, não numa tarefa, vai aos Anexos da OS (`anexos_da_os`, `POST /service-orders/{id}/attachments`), com a régua da situação da OS (aberta, programada, em execução; fechada e aprovada só o gestor). No PDF do meuPlano o vídeo sai como miniatura clicável que abre o link público dele (meuPlano 6dcfd3bd). As Informações do relatório da OS levam só as fotos (`recebidas(..., sem_video=True)`). **PDF e outros arquivos** (30/12/2026, o Kewyn: "o bot do WhatsApp é limitado… ensine ele a anexar"): o mesmo `anexar_fotos` os leva, com o nome original, aos Anexos da OS ou aos Anexos da tarefa (nunca à ficha); ficam guardados na chegada como as fotos, mas só ele os vê (`recebidas(..., com_arquivos=True)`: o álbum, o diário, o wiki e o relatório seguem só com foto e vídeo); o resumo do Sim lista o nome de cada um; o PDF assinado sai da lista; chegou sem pedido, a IA pergunta o que fazer. O arquivo que não é PDF, sem legenda, segue na pergunta do wiki, que agora oferece também anexar numa OS ou tarefa. A IA não lê o conteúdo de nenhum. **Localização** (29/10/2026, pedido do dono; `assistente_local.py`): o 📎 → Localização chega do gateway com os números da Meta (`midia`: lat, lng, nome, endereço), que ficam guardados 30 min; a IA lê só «[📍 localização recebida…]», pergunta a usina e chama `gravar_coordenada` com ela (os números nunca passam pela IA). O sistema lê a usina no meuPlano com o token da pessoa: sem coordenada propõe gravar, com coordenada propõe SUBSTITUIR e diz a distância; o Sim vai pela rota do app de campo (`POST /usinas/{id}/coordenada`, permissão `meuacesso.usinas.coordenada`, conferida antes pelo `/auth/me`). **Link do Google Maps** (06/11/2026, dono: "eu quero que o bot entenda links Google Maps"; o bot dizia que não abria link): o SISTEMA lê o ponto do link (`local.do_link`: o curto `maps.app.goo.gl` é seguido só para endereço do Google; vale o PINO `!3d…!4d…` ou o `q=`/`query=`/`/place/`, nunca o `@`, que é a câmera do mapa), guarda como a localização do 📎 e a IA lê a marca «[📍 localização recebida pelo link do Google Maps…]» depois do link; link sem ponto vira «[🔗 … sem um ponto que eu consiga ler…]». A mensagem que é só o link espera o pedido como a foto sem legenda. **Coordenadas escritas** (11/11/2026, o dono: "eu mandei coordenada, ele deveria
entender e gravar"): `local._coordenadas` lê o decimal com 4 casas ou mais (ponto ou vírgula; o "Copiar coordenadas" do
Google Maps) ou graus/minutos/segundos, guarda como a localização do 📎 e marca «[📍 localização recebida pelas
coordenadas escritas…]»; número de energia não vira coordenada. **Foto do mapa** (18/11/2026, o dono: "o bot manda um print com a string pintada e a posição dela, nome etc."; `assistente_mapa.py`): `mapa_equipamento` fotografa a PRÓPRIA página do mapa único (`/usinas/<id>/mapa?destaque=<obj>&print=1`) num Chromium sem tela da imagem da API (uma foto por vez; tini é o PID 1), com uma sessão do portal da pessoa de 5 min, só leitura e só na origem do portal; só manda se a legenda da página trouxer o objeto pedido, e a legenda da foto é a da página. O nome casa na ordem ("U1-3S22" não é "U3-1S22"); a posição vai em Google Maps e Waze no `ctx.rodape`, também sem a foto. Pede as partes meuPlano E meuWatt. **Pedido de localização** ("toda vez que eu pedir uma loc, Google Maps e Waze"): `local_da_usina` lê a coordenada da usina no meuPlano com o token da pessoa e o sistema põe ao pé da resposta (`ctx.rodape`) o link do Google Maps e o do Waze (`waze.com/ul?ll=…&navigate=yes`); a IA não escreve link nem número. Sem coordenada gravada, diz isso e como gravar. **Lugar onde parou e lugares não recomendados** (12/11/2026, dono: "parei em um posto … pela localização eu quero que o bot sugira o local … esse lugar não é recomendado, por isso … fica lá tipo na lista negra de locais"): a localização sem dizer que é de usina → `lugar_da_localizacao`, que pergunta ao meuPlano com o token da pessoa (`GET /veiculos/lugares/perto`: Google Places New com a `GOOGLE_MAPS_API_KEY` de lá, senão o OSM) os lugares em volta, a usina dela a até 2 km e as marcações da empresa a até 150 m; os números ficam guardados com a localização e a IA escolhe pelo número da lista. O lugar NÃO recomendado (com o motivo) vira ação com Sim → `POST /veiculos/lugares-nao-recomendados` de lá (permissão `gestao.veiculos.usar`; o mesmo lugar troca a marcação da pessoa; a empresa sem seletor é a única de O&M da pessoa). **Lugar RECOMENDADO** (16/11/2026, o dono mandou a localização de uma lanchonete em São Roque e pediu "Salve essa lanchonete como maravilhosaz browdog": o mapa não trouxe nada e o bot só sabia o não recomendado): o lugar bom grava pela MESMA rota com `recomendado` (meuPlano `2e0f2743`, coluna nova; os nomes das rotas ficaram os de antes), e quem muda de ideia troca a sua marcação. **Avaliação** (17/11/2026, o dono: "falta abrir o menu com opções para avaliação, com média de preço, as estrelas, notas etc"): UMA ferramenta, `avaliar_lugar` (lugar; e só o que a pessoa disse: `recomenda`, `estrelas`, `preco`, `comentario`), e UMA porta: depois da resposta vai o WhatsApp Flow `gs_avaliar_lugar_2` (id 30159728400282858, PUBLICADO; o JSON se baixa dos assets do Flow na Meta), com Recomendo/Não recomendo, estrelas 1 a 5, preço médio em R$ (por pessoa; no posto, o litro; no hotel, a diária), notas 1 a 5 de atendimento, limpeza e comida, e o comentário (no "Não recomendo", a caixa é o MOTIVO, obrigatório). Ele vem preenchido com o que a conversa disse e a avaliação de ANTES da própria pessoa naquele lugar (a marcação dela, `por_id` = o `user_id` do `/auth/me`), cada texto na caixa da MESMA opinião (o "maravilhosa" de quem recomendava não vira o motivo de quem agora não recomenda; quem muda de opinião também não herda as estrelas e as notas); sem opinião (ou estrelas) dita, nada vem marcado e nada abre em vermelho: a Meta pinta de vermelho o obrigatório com valor inicial vazio e não deixa o mesmo nome nos dois lados de um `If`, então o Flow tem cada campo com dois nomes (`recomenda`/`opiniao`, `estrelas`/`estrelas2`, `motivo`/`motivo2`, `comentario`/`comentario2`, sob `data.tem_opiniao`/`data.tem_estrelas`), e o BFF lê o nome do lado que o formulário DESENHOU (o `ref` assinado diz qual), nunca o que a Meta devolve no campo escondido (o 1º Flow, `gs_avaliar_lugar`, vinha com "Recomendo": ★1 e "comida fria" gravavam recomendado). ENVIAR é a confirmação: `assistente_formulario` guarda a resposta e `assistente_local.pelo_formulario` grava sem passar pela IA, com estrelas, preço e notas, vazios inclusive (meuPlano `236dd854`, migração `zz86lug0ava00`); a confirmação diz o que FICOU gravado (a resposta do meuPlano), e o que não gravou volta no formulário, preenchido. O formulário vale 12 h (quem pede para salvar volta a dirigir): ele leva o lugar ASSINADO (`ref`: o lugar, o número e a hora, com HMAC do `GS_JWT_SECRET` e o prefixo da função), que volta na resposta, e ela grava mesmo depois de um deploy ou de outro formulário; vencido, a resposta ensina a refazer de longe (a localização do lugar pela busca do WhatsApp). A marcação gravada só entra na lista da localização de AGORA se o lugar é dela (da lista mostrada, ou a até 200 m): avaliado de longe, não vira "aqui". O Sim só existe de RESERVA: quando o formulário não sai (gateway ou Meta) ou quando a pessoa diz que ele não abriu, pede sem ele ou manda a avaliação por texto (`sem_formulario`); só com o que ela disse NAQUELA mensagem (e o comentário de antes, se a opinião é a mesma; a opinião de antes, se ela disse algo novo — "não abriu, 4 estrelas" — sem repeti-la); quem muda de opinião pelo Sim perde as estrelas e as notas da outra (vão vazias); o que ele não manda, lá fica (meuPlano `06478c4c`: só o campo que VEM muda). O preço com UM separador é decimal ("6.299" é o litro, não seis mil; o teclado numérico às vezes só tem o ponto). A escolha do lugar: o número da lista ("o 2", "o segundo"), o nome inteiro ou uma palavra INTEIRA do nome (nunca uma palavra do ENDEREÇO dos lugares — "de São Roque" escolhia a repartição —, nem um pedaço — "bar" não é a «JF Barbearia»), o termo que é só o tipo ("a padaria", "o posto") pelo TIPO que o mapa dá, se um só da lista é dele, ou um lugar que a equipe já marcou ali; o que não casa com a lista do mapa só vira lugar novo com `fora_da_lista` (ela confirmou que é outro). Um lugar por vez no turno. A localização e `lugares_da_equipe` (um lugar por linha: o id do mapa, ou o mesmo nome a até 200 m; `quais` filtra o LUGAR, não as marcações) mostram a média da equipe de TODAS as avaliações (estrelas, preço e cada nota) e quem recomenda e quem não, com o endereço curto; a localização também junta numa linha as marcações do mesmo lugar fora da lista do mapa. O banco de perguntas confere também os ARGUMENTOS (`argumentos`) e aceita a conversa de antes (`antes`): o caso real em duas mensagens confere o lugar escolhido. ⚠️ Sem a `GOOGLE_MAPS_API_KEY` no `meuplano-backend` o meuPlano cai no OpenStreetMap, que quase não tem estabelecimento: ela é a chave `API_GOOGLE_WEATHER` do `.env` do meuPlano (Places API New ligada no projeto dela), posta lá em 16/11/2026. O aviso durante a navegação fica para depois. **Relatório de usina SEM CADASTRO** (07/11/2026, dono: "tem usinas que não têm cadastro e eu faço serviço… envio o link público do Drive e o contexto, senão tiver no drive ele pede… você gera um Word com as fotos que julgar ok, link com todas as fotos… eu comento e você altera até convergir… eu posso editar o Word, salvar, pedir alteração, você altera e respeita o que editei"; `assistente_relatorio.relatorio_sem_cadastro`): a pasta é a que a PESSOA mandou (`_link_do_drive`, a IA não escreve o id), o meuPlano conta o que ela tem (`GET /word/drive`, sem login no Drive: pasta fechada = frase de como abrir); sem contexto escrito e sem documento na pasta, a IA pergunta. Com o Sim: um item em Serviços Adicionais e a OS dele na usina «Usinas sem cadastro» do meuPlano (escolha do dono; o nome da OS é "<usina>: <serviço>", as notas levam o contexto e o link), e o relatório com IA de lá com `drive` (`services/word/drive.py` de lá: as fotos nos Anexos da OS com a legenda que a IA escreveu OLHANDO cada uma, e "NÃO USAR" na ruim; planilha/PDF/Word nas Informações do relatório, o PDF de print lido página a página; o relatório leva até 30 fotos, quadros com os valores da planilha — linha com número fora do dossiê sai — e o link da pasta). Volta o LINK do Word meuPlano (`https://app.meuplano.solar/word/{id}`): no Android com o app novo é App Link e abre o documento no editor do APP, com o botão Salvar (dono, 07/11/2026: "quando eu clicar no link, se for um Word meuPlano, deve abrir direto o app… onde posso editar e salvar"); no computador, o editor do site; os dois com o login. No celular, arrastar rola o Word, o teclado só abre ao tocar no texto e a página abre quase na largura da tela (o `craft-toque.js` de lá). `alterar_relatorio`: o pedido vai à IA de lá sobre a versão ATUAL do Word (com o que a pessoa editou à mão) e ela devolve só operações (trocar texto, inserir, apagar, fotos, quadro; `services/word/alterar_ia.py` de lá) — o resto do arquivo fica; o link volta pelo `ctx.rodape`. "Manda o PDF" = `relatorio_da_os` escolha=word (o Word de agora pelo WordCraft de lá). ⛔ **Nunca relatório sem template** (dono, 07/11/2026: o bot mandou o PDF do Word 233 da OS 1995, de antes do Modelo dos documentos, porque ele foi alterado por último): o bot só escolhe e só entrega (PDF ou link) o Word/PDF que o meuPlano marca `com_modelo`; sem nenhum, oferece gerar um novo. **A lista e a pasta repetida** (07/11/2026, dono: "preciso de uma forma de listar as OS sem usina para não ter esse rolo"; o bot disse de memória que a OS 1996 existia, e ela tinha sido apagada): `os_sem_cadastro` lista as OS da usina «Usinas sem cadastro», lidas no meuPlano NA HORA (`GET /service-orders?plant_id=`); e `relatorio_sem_cadastro` confere antes do Sim se alguma OS de lá já tem esta pasta nas notas (`ja_existe`): a IA pergunta se gera de novo nela (`relatorio_da_os` escolha=novo) ou cria outra (`nova=true`). **Link público** (07/11/2026, dono: "quero opção de enviar o relatório com link público"): `relatorio_da_os` com `link_publico=true`, em qualquer escolha, manda o LINK no lugar do arquivo (pelo `ctx.rodape`): `POST /word/relatorios/{id}/link-publico` de lá cria na Central de compartilhamento um pacote só com aquele relatório (`origem='relatorio'`, sem o PDF da OS; desativa-se lá) e pedir de novo devolve o MESMO link com o PDF de agora. **Contato** (06/11/2026, o dono: "mandei um contato e o Gestão Solar não entende"): o do botão Compartilhar contato chega do gateway em `midia.contatos` (nome, telefones, e-mails, empresa; `payload._contatos`, sem o vCard) e a IA lê «[👤 contato compartilhado: nome · telefone…]» (`_contatos_em_texto`); é juntável e espera o pedido como a foto sem legenda, então "cadastre este contato em Pirapozinho como terceiro" vai junto à IA, que passa os dados exatos à `manutencao` (lá, `cadastrar_contato` com a usina). **Formulário de marcar** (29/10/2026, pedido do dono: "ele envia a lista e eu clico só nas que quero"; `assistente_formulario.py`): o bot pede ao meuPlano com `X-Formulario: 1`, e o run devolve em `escolha` as opções que o turno ofereceu (hoje: os centros de custo de um contrato e os do contrato novo). Depois da resposta vai o formulário (WhatsApp Flow `gs_escolha_multipla`, id 1487572283291378, PUBLICADO na conta da Meta: tela ESCOLHA com caixas de marcar, as de hoje já marcadas, até 20 opções; publicado não se edita: mudar = outro Flow com outro nome e o nome novo em `whatsapp/gateway/api/interno.py`). O que a pessoa marca volta como `midia.formulario` (o gateway lê o `nfm_reply`) e vira "<responda>: A, B", que segue como se ela tivesse digitado; o meuPlano propõe e o Sim confirma. Só o último formulário de cada número vale, por 30 min; sem o formulário (gateway ou Meta recusou), vai a lista em texto. **Escolha única para TROCAR a escolha do assistente** (29/10/2026, dono: "um texto bem curto falando o que ele escolheu, e a lista para eu escolher caso não concorde"; "nunca ninguém vai ler textão"): a escolha com `uma` (hoje: a classificação do dia de trabalho, `marcar_dia_de_trabalho`, com as de gasto do departamento) vai JUNTO da proposta, depois dos botões, no Flow `gs_escolha_uma` (id 2033169084737272, PUBLICADO: lista suspensa de até 200, o rótulo curto no título e o caminho inteiro embaixo, a escolhida já selecionada); a escolhida volta como "<responda>: X", derruba a proposta de antes e vira o pedido. Com proposta, a IA escreve uma linha só (o sistema mostra o resumo e o Sim); sem o formulário, vai só "Para trocar, diga qual quer.". **Cadastro de pessoa** (29/10/2026, pedido do dono: "o bot cria usuários do jeito que fizemos à mão, gera os tokens sem expor e faz os links"; `assistente_cadastro.py`): só o GERENTE da O&M tem as ferramentas. `procurar_pessoa` lê o GS (a empresa dele; conta de fora só é citada, nunca aproveitada: é da plataforma), o meuWatt (`/admin/users` + quem é de cada empresa) e o meuPlano (`/admin/users`) com o token PRÓPRIO de quem pede, e a IA diz o que já existe e pergunta o que falta. `cadastrar_pessoa` vira ação com Sim; na hora roda: a conta do GS (nova, com senha que não sai: a de entrar se define no oem-gs), o meuPlano (cria na organização da empresa ou acrescenta ela à conta aproveitada; liga a conta do GS por `/auth/external/provision`, rota do meuPlano 131b20ea que exige "Gerenciar usuários" e a mesma empresa), o meuWatt (`/auth/external/provision`, cria inerte ou vincula pelo e-mail da conta aproveitada, só se quem pede a administra lá; põe na O&M com o papel; técnico/operador/dono recebem as usinas da empresa no GS), e em cada produto entra como a pessoa pelo login do GS, emite o token DELA e o grava aqui (`vinculos.conectar`); o GS recusou: revoga. O token não sai da função: nem à IA, nem ao WhatsApp, nem ao log (há teste). Cada produto aplica a regra DE LÁ (decisão do dono); recusa de um não derruba os outros (⚠️ EM PARTE). **Prestador de serviço** (29/10/2026, pedido do dono: "o Thiago como prestador para a Splendor, que possa assumir tarefas dentro das OS"): papel `prestador` do meuPlano = a conta entra na organização com o vínculo `terceiro` e PJ (`PATCH /owners/{org}/users/{id}/member-role`), que dá a Permissão "Prestador (terceiro)" de lá (executa as tarefas das OS, sem financeiro, equipe e estoque); conta aproveitada guarda o papel global dela. Sem `gs_perfil` o cadastro é SÓ no meuPlano (sem conta no GS, token nem bot; meuWatt e bot exigem a conta do GS); a senha do meuPlano a pessoa cria no «Esqueci a senha» de lá (código por e-mail). A DIÁRIA dele e o DIA DE TRABALHO com valor são do meuPlano (`definir_diaria`, `marcar_dia_de_trabalho`, pela `manutencao`): a conta a pagar cai na OS que ele executa (o contrato dela) ou numa obra da empresa, e o dia entra no diário. A procura de pessoa casa o nome como se fala (`_falado`: "tiago" acha o Thiago), senão o bot criaria outra conta. O APELIDO da equipe ("o Welinton é o Gordo") mora no meuPlano (`app_users.apelidos`, ferramenta `apelidos_de_pessoa` pela `manutencao`), e lá toda busca de pessoa casa pelo nome como se fala, pelo começo do e-mail, pelo login e pelos apelidos. No GS, "apelido" é o LOGIN: o prompt separa os dois (o bot mandava "guarda o apelido Gordo" para o cadastro). **Formulário de cadastro** (29/10/2026, pedido do dono: "quando eu pedir cadastro, abrir um formulário com os campos necessários"): o pedido de cadastro chama `formulario_de_cadastro` e vai o WhatsApp Flow `gs_cadastro_pessoa` (id 899377699826118, PUBLICADO: nome, e-mail, celular e o papel no meuPlano, no meuWatt e no GS — `OPCOES_DO_FORMULARIO`), já com o que a conversa disse. A resposta NÃO vai à IA (ela perguntava de novo o que o formulário dizia): `assistente_cadastro.pelo_formulario` procura nos três e, sem conta parecida, já propõe o cadastro com o Sim; com parecida, pergunta qual aproveitar. `procurar_pessoa` ficou para a consulta ("o Fulano tem conta?"). A procura não casa pelo nome do meio ("Thiago Marquezini" achava o Welinton Thiago Jaques). **Login e senha de ENTRAR no GS** (06/11/2026, dono: "eu passo a senha e você só reseta; quando eu pedir o usuário, você me passa o usuário"; o bot dizia que não conseguia): `conta_do_gs`, só do gerente, com a régua do oem-gs (`_conta_da_empresa`: a empresa de origem, nunca a plataforma; 8 caracteres ou mais). Sem `nova_senha` devolve o login (a senha guardada é hash, não se lê); com ela, que tem de estar EXATA na mensagem (a IA não inventa nem corrige), propõe redefinir e o Sim grava. A senha nova vai a `ctx.segredos`: some pelo VALOR do log, da cópia do gateway e do histórico que vai à IA.
Pedido ao meuPlano que fale em ASSINATURA/certificado digital vira ação (SIM) ANTES de sair
(lá a ferramenta de PDF assina dentro de uma leitura, sem proposta). A pergunta sobre o ESTADO
("a OS 1638 já foi assinada?") é leitura; o pedido com "?" ("pode assinar a OS?", "me manda o
PDF assinado?") continua pedindo o SIM — na dúvida, é pedido (`_pede_assinatura`). Pedido ao helper com IP/host de equipamento (SmartLogger, ABS, datalogger) tem de
trazer a usina junto: sem ela, o helper confere o IP contra TODAS as usinas do token. O recorte de usinas do bot é `usinas_do_bot`: o do
aplicativo e, para o TÉCNICO, a carteira da empresa (é ele quem vai a campo); leitura que não
nomeia a usina é filtrada por ele (`_CAMPOS_DE_USINA`: `api_slug`, `slug`, `plant_id` e `plant` —
o da trilha `/api/audit/list`, que passava inteira; avaliação 15). Qualquer outra
mensagem DESARMA a ação (menos, na ação do SIM, a afirmativa ambígua, abaixo, e o que entra na FILA — `helper.espera_a_vez`; a ação da senha segue caindo com qualquer outra mensagem): "não", "cancela", "não quero" SOZINHOS respondem "Cancelado" pelo
sistema — no passo 2 de um pedido, dizendo o que os passos de antes JÁ fizeram (`_o_que_ficou`;
"Nada foi feito" escondia a OS 1843, avaliação 15); "Não, o técnico é o Diogo" é correção — a
ação cai e a frase vai à IA (`so_cancela`; avaliação 12: a correção se perdia), que ouve, só
naquela mensagem, que a ação «…» foi cancelada por ela: não diz que vai fazê-la, propõe de novo
(`CANCELADA_PARA_A_IA`; avaliação 16: respondia "vou fechar" com "(foi cancelada)" embaixo). UMA ação por
mensagem (a 2ª chamada ouve "esperando o Sim" na do meuPlano — "a senha" só na do helper),
e o texto que a pessoa confirma é do SISTEMA (`bloco_da_proposta`, ao pé da resposta; a prévia do meuPlano vai até 15 linhas e, passando disso, "… e mais N — veja a lista inteira no meuPlano antes de confirmar" — avaliação 20: num APAGAR de 20 itens, 5 sumiam calados). O log
mascara "senha/PIN/código … X" que o meuPlano revelar. Selo "Helper alcançável" no adm e no oem:
`ferramentas` (só a chave do chamador) + `POST /api/bot/rede`, respondida pelo filtro do túnel no
srvclaude com a idade do contato do wg0 (exige a mesma chave de chamador) — VPN parada há mais
de 5 min deixa o selo vermelho; a causa curta vem da API (`helper_rotulo`: "VPN das usinas parada",
"VPN das usinas não conferida" ou "Helper fora do ar"), no selo e na linha de cada pessoa do Bot do WhatsApp — "helper fora do ar"
quando era a VPN mandava procurar no lugar errado (avaliação 17). Gateway e helper são conferidos ao
mesmo tempo. **A ação do meuPlano confirma com SIM, não com a senha** (dono, 24/10/2026:
o bot cobrava a senha de atuação para concluir uma OS — senha é para EQUIPAMENTO, "desligar,
ligar, gravar"): a proposta do assistente de lá (criar/concluir OS, lançar o dia, lembrete)
espera o SIM da pessoa (`Pendente.confirmacao = "sim"`, conferido pelo sistema, valendo só
depois de o resumo sair). O resumo vai com os botões **Sim / Não** (`botoes_sim_nao`; gateway
sem botões → texto), cada um com o CÓDIGO do resumo no id ("sim:<código>", `Pendente.codigo`): o
toque num resumo antigo — o WhatsApp mantém os botões — recebe "Esse botão é de um resumo antigo
— nada foi feito" e não mexe na ação de agora; sem ação esperando (venceu, ou o deploy apagou a
memória), "Essa confirmação não vale mais…"; e o Não de um resumo vencido ouve que venceu, como o
Sim (`helper.resposta_ao_botao`; o gateway guarda o id em `wa_mensagens.botao`, migração
`e2b4d6f8a0c1`); o toque de novo num resumo JÁ confirmado ouve "Essa ação já foi confirmada e não
roda de novo. O que houve: …" (`_CONFIRMADAS`; avaliação 15: ouvia "Nada foi feito — peça de
novo" logo abaixo do ✅); e o toque no Sim/Não do resumo que a PRÓPRIA mensagem da pessoa derrubou
diz isso, com o trecho dela já sem a senha (`_CANCELADAS`; avaliação 16: ouvia "o pedido venceu ou
o bot foi atualizado"). Só a mensagem de CIÊNCIA ("valeu", "obrigado", "ok, aguardo", 👍 — lista
fechada `_CIENCIA`) que saiu do celular ANTES de o resumo chegar não derruba a ação
(`helper.mandada_antes_do_resumo`); "cancela", "não" e a correção ("não, é o 12") derrubam como
qualquer mensagem (avaliação 15: a senha seguinte desligava o 13). Confirma o toque, "sim" ou uma afirmativa curta
("Sim, pode criar", "Pode sim", "De acordo", "tá certo", "Tudo certo", "Ótimo", "Opa, pode",
"Valeu, pode fazer", "Simm", "👍", "👍🏽") — pergunta nunca confirma, "Sim, mas troque o técnico" é
correção. Depois da afirmativa, só palavra neutra ou do RESUMO ("Sim, pode criar a OS de
Ibitinga"), e NÚMERO só o do resumo: "Pode fechar a 1640" não confirma "Fechar a OS 1638"
(avaliação 15). Palavra de parar, negar, esperar ou restringir (`_PARAR`: "para", "não", "mas",
"espera", "só", "sem"…) nunca confirma, nem quando está no resumo ("Mover a OS 1638 PARA
concluída"; e "Pode, só a 1638" fecharia a 1640 de "Fechar só a OS 1638 e a 1640"); a de TROCAR
("trocar", "mudar", "outro" — `_TROCA`) só quando está no próprio resumo ("Pode trocar" para
"Trocar o equipamento…"); e nenhuma entra nas listas de neutras e de ciência — há teste ("Ok, para
tudo!" executava — avaliação 14). A afirmativa de mais de uma palavra ("Sim, com certeza", "Sem
problema", "Sem dúvida", "Claro que sim", "Sim senhor", "Por favor") é lista FECHADA e vale para
qualquer resumo (`_EXPRESSOES_SIM`; avaliação 16: cancelavam, e "com certeza" só confirmava resumo
com "com"; avaliação 17: também "Não tem problema", "Vai em frente", "Sim, só isso", "Top",
"Boa", "Massa", "Yes"; avaliação 18: "Concordo", "Vamos lá", "Por mim pode", "Manda brasa"; avaliação 26:
"Procede", "Pode efetuar", "Pode dar andamento", "Liberado", "Valido", "Sim, 100%"; avaliação 27: "Executa",
"Lógico", "Excelente"). Só o
PRÓPRIO VERBO da ação confirma ("Fecha", "Encerra", "Feche aí", "Confirmo o fechamento" para "Fechar a OS
1638…"): os verbos das ações do meuPlano (o primeiro de cada resumo, conferidos nas prévias de lá),
com sinônimos e substantivos, lista fechada (`_FAMILIAS` → `_VERBOS`; "abrir a OS" é criá-la), casados
só com o PRIMEIRO verbo do resumo. Verbo de OUTRA ação NUNCA confirma — nem é palavra neutra: "Pode
criar" confirmava "APAGAR 3 itens" e "Pode abrir a OS" fechava a 1638 (avaliação 18); agora o sistema
pergunta de novo, e um teste falha se um verbo de ação entrar nas listas neutras. Na ação de VÁRIOS
alvos (uma contagem de 2 ou mais no resumo: "APAGAR 3 item(ns)", "Apagar 2 ligação(ões)") ou
destrutiva (apagar, remover, desinstalar, transferir), alvo citado só confirma se cobre TODOS os
itens (as linhas da prévia vão em `itens`; cada linha precisa de uma palavra que só ela tem —
`_cobre_todos`): "Apaga o 3" para INV-1, INV-2 e INV-3, "Pode editar em Ibitinga" com nós em duas
usinas e "Sim, o Michel" para "…por Michel…, Diogo…" são dúvida, nunca SIM, mesmo a palavra estando
no resumo (avaliação 20: a contagem e a usina contavam como citação inteira). "Todos", "os três"/"os
3" (uma contagem do resumo, ou o número de pessoas listadas) confirmam; "ambos" só quando são dois; e o
plural do item ("os inversores") só quando é o que o resumo conta ("os itens", "os 12 nós") ou quando
TODA linha é daquele tipo — com dois inversores e a Medição, "Pode apagar os inversores" apagava a Medição
junto (avaliação 21, a prévia real de Ibitinga) e agora é dúvida (`_quantidade`, `_plural_dos_itens`). O
número depois de "os" que não é a contagem segue como alvo: "a OS 1639" é a ordem. Palavra
neutra e o "s" de "dia(s)" não contam como citação parcial (avaliação 20: "Sim, é isso", "Aprovado" e
"s" viravam dúvida na proposta real). Mensagem com sinal de pergunta em qualquer lugar nunca confirma —
"?", "？", "¿", "❓", "❔", "⁉️", "‽" (`_PERGUNTA`; "Apaga?!", "Fecha?...", "Apaga❓", "¿Apaga" confirmavam —
avaliações 21 a 23) —, e emoji: a lista FECHADA é a do sim (`_EMOJI_DE_SIM`: 👍 ✅ 👌 🙂 😊 ❤️…); qualquer outro —
❌ 👎 ✋ 🛑 🤷 🙄 🤔 😳 🙏 — é dúvida (avaliação 23: com a lista fechada dos de dúvida, "Apaga ❌" e "Sim 👎"
apagavam). O emoticon de TEXTO segue a mesma regra: a lista fechada é a dos alegres (":)", ":D", ";)", "xD"); qualquer
outro só de sinais (";-;", "-.-", ">.<", "):", ":<", "e.e") é dúvida (avaliação 25: a lista fechada dos de dúvida
deixava "Apaga ;-;" apagar). "Apaga isso aí" numa ação de vários alvos também é dúvida. O PRONOME no singular ("Pode apagar esse", "Apaga ele") numa ação de vários alvos é dúvida — qual? —, no
plural ("Apaga esses") são todos, e numa ação de um alvo só é ele ("Pode fechar ela") — avaliação 24: o singular
apagava os três. "Pode fechar mesmo" (a pergunta sem "?") é dúvida; "Isso mesmo" confirma. O agradecimento
abreviado ("Sim, obg", "Sim vlw", "pfv", "tmj") é palavra neutra. A REAÇÃO (👍) ao resumo esperando o Sim não confirma, mas faz o sistema perguntar de novo, com os
botões (`de_novo_para_reacao`; avaliação 22: era ignorada em silêncio e a ação vencia sem aviso). "Bem...", "Bom...", "Hmm" e 🙏 sozinhos também são dúvida
(avaliação 19: confirmavam). A CURTA (até 4 palavras) que começa como
afirmativa sem negação nem correção e SEM assunto novo, mas não é um SIM limpo ("Sim, pode deixar",
"Ok, vou ver" — `_SEM_ASSUNTO`), não confirma nem derruba: o SISTEMA pergunta de novo, com os botões,
sem ir à IA (`pergunta_de_novo`) — repetindo o alcance INTEIRO (o resumo, as linhas e os avisos, a
mesma `_escopo` do bloco) e dizendo que o Sim vale para tudo aquilo (avaliação 21: "Apaga o 15" ouvia só
«APAGAR 3 item(ns)…», e o toque seguinte apagava os três); com assunto novo ("Ok, e Pereiras", "Pode mandar o PDF") ou mais
longa, é outro pedido — derruba e vai à IA, que fica sabendo, em vez de o pedido ser engolido
(avaliação 17). Limite: o sim com outro pedido junto ("sim, pode fechar e me manda o PDF") derruba — o bloco diz "um não, uma correção ou outro assunto cancela; na dúvida,
pergunto de novo" (`_resposta_ao_resumo`, `e_sim`/`responde_sim`). Com o SIM esperando, o NÚMERO sozinho é conversa (a
UC, o protocolo), para quem tem senha e para quem não tem (`e_tentativa`, decidida antes de a ação
cair): não conta erro nem bloqueia, e se for a senha some como numa frase, com o limite por hora —
a senha não confirma ação do meuPlano. E confirmada o BFF chama o
`/assistant/apply` de lá com o token da pessoa (10 min); a conversa vai junto ao meuPlano, que
é sem estado. Lá é uma proposta por vez: depois de cada SIM, **o resto do pedido é decidido pela IA do
bot, numa chamada que TEM de ser de ferramenta** (`_decidir_o_resto`: `tool_choice="required"` e o modo sem raciocínio
do DeepSeek, porque com raciocínio o `required` volta 400, conferido em 25/10/2026). Ela recebe o pedido nas palavras da
pessoa e o que já foi feito, e chama `proximo_passo` (o passo que falta, que o meuPlano propõe e a pessoa confirma com o
botão) ou `fim_do_pedido` (feito, falta com o motivo, ou pergunta com o dado que falta). O meuPlano não é mais lido para
saber se o pedido acabou: a regra 7 do IA.MD de lá proíbe o modelo de escrever "feito" e "pronto", e as listas de
palavras para ler a prosa dele erraram nos dois sentidos das avaliações 22 a 28 (o pedido de um passo só, feito,
terminava em "não confirmou se o seu pedido terminou"). Feito: nada mais é dito (o ✅ já disse). Falta: ⚠️ com o motivo,
o que já foi feito e o log em erro. Pergunta: a pergunta, log verde. O passo que o meuPlano responde em TEXTO volta à IA
como resultado e nunca é repassado à pessoa ("confirmando os dois, eu fecho a 1638", o uso real de 24/10); o mesmo
passo proposto de novo (mesma ação e argumentos, `Pendente.acao`) também volta à IA como aviso, nunca vira botão. Até
`RODADAS_DO_RESTO` (3) decisões; sem decisão, "⚠️ Não consegui conferir se o seu pedido tinha mais passos… Já foi
feito: …" e o log **"a conferir"** (`NAO_CONFIRMOU`, amarelo na tela do Log). O meuPlano fora do ar ou com erro no passo:
"⚠️ Não consegui pedir ao meuPlano o resto do seu pedido «…» (motivo)", log em erro. O pedido inteiro da pessoa vai
junto ao meuPlano em cada passo (a IA pode ter mandado só uma parte: avaliação 15), com o "digitando…" de volta logo
depois do ✅ (o próximo passo leva de 20 a 65 s lá). **O resultado de
uma ação confirmada sempre chega:** falhar ao gravar a conversa não derruba o turno (`_guardar`), e
erro depois de a ação rodar nunca vira "Tente de novo" (repetir criaria a OS em dobro) — vai o
desfecho dela, que é o RESULTADO que o meuPlano devolveu (`_desfecho_do_meuplano`: o `data.resumo` dele, como a
web mostra; `erros` → "⚠️ Feito EM PARTE…" com os motivos e o log em erro, sem seguir para o próximo passo; `erro`
com 200 — o handler recusou sem gravar — → "❌ O meuPlano recusou… Nada foi feito"; `erros` com todo contador do
que deu certo em zero ("0 removido(s)…") → também ❌ (avaliação 23: "EM PARTE" com nada feito); avaliação 22: "1
removido; 1 bloqueado" virava "✅ Feito… Desinstalar 2 pontos"; e no meuPlano `2e3c6132` apagar ligação de rede
passou a devolver `erros`, como criar ligação e desinstalar — engolia a falha sem dizer), ou "PODE ter sido feita — confira" se a execução estourou no meio
(`Pendente.desfecho`, avaliação 15). A proposta guarda o
pedido nas palavras da PESSOA e o que dele já foi feito (`Pendente.pedido`/`feitos`): passo que falha
diz "Do seu pedido «…», antes disso já foi feito: …. O resto não foi feito" — nunca a instrução que o bot mandou
ao meuPlano —, e próximo passo que não vem (erro ou demora de lá) vira "⚠️ Não consegui pedir ao
meuPlano o resto do seu pedido…", com o log em erro (avaliação 13). O
assistente de lá diz se as tarefas da OS estão feitas e a FECHA quando estão (`situacao_os`,
`fechar_os`, meuPlano 93a19ea1; com tarefa pendente, a ficha se conclui por
`registrar_execucao_tarefa` antes). **Lá, toda ferramenta do assistente confere o escopo de quem
pede** (meuPlano 689768da, avaliação 14: uma pessoa de escopo restrito criava OS e relato numa
usina de outra empresa): `escopo.assert_args_no_escopo` antes de toda ferramenta do chat e no
apply, que também re-roda a prévia (a recusa sai em frase de gente); listar OS e pessoas não
atravessam empresas. **O meuPlano sabe QUEM pergunta pelo token** (meuPlano
0e06a465): o assistente de lá resolvia o solicitante só por JWT, o `mp_pat_` virava anônimo e
anônimo enxerga TODAS as usinas de todas as empresas; agora valem o escopo, o nível e a
audiência da pessoa, como na web (inclusive revelar senha de equipamento a quem tem nível para
isso). Ensaiado em 24/10/2026 contra o código real do meuPlano numa cópia local do banco, sem
rede: criar a OS → SIM → fechar a 1638 (recusa com o que falta) → concluir a ficha → fechar. **Erro 5xx do apply não é "nada foi feito":** lá a rota grava
antes do passo que quebra (a OS 1843 ficou criada e vazia, 24/10/2026), então a resposta é
"PODE ter sido gravada em parte — confira", o resto do pedido é lembrado e o log marca erro; o
texto da exceção não vai à pessoa. 4xx continua "recusou… Nada foi feito". **Empresa
desligada (ou conta sem empresa) cala o bot**, como os outros portões; **meuWatt fora só tira a
geração** (a lista de usinas dele fica 5 min em memória). **O token é da pessoa:** a mesma pessoa de
lá não serve a duas contas, e o token de outra pessoa não troca a ligação em silêncio
(`vinculos.conectar`); a tela mostra de quem é cada token. O aplicativo continua
caindo no token da empresa; o bot, não. **Cada mensagem vira uma linha em `gs_bot_registros`**
(quem, empresa, resultado, pergunta, resposta, ferramentas, duração, erro — inclusive número
sem cadastro): adm-gs → Log do bot, e o recorte da empresa no oem-gs → Bot do WhatsApp. A
conversa é da CONTA: se o número muda de conta, o histórico anterior não entra. **"Bot ouvindo"**
(`GET /interno/saude` do gateway → `/api/painel/whatsapp/saude` e `/api/empresa/bot/saude`):
entregas da Meta paradas há mais de 2 min e mensagens que o BFF não recebeu; a "última mensagem respondida" vem
da API nas duas telas (`painel_whatsapp.ultima_respondida`, com o recorte da empresa no oem — conta também a que
respondeu com aviso; avaliação 23: o oem contava no front só as "respondeu") — em 10/2026 a
configuração estava toda verde e o bot surdo havia um dia. Mensagem com mais de 2 h fica no log
como `atrasada`, sem resposta. ⛔ **A suíte do BFF não pode abrir o `.env`:** ele aponta para a
produção, e o `conftest.py` troca o `DATABASE_URL` antes de importar o app (um teste deixava
um "oi" falso no Log do bot a cada rodada) e gera a `GS_ENCRYPTION_KEY` da suíte (três testes do
bot só passavam com a de produção — avaliação 15). Responde, manda PDF e gráfico
pelo gateway (`/interno/conteudo`, `/interno/digitando`) — **pela rede interna do Docker**
(`WHATSAPP_GATEWAY_URL=http://gestaosolar-whatsapp:8120`; e o gateway chama a API em
`BFF_URL=http://gestaosolar-api:8100`), por apelido fixo de rede no Coolify
(`custom_network_aliases`). Antes ia pelo DNS público do sslip.io, que falhou em 24/10 e
calou o bot por minutos; o envio também tenta de novo quando a conexão nem abre. O `ENCAMINHAR_URLS` do gateway (cópia
crua da entrega para outro sistema) existe, mas está VAZIO: dois bots no mesmo número
responderiam em dobro.

### As credenciais já estão na máquina — não peça login

`C:\dev\Gestao Solar\.env.txt` (fora do git, coberto por `.env.*` no `.gitignore`) guarda o
**token do Expo** e o **token do Railway**. Não existe motivo para pedir `eas login` ao Renan,
e `eas whoami` dizendo "Not logged in" **não** significa que falta credencial: significa que
faltou exportar a variável.

⚠ **Isso vale para o Expo. Para o Railway, é o contrário: NÃO exporte o token.** A máquina
está logada na conta, e o token do `.env.txt` tem escopo menor — exportá-lo faz dois dos
quatro serviços desaparecerem da listagem e produz um `Unauthorized` que parece falta de
permissão da conta. Ver a armadilha inteira em §6.

Carregar sem estampar o valor no terminal:

```bash
export EXPO_TOKEN=$(sed -n 's/^Expo:[[:space:]]*//p' "/c/dev/Gestao Solar/.env.txt" | tr -d '\r')
```

O arquivo é `.txt` e mora na raiz — é por isso que uma busca por `.env` não acha, e é por isso
que o `rg`/Grep passa batido: sendo ignorado pelo git, ele fica invisível na busca padrão.

**Na máquina do Gabriel o caminho é outro** (ele trabalha neste repositório desde 26/11/2026; fato operacional dessa
data, não está no código): o `.env.txt` acima é da máquina do Renan. Lá os segredos vêm do cofre (Vaultwarden do Renan,
pela VPN, CLI `bw` com o login do próprio Gabriel; coleções "Gestão Solar · meuWatt · meuPlano", "TermoVision",
"meuGuarda" e "Gabriel"). As chaves dos sistemas para conferir a porta da máquina estão no cofre
(`gestaosolar-meuwatt-chave`, `gestaosolar-meuplano-chave`), não no `.env` local. ⛔ Nunca imprima o valor: mascare a
NOTA INTEIRA do cofre, não só as linhas `chave=valor` (em 27/11/2026 uma nota saiu inteira numa saída de comando). No
Windows, procure o item pela parte sem acento do nome: o `bw --search` falha com acento.

### BFF, painel e portal → Railway, no push

**O push para `main` dispara o deploy — mas só do que está ligado ao GitHub**, e hoje isso é
o **back**, com o Root Directory dele. Leva ~1–2 min.

⛔ **O PAINEL TAMBÉM NÃO SOBE NO PUSH.** Conferido em 16/09/2026: o commit `430f99a` mexeu em
`painel/src/` e o serviço `front` não moveu um dedo — a lista de deploys dele parava em
**11/09**, e a produção seguia servindo o bundle antigo. A falha é silenciosa do mesmo jeito
do portal: o site continua no ar, com o código de semanas atrás, e o healthcheck (`/`, que
devolve o `index.html`) declara tudo saudável. Publicar é um comando à mão:

```bash
railway redeploy --service front --environment production \
    --project ae0386b7-5b51-44fe-bb74-d41ac885903a --from-source -y
```

`--from-source` é o que importa: sem ele o comando reimplanta a MESMA imagem, e o bundle
antigo volta ao ar parecendo deploy novo. Conferir depois pelo ARQUIVO, nunca pelo status —
`curl -s <painel>/ | grep -o '/assets/[^"]*\.js'` e procurar no bundle uma string que só
existe na versão nova.

⛔ **O GATEWAY DO WHATSAPP TAMBÉM NÃO SOBE NO PUSH.** O serviço `whatsapp` foi criado pela
API em 16/09/2026 apontando para este repositório, mas **sem gatilho de push** — a API de
projeto não cria o gatilho, e a mutation que o criaria exige token de conta. Mesma armadilha
silenciosa do portal: um push que mexe só em `whatsapp/` deixa a produção com o código
antigo, e o `/health` responde 200 o tempo todo. Publicar é à mão:

```bash
railway redeploy --service whatsapp --environment production \
    --project ae0386b7-5b51-44fe-bb74-d41ac885903a --from-source -y
```

E conferir por PROBE, nunca pelo status: `curl <gateway>/health` deve trazer
`{"status":"ok","ambiente":"production"}`, e `GET /interno/credenciais` sem cabeçalho deve
dar **401** — se der 200, a porta interna está aberta e isso é grave.

⛔ **DOIS SERVIÇOS NO MESMO BANCO PRECISAM DE `version_table` PRÓPRIA.** O gateway divide o
Supabase com o BFF, e o Alembic grava a revisão atual em `alembic_version` — uma tabela só,
no schema `public`. O primeiro deploy do gateway morreu em `Can't locate revision identified
by 'c41d9b6e7a05'`, e a mensagem engana: parece migration corrompida, e é a cadeia do BFF
que ele encontrou lá. Se tivesse conseguido escrever, o próximo `alembic upgrade` do BFF
veria a revisão DELE como desconhecida — e aí quem para de subir é o serviço que atende o
aplicativo. O gateway usa `alembic_version_gateway` (`whatsapp/alembic/env.py`); serviço
novo neste banco nasce com a sua.

⛔ **O portal NÃO entra nesse caminho.** O serviço `appgestao` existe e está no ar, e não está
conectado ao repositório: um push que mexe só em `portal/` **não muda nada em produção**, e a
falha é silenciosa — o site continua respondendo 200, com o código antigo. Publicar o portal é
um `railway up` à mão, e ele tem três armadilhas próprias: estão em §6, com o comando pronto.

E a ordem inverte sozinha aqui: numa mudança que atravessa BFF e portal, **o servidor sobe no
push e a tela não sobe nenhuma vez** até alguém rodar o `railway up`. Como o BFF só ganha
campo e nunca tira, o portal antigo não quebra — mas a tela nova fica esperando um deploy que
ninguém deu.

Confirme por probe, nunca pelo push. `/openapi.json` **não serve** — docs está desabilitado em
produção e a resposta vem vazia. Use o par rota-nova × caminho-irmão-inexistente:

```bash
B=https://api.gestao.solar
curl -s -o /dev/null -w "%{http_code}\n" $B/api/v1/plants/1/xyz-inexistente   # 404 = controle
curl -s -o /dev/null -w "%{http_code}\n" $B/api/v1/plants/1/<sua-rota-nova>   # 401 = está no ar
```

401 é a resposta certa e desejada: a rota existe e exigiu token. Se vier 404, o deploy não
landou — o controle ao lado prova que 404 é mesmo "não existe", e não erro de autenticação.

### app/ → OTA pelo EAS, no canal `preview`

> ⚠️ **O canal é `preview`, não `production`.** O aparelho do Renan roda o APK do perfil
> `preview` (`distribution: internal`) — **nunca houve build do perfil `production`**.
> Publicar em `production` sobe um update que existe no servidor e não alcança ninguém:
> o app responde **"Tudo em dia"**, porque para o canal dele isso é verdade. Confira com
> `eas build:list` antes de escolher o canal; a coluna `Channel` é a resposta.

```bash
cd "C:\dev\Gestao Solar\app"
export EXPO_TOKEN=$(sed -n 's/^Expo:[[:space:]]*//p' "/c/dev/Gestao Solar/.env.txt" | tr -d '\r')
npx eas-cli@latest update --channel preview --environment preview \
    --message "<o que mudou>" --non-interactive
```

`--environment` é **obrigatório** junto com `--non-interactive`; sem ele o comando falha
reclamando da flag, e não da credencial.

O dia em que sair build de loja pelo perfil `production`, aí sim o OTA passa a ser duplo —
um por canal — e este aviso muda.

Detalhes que já custaram tempo:

- **O endereço da API mora em `app.json` (`extra.apiUrl`), não em variável de ambiente.**
  `eas update` não injeta `EXPO_PUBLIC_API_URL` — quem depende só da env var publica OTA
  apontando para `localhost`, ou seja, para o próprio celular.
- **`runtimeVersion` é `appVersion`.** O update só alcança builds instalados com a mesma
  `version` do `app.json`. Subiu a `version`? Então precisa de build novo, não de OTA.
- OTA cobre **só JS e assets**. Código nativo, permissão nova ou bump de SDK exigem
  `eas build --profile production`.
- **⛔ MÓDULO NATIVO NÃO SE IMPORTA NO TOPO DE UM ARQUIVO QUE UMA ROTA CARREGA.** Corolário
  da regra acima, e custou caro em 04/09/2026: `expo-screen-orientation` entrou junto com o
  gráfico em tela cheia, a `version` do `app.json` seguiu em `0.1.0` — então todo OTA
  publicado depois continuou alcançando APKs anteriores à biblioteca. `requireNativeModule`
  lança na AVALIAÇÃO do módulo, antes de qualquer render: como `grafico-cheio.tsx` é
  importado pelas três telas atrás do clique numa usina, o sintoma foi cirúrgico — as abas
  abriam, a usina não, e o relato que chegou foi *"clico na usina e o app fecha ou trava"*.
  Carregue por `lib/nativo.ts` (`moduloNativo`), use quando `!= null` e tenha um
  comportamento honesto para a ausência: a função perdida degrada, a tela vive. E declare a
  peça em `PECAS_NATIVAS` (`components/Atualizacao.tsx`), para o aparelho **dizer** que está
  com pacote anterior em vez de a gente descobrir por dedução.
- **"Tudo em dia" não prova que o OTA foi publicado.** Prova só que não há update *para o
  canal e a runtime daquele aparelho*. Canal errado, `runtimeVersion` diferente e "nada novo
  mesmo" produzem a mesma frase. Por isso a tela do avatar mostra canal, runtime, ID e data
  do update rodando — sem isso o diagnóstico é adivinhação.
- Para conferir no aparelho, **feche o app de verdade** (fora da lista de recentes) e reabra.
  O `fallbackToCacheTimeout: 12000` do `app.json` faz ele esperar o conteúdo novo antes de
  desenhar; com o padrão (`0`) seriam duas aberturas até aparecer.

### Ordem quando a mudança atravessa BFF e app

BFF primeiro, OTA depois. O caminho inverso entrega ao celular uma tela que chama rota que
ainda não existe — e o usuário lê isso como "sem dados", que é exatamente a mensagem que a
REGRA 0 reserva para ausência real.
