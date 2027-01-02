# Plano — o WhatsApp Business de cada técnico, ligado ao help-desk do meuPlano

> Escrito em 07/10/2026, antes de qualquer linha de código. Retoma o item 3 de
> [`MULTIEMPRESA.md` §7](MULTIEMPRESA.md#7-o-que-está-feito-e-o-que-falta) ("WhatsApp
> coexistence") com o refinamento do dono. Tudo marcado ✅ foi conferido no código ou na
> documentação oficial da Meta; tudo marcado ⚠ **ainda não foi verificado** e não deve
> virar código antes de ser.

## 1. O pedido, nas palavras do dono

> *"fizemos a estrutura de gerente da empresa de O&M que dá acessos aos usuários no GS;
> os usuários são clientes, que não precisarão entrar no GS adm, e os técnicos, que irão
> entrar no GS adm para configurar suas contas WhatsApp Business, que ficarão linkadas com
> os helpers do meuPlano."*

> *"eu criei um acesso na Meta [...] achando que era da Splendor, empresa prestadora de
> O&M, mas o certo é ser DO sistema, esse sistema ser parceiro Meta, e os conectores, os
> usuários, terem uma forma de acesso mais simples."*

> Transporte: *"O gateway do GS transporta."*

Três decisões, então:

| Tema | Decisão |
|---|---|
| Quem conecta | **o técnico**, cada um o número dele. O cliente não entra no painel |
| De quem é o app da Meta | **da plataforma** (Gestão Solar), parceira Meta como **Tech Provider** |
| Como o técnico conecta | **Embedded Signup**: um botão, a janela da Meta, pronto. Sem colar token |
| Quem fala com a Meta | **o gateway do GS** (`whatsapp/`), para o GS e para o meuPlano |

Isto **reabre** a frente "Atendimento humano", que o
[`PLANO_WHATSAPP_NOTIFICACOES.md`](PLANO_WHATSAPP_NOTIFICACOES.md) registrava como
*descartada*. Não do zero: o atendimento já existe — é o help-desk do meuPlano. O que muda
é por qual número ele fala.

A régua do `MULTIEMPRESA.md` §2 continua valendo e fica mais fina:

> **O que fala com a Meta é da PLATAFORMA. O número é do TÉCNICO. A conversa é do TICKET,
> e o ticket é da EMPRESA.**

## 2. O que existe hoje (conferido no código em 07/10/2026)

| Onde | Estado |
|---|---|
| GS `whatsapp/` (gateway, no ar) | ✅ **uma** credencial (`wa_credenciais`, `escopo` UNIQUE = `padrao`), cadastrada à mão em Painel → WhatsApp, cifrada com Fernet. Envia template, recebe webhook com HMAC, avisa o BFF |
| GS inbound | ✅ gravado em `wa_mensagens` e **para aí** — ninguém responde |
| GS perfis | ✅ `cliente`, `atendimento`, `administrador`, `gestor_empresa`. **Não há técnico.** O gerente só cria `cliente` ou `gestor_empresa` (`empresa.py`, `if body.perfil not in (...)`) |
| GS vínculo com o meuPlano | ✅ `gs_vinculos_produto.usuario_remoto_id` — a conta daqui sabe quem ela é lá, provado por token |
| GS empresa ↔ tenant | ✅ `gs_empresas.mp_tenant_id` |
| MP help-desk | ✅ casca única em `garantia_helpdesk.py`, kinds em `helpdesk_kinds.py` (garantia, pendência), timeline, "de quem é a bola", prazo em dias úteis |
| MP WhatsApp | ✅ `whatsapp_numeros` (janela de 24 h **por número do contato**), `whatsapp_conversas` (número ↔ ticket), `whatsapp_soltas` (inbound sem destino certo) |
| MP credencial da Meta | ✅ **variável de ambiente, global** (`WHATSAPP_TOKEN`, `WHATSAPP_PHONE_ID`, `WHATSAPP_WABA_ID`, `WHATSAPP_APP_SECRET`) |
| MP webhook | ✅ próprio, com `WHATSAPP_FORWARD_URLS` repassando cópia ao GS |

## 3. O que a Meta exige (documentação oficial, conferida em 07/10/2026)

**Para a plataforma virar Tech Provider** ([fonte][tp]):

1. ✅ **Verificar o negócio** — nome, endereço, telefone, e-mail, site, documentos.
2. ✅ App com ícone, política de privacidade e categoria.
3. ✅ **Dois vídeos**: uma mensagem criada no app e recebida no WhatsApp; a criação de um template.
4. ✅ **App Review** pedindo *Advanced access* a `whatsapp_business_messaging` e
   `whatsapp_business_management`.
5. ✅ Limite: **10 clientes novos por 7 dias**; com verificação + App Review + Access
   Verification, sobe para 200 ([fonte][es]).

**O Embedded Signup** ([fonte][impl], [fonte][onb]):

- ✅ Configuração em *Facebook Login for Business → Configurations*, variação
  *WhatsApp Embedded Signup* → gera o `config_id`.
- ✅ No navegador: `FB.login(cb, {config_id, response_type: 'code',
  override_default_response_type: true, extras: {setup: {}}})`. O evento de mensagem
  devolve `waba_id`, `phone_number_id`, `business_id` e `event` (`FINISH` · `FINISH_ONLY_WABA` · `ERROR`).
- ✅ O `code` vive **30 segundos** — o front entrega ao BFF na hora, e o BFF troca em
  `GET /oauth/access_token?client_id&client_secret&code`.
- ✅ Depois: `POST /<WABA_ID>/subscribed_apps` com o token do cliente, e
  `POST /<PHONE_NUMBER_ID>/register` com `messaging_product: "whatsapp"` e `pin` de 6 dígitos.
- ✅ Webhook `account_update` obrigatório.

**Coexistência — o técnico continua usando o app no celular** ([fonte][coex]):

- ✅ O Embedded Signup oferece conectar um número **que já está no WhatsApp Business app**.
  As mensagens do celular e as da API ficam sincronizadas. É o que torna isto viável: o
  técnico não troca de aplicativo nem perde o número.
- ✅ App do WhatsApp Business **2.24.17 ou superior**.
- ✅ Sincroniza contatos e **6 meses** de conversas (sem grupos), e só se o sync acontecer
  em **24 h** — senão o técnico precisa sair e refazer.
- ✅ Webhooks a assinar: `history`, `smb_app_state_sync`, **`smb_message_echoes`** (o que o
  técnico manda **pelo celular** — sem isso a timeline do ticket fica com buraco).
- ✅ Deixam de funcionar no número: mensagem temporária, visualização única, localização
  ao vivo e lista de transmissão. Grupos não sincronizam. Vazão fixa de 20 msg/s.
- ✅ **Celular parado ~14 dias desconecta** o número da API.
- ⚠ **Não confirmado se o Brasil é elegível.** A página não lista países.
- ✅ Na coexistência **NÃO se chama o `/register`** ("skip the phone number registration
  step, as the number is already registered"). O evento do fim é
  `FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING`, e depois dele vêm dois
  `POST /<PHONE_NUMBER_ID>/smb_app_data`, com `sync_type` `smb_app_state_sync` e `history`.
- ✅ O eco do celular chega em `value.message_echoes[]` (`from` = o nosso número, `to` = o
  contato). A desconexão chega em `account_update` / `PARTNER_REMOVED`, com
  `waba_info.waba_id` e, na coexistência, `disconnection_info.reason`
  (`PRIMARY_INACTIVITY` · `CHANGE_NUMBER` · `USER_RE_REGISTERED`). O `ACCOUNT_OFFBOARDED`
  documentado não traz `waba_id`.
- ✅ **Na v4 do Embedded Signup não há `featureType` nem `sessionInfoVersion`**: o
  `extras` é "purposely empty". Oferecer a coexistência é escolher o produto **na
  configuração do Facebook Login for Business** — é configuração do app, não código. O
  navegador ouve `message` de origem `*.facebook.com` com `type: 'WA_EMBEDDED_SIGNUP'`.
- ⚠ Não confirmado se o token do cliente expira.
- ⚠ Não confirmado se o Embedded Signup roda **antes** da aprovação do App Review, com os
  administradores do próprio app. É o que decide se dá para testar enquanto a Meta analisa.

## 4. ⚠ A questão da cobrança, que muda o desenho

A documentação de Tech Provider diz que **cada cliente conectado precisa cadastrar um
cartão** na própria conta de mensagens ([fonte][es]). E na coexistência a Meta **não cria
conta nova**: ela converte a conta do número existente — ou seja, **cada técnico tem a sua
WABA, com a sua cobrança**.

O que isso custa na prática ([tabela de preços][preco], conferida em 07/10/2026):

- ✅ Desde 01/07/2025 a Meta cobra **por mensagem**, não por conversa.
- ✅ **Mensagem livre dentro da janela de 24 h é grátis** — o técnico respondendo o
  fabricante que escreveu, ou mandando foto e documento enquanto a conversa está aberta.
- ✅ **Template de utilidade dentro da janela aberta também é grátis.**
- ✅ Paga-se o **template fora da janela** — abrir conversa fria, ou cobrar o fabricante
  que sumiu há mais de 24 h. Esse vai **no cartão do técnico**, não da empresa.
- ✅ Desde 01/07/2026 a WABA brasileira pode ser cobrada **em reais**, faturada pela
  Facebook Brasil (e todas precisam migrar até 30/06/2027).
- ⚠ **Não confirmado se o cartão é exigido para mandar mensagem grátis**, ou só para
  template. Se for só para template, o técnico que só responde nem precisa cadastrar.

Ou seja: o custo é baixo e concentrado no template fora da janela. O que pesa é o
**atrito** — cada técnico cadastrando cartão — e a **conta dispersa**, uma fatura por técnico.

Se isso for inaceitável, a alternativa é **um número por empresa** (a WABA da empresa com o
cartão dela) e os técnicos atendendo por ele — que é o que o `MULTIEMPRESA.md` previa. Mas
aí não há coexistência por técnico: o número da empresa sai do celular de alguém.

**O desenho abaixo guarda a conta por NÚMERO** (com o técnico como dono), e isso serve aos
dois casos: se um dia for "número da empresa", ele é um número cujo dono é o gerente.

## 5. O desenho

```
                  ┌─────────────── Meta ───────────────┐
                  │  app da PLATAFORMA (Tech Provider) │
                  │   ├─ WABA do técnico A  (nº A)     │
                  │   └─ WABA do técnico B  (nº B)     │
                  └──────────────┬─────────────────────┘
                     uma callback│ só, roteada por phone_number_id
                                 ▼
   painel (técnico) ──► BFF ──► gateway GS ──────────► meuPlano (help-desk)
   "Conectar WhatsApp"   code     guarda a conta do nº      timeline do ticket
                         ↓ 30 s   envia em nome do nº  ◄──  composer manda pelo gateway
                                  recebe e repassa     ──►  roteia ao ticket
```

### 5.1 Perfil `tecnico` (BFF)

- Novo valor em `Perfil` — a coluna é `native_enum=False`, então **não há migration de tipo**.
- Lado **empresa**: tem `empresa_id`, é criado pelo **gerente** em Usuários.
- Entra pela porta única (`/api/painel/entrar`). ⚠ Portão: **não pode** usar o
  `gestor_empresa_atual` — o técnico não administra a empresa. Recomendação: o mesmo token
  de escopo `empresa`, com a guarda nova `tecnico_atual` e rotas próprias
  (`/api/empresa/eu/whatsapp*`) que só falam da conta da sessão. Nenhuma rota recebe id de
  técnico — o técnico é quem está logado.
- O menu do painel mostra a ele **só "Meu WhatsApp"**.
- Vínculo com o meuPlano: o mesmo `gs_vinculos_produto` (token do técnico no meuPlano →
  `usuario_remoto_id`). É o que diz ao meuPlano "este número é do usuário 42 de lá".

### 5.2 Conta por número (gateway)

`wa_contas` — uma linha por número conectado:

| coluna | |
|---|---|
| `phone_number_id` UNIQUE | a chave do roteamento do webhook |
| `waba_id`, `business_id`, `numero_exibicao` | em claro |
| `token_cifrado`, `token_prefixo` | o token do cliente, cifrado como o de hoje |
| `gs_user_id`, `empresa_id` | dono e inquilino — o recorte |
| `coexistencia` | o número continua no app do celular |
| `estado`, `detalhe`, `conectada_em`, `desconectada_em` | |

O `app_secret` e o `verify_token` **não** vão por número: são do app da plataforma, um só.
A linha `padrao` de hoje continua sendo o número de **notificações** da plataforma.

### 5.3 Conectar (BFF + painel)

1. Painel carrega o SDK da Meta (`connect.facebook.net`) e chama `FB.login` com o
   `config_id` — `app_id` e `config_id` vêm do BFF, não do bundle.
2. O evento devolve `waba_id` + `phone_number_id`; o callback devolve o `code`.
3. Painel → `POST /api/empresa/eu/whatsapp/conectar {code, waba_id, phone_number_id}`
   **na hora** (30 s).
4. BFF → gateway: troca o code, `subscribed_apps`, (⚠ `register` se não for coexistência),
   grava a conta com o técnico da sessão como dono.
5. Tela: número, estado, "desconectar", e o aviso dos 14 dias.

### 5.4 Webhook roteado (gateway)

- Uma callback só (a de hoje), conferida pelo `app_secret` da plataforma.
- `value.metadata.phone_number_id` → `wa_contas` → técnico e empresa.
- Número desconhecido → grava e não repassa.
- `messages` (contato → técnico), `smb_message_echoes` (técnico, pelo celular → contato),
  `statuses`, `history`, `account_update` (desconexão vira estado na tela).

### 5.5 meuPlano: o help-desk fala pelo gateway

- **Envio:** o composer do ticket deixa de chamar a Graph e chama o gateway com **o
  número do técnico que está agindo** (o usuário logado no meuPlano, achado pelo
  `usuario_remoto_id`). Técnico sem número conectado → o composer diz isso, não cai num
  número global.
- **Recebimento:** o gateway repassa ao meuPlano por rota interna autenticada, no lugar do
  webhook próprio e do `WHATSAPP_FORWARD_URLS`.
- ⚠ **A janela de 24 h passa a ser por PAR** (nosso número, número do contato).
  `whatsapp_numeros.ultimo_inbound_em` é por contato — com vários técnicos, o fabricante
  que respondeu ao técnico A **não** abriu a janela do técnico B. Migration no meuPlano.
- `whatsapp_conversas` ganha o número do técnico: o roteamento do inbound passa a ser
  (nosso número, número deles) → ticket. As `soltas` continuam para o ambíguo.
- `smb_message_echoes` entra na timeline como **enviado**, com a marca "pelo celular".

## 6. Fases (cada uma termina validada)

| # | Onde | Entrega | Depende de |
|---|---|---|---|
| **M** | **Meta — com o dono** | portfólio da **plataforma**, verificação, app nele, config do Embedded Signup, vídeos, App Review | — |
| T1 ✅ | GS `bff/` + `painel/` | perfil `tecnico`, criado pelo gerente, menu só com "Meu WhatsApp", vínculo com o meuPlano | **feita em 07/10/2026** — ver §9 |
| T2 ✅ | GS `whatsapp/` | `wa_contas`, troca do code, `subscribed_apps`, webhook roteado por número | **feita em 07/10/2026** — ver §8 |
| T3 ✅ | GS `painel/` | botão "Conectar WhatsApp" com o SDK, estado, desconectar | **feita em 07/10/2026**; o teste com número real espera a fase M |
| T4 | MP `backend/` + front | envio pelo gateway, recebimento do gateway, janela por par, echoes na timeline | T2 |
| T5 | ponta a ponta | um técnico real conecta o número dele e conversa com um ticket | M aprovada |

T1 e T2 não dependem da Meta e podem andar já. T3 pode ser escrita, mas só se prova com o
`config_id` real.

## 7. O que é do dono, e não do código

1. **Portfólio de negócios da PLATAFORMA na Meta**, não o da Splendor. O app de teste de
   hoje (App `1088684893680434`, Business `1991828342203971`) ⚠ precisa ser conferido: se
   estiver no portfólio da Splendor, o caminho é criar o portfólio da plataforma e um app
   novo nele — mover app entre portfólios ⚠ não foi verificado.
2. **Verificação do negócio** com os documentos da empresa dona da plataforma.
3. **Os dois vídeos e o App Review** — os vídeos podem ser gravados com o envio que já
   funciona no gateway (Painel → WhatsApp → enviar teste).
4. **A decisão da cobrança** (§4): cartão por técnico, ou número por empresa.

## 8. O que a fase T2 entregou

No gateway (`whatsapp/`), **ainda não publicado** — o serviço não sobe no push, e não há
quem chame as rotas novas até a T1 e a T3:

- `wa_contas` (migration `b3c4d5e6f7a8`, aplicada, desfeita e reaplicada num Postgres
  descartável; `phone_number_id` UNIQUE conferido no banco);
- `wa_mensagens.phone_number_id` e `wa_credenciais.es_config_id`;
- `services/contas.py`: conectar (troca o code → confere que o número é da WABA → assina
  o webhook → na coexistência pede os dois syncs, fora dela registra com PIN nosso
  guardado cifrado → só então grava), desconectar, e a desconexão vinda da Meta;
- o parser lê `metadata.phone_number_id`, `message_echoes` e `account_update`; o eco entra
  como SAÍDA com origem `celular`;
- porta interna: `GET /interno/contas/configuracao`, `GET /interno/contas?gs_user_id=`,
  `POST /interno/contas`, `DELETE /interno/contas/{phone_number_id}?gs_user_id=`;
- 12 testes novos (63 no gateway): número de outra conta recusado **antes** de falar com
  a Meta, nada gravado sem o webhook assinado, `/register` nunca chamado na coexistência,
  eco idempotente, celular parado derrubando a conta com a frase do que fazer.

O `history` (6 meses do celular) chega pelo webhook e fica guardado cru em
`wa_webhook_eventos` — nada se perde. Transformá-lo em timeline é da T4.

## 9. O que as fases T1 e T3 entregaram

**BFF:** perfil `tecnico` (sem migration — a coluna é `native_enum=False`), portão próprio
`escopo=tecnico` com a guarda `tecnico_atual`, e as rotas `/api/tecnico/eu`,
`GET|POST /api/tecnico/whatsapp` e `DELETE /api/tecnico/whatsapp/{phone_number_id}`. O
login único (`/api/painel/entrar`) emite a sessão do técnico; o gerente o cria em
Usuários; técnico não recebe usina. 10 testes em `tests/test_tecnico.py` — entre eles, o
token do técnico recusado nos três outros portões, e nenhuma rota dele aceitando id de
conta. Suíte do BFF: 1121.

**Painel:** a tela **Meu WhatsApp** (única do menu do técnico), o campo "Configuração do
Embedded Signup" em Painel → WhatsApp (administrador) e a opção "Técnico" no Novo usuário
do gerente.

**Conferido com a tela aberta**, num Postgres descartável com BFF, gateway e painel locais:
o técnico entra pelo formulário e pousa em Meu WhatsApp; os estados sem número, conectado
e desconectado-pela-Meta aparecem com a frase certa; o gerente cria o técnico pela tela; e
o botão Conectar carrega o SDK da Meta e abre `facebook.com/v25.0/dialog/oauth` com o
`config_id` e `response_type=code`. Com App ID falso, é até aí que dá para ir.

**Defeito achado no caminho:** a entrada mandava todo mundo para `/clientes` depois da
senha — o gerente (e agora o técnico) lia "Área restrita" como primeira tela. Passou a
mandar para a raiz, onde o `Pouso` escolhe a primeira tela do portão.

### Checklist do administrador, para a fase M fechar

Em Painel → WhatsApp, com o app **da plataforma** (não o da Splendor):

1. App ID e segredo do app — os mesmos que conferem o webhook;
2. **Configuração do Embedded Signup**: Facebook Login for Business → Configurações →
   nova configuração com o produto WhatsApp, **incluindo o WhatsApp Business app** (é o que
   oferece a coexistência na v4);
3. no app da Meta, os campos do webhook: `messages`, `account_update`, `history`,
   `smb_app_state_sync` e `smb_message_echoes`.

[tp]: https://developers.facebook.com/documentation/business-messaging/whatsapp/solution-providers/get-started-for-tech-providers
[es]: https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/overview/
[impl]: https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/implementation/
[onb]: https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-customers-as-a-tech-provider/
[coex]: https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-business-app-users/
[preco]: https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing

## 10. A caixa pessoal (01/12/2026, a regra do dono)

O número conectado em Meu WhatsApp é a caixa da pessoa, e só ela a lê. Gestor, admin da empresa e admin da plataforma
não a leem por rota nenhuma: site, app, bot ou MCP. Só fica público o que ela põe num assunto do help-desk: uma
mensagem, ou a conversa LIGADA ao assunto. O bot procura só na caixa de quem fala com ele, e o log do bot não guarda
o texto.

- **"Meu WhatsApp" para qualquer pessoa do oem-gs**, o gerente também. A guarda é `pessoa_do_oem`, as rotas são as
  mesmas `/api/tecnico/whatsapp*`, e o item fica no menu da empresa.
- **Gateway.** A mensagem que passa por um número de `wa_contas` vai à caixa:
  - `wa_mensagens.gs_user_id` + `conteudo_cifrado`, com a chave derivada por pessoa (`cripto.cifrar_da_pessoa`);
  - as colunas em claro ficam nulas;
  - o evento cru perde o conteúdo depois de processado;
  - essa mensagem NUNCA vai a `/evento` (o bot), nem ao "digitando…", à cópia crua (`ENCAMINHAR_URLS`), à trilha de
    status ou à saúde.
  - O `history` do celular e o eco entram na caixa. O envio sai pelo token do número, só na janela de 24 h.
  - Migration `f4a6c8e0b2d4`.
- **BFF.**
  - `POST /api/v1/interno/whatsapp/caixa`: o gateway avisa só o fato. A conversa ligada vai ao meuPlano; a outra fica.
  - `/api/v1/interno/caixa/*`: só o meuPlano entra, com a sessão do passe da própria pessoa (contrato no
    `CONTRATO_SISTEMAS.md`).
  - `gs_caixa_ligacoes`, migration `c9e1a3b5d7f0`.
  - A ferramenta `minha_caixa` do bot: o turno que a usa fica fora do Log e da cópia do gateway.
- **Testes.**
  - No gateway, `tests/test_caixa.py`: cifrada e fora do evento cru; a chave de outra pessoa não abre; nunca vai ao
    bot; 404 com o id de outra pessoa em todos os caminhos; histórico; envio só na janela.
  - No BFF, `tests/test_caixa_pessoal.py`: gerente e admin levam 404 em todos os caminhos; sem a sessão do passe,
    ninguém lê; outro sistema não abre.
  - Os dois arquivos têm um teste que quebra de propósito e prova que a suíte reprova.
- **Fica com o meuPlano (T4).** Salvar mensagem, ligar conversa e o composer, pela porta acima, e a rota que recebe o
  empurrão.

## 11. Por padrão o sistema não lê nada: só o contato liberado (02/01/2027, a regra do dono)

A §10 guardava TUDO o que passava pelo número, cifrado com uma chave por pessoa derivada da chave do servidor: quem
administra o servidor conseguia abrir. O dono, com o número dele conectado: "o usuário só fala o que pode ser lido pelo
sistema, seja clicando na tela de permissões do whats ou indicando via bot: as mensagens do fulano tal devem ingressar
o help-desk xyz"; e sobre o resto: "nem eu adm devo conseguir, não porque não quero, mas porque não deveria ter como
mesmo". A escolha foi NÃO GUARDAR o que não foi liberado (a outra, guardar trancado, sempre deixa uma chave no servidor).

- **Gateway.** `wa_caixa_contatos` (`ContatoDaCaixa`, migrações `a9c1e3f5b7d2` e `b1d3f5a7c9e4`): o número, o nome
  (cifrado; da agenda do celular ou do perfil) e `liberado`. `caixa.antes_de_guardar` tira do evento, antes do
  primeiro INSERT, as mensagens, os ecos e as conversas do histórico de contato não liberado; do contato fica o
  número e o nome, na lista. `GET`/`PUT /interno/caixa/{id}/contatos` lista e libera; tirar apaga o que estava guardado.
- **BFF.** `caixa_pessoal.liberar` (a tela e o bot): o assunto tem de estar entre os que o token pessoal dela lista no
  meuPlano. `/api/tecnico/whatsapp/{contatos,assuntos}`. A ligação passa a ser pela chave do contato.
- **Tela.** oem-gs › Meu WhatsApp, o cartão "O que o sistema pode ler": liberados, busca na lista e liberar pelo número.
- **Bot.** `liberar_conversa` (com o Sim) e `minha_caixa` só nas conversas liberadas.
- **Custos aceitos pelo dono.** Liberar vale dali em diante (o que chegou antes não existe; o "Exportar conversa" do
  WhatsApp fica como ideia, se fizer falta). As ~64 mil mensagens do histórico dele, guardadas na conexão de
  01/01/2027, foram apagadas. O bot deixou de procurar na caixa inteira.
- **Fica com o meuPlano.** A tela do help-desk (`AbaWhatsappPessoal.tsx`) lista só as conversas liberadas; a frase da
  lista vazia ("Nenhuma conversa no seu WhatsApp ainda. Ligue o seu número no Gestão Solar") passou a enganar: o certo
  é "nenhum contato liberado; libere em Gestão Solar › Meu WhatsApp ou pelo bot". E a rota do empurrão
  (`interno/gs/helpdesk/mensagens`) não confere se a pessoa alcança o assunto: hoje quem confere é o GS.
