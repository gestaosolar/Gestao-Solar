/**
 * "Entrar com o Gestão Solar" nos produtos que só recebem o login (meuGuarda, TermoVision): a entrada ÚNICA, para
 * qualquer conta. Pedidos do dono, 11/11/2026 ("no final é tudo o mesmo login: a tela principal deve aceitar todos").
 *
 * O produto manda o navegador para `gestao.solar/entrar/<produto>?volta=<endereço dele>`.
 * - Com a sessão do portal (dono de usina): o BFF assina quem é a pessoa e o navegador segue para a `volta`.
 * - Sem sessão: o apelido e a senha do GS de QUALQUER conta (equipe da O&M, dono de usina, plataforma), UMA vez
 *   (`POST /api/sessao/<produto>/com-senha`). A resposta traz a sessão de ENTRADA, guardada aqui (`gs_entrada`): ela só
 *   gera as asserções dos produtos (nenhuma tela do GS a aceita), dura 30 dias e se renova a cada uso. Assim a pessoa
 *   não digita a senha de novo ("não quero fazer login, já estou autenticado via Gestão", o dono, 12/11/2026).
 * Nos dois, a asserção vai no fragmento, e a `volta` só pode ser do produto: quem confere é o BFF.
 *
 * Desde 24/11/2026 ("Plano Casa GS": GS é o pai) a entrada é dos QUATRO sistemas (meuWatt, meuPlano, meuGuarda e
 * TermoVision), entra-se pelo login OU pelo e-mail, e há a JANELINHA: o sistema abre esta página com `&janela=1`
 * (`window.open`) e, em vez de navegar, ela entrega o passe à página que a abriu (`postMessage` só para a origem da
 * `volta`, que o BFF já conferiu) e fecha. Sem a página que abriu (janela bloqueada, link aberto direto), segue como
 * sempre: navega para a `volta`. O contrato está em `docs/CONTRATO_PASSE.md`.
 *
 * Desde 01/12/2026 ("se eu estiver logado no gestão solar, quando eu entrar em qualquer produto é para entrar
 * automaticamente") o login de QUALQUER portão (oem, adm, portal) deixa o cookie de entrada, e esta página o tenta antes
 * de pedir a senha. Com `&silencioso=1` (o produto manda aqui sozinho ao abrir a tela de entrar dele) ela nunca mostra o
 * formulário: sem sessão no GS, volta ao produto com `#gs=sem_sessao`, e ele mostra a tela de entrar de sempre.
 */

import axios from 'axios'
import { useEffect, useState, type FormEvent } from 'react'
import { useLocation, useParams } from 'react-router-dom'

import { Aviso, Erro } from '@/components/base'
import { LockupGS } from '@/components/marca'
import { api, mensagemDeErro } from '@/lib/api'
import { useAuth } from '@/store/auth'

const NOME: Record<string, string> = {
  meuwatt: 'meuWatt',
  meuplano: 'meuPlano',
  meuguarda: 'meuGuarda',
  termovision: 'TermoVision',
  minhafatura: 'minhaFatura',
  // a ida silenciosa do helper (contrato do passe §2c, item 4): o passe dele é o do meuWatt (`api/v1/sessao.py`)
  helper: 'helper',
}
const CHAVE = 'gs_entrada'

type DuasEtapas = { desafio: string; cadastrar: boolean; qr: string | null; segredo: string | null; otpauth: string | null }
type Resposta = { url: string; entrada?: string | null; duas_etapas?: DuasEtapas | null; trocar_senha?: boolean }

/** Na janelinha, o passe vai à página que a abriu (só à origem da `volta`) e a janela fecha; fora dela, navega. */
export function seguir(
  url: string,
  produto: string,
  janela: boolean,
  ir: (u: string) => void = (u) => window.location.replace(u),
) {
  if (janela && window.opener) {
    try {
      const destino = new URL(url)
      const assercao = new URLSearchParams(destino.hash.slice(1)).get('assercao')
      if (assercao) {
        window.opener.postMessage({ tipo: 'gs-passe', produto, assercao }, destino.origin)
        window.close()
        return
      }
    } catch {
      /* endereço estranho: segue pela navegação, que o BFF já conferiu */
    }
  }
  ir(url)
}

/** O modo silencioso sem sessão no GS: de volta ao produto, que mostra a tela de entrar dele. */
export function semSessao(volta: string, ir: (u: string) => void = (u) => window.location.replace(u)) {
  if (!volta) return
  ir(`${volta.split('#')[0]}#gs=sem_sessao`)
}

function lerEntrada(): string | null {
  try {
    return localStorage.getItem(CHAVE)
  } catch {
    return null
  }
}

function gravarEntrada(token: string | null | undefined) {
  try {
    if (token) localStorage.setItem(CHAVE, token)
    else localStorage.removeItem(CHAVE)
  } catch {
    /* sem armazenamento: a senha é pedida de novo da próxima vez */
  }
}

export default function EntrarNoProduto() {
  const local = useLocation()
  const { produto = '' } = useParams()
  // `&trocar=1` (o produto manda depois de um "sair" de propósito, ou em "entrar com outra conta"): a sessão guardada
  // aqui é encerrada e o formulário aparece, em vez de entrar sozinho com a conta de antes (13/12/2026, o dono no minhaFatura)
  const outraConta = new URLSearchParams(local.search).get('trocar') === '1'
  const tokenDoPortal = useAuth((s) => s.token)
  const token = outraConta ? null : tokenDoPortal
  // a sessão do portal (dono de usina) ou, sem ela, a de ENTRADA guardada aqui
  const [entrada, setEntrada] = useState(() => (outraConta ? null : lerEntrada()))
  const busca = new URLSearchParams(local.search)
  const volta = busca.get('volta') ?? ''
  const janela = busca.get('janela') === '1'
  const silencioso = busca.get('silencioso') === '1'
  // sem sessão guardada, ainda há o cookie de entrada (o login do oem, do adm ou do portal): tenta antes do formulário
  const [peloCookie, setPeloCookie] = useState(!outraConta)
  useEffect(() => {
    if (!outraConta) return
    const guardada = lerEntrada()
    gravarEntrada(null)
    // encerra no servidor a sessão de entrada (a guardada e a do cookie); falhou a rede, o formulário aparece do mesmo jeito
    void api.post('/api/sessao/sair', null, { headers: guardada ? { Authorization: `Bearer ${guardada}` } : {}, withCredentials: true }).catch(() => {})
  }, [outraConta])
  const nome = NOME[produto]
  const [erro, setErro] = useState('')
  const [apelido, setApelido] = useState('')
  const [senha, setSenha] = useState('')
  const [entrando, setEntrando] = useState(false)
  // a conta usa a verificação em duas etapas: a senha está certa e falta o código
  const [pedido, setPedido] = useState<DuasEtapas | null>(null)
  const [codigo, setCodigo] = useState('')
  // a senha é a provisória: a pessoa cria a dela antes de entrar
  const [trocar, setTrocar] = useState(false)
  const [nova, setNova] = useState('')
  const [nova2, setNova2] = useState('')
  const caminho = `/api/sessao/${encodeURIComponent(produto)}`
  // A volta conferida ao abrir: endereço que não é do sistema nem mostra o formulário (a entrega confere de novo)
  const [voltaRuim, setVoltaRuim] = useState('')
  useEffect(() => {
    if (!nome) return
    api
      .get(`${caminho}/volta`, { params: { volta } })
      // só o "não é deste sistema" (400) esconde o formulário: a rede que falhou não tranca ninguém, e a entrega do
      // passe confere a volta de novo
      .catch((e) => {
        if (axios.isAxiosError(e) && e.response?.status === 400) setVoltaRuim(mensagemDeErro(e))
      })
  }, [caminho, nome, volta])

  useEffect(() => {
    if (!nome || voltaRuim) return
    if (!token && !entrada && !peloCookie) {
      if (silencioso) semSessao(volta)
      return
    }
    const cabecalho = token ? undefined : entrada ? { Authorization: `Bearer ${entrada}` } : {}
    api
      .post<Resposta>(caminho, { volta }, { headers: cabecalho, withCredentials: true })
      .then((r) => {
        if (r.data.entrada) gravarEntrada(r.data.entrada)
        seguir(r.data.url, produto, janela)
      })
      .catch((e) => {
        const status = (e as { response?: { status?: number } })?.response?.status
        if (!token && status === 401) {
          if (entrada) {
            gravarEntrada(null)                            // venceu ou foi recusada: tenta o cookie, depois a senha
            setEntrada(null)
          } else setPeloCookie(false)
          return
        }
        if (silencioso) return semSessao(volta)          // nunca prende quem só passou por aqui
        setErro(mensagemDeErro(e))
      })
  }, [caminho, nome, token, entrada, peloCookie, volta, produto, janela, silencioso, voltaRuim])

  async function enviar(e: FormEvent) {
    e.preventDefault()
    setErro('')
    setEntrando(true)
    try {
      const r = pedido
        ? await api.post<Resposta>(`${caminho}/com-senha/codigo`, { desafio: pedido.desafio, codigo, volta })
        : await api.post<Resposta>(`${caminho}/com-senha`, {
            apelido: apelido.trim(), senha, volta, ...(trocar ? { senha_nova: nova } : {}),
          })
      if (r.data.trocar_senha) {
        setTrocar(true)
        setEntrando(false)
        return
      }
      if (r.data.duas_etapas) {
        setPedido(r.data.duas_etapas)
        setCodigo('')
        setEntrando(false)
        return
      }
      gravarEntrada(r.data.entrada)
      seguir(r.data.url, produto, janela)
    } catch (x) {
      setErro(mensagemDeErro(x))
      setEntrando(false)
    }
  }

  if (voltaRuim) {
    return (
      <div className="grid min-h-screen place-items-center px-4">
        <div className="w-full max-w-sm">
          <Erro mensagem={voltaRuim} />
        </div>
      </div>
    )
  }
  if (!nome) {
    return (
      <div className="grid min-h-screen place-items-center px-4">
        <div className="w-full max-w-sm">
          <Erro mensagem="Este endereço de entrada não existe." />
        </div>
      </div>
    )
  }
  if (token || entrada || peloCookie || silencioso) {
    return (
      <div className="grid min-h-screen place-items-center px-4">
        <div className="w-full max-w-sm text-center">
          {erro ? <Erro mensagem={erro} /> : <p className="text-sm text-fraco">Abrindo o {nome}…</p>}
        </div>
      </div>
    )
  }
  return (
    <div className="grid min-h-screen place-items-center bg-fundo px-4">
      <div className="w-full max-w-sm">
        <LockupGS tamanho={40} />
        <h2 className="mt-6 text-[calc(22px_+_var(--passo-tipo))] font-semibold tracking-[-0.02em] text-forte">
          Entrar no {nome}
        </h2>
        <p className="mt-1 text-sm text-fraco">
          Com a sua conta do Gestão Solar: equipe da O&amp;M, dono de usina ou plataforma.
        </p>
        <form onSubmit={enviar} className="mt-6 flex flex-col gap-4">
          {erro ? (
            <div role="alert">
              <Aviso tom="parado">{erro}</Aviso>
            </div>
          ) : null}
          {pedido ? (
            <>
              {pedido.cadastrar ? (
                <div className="grid gap-3 text-sm text-corpo">
                  <p className="font-semibold text-forte">Verificação em duas etapas</p>
                  <p>
                    Esta conta passa a pedir, além da senha, um código do celular. Abra o Google Authenticator ou o
                    Microsoft Authenticator, toque em + e leia este QR:
                  </p>
                  {pedido.qr ? (
                    <img src={pedido.qr} alt="QR code para cadastrar o Gestão Solar no autenticador"
                         className="mx-auto h-48 w-48 rounded bg-white p-1" />
                  ) : null}
                  <p>
                    Sem câmera? Digite a chave no autenticador:{' '}
                    <span className="mono break-all text-forte">{pedido.segredo}</span>
                  </p>
                  {pedido.otpauth ? (
                    <a className="underline" href={pedido.otpauth}>
                      No celular: abrir direto no autenticador
                    </a>
                  ) : null}
                </div>
              ) : (
                <p className="text-sm text-corpo">Digite o código de 6 números do autenticador do seu celular.</p>
              )}
              <div>
                <label className="rotulo-campo" htmlFor="codigo">
                  Código do autenticador
                </label>
                <input
                  id="codigo"
                  className="campo"
                  value={codigo}
                  onChange={(e) => setCodigo(e.target.value.replace(/\D/g, '').slice(0, 6))}
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  placeholder="000000"
                  autoFocus
                  required
                />
              </div>
              <button type="submit" className="btn-primario" disabled={entrando || codigo.length !== 6}>
                {entrando ? 'Conferindo…' : `Entrar no ${nome}`}
              </button>
              <button type="button" className="btn-fantasma" onClick={() => { setPedido(null); setErro('') }}>
                Voltar
              </button>
            </>
          ) : trocar ? (
            <>
              <p className="text-sm text-corpo">
                É o seu primeiro acesso. Troque a senha provisória por uma só sua, com pelo menos 8 caracteres.
              </p>
              <div>
                <label className="rotulo-campo" htmlFor="nova">Nova senha</label>
                <input id="nova" className="campo" type="password" value={nova} minLength={8}
                  onChange={(e) => setNova(e.target.value)} autoComplete="new-password" autoFocus required />
              </div>
              <div>
                <label className="rotulo-campo" htmlFor="nova2">Repita a nova senha</label>
                <input id="nova2" className="campo" type="password" value={nova2}
                  onChange={(e) => setNova2(e.target.value)} autoComplete="new-password" required />
              </div>
              <button type="submit" className="btn-primario" disabled={entrando || nova.length < 8 || nova !== nova2}>
                {entrando ? 'Salvando…' : `Salvar e entrar no ${nome}`}
              </button>
            </>
          ) : (
          <>
          <div>
            <label className="rotulo-campo" htmlFor="apelido">
              Login ou e-mail
            </label>
            <input
              id="apelido"
              className="campo"
              value={apelido}
              onChange={(e) => setApelido(e.target.value.toLowerCase())}
              autoComplete="username"
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck={false}
              placeholder="seu.login ou voce@empresa.com"
              autoFocus
              required
            />
          </div>
          <div>
            <label className="rotulo-campo" htmlFor="senha">
              Senha
            </label>
            <input
              id="senha"
              className="campo"
              type="password"
              value={senha}
              onChange={(e) => setSenha(e.target.value)}
              autoComplete="current-password"
              required
            />
          </div>
          <button type="submit" className="btn-primario" disabled={entrando}>
            {entrando ? 'Entrando…' : `Entrar no ${nome}`}
          </button>
          </>
          )}
        </form>
      </div>
    </div>
  )
}
