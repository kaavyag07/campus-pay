const state = {
  records: [],
  listings: [],
  myListings: [],
  adminListings: [],
  account: null,
  chatHistory: [{
    role: 'system',
    content: 'You are the Campus Pay assistant for SRM students. Prioritize India-first advice, use INR pricing, and prefer resale guidance based on OLX India, Quikr, and Facebook Marketplace in Chennai. If a price is only an estimate, say so clearly.',
  }],
  model: 'llama3.1-8b',
  photoBlob: null,
};

const authState = {
  pendingRegno: '',
  pendingPurpose: 'signup',
};

const rupeeFormatter = new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency: 'INR',
  maximumFractionDigits: 0,
});

function formatPrice(value) {
  return rupeeFormatter.format(Math.round(Number(value) || 0));
}

async function apiJson(url, options = {}) {
  const csrf = document.cookie.split('; ').find(row => row.startsWith('csrftoken='))?.split('=')[1];
  const method = (options.method || 'GET').toUpperCase();
  const response = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(method !== 'GET' && method !== 'HEAD' && csrf ? { 'X-CSRFToken': decodeURIComponent(csrf) } : {}), ...(options.headers || {}) },
    credentials: 'same-origin',
    ...options,
  });
  let data = {};
  try {
    data = await response.json();
  } catch {}
  return { ok: response.ok, status: response.status, data };
}

function csvParse(text) {
  const out = [];
  const lines = text.split(/\r?\n/).filter(Boolean);
  if (!lines.length) return out;
  const start = lines[0].toLowerCase().includes('category,') ? 1 : 0;
  for (let i = start; i < lines.length; i++) {
    const cols = [];
    let cur = '';
    let inQ = false;
    for (const c of lines[i]) {
      if (c === '"') inQ = !inQ;
      else if (c === ',' && !inQ) {
        cols.push(cur.trim().replace(/^\"|\"$/g, ''));
        cur = '';
      } else cur += c;
    }
    cols.push(cur.trim().replace(/^\"|\"$/g, ''));
    if (cols.length >= 5) out.push({
      category: cols[0],
      condition: cols[1],
      title: cols[2],
      price: Number(cols[3]),
      platform: cols[4],
    });
  }
  return out;
}

async function loadSampleData() {
  try {
    const res = await fetch('data/sample_listings.csv');
    state.records = csvParse(await res.text());
  } catch {
    state.records = [];
  }
}

function avg(list) {
  if (!list.length) return NaN;
  return list.reduce((sum, record) => sum + (record.price || 0), 0) / list.length;
}

function estimatePrice(category, condition, title, description) {
  const normalizedCategory = (category || '').toLowerCase();
  const normalizedCondition = (condition || '').toLowerCase();
  const matches = state.records.filter(
    record => record.category?.toLowerCase() === normalizedCategory &&
      record.condition?.toLowerCase() === normalizedCondition
  );
  let base = avg(matches);
  if (Number.isNaN(base)) base = avg(state.records.filter(record => record.category?.toLowerCase() === normalizedCategory));
  if (Number.isNaN(base)) base = 2500;

  const text = `${title || ''} ${description || ''}`.toLowerCase();
  if (text.includes('teak') || text.includes('sheesham') || text.includes('solid wood')) base *= 1.14;
  if (text.includes('engineered wood') || text.includes('ikea') || text.includes('hostel')) base *= 1.06;
  if (text.includes('scratches') || text.includes('worn') || text.includes('rust')) base *= 0.86;
  if (text.includes('broken') || text.includes('damage') || text.includes('repair')) base *= 0.72;
  return Math.max(500, Math.round(base));
}

function avgByCategory() {
  const totals = new Map();
  for (const record of state.records) {
    const key = record.category || 'unknown';
    const pair = totals.get(key) || [0, 0];
    pair[0] += record.price || 0;
    pair[1] += 1;
    totals.set(key, pair);
  }
  return [...totals.entries()].map(([key, [sum, count]]) => [key, sum / count]);
}

function avgByPlatform(category) {
  const totals = new Map();
  for (const record of state.records) {
    if (category && record.category?.toLowerCase() !== category.toLowerCase()) continue;
    const key = record.platform || 'unknown';
    const pair = totals.get(key) || [0, 0];
    pair[0] += record.price || 0;
    pair[1] += 1;
    totals.set(key, pair);
  }
  return [...totals.entries()].map(([key, [sum, count]]) => [key, sum / count]);
}

function localSearch(query) {
  const q = (query || '').toLowerCase();
  const out = [];
  for (const record of state.records) {
    const title = (record.title || '').toLowerCase();
    if (!q || title.includes(q) || q.includes((record.category || '').toLowerCase())) {
      out.push(`${record.category}: ${record.title} - ${formatPrice(record.price)} (${record.platform})`);
      if (out.length >= 6) break;
    }
  }
  if (!out.length) {
    out.push('No direct matches. Here are some India-market reference prices:');
    for (let i = 0; i < Math.min(5, state.records.length); i++) {
      const record = state.records[i];
      out.push(`${record.category}: ${record.title} - ${formatPrice(record.price)} (${record.platform})`);
    }
  }
  return out.join('\n');
}

async function callCerebras(messages, model) {
  try {
    const res = await apiJson('/api/chat', {
      method: 'POST',
      body: JSON.stringify({ messages, model: model || state.model }),
    });
    if (!res.ok) return { mode: 'Local', text: null };
    return { mode: 'AI', text: res.data.text || '' };
  } catch {
    return { mode: 'Local', text: null };
  }
}

function appendChat(role, text) {
  const area = document.getElementById('chat-area');
  const div = document.createElement('div');
  div.className = `msg ${role === 'user' ? 'me' : 'ai'}`;
  div.textContent = `${role === 'user' ? 'You' : 'AI'}: ${text}`;
  area.appendChild(div);
  area.scrollTop = area.scrollHeight;
}

function setMode(text) {
  document.getElementById('chat-mode').textContent = text;
}

function phoneDigits(phone) {
  return String(phone || '').replace(/\D+/g, '');
}

function normalizeIndianPhone(phone) {
  const digits = phoneDigits(phone);
  if (digits.length === 10) return `91${digits}`;
  if (digits.length === 12 && digits.startsWith('91')) return digits;
  return digits;
}

function openBuy(item) {
  const modal = document.getElementById('buy-modal');
  document.getElementById('buy-title').textContent = `Contact seller for: ${item.title}`;
  const phoneEl = document.getElementById('buy-phone');
  phoneEl.textContent = 'Loading seller contact...';
  document.getElementById('buy-call').removeAttribute('href');
  document.getElementById('buy-wh').removeAttribute('href');
  apiJson(`/api/listings/${encodeURIComponent(item.id)}/contact`).then(result => {
    if (!result.ok) { phoneEl.textContent = result.data?.error || 'Could not load seller contact.'; return; }
    const digits = normalizeIndianPhone(result.data.phone);
    const text = encodeURIComponent(`Hi! I am interested in "${item.title}" listed on Campus Pay.`);
    phoneEl.textContent = `Seller phone: ${result.data.phone}`;
    document.getElementById('buy-call').href = `tel:${digits}`;
    document.getElementById('buy-wh').href = `https://wa.me/${digits}?text=${text}`;
  });
  modal.classList.remove('hidden');
  document.getElementById('buy-close').onclick = () => modal.classList.add('hidden');
}

function roleLabel(role) {
  return role === 'admin' ? 'Admin' : 'Member';
}

function verifiedBadgeHtml(isVerified, compact = false) {
  if (!isVerified) return '';
  return `<span class="verified-badge${compact ? ' compact' : ''}">SRM Verified</span>`;
}

function statusLabel(status) {
  return status ? status.charAt(0).toUpperCase() + status.slice(1) : 'Unknown';
}

function escapeHtml(text) {
  return String(text || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function updateShell() {
  const account = state.account;
  const badge = document.getElementById('role-badge');
  const welcomeTitle = document.getElementById('welcome-title');
  const welcomeCopy = document.getElementById('welcome-copy');
  document.getElementById('buyer-panel').classList.toggle('hidden', !account);
  document.getElementById('seller-panel').classList.toggle('hidden', !account);
  document.getElementById('admin-panel').classList.toggle('hidden', !(account && account.role === 'admin'));

  if (!account) {
    badge.classList.add('hidden');
    return;
  }
  badge.classList.remove('hidden');
  badge.textContent = `${roleLabel(account.role)} dashboard`;
  welcomeTitle.innerHTML = `Welcome, ${escapeHtml(account.username || account.name)} ${verifiedBadgeHtml(account.is_email_verified, true)}`;
  if (account.role === 'admin') {
    welcomeCopy.textContent = 'You can review submitted items, approve clean listings, and reject suspicious or illegal items before they reach SRM buyers.';
  } else {
    welcomeCopy.textContent = 'Use one SRM account to browse approved listings, post your own items for review, and contact other SRM sellers safely.';
  }
}

function renderListings() {
  const wrap = document.getElementById('listings');
  wrap.innerHTML = '';
  if (!state.listings.length) {
    wrap.innerHTML = '<div class="panel muted">No approved listings yet. Once members post items and admins approve them, they will appear here.</div>';
    return;
  }
  for (const item of state.listings) {
    const card = document.createElement('div');
    card.className = 'card';
    const safePhoto = /^https:\/\//i.test(item.photo_url || '') ? item.photo_url : '';
    const imgHtml = safePhoto ? `<img src="${escapeHtml(safePhoto)}" alt="${escapeHtml(item.title)}">` : '<div class="cover">No photo</div>';
    card.innerHTML = `${imgHtml}
      <div class="body">
        <div class="meta">${escapeHtml(item.category)} | ${escapeHtml(item.condition)}</div>
        <div class="title" style="font-weight:700">${escapeHtml(item.title)}</div>
        <div class="seller-line">Seller: ${escapeHtml(item.seller.username || item.seller.name)} ${verifiedBadgeHtml(true, true)}</div>
        <div>${escapeHtml(item.description || 'No description added.')}</div>
        <div class="price">${formatPrice(item.estimated_price)}</div>
        <div class="buy"><button data-id="${item.id}" class="buy-btn">Buy</button></div>
      </div>`;
    wrap.appendChild(card);
  }
  wrap.querySelectorAll('.buy-btn').forEach(btn => btn.addEventListener('click', () => {
    const item = state.listings.find(entry => String(entry.id) === btn.dataset.id);
    if (item) openBuy(item);
  }));
}

function renderSellerListings() {
  const wrap = document.getElementById('seller-listings');
  wrap.innerHTML = '';
  if (!state.myListings.length) {
    wrap.innerHTML = '<div class="panel muted">You have not submitted any listings yet.</div>';
    return;
  }
  state.myListings.forEach(item => {
    const row = document.createElement('div');
    row.className = 'panel';
    row.innerHTML = `
      <div class="listing-row-head">
        <strong>${escapeHtml(item.title)}</strong>
        <span class="status-pill status-${escapeHtml(item.moderation_status)}">${statusLabel(item.moderation_status)}</span>
      </div>
      <div class="seller-line">Seller: ${escapeHtml(state.account.username || state.account.name)} ${verifiedBadgeHtml(state.account?.is_email_verified, true)}</div>
      <div class="muted">${escapeHtml(item.category)} | ${escapeHtml(item.condition)} | ${formatPrice(item.estimated_price)}</div>
      <div>${escapeHtml(item.description || 'No description provided.')}</div>
      ${item.flag_reason ? `<div class="alert-text">Flag reason: ${escapeHtml(item.flag_reason)}</div>` : ''}
      ${item.moderation_notes ? `<div class="muted">Admin notes: ${escapeHtml(item.moderation_notes)}</div>` : ''}
    `;
    wrap.appendChild(row);
  });
}

function renderAdminSummary() {
  const el = document.getElementById('admin-summary');
  const counts = { pending: 0, flagged: 0, approved: 0, rejected: 0 };
  state.adminListings.forEach(item => {
    counts[item.moderation_status] = (counts[item.moderation_status] || 0) + 1;
  });
  el.innerHTML = `
    <div class="stat-card"><strong>${counts.pending}</strong><span>Pending</span></div>
    <div class="stat-card"><strong>${counts.flagged}</strong><span>Flagged</span></div>
    <div class="stat-card"><strong>${counts.approved}</strong><span>Approved</span></div>
    <div class="stat-card"><strong>${counts.rejected}</strong><span>Rejected</span></div>
  `;
}

function renderAdminListings() {
  const wrap = document.getElementById('admin-listings');
  wrap.innerHTML = '';
  if (!state.adminListings.length) {
    wrap.innerHTML = '<div class="panel muted">No listings in the moderation queue.</div>';
    return;
  }
  state.adminListings.forEach(item => {
    const row = document.createElement('div');
    row.className = 'panel';
    row.innerHTML = `
      <div class="listing-row-head">
        <strong>${escapeHtml(item.title)}</strong>
        <span class="status-pill status-${escapeHtml(item.moderation_status)}">${statusLabel(item.moderation_status)}</span>
      </div>
      <div class="seller-line">Seller: ${escapeHtml(item.seller.username || item.seller.name)} (${escapeHtml(item.seller.regno)}) ${verifiedBadgeHtml(true, true)}</div>
      <div class="muted">${escapeHtml(item.category)} | ${escapeHtml(item.condition)} | ${formatPrice(item.estimated_price)}</div>
      <div>${escapeHtml(item.description || 'No description provided.')}</div>
      ${item.flag_reason ? `<div class="alert-text">Auto-flag: ${escapeHtml(item.flag_reason)}</div>` : ''}
      ${item.moderation_notes ? `<div class="muted">Notes: ${escapeHtml(item.moderation_notes)}</div>` : ''}
      <div class="actions">
        <button data-review="${item.id}" data-decision="approved">Approve</button>
        <button data-review="${item.id}" data-decision="flagged" class="secondary">Flag</button>
        <button data-review="${item.id}" data-decision="rejected" class="secondary">Reject</button>
      </div>
    `;
    wrap.appendChild(row);
  });
  wrap.querySelectorAll('[data-review]').forEach(btn => btn.addEventListener('click', async () => {
    const listingId = btn.dataset.review;
    const decision = btn.dataset.decision;
    const notes = window.prompt(`Optional admin note for ${decision}:`, '');
    const result = await apiJson(`/api/admin/listings/${listingId}/review`, {
      method: 'POST',
      body: JSON.stringify({ decision, notes: notes || '' }),
    });
    if (!result.ok) {
      setMarketMessage(result.data?.error || 'Could not update listing status.', 'error');
      return;
    }
    await refreshRoleData();
    setMarketMessage(`Listing ${decision} successfully.`, 'success');
  }));
}

function setMarketMessage(text, type = 'info') {
  const panel = document.getElementById('market-output');
  if (!panel) return;
  panel.textContent = text;
  panel.classList.remove('error', 'success');
  if (type === 'error' || type === 'success') panel.classList.add(type);
}

async function fetchPublicListings() {
  const result = await apiJson('/api/listings');
  if (result.ok) state.listings = result.data.listings || [];
  renderListings();
}

async function refreshRoleData() {
  await fetchPublicListings();
  if (!state.account) return;
  if (state.account.role === 'user' || state.account.role === 'seller' || state.account.role === 'admin') {
    const mine = await apiJson('/api/listings/mine');
    if (mine.ok) state.myListings = mine.data.listings || [];
    renderSellerListings();
  }
  if (state.account.role === 'admin') {
    const adminData = await apiJson('/api/admin/listings');
    if (adminData.ok) state.adminListings = adminData.data.listings || [];
    renderAdminSummary();
    renderAdminListings();
  }
}

function setupPhotoPreview() {
  const input = document.getElementById('photo');
  const preview = document.getElementById('photo-preview');
  input.addEventListener('change', () => {
    const file = input.files && input.files[0];
    if (!file) {
      preview.innerHTML = '';
      preview.classList.add('hidden');
      state.photoBlob = null;
      return;
    }
    const url = URL.createObjectURL(file);
    state.photoBlob = file;
    preview.innerHTML = `<img src="${url}" alt="preview">`;
    preview.classList.remove('hidden');
  });
}

function setupCamera() {
  const openBtn = document.getElementById('camera-btn');
  const modal = document.getElementById('camera-modal');
  const video = document.getElementById('camera-video');
  const capBtn = document.getElementById('camera-capture');
  const cancelBtn = document.getElementById('camera-cancel');
  let stream = null;

  async function openCam() {
    try {
      modal.classList.remove('hidden');
      stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      });
      video.srcObject = stream;
      await video.play();
    } catch {
      alert('Camera access failed. Please allow camera permissions or use file upload.');
      modal.classList.add('hidden');
    }
  }

  function stop() {
    try {
      if (stream) stream.getTracks().forEach(track => track.stop());
    } catch {}
    stream = null;
  }

  function close() {
    stop();
    modal.classList.add('hidden');
  }

  if (openBtn) openBtn.addEventListener('click', openCam);
  if (cancelBtn) cancelBtn.addEventListener('click', close);
  if (capBtn) capBtn.addEventListener('click', () => {
    try {
      const canvas = document.createElement('canvas');
      const width = video.videoWidth || 1280;
      const height = video.videoHeight || 720;
      canvas.width = width;
      canvas.height = height;
      const ctx = canvas.getContext('2d');
      ctx.drawImage(video, 0, 0, width, height);
      canvas.toBlob(blob => {
        if (blob) {
          state.photoBlob = blob;
          const url = URL.createObjectURL(blob);
          const preview = document.getElementById('photo-preview');
          preview.innerHTML = `<img src="${url}" alt="preview">`;
          preview.classList.remove('hidden');
        }
        close();
      }, 'image/jpeg', 0.92);
    } catch {
      close();
    }
  });
}

function setupListingForm() {
  document.getElementById('estimate-btn').addEventListener('click', () => {
    const category = document.getElementById('category').value;
    const condition = document.getElementById('condition').value;
    const title = document.getElementById('title').value;
    const description = document.getElementById('description').value;
    const estimate = estimatePrice(category, condition, title, description);
    const out = [];
    const low = Math.round(estimate * 0.9);
    const high = Math.round(estimate * 1.1);
    out.push(`Sample estimate range: ${formatPrice(low)} - ${formatPrice(high)}`);
    out.push('Prototype benchmark only: based on sample India-market listings, not live sold data or a guaranteed valuation.');
    const byPlatform = avgByPlatform(category).map(([name, value]) => `- ${name}: ${formatPrice(value)}`).join('\n');
    if (byPlatform) out.push('', 'By platform averages:', byPlatform);
    const byCategory = avgByCategory().map(([name, value]) => `- ${name}: ${formatPrice(value)}`).join('\n');
    if (byCategory) out.push('', 'Category averages:', byCategory);
    document.getElementById('estimate-output').textContent = out.join('\n');
  });

  document.getElementById('listing-form').addEventListener('submit', async event => {
    event.preventDefault();
    const title = document.getElementById('title').value.trim();
    const category = document.getElementById('category').value;
    const condition = document.getElementById('condition').value;
    const description = document.getElementById('description').value.trim();
    const phone = document.getElementById('seller-phone').value.trim();
    const estimatedPrice = estimatePrice(category, condition, title, description);
    // Browser blob URLs cannot be loaded by the server, so photos stay local until storage is added.
    const photoUrl = '';
    const result = await apiJson('/api/listings', {
      method: 'POST',
      body: JSON.stringify({
        title,
        category,
        condition,
        description,
        phone,
        estimated_price: estimatedPrice,
        photo_url: photoUrl,
      }),
    });
    if (!result.ok) {
      setMarketMessage(result.data?.error || 'Could not submit listing.', 'error');
      return;
    }
    event.target.reset();
    state.photoBlob = null;
    document.getElementById('photo-preview').innerHTML = '';
    document.getElementById('photo-preview').classList.add('hidden');
    setMarketMessage(result.data?.message || 'Listing submitted.', 'success');
    await refreshRoleData();
  });
}

function isValidEmail(email) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(email);
}

function isValidSrmEmail(email) {
  return /@(srmist\.edu\.in|srmap\.edu\.in)$/i.test(email);
}

function isValidRegNo(regno) {
  return /^RA[0-9A-Z]{6,}$/i.test((regno || '').trim());
}

function setupAuth() {
  const tabs = document.querySelectorAll('.a-tab');
  const bodies = document.querySelectorAll('.a-body');
  const auth = document.getElementById('auth');
  const main = document.getElementById('main');
  const logout = document.getElementById('logout-btn');
  const msgEl = document.getElementById('auth-msg');
  const otpForm = document.getElementById('otp-form');
  const otpInput = document.getElementById('signup-otp');
  const resendBtn = document.getElementById('resend-otp-btn');

  tabs.forEach(btn => btn.addEventListener('click', () => activateAuthTab(btn.dataset.tab)));

  function activateAuthTab(tabId) {
    tabs.forEach(tab => tab.classList.toggle('active', tab.dataset.tab === tabId));
    bodies.forEach(body => body.classList.toggle('active', body.id === tabId));
  }

  function showMain() {
    auth.classList.add('hidden');
    main.classList.remove('hidden');
    logout.classList.remove('hidden');
    if (msgEl) msgEl.classList.add('hidden');
    updateShell();
    refreshRoleData();
  }

  function showAuth() {
    auth.classList.remove('hidden');
    main.classList.add('hidden');
    logout.classList.add('hidden');
    state.account = null;
    updateShell();
  }

  function showOtpForm(show) {
    if (show) activateAuthTab('signup');
    otpForm.classList.toggle('hidden', !show);
  }

  function msg(text, type = 'error') {
    msgEl.textContent = text;
    msgEl.classList.remove('hidden', 'error', 'success');
    msgEl.classList.add(type);
  }

  function clearMsg() {
    msgEl.classList.add('hidden');
  }

  document.getElementById('signin-form').addEventListener('submit', async event => {
    event.preventDefault();
    clearMsg();
    const regEl = document.getElementById('signin-regno');
    const regno = regEl.value.trim().toUpperCase();
    const password = document.getElementById('signin-pass').value;
    if (!(regno && password)) return msg('Please enter your SRM registration number and password');
    if (!isValidRegNo(regno)) return msg('Use a valid SRM registration number starting with RA');
    const result = await apiJson('/api/auth/login', { method: 'POST', body: JSON.stringify({ regno, password }) });
    if (result.ok) {
      state.account = result.data.account;
      showOtpForm(false);
      showMain();
      return;
    }
    if (result.data?.requires_verification) {
      authState.pendingRegno = result.data.regno || regno;
      authState.pendingPurpose = result.data.purpose || 'signup';
      showOtpForm(true);
      msg(result.data.error || 'Email verification required before sign-in.');
      return;
    }
    msg(result.data?.error || 'Could not sign in.');
  });

  document.getElementById('signup-form').addEventListener('submit', async event => {
    event.preventDefault();
    clearMsg();
    const name = document.getElementById('signup-name').value.trim();
    const username = document.getElementById('signup-username').value.trim();
    const regno = document.getElementById('signup-regno').value.trim().toUpperCase();
    const email = document.getElementById('signup-email').value.trim();
    const password = document.getElementById('signup-pass').value;
    if (!(name && username && regno && email && password)) return msg('Please fill all fields');
    if (!isValidRegNo(regno)) return msg('Registration number must start with RA and include the remaining SRM identifier');
    if (!isValidEmail(email) || !isValidSrmEmail(email)) return msg('Use a valid SRM email ending in srmist.edu.in or srmap.edu.in');

    const result = await apiJson('/api/auth/signup', {
      method: 'POST',
      body: JSON.stringify({ name, username, regno, email, password }),
    });
    if (!result.ok) return msg(result.data?.error || 'Could not create account.');
    authState.pendingRegno = regno;
    authState.pendingPurpose = result.data?.purpose || 'signup';
    showOtpForm(true);
    msg(result.data?.message || `OTP sent to ${email}.`, 'success');
  });

  otpForm.addEventListener('submit', async event => {
    event.preventDefault();
    clearMsg();
    const otp = otpInput.value.trim();
    if (!authState.pendingRegno) return msg('Start signup or sign-in first so we know where to verify the OTP.');
    if (!/^\d{6}$/.test(otp)) return msg('Enter the 6-digit OTP sent to your SRM email.');
    const result = await apiJson('/api/auth/verify-otp', {
      method: 'POST',
      body: JSON.stringify({ regno: authState.pendingRegno, otp, purpose: authState.pendingPurpose }),
    });
    if (!result.ok) return msg(result.data?.error || 'OTP verification failed.');
    state.account = result.data.account;
    otpInput.value = '';
    showOtpForm(false);
    msg(result.data?.message || 'Email verified successfully.', 'success');
    showMain();
  });

  resendBtn.addEventListener('click', async () => {
    clearMsg();
    if (!authState.pendingRegno) return msg('Start signup first so we know which SRM email should receive the OTP.');
    const result = await apiJson('/api/auth/resend-otp', {
      method: 'POST',
      body: JSON.stringify({ regno: authState.pendingRegno, purpose: authState.pendingPurpose }),
    });
    if (!result.ok) return msg(result.data?.error || 'Could not resend OTP.');
    msg(result.data?.message || 'OTP resent successfully.', 'success');
  });

  logout.addEventListener('click', async () => {
    await apiJson('/api/auth/logout', { method: 'POST', body: JSON.stringify({}) });
    authState.pendingRegno = '';
    authState.pendingPurpose = 'signup';
    showOtpForm(false);
    showAuth();
  });

  async function restoreSession() {
    const result = await apiJson('/api/auth/session');
    if (result.ok && result.data?.authenticated) {
      state.account = result.data.account;
      showMain();
    } else {
      showAuth();
    }
  }

  restoreSession();
}

function setupChat() {
  async function send() {
    const input = document.getElementById('chat-text');
    const text = input.value.trim();
    if (!text) return;
    input.value = '';
    appendChat('user', text);
    state.chatHistory.push({ role: 'user', content: text });

    const area = document.getElementById('chat-area');
    const typing = document.createElement('div');
    typing.className = 'msg ai typing';
    typing.textContent = 'AI is typing...';
    area.appendChild(typing);
    area.scrollTop = area.scrollHeight;

    const res = await callCerebras(state.chatHistory, state.model);
    area.removeChild(typing);
    if (res.mode === 'AI' && res.text) {
      setMode(`Mode: AI | ${state.model}`);
      appendChat('assistant', res.text);
      state.chatHistory.push({ role: 'assistant', content: res.text });
    } else {
      setMode('Mode: Local | using SRM India sample marketplace prices');
      const fallback = localSearch(text);
      appendChat('assistant', fallback);
      state.chatHistory.push({ role: 'assistant', content: fallback });
    }
  }

  document.getElementById('chat-send').addEventListener('click', send);
  document.getElementById('chat-text').addEventListener('keydown', event => {
    if (event.key === 'Enter') send();
  });
  document.getElementById('quick-chips').addEventListener('click', event => {
    if (event.target.classList.contains('chip')) {
      document.getElementById('chat-text').value = event.target.textContent;
      send();
    }
  });
  const modelSelect = document.getElementById('model-select');
  modelSelect.value = state.model;
  modelSelect.addEventListener('change', () => {
    state.model = modelSelect.value;
  });
}

async function init() {
  setupPhotoPreview();
  setupCamera();
  setupListingForm();
  setupAuth();
  setupChat();
  await loadSampleData();
  await fetchPublicListings();
}

init();

