"""Ler o corpo do webhook da Meta sem nunca confiar no formato.

O payload é aninhado e **todos os níveis são listas**: `entry[].changes[].value.messages[]`.
Uma entrega pode trazer mensagens de duas usinas, ou uma mensagem e três status, ou nada
além de metadados. Percorrer isso com `[0]` funciona nos exemplos da documentação e falha no
segundo dia.

Este módulo é puro: recebe dicionário, devolve listas de dataclasses. Sem banco, sem rede —
é o que permite testá-lo com os payloads reais salvos em `tests/fixtures`.

O que ele NÃO faz: decidir. Tipo desconhecido vira `MensagemRecebida` com `tipo` preenchido
e `texto` nulo; status desconhecido é devolvido como veio. Quem decide o que fazer é o
serviço — aqui, engolir um campo estranho seria perder a única pista do que mudou do lado
da Meta.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass
class MensagemRecebida:
    wamid: str
    wa_id: str
    tipo: str
    ocorrida_em: datetime
    texto: str | None = None
    nome_perfil: str | None = None
    #: Por qual dos nossos números ela passou (`value.metadata.phone_number_id`).
    phone_number_id: str | None = None
    #: Áudio, documento, imagem, vídeo: `{id, mime, nome, legenda}`. O id é o da Meta, para
    #: baixar o arquivo quando alguém precisar (o bot transcreve o áudio).
    midia: dict[str, Any] | None = None
    #: O id do botão tocado (`interactive.button_reply.id`) ou da linha escolhida numa LISTA
    #: (`interactive.list_reply.id`). O texto é o título ("Sim"); o id diz DE QUAL mensagem era o
    #: botão — o WhatsApp mantém os botões e as listas das mensagens antigas.
    botao: str | None = None


@dataclass
class AvisoDeStatus:
    wamid: str
    status: str
    ocorrida_em: datetime
    erro_codigo: str | None = None
    erro_detalhe: str | None = None


@dataclass
class Eco:
    """O que o técnico mandou PELO CELULAR, num número em coexistência.

    Chega em `value.message_echoes[]` (campo `smb_message_echoes`). `from` é o NOSSO número
    e `to` é o contato — o contrário da mensagem recebida. Sem ler isto, a timeline do
    ticket teria só metade da conversa: o que o fabricante disse, nunca o que o técnico
    respondeu pelo telefone.
    """

    wamid: str
    wa_id: str
    tipo: str
    ocorrida_em: datetime
    texto: str | None = None
    phone_number_id: str | None = None
    midia: dict[str, Any] | None = None


@dataclass
class AvisoDeConta:
    """Um `account_update` — o que importa aqui é a DESCONEXÃO.

    `PARTNER_REMOVED` traz só o `waba_id`; quando o número estava em coexistência, vem
    também `disconnection_info.reason` (`PRIMARY_INACTIVITY` é o celular parado ~14 dias).
    Os outros eventos passam com o nome, e quem decide é o serviço.
    """

    evento: str
    waba_id: str | None = None
    motivo: str | None = None


@dataclass
class DoHistorico:
    """Uma mensagem do HISTÓRICO do celular (campo `history`, até 6 meses, na coexistência): vai à caixa pessoal.

    `value.history[].threads[]` é uma conversa (`id` = o `wa_id` do contato) e `messages[]` as mensagens dela; a que
    veio do contato tem `from` = o `id` da conversa, a outra saiu do celular da pessoa."""

    wamid: str
    wa_id: str
    direcao: str
    tipo: str
    ocorrida_em: datetime
    texto: str | None = None
    midia: dict[str, Any] | None = None
    phone_number_id: str | None = None


@dataclass
class DaAgenda:
    """Um contato da agenda do celular (`smb_app_state_sync`, só na coexistência): criado/editado ou apagado."""

    numero: str               # só dígitos, com DDI
    ocorrida_em: datetime
    nome: str | None = None   # a remoção vem sem nome
    remover: bool = False
    phone_number_id: str | None = None


@dataclass
class Leitura:
    mensagens: list[MensagemRecebida] = field(default_factory=list)
    status: list[AvisoDeStatus] = field(default_factory=list)
    ecos: list[Eco] = field(default_factory=list)
    contas: list[AvisoDeConta] = field(default_factory=list)
    historico: list[DoHistorico] = field(default_factory=list)
    agenda: list[DaAgenda] = field(default_factory=list)


def _lista(valor: Any) -> list[dict[str, Any]]:
    """Qualquer nível pode vir ausente, nulo ou com coisa que não é dicionário."""
    if not isinstance(valor, list):
        return []
    return [item for item in valor if isinstance(item, dict)]


def _campo(d: Any, chave: str) -> str | None:
    """`d[chave]` como texto, ou `None` — para objetos que a Meta às vezes nem manda."""
    valor = d.get(chave) if isinstance(d, dict) else None
    return str(valor) if valor else None


def _quando(valor: Any) -> datetime:
    """O `timestamp` da Meta é epoch em SEGUNDOS, e vem como texto.

    Sem hora utilizável, cai no relógio do servidor: é aproximação honesta para ordenar a
    conversa, e a alternativa (descartar a mensagem) perderia o que o cliente escreveu.
    """
    try:
        return datetime.fromtimestamp(int(str(valor)), tz=UTC)
    except (TypeError, ValueError):
        return datetime.now(UTC)


def _texto_da_mensagem(m: dict[str, Any], tipo: str) -> str | None:
    if tipo == "text":
        corpo = m.get("text")
        return corpo.get("body") if isinstance(corpo, dict) else None
    if tipo == "button":
        corpo = m.get("button")
        return corpo.get("text") if isinstance(corpo, dict) else None
    if tipo == "interactive":
        corpo = m.get("interactive") or {}
        for chave in ("button_reply", "list_reply"):
            parte = corpo.get(chave)
            if isinstance(parte, dict):
                return parte.get("title")
        return None
    # Mídia e o que mais existir: o conteúdo não vem no corpo, e inventar texto seria
    # apagar a diferença entre "mandou áudio" e "mandou vazio".
    return None


def _botao(m: dict[str, Any], tipo: str) -> str | None:
    corpo = m.get("interactive") if tipo == "interactive" else None
    for chave in ("button_reply", "list_reply"):
        parte = corpo.get(chave) if isinstance(corpo, dict) else None
        if isinstance(parte, dict) and parte.get("id"):
            return str(parte["id"])[:80]
    return None


#: Os tipos que trazem um arquivo na Meta (o conteúdo não vem no corpo, só o id).
TIPOS_COM_ARQUIVO = ("audio", "voice", "document", "image", "video")


def _local(m: dict[str, Any]) -> dict[str, Any] | None:
    """A localização (o 📎 → Localização do WhatsApp): o bot grava como coordenada da usina. Sem os dois números
    válidos, nada: um ponto inventado no mapa é pior que nenhum."""
    corpo = m.get("location")
    try:
        lat, lng = float(corpo["latitude"]), float(corpo["longitude"])
    except (TypeError, KeyError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return None
    return {"lat": lat, "lng": lng, "nome": corpo.get("name"), "endereco": corpo.get("address")}


def _formulario(m: dict[str, Any]) -> dict[str, Any] | None:
    """O que a pessoa marcou num formulário (WhatsApp Flow): `interactive.nfm_reply.response_json`, texto com JSON."""
    import json
    corpo = (m.get("interactive") or {}).get("nfm_reply")
    try:
        r = json.loads(corpo["response_json"])
    except (TypeError, KeyError, ValueError):
        return None
    return {"formulario": r} if isinstance(r, dict) else None


def _contatos(m: dict[str, Any]) -> dict[str, Any] | None:
    """O contato do botão "Compartilhar contato" (um ou mais): nome, telefones, e-mails e empresa. O bot passa à IA
    para cadastrar (06/11/2026: "cadastre este contato em Pirapozinho como terceiro que faz roçagem" chegava sem o
    contato). O vCard bruto fica de fora: repete o resto."""
    lista = []
    for c in _lista(m.get("contacts")):
        n = c.get("name") if isinstance(c.get("name"), dict) else {}
        nome = n.get("formatted_name") or " ".join(p for p in (n.get("first_name"), n.get("last_name")) if p)
        telefones = [p.get("phone") or (f"+{p['wa_id']}" if p.get("wa_id") else None) for p in _lista(c.get("phones"))]
        org = c.get("org") if isinstance(c.get("org"), dict) else {}
        item = {"nome": nome, "telefones": [t for t in telefones if t],
                "emails": [e["email"] for e in _lista(c.get("emails")) if e.get("email")],
                "empresa": org.get("company"), "cargo": org.get("title")}
        if item["nome"] or item["telefones"]:
            lista.append({k: v for k, v in item.items() if v})
    return {"contatos": lista} if lista else None


def _midia(m: dict[str, Any], tipo: str) -> dict[str, Any] | None:
    if tipo == "location":
        return _local(m)
    if tipo == "contacts":
        return _contatos(m)
    if tipo == "interactive":
        return _formulario(m)
    corpo = m.get(tipo) if tipo in TIPOS_COM_ARQUIVO else None
    if not isinstance(corpo, dict) or not corpo.get("id"):
        return None
    return {"id": str(corpo["id"]), "mime": corpo.get("mime_type"), "nome": corpo.get("filename"),
            "legenda": corpo.get("caption")}


def _erro(s: dict[str, Any]) -> tuple[str | None, str | None]:
    erros = _lista(s.get("errors"))
    if not erros:
        return None, None
    primeiro = erros[0]
    codigo = primeiro.get("code")
    detalhe = primeiro.get("title") or primeiro.get("message")
    dados = primeiro.get("error_data")
    if isinstance(dados, dict) and dados.get("details"):
        detalhe = f"{detalhe} — {dados['details']}" if detalhe else dados["details"]
    return (str(codigo) if codigo is not None else None), detalhe


def ler(corpo: dict[str, Any]) -> Leitura:
    """Tudo o que esta entrega trouxe, achatado."""
    saida = Leitura()
    if not isinstance(corpo, dict):
        return saida

    for entry in _lista(corpo.get("entry")):
        for change in _lista(entry.get("changes")):
            valor = change.get("value")
            if not isinstance(valor, dict):
                continue

            meta = valor.get("metadata")
            nosso = str(meta.get("phone_number_id") or "") if isinstance(meta, dict) else ""

            if change.get("field") == "account_update":
                saida.contas.append(
                    AvisoDeConta(
                        evento=str(valor.get("event") or ""),
                        waba_id=_campo(valor.get("waba_info"), "waba_id"),
                        motivo=_campo(valor.get("disconnection_info"), "reason"),
                    )
                )
                continue

            for e in _lista(valor.get("message_echoes")):
                wamid = str(e.get("id") or "")
                para = str(e.get("to") or "")
                if not wamid or not para:
                    continue
                tipo = str(e.get("type") or "text")
                saida.ecos.append(
                    Eco(
                        wamid=wamid,
                        wa_id=para,
                        tipo=tipo,
                        ocorrida_em=_quando(e.get("timestamp")),
                        texto=_texto_da_mensagem(e, tipo),
                        phone_number_id=nosso or None,
                        midia=_midia(e, tipo),
                    )
                )

            for bloco in _lista(valor.get("history")):
                for conversa in _lista(bloco.get("threads")):
                    contato = str(conversa.get("id") or "")
                    for h in _lista(conversa.get("messages")):
                        wamid = str(h.get("id") or "")
                        if not wamid or not contato:
                            continue
                        tipo = str(h.get("type") or "text")
                        saida.historico.append(DoHistorico(
                            wamid=wamid, wa_id=contato,
                            direcao="entrada" if str(h.get("from") or "") == contato else "saida",
                            tipo=tipo, ocorrida_em=_quando(h.get("timestamp")),
                            texto=_texto_da_mensagem(h, tipo), midia=_midia(h, tipo),
                            phone_number_id=nosso or None,
                        ))

            for s in _lista(valor.get("state_sync")):
                c = s.get("contact") if s.get("type") == "contact" else None
                # ponytail: contato que a Meta manda sem número (só `user_id`) fica de fora; a conversa é pelo número
                numero = "".join(d for d in str(_campo(c, "phone_number") or "") if d.isdigit())
                remover = s.get("action") == "remove"
                nome = (_campo(c, "full_name") or _campo(c, "first_name") or "").strip() or None
                if numero and (remover or nome):
                    saida.agenda.append(DaAgenda(
                        numero=numero, nome=nome, remover=remover, phone_number_id=nosso or None,
                        ocorrida_em=_quando(_campo(s.get("metadata"), "timestamp"))))

            # O nome do perfil vem numa lista IRMÃ das mensagens, casada pelo `wa_id`.
            perfis: dict[str, str] = {}
            for contato in _lista(valor.get("contacts")):
                wa_id = str(contato.get("wa_id") or "")
                perfil = contato.get("profile")
                if wa_id and isinstance(perfil, dict) and perfil.get("name"):
                    perfis[wa_id] = str(perfil["name"])

            for m in _lista(valor.get("messages")):
                wamid = str(m.get("id") or "")
                wa_id = str(m.get("from") or "")
                if not wamid or not wa_id:
                    continue
                tipo = str(m.get("type") or "text")
                if tipo == "unsupported" and _campo(m.get("unsupported"), "type") == "album":
                    tipo = "album"   # a capa do álbum: as fotos chegam logo depois, uma por mensagem
                saida.mensagens.append(
                    MensagemRecebida(
                        wamid=wamid,
                        wa_id=wa_id,
                        tipo=tipo,
                        ocorrida_em=_quando(m.get("timestamp")),
                        texto=_texto_da_mensagem(m, tipo),
                        nome_perfil=perfis.get(wa_id),
                        phone_number_id=nosso or None,
                        midia=_midia(m, tipo),
                        botao=_botao(m, tipo),
                    )
                )

            for s in _lista(valor.get("statuses")):
                wamid = str(s.get("id") or "")
                status = str(s.get("status") or "")
                if not wamid or not status:
                    continue
                codigo, detalhe = _erro(s)
                saida.status.append(
                    AvisoDeStatus(
                        wamid=wamid,
                        status=_TRADUCAO_DO_STATUS.get(status, status),
                        ocorrida_em=_quando(s.get("timestamp")),
                        erro_codigo=codigo,
                        erro_detalhe=detalhe,
                    )
                )

    return saida


#: O vocabulário da Meta traduzido para o do banco. `sent` e `delivered` são os dois que
#: mais aparecem; `failed` é o que interrompe.
_TRADUCAO_DO_STATUS = {
    "sent": "enviada",
    "delivered": "entregue",
    "read": "lida",
    "failed": "falhou",
}
