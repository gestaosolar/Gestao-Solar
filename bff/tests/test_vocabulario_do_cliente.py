"""O cliente nunca lê o nome do produto que está por trás.

O dono pediu o portal com uma frase que decide isto: *"em vez de o cliente acessar meuWatt
e meuPlano, ele vai acessar o Gestão Solar e vai ter tudo o que precisa"*. Um portal só —
e quem entra nele não deve descobrir, por uma mensagem de erro, que existem dois outros
sistemas com nome próprio. O nome também não ajuda: o cliente não tem conta neles nem a
quem cobrar por eles; o que ele precisa saber é qual SERVIÇO está indisponível.

O caso real que trouxe esta regra para cá: na integração do portal (04/09/2026), a tela de
Ordens registrou que uma usina sem vínculo respondia *"Esta usina não está ligada ao
meuPlano."* — e o portal mostra a frase do servidor como ela vem, de propósito, porque
reescrever motivo de erro na tela esconde a causa. Quer dizer: quem conserta é o BFF, e
uma regra que só vive no revisor volta na primeira rota nova.

A régua:

- rotas do CLIENTE (`/api/v1/*`) — a ponte é nomeada pelo serviço: "monitoramento",
  "manutenção" (constantes `MONITORAMENTO` e `MANUTENCAO` em `manutencao.py`);
- rotas do GESTOR (`/api/painel/*`) — os nomes ficam, e devem ficar: o diagnóstico existe
  justamente para dizer em QUAL produto falta o vínculo.

Este teste lê o texto que vai para a resposta, não o código-fonte inteiro: comentários não
existem na árvore sintática, e docstrings são descartadas de propósito. Explicar de onde
vem o dado é obrigação de quem mantém o arquivo — o que não pode é a explicação viajar
para a tela.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

V1 = Path(__file__).resolve().parents[1] / "app" / "api" / "v1"

#: Só o painel do gestor. Todo o resto de `app/api/v1` é lido por cliente.
# `empresa.py` é o portão do GERENTE da empresa de O&M, e ali o nome do produto é a
# informação: ele cola o token de cada um em Conexões e escolhe, em Vínculos, qual empresa
# do meuWatt e qual do meuPlano é a dele. "Monitoramento" deixaria a tela pedindo para
# escolher entre duas listas sem dizer de onde cada uma veio.
#
# `painel_empresas.py` esteve aqui por algumas horas, em 28/09/2026, quando a tela de casar
# empresas morava no painel. Ela mudou de lado — quem tem token é a empresa, não a
# plataforma — e com ela foi embora a única razão de o painel nomear produto ali.
#
# `painel.py` saiu pelo mesmo motivo em 23/10/2026: a plataforma deixou de ter token ("adm
# não tem token", regra do dono), e com as pontes dela foi embora o que ele nomeava.
DO_GESTOR = {"painel_clientes.py", "empresa.py", "empresa_dispositivos.py"}

#: A exceção, com o motivo — não uma lista para onde empurrar o que der trabalho.
#:
#: `billing.py` emite a FATURA do cliente, e ali `produto_nome` é a linha da cobrança. O
#: nome na fatura tem de ser o mesmo do contrato que ele assinou: trocar por "Monitoramento"
#: deixaria o cliente sem conseguir conciliar o que paga com o que contratou — e o campo
#: vizinho `fornece` já diz, na língua dele, o que aquilo entrega ("Monitoramento da
#: geração"). Renomear produto em fatura é decisão comercial, não de tela.
#:
#: `meuwatt_webhook.py` não é lido por pessoa nenhuma: quem chama é o SERVIDOR do meuWatt (o aviso de parada
#: confirmada), e o nome do produto é o endereço que se configura lá.
#:
#: `interno_sistemas.py` (a porta dos sistemas da família, Plano Casa GS) também só responde ao SERVIDOR de cada sistema;
#: a frase volta à tela daquele sistema, onde o nome é o dele mesmo ("entre no meuWatt pelo GS"), ou diz à equipe da O&M
#: onde mora o mapa. O dono de usina nunca a lê no GS. `interno_mapa_itens.py` (os itens do mapa, fase 2 do mapa novo) é a
#: mesma porta: quem chama é o servidor do TermoVision, e a frase ("o meuWatt não respondeu") vai à tela dele.
#: `interno_dispositivos.py` (o índice de dispositivos, pela porta da máquina) nem pessoa tem: só a chave do sistema, e a
#: frase ("por enquanto, só do meuWatt") vai ao log do servidor que chamou. `interno_caixa.py` (a caixa pessoal do
#: WhatsApp, 01/12/2026) só abre ao servidor do help-desk, e o nome aparece na conferência de quem chama, não numa frase.
#:
#: E uma exceção que mora FORA desta varredura (que só lê `app/api/v1`), escrita aqui para não passar escondida: a lista
#: dos sistemas do login único (`services/login_externo.SISTEMAS`, Plano Casa GS de 24/11/2026) chega ao cliente como o
#: nome dos botões "Entrar com o GS" / "Abrir o …". Ali o nome é o DESTINO, o sistema em que a pessoa vai cair, com a
#: marca dele; as recusas da entrada só nomeiam esse destino.
#: `app_meuwatt.py` (14/12/2026) só responde ao APP GS meuWatt: quem lê já está DENTRO do meuWatt, e a frase diz qual
#: sessão venceu ou qual conta falta ligar.
#: `interno_meuplano_whats.py` (14/12/2026: o meuPlano pede ao bot um WhatsApp para a pessoa) é a mesma porta da máquina:
#: só o SERVIDOR do meuPlano chama, e o nome do produto está no endereço da rota, na origem do envio e no log do
#: servidor. O `motivo` que volta ("Sem celular cadastrado no Gestão Solar.") não o nomeia.
COM_MOTIVO = {"app_meuwatt.py", "billing.py", "meuwatt_webhook.py", "interno_sistemas.py", "interno_mapa_itens.py",
              "interno_dispositivos.py", "interno_caixa.py", "interno_meuplano_whats.py"}

PRODUTOS = ("meuwatt", "meuplano")


def _modulos_do_cliente() -> list[Path]:
    fora = DO_GESTOR | COM_MOTIVO | {"__init__.py"}
    return sorted(p for p in V1.glob("*.py") if p.name not in fora)


def _docstrings(arvore: ast.AST) -> set[int]:
    """Os `id()` dos nós de texto que são documentação, e não resposta."""
    ids: set[int] = set()
    for no in ast.walk(arvore):
        if isinstance(no, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            corpo = getattr(no, "body", None)
            if corpo and isinstance(corpo[0], ast.Expr) and isinstance(corpo[0].value, ast.Constant):
                if isinstance(corpo[0].value.value, str):
                    ids.add(id(corpo[0].value))
    return ids


def _textos_que_saem(arquivo: Path) -> list[tuple[int, str]]:
    """Todo texto do módulo que pode chegar à resposta: literais e pedaços de f-string."""
    arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
    docs = _docstrings(arvore)
    achados: list[tuple[int, str]] = []
    for no in ast.walk(arvore):
        if isinstance(no, ast.Constant) and isinstance(no.value, str) and id(no) not in docs:
            achados.append((no.lineno, no.value))
    return achados


@pytest.mark.parametrize("arquivo", _modulos_do_cliente(), ids=lambda p: p.name)
def test_o_cliente_nunca_le_o_nome_do_produto(arquivo: Path) -> None:
    culpados = [
        f"{arquivo.name}:{linha}  {texto[:90]}"
        for linha, texto in _textos_que_saem(arquivo)
        if any(p in texto.lower() for p in PRODUTOS)
    ]
    assert not culpados, (
        "Texto de resposta nomeando o produto de origem numa rota de cliente:\n  "
        + "\n  ".join(culpados)
        + "\n\nUse o nome do SERVIÇO (MONITORAMENTO / MANUTENCAO, em manutencao.py). "
        "Se a explicação for para quem mantém o código, ela é comentário ou docstring."
    )


def test_o_painel_do_gestor_continua_nomeando_os_produtos() -> None:
    """A régua acima não pode ter apagado o diagnóstico do gestor.

    Sem este teste, "tirar o nome do produto" viraria uma limpeza geral e o painel — cuja
    única função naquela tela é dizer em qual produto falta o vínculo — ficaria dizendo
    "algum sistema não respondeu", que não conserta nada.
    """
    nomeiam = set()
    for nome_do_arquivo in DO_GESTOR:
        arquivo = V1 / nome_do_arquivo
        if any(p in t.lower() for _, t in _textos_que_saem(arquivo) for p in PRODUTOS):
            nomeiam.add(nome_do_arquivo)
            continue
        # Nomear pela FONTE ÚNICA também conta, e é melhor do que o literal: `NOME[produto]`
        # (`core/tokens_produto`) devolve "meuWatt"/"meuPlano" com a mesma grafia em todo
        # lugar. Exigir a string crua empurraria o código de volta para a cópia — e foi
        # justamente ao trocar o literal pela fonte que este teste reprovou, em 28/09/2026,
        # num arquivo que continuava dizendo o nome do produto na tela.
        if "NOME[" in arquivo.read_text(encoding="utf-8"):
            nomeiam.add(nome_do_arquivo)

    assert nomeiam == DO_GESTOR, f"O painel deixou de nomear os produtos: falta {DO_GESTOR - nomeiam}"


def test_o_teste_reprova_quando_o_nome_volta(tmp_path: Path) -> None:
    """Prova que a guarda acima morde — um gate que nunca reprova não guarda nada."""
    falso = tmp_path / "rota_nova.py"
    falso.write_text(
        '"""Docstring pode falar de meuPlano à vontade."""\n'
        "# comentário sobre o meuWatt também\n"
        'def f():\n'
        '    raise HTTPException(404, "Esta usina não está ligada ao meuPlano.")\n',
        encoding="utf-8",
    )
    achados = [t for _, t in _textos_que_saem(falso) if any(p in t.lower() for p in PRODUTOS)]
    assert achados == ["Esta usina não está ligada ao meuPlano."]
