// SportsAnalyzer Stake Helper: runs in your Stake tab (isolated from the page's scripts).
// Every 5 seconds: tells the local app it's alive (with your balance), forwards anything
// learned, and, ONLY if execution is switched on in the dashboard, asks for the next bet
// you approved and places it from this tab, using this tab's own logged-in session.

const VERSION = '0.1.12';
const MARK = '__sportsanalyzer__';
// Timings come from the app's settings with every heartbeat ([stake] helper_*_seconds, code review section 9);
// these are only used until the first heartbeat answers.
const timing = { pollMs: 5000, requestTimeoutMs: 30000, watchdogMs: 180000 };
const BALANCES = `query UserBalances { user { id balances { available { amount currency } vault { amount currency } } } }`;

let learnMode = false;
let busy = false;
let busySince = 0;
let tickToken = 0; // each tick's own number: an abandoned tick finishing late never frees a newer tick's turn
let ownerId = null; // your Stake user id, from the balance read: only bet lists under this user are yours
let captured = { operations: [], responses: [] };
let hookStats = null; // what the in-page listener has noticed (counts only)
let lastBetList = 0; // when your Stake bets were last refreshed

const send = (message) => Promise.race([
  new Promise((resolve) => chrome.runtime.sendMessage(message, resolve)),
  new Promise((resolve) => setTimeout(() => resolve({ ok: false, error: 'timeout' }), timing.requestTimeoutMs)),
]);

// Problems go to the app's log (Logs page / salog), once per kind until the message changes.
const reported = {};
function report(kind, error, context) {
  const message = `${kind}: ${String(error)}`;
  if (reported[kind] === message) return;
  reported[kind] = message;
  send({ type: 'log', payload: { level: 'warning', message, context: context || null } });
}

// Self-update: every heartbeat answer says which helper version is on disk (extension/manifest.json). An older
// helper asks the background to reload the extension (Chrome re-reads the unpacked folder), then reloads this tab so
// the new version runs here: no click in chrome://extensions. One try per version per update_retry_minutes, so a
// helper Chrome loads from some other folder (where the version can't change) keeps working instead of looping.
function newer(a, b) {
  const x = String(a).split('.').map(Number);
  const y = String(b).split('.').map(Number);
  for (let i = 0; i < Math.max(x.length, y.length); i += 1) {
    const d = (x[i] || 0) - (y[i] || 0);
    if (d) return d > 0;
  }
  return false;
}

async function selfUpdate(flags) {
  const latest = flags.latest_version;
  if (!latest || !newer(latest, VERSION)) return false;
  const { selfUpdate: tried = {} } = await chrome.storage.local.get('selfUpdate');
  if (tried.to === latest && Date.now() - tried.at < flags.update_retry_minutes * 60000) return false;
  await chrome.storage.local.set({ selfUpdate: { from: VERSION, to: latest, at: Date.now() } });
  await send({ type: 'reload' });
  setTimeout(() => location.reload(), flags.update_reload_seconds * 1000);
  return true;
}

function cookie(name) {
  const match = document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)'));
  return match ? decodeURIComponent(match[1]) : null;
}

// Your Stake tab's own session; the app never holds a Stake token (code review S2).
async function accessToken() {
  const fromCookie = cookie('session');
  return { token: fromCookie, source: fromCookie ? 'stake-tab' : 'none' };
}

async function graphql(body) {
  const { token } = await accessToken();
  const response = await fetch(`${location.origin}/_api/graphql`, {
    signal: AbortSignal.timeout(timing.requestTimeoutMs),
    method: 'POST',
    credentials: 'include',
    headers: { 'content-type': 'application/json', ...(token ? { 'x-access-token': token } : {}) },
    body: JSON.stringify(body),
  });
  const text = await response.text();
  try {
    return JSON.parse(text);
  } catch (_) {
    return { errors: [{ message: `Stake returned HTTP ${response.status} (not JSON)` }] };
  }
}

async function balances() {
  const data = await graphql({ operationName: 'UserBalances', query: BALANCES, variables: {} });
  if (data.errors) throw new Error(data.errors.map((e) => e.message).join('; '));
  const out = { available: {}, vault: {} };
  const user = data.data && data.data.user;
  if (!user) throw new Error('not logged in to Stake in this tab');
  if (user.id) ownerId = String(user.id);
  for (const entry of user.balances || []) {
    for (const kind of ['available', 'vault']) {
      const item = entry[kind];
      if (item && item.currency) out[kind][item.currency.toLowerCase()] = Number(item.amount || 0);
    }
  }
  return out;
}

window.addEventListener('message', (event) => {
  if (event.source === window && event.data && event.data[MARK] === 'stats') hookStats = event.data.stats;
});

window.addEventListener('message', (event) => {
  if (event.source !== window || !event.data || event.data[MARK] !== 'captured' || !learnMode) return;
  if (event.data.operation && event.data.operation.query) captured.operations.push(event.data.operation);
  if (event.data.response && event.data.response.data) captured.responses.push(event.data.response);
});

function setLearn(on) {
  learnMode = on;
  window.postMessage({ [MARK]: 'learn', on }, location.origin);
}

// ---------------------------------------------------------------- exact cash-out
// For a cash-out you clicked on the dashboard, open that bet's page in this tab and press
// Stake's own Cashout button, so Stake's exact live amount is used. Stop if anything is unclear.

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let cashoutWaiter = null;
window.addEventListener('message', (event) => {
  if (event.source === window && event.data && event.data[MARK] === 'cashout_result' && cashoutWaiter) {
    cashoutWaiter(event.data.data);
  }
});

function visible(el) {
  const r = el.getBoundingClientRect();
  return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden';
}

function findButton(pattern, root = document) {
  return [...root.querySelectorAll('button')].find((b) => visible(b) && pattern.test((b.textContent || '').trim()));
}

async function waitFor(fn, ms) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const found = fn();
    if (found) return found;
    await sleep(250);
  }
  return null;
}

function openBetPage(iid) {
  const url = new URL(location.href);
  url.searchParams.set('iid', iid);
  url.searchParams.set('modal', 'bet');
  const a = document.createElement('a');
  a.href = url.pathname + url.search; // a normal link click lets Stake's own router open its bet page
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  a.remove();
}

async function runCashout(order) {
  const dialogRoot = () => document.querySelector('[role="dialog"]') || document;
  openBetPage(order.iid);
  // Stake's button reads "Cashout ₹0.83". "Cashout is not available" has no amount.
  const button = await waitFor(() => findButton(/^cash\s*out\b.*\d/i, dialogRoot()), 10000);
  if (!button) {
    const unavailable = findButton(/cash\s*out.*not available/i, dialogRoot());
    return { error: unavailable ? 'Stake says cash-out is not available right now' : "Couldn't find Stake's Cashout button on the bet page" };
  }
  if (button.disabled) return { error: "Stake's Cashout button is disabled right now" };
  const shown = (button.textContent || '').trim();
  const result = new Promise((resolve) => {
    cashoutWaiter = resolve;
    setTimeout(() => resolve(null), 20000);
  });
  button.click();
  // Some Stake flows ask to confirm; press Stake's own confirm button if it appears.
  const confirm = await waitFor(() => findButton(/^confirm/i, dialogRoot()), 3000);
  if (confirm && !confirm.disabled) confirm.click();
  const data = await result;
  cashoutWaiter = null;
  if (!data) return { error: `Pressed "${shown}" but Stake didn't confirm within 20 seconds. Check My Bets.` };
  return { response: data };
}

// Stake's answer to an order is kept in chrome.storage until the app has it, and sent again on every tick until then:
// a bet Stake took must never be lost because the app was restarting or the request back to it failed (R1).
async function keepResult(orderId, payload) {
  const { pendingResults = {} } = await chrome.storage.local.get('pendingResults');
  pendingResults[orderId] = payload;
  await chrome.storage.local.set({ pendingResults });
}

async function deliverResults() {
  const { pendingResults = {} } = await chrome.storage.local.get('pendingResults');
  for (const [orderId, payload] of Object.entries(pendingResults)) {
    const reply = await send({ type: 'result', orderId, payload });
    // Delivered, or refused for good (4xx: the app knows this order's fate another way): stop sending it.
    if ((reply && reply.ok) || /HTTP 4\d\d/.test(String(reply && reply.error))) {
      delete pendingResults[orderId];
      if (reply && !reply.ok) report('order result refused', reply.error, { order_id: orderId });
    }
  }
  await chrome.storage.local.set({ pendingResults });
  return Object.keys(pendingResults).length;
}

async function placeNext() {
  const reply = await send({ type: 'next' });
  const order = reply && reply.ok && reply.result.order;
  if (!order) return;
  let payload;
  if (order.kind === 'cashout') {
    payload = await runCashout(order);
  } else {
    try {
      payload = { response: await graphql(order.request) };
    } catch (error) {
      payload = { error: String(error) }; // the app treats this as "unknown": Stake may still have taken it
      report('placing order', error, { order_id: order.id });
    }
  }
  await keepResult(order.id, payload);
  await deliverResults();
}

async function tick() {
  if (busy && Date.now() - busySince < timing.watchdogMs) return;
  const token = ++tickToken;
  busy = true;
  busySince = Date.now();
  try {
    let bal = null;
    let error = null;
    try {
      bal = await balances();
    } catch (e) {
      error = String(e);
    }
    const { source } = await accessToken();
    const beat = await send({
      type: 'heartbeat',
      payload: { version: VERSION, host: location.host, balances: bal, token_source: source, error, hook: hookStats,
                 user_id: ownerId },
    });
    if (!beat || !beat.ok) return;
    applyTiming(beat.flags);
    // A newer helper on disk: reload into it now, before any bet starts, so a reload never cuts a bet short (R8).
    if (await selfUpdate(beat.flags)) return;
    setLearn(Boolean(beat.flags.learn_mode));

    if (captured.operations.length || captured.responses.length) {
      const batch = captured;
      captured = { operations: [], responses: [] };
      await send({ type: 'captured', payload: batch });
    }
    // Refresh your Stake "My Bets" list (stakes, potential payouts, cash-out values) once a minute.
    const listRequest = beat.flags.bet_list_request;
    if (listRequest && Date.now() - lastBetList > (beat.flags.bet_list_every_seconds || 60) * 1000) {
      lastBetList = Date.now();
      try {
        const data = await graphql(listRequest);
        if (data && data.data) await send({ type: 'bets', payload: { data: data.data } });
      } catch (error) {
        report('bet list refresh', error); // try again next minute
      }
    }
    // Fresh prices for our leagues (read-only): the app sends Stake's own tournament request per
    // league every few minutes; the answers go back to the app. Never places anything.
    for (const request of beat.flags.price_requests || []) {
      try {
        const data = await graphql(request);
        if (data && data.data) await send({ type: 'prices', payload: { data: data.data } });
      } catch (error) {
        report('price refresh', error); // next refresh will try again
      }
    }
    // Final scores (read-only): for our matches that should be over, the app sends Stake's own
    // fixture-page request; the answer (score and status) goes back so bets settle quickly.
    for (const item of beat.flags.result_requests || []) {
      try {
        const data = await graphql(item.request);
        if (data && data.data) await send({ type: 'results', payload: { fixture_id: item.fixture_id, data: data.data } });
      } catch (error) {
        report('result check', error); // asked again on the next batch
      }
    }
    // Bets you approved, and cash-outs you clicked (cash-outs don't need Execution to be on). Answers the app hasn't
    // received yet go first; no new order is taken while one is still undelivered.
    if (await deliverResults()) return;
    // Orders only from a tab that is logged in and read your wallet just now: a logged-out tab, or another Stake
    // site's tab, must not take an approved order and fail it (code review R13).
    if (bal === null) return;
    await placeNext();
  } finally {
    if (token === tickToken) busy = false; // only the newest tick frees the helper (R13)
  }
}

function applyTiming(flags) {
  const ms = (seconds) => (typeof seconds === 'number' && seconds > 0 ? seconds * 1000 : null);
  timing.pollMs = ms(flags.poll_seconds) ?? timing.pollMs;
  timing.requestTimeoutMs = ms(flags.request_timeout_seconds) ?? timing.requestTimeoutMs;
  timing.watchdogMs = ms(flags.watchdog_seconds) ?? timing.watchdogMs;
}

// The next tick is scheduled with the newest poll interval (a fixed setInterval ignored the app's setting). A tick
// isn't waited for, as with setInterval: one that hangs is abandoned by the watchdog in the next tick.
function loop() {
  tick().catch(() => {});
  setTimeout(loop, timing.pollMs);
}
setTimeout(loop, 1500);
