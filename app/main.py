"""FastAPI API: live store adapters, policy scraping/RAG, customer verification, protected /admin."""
import hmac
import logging
import uuid
from pathlib import Path
from typing import Any

import rius
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from pydantic import BaseModel, Field

from app.agents.workflow import build
from app.config import settings
from app.db import (
    delete_policy as db_delete_policy,
    event,
    facts,
    get_customer_session,
    get_setting,
    history,
    init,
    list_orders as db_list_orders,
    list_refund_requests,
    message,
    policies,
    save_customer_session,
    save_fact,
    set_setting,
    upsert_order_snapshot,
    upsert_policy as db_upsert_policy,
)
from app.services.auth import create_customer_token, require_admin, verify_customer_token
from app.services.facts import extract_facts
from app.services.guardrails import validate
from app.services.knowledge import scrape_policy_url, slugify_doc_id
from app.services.memory import delete_policy_vectors, seed_policies, upsert_fact, upsert_policy_vectors
from app.services.store import (
    VALID_PROVIDERS,
    fetch_order,
    list_store_orders,
    public_status as store_public_status,
    sync_orders_to_db,
    test_connection as store_test_connection,
    verify_order_ownership,
)

BASE = Path(__file__).parent
app = FastAPI(title='Enterprise Multi-Agent Support')
app.mount('/static', StaticFiles(directory=BASE / 'static'), name='static')
templates = Jinja2Templates(directory=BASE / 'templates')
workflow = None
_checkpoint_context = None


@app.on_event('startup')
def startup():
    global workflow, _checkpoint_context
    if not settings.database_url:
        raise RuntimeError('DATABASE_URL is required')
    init()
    if settings.rius_api_key:
        rius.init(
            api_key=settings.rius_api_key,
            service_name=settings.rius_service_name,
            capture_content=settings.rius_capture_content,
        )
    _checkpoint_context = PostgresSaver.from_conn_string(settings.database_url)
    checkpointer = _checkpoint_context.__enter__()
    checkpointer.setup()
    workflow = build(checkpointer)
    existing_policies = policies()
    result = seed_policies(existing_policies)
    event('system', 'knowledge_seeded', result)


@app.on_event('shutdown')
def shutdown():
    if _checkpoint_context is not None:
        _checkpoint_context.__exit__(None, None, None)


# --- Request Models ---

class VerifyRequest(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    email: str = Field(min_length=3, max_length=254)
    thread_id: str | None = None


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    thread_id: str | None = None
    session_token: str | None = None


class ApprovalRequest(BaseModel):
    thread_id: str
    approved: bool


class PolicyCreateRequest(BaseModel):
    id: str | None = Field(default=None, max_length=80)
    title: str = Field(min_length=2, max_length=160)
    body: str = Field(min_length=10, max_length=30000)


class PolicyScrapeRequest(BaseModel):
    url: str = Field(min_length=8, max_length=1000)
    title: str | None = Field(default=None, max_length=160)


class OrderUpsertRequest(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    customer: str = Field(min_length=1, max_length=160)
    email: str = Field(min_length=3, max_length=254)
    status: str = Field(default='Processing', max_length=60)
    amount: float = Field(ge=0)
    currency: str = Field(default='USD', max_length=8)
    delivered: bool = False
    refunded: bool = False


class StoreConfigRequest(BaseModel):
    store_provider: str
    shopify_store_domain: str | None = None
    shopify_access_token: str | None = None
    shopify_api_version: str | None = None
    woocommerce_url: str | None = None
    woocommerce_consumer_key: str | None = None
    woocommerce_consumer_secret: str | None = None
    custom_store_base_url: str | None = None
    custom_store_api_key: str | None = None
    custom_store_auth_header: str | None = None
    custom_store_auth_prefix: str | None = None
    custom_store_orders_path: str | None = None
    custom_store_order_path: str | None = None
    custom_store_refund_path: str | None = None


def view(thread_id: str) -> dict[str, Any]:
    state = workflow.get_state({'configurable': {'thread_id': thread_id}})
    if state.interrupts:
        return {
            'thread_id': thread_id,
            'status': 'approval_required',
            'approval': state.interrupts[0].value,
        }
    return {
        'thread_id': thread_id,
        'status': 'completed',
        'answer': state.values.get('answer', 'No response available.'),
    }


def _authorized_thread(thread_id: str, x_session_token: str | None, x_admin_key: str | None) -> bool:
    if settings.admin_api_key and x_admin_key and hmac.compare_digest(x_admin_key.strip(), settings.admin_api_key.strip()):
        return True
    if not settings.customer_auth_required:
        return True
    payload = verify_customer_token(x_session_token, expected_thread_id=thread_id)
    return payload is not None


# --- Public Pages ---

@app.get('/')
def home(request: Request):
    return templates.TemplateResponse(request, 'index.html', {
        'customer_auth_required': settings.customer_auth_required,
    })


@app.get('/admin')
def admin_page(request: Request):
    return templates.TemplateResponse(request, 'admin.html', {})


# --- Customer Endpoints ---

@app.post('/api/verify')
def verify_customer(req: VerifyRequest):
    """Verify customer ownership of an order using email + Order ID before exposing details."""
    thread = req.thread_id or str(uuid.uuid4())
    email = req.email.strip().lower()
    order_id = req.order_id.strip()
    try:
        order = fetch_order(order_id)
    except Exception as exc:
        logging.getLogger(__name__).exception('Store verification lookup failed')
        raise HTTPException(502, f'Store API error: {str(exc)[:200]}')

    if not order or not verify_order_ownership(order, email):
        event(thread, 'auth_failed', {'order_id': order_id})
        raise HTTPException(403, 'Order ID and email do not match our records.')

    save_customer_session(thread, email, order['id'])
    save_fact(thread, 'email', email)
    save_fact(thread, 'order_id', order['id'])
    token = create_customer_token(thread, email, order['id'])
    event(thread, 'auth_verified', {'order_id': order['id'], 'source': order.get('source')})
    return {
        'verified': True,
        'thread_id': thread,
        'order_id': order['id'],
        'email': email,
        'status': order['status'],
        'session_token': token,
    }


@app.post('/api/chat')
@rius.observe
def chat(req: ChatRequest, x_session_token: str | None = Header(default=None, alias='X-Session-Token')):
    thread = req.thread_id or str(uuid.uuid4())
    if req.thread_id:
        old = workflow.get_state({'configurable': {'thread_id': thread}})
        if old.interrupts:
            raise HTTPException(409, 'This refund request is awaiting review by a human support agent in the Admin panel.')

    try:
        validate(req.question)
    except ValueError as e:
        event(thread, 'guardrail_blocked', {'reason': str(e)})
        return {'thread_id': thread, 'status': 'completed', 'answer': 'I cannot help with that request.'}

    token = req.session_token or x_session_token
    token_payload = verify_customer_token(token, expected_thread_id=thread)
    verified_email = ''
    if token_payload:
        verified_email = token_payload.get('email', '')
    else:
        sess = get_customer_session(thread)
        if sess:
            verified_email = sess.get('email', '')

    try:
        extracted = extract_facts(req.question)
        for key, value in extracted.items():
            # Do not let free-text email override an authenticated session email.
            if key == 'email' and verified_email:
                continue
            upsert_fact(thread, key, value)
            save_fact(thread, key, value)
        message(thread, 'user', req.question)
        payload = {'question': req.question, 'thread_id': thread}
        if verified_email:
            payload['customer_email'] = verified_email
        workflow.invoke(payload, config={'configurable': {'thread_id': thread}})
        result = view(thread)
        if result['status'] == 'completed':
            message(thread, 'assistant', result['answer'])
        return result
    except Exception as e:
        logging.getLogger(__name__).exception('Chat workflow failed')
        event(thread, 'error', {'error_type': type(e).__name__, 'message': str(e)[:300]})
        raise HTTPException(500, 'Workflow failed; inspect server logs and /api/events/{thread_id}.')


@app.get('/api/events/{thread_id}')
def events(
    thread_id: str,
    x_session_token: str | None = Header(default=None, alias='X-Session-Token'),
    x_admin_key: str | None = Header(default=None, alias='X-Admin-Key'),
):
    if not _authorized_thread(thread_id, x_session_token, x_admin_key):
        # Return basic non-sensitive trace without failing fresh unverified chats
        with connect_safe() as c:
            rows = c.execute(
                'SELECT kind,created_at FROM events WHERE thread_id=%s ORDER BY created_at',
                (thread_id,),
            ).fetchall()
        return [{'kind': r['kind'], 'detail': {'redacted': True}, 'created_at': r['created_at'].isoformat()} for r in rows]

    with connect_safe() as c:
        rows = c.execute(
            'SELECT kind,detail,created_at FROM events WHERE thread_id=%s ORDER BY created_at',
            (thread_id,),
        ).fetchall()
    return [{'kind': r['kind'], 'detail': r['detail'], 'created_at': r['created_at'].isoformat()} for r in rows]


def connect_safe():
    from app.db import connect
    return connect()


@app.get('/api/health')
def health():
    return {
        'ok': workflow is not None,
        'index': settings.pinecone_index,
        'semantic_memory_namespace': 'customer-memory',
        'store_provider': store_public_status()['provider'],
        'customer_auth_required': settings.customer_auth_required,
        'admin_configured': bool(settings.admin_api_key),
    }


@app.get('/api/knowledge')
def knowledge():
    return {
        'documents': [
            {
                'id': d['id'],
                'title': d['title'],
                'source_type': d.get('source_type') or 'manual',
                'source_url': d.get('source_url'),
            }
            for d in policies()
        ],
        'source': 'pinecone',
    }


@app.get('/api/history/{thread_id}')
def conversation_history(
    thread_id: str,
    x_session_token: str | None = Header(default=None, alias='X-Session-Token'),
    x_admin_key: str | None = Header(default=None, alias='X-Admin-Key'),
):
    if not _authorized_thread(thread_id, x_session_token, x_admin_key):
        raise HTTPException(401, 'Verify your order or provide admin key to view history.')
    return history(thread_id)


@app.get('/api/memory/{thread_id}')
def memory_info(
    thread_id: str,
    x_admin_key: str | None = Depends(require_admin),
):
    return {
        'thread_id': thread_id,
        'facts': facts(thread_id),
        'namespace': 'customer-memory',
        'index': settings.pinecone_index,
    }


# --- Protected Admin API ---

@app.get('/api/admin/overview', dependencies=[Depends(require_admin)])
def admin_overview():
    return {
        'store': store_public_status(),
        'policies_count': len(policies()),
        'pending_refunds_count': len(list_refund_requests(status='pending')),
        'cached_orders_count': len(db_list_orders(limit=500)),
        'customer_auth_required': settings.customer_auth_required,
        'seed_demo_orders': settings.seed_demo_orders,
        'seed_default_policies': settings.seed_default_policies,
    }


@app.get('/api/admin/orders', dependencies=[Depends(require_admin)])
def admin_orders(limit: int = 50):
    try:
        orders = list_store_orders(limit=min(max(limit, 1), 200))
        return {'provider': store_public_status()['provider'], 'orders': orders}
    except Exception as exc:
        raise HTTPException(502, f'Store API error: {str(exc)[:250]}')


@app.post('/api/admin/orders', dependencies=[Depends(require_admin)])
def admin_upsert_order(req: OrderUpsertRequest):
    order = {
        'id': req.id.strip(),
        'customer': req.customer.strip(),
        'email': req.email.strip().lower(),
        'status': req.status.strip(),
        'amount': req.amount,
        'currency': req.currency.strip().upper() or 'USD',
        'delivered': req.delivered,
        'refunded': req.refunded,
        'source': 'postgres',
    }
    upsert_order_snapshot(order)
    return {'ok': True, 'order': order}


@app.post('/api/admin/store/config', dependencies=[Depends(require_admin)])
def admin_save_store_config(req: StoreConfigRequest):
    provider = req.store_provider.strip().lower()
    if provider not in VALID_PROVIDERS:
        raise HTTPException(400, f'Invalid provider. Choose one of: {", ".join(VALID_PROVIDERS)}')
    current = get_setting('store_config', {}) or {}
    updated = dict(current)
    updated['store_provider'] = provider
    for field in (
        'shopify_store_domain', 'shopify_access_token', 'shopify_api_version',
        'woocommerce_url', 'woocommerce_consumer_key', 'woocommerce_consumer_secret',
        'custom_store_base_url', 'custom_store_api_key', 'custom_store_auth_header',
        'custom_store_auth_prefix', 'custom_store_orders_path', 'custom_store_order_path',
        'custom_store_refund_path',
    ):
        val = getattr(req, field)
        if val is not None and val != '':
            updated[field] = val.strip() if isinstance(val, str) else val
    set_setting('store_config', updated)
    return {'ok': True, 'store': store_public_status()}


@app.post('/api/admin/store/test', dependencies=[Depends(require_admin)])
def admin_test_store():
    return store_test_connection()


@app.post('/api/admin/store/sync', dependencies=[Depends(require_admin)])
def admin_sync_store(limit: int = 100):
    try:
        return sync_orders_to_db(limit=min(max(limit, 1), 250))
    except Exception as exc:
        raise HTTPException(502, f'Sync failed: {str(exc)[:250]}')


@app.get('/api/admin/policies', dependencies=[Depends(require_admin)])
def admin_list_policies():
    rows = policies()
    return {
        'documents': [
            {
                'id': d['id'],
                'title': d['title'],
                'body': d['body'],
                'source_type': d.get('source_type') or 'manual',
                'source_url': d.get('source_url'),
                'updated_at': d['updated_at'].isoformat() if d.get('updated_at') else None,
            }
            for d in rows
        ]
    }


@app.post('/api/admin/policies', dependencies=[Depends(require_admin)])
def admin_save_policy(req: PolicyCreateRequest):
    doc_id = (req.id or '').strip() or slugify_doc_id(req.title)
    doc = db_upsert_policy(doc_id, req.title.strip(), req.body.strip(), source_type='manual', source_url=None)
    try:
        vec_info = upsert_policy_vectors(doc)
    except Exception as exc:
        logging.getLogger(__name__).exception('Pinecone indexing failed')
        raise HTTPException(502, f'Saved to database, but Pinecone indexing failed: {str(exc)[:200]}')
    event('system', 'policy_upserted', {'doc_id': doc_id, 'chunks': vec_info['chunks'], 'source_type': 'manual'})
    return {'ok': True, 'document': {'id': doc['id'], 'title': doc['title']}, 'vector_sync': vec_info}


@app.post('/api/admin/policies/scrape', dependencies=[Depends(require_admin)])
def admin_scrape_policy(req: PolicyScrapeRequest):
    try:
        scraped = scrape_policy_url(req.url)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(502, f'Failed to fetch URL: {str(exc)[:200]}')

    title = (req.title or '').strip() or scraped['title']
    doc = db_upsert_policy(
        scraped['id'],
        title,
        scraped['body'],
        source_type='url',
        source_url=scraped['source_url'],
    )
    try:
        vec_info = upsert_policy_vectors(doc)
    except Exception as exc:
        logging.getLogger(__name__).exception('Pinecone indexing failed for scraped URL')
        raise HTTPException(502, f'Scraped & saved to DB, but Pinecone indexing failed: {str(exc)[:200]}')
    event('system', 'policy_scraped', {'doc_id': doc['id'], 'url': scraped['source_url'], 'chunks': vec_info['chunks']})
    return {
        'ok': True,
        'document': {'id': doc['id'], 'title': doc['title'], 'source_url': doc['source_url'], 'chars': len(doc['body'])},
        'vector_sync': vec_info,
    }


@app.delete('/api/admin/policies/{doc_id}', dependencies=[Depends(require_admin)])
def admin_delete_policy(doc_id: str):
    deleted = db_delete_policy(doc_id)
    if not deleted:
        raise HTTPException(404, 'Policy document not found.')
    try:
        delete_policy_vectors(doc_id)
    except Exception as exc:
        logging.getLogger(__name__).warning('Pinecone delete warning for %s: %s', doc_id, exc)
    event('system', 'policy_deleted', {'doc_id': doc_id})
    return {'ok': True, 'doc_id': doc_id}


@app.get('/api/admin/refunds', dependencies=[Depends(require_admin)])
def admin_refunds(status: str | None = None):
    return {'refunds': list_refund_requests(status=status)}


@app.post('/api/admin/approve', dependencies=[Depends(require_admin)])
@rius.observe
def admin_approve(req: ApprovalRequest):
    state = workflow.get_state({'configurable': {'thread_id': req.thread_id}})
    if not state.interrupts:
        raise HTTPException(409, 'No pending approval for this case.')
    try:
        workflow.invoke(
            Command(resume={'approved': req.approved}),
            config={'configurable': {'thread_id': req.thread_id}},
        )
    except Exception:
        logging.getLogger(__name__).exception('Approval workflow failed')
        raise HTTPException(500, 'Approval failed; inspect server logs.')
    result = view(req.thread_id)
    if result['status'] == 'completed':
        message(req.thread_id, 'assistant', result['answer'])
    return result
