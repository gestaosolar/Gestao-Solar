"""Cliente do backend do meuPlano.

Mesma divisão do cliente do meuWatt: a credencial do usuário só autentica no login; todo o
resto usa a credencial de serviço.

Duas coisas do meuPlano que este cliente respeita e não tenta contornar:

- **A conformidade do cronograma não se conta por OS.** O upstream compara o que o ativo
  deve receber com o histórico do próprio ativo, e já devolve a cor de cada célula. Aqui a
  cor é repassada, nunca recalculada.
- **O assistente é assíncrono.** `POST /assistant/chat` cria um run e responde na hora; a
  resposta chega por polling em `GET /assistant/runs/{id}`. Não existe versão síncrona.
"""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from app.clients.http import sessao
from app.core.config import get_settings


class MeuPlanoError(RuntimeError):
    pass


def _params_do_periodo(de: str, ate: str, container_id: int | None) -> dict[str, Any]:
    """Query do relatório de manutenção. `container_id` ausente NÃO vai como "None" na URL:
    o meuPlano o lê como texto e responderia 422 em vez de escolher o contrato sozinho."""
    return {k: v for k, v in {"de": de, "ate": ate, "container_id": container_id}.items()
            if v is not None}


#: a origem dos objetos que a manutenção marca no mapa único (`meuplano:node:<id>`): o ponto do equipamento da árvore
ORIGEM_NO_MAPA = "meuplano:"


class MeuPlanoClient:
    """A credencial de serviço vem do que o gestor gravou no painel, não do ambiente."""

    def __init__(
        self,
        base_url: str | None = None,
        usuario: str | None = None,
        senha: str | None = None,
        token: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        s = get_settings()
        self.base_url = (base_url or s.meuplano_api_url).rstrip("/")
        self._usuario = usuario
        self._senha = senha
        # Token pessoal (`mp_pat_…`) gerado no meuPlano e colado no painel — ver o gêmeo
        # em clients/meuwatt.py.
        self._token_fixo = token
        self._timeout = timeout
        self._service_token: str | None = None

    # ------------------------------------------------------------------ auth

    async def quem_sou_eu(self, token: str | None = None) -> dict[str, Any]:
        """De quem é a credencial em uso — o que permite à tela dizer "token de Fulano".

        `/auth/me/profile` e não `/auth/me`: o segundo devolve papel, permissões e id,
        mas **não o nome** da pessoa. Um e-mail de serviço não diz a ninguém de quem é a
        conta; o nome, sim — e a tela de Conexões existe justamente para que o gestor
        repare que colou o token da pessoa errada.
        """
        return await self._get("/api/v1/meuacesso/auth/me/profile", token=token)

    async def identidade(self, token: str | None = None) -> dict[str, Any]:
        """Quem é o dono do token: `id`, `nome`, `email` — o mesmo contrato do gêmeo no
        meuWatt.

        Duas chamadas porque o meuPlano parte a identidade em duas rotas e nenhuma das
        duas responde tudo: `/auth/me` tem o `user_id` e não tem o nome; `/me/profile`
        tem o nome e não tem o id. O vínculo precisa do id (é ele que fica gravado e é por
        ele que o produto reconhece a pessoa depois) e da tela precisa do nome (é ele que
        denuncia o token da pessoa errada). Juntar aqui evita que cada chamador descubra
        essa divisão por conta própria.
        """
        eu = await self._get("/api/v1/meuacesso/auth/me", token=token)
        perfil = await self.quem_sou_eu(token=token)
        return {
            "id": str(eu.get("user_id") or ""),
            "nome": perfil.get("name") or None,
            "email": perfil.get("email") or eu.get("email") or None,
        }

    async def autenticar(self, email: str, senha: str) -> dict[str, Any] | None:
        c = sessao(self.base_url, self._timeout, follow_redirects=True)
        r = await c.post(
            f"{self.base_url}/api/v1/meuacesso/auth/login",
            json={"email": email, "senha": senha},
        )
        if r.status_code in (401, 403):
            return None
        r.raise_for_status()
        return r.json()

    async def _token_servico(self) -> str:
        if self._token_fixo:
            return self._token_fixo
        if self._service_token:
            return self._service_token
        if not self._usuario or not self._senha:
            raise MeuPlanoError(
                "A ponte com o meuPlano não tem credencial de serviço. "
                "Configure em Painel → Conexões."
            )
        dados = await self.autenticar(self._usuario, self._senha)
        if not dados:
            raise MeuPlanoError("credencial de serviço do meuPlano recusada")
        self._service_token = dados["access_token"]
        return self._service_token

    async def _req(
        self, metodo: str, path: str, token: str | None = None,
        timeout: float | None = None, **kwargs: Any
    ) -> httpx.Response:
        """`timeout` sobrescreve o padrão do cliente para as chamadas que legitimamente
        demoram — gerar o PDF de uma ficha grande no meuPlano leva alguns segundos na
        primeira vez, e cortar isso no timeout padrão daria erro num caminho que funciona."""
        jwt = token or await self._token_servico()
        c = sessao(self.base_url, self._timeout, follow_redirects=True)
        r = await c.request(
            metodo,
            f"{self.base_url}{path}",
            headers={"Authorization": f"Bearer {jwt}", **kwargs.pop("headers", {})},
            timeout=timeout or self._timeout,
            **kwargs,
        )
        if r.status_code == 401 and token is None:
            self._service_token = None
        r.raise_for_status()
        return r

    async def _get(self, path: str, token: str | None = None, **params: Any) -> Any:
        r = await self._req(
            "GET", path, token=token, params={k: v for k, v in params.items() if v is not None}
        )
        return r.json()

    async def mcp(self, mensagem: dict[str, Any]) -> dict[str, Any]:
        """Uma mensagem JSON-RPC ao conector do Claude daqui (`POST /mcp`), com o token PESSOAL da pessoa: o conector
        único do Gestão Solar (`api/v1/mcp.py`) repassa por aqui o que o Claude dela pede."""
        return (await self._req("POST", "/mcp", json=mensagem, timeout=120)).json()

    # --------------------------------------------------------------- leitura

    async def sessao(self, token: str) -> dict[str, Any]:
        """Permissões e organizações do usuário — é daqui que sai o escopo de usinas dele
        e o `nivel_acesso` que decide o que o assistente pode revelar."""
        return await self._get("/api/v1/meuacesso/auth/me/session", token=token)

    async def empresas_om(self) -> list[dict[str, Any]]:
        """As empresas de O&M do meuPlano: as organizações (`owners`) PRESTADORAS que este
        token enxerga — `[{id, name, document, kind}]`. É a organização de verdade de lá (as
        pessoas se ligam a ela por `user_owners`); o `tenants` é andaime sem uso, vazio em
        produção (auditoria de 23/10/2026).

        O cadastro é INDEPENDENTE do `enterprises` do meuWatt, e é assim de propósito:
        alguém pode contratar só a manutenção e nunca existir no monitoramento. Quem diz
        que os dois são a mesma empresa é o vínculo no Gestão Solar, não uma regra de
        nome ou de CNPJ adivinhada.
        """
        dados = await self._get("/api/v1/meuacesso/owners/", kind="PRESTADORA")
        return dados if isinstance(dados, list) else (dados or {}).get("items") or []

    async def criar_proprietaria(self, nome: str, documento: str | None) -> dict[str, Any]:
        """A proprietária nova nasce no GS e é criada aqui (docs/USINA_NASCE_NO_GS.md, fase 2). Só admin do sistema."""
        corpo = {"name": nome, "kind": "PROPRIETARIA", **({"document": documento} if documento else {})}
        return (await self._req("POST", "/api/v1/meuacesso/owners/", json=corpo)).json()

    async def criar_usina(self, dados: dict[str, Any], organizacao: int | None) -> dict[str, Any]:
        """A usina nova nasce no GS e é criada aqui (docs/USINA_NASCE_NO_GS.md). `owner_id` = a proprietária;
        `organizacao` = a da O&M (o seletor de empresa de lá): sem ela, um admin cria a usina sem a O&M ligada."""
        cab = {"X-Empresa-Id": str(organizacao)} if organizacao else {}
        return (await self._req("POST", "/api/v1/meuacesso/usinas/", json=dados, headers=cab)).json()

    async def usinas(self, token: str | None = None) -> list[dict[str, Any]]:
        """As usinas visíveis. Com `token` do usuário, devolve o escopo DELE — é assim que
        o teste da ponte descobre o que a conta de serviço enxerga.

        O meuPlano devolve ora uma lista, ora um envelope paginado; normalizado aqui para
        o resto do BFF não precisar saber disso.
        """
        # Com a barra: sem ela o meuPlano responde 307 e cada leitura paga duas idas.
        dados = await self._get("/api/v1/meuacesso/usinas/", token=token)
        if isinstance(dados, dict):
            return dados.get("items") or dados.get("results") or []
        return dados or []

    # ---------------------------------------------------- cadastro (base única)

    async def usuarios_admin(self) -> list[dict[str, Any]]:
        """As pessoas que esta credencial administra no meuPlano: `[{id, name, email, phone,
        active, ...}]`. Exige a permissão de usuários lá; um gerente comum vê só as pessoas das
        empresas dele. É daqui que o oem-gs puxa o cadastro."""
        dados = await self._get("/api/v1/meuacesso/admin/users")
        return dados if isinstance(dados, list) else (dados or {}).get("items") or []

    async def atualizar_usuario_admin(self, user_id: int, dados: dict[str, Any]) -> dict[str, Any]:
        """Grava nome/e-mail/telefone de uma pessoa no meuPlano — o lado de lá da base única."""
        r = await self._req("PATCH", f"/api/v1/meuacesso/admin/users/{int(user_id)}", json=dados)
        return r.json()

    # ------------------------------------------- cadastro de pessoa pelo bot (escrita)
    # Com o token de QUEM PEDE (o meuPlano confere "Gerenciar usuários" e a empresa) ou com a
    # sessão da pessoa cadastrada, só para emitir o token dela.

    async def criar_usuario_admin(self, dados: dict[str, Any]) -> dict[str, Any]:
        return (await self._req("POST", "/api/v1/meuacesso/admin/users", json=dados)).json()

    async def vinculo_na_organizacao(self, organizacao: int, user_id: int, dados: dict[str, Any]) -> dict[str, Any]:
        """O papel da pessoa DENTRO da organização (admin | membro | terceiro) e a natureza do vínculo (CLT | PJ)."""
        return (await self._req("PATCH", f"/api/v1/meuacesso/owners/{int(organizacao)}/users/{int(user_id)}/member-role",
                                json=dados)).json()

    async def provisionar_identidade(self, user_id: int, assercao: str) -> dict[str, Any]:
        """Liga a conta do Gestão Solar (a da asserção) à pessoa `user_id` daqui."""
        return (await self._req("POST", "/api/v1/meuacesso/auth/external/provision",
                                json={"user_id": int(user_id), "assertion": assercao})).json()

    async def criar_pela_identidade(self, assercao: str, organizacao: int, dados: dict[str, Any]) -> dict[str, Any]:
        """A conta daqui NASCE da conta do Gestão Solar (a da asserção), sem e-mail, já ligada a ela: na organização,
        com o papel e o vínculo do corpo (meuPlano 31e99e66; o Renan, 02/12/2026: "as contas vêm do GS e não quero que
        seja obrigado email"). Repetir com a mesma conta do GS devolve a mesma daqui (`criado` falso)."""
        return (await self._req("POST", "/api/v1/meuacesso/auth/external/provision",
                                json={"assertion": assercao, "owner_id": int(organizacao), **dados})).json()

    async def entrar_pelo_gs(self, assercao: str) -> str:
        c = sessao(self.base_url, self._timeout, follow_redirects=True)
        r = await c.post(f"{self.base_url}/api/v1/meuacesso/auth/external/gestao-solar", json={"assertion": assercao})
        r.raise_for_status()
        return r.json()["token"]

    async def emitir_token(self, sessao_da_pessoa: str, nome: str) -> dict[str, Any]:
        return (await self._req("POST", "/api/v1/meuacesso/auth/tokens", token=sessao_da_pessoa,
                                json={"nome": nome})).json()

    async def revogar_token(self, sessao_da_pessoa: str, token_id: int) -> None:
        await self._req("DELETE", f"/api/v1/meuacesso/auth/tokens/{int(token_id)}", token=sessao_da_pessoa)

    async def procurar_usuario_por_email(self, email: str) -> dict[str, Any] | None:
        """Busca exata. Este sistema tem o endpoint de lookup; o meuWatt não."""
        try:
            return await self._get("/api/v1/meuacesso/admin/users/lookup", email=email)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return None
            raise

    async def usinas_do_usuario(self, user_id: str | int) -> list[int]:
        """Os ids das usinas que aquele usuário enxerga.

        Lista vazia aqui significa "sem restrição explícita" — o usuário cai na regra da
        organização dele. O painel trata isso como "nenhuma sugestão", não como "nenhuma
        usina": quem decide é o gestor.
        """
        dados = await self._get(f"/api/v1/meuacesso/admin/users/{user_id}/usinas")
        return [int(i) for i in (dados or [])]

    async def contratos(self, usina_id: int | None = None) -> list[dict[str, Any]]:
        """Os contratos de O&M de uma usina — os containers do **pipeline**.

        A fonte é `/pipelines/global/contrato/containers`, e não a lista do financeiro:
        são duas tabelas diferentes (`PipelineContainer` e `FinContainer`) com numerações
        próprias. O cronograma valida o `container_id` contra a primeira, então um id
        colhido da segunda responde "Contrato (container) não encontrado" — um 404 que
        parece problema de permissão e é só a tabela errada.
        """
        dados = await self._get(
            "/api/v1/meuacesso/pipelines/global/contrato/containers", usina_id=usina_id
        )
        return dados if isinstance(dados, list) else (dados.get("items") or [])

    # ------------------------------------------ visão do cliente: cronograma
    #
    # Por que não as rotas internas: `GET /maintenance/usinas/{id}/cronograma` CRIA o
    # rascunho v1 quando ele não existe e devolve DRAFT como se fosse o combinado, e
    # `/cronograma/pdf` renderiza a última versão, rascunho inclusive. Foi assim que o
    # dono de usina podia ver X de negociação como contrato. O router `visao-cliente`
    # só serve a versão CONSOLIDADA.

    async def vc_contratos(self, usina_id: int) -> list[dict[str, Any]]:
        """Os contratos de O&M da usina, cada um dizendo se tem cronograma consolidado
        (`versao_consolidada`, nulo enquanto só há rascunho).

        Substitui o `contratos()[0]` cego que o cronograma usava: o portal mostra a lista
        para o cliente escolher, e o BFF escolhe por padrão o que tem a versão consolidada
        mais recente — nunca o primeiro que apareceu. `contratos()` (rota interna do
        funil) continua existindo para o painel; o portal não a chama.
        """
        dados = await self._get(
            f"/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/contratos"
        )
        if isinstance(dados, dict):
            return dados.get("items") or dados.get("results") or []
        return dados or []

    async def vc_cronograma(self, usina_id: int, container_id: int) -> dict[str, Any]:
        """O cronograma CONSOLIDADO do contrato — a mesma matriz do `_cronograma_out`
        interno, com `cell_status` vindo do ATIVO.

        `container_id` é obrigatório aqui como no upstream: cronograma existe sempre
        dentro de um contrato. Quem não sabe qual, pergunta em `vc_contratos` primeiro.
        Contrato só com rascunho responde **404** — e o chamador decide o que dizer ao
        cliente; este cliente não inventa matriz vazia no lugar.
        """
        return await self._get(
            f"/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/cronograma",
            container_id=container_id,
        )

    async def vc_cronograma_pdf(self, usina_id: int, container_id: int) -> bytes:
        """O PDF do cronograma consolidado. Renderiza a cada chamada — timeout folgado."""
        r = await self._req(
            "GET",
            f"/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/cronograma/pdf/view",
            params={"container_id": container_id},
            timeout=120.0,
        )
        return r.content

    async def cronograma(self, usina_id: int, container_id: int) -> dict[str, Any]:
        """Mantido pelo nome; hoje é `vc_cronograma`.

        O ramo que descobria o contrato sozinho (`contratos()[0]`) saiu: escolher qual
        contrato mostrar é decisão de quem chama, com a lista de `vc_contratos` na mão.
        """
        return await self.vc_cronograma(usina_id, container_id)

    async def ordens_servico(
        self, usina_id: int, status: str | None = None
    ) -> list[dict[str, Any]]:
        dados = await self._get(
            "/api/v1/meuacesso/service-orders", plant_id=usina_id, status=status
        )
        # Ora lista, ora envelope paginado — normalizado aqui, como nas usinas.
        if isinstance(dados, dict):
            return dados.get("items") or dados.get("results") or []
        return dados or []

    async def cronometro_da_ordem(self, so_id: int) -> dict[str, Any]:
        """O cronômetro da OS no app (`logs`: START/PAUSE/RESUME/FINISH com `at`): o play é a equipe começando."""
        return await self._get(f"/api/v1/meuacesso/service-orders/{so_id}/time-logs")

    async def ordem_servico(self, so_id: int) -> dict[str, Any]:
        return await self._get(f"/api/v1/meuacesso/service-orders/{so_id}")

    async def tarefas_da_ordem(self, so_id: int) -> list[dict[str, Any]]:
        """As tarefas de uma OS — o que de fato foi (ou será) executado nela.

        A OS por si só devolve `task_count`/`task_realized_count`: dois números, sem o
        que são. Quem é dono da usina quer a lista — "Termografia no Skid 02",
        "Reaperto de conexões" — e o estado de cada uma; é por isso que a tela de
        detalhe precisa desta chamada além da OS.

        `/tasks` aceita `os_id` e é a MESMA rota que a Programação do meuPlano usa, com
        o mesmo `_enrich`: vem `plan_type_label` (a seção), `equipment_path` (qual dos
        cinco trafos) e `verdict_status` (o parecer do ensaio). Reaproveitar a rota
        oficial em vez de somar campos da OS é o que mantém as duas leituras iguais.
        """
        dados = await self._get("/api/v1/meuacesso/tasks", os_id=so_id)
        if isinstance(dados, dict):
            return dados.get("items") or dados.get("results") or []
        return dados or []

    async def tarefas_em_campo(self, campo_id: int) -> list[dict[str, Any]]:
        """As tarefas em que a pessoa é o TÉCNICO EM CAMPO (chefe da OS ou delegado da tarefa): a mesma `/tasks`."""
        dados = await self._get("/api/v1/meuacesso/tasks", campo_id=campo_id)
        if isinstance(dados, dict):
            return dados.get("items") or dados.get("results") or []
        return dados or []

    async def notificacoes(self, token: str, grupo: str | None = None) -> list[dict[str, Any]]:
        return await self._get("/api/v1/meuacesso/me/notifications", token=token, group=grupo)

    async def nao_lidas(self, token: str) -> dict[str, Any]:
        return await self._get("/api/v1/meuacesso/me/notifications/unread-count", token=token)

    # ------------------------------------------------------------------- PDF

    async def gerar_pdf_os(self, so_id: int) -> int:
        """Gera (ou reaproveita) o PDF da OS e devolve o id na cesta.

        O upstream versiona por fingerprint: se nada mudou desde a última geração, ele
        devolve a versão existente em vez de gerar de novo.
        """
        r = await self._req("POST", f"/api/v1/meuacesso/service-orders/{so_id}/pdf")
        return r.json()["id"]

    async def tarefa(self, task_id: int) -> dict[str, Any]:
        """Uma tarefa, com o mesmo enriquecimento da lista (`plan_type_label`,
        `equipment_path`, `verdict_status`)."""
        return await self._get(f"/api/v1/meuacesso/tasks/{task_id}")

    async def foto_da_tarefa(self, task_id: int, foto_id: int,
                             variante: str = "original") -> tuple[bytes, str]:
        """Os bytes de UMA foto da ficha, com o tipo que o meuPlano declarou.

        Timeout curto de propósito: é uma imagem já pronta no armazenamento, não um documento
        que nasce na hora. Se demorar mais que isso, é falha — e a tela deve dizer, não ficar
        esperando com o usuário olhando um quadrado cinza.
        """
        r = await self._req("GET", f"/api/v1/meuacesso/tasks/{task_id}/fotos/{foto_id}",
                            params={"variante": variante}, timeout=30.0)
        return r.content, r.headers.get("content-type", "image/jpeg")

    async def tarefas_do_item_no_mes(self, plan_item_id: int, mes: str) -> list[dict[str, Any]]:
        """As tarefas de UMA atividade do plano NAQUELE mês — o que está atrás do X.

        A mesma rota `/tasks` da lista da OS, com os filtros que o próprio Cronograma do
        meuPlano usa (`usina_type_plan_item_id` + `contract_month`). Reaproveitar a rota
        oficial é o que mantém as duas leituras iguais.
        """
        dados = await self._get("/api/v1/meuacesso/tasks",
                                usina_type_plan_item_id=plan_item_id, contract_month=mes)
        if isinstance(dados, dict):
            return dados.get("items") or dados.get("results") or []
        return dados or []

    async def ficha_da_tarefa(self, task_id: int) -> dict[str, Any]:
        """As RESPOSTAS da tarefa em JSON — medições, checklist, parecer, por equipamento.

        É a mesma fonte do PDF do lado de lá (`ficha_leitura` lê o que o gerador do laudo lê),
        então tela e documento não divergem. Uma ficha grande leva alguns segundos.
        """
        r = await self._req("GET", f"/api/v1/meuacesso/tasks/{task_id}/ficha", timeout=120.0)
        return r.json()

    async def pdf_da_tarefa(self, task_id: int) -> bytes:
        """O PDF de UMA tarefa — a ficha respondida pelo técnico.

        Diferente do PDF da OS (que passa pela cesta), o do ensaio tem rota direta que já
        devolve a versão vigente e só regera quando algo mudou. Uma ficha grande leva alguns
        segundos na primeira vez, por isso o cliente precisa de um timeout folgado."""
        r = await self._req("GET", f"/api/v1/meuacesso/tasks/{task_id}/pdf/view",
                            timeout=180.0)
        return r.content

    async def baixar_pdf_cesta(self, item_id: int) -> bytes:
        r = await self._req("GET", f"/api/v1/meuacesso/pdf-basket/{item_id}/download")
        return r.content

    async def pdf_cronograma(self, usina_id: int, container_id: int) -> bytes:
        """Mantido pelo nome; hoje é `vc_cronograma_pdf`.

        Antes batia em `/maintenance/usinas/{id}/cronograma/pdf` SEM `container_id` — que
        lá é `Query(...)` obrigatório. O upstream respondia 422, este lado achatava em 502
        "Não deu para gerar o cronograma em PDF", e o botão de PDF nunca funcionou.
        """
        return await self.vc_cronograma_pdf(usina_id, container_id)

    # ------------------------------------ relatório de manutenção (visão do cliente)

    async def vc_relatorio(
        self, usina_id: int, de: str, ate: str, container_id: int | None = None
    ) -> dict[str, Any]:
        """O relatório de manutenção do período — agregado do próprio ativo, no meuPlano.

        `de`/`ate` são competências (`YYYY-MM`). Sem `container_id`, o meuPlano escolhe o
        contrato com cronograma consolidado mais recente. Agrega cronograma, OSs, pareceres,
        problemas, dispensas e pendências numa ida só; numa usina grande isso leva segundos,
        daí o prazo folgado.
        """
        r = await self._req(
            "GET",
            f"/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/relatorio-manutencao",
            params=_params_do_periodo(de, ate, container_id),
            timeout=120.0,
        )
        return r.json()

    async def vc_relatorio_pdf(
        self, usina_id: int, de: str, ate: str, container_id: int | None = None
    ) -> bytes:
        """O mesmo relatório, renderizado em PDF pelo meuPlano — do MESMO JSON, então tela e
        documento não divergem. `/pdf/view` e não `/pdf`: é a rota autenticada (a terminação
        `/pdf` cai na dispensa pública do audit de permissões de lá)."""
        r = await self._req(
            "GET",
            f"/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/relatorio-manutencao/pdf/view",
            params=_params_do_periodo(de, ate, container_id),
            timeout=180.0,
        )
        return r.content

    # -------------------- relatório MENSAL liberado (visão do cliente)
    #
    # Outro documento, outro fluxo — e a confusão com o de cima é o risco. O de cima é uma
    # CONSULTA: período livre, recalculado a cada abertura, ninguém assinou. Este é o
    # FECHAMENTO do mês: um mês só, congelado, liberado por alguém, com texto humano e
    # recomendações. Não são dois cálculos — a apuração do meuPlano reusa a mesma
    # `relatorio_manutencao.montar` que responde o agregado sob demanda —, são dois ESTADOS
    # do mesmo documento, e é assim que as telas os nomeiam.
    #
    # O CORTE não é reimplementado aqui: este cliente **não conhece outra porta** senão a
    # `visao-cliente`, onde o meuPlano só deixa passar o que foi liberado. O degrau chamado
    # "aprovado" NÃO atravessa — um relatório aprovado e ainda não liberado pode voltar para
    # revisão, e o cliente não pode ter visto um número que mudou. Se um dia ele aparecer na
    # resposta, é defeito de lá, não escolha daqui.
    #
    # O corte de lá é de STATUS, e só. **Não é de carteira**: o token desta ponte é da
    # organização gestora, e medido em 06/09/2026 a lista de uma usina que não é deste
    # cliente responde 200, não 403. Quem chama tem de conferir a usina contra o escopo da
    # pessoa — ver `_relatorio_autorizado` em `api/v1/relatorio.py`.

    async def vc_relatorios_mensais(
        self, usina_id: int, competencia: str | None = None, tipo: str | None = None
    ) -> list[dict[str, Any]]:
        """Os relatórios mensais LIBERADOS da usina — metadados, sem o corpo.

        Devolve a LISTA, e não o envelope `{"itens": [...]}` que chega: a forma do upstream
        fica sabida num lugar só, como em `usinas`. O corpo (`dados`/`texto`) sai só no
        detalhe, por decisão de lá — carregar N JSONs congelados de catorze mil caracteres
        para desenhar uma tabela seria peso sem leitor.

        Lista vazia é o estado normal e honesto, não uma falha: medido em 06/09/2026, das sete
        usinas desta carteira só Porto Ferreira tem documento liberado (agosto/2026, técnico
        e executivo) — nas outras seis os relatórios existem e seguem em rascunho, que é
        conversa interna. Quem chama é que sabe qual mês pediu, e é quem tem a frase.
        """
        dados = await self._get(
            f"/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/relatorios-mensais",
            competencia=competencia,
            tipo=tipo,
        )
        if isinstance(dados, dict):
            return dados.get("itens") or []
        return dados or []

    async def vc_relatorio_mensal(self, rid: int) -> dict[str, Any]:
        """UM relatório liberado: o `dados` congelado, o texto aprovado e as seções.

        `rid` é o id do relatório NO meuPlano. Lá, o 404 é a MESMA resposta para inexistente,
        fora do escopo e não-liberado, de propósito: dizer "existe, mas você não pode ver" já
        conta o que o rascunho não quer contar.
        """
        return await self._get(
            f"/api/v1/meuacesso/visao-cliente/relatorios-mensais/{rid}"
        )

    async def vc_relatorio_mensal_pdf(self, rid: int) -> bytes:
        """O PDF do relatório liberado, gerado NA HORA a partir do `dados` congelado.

        `/pdf/view` e não `/pdf`: a terminação `/pdf` cai na dispensa pública do audit de
        permissões do meuPlano, e o relatório do cliente sairia para quem não tem sessão.

        O prazo folgado é medida, não precaução. Por esta porta, em 06/09/2026: o executivo
        de Porto Ferreira/2026-08 saiu com 403.775 bytes e o técnico com 263.255, em 1,0-1,8 s
        — os MESMOS bytes que a rota interna do meuPlano entrega, o que confirma que as duas
        chamam os mesmos dois construtores. Mesmo assim o teto tem de ser folgado: a primeira
        chamada de uma sessão fria estourou 180 s uma vez no mesmo dia (o serviço acordando),
        e o que o cliente lê então é o 504 "demorou demais", não uma acusação de defeito.
        Uma usina com ortomosaico de capa soma 0,5-2,3 MB ao arquivo — a foto entra como JPEG
        e infla cerca de 25 % ao ser embutida. Nenhuma usina tem capa hoje.
        """
        r = await self._req(
            "GET",
            f"/api/v1/meuacesso/visao-cliente/relatorios-mensais/{rid}/pdf/view",
            timeout=180.0,
        )
        return r.content

    # ------------------------- pacote de fichas (visão do cliente)
    #
    # O dono, sobre a inspeção de agosto de Porto Ferreira: *"de alguma forma eu preciso
    # conseguir baixar TODOS os PDFs das tarefas"*. A cesta interna do meuPlano
    # (`/pdf-basket/download-zip`) NÃO serve para isto: exige ids de uma cesta global, não
    # confere usina nenhuma e está atrás de permissão de ESCRITA. O router `visao-cliente`
    # do meuPlano é que aplica o corte do cliente sempre, e é só ele que este cliente chama.
    #
    # São três atos, de propósito separados: INVENTARIAR (quantas fichas o filtro pegou e
    # quantas já estão prontas), PREPARAR (gerar as que faltam, fora do request — 17 fichas
    # frias passam de qualquer prazo de proxy) e BAIXAR o pacote, em partes numeradas quando
    # não cabe num arquivo só.

    async def vc_fichas(
        self,
        usina_id: int,
        de: str,
        ate: str,
        *,
        classificacao: str | None = None,
        situacao: str | None = None,
        os_id: int | None = None,
        busca: str | None = None,
        container_id: int | None = None,
    ) -> dict[str, Any]:
        """O índice das fichas do período: que ordens, que tarefas, quais já têm PDF.

        O eixo de período é o do RELATÓRIO do meuPlano (`coalesce(approved_at, closed_at,
        scheduled_date)`), não `contract_month` — que é nulo em corretiva avulsa e faria
        "as corretivas de agosto" voltar vazio.

        Leva `bytes_estimados` e `partes` porque o portal precisa dizer o tamanho ANTES do
        clique: baixar cego um pacote de dezenas de megabytes é o que se está corrigindo.
        """
        return await self._get(
            f"/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/fichas",
            de=de,
            ate=ate,
            classificacao=classificacao,
            situacao=situacao,
            os_id=os_id,
            busca=busca,
            container_id=container_id,
        )

    async def vc_fichas_preparar(
        self,
        usina_id: int,
        de: str,
        ate: str,
        *,
        classificacao: str | None = None,
        situacao: str | None = None,
        os_id: int | None = None,
        busca: str | None = None,
        container_id: int | None = None,
    ) -> dict[str, Any]:
        """Manda gerar as fichas que ainda não têm PDF e devolve `{preparo_id, total, prontas}`.

        É POST porque escreve no meuPlano (gera versão de PDF), mas é idempotente por
        fingerprint: repetir num período já pronto não regera nada. O trabalho corre lá em
        segundo plano — aqui só se abre a ordem e se anota o número dela.
        """
        r = await self._req(
            "POST",
            f"/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/fichas/preparar",
            params={
                k: v
                for k, v in {
                    "de": de,
                    "ate": ate,
                    "classificacao": classificacao,
                    "situacao": situacao,
                    "os_id": os_id,
                    "busca": busca,
                    "container_id": container_id,
                }.items()
                if v is not None
            },
            timeout=60.0,
        )
        return r.json()

    async def vc_fichas_preparo(self, usina_id: int, preparo_id: str) -> dict[str, Any]:
        """O andamento do preparo — `{prontas, total, concluido, erros}`.

        O `usina_id` vai no caminho e não é decoração: é ele que permite ao meuPlano recusar
        um `preparo_id` de outra usina. Sem isso, trocar o número devolveria os ids de tarefa
        do preparo alheio.
        """
        return await self._get(
            f"/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/fichas/preparo/{preparo_id}"
        )

    @asynccontextmanager
    async def vc_fichas_pacote(
        self,
        usina_id: int,
        de: str,
        ate: str,
        *,
        parte: int = 1,
        classificacao: str | None = None,
        situacao: str | None = None,
        os_id: int | None = None,
        busca: str | None = None,
        container_id: int | None = None,
    ) -> AsyncIterator[httpx.Response]:
        """O ZIP de uma parte do pacote, ABERTO e ainda não lido.

        Contexto assíncrono, e não `-> bytes`, porque o pacote de uma inspeção mensal passa
        de dezenas de megabytes: materializá-lo aqui o guardaria inteiro na memória deste
        processo, e de novo na do portal. Quem chama repassa os pedaços conforme chegam.

        `/pacote/view` e não `/pacote` nem `/download`: a auditoria de permissões do meuPlano
        dispensa por `fullmatch` qualquer GET terminado em `/pdf` ou `/download`, e a rota
        sairia aberta a anônimo — é a mesma razão do `/pdf/view` do cronograma.

        Prazo de LEITURA folgado (300 s): o pacote é montado no meuPlano lendo arquivo por
        arquivo do armazenamento, e o primeiro byte demora. Conectar continua rápido — um
        destino fora do ar tem de falhar depressa, não em cinco minutos.
        """
        jwt = await self._token_servico()
        c = sessao(self.base_url, self._timeout, follow_redirects=True)
        params = {
            k: v
            for k, v in {
                "de": de,
                "ate": ate,
                "parte": parte,
                "classificacao": classificacao,
                "situacao": situacao,
                "os_id": os_id,
                "busca": busca,
                "container_id": container_id,
            }.items()
            if v is not None
        }
        async with c.stream(
            "GET",
            f"{self.base_url}/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/fichas/pacote/view",
            headers={"Authorization": f"Bearer {jwt}"},
            params=params,
            timeout=httpx.Timeout(30.0, read=300.0),
        ) as r:
            if r.status_code >= 400:
                # O corpo do erro é JSON curto: lê-se inteiro para a frase do meuPlano
                # chegar ao portal. Só o caminho FELIZ é que não pode ser materializado.
                await r.aread()
                if r.status_code == 401:
                    self._service_token = None
                r.raise_for_status()
            yield r

    # ------------------------------------- pendências (visão do cliente)
    #
    # A rota INTERNA do funil (`/pipelines/global/pendencia/containers`) devolve TUDO a quem
    # manda na usina — e a conta de serviço desta ponte é da Splendor, que manda. O router
    # `visao-cliente` do meuPlano aplica o corte do cliente (`shareable`, documentos
    # publicados) sempre, independente de quem pergunta. É só ele que este cliente chama.

    async def vc_pendencias(self, usina_id: int) -> list[dict[str, Any]]:
        """As pendências COMPARTILHÁVEIS de uma usina, já recortadas pelo meuPlano.

        O BFF re-filtra `shareable` de qualquer jeito (`api/v1/pendencias.py`): a régua do
        que o cliente vê tem de valer mesmo que a rota de lá mude.
        """
        dados = await self._get(f"/api/v1/meuacesso/visao-cliente/usinas/{usina_id}/pendencias")
        if isinstance(dados, dict):
            return dados.get("items") or dados.get("results") or []
        return dados or []

    async def vc_pendencia(self, cid: int) -> dict[str, Any]:
        """O detalhe leve: o container, o parecer, os documentos PUBLICADOS e as OSs
        vinculadas — numa chamada. Sem feed nem checklist, por desenho de lá."""
        return await self._get(f"/api/v1/meuacesso/visao-cliente/pendencias/{cid}")

    async def vc_documento(self, cid: int, did: int) -> tuple[bytes, str]:
        """Os bytes de UM documento da pendência, com o tipo declarado.

        O meuPlano responde com um redirect para a URL assinada do armazenamento; o cliente
        segue o redirect (e o httpx tira o `Authorization` ao trocar de host, que é o
        certo — a URL assinada já é a credencial). Quem chama precisa ter conferido ANTES
        que o `did` está entre os publicados: a rota de lá é aberta por id.
        """
        r = await self._req(
            "GET", f"/api/v1/meuacesso/pipelines/containers/{cid}/documents/{did}/download",
            timeout=60.0,
        )
        return r.content, r.headers.get("content-type", "application/octet-stream")

    # ------------------------------------------------------------- assistente

    async def assistente_chat(self, token: str | None, mensagens: list[dict[str, str]]) -> int:
        """Começa um turno do assistente do meuPlano. O contrato de lá é `{messages}` (o
        histórico; a API é sem estado) — o antigo `{message, usina_id}` dava 422."""
        r = await self._req(
            "POST",
            "/api/v1/meuacesso/assistant/chat",
            token=token,
            json={"messages": mensagens},
            # as opções que o turno oferecer para marcar voltam em `escolha` (o bot manda o formulário)
            headers={"X-Formulario": "1"},
        )
        return r.json()["run_id"]

    async def transcrever(self, conteudo: bytes, tipo: str | None) -> str:
        """A nota de voz em texto — o mesmo Whisper da entrada por voz do app de campo."""
        r = await self._req("POST", "/api/v1/meuacesso/assistant/transcribe", timeout=120,
                            files={"file": ("audio.ogg", conteudo, tipo or "audio/ogg")})
        return (r.json().get("text") or "").strip()

    async def meu_certificado(self) -> dict[str, Any]:
        """Se a pessoa tem certificado digital cadastrado (`{configurado, filename, uploaded_at}`)."""
        return (await self._req("GET", "/api/v1/meuacesso/auth/me/certificado")).json()

    async def assinar_pdf(self, conteudo: bytes, nome: str, pin: str) -> tuple[bytes, str]:
        """O PDF assinado com o certificado da pessoa — o meuPlano confere o PIN de assinatura dela —, e o nome que ele
        deu ao arquivo ("x (assinado).pdf")."""
        from urllib.parse import unquote
        r = await self._req("POST", "/api/v1/meuacesso/auth/me/certificado/assinar", timeout=120,
                            files={"file": (nome, conteudo, "application/pdf")}, data={"pin": pin})
        m = re.search(r"filename\*=UTF-8''([^;]+)", r.headers.get("content-disposition", ""))
        return r.content, unquote(m.group(1)) if m else f"{nome.removesuffix('.pdf')} (assinado).pdf"

    async def anexar_na_tarefa(self, task_id: int, nome: str, conteudo: bytes, tipo: str | None,
                               descricao: str, autor: str) -> dict[str, Any]:
        """Um arquivo na tarefa, pela rota do app de campo (`TaskAnexosCard`), com o token de quem manda."""
        r = await self._req("POST", f"/api/v1/meuacesso/tasks/{task_id}/attachments", timeout=120,
                            files={"file": (nome, conteudo, tipo or "image/jpeg")},
                            data={"description": descricao, "uploaded_by": autor})
        return r.json()

    async def foto_no_diario(self, rdo_id: int, registro_id: int | None, nome: str, conteudo: bytes,
                             tipo: str | None, legenda: str, atividade_id: int | None = None) -> dict[str, Any]:
        """Uma foto (ou vídeo) no DIÁRIO DE OBRA, ligada à anotação (`registro_id`: herda a etapa dela) ou à etapa."""
        data = {"legenda": legenda, **({"registro_id": str(registro_id)} if registro_id else {}),
                **({"atividade_id": str(atividade_id)} if atividade_id else {})}
        r = await self._req("POST", f"/api/v1/meuacesso/rdo/{rdo_id}/fotos", timeout=120,
                            files={"file": (nome, conteudo, tipo or "image/jpeg")}, data=data)
        return r.json()

    async def anexar_na_os(self, os_id: int, nome: str, conteudo: bytes, tipo: str | None,
                           descricao: str) -> dict[str, Any]:
        """Um arquivo nos Anexos da OS (a aba Anexos do site), com o token de quem manda; lá o autor é o dono dele."""
        r = await self._req("POST", f"/api/v1/meuacesso/service-orders/{os_id}/attachments", timeout=120,
                            files={"file": (nome, conteudo, tipo or "application/octet-stream")},
                            data={"description": descricao})
        return r.json()

    async def conta_de_email(self) -> dict[str, Any]:
        """A conta de e-mail que a pessoa ligou no meuPlano: `{configured, from_addr, …}`."""
        return await self._get("/api/v1/meuacesso/emails/config")

    async def enviar_email(self, para: list[str], assunto: str, texto: str,
                           anexos: list[tuple[str, bytes, str | None]]) -> dict[str, Any]:
        """O e-mail sai pela conta DA PESSOA (o `from_addr` da resposta), com a assinatura dela, e fica nos Enviados do
        meuPlano."""
        from base64 import b64encode
        r = await self._req("POST", "/api/v1/meuacesso/emails/send", timeout=120, json={
            "to": ", ".join(para), "subject": assunto, "body": texto,
            "attachments": [{"filename": nome, "content_b64": b64encode(c).decode(),
                             "mime": (tipo or "application/octet-stream").split(";")[0].strip()}
                            for nome, c, tipo in anexos]})
        return r.json()

    # ------------------------------------------------------------------ ENSINAR O BOT (wiki central, 10/12/2026)
    async def wiki_regras(self) -> dict[str, Any]:
        """Os tipos aceitos, o teto de cada um e o máximo de anexos por página (o DADO `wiki_ensino` de lá)."""
        return (await self._req("GET", "/api/v1/meuacesso/wiki/ensino/regras")).json()

    async def wiki_ensinar(self, corpo: dict[str, Any]) -> dict[str, Any]:
        """Cria o RASCUNHO (fora do índice da IA): título, estrutura, o original, os nomes da classificação."""
        return (await self._req("POST", "/api/v1/meuacesso/wiki/ensinar", json=corpo, timeout=60)).json()

    async def wiki_pagina(self, wiki_id: int) -> dict[str, Any]:
        return (await self._req("GET", f"/api/v1/meuacesso/wiki/general/{int(wiki_id)}")).json()

    async def wiki_alterar(self, wiki_id: int, corpo: dict[str, Any]) -> dict[str, Any]:
        """A correção do título ou do texto (com `canal` e `motivo`: vira versão, com a trava de segredo)."""
        return (await self._req("PATCH", f"/api/v1/meuacesso/wiki/general/{int(wiki_id)}", json=corpo,
                                timeout=60)).json()

    async def wiki_classificar(self, wiki_id: int, corpo: dict[str, Any]) -> dict[str, Any]:
        """`{nomes}` (de novo) ou `{campo, id}` (a opção tocada)."""
        return (await self._req("POST", f"/api/v1/meuacesso/wiki/general/{int(wiki_id)}/classificar",
                                json=corpo)).json()

    async def wiki_validar(self, wiki_id: int) -> dict[str, Any]:
        return (await self._req("POST", f"/api/v1/meuacesso/wiki/general/{int(wiki_id)}/validar")).json()

    async def wiki_descartar(self, wiki_id: int) -> dict[str, Any]:
        return (await self._req("POST", f"/api/v1/meuacesso/wiki/general/{int(wiki_id)}/descartar")).json()

    async def wiki_anexar(self, wiki_id: int, nome: str, conteudo: bytes, tipo: str | None,
                          legenda: str | None) -> dict[str, Any]:
        """O arquivo como veio do WhatsApp: lá o tipo é decidido pelos bytes (o `tipo` daqui só serve para recusar)."""
        r = await self._req("POST", f"/api/v1/meuacesso/wiki/general/{int(wiki_id)}/anexos", timeout=180,
                            files={"file": (nome, conteudo, tipo or "application/octet-stream")},
                            data={"legenda": legenda or "", "canal": "whatsapp"})
        return r.json()

    async def wiki_link(self, wiki_id: int, url: str, legenda: str | None = None) -> dict[str, Any]:
        """O link guardado como texto (lá ninguém o busca)."""
        return (await self._req("POST", f"/api/v1/meuacesso/wiki/general/{int(wiki_id)}/links",
                                json={"url": url, "legenda": legenda, "canal": "whatsapp"})).json()

    async def foto_do_zelador(self, usina_id: int, nome: str, conteudo: bytes, tipo: str | None,
                              legenda: str, servico: str, momento: str | None) -> dict[str, Any]:
        """A foto do zelador autônomo: lá acha a OS aberta dele na usina daquele serviço (`rocada` | `veneno`), ou abre
        uma, e anexa com o momento (antes | durante | depois, só na roçada). Devolve `{os_id, tarefa_id, criada, fotos,
        usina}`; quem não é zelador da usina, 403. Pedido aos zeladores, 07–08/12/2026."""
        r = await self._req("POST", "/api/v1/meuacesso/rocagem/zelador/fotos", timeout=120,
                            files={"arquivos": (nome, conteudo, tipo or "application/octet-stream")},
                            data={"usina_id": str(usina_id), "legenda": legenda, "servico": servico,
                                  "momento": momento or ""})
        return r.json()

    async def zelador_eu(self) -> dict[str, Any]:
        """`{zelador, usinas: [{id, nome, abertas: [{servico, os_id, aberta_em, ultima_foto_em, ultimo_momento}]}]}`."""
        return (await self._req("GET", "/api/v1/meuacesso/rocagem/zelador/eu")).json()

    async def finalizar_do_zelador(self, usina_id: int, servico: str | None) -> dict[str, Any]:
        """O "acabei" do zelador: fecha a(s) OS dele abertas pelas fotos naquela usina (`servico` nulo = todas).
        Devolve `{fechadas: [{os_id, servico}]}`; quem não é zelador da usina, 403."""
        r = await self._req("POST", "/api/v1/meuacesso/rocagem/zelador/finalizar", timeout=60,
                            json={"usina_id": int(usina_id), "servico": servico})
        return r.json()

    async def abrir_ficha(self, task_id: int, autor: str, equipment_id: int | None = None,
                          apelido: str | None = None) -> dict[str, Any]:
        """A ficha (sessão de execução) da tarefa, como o app de campo a abre: `review` não muda a situação de nada.
        Devolve `test_asset_id`, `session_id` e `session_status`. Na tarefa coletiva, `equipment_id` (um dos alvos)
        devolve a ficha FILHA daquele alvo (a seção); sem ele, 400. Tarefa sem equipamento dá 400."""
        corpo = ({"changed_by": autor, "review": True} | ({"equipment_id": equipment_id} if equipment_id else {})
                 | ({"apelido": apelido} if apelido else {}))       # o nome que a pessoa usou vira apelido lá
        r = await self._req("POST", f"/api/v1/meuacesso/tasks/{task_id}/open-session", json=corpo)
        return r.json()

    async def anexar_na_ficha(self, ficha: dict, nome: str, conteudo: bytes, tipo: str | None,
                              descricao: str, autor: str) -> dict[str, Any]:
        """Um arquivo em "Fotos e anexos" da ficha (a rota do app de campo), com o token de quem manda."""
        r = await self._req("POST", f"/api/v1/maintenance/test-assets/{ficha['test_asset_id']}/sessions/"
                                    f"{ficha['session_id']}/attachments", timeout=120,
                            files={"file": (nome, conteudo, tipo or "image/jpeg")},
                            data={"description": descricao, "uploaded_by": autor})
        return r.json()

    async def eu(self) -> dict[str, Any]:
        """O `/auth/me` inteiro: `user_id` e `permissions` (a avaliação de lugar acha a marcação da própria pessoa)."""
        return await self._get("/api/v1/meuacesso/auth/me") or {}

    async def permissoes(self) -> set[str]:
        """As permissões do dono do token (`/auth/me`): o bot avisa ANTES do Sim o que o papel dele não faz."""
        return set((await self._get("/api/v1/meuacesso/auth/me")).get("permissions") or [])

    async def marcar_coordenada(self, usina_id: int, lat: float, lng: float, substituir: bool) -> dict[str, Any]:
        """A coordenada da usina pela rota do app de campo ("estou na usina"), com o token de quem manda. Sem
        `substituir`, lá não sobrescreve: a mais de 300 m da gravada é 409, perto mantém a de antes."""
        r = await self._req("POST", f"/api/v1/meuacesso/usinas/{usina_id}/coordenada",
                            json={"lat": lat, "lng": lng, "substituir": substituir})
        return r.json()

    # ------------------------------------------- o técnico em campo: o equipamento pelo nome, o mapa, a foto

    async def equipamento_pelo_nome(self, usina_id: int, nome: str) -> dict[str, Any]:
        """O nome DITO em campo ("câmera 1" = "Câmera 01"): `{achados, parecidos}`, cada um com node_id, equipment_id,
        tipo e local — lá não se adivinha qual é."""
        return await self._get(f"/api/v1/meuacesso/usinas/{usina_id}/equipamentos/pelo-nome", nome=nome)

    async def usina(self, usina_id: int) -> dict[str, Any]:
        """Uma usina: o cadastro, com o pino (`latitude`, `longitude`) e o contorno (`area_poligono`, [[lat, lng], ...])."""
        return await self._get(f"/api/v1/meuacesso/usinas/{usina_id}")

    async def nos_da_usina(self, usina_id: int) -> list[dict[str, Any]]:
        """A árvore da usina em lista plana (os nós ativos): `id`, `parent_id`, `type_code`, `code`, `display_name`,
        `path`, `display_order`. O oem-gs › Usinas › Equipamentos tira daqui os nós que podem ser cada dispositivo."""
        dados = await self._get(f"/api/v1/meuacesso/usinas/{usina_id}/nodes")
        return dados if isinstance(dados, list) else []

    async def mapa_da_usina(self, usina_id: int) -> dict[str, Any]:
        """O mapa da usina como o meuPlano o mostra: o pino e o contorno, o voo e os objetos do mapa do meuWatt, cada um
        ligado ao nó da árvore (`node_id`) — com o `aviso` quando o meuWatt recusou ou caiu."""
        return await self._get(f"/api/v1/meuacesso/usinas/{usina_id}/mapa")

    async def ponto_no_mapa_previa(self, usina_id: int, nome: str) -> dict[str, Any]:
        """`equipamento_pelo_nome` + onde cada um já está no mapa da usina (o do meuWatt) e se está desenhado como
        área/linha (`desenhado_como`): a prévia de marcar a coordenada."""
        return await self._get(f"/api/v1/meuacesso/usinas/{usina_id}/mapa/ponto", nome=nome)

    async def marcar_no_mapa(self, usina_id: int, node_id: int, lat: float, lng: float,
                             novo_nome: str | None = None, apelido: str | None = None) -> dict[str, Any]:
        """O equipamento como ponto no mapa ÚNICO da usina (a posição mora no do meuWatt), com o token de quem manda;
        `novo_nome` renomeia junto (lá com a régua de renomear da tela; câmera não), `apelido` guarda o nome dito."""
        r = await self._req("POST", f"/api/v1/meuacesso/usinas/{usina_id}/mapa/ponto", timeout=60,
                            json={"node_id": node_id, "lat": lat, "lng": lng, "novo_nome": novo_nome, "apelido": apelido})
        return r.json()

    async def foto_no_equipamento(self, equipment_id: int, nome: str, conteudo: bytes, tipo: str | None,
                                  legenda: str) -> dict[str, Any]:
        """Uma foto na ficha do equipamento (a seção Fotos do equipamento, no site e no app), com o token de quem manda."""
        r = await self._req("POST", f"/api/v1/meuacesso/equipment/{equipment_id}/photos", timeout=120,
                            files={"file": (nome, conteudo, tipo or "image/jpeg")}, data={"caption": legenda[:500]})
        return r.json()

    # ------------------------------------------- lugares marcados pela equipe: recomendados e não (a frota)

    async def lugares_perto(self, lat: float, lng: float) -> dict[str, Any]:
        """O que há em volta do ponto (Google, ou o OSM de reserva): `{lugares: [{nome, endereco, tipo, lat, lng,
        place_id, fonte, distancia_m, nao_recomendado_ids}], endereco, fonte, nao_recomendados_perto: [...]}` — os
        nomes são de antes do recomendado (16/11/2026): as marcações vêm todas, cada uma com `recomendado`."""
        return await self._get("/api/v1/meuacesso/veiculos/lugares/perto", lat=lat, lng=lng)

    async def marcar_lugar(self, lugar: dict[str, Any], motivo: str, recomendado: bool,
                           **avaliacao: Any) -> dict[str, Any]:
        """Lá, o mesmo lugar marcado de novo troca a marcação da pessoa (`ja_tinha`, `motivo_anterior`,
        `recomendado_anterior`). A avaliação (17/11/2026: `estrelas` e `notas` de 1 a 5, `preco_medio` em R$) só muda
        no campo que VAI (vazio inclusive): sem ele, lá fica a de antes."""
        r = await self._req("POST", "/api/v1/meuacesso/veiculos/lugares-nao-recomendados",
                            json={**lugar, "motivo": motivo, "recomendado": recomendado, **avaliacao})
        return r.json()

    async def lugares_marcados(self) -> list[dict[str, Any]]:
        return await self._get("/api/v1/meuacesso/veiculos/lugares-nao-recomendados") or []

    # ------------------------------------------------------- relatório da OS (o Word meuPlano)

    async def relatorios_da_os(self, os_id: int) -> list[dict[str, Any]]:
        """Os relatórios SALVOS da OS — a aba Relatórios de lá (o PDF exportado de cada rascunho Word):
        `[{id, titulo, criado_por, atualizado_em, …}]`, o mais recente primeiro."""
        return await self._get("/api/v1/meuacesso/word/relatorios", dono_tipo="os", dono_id=os_id) or []

    async def relatorio_pdf(self, rid: int) -> bytes:
        r = await self._req("GET", f"/api/v1/meuacesso/word/relatorios/{rid}/arquivo", timeout=60.0)
        return r.content

    async def relatorio_ia(self, os_id: int, instrucao: str, drive: str | None = None) -> str:
        """Pede o "Novo relatório com IA" de lá; devolve o `job` (o andamento em `relatorio_ia_estado`). Com `drive` (a
        pasta pública do Google Drive), as fotos e os documentos dela entram na OS antes."""
        corpo: dict[str, Any] = {"os_id": os_id, "instrucao": instrucao}
        if drive:
            corpo["drive"] = drive
        r = await self._req("POST", "/api/v1/meuacesso/word/relatorio-ia", json=corpo)
        return r.json()["job"]

    async def relatorio_ia_estado(self, job: str) -> dict[str, Any]:
        """`{status: rodando|pronto|erro, etapa, doc_id, resposta, erro, link}` — só de quem pediu."""
        return await self._get(f"/api/v1/meuacesso/word/relatorio-ia/{job}")

    async def drive_previa(self, link: str) -> dict[str, Any]:
        """O que a pasta pública do Google Drive tem: `{pasta, fotos, videos, outros, documentos: [nome]}`."""
        return await self._get("/api/v1/meuacesso/word/drive", link=link)

    async def documentos_word_da_os(self, os_id: int) -> list[dict[str, Any]]:
        """Os documentos Word da OS (os rascunhos de relatório), o mais recente primeiro."""
        return await self._get("/api/v1/meuacesso/word/documentos", dono_tipo="os", dono_id=os_id) or []

    async def alterar_relatorio(self, doc_id: int, pedido: str) -> str:
        """O pedido de alteração aplicado pela IA de lá à versão atual do Word; devolve o `job`."""
        r = await self._req("POST", f"/api/v1/meuacesso/word/documentos/{doc_id}/alterar-ia", json={"pedido": pedido})
        return r.json()["job"]

    #: Os tipos de assunto do help-desk de lá que recebem conversa de WhatsApp, com o nome que a pessoa lê.
    HELPDESK = (("Garantia", "/api/v1/meuacesso/pipelines/global/garantia/containers"),
                ("Pendência", "/api/v1/meuacesso/pipelines/global/pendencia/containers"),
                ("Sinistro", "/api/v1/meuacesso/pipelines/global/sinistro/containers"),
                ("Obra", "/api/v1/meuacesso/pipelines/global/servico_adicional/containers"))

    async def assuntos_do_helpdesk(self) -> tuple[list[dict[str, Any]], list[str]]:
        """Os assuntos do help-desk que ESTA pessoa enxerga (o token é o dela: a rota do funil devolve o que ela
        alcança lá), e os tipos que não responderam. `id` é o que o help-desk recebe; `rotulo` é o que ela lê."""
        import asyncio
        respostas = await asyncio.gather(*(self._get(caminho) for _, caminho in self.HELPDESK), return_exceptions=True)
        assuntos, falhas = [], []
        for (tipo, _), dados in zip(self.HELPDESK, respostas):
            if isinstance(dados, BaseException):
                falhas.append(tipo)
                continue
            for c in (dados if isinstance(dados, list) else (dados.get("items") or [])):
                numero = f"#{c['numero']} · " if c.get("numero") is not None else ""
                usina = f" ({c['usina_name']})" if c.get("usina_name") else ""
                assuntos.append({"id": int(c["id"]), "numero": c.get("numero"), "tipo": tipo, "titulo": c.get("title"),
                                 "usina": c.get("usina_name"), "aberto": c.get("status") != "CONCLUIDO",
                                 "rotulo": f"{tipo} {numero}{c.get('title') or ''}{usina}"})
        return assuntos, falhas

    async def funil_de_servicos_adicionais(self) -> dict[str, Any]:
        """O funil global de Serviços Adicionais (`{id, name, …}`): onde nasce o serviço da usina sem cadastro."""
        return await self._get("/api/v1/meuacesso/pipelines/global/servico_adicional")

    async def criar_container(self, pipeline_id: int, dados: dict[str, Any]) -> dict[str, Any]:
        r = await self._req("POST", f"/api/v1/meuacesso/pipelines/{pipeline_id}/containers", json=dados)
        return r.json()

    async def criar_os(self, dados: dict[str, Any]) -> dict[str, Any]:
        """Uma OS vazia (ABERTA) numa usina e num container (`plant_id`, `container_id`, `name`, `notes`)."""
        r = await self._req("POST", "/api/v1/meuacesso/service-orders", json=dados)
        return r.json()

    async def fatos_da_os(self, os_id: int) -> list[dict[str, Any]]:
        """As INFORMAÇÕES DO RELATÓRIO da OS (no meuPlano, "fatos"): 404 se a OS não existe ou não está no alcance dela."""
        return await self._get(f"/api/v1/meuacesso/service-orders/{os_id}/fatos") or []

    async def criar_fato(self, os_id: int, texto: str) -> dict[str, Any]:
        """Uma informação do relatório em TEXTO (uma observação, um valor medido)."""
        r = await self._req("POST", f"/api/v1/meuacesso/service-orders/{os_id}/fatos", json={"texto": texto})
        return r.json()

    async def criar_fato_arquivo(self, os_id: int, nome: str, conteudo: bytes, tipo: str | None,
                                 texto: str) -> dict[str, Any]:
        """Uma imagem nas INFORMAÇÕES DO RELATÓRIO da OS (lá, "fatos") — a evidência que o relatório com IA de lá analisa."""
        r = await self._req("POST", f"/api/v1/meuacesso/service-orders/{os_id}/fatos/arquivo", timeout=120,
                            files={"file": (nome, conteudo, tipo or "image/jpeg")},
                            data={"texto": texto} if texto else None)
        return r.json()

    async def publicar_relatorio(self, doc_id: int) -> dict[str, Any]:
        """O PDF do documento Word feito NO SERVIDOR de lá (o WordCraft) vira o relatório da OS dele."""
        r = await self._req("POST", f"/api/v1/meuacesso/word/documentos/{doc_id}/relatorio-pdf", timeout=120.0)
        return r.json()

    async def link_publico_relatorio(self, rid: int) -> dict[str, Any]:
        """O link que abre SEM login só este relatório (a Central de lá); pedir de novo devolve o mesmo link com o PDF
        de agora."""
        r = await self._req("POST", f"/api/v1/meuacesso/word/relatorios/{rid}/link-publico", timeout=60.0)
        return r.json()

    async def assistente_run(self, token: str | None, run_id: int) -> dict[str, Any]:
        return await self._get(f"/api/v1/meuacesso/assistant/runs/{run_id}", token=token)

    async def assistente_aplicar(self, token: str | None, acao: str, args: dict[str, Any]) -> dict[str, Any]:
        """Executa a PROPOSTA que o assistente devolveu (o "Confirmar" da web). O meuPlano
        revalida os argumentos e a permissão de quem é o token."""
        r = await self._req(
            "POST", "/api/v1/meuacesso/assistant/apply", token=token, json={"action": acao, "args": args},
            timeout=300.0,   # editar a proposta comercial roda a IA no Word (1–3 min); as outras ações voltam antes
        )
        return r.json()
