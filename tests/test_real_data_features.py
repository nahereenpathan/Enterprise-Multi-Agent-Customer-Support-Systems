import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.services import auth, facts, knowledge, store


def test_extract_order_id_supports_real_formats():
    assert facts.extract_order_id('Where is #1042?') == '1042'
    assert facts.extract_order_id('Track ORD-1002 please') == 'ORD-1002'
    assert facts.extract_order_id('Check order AB12345') == 'AB12345'
    assert facts.extract_order_id('What is my order status?') == ''
    assert facts.extract_order_id('Refund policy please') == ''


def test_extract_facts_email_and_order():
    found = facts.extract_facts('My order #5501 email is Alice@Shop.com')
    assert found['order_id'] == '5501'
    assert found['email'] == 'alice@shop.com'


def test_shopify_order_normalization():
    raw = {
        'id': 9876543210,
        'name': '#1088',
        'email': 'buyer@example.com',
        'total_price': '149.50',
        'currency': 'inr',
        'fulfillment_status': 'fulfilled',
        'financial_status': 'paid',
        'customer': {'first_name': 'Asha', 'last_name': 'Verma'},
        'line_items': [{'title': 'Headphones', 'quantity': 2, 'price': '74.75'}],
    }
    order = store._normalize_shopify_order(raw)
    assert order['id'] == '#1088'
    assert order['external_id'] == '9876543210'
    assert order['customer'] == 'Asha Verma'
    assert order['email'] == 'buyer@example.com'
    assert order['amount'] == 149.5
    assert order['currency'] == 'INR'
    assert order['delivered'] is True
    assert order['refunded'] is False
    assert order['source'] == 'shopify'


def test_woocommerce_order_normalization():
    raw = {
        'id': 42,
        'number': '42',
        'status': 'processing',
        'total': '89.00',
        'currency': 'USD',
        'billing': {'first_name': 'Ravi', 'last_name': 'Patel', 'email': 'ravi@example.com'},
        'line_items': [{'name': 'Shoes', 'quantity': 1, 'total': '89.00'}],
    }
    order = store._normalize_woo_order(raw)
    assert order['id'] == '42'
    assert order['status'] == 'Processing'
    assert order['delivered'] is False
    assert order['refunded'] is False
    assert order['email'] == 'ravi@example.com'
    assert order['source'] == 'woocommerce'


def test_custom_order_normalization():
    raw = {
        'order_number': 'INV-900',
        'customer': {'name': 'Neha', 'email': 'NEHA@test.com'},
        'order_status': 'Refunded',
        'total_price': 250,
        'currency': 'EUR',
    }
    order = store._normalize_custom_order(raw)
    assert order['id'] == 'INV-900'
    assert order['customer'] == 'Neha'
    assert order['email'] == 'neha@test.com'
    assert order['refunded'] is True
    assert order['currency'] == 'EUR'
    assert order['source'] == 'custom'


def test_verify_order_ownership():
    order = {'id': '#1001', 'email': 'owner@shop.com'}
    assert store.verify_order_ownership(order, 'OWNER@shop.com') is True
    assert store.verify_order_ownership(order, 'other@shop.com') is False
    assert store.verify_order_ownership(order, '') is False
    assert store.verify_order_ownership({'id': '#1001', 'email': ''}, 'owner@shop.com') is False


def test_policy_html_extraction_and_chunking():
    html = (
        '<html><head><title>Returns FAQ</title><style>.x{color:red}</style></head>'
        '<body><nav>Menu</nav><main><h1>Return Policy</h1>'
        '<p>' + ('Items may be returned within 30 days of delivery. ' * 50) + '</p>'
        '</main><footer>Copyright</footer></body></html>'
    )
    title, text = knowledge.extract_text_from_html(html)
    assert title == 'Returns FAQ'
    assert 'Menu' not in text
    assert 'Copyright' not in text
    assert '30 days' in text
    chunks = knowledge.chunk_text(text, chunk_size=500, overlap=80)
    assert len(chunks) >= 3
    assert all(len(c) <= 500 for c in chunks)


def test_ssrf_url_validation_blocks_internal_hosts():
    with pytest.raises(ValueError):
        knowledge._validate_public_url('http://localhost:8000/secret')
    with pytest.raises(ValueError):
        knowledge._validate_public_url('http://127.0.0.1/admin')
    with pytest.raises(ValueError):
        knowledge._validate_public_url('file:///etc/passwd')


def test_customer_session_token_roundtrip_and_tampering():
    tok = auth.create_customer_token('thread-1', 'Alice@Shop.com', '#1001')
    payload = auth.verify_customer_token(tok, expected_thread_id='thread-1')
    assert payload is not None
    assert payload['email'] == 'alice@shop.com'
    assert payload['oid'] == '#1001'
    assert auth.verify_customer_token(tok, expected_thread_id='thread-2') is None
    assert auth.verify_customer_token(tok + 'x', expected_thread_id='thread-1') is None


def test_api_pages_auth_and_verify(monkeypatch):
    import app.main as main_mod

    monkeypatch.setattr(settings, 'admin_api_key', 'test-admin-secret')
    monkeypatch.setattr(settings, 'customer_auth_required', True)
    monkeypatch.setattr(main_mod, 'fetch_order', lambda oid: {
        'id': '#1001',
        'email': 'real@customer.com',
        'status': 'Shipped',
        'amount': 99.0,
        'currency': 'USD',
        'source': 'shopify',
    } if oid == '#1001' else None)
    monkeypatch.setattr(main_mod, 'save_customer_session', lambda *a, **k: None)
    monkeypatch.setattr(main_mod, 'save_fact', lambda *a, **k: None)
    monkeypatch.setattr(main_mod, 'event', lambda *a, **k: None)
    monkeypatch.setattr(main_mod, 'policies', lambda: [])
    monkeypatch.setattr(main_mod, 'list_refund_requests', lambda status=None: [])
    monkeypatch.setattr(main_mod, 'db_list_orders', lambda limit=500: [])
    monkeypatch.setattr(store, 'get_setting', lambda key, default=None: {})

    client = TestClient(main_mod.app)

    assert client.get('/').status_code == 200
    assert client.get('/admin').status_code == 200

    # Admin endpoints must reject unauthenticated requests
    assert client.get('/api/admin/overview').status_code == 401
    assert client.get('/api/admin/overview', headers={'X-Admin-Key': 'wrong'}).status_code == 401
    ok_admin = client.get('/api/admin/overview', headers={'X-Admin-Key': 'test-admin-secret'})
    assert ok_admin.status_code == 200
    assert ok_admin.json()['store']['provider'] in store.VALID_PROVIDERS

    # Memory endpoint is admin-only
    assert client.get('/api/memory/t1').status_code == 401

    # Customer verification enforces email match
    bad = client.post('/api/verify', json={'order_id': '#1001', 'email': 'hacker@evil.com'})
    assert bad.status_code == 403

    good = client.post('/api/verify', json={'order_id': '#1001', 'email': 'REAL@customer.com'})
    assert good.status_code == 200
    body = good.json()
    assert body['verified'] is True
    assert body['order_id'] == '#1001'
    assert body['session_token']
