import '@testing-library/jest-dom/vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApoioVoluntarioModal } from './ApoioVoluntarioModal'

const { apiGet, apiPost } = vi.hoisted(() => ({ apiGet: vi.fn(), apiPost: vi.fn() }))

vi.mock('../services/api', () => ({
  default: { get: apiGet, post: apiPost },
}))

const CONFIG = { data: { ativo: true, valores_centavos: [300, 500, 1000, 1500], reexibir_em_dias: 1 } }
const PIX = { data: { apoio_id: 'a1', qr_code: '00020126PIX', qr_code_base64: 'iVBORw0KGgo=' } }

describe('ApoioVoluntarioModal', () => {
  beforeEach(() => {
    apiGet.mockReset()
    apiPost.mockReset()
    apiGet.mockImplementation((url: string) =>
      Promise.resolve(url === '/apoios/configuracao' ? CONFIG : { data: { status: 'aguardando_pagamento' } }))
  })
  afterEach(() => { vi.restoreAllMocks() })

  it('oferece os quatro valores e explica o impacto do apoio', async () => {
    render(<ApoioVoluntarioModal missaId={12} modo="manual" />)

    expect(await screen.findByText(/r\$\s?3,00/i)).toBeInTheDocument()
    expect(screen.getByText(/r\$\s?5,00/i)).toBeInTheDocument()
    expect(screen.getByText(/r\$\s?10,00/i)).toBeInTheDocument()
    expect(screen.getByText(/r\$\s?15,00/i)).toBeInTheDocument()
    expect(screen.getByText(/mais pessoas tenham acesso às liturgias/i)).toBeInTheDocument()
  })

  it('Pix dentro do app: botão de copiar o código em destaque, sem sair da página', async () => {
    apiPost.mockResolvedValue(PIX)
    const open = vi.spyOn(window, 'open')
    const escrever = vi.fn(() => Promise.resolve())
    Object.assign(navigator, { clipboard: { writeText: escrever } })
    const hrefAntes = window.location.href
    render(<ApoioVoluntarioModal missaId={12} modo="manual" />)
    fireEvent.click(await screen.findByRole('button', { name: /r\$\s?3,00/i }))
    fireEvent.click(await screen.findByRole('button', { name: /copiar código pix/i }))
    await waitFor(() => expect(escrever).toHaveBeenCalledWith('00020126PIX'))
    expect(screen.getByText(/pix copia e cola/i)).toBeInTheDocument()
    expect(apiPost).toHaveBeenCalledWith('/apoios/pix', { valor_centavos: 300, missa_id: 12 })
    expect(open).not.toHaveBeenCalled()
    expect(window.location.href).toBe(hrefAntes)
  })

  it('agradece quando o pagamento é aprovado', async () => {
    apiPost.mockResolvedValue(PIX)
    apiGet.mockImplementation((url: string) =>
      Promise.resolve(url === '/apoios/configuracao' ? CONFIG : { data: { status: 'approved' } }))
    render(<ApoioVoluntarioModal modo="manual" />)
    fireEvent.click(await screen.findByRole('button', { name: /r\$\s?3,00/i }))
    await screen.findByRole('button', { name: /copiar código pix/i })
    // a janela confere o pagamento a cada 4 s
    expect(await screen.findByText(/obrigado pelo seu apoio/i, {}, { timeout: 6000 })).toBeInTheDocument()
  }, 10000)

  it('cartão DENTRO do app quando há chave pública: formulário do Mercado Pago na janela', async () => {
    apiGet.mockImplementation((url: string) => Promise.resolve(url === '/apoios/configuracao'
      ? { data: { ...CONFIG.data, cartao_public_key: 'APP_USR-publica' } } : { data: { status: 'aguardando_pagamento' } }))
    apiPost.mockResolvedValue(PIX)
    const create = vi.fn((..._args: unknown[]) => Promise.resolve({ unmount: vi.fn() }))
    const MercadoPago = vi.fn(function () { return { bricks: () => ({ create }) } })
    Object.assign(window, { MercadoPago })
    const open = vi.spyOn(window, 'open')
    render(<ApoioVoluntarioModal modo="manual" />)
    fireEvent.click(await screen.findByRole('button', { name: /r\$\s?10,00/i }))
    fireEvent.click(await screen.findByRole('tab', { name: /cartão/i }))
    expect(await screen.findByTestId('apoio-cartao-brick')).toBeInTheDocument()
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(MercadoPago).toHaveBeenCalledWith('APP_USR-publica', { locale: 'pt-BR' })
    expect(create.mock.calls[0][0]).toBe('cardPayment')
    expect(open).not.toHaveBeenCalled()
    delete (window as unknown as { MercadoPago?: unknown }).MercadoPago
  })

  it('sem chave pública, o cartão abre em aba nova e o app continua aberto', async () => {
    apiPost.mockImplementation((url: string) => Promise.resolve(url === '/apoios/pix'
      ? PIX : { data: { apoio_id: 'a2', checkout_url: 'https://www.mercadopago.com.br/checkout/x' } }))
    const aba = { closed: false, opener: {}, location: { href: '' }, close: vi.fn() }
    const open = vi.spyOn(window, 'open').mockReturnValue(aba as unknown as Window)
    render(<ApoioVoluntarioModal modo="manual" />)
    fireEvent.click(await screen.findByRole('button', { name: /r\$\s?3,00/i }))
    fireEvent.click(await screen.findByRole('tab', { name: /cartão/i }))
    await waitFor(() => expect(aba.location.href).toBe('https://www.mercadopago.com.br/checkout/x'))
    expect(open).toHaveBeenCalledWith('', '_blank')
    expect(aba.opener).toBeNull()
  })
})
