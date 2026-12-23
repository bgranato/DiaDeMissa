from typing import Literal

from pydantic import BaseModel


class ApoiosConfiguracaoResponse(BaseModel):
    ativo: bool
    valores_centavos: list[Literal[300, 500, 1000, 1500]]
    reexibir_em_dias: int
    cartao_public_key: str | None = None


class ApoioCheckoutRequest(BaseModel):
    # A lista fechada impede que o cliente imponha preço, moeda ou recorrência.
    valor_centavos: Literal[300, 500, 1000, 1500]
    missa_id: int | None = None


class ApoioCheckoutResponse(BaseModel):
    apoio_id: str
    checkout_url: str


class ApoioStatusResponse(BaseModel):
    status: str


class ApoioPixResponse(BaseModel):
    apoio_id: str
    qr_code: str
    qr_code_base64: str


class ApoioCartaoRequest(BaseModel):
    """Dados que o formulário de cartão do Mercado Pago devolve no navegador.
    O número do cartão NUNCA passa pelo nosso servidor: só o token."""
    valor_centavos: Literal[300, 500, 1000, 1500]
    missa_id: int | None = None
    token: str
    payment_method_id: str
    issuer_id: str | int | None = None
    installments: int = 1
    email: str | None = None
    tipo_documento: str | None = None
    numero_documento: str | None = None


class ApoioCartaoResponse(BaseModel):
    apoio_id: str
    status: str
