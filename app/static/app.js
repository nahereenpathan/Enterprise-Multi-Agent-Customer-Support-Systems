let thread = null;
let sessionToken = null;

const chat = document.querySelector('#chat');
const events = document.querySelector('#events');
const approval = document.querySelector('#approval');
const verifyBadge = document.querySelector('#verifyBadge');
const verifyMsg = document.querySelector('#verifyMsg');
const verifyCard = document.querySelector('#verifyCard');

function bubble(text, cls) {
  const d = document.createElement('div');
  d.className = 'bubble ' + cls;
  d.textContent = text;
  chat.append(d);
  chat.scrollTop = chat.scrollHeight;
}

async function post(url, data) {
  const headers = { 'Content-Type': 'application/json' };
  if (sessionToken) headers['X-Session-Token'] = sessionToken;
  const r = await fetch(url, { method: 'POST', headers, body: JSON.stringify(data) });
  const j = await r.json();
  if (!r.ok) throw Error(typeof j.detail === 'string' ? j.detail : 'Request failed');
  return j;
}

async function refresh() {
  if (!thread) return;
  const headers = sessionToken ? { 'X-Session-Token': sessionToken } : {};
  const r = await fetch('/api/events/' + encodeURIComponent(thread), { headers });
  if (!r.ok) return;
  const rows = await r.json();
  events.replaceChildren();
  rows.forEach((x) => {
    const d = document.createElement('div');
    d.className = 'event';
    const b = document.createElement('b');
    b.textContent = x.kind;
    const s = document.createElement('small');
    s.textContent = JSON.stringify(x.detail);
    d.append(b, s);
    events.append(d);
  });
}

function render(x) {
  thread = x.thread_id;
  if (x.status === 'approval_required') {
    approval.classList.remove('hidden');
    const cur = x.approval.currency || 'USD';
    document.querySelector('#approvalText').textContent =
      `Order ${x.approval.order_id} · ${x.approval.amount} ${cur} · ${x.approval.reason}`;
    bubble('Your refund request has been escalated for human review in the Admin panel.', 'ai');
  } else {
    approval.classList.add('hidden');
    bubble(x.answer, 'ai');
  }
  refresh();
}

document.querySelector('#verifyForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const orderId = document.querySelector('#verifyOrderId').value.trim();
  const email = document.querySelector('#verifyEmail').value.trim();
  if (!orderId || !email) return;
  verifyMsg.textContent = 'Verifying...';
  verifyMsg.className = 'verify-msg';
  try {
    const data = await post('/api/verify', { order_id: orderId, email, thread_id: thread });
    thread = data.thread_id;
    sessionToken = data.session_token;
    verifyBadge.textContent = `Verified: ${data.order_id}`;
    verifyBadge.className = 'badge ok';
    verifyMsg.textContent = `Ownership verified for ${data.email} (Order ${data.order_id} · ${data.status}).`;
    verifyMsg.className = 'verify-msg ok';
    bubble(`Order ${data.order_id} verified! How can I help you with it?`, 'ai');
    refresh();
  } catch (err) {
    verifyMsg.textContent = err.message;
    verifyMsg.className = 'verify-msg err';
  }
});

document.querySelector('#form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const input = document.querySelector('#question');
  const q = input.value.trim();
  if (!q) return;
  input.value = '';
  bubble(q, 'user');
  try {
    render(await post('/api/chat', { question: q, thread_id: thread, session_token: sessionToken }));
  } catch (err) {
    bubble('Error: ' + err.message, 'ai');
  }
});

document.querySelector('#new').onclick = () => {
  thread = null;
  sessionToken = null;
  approval.classList.add('hidden');
  verifyBadge.textContent = 'Unverified';
  verifyBadge.className = 'badge muted';
  verifyMsg.textContent = 'Your order details are private and only shared after email verification.';
  verifyMsg.className = 'verify-msg';
  verifyCard.classList.remove('hidden');
  chat.replaceChildren();
  events.textContent = 'Agent events will appear here.';
  bubble('New case started. Ask a policy question or verify your order above.', 'ai');
};
