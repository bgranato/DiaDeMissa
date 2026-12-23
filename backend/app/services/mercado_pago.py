"""Integração server-to-server com o Checkout Pro do Mercado Pago."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

import httpx
from mercadopago.webhook import InvalidWebhookSignatureError, WebhookSignatureValidator

from app.core.config import settings

CHECKOUT_PREFERENCES_URL = "https://api.mercadopago.com/checkout/preferences"
PAYMENTS_URL = "https://api.mercadopago.com/v1/payments"
VALORES_PERMITIDOS = frozenset({300, 500, 1000, 1500})


class MercadoPagoErro(RuntimeError):
    """Erro seguro para o cliente; detalhes ficam somente nos logs do servidor."""


def configurado() -> bool:
    return bool(settings.APOIOS_ATIVOS and settings.MERCADOPAGO_ACCESS_TOKEN and settings.MERCADOPAGO_WEBHOOK_SECRET)


def _headers() -> dict[str, str]:
    token = settings.MERCADOPAGO_ACCESS_TOKEN
    if not token:
        raise MercadoPagoErro("Mercado Pago não configurado")
    return {"Authorization": f"Bearer {token}"}


def criar_checkout(*, apoio_id: str, valor_centavos: int) -> tuple[str, str]:
    """Cria uma preferência de pagamento e devolve URL hospedada + preference id."""
    if not configurado() or valor_centavos not in VALORES_PERMITIDOS:
        raise MercadoPagoErro("Apoios indisponíveis")

    base_url = settings.APP_BASE_URL.rstrip("/")
    retorno = f"{base_url}/?apoio=retorno&apoio_id={apoio_id}"
    payload: dict[str, Any] = {
        "items": [{"title": "Apoio voluntário ao Dia de Missa", "quantity": 1, "currency_id": "BRL", "unit_price": float(Decimal(valor_centavos) / Decimal(100))}],
        "external_reference": apoio_id,
        "back_urls": {"success": retorno, "pending": retorno, "failure": retorno},
        "notification_url": f"{base_url}/api/v1/apoios/mercadopago/webhook",
        "metadata": {"apoio_id": apoio_id, "tipo": "apoio_voluntario"},
    }
    # A mesma referência precisa produzir a mesma preferência se houver retry de rede.
    headers = {**_headers(), "X-Idempotency-Key": apoio_id}
    try:
        resposta = httpx.post(CHECKOUT_PREFERENCES_URL, headers=headers, json=payload, timeout=15)
        resposta.raise_for_status()
        dados = resposta.json()
        checkout_url = dados.get("init_point")
        preference_id = dados.get("id")
    except (httpx.HTTPError, ValueError) as exc:
        raise MercadoPagoErro("Não foi possível iniciar o Checkout Pro") from exc

    checkout_host = urlparse(checkout_url).hostname if isinstance(checkout_url, str) else None
    host_confiavel = bool(checkout_host and (
        checkout_host in {"mercadopago.com", "mercadopago.com.br"}
        or checkout_host.endswith(".mercadopago.com")
        or checkout_host.endswith(".mercadopago.com.br")
    ))
    if not isinstance(checkout_url, str) or not checkout_url.startswith("https://") or not host_confiavel or not isinstance(preference_id, str):
        raise MercadoPagoErro("Resposta inválida do Checkout Pro")
    return checkout_url, preference_id


def validar_assinatura_webhook(*, x_signature: str | None, x_request_id: str | None, payment_id: str) -> bool:
    secret = settings.MERCADOPAGO_WEBHOOK_SECRET
    if not secret or not x_signature or not x_request_id:
        return False
    try:
        WebhookSignatureValidator.validate(x_signature, x_request_id, payment_id, secret)
    except InvalidWebhookSignatureError:
        return False
    return True


def consultar_pagamento(payment_id: str) -> dict[str, Any]:
    try:
        resposta = httpx.get(f"{PAYMENTS_URL}/{payment_id}", headers=_headers(), timeout=15)
        resposta.raise_for_status()
        dados = resposta.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise MercadoPagoErro("Não foi possível confirmar o pagamento") from exc
    if not isinstance(dados, dict):
        raise MercadoPagoErro("Resposta inválida de pagamento")
    return dados


def criar_pix(*, apoio_id: str, valor_centavos: int, email: str | None) -> dict[str, str]:
    """Cria um pagamento Pix (API de pagamentos) para ser pago DENTRO do app:
    devolve o código copia-e-cola e o QR Code em imagem. A confirmação segue
    pelo mesmo webhook assinado (external_reference = apoio_id)."""
    if not configurado() or valor_centavos not in VALORES_PERMITIDOS:
        raise MercadoPagoErro("Apoios indisponíveis")
    base_url = settings.APP_BASE_URL.rstrip("/")
    payload: dict[str, Any] = {
        "transaction_amount": float(Decimal(valor_centavos) / Decimal(100)),
        "description": "Apoio voluntário ao Dia de Missa",
        "payment_method_id": "pix",
        "payer": {"email": email or "apoios@diademissa.com.br"},
        "external_reference": apoio_id,
        "notification_url": f"{base_url}/api/v1/apoios/mercadopago/webhook",
        "metadata": {"apoio_id": apoio_id, "tipo": "apoio_voluntario"},
    }
    headers = {**_headers(), "X-Idempotency-Key": f"pix-{apoio_id}"}
    try:
        resposta = httpx.post(PAYMENTS_URL, headers=headers, json=payload, timeout=15)
        resposta.raise_for_status()
        dados = resposta.json()
        dados_pix = (dados.get("point_of_interaction") or {}).get("transaction_data") or {}
        qr_code = dados_pix.get("qr_code")
        qr_base64 = dados_pix.get("qr_code_base64")
        payment_id = dados.get("id")
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        raise MercadoPagoErro("Não foi possível gerar o Pix") from exc
    if not isinstance(qr_code, str) or not qr_code or not isinstance(qr_base64, str) or payment_id is None:
        raise MercadoPagoErro("Resposta inválida do Pix")
    return {"payment_id": str(payment_id), "qr_code": qr_code, "qr_code_base64": qr_base64}


def criar_pagamento_cartao(*, apoio_id: str, valor_centavos: int, token: str,
                           payment_method_id: str, issuer_id: str | int | None,
                           email: str | None, tipo_documento: str | None,
                           numero_documento: str | None) -> dict[str, str]:
    """Pagamento com cartão feito DENTRO do app: recebe só o token gerado pelo
    formulário do Mercado Pago no navegador (o cartão nunca chega aqui).
    Sempre 1 parcela. A confirmação final segue pelo webhook assinado."""
    if not configurado() or valor_centavos not in VALORES_PERMITIDOS:
        raise MercadoPagoErro("Apoios indisponíveis")
    base_url = settings.APP_BASE_URL.rstrip("/")
    payer: dict[str, Any] = {"email": email or "apoios@diademissa.com.br"}
    if tipo_documento and numero_documento:
        payer["identification"] = {"type": tipo_documento, "number": numero_documento}
    payload: dict[str, Any] = {
        "transaction_amount": float(Decimal(valor_centavos) / Decimal(100)),
        "token": token,
        "description": "Apoio voluntário ao Dia de Missa",
        "installments": 1,
        "payment_method_id": payment_method_id,
        "payer": payer,
        "external_reference": apoio_id,
        "notification_url": f"{base_url}/api/v1/apoios/mercadopago/webhook",
        "metadata": {"apoio_id": apoio_id, "tipo": "apoio_voluntario"},
    }
    if issuer_id not in (None, ""):
        payload["issuer_id"] = issuer_id
    headers = {**_headers(), "X-Idempotency-Key": f"cartao-{apoio_id}"}
    try:
        resposta = httpx.post(PAYMENTS_URL, headers=headers, json=payload, timeout=20)
        resposta.raise_for_status()
        dados = resposta.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise MercadoPagoErro("Não foi possível processar o cartão") from exc
    if not isinstance(dados, dict) or dados.get("id") is None:
        raise MercadoPagoErro("Resposta inválida do cartão")
    return {"payment_id": str(dados["id"]), "status": str(dados.get("status") or "desconhecido")}
