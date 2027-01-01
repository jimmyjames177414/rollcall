'use strict';

/* rollcall local UI.
 *
 * No framework, no build step, no network beyond this origin. Every node is built with
 * createElement/textContent: the data on this page is paths, branch names and command
 * lines produced by other programs, and assembling HTML strings out of that would be
 * handing untrusted input to the parser.
 */

const STATE_RANK = { SHARED: 0, UNCLAIMED: 1, UNKNOWN: 3, ACTIVE: 4, IDLE: 5 };
const REFRESH_MS = 10000;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function td(text, className) {
  return el('td', className, text);
}

/* An Observed renders as "-" when UNAVAILABLE and keeps its "~" when ESTIMATED. The
 * provenance is never dropped on the way to the screen. */
function obsText(observed) {
  if (!observed || observed.provenance === 'UNAVAILABLE' || observed.value === null) return '-';
  if (observed.provenance === 'ESTIMATED') return '~' + observed.value;
  return String(observed.value);
}

function obsCell(observed, className) {
  const cell = el('td', className);
  const text = obsText(observed);
  cell.appendChild(el('span', text === '-' ? 'na' : null, text));
  if (observed && observed.provenance === 'ESTIMATED') {
    cell.appendChild(el('span', 'prov estimated', 'estimated'));
  } else if (!observed || observed.provenance === 'UNAVAILABLE') {
    cell.appendChild(el('span', 'prov unavailable', 'not exposed'));
  }
  if (observed) {
    cell.title = observed.provenance + ' via ' + observed.source + (observed.note ? ' - ' + observed.note : '');
  }
  return cell;
}

function changedFiles(state) {
  const all = []
    .concat(state.dirty_files || [], state.staged_files || [], state.untracked_files || []);
  return Array.from(new Set(all));
}

function changesText(state) {
  if (state.error) return '-';
  const count = changedFiles(state).length;
  if (count === 0) return 'clean';
  return count === 1 ? '1 file' : count + ' files';
}

function ownershipFor(snap, path) {
  return snap.ownerships.find((o) => o.worktree_path === path) || null;
}

function sessionById(snap, id) {
  return snap.sessions.find((s) => s.session_id === id) || null;
}

function worktreeLabel(worktree) {
  const root = worktree.repo_root.replace(/[/\\]+$/, '');
  if (worktree.path.replace(/[/\\]+$/, '') === root) {
    return root.split(/[/\\]/).pop() || worktree.path;
  }
  if (worktree.path.startsWith(root + '/') || worktree.path.startsWith(root + '\\')) {
    return worktree.path.slice(root.length + 1);
  }
  return worktree.path;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

/* ------------------------------------------------------------------ sections */

function renderCounts(snap) {
  const agents = snap.processes.filter((p) => p.is_agent_root).length;
  const background = snap.sessions.filter((s) => s.pid.provenance === 'UNAVAILABLE').length;
  const parts = [agents + (agents === 1 ? ' agent live' : ' agents live')];
  if (background) parts.push(background + (background === 1 ? ' background session' : ' background sessions'));
  parts.push(snap.worktrees.length + (snap.worktrees.length === 1 ? ' worktree' : ' worktrees'));
  parts.push(snap.repositories.length + (snap.repositories.length === 1 ? ' repo' : ' repos'));
  document.getElementById('counts').textContent = parts.join(' · ');
  document.getElementById('stamp').textContent =
    snap.host + ' · ' + snap.platform + ' · read ' + snap.created_at.replace('T', ' ').slice(0, 19);
}

function renderHeadline(snap) {
  const unclaimed = snap.worktrees.filter((w) => {
    const owner = ownershipFor(snap, w.path);
    return owner && owner.state === 'UNCLAIMED' && changedFiles(w.state).length > 0;
  });
  // Nobody in it, but an agent runs in a folder above: UNKNOWN, and still part of the headline.
  const maybe = snap.worktrees.filter((w) => {
    const owner = ownershipFor(snap, w.path);
    return owner && owner.state === 'UNKNOWN' && owner.basis === 'process_cwd_ancestor' &&
      changedFiles(w.state).length > 0;
  }).length;
  const count = unclaimed.length + maybe;
  const verb = maybe ? 'sits in' : 'owns';
  const node = document.getElementById('headline');
  node.textContent =
    (count === 1
      ? '1 worktree holds uncommitted changes and no live process ' + verb + ' it.'
      : count + ' worktrees hold uncommitted changes and no live process ' + verb + ' them.') +
    (maybe
      ? ' ' + (count === 1 ? 'It' : maybe === count ? 'They' : maybe + ' of them') +
        ' may belong to an agent in a folder above, so the owner is UNKNOWN.'
      : '');
  node.classList.toggle('alarm', count > 0);
}

function renderRisks(snap) {
  const section = document.getElementById('risks-section');
  const host = document.getElementById('risks');
  clear(host);
  const order = { CRITICAL: 0, HIGH: 1, MEDIUM: 2, INFO: 3 };
  const risks = snap.risks.slice().sort((a, b) => order[a.severity] - order[b.severity]);
  section.hidden = risks.length === 0;
  risks.forEach((risk) => {
    const card = el('div', 'risk ' + risk.severity);
    const title = el('h3');
    title.appendChild(el('span', 'sev', risk.severity));
    title.appendChild(el('span', null, risk.title));
    card.appendChild(title);
    card.appendChild(el('p', null, risk.explanation));
    const list = el('ul');
    risk.subjects.forEach((s) => list.appendChild(el('li', 'mono', s)));
    risk.evidence.forEach((e) => list.appendChild(el('li', null, e)));
    card.appendChild(list);
    if (risk.suggested_action) card.appendChild(el('p', null, risk.suggested_action));
    host.appendChild(card);
  });
}

function detailRow(snap, worktree, owner) {
  const row = el('tr', 'detail');
  const cell = el('td');
  cell.colSpan = 7;
  const list = el('dl');

  function pair(term, value) {
    list.appendChild(el('dt', null, term));
    list.appendChild(el('dd', 'mono', value));
  }

  pair('path', worktree.path);
  pair('repository', worktree.repo_root);
  pair('head', obsText(worktree.head));
  pair('base branch', worktree.state.base_branch ? obsText(worktree.state.base_branch) : '-');
  pair('last commit', worktree.state.last_commit_at ? obsText(worktree.state.last_commit_at) : '-');
  if (owner) {
    pair('ownership basis', owner.basis + ' (confidence ' + owner.confidence.toFixed(2) + ')');
    pair('owner alive', owner.owner_alive === null ? 'unknown' : String(owner.owner_alive));
    if (owner.competing.length) pair('also claimed by', owner.competing.join(', '));
    if (owner.explanation) pair('why', owner.explanation);
  } else {
    pair('ownership basis', 'no claim was recorded for this worktree');
  }
  if (worktree.state.error) pair('git error', worktree.state.error);
  if (worktree.is_prunable || !worktree.exists_on_disk) {
    pair('directory', worktree.exists_on_disk ? 'present' : 'missing on disk');
  }

  const files = changedFiles(worktree.state);
  pair('changed files', files.length ? files.join('\n') : 'none');

  const related = snap.risks.filter((r) => r.subjects.indexOf(worktree.path) !== -1);
  if (related.length) pair('findings', related.map((r) => r.severity + ': ' + r.title).join('\n'));

  cell.appendChild(list);
  row.appendChild(cell);
  return row;
}

function renderWorktrees(snap) {
  const body = document.querySelector('#worktrees tbody');
  clear(body);

  const rows = snap.worktrees.slice().sort((a, b) => {
    const oa = ownershipFor(snap, a.path);
    const ob = ownershipFor(snap, b.path);
    const sa = oa ? oa.state : 'UNKNOWN';
    const sb = ob ? ob.state : 'UNKNOWN';
    let ra = STATE_RANK[sa];
    let rb = STATE_RANK[sb];
    if (sa === 'UNCLAIMED' && changedFiles(a.state).length === 0) ra += 1;
    if (sb === 'UNCLAIMED' && changedFiles(b.state).length === 0) rb += 1;
    if (ra !== rb) return ra - rb;
    return worktreeLabel(a).localeCompare(worktreeLabel(b));
  });

  if (!rows.length) {
    const row = el('tr');
    const cell = td('No worktrees were found. If that is a surprise, check the notes below.', 'na');
    cell.colSpan = 7;
    row.appendChild(cell);
    body.appendChild(row);
    return;
  }

  rows.forEach((worktree) => {
    const owner = ownershipFor(snap, worktree.path);
    const state = owner ? owner.state : 'UNKNOWN';
    const session = owner && owner.session_id ? sessionById(snap, owner.session_id) : null;
    const row = el('tr', 'row');
    row.appendChild(td(state, 'state ' + state));
    row.appendChild(td(worktreeLabel(worktree), 'mono'));
    row.appendChild(td(session ? session.provider + '/' + session.kind : owner && owner.provider ? owner.provider : '-'));
    row.appendChild(td(owner && owner.pid ? 'pid ' + owner.pid : '-', 'mono'));
    row.appendChild(obsCell(worktree.branch, 'mono'));
    const changes = changesText(worktree.state);
    row.appendChild(td(changes, changes === 'clean' || changes === '-' ? null : 'dirty'));
    const ahead = worktree.state.ahead ? obsText(worktree.state.ahead) : '-';
    const behind = worktree.state.behind ? obsText(worktree.state.behind) : '-';
    row.appendChild(td(ahead + ' / ' + behind, 'mono'));

    const detail = detailRow(snap, worktree, owner);
    detail.hidden = true;
    row.addEventListener('click', () => {
      detail.hidden = !detail.hidden;
    });
    body.appendChild(row);
    body.appendChild(detail);
  });
}

function renderSessions(snap) {
  const body = document.querySelector('#sessions tbody');
  clear(body);
  snap.sessions.forEach((session) => {
    const row = el('tr');
    row.appendChild(td(session.provider));
    row.appendChild(td(obsText(session.name), 'mono'));
    row.appendChild(td(session.kind));
    row.appendChild(td(session.state));
    row.appendChild(obsCell(session.pid, 'mono'));
    row.appendChild(obsCell(session.model, 'mono'));
    const used = session.context_used_tokens;
    const limit = session.context_limit_tokens;
    const percent =
      used.value !== null && limit.value ? Math.round((used.value / limit.value) * 100) + '%' : '-';
    row.appendChild(td(percent, percent === '-' ? 'na' : null));
    row.appendChild(obsCell(session.cwd, 'mono'));
    body.appendChild(row);
  });
}

function renderUsage(snap) {
  const section = document.getElementById('usage-section');
  const body = document.querySelector('#usage tbody');
  clear(body);
  section.hidden = snap.usage.length === 0;
  snap.usage.forEach((metric) => {
    const row = el('tr');
    row.appendChild(td(metric.provider));
    row.appendChild(td(metric.name, 'mono'));
    const value = obsCell(metric.value, 'mono');
    if (metric.value.value !== null) value.firstChild.textContent += ' ' + metric.unit;
    row.appendChild(value);
    row.appendChild(td(metric.window));
    row.appendChild(td(metric.scope || metric.account || 'account-wide', 'mono'));
    row.appendChild(td(metric.value.provenance));
    body.appendChild(row);
  });
}

const CAPABILITIES = [
  'session_discovery',
  'process_mapping',
  'session_state',
  'model_identification',
  'context_usage',
  'token_usage',
  'cost',
  'quota'
];

function renderProviders(snap) {
  const section = document.getElementById('providers-section');
  const body = document.querySelector('#providers tbody');
  const notes = document.getElementById('provider-notes');
  clear(body);
  clear(notes);
  section.hidden = snap.capabilities.length === 0;
  snap.capabilities
    .slice()
    .sort((a, b) => a.provider.localeCompare(b.provider))
    .forEach((provider) => {
      const row = el('tr');
      row.appendChild(td(provider.provider));
      CAPABILITIES.forEach((name) => {
        row.appendChild(td(provider[name] ? 'yes' : 'no', provider[name] ? 'yes' : 'no'));
      });
      body.appendChild(row);
      if (provider.notes) notes.appendChild(el('li', null, provider.provider + ': ' + provider.notes));
    });
}

function renderNotes(snap) {
  const section = document.getElementById('notes-section');
  const list = document.getElementById('notes');
  clear(list);
  const shown = snap.notes.filter((n) => n.level !== 'info');
  section.hidden = shown.length === 0;
  shown.forEach((note) => {
    list.appendChild(el('li', note.level, note.level + ' · ' + note.scope + ': ' + note.message));
  });
}

function render(snap) {
  document.getElementById('demo-banner').hidden = !snap.is_demo;
  document.title = snap.is_demo ? 'rollcall (demo data)' : 'rollcall';
  renderCounts(snap);
  renderHeadline(snap);
  renderRisks(snap);
  renderWorktrees(snap);
  renderSessions(snap);
  renderUsage(snap);
  renderProviders(snap);
  renderNotes(snap);
}

async function load() {
  const error = document.getElementById('error');
  try {
    const response = await fetch('/api/snapshot', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok || data.error) throw new Error(data.error || 'HTTP ' + response.status);
    error.hidden = true;
    render(data);
  } catch (exc) {
    error.hidden = false;
    error.textContent = 'Could not read a snapshot: ' + exc.message;
  }
}

document.getElementById('refresh').addEventListener('click', load);
window.setInterval(() => {
  if (document.getElementById('auto').checked) load();
}, REFRESH_MS);
load();
