"""PostgreSQL is the transactional source of truth for logs, approvals, config, and cached data."""
import json
import uuid
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Json

from app.config import settings


DATA = Path(__file__).resolve().parents[1] / 'data'


def connect():
    if not settings.database_url:
        raise RuntimeError('DATABASE_URL is required')
    return psycopg.connect(settings.database_url, row_factory=dict_row)


def init():
    with connect() as c:
        c.execute(
            'CREATE TABLE IF NOT EXISTS orders('
            'id TEXT PRIMARY KEY, customer TEXT, customer_email TEXT, status TEXT, '
            'amount NUMERIC(12,2), currency TEXT DEFAULT \'USD\', delivered BOOLEAN, '
            'refunded BOOLEAN, external_source TEXT DEFAULT \'postgres\', '
            'updated_at TIMESTAMPTZ DEFAULT now())'
        )
        # Safe schema upgrades for existing Render Postgres databases
        c.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS customer_email TEXT")
        c.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS currency TEXT DEFAULT 'USD'")
        c.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS external_source TEXT DEFAULT 'postgres'")
        c.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT now()")

        c.execute(
            'CREATE TABLE IF NOT EXISTS events('
            'id UUID PRIMARY KEY, thread_id TEXT, kind TEXT, detail JSONB, '
            'created_at TIMESTAMPTZ DEFAULT now())'
        )
        c.execute(
            'CREATE TABLE IF NOT EXISTS messages('
            'id UUID PRIMARY KEY, thread_id TEXT, role TEXT, content TEXT, '
            'created_at TIMESTAMPTZ DEFAULT now())'
        )
        c.execute(
            'CREATE TABLE IF NOT EXISTS refund_requests('
            'id UUID PRIMARY KEY, thread_id TEXT NOT NULL, order_id TEXT NOT NULL, '
            'customer_email TEXT, decision TEXT NOT NULL DEFAULT \'pending\', '
            'amount NUMERIC(12,2), currency TEXT DEFAULT \'USD\', '
            'external_status TEXT, created_at TIMESTAMPTZ DEFAULT now(), decided_at TIMESTAMPTZ)'
        )
        c.execute("ALTER TABLE refund_requests ADD COLUMN IF NOT EXISTS customer_email TEXT")
        c.execute("ALTER TABLE refund_requests ADD COLUMN IF NOT EXISTS currency TEXT DEFAULT 'USD'")
        c.execute("ALTER TABLE refund_requests ADD COLUMN IF NOT EXISTS external_status TEXT")

        c.execute(
            'CREATE TABLE IF NOT EXISTS memory_facts('
            'thread_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, '
            'PRIMARY KEY(thread_id, key))'
        )
        c.execute(
            'CREATE TABLE IF NOT EXISTS knowledge_documents('
            'id TEXT PRIMARY KEY, title TEXT, body TEXT, '
            'source_type TEXT DEFAULT \'manual\', source_url TEXT, '
            'created_at TIMESTAMPTZ DEFAULT now(), updated_at TIMESTAMPTZ DEFAULT now())'
        )
        c.execute("ALTER TABLE knowledge_documents ADD COLUMN IF NOT EXISTS source_type TEXT DEFAULT 'manual'")
        c.execute("ALTER TABLE knowledge_documents ADD COLUMN IF NOT EXISTS source_url TEXT")
        c.execute("ALTER TABLE knowledge_documents ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT now()")

        c.execute(
            'CREATE TABLE IF NOT EXISTS customer_sessions('
            'thread_id TEXT PRIMARY KEY, email TEXT NOT NULL, '
            'verified_order_id TEXT, verified_at TIMESTAMPTZ DEFAULT now())'
        )
        c.execute(
            'CREATE TABLE IF NOT EXISTS app_settings('
            'key TEXT PRIMARY KEY, value JSONB NOT NULL, updated_at TIMESTAMPTZ DEFAULT now())'
        )

        # Demo order seeding is opt-in (SEED_DEMO_ORDERS=true) so real deployments stay clean.
        if settings.seed_demo_orders and (DATA / 'orders.json').exists():
            for o in json.loads((DATA / 'orders.json').read_text(encoding='utf-8')):
                email = o.get('email') or f"{o['id'].lower()}@example.com"
                c.execute(
                    'INSERT INTO orders(id,customer,customer_email,status,amount,delivered,refunded,external_source) '
                    'VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING',
                    (o['id'], o['customer'], email, o['status'], o['amount'],
                     o['delivered'], o['refunded'], 'demo'),
                )
        # Default policy seeding is opt-in (SEED_DEFAULT_POLICIES=true) and never overwrites admin edits.
        if settings.seed_default_policies and (DATA / 'policies.json').exists():
            for d in json.loads((DATA / 'policies.json').read_text(encoding='utf-8')):
                c.execute(
                    'INSERT INTO knowledge_documents(id,title,body,source_type) '
                    'VALUES(%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING',
                    (d['id'], d['title'], d['text'], 'seed'),
                )


def event(thread, kind, detail):
    with connect() as c:
        c.execute(
            'INSERT INTO events(id,thread_id,kind,detail) VALUES(%s,%s,%s,%s)',
            (uuid.uuid4(), thread, kind, Json(detail)),
        )


def message(thread, role, content):
    with connect() as c:
        c.execute(
            'INSERT INTO messages(id,thread_id,role,content) VALUES(%s,%s,%s,%s)',
            (uuid.uuid4(), thread, role, content),
        )


def history(thread, limit=12):
    with connect() as c:
        rows = c.execute(
            'SELECT role,content FROM messages WHERE thread_id=%s '
            'ORDER BY created_at DESC LIMIT %s',
            (thread, limit),
        ).fetchall()
        return list(reversed(rows))


def policies():
    with connect() as c:
        return c.execute(
            'SELECT id,title,body,source_type,source_url,updated_at '
            'FROM knowledge_documents ORDER BY updated_at DESC NULLS LAST, id'
        ).fetchall()


def get_policy(doc_id):
    with connect() as c:
        return c.execute(
            'SELECT id,title,body,source_type,source_url,updated_at '
            'FROM knowledge_documents WHERE id=%s',
            (doc_id,),
        ).fetchone()


def upsert_policy(doc_id, title, body, source_type='manual', source_url=None):
    with connect() as c:
        c.execute(
            'INSERT INTO knowledge_documents(id,title,body,source_type,source_url,updated_at) '
            'VALUES(%s,%s,%s,%s,%s,now()) '
            'ON CONFLICT (id) DO UPDATE SET '
            'title=EXCLUDED.title, body=EXCLUDED.body, '
            'source_type=EXCLUDED.source_type, source_url=EXCLUDED.source_url, updated_at=now()',
            (doc_id, title, body, source_type, source_url),
        )
    return get_policy(doc_id)


def delete_policy(doc_id):
    with connect() as c:
        cur = c.execute('DELETE FROM knowledge_documents WHERE id=%s', (doc_id,))
        return cur.rowcount > 0


def get_order(order_id):
    with connect() as c:
        row = c.execute('SELECT * FROM orders WHERE UPPER(id)=UPPER(%s)', (order_id,)).fetchone()
        if row:
            row['amount'] = float(row['amount']) if row.get('amount') is not None else 0.0
            row['email'] = row.get('customer_email') or ''
            row['currency'] = row.get('currency') or 'USD'
        return row


def upsert_order_snapshot(order):
    """Cache/sync an external order record into Postgres for audit & admin visibility."""
    with connect() as c:
        c.execute(
            'INSERT INTO orders(id,customer,customer_email,status,amount,currency,delivered,refunded,external_source,updated_at) '
            'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,now()) '
            'ON CONFLICT (id) DO UPDATE SET '
            'customer=EXCLUDED.customer, customer_email=EXCLUDED.customer_email, '
            'status=EXCLUDED.status, amount=EXCLUDED.amount, currency=EXCLUDED.currency, '
            'delivered=EXCLUDED.delivered, refunded=EXCLUDED.refunded, '
            'external_source=EXCLUDED.external_source, updated_at=now()',
            (
                str(order['id']),
                order.get('customer') or '',
                (order.get('email') or '').strip().lower(),
                order.get('status') or 'Unknown',
                float(order.get('amount') or 0.0),
                order.get('currency') or 'USD',
                bool(order.get('delivered', False)),
                bool(order.get('refunded', False)),
                order.get('source') or 'external',
            ),
        )


def list_orders(limit=200):
    with connect() as c:
        rows = c.execute(
            'SELECT id,customer,customer_email,status,amount,currency,delivered,refunded,external_source,updated_at '
            'FROM orders ORDER BY updated_at DESC NULLS LAST, id LIMIT %s',
            (limit,),
        ).fetchall()
    return [
        {
            **r,
            'amount': float(r['amount']) if r.get('amount') is not None else 0.0,
            'updated_at': r['updated_at'].isoformat() if r.get('updated_at') else None,
        }
        for r in rows
    ]


def refund(order_id):
    with connect() as c:
        cur = c.execute(
            "UPDATE orders SET refunded=TRUE,status='Refund approved',updated_at=now() "
            'WHERE UPPER(id)=UPPER(%s) AND refunded=FALSE',
            (order_id,),
        )
        return cur.rowcount > 0


def save_fact(thread_id, key, value):
    with connect() as c:
        c.execute(
            'INSERT INTO memory_facts(thread_id,key,value) VALUES(%s,%s,%s) '
            'ON CONFLICT (thread_id,key) DO UPDATE SET value=EXCLUDED.value',
            (thread_id, key, value),
        )


def facts(thread_id):
    with connect() as c:
        return {
            r['key']: r['value']
            for r in c.execute(
                'SELECT key,value FROM memory_facts WHERE thread_id=%s', (thread_id,)
            )
        }


def save_customer_session(thread_id, email, verified_order_id=None):
    with connect() as c:
        c.execute(
            'INSERT INTO customer_sessions(thread_id,email,verified_order_id,verified_at) '
            'VALUES(%s,%s,%s,now()) '
            'ON CONFLICT (thread_id) DO UPDATE SET '
            'email=EXCLUDED.email, verified_order_id=COALESCE(EXCLUDED.verified_order_id, customer_sessions.verified_order_id), '
            'verified_at=now()',
            (thread_id, email.strip().lower(), verified_order_id),
        )


def get_customer_session(thread_id):
    with connect() as c:
        return c.execute(
            'SELECT thread_id,email,verified_order_id,verified_at FROM customer_sessions WHERE thread_id=%s',
            (thread_id,),
        ).fetchone()


def get_setting(key, default=None):
    with connect() as c:
        row = c.execute('SELECT value FROM app_settings WHERE key=%s', (key,)).fetchone()
        return row['value'] if row else default


def set_setting(key, value):
    with connect() as c:
        c.execute(
            'INSERT INTO app_settings(key,value,updated_at) VALUES(%s,%s,now()) '
            'ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()',
            (key, Json(value)),
        )


def list_refund_requests(status=None, limit=100):
    with connect() as c:
        if status:
            rows = c.execute(
                'SELECT id,thread_id,order_id,customer_email,decision,amount,currency,external_status,created_at,decided_at '
                'FROM refund_requests WHERE decision=%s ORDER BY created_at DESC LIMIT %s',
                (status, limit),
            ).fetchall()
        else:
            rows = c.execute(
                'SELECT id,thread_id,order_id,customer_email,decision,amount,currency,external_status,created_at,decided_at '
                'FROM refund_requests ORDER BY created_at DESC LIMIT %s',
                (limit,),
            ).fetchall()
    return [
        {
            'id': str(r['id']),
            'thread_id': r['thread_id'],
            'order_id': r['order_id'],
            'customer_email': r.get('customer_email'),
            'decision': r['decision'],
            'amount': float(r['amount']) if r.get('amount') is not None else None,
            'currency': r.get('currency') or 'USD',
            'external_status': r.get('external_status'),
            'created_at': r['created_at'].isoformat(),
            'decided_at': r['decided_at'].isoformat() if r.get('decided_at') else None,
        }
        for r in rows
    ]


def record_refund_request(thread_id, order_id, amount, customer_email=None, currency='USD'):
    with connect() as c:
        existing = c.execute(
            "SELECT id FROM refund_requests WHERE thread_id=%s AND UPPER(order_id)=UPPER(%s) "
            "AND decision='pending'",
            (thread_id, order_id),
        ).fetchone()
        if existing:
            return str(existing['id'])
        rid = uuid.uuid4()
        c.execute(
            'INSERT INTO refund_requests(id,thread_id,order_id,customer_email,decision,amount,currency) '
            "VALUES(%s,%s,%s,%s,'pending',%s,%s)",
            (rid, thread_id, order_id, (customer_email or '').strip().lower() or None, amount, currency or 'USD'),
        )
        return str(rid)


def get_refund_request(request_id):
    with connect() as c:
        return c.execute('SELECT * FROM refund_requests WHERE id=%s', (request_id,)).fetchone()


def decide_refund_request(request_id, approved, order_snapshot=None, external_status=None):
    # Lock the request row (and local order row if present) in one transaction.
    with connect() as c:
        req = c.execute(
            'SELECT * FROM refund_requests WHERE id=%s FOR UPDATE', (request_id,)
        ).fetchone()
        if not req:
            raise ValueError('Unknown refund request')
        if req['decision'] != 'pending':
            return req['decision']
        order = order_snapshot
        if order is None:
            order = c.execute(
                'SELECT * FROM orders WHERE UPPER(id)=UPPER(%s) FOR UPDATE', (req['order_id'],)
            ).fetchone()
        if not order:
            raise ValueError('Order not found')
        if approved and order.get('refunded'):
            outcome = 'already_refunded'
        elif approved and order.get('delivered'):
            outcome = 'needs_return_review'
        elif approved:
            c.execute(
                "UPDATE orders SET refunded=TRUE,status='Refund approved',updated_at=now() "
                'WHERE UPPER(id)=UPPER(%s)',
                (req['order_id'],),
            )
            outcome = 'approved'
        else:
            outcome = 'rejected'
        c.execute(
            'UPDATE refund_requests SET decision=%s,external_status=%s,decided_at=now() WHERE id=%s',
            (outcome, external_status, request_id),
        )
        return outcome