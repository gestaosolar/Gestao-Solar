"""O bot manda um E-MAIL a pedido da pessoa, pelo WhatsApp (o dono, 02/01/2027: "quero que o bot tenha poder de enviar
email por pedido do whats, ele já tem tudo").

⛔ Sai SEMPRE pela conta de e-mail DA PESSOA, a que ela ligou no meuPlano (Minha conta › E-mail), com o token dela: o
endereço dela no remetente e a assinatura dela. Nunca pela caixa do sistema (o dono, 02/01/2027: "ele falou que ia
enviar com meu email e saiu com o bot@gestao.solar e foi pro lixo eletrônico"). Sem conta ligada lá, não há proposta: o
bot diz como ligar. Só com o Sim: o resumo do SISTEMA mostra de qual endereço sai, os destinatários, o assunto, o texto
inteiro e os anexos (os arquivos mandados no chat nos últimos 30 min). Só a equipe da O&M (gerente e técnico),
`POR_DIA` envios por pessoa. O agendado ("todo dia às 8h, por e-mail") é a automação (`criar_automacao`), que sai pela
caixa do sistema.
"""
from __future__ import annotations

import asyncio
import re
import unicodedata
from datetime import date
from email.utils import parseaddr

import httpx
from sqlalchemy import select

from app.clients import whatsapp
from app.models.user import Perfil, User
from app.services import assistente_fotos as fotos
from app.services import assistente_helper as helper
from app.services.assistente_geracao import Recusa
from app.services.integracoes import detalhe_do_upstream
from app.services.vinculos import SemConexao, cliente_meuplano

PRAZO_S = 600
PERFIS = (Perfil.GESTOR_EMPRESA, Perfil.TECNICO)
DESTINATARIOS = 10
#: os tetos do meuPlano: 300 letras no assunto e 10 MB por anexo; a soma é a nossa (em base64 crescem um terço)
TETO_DO_ASSUNTO = 300
TETO_DO_ANEXO = 10 * 1024 * 1024
TETO_DOS_ANEXOS = 18 * 1024 * 1024
#: ponytail: a conta mora na memória do processo e zera no deploy; se virar abuso, contar no banco
POR_DIA = 30
_ENVIADOS: dict[tuple[int, date], int] = {}
#: as frases do meuPlano (`mailer.friendly_smtp_error`) para a falha ANTES de o servidor de e-mail receber a mensagem.
#: As de rede são o DNS da KingHost, que oscila (02/01/2027): nada saiu, então tentar de novo não manda em dobro.
_SEM_REDE = ("Rede indisponível", "Servidor SMTP não encontrado")
_NAO_SAIU = (*_SEM_REDE, "Login recusado", "Erro de SSL")
TENTATIVAS = 4
ESPERA_S = 3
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
    if len(assunto) > TETO_DO_ASSUNTO:
        return {"erro": f"O assunto passa de {TETO_DO_ASSUNTO} letras: proponha um curto."}
    if _ENVIADOS.get((user.id, date.today()), 0) >= POR_DIA:
        return {"erro": f"Esta pessoa já mandou {POR_DIA} e-mails pelo bot hoje, que é o teto do dia. Diga isso a ela."}
    anexos = fotos.recebidas(ctx.telefone, com_arquivos=True) if a.get("anexar") else []
    if a.get("anexar") and not anexos:
        return {"erro": "Não há arquivo recebido no chat para anexar (eles ficam guardados 30 min): peça que ela mande "
                        "o arquivo de novo, ou mande o e-mail sem anexo se ela preferir."}
    try:
        mp = cliente_meuplano(ctx.db, user.id, so_proprio=True)
        ctx.db.commit()
        conta = await mp.conta_de_email()
    except SemConexao as e:
        return {"erro": f"Nada foi enviado. O e-mail sai pela conta da pessoa no meuPlano, e falta a ligação: {e}"}
    except httpx.HTTPError as e:
        if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 403:
            return {"erro": "Nada foi enviado. O perfil desta pessoa no meuPlano não tem acesso ao E-mail de lá: quem "
                            "administra o meuPlano libera."}
        return {"erro": "Nada foi enviado. Não consegui ler a conta de e-mail da pessoa no meuPlano agora: peça para "
                        "tentar de novo daqui a pouco."}
    meu = conta.get("from_addr") if conta.get("configured") else None
    if not meu:
        return {"erro": "Nada foi enviado. O e-mail sai pela conta da própria pessoa, e ela ainda não ligou a dela: no "
                        "meuPlano, em Minha conta › E-mail, uma vez só. Diga isso a ela; não ofereça outro remetente."}
    linhas = [f"De: {meu}", f"Assunto: {assunto}", f"Texto:\n{texto}"]
    if anexos:
        linhas.append(f"Anexos ({len(anexos)}): " + ", ".join(_rotulo_do_anexo(f) for f in anexos))

    async def executar(db, user, telefone: str) -> str:
        arquivos, total = [], 0
        for i, f in enumerate(anexos, 1):
            try:
                conteudo, tipo = await whatsapp.baixar_midia(f["id"])
            except whatsapp.GatewayIndisponivel as exc:
                return f"❌ Não enviei: não consegui baixar {_rotulo_do_anexo(f)} do WhatsApp ({exc}). Mande o arquivo de novo."
            if len(conteudo) > TETO_DO_ANEXO:
                return (f"❌ Não enviei: {_rotulo_do_anexo(f)} passa de {TETO_DO_ANEXO // 1024 // 1024} MB, o teto de cada "
                        "anexo. Mande o link dele.")
            total += len(conteudo)
            arquivos.append((_nome_do_anexo(f, i, tipo), conteudo, tipo))
        if total > TETO_DOS_ANEXOS:
            soma = f"{total / 1024 / 1024:.1f}".replace(".", ",")
            return (f"❌ Não enviei: os anexos somam {soma} MB e o teto do e-mail é "
                    f"{TETO_DOS_ANEXOS // 1024 // 1024} MB. Mande menos arquivos, ou o link deles.")
        para = ", ".join(enderecos)
        try:
            mp = cliente_meuplano(db, user.id, so_proprio=True)
            db.commit()
            if (await mp.conta_de_email()).get("from_addr") != meu:      # trocou a conta enquanto esperava o Sim
                return f"❌ Não enviei: a sua conta de e-mail no meuPlano não é mais {meu}. Peça de novo."
            for falta in range(TENTATIVAS - 1, -1, -1):
                try:
                    r = await mp.enviar_email(enderecos, assunto, texto, arquivos)
                    break
                except httpx.HTTPStatusError as e:
                    if not falta or not any(x in (detalhe_do_upstream(e.response) or "") for x in _SEM_REDE):
                        raise
                await asyncio.sleep(ESPERA_S)
        except SemConexao as e:
            return f"❌ O e-mail para {para} NÃO saiu: {e}"
        except httpx.ConnectError:
            return f"❌ O e-mail para {para} NÃO saiu: o meuPlano não respondeu."
        except httpx.HTTPError as e:
            resposta = getattr(e, "response", None) if isinstance(e, httpx.HTTPStatusError) else None
            motivo = (detalhe_do_upstream(resposta) if resposta is not None else None) or "o meuPlano não confirmou"
            if resposta is not None and (resposta.status_code < 500 or any(x in motivo for x in _NAO_SAIU)):
                return f"❌ O e-mail para {para} NÃO saiu: {motivo}"
            return (f"⚠️ Não tive a confirmação do envio para {para}: {motivo}. O e-mail PODE ter saído: confira nos "
                    "Enviados antes de mandar de novo.")
        _ENVIADOS[(user.id, date.today())] = _ENVIADOS.get((user.id, date.today()), 0) + 1
        return (f"✅ E-mail enviado de {r.get('from_addr') or meu} para {para}. Assunto: {assunto}."
                + (f" Anexos: {len(arquivos)}." if arquivos else ""))

    return helper.propor(ctx, f"Enviar e-mail para {', '.join(enderecos)}", PRAZO_S, executar, linhas, parte=None,
                         confirmacao="sim")


FERRAMENTAS = {"enviar_email": (enviar_email, FERRAMENTA)}
