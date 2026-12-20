"""O aviso do serviço de faturas (o push «comprovante recebido») aparece na tela de Notificações do aplicativo: o push
abre o app, e sem isso a pessoa não acha em lugar nenhum o que ele dizia."""

import asyncio

from app.api.v1 import notifications
from app.clients import minhafatura


def _lista(db, usuario):
    return asyncio.run(notifications.minhas_notificacoes(db=db, usuario=usuario))


def test_o_aviso_do_comprovante_aparece_e_pede_providencia(db, administrador, monkeypatch):
    async def avisos(pessoa):
        assert pessoa["gs"]["apelido"] == administrador.apelido
        return [{"id": 7, "em": "2026-12-20T19:03:03+00:00", "titulo": "Comprovante de pagamento", "texto": "Comprovante de Fulano: falta confirmar.",
                 "link": "https://fatura.gestao.solar/funil", "saiu": "push em 1 aparelho(s)", "empresa": None}]

    monkeypatch.setattr(minhafatura, "configurado", lambda: True)
    monkeypatch.setattr(minhafatura, "avisos", avisos)
    r = _lista(db, administrador)
    assert [(n.id, n.grupo, n.titulo, n.resumo) for n in r.notificacoes] == [("mf-7", "acao", "Comprovante de pagamento", "Comprovante de Fulano: falta confirmar.")]
    assert r.acoes == 1 and r.aviso is None


def test_o_servico_fora_do_ar_vira_aviso_e_nao_derruba_a_tela(db, administrador, monkeypatch):
    async def avisos(pessoa):
        raise RuntimeError("fora")

    monkeypatch.setattr(minhafatura, "configurado", lambda: True)
    monkeypatch.setattr(minhafatura, "avisos", avisos)
    r = _lista(db, administrador)
    assert r.notificacoes == [] and "avisos das faturas" in r.aviso
