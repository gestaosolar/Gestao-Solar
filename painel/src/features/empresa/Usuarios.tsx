/**
 * Quem é da empresa, e tudo o que o gerente faz com cada conta.
 *
 * A primeira versão era uma lista de leitura, e o dono resumiu o problema: *"só consigo
 * puxar as usinas da conta do gerente, mas não consigo atribuir aos usuários"*. As três
 * ações que faltavam estão aqui, na linha de cada pessoa:
 *
 * - **Usinas** — o que ela vê no aplicativo. É a concessão, e é ela que manda: o token
 *   diz com que credencial se lê, a concessão diz o que aparece.
 * - **Token** — opcional no aplicativo (sem ele o Gestão Solar lê com a credencial da
 *   EMPRESA) e OBRIGATÓRIO no assistente do WhatsApp: o bot só responde com o token da
 *   própria pessoa (regra do dono, 23/10/2026).
 * - **Senha e acesso** — redefinir e desativar.
 *
 * O gerente aparece na lista junto dos clientes, e é de propósito: ele também recebe
 * usinas (é assim que ele vê a carteira no aplicativo). O que não se oferece a ele é
 * desativar a si mesmo — ficaria sem acesso no mesmo instante, e a saída seria a
 * plataforma.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { History, KeyRound, Link2, UserCog, UserPlus } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'

import { Aviso, Campo, Cartao, Carregando, Erro, Modal, Pagina, Selo, Vazio } from '@/components/base'
import { DuasEtapasDaConta } from '@/features/usuarios/DuasEtapas'
import {
  catalogoDeUsinas,
  conectarContaDoCliente,
  definirUsinasDoCliente,
  desconectarContaDoCliente,
  editarContaDaEmpresa,
  criarClienteDaEmpresa,
  usinasConcedidas,
  usuariosDetalhados,
  desligarDoMeuPlano,
  ligarAoMeuPlano,
  pessoasDoMeuPlano,
  meuGuardaDaEmpresa,
  type MeuGuardaDaEmpresa,
  type PessoaMeuPlano,
  type PessoaNoMeuGuarda,
  type Produto,
  type ProdutoDoBot,
  type UsuarioDetalhado,
} from '@/features/api'
import { NOME_DO_PRODUTO, PAPEL, PARTES_DO_BOT, confirmaAtivacao, faltaParaLigar } from '@/features/rotulos'
import { mensagemDeErro } from '@/lib/api'
import { useAuth } from '@/store/auth'

export function UsuariosDaEmpresa() {
  const empresa = useAuth((s) => s.empresa)
  const eu = useAuth((s) => s.apelido)
  const { data, isLoading, error } = useQuery({
    queryKey: ['empresa', 'usuarios-detalhados'],
    queryFn: usuariosDetalhados,
  })
  // O que cada pessoa tem NO meuGuarda, lido com a sessão deste gerente (lá ele é Gestor). Falhar aqui não derruba a
  // lista: cada pessoa diz que não deu para ler.
  const { data: lidoDoMeuGuarda, error: erroDoMeuGuarda } = useQuery({
    queryKey: ['empresa', 'meuguarda-pessoas'],
    queryFn: meuGuardaDaEmpresa,
  })
  const meuGuarda: MeuGuardaDaEmpresa | undefined =
    lidoDoMeuGuarda ?? (erroDoMeuGuarda ? { erro: mensagemDeErro(erroDoMeuGuarda), pessoas: {}, endereco: '' } : undefined)
  const [usinasDe, setUsinasDe] = useState<UsuarioDetalhado | null>(null)
  const [tokensDe, setTokensDe] = useState<UsuarioDetalhado | null>(null)
  const [novo, setNovo] = useState(false)

  return (
    <Pagina
      titulo="Usuários"
      apoio={empresa ? `Quem é da sua empresa · ${empresa}` : 'Quem é da sua empresa'}
      acao={
        <button className="btn-primario" onClick={() => setNovo(true)}>
          <UserPlus size={16} />
          Novo usuário
        </button>
      }
    >
      <div className="mb-4">
        <Aviso>
          Toque numa pessoa para ver os acessos dela, um sistema por linha. As marcas: verde funciona, amarelo
          funciona em parte, vazio está desligado. <strong>Aqui</strong> você libera quem entra em cada sistema e o
          que o bot faz pelo WhatsApp. <strong>No meuGuarda</strong> ficam o papel, as usinas, as permissões e o
          Telegram de cada pessoa: aqui eles só aparecem, para conferir. No TermoVision, o que a pessoa vê também é
          decidido lá.
        </Aviso>
      </div>
      {isLoading ? (
        <Carregando />
      ) : error ? (
        <Erro>{mensagemDeErro(error)}</Erro>
      ) : !data?.length ? (
        <Vazio
          titulo="Nenhuma conta nesta empresa"
          descricao="Cadastre o primeiro em “Novo usuário”."
        />
      ) : (
        <div className="grid gap-3">
          {data.map((u) => (
            <Linha
              key={u.id}
              usuario={u}
              souEu={u.apelido === eu}
              meuGuarda={meuGuarda}
              aoAbrirUsinas={() => setUsinasDe(u)}
              aoAbrirTokens={() => setTokensDe(u)}
            />
          ))}
        </div>
      )}

      {usinasDe ? (
        <UsinasDoUsuario usuario={usinasDe} aoFechar={() => setUsinasDe(null)} />
      ) : null}
      {tokensDe ? <Tokens usuario={tokensDe} aoFechar={() => setTokensDe(null)} /> : null}
      {novo ? <NovoUsuario aoFechar={() => setNovo(false)} /> : null}
    </Pagina>
  )
}

/** As caixinhas do assistente. Ligar exige celular e o token dela naquele produto; o que já
 *  está ligado sem token pode ser desligado. */
function CaixasDoBot({
  bot,
  produtos,
  temCelular,
  liberado,
  minhaFatura,
  aoMudar,
}: {
  bot: Record<ProdutoDoBot, boolean>
  produtos: Produto[]
  temCelular: boolean
  liberado: boolean
  /** O minhaFatura está liberado para a pessoa (sem ele, a parte das faturas não liga). */
  minhaFatura: boolean
  aoMudar: (campo: ProdutoDoBot, valor: boolean) => void
}) {
  const faltam = [
    ...new Set(PARTES_DO_BOT.flatMap((b) => (b.token === null || produtos.includes(b.token) ? [] : [b.token]))),
  ]
  return (
    <div>
      <p className="rotulo-campo">O bot do WhatsApp responde a esta pessoa sobre</p>
      <div className="flex gap-4 flex-wrap mt-1.5">
        {PARTES_DO_BOT.map((b) => (
          <label key={b.campo} className="flex items-center gap-1.5 text-sm text-corpo">
            <input
              type="checkbox"
              checked={bot[b.campo]}
              disabled={
                !bot[b.campo] &&
                faltaParaLigar(b, {
                  telefone: temCelular ? 'sim' : null,
                  produtos,
                  meuguarda_liberado: liberado,
                  minhafatura_liberado: minhaFatura,
                }) !== null
              }
              onChange={(e) => aoMudar(b.campo, e.target.checked)}
            />
            {b.rotulo}
          </label>
        ))}
      </div>
      {!temCelular ? <p className="text-xs text-fraco mt-1">Cadastre o celular para liberar.</p> : null}
      {faltam.length ? (
        <p className="text-xs text-fraco mt-1">
          O bot só responde com o token da própria pessoa. Falta o do{' '}
          {faltam.map((p) => NOME_DO_PRODUTO[p]).join(' e do ')} (botão Token).
        </p>
      ) : null}
    </div>
  )
}

function Linha({
  usuario,
  souEu,
  meuGuarda,
  aoAbrirUsinas,
  aoAbrirTokens,
}: {
  usuario: UsuarioDetalhado
  souEu: boolean
  meuGuarda: MeuGuardaDaEmpresa | undefined
  aoAbrirUsinas: () => void
  aoAbrirTokens: () => void
}) {
  const qc = useQueryClient()
  const [aberta, setAberta] = useState(false)
  const [senhaAberta, setSenhaAberta] = useState(false)
  const [senha, setSenha] = useState('')
  const [cadastroAberto, setCadastroAberto] = useState(false)

  const editar = useMutation({
    mutationFn: (dados: Parameters<typeof editarContaDaEmpresa>[1]) =>
      editarContaDaEmpresa(usuario.id, dados),
    onSuccess: () => {
      setSenhaAberta(false)
      setSenha('')
      qc.invalidateQueries({ queryKey: ['empresa'] })
    },
  })
  const noMeuGuarda = meuGuarda?.pessoas[usuario.apelido]

  return (
    <Cartao>
      <button
        type="button"
        className="w-full text-left px-5 py-4 flex items-start justify-between gap-3 flex-wrap"
        aria-expanded={aberta}
        onClick={() => setAberta((v) => !v)}
      >
        <div className="flex items-start gap-3 min-w-0 flex-1">
          <UserCog size={18} className="text-rotulo mt-1 shrink-0" />
          <div className="min-w-0">
            <p className="text-forte font-semibold">
              {usuario.nome}
              {souEu ? <span className="text-xs text-ok font-normal ml-2">é você</span> : null}
            </p>
            <p className="text-sm text-rotulo mt-0.5 break-words">
              <span className="mono text-xs text-fraco">{usuario.apelido}</span> · {PAPEL[usuario.perfil] ?? usuario.perfil}
              {usuario.email ? ` · ${usuario.email}` : ''} ·{' '}
              <span className="whitespace-nowrap">{usuario.telefone ?? 'sem celular'}</span>
              {usuario.perfil === 'cliente'
                ? ` · ${usuario.usinas} ${usuario.usinas === 1 ? 'usina' : 'usinas'} no app`
                : ''}
            </p>
            {!usuario.cuidada_por ? (
              <p className="text-sm text-rotulo mt-0.5">
                <DuasEtapasDaConta situacao={usuario.duas_etapas} conta={usuario.id} daEmpresa />
              </p>
            ) : null}
            <div className="mt-3 flex flex-wrap gap-1.5">
              {resumoDosAcessos(usuario, meuGuarda, noMeuGuarda).map((t) => (
                <Marca key={t.rotulo} tom={t.tom}>
                  {t.rotulo}
                </Marca>
              ))}
            </div>
          </div>
        </div>
        <div className="flex flex-col items-end gap-2">
          <Selo tom={usuario.ativo ? 'ok' : 'sem-dados'}>{usuario.ativo ? 'Ativo' : 'Inativo'}</Selo>
          <span className="text-xs text-fraco">{aberta ? 'Fechar ▴' : 'Acessos ▾'}</span>
        </div>
      </button>

      {aberta ? (
        <div className="border-t border-borda px-5 pb-4">
          {usuario.cuidada_por ? (
            <p className="text-xs text-alerta mt-3">
              Também é da empresa {usuario.cuidada_por}, que cuida da conta (senha, celular, token, acessos e
              bot). Aqui você concede só as usinas da sua empresa.
            </p>
          ) : (
            <Acessos
              usuario={usuario}
              meuGuarda={meuGuarda}
              noMeuGuarda={noMeuGuarda}
              mudando={editar.isPending}
              aoMudar={(dados) => editar.mutate(dados)}
              aoAbrirTokens={aoAbrirTokens}
            />
          )}
          {usuario.sugestao_meuplano && usuario.sugestao_meuplano_id && !usuario.cuidada_por ? (
            <SugestaoMeuPlano
              usuarioId={usuario.id}
              pessoaId={usuario.sugestao_meuplano_id}
              pessoa={usuario.sugestao_meuplano}
            />
          ) : null}

          <div className="flex items-center gap-2 flex-wrap pt-3 mt-3 border-t border-borda">
            <Link to={`/minha-empresa/acessos?usuario=${usuario.id}`} className="btn-fantasma">
              <History size={13} />
              Registro de acessos
            </Link>
            {/* Gerente não recebe concessão: ele vê a carteira inteira da empresa por SER
                gerente. Um botão que só sabe recusar é pior que botão nenhum. */}
            {usuario.perfil === 'cliente' ? (
              <button className="btn-secundario" onClick={aoAbrirUsinas}>
                Usinas
              </button>
            ) : null}
            {!usuario.cuidada_por ? (
              <>
                <button className="btn-fantasma" onClick={aoAbrirTokens}>
                  <Link2 size={13} />
                  Token
                </button>
                <button className="btn-fantasma" onClick={() => setCadastroAberto(true)}>
                  <UserCog size={13} />
                  Cadastro
                </button>
                <button className="btn-fantasma" onClick={() => setSenhaAberta((v) => !v)}>
                  <KeyRound size={13} />
                  Senha
                </button>
                {!souEu ? (
                  <button
                    className="btn-fantasma"
                    disabled={editar.isPending}
                    onClick={() =>
                      confirmaAtivacao(usuario.nome, usuario.ativo) && editar.mutate({ ativo: !usuario.ativo })
                    }
                  >
                    {usuario.ativo ? 'Desativar' : 'Reativar'}
                  </button>
                ) : null}
              </>
            ) : null}
          </div>

          {senhaAberta ? (
            <div className="flex gap-2 mt-3">
              <input
                className="campo h-9 text-sm"
                type="text"
                placeholder="senha nova (mínimo 8 caracteres)"
                value={senha}
                onChange={(e) => setSenha(e.target.value)}
                autoFocus
              />
              <button
                className="btn-secundario shrink-0"
                disabled={senha.length < 8 || editar.isPending}
                onClick={() => editar.mutate({ senha })}
              >
                Definir
              </button>
            </div>
          ) : null}
          {editar.error ? <Erro className="mt-2">{mensagemDeErro(editar.error)}</Erro> : null}
        </div>
      ) : null}

      {cadastroAberto ? <CadastroDoUsuario usuario={usuario} aoFechar={() => setCadastroAberto(false)} /> : null}
    </Cartao>
  )
}

type TomDaMarca = 'ok' | 'alerta' | 'desligado' | 'neutro'

/** Uma marca por sistema, com a pessoa fechada: verde funciona, amarelo funciona em parte, vazio é desligado. */
function resumoDosAcessos(
  u: UsuarioDetalhado,
  mg: MeuGuardaDaEmpresa | undefined,
  noMg: PessoaNoMeuGuarda | undefined,
): { rotulo: string; tom: TomDaMarca }[] {
  const temMw = u.produtos.includes('meuwatt')
  const atua = u.bot_meuguarda ? ' · atua' : ''
  const guarda: { rotulo: string; tom: TomDaMarca } = !u.meuguarda_liberado
    ? { rotulo: 'meuGuarda', tom: 'desligado' }
    : noMg
      ? { rotulo: `meuGuarda · ${noMg.papel}${atua}`, tom: 'ok' }
      : !mg
        ? { rotulo: `meuGuarda · liberado${atua}`, tom: 'neutro' }
        : mg.erro
          ? { rotulo: `meuGuarda · liberado${atua} · não deu para ler`, tom: 'alerta' }
          : { rotulo: `meuGuarda · ainda não entrou${atua}`, tom: 'alerta' }
  return [
    { rotulo: 'meuWatt', tom: temMw ? 'ok' : 'desligado' },
    { rotulo: 'meuPlano', tom: u.produtos.includes('meuplano') ? 'ok' : 'desligado' },
    !u.bot_helper
      ? { rotulo: 'Helper', tom: 'desligado' }
      : temMw && u.tem_senha_atuacao
        ? { rotulo: 'Helper · senha definida', tom: 'ok' }
        : { rotulo: temMw ? 'Helper · sem senha' : 'Helper · falta o token', tom: 'alerta' },
    guarda,
    { rotulo: 'TermoVision', tom: u.termovision_liberado ? 'ok' : 'desligado' },
    { rotulo: u.bot_minhafatura ? 'minhaFatura · WhatsApp' : 'minhaFatura', tom: u.minhafatura_liberado ? 'ok' : 'desligado' },
  ]
}

function Marca({ tom, children }: { tom: TomDaMarca; children: React.ReactNode }) {
  const ponto =
    tom === 'ok' ? 'bg-ok' : tom === 'alerta' ? 'bg-alerta' : tom === 'neutro' ? 'bg-fraco' : 'border border-fraco'
  return (
    <span
      className={`inline-flex items-center gap-1.5 max-w-full rounded-full border border-borda bg-afundado px-2.5 py-0.5 text-xs break-words ${tom === 'desligado' ? 'text-fraco' : 'text-corpo'}`}
    >
      <i className={`inline-block h-[7px] w-[7px] shrink-0 rounded-full ${ponto}`} />
      {children}
    </span>
  )
}

/** O interruptor das caixas de acesso. */
function Chave({
  ligada,
  rotulo,
  travada,
  aoMudar,
}: {
  ligada: boolean
  rotulo: string
  travada?: boolean
  aoMudar?: (v: boolean) => void
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={ligada}
      aria-label={rotulo}
      disabled={travada}
      onClick={() => aoMudar?.(!ligada)}
      className={`relative mt-0.5 h-5 w-9 shrink-0 rounded-full border transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${ligada ? 'border-ambar/60 bg-ambar/25' : 'border-borda-forte bg-superficie-alta'}`}
    >
      <span className={`absolute top-0.5 h-3.5 w-3.5 rounded-full ${ligada ? 'left-[18px] bg-ambar' : 'left-0.5 bg-fraco'}`} />
    </button>
  )
}

function Opcao({ titulo, nota, children }: { titulo: string; nota: string; children: React.ReactNode }) {
  return (
    <div className="flex items-start gap-2.5">
      {children}
      <div className="min-w-0">
        <p className="text-sm font-semibold text-corpo">{titulo}</p>
        <p className="text-xs text-fraco">{nota}</p>
      </div>
    </div>
  )
}

/**
 * Os ACESSOS da pessoa, um sistema por linha: como ela entra e o que pode pelo WhatsApp. Modelo do dono (11/11/2026):
 * o gerente do GS libera os acessos; o meuGuarda é um deles, e as permissões dele são dadas lá (aqui só aparecem);
 * aqui se liga só a atuação pelo WhatsApp. O Telegram também fica lá.
 */
function Acessos({
  usuario: u,
  meuGuarda,
  noMeuGuarda: noMg,
  mudando,
  aoMudar,
  aoAbrirTokens,
}: {
  usuario: UsuarioDetalhado
  meuGuarda: MeuGuardaDaEmpresa | undefined
  noMeuGuarda: PessoaNoMeuGuarda | undefined
  mudando: boolean
  aoMudar: (dados: Parameters<typeof editarContaDaEmpresa>[1]) => void
  aoAbrirTokens: () => void
}) {
  const parte = (campo: ProdutoDoBot) => PARTES_DO_BOT.find((p) => p.campo === campo)!
  const caixa = (campo: ProdutoDoBot, titulo: string, nota: string) => {
    const falta = faltaParaLigar(parte(campo), u)
    return (
      <Opcao titulo={titulo} nota={!u[campo] && falta ? `Falta ${falta}.` : nota}>
        <Chave
          ligada={u[campo]}
          rotulo={titulo}
          travada={mudando || (!u[campo] && falta !== null)}
          aoMudar={(v) => aoMudar({ [campo]: v })}
        />
      </Opcao>
    )
  }
  const token = (p: Produto) =>
    u.produtos.includes(p) ? (
      <p className="text-sm text-ok">Token próprio ✓</p>
    ) : (
      <p className="text-sm text-alerta">
        Sem token próprio{' '}
        <button type="button" className="underline text-xs text-rotulo" onClick={aoAbrirTokens}>
          colar
        </button>
      </p>
    )
  const linha = 'grid gap-3 py-3.5 border-t border-borda md:grid-cols-[150px_minmax(0,1fr)_minmax(0,1.2fr)]'
  const sistema = (nome: string, o_que: string, cor = 'text-forte') => (
    <div>
      <p className={`font-semibold ${cor}`}>{nome}</p>
      <p className="text-xs text-fraco">{o_que}</p>
    </div>
  )

  return (
    <div className="mt-1">
      <div className="hidden md:grid md:grid-cols-[150px_minmax(0,1fr)_minmax(0,1.2fr)] gap-3 pt-3 pb-1 text-[11px] uppercase tracking-[0.06em] text-fraco">
        <span>Sistema</span>
        <span>Como entra</span>
        <span>No WhatsApp</span>
      </div>

      <div className={linha}>
        {sistema('meuWatt', 'Geração')}
        <div className="min-w-0">
          {token('meuwatt')}
          <p className="text-xs text-fraco">
            {u.tokens_de.meuwatt ? `de ${u.tokens_de.meuwatt}` : 'o aplicativo lê com a conta da empresa'}
          </p>
        </div>
        {caixa('bot_meuwatt', 'Consultar geração', 'geração, paradas, relatórios')}
      </div>

      <div className={linha}>
        {sistema('meuPlano', 'Manutenção')}
        <div className="min-w-0">
          {token('meuplano')}
          <p className="text-xs text-fraco break-words">
            {u.meuplano ? `cadastro ligado a ${u.meuplano}` : 'cadastro só do Gestão Solar'}
          </p>
        </div>
        {caixa('bot_meuplano', 'Consultar e pedir', 'OS, tarefas, relatórios · ação confirma com Sim')}
      </div>

      <div className={linha}>
        {sistema('Helper', 'Usina ao vivo')}
        <div className="min-w-0">
          <p className="text-sm text-corpo">Usa o token do meuWatt</p>
          <p className={`text-xs ${u.tem_senha_atuacao ? 'text-ok' : 'text-fraco'}`}>
            {u.tem_senha_atuacao ? 'senha de atuação definida' : 'sem senha de atuação (Bot do WhatsApp)'}
          </p>
        </div>
        {caixa('bot_helper', 'Ler equipamentos', 'ligar, desligar e gravar pedem a senha de atuação')}
      </div>

      <div className={linha}>
        {sistema('meuGuarda', 'Câmeras e alarmes', 'text-tempo-ruim')}
        <div className="min-w-0 grid gap-2.5">
          <Opcao
            titulo={u.meuguarda_liberado ? 'Liberado' : 'Não liberado'}
            nota={
              u.meuguarda_liberado
                ? 'entra com a conta do Gestão Solar, sem token'
                : 'fica fora do meuGuarda e das câmeras no WhatsApp; quem estiver lá dentro sai na hora'
            }
          >
            <Chave
              ligada={u.meuguarda_liberado}
              rotulo="Acesso ao meuGuarda"
              travada={mudando}
              aoMudar={(v) =>
                (v ||
                  window.confirm(
                    `Tirar o meuGuarda de ${u.nome}? A pessoa fica fora do meuGuarda e perde a atuação pelo WhatsApp. Ao liberar de novo, a atuação volta desligada.`,
                  )) &&
                aoMudar({ meuguarda_liberado: v })
              }
            />
          </Opcao>
          {u.meuguarda_liberado ? <NoMeuGuarda meuGuarda={meuGuarda} pessoa={noMg} /> : null}
        </div>
        <div className="grid gap-2.5 content-start">
          <Opcao
            titulo="Consultar câmeras"
            nota={
              u.cameras_no_whatsapp_falta
                ? `Falta ${u.cameras_no_whatsapp_falta}.`
                : 'estado, foto de agora, link ao vivo · vem com o acesso e segue as permissões do meuGuarda'
            }
          >
            <Chave ligada={u.cameras_no_whatsapp_falta === null} rotulo="Consultar câmeras" travada />
          </Opcao>
          {caixa(
            'bot_meuguarda',
            'Atuar pelo WhatsApp',
            'desarmar e rearmar alarme, classificar eventos em massa · confirma com Sim · só com "Tratar alarme" no meuGuarda',
          )}
        </div>
      </div>

      <div className={linha}>
        {sistema('TermoVision', 'Inspeção térmica')}
        <div className="min-w-0 grid gap-1.5">
          <Opcao
            titulo={u.termovision_liberado ? 'Liberado' : 'Não liberado'}
            nota={
              u.termovision_liberado
                ? 'entra com a conta do Gestão Solar, sem token'
                : 'fica fora do TermoVision (quem já estiver lá dentro sai quando a sessão de lá vencer)'
            }
          >
            <Chave
              ligada={u.termovision_liberado}
              rotulo="Acesso ao TermoVision"
              travada={mudando}
              aoMudar={(v) =>
                (v ||
                  window.confirm(`Tirar o TermoVision de ${u.nome}? A pessoa deixa de entrar lá pelo Gestão Solar.`)) &&
                aoMudar({ termovision_liberado: v })
              }
            />
          </Opcao>
          <p className="text-xs text-fraco">O que a pessoa vê lá (empresa, usinas, papel) é decidido no TermoVision.</p>
        </div>
        <p className="text-sm text-fraco">Sem WhatsApp</p>
      </div>

      <div className={linha}>
        {sistema('minhaFatura', 'Locação com desconto na conta')}
        <div className="min-w-0 grid gap-1.5">
          <Opcao
            titulo={u.minhafatura_liberado ? 'Liberado' : 'Não liberado'}
            nota={
              u.minhafatura_liberado
                ? 'entra com a conta do Gestão Solar, sem token'
                : 'fica fora do minhaFatura (quem já estiver lá dentro sai em até 10 minutos)'
            }
          >
            <Chave
              ligada={u.minhafatura_liberado}
              rotulo="Acesso ao minhaFatura"
              travada={mudando}
              aoMudar={(v) =>
                (v ||
                  window.confirm(
                    `Tirar o minhaFatura de ${u.nome}? A pessoa deixa de entrar lá pelo Gestão Solar e perde as faturas pelo WhatsApp. Ao liberar de novo, as faturas pelo WhatsApp voltam desligadas.`,
                  )) &&
                aoMudar({ minhafatura_liberado: v })
              }
            />
          </Opcao>
          <p className="text-xs text-fraco">
            O que a pessoa é lá (gerente, operador, vendedor, cliente) é decidido no minhaFatura.
          </p>
        </div>
        {caixa(
          'bot_minhafatura',
          'Consultar faturas da locação',
          'faturas da locação, contas de energia, link e PIX · só consulta · o minhaFatura decide o que a pessoa vê',
        )}
      </div>
    </div>
  )
}

/** O que a pessoa tem NO meuGuarda, só para conferir: quem muda é o meuGuarda. */
function NoMeuGuarda({ meuGuarda, pessoa }: { meuGuarda: MeuGuardaDaEmpresa | undefined; pessoa: PessoaNoMeuGuarda | undefined }) {
  const titulo = <p className="text-[11px] uppercase tracking-[0.06em] text-tempo-ruim">Definido no meuGuarda</p>
  const link = meuGuarda?.endereco ? (
    <a className="text-xs font-semibold text-tempo-ruim hover:underline" href={`${meuGuarda.endereco.replace(/\/$/, '')}/#pessoas`} target="_blank" rel="noopener noreferrer">
      Mudar permissões no meuGuarda ↗
    </a>
  ) : null
  return (
    <div className="rounded-campo border border-tempo-ruim/25 bg-tempo-ruim/5 px-3 py-2.5 grid gap-1.5">
      {titulo}
      {!meuGuarda ? (
        <p className="text-xs text-fraco">Lendo o meuGuarda…</p>
      ) : meuGuarda.erro ? (
        <p className="text-xs text-alerta">Não deu para ler o meuGuarda: {meuGuarda.erro}</p>
      ) : !pessoa ? (
        <p className="text-sm text-corpo">
          Ainda não entrou no meuGuarda. O papel, as usinas, as permissões e o Telegram são definidos lá e aparecem
          aqui depois do primeiro acesso.
        </p>
      ) : (
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-0.5 text-sm">
          <dt className="text-fraco">Papel</dt>
          <dd className="text-corpo">{pessoa.papel}</dd>
          <dt className="text-fraco">Usinas</dt>
          <dd className="text-corpo break-words">
            {pessoa.usinas === null ? 'todas da empresa' : pessoa.usinas.length ? pessoa.usinas.join(', ') : 'nenhuma liberada'}
          </dd>
          <dt className="text-fraco">Pode</dt>
          <dd className="text-corpo break-words">{pessoa.pode.join(', ') || 'nada'}</dd>
          <dt className="text-fraco">Telegram</dt>
          <dd className={pessoa.telegram ? 'text-ok' : 'text-fraco'}>{pessoa.telegram ? 'ligado' : 'não ligado'}</dd>
          {!pessoa.ultimo_acesso ? (
            <>
              <dt className="text-fraco">Acesso</dt>
              <dd className="text-alerta">ainda não entrou</dd>
            </>
          ) : null}
        </dl>
      )}
      {link}
    </div>
  )
}

/** "Há <pessoa> no meuPlano com este e-mail" — o ligar sugerido, num clique (puxa nome,
 *  e-mail e celular de lá, e passam a valer nos dois). */
function SugestaoMeuPlano({ usuarioId, pessoaId, pessoa }: { usuarioId: number; pessoaId: number; pessoa: string }) {
  const qc = useQueryClient()
  const ligar = useMutation({
    mutationFn: () => ligarAoMeuPlano(usuarioId, pessoaId),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['empresa'] }),
  })
  return (
    <div className="mt-2 flex items-center gap-2 flex-wrap text-xs text-rotulo">
      <span>
        No meuPlano da empresa há <b className="text-corpo">{pessoa}</b> com este e-mail.
      </span>
      <button className="btn-fantasma" disabled={ligar.isPending} onClick={() => ligar.mutate()}>
        {ligar.isPending ? 'Ligando…' : 'Ligar e puxar o cadastro'}
      </button>
      {ligar.error ? <span className="text-parado">{mensagemDeErro(ligar.error)}</span> : null}
    </div>
  )
}

/**
 * A pessoa do meuPlano, numa lista suspensa PESQUISÁVEL (nada de chips). Só oferece quem
 * ainda não está ligado a outra conta daqui.
 */
function EscolherPessoaMeuPlano({ aoEscolher }: { aoEscolher: (p: PessoaMeuPlano) => void }) {
  const [filtro, setFiltro] = useState('')
  const { data, error, isLoading } = useQuery({
    queryKey: ['empresa', 'meuplano-pessoas'],
    queryFn: pessoasDoMeuPlano,
    retry: false,
  })
  if (isLoading) return <Carregando texto="Lendo as pessoas do meuPlano…" />
  if (error) return <Erro>{mensagemDeErro(error)}</Erro>
  const f = filtro.trim().toLowerCase()
  const livres = (data ?? []).filter(
    (p) => !p.ligada_a && (!f || `${p.nome} ${p.email} ${p.telefone}`.toLowerCase().includes(f)),
  )
  return (
    <div className="grid gap-2">
      <input
        className="campo h-9 text-sm"
        placeholder="buscar por nome, e-mail ou telefone"
        value={filtro}
        onChange={(e) => setFiltro(e.target.value)}
      />
      <select
        className="campo text-sm"
        size={Math.min(6, Math.max(2, livres.length))}
        onChange={(e) => {
          const p = livres.find((x) => x.id === Number(e.target.value))
          if (p) aoEscolher(p)
        }}
      >
        {livres.map((p) => (
          <option key={p.id} value={p.id}>
            {[p.nome, p.email, p.telefone].filter(Boolean).join(' · ')}
          </option>
        ))}
      </select>
      {!livres.length ? <p className="text-xs text-fraco">Ninguém livre com esse filtro.</p> : null}
    </div>
  )
}

/**
 * O cadastro da pessoa: nome, e-mail, celular, o que o assistente responde e a ligação com o
 * meuPlano. Ligada, o que se grava aqui grava lá também (uma base só).
 */
function CadastroDoUsuario({ usuario, aoFechar }: { usuario: UsuarioDetalhado; aoFechar: () => void }) {
  const qc = useQueryClient()
  const [nome, setNome] = useState(usuario.nome)
  const [email, setEmail] = useState(usuario.email ?? '')
  const [telefone, setTelefone] = useState(usuario.telefone ?? '')
  const [bot, setBot] = useState<Record<ProdutoDoBot, boolean>>({
    bot_meuplano: usuario.bot_meuplano,
    bot_meuwatt: usuario.bot_meuwatt,
    bot_helper: usuario.bot_helper,
    bot_meuguarda: usuario.bot_meuguarda,
    bot_minhafatura: usuario.bot_minhafatura,
  })
  const [ligadoA, setLigadoA] = useState(usuario.meuplano)
  const [ligando, setLigando] = useState(false)
  const [avisos, setAvisos] = useState<string[]>([])
  const atualizar = () => qc.invalidateQueries({ queryKey: ['empresa'] })

  const salvar = useMutation({
    mutationFn: () => {
      const temCelular = Boolean(telefone.trim())
      return editarContaDaEmpresa(usuario.id, {
        nome: nome.trim(),
        email: email.trim() || undefined,
        telefone: telefone.trim(),
        bot_meuplano: temCelular && bot.bot_meuplano,
        bot_meuwatt: temCelular && bot.bot_meuwatt,
        bot_helper: temCelular && bot.bot_helper,
        bot_meuguarda: temCelular && bot.bot_meuguarda,
        bot_minhafatura: temCelular && bot.bot_minhafatura,
      })
    },
    onSuccess: () => {
      atualizar()
      aoFechar()
    },
  })
  const ligar = useMutation({
    mutationFn: (p: PessoaMeuPlano) => ligarAoMeuPlano(usuario.id, p.id),
    onSuccess: (r) => {
      setNome(r.usuario.nome)
      setEmail(r.usuario.email ?? '')
      setTelefone(r.usuario.telefone ?? '')
      setLigadoA(r.usuario.meuplano)
      setAvisos(r.avisos)
      setLigando(false)
      atualizar()
    },
  })
  const desligar = useMutation({
    mutationFn: () => desligarDoMeuPlano(usuario.id),
    onSuccess: () => {
      setLigadoA(null)
      atualizar()
    },
  })

  return (
    <Modal titulo={`Cadastro de ${usuario.nome}`} aoFechar={aoFechar} largura="max-w-2xl">
      <div className="grid gap-4">
        <Cartao>
          {/* a caixa não tem margem própria: sem esta, o texto encostava na borda e o "Desligar" no canto (avaliação 25) */}
          <div className="px-4 py-3">
          {ligadoA ? (
            <div className="flex items-center justify-between gap-3 flex-wrap">
              <p className="text-sm text-corpo">
                Ligado a <b>{ligadoA}</b> no meuPlano: nome, e-mail e celular valem nos dois.
              </p>
              <button
                className="btn-fantasma"
                disabled={desligar.isPending}
                onClick={() =>
                  window.confirm(
                    `Desligar o cadastro de ${usuario.nome} do meuPlano? Nome, e-mail e celular deixam de valer nos dois, e cada lado fica com o seu. Dá para ligar de novo.`,
                  ) && desligar.mutate()
                }
              >
                Desligar
              </button>
            </div>
          ) : ligando ? (
            <div className="grid gap-2">
              <p className="text-sm text-corpo">Escolha a pessoa no meuPlano: os dados de lá vêm para cá.</p>
              <EscolherPessoaMeuPlano aoEscolher={(p) => ligar.mutate(p)} />
            </div>
          ) : (
            <div className="flex items-center justify-between gap-3 flex-wrap">
              <p className="text-sm text-corpo">Cadastro só do Gestão Solar.</p>
              <button className="btn-secundario" onClick={() => setLigando(true)}>
                Ligar ao meuPlano
              </button>
            </div>
          )}
          {ligar.error ? <Erro className="mt-2">{mensagemDeErro(ligar.error)}</Erro> : null}
          {desligar.error ? <Erro className="mt-2">{mensagemDeErro(desligar.error)}</Erro> : null}
          {avisos.map((a) => (
            <p key={a} className="text-xs text-fraco mt-2">{a}</p>
          ))}
          </div>
        </Cartao>

        <div className="grid sm:grid-cols-2 gap-3">
          <Campo rotulo="Nome" value={nome} onChange={(e) => setNome(e.target.value)} />
          <Campo rotulo="E-mail" value={email} onChange={(e) => setEmail(e.target.value)} />
          <Campo
            rotulo="Celular (o bot reconhece a pessoa por ele)"
            type="tel"
            placeholder="(16) 99999-8888"
            value={telefone}
            onChange={(e) => setTelefone(e.target.value)}
          />
          {/* o login da pessoa: sem ele aqui, quem entrega a senha tinha de adivinhar com que nome ela entra */}
          <Campo rotulo="Apelido (é com ele que a pessoa entra)" value={usuario.apelido} readOnly className="mono" />
        </div>

        <CaixasDoBot
          bot={bot}
          produtos={usuario.produtos}
          temCelular={Boolean(telefone.trim())}
          liberado={usuario.meuguarda_liberado}
          minhaFatura={usuario.minhafatura_liberado}
          aoMudar={(campo, valor) => setBot((v) => ({ ...v, [campo]: valor }))}
        />

        {salvar.error ? <Erro>{mensagemDeErro(salvar.error)}</Erro> : null}
        <div className="flex justify-end gap-2">
          <button className="btn-secundario" onClick={aoFechar}>Cancelar</button>
          <button className="btn-primario" disabled={nome.trim().length < 2 || salvar.isPending} onClick={() => salvar.mutate()}>
            {salvar.isPending ? 'Salvando…' : ligadoA ? 'Salvar nos dois' : 'Salvar'}
          </button>
        </div>
      </div>
    </Modal>
  )
}

/**
 * O que esta pessoa vê no aplicativo.
 *
 * Só usinas ligadas no app aparecem: uma desligada não pode ser concedida, e oferecê-la
 * produziria uma concessão que não mostra nada. A lista é completa — o que ficar
 * desmarcado é retirado dela.
 *
 * **Exportado porque a tela de Clientes tinha uma segunda cópia deste modal, e a cópia
 * apagava a concessão inteira no primeiro clique**: ela abria com tudo desmarcado e
 * gravava a lista vazia. Duas telas fazendo a mesma coisa é a divergência da casa; aqui
 * ela custou dado. O tipo é o mínimo que o modal usa, para servir às duas listas.
 */
export function UsinasDoUsuario({
  usuario,
  aoFechar,
}: {
  usuario: { id: number; nome: string; usinas: number }
  aoFechar: () => void
}) {
  const qc = useQueryClient()
  const { data, isLoading } = useQuery({
    queryKey: ['empresa', 'usinas-catalogo'],
    queryFn: catalogoDeUsinas,
  })
  // O que ela JÁ recebe. Sem isto a tela abriria com tudo desmarcado, e o primeiro
  // clique em Salvar apagaria a concessão inteira — a gravação é a lista completa.
  const { data: atuais, isLoading: carregandoAtuais } = useQuery({
    queryKey: ['empresa', 'usinas-concedidas', usuario.id],
    queryFn: () => usinasConcedidas(usuario.id),
  })
  const [marcadas, setMarcadas] = useState<number[] | null>(null)
  const escolhidas = marcadas ?? (atuais ?? []).map((c) => c.plant_link_id)
  // Concessão HERDADA: usina dada antes do multiempresa, que nunca foi trazida para
  // empresa nenhuma. Ela precisa aparecer — senão vai junto no salvar e volta como erro.
  const herdadas = (atuais ?? []).filter((c) => !c.da_empresa)

  const salvar = useMutation({
    mutationFn: () => definirUsinasDoCliente(usuario.id, escolhidas),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['empresa'] })
      aoFechar()
    },
  })

  const noApp = (data?.linhas ?? []).filter((l) => l.plant_link_id !== null && l.no_app)

  return (
    <Modal titulo={`Usinas de ${usuario.nome}`} aoFechar={aoFechar} largura="max-w-2xl">
      {isLoading || carregandoAtuais ? (
        <Carregando />
      ) : (
        <div className="grid gap-4">
          <Aviso>
            A lista é completa: o que ficar desmarcado é retirado desta pessoa. Hoje recebe{' '}
            {usuario.usinas} {usuario.usinas === 1 ? 'usina' : 'usinas'}. Marque tudo o que
            deve ver.
          </Aviso>

          {/* A herdada entra na LISTA, marcada — não só num aviso.
              O aviso sozinho criou um beco: a tela mandava desmarcar uma usina que ela
              mesma não mostrava, porque a lista só traz as da empresa. Não havia caixa
              para desmarcar, e o salvar recusava para sempre. */}
          {herdadas.length ? (
            <div className="border border-alerta/30 bg-alerta/5 rounded-card p-3">
              <p className="text-sm text-alerta font-semibold">
                {herdadas.length === 1
                  ? 'Uma usina concedida antes desta empresa existir'
                  : `${herdadas.length} usinas concedidas antes desta empresa existir`}
              </p>
              <p className="text-xs text-rotulo mt-1">
                {herdadas.length === 1 ? 'Ela ainda não pertence' : 'Elas ainda não pertencem'} a
                nenhuma empresa. Desmarque abaixo para tirar desta pessoa, ou traga em
                “Usinas” para manter.
              </p>
            </div>
          ) : null}

          {!noApp.length && !herdadas.length ? (
            <p className="text-sm text-rotulo">
              Nenhuma usina ligada no aplicativo ainda. Traga e ligue em “Usinas”.
            </p>
          ) : (
            <ul className="grid gap-1 max-h-80 overflow-y-auto pr-1">
              {herdadas.map((h) => (
                <li key={`herdada-${h.plant_link_id}`}>
                  <label className="flex items-center gap-2.5 px-3 py-2 rounded-campo bg-alerta/5 hover:bg-superficie cursor-pointer">
                    <input
                      type="checkbox"
                      checked={escolhidas.includes(h.plant_link_id)}
                      onChange={() =>
                        setMarcadas(
                          escolhidas.includes(h.plant_link_id)
                            ? escolhidas.filter((x) => x !== h.plant_link_id)
                            : [...escolhidas, h.plant_link_id],
                        )
                      }
                    />
                    <span className="text-sm text-forte">{h.nome}</span>
                    <span className="text-xs text-alerta">não é da empresa</span>
                  </label>
                </li>
              ))}
              {noApp.map((l) => {
                const id = l.plant_link_id as number
                return (
                  <li key={l.chave}>
                    <label className="flex items-center gap-2.5 px-3 py-2 rounded-campo hover:bg-superficie cursor-pointer">
                      <input
                        type="checkbox"
                        checked={escolhidas.includes(id)}
                        onChange={() =>
                          setMarcadas(
                            escolhidas.includes(id)
                              ? escolhidas.filter((x) => x !== id)
                              : [...escolhidas, id],
                          )
                        }
                      />
                      <span className="text-sm text-forte">{l.nome}</span>
                      <span className="text-xs text-fraco">
                        {[l.cidade, l.uf].filter(Boolean).join(' · ')}
                      </span>
                    </label>
                  </li>
                )
              })}
            </ul>
          )}

          {salvar.error ? <Erro>{mensagemDeErro(salvar.error)}</Erro> : null}

          <div className="flex justify-end gap-2">
            <button className="btn-secundario" onClick={aoFechar}>
              Cancelar
            </button>
            <button
              className="btn-primario"
              onClick={() => salvar.mutate()}
              disabled={salvar.isPending}
            >
              {salvar.isPending ? 'Salvando…' : 'Salvar'}
            </button>
          </div>
        </div>
      )}
    </Modal>
  )
}

/**
 * O token pessoal desta pessoa em cada produto — opcional no aplicativo, OBRIGATÓRIO no
 * assistente do WhatsApp.
 *
 * Sem ele, o Gestão Solar lê os dados dela com a credencial da EMPRESA, e a concessão
 * decide o que aparece. É o caso comum: o dono de usina costuma não ter conta no meuWatt
 * nem no meuPlano. O bot, não: ele só responde com o token da própria pessoa.
 *
 * Com ele, a leitura passa a acontecer **como ela**: as usinas que ela enxergaria lá, pela
 * regra de lá — e o produto passa a aceitar que ela entre com a senha daqui.
 */
export function Tokens({ usuario: inicial, aoFechar }: { usuario: UsuarioDetalhado; aoFechar: () => void }) {
  const qc = useQueryClient()
  // A linha FRESCA: conectar ou desconectar atualiza a lista, e o modal tem de acompanhar.
  const { data: lista } = useQuery({ queryKey: ['empresa', 'usuarios-detalhados'], queryFn: usuariosDetalhados })
  const usuario = lista?.find((u) => u.id === inicial.id) ?? inicial
  const [produto, setProduto] = useState<Produto>('meuwatt')
  const [token, setToken] = useState('')
  const [resultado, setResultado] = useState<{ ok: boolean; detalhe: string } | null>(null)

  const conectar = useMutation({
    mutationFn: () => conectarContaDoCliente(usuario.id, produto, token),
    onSuccess: (r) => {
      setResultado(r)
      if (r.ok) setToken('')
      qc.invalidateQueries({ queryKey: ['empresa'] })
    },
  })

  const desconectar = useMutation({
    mutationFn: (p: Produto) => desconectarContaDoCliente(usuario.id, p),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['empresa'] }),
  })

  return (
    <Modal titulo={`Token de ${usuario.nome}`} aoFechar={aoFechar}>
      <div className="grid gap-4">
        <Aviso>
          No aplicativo o token é <strong>opcional</strong>: sem ele, os dados desta pessoa são
          lidos com a conta da <strong>empresa</strong>, e o que ela vê continua sendo o que você
          concedeu. O <strong>bot do WhatsApp</strong> só responde com o token próprio da pessoa: sem o
          do meuWatt, nada de geração nem helper; sem o do meuPlano, nada de manutenção.
        </Aviso>

        {usuario.produtos.length ? (
          <div className="grid gap-2">
            {usuario.produtos.map((p) => (
              <div key={p} className="flex items-center justify-between gap-2">
                <span className="text-sm text-forte">
                  Token do {NOME_DO_PRODUTO[p]}
                  {usuario.tokens_de[p] ? <span className="text-rotulo"> · de {usuario.tokens_de[p]}</span> : null}
                </span>
                <button
                  className="btn-fantasma"
                  disabled={desconectar.isPending}
                  onClick={() =>
                    window.confirm(
                      `Desconectar o token do ${NOME_DO_PRODUTO[p]} de ${usuario.nome}? O bot desta pessoa para de responder sobre ${p === 'meuwatt' ? 'geração e helper' : 'manutenção'} até colar outro.`,
                    ) && desconectar.mutate(p)
                  }
                >
                  Desconectar
                </button>
              </div>
            ))}
          </div>
        ) : null}

        <div>
          <p className="rotulo-campo">Produto</p>
          <select
            className="campo h-9 text-sm mt-1"
            value={produto}
            onChange={(e) => setProduto(e.target.value as Produto)}
          >
            <option value="meuwatt">meuWatt</option>
            <option value="meuplano">meuPlano</option>
          </select>
        </div>

        <div>
          <p className="rotulo-campo">Token gerado na conta da própria pessoa</p>
          <input
            className="campo mt-1"
            type="password"
            autoComplete="off"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder="cole aqui"
          />
        </div>

        {resultado ? (
          resultado.ok ? (
            <p className="text-sm text-ok">{resultado.detalhe}</p>
          ) : (
            <Erro>{resultado.detalhe}</Erro>
          )
        ) : null}
        {conectar.error ? <Erro>{mensagemDeErro(conectar.error)}</Erro> : null}

        <div className="flex justify-end gap-2">
          <button className="btn-secundario" onClick={aoFechar}>
            Fechar
          </button>
          <button
            className="btn-primario"
            onClick={() => conectar.mutate()}
            disabled={!token.trim() || conectar.isPending}
          >
            {conectar.isPending ? 'Conferindo…' : 'Conectar'}
          </button>
        </div>
      </div>
    </Modal>
  )
}


/** Cadastro de quem é da empresa: dono de usina ou outro gerente. */
function NovoUsuario({ aoFechar }: { aoFechar: () => void }) {
  const qc = useQueryClient()
  const [nome, setNome] = useState('')
  const [apelido, setApelido] = useState('')
  const [email, setEmail] = useState('')
  const [perfil, setPerfil] = useState<'cliente' | 'gestor_empresa' | 'tecnico'>('cliente')
  const [telefone, setTelefone] = useState('')
  const [origem, setOrigem] = useState<'zero' | 'meuplano'>('zero')
  const [pessoa, setPessoa] = useState<PessoaMeuPlano | null>(null)
  const [criado, setCriado] = useState<{ apelido: string; senha: string; avisos: string[] } | null>(null)

  const criar = useMutation({
    mutationFn: () =>
      criarClienteDaEmpresa({
        nome,
        apelido,
        email: email || null,
        perfil,
        telefone: telefone.trim() || null,
        mp_user_id: origem === 'meuplano' ? pessoa?.id ?? null : null,
      }),
    onSuccess: (r) => {
      setCriado({ apelido: r.apelido, senha: r.senha, avisos: r.avisos ?? [] })
      qc.invalidateQueries({ queryKey: ['empresa'] })
    },
  })

  if (criado) {
    return (
      <Modal titulo="Usuário criado" aoFechar={aoFechar}>
        <div className="grid gap-4">
          <Aviso>Anote agora: a senha não é guardada em texto e não dá para vê-la de novo.</Aviso>
          <Cartao className="p-4">
            <p className="text-sm text-rotulo">Entra com o apelido</p>
            <p className="text-forte font-semibold text-lg mt-1">{criado.apelido}</p>
            <p className="text-sm text-rotulo mt-4">Senha provisória</p>
            <p className="text-forte font-semibold text-lg mt-1">{criado.senha}</p>
          </Cartao>
          <p className="text-xs text-fraco">
            Entregue as duas juntas. O e-mail é só contato: quem autentica é o apelido.
          </p>
          {criado.avisos.map((a) => (
            <p key={a} className="text-xs text-fraco">{a}</p>
          ))}
          <div className="flex justify-end">
            <button className="btn-primario" onClick={aoFechar}>
              Fechar
            </button>
          </div>
        </div>
      </Modal>
    )
  }

  return (
    <Modal titulo="Novo usuário" aoFechar={aoFechar}>
      <div className="grid gap-4">
        <div>
          <p className="rotulo-campo">O que a pessoa é</p>
          <select
            className="campo h-9 text-sm mt-1"
            value={perfil}
            onChange={(e) => setPerfil(e.target.value as 'cliente' | 'gestor_empresa' | 'tecnico')}
          >
            <option value="cliente">Dono de usina: entra no aplicativo</option>
            <option value="gestor_empresa">Gerente: opera a empresa com você</option>
            <option value="tecnico">Técnico: usa o bot (geração, manutenção e helper) nas usinas da empresa e conecta o próprio WhatsApp</option>
          </select>
          <p className="text-xs text-fraco mt-1.5">
            {perfil === 'cliente'
              ? 'Vê apenas as usinas que você conceder.'
              : perfil === 'tecnico'
                ? 'Entra no painel só para conectar o próprio WhatsApp Business. Depois, ligue em Token a conta desta pessoa no meuPlano: é ela que diz de quem é cada ticket.'
                : 'Vê e opera tudo desta empresa, como você.'}
          </p>
        </div>

        <div>
          <p className="rotulo-campo">Cadastro</p>
          <div className="mt-1 flex gap-1">
            {(
              [
                ['zero', 'Do zero'],
                ['meuplano', 'Puxar do meuPlano'],
              ] as const
            ).map(([v, rotulo]) => (
              <button
                key={v}
                type="button"
                className={origem === v ? 'btn-secundario' : 'btn-fantasma'}
                onClick={() => setOrigem(v)}
              >
                {rotulo}
              </button>
            ))}
          </div>
          {origem === 'meuplano' ? (
            <div className="mt-2">
              <EscolherPessoaMeuPlano
                aoEscolher={(p) => {
                  setPessoa(p)
                  setNome(p.nome ?? '')
                  setEmail(p.email ?? '')
                  setTelefone(p.telefone ?? '')
                }}
              />
              {pessoa ? (
                <p className="text-xs text-fraco mt-1">
                  Nasce ligado a {pessoa.nome} no meuPlano: mudanças passam a valer nos dois.
                </p>
              ) : null}
            </div>
          ) : null}
        </div>

        <div>
          <p className="rotulo-campo">Nome</p>
          <input className="campo mt-1" value={nome} onChange={(e) => setNome(e.target.value)} />
        </div>
        <div>
          <p className="rotulo-campo">Apelido (é com ele que entra)</p>
          <input
            className="campo mt-1"
            value={apelido}
            onChange={(e) => setApelido(e.target.value)}
          />
        </div>
        <div>
          <p className="rotulo-campo">E-mail (opcional)</p>
          <input className="campo mt-1" value={email} onChange={(e) => setEmail(e.target.value)} />
        </div>
        <div>
          <p className="rotulo-campo">Celular (opcional: o bot do WhatsApp reconhece por ele)</p>
          <input
            className="campo mt-1"
            type="tel"
            placeholder="(16) 99999-8888"
            value={telefone}
            onChange={(e) => setTelefone(e.target.value)}
          />
        </div>

        {criar.error ? <Erro>{mensagemDeErro(criar.error)}</Erro> : null}
        {!nome.trim() || !apelido.trim() ? (
          <p className="text-xs text-rotulo">Preencha nome e apelido para cadastrar.</p>
        ) : null}

        <div className="flex justify-end gap-2">
          <button className="btn-secundario" onClick={aoFechar}>
            Cancelar
          </button>
          <button
            className="btn-primario"
            onClick={() => criar.mutate()}
            disabled={
              !nome.trim() || !apelido.trim() || criar.isPending || (origem === 'meuplano' && !pessoa)
            }
          >
            {criar.isPending ? 'Criando…' : 'Criar'}
          </button>
        </div>
      </div>
    </Modal>
  )
}
