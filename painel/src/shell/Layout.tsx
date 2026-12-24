/**
 * A casca do painel: barra lateral, cabeçalho e a área da tela.
 *
 * Três travas de acesso, e as três importam:
 * - sem sessão, qualquer rota manda para a entrada;
 * - o menu mostra só as áreas que a conta abre, e a pessoa pousa na primeira delas —
 *   mandar todo mundo para Empresas deixaria quem não a tem olhando um 403 na cara;
 * - a casca revalida o acesso em `GET /eu` ao abrir, porque a sessão dura oito horas e
 *   o que a pessoa abre pode mudar no meio delas.
 *
 * **Nada disso é segurança, é conforto**: quem digitar a URL na mão toma 403 do servidor
 * de qualquer jeito, que confere a área a cada requisição.
 *
 * Um erro de renderização numa tela não pode derrubar o painel inteiro: o limite de erro
 * abaixo mostra um aviso recuperável e se limpa sozinho ao navegar.
 */

import {
  Bot,
  Building,
  Building2,
  ExternalLink,
  KeyRound,
  Link2,
  Repeat,
  ScrollText,
  ShieldCheck,
  LogOut,
  Menu,
  MessageCircle,
  Route,
  Stethoscope,
  Sun,
  UsersRound,
  Workflow,
  BellRing,
  X,
  type LucideIcon,
  History,
  Sparkles,
} from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import React from 'react'
import { NavLink, Navigate, Outlet, useLocation } from 'react-router-dom'

import {
  entrarNoProduto,
  meuAcesso,
  meusPapeis,
  produtosDaSessao,
  minhasEmpresas,
  trocarDeEmpresa,
  trocarDePapel,
  trocarMinhaSenha,
} from '@/features/api'
import { mensagemDeErro } from '@/lib/api'
import { aceita, enderecoDe, fraseDaPortaErrada } from '@/lib/portao'
import { useAuth, type Escopo, type Perfil } from '@/store/auth'

type ItemMenu = {
  para: string
  rotulo: string
  icone: LucideIcon
  /** A área do catálogo do BFF (`services/areas_painel`) que abre esta tela. */
  area?: string
  /** Telas que não são área nenhuma: só administrador, e ponto. */
  soAdministrador?: boolean
  /** O bloco do menu a que este item pertence. O título aparece uma vez, no primeiro
   *  item visível do bloco — e não preso a um item fixo: com a régua por área, o item que
   *  abria o bloco pode não estar no menu desta pessoa, e o título sumiria junto,
   *  deixando "WhatsApp" colado em "Diagnóstico". */
  grupo?: string
}

/**
 * O menu da PLATAFORMA (adm-gs), no modelo do dono (23/10/2026): **Empresas** primeiro — os
 * clientes da plataforma são as empresas de O&M, e se entra numa para ver os usuários
 * dela —, **Usuários** como o inverso (cada pessoa com a(s) empresa(s) dela), o inventário
 * de **Usinas** e o **Log do bot**. Em Sistema, o número do WhatsApp, a sonda e o
 * diagnóstico.
 *
 * O que NÃO está aqui, de propósito: "Clientes" solto (o cliente é usuário de uma empresa)
 * e qualquer tela de token — a plataforma não tem token; quem cola o de cada pessoa é o
 * gerente da empresa, no oem-gs.
 *
 * **`area` é a chave do catálogo do BFF, e os dois lados têm de casar.** Item com área que
 * o servidor não conhece é uma tela que ninguém abre; área do servidor sem item aqui é uma
 * tela concedida que não aparece no menu. Ao criar tela nova, acrescente nos dois.
 */
const MENU: ItemMenu[] = [
  { para: '/empresas', rotulo: 'Empresas', icone: Building2, area: 'empresas' },
  // Quem administra mexe em TODAS as contas, inclusive na equipe da plataforma — não é
  // área concedível: conceder "mexer em quem administra" a quem não administra é conceder
  // tudo (ver `services/areas_painel`).
  { para: '/usuarios', rotulo: 'Usuários', icone: UsersRound, soAdministrador: true },
  { para: '/usinas', rotulo: 'Usinas', icone: Sun, area: 'usinas' },
  { para: '/bot', rotulo: 'Log do bot', icone: ScrollText, area: 'bot' },
  // A auditoria dos acessos de cada pessoa (24/11/2026, o GS é o detentor dos acessos).
  { para: '/acessos', rotulo: 'Registro de acessos', icone: History, area: 'acessos' },
  // O número da plataforma, não o de um cliente: por onde o bot responde e TODAS as
  // notificações saem. Por isso Sistema, e por isso área própria.
  {
    para: '/whatsapp',
    rotulo: 'WhatsApp',
    icone: MessageCircle,
    area: 'whatsapp',
    grupo: 'Sistema',
  },
  // Sonda das rotas dos produtos, com a conexão de uma empresa: diagnóstico do SISTEMA.
  { para: '/rotas', rotulo: 'Rotas', icone: Route, area: 'rotas', grupo: 'Sistema' },
  // Qual ponte Claude (de qual conta) atende os sistemas. Trocar pede a permissão própria (ia.trocar).
  { para: '/ia', rotulo: 'Origem da IA', icone: Sparkles, area: 'ia', grupo: 'Sistema' },
  {
    para: '/diagnostico',
    rotulo: 'Diagnóstico',
    icone: Stethoscope,
    area: 'diagnostico',
    grupo: 'Sistema',
  },
]

/**
 * O menu do OUTRO portão: o gerente da empresa de O&M.
 *
 * Lista separada, e não os mesmos itens escondidos por perfil. Com uma lista só, cada
 * tela nova da plataforma nasceria visível para o inquilino até alguém lembrar de
 * escondê-la — e o esquecimento seria descoberto pelo cliente, não por nós. Aqui o
 * padrão é o contrário: o que não está nesta lista não existe para ele.
 *
 * Não há áreas: elas são o catálogo do painel da plataforma. O que o gerente abre é o
 * que o portão `/api/empresa/*` serve, e quem confere é o servidor a cada requisição.
 */
const MENU_EMPRESA: ItemMenu[] = [
  { para: '/minha-empresa/usinas', rotulo: 'Usinas', icone: Sun },
  // As donas das usinas (Plano Casa GS, R11): a empresa ou a pessoa cliente da O&M.
  { para: '/minha-empresa/proprietarias', rotulo: 'Proprietárias', icone: Building },
  { para: '/minha-empresa/usuarios', rotulo: 'Usuários', icone: UsersRound },
  // O bot do WhatsApp de cada pessoa da empresa: celular, o token DELA e o que o
  // assistente responde (meuWatt, meuPlano, helper — um, dois ou todos).
  { para: '/minha-empresa/bot', rotulo: 'Bot do WhatsApp', icone: Bot },
  // O WhatsApp pessoal DELE (a caixa que só ele lê, 01/12/2026): o mesmo do técnico.
  { para: '/meu-whatsapp', rotulo: 'Meu WhatsApp', icone: MessageCircle },
  // As regras e lembretes que as pessoas criaram pelo bot: o gerente liga, pausa, põe em ensaio e apaga (26/11/2026).
  // Só aqui: a plataforma terá a dela.
  { para: '/minha-empresa/automacoes', rotulo: 'Automações', icone: Workflow },
  // Os avisos por horário (o "Status das usinas"): ver é de todo gerente; editar, de quem o adm-gs deixou (10/12/2026).
  { para: '/minha-empresa/central', rotulo: 'Central de notificações', icone: BellRing },
  // Quem da empresa entrou, onde e de onde: a auditoria dos acessos (24/11/2026).
  { para: '/minha-empresa/acessos', rotulo: 'Registro de acessos', icone: History },
  // As contas da empresa nos produtos. Fica por último porque é configuração, não o dia
  // a dia — mas é o primeiro lugar aonde ir quando as listas acima vierem vazias.
  { para: '/minha-empresa/conexoes', rotulo: 'Conexões', icone: Link2 },
  // Depois de Conexões de propósito: sem o token, não há o que casar aqui.
  { para: '/minha-empresa/vinculos', rotulo: 'Vínculos', icone: Building2 },
]

/**
 * O menu do TERCEIRO portão: o técnico. Uma tela só, e é o pedido inteiro — ele entra no
 * painel para conectar o WhatsApp Business dele ao help-desk do meuPlano, e para mais nada.
 * Mesma regra do menu da empresa: o que não está aqui não existe para ele.
 */
const MENU_TECNICO: ItemMenu[] = [
  // "Conexões" (o Renan, 24/12/2026): a aba da conexão do WhatsApp, com o guia; o gerente tem o atalho na dele.
  { para: '/meu-whatsapp', rotulo: 'Conexões', icone: Link2 },
]

/** Onde pousa quem entra: a primeira tela que a conta abre, na ordem do menu. */
export function primeiraTela(
  pode: (a: string) => boolean,
  ehAdmin: boolean,
  escopo: Escopo = 'painel',
): string | null {
  if (escopo === 'tecnico') return MENU_TECNICO[0].para
  if (escopo === 'empresa') return MENU_EMPRESA[0].para
  const item = MENU.find((i) =>
    i.soAdministrador ? ehAdmin : i.area !== undefined && pode(i.area),
  )
  return item?.para ?? null
}

/**
 * O seletor de papel, na ponta da faixa.
 *
 * Só aparece quando a pessoa tem mais de um papel — um botão que não faz nada é pior do
 * que botão nenhum, porque promete uma função que não existe para aquela conta.
 *
 * **Trocar para a plataforma pede a senha, e isso não é esquecimento do desenho.** Descer
 * é livre; subir não. Sem essa regra, uma sessão de aplicativo roubada viraria sessão de
 * administrador sem ninguém precisar saber nenhuma senha.
 *
 * O papel de CLIENTE aparece na lista mas não é clicável aqui: a sessão dele vale para o
 * aplicativo e para o portal, que são outras telas. Escondê-lo faria a pessoa procurar o
 * que existe; mostrá-lo sem dizer onde usar faria clicar e nada acontecer.
 */
function TrocarPapel() {
  const assumir = useAuth((s) => s.assumir)
  const [aberto, setAberto] = React.useState(false)
  const [pedindoSenha, setPedindoSenha] = React.useState<string | null>(null)
  const [senha, setSenha] = React.useState('')
  // a conta da plataforma usa a verificação em duas etapas: a senha e o código do autenticador dela
  const [codigo, setCodigo] = React.useState('')
  const [erro, setErro] = React.useState<string | null>(null)

  const { data } = useQuery({ queryKey: ['papeis'], queryFn: meusPapeis, retry: false })
  const papeis = data ?? []

  if (papeis.length < 2) return null

  async function trocar(apelido: string, comSenha?: string, comCodigo?: string) {
    setErro(null)
    try {
      const nova = await trocarDePapel(apelido, comSenha, comCodigo)
      assumir({
        token: nova.token,
        nome: nova.nome,
        apelido: nova.apelido,
        perfil: nova.perfil as Perfil,
        escopo: nova.escopo === 'cliente' ? 'painel' : nova.escopo,
        empresa: nova.empresa,
      })
      // Recarrega a casca inteira: menu, áreas e consultas são de outro papel, e
      // reaproveitar o que está em memória mostraria a tela de um com o dado do outro.
      window.location.assign('/')
    } catch (e) {
      setErro(mensagemDeErro(e))
    }
  }

  return (
    <div className="relative">
      <button
        onClick={() => setAberto((v) => !v)}
        className="flex items-center gap-1.5 text-xs font-semibold px-2.5 py-1 rounded-campo
                   border border-current/30 hover:bg-white/5"
      >
        <Repeat size={13} />
        Trocar papel
      </button>

      {aberto ? (
        <div
          className="absolute right-0 mt-2 w-80 rounded-card border border-borda bg-fundo
                     shadow-xl p-2 z-20 text-corpo"
        >
          {papeis.map((p) => {
            const ehCliente = p.escopo === 'cliente'
            return (
              <div key={p.apelido} className="px-2.5 py-2 rounded-campo">
                <div className="flex items-center justify-between gap-2">
                  <div className="min-w-0">
                    <p className="text-sm text-forte break-words">
                      {p.escopo === 'painel'
                        ? 'Plataforma'
                        : p.escopo === 'empresa'
                          ? `Empresa · ${p.empresa ?? 'sem nome'}`
                          : 'Dono de usina'}
                    </p>
                    <p className="text-[11px] text-fraco break-words">{p.apelido}</p>
                  </div>
                  {p.atual ? (
                    <span className="text-[11px] text-ok shrink-0">atual</span>
                  ) : ehCliente ? (
                    <span className="text-[11px] text-fraco shrink-0">no app</span>
                  ) : !aceita(p.escopo) ? (
                    // O outro papel mora em OUTRO endereço (adm-gs × oem-gs): a sessão de
                    // um não vale no outro, então o caminho é entrar lá.
                    <a className="btn-fantasma shrink-0" href={`${enderecoDe(p.escopo)}/entrar`}>
                      Abrir
                    </a>
                  ) : (
                    <button
                      className="btn-fantasma shrink-0"
                      onClick={() =>
                        p.exige_senha || p.exige_codigo ? setPedindoSenha(p.apelido) : void trocar(p.apelido)
                      }
                    >
                      Entrar
                    </button>
                  )}
                </div>

                {pedindoSenha === p.apelido ? (
                  <div className="mt-2 grid gap-2">
                    {p.exige_senha ? (
                      <input
                        type="password"
                        className="campo h-9 text-sm"
                        placeholder="senha desta conta"
                        value={senha}
                        onChange={(e) => setSenha(e.target.value)}
                        autoFocus
                      />
                    ) : null}
                    <div className="flex gap-2">
                      {p.exige_codigo ? (
                        <input
                          className="campo h-9 text-sm"
                          placeholder="código do autenticador"
                          inputMode="numeric"
                          autoComplete="one-time-code"
                          value={codigo}
                          onChange={(e) => setCodigo(e.target.value.replace(/\D/g, '').slice(0, 6))}
                          autoFocus={!p.exige_senha}
                        />
                      ) : null}
                      <button
                        className="btn-secundario shrink-0"
                        onClick={() => void trocar(p.apelido, senha, codigo)}
                      >
                        Entrar
                      </button>
                    </div>
                  </div>
                ) : null}
              </div>
            )
          })}

          {erro ? <p className="text-xs text-parado px-2.5 py-1">{erro}</p> : null}
          <p className="text-[11px] text-fraco px-2.5 pt-2 border-t border-borda mt-1">
            Entrar como gestor da plataforma pede a senha e o código do autenticador daquela conta.
          </p>
        </div>
      ) : null}
    </div>
  )
}

/**
 * Trocar de EMPRESA — o gerente (ou o técnico) que é de mais de uma O&M. Só aparece com
 * duas ou mais; a sessão nova vale para a escolhida, e o servidor confere a cada requisição
 * que a conta continua sendo de lá.
 */
function TrocarEmpresa() {
  const assumir = useAuth((s) => s.assumir)
  const [erro, setErro] = React.useState<string | null>(null)
  const { data } = useQuery({ queryKey: ['minhas-empresas'], queryFn: minhasEmpresas, retry: false })
  if (!data || data.length < 2) return null

  async function trocar(id: number) {
    setErro(null)
    try {
      const nova = await trocarDeEmpresa(id)
      assumir({
        token: nova.token,
        nome: nova.nome,
        apelido: nova.apelido,
        perfil: nova.perfil as Perfil,
        escopo: nova.escopo === 'cliente' ? 'painel' : nova.escopo,
        empresa: nova.empresa,
      })
      // Menu, consultas e carteira são de outra empresa: recarrega a casca inteira.
      window.location.assign('/')
    } catch (e) {
      setErro(mensagemDeErro(e))
    }
  }

  return (
    <div className="flex items-center gap-2">
      <select
        className="campo h-8 w-52 text-xs"
        value={data.find((e) => e.atual)?.id ?? ''}
        onChange={(e) => void trocar(Number(e.target.value))}
        aria-label="Trocar de empresa"
      >
        {data.map((e) => (
          <option key={e.id} value={e.id} disabled={!e.ativa}>
            {e.nome}
            {!e.ativa ? ' (desligada)' : ''}
          </option>
        ))}
      </select>
      {erro ? <span className="text-[11px] text-parado">{erro}</span> : null}
    </div>
  )
}

/**
 * Trocar a própria senha — de qualquer papel.
 *
 * Não existia no painel: só o aplicativo do cliente tinha essa tela. Quem administra a
 * plataforma e quem gerencia uma empresa ficavam com a senha que alguém digitou e viu ao
 * criar a conta, e a única saída era pedir a outro administrador.
 *
 * A senha atual é pedida mesmo com a sessão aberta, pela mesma razão do aplicativo: um
 * computador destravado e esquecido não pode bastar para trancar o dono para fora.
 */
function TrocarSenha({ aoFechar }: { aoFechar: () => void }) {
  const [atual, setAtual] = React.useState('')
  const [nova, setNova] = React.useState('')
  const [erro, setErro] = React.useState<string | null>(null)
  const [pronto, setPronto] = React.useState(false)
  const [salvando, setSalvando] = React.useState(false)

  async function salvar() {
    setErro(null)
    setSalvando(true)
    try {
      const { token } = await trocarMinhaSenha({ senha_atual: atual, senha_nova: nova })
      useAuth.getState().trocarToken(token)               // as outras sessões acabaram; esta segue com a nova
      setPronto(true)
    } catch (e) {
      setErro(mensagemDeErro(e))
    } finally {
      setSalvando(false)
    }
  }

  return (
    <div className="fixed inset-0 z-30 bg-black/60 flex items-center justify-center p-4">
      <div className="cartao w-full max-w-md p-5">
        <p className="text-lg font-bold text-forte mb-4">Trocar minha senha</p>

        {pronto ? (
          <>
            <p className="text-sm text-ok">
              Senha trocada. Ela vale a partir da próxima vez que você entrar. Esta sessão
              continua aberta.
            </p>
            <div className="flex justify-end mt-4">
              <button className="btn-primario" onClick={aoFechar}>
                Fechar
              </button>
            </div>
          </>
        ) : (
          <>
            <div className="grid gap-3">
              <div>
                <label className="rotulo-campo" htmlFor="senha-atual">
                  Senha atual
                </label>
                <input
                  id="senha-atual"
                  type="password"
                  className="campo"
                  value={atual}
                  onChange={(e) => setAtual(e.target.value)}
                  autoFocus
                />
              </div>
              <div>
                <label className="rotulo-campo" htmlFor="senha-nova">
                  Senha nova
                </label>
                <input
                  id="senha-nova"
                  type="password"
                  className="campo"
                  value={nova}
                  onChange={(e) => setNova(e.target.value)}
                />
                <p className="text-xs text-fraco mt-1.5">Pelo menos 8 caracteres.</p>
              </div>
            </div>

            {erro ? <p className="text-sm text-parado mt-3">{erro}</p> : null}

            <div className="flex justify-end gap-2 mt-4">
              <button className="btn-secundario" onClick={aoFechar}>
                Cancelar
              </button>
              <button
                className="btn-primario"
                onClick={() => void salvar()}
                disabled={!atual || nova.length < 8 || salvando}
              >
                {salvando ? 'Trocando…' : 'Trocar senha'}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

/** Como cada perfil se chama na tela. */
const PAPEL: Record<Perfil, string> = {
  administrador: 'Administrador do sistema',
  atendimento: 'Atendimento',
  gestor_empresa: 'Gerente da empresa',
  tecnico: 'Técnico',
}

/**
 * A faixa que diz, o tempo todo, EM QUE PAPEL a sessão está.
 *
 * Não é enfeite e não é redundância com o menu: as duas sessões abrem o mesmo painel, no
 * mesmo navegador, com telas de nomes parecidos ("Usinas" existe dos dois lados). Sem uma
 * marca fixa, quem opera as duas contas cadastra o cliente na empresa errada e ninguém
 * descobre no mesmo dia — e é justamente quem administra a plataforma que troca de conta
 * várias vezes ao dia.
 *
 * Por isso ela é **larga, colorida e presa ao topo do conteúdo**, e não uma linha miúda na
 * lateral: o que precisa ser lido sem procurar tem de estar onde o olho já está.
 *
 * As duas cores não são decoração — elas são o sinal. Âmbar (a cor da marca) é a
 * plataforma, que enxerga tudo; verde é uma empresa, que enxerga só a carteira dela.
 */
function FaixaDePapel({
  escopo,
  empresa,
  perfil,
}: {
  escopo: Escopo
  empresa: string | null
  perfil: Perfil | null
}) {
  // Técnico e gerente são os dois da EMPRESA: a faixa diz de qual, nos dois casos.
  const daEmpresa = escopo !== 'painel'
  return (
    <div
      className={`sticky top-0 z-10 flex flex-wrap items-center gap-2.5 px-4 md:px-8 py-2.5 border-b backdrop-blur ${
        daEmpresa
          ? 'bg-ok/10 border-ok/30 text-ok'
          : 'bg-ambar/10 border-ambar/30 text-ambar-texto'
      }`}
    >
      {daEmpresa ? <Building2 size={15} /> : <ShieldCheck size={15} />}
      <p className="text-sm font-semibold break-words">
        {daEmpresa ? `Empresa · ${empresa ?? 'sem nome'}` : 'Plataforma · Gestão Solar'}
      </p>
      <span className="text-xs opacity-80 break-words">
        {escopo === 'tecnico'
          ? 'técnico: você vê apenas o seu WhatsApp'
          : daEmpresa
          ? 'você vê apenas a carteira desta empresa'
          : perfil === 'administrador'
            ? 'administrador do sistema: você vê todas as empresas'
            : 'atendimento: você vê todas as empresas'}
      </span>
      <div className="ml-auto flex items-center gap-2">
        {daEmpresa ? <TrocarEmpresa /> : null}
        <TrocarPapel />
      </div>
    </div>
  )
}

class LimiteDeErro extends React.Component<
  { chaveDeReset: string; children: React.ReactNode },
  { quebrou: boolean; mensagem: string }
> {
  state = { quebrou: false, mensagem: '' }

  static getDerivedStateFromError(erro: unknown) {
    return { quebrou: true, mensagem: String((erro as Error)?.message ?? erro) }
  }

  componentDidUpdate(anterior: { chaveDeReset: string }) {
    if (anterior.chaveDeReset !== this.props.chaveDeReset && this.state.quebrou) {
      this.setState({ quebrou: false, mensagem: '' })
    }
  }

  render() {
    if (this.state.quebrou) {
      return (
        <div className="cartao p-8 text-center max-w-lg">
          <p className="text-forte font-semibold">Algo deu errado ao abrir esta tela.</p>
          <p className="text-sm text-rotulo mt-2">
            Use o menu lateral para ir a outra tela. Nada foi perdido.
          </p>
          <details className="mt-4 text-left">
            <summary className="cursor-pointer text-xs text-fraco">Detalhes técnicos</summary>
            <pre className="mt-2 text-[11px] text-parado whitespace-pre-wrap break-words">
              {this.state.mensagem}
            </pre>
          </details>
        </div>
      )
    }
    return this.props.children
  }
}

export function Layout() {
  const { token, nome, perfil, empresa, escopo, sair, ehAdministrador, ehEmpresa, pode, atualizar } =
    useAuth()
  const [trocandoSenha, setTrocandoSenha] = React.useState(false)
  // No celular o menu é uma gaveta: fixo, ele deixava ~166 px para a tela a 390 px.
  const [menuAberto, setMenuAberto] = React.useState(false)
  const local = useLocation()
  React.useEffect(() => setMenuAberto(false), [local.pathname])

  // A verdade do acesso é do servidor, e ela muda no meio da sessão. Falha de rede aqui
  // não derruba nada: o menu segue com a foto do login até a próxima resposta.
  const { data: eu } = useQuery({
    queryKey: ['eu'],
    queryFn: meuAcesso,
    // `GET /eu` é do portão da PLATAFORMA: as outras sessões tomariam 403 aqui.
    enabled: Boolean(token) && escopo === 'painel',
    retry: false,
  })
  React.useEffect(() => {
    if (eu) atualizar({ nome: eu.nome, perfil: eu.perfil, areas: eu.areas })
  }, [eu, atualizar])

  if (!token) return <Navigate to="/entrar" replace state={{ de: local.pathname }} />
  // Sessão de antes da separação dos endereços (ex.: o gerente logado no adm-gs): sai e diz
  // para onde ir, em vez de abrir um menu que não é deste endereço.
  if (!aceita(escopo)) {
    return (
      <div className="h-full grid place-items-center px-4">
        <div className="cartao p-5 max-w-sm text-center flex flex-col gap-3">
          <p className="text-forte">{fraseDaPortaErrada(escopo)}</p>
          <button className="btn-primario" onClick={sair}>Sair</button>
        </div>
      </div>
    )
  }

  const itens = escopo === 'tecnico'
    ? MENU_TECNICO
    : ehEmpresa()
    ? MENU_EMPRESA
    : MENU.filter((i) =>
        i.soAdministrador ? ehAdministrador() : i.area !== undefined && pode(i.area),
      )

  return (
    <div className="flex h-full">
      {menuAberto ? (
        <div className="fixed inset-0 z-30 bg-black/60 md:hidden" onClick={() => setMenuAberto(false)} />
      ) : null}
      <nav
        className={`w-56 shrink-0 border-r border-borda flex-col bg-fundo overflow-y-auto fixed inset-y-0 left-0 z-40 md:static md:flex ${
          menuAberto ? 'flex' : 'hidden'
        }`}
      >
        <div className="px-5 py-5 relative">
          <button
            className="md:hidden absolute right-3 top-4 text-rotulo"
            onClick={() => setMenuAberto(false)}
            aria-label="Fechar o menu"
          >
            <X size={18} />
          </button>
          <p className="text-lg font-bold text-forte leading-none">
            Gestão <span className="text-ambar">Solar</span>
          </p>
          {/* De qual empresa é esta sessão, sempre visível. Não é enfeite: quem opera
              duas contas cadastra o cliente na empresa errada e ninguém descobre no
              mesmo dia. */}
          <p className="text-[11px] text-fraco mt-1 break-words">
            {escopo !== 'painel' ? (empresa ?? 'empresa') : 'painel'}
          </p>
        </div>

        <ul className="px-2.5 flex flex-col gap-0.5">
          {itens.map(({ para, rotulo, icone: Icone, grupo }, i) => (
            <li key={para}>
              {grupo && grupo !== itens[i - 1]?.grupo ? (
                <p className="px-3 pt-4 pb-1.5 text-[10px] font-bold uppercase tracking-wider text-fraco/60">
                  {grupo}
                </p>
              ) : null}
              <NavLink
                to={para}
                className={({ isActive }) =>
                  `flex items-center gap-2.5 px-3 py-2.5 rounded-campo text-sm transition-colors ${
                    isActive
                      ? 'bg-superficie-alta text-forte font-semibold'
                      : 'text-rotulo hover:text-forte hover:bg-superficie'
                  }`
                }
              >
                <Icone size={16} />
                {rotulo}
              </NavLink>
            </li>
          ))}
        </ul>

        <div className="mt-auto p-3 border-t border-borda">
          <p className="text-sm text-forte break-words px-1">{nome}</p>
          {/* O papel por extenso, e não o código com `capitalize`: `gestor_empresa` viraria
              "Gestor_empresa" na tela — código de banco lido por gente é o mesmo defeito
              que o CLAUDE.md nomeia. */}
          <p className="text-[11px] text-fraco px-1 mb-2">{perfil ? PAPEL[perfil] : ''}</p>
          <AbrirProdutos />
          <button onClick={() => setTrocandoSenha(true)} className="btn-fantasma w-full mb-1.5">
            <KeyRound size={13} />
            Trocar minha senha
          </button>
          <button onClick={sair} className="btn-fantasma w-full">
            <LogOut size={13} />
            Sair
          </button>
        </div>
      </nav>

      {trocandoSenha ? <TrocarSenha aoFechar={() => setTrocandoSenha(false)} /> : null}

      <main className="flex-1 min-w-0 overflow-y-auto">
        <div className="md:hidden flex items-center gap-3 px-4 py-3 border-b border-borda">
          <button className="text-forte" onClick={() => setMenuAberto(true)} aria-label="Abrir o menu">
            <Menu size={20} />
          </button>
          <p className="font-bold text-forte">
            Gestão <span className="text-ambar">Solar</span>
          </p>
        </div>
        <FaixaDePapel escopo={escopo} empresa={empresa} perfil={perfil} />
        <div className="px-4 md:px-8 py-5 md:py-7">
          <LimiteDeErro chaveDeReset={local.pathname}>
            <Outlet />
          </LimiteDeErro>
        </div>
      </main>
    </div>
  )
}

/** Guarda das telas que só administrador abre — hoje, só Usuários. */
export function SoAdministrador({ children }: { children: React.ReactNode }) {
  const ehAdmin = useAuth((s) => s.perfil === 'administrador')
  if (!ehAdmin) return <SemAcesso />
  return <>{children}</>
}

/**
 * Guarda das telas do outro portão.
 *
 * Diferente de `SoArea`, que é conforto: aqui a sessão errada não é falta de permissão,
 * é o cliente HTTP errado. Uma sessão de painel nestas telas chamaria `/api/empresa/*`
 * com o token do painel e levaria 403 do servidor — a tela diz isso em vez de desenhar
 * cartões vazios e deixar a pessoa achando que a empresa não tem nada.
 */
export function SoEmpresa({ children }: { children: React.ReactNode }) {
  const ehEmpresa = useAuth((s) => s.escopo === 'empresa')
  if (!ehEmpresa) return <SemAcesso />
  return <>{children}</>
}

/** Guarda da tela do técnico — mesmo motivo de `SoEmpresa`: é outro cliente HTTP. */
export function SoTecnico({ children }: { children: React.ReactNode }) {
  // "Meu WhatsApp" é de qualquer pessoa do oem-gs desde 01/12/2026: o técnico e o gerente.
  const ehTecnico = useAuth((s) => s.escopo === 'tecnico' || s.escopo === 'empresa')
  if (!ehTecnico) return <SemAcesso />
  return <>{children}</>
}

/** Guarda de uma tela concedível. A mesma área que o BFF exige na rota. */
export function SoArea({ area, children }: { area: string; children: React.ReactNode }) {
  const pode = useAuth((s) => s.perfil === 'administrador' || s.areas.includes(area))
  if (!pode) return <SemAcesso />
  return <>{children}</>
}

/**
 * O que a pessoa lê quando abre uma tela que não tem.
 *
 * Diz o que fazer em vez de só barrar: sem a frase final, quem digitou a URL e viu um
 * cartão vazio conclui que o painel quebrou, e abre chamado em vez de pedir o acesso.
 */
function SemAcesso() {
  return (
    <div className="cartao p-8 max-w-lg">
      <p className="text-forte font-semibold">Área restrita</p>
      <p className="text-sm text-rotulo mt-2">
        Seu acesso não inclui esta tela. Quem administra o painel concede em Usuários.
      </p>
    </div>
  )
}


/**
 * Os botões do meuGuarda e do TermoVision: abrem o produto já logado, em aba nova (a asserção vai no fragmento). Só
 * aparecem os que o gerente liberou para esta pessoa (`GET /api/sessao/produtos`). Pedido do dono, 11/11/2026.
 */
function AbrirProdutos() {
  const { data } = useQuery({ queryKey: ['sessao', 'produtos'], queryFn: produtosDaSessao, staleTime: 300_000 })
  const [erro, setErro] = React.useState('')
  if (!data?.length) return null
  const abrir = (produto: string, url: string) => {
    setErro('')
    // a aba abre NO clique (como o `abrirPdf` do portal): aberta só depois da resposta do GS, o bloqueador de pop-up
    // pode barrá-la e o clique "não faz nada" (02/12/2026, os cliques no helper)
    const aba = window.open('', '_blank')
    entrarNoProduto(produto, url)
      .then((r) => {
        if (!aba) return void window.open(r.url, '_blank', 'noopener,noreferrer')
        aba.opener = null                                  // o `noopener`, antes de navegar para a outra origem
        aba.location.replace(r.url)
      })
      .catch((e) => {
        aba?.close()
        setErro(mensagemDeErro(e))
      })
  }
  return (
    <div className="mb-1.5 grid gap-1.5">
      {data.map((p) => (
        <button key={p.produto} onClick={() => abrir(p.produto, p.url)} className="btn-fantasma w-full">
          <ExternalLink size={13} />
          Abrir o {p.nome}
        </button>
      ))}
      {erro ? <p className="text-[11px] text-parado px-1 break-words">{erro}</p> : null}
    </div>
  )
}
