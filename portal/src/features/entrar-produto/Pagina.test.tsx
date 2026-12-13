/** A janelinha do "Entrar com o GS" (24/11/2026): o passe vai só à origem da `volta` e a janela fecha; sem a página
 *  que abriu, navega como sempre. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { semSessao, seguir } from './Pagina'

const URL_COM_PASSE = 'https://app.meuplano.solar/os/1#assercao=abc.def.ghi'

function abertaPor(quem: unknown) {
  Object.defineProperty(window, 'opener', { value: quem, configurable: true, writable: true })
}

describe('seguir', () => {
  afterEach(() => {
    abertaPor(null)
    vi.restoreAllMocks()
  })

  it('na janelinha, entrega o passe só à origem da volta e fecha', () => {
    const postMessage = vi.fn()
    abertaPor({ postMessage })
    const fechar = vi.spyOn(window, 'close').mockImplementation(() => {})
    const ir = vi.fn()
    seguir(URL_COM_PASSE, 'meuplano', true, ir)
    expect(postMessage).toHaveBeenCalledWith(
      { tipo: 'gs-passe', produto: 'meuplano', assercao: 'abc.def.ghi' },
      'https://app.meuplano.solar',
    )
    expect(fechar).toHaveBeenCalled()
    expect(ir).not.toHaveBeenCalled()
  })

  it('sem a página que abriu, navega para a volta', () => {
    abertaPor(null)
    const ir = vi.fn()
    seguir(URL_COM_PASSE, 'meuplano', true, ir)
    expect(ir).toHaveBeenCalledWith(URL_COM_PASSE)
  })

  it('fora da janelinha, navega mesmo com quem abriu', () => {
    const postMessage = vi.fn()
    abertaPor({ postMessage })
    const ir = vi.fn()
    seguir(URL_COM_PASSE, 'meuplano', false, ir)
    expect(postMessage).not.toHaveBeenCalled()
    expect(ir).toHaveBeenCalledWith(URL_COM_PASSE)
  })
})

// ── a volta conferida ao abrir (24/11/2026): só o 400 do servidor esconde o formulário ──────────────────────────────
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { AxiosError, type AxiosResponse } from 'axios'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

import EntrarNoProduto from './Pagina'

const leitura = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))
vi.mock('@/lib/api', async (original) => ({
  ...(await original<typeof import('@/lib/api')>()),
  api: { get: leitura.get, post: leitura.post },
}))

function abrir(volta: string, extra = '') {
  render(
    <MemoryRouter initialEntries={[`/entrar/meuplano?janela=1${extra}&volta=${encodeURIComponent(volta)}`]}>
      <Routes>
        <Route path="/entrar/:produto" element={<EntrarNoProduto />} />
      </Routes>
    </MemoryRouter>,
  )
}

const SEM_COOKIE = new AxiosError('x', 'ERR_BAD_REQUEST', undefined, undefined, { status: 401, data: {} } as AxiosResponse)

describe('a volta conferida ao abrir', () => {
  beforeEach(() => {
    leitura.post.mockRejectedValue(SEM_COOKIE)
  })
  afterEach(() => {
    cleanup()
    leitura.get.mockReset()
    leitura.post.mockReset()
    leitura.post.mockRejectedValue(SEM_COOKIE)
  })

  it('volta de outro endereço: só o erro, sem o formulário de senha', async () => {
    leitura.get.mockRejectedValueOnce(
      new AxiosError('x', 'ERR_BAD_REQUEST', undefined, undefined, {
        status: 400,
        data: { detail: 'Esse endereço de volta não é do meuPlano.' },
      } as AxiosResponse),
    )
    abrir('https://evil.example.com/x')
    expect(await screen.findByText('Esse endereço de volta não é do meuPlano.')).toBeTruthy()
    expect(document.getElementById('senha')).toBeNull()
  })

  it('a rede que falhou não tranca ninguém: o formulário fica', async () => {
    leitura.get.mockRejectedValueOnce(new AxiosError('Network Error', 'ERR_NETWORK'))
    leitura.post.mockRejectedValueOnce(SEM_COOKIE)
    abrir('https://app.meuplano.solar/login')
    await waitFor(() => expect(leitura.get).toHaveBeenCalledWith('/api/sessao/meuplano/volta', expect.anything()))
    expect(document.getElementById('senha')).not.toBeNull()
  })
})

// ── a entrada automática pelo cookie do GS (01/12/2026) ──────────────────────────────────────────────────────────────
describe('entrar sozinho com a sessão do GS', () => {
  afterEach(() => {
    cleanup()
    leitura.get.mockReset()
    leitura.post.mockReset()
    leitura.post.mockRejectedValue(SEM_COOKIE)
  })

  it('tenta o cookie antes do formulário, com as credenciais do navegador', async () => {
    leitura.get.mockResolvedValue({})
    leitura.post.mockReturnValue(new Promise(() => {}))
    abrir('https://app.meuplano.solar/login')
    await waitFor(() =>
      expect(leitura.post).toHaveBeenCalledWith(
        '/api/sessao/meuplano',
        { volta: 'https://app.meuplano.solar/login' },
        expect.objectContaining({ withCredentials: true }),
      ),
    )
    expect(document.getElementById('senha')).toBeNull()
  })

  it('sem sessão no GS, mostra o formulário', async () => {
    leitura.get.mockResolvedValue({})
    leitura.post.mockRejectedValueOnce(SEM_COOKIE)
    abrir('https://app.meuplano.solar/login')
    await waitFor(() => expect(document.getElementById('senha')).not.toBeNull())
  })

  it('trocar=1: encerra a sessão guardada e mostra o formulário, sem pedir o passe com a conta de antes', async () => {
    leitura.get.mockResolvedValue({})
    leitura.post.mockResolvedValue({ data: {} })
    localStorage.setItem('gs_entrada', 'sessao-de-antes')
    abrir('https://app.meuplano.solar/login', '&trocar=1')
    await waitFor(() => expect(document.getElementById('senha')).not.toBeNull())
    expect(leitura.post).toHaveBeenCalledWith('/api/sessao/sair', null, expect.objectContaining({
      headers: { Authorization: 'Bearer sessao-de-antes' }, withCredentials: true }))
    expect(leitura.post).not.toHaveBeenCalledWith('/api/sessao/meuplano', expect.anything(), expect.anything())
    expect(localStorage.getItem('gs_entrada')).toBeNull()
  })

  it('silencioso e sem sessão: nunca o formulário', async () => {
    leitura.get.mockResolvedValue({})
    leitura.post.mockRejectedValueOnce(SEM_COOKIE)
    abrir('https://app.meuplano.solar/login', '&silencioso=1')
    await waitFor(() => expect(leitura.post).toHaveBeenCalled())
    expect(document.getElementById('senha')).toBeNull()
  })

  it('o helper também entra sozinho (contrato §2c, item 4): tenta o cookie, nunca "endereço não existe"', async () => {
    leitura.get.mockResolvedValue({})
    leitura.post.mockReturnValue(new Promise(() => {}))
    render(
      <MemoryRouter initialEntries={[`/entrar/helper?silencioso=1&volta=${encodeURIComponent('http://helper.gestao.solar/')}`]}>
        <Routes>
          <Route path="/entrar/:produto" element={<EntrarNoProduto />} />
        </Routes>
      </MemoryRouter>,
    )
    await waitFor(() =>
      expect(leitura.post).toHaveBeenCalledWith(
        '/api/sessao/helper',
        { volta: 'http://helper.gestao.solar/' },
        expect.objectContaining({ withCredentials: true }),
      ),
    )
    expect(screen.queryByText('Este endereço de entrada não existe.')).toBeNull()
  })

  it('semSessao volta ao produto com a marca, sem o fragmento antigo', () => {
    const ir = vi.fn()
    semSessao('https://app.meuplano.solar/login#x', ir)
    expect(ir).toHaveBeenCalledWith('https://app.meuplano.solar/login#gs=sem_sessao')
  })
})
