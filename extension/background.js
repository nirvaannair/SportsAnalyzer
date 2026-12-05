// SportsAnalyzer Stake Helper: background service worker.
// The only part of the extension that talks to the local app (http://127.0.0.1:8000).
// It never sees your Stake token unless the Stake tab asks for the .env fallback.

const APP = 'http://127.0.0.1:8000/api';
const API = APP + '/stake';
const HEADERS = { 'Content-Type': 'application/json', 'X-Requested-By': 'sportsanalyzer' };

async function call(path, method = 'GET', body, base = API) {
  const response = await fetch(base + path, {
    signal: AbortSignal.timeout(20000), // the app restarting must not leave a request hanging forever
    method,
    headers: HEADERS,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
  return response.json();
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
          const flags = await call('/helper/heartbeat', 'POST', message.payload);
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
          return reply({ ok: true, result: await call('/helper/next', 'POST', {}) });
        case 'result': {
          const result = await call(`/helper/orders/${message.orderId}/result`, 'POST', message.payload);
          await remember({ lastOrder: { id: message.orderId, status: result.status, detail: result.status_detail } });
          return reply({ ok: true, result });
        }
        case 'log': // a problem worth keeping in the app's log (Logs page / salog); never includes the token
          return reply({ ok: true, result: await call('/logs/helper', 'POST', message.payload, APP) });
        case 'reload': // self-update (content.js): Chrome re-reads the extension folder; the Stake tab reloads after
          reply({ ok: true });
          setTimeout(() => chrome.runtime.reload());
          return undefined;
        case 'token':
          return reply({ ok: true, result: await call('/helper/token') });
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
