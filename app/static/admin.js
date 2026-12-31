const STORAGE_KEY = 'emas_admin_key';
let adminKey = sessionStorage.getItem(STORAGE_KEY) || '';

const loginPanel = document.querySelector('#loginPanel');
const dashboard = document.querySelector('#dashboard');
const logoutBtn = document.querySelector('#logoutBtn');
const storeProvider = document.querySelector('#storeProvider');

function setMsg(id, text, cls = '') {
  const el = document.querySelector(id);
  el.textContent = text;
  el.className = 'status-msg ' + cls;
}

async function api(url, opts = {}) {
  const headers = { ...(opts.headers || {}), 'X-Admin-Key': adminKey };
  if (opts.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
  const r = await fetch(url, { ...opts, headers });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${r.status}`);
  return data;
}

function toggleProviderFields() {
  const p = storeProvider.value;
  document.querySelector('#shopifyFields').classList.toggle('hidden', p !== 'shopify');
  document.querySelector('#wooFields').classList.toggle('hidden', p !== 'woocommerce');
  document.querySelector('#customFields').classList.toggle('hidden', p !== 'custom');
}

storeProvider.addEventListener('change', toggleProviderFields);

async function loadOverview() {
  const data = await api('/api/admin/overview');
  document.querySelector('#kpiProvider').textContent = data.store.provider;
  document.querySelector('#kpiPolicies').textContent = data.policies_count;
  document.querySelector('#kpiRefunds').textContent = data.pending_refunds_count;
  document.querySelector('#kpiOrders').textContent = data.cached_orders_count;

  storeProvider.value = data.store.provider;
  document.querySelector('#shopifyDomain').value = data.store.shopify_store_domain || '';
  document.querySelector('#wooUrl').value = data.store.woocommerce_url || '';
  document.querySelector('#customUrl').value = data.store.custom_store_base_url || '';
  document.querySelector('#customOrderPath').value = data.store.custom_store_order_path || '/orders/{order_id}';
  document.querySelector('#customOrdersPath').value = data.store.custom_store_orders_path || '/orders';
  document.querySelector('#customRefundPath').value = data.store.custom_store_refund_path || '/orders/{order_id}/refund';
  toggleProviderFields();

  const badge = document.querySelector('#storeStatusBadge');
  badge.textContent = data.store.provider.toUpperCase();
  badge.className = 'badge ok';
}

async function loadRefunds() {
  const list = document.querySelector('#refundList');
  const data = await api('/api/admin/refunds');
  list.replaceChildren();
  if (!data.refunds.length) {
    list.textContent = 'No refund requests yet.';
    return;
  }
  data.refunds.forEach((r) => {
    const card = document.createElement('div');
    card.className = 'item-card';
    const info = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = `${r.order_id} · ${r.amount ?? '-'} ${r.currency || 'USD'}`;
    const meta = document.createElement('div');
    meta.className = 'item-meta';
    meta.textContent = `${r.customer_email || 'no email'} · status: ${r.decision}${r.external_status ? ' · ' + r.external_status : ''}`;
    info.append(title, meta);
    card.append(info);

    if (r.decision === 'pending') {
      const actions = document.createElement('div');
      actions.className = 'row';
      const yes = document.createElement('button');
      yes.className = 'success small';
      yes.textContent = 'Approve';
      yes.onclick = () => decideRefund(r.thread_id, true);
      const no = document.createElement('button');
      no.className = 'danger small';
      no.textContent = 'Reject';
      no.onclick = () => decideRefund(r.thread_id, false);
      actions.append(yes, no);
      card.append(actions);
    }
    list.append(card);
  });
}

async function decideRefund(threadId, approved) {
  try {
    await api('/api/admin/approve', {
      method: 'POST',
      body: JSON.stringify({ thread_id: threadId, approved }),
    });
    await Promise.all([loadOverview(), loadRefunds(), loadOrders()]);
  } catch (err) {
    alert('Approval error: ' + err.message);
  }
}

async function loadPolicies() {
  const list = document.querySelector('#policyList');
  const data = await api('/api/admin/policies');
  list.replaceChildren();
  if (!data.documents.length) {
    list.textContent = 'No policies indexed yet. Add a URL or paste text on the left.';
    return;
  }
  data.documents.forEach((doc) => {
    const card = document.createElement('div');
    card.className = 'item-card';
    const info = document.createElement('div');
    info.style.minWidth = '0';
    const title = document.createElement('strong');
    title.textContent = doc.title;
    const meta = document.createElement('div');
    meta.className = 'item-meta';
    meta.textContent = `id: ${doc.id} · source: ${doc.source_type}${doc.source_url ? ' · ' + doc.source_url : ''}`;
    const preview = document.createElement('p');
    preview.textContent = (doc.body || '').slice(0, 180) + ((doc.body || '').length > 180 ? '…' : '');
    info.append(title, meta, preview);

    const del = document.createElement('button');
    del.className = 'danger small';
    del.textContent = 'Delete';
    del.onclick = async () => {
      if (!confirm(`Delete policy "${doc.title}"?`)) return;
      try {
        await api('/api/admin/policies/' + encodeURIComponent(doc.id), { method: 'DELETE' });
        await Promise.all([loadOverview(), loadPolicies()]);
      } catch (err) {
        alert(err.message);
      }
    };
    card.append(info, del);
    list.append(card);
  });
}

async function loadOrders() {
  const body = document.querySelector('#ordersBody');
  body.replaceChildren();
  try {
    const data = await api('/api/admin/orders?limit=50');
    if (!data.orders.length) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 7;
      td.style.color = '#64748b';
      td.textContent = `No orders found in ${data.provider}.`;
      tr.append(td);
      body.append(tr);
      return;
    }
    data.orders.forEach((o) => {
      const tr = document.createElement('tr');
      [
        o.id,
        o.customer,
        o.email || '-',
        o.status,
        `${Number(o.amount).toFixed(2)} ${o.currency || 'USD'}`,
        o.source,
        o.refunded ? 'Yes' : 'No',
      ].forEach((val) => {
        const td = document.createElement('td');
        td.textContent = val;
        tr.append(td);
      });
      body.append(tr);
    });
  } catch (err) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 7;
    td.style.color = '#b91c1c';
    td.textContent = err.message;
    tr.append(td);
    body.append(tr);
  }
}

async function unlock() {
  await loadOverview();
  loginPanel.classList.add('hidden');
  dashboard.classList.remove('hidden');
  logoutBtn.classList.remove('hidden');
  await Promise.all([loadRefunds(), loadPolicies(), loadOrders()]);
}

document.querySelector('#loginForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  adminKey = document.querySelector('#adminKeyInput').value.trim();
  setMsg('#loginMsg', 'Checking key...');
  try {
    await unlock();
    sessionStorage.setItem(STORAGE_KEY, adminKey);
    setMsg('#loginMsg', '');
  } catch (err) {
    sessionStorage.removeItem(STORAGE_KEY);
    setMsg('#loginMsg', err.message, 'err');
  }
});

logoutBtn.onclick = () => {
  adminKey = '';
  sessionStorage.removeItem(STORAGE_KEY);
  dashboard.classList.add('hidden');
  logoutBtn.classList.add('hidden');
  loginPanel.classList.remove('hidden');
};

document.querySelector('#storeForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  setMsg('#storeMsg', 'Saving...');
  try {
    const payload = {
      store_provider: storeProvider.value,
      shopify_store_domain: document.querySelector('#shopifyDomain').value,
      shopify_access_token: document.querySelector('#shopifyToken').value,
      woocommerce_url: document.querySelector('#wooUrl').value,
      woocommerce_consumer_key: document.querySelector('#wooKey').value,
      woocommerce_consumer_secret: document.querySelector('#wooSecret').value,
      custom_store_base_url: document.querySelector('#customUrl').value,
      custom_store_api_key: document.querySelector('#customKey').value,
      custom_store_order_path: document.querySelector('#customOrderPath').value,
      custom_store_orders_path: document.querySelector('#customOrdersPath').value,
      custom_store_refund_path: document.querySelector('#customRefundPath').value,
    };
    await api('/api/admin/store/config', { method: 'POST', body: JSON.stringify(payload) });
    setMsg('#storeMsg', 'Store configuration saved.', 'ok');
    await Promise.all([loadOverview(), loadOrders()]);
  } catch (err) {
    setMsg('#storeMsg', err.message, 'err');
  }
});

document.querySelector('#testStoreBtn').onclick = async () => {
  setMsg('#storeMsg', 'Testing connection...');
  try {
    const res = await api('/api/admin/store/test', { method: 'POST' });
    if (res.ok) setMsg('#storeMsg', `Connected to ${res.provider} (${res.sample_count} sample orders found).`, 'ok');
    else setMsg('#storeMsg', `Connection failed: ${res.error}`, 'err');
  } catch (err) {
    setMsg('#storeMsg', err.message, 'err');
  }
};

document.querySelector('#syncStoreBtn').onclick = async () => {
  setMsg('#storeMsg', 'Syncing orders to PostgreSQL...');
  try {
    const res = await api('/api/admin/store/sync', { method: 'POST' });
    setMsg('#storeMsg', `Synced ${res.synced} orders from ${res.provider}.`, 'ok');
    await Promise.all([loadOverview(), loadOrders()]);
  } catch (err) {
    setMsg('#storeMsg', err.message, 'err');
  }
};

document.querySelector('#scrapeForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  setMsg('#scrapeMsg', 'Scraping webpage and indexing into Pinecone...');
  try {
    const url = document.querySelector('#scrapeUrl').value.trim();
    const title = document.querySelector('#scrapeTitle').value.trim();
    const res = await api('/api/admin/policies/scrape', {
      method: 'POST',
      body: JSON.stringify({ url, title: title || null }),
    });
    setMsg('#scrapeMsg', `Indexed "${res.document.title}" (${res.vector_sync.chunks} chunks, ${res.document.chars} chars).`, 'ok');
    document.querySelector('#scrapeUrl').value = '';
    document.querySelector('#scrapeTitle').value = '';
    await Promise.all([loadOverview(), loadPolicies()]);
  } catch (err) {
    setMsg('#scrapeMsg', err.message, 'err');
  }
});

document.querySelector('#policyForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  setMsg('#policyMsg', 'Saving and indexing into Pinecone...');
  try {
    const title = document.querySelector('#policyTitle').value.trim();
    const body = document.querySelector('#policyBody').value.trim();
    const res = await api('/api/admin/policies', {
      method: 'POST',
      body: JSON.stringify({ title, body }),
    });
    setMsg('#policyMsg', `Indexed "${res.document.title}" (${res.vector_sync.chunks} chunks).`, 'ok');
    document.querySelector('#policyTitle').value = '';
    document.querySelector('#policyBody').value = '';
    await Promise.all([loadOverview(), loadPolicies()]);
  } catch (err) {
    setMsg('#policyMsg', err.message, 'err');
  }
});

document.querySelector('#orderForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  setMsg('#orderMsg', 'Saving order...');
  try {
    const status = document.querySelector('#ordStatus').value;
    await api('/api/admin/orders', {
      method: 'POST',
      body: JSON.stringify({
        id: document.querySelector('#ordId').value.trim(),
        customer: document.querySelector('#ordCustomer').value.trim(),
        email: document.querySelector('#ordEmail').value.trim(),
        amount: parseFloat(document.querySelector('#ordAmount').value),
        status,
        delivered: status === 'Delivered',
        refunded: false,
      }),
    });
    setMsg('#orderMsg', 'Order saved to PostgreSQL.', 'ok');
    e.target.reset();
    await Promise.all([loadOverview(), loadOrders()]);
  } catch (err) {
    setMsg('#orderMsg', err.message, 'err');
  }
});

document.querySelector('#refreshRefundsBtn').onclick = loadRefunds;
document.querySelector('#refreshPoliciesBtn').onclick = loadPolicies;
document.querySelector('#refreshOrdersBtn').onclick = loadOrders;

if (adminKey) {
  unlock().catch(() => {
    sessionStorage.removeItem(STORAGE_KEY);
    adminKey = '';
  });
}
