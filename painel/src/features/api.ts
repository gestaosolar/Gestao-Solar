/**
 * Tudo que o painel pede ao BFF, tipado num lugar só.
 *
 * Um arquivo em vez de um por tela: são vinte funções finas sobre o mesmo axios, e
 * espalhá-las esconderia o contrato, que é justamente o que precisa ficar visível.
 */

import axios from 'axios'

import { api, apiEmpresa, apiTecnico, aplicarInterceptores, baseDaApi } from '@/lib/api'

/* ------------------------------------------------------------------ tipos */

export type Produto = 'meuwatt' | 'meuplano'
export type SituacaoAcesso = 'nunca' | 'entregue' | 'usado'

export type ClienteResumo = {
  id: number
  nome: string
  apelido: string
  email: string | null
  empresa: string | null
  ativo: boolean
  usinas: number
  produtos: Produto[]
  acesso: SituacaoAcesso
}

/**
 * A conta do cliente num produto, e o estado da conexão com ela.
 *
 * `nome` e `email` não foram digitados por ninguém: são o que o produto respondeu quando
 * o token foi apresentado. É por isso que um token colado na ficha da pessoa errada
 * aparece na hora — a tela mostra o nome de quem o token realmente é.
 */
export type Vinculo = {
  produto: Produto
  usuario_remoto_id: string
  email: string | null
  nome: string | null
  vinculado_em: string
  /** A pessoa colou o token DELA (o adm vê só o fato: não tem token, nem o prefixo). */
  tem_token: boolean
  token_gravado_em: string | null
  estado: 'nunca' | 'ok' | 'falhou'
  detalhe: string | null
  usinas_visiveis: number | null
  /** O produto aceita "Entrar com Gestão Solar" para esta conta. */
  login_externo: boolean
}

export type UsinaDoCliente = {
  plant_link_id: number
  nome: string
  cidade: string | null
  uf: string | null
  tem_meuwatt: boolean
  /** Só no portal do fabricante (MICRO do meuWatt): não é "sem monitoramento". */
  tem_micro?: boolean
  tem_meuplano: boolean
}

export type ClienteDetalhe = {
  id: number
  nome: string
  apelido: string
  email: string | null
  empresa: string | null
  ativo: boolean
  acesso: SituacaoAcesso
  trocar_senha: boolean
  ultimo_login: string | null
  vinculos: Vinculo[]
  usinas: UsinaDoCliente[]
}



export type BlocoDiagnostico = { ok: boolean; detalhe: string; itens: Record<string, unknown>[] }

export type Diagnostico = {
  cliente: string
  usinas: UsinaDoCliente[]
  meuwatt: BlocoDiagnostico
  meuplano: BlocoDiagnostico
  /** O que o cliente vai encontrar na aba Cronograma do portal. Opcional enquanto uma
   *  aba antiga do painel conversa com a API nova: sem ele a tela só omite o bloco. */
  manutencao?: BlocoDiagnostico
}

export type Perfil = 'atendimento' | 'administrador'

/** Uma pessoa do staff: quem entra no painel com apelido e senha. */
export type Membro = {
  id: number
  nome: string
  apelido: string
  email: string | null
  perfil: Perfil
  ativo: boolean
  ultimo_login: string | null
  /** O que está GRAVADO. Administrador vem com a lista vazia e abre tudo pelo perfil —
   *  a tela desenha as caixinhas dele marcadas e desligadas, em vez de fingir que dá
   *  para desmarcar. */
  areas: string[]
}

/** Uma tela do painel que se concede a alguém. O catálogo vem do BFF. */
export type Area = {
  chave: string
  rotulo: string
  descricao: string
  /** `Operação` ou `Sistema` — o mesmo agrupamento do menu. */
  grupo: string
}

/** Quem sou eu e o que abro AGORA — o acesso muda no meio da sessão de 8 horas. */
export type Eu = {
  nome: string
  apelido: string
  perfil: Perfil
  areas: string[]
}

/* --------------------------------------------------------------- clientes */

export const listarClientes = () => api.get<ClienteResumo[]>('/clientes').then((r) => r.data)

export const obterCliente = (id: number) =>
  api.get<ClienteDetalhe>(`/clientes/${id}`).then((r) => r.data)

export const editarCliente = (id: number, dados: { nome?: string; ativo?: boolean }) => api.patch<ClienteResumo>(`/clientes/${id}`, dados).then((r) => r.data)

export const regenerarSenha = (id: number) =>
  api.post<{ senha_provisoria: string }>(`/clientes/${id}/senha`).then((r) => r.data)

/* ------------------------------------------------------------ permissões */

/**
 * O que o cliente pode receber no aplicativo.
 *
 * A rota devolve o CATÁLOGO inteiro com `concedida` marcada, e não só o concedido: é o
 * que permite desenhar as chaves desligadas. Uma lista só do concedido não teria como
 * mostrar o que ainda falta conceder.
 */
export type PermissaoDoCliente = {
  categoria: string
  categoria_rotulo: string
  subcategoria: string
  rotulo: string
  descricao: string
  concedida: boolean | null
}

export const permissoesDoCliente = (clienteId: number) =>
  api.get<PermissaoDoCliente[]>(`/clientes/${clienteId}/permissoes`).then((r) => r.data)

/** Substituição, não acréscimo: manda a lista COMPLETA de `categoria.subcategoria`. */
export const definirPermissoes = (clienteId: number, permissoes: string[]) =>
  api.put(`/clientes/${clienteId}/permissoes`, { permissoes })

/* ------------------------------------------- administração do WhatsApp */

/**
 * As credenciais da Meta, cadastradas na tela e guardadas pelo gateway.
 *
 * O BFF não guarda nada disso: ele repassa ao gateway, que cifra. Nenhum segredo volta por
 * estas rotas — o que chega é o prefixo do token, o estado e a data do último teste.
 */
export type CredenciaisWhatsapp = {
  configurada: boolean
  envio_pronto: boolean
  webhook_pronto: boolean
  phone_number_id?: string | null
  waba_id?: string | null
  app_id?: string | null
  /** A configuração do Embedded Signup — abre a janela da Meta para cada técnico. */
  es_config_id?: string | null
  numero_exibicao?: string | null
  token_prefixo?: string | null
  token_gravado_em?: string | null
  estado: string
  detalhe?: string | null
  testada_em?: string | null
  atualizada_em?: string | null
  atualizada_por?: string | null
  cifragem_disponivel: boolean
  /** O endereço a cadastrar no webhook da Meta. Vem do servidor: a tela não o monta. */
  webhook_url?: string | null
}

export type ResultadoWhatsapp = { ok: boolean; detalhe: string }

export type EventoWhatsapp = {
  evento: string
  ocorrido_em: string
  ator?: string | null
  token_prefixo?: string | null
  detalhe?: string | null
}

export const credenciaisWhatsapp = () =>
  api.get<CredenciaisWhatsapp>('/whatsapp').then((r) => r.data)

/** Campo de segredo vazio significa "não mexer": quem só corrigiu o WABA não tem o token. */
export const salvarCredenciaisWhatsapp = (dados: {
  phone_number_id: string
  waba_id?: string | null
  app_id?: string | null
  es_config_id?: string | null
  token?: string | null
  app_secret?: string | null
  verify_token?: string | null
}) => api.put<ResultadoWhatsapp>('/whatsapp', dados).then((r) => r.data)

export const testarCredenciaisWhatsapp = () =>
  api.post<ResultadoWhatsapp>('/whatsapp/testar').then((r) => r.data)

export const removerCredenciaisWhatsapp = () => api.delete('/whatsapp')

export const eventosWhatsapp = (limite = 30) =>
  api.get<EventoWhatsapp[]>('/whatsapp/eventos', { params: { limite } }).then((r) => r.data)

/** Um número da conta da Meta, como ela o descreve. */
export type NumeroWhatsapp = {
  id: string
  numero: string | null
  nome: string | null
  qualidade: string | null
  verificado: string | null
}

/** Um modelo de mensagem. `parametros` é quantos `{{n}}` o corpo espera. */
export type TemplateWhatsapp = {
  nome: string
  situacao: string
  categoria: string | null
  idioma: string | null
  corpo: string | null
  parametros: number
}

export const numerosWhatsapp = () =>
  api.get<NumeroWhatsapp[]>('/whatsapp/numeros').then((r) => r.data)

export const templatesWhatsapp = () =>
  api.get<TemplateWhatsapp[]>('/whatsapp/templates').then((r) => r.data)

export const enviarTesteWhatsapp = (dados: {
  telefone: string
  template: string
  parametros: string[]
}) =>
  api
    .post<{ ok: boolean; wamid: string | null; status: string; erro: string | null }>(
      '/whatsapp/enviar-teste',
      dados,
    )
    .then((r) => r.data)

/* ------------------------------------------------- central de notificações */

/**
 * O que o cliente recebe no WhatsApp, e de quais usinas.
 *
 * A matriz vem inteira — todo tipo × toda usina dele —, e não só o que está marcado: uma
 * lista do marcado não teria como desenhar o que falta marcar. O `contato` responde a outra
 * metade da pergunta, a que costuma ser esquecida: mesmo com tudo marcado, sem telefone e
 * sem aceite não sai nada.
 */
export type UsinaMarcada = {
  plant_link_id: number
  nome: string
  marcada: boolean
}

export type TipoDeNotificacao = {
  tipo: string
  rotulo: string
  descricao: string
  /** De qual produto vem o gatilho: meuWatt ou meuPlano. */
  origem: string
  usinas: UsinaMarcada[]
}

export type ContatoWhatsapp = {
  telefone: string | null
  telefone_exibicao: string | null
  e_celular: boolean
  aceite_em: string | null
  aceite_por: string | null
  apto: boolean
  /** A frase do que falta resolver. `null` quando está apto. */
  impedimento: string | null
}

export type CentralDeNotificacoes = {
  cliente: string
  contato: ContatoWhatsapp
  tipos: TipoDeNotificacao[]
  marcados: number
  sem_usinas: boolean
}

export type EnvioDeNotificacao = {
  tipo: string
  tipo_rotulo: string
  usina: string | null
  destino: string | null
  status: string
  erro: string | null
  criada_em: string
}

export const centralDeNotificacoes = (clienteId: number) =>
  api.get<CentralDeNotificacoes>(`/clientes/${clienteId}/notificacoes`).then((r) => r.data)

/** Telefone em texto livre — quem normaliza é o servidor, num lugar só. */
export const salvarContatoWhatsapp = (
  clienteId: number,
  dados: { telefone?: string | null; aceite?: boolean },
) =>
  api
    .patch<ContatoWhatsapp>(`/clientes/${clienteId}/notificacoes/contato`, dados)
    .then((r) => r.data)

/** Substituição: manda a matriz inteira, do jeito que ela deve ficar. */
export const definirNotificacoes = (
  clienteId: number,
  itens: { tipo: string; plant_link_id: number }[],
) => api.put(`/clientes/${clienteId}/notificacoes`, { itens })

export const historicoDeNotificacoes = (clienteId: number) =>
  api
    .get<EnvioDeNotificacao[]>(`/clientes/${clienteId}/notificacoes/historico`)
    .then((r) => r.data)

/* ------------------------------------------------------------------- sonda */

/**
 * `pendente` só existe no catálogo em repouso — é a rota que ainda não foi chamada nesta
 * sessão. Depois de sondar, toda rota está em um dos outros quatro estados.
 */
export type SituacaoRota = 'ok' | 'falhou' | 'pulada' | 'nao_sondada' | 'pendente'

export type RotaSondada = {
  chave: string
  metodo: string
  caminho: string
  /** O que esta rota sustenta do lado de cá — o que quebra no app se ela cair. */
  alimenta: string
  essencial: boolean
  situacao: SituacaoRota
  status: number | null
  ms: number | null
  detalhe: string | null
  itens: number | null
  campos: string[]
}

export type Varredura = {
  produto: Produto
  base_url: string | null
  ok: boolean
  detalhe: string
  executada_em: string
  rotas: RotaSondada[]
}

/** O catálogo, sem chamar nada. Abre instantâneo e vale mesmo com a ponte fora do ar. */
export const listarRotas = (produto: Produto) =>
  api.get<Varredura>(`/integracoes/${produto}/rotas`).then((r) => r.data)

/** A porta do bot do helper: declarada (não sondada — exige o token de cada pessoa), com o
 *  selo de alcance (túnel e VPN até as usinas) no alto. */
export const rotasDoHelper = () =>
  api.get<Omit<Varredura, 'produto'> & { produto: 'helper' }>('/helper/rotas').then((r) => r.data)

export const rotasDoMeuGuarda = () =>
  api.get<Omit<Varredura, 'produto'> & { produto: 'meuguarda' }>('/meuguarda/rotas').then((r) => r.data)

/** Exercita o catálogo inteiro com a conexão DA EMPRESA escolhida (a plataforma não tem
 *  token). Uma dúzia de chamadas ao produto. */
export const sondarRotas = (produto: Produto, empresaId: number) =>
  api
    .post<Varredura>(`/integracoes/${produto}/rotas/sondar`, null, { params: { empresa_id: empresaId } })
    .then((r) => r.data)

/* ------------------------------------------------------------ diagnóstico */

export const carregarDiagnostico = (clienteId: number) =>
  api.get<Diagnostico>(`/clientes/${clienteId}/diagnostico`).then((r) => r.data)

/* ---------------------------------------------- usuários do sistema (staff) */

export const meuAcesso = () => api.get<Eu>('/eu').then((r) => r.data)

export const catalogoDeAreas = () => api.get<Area[]>('/areas').then((r) => r.data)

export const listarUsuarios = () => api.get<Membro[]>('/usuarios').then((r) => r.data)

export const criarUsuario = (dados: {
  nome: string
  apelido: string
  email?: string | null
  perfil: Perfil
  senha: string
  areas: string[]
}) => api.post<Membro>('/usuarios', dados).then((r) => r.data)

/** `areas` é a lista COMPLETA: o que não vier é revogado. Omitir não mexe em acesso. */
export const editarUsuario = (
  id: number,
  dados: { perfil?: Perfil; ativo?: boolean; areas?: string[] },
) => api.patch<Membro>(`/usuarios/${id}`, dados).then((r) => r.data)

/** O administrador define a senha nova. Não é a provisória do cliente: o staff não tem
 *  tela de troca, então o que for definido aqui é a senha dele. */
export const redefinirSenhaUsuario = (id: number, senha: string) =>
  api.put<void>(`/usuarios/${id}/senha`, { senha }).then(() => undefined)

/* --------------------------------------------------- empresas (a plataforma) */

export type Empresa = {
  id: number
  nome: string
  documento: string | null
  ativa: boolean
  /** Quem é da empresa (de origem ou também dela), e por papel. */
  usuarios: number
  gerentes: number
  tecnicos: number
  donos: number
  usinas: number
  /** Para qual empresa de cada produto esta linha aponta. Sem nenhum dos dois, ela é
   *  fantasma: aparece na lista e todas as telas dela vêm vazias. */
  mw_enterprise_id: number | null
  mp_tenant_id: number | null
  /** O estado da conta DA EMPRESA em cada produto (`ok` · `falhou` · `nunca`); nulo = o
   *  gerente ainda não conectou. Só o estado — o token é dela. */
  conexao_meuwatt: string | null
  conexao_meuplano: string | null
}

export const listarEmpresas = () => api.get<Empresa[]>('/empresas').then((r) => r.data)

/** Todas as usinas do sistema, com a empresa dona — o inventário do adm (só leitura: trazer
 *  e casar usina é do gerente, no oem-gs). */
export type UsinaDaPlataforma = {
  id: number
  nome: string
  cidade: string | null
  uf: string | null
  kwp: number | null
  tem_meuwatt: boolean
  tem_meuplano: boolean
  /** Só no portal do fabricante (MICRO do meuWatt). */
  tem_micro?: boolean
  dono_id: number | null
  dono_nome: string | null
  empresa_id: number | null
  empresa: string | null
  no_app: boolean
}

export const usinasDaPlataforma = () => api.get<UsinaDaPlataforma[]>('/usinas').then((r) => r.data)

export const obterEmpresa = (id: number) => api.get<Empresa>(`/empresas/${id}`).then((r) => r.data)

export const criarEmpresa = (dados: { nome: string; documento?: string | null }) =>
  api.post<Empresa>('/empresas', dados).then((r) => r.data)

export const editarEmpresa = (
  id: number,
  dados: { nome?: string; documento?: string | null; ativa?: boolean },
) => api.patch<Empresa>(`/empresas/${id}`, dados).then((r) => r.data)

/* ------------------------------------------ o portão do gerente da empresa */

/**
 * As chamadas do OUTRO portão, e por isso no outro cliente (`apiEmpresa`).
 *
 * Nenhuma delas manda `empresa_id`: o recorte sai da sessão, no servidor. Um parâmetro de
 * empresa aqui seria a porta para ler a carteira do concorrente trocando um número.
 */

export type EuNaEmpresa = {
  nome: string
  apelido: string
  empresa: string
  empresa_id: number
}

export type UsinaDaEmpresa = {
  id: number
  nome: string
  cidade: string | null
  uf: string | null
  kwp: number | null
  ativo: boolean
  clientes: number
}

export type ClienteDaEmpresa = {
  id: number
  nome: string
  apelido: string
  email: string | null
  ativo: boolean
  usinas: number
}

export type UsuarioDaEmpresa = {
  id: number
  nome: string
  apelido: string
  perfil: string
  ativo: boolean
  /** É desta empresa de origem (falso: membro vindo de outra O&M, cujo cadastro é cuidado lá). */
  de_origem?: boolean
}

export const euNaEmpresa = () => apiEmpresa.get<EuNaEmpresa>('/eu').then((r) => r.data)

export const usinasDaEmpresa = () =>
  apiEmpresa.get<UsinaDaEmpresa[]>('/usinas').then((r) => r.data)

export const clientesDaEmpresa = () =>
  apiEmpresa.get<ClienteDaEmpresa[]>('/clientes').then((r) => r.data)

export const usuariosDaEmpresa = () =>
  apiEmpresa.get<UsuarioDaEmpresa[]>('/usuarios').then((r) => r.data)

export type ConexaoDaEmpresa = {
  produto: Produto
  configurada: boolean
  base_url: string | null
  estado: string
  detalhe: string | null
  testada_em: string | null
  usinas_visiveis: number | null
  token_prefixo: string | null
  token_dono_nome: string | null
  token_dono_email: string | null
  token_gravado_em: string | null
  /** `false` = quem responde por este produto ainda é a credencial da PLATAFORMA. */
  propria: boolean
}

export type TesteDaConexao = {
  ok: boolean
  detalhe: string
  usinas_visiveis: number | null
  dono_nome: string | null
  dono_email: string | null
}

export const conexoesDaEmpresa = () =>
  apiEmpresa.get<ConexaoDaEmpresa[]>('/conexoes').then((r) => r.data)

export const conectarEmpresa = (produto: Produto, dados: { base_url: string; token: string }) =>
  apiEmpresa.put<TesteDaConexao>(`/conexoes/${produto}/token`, dados).then((r) => r.data)

export const desconectarEmpresa = (produto: Produto) =>
  apiEmpresa.delete<void>(`/conexoes/${produto}/token`).then(() => undefined)

export type EmpresaDoProduto = {
  id: number
  nome: string
  documento: string | null
  usinas: number | null
  pessoas: number | null
  escolhida: boolean
}

export type CatalogoDeEmpresas = {
  meuwatt: EmpresaDoProduto[]
  meuplano: EmpresaDoProduto[]
  mw_enterprise_id: number | null
  mp_tenant_id: number | null
  avisos: string[]
}

/**
 * O catálogo e o vínculo vivem no portão da EMPRESA, não no do painel.
 *
 * Quem casa a empresa é quem tem o token, e isso é o gerente: a plataforma cadastra a
 * empresa e o usuário dela, e não tem credencial no meuWatt nem no meuPlano. Montar a
 * lista com a credencial de serviço mostraria a carteira de quem a gerou — que não é a do
 * inquilino.
 */
export const catalogoDeVinculos = () =>
  apiEmpresa.get<CatalogoDeEmpresas>('/vinculos/catalogo').then((r) => r.data)

/** Campo ausente mantém o vínculo; `null` explícito descasa. */
export const salvarVinculos = (dados: {
  mw_enterprise_id?: number | null
  mp_tenant_id?: number | null
}) =>
  apiEmpresa
    .put<{ mw_enterprise_id: number | null; mp_tenant_id: number | null }>('/vinculos', dados)
    .then((r) => r.data)

/* ------------------------------------------------ os papéis de uma pessoa */

export type Papel = {
  apelido: string
  nome: string
  escopo: 'painel' | 'empresa' | 'cliente'
  perfil: string
  empresa: string | null
  atual: boolean
  /** Trocar para este papel exige a senha dele — vale para as contas da plataforma. */
  exige_senha: boolean
  /** E o código do autenticador dele: a conta exige a verificação em duas etapas. */
  exige_codigo: boolean
}

export type TrocaDePapel = {
  token: string
  expira_em: string
  apelido: string
  nome: string
  escopo: 'painel' | 'empresa' | 'cliente'
  perfil: string
  empresa: string | null
}

/** A rota atravessa os três portões, então mora fora do prefixo do painel. */
const sessao = axios.create({ baseURL: `${baseDaApi()}/api/sessao`, timeout: 30000 })
aplicarInterceptores(sessao)

export const meusPapeis = () => sessao.get<Papel[]>('/papeis').then((r) => r.data)

export const trocarDePapel = (apelido: string, senha?: string, codigo?: string) =>
  sessao.post<TrocaDePapel>('/trocar', { apelido, senha: senha ?? null, codigo: codigo || null }).then((r) => r.data)

/** Os produtos que esta sessão abre pelo Gestão Solar (o gerente liberou): os botões do menu. */
export type ProdutoDaSessao = { produto: string; nome: string; url: string }
export const produtosDaSessao = () => sessao.get<ProdutoDaSessao[]>('/produtos').then((r) => r.data)

/** A volta é deste sistema? 204 = é; 400 = não é (a página nem manda ao login). */
export const conferirVolta = (produto: string, volta: string) =>
  sessao.get(`/${encodeURIComponent(produto)}/volta`, { params: { volta } })

/** A asserção do produto (meuGuarda, TermoVision) para a sessão deste portão, já no endereço de volta (`#assercao=`). */
export const entrarNoProduto = (produto: string, volta: string) =>
  sessao.post<{ url: string }>(`/${encodeURIComponent(produto)}`, { volta }).then((r) => r.data)

/* ------------------------------------------- agrupar contas (administrador) */

export type ContaParaAgrupar = {
  id: number
  apelido: string
  nome: string
  perfil: string
  empresa: string | null
  pessoa_id: number | null
  pessoa_nome: string | null
}

export const contasParaAgrupar = () =>
  api.get<ContaParaAgrupar[]>('/pessoas/contas').then((r) => r.data)

export const agruparContas = (dados: { nome: string; apelidos: string[] }) =>
  api.post<{ id: number; nome: string; contas: string[] }>('/pessoas', dados).then((r) => r.data)

export const desagruparConta = (apelido: string) =>
  api.delete<void>(`/pessoas/${apelido}`).then(() => undefined)

/** O que o gerente liberou no assistente, por produto. */
export type ProdutoDoBot = 'bot_meuplano' | 'bot_meuwatt' | 'bot_helper' | 'bot_meuguarda' | 'bot_minhafatura'

/** Uma conta como a PLATAFORMA a vê: papel, empresas, celular, bot e se a pessoa tem o
 *  token dela — nunca o token. */
export type UsuarioDaEmpresaAdmin = {
  id: number
  nome: string
  apelido: string
  perfil: string
  ativo: boolean
  email: string | null
  ultimo_login: string | null
  telefone: string | null
  /** Usinas concedidas (as desta empresa, na lista de uma empresa). */
  usinas: number
  /** Liberado pelo gerente, e o que responde de fato (liberado E com o token dela). */
  bot: ProdutoDoBot[]
  bot_ativo: ProdutoDoBot[]
  /** Produtos em que a pessoa tem o token DELA — e de quem o produto disse que ele é. */
  tokens: Produto[]
  tokens_de: Partial<Record<Produto, string>>
  /** A empresa que cuida da conta, quando não é a desta lista. */
  cuidada_por: string | null
  outras_empresas: string[]
  /** Está no MEU grupo de papéis — é a que aparece em "Trocar papel". */
  minha: boolean
  /** A verificação em duas etapas: `desligada`, `ativa`, `a_cadastrar` ou `nao_exigida`. */
  duas_etapas?: string
  /** Edita a Central de notificações desta empresa (concedido aqui, pelo administrador). */
  central_editar?: boolean
}

/** Concede ou tira "Editar a Central de notificações" (só o administrador da plataforma; motivo obrigatório). */
export const permissaoDaCentral = (empresaId: number, usuarioId: number, concedida: boolean, motivo: string) =>
  api
    .put<UsuarioDaEmpresaAdmin>(`/empresas/${empresaId}/usuarios/${usuarioId}/central`, { concedida, motivo })
    .then((r) => r.data)

export const usuariosDaEmpresaAdmin = (empresaId: number) =>
  api.get<UsuarioDaEmpresaAdmin[]>(`/empresas/${empresaId}/usuarios`).then((r) => r.data)

export type PapelNaEmpresa = 'cliente' | 'gestor_empresa' | 'tecnico'

export const editarUsuarioDaEmpresa = (
  empresaId: number,
  usuarioId: number,
  dados: { ativo?: boolean; senha?: string; perfil?: PapelNaEmpresa },
) =>
  api
    .patch<UsuarioDaEmpresaAdmin>(`/empresas/${empresaId}/usuarios/${usuarioId}`, dados)
    .then((r) => r.data)

/** A senha provisória aparece UMA vez — entregue com o apelido, que é o que autentica. */
export const criarUsuarioDaEmpresa = (
  empresaId: number,
  dados: { nome: string; apelido: string; email?: string | null; perfil: PapelNaEmpresa },
) =>
  api
    .post<{ id: number; nome: string; apelido: string; senha: string }>(
      `/empresas/${empresaId}/usuarios`,
      dados,
    )
    .then((r) => r.data)

/** Põe uma conta que JÁ EXISTE nesta empresa, sem tirar das outras. */
export const porUsuarioNaEmpresa = (empresaId: number, usuarioId: number) =>
  api.put<UsuarioDaEmpresaAdmin>(`/empresas/${empresaId}/usuarios/${usuarioId}`).then((r) => r.data)

/** Tira a conta desta empresa (e as usinas que ela recebia daqui). A conta continua existindo. */
export const tirarUsuarioDaEmpresa = (empresaId: number, usuarioId: number) =>
  api.delete<void>(`/empresas/${empresaId}/usuarios/${usuarioId}`).then(() => undefined)

/* ------------------------------------------ todos os usuários (o inverso de Empresas) */

export type EmpresaDaConta = { id: number; nome: string; origem: boolean }

export type Conta = UsuarioDaEmpresaAdmin & {
  da_plataforma: boolean
  areas: string[]
  /** A de origem primeiro. Vazio numa conta que não é da plataforma = sem empresa. */
  empresas: EmpresaDaConta[]
  /** O texto livre antigo ("Eninsa"), só na conta sem empresa: a pista de onde pôr. */
  empresa_antiga: string | null
}

export const todasAsContas = () => api.get<Conta[]>('/contas').then((r) => r.data)

/** Renova a senha / desativa uma conta de EMPRESA (a da plataforma usa `/usuarios`). */
export const editarConta = (id: number, dados: { ativo?: boolean; senha?: string }) =>
  api.patch<Conta>(`/contas/${id}`, dados).then((r) => r.data)

/* ------------------------------------------------------------- log do bot */

export type RegistroBot = {
  id: number
  em: string
  telefone: string
  usuario_id: number | null
  usuario: string | null
  apelido: string | null
  empresa: string | null
  /** `automacao`: o aviso de uma regra que entrou na conversa (não é resposta a uma mensagem). */
  resultado: 'respondeu' | 'a_conferir' | 'sem_conta' | 'nao_liberado' | 'sem_texto' | 'zerou' | 'calou' | 'atrasada' | 'erro' | 'automacao'
  ferramentas: string[]
  pergunta: string | null
  resposta: string | null
  duracao_ms: number | null
  erro: string | null
  /** O medidor de tokens (desde 17/11/2026; antes, nulo): chamadas à IA e os tokens desta mensagem. */
  chamadas_ia: number | null
  tokens_entrada: number | null
  tokens_cache: number | null
  tokens_saida: number | null
}

/** Uma linha do medidor de tokens: um dia, um mês, uma pessoa ou o total do período. */
export type UsoLinha = {
  chave: string
  rotulo: string
  mensagens: number
  chamadas_ia: number
  entrada: number
  /** a parte da entrada que veio do cache (mais barata) */
  cache: number
  saida: number
  total: number
}

export type UsoDoBot = {
  de: string
  ate: string
  medido_desde: string | null
  total: UsoLinha
  por_dia: UsoLinha[]
  por_mes: UsoLinha[]
  por_pessoa: UsoLinha[]
}

/** O medidor de tokens do bot, no adm-gs: todas as empresas ou uma. */
export const usoDoBot = (filtro: { de?: string; ate?: string; empresa_id?: number }) =>
  api.get<UsoDoBot>('/whatsapp/bot/uso', { params: filtro }).then((r) => r.data)

/** O mesmo medidor no oem-gs: as pessoas que a empresa da sessão cuida. */
export const usoDoBotDaEmpresa = (filtro: { de?: string; ate?: string }) =>
  apiEmpresa.get<UsoDoBot>('/bot/uso', { params: filtro }).then((r) => r.data)

export const logDoBot = (filtro: { empresa_id?: number; usuario_id?: number; resultado?: string } = {}) =>
  api.get<RegistroBot[]>('/whatsapp/bot/registros', { params: filtro }).then((r) => r.data)

/** Se o bot está OUVINDO (e não só configurado): entregas paradas no gateway, mensagens que
 *  o bot ainda não recebeu, e as últimas datas. */
export type SaudeDoCanal = {
  ouvindo: boolean
  resumo: string
  eventos_parados: number | null
  eventos_com_erro: number | null
  ultimo_erro: string | null
  mensagens_sem_aviso: number | null
  ultima_recebida_em: string | null
  ultima_entregue_em: string | null
  ultima_resposta_em: string | null
  /** O helper responde ao bot agora? `null` = não configurado neste ambiente. */
  helper_alcancavel: boolean | null
  helper_resumo: string | null
  /** A causa, curta ("VPN das usinas parada" / "helper fora do ar"), para o selo. */
  helper_rotulo: string | null
}

export const saudeDoCanal = () => api.get<SaudeDoCanal>('/whatsapp/saude').then((r) => r.data)

/** O mesmo log, no oem-gs: só as pessoas que a empresa da sessão cuida. */
export const logDoBotDaEmpresa = () =>
  apiEmpresa.get<RegistroBot[]>('/bot/registros').then((r) => r.data)

/** Se o bot está recebendo as mensagens (o canal é da plataforma; o detalhe fica no adm-gs). */
export const botOuvindo = () =>
  apiEmpresa
    .get<{
      ouvindo: boolean
      resumo: string
      helper_alcancavel: boolean | null
      helper_resumo: string | null
      helper_rotulo: string | null
      /** A última mensagem das pessoas da empresa que recebeu resposta (também a que respondeu com aviso). */
      ultima_resposta_em: string | null
    }>(
      '/bot/saude',
    )
    .then((r) => r.data)

/* ------------------------------------------- automações (oem-gs, 26/11/2026) */

/** `concluida`: o lembrete de uma vez que já tocou (não liga de novo; só se apaga). */
export type SituacaoDaRegra = 'ligada' | 'ensaio' | 'pausada' | 'concluida'

/** Uma regra (ou lembrete) que alguém da empresa criou pelo bot. Os rótulos vêm prontos do BFF. */
export type RegraDeAutomacao = {
  id: number
  dono: string
  dono_apelido: string
  nome: string
  /** o gatilho em palavras ("de segunda a sexta às 19:00: o resumo da geração") */
  quando: string
  /** em quais usinas, em palavras ("todas as usinas menos Tiete"); null no lembrete */
  onde: string | null
  /** por onde avisa ("WhatsApp e aplicativo") */
  entrega_rotulo: string
  /** horario | uma_vez | leitura | camera */
  gatilho_tipo: string
  situacao: SituacaoDaRegra
  /** "Ligada", "Em ensaio"… e " · cega" quando alguma usina da regra está sem dado */
  situacao_rotulo: string
  /** o que a situação quer dizer, numa linha */
  situacao_ajuda: string
  /** a agenda pronta: "Próxima vez: 26/11 19:00", "Última conferência: 04:37", "Pausada: não confere"… */
  agenda_rotulo: string
  /** as palavras da pessoa ao pedir */
  texto_original: string | null
  /** só no horário e no lembrete, ligada ou em ensaio (na leitura e na câmera o motor confere sem hora marcada) */
  proxima_em: string | null
  /** a última vez que o motor conferiu esta regra */
  ultima_volta_em: string | null
  ultimo_disparo: { em: string; evento: string; evento_rotulo: string; status: string; status_rotulo: string } | null
  /** a frase pronta: onde está cega e as que leem ("Cega em Pirapozinho desde 04:12 (motivo) · a outra lê") */
  cega: string | null
  /** os avisos que o ensaio guardou só no registro */
  ensaio_segurados: number
  ultimo_erro: string | null
  criada_em: string
}

export type DisparoDeAutomacao = {
  id: number
  em: string
  evento: string
  evento_rotulo: string
  ensaio: boolean
  texto: string
  canal: string | null
  canal_rotulo: string
  status: string
  status_rotulo: string
  erro: string | null
  usina: string | null
  /** os valores lidos que provaram o disparo, em linhas prontas ("Fase A: 0 V (ok)", "Leitura de 14:12") */
  leitura_linhas: string[]
  leitura: Record<string, unknown> | null
}

export type ListaDeAutomacoes = {
  regras: RegraDeAutomacao[]
  /** `ultima_volta`: a deste processo, desde a última publicação (nula = ainda não deu a primeira); `iniciado_em`:
   *  quando a tarefa do motor subiu neste processo (nula = não subiu); `agora`: a hora do servidor, com que a tela
   *  compara as duas (nunca o relógio do navegador) */
  motor: { ligado: boolean; ultima_volta: string | null; iniciado_em: string | null; agora: string }
}

export const automacoesDaEmpresa = () => apiEmpresa.get<ListaDeAutomacoes>('/automacoes').then((r) => r.data)

export const mudarAutomacao = (id: number, situacao: Exclude<SituacaoDaRegra, 'concluida'>) =>
  apiEmpresa.patch<RegraDeAutomacao>(`/automacoes/${id}`, { situacao }).then((r) => r.data)

export const apagarAutomacao = (id: number) => apiEmpresa.delete<void>(`/automacoes/${id}`).then(() => undefined)

/** Os 50 últimos avisos da regra, o mais novo primeiro. */
export const disparosDaAutomacao = (id: number) =>
  apiEmpresa.get<DisparoDeAutomacao[]>(`/automacoes/${id}/disparos`).then((r) => r.data)

/* ------------------------------------------------ um usuário em mais de uma empresa */

export type EmpresaDaSessao = { id: number; nome: string; ativa: boolean; origem: boolean; atual: boolean }

export const minhasEmpresas = () => sessao.get<EmpresaDaSessao[]>('/empresas').then((r) => r.data)

export const trocarDeEmpresa = (empresaId: number) =>
  sessao.post<TrocaDePapel>('/empresa', { empresa_id: empresaId }).then((r) => r.data)

/** Trocar a PRÓPRIA senha — vale para os três portões, por isso fora do prefixo do painel. As outras sessões acabam;
 *  volta a sessão nova DESTE aparelho, do mesmo portão. */
export const trocarMinhaSenha = (dados: { senha_atual: string; senha_nova: string }) =>
  sessao.post<{ token: string; expira_em: string }>('/senha', dados).then((r) => r.data)

/* ------------------------------- o gerente opera a empresa dele (com o token) */

export type CandidataDeUsina = { mp_usina_id: number; nome: string; motivos: string[] }

export type LinhaDeUsina = {
  chave: string
  nome: string
  plant_link_id: number | null
  mw_slug: string | null
  mp_usina_id: number | null
  cidade: string | null
  uf: string | null
  kwp: number | null
  origem: 'ambos' | 'meuwatt' | 'meuplano' | 'micro' | 'termovision'
  no_app: boolean
  mw_micro_plant_id: number | null
  par_provavel_mw: string | null
  par_provavel_nome: string | null
  /** As candidatas do meuPlano, da mais provável para a menos. */
  candidatos: CandidataDeUsina[]
  /** O código do GS (GS-0006), o mesmo em todos os sistemas; nulo enquanto a usina não está aqui. */
  codigo: string | null
}

export type CatalogoDeUsinas = {
  linhas: LinhaDeUsina[]
  /** Quantas a empresa escolheu não ver. */
  ocultas: number
  /** Todas as do meuPlano, para casar à mão quando a sugestão não serve. */
  usinas_do_meuplano: { id: number; nome: string }[]
  avisos: string[]
}

export const catalogoDeUsinas = () =>
  apiEmpresa.get<CatalogoDeUsinas>('/usinas/catalogo').then((r) => r.data)

export const salvarUsinaDaEmpresa = (dados: {
  plant_link_id?: number | null
  mw_slug?: string | null
  mp_usina_id?: number | null
  mw_micro_plant_id?: number | null
  /** Só ao trazer e ao renomear; ausente, o servidor mantém o nome. */
  nome?: string
  cidade?: string | null
  uf?: string | null
  kwp?: number | null
  no_app?: boolean
}) => apiEmpresa.put<LinhaDeUsina>('/usinas', dados).then((r) => r.data)

/* Os dados básicos da usina moram no GS (Plano Casa GS, R10): o gerente edita aqui, os
   sistemas da família editam pela porta deles, e cada mudança fica no histórico. */

export type HistoricoDaUsina = {
  em: string
  campo: string
  rotulo: string
  antes: string | null
  depois: string | null
  /** Quem mudou (nulo quando foi o próprio sistema, como a importação). */
  por: string | null
  /** De onde veio: Gestão Solar ou o nome do sistema. */
  sistema: string
  motivo: string
}

export type DadosDaUsina = {
  id: number
  codigo: string
  nome: string
  endereco: string | null
  cidade: string | null
  uf: string | null
  latitude: number | null
  longitude: number | null
  kwp: number | null
  atualizado_em: string | null
  mw_slug: string | null
  mp_usina_id: number | null
  tv_codigo: string | null
  historico: HistoricoDaUsina[]
}

export type MudancaDeDados = Partial<
  Pick<DadosDaUsina, 'nome' | 'endereco' | 'cidade' | 'uf' | 'latitude' | 'longitude' | 'kwp'>
>

export const dadosDaUsina = (id: number) =>
  apiEmpresa.get<DadosDaUsina>(`/usinas/${id}/dados`).then((r) => r.data)

export const salvarDadosDaUsina = (id: number, dados: MudancaDeDados) =>
  apiEmpresa.patch<DadosDaUsina>(`/usinas/${id}/dados`, dados).then((r) => r.data)

/** Um dispositivo do índice (a POSIÇÃO do equipamento na usina) com o nó do meuPlano dele. */
export type DispositivoDaUsina = {
  gd: number
  /** O número no GS, como a tela mostra (GD-000021). */
  codigo: string
  tipo: string
  tipo_rotulo: string
  nome: string
  /** Falso = não veio na última lista do meuWatt (a posição fica). */
  ativo: boolean
  /** O nó já gravado; `rotulo` nulo quando o meuPlano não foi lido agora. */
  no: { id: number; rotulo: string | null } | null
  /** O nó que o GS propõe, com o porquê. Nunca é gravado sem a pessoa salvar. */
  sugestao: { node_id: number; base: 'numero' | 'ordem'; motivo: string } | null
  filhos: DispositivoDaUsina[]
  /** Só no inversor: as strings dele no índice e quantas já têm nó no meuPlano (ligadas pela rotina de lá). */
  strings: number
  strings_ligadas: number
}

export type NoCandidato = { id: number; codigo: string; nome: string; local: string; rotulo: string }

export type EquipamentosDaUsina = {
  usina_id: number
  usina_codigo: string
  usina_nome: string
  dispositivos: DispositivoDaUsina[]
  /** Os nós do meuPlano que podem ser cada tipo de dispositivo (transformador, inversor). */
  candidatos: Record<string, NoCandidato[]>
  /** Falso = os nós não vieram agora; `aviso` diz por quê. */
  meuplano_lido: boolean
  aviso: string | null
  /** `ligados` e `total` contam os transformadores e os inversores (os que a tela mostra). */
  ligados: number
  total: number
  /** As strings da usina no índice e quantas já têm nó no meuPlano: a tela só diz a conta. */
  strings: number
  strings_ligadas: number
  /** Os relés, as estações e os medidores da fronteira, cada tipo no grupo dele. A pessoa escolhe o nó de cada um
   *  (os candidatos vêm em `candidatos[tipo]`); não há sugestão. */
  grupos: {
    tipo: string
    titulo: string
    itens: {
      gd: number
      codigo: string
      nome: string
      ativo: boolean
      /** O transformador em que está, quando está em um. */
      debaixo_de: string | null
      no: { id: number; rotulo: string | null } | null
    }[]
  }[]
}

export const equipamentosDaUsina = (id: number) =>
  apiEmpresa.get<EquipamentosDaUsina>(`/usinas/${id}/dispositivos`).then((r) => r.data)

export const salvarNosDosEquipamentos = (id: number, nos: { gd: number; node_id: number | null }[]) =>
  apiEmpresa.put<EquipamentosDaUsina>(`/usinas/${id}/dispositivos/nos`, { nos }).then((r) => r.data)

export type UsinaAConfirmar = {
  id: number
  /** O sistema onde ela foi criada (TermoVision, meuPlano, meuWatt). */
  sistema: string
  referencia: string
  dados: {
    nome: string
    cidade: string | null
    uf: string | null
    endereco: string | null
    latitude: number | null
    longitude: number | null
    kwp: number | null
  }
  em: string
  /** Quem pediu no outro sistema (nulo na importação). */
  pedido_por: string | null
  decidido_em: string | null
  parecidas: {
    gs: number
    codigo: string
    nome: string
    distancia_km: number | null
    pelo_nome: boolean
    ativo: boolean
  }[]
}

export const usinasAConfirmar = (descartadas = false) =>
  apiEmpresa
    .get<UsinaAConfirmar[]>('/usinas/a-confirmar', { params: descartadas ? { descartadas: true } : {} })
    .then((r) => r.data)

export const decidirUsinaAConfirmar = (
  id: number,
  decisao: 'mesma' | 'outra' | 'descartar' | 'reabrir',
  gs?: number,
) =>
  apiEmpresa
    .post<{ decisao: string; usina: { id: number; codigo: string; nome: string } | null }>(
      `/usinas/a-confirmar/${id}`,
      { decisao, gs },
    )
    .then((r) => r.data)

/* As proprietárias, as donas das usinas (Plano Casa GS, R11). A gestão delas continua no
   meuPlano; aqui é a dona de cada usina e de quem cada dono de usina é. */

export type ItemDaProprietaria = { id: number; nome: string; codigo: string }

export type Proprietaria = {
  id: number
  nome: string
  documento: string | null
  mp_owner_id: number | null
  ativa: boolean
  usinas: ItemDaProprietaria[]
  pessoas: ItemDaProprietaria[]
  /** só na criação: o que não deu certo no meuPlano */
  aviso?: string | null
}

export const proprietarias = () => apiEmpresa.get<Proprietaria[]>('/proprietarias').then((r) => r.data)

export const criarProprietaria = (dados: { nome: string; documento?: string | null }) =>
  apiEmpresa.post<Proprietaria>('/proprietarias', dados).then((r) => r.data)

export const alterarProprietaria = (
  id: number,
  dados: { nome?: string; documento?: string | null; ativa?: boolean },
) => apiEmpresa.patch<Proprietaria>(`/proprietarias/${id}`, dados).then((r) => r.data)

export const usinasDaProprietaria = (id: number, ids: number[]) =>
  apiEmpresa.put<Proprietaria>(`/proprietarias/${id}/usinas`, { ids }).then((r) => r.data)

export const pessoasDaProprietaria = (id: number, ids: number[]) =>
  apiEmpresa.put<Proprietaria>(`/proprietarias/${id}/pessoas`, { ids }).then((r) => r.data)

export type UsinaNova = {
  id: number | null
  codigo: string | null
  sistemas: string[]
  parecidas: { gs: number; nome: string; distancia_km: number | null; pelo_nome: boolean }[]
}

/** A usina nasce no GS e o GS a cria no meuPlano (docs/USINA_NASCE_NO_GS.md). 409 = parecidas: vêm na resposta. */
export const criarUsinaNova = (dados: {
  nome: string
  cidade?: string | null
  uf?: string | null
  kwp?: number | null
  proprietaria_id?: number | null
  mesmo_assim?: boolean
}) =>
  apiEmpresa
    .post<UsinaNova>('/usinas/nova', dados, { validateStatus: (s) => s === 201 || s === 409 })
    .then((r) => r.data)

export const darUsinasDaProprietaria = (id: number) =>
  apiEmpresa
    .post<{ pessoas: Record<string, number> }>(`/proprietarias/${id}/dar-usinas`)
    .then((r) => r.data)

export const importarProprietarias = () =>
  apiEmpresa.post<{ feito: string[] }>('/proprietarias/importar').then((r) => r.data)

export const criarClienteDaEmpresa = (dados: {
  nome: string
  apelido: string
  email?: string | null
  /** `cliente` (dono de usina), `gestor_empresa` ou `tecnico`. Os papéis de uma empresa. */
  perfil?: 'cliente' | 'gestor_empresa' | 'tecnico'
  telefone?: string | null
  /** Puxar do meuPlano: a pessoa de lá a que a conta nasce ligada. */
  mp_user_id?: number | null
}) =>
  apiEmpresa
    .post<{ id: number; nome: string; apelido: string; senha: string; avisos?: string[] }>('/clientes', dados)
    .then((r) => r.data)

export const definirUsinasDoCliente = (clienteId: number, plant_link_ids: number[]) =>
  apiEmpresa.put<void>(`/clientes/${clienteId}/usinas`, { plant_link_ids }).then(() => undefined)

/** A micro usina vista pela EMPRESA: traz junto com qual usina daqui ela já está casada. */
export type MicroDaEmpresa = {
  id: number
  nome: string
  kwp: number | null
  estacoes: string[]
  plant_link_id: number | null
  usina_nome: string | null
}

export const microUsinasDaEmpresa = () =>
  apiEmpresa
    .get<{ micro: MicroDaEmpresa[]; aviso: string | null }>('/micro-usinas')
    .then((r) => r.data)

export const casarMicroUsina = (microId: number, plant_link_id: number | null) =>
  apiEmpresa.put<MicroDaEmpresa>(`/micro-usinas/${microId}`, { plant_link_id }).then((r) => r.data)

/** Preferência de tela desta empresa: some da lista de trazer, nada mais muda. */
export const ocultarUsina = (dados: {
  mw_slug?: string | null
  mp_usina_id?: number | null
  mw_micro_plant_id?: number | null
}) => apiEmpresa.post<void>('/usinas/ocultar', dados).then(() => undefined)

export const mostrarTodasAsUsinas = () =>
  apiEmpresa.delete<void>('/usinas/ocultas').then(() => undefined)

export type UsuarioDetalhado = {
  id: number
  nome: string
  apelido: string
  perfil: string
  ativo: boolean
  email: string | null
  /** A verificação em duas etapas: `desligada`, `ativa`, `a_cadastrar` ou `nao_exigida`. */
  duas_etapas?: string
  usinas: number
  produtos: Produto[]
  /** Celular, já formatado: `(17) 9 9737-7626`. */
  telefone: string | null
  /** O que o assistente do WhatsApp responde a esta pessoa (precisa do celular). */
  bot_meuplano: boolean
  bot_meuwatt: boolean
  bot_helper: boolean
  /** Atuar pelo WhatsApp nas câmeras (desarmar, rearmar, classificar eventos). Só com o meuGuarda liberado. */
  bot_meuguarda: boolean
  /** O ACESSO ao meuGuarda: entra com a conta do GS; as permissões são dadas lá. */
  meuguarda_liberado: boolean
  /** O que falta para o bot CONSULTAR câmeras para a pessoa, ou nulo (consulta). Vem pronto da API. */
  cameras_no_whatsapp_falta: string | null
  /** O acesso ao TermoVision pelo "Entrar com o Gestão Solar" (o que a pessoa vê lá é decidido lá). */
  termovision_liberado: boolean
  /** O acesso ao minhaFatura pelo "Entrar com o Gestão Solar" (o papel da pessoa lá é decidido lá). */
  minhafatura_liberado: boolean
  /** Consultar faturas e contas de energia pelo WhatsApp. Só com o minhaFatura liberado; o que a pessoa vê é decidido lá. */
  bot_minhafatura: boolean
  /** Tem a SENHA DE ATUAÇÃO que o bot pede antes de ação no equipamento (helper); o meuPlano confirma com Sim. */
  tem_senha_atuacao: boolean
  /** A pessoa do meuPlano a que o cadastro está ligado (nome), ou nulo: cadastro só daqui. */
  meuplano: string | null
  /** A conta é de OUTRA empresa e também desta: o nome da que cuida dela. Daqui só se
   *  concedem as usinas desta empresa; senha, celular, tokens e bot são de lá. */
  cuidada_por: string | null
  /** De quem é cada token, como o produto respondeu (`{meuwatt: 'Renan'}`). */
  tokens_de: Partial<Record<Produto, string>>
  /** Há na organização da empresa no meuPlano uma pessoa livre com o MESMO e-mail. */
  sugestao_meuplano: string | null
  sugestao_meuplano_id: number | null
}

/** Uma pessoa que a empresa administra no meuPlano — de onde o cadastro pode ser puxado. */
export type PessoaMeuPlano = {
  id: number
  nome: string | null
  email: string | null
  telefone: string | null
  ativo: boolean
  /** apelido da conta daqui já ligada a ela, ou nulo */
  ligada_a: string | null
}

export const pessoasDoMeuPlano = () =>
  apiEmpresa.get<PessoaMeuPlano[]>('/meuplano/pessoas').then((r) => r.data)

export const ligarAoMeuPlano = (usuarioId: number, mpUserId: number) =>
  apiEmpresa
    .put<{ usuario: UsuarioDetalhado; avisos: string[] }>(`/usuarios/${usuarioId}/meuplano`, {
      mp_user_id: mpUserId,
    })
    .then((r) => r.data)

export const desligarDoMeuPlano = (usuarioId: number) =>
  apiEmpresa.delete<UsuarioDetalhado>(`/usuarios/${usuarioId}/meuplano`).then((r) => r.data)

export const usuariosDetalhados = () =>
  apiEmpresa.get<UsuarioDetalhado[]>('/usuarios/detalhados').then((r) => r.data)

/** O que a pessoa tem NO meuGuarda (as permissões são dadas lá). */
export type PessoaNoMeuGuarda = {
  papel: string
  pode: string[]
  /** Nulo = todas as usinas da empresa. */
  usinas: string[] | null
  telegram: boolean
  /** Nulo = cadastrada lá e nunca entrou. */
  ultimo_acesso: string | null
}

/** Lido com a sessão do gerente. `erro` diz por que não deu; quem não está em `pessoas` ainda não entrou lá. */
export type MeuGuardaDaEmpresa = { erro: string | null; pessoas: Record<string, PessoaNoMeuGuarda>; endereco: string }

export const meuGuardaDaEmpresa = () =>
  apiEmpresa.get<MeuGuardaDaEmpresa>('/meuguarda/pessoas').then((r) => r.data)

export const conectarContaDoCliente = (usuarioId: number, produto: Produto, token: string) =>
  apiEmpresa
    .put<{ ok: boolean; detalhe: string }>(`/usuarios/${usuarioId}/conexoes/${produto}`, { token })
    .then((r) => r.data)

export const desconectarContaDoCliente = (usuarioId: number, produto: Produto) =>
  apiEmpresa.delete<void>(`/usuarios/${usuarioId}/conexoes/${produto}`).then(() => undefined)

export const editarContaDaEmpresa = (
  usuarioId: number,
  dados: {
    ativo?: boolean
    senha?: string
    nome?: string
    email?: string
    telefone?: string
    /** 6 a 8 números: a que o bot pede antes de ação no equipamento (helper: ligar, desligar, gravar). */
    senha_atuacao?: string
    /** O acesso ao meuGuarda. Desligar tira a atuação pelo WhatsApp junto. */
    meuguarda_liberado?: boolean
    /** O acesso ao TermoVision pelo Gestão Solar. */
    termovision_liberado?: boolean
    /** O acesso ao minhaFatura pelo Gestão Solar. */
    minhafatura_liberado?: boolean
  } & Partial<Record<ProdutoDoBot, boolean>>,
) => apiEmpresa.patch<UsuarioDetalhado>(`/usuarios/${usuarioId}`, dados).then((r) => r.data)

/** As usinas que esta conta recebe hoje — a tela precisa antes de salvar a lista completa. */
export type Concedida = { plant_link_id: number; nome: string; da_empresa: boolean }

export const usinasConcedidas = (usuarioId: number) =>
  apiEmpresa.get<Concedida[]>(`/usuarios/${usuarioId}/usinas`).then((r) => r.data)

// ── o técnico: o WhatsApp Business dele ─────────────────────────────────────

export type EuTecnico = {
  nome: string
  apelido: string
  empresa: string | null
  /** A conta dele no meuPlano — é ela que liga o número aos tickets dele. */
  meuplano: { vinculado: boolean; nome: string | null; email: string | null }
}

export type ContaWhatsapp = {
  phone_number_id: string
  numero_exibicao: string | null
  nome_verificado: string | null
  /** O número continua no aplicativo do celular. */
  coexistencia: boolean
  estado: 'conectada' | 'desconectada'
  detalhe: string | null
  conectada_em: string
  desconectada_em: string | null
}

export type MeuWhatsapp = {
  app_id: string | null
  config_id: string | null
  /** A versão da Graph que o gateway usa — o `FB.init` fala a mesma. */
  versao: string | null
  /** Falso enquanto o administrador da plataforma não completou o app da Meta. */
  pronto: boolean
  contas: ContaWhatsapp[]
}

export type ConexaoWhatsappIn = {
  code: string
  waba_id: string
  phone_number_id?: string | null
  business_id?: string | null
  evento?: string | null
}

export const euTecnico = () => apiTecnico.get<EuTecnico>('/eu').then((r) => r.data)

export const meuWhatsapp = () => apiTecnico.get<MeuWhatsapp>('/whatsapp').then((r) => r.data)

export const conectarMeuWhatsapp = (dados: ConexaoWhatsappIn) =>
  apiTecnico.post<{ ok: boolean; detalhe: string }>('/whatsapp', dados).then((r) => r.data)

export const desconectarMeuWhatsapp = (phoneNumberId: string) =>
  apiTecnico.delete(`/whatsapp/${encodeURIComponent(phoneNumberId)}`)

// ── O que o sistema pode ler do WhatsApp pessoal: por contato, e só o que a pessoa liberar (02/01/2027) ──────

/** Um contato do WhatsApp da pessoa. `assunto_id` nulo = o sistema não lê (nem guarda) nada dele. */
export type ContatoDoWhatsapp = {
  phone_number_id: string
  /** A chave do contato: o telefone normalizado. */
  contato: string
  /** O número como se lê: +55 16 98888-7777. */
  numero: string
  nome: string | null
  assunto_id: string | null
}

/** Um assunto do help-desk do meuPlano que ESTA pessoa enxerga; o `rotulo` vem pronto do servidor. */
export type AssuntoDoHelpdesk = { id: string; rotulo: string; aberto: boolean }

export const contatosDoMeuWhatsapp = () =>
  apiTecnico.get<ContatoDoWhatsapp[]>('/whatsapp/contatos').then((r) => r.data)

export const assuntosDoHelpdesk = () =>
  apiTecnico.get<{ assuntos: AssuntoDoHelpdesk[]; aviso: string | null }>('/whatsapp/assuntos').then((r) => r.data)

/** Libera o contato para um assunto do help-desk; `assunto_id` nulo tira a liberação. */
export const liberarContatoDoWhatsapp = (dados: { contato: string; phone_number_id?: string | null; assunto_id: string | null }) =>
  apiTecnico.put<ContatoDoWhatsapp>('/whatsapp/contatos', dados).then((r) => r.data)

// ── Registro de acessos: quem entrou, onde e de onde (24/11/2026) ─────────────────────────

/** Um acesso: entrada no GS, entrada num sistema pelo GS, recusa, bloqueio, troca de senha ou de acesso. Os textos vêm
 *  prontos do servidor (`quem`, `acao_rotulo`, `sistema_rotulo`, `por`, `aparelho`): a tela não monta nenhum. */
export interface Acesso {
  id: number
  em: string
  usuario_id: number | null
  quem: string
  empresa: string | null
  /** o que foi digitado, quando é de uma conta; senão, um resumo que não volta ao texto ("? 1a2b…") */
  login: string
  acao: string
  acao_rotulo: string
  sistema: string
  sistema_rotulo: string
  ok: boolean
  motivo: string
  /** quem fez, quando não foi a própria pessoa */
  por: string | null
  ip: string
  aparelho: string
  aparelho_completo: string
}

export interface RegistroDeAcessos {
  acessos: Acesso[]
  sistemas: { chave: string; rotulo: string }[]
  /** de quem é o filtro por pessoa, quando ela está no alcance de quem pergunta */
  pessoa: string | null
  limite: number
  /** o período aplicado (sem `de` pedido, o padrão do servidor: os últimos 30 dias) */
  de: string | null
  ate: string | null
}

export interface FiltroAcessos {
  empresa_id?: number
  usuario_id?: number
  sistema?: string
  so_recusas?: boolean
  de?: string
  /** sem limite de início (quem limpou o campo "De") */
  todo_periodo?: boolean
  ate?: string
  busca?: string
  limite?: number
}

/** adm-gs: todos os acessos (ou de uma empresa, de uma pessoa). */
export const acessosDaPlataforma = (filtro: FiltroAcessos = {}) =>
  api.get<RegistroDeAcessos>('/acessos', { params: filtro }).then((r) => r.data)

/** oem-gs: os acessos das pessoas da empresa da sessão. */
export const acessosDaEmpresa = (filtro: FiltroAcessos = {}) =>
  apiEmpresa.get<RegistroDeAcessos>('/acessos', { params: filtro }).then((r) => r.data)

/** Uma sessão aberta de uma pessoa (R4): onde, de onde, quando foi usada por último. */
export type SessaoAberta = {
  id: string
  onde: string
  criada_em: string
  ultimo_uso_em: string
  expira_em: string | null
  ip: string
  aparelho: string
}

const portaoDosAcessos = (daEmpresa: boolean) => (daEmpresa ? apiEmpresa : api)

export const sessoesAbertas = (daEmpresa: boolean, pessoa: number) =>
  portaoDosAcessos(daEmpresa)
    .get<SessaoAberta[]>('/acessos/sessoes', { params: { pessoa } })
    .then((r) => r.data)

export const encerrarSessao = (daEmpresa: boolean, pessoa: number, sid: string) =>
  portaoDosAcessos(daEmpresa)
    .post(`/acessos/sessoes/${encodeURIComponent(sid)}/encerrar`, null, { params: { pessoa } })
    .then(() => undefined)

export const encerrarTodasAsSessoes = (daEmpresa: boolean, pessoa: number) =>
  portaoDosAcessos(daEmpresa)
    .post<{ encerradas: number }>(`/acessos/pessoas/${pessoa}/encerrar-sessoes`)
    .then((r) => r.data)

/** Refaz a verificação em duas etapas de quem perdeu o celular (cadastra de novo no próximo login). */
export const refazerDuasEtapas = (daEmpresa: boolean, conta: number) =>
  daEmpresa
    ? apiEmpresa.post(`/usuarios/${conta}/refazer-duas-etapas`).then(() => undefined)
    : api.post(`/contas/${conta}/refazer-duas-etapas`).then(() => undefined)


/* ---------------------------------------------------------- Central de notificações (oem-gs) */

export type ConfigDaCentral = {
  nome: string
  ligado: boolean
  tipo: string
  conteudo: string
  horarios: string[]
  dias: number[]
  fuso: string
  escopo: { todas?: boolean; menos?: number[]; usinas?: number[] }
  destinatarios: { user_id: number; canais: string[] }[]
  modelo: Record<string, unknown>
  modelo_meta: Record<string, unknown> | null
  parametros: Record<string, number>
}

export type GatilhoDaCentral = {
  id: number
  versao: number | null
  config: ConfigDaCentral | null
  quando: string | null
  ligado: boolean
  arquivado_em: string | null
  proxima_em: string | null
  ultima_volta_em: string | null
  ultimo_erro: string | null
  destinatarios_rotulo: { user_id: number; nome: string; canais: { chave: string; nome: string; desligado: boolean }[] }[]
}

export type EstadoDaCentral = {
  pode_editar: boolean
  motor: { ligado: boolean; ultima_volta: string | null; iniciado_em: string | null; agora: string; sem_tabelas: string | null }
  gatilhos: GatilhoDaCentral[]
  canais: { chave: string; nome: string; habilitado: boolean; motivo: string | null; situacao: string }[]
  pessoas: {
    id: number
    nome: string
    apelido: string
    telegram: { ligado: boolean; nome: string | null; desde: string | null; rotulo: string; link_aguardando: boolean }
  }[]
  usinas: { id: number; nome: string; monitorada: boolean }[]
  usinas_a_confirmar: number
  usinas_a_confirmar_aviso: string | null
  usinas_a_confirmar_link: string
  modelo_blocos: { bloco: string; chaves: string[]; descricao: string }[]
  modelo_padrao: Record<string, unknown>
  parametros: { chave: string; padrao: number; minimo: number; maximo: number; rotulo: string }[]
  rascunho: ConfigDaCentral
  dias: string[]
}

export type EnvioDaCentral = {
  id: number
  agendado_para: string
  destinatario: string
  canal: string
  estado: string
  estado_rotulo: string
  final: boolean
  atrasado: boolean
  atraso_min: number | null
  teste: boolean
  tentativas: number
  erro: string | null
  como_saiu: string | null
  texto: string | null
  entregue_em: string | null
  lido_em: string | null
  pode_reenviar: boolean
  tentativas_detalhe: { n: number; fase: string; canal: string; em: string; resultado: string | null; erro: string | null }[]
}

/** Uma linha "antes → depois", em texto pronto da API. */
export type MudancaDaCentral = { campo: string; antes: string; depois: string }

export type VersaoDaCentral = {
  numero: number
  criada_em: string
  criada_por: string
  motivo: string
  config: ConfigDaCentral
  quando: string
  /** O que mudou em relação à versão anterior (vazio na primeira). */
  mudancas: MudancaDaCentral[]
}

export type AuditoriaDaCentral = {
  integridade: { integra: boolean; linhas: number; quebra_id: number | null; motivo: string | null }
  linhas: { id: number; em: string; acao: string; acao_rotulo: string; por: string | null; gatilho_id: number | null; motivo: string; diferencas: unknown; mudancas: MudancaDaCentral[] }[]
}

export const estadoDaCentral = () => apiEmpresa.get<EstadoDaCentral>('/central').then((r) => r.data)
export const criarGatilho = (config: ConfigDaCentral, motivo: string) =>
  apiEmpresa.post<GatilhoDaCentral>('/central/gatilhos', { config, motivo }).then((r) => r.data)
export const salvarGatilho = (id: number, config: ConfigDaCentral, motivo: string, base: number | null) =>
  apiEmpresa.put<GatilhoDaCentral>(`/central/gatilhos/${id}`, { config, motivo, base }).then((r) => r.data)
export const arquivarGatilho = (id: number, motivo: string) =>
  apiEmpresa.post(`/central/gatilhos/${id}/arquivar`, { motivo }).then((r) => r.data)
export const versoesDoGatilho = (id: number) =>
  apiEmpresa.get<VersaoDaCentral[]>(`/central/gatilhos/${id}/versoes`).then((r) => r.data)
export const enviosDoGatilho = (id: number) =>
  apiEmpresa.get<EnvioDaCentral[]>(`/central/gatilhos/${id}/envios`).then((r) => r.data)
export const previaDoGatilho = (id: number, user_id: number, motivo: string) =>
  apiEmpresa
    .post<{ texto: string | null; aviso?: string }>(`/central/gatilhos/${id}/previa`, { user_id, motivo })
    .then((r) => r.data)
export const testarGatilho = (id: number, user_id: number, canal: string, motivo: string) =>
  apiEmpresa
    .post<{ estado_rotulo: string; erro: string | null; texto: string | null }>(`/central/gatilhos/${id}/testar`, {
      user_id,
      canal,
      motivo,
    })
    .then((r) => r.data)
export const reenviarEnvio = (id: number, motivo: string) =>
  apiEmpresa.post<{ estado_rotulo: string; erro: string | null }>(`/central/envios/${id}/reenviar`, { motivo }).then((r) => r.data)
export const auditoriaDaCentral = () => apiEmpresa.get<AuditoriaDaCentral>('/central/auditoria').then((r) => r.data)
export const linkDoTelegram = (userId: number) =>
  apiEmpresa.post<{ link: string; vale_ate: string }>(`/central/telegram/${userId}/link`).then((r) => r.data)
export const desligarTelegram = (userId: number) =>
  apiEmpresa.delete(`/central/telegram/${userId}`).then((r) => r.data)
