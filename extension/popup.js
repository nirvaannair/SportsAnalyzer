// The helper's last status, written with textContent only: Stake's and the app's text is never read as HTML (S7).
chrome.storage.local.get('status', ({ status }) => {
  const out = document.getElementById('out');
  if (!status) return;
  const flags = status.flags || {};
  const inr = status.balances && status.balances.available ? status.balances.available.inr : undefined;
  const add = (tag, text, cls = '') => {
    const node = document.createElement(tag);
    node.textContent = text;
    if (cls) node.className = cls;
    out.appendChild(node);
    return node;
  };
  const row = (label, value, cls = '') => {
    const line = add('div', '', 'row');
    const name = document.createElement('span');
    name.className = 'muted';
    name.textContent = label;
    const shown = document.createElement('span');
    if (cls) shown.className = cls;
    shown.textContent = value;
    line.append(name, shown);
  };
  out.textContent = '';
  row('Local app', status.appConnected ? 'connected' : 'not reachable', status.appConnected ? 'ok' : 'bad');
  row('Stake balance', inr === undefined ? '—' : `₹${Number(inr).toFixed(2)}`);
  row('Learn mode', flags.learn_mode ? 'on' : 'off');
  row('Execution', flags.execution_enabled ? 'ON' : 'off', flags.execution_enabled ? 'ok' : '');
  if (status.lastOrder) row('Last bet', `#${status.lastOrder.id} ${status.lastOrder.status}`);
  if (status.error) add('p', String(status.error).slice(0, 160), 'bad');
  add('p', `Updated ${new Date(status.at).toLocaleTimeString()}`, 'muted');
});
