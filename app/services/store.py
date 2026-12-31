"""Plug-and-play e-commerce store adapter: Shopify, WooCommerce, Custom REST, or Postgres.

Every adapter returns a normalized order dictionary:
{
    "id": str,
    "external_id": str,
    "customer": str,
    "email": str,
    "status": str,
    "amount": float,
    "currency": str,
    "delivered": bool,
    "refunded": bool,
    "source": str,
    "line_items": list[dict],
    "created_at": str | None,
}
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import settings
from app.db import (
    get_order as db_get_order,
    get_setting,
    list_orders as db_list_orders,
    refund as db_refund,
    upsert_order_snapshot,
)

logger = logging.getLogger(__name__)

VALID_PROVIDERS = ('postgres', 'shopify', 'woocommerce', 'custom')


def active_config() -> dict[str, Any]:
    """Merge env defaults with non-secret runtime overrides stored in Postgres."""
    override = get_setting('store_config', {}) or {}
    provider = (override.get('store_provider') or settings.store_provider or 'postgres').strip().lower()
    if provider not in VALID_PROVIDERS:
        provider = 'postgres'
    return {
        'provider': provider,
        'timeout': float(settings.store_request_timeout or 15.0),
        'shopify_store_domain': (override.get('shopify_store_domain') or settings.shopify_store_domain).strip(),
        'shopify_access_token': (override.get('shopify_access_token') or settings.shopify_access_token).strip(),
        'shopify_api_version': (override.get('shopify_api_version') or settings.shopify_api_version or '2025-01').strip(),
        'woocommerce_url': (override.get('woocommerce_url') or settings.woocommerce_url).strip().rstrip('/'),
        'woocommerce_consumer_key': (override.get('woocommerce_consumer_key') or settings.woocommerce_consumer_key).strip(),
        'woocommerce_consumer_secret': (override.get('woocommerce_consumer_secret') or settings.woocommerce_consumer_secret).strip(),
        'custom_store_base_url': (override.get('custom_store_base_url') or settings.custom_store_base_url).strip().rstrip('/'),
        'custom_store_api_key': (override.get('custom_store_api_key') or settings.custom_store_api_key).strip(),
        'custom_store_auth_header': (override.get('custom_store_auth_header') or settings.custom_store_auth_header or 'Authorization').strip(),
        'custom_store_auth_prefix': override.get('custom_store_auth_prefix', settings.custom_store_auth_prefix),
        'custom_store_orders_path': (override.get('custom_store_orders_path') or settings.custom_store_orders_path or '/orders').strip(),
        'custom_store_order_path': (override.get('custom_store_order_path') or settings.custom_store_order_path or '/orders/{order_id}').strip(),
        'custom_store_refund_path': (override.get('custom_store_refund_path') or settings.custom_store_refund_path or '/orders/{order_id}/refund').strip(),
    }


def public_status() -> dict[str, Any]:
    """Safe, secret-free store configuration status for Admin UI."""
    cfg = active_config()
    return {
        'provider': cfg['provider'],
        'valid_providers': list(VALID_PROVIDERS),
        'shopify_configured': bool(cfg['shopify_store_domain'] and cfg['shopify_access_token']),
        'shopify_store_domain': cfg['shopify_store_domain'],
        'shopify_api_version': cfg['shopify_api_version'],
        'woocommerce_configured': bool(
            cfg['woocommerce_url'] and cfg['woocommerce_consumer_key'] and cfg['woocommerce_consumer_secret']
        ),
        'woocommerce_url': cfg['woocommerce_url'],
        'custom_configured': bool(cfg['custom_store_base_url']),
        'custom_store_base_url': cfg['custom_store_base_url'],
        'custom_store_order_path': cfg['custom_store_order_path'],
        'custom_store_orders_path': cfg['custom_store_orders_path'],
        'custom_store_refund_path': cfg['custom_store_refund_path'],
    }


def _to_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _normalize_shopify_order(o: dict[str, Any]) -> dict[str, Any]:
    fulfillment = (o.get('fulfillment_status') or '').lower()
    financial = (o.get('financial_status') or '').lower()
    cancelled = bool(o.get('cancelled_at'))
    refunded = financial in ('refunded',) or bool(o.get('refunds'))
    delivered = fulfillment == 'fulfilled' and not cancelled

    if cancelled:
        status = 'Cancelled'
    elif refunded:
        status = 'Refunded'
    elif fulfillment == 'fulfilled':
        status = 'Delivered'
    elif fulfillment == 'partial':
        status = 'Partially shipped'
    else:
        status = 'Processing'

    customer_obj = o.get('customer') or {}
    customer_name = ' '.join(
        p for p in (customer_obj.get('first_name'), customer_obj.get('last_name')) if p
    ).strip() or customer_obj.get('name') or 'Customer'
    email = (o.get('email') or o.get('contact_email') or customer_obj.get('email') or '').strip().lower()
    items = [
        {'title': li.get('title') or li.get('name'), 'quantity': li.get('quantity', 1), 'price': _to_float(li.get('price'))}
        for li in (o.get('line_items') or [])
    ]
    return {
        'id': str(o.get('name') or o.get('order_number') or o.get('id')),
        'external_id': str(o.get('id')),
        'customer': customer_name,
        'email': email,
        'status': status,
        'amount': _to_float(o.get('total_price') or o.get('current_total_price')),
        'currency': (o.get('currency') or 'USD').upper(),
        'delivered': delivered,
        'refunded': refunded,
        'source': 'shopify',
        'line_items': items,
        'created_at': o.get('created_at'),
    }


def _normalize_woo_order(o: dict[str, Any]) -> dict[str, Any]:
    raw_status = (o.get('status') or 'processing').lower()
    billing = o.get('billing') or {}
    customer_name = ' '.join(
        p for p in (billing.get('first_name'), billing.get('last_name')) if p
    ).strip() or 'Customer'
    email = (billing.get('email') or '').strip().lower()
    delivered = raw_status == 'completed'
    refunded = raw_status == 'refunded' or bool(o.get('refunds'))
    status_map = {
        'pending': 'Pending payment',
        'processing': 'Processing',
        'on-hold': 'On hold',
        'completed': 'Delivered',
        'cancelled': 'Cancelled',
        'refunded': 'Refunded',
        'failed': 'Failed',
    }
    items = [
        {'title': li.get('name'), 'quantity': li.get('quantity', 1), 'price': _to_float(li.get('total'))}
        for li in (o.get('line_items') or [])
    ]
    return {
        'id': str(o.get('number') or o.get('id')),
        'external_id': str(o.get('id')),
        'customer': customer_name,
        'email': email,
        'status': status_map.get(raw_status, raw_status.replace('-', ' ').title()),
        'amount': _to_float(o.get('total')),
        'currency': (o.get('currency') or 'USD').upper(),
        'delivered': delivered,
        'refunded': refunded,
        'source': 'woocommerce',
        'line_items': items,
        'created_at': o.get('date_created'),
    }


def _normalize_custom_order(o: dict[str, Any]) -> dict[str, Any]:
    """Flexible mapping for custom e-commerce REST APIs."""
    status = str(o.get('status') or o.get('order_status') or 'Unknown')
    status_low = status.lower()
    delivered = bool(o['delivered']) if 'delivered' in o else status_low in ('delivered', 'completed', 'fulfilled')
    refunded = bool(o['refunded']) if 'refunded' in o else status_low in ('refunded', 'refund approved')
    email = (
        o.get('email')
        or o.get('customer_email')
        or (o.get('customer') if isinstance(o.get('customer'), dict) else {}).get('email')
        or ''
    )
    customer_val = o.get('customer_name') or o.get('customer')
    if isinstance(customer_val, dict):
        customer_name = customer_val.get('name') or customer_val.get('first_name') or 'Customer'
    else:
        customer_name = str(customer_val or 'Customer')
    oid = str(o.get('id') or o.get('order_id') or o.get('order_number') or '')
    return {
        'id': oid,
        'external_id': str(o.get('external_id') or oid),
        'customer': customer_name,
        'email': str(email).strip().lower(),
        'status': status,
        'amount': _to_float(o.get('amount') if o.get('amount') is not None else o.get('total') or o.get('total_price')),
        'currency': str(o.get('currency') or 'USD').upper(),
        'delivered': delivered,
        'refunded': refunded,
        'source': 'custom',
        'line_items': o.get('line_items') or o.get('items') or [],
        'created_at': o.get('created_at'),
    }


def _normalize_pg_order(row: dict[str, Any]) -> dict[str, Any]:
    return {
        'id': str(row['id']),
        'external_id': str(row['id']),
        'customer': row.get('customer') or 'Customer',
        'email': (row.get('customer_email') or row.get('email') or '').strip().lower(),
        'status': row.get('status') or 'Unknown',
        'amount': _to_float(row.get('amount')),
        'currency': (row.get('currency') or 'USD').upper(),
        'delivered': bool(row.get('delivered', False)),
        'refunded': bool(row.get('refunded', False)),
        'source': row.get('external_source') or 'postgres',
        'line_items': [],
        'created_at': row.get('updated_at').isoformat() if hasattr(row.get('updated_at'), 'isoformat') else row.get('updated_at'),
    }


def _custom_headers(cfg: dict[str, Any]) -> dict[str, str]:
    headers = {'Accept': 'application/json'}
    if cfg['custom_store_api_key']:
        prefix = cfg['custom_store_auth_prefix'] or ''
        headers[cfg['custom_store_auth_header']] = f"{prefix}{cfg['custom_store_api_key']}"
    return headers


def _shopify_domain(raw: str) -> str:
    d = raw.strip().replace('https://', '').replace('http://', '').rstrip('/')
    return d


def fetch_order(order_id: str) -> dict[str, Any] | None:
    """Fetch a single order from the active store provider and cache snapshot in Postgres."""
    oid = (order_id or '').strip()
    if not oid:
        return None
    cfg = active_config()
    provider = cfg['provider']

    if provider == 'postgres':
        row = db_get_order(oid)
        return _normalize_pg_order(row) if row else None

    if provider == 'shopify':
        if not (cfg['shopify_store_domain'] and cfg['shopify_access_token']):
            raise RuntimeError('Shopify credentials are missing (SHOPIFY_STORE_DOMAIN, SHOPIFY_ACCESS_TOKEN).')
        domain = _shopify_domain(cfg['shopify_store_domain'])
        base = f"https://{domain}/admin/api/{cfg['shopify_api_version']}"
        headers = {'X-Shopify-Access-Token': cfg['shopify_access_token'], 'Accept': 'application/json'}
        clean = oid.lstrip('#')
        with httpx.Client(timeout=cfg['timeout']) as client:
            if clean.isdigit() and len(clean) >= 10:
                r = client.get(f'{base}/orders/{clean}.json', headers=headers)
                if r.status_code == 404:
                    return None
                r.raise_for_status()
                raw = r.json().get('order')
            else:
                r = client.get(f'{base}/orders.json', headers=headers, params={'name': f'#{clean}', 'status': 'any', 'limit': 1})
                r.raise_for_status()
                orders = r.json().get('orders') or []
                if not orders:
                    r2 = client.get(f'{base}/orders.json', headers=headers, params={'name': oid, 'status': 'any', 'limit': 1})
                    r2.raise_for_status()
                    orders = r2.json().get('orders') or []
                raw = orders[0] if orders else None
        if not raw:
            return None
        order = _normalize_shopify_order(raw)
        upsert_order_snapshot(order)
        return order

    if provider == 'woocommerce':
        if not (cfg['woocommerce_url'] and cfg['woocommerce_consumer_key'] and cfg['woocommerce_consumer_secret']):
            raise RuntimeError('WooCommerce credentials are missing.')
        clean = oid.lstrip('#')
        url = f"{cfg['woocommerce_url']}/wp-json/wc/v3/orders/{clean}"
        with httpx.Client(timeout=cfg['timeout']) as client:
            r = client.get(url, auth=(cfg['woocommerce_consumer_key'], cfg['woocommerce_consumer_secret']))
            if r.status_code == 404:
                return None
            r.raise_for_status()
            raw = r.json()
        order = _normalize_woo_order(raw)
        upsert_order_snapshot(order)
        return order

    if provider == 'custom':
        if not cfg['custom_store_base_url']:
            raise RuntimeError('Custom store URL is missing (CUSTOM_STORE_BASE_URL).')
        path = cfg['custom_store_order_path'].format(order_id=oid.lstrip('#'))
        url = f"{cfg['custom_store_base_url']}/{path.lstrip('/')}"
        with httpx.Client(timeout=cfg['timeout']) as client:
            r = client.get(url, headers=_custom_headers(cfg))
            if r.status_code == 404:
                return None
            r.raise_for_status()
            data = r.json()
        raw = data.get('order') if isinstance(data, dict) and isinstance(data.get('order'), dict) else data
        if not isinstance(raw, dict):
            return None
        order = _normalize_custom_order(raw)
        upsert_order_snapshot(order)
        return order

    return None


def list_store_orders(limit: int = 50) -> list[dict[str, Any]]:
    """List recent orders from the active store provider."""
    cfg = active_config()
    provider = cfg['provider']

    if provider == 'postgres':
        return [_normalize_pg_order(r) for r in db_list_orders(limit=limit)]

    if provider == 'shopify':
        if not (cfg['shopify_store_domain'] and cfg['shopify_access_token']):
            raise RuntimeError('Shopify credentials are missing.')
        domain = _shopify_domain(cfg['shopify_store_domain'])
        url = f"https://{domain}/admin/api/{cfg['shopify_api_version']}/orders.json"
        headers = {'X-Shopify-Access-Token': cfg['shopify_access_token'], 'Accept': 'application/json'}
        with httpx.Client(timeout=cfg['timeout']) as client:
            r = client.get(url, headers=headers, params={'status': 'any', 'limit': min(limit, 250)})
            r.raise_for_status()
            rows = r.json().get('orders') or []
        return [_normalize_shopify_order(o) for o in rows]

    if provider == 'woocommerce':
        if not (cfg['woocommerce_url'] and cfg['woocommerce_consumer_key'] and cfg['woocommerce_consumer_secret']):
            raise RuntimeError('WooCommerce credentials are missing.')
        url = f"{cfg['woocommerce_url']}/wp-json/wc/v3/orders"
        with httpx.Client(timeout=cfg['timeout']) as client:
            r = client.get(url, auth=(cfg['woocommerce_consumer_key'], cfg['woocommerce_consumer_secret']), params={'per_page': min(limit, 100)})
            r.raise_for_status()
            rows = r.json()
        return [_normalize_woo_order(o) for o in rows]

    if provider == 'custom':
        if not cfg['custom_store_base_url']:
            raise RuntimeError('Custom store URL is missing.')
        url = f"{cfg['custom_store_base_url']}/{cfg['custom_store_orders_path'].lstrip('/')}"
        with httpx.Client(timeout=cfg['timeout']) as client:
            r = client.get(url, headers=_custom_headers(cfg), params={'limit': limit})
            r.raise_for_status()
            data = r.json()
        rows = data.get('orders') if isinstance(data, dict) else data
        if not isinstance(rows, list):
            rows = []
        return [_normalize_custom_order(o) for o in rows[:limit]]

    return []


def sync_orders_to_db(limit: int = 100) -> dict[str, Any]:
    """Pull orders from the active external store into Postgres cache."""
    cfg = active_config()
    if cfg['provider'] == 'postgres':
        rows = db_list_orders(limit=limit)
        return {'provider': 'postgres', 'synced': len(rows), 'note': 'Using local PostgreSQL directly.'}
    orders = list_store_orders(limit=limit)
    for o in orders:
        upsert_order_snapshot(o)
    return {'provider': cfg['provider'], 'synced': len(orders)}


def issue_store_refund(order_id: str, amount: float | None = None, reason: str = 'Approved by support reviewer') -> dict[str, Any]:
    """Execute a refund in the configured store provider (or mark approved in Postgres)."""
    cfg = active_config()
    provider = cfg['provider']

    if provider == 'postgres':
        updated = db_refund(order_id)
        return {'provider': 'postgres', 'executed': updated, 'status': 'local_db_updated' if updated else 'already_refunded'}

    order = fetch_order(order_id)
    if not order:
        raise ValueError(f'Order {order_id} not found in {provider}')
    ext_id = order['external_id']

    if provider == 'shopify':
        domain = _shopify_domain(cfg['shopify_store_domain'])
        base = f"https://{domain}/admin/api/{cfg['shopify_api_version']}"
        headers = {'X-Shopify-Access-Token': cfg['shopify_access_token'], 'Content-Type': 'application/json'}
        refund_amount = f"{float(amount if amount is not None else order['amount']):.2f}"
        with httpx.Client(timeout=cfg['timeout']) as client:
            calc = client.post(
                f'{base}/orders/{ext_id}/refunds/calculate.json',
                headers=headers,
                json={'refund': {'shipping': {'full_refund': True}}},
            )
            calc.raise_for_status()
            txns = calc.json().get('refund', {}).get('transactions') or []
            if txns:
                for t in txns:
                    t['kind'] = 'refund'
                    t['amount'] = t.get('amount') or refund_amount
            payload = {'refund': {'note': reason, 'notify': True, 'transactions': txns}}
            r = client.post(f'{base}/orders/{ext_id}/refunds.json', headers=headers, json=payload)
            r.raise_for_status()
        return {'provider': 'shopify', 'executed': True, 'status': 'shopify_refund_created'}

    if provider == 'woocommerce':
        url = f"{cfg['woocommerce_url']}/wp-json/wc/v3/orders/{ext_id}/refunds"
        payload = {
            'amount': f"{float(amount if amount is not None else order['amount']):.2f}",
            'reason': reason,
            'api_refund': True,
        }
        with httpx.Client(timeout=cfg['timeout']) as client:
            r = client.post(url, auth=(cfg['woocommerce_consumer_key'], cfg['woocommerce_consumer_secret']), json=payload)
            r.raise_for_status()
        return {'provider': 'woocommerce', 'executed': True, 'status': 'woocommerce_refund_created'}

    if provider == 'custom':
        path = cfg['custom_store_refund_path'].format(order_id=ext_id)
        url = f"{cfg['custom_store_base_url']}/{path.lstrip('/')}"
        payload = {'order_id': order['id'], 'amount': amount if amount is not None else order['amount'], 'reason': reason}
        with httpx.Client(timeout=cfg['timeout']) as client:
            r = client.post(url, headers=_custom_headers(cfg), json=payload)
            r.raise_for_status()
        return {'provider': 'custom', 'executed': True, 'status': 'custom_refund_requested'}

    return {'provider': provider, 'executed': False, 'status': 'unsupported'}


def test_connection() -> dict[str, Any]:
    """Quick connectivity check for the Admin Panel."""
    cfg = active_config()
    try:
        orders = list_store_orders(limit=3)
        return {'ok': True, 'provider': cfg['provider'], 'sample_count': len(orders)}
    except Exception as exc:
        logger.warning('Store connection test failed: %s', exc)
        return {'ok': False, 'provider': cfg['provider'], 'error': str(exc)[:300]}


def verify_order_ownership(order: dict[str, Any], email: str | None) -> bool:
    """Case-insensitive email match for customer privacy."""
    if not order:
        return False
    expected = (order.get('email') or '').strip().lower()
    provided = (email or '').strip().lower()
    if not expected:
        # Refuse unverified access when an order record lacks an email under strict auth.
        return False
    return bool(provided) and provided == expected
