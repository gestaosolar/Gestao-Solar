# A porta dos sistemas da família (Plano Casa GS, 24/11/2026)

O meuWatt, o meuPlano, o meuGuarda, o TermoVision e o minhaFatura falam com o GS pelo **servidor**, em nome de quem está com a tela
aberta. Código: `bff/app/api/v1/interno_sistemas.py` (e `interno_termovision.py`, o mapa do TermoVision). Testes:
`tests/test_interno_sistemas.py`, `tests/test_interno_maquina.py`, `tests/test_dados_da_usina.py`,
`tests/test_interno_termovision.py`. O índice de dispositivos: `interno_dispositivos.py`, `services/dispositivos.py`,
`tests/test_interno_dispositivos.py`. O dispositivo que nasce no GS: `services/nascimentos.py`,
`tests/test_nascimentos.py`. As fichas dos dispositivos: `interno_fichas.py`, `services/fichas.py`, e o contrato delas
em `CONTRATO_FICHAS.md`.

## Quem chama e por quem

| Cabeçalho | O quê |
|---|---|
| `X-Sistema` | `meuwatt`, `meuplano`, `meuguarda`, `termovision` ou `minhafatura` |
| `X-Chave-Interna` | a chave DAQUELE sistema (`<SISTEMA>_CHAVE_INTERNA` no GS; uma por sistema, nunca repetida) |
| `X-Usuario-GS` | o `sub` do passe (o número da conta no GS) |
| `X-Empresa-GS` | o `empresa_id` do passe (opcional; sem ele, a empresa de origem da pessoa) |
| `X-Sessao-GS` | o `sessao_gs` do passe: a sessão da pessoa NAQUELE sistema |
| `X-Usuario-IP` | o IP da pessoa (obrigatório no passe do TermoVision) |

- Sem a chave certa: **401** "Chave inválida." (nada diz qual chave está configurada).
- A chave sozinha não fala por ninguém. A pessoa tem de estar ativa, com aquele sistema liberado no GS, a empresa ativa
  e a sessão do passe valendo. **Encerrar as sessões dela no GS encerra a do sistema também.** As únicas rotas que a
  chave abre sozinha são as da porta da máquina (abaixo), que não leem nada de pessoa: a leitura das usinas ligadas ao
  sistema e o índice de dispositivos, que é a única ESCRITA que a chave faz sozinha (só as referências de dispositivo
  do próprio sistema, só nas usinas ligadas a ele; desde 30/11/2026 também o resultado dos dispositivos que nascem no
  GS, que grava a mesma coluna).
- **Transição:** sem `X-Sessao-GS`, vale quem entrou pelo GS (no GS ou naquele sistema, ela mesma, com o IP dela) nos
  últimos 60 dias. Mandem o `X-Sessao-GS` (vem em todo passe novo, no campo `sessao_gs`): a transição acaba quando os
  quatro mandarem.
- Pessoa, usina ou empresa que não serve: **404** "Pessoa ou usina não encontrada." (a mesma frase sempre). Na
  renovação, 404 = a sessão acaba lá.
- Cada leitura entra no Registro de acessos do GS (uma linha por pessoa, sistema e hora).

## O passe (a asserção da entrada pelo GS)

Além do de sempre (apelido, perfil, portão, empresa, o que o gerente liberou), o passe v2 leva:
- `sessao_gs`: a sessão da pessoa NAQUELE sistema (60 dias). Guardem e mandem como `X-Sessao-GS`.
- `usinas`: `[{gs, id}]`, o `id` no sistema que recebe. A O&M leva todas as usinas da empresa da sessão, também as fora
  do aplicativo (a régua do `GET /usinas`); o dono leva as concedidas e ligadas. Ou `todas_as_usinas` (a plataforma), ou
  `usinas_fora` (o GS não conseguiu montar a lista, ou ela passou do teto do passe: não é "nenhuma"; leiam o `GET
  /usinas-da-pessoa`).
- `proprietaria`: `{id, nome, meuplano: {id}}` do dono de usina, quando há.

## As rotas (prefixo `/api/v1/interno`)

| Rota | O quê |
|---|---|
| `GET /usinas-da-pessoa` | A **renovação**: `{gs, apelido, nome, email, perfil, empresa_id, sistemas, proprietaria, usinas \| todas_as_usinas \| usinas_fora, lido_em, sessao_gs}`. As usinas vêm como no passe v2 (`[{gs, id}]`, o `id` no sistema que pergunta), a lista inteira (sem o teto do passe). Com `X-Sessao-GS`, volta um `sessao_gs` novo, da MESMA sessão, valendo 60 dias a contar de agora: guardem no lugar do outro (quem usa todo dia não sai no 60º dia). Sugestão: reler de 10 em 10 min e encerrar a sessão no 404 com a frase "Pessoa ou usina não encontrada." (ela não muda sem aviso). |
| `GET /usinas[?ids=&alteradas_desde=]` | As usinas que a pessoa vê. A plataforma vê todas, a O&M as da empresa (também as fora do aplicativo, com `ativo` falso), o dono as concedidas. Cada usina: `{gs, codigo: "GS-0006", nome, empresa, empresa_id, meuwatt: {slug}, meuplano: {id}, termovision: {codigo}, cidade, uf, kwp, endereco, latitude, longitude, ativo, atualizado_em, proprietaria: {id, nome, meuplano: {id}}}`. O cabeçalho `X-GS-Lido-Em` é o relógio do GS: mande-o (menos 1 min) no próximo `alteradas_desde`. Sem fuso, `alteradas_desde` é de Brasília. |
| `GET /usinas/{gs}` | Uma usina. |
| `PATCH /usinas/{gs}` | Muda os dados básicos (`nome`, `endereco`, `cidade`, `uf`, `latitude` + `longitude` juntas, `kwp`). Quem pode: a O&M da usina e o administrador da plataforma, que entraram no sistema pelo GS nos últimos 30 dias. Resposta: `{usina, alterados}`. Cada campo mudado vai ao histórico com quem, de qual sistema, o antes e o depois. O `kwp` da usina ligada ao meuWatt não muda por aqui (abaixo): outro número é **400** e nada do pedido é gravado. |
| `POST /usinas` | **Registra a usina criada no sistema** (`{nome, referencia, cidade?, uf?, endereco?, latitude?, longitude?, kwp?}`; a `referencia` é o slug no meuWatt, o número no meuPlano ou o código no TermoVision; o meuGuarda usa as do GS e recebe 403). Respostas: **201** `criada` (nenhuma parecida; a que só existe no TermoVision nasce fora do aplicativo); **202** `a_confirmar` + `parecidas` (o gerente decide no oem-gs › Usinas); **200** `ligada` (devolve a usina do GS) ou `descartada`; **409** a usina já é de outra empresa. Pedir de novo é idempotente e é como o sistema sabe o que o gerente decidiu. |
| `GET /usinas/{gs}/mapa/objetos` | O mapa do GS (o do meuWatt) para o "Importar do GS" do TermoVision. |
| `GET /usinas/{gs}/mapa/itens` | **Os itens do mapa** para o TermoVision (fase 2 do mapa novo, 25/11/2026): tudo o que existe na usina, no mapa ou não. `{pode_editar, lido_em, itens: [{ref, tipo, nome, pai, detalhe, geometria, meuwatt: {objeto, slot_id | string_number | transformer_id | relay_id}, alterado_por, alterado_em}]}`. Refs estáveis: `trafo:<id>`, `inv:<slot_id>` (pai: o trafo), `str:<slot_id>:<n>` (pai: o inversor), `rele:<relay_id>` (pai: o trafo; o Geral sem pai), `novo:<uuid>` (a subestação criada pela tela) e `obj:<id>` (desenhado sem equipamento ligado). Tipos e formas: subestação Polygon; relé, trafo e inversor Point; string Polygon ou LineString. Lê quem vê a usina na lista do GS, pela sessão do passe (`X-Sessao-GS`); `pode_editar` só para a O&M e a plataforma. Sem a leitura do meuWatt, 502. |
| `PUT /usinas/{gs}/mapa/itens/{ref}` · `DELETE …/{ref}` | Põe, move (`{geometria, antes}`) e tira (`{antes}`) o item, como a pessoa (o token DELA no meuWatt). O `antes` é a geometria que a tela viu (nula = fora do mapa): o meuWatt confere numa transação e, se outra pessoa mexeu depois, **409** `{detail, item}` com o item como está. A mesma geometria de novo é 200 sem mudar, e tirar o que já saiu é 200: o pedido repetido é inofensivo. A subestação nova vem com `novo:<uuid>`, `tipo: "subestacao"` e `nome`; o ref fica para sempre (no `origem` do objeto, `gs-item:novo:<uuid>`), e mandar de novo não cria outra. Respostas: 200 `{item}` (o tirado volta sem geometria; a subestação tirada, `item: null`), 403 para quem não é da O&M ou sem a conexão própria com o meuWatt, 404 para o ref que não existe. |
| `GET /usinas/{gs}/mapa/cabos` · `PUT …` | **Os cabos das strings** (26/11/2026), só o TermoVision. GET (quem vê a usina): o `{strings: [{slot_id, string_number, mais_m, menos_m, total_m, secao_mm2, gerado_em, origem}]}` do meuWatt. PUT (a O&M, com o token DELA no meuWatt): `{gerado_em (com fuso, senão 400), secao_mm2 \| null, strings: [{slot_id, string_number, mais_m, menos_m}]}` → `{gravadas, novas, trocadas}`; tudo ou nada, a string fora do cadastro volta **422** com a frase de lá; o mesmo de novo não duplica. Sem resposta do meuWatt, 502 ("PODEM ter sido gravados"). |
| `POST /usinas/{gs}/mapa` · `DELETE /usinas/{gs}/mapa?termovision=` | Liga e desliga o mapa do TermoVision (só o TermoVision; a O&M com entrada pelo GS nas últimas 12 h). |
| `POST /passe/termovision` | O passe do TermoVision para o mapa embutido no meuWatt e no meuPlano: `{assertion, expira_em}`. Só para quem tem o TermoVision liberado e entrou no sistema que pede pelo GS, ela mesma, nas últimas 12 h. |

## O kWp da usina ligada ao meuWatt vem do meuWatt (26/11/2026)

No meuWatt a potência da usina é a soma das strings cadastradas, e é ela que entra na taxa de desempenho. Por isso,
na usina com `meuwatt: {slug}`:

- O GS **guarda** o número de lá em `kwp` (não lê na hora). Quem grava é a conferência diária
  (`services/conferencia.py`, no motor, 1×/dia e a cada deploy): quando o `total_capacity_kwp` do meuWatt é um número
  positivo e difere do guardado em mais de 0,01, ele entra, com `atualizado_em` novo e uma linha no histórico em nome
  do meuWatt, sem pessoa. meuWatt fora do ar, sem número ou com zero: o guardado fica. A usina recém-ligada recebe o
  número na conferência seguinte.
- `PATCH /usinas/{gs}` (e a tela Dados do oem-gs) **recusa** o `kwp` diferente do guardado: **400** "O kWp desta usina
  vem do meuWatt, calculado pelas strings cadastradas lá: mude as strings no meuWatt. Nada foi alterado." O pedido
  inteiro é recusado (os outros campos que vieram junto não são gravados). O mesmo número de novo passa. Só o
  próprio meuWatt (`X-Sistema: meuwatt`) o manda por esta rota.
- `GET /usinas` e a porta da máquina continuam devolvendo o `kwp` guardado, que agora é o do meuWatt: o meuWatt o
  recebe de volta igual.
- A usina que não está no meuWatt segue como antes: `kwp` opcional, editável no GS e pelos sistemas.

## A porta da máquina (só a chave, sem pessoa)

`GET /api/v1/interno/maquina/usinas[?alteradas_desde=]`. Para a rotina do servidor do sistema, sem ninguém na tela,
manter a cópia dele do vínculo (o meuWatt preencher e conferir o número do GS de cada usina, por exemplo).

- **Quem chama:** o servidor do meuWatt, do meuPlano ou do TermoVision, só com `X-Sistema` + `X-Chave-Interna`. Os
  cabeçalhos de pessoa não são lidos (mandar não muda nada). Sem a chave certa, o mesmo **401** "Chave inválida.". O
  meuGuarda usa o número do GS e não tem usina ligada a ele: **403**.
- **O que volta:** `{usinas: [...], desligadas: [...]}`. Em `usinas`, todas as usinas do índice ligadas AO SISTEMA QUE
  CHAMA, de qualquer empresa, também as desligadas no aplicativo (`ativo` falso): `{gs, codigo: "GS-0006", nome,
  meuwatt: {slug} | meuplano: {id} | termovision: {codigo}, cidade, uf, kwp, endereco, latitude, longitude, ativo,
  atualizado_em}`. Das três referências vem só a de quem chama.
- **O que não volta, de propósito:** a empresa, a proprietária, a mesma usina nos outros sistemas (nem como nulo) e
  qualquer coisa de pessoa. A chave continua sem falar por ninguém: ela só lê as linhas do índice que são dela.
- **Reler só o que mudou:** `alteradas_desde` e `X-GS-Lido-Em` são os do `GET /usinas` (mande o `X-GS-Lido-Em`, menos
  1 min, no próximo `alteradas_desde`; sem fuso, é de Brasília). A usina volta quando qualquer dado da linha dela mudou,
  também o que esta rota não mostra (o vínculo com outro sistema, a proprietária): pode voltar igual.
- **O vínculo que saiu:** com `alteradas_desde`, `desligadas` traz `{gs, codigo, meuwatt: {slug} (a referência que
  saiu), desligada_em}` para cada referência do sistema que deixou aquela usina do GS de lá para cá (do histórico por
  campo). Apliquem as `desligadas` antes das `usinas`: a referência que mudou de usina sai de uma e vem na outra. Na
  leitura inteira (sem `alteradas_desde`) `desligadas` vem vazia: o que não veio em `usinas` não está ligado.
- **O limite:** as `desligadas` valem o que o histórico guarda. A usina apagada do GS leva o histórico junto, e um
  vínculo mudado direto no banco não deixa linha. Por isso, além de reler o que mudou, façam uma **leitura inteira de
  tempos em tempos** (uma vez por dia basta) e tirem o que não veio.
- **O registro:** uma linha por sistema e hora no Registro de acessos, sem pessoa ("Servidor do meuWatt (sem pessoa)"),
  que só a plataforma vê.

## O índice de dispositivos (porta da máquina, 26/11/2026)

O índice de usinas um andar abaixo (`gs_device_links`): o GS dá um número a cada POSIÇÃO de equipamento da usina (o
lugar: "transformador 1", "inversor da posição 3"; não o aparelho, que pode ser trocado), e cada sistema guarda esse
número ao lado do registro dele. Nesta fase: transformadores e inversores, vindos do meuWatt.

- **O número:** `gd` (inteiro), mostrado como `GD-000017` (seis dígitos; o da usina é `GS-0006`). É para sempre: o
  dispositivo que some e volta tem o mesmo.
- **A grafia padrão da referência do meuWatt** é a que as rotas do mapa já usam: `trafo:<transformers.id>` e
  `inv:<inverter_slots.id>` e, desde 27/11/2026, `str:<inverter_slots.id>:<n>` (a string; abaixo),
  `rele:<relays.id>`, `est:<weather_stations.id>` e `ssu:<ssu_readers.id>` (abaixo). Esta é A grafia: em
  minúsculas, sem espaço, com o número de lá. Os tipos: `transformador` e `inversor` agora; reservados `string`,
  `rele`, `estacao`, `medidor`, `stringbox` e `gateway`.
- **Quem chama:** o servidor do sistema, com `X-Sistema` + `X-Chave-Interna` (sem pessoa). A LISTA (`PUT
  …/dispositivos`) é só do **meuWatt**; os NÓS (`PUT …/dispositivos/nos`, abaixo) são só do **meuPlano**; os dois leem
  (`GET`). Chave errada: **401** "Chave inválida.". meuGuarda: **403**. Quem não entra naquela rota: **403** ("…ainda
  não recebe do meuPlano…" na lista; "Quem liga nós aos dispositivos é o meuPlano…" nos nós; o TermoVision ainda não
  entra em nenhuma). Usina que não existe ou que não está ligada ao sistema que chama: **404** "Pessoa ou usina não
  encontrada." (a mesma frase).
- **É uma escrita só com a chave, e é estreita:** o sistema grava só a coluna DELE no dispositivo (o meuWatt a
  referência dele, o meuPlano o nó dele), só nas usinas ligadas a ele; nunca um dado da usina (nem o `atualizado_em`
  dela), nunca a referência de outro sistema. O meuPlano não cria dispositivo nem muda nome, tipo ou pai, com uma
  exceção: o equipamento de rede e de acesso, que nasce dele (`PUT …/dispositivos/proprios`, abaixo).

### `PUT /api/v1/interno/maquina/usinas/{gs}/dispositivos`

A lista INTEIRA das posições daquela usina no sistema que chama (até 5000):

```json
{"dispositivos": [
  {"ref": "trafo:41", "tipo": "transformador", "nome": "TR-01", "pai": null},
  {"ref": "inv:99", "tipo": "inversor", "nome": "INV12", "pai": "trafo:41"}
]}
```

`pai` é a `ref` de outro dispositivo da MESMA lista (em qualquer ordem), ou nulo (pode faltar). Tudo numa transação:

- `ref` nova: nasce, com um `gd` novo. `ref` conhecida nesta usina: o `nome`, o `tipo` e o `pai` são atualizados se
  mudaram; a que estava ausente volta. O `atualizado_em` só anda no que mudou: a mesma lista de novo não muda nada.
- **Ausente:** o dispositivo desta usina que NÃO veio na lista nunca é apagado: fica `ativo: false`, com a data da
  primeira lista em que faltou (`ausente_desde`, no banco). A lista vazia põe todos como ausentes.
- **409:** uma `ref` que já é de OUTRA usina do GS (ativa ou ausente lá) recusa o pedido inteiro, e o `detail` diz
  quais ("Já em outra usina do GS: inv:99. Um dispositivo não muda de usina sozinho: nada foi gravado."). Também 409
  quando dois pedidos gravam a mesma `ref` ao mesmo tempo ("…mande de novo.").
- **409 da guarda da foto** (30/11/2026): só na usina que tem dispositivo cadastrado no GS aguardando nascer, quando a
  lista traz `ref` que o GS não conhece. O `detail` é um objeto com `nascimentos_abertos` (abaixo, "O dispositivo que
  nasce no GS"). A usina sem nascimento aguardando não muda em nada. Só com `NASCIMENTOS` ligado: desligado, a guarda
  não roda e esta rota é a de antes, letra por letra.
- **A string é uma POSIÇÃO** (27/11/2026): a do inversor mais o número da ENTRADA CC em que ela está ligada. O
  número tem buracos (não é a ordem numa lista). `{"ref": "str:111:7", "tipo": "string", "nome": "String 7",
  "pai": "inv:111"}`: o `pai` é obrigatório e é o inversor DELA (a mesma vaga da `ref`), na mesma lista. A string que
  sai da entrada fica ausente, como qualquer dispositivo; a mesma entrada de novo volta com o mesmo `gd`.
- **O relé, a estação e o medidor da fronteira** (27/11/2026), na mesma lista inteira, com as mesmas garantias (um
  `gd` para sempre, ausente quando não vem, nunca apagado):

  | `tipo` | `ref` | `pai` |
  |---|---|---|
  | `rele` | `rele:<relays.id>` | o `trafo:<id>` dele, na mesma lista, ou nulo (o relé da usina) |
  | `estacao` | `est:<weather_stations.id>` | o `trafo:<id>` dela, na mesma lista, ou nulo |
  | `medidor_ssu` | `ssu:<ssu_readers.id>` | sempre nulo (é da usina) |
  | `gateway` | `gw:<gateways.id>` | sempre nulo (28/11/2026: o gateway serve a usina; vários transformadores pendem de um) |

  A lista SEM nenhum deles segue valendo como antes. Quando eles já existem no GS e a lista vem sem eles, ficam
  ausentes, como qualquer dispositivo que não veio. O `medidor` (sem `_ssu`) segue reservado para o medidor de energia.
- **422:** a `ref` fora da grafia (`^(trafo|inv|rele|est|ssu|gw):\d+$` ou `^str:\d+:\d+$`; qualquer outro prefixo), o
  `tipo` que não é o da `ref`, a `ref` repetida, o `pai` que não está na lista (ou é o próprio), a string cujo `pai`
  não é o `inv:` da vaga dela, o relé ou a estação cujo `pai` não é um `trafo:`, o medidor da fronteira ou o gateway com `pai`;
  nesses o `detail` é uma frase. O corpo fora do formato (campo a mais, `nome`
  vazio, mais de 5000) é o 422 do FastAPI, com `detail` em lista.

Resposta **200**:

```json
{"dispositivos": [
   {"gd": 17, "codigo": "GD-000017", "tipo": "transformador", "nome": "TR-01", "pai": null, "ativo": true,
    "meuwatt": {"ref": "trafo:41"}},
   {"gd": 18, "codigo": "GD-000018", "tipo": "inversor", "nome": "INV12", "pai": 17, "ativo": true,
    "meuwatt": {"ref": "inv:99"}}],
 "criados": 2, "alterados": 0, "ausentes": 0}
```

`pai` na resposta é o `gd` do pai. A lista traz todos os dispositivos da usina com referência do sistema que chama,
também os ausentes (`ativo: false`), na ordem do `gd`. Os contadores dizem o que ESTE pedido fez: `criados` (ganharam
número), `alterados` (os que já existiam e mudaram de nome, tipo ou pai, ou voltaram) e `ausentes` (ficaram ausentes
agora; os que já estavam não contam).

### `GET /api/v1/interno/maquina/usinas/{gs}/dispositivos`

A mesma lista (`{"dispositivos": [...]}`), sem os contadores. Mesmas recusas (401, 403, 404). Para o **meuWatt**, como
acima (só os dispositivos com referência dele, só o bloco `meuwatt`). Para o **meuPlano**, na usina ligada a ele
(`meuplano: {id}`), TODOS os dispositivos da usina, com os dois blocos, como na resposta dos nós (abaixo).

### `PUT /api/v1/interno/maquina/usinas/{gs}/dispositivos/nos` (o meuPlano liga os nós dele, 27/11/2026)

O meuPlano não cria dispositivo: ele diz "o meu nó N é a posição que vocês conhecem como `inv:99`", e o GS guarda o nó
naquela linha. Os pares vêm já casados por uma pessoa na tela do meuPlano (não há fila de confirmação aqui). Só o
meuPlano chama, na usina ligada a ele. Até 5000 pares:

```json
{"nos": [{"ref": "inv:99", "node_id": 555}, {"ref": "trafo:41", "node_id": 500}]}
```

`ref` é a do meuWatt na grafia PADRÃO (`trafo:<n>`, `inv:<n>` e, desde 27/11/2026, `str:<vaga>:<n>`, `rele:<n>`,
`est:<n>`, `ssu:<n>` e `gw:<n>`; quem chama
traduz a dele). **As strings são ligadas AUTOMATICAMENTE** (o dono, 27/11/2026): quem casa a string com o nó é a rotina
do meuPlano, que conhece a árvore dele, e manda os pares por esta rota (num pedido só de strings, uns 400 por usina);
ninguém confirma uma a uma, e a tela do gerente só mostra a conta por inversor. As regras são as mesmas de qualquer
dispositivo. `node_id` é o `nodes.id` do
meuPlano (inteiro ≥ 1) ou nulo; o campo é obrigatório. Tudo numa transação, e o mesmo pedido de novo não muda nada:

- O dispositivo DESTA usina com aquela `ref` (ativo ou ausente) ganha o nó; o `atualizado_em` só anda se mudou.
- **A `ref` sem dispositivo nesta usina não é erro:** volta em `sem_dispositivo` e nada é gravado para ela.
- **Um nó é uma posição só.** O nó que já está em OUTRO dispositivo (de qualquer usina) recusa o pedido inteiro:
  **409** "O nó 555 já está no dispositivo GD-000021. Um nó é uma posição só: desligue-o de lá no mesmo pedido. Nada
  foi gravado." A não ser que o MESMO pedido tire aquele dispositivo do nó (dando-lhe outro nó ou nulo): é a troca, e
  passa. Também 409 quando dois pedidos ligam o mesmo nó ao mesmo tempo ("…mande de novo.").
- **Não vir não é desligar.** O dispositivo com nó que NÃO veio no pedido fica como está (o vínculo é com a posição e
  atravessa a troca do aparelho no meuPlano); a lista vazia não muda nada. Desligar é explícito:
  `{"ref": "inv:99", "node_id": null}`.
- **422:** a mesma `ref` duas vezes, o mesmo `node_id` duas vezes (dois nulos não contam), a `ref` fora da grafia
  padrão; nesses o `detail` é uma frase. O corpo fora do formato (campo a mais, `node_id` ausente, zero ou não
  inteiro, mais de 5000) é o 422 do FastAPI, com `detail` em lista.
- A lista do meuWatt (`PUT …/dispositivos`) não mexe no nó: o dispositivo que fica ausente lá guarda o nó dele.

Resposta **200**:

```json
{"dispositivos": [
   {"gd": 19, "codigo": "GD-000019", "tipo": "transformador", "nome": "TR-01", "pai": null, "ativo": true,
    "meuwatt": {"ref": "trafo:41"}, "meuplano": {"node_id": 500}},
   {"gd": 21, "codigo": "GD-000021", "tipo": "inversor", "nome": "INV12", "pai": 19, "ativo": true,
    "meuwatt": {"ref": "inv:99"}, "meuplano": {"node_id": 555}},
   {"gd": 22, "codigo": "GD-000022", "tipo": "inversor", "nome": "INV13", "pai": 19, "ativo": true,
    "meuwatt": {"ref": "inv:100"}, "meuplano": null}],
 "ligados": 2, "desligados": 0, "sem_dispositivo": ["inv:777"]}
```

`dispositivos` são TODOS os da usina (para o meuPlano guardar o `gd` em cada nó e ver o que ainda está sem nó), também
os ausentes, na ordem do `gd`. `meuplano` é nulo quando a posição não tem nó; `meuwatt` seria nulo num dispositivo que
o meuWatt não conhece (hoje não existe). Os contadores dizem o que ESTE pedido fez: `ligados` (ganharam nó ou trocaram
de nó), `desligados` (perderam o nó); o que já estava assim não conta.

**O registro:** uma linha por sistema, usina e hora no Registro de acessos, sem pessoa ("Servidor do meuWatt (sem
pessoa)"): `leitura` para o GET, `gravacao` para os dois PUT.

### `PUT /api/v1/interno/maquina/usinas/{gs}/dispositivos/proprios` (os dispositivos que nascem do meuPlano, 03/12/2026)

O equipamento de rede e de acesso da usina não existe no meuWatt (o datalogger lá é só o IP do transformador; o
computador, o roteador, o switch e o modem nem isso), mas é onde ficam as credenciais que a equipe consulta. Para ele
ter número no índice, **nasce do meuPlano**: é a exceção à regra "o meuPlano não cria dispositivo", e vale só para os
tipos `datalogger`, `computador`, `roteador`, `switch` e `modem` (`dispositivos.DO_MEUPLANO`). O nobreak fica de fora:
nasce do meuWatt, como todo equipamento monitorado.

```json
{"dispositivos": [
  {"node_id": 810, "tipo": "computador", "nome": "PC da sala de controle"},
  {"node_id": 812, "tipo": "datalogger", "nome": "SmartLogger TR-01"}
]}
```

A posição é o nó (`node_id` = `nodes.id` do meuPlano); não há `ref` nem `pai`. É a lista INTEIRA da usina, com a regra
da lista do meuWatt:

- nó novo: nasce, com um `gd` novo, já ligado ao nó e sem referência do meuWatt. Nó conhecido: o `nome` e o `tipo` são
  atualizados se mudaram. A mesma lista de novo não muda nada.
- **Ausente:** o dispositivo nascido do meuPlano que não veio fica `ativo: false` e volta com o mesmo número. A lista
  só toca nos dispositivos que nasceram do meuPlano: os do meuWatt (e os nós ligados a eles) ficam como estão, e a
  lista do meuWatt não deixa ausente o que nasceu do meuPlano.
- O nó que já é a posição de um dispositivo de outro sistema nesta usina (o inversor do meuWatt ligado por `…/nos`)
  não vira outro dispositivo: volta em `ja_ligados`, sem erro.
- **409:** o nó que já é de dispositivo de OUTRA usina recusa o pedido inteiro ("Já em outra usina do GS: nó 810…").
- **422:** tipo fora dos cinco, nó repetido, nome vazio, campo a mais. **403:** quem não é o meuPlano. **404:** a usina
  sem vínculo com o meuPlano.

Resposta (200): `{"dispositivos": [...], "criados": 2, "alterados": 0, "ausentes": 0, "ja_ligados": []}`, com TODOS os
dispositivos da usina no formato da resposta dos nós (`meuwatt` nulo nos que nasceram do meuPlano). O meuWatt não vê
esses dispositivos na leitura dele (não têm referência dele).

### O dispositivo que nasce no GS e desce para o meuWatt (30/11/2026)

Até aqui o índice só recebia. Agora o **gerente da O&M** cadastra no GS um dispositivo que ainda não existe em sistema
nenhum, e o meuWatt o **busca** (o GS não chama ninguém). Código: `services/nascimentos.py`, `gs_device_nascimentos`,
`tests/test_nascimentos.py`. Nesta fatia nascem só o **medidor da fronteira** (`medidor_ssu`) e a **string**: são os dois
que o meuWatt sabe remover quando o cadastro sai errado. Os outros tipos são recusados no cadastro (422).

**Nasce desligado.** `NASCIMENTOS=false`: as duas rotas da máquina respondem **503** ("O Gestão Solar ainda não cria
dispositivo em outro sistema neste ambiente.", depois da conferência da chave e do sistema) e as quatro do gerente
**404** "Não encontrado"; nenhum pedido novo nasce. E as rotas que já existiam antes (a lista e a leitura do índice
pela máquina, o `PUT …/nos` do meuPlano, a tela Equipamentos e o salvar dela) não leem `gs_device_nascimentos`: nem a
guarda da foto (abaixo) roda, nem o filtro que tira das listas o que não nasceu. Fazem exatamente as consultas de antes
da fase 5 (há teste que conta as consultas, e outro que roda essas rotas num banco SEM a tabela nova), e a migração
pode até faltar no deploy sem derrubar nada.

⛔ **Desligar depois de ter ligado SOLTA a guarda.** O pedido que ficou `aguardando` deixa de segurar a lista: se o
meuWatt já criou o dispositivo e o resultado não chegou, a referência dele entra pela lista com OUTRO número. E os
números cadastrados no GS que não nasceram (aguardando, recusado, cancelado) voltam às listas como dispositivos sem
referência. Antes de desligar, cancele (ou espere o resultado de) cada pedido aguardando; os cancelados aparecem de
volta de qualquer jeito, por isso o caminho seguro é não desligar num ambiente onde a chave já foi ligada.

O caminho de um nascimento:

1. O gerente cadastra. O dispositivo ganha o `gd` NA HORA (uma linha de `gs_device_links` sem referência) e o pedido
   fica `aguardando`. Enquanto não nasce, ele NÃO aparece em nenhuma lista do índice (nem no `GET …/dispositivos` do
   meuWatt ou do meuPlano, nem na tela Equipamentos).
2. O meuWatt lê os que aguardam (`GET …/dispositivos/nascimentos`), cria o registro dele e devolve o resultado
   (`PUT …/dispositivos/nascimentos/{gd}`): `criado`, com a referência de lá, ou `recusado`, com a frase de lá.
3. A lista inteira do meuWatt (`PUT …/usinas/{gs}/dispositivos`) traz a referência nova, que o GS já conhece: o
   dispositivo fica `ativo`, com o MESMO `gd`, e conta em `alterados` (não em `criados`). Daí em diante o `nome`, o
   `tipo` e o `pai` são os da lista, como em qualquer dispositivo.

Os estados do pedido: `aguardando` → `criado` | `recusado` | `cancelado`; o `recusado` corrigido pelo gerente volta a
`aguardando`. O `gd` de um cancelado não volta a ser de outro dispositivo.

#### `GET /api/v1/interno/maquina/dispositivos/nascimentos`

Só o **meuWatt**, só com a chave (`X-Sistema` + `X-Chave-Interna`). **401** chave errada; **403** meuGuarda ("Este
sistema usa as usinas do GS…") e meuPlano/TermoVision ("O Gestão Solar ainda não cria dispositivo no meuPlano: por
enquanto, só no meuWatt."). Sem parâmetro. Resposta **200**:

```json
{"guarda_da_foto": true,
 "nascimentos": [
   {"gd": 412, "usina": {"gs": 6, "meuwatt": {"slug": "ibitinga"}}, "tipo": "medidor_ssu",
    "nome": "SSU Fronteira 2", "pai": null,
    "atributos": {"modelo": "abs-cel-ssu", "ip": "192.168.100.30", "porta": 5027, "slave_id": 200,
                  "wh_por_pulso": 0.6, "rtc": 40.0, "rtp": 120.0}},
   {"gd": 413, "usina": {"gs": 6, "meuwatt": {"slug": "ibitinga"}}, "tipo": "string",
    "nome": "String 7", "pai": {"gd": 40, "meuwatt": {"ref": "inv:77"}},
    "atributos": {"numero": 7, "modulo": "jinko-tiger-neo-570", "quantidade_modulos": 28}}]}
```

- Só os `aguardando`, só nas usinas ligadas a quem chama (de qualquer empresa), na ordem do `gd`. O recusado sai da
  lista até o gerente corrigir; o criado e o cancelado não voltam. A usina que deixou de estar ligada ao meuWatt sai.
- `guarda_da_foto: true` diz que este GS tem a guarda abaixo. O meuWatt só processa nascimento de um GS que diga isso.
- `pai` é nulo no medidor (é da usina). Na string é o inversor dela: o `gd` e a referência dele no meuWatt.
- `atributos`, por tipo, sempre completos (nenhum tem padrão) e sem chave a mais:

  | `tipo` | `atributos` |
  |---|---|
  | `medidor_ssu` | `modelo` (texto, a chave do modelo no meuWatt; o GS não confere se existe), `ip` (IPv4), `porta` (1 a 65535), `slave_id` (1 a 247), `wh_por_pulso`, `rtc`, `rtp` (números finitos maiores que zero: `1e999` e `Infinity` são recusados no cadastro) |
  | `string` | `numero` (a entrada CC, 1 a 32), `modulo` (texto: o `pv_modules.id` do meuWatt; o GS não confere se existe), `quantidade_modulos` (inteiro, 1 a 100: o teto do `module_count` do meuWatt) |

- O `nome` da string é sempre `String <numero>` (o gerente não escolhe: é o que a lista do meuWatt manda depois).
- Uma linha por hora no Registro de acessos (`leitura`, sem pessoa).

#### `PUT /api/v1/interno/maquina/dispositivos/nascimentos/{gd}`

O que o meuWatt fez com o pedido. Só a chave. Corpo (campo a mais é o 422 do FastAPI):

```json
{"resultado": "criado", "ref": "ssu:31"}
```
```json
{"resultado": "recusado", "status": 409, "motivo": "O endereço 192.168.100.30:5027 slave 200 já está em uso nesta usina por SSU Fronteira (ssu:12)."}
```

`criado` vem com a `ref` e só com ela; `recusado` vem com `status` (400 a 499) e `motivo` (1 a 500 letras) e só com
eles. Resposta **200**:

```json
{"gd": 412, "codigo": "GD-000412", "estado": "criado", "ref": "ssu:31"}
```

(no recusado: `"estado": "recusado", "ref": null`.)

- **criado:** o dispositivo ganha a referência (a coluna do meuWatt, e só ela). A `ref` tem de ser a do tipo: `ssu:<número>`
  no medidor; na string, exatamente `str:<a vaga do pai>:<numero do cadastro>` (senão **422**, com frase). O mesmo
  resultado de novo é **200** sem mudar nada (o meuWatt repete quando não soube se chegou). Aceito também no pedido que
  estava `recusado` (o resultado atrasado: vale o que existe lá).
- **recusado:** o `status` e o `motivo` ficam guardados, o `motivo` vai à tela do gerente como veio, e o pedido sai da
  lista até ele corrigir. A mesma recusa de novo é 200 sem mudar.
- **404** "Pessoa ou usina não encontrada.": o `gd` que não é de cadastro do sistema que chama (não existe, é um
  dispositivo comum, ou a usina já não está ligada a ele).
- **410** "O cadastro GD-000412 foi cancelado no Gestão Solar.": o gerente cancelou. Se o meuWatt já tinha criado, o
  registro fica lá (remove-se na tela dele); sem nascimento aguardando, a lista seguinte dá a ele um número NOVO.
- **409:** `criado` com outra `ref` num pedido que já nasceu ("GD-000412 já nasceu como ssu:31: não vira ssu:32…");
  `recusado` num pedido que já nasceu; a `ref` que já é de outro dispositivo do GS ("A referência ssu:31 já é
  GD-000017 no GS…"); dois pedidos gravando a mesma `ref` ao mesmo tempo ("…mande de novo."). Nada é gravado.
- Cada mudança entra no histórico da usina (`nascimento_de_dispositivo`, em nome do meuWatt, sem pessoa).

#### A guarda da foto (no `PUT …/usinas/{gs}/dispositivos`)

Só com `NASCIMENTOS` ligado (desligado ela não roda; ver "Nasce desligado" acima). Enquanto a usina tem nascimento `aguardando`, a lista que traz uma `ref` que o GS NÃO conhece naquela usina é recusada
inteira, **409**, e nada é gravado (nem as outras mudanças da lista, nem os ausentes, nem a linha do Registro de
acessos):

```json
{"detail": {"mensagem": "Há dispositivo cadastrado no Gestão Solar esperando nascer nesta usina (GD-000412, GD-000413), e a lista trouxe referência que o GS não conhece (ssu:31): devolva antes o resultado de cada nascimento. Nada foi gravado.",
            "nascimentos_abertos": [412, 413]}}
```

- O porquê: a referência desconhecida pode ser a do dispositivo que o meuWatt criou e cujo resultado não chegou aqui.
  Gravá-la pela lista daria a ele um SEGUNDO número. `nascimentos_abertos` são TODOS os `gd` que aguardam naquela usina,
  na ordem; o meuWatt devolve o resultado dos que ele já criou e manda a lista de novo.
- Só o `aguardando` segura: o recusado e o cancelado, não. A lista só com referências conhecidas (ou vazia) passa
  mesmo com nascimento aguardando.
- A conferência da lista vem antes (o 422, o 403 e o 404 de sempre não mudam). É o único 409 desta rota com `detail`
  em objeto; os outros dois seguem com `detail` em frase.
- **A usina sem nascimento aguardando responde exatamente como antes**, byte a byte (há um teste que compara as
  respostas com a guarda e sem ela).

#### O gerente: `…/api/empresa/usinas/{id}/dispositivos/nascimentos`

Com a sessão do gerente da O&M (não é rota dos sistemas; nesta fatia só a API, ainda sem tela). O dono de usina, o
técnico e a plataforma são 401/403; a usina de outra empresa é **404** "Usina não encontrada nesta empresa".

| Rota | O quê |
|---|---|
| `GET …/nascimentos` | `{nascimentos: [...]}`: os cadastros da usina em qualquer estado, na ordem do `gd`. |
| `POST …/nascimentos` | Cadastra: `{tipo, nome?, pai?, atributos}` (`pai` é o `gd` do inversor da string; nulo no medidor; o `nome` é obrigatório no medidor e não se escolhe na string). **201** com o cadastro. |
| `PUT …/nascimentos/{gd}` | Corrige o **recusado** (`{nome?, pai?, atributos}`; o tipo não muda), que volta a `aguardando` com o mesmo `gd`. No que ainda aguarda é **409** ("…cancele e cadastre de novo."): o meuWatt pode estar criando agora. |
| `DELETE …/nascimentos/{gd}` | Cancela o `aguardando` ou o `recusado`. De novo é 200 sem mudar. O que já nasceu é **409** ("…para tirá-lo, remova lá."). |

O cadastro, na resposta das quatro:

```json
{"gd": 412, "codigo": "GD-000412", "tipo": "medidor_ssu", "nome": "SSU Fronteira 2", "pai": null,
 "atributos": {"modelo": "abs-cel-ssu", "ip": "192.168.100.30", "porta": 5027, "slave_id": 200,
               "wh_por_pulso": 0.6, "rtc": 40.0, "rtp": 120.0},
 "estado": "aguardando", "ref": null, "motivo": null, "recusa_status": null,
 "criado_em": "2026-11-30T17:02:11.123456Z", "atualizado_em": "2026-11-30T17:02:11.123456Z"}
```

(`ref` é a referência no meuWatt depois de criado; `motivo` e `recusa_status` só no recusado; as datas em UTC.)

As recusas do cadastro (o `detail` é uma frase): **422** o tipo fora da fatia ("O Gestão Solar ainda não cria inversor
no meuWatt: cadastre no meuWatt. Por enquanto nascem aqui só o medidor da fronteira (medidor_ssu) e a string
(string)."), o atributo que falta ("Falta rtc para cadastrar o medidor da fronteira."), o que sobra, o valor fora da
faixa, o medidor com pai, a string sem pai ou com pai que não é inversor; **404** o pai que não é desta usina; **409**
a usina que não está ligada ao meuWatt, o inversor que o meuWatt ainda não conhece, a entrada que já tem string no
índice (ativa ou ausente), e o mesmo endereço (ou a mesma entrada) em outro cadastro da usina que ainda não nasceu. O
que só o meuWatt sabe (o modelo existe, o módulo existe, o endereço está livre lá, a capacidade do inversor bate) é
conferido LÁ, e volta como `recusado` com a frase dele. Cada cadastro, correção e cancelamento entra no histórico da
usina (`nascimento_de_dispositivo`, com quem fez).

### Quem casa o nó com o dispositivo (27/11/2026)

O meuPlano não tem os inversores nem os transformadores casados com o meuWatt (os vínculos de lá são só de rede),
então a rota dos nós acima não liga nada sozinha. Quem diz qual nó é qual dispositivo é o **gerente da O&M**, no
oem-gs › Usinas › Equipamentos (`GET /api/empresa/usinas/{id}/dispositivos` e `PUT …/dispositivos/nos`, com a sessão
dele; não é rota dos sistemas). O GS lê os nós da usina no meuPlano com a conta da empresa
(`GET /api/v1/meuacesso/usinas/{usina_id}/nodes`), mostra como candidatos só os `transformador_potencia` e os
`inversor`, e propõe o par (pelo número; senão pela ordem; o inversor só dentro do transformador cujo nó se sabe). O
relé, a estação e o medidor da fronteira também são ligados ali pela pessoa, sem sugestão (candidatos: `rele_protecao`
e `rele_temperatura`; `estação solarimétrica`, `piranometro` e `datalogger`; `medidor_energia`), e o gateway
(candidato: `gateway`). A string, não. A
sugestão nunca é gravada sem o Salvar da pessoa. O que ela salva cai na mesma coluna (`mp_node_id`), com a mesma
regra (um nó é uma posição só), e o meuPlano o recebe na leitura dele (`GET …/dispositivos`, o bloco `meuplano`).

## A caixa pessoal do WhatsApp (só o meuPlano, 01/12/2026; por contato liberado desde 02/01/2027)

O número pessoal de cada pessoa (Meu WhatsApp, `wa_contas` do gateway) é só dela. **Por padrão o sistema não lê
nada**: a mensagem de um contato que ela não liberou não é guardada (sai do evento antes de ele ser gravado; fica só o
número e o nome do contato, na lista dela). Ela LIBERA um contato para um assunto do help-desk (na tela oem-gs › Meu
WhatsApp, pelo bot, ou pela tela do help-desk): dali em diante a conversa com ele é guardada, cifrada com a chave
dela, e cada mensagem vai ao assunto. O gerente, o admin da empresa e o admin da plataforma não leem por rota nenhuma.
A porta é a dos sistemas, com duas exigências a mais:

- só o `X-Sistema: meuplano` entra (os outros sistemas levam 404);
- a sessão do passe (`X-Sessao-GS`) é obrigatória, sem a transição dos 60 dias.

A caixa é sempre a do `X-Usuario-GS`. Mensagem, conversa ou número que não são dela dão 404, com a mesma frase de "não existe".

| Rota (`/api/v1/interno/caixa`) | O quê |
|---|---|
| `GET /conversas` | SÓ as conversas dos contatos liberados (as outras não existem), uma por (phone_number_id, wa_id): `{phone_number_id, wa_id, contato, telefone, nome, ultima:{…mensagem…}, ligacao:{assunto_id}\|null}`. Lista vazia = nenhum contato liberado (ou nada chegou depois de liberar), não "número não conectado" |
| `GET /conversas/{phone_number_id}/{wa_id}/mensagens?antes=&limite=50` | as mensagens, abertas |
| `POST /publicar {mensagem_ids, assunto_id}` | as mensagens inteiras, para o meuPlano gravar no assunto; tudo ou nada |
| `PUT /ligacoes {phone_number_id, wa_id, assunto_id}` | manda a conversa do contato para este assunto (libera o contato, se não estava) e devolve o que o GS guardava dela; a do recém-liberado volta vazia |
| `DELETE /ligacoes/{phone_number_id}/{wa_id}` | tira a liberação do contato: para de ir ao assunto, o GS apaga o que guardava dele e a conversa some de `GET /conversas`; o que já foi ao assunto fica |
| `POST /enviar {phone_number_id, wa_id, texto}` | o composer: sai pelo token do número DELA; 409 = fora da janela de 24 h ou número desconectado |
| `GET /midia/{mensagem_id}` | o arquivo, baixado da Meta com o token do número dela |

A mensagem é `{id, wamid, direcao, phone_number_id, wa_id, telefone, nome_perfil, tipo, texto, midia{mime,nome,legenda},
ocorrida_em, status, origem}`. A `origem` vale `celular` (o eco do aplicativo), `historico` (do celular, só do contato
que já estava liberado na conexão) ou `caixa` (o composer). O `contato` da conversa é a chave do contato (o telefone
normalizado, +55… com o nono dígito): a Meta entrega a mesma pessoa com `wa_id` sem o 9, e a liberação é pela chave.

**O que o GS empurra.** Enquanto o contato estiver liberado, o GS manda cada mensagem nova dele (entrada, eco, envio):
`POST {MEUPLANO_API_URL}/api/v1/interno/gs/helpdesk/mensagens`, com `X-Chave-Interna` = a chave do meuPlano e o corpo
`{assunto_id, gs_user_id, mensagem}`; a mensagem com arquivo leva `midia.conteudo_b64` (até 16 MB; acima, só a legenda). Lá é idempotente pelo `wamid` em cada assunto. Sem 2xx, o gateway avisa de novo na
varredura. O 404 (o assunto sumiu) tira a liberação do contato aqui. ⛔ A rota de lá não confere se a pessoa alcança o
assunto: quando a liberação nasce no GS (tela ou bot), o GS só aceita assunto que o token pessoal DELA lista em
`GET /api/v1/meuacesso/pipelines/global/{garantia,pendencia,sinistro,servico_adicional}/containers`.

## As fichas dos dispositivos (porta da máquina, 30/11/2026)

O passo seguinte do índice de dispositivos (guarda-chuva, fase 6): cada sistema deixa no GS uma **ficha** por
dispositivo (um JSON pequeno com o que ele sabe: parado desde quando, serviço em andamento, garantia), na rotina que já
fala com a porta da máquina. O GS guarda a ÚLTIMA de cada sistema e serve todas juntas; não interpreta os fatos. O
formato da ficha, o que é recusado, as chaves de cada sistema e as obrigações de quem grava e de quem lê estão em
**[`CONTRATO_FICHAS.md`](CONTRATO_FICHAS.md)**; aqui ficam as rotas e os códigos de resposta. Código:
`interno_fichas.py`, `empresa_fichas.py`, `services/fichas.py`; testes: `tests/test_fichas_regras.py`,
`tests/test_interno_fichas.py`, `tests/test_empresa_fichas.py`.

- **Quem chama:** o servidor do sistema, com `X-Sistema` + `X-Chave-Interna` (sem pessoa), como no índice. Chave errada:
  **401** "Chave inválida.". meuGuarda: **403** "Este sistema usa as usinas do GS: não tem usina ligada a ele.". Grava
  quem está em `FICHAS_SISTEMAS` (o padrão: meuWatt e meuPlano); o outro, **403** "As fichas ainda não recebem do
  TermoVision.". Leem os três (meuWatt, meuPlano, TermoVision), grave ou não.
- **As duas chaves de ligar, as duas falsas de nascença:** `FICHAS_GRAVAR` (os dois `PUT`) e `FICHAS_LER` (os dois
  `GET` da máquina e a leitura da equipe). Desligado: **503** "As fichas ainda não estão ligadas." na porta da máquina
  e **404** "Não encontrado" na da equipe, sem tocar tabela nenhuma; e a tela Equipamentos (a chave `fichas` nem
  vem) não lê as tabelas das fichas: as rotas de antes fazem as consultas de antes (há teste). Os tetos: `FICHAS_TETO_LOTE` (500 fichas por
  pedido) e `FICHAS_TETO_CORPO` (3 000 000 bytes).
- **A ficha não gravada não mexe no índice.** Estas rotas não dividem código, tabela escrita nem trava com as do índice
  de dispositivos, e nunca escrevem no dispositivo nem na usina (nem o `atualizado_em`). Uma ficha recusada, ou as
  fichas desligadas, não mudam nada do que está acima: a usina sem ficha se comporta exatamente como antes.
- **Usina que não existe ou que não está ligada ao sistema que chama: 404** "Pessoa ou usina não encontrada." (a mesma
  frase).

### `PUT /api/v1/interno/maquina/usinas/{gs}/fichas`

Um lote de fichas da usina: `{"fichas": [...], "evento": false}` (até 500; `evento` é opcional). Cada ficha tem a
resposta dela (`aceita`, `igual`, `removida` ou `recusada`, com o `motivo`), na ordem em que veio; a referência que não
veio fica como está. O lote vazio é a batida da rotina. Os códigos do PEDIDO, nesta ordem:

| Código | `detail` | Quando |
|---|---|---|
| 401 | "Chave inválida." | a chave não é a do `X-Sistema` |
| 403 | "Este sistema usa as usinas do GS…" / "As fichas ainda não recebem do {nome}." | meuGuarda; sistema fora de `FICHAS_SISTEMAS` |
| 503 | "As fichas ainda não estão ligadas." | `FICHAS_GRAVAR` falso |
| 411 | "Mande o Content-Length." | sem o cabeçalho (o corpo em pedaços não serve) |
| 413 | "Pedido grande demais para as fichas." | acima de `FICHAS_TETO_CORPO`, pelo cabeçalho ou pela conta dos bytes |
| 422 | "Corpo fora do formato das fichas." | não é JSON, não é `{"fichas": [...]}`, mais de 500, uma ficha que não é objeto, `evento` que não é booleano |
| 404 | "Pessoa ou usina não encontrada." | a usina não existe ou não é do sistema |
| 503 | "As fichas não estão prontas neste servidor (migração)." | falta a linha do contador (a migração `7f1c93ab52de` não rodou) |
| 409 | "Outro pedido gravou as mesmas fichas agora: nada foi gravado, mande de novo." | dois pedidos criaram a mesma ficha ao mesmo tempo |

Fora isso, sempre **200**, mesmo com todas as fichas recusadas:

```json
{"resultados": [
  {"ref": "inv:412", "gd": 231, "status": "aceita", "rev": 9118},
  {"ref": "str:412:5", "gd": 388, "status": "igual"},
  {"ref": "inv:999", "gd": null, "status": "recusada", "motivo": "unknown_device",
   "detalhe": "A referência inv:999 não é de dispositivo desta usina."},
  {"ref": "rele:7", "gd": 52, "status": "aceita", "rev": 9119,
   "avisos": [{"chave": "open_loss_kwh", "motivo": "forbidden_key"}]}],
 "aceitas": 2, "iguais": 1, "removidas": 0, "recusadas": 1, "versoes": [1]}
```

A ordem é a do `generated_at`, nunca a da chegada: a ficha mais velha que a guardada é recusada
(`older_than_stored`), também quando dois pedidos chegam juntos (o pedido trava a linha da volta daquela usina e
sistema antes de qualquer leitura, e a ficha só é regravada com `WHERE gerada_em <= a que chegou`).

### `PUT /api/v1/interno/maquina/fichas/pulso`

O caminho rápido (hoje, o serviço em andamento do meuPlano) diz "estou vivo e não devo ficha destas usinas":
`{"usinas": [6, 4]}` (até 2000 números do GS). Responde `{"usinas": [6], "ignoradas": [4], "lido_em": "…Z"}`: marca
`ultimo_evento_em` nas usinas ligadas a quem chama; as outras voltam em `ignoradas`, sem erro. Os mesmos 401, 403,
503, 411, 413 e 422 do `PUT` das fichas (o 422 também para o que não é `{"usinas": [inteiros]}`). Não entra no
Registro de acessos (não lê nem grava dado de dispositivo).

### `GET /api/v1/interno/maquina/fichas/revisoes`

O cursor da frota, para quem lê consultar a cada 30 s: de cada usina ligada a quem chama, `{gs, codigo, rev,
indice_em, voltas}` e o `lido_em` do GS. `rev` é o maior número de mudança das fichas dos OUTROS sistemas; `indice_em`
é quando o índice de dispositivos da usina mudou por último (nulo sem dispositivo); `voltas` diz quando cada outro
sistema bateu a rotina e o pulso. Com `ETag`: o `If-None-Match` igual responde **304**, sem corpo. 401, 403 (meuGuarda)
e 503 (`FICHAS_LER` falso).

### `GET /api/v1/interno/maquina/usinas/{gs}/fichas[?desde_rev=&de=&sistema=&limite=]`

As fichas de uma usina, só quando o cursor andou: sem `desde_rev`, a leitura inteira (só as vivas); com ele, o que
mudou depois (também as removidas). `de=outros` (o padrão) deixa de fora as de quem chama; `limite` até 2000 (padrão
1000). Responde `{usina, fichas: [...], rev_ate, mais, voltas, lido_em}`; cada ficha vem com o dispositivo a que
pertence AGORA (`gd`, `codigo`, `tipo`, `ativo`, `meuwatt: {ref}`). 401, 403, 503, **404** (a usina) e **422** (um
parâmetro fora do formato).

**A ficha vale enquanto a usina está ligada ao sistema que a gravou.** Desligada a usina de um sistema (ou apontada
para outra), ele recebe 404 e não consegue mais atualizar nem remover: as fichas e a volta dele naquela usina deixam de
ser servidas (nas revisões, nas fichas da usina e na leitura da equipe), sem apagar nada, e voltam como estavam quando
a usina é ligada de novo.

### A equipe da O&M lê a ficha de um dispositivo

`GET /api/empresa/usinas/{usina_id}/dispositivos/{gd}/ficha` (o gerente) e
`GET /api/tecnico/usinas/{usina_id}/dispositivos/{gd}/ficha` (o técnico), com a sessão do oem-gs; não é rota dos
sistemas. A identidade do dispositivo (do GS), as fichas vivas de cada sistema, as da usina e quem ainda não mandou.
Toda conta da empresa de O&M da usina lê; o cliente e o bot, não. **404** "Usina não encontrada nesta empresa", **404**
"Equipamento não encontrado nesta usina" (também o que ainda não nasceu, como na tela Equipamentos), **404** "Não
encontrado" (`FICHAS_LER` falso). O que ainda não nasceu não entra no `children_count`.

**O registro:** uma linha por sistema, usina e hora no Registro de acessos, sem pessoa: `gravacao` para o `PUT` das
fichas, `leitura` para o `GET` das fichas da usina; uma por sistema e hora para as revisões. O pulso e a leitura da
equipe não entram.

## "Parecida"

O nome igual depois de tirar acento, "UFV" e pontuação, um contido no outro, a mesma palavra marcante com o mesmo
número, ou o difflib ≥ 0,85; ou a menos de 1,5 km. Número diferente dos dois lados separa ("Monte Sião 6" e "7").
Quem decide se é a mesma é sempre o gerente (`services/dados_da_usina.parecidas`).

## O minhaFatura manda a fatura pelo WhatsApp do bot (13/12/2026)

`POST /api/v1/interno/minhafatura/enviar`, só o servidor do minhaFatura (`X-Sistema: minhafatura` + `X-Chave-Interna`;
sem a chave certa, 401). Código: `bff/app/api/v1/interno_minhafatura.py`; teste: `tests/test_interno_minhafatura.py`.

- Corpo: `{pessoa: <apelido do GS>, texto (até 500), link?: {url, titulo}, documento?: {url, nome}, chave?}`. `link.url`
  e `documento.url` têm de ser `https://fatura.gestao.solar/…` (outro endereço: 400). Com `documento`, o GS baixa o PDF
  (até 10 MB, sem seguir redirecionamento: o endereço precisa abrir sem login) e manda UMA mensagem, o documento com o
  texto e o link na legenda; sem ele, uma mensagem de texto. `chave`: o mesmo envio pedido de novo não sai duas vezes.
- O celular é o da conta do GS da pessoa. Resposta, sempre 200: `{enviado, motivo}`. `enviado: false` com o porquê
  quando: a pessoa não existe, está desligada ou sem o minhaFatura liberado; não tem celular; está **fora da janela de
  24 h** (não escreveu ao bot nas últimas 24 h); o PDF não baixou; o gateway ou a Meta recusaram.
- **Fora da janela de 24 h sai o modelo.** Com `modelo: {nome, parametros[5]}` no corpo (`gs_fatura_do_mes`,
  `gs_fatura_lembrete` ou `gs_fatura_lembrete_2`, aprovados na Meta em 14/12/2026; o último campo é o link da fatura, do
  minhaFatura), quem está fora da janela recebe o modelo no lugar do texto, sem o PDF. Sem `modelo`, nada sai fora dela.
- A mensagem leva a origem `minhafatura` e passa pela trava de horário (o evento é o toque em Enviar).
