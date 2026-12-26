"""O aviso de STRING PARADA, por push (o dono, 26/12/2026: "se uma string para zero e as demais não, então não é sol,
é parada"). O meuWatt julga (`strings/losses`, `open_stops`); daqui sai o toque, uma vez por parada."""

from datetime import UTC, datetime, timedelta

from app.services import avisos

AGORA = datetime.now(UTC)


def _iso(minutos_atras: float) -> str:
    return (AGORA - timedelta(minutes=minutos_atras)).isoformat()


def _parada(**extra):
    return {"stop_id": "21:5:2026-12-26T10:15:00+00:00", "inverter_id": 130, "inverter": "INV21", "string_number": 5,
            "tag": "1S05", "since": _iso(120), "last_seen_at": _iso(15), "loss_kwh": 12.34, **extra}


def test_aviso_com_inversor_string_desde_perda_e_rota():
    [(chave, titulo, corpo, dados, evento)] = avisos.avisos_de_string(
        9, "Pereiras", "pereiras", {"open_stops": [_parada()]}, AGORA)
    assert chave == "9:string:21:5:2026-12-26T10:15:00+00:00"
    assert titulo == "Pereiras · string parada"
    assert corpo.startswith("INV21 · string 1S05 sem corrente desde ") and "Perda até agora: 12 kWh." in corpo
    assert dados == {"tipo": "string_parada", "usina_id": 9, "rota": "/mw/usina?slug=pereiras",
                     "aviso": chave}
    assert evento is not None and AGORA - evento < timedelta(minutes=20)   # a última vez vista parada, não o início


def test_sem_perda_sabida_nunca_vira_zero():
    [(_, _, corpo, _, _)] = avisos.avisos_de_string(9, "P", "p", {"open_stops": [_parada(loss_kwh=None)]}, AGORA)
    assert "0 kWh" not in corpo and "sem conta" in corpo


def test_parada_velha_ou_resposta_estranha_nao_avisa():
    assert avisos.avisos_de_string(9, "P", "p", {"open_stops": [_parada(since=_iso(80 * 60))]}, AGORA) == []
    assert avisos.avisos_de_string(9, "P", "p", None, AGORA) == []
    assert avisos.avisos_de_string(9, "P", "p", {"open_stops": [{"tag": "x"}]}, AGORA) == []
