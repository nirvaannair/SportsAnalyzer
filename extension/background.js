// SportsAnalyzer Stake Helper: background service worker.
// The only part of the extension that talks to the local app (http://127.0.0.1:8000). It never sees your Stake token.
// It is also the gate between the app and your Stake tab (code review S4): the tab is only ever given read-only
// Stake queries, and, for an order, only the bet request named in allowed_operations.json.

const APP = 'http://127.0.0.1:8000/api';
const API = APP + '/stake';
const HEADERS = { 'Content-Type': 'application/json', 'X-Requested-By': 'sportsanalyzer' };

// Files in this extension's own folder, which web pages can't read: this install's helper secret (written by the
// app, backend/api/guard.py) and the allowed bet requests.
const own = {};
async function ownFile(name) {
  if (!own[name]) {
    const response = await fetch(chrome.runtime.getURL(name));
    if (!response.ok) throw new Error(`${name} is missing`);
    own[name] = await response.json();
  }
  return own[name];
}

async function headers() {
  try {
    return { ...HEADERS, 'X-Helper-Secret': (await ownFile('helper_secret.json')).secret };
  } catch (_) {
    return HEADERS; // the app hasn't written it yet: only the self-update answer comes back until it has
  }
}

async function call(path, method = 'GET', body, base = API) {
  const response = await fetch(base + path, {
    signal: AbortSignal.timeout(20000), // the app restarting must not leave a request hanging forever
    method,
    headers: await headers(),
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 403) delete own['helper_secret.json']; // read it again: the app may have made a new one
  if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
  return response.json();
}

// GraphQL operations in a request: a definition starts the text or follows the end of the previous one.
const WRITES = /(^|\})\s*(mutation|subscription)\b/;
const OPERATIONS = /(^|\})\s*(query|mutation|subscription)\b/g;
const text = (request) => String((request && request.query) || '').replace(/#[^\n]*/g, '');

function readOnly(request) {
  const query = text(request);
  return /^\s*(query\b|\{)/.test(query) && !WRITES.test(query);
}

async function allowedBet(request) {
  const names = (await ownFile('allowed_operations.json')).bet_mutations || [];
  const name = request && request.operationName;
  const query = text(request);
  return names.includes(name) && new RegExp(`^\\s*mutation\\s+${name}\\b`).test(query)
    && (query.match(OPERATIONS) || []).length === 1;
}

function readOnlyFlags(flags) {
  const out = { ...flags };
  if (out.bet_list_request && !readOnly(out.bet_list_request)) out.bet_list_request = null;
  out.price_requests = (out.price_requests || []).filter(readOnly);
  out.result_requests = (out.result_requests || []).filter((item) => readOnly(item.request));
  return out;
}

async function nextOrder() {
  const result = await call('/helper/next', 'POST', {});
  const order = result.order;
  if (order && order.kind !== 'cashout' && !(await allowedBet(order.request))) {  // a cash-out sends no request: the tab presses Stake's own button
    // Never sent to Stake: the app records it as refused (failed), not as "no answer".
    await call(`/helper/orders/${order.id}/result`, 'POST', {
      response: { errors: [{ message: 'Refused by the helper: not an allowed Stake bet request' }] } });
    return { order: null, reason: 'refused by the helper' };
  }
  return result;
}

async function remember(update) {
  const { status = {} } = await chrome.storage.local.get('status');
  await chrome.storage.local.set({ status: { ...status, ...update, at: new Date().toISOString() } });
}

chrome.runtime.onMessage.addListener((message, _sender, reply) => {
  (async () => {
    try {
      switch (message.type) {
        case 'heartbeat': {
          const flags = readOnlyFlags(await call('/helper/heartbeat', 'POST', message.payload));
          await remember({ appConnected: true, flags, balances: message.payload.balances, error: message.payload.error });
          return reply({ ok: true, flags });
        }
        case 'prices':
          return reply({ ok: true, result: await call('/helper/prices', 'POST', message.payload) });
        case 'results':
          return reply({ ok: true, result: await call('/helper/results', 'POST', message.payload) });
        case 'bets':
          return reply({ ok: true, result: await call('/helper/bets', 'POST', message.payload) });
        case 'captured':
          return reply({ ok: true, result: await call('/helper/captured', 'POST', message.payload) });
        case 'next':
          return reply({ ok: true, result: await nextOrder() });
        case 'result': {
          const result = await call(`/helper/orders/${message.orderId}/result`, 'POST', message.payload);
          await remember({ lastOrder: { id: message.orderId, status: result.status, detail: result.status_detail } });
          return reply({ ok: true, result });
        }
        case 'log': // a problem worth keeping in the app's log (Logs page / salog)
          return reply({ ok: true, result: await call('/logs/helper', 'POST', message.payload, APP) });
        case 'reload': // self-update (content.js): Chrome re-reads the extension folder; the Stake tab reloads after
          reply({ ok: true });
          setTimeout(() => chrome.runtime.reload());
          return undefined;
        default:
          return reply({ ok: false, error: 'unknown message' });
      }
    } catch (error) {
      await remember({ appConnected: false, error: String(error) });
      reply({ ok: false, error: String(error) });
    }
  })();
  return true; // async reply
});
