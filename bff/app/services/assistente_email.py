"""O bot manda um E-MAIL a pedido da pessoa, pelo WhatsApp (o dono, 02/01/2027: "quero que o bot tenha poder de enviar
email por pedido do whats, ele já tem tudo").

Sai pela caixa do sistema (`GS_SMTP_*`, a mesma da Central e das automações), e só com o Sim: o resumo do SISTEMA
mostra os destinatários, o assunto, o texto inteiro e os anexos (os arquivos que a pessoa mandou no chat nos últimos
30 min: foto, vídeo, PDF). O e-mail leva o nome de quem pediu, e a resposta vai para o e-mail DELA do cadastro
(`Reply-To`); sem e-mail no cadastro, o resumo diz que a resposta cai na caixa do sistema, que ninguém lê. Só a equipe
da O&M (gerente e técnico), `POR_DIA` envios por pessoa. O agendado ("todo dia às 8h, por e-mail") é a automação
(`criar_automacao`), não esta ferramenta.
"""
from __future__ import annotations

import re
import unicodedata
import uuid
from datetime import date
from email.utils import parseaddr

from sqlalchemy import select

from app.clients import whatsapp
from app.models.user import Perfil, User
from app.services import assistente_fotos as fotos
from app.services import assistente_helper as helper
from app.services.assistente_geracao import Recusa

PRAZO_S = 600
PERFIS = (Perfil.GESTOR_EMPRESA, Perfil.TECNICO)
DESTINATARIOS = 10
#: o que cabe num e-mail, somados os anexos (em base64 crescem um terço; as caixas costumam aceitar 25 MB)
TETO_DOS_ANEXOS = 18 * 1024 * 1024
#: ponytail: a conta mora na memória do processo e zera no deploy; se virar abuso, contar no banco
POR_DIA = 30
_ENVIADOS: dict[tuple[int, date], int] = {}
_EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")

FERRAMENTA = {"type": "function", "function": {
    "name": "enviar_email",
    "description": (
        "Manda um E-MAIL agora, a pedido da pessoa ('manda um e-mail para fulano@x.com avisando que a visita é amanhã', "
        "'envia esse PDF por e-mail para o cliente'). `para`: os endereços COMO A PESSOA DISSE (nunca invente nem "
        "complete um endereço; o nome de um colega da empresa também serve, o sistema acha o e-mail dele; se faltar o "
        "endereço, pergunte). `assunto`: curto; se ela não disse, escreva um de poucas palavras. `texto`: o corpo "
        "pronto, em português claro, só com o que ela pediu para dizer (sem inventar fato, número, prazo ou promessa). "
        "`anexar`: true quando ela quer mandar junto os arquivos que enviou no chat (foto, vídeo, PDF). O sistema "
        "mostra o resumo inteiro e só envia com o Sim; escreva só uma linha. Para e-mail em HORÁRIO marcado ou que se "
        "repete, use criar_automacao, não esta."),
    "parameters": {"type": "object", "required": ["para", "assunto", "texto"], "properties": {
        "para": {"type": "array", "items": {"type": "string"},
                 "description": "endereços de e-mail, ou o nome de um colega da empresa"},
        "assunto": {"type": "string"},
        "texto": {"type": "string", "description": "o corpo do e-mail, pronto"},
        "anexar": {"type": "boolean", "description": "mandar junto os arquivos que a pessoa enviou no chat"},
    }}}}


def permitidas(user: User) -> list[str]:
    return list(FERRAMENTAS) if user.perfil in PERFIS else []


def _n(t) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", str(t or "").lower()) if unicodedata.category(c) != "Mn")


def _enderecos(db, user: User, ditos: list) -> tuple[list[str], str | None]:
    """Os endereços, na ordem em que ela disse; o nome de um colega da MESMA empresa vira o e-mail dele. O segundo
    valor é o que falta perguntar."""
    saida: list[str] = []
    for dito in ditos:
        dito = str(dito or "").strip().strip(",;")
        if not dito:
            continue
        if "@" in dito:
            endereco = parseaddr(dito)[1] or dito
            if not _EMAIL.match(endereco):
                return [], f"«{dito}» não é um endereço de e-mail válido: peça o endereço certo."
        else:
            alvo = _n(dito)
            colegas = [u for u in db.scalars(select(User).where(
                User.empresa_id == user.empresa_id, User.ativo.is_(True), User.email.is_not(None)))
                if user.empresa_id is not None and u.email and (alvo in _n(u.nome) or alvo == _n(u.apelido))]
            if len(colegas) != 1:
                return [], (f"Não achei o e-mail de «{dito}» entre os colegas da empresa: peça o endereço."
                            if not colegas else
                            f"Mais de um colega casa com «{dito}» ({', '.join(u.nome for u in colegas)}): pergunte qual.")
            endereco = colegas[0].email.strip()
        if endereco.lower() not in (e.lower() for e in saida):
            saida.append(endereco)
    if not saida:
        return [], "Falta o destinatário: pergunte para qual e-mail mandar."
    if len(saida) > DESTINATARIOS:
        return [], f"São {len(saida)} destinatários; o teto é {DESTINATARIOS} por e-mail. Peça para dividir."
    return saida, None


def _nome_do_anexo(f: dict, i: int, tipo: str | None) -> str:
    if f.get("doc"):
        return " ".join(str(f["doc"]).split())             # quebra de linha no nome estouraria o cabeçalho do anexo
    ext = (tipo or "").split("/")[-1].split(";")[0].strip() or ("mp4" if f.get("video") else "jpg")
    return f"{'video' if f.get('video') else 'foto'}-{i}.{'jpg' if ext == 'jpeg' else ext}"


def _rotulo_do_anexo(f: dict) -> str:
    return str(f["doc"]) if f.get("doc") else ("um vídeo" if f.get("video") else "uma foto")


async def enviar_email(ctx, a: dict) -> dict:
    user = ctx.user
    if getattr(ctx, "automacao", False):
        raise Recusa("E-mail a pedido só sai na conversa, com o Sim da pessoa. A automação manda pelo canal dela.")
    if user.perfil not in PERFIS:
        raise Recusa("Mandar e-mail pelo bot é da equipe da O&M.")
    enderecos, falta = _enderecos(ctx.db, user, a.get("para") if isinstance(a.get("para"), list) else [a.get("para")])
    if falta:
        return {"erro": falta}
    assunto = " ".join(str(a.get("assunto") or "").split())
    texto = str(a.get("texto") or "").strip()
    if not assunto or not texto:
        return {"erro": "Falta o assunto ou o texto do e-mail: pergunte o que ela quer dizer."}
    if _ENVIADOS.get((user.id, date.today()), 0) >= POR_DIA:
        return {"erro": f"Esta pessoa já mandou {POR_DIA} e-mails pelo bot hoje, que é o teto do dia. Diga isso a ela."}
    anexos = fotos.recebidas(ctx.telefone, com_arquivos=True) if a.get("anexar") else []
    if a.get("anexar") and not anexos:
        return {"erro": "Não há arquivo recebido no chat para anexar (eles ficam guardados 30 min): peça que ela mande "
                        "o arquivo de novo, ou mande o e-mail sem anexo se ela preferir."}
    meu = (user.email or "").strip() or None
    linhas = [f"Assunto: {assunto}", f"Texto:\n{texto}"]
    if anexos:
        linhas.append(f"Anexos ({len(anexos)}): " + ", ".join(_rotulo_do_anexo(f) for f in anexos))
    linhas.append(f"Vai com o seu nome ({user.nome}); a resposta chega no seu e-mail, {meu}." if meu else
                  f"Vai com o seu nome ({user.nome}). Você não tem e-mail no cadastro: se responderem, a resposta cai na "
                  "caixa do sistema, que ninguém lê.")

    async def executar(db, user, telefone: str) -> str:
        from app.services.central.canais import mandar_email
        from app.services.empresas import por_id
        arquivos, total = [], 0
        for i, f in enumerate(anexos, 1):
            try:
                conteudo, tipo = await whatsapp.baixar_midia(f["id"])
            except whatsapp.GatewayIndisponivel as exc:
                return f"❌ Não enviei: não consegui baixar {_rotulo_do_anexo(f)} do WhatsApp ({exc}). Mande o arquivo de novo."
            total += len(conteudo)
            arquivos.append((_nome_do_anexo(f, i, tipo), conteudo, tipo))
        if total > TETO_DOS_ANEXOS:
            soma = f"{total / 1024 / 1024:.1f}".replace(".", ",")
            return (f"❌ Não enviei: os anexos somam {soma} MB e o teto do e-mail é "
                    f"{TETO_DOS_ANEXOS // 1024 // 1024} MB. Mande menos arquivos, ou o link deles.")
        empresa = por_id(db, user.empresa_id) if user.empresa_id else None
        rodape = f"Enviado por {user.nome}" + (f", {empresa.nome}," if empresa else "") + " pelo assistente do Gestão Solar."
        r = await mandar_email(enderecos, assunto, f"{texto}\n\n-- \n{rodape}", f"bot.{user.id}.{uuid.uuid4().hex}",
                               responder_para=meu, de_nome=f"{user.nome} (Gestão Solar)", anexos=arquivos)
        para = ", ".join(enderecos)
        if r.resultado == "aceita":
            _ENVIADOS[(user.id, date.today())] = _ENVIADOS.get((user.id, date.today()), 0) + 1
            return (f"✅ E-mail enviado para {para}. Assunto: {assunto}."
                    + (f" Anexos: {len(arquivos)}." if arquivos else ""))
        if r.resultado == "incerta":
            return (f"⚠️ O servidor de e-mail caiu no meio do envio para {para}: o e-mail PODE ter saído ({r.erro}). "
                    "Confira com o destinatário antes de mandar de novo.")
        return f"❌ O e-mail para {para} NÃO saiu: {r.erro}."

    return helper.propor(ctx, f"Enviar e-mail para {', '.join(enderecos)}", PRAZO_S, executar, linhas, parte=None,
                         confirmacao="sim")


FERRAMENTAS = {"enviar_email": (enviar_email, FERRAMENTA)}
