const MODULE_LABELS = { cw: 'Contract', sp: 'Sourcing Project', sr: 'Sourcing Request', req: 'Requisitions', po: 'Purchase Orders' };

function setActiveModule(moduleKey) {
  document.querySelectorAll('.nav-item[data-module]').forEach((el) => {
    el.classList.toggle('active', el.dataset.module === moduleKey);
  });
  // Keep the tags panel in sync with whichever module is ACTUALLY active,
  // not just when the sidebar itself was clicked -- typing a command like
  // "AW824148 details" (or replaying history, or clearing chat) changes
  // the active module too, and the tags panel was staying collapsed in
  // that case since only the sidebar click handler used to open it.
  if (moduleKey) {
    showModuleTags(moduleKey);
  } else {
    document.querySelectorAll('.nav-module-tags').forEach((el) => { el.style.display = 'none'; });
  }
}

function promptExample(label, exampleTexts) {
  addBubble(label, 'user');
  const examples = Array.isArray(exampleTexts) ? exampleTexts : [exampleTexts];
  const lines = examples.map((e) => `"${e}"`).join('\n');
  addBubble(`Sure \u2014 try something like:\n${lines}`, 'assistant');
  document.getElementById('chat-input').focus();
}

function moduleQuickActions(moduleKey) {
  if (moduleKey === 'cw') {
    return [
      ['Look up by Number', () => promptExample('Look up by Number', 'CW2190262 details')],
      ['Search by Creator', () => promptExample('Search by Creator', [
        'Contracts created by Jane Doe in 2026',
        'Contracts created by Jane',
      ])],
      ['Something Else?', () => promptExample('Something Else?', [
        'what\u2019s the status of CW2190262',
        'who\u2019s the supplier on CW2190262',
      ])],
    ];
  }
  if (moduleKey === 'sp') {
    return [
      ['Look up by Number', () => promptExample('Look up by Number', 'WS5780609956 details')],
      ['Search by Creator', () => promptExample('Search by Creator', 'Sourcing projects created by Jane Doe in 2026')],
      ['Something Else?', () => promptExample('Something Else?', [
        'what\u2019s the status of WS5780609956',
        'what\u2019s the baseline spend on WS5780609956',
      ])],
    ];
  }
  if (moduleKey === 'sr') {
    const thisYear = new Date().getFullYear();
    return [
      ['Look up by Number', () => promptExample('Look up by Number', 'SR5564419349 details')],
      ['This Year', () => submitText(`Sourcing requests in ${thisYear}`)],
      ['Search by Year/Month', () => promptExample('Search by Year/Month', 'Sourcing requests in March 2026')],
    ];
  }
  if (moduleKey === 'req') {
    return [
      ['Date - Between', () => promptExample('Date - Between', 'Requisitions between 06/01/2026 and 06/20/2026')],
      ['Look up by Number', () => promptExample('Look up by Number', 'AW824148 details')],
      ['Search by Creator', () => promptExample('Search by Creator', 'Requisitions created by Jane Doe in March 2026')],
    ];
  }
  if (moduleKey === 'po') {
    return [
      ['Look up by Number', () => promptExample('Look up by Number', 'PO 4500440079 details')],
      ['Something Else?', () => promptExample('Something Else?', [
        'what’s the status of PO 4500440079',
        'who’s the supplier on PO 4500440079',
      ])],
    ];
  }
  const label = MODULE_LABELS[moduleKey] || moduleKey;
  const notConnected = () => addBubble(
    `${label} isn't connected to real ERP data yet -- Contract and Sourcing Project are the working modules right now.`,
    'assistant'
  );
  return [['Look up by Number', notConnected], ['Search by Creator', notConnected], ['Something Else?', notConnected]];
}

function renderQuickActionsBar(moduleKey) {
  const bar = document.getElementById('quick-actions-bar');
  if (!bar) return;
  bar.innerHTML = '';
  moduleQuickActions(moduleKey).forEach(([label, onClick]) => {
    const chip = document.createElement('div');
    chip.className = 'quick-action-chip';
    chip.textContent = label;
    chip.onclick = onClick;
    bar.appendChild(chip);
  });
}

async function switchModule(moduleKey) {
  const resp = await fetch('/api/open_module', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ module: moduleKey }),
  });
  const data = await resp.json();
  currentConversationId = data.conversation_id;

  document.getElementById('chat-log').innerHTML = '';
  document.getElementById('quick-actions-bar').innerHTML = '';
  document.getElementById('canvas-title').textContent = 'No document open';
  document.getElementById('canvas-body').innerHTML = '<div class="empty-canvas">Look up a document to see its details here.</div>';
  setCanvasExport(null);

  await replayHistory();
  await loadSidebarRecents();
}

function addOptionRow(items) {
  const log = document.getElementById('chat-log');
  const row = document.createElement('div');
  row.className = 'chip-row';
  items.forEach(([label, onClick]) => {
    const chip = document.createElement('div');
    chip.className = 'mini-chip';
    chip.textContent = label;
    chip.onclick = onClick;
    row.appendChild(chip);
  });
  log.appendChild(row);
  log.scrollTop = log.scrollHeight;
}

async function loadSidebarRecents() {
  const resp = await fetch('/api/conversations');
  const data = await resp.json();
  const container = document.getElementById('sidebar-recents');
  if (!container) return;
  container.innerHTML = '';
  const icon = '<svg class="recent-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/></svg>';
  (data.conversations || []).forEach((conv) => {
    const item = document.createElement('div');
    item.className = 'sidebar-recent-item' + (conv.id === currentConversationId ? ' active' : '');
    item.innerHTML = `${icon}<span class="recent-title"></span>`;
    item.querySelector('.recent-title').textContent = conv.title || 'New conversation';
    item.onclick = () => openConversationInPlace(conv.id);
    container.appendChild(item);
  });
}

async function openConversationInPlace(convId) {
  await fetch('/api/switch_conversation', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ conversation_id: convId }),
  });
  currentConversationId = convId;
  document.getElementById('chat-log').innerHTML = '';
  document.getElementById('quick-actions-bar').innerHTML = '';
  document.getElementById('canvas-title').textContent = 'No document open';
  document.getElementById('canvas-body').innerHTML = '<div class="empty-canvas">Look up a document to see its details here.</div>';
  setCanvasExport(null);
  await replayHistory();
  await loadSidebarRecents();
}

function addBubble(text, who) {
  const log = document.getElementById('chat-log');
  const div = document.createElement('div');
  div.className = who === 'user' ? 'bubble-user' : 'bubble-assistant';
  div.textContent = (text && text.trim()) ? text : '(no response text -- check Logs)';
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
  return div;
}

function addFetching() {
  const log = document.getElementById('chat-log');
  const div = document.createElement('div');
  div.className = 'bubble-assistant bubble-fetching';
  div.innerHTML = 'Fetching<span class="fetching-dots"><span>.</span><span>.</span><span>.</span></span>';
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
  return div;
}

// 2026-08-19: background req-scan jobs -- /api/message can now return
// {type: "pending", job_id, text} instead of blocking for minutes on a
// single fetch (see the module note above _req_scan_jobs in main.py for
// why). This renders that placeholder, then polls /api/req_scan/poll
// until the real result is ready and swaps it in via the normal
// renderResult() dispatch -- so a pending req_date_range/supplier_spend/
// req_date search ends up looking exactly like any other answer once
// it lands, just delayed.
const REQ_SCAN_POLL_INTERVAL_MS = 15000;

function addPendingBubble(text) {
  const log = document.getElementById('chat-log');
  const div = document.createElement('div');
  div.className = 'bubble-assistant bubble-fetching';
  div.innerHTML = `${text} <span class="fetching-dots"><span>.</span><span>.</span><span>.</span></span>`;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
  return div;
}

function pollReqScanJob(jobId, bubbleDiv) {
  const tick = async () => {
    let data;
    try {
      const resp = await fetch(`/api/req_scan/poll?job_id=${encodeURIComponent(jobId)}`);
      data = await resp.json();
    } catch (e) {
      // Transient network hiccup -- just try again on the next tick
      // instead of giving up (the background job keeps running server-side
      // regardless of whether we can currently reach it).
      setTimeout(tick, REQ_SCAN_POLL_INTERVAL_MS);
      return;
    }
    if (data.status === 'running') {
      setTimeout(tick, REQ_SCAN_POLL_INTERVAL_MS);
      return;
    }
    if (bubbleDiv && bubbleDiv.parentNode) {
      bubbleDiv.remove();
    }
    if (data.status === 'ok') {
      // Label the delayed answer with the question it's for -- by the
      // time a background job finishes, the chat may have moved on to
      // several other messages, so without this the result would just
      // show up disconnected from what actually triggered it.
      if (data.question) {
        const log = document.getElementById('chat-log');
        const label = document.createElement('div');
        label.className = 'bubble-assistant bubble-fetching';
        label.textContent = `Here's what you asked earlier -- "${data.question}":`;
        log.appendChild(label);
        log.scrollTop = log.scrollHeight;
      }
      renderResult(data.result);
    } else {
      addBubble(data.message || 'Something went wrong on that background job -- check the Logs panel.',
        'assistant');
    }
    loadSidebarRecents();
  };
  setTimeout(tick, REQ_SCAN_POLL_INTERVAL_MS);
}

function addCreatorResults(intro, options) {
  const log = document.getElementById('chat-log');
  addBubble(intro, 'assistant');
  const list = document.createElement('div');
  list.className = 'result-row-list';
  options.forEach((opt) => {
    const cwId = opt.split(' \u2014 ')[0].trim();
    const title = opt.split(' \u2014 ').slice(1).join(' \u2014 ').trim();
    const row = document.createElement('div');
    row.className = 'result-row';
    row.innerHTML = `<span class="result-row-id"></span><span class="result-row-title"></span>`;
    row.children[0].textContent = cwId;
    row.children[1].textContent = title;
    row.onclick = () => submitText(`${cwId} details`);
    list.appendChild(row);
  });
  log.appendChild(list);
  log.scrollTop = log.scrollHeight;
}

function addDisambiguation(prompt, options) {
  const log = document.getElementById('chat-log');
  addBubble(prompt, 'assistant');
  const row = document.createElement('div');
  row.className = 'chip-row';
  options.forEach((opt) => {
    const chip = document.createElement('div');
    chip.className = 'mini-chip';
    chip.textContent = opt;
    chip.onclick = () => submitText(opt);
    row.appendChild(chip);
  });
  log.appendChild(row);
  log.scrollTop = log.scrollHeight;
}

function renderPanel(title, rows, docId, tags, smartTags) {
  document.getElementById('canvas-title').textContent = title;
  const body = document.getElementById('canvas-body');
  body.innerHTML = '';
  setCanvasExport(rows.length ? buildExportControl(docId || title, () => [fieldRowsToSheet('Overview', rows)]) : null);
  if (docId) body.appendChild(buildTagsNotesPane(docId, tags, smartTags));
  if (!rows.length) {
    body.appendChild(Object.assign(document.createElement('div'), { className: 'empty-canvas', textContent: 'No fields returned.' }));
    return;
  }
  const table = document.createElement('table');
  table.className = 'field-table';
  rows.forEach(([label, value]) => {
    const tr = document.createElement('tr');
    tr.innerHTML = `<td class="label"></td><td class="value"></td>`;
    tr.children[0].textContent = label;
    tr.children[1].textContent = value;
    table.appendChild(tr);
  });
  body.appendChild(table);
}

// ---------------------------------------------------------------------
// Export (.xlsx / .csv) -- whole-record export, per the user's explicit
// scope choice: one Export control per document result, bundling every
// tab that document actually has (Overview, Tasks, Teams, Documents, Line
// Items, and for Requisitions Orders/Receipts/History) into a single file.
// No per-tab export. Each render function below builds its own list of
// {name, headers, rows} sheets from data it already has in memory (the
// same rows already used to draw the tables), then hands them to
// buildExportControl.
// ---------------------------------------------------------------------

function fieldSectionsToSheet(name, sections) {
  const rows = [];
  (sections || []).forEach(([sectionName, fieldRows]) => {
    (fieldRows || []).forEach(([label, value]) => {
      rows.push([sectionName, label, value == null ? '' : String(value)]);
    });
  });
  return { name, headers: ['Section', 'Field', 'Value'], rows };
}

function fieldRowsToSheet(name, rows) {
  return {
    name,
    headers: ['Field', 'Value'],
    rows: (rows || []).map(([label, value]) => [label, value == null ? '' : String(value)]),
  };
}

function taskRowsToSheet(taskRows) {
  return {
    name: 'Tasks',
    headers: ['Name', 'Document', 'Owner', 'Status', 'Due Date'],
    rows: (taskRows || []).map((r) => [r.name || '', r.document || '', r.owner || '', r.status || '', r.due_date || '']),
  };
}

function teamRowsToSheet(teamRows) {
  return {
    name: 'Teams',
    headers: ['Team', 'Group ID'],
    rows: (teamRows || []).map((r) => [r.name || '', r.id || '']),
  };
}

// Same parent/child tree logic as buildDocumentsTable (id/parent_id),
// factored out so the exported row order and nesting level stay in sync
// with whatever's actually shown on screen.
function flattenDocumentTree(documentRows) {
  const byId = new Map();
  (documentRows || []).forEach((row) => { if (row.id) byId.set(row.id, { row, children: [] }); });
  const roots = [];
  (documentRows || []).forEach((row) => {
    const node = row.id ? byId.get(row.id) : { row, children: [] };
    const parent = row.parent_id && byId.get(row.parent_id);
    if (parent) parent.children.push(node); else roots.push(node);
  });
  const flat = [];
  const visit = (node, depth) => {
    flat.push({ row: node.row, depth });
    node.children.forEach((c) => visit(c, depth + 1));
  };
  roots.forEach((n) => visit(n, 0));
  return flat;
}

function documentRowsToSheet(documentRows) {
  const flat = flattenDocumentTree(documentRows);
  return {
    name: 'Documents',
    headers: ['Level', 'Document', 'Type', 'Status'],
    rows: flat.map(({ row, depth }) => [depth, row.name || '', row.type || '', row.status || '']),
  };
}

function approvalFlowToSheet(steps) {
  const rows = [['Submitted', '']];
  (steps || []).forEach((s) => rows.push([s.name || '', s.status || 'Pending']));
  rows.push(['Approved', '']);
  return { name: 'Approval Flow', headers: ['Step', 'Status'], rows };
}

function lineItemsToSheet(lineItems) {
  const rows = [];
  (lineItems || []).forEach((item) => {
    (item.sections || []).forEach(([sectionName, fieldRows]) => {
      (fieldRows || []).forEach(([label, value]) => {
        rows.push([item.label || '', sectionName, label, value == null ? '' : String(value)]);
      });
    });
  });
  return { name: 'Line Items', headers: ['Item', 'Section', 'Field', 'Value'], rows };
}

function simpleRowsToSheet(name, rows, columns) {
  return {
    name,
    headers: columns.map((c) => c.label),
    rows: (rows || []).map((r) => columns.map((c) => r[c.key] || '')),
  };
}

async function triggerExport(link, filename, sheets, format) {
  const nonEmpty = (sheets || []).filter((s) => s && s.rows && s.rows.length);
  if (!nonEmpty.length) return;
  const originalText = link.textContent;
  link.textContent = '...';
  try {
    const resp = await fetch(`/api/export/${format}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ filename, sheets: nonEmpty }),
    });
    if (!resp.ok) throw new Error(`Export failed (${resp.status})`);
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${filename}.${format}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (e) {
    link.textContent = 'Failed';
    setTimeout(() => { link.textContent = originalText; }, 1800);
    return;
  }
  link.textContent = originalText;
}

// Placed in the canvas header next to the document title. `getSheets()` is
// called fresh on every click (not cached up front) so it always reflects
// whatever's currently in memory for the open document.
function buildExportControl(filename, getSheets) {
  const wrap = document.createElement('div');
  wrap.className = 'canvas-export';

  const label = document.createElement('span');
  label.className = 'export-label';
  label.textContent = 'Export:';
  wrap.appendChild(label);

  ['xlsx', 'csv'].forEach((format) => {
    const link = document.createElement('span');
    link.className = 'export-link';
    link.textContent = `.${format}`;
    link.onclick = () => triggerExport(link, filename, getSheets(), format);
    wrap.appendChild(link);
  });
  return wrap;
}

function setCanvasExport(el) {
  const slot = document.getElementById('canvas-export');
  if (!slot) return;
  slot.innerHTML = '';
  if (el) slot.appendChild(el);
}

// Shared "Expand All / Collapse All" control. `getToggles()` must return an
// array of { isExpanded, expand, collapse } -- one per collapsible group in
// whatever pane the control is attached to (task phases, document folders,
// team groups). A single link toggles every group in the pane at once and
// flips its own label based on whether anything is currently collapsed.
function buildExpandAllControl(getToggles) {
  const link = document.createElement('div');
  link.className = 'expand-all-link';
  link.textContent = 'Expand All';
  link.onclick = () => {
    const toggles = getToggles() || [];
    if (!toggles.length) return;
    const anyCollapsed = toggles.some((t) => !t.isExpanded());
    toggles.forEach((t) => (anyCollapsed ? t.expand() : t.collapse()));
    link.textContent = anyCollapsed ? 'Collapse All' : 'Expand All';
  };
  return link;
}

function buildTaskTable(rows) {
  const table = document.createElement('table');
  table.className = 'task-table';
  const thead = document.createElement('tr');
  thead.innerHTML = '<th>Name</th><th>Document</th><th>Owner</th><th>Status</th><th>Due Date</th>';
  table.appendChild(thead);

  // Same open/close interaction as the Teams tab's group headers -- a
  // phase row toggles the visibility of the (non-phase) rows that follow
  // it, up to the next phase row. Reliable here because row.is_phase is a
  // real signal already used for the bold-row styling; each phase's own
  // children are exactly "whatever comes right after it, until the next
  // phase" in this flat, already-ordered list. (Real per-task nesting
  // below a phase, e.g. a task with its own child rows, isn't reflected
  // here yet -- that needs one more confirmed raw JSON field, a non-phase
  // task's own parent-linking key, which hasn't been seen yet.)
  const toggles = [];
  const attachToggle = (phaseTr, groupTrs) => {
    if (!groupTrs.length) return;
    phaseTr.classList.add('collapsible-row', 'expanded');
    const setExpanded = (expanded) => {
      phaseTr.classList.toggle('expanded', expanded);
      groupTrs.forEach((tr) => { tr.style.display = expanded ? '' : 'none'; });
    };
    phaseTr.addEventListener('click', () => setExpanded(!phaseTr.classList.contains('expanded')));
    toggles.push({
      isExpanded: () => phaseTr.classList.contains('expanded'),
      expand: () => setExpanded(true),
      collapse: () => setExpanded(false),
    });
  };

  let currentPhaseRow = null;
  let currentGroup = [];
  rows.forEach((row) => {
    const tr = document.createElement('tr');
    if (row.is_phase) {
      if (currentPhaseRow) attachToggle(currentPhaseRow, currentGroup);
      tr.className = 'task-phase-row';
      currentPhaseRow = tr;
      currentGroup = [];
    } else if (currentPhaseRow) {
      currentGroup.push(tr);
    }
    tr.innerHTML = '<td class="task-name"></td><td></td><td></td><td class="task-status"></td><td></td>';
    tr.children[0].textContent = row.name;
    tr.children[0].title = row.name;
    tr.children[1].textContent = row.document;
    tr.children[1].title = row.document;
    tr.children[2].textContent = row.owner;
    tr.children[2].title = row.owner;
    tr.children[3].textContent = row.status;
    tr.children[4].textContent = row.due_date;
    table.appendChild(tr);
  });
  if (currentPhaseRow) attachToggle(currentPhaseRow, currentGroup);

  // Wrapped so long names/documents stay on one line with a horizontal
  // scrollbar instead of wrapping the row's height -- title attrs above
  // give a hover tooltip for anything truncated by the ellipsis.
  const wrapper = document.createElement('div');
  wrapper.className = 'task-table-wrapper';
  wrapper.appendChild(table);
  wrapper._toggles = toggles;
  return wrapper;
}

function renderTasksPanel(title, rows, rawTasks) {
  document.getElementById('canvas-title').textContent = title;
  const body = document.getElementById('canvas-body');
  body.innerHTML = '';
  setCanvasExport(rows.length ? buildExportControl(title, () => [taskRowsToSheet(rows)]) : null);
  if (!rows.length) {
    body.innerHTML = '<div class="empty-canvas">No tasks found.</div>';
    return;
  }
  const taskWrapper = buildTaskTable(rows);
  if (taskWrapper._toggles.length) {
    body.appendChild(buildExpandAllControl(() => taskWrapper._toggles));
  }
  body.appendChild(taskWrapper);

  if (rawTasks && rawTasks.length) {
    const toggle = document.createElement('div');
    toggle.className = 'raw-json-toggle-link';
    toggle.textContent = 'View Raw JSON';
    const rawPane = document.createElement('pre');
    rawPane.className = 'raw-json-pane';
    rawPane.style.display = 'none';
    rawPane.style.marginTop = '14px';
    rawPane.textContent = JSON.stringify(rawTasks, null, 2);
    toggle.onclick = () => {
      const showing = rawPane.style.display !== 'none';
      rawPane.style.display = showing ? 'none' : '';
      toggle.textContent = showing ? 'View Raw JSON' : 'Hide Raw JSON';
    };
    body.appendChild(toggle);
    body.appendChild(rawPane);
  }
}

function buildTeamsPane(teamRows, docId) {
  const container = document.createElement('div');
  container.className = 'teams-pane';
  container._toggles = [];
  if (!teamRows || !teamRows.length) {
    container.innerHTML = '<div class="empty-canvas">No teams found.</div>';
    return container;
  }
  const usersCache = new Map();
  teamRows.forEach((team) => {
    const groupWrap = document.createElement('div');
    groupWrap.className = 'team-group';

    const header = document.createElement('div');
    header.className = 'team-group-header';
    header.textContent = team.name;
    groupWrap.appendChild(header);

    const usersList = document.createElement('div');
    usersList.className = 'team-users-list';
    usersList.style.display = 'none';
    groupWrap.appendChild(usersList);

    const renderUsers = (users) => {
      usersList.innerHTML = '';
      if (!users.length) {
        usersList.innerHTML = '<div class="empty-canvas">No users found in this team.</div>';
        return;
      }
      users.forEach((u) => {
        const row = document.createElement('div');
        row.className = 'team-user-row';
        row.textContent = u.email ? `${u.name} (${u.email})` : u.name;
        usersList.appendChild(row);
      });
    };

    let loaded = false;
    header.onclick = async () => {
      const showing = usersList.style.display !== 'none';
      if (showing) {
        usersList.style.display = 'none';
        header.classList.remove('expanded');
        return;
      }
      header.classList.add('expanded');
      usersList.style.display = '';
      if (loaded) return;
      if (!team.id) {
        usersList.innerHTML = '<div class="empty-canvas">No group id for this team.</div>';
        loaded = true;
        return;
      }
      if (usersCache.has(team.id)) {
        renderUsers(usersCache.get(team.id));
        loaded = true;
        return;
      }
      usersList.innerHTML = '<div class="team-users-loading">Loading users…</div>';
      try {
        const resp = await fetch(`/api/team_users/${encodeURIComponent(docId)}/${encodeURIComponent(team.id)}`);
        const result = await resp.json();
        const users = (result && result.users) || [];
        usersCache.set(team.id, users);
        renderUsers(users);
      } catch (e) {
        usersList.innerHTML = '<div class="empty-canvas">Could not load users.</div>';
      }
      loaded = true;
    };

    // Reuses the exact same click handler (open/close + first-load fetch +
    // cache) for the Expand All control -- header.click() fires the same
    // event a real click would, so nothing about loading/caching changes.
    container._toggles.push({
      isExpanded: () => usersList.style.display !== 'none',
      expand: () => { if (usersList.style.display === 'none') header.click(); },
      collapse: () => { if (usersList.style.display !== 'none') header.click(); },
    });

    container.appendChild(groupWrap);
  });
  return container;
}

function renderSectionedPanel(title, sections, rawData, taskRows, predecessorName, predecessorId, linkLabel, teamRows, docId, tags, smartTags, documentRows, tasksUnavailable) {
  document.getElementById('canvas-title').textContent = title;
  const body = document.getElementById('canvas-body');
  body.innerHTML = '';
  let currentTaskRows = taskRows;
  setCanvasExport(buildExportControl(docId || title, () => {
    const sheets = [fieldSectionsToSheet('Overview', sections), taskRowsToSheet(currentTaskRows), teamRowsToSheet(teamRows)];
    if (Array.isArray(documentRows)) sheets.push(documentRowsToSheet(documentRows));
    return sheets;
  }));
  if (docId) body.appendChild(buildTagsNotesPane(docId, tags, smartTags));

  const tabBar = document.createElement('div');
  tabBar.className = 'canvas-tab-bar';
  const detailsTab = document.createElement('div');
  detailsTab.className = 'canvas-tab active';
  detailsTab.textContent = 'Overview';
  const tasksTab = document.createElement('div');
  tasksTab.className = 'canvas-tab';
  tasksTab.textContent = 'Tasks';
  const teamsTab = document.createElement('div');
  teamsTab.className = 'canvas-tab';
  teamsTab.textContent = 'Teams';
  // Only shown when the caller actually passed document data -- CW hasn't
  // been wired up to the Documents endpoint yet (SP first, per plan), so
  // this stays absent there rather than showing an always-empty tab.
  const hasDocuments = Array.isArray(documentRows);
  const documentsTab = document.createElement('div');
  documentsTab.className = 'canvas-tab';
  documentsTab.textContent = 'Documents';
  const rawTab = document.createElement('div');
  rawTab.className = 'canvas-tab';
  rawTab.textContent = 'Raw JSON';
  tabBar.appendChild(detailsTab);
  // Documents sits right after Overview, matching the real ERP UI's own
  // tab order (Overview / Documents / Tasks / Team / ...).
  if (hasDocuments) tabBar.appendChild(documentsTab);
  tabBar.appendChild(tasksTab);
  tabBar.appendChild(teamsTab);
  tabBar.appendChild(rawTab);

  const hasPredecessor = !!(predecessorName || predecessorId);
  const tabLabel = linkLabel || 'Predecessor Project';
  let predecessorTab = null;
  if (hasPredecessor) {
    predecessorTab = document.createElement('div');
    predecessorTab.className = 'canvas-tab canvas-tab-predecessor';
    predecessorTab.textContent = tabLabel;
    // Navigates immediately on click -- no separate pane-then-link step.
    predecessorTab.onclick = () => submitText(`${predecessorId || predecessorName} details`);
    tabBar.appendChild(predecessorTab);
  }
  body.appendChild(tabBar);

  const detailsPane = document.createElement('div');
  if (!sections.length) {
    detailsPane.innerHTML = '<div class="empty-canvas">No fields returned.</div>';
  } else {
    sections.forEach(([sectionName, rows]) => {
      const heading = document.createElement('div');
      heading.className = 'section-heading';
      heading.textContent = sectionName;
      detailsPane.appendChild(heading);

      const table = document.createElement('table');
      table.className = 'field-table';
      rows.forEach(([label, value]) => {
        const tr = document.createElement('tr');
        tr.innerHTML = `<td class="label"></td><td class="value"></td>`;
        tr.children[0].textContent = label;
        tr.children[1].textContent = value;
        table.appendChild(tr);
      });
      detailsPane.appendChild(table);
    });
  }

  const rawPane = document.createElement('pre');
  rawPane.className = 'raw-json-pane';
  rawPane.textContent = JSON.stringify(rawData, null, 2);
  rawPane.style.display = 'none';

  const tasksPane = document.createElement('div');
  tasksPane.style.display = 'none';

  const renderTaskRowsInto = (rows) => {
    tasksPane.innerHTML = '';
    if (rows && rows.length) {
      const taskWrapper = buildTaskTable(rows);
      if (taskWrapper._toggles.length) {
        tasksPane.appendChild(buildExpandAllControl(() => taskWrapper._toggles));
      }
      tasksPane.appendChild(taskWrapper);
    } else {
      tasksPane.innerHTML = '<div class="empty-canvas">No tasks found.</div>';
    }
  };

  // DROPPED 2026-08-14, per explicit user decision: Sourcing Request Tasks
  // has no fast per-id lookup in the ERP's API at all (the only real data
  // source has no server-side SR-id filter and enforces a low record cap
  // plus a real rate limit, making even a background-job scan take several
  // minutes) -- rather than a slow/partial experience, this tab just says
  // so for SR. CW/SP keep their normal fast Tasks tab (tasksUnavailable is
  // undefined for those callers).
  if (tasksUnavailable) {
    tasksPane.innerHTML = `<div class="empty-canvas">${tasksUnavailable}</div>`;
  } else {
    renderTaskRowsInto(taskRows);
  }

  const teamsPane = document.createElement('div');
  teamsPane.style.display = 'none';
  const teamsContainer = buildTeamsPane(teamRows, docId);
  if (teamsContainer._toggles && teamsContainer._toggles.length) {
    teamsPane.appendChild(buildExpandAllControl(() => teamsContainer._toggles));
  }
  teamsPane.appendChild(teamsContainer);

  const documentsPane = document.createElement('div');
  documentsPane.style.display = 'none';
  if (hasDocuments) {
    if (documentRows.length) {
      const docWrapper = buildDocumentsTable(documentRows);
      if (docWrapper._toggles.length) {
        documentsPane.appendChild(buildExpandAllControl(() => docWrapper._toggles));
      }
      documentsPane.appendChild(docWrapper);
    } else {
      documentsPane.innerHTML = '<div class="empty-canvas">No documents found.</div>';
    }
  }

  body.appendChild(detailsPane);
  body.appendChild(tasksPane);
  body.appendChild(teamsPane);
  if (hasDocuments) body.appendChild(documentsPane);
  body.appendChild(rawPane);

  const panes = { details: detailsPane, tasks: tasksPane, teams: teamsPane, raw: rawPane };
  const tabs = { details: detailsTab, tasks: tasksTab, teams: teamsTab, raw: rawTab };
  if (hasDocuments) {
    panes.documents = documentsPane;
    tabs.documents = documentsTab;
  }

  function showTab(key) {
    Object.keys(panes).forEach((k) => {
      panes[k].style.display = k === key ? '' : 'none';
      tabs[k].classList.toggle('active', k === key);
    });
  }
  detailsTab.onclick = () => showTab('details');
  tasksTab.onclick = () => { showTab('tasks'); };
  teamsTab.onclick = () => showTab('teams');
  if (hasDocuments) documentsTab.onclick = () => showTab('documents');
  rawTab.onclick = () => showTab('raw');
}

function buildDocumentsTable(rows) {
  // Real ERP UI doesn't show the internal document/folder ID (Name /
  // Owner / Status only) -- hidden from display here too, but each row's
  // `id` is kept in the data (row.id, set in build_document_rows) for a
  // future click-through to a document's detail/content.
  //
  // CONFIRMED 2026-08-14: real nested tree, built from row.id (internalId)
  // + row.parent_id (parentId) -- a row is top-level when its parent_id
  // doesn't match any other row's id (it's pointing at the project itself,
  // not another document). Matches the real ERP UI's folder hierarchy
  // (e.g. "Project Documents" -> "Savings Form" -> "Savings Form 1").
  const table = document.createElement('table');
  table.className = 'task-table';
  const thead = document.createElement('tr');
  thead.innerHTML = '<th>Document</th><th>Type</th><th>Status</th>';
  table.appendChild(thead);

  const byId = new Map();
  rows.forEach((row) => { if (row.id) byId.set(row.id, { row, children: [] }); });
  const roots = [];
  rows.forEach((row) => {
    const node = row.id ? byId.get(row.id) : { row, children: [] };
    const parent = row.parent_id && byId.get(row.parent_id);
    if (parent) {
      parent.children.push(node);
    } else {
      roots.push(node);
    }
  });

  const toggles = [];
  const renderNode = (node, depth) => {
    const { row, children } = node;
    const tr = document.createElement('tr');
    tr.innerHTML = '<td class="task-name"></td><td></td><td class="task-status"></td>';
    tr.children[0].textContent = row.name;
    tr.children[0].title = row.name;
    tr.children[0].style.paddingLeft = `${12 + depth * 18}px`;
    tr.children[1].textContent = row.type || '';
    tr.children[2].textContent = row.status;
    table.appendChild(tr);

    const childTrs = [];
    children.forEach((child) => { childTrs.push(...renderNode(child, depth + 1)); });

    if (row.is_folder || children.length) {
      tr.classList.add('task-phase-row');
      if (children.length) {
        tr.classList.add('collapsible-row', 'expanded');
        const setExpanded = (expanded) => {
          tr.classList.toggle('expanded', expanded);
          childTrs.forEach((childTr) => { childTr.style.display = expanded ? '' : 'none'; });
        };
        tr.addEventListener('click', () => setExpanded(!tr.classList.contains('expanded')));
        toggles.push({
          isExpanded: () => tr.classList.contains('expanded'),
          expand: () => setExpanded(true),
          collapse: () => setExpanded(false),
        });
      }
    }
    return [tr, ...childTrs];
  };
  roots.forEach((node) => renderNode(node, 0));

  const wrapper = document.createElement('div');
  wrapper.className = 'task-table-wrapper';
  wrapper.appendChild(table);
  wrapper._toggles = toggles;
  return wrapper;
}

function buildLineItemsPane(lineItems) {
  const container = document.createElement('div');
  container.className = 'line-items-pane';
  if (!lineItems || !lineItems.length) {
    container.innerHTML = '<div class="empty-canvas">No line items found.</div>';
    return container;
  }
  lineItems.forEach((item) => {
    const block = document.createElement('div');
    block.className = 'line-item-block';

    const header = document.createElement('div');
    header.className = 'line-item-header';
    header.textContent = item.label;

    const bodyEl = document.createElement('div');
    bodyEl.className = 'line-item-body';
    (item.sections || []).forEach(([sectionName, rows]) => {
      if (!rows || !rows.length) return;
      const heading = document.createElement('div');
      heading.className = 'line-item-section-heading';
      heading.textContent = sectionName;
      bodyEl.appendChild(heading);

      const table = document.createElement('table');
      table.className = 'field-table';
      rows.forEach(([label, value]) => {
        const tr = document.createElement('tr');
        tr.innerHTML = '<td class="label"></td><td class="value"></td>';
        tr.children[0].textContent = label;
        tr.children[1].textContent = value;
        table.appendChild(tr);
      });
      bodyEl.appendChild(table);
    });

    header.onclick = () => {
      const expanded = bodyEl.classList.contains('expanded');
      bodyEl.classList.toggle('expanded', !expanded);
      header.classList.toggle('expanded', !expanded);
    };

    block.appendChild(header);
    block.appendChild(bodyEl);
    container.appendChild(block);
  });
  return container;
}

function buildApprovalFlowPane(steps) {
  const container = document.createElement('div');
  container.className = 'approval-flow-pane';
  if (!steps || !steps.length) {
    container.innerHTML = '<div class="empty-canvas">No approval flow found.</div>';
    return container;
  }

  const statusClassMap = {
    active: 'approval-step-active',
    pending: 'approval-step-pending',
    watcher: 'approval-step-watcher',
    approved: 'approval-step-approved',
  };

  const makeStep = (name, status, statusClass) => {
    const step = document.createElement('div');
    step.className = `approval-step ${statusClass}`;
    const nameEl = document.createElement('div');
    nameEl.className = 'approval-step-name';
    nameEl.textContent = name;
    step.appendChild(nameEl);
    if (status) {
      const statusEl = document.createElement('div');
      statusEl.className = 'approval-step-status';
      statusEl.textContent = status;
      step.appendChild(statusEl);
    }
    return step;
  };
  const makeArrow = () => {
    const arrow = document.createElement('div');
    arrow.className = 'approval-arrow';
    arrow.textContent = '→';
    return arrow;
  };

  const scroll = document.createElement('div');
  scroll.className = 'approval-flow-scroll';
  const row = document.createElement('div');
  row.className = 'approval-flow-row';
  row.appendChild(makeStep('Submitted', '', 'approval-step-terminal'));
  row.appendChild(makeArrow());
  steps.forEach((step) => {
    const statusLabel = step.status || 'Pending';
    const statusClass = statusClassMap[statusLabel.toLowerCase()] || 'approval-step-pending';
    row.appendChild(makeStep(step.name, statusLabel, statusClass));
    row.appendChild(makeArrow());
  });
  // Distinct from "Submitted" (neutral start) -- a completed approval is
  // its own green "success" color, not the same terminal color as the
  // starting point.
  row.appendChild(makeStep('Approved', '', 'approval-step-approved'));
  scroll.appendChild(row);
  container.appendChild(scroll);
  return container;
}

function buildSimpleTable(rows, columns) {
  const wrapper = document.createElement('div');
  wrapper.className = 'task-table-wrapper';
  if (!rows || !rows.length) {
    wrapper.innerHTML = '<div class="empty-canvas">No records found.</div>';
    return wrapper;
  }
  const table = document.createElement('table');
  table.className = 'task-table';
  const thead = document.createElement('tr');
  thead.innerHTML = columns.map((c) => `<th>${c.label}</th>`).join('');
  table.appendChild(thead);
  rows.forEach((row) => {
    const tr = document.createElement('tr');
    columns.forEach((c) => {
      const td = document.createElement('td');
      const val = row[c.key] || '';
      td.title = val;
      if (c.onClick && val) {
        const link = document.createElement('span');
        link.className = 'cell-link';
        link.textContent = val;
        link.onclick = () => c.onClick(row);
        td.appendChild(link);
      } else {
        td.textContent = val;
      }
      tr.appendChild(td);
    });
    table.appendChild(tr);
  });
  wrapper.appendChild(table);
  return wrapper;
}

const REQ_ORDER_COLUMNS = [
  // Clicking the Order ID navigates to the PO's own details, same
  // pattern as the predecessor-project link -- per the user's explicit
  // request to make this jump from Requisition -> PO.
  { key: 'order_id', label: 'Order ID', onClick: (row) => submitText(`PO ${row.order_id} details`) },
  { key: 'version', label: 'Version' },
  { key: 'service_order', label: 'Service Order' }, { key: 'date_created', label: 'Date Created' },
  { key: 'status', label: 'Status' }, { key: 'title', label: 'Title' },
  { key: 'supplier', label: 'Supplier' }, { key: 'total', label: 'Total' },
];
const REQ_RECEIPT_COLUMNS = [
  { key: 'receipt_id', label: 'Receipt ID' }, { key: 'title', label: 'Title' },
  { key: 'order_id', label: 'Order ID' }, { key: 'order_title', label: 'Order Title' },
  { key: 'date', label: 'Date' }, { key: 'status', label: 'Status' },
];
const REQ_HISTORY_COLUMNS = [
  { key: 'date', label: 'Date' }, { key: 'user', label: 'User' },
  { key: 'real_user', label: 'Real User' }, { key: 'action', label: 'Action' },
  { key: 'summary', label: 'Summary' },
];

function renderRequisitionPanel(title, sections, lineItems, approvalFlow, historyRows, orderRows, receiptRows, rawData, docId, tags, smartTags) {
  document.getElementById('canvas-title').textContent = title;
  const body = document.getElementById('canvas-body');
  body.innerHTML = '';
  setCanvasExport(buildExportControl(docId || title, () => [
    fieldSectionsToSheet('Summary', sections),
    approvalFlowToSheet(approvalFlow),
    lineItemsToSheet(lineItems),
    simpleRowsToSheet('Orders', orderRows, REQ_ORDER_COLUMNS),
    simpleRowsToSheet('Receipts', receiptRows, REQ_RECEIPT_COLUMNS),
    simpleRowsToSheet('History', historyRows, REQ_HISTORY_COLUMNS),
  ]));
  if (docId) body.appendChild(buildTagsNotesPane(docId, tags, smartTags));

  const tabBar = document.createElement('div');
  tabBar.className = 'canvas-tab-bar';
  const summaryTab = document.createElement('div');
  summaryTab.className = 'canvas-tab active';
  summaryTab.textContent = 'Summary';
  const ordersTab = document.createElement('div');
  ordersTab.className = 'canvas-tab';
  ordersTab.textContent = 'Orders';
  const receiptsTab = document.createElement('div');
  receiptsTab.className = 'canvas-tab';
  receiptsTab.textContent = 'Receipts';
  const historyTab = document.createElement('div');
  historyTab.className = 'canvas-tab';
  historyTab.textContent = 'History';
  const rawTab = document.createElement('div');
  rawTab.className = 'canvas-tab';
  rawTab.textContent = 'Raw JSON';
  [summaryTab, ordersTab, receiptsTab, historyTab, rawTab].forEach((t) => tabBar.appendChild(t));
  body.appendChild(tabBar);

  const summaryPane = document.createElement('div');
  if (!sections || !sections.length) {
    summaryPane.innerHTML = '<div class="empty-canvas">No fields returned.</div>';
  } else {
    sections.forEach(([sectionName, rows]) => {
      const heading = document.createElement('div');
      heading.className = 'section-heading';
      heading.textContent = sectionName;
      summaryPane.appendChild(heading);

      const table = document.createElement('table');
      table.className = 'field-table';
      rows.forEach(([label, value]) => {
        const tr = document.createElement('tr');
        tr.innerHTML = `<td class="label"></td><td class="value"></td>`;
        tr.children[0].textContent = label;
        tr.children[1].textContent = value;
        table.appendChild(tr);
      });
      summaryPane.appendChild(table);
    });
  }
  // Approval Flow and Line Items are embedded sections on the same
  // Summary page (not separate tabs) -- matching the real ERP UI, where
  // they're not tabs either, per the user's explicit request.
  const approvalHeading = document.createElement('div');
  approvalHeading.className = 'section-heading';
  approvalHeading.textContent = 'Approval Flow';
  summaryPane.appendChild(approvalHeading);
  summaryPane.appendChild(buildApprovalFlowPane(approvalFlow));

  const lineItemsHeading = document.createElement('div');
  lineItemsHeading.className = 'section-heading';
  lineItemsHeading.textContent = 'Line Items';
  summaryPane.appendChild(lineItemsHeading);
  summaryPane.appendChild(buildLineItemsPane(lineItems));

  const ordersPane = document.createElement('div');
  ordersPane.style.display = 'none';
  ordersPane.appendChild(buildSimpleTable(orderRows, REQ_ORDER_COLUMNS));

  const receiptsPane = document.createElement('div');
  receiptsPane.style.display = 'none';
  receiptsPane.appendChild(buildSimpleTable(receiptRows, REQ_RECEIPT_COLUMNS));

  const historyPane = document.createElement('div');
  historyPane.style.display = 'none';
  historyPane.appendChild(buildSimpleTable(historyRows, REQ_HISTORY_COLUMNS));

  const rawPane = document.createElement('pre');
  rawPane.className = 'raw-json-pane';
  rawPane.textContent = JSON.stringify(rawData, null, 2);
  rawPane.style.display = 'none';

  body.appendChild(summaryPane);
  body.appendChild(ordersPane);
  body.appendChild(receiptsPane);
  body.appendChild(historyPane);
  body.appendChild(rawPane);

  const panes = { summary: summaryPane, orders: ordersPane, receipts: receiptsPane, history: historyPane, raw: rawPane };
  const tabs = { summary: summaryTab, orders: ordersTab, receipts: receiptsTab, history: historyTab, raw: rawTab };

  function showTab(key) {
    Object.keys(panes).forEach((k) => {
      panes[k].style.display = k === key ? '' : 'none';
      tabs[k].classList.toggle('active', k === key);
    });
  }
  summaryTab.onclick = () => showTab('summary');
  ordersTab.onclick = () => showTab('orders');
  receiptsTab.onclick = () => showTab('receipts');
  historyTab.onclick = () => showTab('history');
  rawTab.onclick = () => showTab('raw');
}

// Purchase Order panel -- Overview + Line Items + Raw JSON only (no
// Orders/Receipts/History tabs, unlike Requisitions -- a PO doesn't have
// its own sub-orders or receipts the way a requisition does). Reuses
// buildLineItemsPane, the same expandable-block renderer already proven
// out for Requisition line items.
function renderPoPanel(title, overviewRows, lineItems, rawData, docId, tags, smartTags, predecessorId, linkLabel) {
  document.getElementById('canvas-title').textContent = title;
  const body = document.getElementById('canvas-body');
  body.innerHTML = '';
  setCanvasExport(buildExportControl(docId || title, () => [
    fieldRowsToSheet('Overview', overviewRows),
    lineItemsToSheet(lineItems),
  ]));
  if (docId) body.appendChild(buildTagsNotesPane(docId, tags, smartTags));

  const tabBar = document.createElement('div');
  tabBar.className = 'canvas-tab-bar';
  const overviewTab = document.createElement('div');
  overviewTab.className = 'canvas-tab active';
  overviewTab.textContent = 'Overview';
  const lineItemsTab = document.createElement('div');
  lineItemsTab.className = 'canvas-tab';
  lineItemsTab.textContent = 'Line Items';
  const rawTab = document.createElement('div');
  rawTab.className = 'canvas-tab';
  rawTab.textContent = 'Raw JSON';
  [overviewTab, lineItemsTab, rawTab].forEach((t) => tabBar.appendChild(t));

  // "Back to Requisition" -- only shown when this PO was reached from a
  // requisition's Orders tab (see main.py's predecessor_id), same tab
  // pattern already used for CW/SP's predecessor-project link.
  const hasPredecessor = !!predecessorId;
  let predecessorTab = null;
  if (hasPredecessor) {
    predecessorTab = document.createElement('div');
    predecessorTab.className = 'canvas-tab canvas-tab-predecessor';
    predecessorTab.textContent = linkLabel || 'Back to Requisition';
    // Navigates immediately on click -- no separate pane-then-link step
    // (that extra click was confirmed confusing/redundant in testing).
    predecessorTab.onclick = () => submitText(`${predecessorId} details`);
    tabBar.appendChild(predecessorTab);
  }
  body.appendChild(tabBar);

  const overviewPane = document.createElement('div');
  if (!overviewRows || !overviewRows.length) {
    overviewPane.innerHTML = '<div class="empty-canvas">No fields returned.</div>';
  } else {
    const table = document.createElement('table');
    table.className = 'field-table';
    overviewRows.forEach(([label, value]) => {
      const tr = document.createElement('tr');
      tr.innerHTML = '<td class="label"></td><td class="value"></td>';
      tr.children[0].textContent = label;
      tr.children[1].textContent = value;
      table.appendChild(tr);
    });
    overviewPane.appendChild(table);
  }

  const lineItemsPane = document.createElement('div');
  lineItemsPane.style.display = 'none';
  lineItemsPane.appendChild(buildLineItemsPane(lineItems));

  const rawPane = document.createElement('pre');
  rawPane.className = 'raw-json-pane';
  rawPane.textContent = JSON.stringify(rawData, null, 2);
  rawPane.style.display = 'none';

  body.appendChild(overviewPane);
  body.appendChild(lineItemsPane);
  body.appendChild(rawPane);

  const panes = { overview: overviewPane, lineItems: lineItemsPane, raw: rawPane };
  const tabs = { overview: overviewTab, lineItems: lineItemsTab, raw: rawTab };

  function showTab(key) {
    Object.keys(panes).forEach((k) => {
      panes[k].style.display = k === key ? '' : 'none';
      tabs[k].classList.toggle('active', k === key);
    });
  }
  overviewTab.onclick = () => showTab('overview');
  lineItemsTab.onclick = () => showTab('lineItems');
  rawTab.onclick = () => showTab('raw');
}

async function fetchJson(url, opts) {
  const resp = await fetch(url, opts);
  return resp.json();
}

function renderNoteCards(container, notes, onEdit, onDelete) {
  container.innerHTML = '';
  if (!notes || !notes.length) {
    container.innerHTML = '<div class="empty-canvas" style="padding:6px 0;">No notes yet.</div>';
    return;
  }
  notes.slice().reverse().forEach((note) => {
    const card = document.createElement('div');
    card.className = 'note-card';
    const meta = document.createElement('div');
    meta.className = 'note-meta';
    meta.textContent = new Date(note.updated_at).toLocaleString();

    const text = document.createElement('div');
    text.className = 'note-text';
    text.textContent = note.text;

    // Inline edit box instead of window.prompt() -- prompt()/confirm()
    // dialogs are unreliable (often silently blocked or no-op) inside
    // embedded/desktop browser shells, which is the likely cause of
    // "Edit does nothing" while Delete (a plain confirm()) still worked.
    const editArea = document.createElement('textarea');
    editArea.className = 'note-edit-textarea';
    editArea.value = note.text;
    editArea.rows = 2;
    editArea.style.display = 'none';

    const actions = document.createElement('div');
    actions.className = 'note-actions';
    const editLink = document.createElement('span');
    editLink.textContent = 'Edit';
    const saveLink = document.createElement('span');
    saveLink.textContent = 'Save';
    saveLink.style.display = 'none';
    const cancelLink = document.createElement('span');
    cancelLink.textContent = 'Cancel';
    cancelLink.style.display = 'none';
    const deleteLink = document.createElement('span');
    deleteLink.textContent = 'Delete';

    function enterEditMode() {
      text.style.display = 'none';
      editArea.style.display = '';
      editLink.style.display = 'none';
      deleteLink.style.display = 'none';
      saveLink.style.display = '';
      cancelLink.style.display = '';
      editArea.focus();
    }
    function exitEditMode() {
      text.style.display = '';
      editArea.style.display = 'none';
      editLink.style.display = '';
      deleteLink.style.display = '';
      saveLink.style.display = 'none';
      cancelLink.style.display = 'none';
    }

    editLink.onclick = enterEditMode;
    cancelLink.onclick = () => {
      editArea.value = note.text;
      exitEditMode();
    };
    saveLink.onclick = () => {
      const updated = editArea.value.trim();
      if (!updated) return;
      onEdit(note.id, updated);
    };
    deleteLink.onclick = () => {
      if (confirm('Delete this note?')) onDelete(note.id);
    };

    actions.appendChild(editLink);
    actions.appendChild(saveLink);
    actions.appendChild(cancelLink);
    actions.appendChild(deleteLink);
    card.appendChild(meta);
    card.appendChild(text);
    card.appendChild(editArea);
    card.appendChild(actions);
    container.appendChild(card);
  });
}

// Shared across every document panel type (CW/SP/SR/REQ/PO) -- smart tags
// are read-only chips computed server-side from the record's own data
// (Status/expiration, see matcher.compute_smart_tags); custom tags are
// user-authored labels stored locally (storage.py) and can be added or
// removed here. Notes are collapsed by default so a document with none
// doesn't take up canvas space.
function buildTagsNotesPane(docId, tags, smartTags) {
  const container = document.createElement('div');
  container.className = 'tags-notes-pane';

  const tagsRow = document.createElement('div');
  tagsRow.className = 'tags-row';

  (smartTags || []).forEach((t) => {
    const chip = document.createElement('span');
    chip.className = 'tag-chip tag-chip-smart';
    chip.textContent = t;
    tagsRow.appendChild(chip);
  });

  const customTagsHolder = document.createElement('span');
  function renderCustomTags(list) {
    customTagsHolder.innerHTML = '';
    (list || []).forEach((t) => {
      const chip = document.createElement('span');
      chip.className = 'tag-chip tag-chip-custom';
      const label = document.createElement('span');
      label.textContent = '#' + t;
      const remove = document.createElement('span');
      remove.className = 'tag-remove';
      remove.textContent = '×';
      remove.onclick = async () => {
        const data = await fetchJson(`/api/tags/${encodeURIComponent(docId)}/${encodeURIComponent(t)}`, { method: 'DELETE' });
        renderCustomTags(data.tags);
      };
      chip.appendChild(label);
      chip.appendChild(remove);
      customTagsHolder.appendChild(chip);
    });
  }
  renderCustomTags(tags);
  tagsRow.appendChild(customTagsHolder);
  // The `tags` passed in can be a STALE snapshot -- reopening a document
  // via a Recents click replays that turn's originally-stored result
  // object rather than re-fetching live, so a tag added after that
  // snapshot was taken would otherwise appear to vanish on revisit even
  // though it's still saved. Refreshing from the server on mount closes
  // that gap without needing to touch the replay mechanism itself.
  fetchJson(`/api/tags/${encodeURIComponent(docId)}`).then((data) => renderCustomTags(data.tags)).catch(() => {});

  const addTagBtn = document.createElement('span');
  addTagBtn.className = 'tag-add-btn';
  addTagBtn.textContent = '+ Add Tag';
  addTagBtn.onclick = async () => {
    const val = prompt('Tag name (e.g. Urgent):');
    if (!val || !val.trim()) return;
    const data = await fetchJson(`/api/tags/${encodeURIComponent(docId)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ tag: val }),
    });
    renderCustomTags(data.tags);
  };
  tagsRow.appendChild(addTagBtn);
  container.appendChild(tagsRow);

  const notesToggle = document.createElement('div');
  notesToggle.className = 'raw-json-toggle-link';
  notesToggle.textContent = 'Show Notes';
  const notesBody = document.createElement('div');
  notesBody.className = 'notes-list';
  notesBody.style.display = 'none';
  const addNoteRow = document.createElement('div');
  addNoteRow.className = 'note-add-row';
  addNoteRow.style.display = 'none';

  async function loadNotes() {
    const data = await fetchJson(`/api/notes/${encodeURIComponent(docId)}`);
    renderNoteCards(notesBody, data.notes, async (noteId, text) => {
      await fetchJson(`/api/notes/${encodeURIComponent(docId)}/${noteId}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }),
      });
      loadNotes();
    }, async (noteId) => {
      await fetchJson(`/api/notes/${encodeURIComponent(docId)}/${noteId}`, { method: 'DELETE' });
      loadNotes();
    });
  }

  notesToggle.onclick = () => {
    const showing = notesBody.style.display !== 'none';
    notesBody.style.display = showing ? 'none' : '';
    addNoteRow.style.display = showing ? 'none' : '';
    notesToggle.textContent = showing ? 'Show Notes' : 'Hide Notes';
    if (!showing) loadNotes();
  };

  const textarea = document.createElement('textarea');
  textarea.rows = 2;
  textarea.placeholder = 'Write a note...';
  const addBtn = document.createElement('button');
  addBtn.textContent = 'Add Note';
  addBtn.onclick = async () => {
    if (!textarea.value.trim()) return;
    await fetchJson(`/api/notes/${encodeURIComponent(docId)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text: textarea.value }),
    });
    textarea.value = '';
    loadNotes();
  };
  addNoteRow.appendChild(textarea);
  addNoteRow.appendChild(addBtn);

  container.appendChild(notesToggle);
  container.appendChild(notesBody);
  container.appendChild(addNoteRow);

  return container;
}

async function openGeneralNotes() {
  const overlay = document.getElementById('general-notes-overlay');
  overlay.style.display = 'flex';
  await loadGeneralNotes();
}

function closeGeneralNotes() {
  document.getElementById('general-notes-overlay').style.display = 'none';
}

async function loadGeneralNotes() {
  const container = document.getElementById('general-notes-content');
  const data = await fetchJson('/api/notes/general');
  renderNoteCards(container, data.notes, async (noteId, text) => {
    await fetchJson(`/api/notes/general/${noteId}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }),
    });
    loadGeneralNotes();
  }, async (noteId) => {
    await fetchJson(`/api/notes/general/${noteId}`, { method: 'DELETE' });
    loadGeneralNotes();
  });
}

async function submitGeneralNote() {
  const input = document.getElementById('general-note-input');
  if (!input.value.trim()) return;
  await fetchJson('/api/notes/general', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text: input.value }),
  });
  input.value = '';
  loadGeneralNotes();
}

function renderResult(result) {
  if (result.error) {
    addBubble(result.error, 'assistant');
    return;
  }
  if (result.type === 'pending') {
    const bubble = addPendingBubble(result.text || 'Working on it');
    pollReqScanJob(result.job_id, bubble);
    return;
  }
  if (result.type === 'panel') {
    renderPanel(result.title, result.rows, result.doc_id, result.tags, result.smart_tags);
    addBubble(`Opened ${result.title} in the panel \u2192`, 'assistant');
  } else if (result.type === 'sectioned_panel') {
    renderSectionedPanel(result.title, result.sections, result.raw_data, result.task_rows,
      result.predecessor_name, result.predecessor_id, result.link_label, result.team_rows, result.doc_id,
      result.tags, result.smart_tags, result.document_rows, result.tasks_unavailable);
    addBubble(`Opened ${result.title} in the panel \u2192`, 'assistant');
  } else if (result.type === 'requisition_panel') {
    renderRequisitionPanel(result.title, result.sections, result.line_items, result.approval_flow,
      result.history_rows, result.order_rows, result.receipt_rows, result.raw_data, result.doc_id,
      result.tags, result.smart_tags);
    addBubble(`Opened ${result.title} in the panel →`, 'assistant');
  } else if (result.type === 'po_panel') {
    renderPoPanel(result.title, result.overview_rows, result.line_items, result.raw_data, result.doc_id,
      result.tags, result.smart_tags, result.predecessor_id, result.link_label);
    addBubble(`Opened ${result.title} in the panel →`, 'assistant');
  } else if (result.type === 'tasks_panel') {
    renderTasksPanel(result.title, result.rows, result.raw_tasks);
    addBubble(`Opened ${result.title} in the panel \u2192`, 'assistant');
  } else if (result.type === 'disambiguation') {
    addDisambiguation(result.prompt, result.options);
  } else if (result.type === 'creator_results') {
    addCreatorResults(result.intro, result.options);
  } else {
    addBubble(result.text, 'assistant');
  }
}

async function submitText(text) {
  if (!text || !text.trim()) return;
  addBubble(text, 'user');
  const fetchingBubble = addFetching();

  let result;
  try {
    const resp = await fetch('/api/message', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
    if (!resp.ok) {
      fetchingBubble.remove();
      addBubble(`Server returned an error (${resp.status}). Check the Logs panel for details.`, 'assistant');
      return;
    }
    result = await resp.json();
  } catch (e) {
    fetchingBubble.remove();
    addBubble('Could not reach the server -- is it still running?', 'assistant');
    return;
  }

  fetchingBubble.remove();
  renderResult(result);
  loadSidebarRecents();
}

async function replayHistory() {
  try {
    const resp = await fetch('/api/history');
    const data = await resp.json();
    currentConversationId = data.conversation_id || currentConversationId;
    if (data.module) {
      setActiveModule(data.module);
      renderQuickActionsBar(data.module);
    }
    (data.history || []).forEach((turn) => {
      addBubble(turn.user_text, 'user');
      renderResult(turn.result);
    });
  } catch (e) {
    // If history can't be loaded, just start with an empty conversation --
    // not a fatal error, the user can keep chatting either way.
  }
}

async function logOut() {
  await fetch('/api/logout', { method: 'POST' });
  window.location.href = '/login';
}

async function clearChat() {
  await fetch('/api/clear', { method: 'POST' });
  currentConversationId = null;
  document.getElementById('chat-log').innerHTML = '';
  document.getElementById('quick-actions-bar').innerHTML = '';
  setActiveModule(null);
  document.getElementById('canvas-title').textContent = 'No document open';
  document.getElementById('canvas-body').innerHTML = '<div class="empty-canvas">Look up a document to see its details here.</div>';
  setCanvasExport(null);
  loadSidebarRecents();
}

function sendMessage() {
  const input = document.getElementById('chat-input');
  const text = input.value;
  input.value = '';
  submitText(text);
}

async function openLogs() {
  const overlay = document.getElementById('logs-overlay');
  const content = document.getElementById('logs-content');
  overlay.style.display = 'flex';
  content.textContent = 'Loading...';
  try {
    const resp = await fetch('/api/logs');
    const data = await resp.json();
    content.textContent = data.lines.length ? data.lines.join('\n') : '(no log lines yet)';
    content.scrollTop = content.scrollHeight;
  } catch (e) {
    content.textContent = 'Could not load logs -- is the server still running?';
  }
}

function closeLogs() {
  document.getElementById('logs-overlay').style.display = 'none';
}

// Sidebar preset tags -- clickable equivalents of "My Requisitions" style
// chat commands. Nested directly under each module's own nav item
// (collapsed by default, one expanded at a time) rather than a separate
// flat "Tags" section further down -- moved there 2026-07-26 since a
// standalone section grows without bound as more tags get added, while
// nesting keeps only the currently-selected module's tags visible at
// once. Each click posts to /api/tag_search and routes the result through
// the exact same renderResult() dispatch used for typed chat commands, so
// a returned list of documents (creator_results) is clickable straight
// into the canvas panel exactly like every other search result.
async function loadTagsSidebar() {
  let data;
  try {
    data = await fetchJson('/api/tag_definitions');
  } catch (e) {
    return;
  }
  (data.groups || []).forEach((group) => {
    const container = document.getElementById(`module-tags-${group.module}`);
    if (!container) return;
    container.innerHTML = '';
    const row = document.createElement('div');
    row.className = 'tag-group-pills';
    group.tags.forEach((t) => {
      const pill = document.createElement('div');
      pill.className = 'sidebar-tag-pill';
      pill.textContent = t.label;
      pill.onclick = (e) => {
        e.stopPropagation(); // don't also toggle the module's tag panel closed
        runTagSearch(t.key, t.label);
      };
      row.appendChild(pill);
    });
    container.appendChild(row);
  });
}

// Unconditionally shows one module's tags and hides every other module's --
// used whenever the active module changes for ANY reason (see
// setActiveModule), so the tags panel always reflects whichever module is
// truly active rather than only updating on an explicit sidebar click.
function showModuleTags(moduleKey) {
  document.querySelectorAll('.nav-module-tags').forEach((el) => {
    el.style.display = (el.dataset.module === moduleKey) ? '' : 'none';
  });
}

// Click-to-toggle version, used only by the sidebar nav item's own click
// handler: clicking the SAME module again collapses its tags (a way to
// manually tidy up the sidebar), clicking a different one expands that one.
function toggleModuleTags(moduleKey) {
  const el = document.querySelector(`.nav-module-tags[data-module="${moduleKey}"]`);
  const wasOpen = el && el.style.display !== 'none';
  if (wasOpen) {
    document.querySelectorAll('.nav-module-tags').forEach((e) => { e.style.display = 'none'; });
  } else {
    showModuleTags(moduleKey);
  }
}

function selectModuleNav(moduleKey) {
  switchModule(moduleKey);
  toggleModuleTags(moduleKey);
}

async function runTagSearch(tagKey, label) {
  addBubble(label, 'user');
  const fetchingBubble = addFetching();
  let result;
  try {
    result = await fetchJson('/api/tag_search', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ tag: tagKey }),
    });
  } catch (e) {
    fetchingBubble.remove();
    addBubble('Could not reach the server -- is it still running?', 'assistant');
    return;
  }
  fetchingBubble.remove();
  renderResult(result);
  loadSidebarRecents();
}

document.getElementById('chat-input').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') sendMessage();
});

window.addEventListener('DOMContentLoaded', async () => {
  const params = new URLSearchParams(window.location.search);
  const convId = params.get('conversation_id');
  if (convId) {
    await fetch('/api/switch_conversation', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation_id: convId }),
    });
  }
  await replayHistory();
  await loadSidebarRecents();
  loadTagsSidebar();
  const moduleKey = params.get('module');
  if (moduleKey) {
    switchModule(moduleKey);
  }
  const submitQ = params.get('q');
  const exampleQ = params.get('example');
  if (submitQ) {
    submitText(submitQ);
  } else if (exampleQ) {
    const input = document.getElementById('chat-input');
    input.value = exampleQ;
    input.focus();
    input.setSelectionRange(exampleQ.length, exampleQ.length);
  }
});
