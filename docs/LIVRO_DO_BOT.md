# Livro de aprendizado do bot

O que o dono ensinou ao bot do Gestão Solar, com o caso que ensinou. A lição vale acima do palpite do bot: o
diagnóstico (`bff/app/services/diagnostico.py`) a aplica e cita o número no aviso, e um teste reprova o código que a
esquecer.

Lição nova: as palavras do dono como ele disse, o caso, o que o bot faz agora, a regra e o teste. Número novo no fim;
lição que muda ganha a data da mudança, não um número novo.

## Lição 1 · Dois DJ BT não desligam juntos de manhã (24/11/2026)

> "Dois DJ BT diferentes desligados juntos logo de manhã. Isso é praticamente impossível. Se não ver trip, mas também
> não tiver comunicação, é bem provável que seja trip." (Renan)

**O caso.** Pereiras, 24/11 07:07: dois avisos "inversores não ligaram … sem trip no relé do skid: falta de tensão no
AC do inversor (disjuntor de BT aberto)", um do TR-01 e outro do TR-02. Os relés do TR-01 (UFV 01 e Geral) estavam sem
comunicação desde 23/11 14:42, então o "sem trip" era só não ver. E não foi trip nem DJ BT: o relé do TR-02 mediu a
média tensão normal a noite toda (8,1 kV, 60 Hz), e 8 dos 12 inversores ligaram entre 05:20 e 05:25. O INV16 ligou às
05:45 e caiu das 06:05 às 06:45; o INV11, o INV15 e o INV21 só ligaram entre 06:35 e 06:50. A matriz do meuWatt deu R6
("para avaliar") e R1/R3 (falha de leitura), nenhuma parada.

**O que o bot faz.**
- Relé do skid sem comunicação, com a comunicação não conferida, com o histórico de trips que não veio, ou skid sem
  relé no meuWatt: nunca diz "sem trip". Diz qual relé está mudo, desde quando, e que o trip não aparece.
- O skid inteiro parado e sem como ver trip: o provável é trip.
- Dois ou mais skids inteiros que começaram a parar juntos (até 15 min): uma causa comum, num aviso só. Com algum relé
  mudo, o provável é trip; com os relés lendo sem trip, a rede ou a proteção geral. Nunca o DJ BT de cada skid.
- Os outros inversores do mesmo skid gerando: havia tensão no skid, então não é trip nem DJ BT. É o inversor
  (isolação baixa de manhã, falha).
- DJ BT aberto só quando o skid inteiro parou e o relé dele está lendo, sem trip.

**Regra:** `diagnostico.py`, regra 2 (`_sem_trip`; a frota de cada skid vem do detector, `fleet_by_transformer`).
**Teste:** `bff/tests/test_diagnostico.py::test_livro_1_dois_dj_bt_nao_desligam_juntos`.

## Lição 2 · O trip de antes não é o estado de agora: hora do acontecimento, da leitura e a fonte (02/12/2026)

> "Olha a mensagem do bot falando de Skid 2 de Porto e aí olhe se desligou? Quase desloquei uma equipe." "Quero
> comprovação que o bot NUNCA irá enviar informações antigas como aconteceu hoje em Porto Ferreira. Então, sempre quero,
> além do horário da leitura e fonte, que fale o horário do acontecimento; se foi trip, igual hoje que foi falso em
> Porto, quero o horário do trip. Isso vai evitar falso positivo." (Renan)

**O caso.** Porto Ferreira, 02/12 11:23: "SKID-02: skid desarmado, inversores sem gerar", com a causa no 51-2 das 09:54
(a bandeira que nunca "limpou" na lista) e uma parada do detector às 11:17. Os inversores tinham religado às 09:55 (o
próprio aviso trazia "Helper agora: … Grid-On (running), partiu às 09:55") e o relé do Skid 2 media 816 kW (o total
veio nulo; 272 kW em cada fase). E o evento da rede das 09:17 saiu em dez mensagens, de 09:20 a 09:44, uma a cada
causa nova que os trips seguintes montavam (o de 01/12 19:12 ainda gerava aviso às 21:44).

**O que o bot faz.**
- Todo aviso diz a hora do ACONTECIMENTO ("🕒 Aconteceu: trip 51-2 às 09:54; parado desde 11:17"), a hora da LEITURA
  e a FONTE ("_Fonte: meuWatt, paradas do detector, relé lido às 11:20 · helper, ao vivo às 11:23_"). Toda resposta da
  conversa termina com a linha "Fonte", escrita pelo sistema; o valor pontual vai com a hora da leitura.
- De dia, o trip só é a causa da parada se aconteceu junto dela (até 15 min antes): o disjuntor abre e o inversor cai
  na hora. Os 12 h de antes valem só para o inversor que não ligou de manhã (lição 1, o 27 da madrugada).
- "Skid DESARMADO agora" só com a leitura FRESCA do relé do skid sem energia passando; a bandeira sozinha é dado velho.
- Aviso de "parado" que uma leitura de agora desmente não sai; o bot, perguntado, diz a contradição e não repete o "o
  que fazer". A leitura desmente só o que o aviso afirma: o skid inteiro sem energia (desarmado, skid inteiro parado)
  cai com o relé do skid acima de 50 kW, com qualquer inversor dele entregando (o inversor não entrega sem a rede) ou
  com o helper lendo um deles em Grid-On; "Inv 42 parado (os outros do skid geram)" só cai com o próprio Inv 42
  entregando (às 13:13 o relé do Skid 2 leu 0 kW com o céu fechado e os quatro inversores em 16 kW cada).
- Um aviso por evento: a parada que já foi avisada não volta a sair quando a causa muda de código; os skids que
  pararam juntos vão numa mensagem só. O que já voltou há mais de 30 min é histórico, não aviso.
- Cada evento de um skid é um só: a parada que começa depois de tudo do evento anterior ter voltado é outro evento (a
  queda da rede das 09:17, de volta às 09:33, e a falha de comunicação das 11:17 viravam "parado desde 09:17 até
  11:24"). Falha de comunicação sozinha não é parada.
- Na conversa, a medida do relé mais velha que 20 min sai nula, com a hora da última leitura.

**Regra:** `diagnostico.py` (`JANELA_TRIP_DIA`, `_kw`, `ultima_leitura`, `Achado.contradito`/`quando`/`fontes`),
`avisos.diagnosticos_por_usuario` (`VOLTA_RECENTE`, `um_por_evento`), `assistente.linha_da_fonte` e `assistente_geracao`
(`reles`, `lido_em`).
**Teste:** `bff/tests/test_nunca_dado_velho.py` (o dia 02/12 de Porto Ferreira, volta a volta) e
`bff/tests/test_fonte_do_bot.py`.

## Lição 3 · Mensagem do passado não sai: a trava de horário (02/12/2026)

> "Mandou mensagem novamente do passado, eu PEDI que isso NUNCA mais aconteça, instale trava de mensagens, toda
> mensagem da IA passará por um filtro de horário, o gestão pede: qual horário do evento, se for superior a 1 hr não
> será entregue. Quero que esse esquema seja modelo em um fluxograma de funcionamento do sistema." (Renan)

**O caso.** Porto Ferreira, 02/12 18:56 e 19:08: três "skid DESARMADO agora" (SKID-02, 03 e 05), com os trips 51-2
das 09:54, 09:29 e 09:32. No pôr do sol os relés foram a zero, e a regra 3 leu o zero da noite como disjuntor aberto;
o próprio aviso trazia "Helper agora: … Standby - no light". A lição 2 exigia a leitura fresca do relé sem energia, e
de noite ela é fresca e é zero.

**O que o sistema faz.**
- Toda mensagem que o sistema manda SOZINHO diz a hora do EVENTO que conta: o trip, o começo da parada, a última
  leitura do relé mudo, o comando do tracker, a hora em que a automação leu. Sem a hora, ou com o evento há mais de
  1 h, ela NÃO sai, e o log da API diz o que segurou e por quê ("trava de horário: … NÃO saiu (evento de 09:54, há
  542 min)"). Vale para o aviso de parada, o diagnóstico, o tracker, o sem comunicação, as automações (também o aviso
  que esperava a próxima mensagem da pessoa), o TermoVision, o aviso de segurança e os modelos da Meta.
- Duas camadas: quem monta o aviso pula o velho (conta em `barrados`), e os três envios (`push.enviar`,
  `whatsapp.enviar_template` e `whatsapp.enviar_conteudo` com uma origem de aviso) recusam de novo. O push e o modelo
  da Meta não aceitam chamada sem a hora; um teste varre o código e reprova o aviso que não a passa.
- A resposta a uma pergunta da pessoa não passa pela trava: ela pediu (o que aconteceu de manhã é uma resposta
  certa à tarde), e a resposta diz a hora do acontecimento e a fonte (lição 2).
- "Skid DESARMADO agora", de dia ou de noite (o dono, 03/12: "pode acontecer desligamento de madrugada sim. A energia
  não acaba à noite?"): o trip que não limpou, o relé lido agora sem energia passando e o skid que NÃO GEROU depois do
  trip (o histórico de 5 min do próprio relé, acima de 50 kW). O skid que gerou depois do trip foi religado: o trip
  passou, mesmo sem a linha de limpeza (os 51-2 de Porto Ferreira, de volta logo depois: SKID-02 com 518 kW às 09:55).
  A tensão do relé não prova nada: ele mede do lado da rede (Pirapozinho, 12–13/11: 7,8 kV a noite toda com os Skids 1
  e 2 desarmados desde 22:48 e 23:05, gerando só depois do rearme das 07:34). Sem o histórico, vale só o trip de até
  1 h, que é a notícia por si.
- Ao nascer do sol, a usina muda desde a véspera ainda avisa: o evento do "sem comunicação" é a 1ª volta do dia que a
  viu com sol, não o último dado da noite.

**O fluxo de toda mensagem do sistema:**

```mermaid
flowchart TD
    A["Algo aconteceu numa usina<br/>meuWatt · meuPlano · meuGuarda · helper · automação"] --> B{"A pessoa pediu?"}
    B -- "sim: ela perguntou" --> R["Resposta da conversa<br/>com a fonte, a hora da leitura e a hora do acontecimento (lição 2)"]
    B -- "não: o sistema fala primeiro" --> C["O aviso diz a hora do EVENTO<br/>trip · começo da parada · última leitura · comando"]
    C --> D{"Tem a hora do evento?"}
    D -- não --> X1["NÃO SAI · sem a hora do evento"]
    D -- sim --> E{"O evento foi há mais de 1 h?"}
    E -- sim --> X2["NÃO SAI · evento de HH:MM, há N min"]
    E -- não --> F{"Uma leitura de agora desmente?<br/>o skid gerando, o inversor entregando"}
    F -- sim --> X3["NÃO SAI · desmentido (lição 2)"]
    F -- não --> G{"Esse evento já foi avisado?"}
    G -- sim --> X4["NÃO SAI · um aviso por evento"]
    G -- não --> H["A mensagem: 🕒 Aconteceu · o que fazer · Fonte e hora da leitura"]
    H --> I{"2ª trava, no envio<br/>push · modelo da Meta · WhatsApp"}
    I -- "mais de 1 h ou sem hora" --> X5["NÃO SAI"]
    I -- "até 1 h" --> J["ENTREGUE"]
```

**Regra:** `services/trava_de_horario.py` (`LIMITE`, `PROATIVAS`), o `evento_em` de cada aviso
(`Achado.evento_em`, `AvisoDeParada`, `AvisoDeTracker`, `AvisoSemComunicacao`, `motor.Evento`), os três envios e a
regra 3 do `diagnostico.py` (`_gerou_depois`).
**Teste:** `bff/tests/test_trava_de_horario.py` (o pôr do sol de 02/12, o desligamento de madrugada e as duas
camadas; tirar a trava de qualquer ponto reprova um teste).

## Lição 4 · Parada confirmada não se cala pelo relé sozinho, e o que segue parado é notícia de agora (10/12/2026)

> "Como é possível o cliente ter recebido notificação de usina parada de Ibitinga pelo PV Operation e nós não?"
> "Ache a causa raiz e torne impossível esse bloqueio, foi falha grande." (Renan)

**O caso.** Ibitinga, 09/12 14:20: os 4 inversores do TR-01 em "Shutdown - abnormal", 0 W, e o medidor da fronteira
(SSU) em zero a partir das 14h; a usina ficou parada até o dia seguinte. A matriz do meuWatt deu **R0** ("o próprio
inversor registrou a falha"), com o relé "N/A". O RL-01, porém, "mediu" de 330 a 390 kW (15 A a 13,8 kV) até 16:05. O
GS leu esse número como "o skid gera agora" e calou o aviso (a trava da lição 2); quando o relé parou de medir, a
parada tinha mais de 1 h e a trava de horário (lição 3) a barrou para sempre. Saiu só o push do aplicativo (14:51).
O cliente soube pela plataforma do inversor.

**O que o sistema faz.**
- A matriz do meuWatt já pesa o relé (R1: o relé com corrente = falha de comunicação, não parada). Parada que ela
  CONFIRMOU, com o relé que ela leu como "N/A", "sem corrente" ou "coerente", não é desmentida pelo relé sozinho:
  só o INVERSOR entregando energia (ou o helper lendo Grid-On) desmente. Sem o que a matriz concluiu do relé, a trava de
  02/12 segue igual.
- A parada ainda aberta, confirmada pela matriz e com o detector analisado nos últimos 20 min, segue parada AGORA: a
  hora do evento da trava é a dessa conferência, e a mensagem diz desde quando está parada e "detector conferido às
  HH:MM". A que já voltou conta do começo, como antes. Um aviso por evento continua valendo.

**Regra:** `diagnostico._desmentido` (`rele_vale`), `diagnostico._da_matriz`, `Achado.confirmado_em`/`evento_em`, e o
`detector_ate` de `paradas.ler_do_detector`.
**Teste:** `bff/tests/test_nunca_dado_velho.py` (`test_licao_4_*`).

## Lição 5 · Relé da MT em 0 V é falta de MT, não o disjuntor de BT (15/12/2026)

> "Olha que bot burro sobre Ibitinga, ele fala tensão 0 V na MT e me manda os na BT." (Renan)

**O caso.** Ibitinga, 15/12 16:35: o TR-01 inteiro parou, e o RL-01 comunicava e lia 0 V nas três fases (de manhã,
~8.200 V). Sem trip no histórico, o diagnóstico caiu na causa "falta de tensão no AC do inversor (disjuntor de BT
aberto)", e o bot ofereceu uma OS para o disjuntor de BT. O relé de proteção mede do lado da rede (MT): sem tensão ali,
falta MT antes do skid, e o disjuntor de BT nem entra na conta.

**O que o sistema faz.** Com o relé de proteção do skid comunicando e as três fases frescas abaixo de 100 V, a parada
sem trip é "falta tensão na MT, antes do skid" (concessionária, disjuntor geral ou seccionadora de MT, fusível de MT),
com o que fazer do item `SEM_TENSAO_MT` da matriz. Relé mudo não prova nada (segue a lição 1). A ferramenta `reles` diz
à IA que o relé mede a MT.

**Regra:** `diagnostico._sem_tensao`, `diagnostico._sem_trip` (`sem_mt`), `matriz.MATRIZ["SEM_TENSAO_MT"]`.
**Teste:** `bff/tests/test_diagnostico.py` (`test_livro_1_dois_dj_bt_nao_desligam_juntos`, o caso `f`).
