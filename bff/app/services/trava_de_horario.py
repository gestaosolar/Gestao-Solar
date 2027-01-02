"""A trava de horário das mensagens que o sistema manda SOZINHO.

O dono, 02/12/2026, depois dos três "skid DESARMADO agora" das 18:56 de Porto Ferreira (os trips 51-2 eram das
09:29–09:54; no pôr do sol os relés foram a zero): "mandou mensagem novamente do passado, eu PEDI que isso NUNCA mais
aconteça, instale trava de mensagens, toda mensagem da IA passará por um filtro de horário, o gestão pede: qual
horário do evento, se for superior a 1 hr não será entregue".

Todo aviso que sai sem a pessoa ter pedido (parada, diagnóstico, tracker, sem comunicação, automação, TermoVision,
segurança, os modelos da Meta) diz a hora do EVENTO que conta; sem ela, ou com mais de `LIMITE`, não sai. Duas
camadas: quem monta o aviso pula o velho (e conta em `barrados`), e os três envios (`push.enviar`,
`whatsapp.enviar_template` e `whatsapp.enviar_conteudo` com uma origem de `PROATIVAS`) recusam de novo. A resposta a
uma pergunta da pessoa não passa aqui: ela pediu, e a resposta já diz a hora do acontecimento
(`assistente.linha_da_fonte`, lição 2 do livro do bot). Fluxograma: `docs/LIVRO_DO_BOT.md`, lição 3.
"""

import logging
from datetime import UTC, datetime, timedelta

from app.core.datas import hora_brt

_log = logging.getLogger(__name__)

#: Evento mais velho que isto não é notícia: não vai a ninguém sem ser pedido.
LIMITE = timedelta(hours=1)

#: As origens de `whatsapp.enviar_conteudo` que são aviso (o sistema fala primeiro). Origem nova que não é resposta a
#: uma mensagem da pessoa entra aqui; `tests/test_trava_de_horario.py` reprova a chamada de aviso sem `evento_em`.
#: `meuplano`: o aviso que o meuPlano pede ao bot (o gerente cobra a anotação da tarefa; `interno_meuplano_whats`).
PROATIVAS = ("automacao", "diagnostico", "seguranca", "termovision", "central", "minhafatura", "meuplano")


def instante(t: datetime | str | None) -> datetime | None:
    """A hora como `datetime` em UTC (o ISO do meuWatt, com Z ou fuso); `None` se não é uma hora completa."""
    if isinstance(t, str):
        try:
            t = datetime.fromisoformat(t.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(t, datetime):
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def motivo(evento_em: datetime | str | None, agora: datetime | None = None) -> str | None:
    """`None` = pode sair. Senão, o porquê de NÃO sair: sem a hora do evento, ou o evento passou de `LIMITE`."""
    quando = instante(evento_em)
    if quando is None:
        return "sem a hora do evento"
    idade = (agora or datetime.now(UTC)) - quando
    if idade > LIMITE:
        return f"evento de {hora_brt(quando.isoformat())}, há {int(idade.total_seconds() // 60)} min (o limite é 1 h)"
    return None


def barrada(evento_em: datetime | str | None, origem: str, para: str = "", agora: datetime | None = None) -> str | None:
    """`motivo`, e o registro do que a trava segurou (o log da API diz o que não saiu e por quê)."""
    m = motivo(evento_em, agora)
    if m:
        _log.warning("trava de horário: %s para %s NÃO saiu (%s)", origem, para or "—", m)
    return m


def proativa(origem: str | None) -> bool:
    """A origem é de um aviso (o sistema fala primeiro), não a resposta a uma mensagem da pessoa."""
    return bool(origem) and origem.split(":", 1)[0] in PROATIVAS
