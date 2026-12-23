import { useEffect, useRef, useState } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { Check, Copy, CreditCard, Heart, LoaderCircle, QrCode, X } from 'lucide-react'

import api from '../services/api'
import { conviteApoioEmPausa } from '../services/apoioExibicao'
import { destravarRolagem, travarRolagem } from '../lib/scrollLock'

type ConfiguracaoApoios = {
  ativo: boolean
  valores_centavos: number[]
  reexibir_em_dias: number
  cartao_public_key?: string | null
}

type Pix = { apoio_id: string; qr_code: string; qr_code_base64: string }
type Metodo = 'pix' | 'cartao'

type Props = {
  missaId?: number
  modo?: 'automatico' | 'manual'
  onClose?: () => void
}

// SDK oficial do Mercado Pago: o formulário de cartão roda dentro do app e
// transforma o cartão em token no navegador (o cartão nunca passa pelo nosso servidor).
const SDK_MP = 'https://sdk.mercadopago.com/js/v2'
type BrickController = { unmount: () => void }
type MercadoPagoSDK = new (chave: string, opcoes: { locale: string }) => {
  bricks: () => { create: (tipo: string, id: string, config: unknown) => Promise<BrickController> }
}
type DadosCartao = {
  token: string
  payment_method_id: string
  issuer_id?: string | number
  installments?: number
  payer?: { email?: string; identification?: { type?: string; number?: string } }
}

function carregarSdk(): Promise<MercadoPagoSDK> {
  const w = window as unknown as { MercadoPago?: MercadoPagoSDK }
  if (w.MercadoPago) return Promise.resolve(w.MercadoPago)
  return new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = SDK_MP
    script.async = true
    script.onload = () => (w.MercadoPago ? resolve(w.MercadoPago) : reject(new Error('SDK indisponível')))
    script.onerror = () => reject(new Error('SDK indisponível'))
    document.head.appendChild(script)
  })
}

function formatoBRL(valorCentavos: number) {
  return new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' }).format(valorCentavos / 100)
}

/** Oferta discreta. No modo automático, aparece no bloco do Canto das Ofertas.
 * Todo o pagamento acontece DENTRO do app: Pix (copiar código) ou cartão
 * (formulário do Mercado Pago embutido). A pessoa nunca sai da missa. */
export function ApoioVoluntarioModal({ missaId, modo = 'automatico', onClose }: Props) {
  const [configuracao, setConfiguracao] = useState<ConfiguracaoApoios | null>(null)
  const [aberto, setAberto] = useState(modo === 'manual')
  const [valor, setValor] = useState<number | null>(null)
  const [metodo, setMetodo] = useState<Metodo>('pix')
  const [pix, setPix] = useState<Pix | null>(null)
  const [gerandoPix, setGerandoPix] = useState(false)
  const [apoioId, setApoioId] = useState<string | null>(null)
  const [copiado, setCopiado] = useState(false)
  const [pago, setPago] = useState(false)
  const [erro, setErro] = useState('')
  const [linkCartao, setLinkCartao] = useState('')
  const brickRef = useRef<BrickController | null>(null)

  useEffect(() => {
    let ativo = true
    if (modo === 'automatico' && conviteApoioEmPausa()) return () => { ativo = false }

    api.get<ConfiguracaoApoios>('/apoios/configuracao')
      .then(({ data }) => {
        if (!ativo || !data.ativo || data.valores_centavos.length === 0) return
        setConfiguracao(data)
        if (modo === 'automatico') {
          window.setTimeout(() => {
            if (ativo) setAberto(true)
          }, 700)
        }
      })
      // A oferta é opcional: se a API não estiver disponível, a celebração segue normal.
      .catch(() => undefined)
    return () => { ativo = false }
  }, [modo])

  // Enquanto o convite está aberto, o conteúdo litúrgico não pode receber
  // rolagem nem cliques. O desbloqueio ocorre somente ao fechar o convite e a
  // trava é por contador de referências (vide scrollLock).
  useEffect(() => {
    if (!aberto) return
    travarRolagem()
    return destravarRolagem
  }, [aberto])

  function desmontarCartao() {
    brickRef.current?.unmount()
    brickRef.current = null
  }

  function fechar() {
    // Fechar é somente fechar: não grava pausa. Assim, quem não apoiou volta a
    // receber o convite na próxima entrada; somente apoio aprovado descansa 1h.
    desmontarCartao()
    setAberto(false)
    setValor(null)
    setPix(null)
    setApoioId(null)
    setPago(false)
    setErro('')
    setLinkCartao('')
    onClose?.()
  }

  function voltarAosValores() {
    desmontarCartao()
    setValor(null)
    setPix(null)
    setApoioId(null)
    setErro('')
    setLinkCartao('')
  }

  // ---- Pix: código copia-e-cola (no celular não dá para ler QR da própria tela)
  async function gerarPix(valorCentavos: number) {
    setErro('')
    setGerandoPix(true)
    try {
      const { data } = await api.post<Pix>('/apoios/pix', { valor_centavos: valorCentavos, missa_id: missaId })
      if (!data.qr_code || !data.qr_code_base64) throw new Error('Pix inválido')
      setPix(data)
      setApoioId(data.apoio_id)
    } catch {
      setErro('Não foi possível gerar o Pix agora. Tente com cartão.')
    } finally {
      setGerandoPix(false)
    }
  }

  function escolherValor(valorCentavos: number) {
    setValor(valorCentavos)
    setMetodo('pix')
    void gerarPix(valorCentavos)
  }

  async function copiarCodigo() {
    if (!pix) return
    try {
      await navigator.clipboard.writeText(pix.qr_code)
      setCopiado(true)
      window.setTimeout(() => setCopiado(false), 2500)
    } catch {
      setErro('Não foi possível copiar. Toque em "Ver o código" e copie manualmente.')
    }
  }

  // Confere o pagamento a cada 4 s enquanto há um apoio em andamento.
  useEffect(() => {
    if (!apoioId || pago) return
    const timer = window.setInterval(() => {
      api.get<{ status: string }>(`/apoios/${apoioId}/status`)
        .then(({ data }) => { if (data.status === 'approved') setPago(true) })
        .catch(() => undefined)
    }, 4000)
    return () => window.clearInterval(timer)
  }, [apoioId, pago])

  // ---- Cartão: formulário do Mercado Pago DENTRO da janela
  useEffect(() => {
    if (!aberto || metodo !== 'cartao' || !valor || pago) return
    const chave = configuracao?.cartao_public_key
    if (!chave) return
    let cancelado = false
    setErro('')
    carregarSdk()
      .then((MercadoPago) => new MercadoPago(chave, { locale: 'pt-BR' }).bricks().create('cardPayment', 'apoio-cartao-brick', {
        initialization: { amount: valor / 100 },
        customization: {
          paymentMethods: { maxInstallments: 1 },
          visual: { hidePaymentButton: false },
        },
        callbacks: {
          onReady: () => undefined,
          onError: () => setErro('Não foi possível carregar o formulário do cartão.'),
          onSubmit: (dados: DadosCartao) => api.post<{ apoio_id: string; status: string }>('/apoios/cartao', {
            valor_centavos: valor,
            missa_id: missaId,
            token: dados.token,
            payment_method_id: dados.payment_method_id,
            issuer_id: dados.issuer_id,
            installments: 1,
            email: dados.payer?.email,
            tipo_documento: dados.payer?.identification?.type,
            numero_documento: dados.payer?.identification?.number,
          }).then(({ data }) => {
            setApoioId(data.apoio_id)
            if (data.status === 'approved') setPago(true)
            else if (data.status === 'rejected') setErro('O cartão foi recusado. Confira os dados ou use o Pix.')
          }).catch(() => {
            setErro('Não foi possível processar o cartão agora. Tente o Pix.')
            throw new Error('falha')
          }),
        },
      }))
      .then((controller) => {
        if (cancelado) controller.unmount()
        else brickRef.current = controller
      })
      .catch(() => { if (!cancelado) setErro('Não foi possível carregar o formulário do cartão.') })
    return () => { cancelado = true; desmontarCartao() }
  }, [aberto, metodo, valor, pago, configuracao?.cartao_public_key, missaId])

  // Sem chave pública configurada: o cartão só existe na página do Mercado
  // Pago; abre em ABA NOVA (aberta já no clique) e o app continua na missa.
  async function cartaoEmNovaAba() {
    if (!valor) return
    setErro('')
    const aba = window.open('', '_blank')
    try {
      const { data } = await api.post<{ apoio_id: string; checkout_url: string }>('/apoios/checkout', { valor_centavos: valor, missa_id: missaId })
      if (!data.checkout_url.startsWith('https://')) throw new Error('Checkout inválido')
      setApoioId(data.apoio_id)
      if (aba && !aba.closed) {
        aba.opener = null
        aba.location.href = data.checkout_url
      } else {
        setLinkCartao(data.checkout_url)
      }
    } catch {
      aba?.close()
      setErro('Não foi possível abrir o pagamento com cartão agora.')
    }
  }

  function escolherMetodo(m: Metodo) {
    setErro('')
    setMetodo(m)
    if (m === 'pix' && valor && !pix && !gerandoPix) void gerarPix(valor)
    if (m === 'cartao' && !configuracao?.cartao_public_key) void cartaoEmNovaAba()
  }

  const abaBase = 'flex flex-1 items-center justify-center gap-2 rounded-xl py-2.5 text-sm font-black transition'

  return (
    <AnimatePresence>
      {aberto && configuracao && (
        <motion.div
          className="fixed inset-0 z-[60] flex items-start justify-center overflow-y-auto overscroll-contain bg-brand-blue/65 px-3 py-[max(0.75rem,env(safe-area-inset-top))] sm:items-center sm:p-6 backdrop-blur-[1px]"
          initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
          role="dialog" aria-modal="true" aria-labelledby="apoio-titulo"
          onClick={fechar}
        >
          <motion.section
            className="relative max-h-[calc(100dvh-1.5rem)] w-full max-w-md overflow-y-auto rounded-[30px] bg-brand-white p-6 text-left shadow-2xl sm:max-h-[calc(100dvh-3rem)] sm:p-7 dark:bg-slate-900"
            initial={{ y: 32, opacity: 0 }} animate={{ y: 0, opacity: 1 }} exit={{ y: 32, opacity: 0 }}
            onClick={(event) => event.stopPropagation()}
          >
            <button onClick={fechar} aria-label="Fechar pedido de apoio" className="absolute right-4 top-4 rounded-full p-2 text-brand-gray-dark/60 hover:bg-brand-blue/5 hover:text-brand-blue dark:text-brand-white/60">
              <X size={19} />
            </button>
            <div className="mb-4 flex h-11 w-11 items-center justify-center rounded-2xl bg-brand-gold/15 text-brand-gold">
              <Heart size={22} fill="currentColor" />
            </div>
            <p className="mb-2 text-[10px] font-black uppercase tracking-[0.22em] text-brand-gold">Apoio voluntário</p>

            {pago ? (
              <div className="mt-2 text-center" role="status">
                <Check className="mx-auto text-brand-gold" size={34} />
                <h3 id="apoio-titulo" className="mt-2 font-serif text-2xl font-black text-brand-blue dark:text-brand-white">Obrigado pelo seu apoio!</h3>
                <button onClick={fechar} className="mt-6 w-full rounded-2xl bg-brand-gold py-3.5 text-sm font-black text-white">Voltar para a missa</button>
              </div>
            ) : !valor ? (
              <>
                <h3 id="apoio-titulo" className="pr-8 text-2xl font-serif font-black text-brand-blue dark:text-brand-white">Se o Dia de Missa te ajudou, ajude a mantê-lo vivo.</h3>
                <p className="mt-3 text-sm leading-relaxed text-brand-gray-dark/70 dark:text-brand-white/70">
                  O Dia de Missa é gratuito. Sua contribuição ajuda a manter o projeto vivo e permite que mais pessoas tenham acesso às liturgias.
                </p>
                <div className="mt-6 grid grid-cols-2 gap-3">
                  {configuracao.valores_centavos.map((v) => (
                    <button key={v} onClick={() => escolherValor(v)} className="rounded-2xl border-2 border-brand-gold/35 px-2 py-4 text-center font-black text-brand-blue transition hover:border-brand-gold hover:bg-brand-gold hover:text-white dark:text-brand-white">
                      {formatoBRL(v)}
                    </button>
                  ))}
                </div>
                <p className="mt-5 text-center text-xs text-brand-gray-dark/55 dark:text-brand-white/55">Pix ou cartão, aqui mesmo no app, em ambiente seguro do Mercado Pago.</p>
                <button onClick={fechar} className="mt-4 w-full rounded-xl py-2 text-sm font-bold text-brand-gray-dark/70 underline decoration-brand-gold/60 underline-offset-4 dark:text-brand-white/70">Agora não, obrigado</button>
              </>
            ) : (
              <>
                <h3 id="apoio-titulo" className="pr-8 font-serif text-2xl font-black text-brand-blue dark:text-brand-white">Apoio de {formatoBRL(valor)}</h3>
                <div className="mt-4 flex gap-2 rounded-2xl bg-brand-blue/5 p-1 dark:bg-white/5" role="tablist">
                  <button role="tab" aria-selected={metodo === 'pix'} onClick={() => escolherMetodo('pix')} className={`${abaBase} ${metodo === 'pix' ? 'bg-brand-gold text-white' : 'text-brand-blue dark:text-brand-white'}`}>
                    <QrCode size={16} /> Pix
                  </button>
                  <button role="tab" aria-selected={metodo === 'cartao'} onClick={() => escolherMetodo('cartao')} className={`${abaBase} ${metodo === 'cartao' ? 'bg-brand-gold text-white' : 'text-brand-blue dark:text-brand-white'}`}>
                    <CreditCard size={16} /> Cartão
                  </button>
                </div>

                {metodo === 'pix' && (
                  <div className="mt-5 text-center">
                    {gerandoPix && <LoaderCircle className="mx-auto animate-spin text-brand-gold" size={26} />}
                    {pix && (
                      <>
                        {/* No celular a pessoa está NA tela que teria de ler o QR Code:
                            o caminho principal é copiar o código e colar no app do banco. */}
                        <button onClick={copiarCodigo} className="inline-flex w-full items-center justify-center gap-2 rounded-2xl bg-brand-gold py-4 text-base font-black text-white">
                          {copiado ? <Check size={20} /> : <Copy size={20} />} {copiado ? 'Código copiado!' : 'Copiar código Pix'}
                        </button>
                        <ol className="mt-4 space-y-1 text-left text-sm text-brand-gray-dark/75 dark:text-brand-white/75">
                          <li>1. Toque em <strong>Copiar código Pix</strong>.</li>
                          <li>2. No app do seu banco, entre em <strong>Pix</strong> e escolha <strong>Pix Copia e Cola</strong>.</li>
                          <li>3. Cole, confira o valor e confirme. Depois volte para cá.</li>
                        </ol>
                        <details className="mt-3 text-left">
                          <summary className="cursor-pointer text-xs font-bold text-brand-gray-dark/60 dark:text-brand-white/60">Ver o código</summary>
                          <div className="mt-2 break-all rounded-xl bg-brand-blue/5 p-3 font-mono text-[11px] text-brand-gray-dark/80 dark:bg-white/5 dark:text-brand-white/80">{pix.qr_code}</div>
                        </details>
                        {/* QR Code só em tela grande (computador): aí sim dá para ler com o celular. */}
                        <div className="mt-4 hidden sm:block">
                          <p className="text-xs text-brand-gray-dark/60 dark:text-brand-white/60">Está no computador? Leia com a câmera do celular:</p>
                          <img src={`data:image/png;base64,${pix.qr_code_base64}`} alt="QR Code do Pix" className="mx-auto mt-2 h-44 w-44 rounded-xl bg-white p-2" />
                        </div>
                        <p className="mt-4 flex items-center justify-center gap-2 text-xs text-brand-gray-dark/55 dark:text-brand-white/55">
                          <LoaderCircle className="animate-spin" size={14} /> Aguardando o pagamento… esta janela avisa quando cair.
                        </p>
                      </>
                    )}
                  </div>
                )}

                {metodo === 'cartao' && (
                  <div className="mt-5">
                    {configuracao.cartao_public_key ? (
                      <div id="apoio-cartao-brick" data-testid="apoio-cartao-brick" />
                    ) : (
                      <p className="text-center text-sm text-brand-gray-dark/70 dark:text-brand-white/70">
                        O pagamento com cartão abriu numa nova aba. Esta janela avisa quando cair.
                      </p>
                    )}
                    {linkCartao && (
                      <a href={linkCartao} target="_blank" rel="noopener noreferrer" className="mt-3 block w-full rounded-2xl bg-brand-gold py-3 text-center text-sm font-black text-white">
                        Abrir pagamento com cartão
                      </a>
                    )}
                  </div>
                )}

                {erro && <p role="alert" className="mt-4 text-center text-sm font-medium text-red-600">{erro}</p>}
                <button onClick={voltarAosValores} className="mt-5 w-full rounded-xl py-2 text-sm font-bold text-brand-gray-dark/70 underline decoration-brand-gold/60 underline-offset-4 dark:text-brand-white/70">Escolher outro valor</button>
              </>
            )}
          </motion.section>
        </motion.div>
      )}
    </AnimatePresence>
  )
}
