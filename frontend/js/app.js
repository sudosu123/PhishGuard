/**
 * PhishGuard - Frontend application logic
 *
 * Responsibilities:
 * - Render the chat UI (user + assistant messages)
 * - Send messages to the FastAPI backend
 * - Stream assistant responses via Server-Sent Events (SSE)
 * - Show deterministic link-inspection findings and safety notices
 * - Load / switch / delete chats saved in SQLite on the backend
 * - Handle errors, loading state, copy, report download, and clear-chat actions
 */

(() => {
  'use strict';

  // -----------------------------
  // Configuration
  // -----------------------------
  const CONFIG = {
    // When served by FastAPI (recommended), same-origin "" works.
    // When opening index.html directly, fall back to localhost:8000.
    apiBaseUrl: resolveApiBaseUrl(),
    chatEndpoint: '/chat',
    clearEndpoint: '/clear',
    chatsEndpoint: '/chats',
    healthEndpoint: '/health',
    maxMessageLength: 4000,
    // How many messages to keep in the client-side history payload.
    // The backend also enforces its own limit.
    maxHistoryMessages: 20,
  };

  function resolveApiBaseUrl() {
    // Allow an explicit override if someone sets window.API_BASE_URL.
    if (typeof window.API_BASE_URL === 'string' && window.API_BASE_URL.trim()) {
      return window.API_BASE_URL.trim().replace(/\/+$/, '');
    }
    const origin = window.location.origin;
    // If opened as a file, origin is "null" or "file://"
    if (!origin || origin === 'null' || window.location.protocol === 'file:') {
      return 'http://127.0.0.1:8000';
    }
    // If served from another dev server (e.g. Live Server :5500), point to backend.
    const port = window.location.port;
    if (port && port !== '8000') {
      return `${window.location.protocol}//${window.location.hostname}:8000`;
    }
    return ''; // same origin
  }

  // -----------------------------
  // State
  // -----------------------------
  const state = {
    messages: [], // { role: 'user'|'assistant', content: string }
    chats: [],    // { id, title, created_at, updated_at }
    isGenerating: false,
    abortController: null,
    sessionId: createChatId(),
    provider: loadProviderPreference(),
  };

  function loadProviderPreference() {
    try {
      const saved = localStorage.getItem('phishguard_provider') || localStorage.getItem('luma_provider');
      if (saved === 'auto' || saved === 'freeai' || saved === 'gemini') return saved;
    } catch (_e) {
      // ignore storage errors
    }
    return 'auto';
  }

  function saveProviderPreference(provider) {
    try {
      localStorage.setItem('phishguard_provider', provider);
    } catch (_e) {
      // ignore storage errors
    }
  }

  function createChatId() {
    // Simple unique id for a chat. Not security-sensitive.
    const rand = Math.random().toString(36).slice(2, 10);
    return `c_${Date.now().toString(36)}_${rand}`;
  }

  // -----------------------------
  // DOM elements
  // -----------------------------
  const els = {
    messages: document.getElementById('messages'),
    chatArea: document.getElementById('chatArea'),
    welcome: document.getElementById('welcomeScreen'),
    form: document.getElementById('chatForm'),
    input: document.getElementById('messageInput'),
    sendBtn: document.getElementById('sendBtn'),
    clearBtn: document.getElementById('clearChatBtn'),
    newChatBtn: document.getElementById('newChatBtn'),
    charCount: document.getElementById('charCountNum'),
    charCountWrap: document.getElementById('charCount'),
    statusDot: document.getElementById('statusDot'),
    statusText: document.getElementById('statusText'),
    sidebar: document.getElementById('sidebar'),
    sidebarOverlay: document.getElementById('sidebarOverlay'),
    mobileMenuBtn: document.getElementById('mobileMenuBtn'),
    sidebarCloseBtn: document.getElementById('sidebarCloseBtn'),
    suggestions: document.getElementById('suggestions'),
    chatList: document.getElementById('chatList'),
    providerSwitch: document.getElementById('providerSwitch'),
  };

  // -----------------------------
  // Markdown setup
  // -----------------------------
  function configureMarkdown() {
    if (typeof marked === 'undefined') return;
    marked.setOptions({
      gfm: true,
      breaks: true, // single newlines become <br> (friendlier for chat)
      headerIds: false,
      mangle: false,
    });
  }

  function renderMarkdown(text) {
    const raw = text || '';
    if (typeof marked === 'undefined' || typeof DOMPurify === 'undefined') {
      // Fallback: plain text with line breaks escaped.
      return escapeHtml(raw).replace(/\n/g, '<br>');
    }
    const html = marked.parse(raw);
    return DOMPurify.sanitize(html, { USE_PROFILES: { html: true } });
  }

  function renderMath(el) {
    // Render LaTeX math inside the given element.
    // This runs after Markdown + DOMPurify so we keep sanitization intact.
    if (!el || typeof renderMathInElement !== 'function') return;
    try {
      renderMathInElement(el, {
        delimiters: [
          { left: '$$', right: '$$', display: true },
          { left: '\\[', right: '\\]', display: true },
          { left: '$', right: '$', display: false },
          { left: '\\(', right: '\\)', display: false }
        ],
        throwOnError: false,
        ignoredTags: ['script', 'noscript', 'style', 'textarea', 'pre', 'code', 'option'],
      });
    } catch (_err) {
      // Never break chat rendering because of a math formatting issue.
    }
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  // -----------------------------
  // UI helpers
  // -----------------------------
  function scrollToBottom({ smooth = false } = {}) {
    // Scroll the chat area container (not the whole window).
    const el = els.chatArea;
    const behavior = smooth ? 'smooth' : 'auto';
    // Use requestAnimationFrame to ensure layout has settled.
    requestAnimationFrame(() => {
      el.scrollTo({ top: el.scrollHeight, behavior });
    });
  }

  function isNearBottom() {
    const el = els.chatArea;
    return el.scrollHeight - el.scrollTop - el.clientHeight < 120;
  }

  function setStatus(stateName, text) {
    els.statusDot.classList.remove('ok', 'error');
    if (stateName) els.statusDot.classList.add(stateName);
    els.statusText.textContent = text;
  }

  function setProvider(provider, { persist = true } = {}) {
    const next = ['auto', 'freeai', 'gemini'].includes(provider) ? provider : 'auto';
    state.provider = next;
    if (persist) saveProviderPreference(next);
    syncProviderButtons();
  }

  function syncProviderButtons(providerStatus) {
    if (!els.providerSwitch) return;
    const buttons = els.providerSwitch.querySelectorAll('.provider-btn[data-provider]');
    buttons.forEach((btn) => {
      const p = btn.getAttribute('data-provider');
      const isActive = p === state.provider;
      btn.classList.toggle('active', isActive);
      btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');

      // Optionally mark unavailable providers based on /health response.
      if (providerStatus && p !== 'auto') {
        const configured = !!(providerStatus[p] && providerStatus[p].configured);
        btn.disabled = !configured;
        btn.classList.toggle('unavailable', !configured);
        if (!configured) {
          btn.title = `${p === 'freeai' ? 'FreeAI' : 'Gemini'} is not configured (add API key in .env)`;
        } else {
          btn.title = p === 'freeai' ? 'Use FreeAI only' : 'Use Gemini only';
        }
      }
    });

    const autoBtn = els.providerSwitch.querySelector('[data-provider="auto"]');
    if (autoBtn && !autoBtn.title) {
      autoBtn.title = 'Auto: use FreeAI first, then Gemini fallback';
    }
  }

  function updateCharCount() {
    const len = els.input.value.length;
    els.charCount.textContent = String(len);
    els.charCountWrap.classList.toggle('near-limit', len > CONFIG.maxMessageLength * 0.8 && len <= CONFIG.maxMessageLength);
    els.charCountWrap.classList.toggle('at-limit', len >= CONFIG.maxMessageLength);
  }

  function autoResizeTextarea() {
    const ta = els.input;
    ta.style.height = 'auto';
    const max = 220; // matches CSS max-height
    const next = Math.min(ta.scrollHeight, max);
    ta.style.height = next + 'px';
    ta.style.overflowY = ta.scrollHeight > max ? 'auto' : 'hidden';
  }

  function updateSendButton() {
    const hasText = els.input.value.trim().length > 0;
    if (state.isGenerating) {
      els.sendBtn.disabled = false;
      els.sendBtn.classList.add('is-stop');
      els.sendBtn.setAttribute('aria-label', 'Stop generating');
      els.sendBtn.title = 'Stop generating';
    } else {
      els.sendBtn.classList.remove('is-stop');
      els.sendBtn.disabled = !hasText;
      els.sendBtn.setAttribute('aria-label', 'Send message');
      els.sendBtn.title = 'Send message';
    }
  }

  function setGenerating(isGenerating) {
    state.isGenerating = isGenerating;
    els.input.disabled = isGenerating; // keep it simple: disable while streaming
    updateSendButton();
    if (!isGenerating) {
      els.input.disabled = false;
      els.input.focus({ preventScroll: true });
      updateSendButton();
    }
  }

  function hideWelcome() {
    if (els.welcome && !els.welcome.classList.contains('hidden')) {
      els.welcome.classList.add('hidden');
    }
  }

  function showWelcomeIfEmpty() {
    if (state.messages.length === 0 && els.welcome) {
      els.welcome.classList.remove('hidden');
    }
  }

  function titleFromMessages() {
    const firstUser = state.messages.find((m) => m.role === 'user');
    if (!firstUser) return 'New conversation';
    const trimmed = firstUser.content.trim().replace(/\s+/g, ' ');
    return trimmed.length > 60 ? trimmed.slice(0, 60) + '...' : trimmed;
  }

  // -----------------------------
  // Sidebar chat list (SQLite-backed)
  // -----------------------------
  function renderChatList() {
    if (!els.chatList) return;
    els.chatList.innerHTML = '';

    if (!state.chats.length) {
      const empty = document.createElement('p');
      empty.className = 'chat-list-empty';
      empty.textContent = 'No saved chats yet';
      els.chatList.appendChild(empty);
      return;
    }

    state.chats.forEach((chat) => {
      const item = document.createElement('div');
      item.className = 'chat-history-item chat-list-item' + (chat.id === state.sessionId ? ' active' : '');
      item.dataset.chatId = chat.id;
      item.setAttribute('role', 'button');
      item.tabIndex = 0;
      item.title = chat.title || 'New conversation';

      item.innerHTML = `
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true">
          <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>
        </svg>
        <span class="chat-history-title"></span>
        <button type="button" class="chat-delete-btn" title="Delete chat" aria-label="Delete chat">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
            <path d="M18 6 6 18M6 6l12 12"/>
          </svg>
        </button>`;
      item.querySelector('.chat-history-title').textContent = chat.title || 'New conversation';
      els.chatList.appendChild(item);
    });
  }

  function updateChatTitleFromFirstMessage() {
    const chat = state.chats.find((c) => c.id === state.sessionId);
    if (chat) chat.title = titleFromMessages();
    renderChatList();
  }

  async function loadChats() {
    const res = await fetch(`${CONFIG.apiBaseUrl}${CONFIG.chatsEndpoint}`, {
      method: 'GET',
      headers: { 'Accept': 'application/json' },
    });
    if (!res.ok) throw new Error('Could not load chats');
    state.chats = await res.json();
    renderChatList();
  }

  async function createChatOnServer(chatId) {
    try {
      await fetch(`${CONFIG.apiBaseUrl}${CONFIG.chatsEndpoint}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: chatId, title: 'New conversation' }),
      });
    } catch (_e) {
      // Best effort; chat row is also created on the first message.
    }
  }

  async function selectChat(chatId) {
    if (state.isGenerating) stopGenerating();
    try {
      const res = await fetch(`${CONFIG.apiBaseUrl}${CONFIG.chatsEndpoint}/${encodeURIComponent(chatId)}`, {
        method: 'GET',
        headers: { 'Accept': 'application/json' },
      });
      if (!res.ok) throw new Error('Could not load chat');
      const data = await res.json();

      state.sessionId = chatId;
      state.messages = Array.isArray(data.messages)
        ? data.messages.map((m) => ({ role: m.role, content: m.content }))
        : [];

      els.messages.querySelectorAll('.message').forEach((n) => n.remove());
      state.messages.forEach((m) => {
        const el = createMessageElement(m.role, m.content);
        el.dataset.rawContent = m.content;
        els.messages.appendChild(el);
      });

      showWelcomeIfEmpty();
      renderChatList();
      scrollToBottom({ smooth: false });
      closeSidebar();
    } catch (err) {
      showErrorMessage(normalizeErrorMessage(err && err.message ? err.message : 'Could not open chat.'));
    }
  }

  async function startNewChat() {
    if (state.isGenerating) stopGenerating();
    state.sessionId = createChatId();
    state.messages = [];
    els.messages.querySelectorAll('.message').forEach((n) => n.remove());
    showWelcomeIfEmpty();
    els.input.value = '';
    autoResizeTextarea();
    updateCharCount();
    updateSendButton();
    renderChatList();
    scrollToBottom({ smooth: false });
    els.input.focus({ preventScroll: true });

    await createChatOnServer(state.sessionId);
    try { await loadChats(); } catch (_e) { /* ignore */ }
    closeSidebar();
  }

  async function clearActiveChat({ silent = false } = {}) {
    if (state.isGenerating) stopGenerating();
    if (!silent && state.messages.length > 0) {
      const confirmed = window.confirm('Clear this conversation? This cannot be undone.');
      if (!confirmed) return;
    }

    const chatId = state.sessionId;
    state.messages = [];
    els.messages.querySelectorAll('.message').forEach((n) => n.remove());
    showWelcomeIfEmpty();
    const chat = state.chats.find((c) => c.id === chatId);
    if (chat) chat.title = 'New conversation';
    renderChatList();
    els.input.value = '';
    autoResizeTextarea();
    updateCharCount();
    updateSendButton();
    scrollToBottom({ smooth: false });
    els.input.focus({ preventScroll: true });

    try {
      await fetch(`${CONFIG.apiBaseUrl}${CONFIG.clearEndpoint}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: chatId }),
      });
    } catch (_e) {
      // Ignore: local clear already succeeded.
    }
  }

  async function deleteChat(chatId) {
    if (!window.confirm('Delete this conversation permanently?')) return;
    try {
      const res = await fetch(`${CONFIG.apiBaseUrl}${CONFIG.chatsEndpoint}/${encodeURIComponent(chatId)}`, {
        method: 'DELETE',
      });
      if (!res.ok) throw new Error('Could not delete chat');
      state.chats = state.chats.filter((c) => c.id !== chatId);
      if (chatId === state.sessionId) {
        await startNewChat();
      } else {
        renderChatList();
      }
    } catch (err) {
      showErrorMessage(normalizeErrorMessage(err && err.message ? err.message : 'Could not delete chat.'));
    }
  }

  // -----------------------------
  // Message rendering
  // -----------------------------
  function createAvatar(role) {
    const avatar = document.createElement('div');
    avatar.className = `avatar ${role === 'user' ? 'avatar-user' : 'avatar-ai'}`;

    if (role === 'user') {
      avatar.innerHTML = `
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
          <path d="M20 21a8 8 0 0 0-16 0" stroke-linecap="round"/>
          <circle cx="12" cy="8" r="4"/>
        </svg>`;
      avatar.setAttribute('aria-hidden', 'true');
    } else {
      avatar.innerHTML = `
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
          <path d="M12 3l7 3v5c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6l7-3z" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/>
          <path d="m9 12 2 2 4-5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>`;
      avatar.setAttribute('aria-hidden', 'true');
    }
    return avatar;
  }

  function detectRiskLevel(text) {
    const t = String(text || '');
    // Matches "Risk Level: High", "Risk Level: **High**", "## Risk Level\nHigh", etc.
    const m = t.match(/Risk\s*Level\b[ \t]*[:–—-]?[ \t]*(?:\n[ \t]*)?[*_`~]{0,2}[ \t]*(High|Medium|Low)\b/i);
    return m ? m[1].toLowerCase() : null;
  }

  function applyRiskDecoration(article, text) {
    if (!article || !article.classList.contains('message-ai')) return;
    const level = detectRiskLevel(text);
    article.classList.remove('risk-high', 'risk-medium', 'risk-low');
    const meta = article.querySelector('.message-meta');
    const existing = meta ? meta.querySelector('.risk-badge') : null;
    if (existing) existing.remove();
    if (!level) return;
    article.classList.add(`risk-${level}`);
    if (meta) {
      const badge = document.createElement('span');
      badge.className = `risk-badge risk-badge-${level}`;
      badge.textContent = level === 'high' ? 'High risk' : level === 'medium' ? 'Medium risk' : 'Low risk';
      meta.appendChild(badge);
    }
  }

  function flagClass(flag) {
    // Color chips by severity based on the flag wording.
    if (/typosquat|impersonat|punycode|homograph|IP address|suspicious subdomain/i.test(flag)) {
      return 'flag-chip-danger';
    }
    return 'flag-chip-caution';
  }

  function addLinkReport(article, findings) {
    if (!article || !Array.isArray(findings) || !findings.length) return;
    const body = article.querySelector('.message-body');
    const bubble = article.querySelector('.message-bubble');
    if (!body || !bubble) return;

    const old = body.querySelector('.link-report');
    if (old) old.remove();

    const card = document.createElement('div');
    card.className = 'link-report';
    const flaggedCount = findings.filter((f) => Array.isArray(f.flags) && f.flags.length).length;

    const head = document.createElement('div');
    head.className = 'link-report-head';
    head.innerHTML = `
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
        <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/>
        <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>
      </svg>
      <span>Link Inspection</span>`;
    const summary = document.createElement('span');
    summary.className = 'link-report-summary';
    summary.textContent = flaggedCount
      ? `${flaggedCount} of ${findings.length} flagged`
      : 'No obvious URL red flags detected';
    head.appendChild(summary);
    card.appendChild(head);

    findings.forEach((item) => {
      const row = document.createElement('div');
      row.className = 'link-report-row';

      const urlEl = document.createElement('div');
      urlEl.className = 'link-report-url';
      urlEl.textContent = String(item.url || '');
      urlEl.title = String(item.url || '');
      row.appendChild(urlEl);

      const flags = Array.isArray(item.flags) ? item.flags : [];
      const chips = document.createElement('div');
      chips.className = 'link-report-flags';
      if (flags.length) {
        flags.forEach((flag) => {
          const chip = document.createElement('span');
          chip.className = `flag-chip ${flagClass(String(flag))}`;
          chip.textContent = String(flag);
          chips.appendChild(chip);
        });
      } else {
        const chip = document.createElement('span');
        chip.className = 'flag-chip flag-chip-safe';
        chip.textContent = 'No text-level flags';
        chips.appendChild(chip);
      }
      row.appendChild(chips);

      if (item.note) {
        const note = document.createElement('p');
        note.className = 'link-report-note';
        note.textContent = String(item.note);
        row.appendChild(note);
      }
      card.appendChild(row);
    });

    body.insertBefore(card, bubble);
  }

  function addSafetyNotice(article, text) {
    if (!article || !text) return;
    const body = article.querySelector('.message-body');
    const bubble = article.querySelector('.message-bubble');
    if (!body || !bubble) return;

    const old = body.querySelector('.safety-notice');
    if (old) old.remove();

    const notice = document.createElement('div');
    notice.className = 'safety-notice';
    notice.innerHTML = `
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
        <path d="M12 9v4M12 17h.01M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>
      </svg>
      <span></span>`;
    notice.querySelector('span').textContent = String(text);
    body.insertBefore(notice, bubble);
  }

  function createMessageElement(role, content, { streaming = false } = {}) {
    const article = document.createElement('article');
    article.className = `message ${role === 'user' ? 'message-user' : 'message-ai'}`;
    article.dataset.rawContent = content || '';

    const avatar = createAvatar(role);

    const body = document.createElement('div');
    body.className = 'message-body';

    const meta = document.createElement('div');
    meta.className = 'message-meta';
    const name = document.createElement('span');
    name.className = 'message-name';
    name.textContent = role === 'user' ? 'You' : 'PhishGuard';
    meta.appendChild(name);

    const bubble = document.createElement('div');
    bubble.className = 'message-bubble';

    if (role === 'assistant') {
      const md = document.createElement('div');
      md.className = 'md';
      if (streaming && !content) {
        md.innerHTML = '<div class="typing-indicator" aria-label="Assistant is typing"><span></span><span></span><span></span></div>';
      } else {
        md.innerHTML = renderMarkdown(content);
        renderMath(md);
      }
      bubble.appendChild(md);
    } else {
      bubble.textContent = content;
    }

    body.appendChild(meta);
    body.appendChild(bubble);

    // Actions (copy + download report) for assistant messages
    if (role === 'assistant') {
      const actions = document.createElement('div');
      actions.className = 'message-actions';

      const copyBtn = document.createElement('button');
      copyBtn.type = 'button';
      copyBtn.className = 'msg-action-btn copy-btn';
      copyBtn.innerHTML = `
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <rect x="9" y="9" width="13" height="13" rx="2"></rect>
          <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path>
        </svg>
        <span>Copy</span>`;
      copyBtn.addEventListener('click', () => copyMessageContent(article, copyBtn));
      actions.appendChild(copyBtn);

      const downloadBtn = document.createElement('button');
      downloadBtn.type = 'button';
      downloadBtn.className = 'msg-action-btn download-btn';
      downloadBtn.innerHTML = `
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M12 3v12m0 0 4-4m-4 4-4-4"/>
          <path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>
        </svg>
        <span>Report</span>`;
      downloadBtn.title = 'Download this analysis as a Markdown report';
      downloadBtn.addEventListener('click', () => downloadReport(article, downloadBtn));
      actions.appendChild(downloadBtn);

      body.appendChild(actions);
    }

    article.appendChild(avatar);
    article.appendChild(body);

    if (role === 'assistant' && content) {
      applyRiskDecoration(article, content);
    }

    return article;
  }

  function appendMessage(role, content, options = {}) {
    hideWelcome();
    const el = createMessageElement(role, content, options);
    els.messages.appendChild(el);
    scrollToBottom({ smooth: true });
    return el;
  }

  function updateAssistantMessage(article, content, { streaming = false } = {}) {
    const md = article.querySelector('.md');
    if (!md) return;
    if (streaming && !content) {
      md.innerHTML = '<div class="typing-indicator" aria-label="Assistant is typing"><span></span><span></span><span></span></div>';
      return;
    }
    md.innerHTML = renderMarkdown(content);
    renderMath(md);
    applyRiskDecoration(article, content);
  }

  function markAssistantMessageDone(article) {
    const actions = article.querySelector('.message-actions');
    if (actions) actions.classList.add('always-visible');
    // After a short delay, return to hover-only behavior to keep UI calm.
    setTimeout(() => {
      if (actions) actions.classList.remove('always-visible');
    }, 1500);
  }

  function showErrorMessage(message) {
    hideWelcome();
    const article = document.createElement('article');
    article.className = 'message message-ai message-error';

    const avatar = document.createElement('div');
    avatar.className = 'avatar avatar-ai';
    avatar.innerHTML = `
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
        <path d="M12 3l7 3v5c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6l7-3z" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/>
        <path d="m9 12 2 2 4-5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>`;

    const body = document.createElement('div');
    body.className = 'message-body';

    const meta = document.createElement('div');
    meta.className = 'message-meta';
    const name = document.createElement('span');
    name.className = 'message-name';
    name.textContent = 'PhishGuard';
    meta.appendChild(name);

    const bubble = document.createElement('div');
    bubble.className = 'message-bubble';
    bubble.innerHTML = `
      <p class="error-title">Something went wrong</p>
      <p>${escapeHtml(message)}</p>
    `;

    body.appendChild(meta);
    body.appendChild(bubble);
    article.appendChild(avatar);
    article.appendChild(body);
    els.messages.appendChild(article);
    scrollToBottom({ smooth: true });
  }

  async function copyMessageContent(article, button) {
    // Get the raw markdown/text we stored on the element.
    const raw = article.dataset.rawContent || '';
    const textToCopy = raw || article.querySelector('.md')?.innerText || '';
    if (!textToCopy) return;

    try {
      await navigator.clipboard.writeText(textToCopy);
      showCopiedState(button);
    } catch (_err) {
      // Fallback for older browsers / permission issues
      const ta = document.createElement('textarea');
      ta.value = textToCopy;
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand('copy');
        showCopiedState(button);
      } catch (_e) {
        // ignore
      }
      document.body.removeChild(ta);
    }
  }

  function showCopiedState(button) {
    const original = button.innerHTML;
    button.classList.add('copied');
    button.innerHTML = `
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M20 6 9 17l-5-5"/>
      </svg>
      <span>Copied</span>`;
    setTimeout(() => {
      button.classList.remove('copied');
      button.innerHTML = original;
    }, 1600);
  }

  function downloadReport(article, button) {
    const raw = (article.dataset.rawContent || article.querySelector('.md')?.innerText || '').trim();
    if (!raw) return;

    const now = new Date();
    const dateStamp = now.toISOString().slice(0, 10);
    const report = [
      '# PhishGuard Analysis Report',
      '',
      `Generated: ${now.toLocaleString()}`,
      '',
      '---',
      '',
      raw,
      '',
      '---',
      '',
      '## Official Reporting Resources',
      '- APWG (Anti-Phishing Working Group): reportphishing@apwg.org',
      '- FTC (US): https://reportfraud.ftc.gov',
      '- If a bank, email, or payment account may be affected, contact the provider through its official website/app or a known trusted phone number.',
      '',
      '_PhishGuard provides guidance, not a guarantee. Do not share passwords, OTPs, or PINs._',
      '',
    ].join('\n');

    try {
      const blob = new Blob([report], { type: 'text/markdown;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `phishguard-report-${dateStamp}.md`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      showCopiedState(button); // brief checkmark feedback
    } catch (_err) {
      showErrorMessage('Could not download the report in this browser.');
    }
  }

  // -----------------------------
  // Networking / streaming
  // -----------------------------
  async function checkHealth() {
    setStatus('', 'Checking connection...');
    try {
      const res = await fetch(`${CONFIG.apiBaseUrl}${CONFIG.healthEndpoint}`, {
        method: 'GET',
        headers: { 'Accept': 'application/json' },
      });
      if (!res.ok) throw new Error('Health check failed');
      const data = await res.json();
      if (data && data.status === 'ok') {
        if (data.api_key_configured === false) {
          setStatus('error', 'API key not configured');
          syncProviderButtons(data.providers || null);
          return;
        }

        const providers = data.providers || {};
        syncProviderButtons(providers);

        // If user selected a provider that is not configured, fall back to auto.
        if (state.provider !== 'auto') {
          const selected = providers[state.provider];
          if (selected && selected.configured === false) {
            setProvider('auto', { persist: true });
          }
        }

        const activeLabel = state.provider === 'auto'
          ? `Connected (Auto${data.provider ? `: ${data.provider}` : ''})`
          : `Connected (${state.provider})`;
        setStatus('ok', activeLabel);
      } else {
        setStatus('error', 'Backend not ready');
      }
    } catch (_err) {
      setStatus('error', 'Offline - start the backend');
    }
  }

  function buildHistoryPayload() {
    // Send the recent conversation (secrets are also redacted server-side).
    const trimmed = state.messages.slice(-CONFIG.maxHistoryMessages);
    return trimmed.map((m) => ({ role: m.role, content: m.content }));
  }

  async function sendMessage(userText) {
    const text = (userText || '').trim();
    if (!text || state.isGenerating) return;

    if (text.length > CONFIG.maxMessageLength) {
      showErrorMessage(`Your message is too long. Please keep it under ${CONFIG.maxMessageLength} characters.`);
      return;
    }

    // Add user message to UI + state
    appendMessage('user', text);
    state.messages.push({ role: 'user', content: text });
    updateChatTitleFromFirstMessage();

    // Reset composer
    els.input.value = '';
    autoResizeTextarea();
    updateCharCount();
    updateSendButton();

    // Create assistant placeholder
    const assistantArticle = appendMessage('assistant', '', { streaming: true });
    assistantArticle.dataset.rawContent = '';

    // Prepare streaming request
    setGenerating(true);
    state.abortController = new AbortController();

    let assistantText = '';
    let receivedAnyChunk = false;

    try {
      const response = await fetch(`${CONFIG.apiBaseUrl}${CONFIG.chatEndpoint}`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Accept': 'text/event-stream',
        },
        body: JSON.stringify({
          message: text,
          history: buildHistoryPayload().slice(0, -1), // history before this message; backend also accepts it
          session_id: state.sessionId,
          provider: state.provider,
        }),
        signal: state.abortController.signal,
      });

      if (!response.ok) {
        // Try to read a JSON error body.
        let errMsg = `Request failed (${response.status}).`;
        try {
          const errData = await response.json();
          if (errData && errData.error) errMsg = errData.error;
        } catch (_e) {
          // ignore parse errors
        }
        throw new Error(errMsg);
      }

      if (!response.body) {
        throw new Error('Streaming is not supported in this browser/response.');
      }

      await readSSEStream(response.body, (event) => {
        if (event.event === 'chunk') {
          const chunkText = event.data && typeof event.data.text === 'string' ? event.data.text : '';
          if (!chunkText) return;
          receivedAnyChunk = true;
          assistantText += chunkText;
          assistantArticle.dataset.rawContent = assistantText;
          // Update the markdown rendering progressively.
          updateAssistantMessage(assistantArticle, assistantText, { streaming: true });
          if (isNearBottom()) scrollToBottom({ smooth: false });
        } else if (event.event === 'link_report') {
          addLinkReport(assistantArticle, event.data && event.data.findings);
        } else if (event.event === 'notice') {
          addSafetyNotice(assistantArticle, event.data && event.data.message);
        } else if (event.event === 'error') {
          const msg = (event.data && event.data.message) || 'An error occurred while generating a response.';
          const err = new Error(msg);
          err.errorType = (event.data && event.data.type) || 'stream_error';
          throw err;
        } else if (event.event === 'done') {
          // no-op; we'll finalize after the stream ends
        } else if (event.event === 'meta') {
          // We already set the chat id locally; backend uses the same id.
        }
      });

      // Finalize
      if (!assistantText.trim()) {
        // If the model returned nothing, show a friendly, actionable error.
        assistantArticle.remove();
        showErrorMessage('The AI returned an empty response. Try again, or switch the provider (Auto/FreeAI/Gemini) above.');
      } else {
        updateAssistantMessage(assistantArticle, assistantText, { streaming: false });
        assistantArticle.dataset.rawContent = assistantText;
        markAssistantMessageDone(assistantArticle);
        state.messages.push({ role: 'assistant', content: assistantText });
        // Trim client-side memory to the configured limit.
        if (state.messages.length > CONFIG.maxHistoryMessages) {
          state.messages = state.messages.slice(-CONFIG.maxHistoryMessages);
        }
        updateChatTitleFromFirstMessage();
        try { await loadChats(); } catch (_e) { /* keep UI as-is */ }
      }
    } catch (err) {
      if (err && err.name === 'AbortError') {
        // User clicked stop. Keep whatever we have so far.
        if (assistantText.trim()) {
          assistantArticle.dataset.rawContent = assistantText + '\n\n_(Response stopped.)_';
          updateAssistantMessage(assistantArticle, assistantArticle.dataset.rawContent, { streaming: false });
          markAssistantMessageDone(assistantArticle);
          state.messages.push({ role: 'assistant', content: assistantArticle.dataset.rawContent });
        } else {
          // Nothing generated yet; remove the empty placeholder.
          assistantArticle.remove();
          showErrorMessage('Response stopped.');
        }
      } else {
        // Remove empty assistant placeholder and show the error.
        if (!receivedAnyChunk) {
          assistantArticle.remove();
        } else {
          // Keep partial text but append an inline error note.
          assistantArticle.dataset.rawContent = assistantText + '\n\n_(The response was interrupted.)_';
          updateAssistantMessage(assistantArticle, assistantArticle.dataset.rawContent, { streaming: false });
          state.messages.push({ role: 'assistant', content: assistantArticle.dataset.rawContent });
        }
        const message = (err && err.message) ? err.message : 'Something went wrong. Please try again.';
        showErrorMessage(normalizeErrorMessage(message));
      }
    } finally {
      setGenerating(false);
      state.abortController = null;
      scrollToBottom({ smooth: true });
    }
  }

  function normalizeErrorMessage(message) {
    const msg = String(message || '').trim();
    if (!msg) return 'Something went wrong. Please try again.';
    // Make a few common cases friendlier.
    if (msg.toLowerCase().includes('failed to fetch') || msg.toLowerCase().includes('networkerror')) {
      return 'Could not reach the server. Make sure the backend is running on http://127.0.0.1:8000.';
    }
    return msg;
  }

  /**
   * Read a Server-Sent Events (SSE) stream.
   * Calls onEvent({ event, data }) for each parsed event.
   */
  async function readSSEStream(body, onEvent) {
    const reader = body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      // SSE events are separated by a blank line (\n\n). Support \r\n too.
      let separatorIndex;
      while ((separatorIndex = findSseSeparator(buffer)) !== -1) {
        const sepLen = buffer.startsWith('\r\n\r\n', separatorIndex) ? 4 : 2;
        const rawEvent = buffer.slice(0, separatorIndex);
        buffer = buffer.slice(separatorIndex + sepLen);

        const parsed = parseSSEEvent(rawEvent);
        if (parsed) {
          onEvent(parsed);
        }
      }
    }

    // Flush any remaining buffered event (in case the server didn't end with a blank line)
    const trimmed = buffer.trim();
    if (trimmed) {
      const parsed = parseSSEEvent(trimmed);
      if (parsed) onEvent(parsed);
    }
  }

  function findSseSeparator(buffer) {
    const n = buffer.indexOf('\n\n');
    const r = buffer.indexOf('\r\n\r\n');
    if (n === -1) return r;
    if (r === -1) return n;
    return Math.min(n, r);
  }

  function parseSSEEvent(rawEvent) {
    // Parse lines like:
    // event: chunk
    // data: {...}
    const lines = rawEvent.split(/\r?\n/);
    let eventName = 'message';
    const dataLines = [];

    for (const line of lines) {
      if (!line) continue;
      if (line.startsWith(':')) continue; // comment
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trimStart());
      }
      // ignore id:, retry:, etc. (not needed here)
    }

    if (dataLines.length === 0) {
      // Some events might not carry data; ignore.
      return { event: eventName, data: null };
    }

    const dataStr = dataLines.join('\n');
    try {
      return { event: eventName, data: JSON.parse(dataStr) };
    } catch (_e) {
      // If it's not JSON, return raw string.
      return { event: eventName, data: { text: dataStr } };
    }
  }
  // -----------------------------
  // Actions
  // -----------------------------
  async function handleSubmit(e) {
    e.preventDefault();
    if (state.isGenerating) {
      // Treat submit as stop when generating.
      stopGenerating();
      return;
    }
    const text = els.input.value;
    await sendMessage(text);
  }

  function stopGenerating() {
    if (state.abortController) {
      state.abortController.abort();
    }
  }

  function handleSuggestionClick(e) {
    const btn = e.target.closest('.suggestion-card');
    if (!btn) return;
    const prompt = btn.getAttribute('data-prompt') || '';
    if (!prompt) return;
    els.input.value = prompt;
    autoResizeTextarea();
    updateCharCount();
    updateSendButton();
    // Send immediately for a snappy feel.
    sendMessage(prompt);
  }

  // -----------------------------
  // Sidebar (mobile)
  // -----------------------------
  function openSidebar() {
    els.sidebar.classList.add('open');
    els.sidebarOverlay.classList.add('visible');
  }
  function closeSidebar() {
    els.sidebar.classList.remove('open');
    els.sidebarOverlay.classList.remove('visible');
  }

  // -----------------------------
  // Event wiring
  // -----------------------------
  function bindEvents() {
    els.form.addEventListener('submit', handleSubmit);

    if (els.providerSwitch) {
      els.providerSwitch.addEventListener('click', (e) => {
        const btn = e.target.closest('.provider-btn[data-provider]');
        if (!btn || btn.disabled) return;
        const provider = btn.getAttribute('data-provider');
        setProvider(provider, { persist: true });
        // Refresh status label to reflect the chosen mode.
        checkHealth();
      });
      syncProviderButtons();
    }

    // Enter to send, Shift+Enter for newline.
    els.input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        // On mobile, allow newline by default to be safer; on desktop, send.
        const isMobile = window.matchMedia('(max-width: 680px)').matches;
        if (isMobile) return;
        e.preventDefault();
        if (!state.isGenerating && els.input.value.trim()) {
          els.form.requestSubmit();
        }
      }
    });

    els.input.addEventListener('input', () => {
      autoResizeTextarea();
      updateCharCount();
      updateSendButton();
    });

    // When generating, clicking the send button should stop.
    els.sendBtn.addEventListener('click', (e) => {
      if (state.isGenerating) {
        e.preventDefault();
        stopGenerating();
      }
    });

    els.clearBtn.addEventListener('click', () => clearActiveChat({ silent: false }));
    els.newChatBtn.addEventListener('click', () => startNewChat());

    // Saved chat list: click to open, click X to delete.
    if (els.chatList) {
      els.chatList.addEventListener('click', (e) => {
        const deleteBtn = e.target.closest('.chat-delete-btn');
        if (deleteBtn) {
          const item = deleteBtn.closest('.chat-list-item');
          if (item) deleteChat(item.dataset.chatId);
          return;
        }
        const item = e.target.closest('.chat-list-item');
        if (item && item.dataset.chatId && item.dataset.chatId !== state.sessionId) {
          selectChat(item.dataset.chatId);
        }
      });
      els.chatList.addEventListener('keydown', (e) => {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        const item = e.target.closest('.chat-list-item');
        if (!item || e.target.closest('.chat-delete-btn')) return;
        e.preventDefault();
        if (item.dataset.chatId && item.dataset.chatId !== state.sessionId) {
          selectChat(item.dataset.chatId);
        }
      });
    }

    // Suggestions
    if (els.suggestions) {
      els.suggestions.addEventListener('click', handleSuggestionClick);
    }

    // Mobile sidebar
    if (els.mobileMenuBtn) els.mobileMenuBtn.addEventListener('click', openSidebar);
    if (els.sidebarCloseBtn) els.sidebarCloseBtn.addEventListener('click', closeSidebar);
    if (els.sidebarOverlay) els.sidebarOverlay.addEventListener('click', closeSidebar);

    // Close sidebar on Escape
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        if (els.sidebar.classList.contains('open')) closeSidebar();
      }
    });

    // Keep the char count in sync on load (e.g. browser restores form state).
    window.addEventListener('load', () => {
      autoResizeTextarea();
      updateCharCount();
      updateSendButton();
    });
  }

  // -----------------------------
  // Init
  // -----------------------------
  async function initializeChats() {
    try {
      await loadChats();
      if (state.chats.length) {
        await selectChat(state.chats[0].id);
        return;
      }
    } catch (_e) {
      // Server may be offline; start a local chat anyway.
    }
    await startNewChat();
  }

  function init() {
    configureMarkdown();
    bindEvents();
    autoResizeTextarea();
    updateCharCount();
    updateSendButton();
    renderChatList();
    initializeChats();
    checkHealth();
    // Re-check health periodically (lightweight) so the status pill stays accurate.
    setInterval(checkHealth, 30000);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
