"""Cliente da mw-api (meuWatt).

Duas formas de falar com ela, e a diferença importa:

- `autenticar()` usa a credencial do PRÓPRIO usuário, uma única vez, no login. Serve para
  provar quem ele é e para descobrir a que usinas ele tem direito enquanto ainda temos o
  token dele em mãos.
- Todo o resto usa a CREDENCIAL DE SERVIÇO. O JWT do usuário expira em 24 h e guardar a
  senha dele para renovar seria inaceitável — então o BFF entra com conta própria e filtra
  pelo escopo que capturou no login.

A mw-api não tem versionamento de path: os routers são montados na raiz (`/plants`,
`/auth`, `/reports`). Uma mudança de shape lá quebra aqui em silêncio — por isso os
métodos devolvem `dict` cru e a tradução para o formato do app fica nos serviços, num
lugar só.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Any
from urllib.parse import quote, unquote

import httpx
from pydantic import BaseModel

from app.clients.http import sessao
from app.core.config import get_settings


class MeuWattError(RuntimeError):
    pass


class MeuWattClient:
    """A credencial de serviço vem de fora (do que o gestor gravou no painel), não do
    ambiente — é o que permite configurar e testar a ponte sem redeploy."""

    def __init__(
        self,
        base_url: str | None = None,
        usuario: str | None = None,
        senha: str | None = None,
        token: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        s = get_settings()
        self.base_url = (base_url or s.meuwatt_api_url).rstrip("/")
        self._usuario = usuario
        self._senha = senha
        # Token pessoal (`mw_pat_…`) que alguém gerou no meuWatt e colou no painel. Quando
        # existe, dispensa o login: não há senha guardada nem sessão a renovar, e o acesso
        # é revogável do outro lado sem passar por aqui.
        self._token_fixo = token
        self._timeout = timeout
        self._service_token: str | None = None

    # ------------------------------------------------------------------ auth

    async def quem_sou_eu(self, token: str | None = None) -> dict[str, Any]:
        """De quem é a credencial em uso. É o que faz a tela de Conexões dizer "token de
        Fulano" em vez de só "conectado" — sem isso, ninguém percebe que colou o token da
        pessoa errada, e o escopo de usinas vem calado junto."""
        return await self._get("/auth/me", token=token)

    async def identidade(self, token: str | None = None) -> dict[str, Any]:
        """Quem é o dono do token, em campos que o Gestão Solar entende: `id`, `nome`,
        `email`.

        Existe para o vínculo por token não precisar conhecer o formato de cada produto.
        Aqui sai barato — `/auth/me` já responde as três coisas —, mas o gêmeo do meuPlano
        precisa de duas chamadas para montar o mesmo, e quem chama não deve ter de saber
        disso.
        """
        perfil = await self.quem_sou_eu(token=token)
        return {
            "id": str(perfil.get("id") or ""),
            "nome": perfil.get("name") or None,
            "email": perfil.get("email") or None,
        }

    async def autenticar(self, email: str, senha: str) -> dict[str, Any] | None:
        """Valida a credencial do usuário. Devolve o payload do login ou None se recusada.

        Só 401 vira None (credencial errada). Qualquer outro erro sobe — um 500 do
        upstream não pode ser confundido com "senha inválida", senão o usuário vê
        "credencial incorreta" quando o problema é o servidor.
        """
        c = sessao(self.base_url, self._timeout)
        r = await c.post(f"{self.base_url}/auth/login", json={"email": email, "password": senha})
        if r.status_code == 401:
            return None
        r.raise_for_status()
        return r.json()

    async def _token_servico(self) -> str:
        if self._token_fixo:
            return self._token_fixo
        if self._service_token:
            return self._service_token
        if not self._usuario or not self._senha:
            raise MeuWattError(
                "A ponte com o meuWatt não tem credencial de serviço. "
                "Configure em Painel → Conexões."
            )
        dados = await self.autenticar(self._usuario, self._senha)
        if not dados:
            raise MeuWattError("credencial de serviço do meuWatt recusada")
        self._service_token = dados["access_token"]
        return self._service_token

    async def _get(
        self, path: str, token: str | None = None, timeout: float | None = None, **params: Any
    ) -> Any:
        """`timeout` sobrepõe o teto do cliente, e existe para quem TEM plano B: esperar
        trinta segundos por uma fonte que tem substituta é o que faz a tela demorar."""
        jwt = token or await self._token_servico()
        c = sessao(self.base_url, self._timeout)
        r = await c.get(
            f"{self.base_url}{path}",
            headers={"Authorization": f"Bearer {jwt}"},
            params={k: v for k, v in params.items() if v is not None},
            timeout=timeout or self._timeout,
        )
        # 401 com token de serviço = token expirou; limpa e deixa a próxima chamada renovar.
        if r.status_code == 401 and token is None:
            self._service_token = None
        r.raise_for_status()
        return r.json()

    # --------------------------------------------------------------- leitura

    async def usinas(self, token: str | None = None) -> list[dict[str, Any]]:
        """Com `token` do usuário, devolve o escopo DELE — é assim que o login descobre a
        que usinas ele tem direito."""
        return await self._get("/plants", token=token)

    async def usina(self, slug: str) -> dict[str, Any]:
        return await self._get(f"/plants/{slug}")

    async def empresas_om(self) -> list[dict[str, Any]]:
        """As empresas de O&M cadastradas lá (`enterprises`).

        É o cadastro mais maduro dos três sistemas: a usina (`plants.enterprise_id`) e o
        funcionário (`enterprise_employees`) já pendem dela. O Gestão Solar não a duplica
        — ele a REFERENCIA, do mesmo jeito que `gs_plant_links` referencia a usina.

        Só administrador enxerga a lista inteira; um token de escopo menor recebe o que
        aquela conta alcança, e a tela mostra o que vier.
        """
        return await self._get("/enterprises")

    async def usuarios(self, apenas_ativos: bool = True) -> list[dict[str, Any]]:
        """Todos os usuários. Não há busca por e-mail nesta API — quem precisa filtrar,
        filtra do lado de cá."""
        return await self._get("/admin/users", only_active=apenas_ativos)

    # ------------------------------------------- cadastro de pessoa pelo bot (escrita)
    # Sempre com o token de QUEM PEDE (o meuWatt aplica o papel dele: admin da plataforma ou
    # admin O&M da empresa) ou com a sessão da pessoa cadastrada, só para emitir o token dela.

    async def _enviar(self, metodo: str, path: str, token: str | None = None, **kwargs: Any) -> Any:
        jwt = token or await self._token_servico()
        c = sessao(self.base_url, self._timeout)
        r = await c.request(metodo, f"{self.base_url}{path}", headers={"Authorization": f"Bearer {jwt}"},
                            timeout=self._timeout, **kwargs)
        r.raise_for_status()
        return r.json() if r.content else None

    # ------------------------------------------- o MAPA ÚNICO (a camada do monitoramento), 18/11/2026
    # Sempre com o token de QUEM edita: o papel de operação na usina, lá, decide (`require_plant_operation`).

    async def mapa(self, slug: str) -> dict[str, Any]:
        """O mapa da usina como o meuWatt o guarda (o voo e os objetos, cru)."""
        return await self._get(f"/plants/{slug}/mapa", timeout=20)

    async def mapa_estado(self, slug: str) -> dict[str, Any]:
        """O estado de cada objeto (alarme, string com problema, sem dado) — a cor no mapa único."""
        return await self._get(f"/plants/{slug}/mapa/estado", timeout=15)

    async def strings_por_vaga(self, slug: str) -> dict[str, Any]:
        """As vagas de inversor da usina e as strings de cada uma (a tela Leituras): a quem um objeto do mapa se liga.
        `can_mark` diz se a pessoa marca «já sei» nelas (o papel de operação na usina)."""
        return await self._get(f"/plants/{slug}/readings/strings", timeout=20)

    async def mapa_criar(self, slug: str, objeto: dict[str, Any]) -> Any:
        return await self._enviar("POST", f"/plants/{slug}/mapa/objetos", json={"objetos": [objeto]})

    async def mapa_alterar(self, slug: str, objeto_id: int, campos: dict[str, Any]) -> Any:
        return await self._enviar("PATCH", f"/plants/{slug}/mapa/objetos/{int(objeto_id)}", json=campos)

    async def mapa_apagar(self, slug: str, objeto_id: int, antes: dict[str, Any] | None = None) -> Any:
        """Com `antes` (a geometria que a tela viu), o meuWatt confere numa transação: outra pessoa mexeu depois = 409."""
        return await self._enviar("DELETE", f"/plants/{slug}/mapa/objetos/{int(objeto_id)}",
                                  **({"json": {"antes": antes}} if antes is not None else {}))

    async def mapa_equipamentos(self, slug: str) -> dict[str, Any]:
        """Tudo o que EXISTE na usina para pôr no mapa, numa leitura: `transformadores` [{id, nome, kva}], `vagas`
        [{slot_id, rotulo, posicao, transformer_id, inversor {sn, modelo}, strings [n…]}] e `reles` [{relay_id, nome,
        transformer_id}]."""
        return await self._get(f"/plants/{slug}/mapa/equipamentos", timeout=20)

    async def mapa_cabos(self, slug: str) -> dict[str, Any]:
        """O comprimento dos cabos de cada string (`strings` [{slot_id, string_number, mais_m, menos_m, total_m,
        secao_mm2, gerado_em, origem}])."""
        return await self._get(f"/plants/{slug}/mapa/cabos")

    async def mapa_gravar_cabos(self, slug: str, corpo: dict[str, Any]) -> Any:
        """Tudo ou nada: string fora do cadastro = 422. Volta {gravadas, novas, trocadas}."""
        return await self._enviar("PUT", f"/plants/{slug}/mapa/cabos", json=corpo)

    async def mcp(self, mensagem: dict[str, Any]) -> dict[str, Any]:
        """Uma mensagem JSON-RPC ao conector do Claude daqui (`POST /mcp`), com o token PESSOAL da pessoa: o conector
        único do Gestão Solar (`api/v1/mcp.py`) repassa por aqui o que o Claude dela pede. O gêmeo leva até 150 s."""
        jwt = await self._token_servico()
        r = await sessao(self.base_url, self._timeout).post(
            f"{self.base_url}/mcp", json=mensagem, headers={"Authorization": f"Bearer {jwt}"}, timeout=160
        )
        r.raise_for_status()
        return r.json()

    async def funcionarios(self, empresa_id: int) -> list[dict[str, Any]]:
        return await self._get(f"/enterprises/{int(empresa_id)}/employees")

    async def provisionar(self, subject: str, email: str | None, nome: str, vincular_existente: bool) -> dict[str, Any]:
        """Liga a conta `subject` do Gestão Solar a uma conta daqui: cria INERTE (entra só pelo GS) ou, com
        `vincular_existente`, a que já tem este e-mail. Exige admin da plataforma ou admin O&M."""
        return await self._enviar("POST", "/auth/external/provision", json={
            "subject": subject, "email": email, "name": nome, "vincular_existente": vincular_existente})

    async def por_na_empresa(self, empresa_id: int, user_id: int, papel: str) -> dict[str, Any]:
        return await self._enviar("POST", f"/enterprises/{int(empresa_id)}/employees",
                                  json={"user_id": int(user_id), "role": papel})

    async def conceder_usinas(self, empresa_id: int, funcionario_id: int, plant_ids: list[int]) -> dict[str, Any]:
        """Substitui as usinas do funcionário nesta O&M (técnico, operador e dono só veem por concessão)."""
        return await self._enviar("PUT", f"/enterprises/{int(empresa_id)}/employees/{int(funcionario_id)}/plants",
                                  json={"plant_ids": plant_ids})

    async def entrar_pelo_gs(self, assercao: str) -> str:
        """A sessão da pessoa, pela asserção do Gestão Solar (a conta precisa estar provisionada)."""
        c = sessao(self.base_url, self._timeout)
        r = await c.post(f"{self.base_url}/auth/gestao-solar", json={"assertion": assercao})
        r.raise_for_status()
        if not (sessao_da_pessoa := r.json().get("access_token")):
            raise MeuWattError("a conta tem o autenticador ligado: o token tem de ser gerado no próprio meuWatt")
        return sessao_da_pessoa

    async def emitir_token(self, sessao_da_pessoa: str, nome: str) -> dict[str, Any]:
        return await self._enviar("POST", "/auth/tokens", token=sessao_da_pessoa, json={"name": nome})

    async def revogar_token(self, sessao_da_pessoa: str, token_id: int) -> None:
        await self._enviar("DELETE", f"/auth/tokens/{int(token_id)}", token=sessao_da_pessoa)

    async def sair(self, sessao_da_pessoa: str) -> None:
        await self._enviar("POST", "/auth/logout", token=sessao_da_pessoa)

    async def plantas_do_usuario(self, user_id: str | int) -> list[str]:
        """Os slugs das plantas que aquele usuário enxerga.

        Reconstituído a partir de `user_plants`, que é a concessão direta. Não cobre quem
        vê plantas por ser funcionário de uma empresa de O&M — a API não expõe esse
        agregado, e para o dono de usina (nosso caso) a concessão direta é o que vale.
        """
        associacoes = await self._get("/admin/user-plants")
        plant_ids = {
            a.get("plant_id") for a in associacoes if str(a.get("user_id")) == str(user_id)
        }
        if not plant_ids:
            return []

        # A associação traz plant_id; o resto do sistema trabalha com slug.
        return [p["slug"] for p in await self.usinas() if p.get("id") in plant_ids]

    async def monitoramento_atual(self, slug: str) -> dict[str, Any]:
        return await self._get(f"/plants/{slug}/monitoring/current")

    async def geracao_diaria(self, slug: str, dia: date) -> dict[str, Any]:
        return await self._get(f"/plants/{slug}/generation/daily", date=dia.isoformat())

    async def geracao_periodo(self, slug: str, inicio: date, fim: date) -> dict[str, Any]:
        """O upstream limita o intervalo a 366 dias — a tela Anual encosta nesse teto."""
        return await self._get(
            f"/plants/{slug}/generation/range", start=inicio.isoformat(), end=fim.isoformat()
        )

    async def pvsyst(self, slug: str, inicio: date, fim: date) -> dict[str, Any]:
        """A meta de projeto DIÁRIA (`pvsyst_previewed_energy`): `rows[].{date, e_grid}`.

        É o "esperado" contra o qual o portal compara a energia medida. Nunca é estimado
        deste lado: se a tabela não tem linha para o período, a resposta vem vazia e o
        portal diz "sem meta cadastrada" — não inventa um número.
        """
        return await self._get(
            f"/plants/{slug}/pvsyst", start=inicio.isoformat(), end=fim.isoformat()
        )

    async def pvsyst_manual(self, slug: str, ano: int) -> dict[str, Any]:
        """A meta de projeto MENSAL digitada na aba Projeto do meuWatt
        (`pvsyst_manual_monthly`): `rows[].{month, e_grid}` só dos meses salvos.

        É a fonte que o próprio mw-fe usa no relatório (`ReportView` → `getManualYear`),
        e a segunda opção deste lado quando a tabela diária não cobre o período — muitas
        usinas têm só a simulação anual em PDF, transcrita mês a mês.
        """
        return await self._get(f"/plants/{slug}/pvsyst/manual/{int(ano)}")

    async def intraday(self, slug: str, dia: date | None = None) -> dict[str, Any]:
        """Curva do dia em buckets de 5 min: `points[].{time, inverters[]}`.

        Cada ponto traz a lista de inversores QUE MEDIRAM naquele bucket — quem não
        mediu simplesmente não aparece, e é assim que a lacuna chega até a tela em vez
        de virar zero.
        """
        params = {"date": dia.isoformat()} if dia else {}
        return await self._get(f"/plants/{slug}/charts/intraday", **params)

    async def intraday_strings(self, slug: str, dia: date | None = None) -> dict[str, Any]:
        """Corrente por string (PV1..PV32) e MPPT, em buckets de 5 min.

        Mesma estrutura da curva de potência — `points[].inverters[]` —, mas cada
        inversor traz `strings` e `mppts` em vez de potência.
        """
        params = {"date": dia.isoformat()} if dia else {}
        return await self._get(f"/plants/{slug}/charts/intraday/strings", **params)

    async def intraday_rele(self, slug: str, dia: date | None = None) -> dict[str, Any]:
        """Tensão, corrente e potência por fase de cada relé de proteção, em 5 min."""
        params = {"date": dia.isoformat()} if dia else {}
        return await self._get(f"/plants/{slug}/charts/intraday/relay", **params)

    async def intraday_temperatura(self, slug: str, dia: date | None = None) -> dict[str, Any]:
        """Temperatura de cada sensor (S1/S2/S3 + ambiente), em buckets de 5 min."""
        params = {"date": dia.isoformat()} if dia else {}
        return await self._get(f"/plants/{slug}/charts/intraday/temperature", **params)

    async def eventos_de_trip(
        self, slug: str, relay_id: int, limite: int = 50
    ) -> dict[str, Any]:
        """Histórico de flags de um relé de proteção, mais recente primeiro.

        `relay_id` é o id NUMÉRICO do relé no meuWatt — o `monitoring/current` publica
        `relay-{id}`, e o prefixo precisa sair antes de chegar aqui.
        """
        return await self._get(f"/plants/{slug}/relays/{relay_id}/trip-events", limit=limite)

    async def leituras(self, slug: str) -> dict[str, Any]:
        """A tela Leituras do meuWatt (`readings/`, migration 197): cada relé de proteção com cada leitura, o `status`
        (ok, no_comm, zeroed, missing, blank, not_read, unknown: a REGRA é de lá) e a `mark` (o X "já sei", que cala o aviso
        daquela leitura, e a observação; nota e autor só para quem opera a usina lá)."""
        return await self._get(f"/plants/{slug}/readings")

    async def manobras(self, slug: str, inicio: str | None = None, fim: str | None = None) -> dict[str, Any]:
        """O histórico de manobras da usina (mw-api `helper_audit/manobras.py`): o que o helper comandou (pela tela,
        pelo bot ou pela automação), com quem, quando, o resultado e o motivo. Manobra em campo, fora do helper, não
        está lá: o trip e a limpeza dela são o histórico de trips dos relés."""
        return await self._get(f"/plants/{slug}/manobras",
                               **{k: v for k, v in (("inicio", inicio), ("fim", fim)) if v})

    async def religamentos(self, slug: str, inicio: str | None = None) -> list[dict[str, Any]]:
        """Os desarmes da usina e a volta de cada um (mw-api `GET /plants/{slug}/religamentos`, mais novo primeiro).
        404 = a rota ainda não está no ar: lista vazia, e nenhum "religado" sai (sem prova não se diz que voltou)."""
        import httpx

        try:
            r = await self._get(f"/plants/{slug}/religamentos", inicio=inicio)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return []
            raise
        return r if isinstance(r, list) else (r.get("itens") or r.get("religamentos") or [])

    async def marcar_leitura(self, slug: str, relay_id: int, leitura: str, ja_sei: bool, nota: str | None,
                             vence: str | None = None, equipamento: str = "relay") -> None:
        """O X e a observação de UMA leitura (com o token DA PESSOA: só o papel de operação na usina grava). O PUT
        troca a marcação inteira: quem chama manda a nota e o prazo que ficam. Sem X e sem observação, ela some.
        `equipamento` "inverter": a string de um inversor, com o id da VAGA e a leitura "string_<n>"."""
        await self._enviar("PUT", f"/plants/{slug}/readings/marks", json={
            "equipment": equipamento, "equipment_id": int(relay_id), "reading": leitura, "ignored": ja_sei,
            "note": nota, "expires_at": vence})

    async def perda_strings(self, slug: str) -> dict[str, Any]:
        """A perda das strings paradas do mês e as paradas de string em curso (`open_stops`, cada uma com `stop_id`,
        `since`, `inverter`, `tag` e `loss_kwh` desde o início; mw-api 26/12/2026)."""
        return await self._get(f"/plants/{slug}/strings/losses")

    async def trackers_travamentos(self, slug: str, inicio: str, fim: str) -> dict[str, Any]:
        """Os travamentos dos trackers nos dias [inicio, fim] (BRT), mais os abertos: `{travados, pendentes,
        incidents[]}`, cada um com `situacao` (travado | automatico | helper_manual | pendente | classificado |
        rocagem)."""
        return await self._get(f"/plants/{slug}/trackers/incidents", start=inicio, end=fim)

    async def trackers_comandos(self, slug: str, inicio: str, fim: str) -> dict[str, Any]:
        """Os comandos que o helper mandou aos trackers (`events[]`; `acao` "nao_voltou" = o reset não destravou)."""
        return await self._get(f"/plants/{slug}/trackers/events", start=inicio, end=fim)

    async def alertas(
        self, slug: str, status: str = "active", limit: int = 500, offset: int = 0
    ) -> dict[str, Any]:
        """Uma PÁGINA de alertas: `AlertListResponse{plant, total, alerts[]}`.

        O upstream pagina (`limit` ≤ 500, `offset`) e, sem dizer nada, corta em 100 quando
        ninguém pede — foi assim que o histórico de uma usina com 130 paradas chegava com
        30 a menos. Quem quer tudo usa `alertas_todos`.
        """
        return await self._get(
            f"/plants/{slug}/alerts", status=status, limit=limit, offset=offset
        )

    async def alertas_todos(
        self, slug: str, status: str = "all", limit: int = 500
    ) -> list[dict[str, Any]]:
        """Todos os alertas da usina, página a página, até a última vir incompleta.

        É de onde saem as paradas CLASSIFICADAS do fechamento do mês
        (`paradas_classificadas`), sem filtro de período — o corte por data fica com quem
        chama. As paradas da tela de Paradas vêm do detector novo (`paradas_detector`).
        O teto de páginas é proteção contra um upstream que devolvesse sempre uma página
        cheia; 20 páginas são dez mil eventos, mais do que qualquer usina acumulou.
        """
        todos: list[dict[str, Any]] = []
        offset = 0
        for _ in range(20):
            pagina = await self.alertas(slug, status=status, limit=limit, offset=offset)
            itens = pagina.get("alerts") if isinstance(pagina, dict) else pagina
            if not isinstance(itens, list):
                break
            todos.extend(i for i in itens if isinstance(i, dict))
            if len(itens) < limit:
                break
            offset += limit
        return todos

    async def micro_usinas(
        self, ao_vivo: bool = False, timeout: float | None = None
    ) -> list[dict[str, Any]]:
        """As micro usinas do MICRO — usinas que vêm dos portais dos fabricantes (Solis,
        Canadian) e que o monitoramento do meuWatt não conhece. Só o cadastro
        (`live=false`: o meuWatt não vai aos portais), para o gestor casar no vínculo.

        Credencial de SERVIÇO, e não do cliente: o MICRO não é escopado por usina no meuWatt
        — só administrador o lê —, então nenhum token de cliente o enxerga. É o mesmo caso
        do catálogo de usinas da conciliação (ver `services/vinculos.py`).
        """
        # `live=true` faz o meuWatt ir aos portais dos fabricantes e voltar com status,
        # potência e energia de hoje — é o que a tela do dono precisa. Caro, então só quem
        # vai MOSTRAR o número pede; quem só quer o cadastro (casar, listar) pede sem.
        # `timeout` existe porque o `live=true` é o elo mais LENTO e mais instável de
        # todas as leituras deste sistema: medido em 04/10/2026, três rodadas seguidas
        # levaram 6,9 s, 12,0 s e 21,8 s, contra 1,7–2,1 s das seis usinas do meuWatt
        # lidas em paralelo. Quem mostra a tela passa um teto e segue sem o número — que
        # pela REGRA 0 aparece como "—", nunca como zero.
        dados = await self._get(
            "/micro/plants", timeout=timeout, live="true" if ao_vivo else "false"
        )
        plantas = dados.get("plants") if isinstance(dados, dict) else None
        return [p for p in plantas or [] if isinstance(p, dict)]

    async def micro_alertas(self) -> list[dict[str, Any]]:
        """Alertas ATIVOS de micro usina parada (`/micro/alerts?active=true`).

        Cada um é um episódio da estação de um portal: `key` é estável por episódio (a mesma
        parada nunca muda de chave; uma parada nova depois de resolvida tem outra) e
        `plant_id` é o id da micro usina — o que casa com `PlantLink.mw_micro_plant_id`.
        Credencial de serviço pelo mesmo motivo de `micro_usinas`.
        """
        dados = await self._get("/micro/alerts", active="true")
        return [a for a in dados if isinstance(a, dict)] if isinstance(dados, list) else []

    async def slots(self, slug: str) -> list[dict[str, Any]]:
        """Inversor é endereçado por SLOT (posição física permanente), não por serial — o
        serial muda quando o equipamento é trocado, o slot não."""
        return await self._get(f"/plants/{slug}/slots")

    async def slot(self, slug: str, slot_id: int) -> dict[str, Any]:
        return await self._get(f"/plants/{slug}/slots/{slot_id}")

    async def ssu_totais_mensais(self, slug: str, ano: int) -> dict[int, float]:
        """A FRONTEIRA do ano, mês a mês, em MWh: `{mês (1-12): MWh}`.

        É outra MEDIÇÃO, não outra conta. Os inversores medem o que geraram; o medidor
        SSU mede o que atravessou o ponto de entrega. A diferença entre os dois é a
        perda até a fronteira, e é este número — não o dos inversores — que se concilia
        com a conta da distribuidora.

        Mês sem leitura fica **fora do mapa**, nunca zero, e usina sem medidor devolve
        `{}`: o portal diz "sem medição na fronteira" em vez de publicar uma queda que
        nunca houve. O atalho antigo — medido × 0,987 — foi removido do próprio meuWatt
        por ser um número inventado vestido de medição; não volta por aqui.
        """
        corpo = await self._get(f"/plants/{slug}/ssu-readers/monthly-totals", year=int(ano))
        bruto = corpo.get("by_month") if isinstance(corpo, dict) else None
        if not isinstance(bruto, dict):
            return {}

        totais: dict[int, float] = {}
        for mes, mwh in bruto.items():
            # As chaves chegam como texto (é JSON) e o mês é índice, não rótulo: quem
            # consome compara com `data.month`, que é int.
            try:
                totais[int(mes)] = float(mwh)
            except (TypeError, ValueError):
                continue
        return totais

    async def balanco_energia(self, slug: str, inicio: date, fim: date, fabricante: bool = True) -> dict[str, Any]:
        """O balanço de energia por skid do meuWatt (inversores × medidor da fronteira × conta, as perdas e o parecer):
        a mesma conta da aba "Balanço" do Excel e do conector do Claude. Com `fabricante`, confere os inversores com a
        plataforma do fabricante (alguns segundos)."""
        return await self._get(f"/plants/{slug}/energy-balance", inicio=inicio.isoformat(), fim=fim.isoformat(),
                               fabricante=str(fabricante).lower(), timeout=150)

    #: O que pode sair de uma fatura. A listagem do upstream traz também `titular`,
    #: `installation_number` e `tariff` — dado contratual do cliente, que o portal não
    #: usa e não tem por que atravessar a ponte. Os irmãos `/{id}/pdf` e
    #: `/{id}/password` (a senha do PDF é CPF/CNPJ parcial do titular) não têm método
    #: aqui de propósito: o que não existe no cliente não vaza por descuido de rota nova.
    CAMPOS_DA_FATURA = ("transformer_id", "year", "month", "billed_mwh")

    async def faturas_concessionaria(
        self, slug: str, ano: int | None = None
    ) -> list[dict[str, Any]]:
        """O MWh faturado pela distribuidora, por UC e por mês.

        UC no meuWatt é o TRANSFORMADOR — cada fatura pertence a um transformer.id.
        Sem `ano` o upstream devolve o histórico inteiro; a conciliação do painel é
        sempre de um ano, então quem chama passa o ano em vez de arrastar anos de
        fatura para recortar um deles.

        A resposta vem em envelope (`{"bills": [...]}`) e sai daqui como lista, já
        recortada aos campos de `CAMPOS_DA_FATURA`. Recortar no cliente é a exceção
        declarada à regra do módulo (traduzir é dos serviços): a PII não pode depender
        de cada chamador lembrar de descartá-la.
        """
        corpo = await self._get(
            f"/plants/{slug}/utility-bills", year=int(ano) if ano is not None else None
        )
        brutas = corpo.get("bills") if isinstance(corpo, dict) else corpo
        if not isinstance(brutas, list):
            return []
        return [
            {campo: f.get(campo) for campo in self.CAMPOS_DA_FATURA}
            for f in brutas
            if isinstance(f, dict)
        ]

    # ------------------------------ a conta de energia pelo bot (`assistente_conta`), com o token DA PESSOA

    async def contas_de_energia(self, slug: str, ano: int | None = None) -> list[dict[str, Any]]:
        """As contas da usina para o bot conferir e gravar a conta de energia: os números, a UC, a tarifa, o titular
        (só para regravá-lo como está: o salvar de lá é um upsert que troca tudo) e se há PDF."""
        corpo = await self._get(f"/plants/{slug}/utility-bills", year=int(ano) if ano is not None else None)
        brutas = corpo.get("bills") if isinstance(corpo, dict) else corpo
        campos = ("id", "transformer_id", "year", "month", "billed_mwh", "installation_number", "tariff", "titular",
                  "pdf_file_id", "no_bill")
        return [{c: f.get(c) for c in campos} for f in brutas or [] if isinstance(f, dict)]

    async def salvar_conta(self, slug: str, corpo: dict[str, Any]) -> dict[str, Any]:
        """O upsert da conta (UC × mês) com o PDF em base64, que entra como nova versão (o mesmo arquivo não duplica).
        Troca TODOS os campos pelo que vier (a senha do PDF, só se vier): quem chama manda os de agora. Lá só o
        administrador da usina grava valores."""
        return await self._enviar("POST", f"/plants/{slug}/utility-bills", json=corpo)

    #: O que pode sair de uma parada CLASSIFICADA. A `AlertDetail` do upstream é o
    #: registro de trabalho da equipe: ela carrega o número de série do inversor, o
    #: `inverter_id`, o número da ordem de serviço, as notas do operador
    #: (`observacoes`, `acknowledgement_note`, `suppression_note`), quem classificou e
    #: quem editou a perda. Nada disso é do dono da usina — e o recorte fica AQUI, e não
    #: em quem chama, pelo mesmo motivo de `CAMPOS_DA_FATURA`: a PII não pode depender
    #: de cada chamador lembrar de descartá-la.
    #:
    #: `motivo`/`origem`/`causa` são a classificação que dá LASTRO à disponibilidade
    #: contratual — sem elas o portal publica um número de teor contratual sem nenhuma
    #: justificativa ao lado. `is_external_cause` é o que separa "foi a manutenção" de
    #: "estava fora do alcance dela". `daily_losses` são as fatias por dia BRT do motor
    #: (Σ = a perda da parada), e é o que permite recortar ao mês uma parada que
    #: atravessa a virada sem estimar nada.
    CAMPOS_DA_PARADA = (
        "id",
        "kind",
        "started_at",
        "resolved_at",
        "is_active",
        "duration_minutes",
        "estimated_loss_kwh",
        "daily_losses",
        "motivo",
        "origem",
        "causa",
        "is_external_cause",
        "manual_group_id",
        "transformer_name",
    )

    async def paradas_classificadas(self, slug: str) -> list[dict[str, Any]]:
        """As paradas da usina com a CLASSIFICAÇÃO do operador, recortadas.

        Vem de `alerts?status=all` (paginado por `alertas_todos`) e não do detector novo
        (`paradas_detector`): a linha do detector não traz `motivo` nem
        `is_external_cause` — que são justamente o motivo desta leitura existir. Sem
        filtro de período, como a fonte; o corte por data fica com quem chama, pela
        mesma régua de `api/v1/paradas.py` (o dia BRT de `started_at`).
        """
        return [
            {campo: a.get(campo) for campo in self.CAMPOS_DA_PARADA}
            for a in await self.alertas_todos(slug, status="all")
            if isinstance(a, dict)
        ]

    async def observacoes(
        self, slug: str, periodo: str, de: date
    ) -> list[dict[str, Any]]:
        """As observações que a equipe escreveu para aquele período do relatório.

        `periodo` é o vocabulário do upstream (`DIÁRIO | SEMANAL | MENSAL | ANUAL`) e
        `de` é o primeiro dia da janela — a chave (usina, seção, período, início) é o
        que separa a caixa de abril da de maio.

        **Só leitura.** Escrever é trabalho de operação e não tem por que atravessar
        para o portal do cliente: o que não existe no cliente não vaza por descuido de
        rota nova (mesma postura de `/{id}/pdf` das faturas).
        """
        corpo = await self._get(
            f"/plants/{slug}/observations", period=periodo, date_from=de.isoformat()
        )
        itens = corpo.get("observations") if isinstance(corpo, dict) else corpo
        if not isinstance(itens, list):
            return []
        return [i for i in itens if isinstance(i, dict)]

    async def timeline_de_paradas(self, slug: str, ano: int, mes: int) -> dict[str, Any]:
        """A timeline CURADA das paradas do mês — a história contada por quem esteve lá.

        O upstream devolve `show_in_report=False` e `milestones=[]` para o mês que
        ninguém curou, e é assim que ele chega aqui: **mês sem curadoria é estado
        normal, não erro** — a seção simplesmente não existe naquele mês.
        """
        return await self._get(
            f"/plants/{slug}/paradas-timeline", year=int(ano), month=int(mes)
        )

    # ------------------------------------------------- assistente do WhatsApp

    async def grandezas(self, slugs: list[str], grandezas: tuple[str, ...], inicio: date, fim: date,
                        passo: str = "1d") -> dict[str, Any]:
        """Série de grandezas (`/grandezas/series`): `{timestamps[], series[{plant, grandeza, values[]}]}`.
        Dia sem leitura vem `null` — ausência, nunca zero."""
        return await self._get("/grandezas/series", plants=",".join(slugs), grandezas=",".join(grandezas),
                               start=inicio.isoformat(), end=fim.isoformat(), step=passo)

    async def _get_analise(self, path: str, timeout: float | None = None, **params: Any) -> Any:
        """O módulo de análise do meuWatt (`analise.meuwatt.com.br`, o gêmeo digital): o mesmo token, outro endereço.
        Só a equipe da plataforma passa lá — 403 para os outros, que o bot traduz."""
        base = get_settings().meuwatt_analise_url.rstrip("/")
        jwt = await self._token_servico()
        r = await sessao(base, self._timeout).get(
            f"{base}{path}", headers={"Authorization": f"Bearer {jwt}"},
            params={k: v for k, v in params.items() if v is not None}, timeout=timeout or self._timeout)
        r.raise_for_status()
        return r.json()

    async def gemeos(self) -> list[dict[str, Any]]:
        """As usinas com gêmeo digital: `[{plant_id, slug, nome, tipo, kwp, kwac}]`."""
        return await self._get_analise("/gemeos")

    async def gemeo_mes(self, plant_id: int, mes: str) -> dict[str, Any]:
        """O mês no gêmeo (placar, cascata, dia a dia, hora a hora, inversores, limites, paradas). Calcula na hora
        (~10 s, cache de 10 min lá); as paradas vêm do detector novo com o mesmo token."""
        return await self._get_analise(f"/gemeos/{plant_id}", mes=mes, timeout=120)

    async def gemeo_dia(self, plant_id: int, dia: str) -> dict[str, Any]:
        """Um dia no gêmeo: a curva de 5 min e o hora a hora."""
        return await self._get_analise(f"/gemeos/{plant_id}/dia", dia=dia, timeout=120)

    async def gemeo_regua(self, plant_id: int) -> dict[str, Any]:
        """A régua: o gêmeo com o clima e as premissas do PVsyst × o PVsyst, e as versões gravadas."""
        return await self._get_analise(f"/gemeos/{plant_id}/regua", timeout=120)

    async def gemeo_pendencias(self, plant_id: int) -> list[dict[str, Any]]:
        """Os PROBLEMAS CONHECIDOS da usina no gêmeo (a rota guarda o nome antigo, "pendências"; o Renan, 25/11/2026:
        pendência é do meuPlano): o problema, os serviços feitos (com a OS do meuPlano) e se deu resultado."""
        return await self._get_analise(f"/gemeos/{plant_id}/pendencias")

    async def gemeo_problema_criar(self, plant_id: int, titulo: str, problema: str, origem: str) -> dict[str, Any]:
        """Um problema conhecido novo na lista do Gêmeos, como a pessoa (lá, a plataforma e quem opera a usina)."""
        base = get_settings().meuwatt_analise_url.rstrip("/")
        r = await sessao(base, self._timeout).post(
            f"{base}/gemeos/{int(plant_id)}/pendencias", headers={"Authorization": f"Bearer {await self._token_servico()}"},
            json={"titulo": titulo, "problema": problema, "origem": origem}, timeout=self._timeout)
        r.raise_for_status()
        return r.json()

    async def gemeo_config(self, plant_id: int) -> dict[str, Any]:
        """O que o gêmeo sabe da usina (configuração, padrão do PDF, inversores e a última leitura de limite)."""
        return await self._get_analise(f"/gemeos/{plant_id}/config")

    async def paradas_detector(self, plant_id: int, inicio: str, fim: str) -> dict[str, Any]:
        """O detector NOVO de paradas (o da tela de Paradas do meuWatt): `{run, rows[], groups[]}`,
        as linhas que SOBREPÕEM a janela, e `run` com a janela que ele analisou. Pede o id
        NUMÉRICO da usina, não o slug. É a fonte da tela de Paradas do portal
        (`api/v1/paradas.py`) e do bot; o coletor antigo (`breakdowns/range`) não serve."""
        return await self._get("/shadow-breakdowns/queue", plantId=plant_id, start=inicio, end=fim)

    async def verificacao_da_parada(self, plant_id: int, *, grupo: int | None = None,
                                    linha: int | None = None) -> dict[str, Any]:
        """O veredito da matriz do meuWatt para UMA parada do detector (`verification.py` de lá: os 6 checks e a
        linha R0–R9 que decide; `kind` = parada | avaliar | comunicacao | nao_parada). Um grupo OU uma linha solta.
        A mesma permissão da fila (`paradas_detector`)."""
        return await self._get("/shadow-breakdowns/verification", plantId=plant_id, groupId=grupo, rowId=linha)

    # ------------------------- classificar paradas pelo bot (o token é o DA PESSOA; o meuWatt aplica o papel dela)

    async def paradas_casadas(self, plant_id: int, inicio: str, fim: str) -> dict[str, Any]:
        """O detector × as paradas AO VIVO da mesma janela (`pairs[]`: `shadow_id` ↔ `live_id`, a classificação já feita
        em `live_classified_at`/`live_motivo`…, o agrupamento manual; `live_suppressed_rows[]`: as desclassificadas).
        A classificação grava na parada ao vivo (`live_id`), nunca no id do detector, que muda a cada rodada."""
        return await self._get("/shadow-breakdowns/compare", plantId=plant_id, start=inicio, end=fim)

    async def opcoes_de_parada(self) -> dict[str, Any]:
        """A cascata de classificação: `{motivo, origem, causa, causa_raiz}`, cada uma `[{id, label, parent_ids,
        is_external}]`. O filho vale para o pai cujo id está em `parent_ids`."""
        return await self._get("/breakdown-options")

    async def classificar_paradas(self, ids: list[int], classificacao: dict[str, Any]) -> dict[str, Any]:
        """Grava a MESMA classificação nas paradas ao vivo `ids` (até 500): `{updated}`. Paradas de usina onde o
        papel da pessoa não opera ficam de fora EM SILÊNCIO (quem chama compara `updated` com o pedido); quem não
        opera usina nenhuma leva 403."""
        return await self._enviar("POST", "/breakdowns/classify-bulk",
                                  json={"ids": [int(i) for i in ids], "classification": classificacao})

    async def desclassificar_parada(self, slug: str, live_id: int, nota: str | None) -> None:
        """"Não foi parada": a parada ao vivo sai da conta (a desclassificação da tela de Paradas), com a nota."""
        await self._enviar("POST", f"/plants/{slug}/alerts/{int(live_id)}/suppress", json={"note": nota})

    async def relatorio_existente(self, slug: str, periodo: str, de: date) -> dict[str, Any] | None:
        """O relatório já emitido daquele período (com `files[]`), ou `null`."""
        return await self._get("/reports/existing", plant_slug=slug, period=periodo, date_from=de.isoformat())

    async def resumo_executivo(self, slug: str, mes: str) -> dict[str, Any]:
        """`/plants/{slug}/executive-summary/{AAAA-MM}`: briefing da O&M + a análise gerada."""
        return await self._get(f"/plants/{slug}/executive-summary/{mes}")

    async def portal_relatorios(self, token: str | None = None) -> dict[str, Any]:
        """Portal do Cliente: relatórios publicados.

        A rota é fechada a `plant_owner` **ou** administrador. Com o token de serviço — que
        costuma ser de administrador — ela devolve as usinas **todas**, porque é também a
        pré-visualização que o gestor usa. Quem chama daqui é obrigado a filtrar pelo
        escopo do cliente antes de mostrar qualquer coisa; ver `api/v1/documents.py`.
        """
        return await self._get("/reports/portal", token=token)

    #: As peças de um fechamento. É lista fechada porque `kind` entra na URL do
    #: upstream, e a chamada usa o token de serviço — que costuma ser de administrador.
    #: Com texto livre, `../../../admin/users` normaliza para outra rota da mw-api e o
    #: cliente recebe os bytes. A validação existe aqui **além** da rota que chama, para
    #: que um chamador futuro não reabra o buraco por descuido.
    #:
    #: `resumo` é o Resumo Executivo, o terceiro documento do fechamento. Ele entrou de
    #: propósito, acrescentando um valor à lista — nunca afrouxando o tipo —, porque a
    #: mw-api já o publica (`_FILE_KINDS = {geracao, paradas, resumo}`) e o download daqui
    #: o recusava. É a peça mais RARA das três: o deck só é gerado quando o mês teve uma
    #: análise de IA concluída, então fechamento sem ela é estado normal, não defeito.
    PECAS = ("geracao", "paradas", "resumo")

    async def arquivo_relatorio(self, report_id: int, kind: str) -> bytes:
        if kind not in self.PECAS:
            raise MeuWattError(f"peça de relatório desconhecida: {kind!r}")

        jwt = await self._token_servico()
        c = sessao(self.base_url, self._timeout)
        r = await c.get(
            f"{self.base_url}/reports/{int(report_id)}/files/{kind}",
            headers={"Authorization": f"Bearer {jwt}"},
            timeout=60.0,
        )
        r.raise_for_status()
        return r.content

    async def energia_diaria(self, slug: str, inicio: date, fim: date) -> tuple[bytes, dict[str, str]]:
        """O Excel de energia diária por inversor (abas por skid + Geral + Validação) e o veredito
        da validação contra a plataforma do inversor, dos cabeçalhos `X-Validacao*` da mw-api
        (`exports/energia_diaria.py`): `validacao` ok | revisar | sem_plataforma | indisponivel,
        `erro_pct` e `mensagem`. Quando a usina tem a Huawei, a mw-api a consulta antes de
        responder: 120 s de leitura, como `export_raw`."""
        jwt = await self._token_servico()
        c = sessao(self.base_url, self._timeout)
        r = await c.get(
            f"{self.base_url}/plants/{quote(slug, safe='')}/exports/energia-diaria",
            headers={"Authorization": f"Bearer {jwt}"},
            params={"inicio": inicio.isoformat(), "fim": fim.isoformat()},
            timeout=httpx.Timeout(120.0, connect=5.0),
        )
        r.raise_for_status()
        return r.content, {
            "validacao": r.headers.get("X-Validacao", "indisponivel"),
            "erro_pct": r.headers.get("X-Validacao-Erro-Pct", ""),
            "mensagem": unquote(r.headers.get("X-Validacao-Mensagem", "")),
        }

    # ------------------------------------------------- exportação de dados brutos

    async def export_options(self, slug: str) -> dict[str, Any]:
        """O que ESTA usina pode oferecer na tela "Baixar dados".

        `RawExportOptions{plant, skids[], estacao, fronteira, sistema, retencao, limites}`
        — os inversores por skid, quais colunas a estação realmente coleta, os leitores da
        fronteira, se há PR, desde quando existe cada acervo e os tetos de dias por passo.

        É o que permite a tela dizer *"esta usina não tem estação solarimétrica"* em vez de
        oferecer o bloco e devolver um 400 depois de meio minuto de espera. Barata: 1,2 s a
        2,1 s medidos em Porto Ferreira (a maior do escopo, 20 inversores, 05/09/2026),
        contra os 35,6 a 37,9 s da geração do arquivo — daí o teto de 20 s aqui, curto o
        bastante para a tela não ficar pendurada numa fonte que já provou responder rápido.

        E ela **não** entra no balde de 10/minuto: o `@limiter.limit` da mw-api está só no
        POST — provado, com três `options` seguidas depois do balde esgotado respondendo
        200. A tela pode reabrir à vontade.
        """
        return await self._get(f"/plants/{slug}/exports/raw/options", timeout=20.0)

    @asynccontextmanager
    async def export_raw(
        self, slug: str, pedido: BaseModel
    ) -> AsyncIterator[httpx.Response]:
        """O `.xlsx` da seleção, ABERTO e ainda não lido.

        Contexto assíncrono, e não `-> bytes`, pelo mesmo motivo de
        `MeuPlanoClient.vc_fichas_pacote`: ler a resposta inteira de uma vez guardaria o
        arquivo na memória deste processo e de novo na do corpo que o portal devolve. O teto do
        servidor é o orçamento de células (2.000.000), que a ~2,78 bytes/célula medidos dá
        ≈ 5,3 MiB por arquivo — não é o monstro que se temia, mas o risco no Railway nunca
        foi um arquivo: é N clientes × 5 MiB ao mesmo tempo. Quem chama repassa os pedaços.

        **O fluxo aqui não adianta o primeiro byte, e é honesto dizê-lo.** A mw-api gera o
        XLSX inteiro antes de responder (`to_thread(write_xlsx)` → `FileResponse` de um
        temporário, com `Content-Length` e sem `chunked`): medido no pior caso que ela
        aceita (5 min × 31 d, todos os blocos de Porto Ferreira), o CABEÇALHO chega aos
        35,6 s, 36,9 s, 37,5 s e 37,9 s em quatro corridas, e o corpo — 2,40 MiB — transfere
        em 0,5 s a 1,6 s depois dele. Fluxo aqui serve para não SEGURAR os bytes, não para o
        cliente vê-los mais cedo.

        ⚠ O pedido que se temia — 366 dias em passo de 1 h com todos os blocos — **não
        existe**: a retenção dos snapshots é de 183 dias e a mw-api o recusa em 2,2 s com
        `fora_da_retencao`. O maior pedido de 1 h que sobrevive é o de 183 dias (18,7 s de
        cabeçalho, 0,66 MiB). O pior caso VERDADEIRO é o de 31 d × 5 min acima.

        Daí o prazo de LEITURA de 120 s, explícito. O cliente é construído sem `timeout` em
        `integracoes.cliente_meuwatt` e cai nos 30 s da assinatura — que REPROVAM o pior
        pedido permitido: pelo caminho normal esta exportação estouraria `ReadTimeout`
        antes de o servidor terminar. E as medições do MESMO pedido (37,9 / 37,5 / 36,9 /
        35,6 / 34,3 / 27,2 s) mostram que a margem contra 30 s não é só apertada, é instável —
        nas quatro mais recentes ela já não existe. O precedente já estava no arquivo (`arquivo_relatorio` passa
        60 s explícito); 120 s é a folga para usina maior ou Timescale fria. **Conectar
        continua curto (5 s)**: destino fora do ar tem de falhar depressa, não em dois
        minutos.

        O `pedido` é um modelo Pydantic já validado — nunca um `dict` repassado cru. O
        `{slug}` é interpolado numa URL chamada com a credencial de serviço, e é a mesma
        forma que já custou caro em `documents.py` (`../../../admin/users` normalizava e
        devolvia os bytes): quem chama resolve o slug a partir de `PlantLink`, e o corpo
        atravessa tipado porque o BFF não pode ser o lugar por onde entra o que ninguém
        olhou. `exclude_none=True` porque **bloco ausente não entra no arquivo** — mandar
        `"estacao": null` é dizer a mesma coisa, mas depender do upstream tratar nulo como
        ausente é apostar numa gentileza que o contrato não promete.
        """
        jwt = await self._token_servico()
        c = sessao(self.base_url, self._timeout)
        async with c.stream(
            "POST",
            f"{self.base_url}/plants/{slug}/exports/raw",
            headers={"Authorization": f"Bearer {jwt}"},
            json=pedido.model_dump(mode="json", exclude_none=True),
            timeout=httpx.Timeout(connect=5.0, read=120.0, write=30.0, pool=5.0),
        ) as r:
            if r.status_code >= 400:
                # O corpo do erro é JSON curto — 400 traz `{"detail": {motivo, message}}`
                # e o 429 do limite traz `{"error": ...}`. Lê-se inteiro para que a razão
                # chegue a quem traduz; só o caminho FELIZ é que não pode ser materializado.
                await r.aread()
                if r.status_code == 401:
                    self._service_token = None
                r.raise_for_status()
            yield r
