/**
 * O WhatsApp Business do técnico — a única tela do portão dele.
 *
 * O número conectado aqui é o que o help-desk do meuPlano passa a usar nas conversas dos
 * tickets deste técnico. A conexão é o **Embedded Signup** da Meta: um botão abre a janela
 * dela, a pessoa entra com o Facebook, escolhe a conta e o número, e volta. Nenhum token
 * passa pelas mãos de ninguém. Desenho em `docs/PLANO_WHATSAPP_TECNICOS.md`.
 *
 * **O `code` vive 30 segundos.** A janela devolve duas coisas por caminhos diferentes — o
 * `code` no callback do `FB.login` e os ids (WABA, número, evento) numa mensagem
 * `WA_EMBEDDED_SIGNUP` —, e a ordem entre elas não é garantida. Quem chegar primeiro
 * espera o outro, por pouco tempo, e os dois vão juntos ao servidor na hora.
 *
 * **A coexistência é pedida no `extras`** (`featureType: 'whatsapp_business_app_onboarding'`, doc da Meta
 * "Onboarding WhatsApp Business app users"; até a versão 4 do Embedded Signup, sem ele a Meta só cadastra
 * número novo). A janela NÃO mostra uma opção: a pessoa digita o número que já usa no WhatsApp Business e a
 * Meta segue sozinha para a confirmação no celular. Volta o evento `FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING`.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import { Aviso, Cartao, Carregando, Erro, Pagina, Selo, Vazio } from '@/components/base'
import {
  conectarMeuWhatsapp,
  desconectarMeuWhatsapp,
  euTecnico,
  meuWhatsapp,
  type ConexaoWhatsappIn,
  type ContaWhatsapp,
  type MeuWhatsapp as Config,
} from '@/features/api'
import { mensagemDeErro } from '@/lib/api'
import { useAuth } from '@/store/auth'

// ── o SDK da Meta ───────────────────────────────────────────────────────────

type RespostaDoLogin = { authResponse?: { code?: string } | null; status?: string }

declare global {
  interface Window {
    FB?: {
      init: (o: Record<string, unknown>) => void
      login: (cb: (r: RespostaDoLogin) => void, o: Record<string, unknown>) => void
    }
    fbAsyncInit?: () => void
  }
}

/** Carrega o SDK uma vez por página e o inicia com o app da PLATAFORMA. */
let carregando: Promise<void> | null = null
function carregarSdk(appId: string, versao: string): Promise<void> {
  if (window.FB) return Promise.resolve()
  carregando ??= new Promise((resolve, reject) => {
    window.fbAsyncInit = () => {
      window.FB!.init({ appId, autoLogAppEvents: true, xfbml: true, version: versao })
      resolve()
    }
    const s = document.createElement('script')
    s.src = 'https://connect.facebook.net/en_US/sdk.js'
    s.async = true
    s.defer = true
    s.crossOrigin = 'anonymous'
    s.onerror = () => {
      carregando = null
      reject(new Error('Não deu para carregar a janela da Meta. Confira a internet e tente de novo.'))
    }
    document.body.appendChild(s)
  })
  return carregando
}

type Sessao = { waba_id?: string; phone_number_id?: string; business_id?: string; evento: string }

/**
 * Abre a janela e devolve o que o servidor precisa. Rejeita com a frase para a tela.
 *
 * Os dois retornos da Meta chegam por caminhos diferentes e em qualquer ordem; o prazo
 * de 10 s para o que faltar é folga sobre os 30 s de vida do `code`, nunca o contrário.
 */
function abrirJanela(cfg: Config): Promise<ConexaoWhatsappIn> {
  return new Promise((resolve, reject) => {
    let sessao: Sessao | null = null
    let code: string | null = null
    let prazo: ReturnType<typeof setTimeout> | null = null

    const encerrar = () => {
      window.removeEventListener('message', ouvir)
      if (prazo) clearTimeout(prazo)
    }
    const tentar = () => {
      if (!sessao || !code) return
      encerrar()
      // Na coexistência a Meta só garante a conta (`waba_id`): o número é o único dela, e o servidor o acha.
      const semNumero = !sessao.phone_number_id && sessao.evento !== 'FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING'
      if (sessao.evento === 'FINISH_ONLY_WABA' || semNumero || !sessao.waba_id) {
        reject(new Error(
          'A conta foi criada, mas nenhum número foi escolhido. Abra de novo e escolha o número.',
        ))
        return
      }
      resolve({
        code,
        waba_id: sessao.waba_id,
        phone_number_id: sessao.phone_number_id ?? null,
        business_id: sessao.business_id ?? null,
        evento: sessao.evento,
      })
    }

    function ouvir(e: MessageEvent) {
      if (!e.origin.endsWith('facebook.com')) return
      let dados: { type?: string; event?: string; data?: Record<string, string> }
      try {
        dados = typeof e.data === 'string' ? JSON.parse(e.data) : e.data
      } catch {
        return
      }
      if (dados?.type !== 'WA_EMBEDDED_SIGNUP') return
      const evento = dados.event ?? ''
      if (evento === 'CANCEL') {
        encerrar()
        reject(new Error('A conexão foi cancelada antes do fim. Nada foi alterado.'))
        return
      }
      if (evento === 'ERROR') {
        encerrar()
        reject(new Error(`A Meta interrompeu a conexão: ${dados.data?.error_message ?? 'sem motivo informado'}.`))
        return
      }
      const d = dados.data ?? {}
      sessao = { waba_id: d.waba_id, phone_number_id: d.phone_number_id, business_id: d.business_id, evento }
      tentar()
    }

    window.addEventListener('message', ouvir)
    window.FB!.login(
      (r) => {
        if (!r.authResponse?.code) {
          encerrar()
          reject(new Error('A janela da Meta foi fechada sem autorizar. Nada foi alterado.'))
          return
        }
        code = r.authResponse.code
        prazo = setTimeout(() => {
          encerrar()
          reject(new Error('A Meta não disse qual número foi escolhido. Tente de novo.'))
        }, 10_000)
        tentar()
      },
      {
        config_id: cfg.config_id,
        response_type: 'code',
        override_default_response_type: true,
        extras: { setup: {}, featureType: 'whatsapp_business_app_onboarding', sessionInfoVersion: '3' },
      },
    )
  })
}

// ── a tela ──────────────────────────────────────────────────────────────────

function quando(iso: string | null | undefined) {
  if (!iso) return '—'
  return new Date(iso).toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short', timeZone: 'America/Sao_Paulo' })
}

/**
 * O guia da conexão (o Renan, 24/12/2026: "um guia passo a passo dentro da tela"). Só fatos
 * do fluxo e da caixa pessoal: a privacidade aqui é a do contrato (`docs/CONTRATO_SISTEMAS.md`,
 * "A caixa pessoal do WhatsApp") e não muda pelo texto. Sem número conectado vem aberto.
 */
function Guia({ aberto }: { aberto: boolean }) {
  return (
    <details open={aberto} className="text-sm text-rotulo">
      <summary className="text-forte font-semibold cursor-pointer">
        Como funciona: passo a passo, o que o sistema vê e como desconectar
      </summary>
      <div className="grid gap-4 mt-3">
        <section>
          <p className="text-forte font-semibold">1. Antes de começar</p>
          <ol className="grid gap-1 mt-1 list-decimal pl-5">
            <li>O WhatsApp Business no celular, atualizado pela loja. O WhatsApp comum (pessoal) não serve.</li>
            <li>O celular desse número à mão: a Meta pede a confirmação nele.</li>
            <li>
              Uma conta do Facebook e um portfólio empresarial SEU (não o da empresa). Se não tiver, a janela cria um
              ali mesmo. No portfólio da empresa, os administradores dele na Meta mandariam no seu número.
            </li>
            <li>
              Uma forma de pagamento na conta do WhatsApp do seu portfólio (Gerenciador de Negócios da Meta ›
              Pagamentos), se a Meta pedir. Pelo Gestão Solar hoje nada é cobrado: só se responde dentro das 24 h
              da última mensagem do contato, e essas a Meta não cobra.
            </li>
          </ol>
        </section>
        <section>
          <p className="text-forte font-semibold">2. Conectar</p>
          <ol className="grid gap-1 mt-1 list-decimal pl-5">
            <li>Clique em Conectar. Abre uma janela da Meta: entre com o seu Facebook.</li>
            <li>Escolha (ou crie) o SEU portfólio.</li>
            <li>
              Na tela do número, digite o número que você já usa no WhatsApp Business do celular. A tela fala em
              número novo, mas a Meta reconhece o seu e segue para a confirmação no celular.
            </li>
            <li>
              No celular, o WhatsApp Business pede a confirmação e pergunta se você quer compartilhar o histórico
              das conversas. Compartilhar é opcional.
            </li>
            <li>A janela fecha e o número aparece aqui como Conectado.</li>
          </ol>
        </section>
        <section>
          <p className="text-forte font-semibold">3. O que muda no seu dia a dia</p>
          <p className="mt-1">
            Nada no celular: você continua usando o WhatsApp Business normalmente, e as conversas aparecem nos dois
            lugares. Abra o aplicativo no celular pelo menos a cada 14 dias; parado por mais tempo, a Meta
            desconecta o número daqui. Conversas em grupo não entram. Pelo sistema, a regra da Meta: você responde
            até 24 h depois da última mensagem do contato; passado isso, responda pelo celular.
          </p>
        </section>
        <section>
          <p className="text-forte font-semibold">4. O que o sistema passa a ter, e quem vê</p>
          <ul className="grid gap-1 mt-1 list-disc pl-5">
            <li>
              As mensagens novas, recebidas e enviadas (também as que você manda pelo celular) e, se você aceitou,
              o histórico recente.
            </li>
            <li>
              <span className="text-forte">Só você vê.</span> Fica guardado cifrado com uma chave só sua, guardada no servidor. Ninguém mais
              lê, por nenhuma tela, aplicativo, bot ou conector: nem o gerente, nem o administrador da empresa, nem a
              plataforma.
            </li>
            <li>
              Você usa quando quiser, sempre por escolha sua, num assunto do help-desk do meuPlano: salvar uma
              mensagem, ou ligar uma conversa (entra o que já houve e cada mensagem nova, até você desligar). O que
              entra no assunto fica visível para quem vê o assunto. Também pode perguntar ao assistente sobre as suas
              conversas: a IA lê na hora, só para responder a você, e o texto não fica no registro do bot.
            </li>
          </ul>
        </section>
        <section>
          <p className="text-forte font-semibold">5. Desconectar</p>
          <p className="mt-1">
            Pelo botão Desconectar no cartão do número, aqui. Desligando pelo WhatsApp Business no celular, o número
            também sai daqui sozinho. O texto do que já chegou continua guardado, cifrado, só para você; fotos,
            vídeos e documentos só se abrem enquanto o número está conectado.
          </p>
        </section>
      </div>
    </details>
  )
}

export function MeuWhatsapp() {
  const qc = useQueryClient()
  // O técnico chega pela aba "Conexões" (o Renan, 24/12/2026); o gerente, por "Meu WhatsApp".
  const tecnico = useAuth((s) => s.escopo) === 'tecnico'
  const eu = useQuery({ queryKey: ['tecnico', 'eu'], queryFn: euTecnico })
  const wa = useQuery({ queryKey: ['tecnico', 'whatsapp'], queryFn: meuWhatsapp })

  const conectar = useMutation({
    mutationFn: async () => {
      const cfg = wa.data!
      if (!cfg.app_id || !cfg.config_id || !cfg.versao) {
        throw new Error('A conexão com a Meta não está completa na plataforma.')
      }
      await carregarSdk(cfg.app_id, cfg.versao)
      return conectarMeuWhatsapp(await abrirJanela(cfg))
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ['tecnico', 'whatsapp'] }),
  })

  const conectadas = (wa.data?.contas ?? []).filter((c) => c.estado === 'conectada')

  return (
    <Pagina
      titulo={tecnico ? 'Conexões' : 'Meu WhatsApp'}
      apoio="O seu WhatsApp Business no Gestão Solar: continua no celular, e só você vê as conversas"
    >
      {wa.isLoading || eu.isLoading ? (
        <Carregando />
      ) : wa.error ? (
        <Erro>{mensagemDeErro(wa.error)}</Erro>
      ) : (
        <div className="grid gap-3 max-w-2xl">
          {eu.data && !eu.data.meuplano.vinculado ? (
            <Aviso>
              Sua conta do meuPlano ainda não está ligada a esta. Sem isso, o número conecta
              mas os tickets não sabem que ele é seu. Peça ao gerente da empresa para ligar
              em Usuários.
            </Aviso>
          ) : eu.data ? (
            <p className="text-sm text-rotulo">
              Conta do meuPlano: <span className="text-forte">{eu.data.meuplano.nome ?? eu.data.meuplano.email}</span>
            </p>
          ) : null}

          {!wa.data?.pronto ? (
            <Aviso>
              A conexão com a Meta ainda não está configurada na plataforma. Fale com quem
              administra o Gestão Solar.
            </Aviso>
          ) : null}

          {(wa.data?.contas ?? []).length === 0 ? (
            <Vazio
              titulo="Nenhum número conectado"
              descricao="Conecte o WhatsApp Business que você usa com fabricantes e clientes."
            />
          ) : (
            (wa.data?.contas ?? []).map((c) => <Conta key={c.phone_number_id} conta={c} />)
          )}

          {conectadas.length === 0 ? (
            <Cartao className="p-5">
              {/* O botão no alto: o guia aberto é longo, e no celular ele ficaria várias telas abaixo. */}
              <div className="flex items-center justify-between gap-4 flex-wrap">
                <p className="text-forte font-semibold">Conectar meu WhatsApp Business</p>
                <button
                  className="btn-primario"
                  onClick={() => conectar.mutate()}
                  disabled={!wa.data?.pronto || conectar.isPending}
                >
                  {conectar.isPending ? 'Conectando…' : 'Conectar'}
                </button>
              </div>
              {conectar.error ? <Erro className="mt-3">{mensagemDeErro(conectar.error)}</Erro> : null}
              {conectar.data && !conectar.data.ok ? (
                <Erro className="mt-3">{conectar.data.detalhe}</Erro>
              ) : null}
              <div className="mt-4">
                <Guia aberto />
              </div>
            </Cartao>
          ) : (
            <Cartao className="p-5">
              <Guia aberto={false} />
            </Cartao>
          )}
        </div>
      )}
    </Pagina>
  )
}

function Conta({ conta }: { conta: ContaWhatsapp }) {
  const qc = useQueryClient()
  const [confirmando, setConfirmando] = useState(false)
  const desconectar = useMutation({
    mutationFn: () => desconectarMeuWhatsapp(conta.phone_number_id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['tecnico', 'whatsapp'] }),
  })
  const ligada = conta.estado === 'conectada'

  return (
    <Cartao className="p-5">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <p className="text-forte font-semibold">{conta.numero_exibicao ?? conta.phone_number_id}</p>
          <p className="text-sm text-rotulo mt-1">
            {conta.nome_verificado ?? 'sem nome verificado'}
            {' · '}
            {ligada ? `conectado em ${quando(conta.conectada_em)}` : `desconectado em ${quando(conta.desconectada_em)}`}
          </p>
        </div>
        <Selo tom={ligada ? 'ok' : 'alerta'}>{ligada ? 'Conectado' : 'Desconectado'}</Selo>
      </div>

      {conta.detalhe && (!ligada || conta.detalhe !== 'Conectado.') ? (
        ligada ? <Aviso>{conta.detalhe}</Aviso> : <Erro className="mt-3">{conta.detalhe}</Erro>
      ) : null}

      {ligada && conta.coexistencia ? (
        <p className="text-xs text-fraco mt-3">
          Este número continua no aplicativo do celular. Abra o WhatsApp Business no celular
          pelo menos a cada 14 dias: parado por mais tempo, a Meta desconecta o número daqui.
        </p>
      ) : null}

      {ligada ? (
        <div className="flex justify-end gap-2 mt-4">
          {confirmando ? (
            <>
              <span className="text-sm text-rotulo self-center">
                As conversas dos tickets param de passar por este número.
              </span>
              <button className="btn-secundario" onClick={() => setConfirmando(false)}>
                Cancelar
              </button>
              <button
                className="btn-primario"
                onClick={() => desconectar.mutate()}
                disabled={desconectar.isPending}
              >
                {desconectar.isPending ? 'Desconectando…' : 'Desconectar'}
              </button>
            </>
          ) : (
            <button className="btn-secundario" onClick={() => setConfirmando(true)}>
              Desconectar
            </button>
          )}
        </div>
      ) : null}
      {desconectar.error ? <Erro className="mt-3">{mensagemDeErro(desconectar.error)}</Erro> : null}
    </Cartao>
  )
}
