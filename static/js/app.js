// PyFediverse Frontend — AJAX + Tailwind + Twemoji
let token = localStorage.getItem('fedi_token') || '';
let currentUser = null;
let currentView = 'public';
let currentProfileUser = null;
let replyToPostId = null;
let uploadedMedia = [];
let authMode = 'login';
let reportTarget = { postId: null, userId: null };
let shareTargetId = null;
let feedState = { view: 'public', category: '', algoId: null, replies: 'exclude', offset: 0, loading: false, done: false };
let siteCategories = ['general', 'gaming', 'tech', 'music', 'art', 'news', 'sports', 'food', 'science', 'nsfw'];
let siteAlgorithms = [];
let instanceEmail = { ok: false, magic_link: false, require_verification: false };
const REPLY_FILTER_KEY = 'fedi_hide_replies';
const API_CACHE_PREFIX = 'pyfed:api:';
const API_CACHE_TTL = 60 * 1000;
const REVALIDATE_AFTER = 15 * 1000;
let localCacheDisabled = false;

const QUICK_EMOJIS = ['😀','😂','🥰','🥳','🤔','🔥','✨','🚀','🌐','💜','👍','🙌','🎉','👀','💯','☕','🌈','🐾'];

// --- Helpers ---
// Escapes for both text and attribute contexts. `div.innerHTML` alone leaves
// ' and " intact, so a display name like O'Brien used to break the surrounding
// onclick="...('O'Brien')" attribute and make the button unclickable.
function escapeHtml(str) {
  return String(str ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}
// Escape a value used INSIDE a JS string literal within an inline handler, e.g.
// onclick="openProfile('${jsStr(u.username)}')". escapeHtml alone is not enough:
// the browser decodes &#39; back to ' before the JS runs, so a name like
// O'Brien still terminated the string and killed the handler (the reported
// "comment button can't be opened" / dead compose buttons).
function jsStr(str) {
  const s = String(str ?? '');
  if (!/['"\\<>&\r\n]/.test(s)) return s;
  return s.replace(/\\/g, '\\\\').replace(/['"<>&\r\n]/g,
    c => ({ "'": "\\'", '"': '&quot;', '<': '\\u003c', '>': '\\u003e', '&': '&amp;', '\r': '', '\n': ' ' }[c]));
}

// --- Avatar helpers: clean initial badge fallback when an avatar is missing/failed ---
const AVATAR_COLORS = ['#6366f1', '#a855f7', '#ef4444', '#f59e0b', '#10b981', '#06b6d4', '#ec4899', '#8b5cf6'];
function avatarColor(name) {
  let hash = 0;
  for (let i = 0; i < (name || '').length; i++) hash = ((hash << 5) - hash + name.charCodeAt(i)) | 0;
  return AVATAR_COLORS[Math.abs(hash) % AVATAR_COLORS.length];
}
function avatarInitial(name) {
  return ((name || '?').trim().charAt(0) || '?').toUpperCase();
}
// Deterministic circular badge with the uppercase initial (fallback for missing avatar).
function avatarBadgeHtml(name, sizeClass = 'w-11 h-11') {
  const color = avatarColor(name);
  return `<span class="${sizeClass} rounded-full inline-flex items-center justify-center text-white font-bold select-none shrink-0" style="background:${color}">${escapeHtml(avatarInitial(name))}</span>`;
}
// Global onerror target: swaps a broken <img> for its initial badge.
window.avatarOnError = function (img, name, sizeClass) {
  const badge = avatarBadgeHtml(name, sizeClass);
  if (img && img.parentNode) img.outerHTML = badge;
};
// img tag that swaps to the initial badge on error / empty URL.
function avatarImgHtml(name, src, sizeClass = 'w-11 h-11', extra = '') {
  if (!src) return avatarBadgeHtml(name, sizeClass);
  return `<img src="${escapeHtml(src)}" alt="${escapeHtml(name)}" loading="lazy" ` +
    `onerror="avatarOnError(this,'${escapeHtml(name)}','${sizeClass}')" ` +
    `class="${sizeClass} rounded-full object-cover ${extra} " />`;
}

function parseTwemoji(el) {
  if (window.twemoji) {
    twemoji.parse(el, { folder: 'svg', ext: '.svg' });
  }
}

function timeAgo(iso) {
  if (!iso) return '';
  const diff = Math.floor((Date.now() - new Date(iso + (iso.endsWith('Z') ? '' : 'Z')).getTime()) / 1000);
  if (diff < 60) return `${Math.max(0, diff)}s`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h`;
  return `${Math.floor(diff / 86400)}d`;
}

// Full formatted timestamp, e.g. "Nov 29, 2026 · 14:46".
function fullTimestamp(iso) {
  if (!iso) return '';
  const d = new Date(iso + (iso.endsWith('Z') ? '' : 'Z'));
  try {
    return d.toLocaleString('en-US', {
      month: 'short', day: 'numeric', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
    }).replace(', ', ' · ');
  } catch {
    return iso;
  }
}

// Explicit visibility badge for a post (used in the Thread detail view).
function visibilityBadgeHtml(visibility) {
  const map = {
    public: { icon: 'fa-earth-americas', label: 'Public', cls: 'text-emerald-500' },
    unlisted: { icon: 'fa-unlock', label: 'Unlisted', cls: 'text-slate-400' },
    followers: { icon: 'fa-lock', label: 'Followers-only', cls: 'text-amber-500' },
    direct: { icon: 'fa-envelope', label: 'Direct', cls: 'text-rose-500' },
  };
  const v = map[visibility] || map.public;
  return `<span class="inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide ${v.cls}" title="${v.label}"><i class="fa-solid ${v.icon}"></i>${v.label}</span>`;
}

// Dark toast. Optional `type` adds an error style (red border) matching the
// theme instead of a bright white box.
function showToast(msg, type = 'info') {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.classList.remove('hidden');
  // classList only accepts single tokens, so toggle each class individually.
  t.classList.add('bg-neutral-900', 'dark:bg-neutral-800', 'text-neutral-100');
  const isError = type === 'error';
  t.classList.toggle('border', isError);
  t.classList.toggle('border-red-500/40', isError);
  parseTwemoji(t);
  clearTimeout(t._hideTimer);
  t._hideTimer = setTimeout(() => t.classList.add('hidden'), 2800);
}

async function apiFetch(url, options = {}) {
  const headers = options.headers || {};
  if (token) headers['Authorization'] = `Bearer ${token}`;
  if (!(options.body instanceof FormData) && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }
  const method = (options.method || 'GET').toUpperCase();
  const cacheKey = `${API_CACHE_PREFIX}${currentUser?.id || 'anon'}:${url}`;
  const cacheable = method === 'GET' && !options.noCache &&
    CACHEABLE_PREFIXES.some(p => url.startsWith(p));
  if (cacheable) {
    const hit = readApiCache(cacheKey);
    if (hit) {
      // Stale-while-revalidate: answer instantly, refresh the mirror in the
      // background, but only once the entry is older than a few seconds.
      if (Date.now() - hit.at > REVALIDATE_AFTER) revalidate(cacheKey, url, headers);
      return hit.value;
    }
  }
  const res = await fetch(url, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Error ${res.status}`);
  if (cacheable) writeApiCache(cacheKey, data);
  // Any write can change feeds or algorithm lists; drop mirrors so reads are fresh.
  if (method !== 'GET') clearApiCache();
  return data;
}

// Public GET responses are mirrored in localStorage so revisiting a feed or
// profile costs no network round-trip. Keys are scoped per user and expire fast.
const CACHEABLE_PREFIXES = ['/api/instance', '/api/timelines/', '/api/algorithms', '/api/appearance'];

function readApiCache(key) {
  try {
    if (localCacheDisabled) return null;
    const raw = localStorage.getItem(key);
    if (!raw) return null;
    const entry = JSON.parse(raw);
    if (Date.now() - entry.at > API_CACHE_TTL) {
      localStorage.removeItem(key);
      return null;
    }
    return entry;
  } catch {
    return null;
  }
}

function writeApiCache(key, value) {
  // After a Settings purge, stay cold until the reload re-registers the worker.
  if (localCacheDisabled) return;
  try {
    localStorage.setItem(key, JSON.stringify({ at: Date.now(), value }));
  } catch {
    // Quota exceeded: drop stale entries and try once more.
    Object.keys(localStorage)
      .filter(k => k.startsWith(API_CACHE_PREFIX))
      .forEach(k => localStorage.removeItem(k));
    try { localStorage.setItem(key, JSON.stringify({ at: Date.now(), value })); } catch {}
  }
}

function clearApiCache() {
  Object.keys(localStorage)
    .filter(k => k.startsWith(API_CACHE_PREFIX))
    .forEach(k => localStorage.removeItem(k));
}

function revalidate(cacheKey, url, headers) {
  if (localCacheDisabled) return;
  fetch(url, { headers })
    .then(res => (res.ok ? res.json() : null))
    .then(data => { if (data) writeApiCache(cacheKey, data); })
    .catch(() => {});
}

function openAboutModal() {
  const modal = document.getElementById('aboutModal');
  if (!modal) return;
  // Fill live instance numbers if they are loaded.
  const set = (id, val) => { const el = document.getElementById(id); if (el && val) el.textContent = val; };
  set('aboutUsers', document.getElementById('statUsers')?.textContent);
  set('aboutPosts', document.getElementById('statPosts')?.textContent);
  set('aboutDescription', document.getElementById('instanceDescription')?.textContent);
  modal.classList.remove('hidden');
}
function closeAboutModal() {
  document.getElementById('aboutModal')?.classList.add('hidden');
}

// --- Theme & Mobile Hamburger Drawer ---
function toggleTheme() {
  document.documentElement.classList.toggle('dark');
  localStorage.setItem('fedi_theme', document.documentElement.classList.contains('dark') ? 'dark' : 'light');
}
if (localStorage.getItem('fedi_theme') === 'light') {
  document.documentElement.classList.remove('dark');
}

function toggleMobileMenu(forceState) {
  const drawer = document.getElementById('sidebarDrawer');
  const backdrop = document.getElementById('mobileDrawerBackdrop');
  if (!drawer || !backdrop) return;
  const isHidden = drawer.classList.contains('hidden');
  const shouldOpen = typeof forceState === 'boolean' ? forceState : isHidden;
  drawer.classList.toggle('hidden', !shouldOpen);
  backdrop.classList.toggle('hidden', !shouldOpen);
  const btn = document.getElementById('mobileProfileBtn');
  if (btn) btn.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');
}

// --- Init ---
document.addEventListener('DOMContentLoaded', async () => {
  initEmojiPicker();
  const postInput = document.getElementById('postContent');
  if (postInput) {
    postInput.addEventListener('input', () => {
      document.getElementById('charCount').textContent = `${postInput.value.length} / 5000`;
    });
  }
  await loadInstanceStats();
  applyStoredReplyFilter();
  initInfiniteScroll();
  registerServiceWorker();
  if (token) {
    try {
      currentUser = await apiFetch('/api/auth/me');
    } catch {
      token = '';
      localStorage.removeItem('fedi_token');
    }
  }
  updateAuthUI();
  await loadSiteAlgorithms();
  await navTo('public');
  handleEmailLinks();
  registerServiceWorkerPush();
  parseTwemoji(document.body);
});

function registerServiceWorker() {
  if (!('serviceWorker' in navigator)) return;
  navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {});
  // A bumped CACHE_VERSION wipes old assets, so pull a fresh page once idle.
  navigator.serviceWorker.addEventListener('message', event => {
    if (event.data !== 'NEW_VERSION') return;
    const busy = document.activeElement?.matches('input, textarea');
    if (busy) return showToast('Update ready — reload to apply 🚀');
    showToast('New version loaded 🚀');
    setTimeout(() => window.location.reload(), 800);
  });
}

async function loadInstanceStats() {
  try {
    const info = await apiFetch('/api/instance');
    document.getElementById('statUsers').textContent = info.users_count;
    document.getElementById('statPosts').textContent = info.posts_count;
    if (info.description) {
      document.getElementById('instanceDescription').textContent = info.description;
    }
    if (Array.isArray(info.categories) && info.categories.length) siteCategories = info.categories;
    if (info.logo_url) applyInstanceLogo(info.logo_url);
    if (info.email) instanceEmail = info.email;
    if (instanceEmail.magic_link) document.getElementById('magicLinkBox')?.classList.remove('hidden');
    if (info.appearance) applyAppearance(info.appearance);
  } catch {}
  loadTrending();
}

// --- Federated 24h Stories ---
let storyQueue = [];
let storyIndex = 0;
let storyTimer = null;
const STORY_TTL = 6000; // ms per story in the viewer

async function loadStoriesBar() {
  const bar = document.getElementById('storiesBar');
  if (!bar) return;
  if (!currentUser) { bar.classList.add('hidden'); return; }
  try {
    const stories = await apiFetch('/api/stories', { noCache: true });
    if (bar) {
      if (!stories.length) { bar.classList.add('hidden'); return; }
      bar.classList.remove('hidden');
      bar.innerHTML = stories.map((s, i) => `
        <button onclick="openStoryViewer(${i})" class="story-item shrink-0 w-16 flex flex-col items-center gap-1 group px-1">
          <span class="relative">
            <span class="w-14 h-14 rounded-full bg-gradient-to-tr from-brand-500 to-fuchsia-500 p-[3px] block group-hover:opacity-90">
              ${avatarImgHtml(s.author.display_name || s.author.username, s.author.avatar_url, 'w-full h-full', 'border-2 border-[#ffffff] dark:border-[#000000]')}
            </span>
            <span class="absolute -bottom-0.5 -right-0.5 w-3 h-3 rounded-full bg-brand-500 border-2 border-[#ffffff] dark:border-[#000000]" title="Unseen"></span>
          </span>
          <span class="text-[11px] text-neutral-500 truncate w-full text-center">${escapeHtml(s.author.display_name || s.author.username)}</span>
        </button>`).join('');
    }
    storyQueue = stories;
  } catch (e) {
    bar.classList.add('hidden');
  }
}

function openStoryViewer(index) {
  if (!currentUser) return openAuthModal('login');
  if (!storyQueue.length) return;
  storyIndex = index;
  document.getElementById('storyViewer').classList.remove('hidden');
  renderStory(storyIndex);
  startStoryTimer();
}

function renderStory(i) {
  const s = storyQueue[i];
  if (!s) return closeStoryViewer();
  document.getElementById('storyViewerName').textContent = s.author.display_name || s.author.username;
  const av = document.getElementById('storyViewerAvatar');
  if (s.author.avatar_url) { av.src = s.author.avatar_url; av.classList.remove('hidden'); }
  else { av.classList.add('hidden'); }
  const media = document.getElementById('storyViewerMedia');
  const text = document.getElementById('storyViewerText');
  if (s.media_url) {
    media.src = s.media_url;
    media.classList.remove('hidden');
    text.classList.add('hidden');
    text.textContent = '';
  } else {
    media.classList.add('hidden');
    text.classList.remove('hidden');
    text.textContent = s.content;
  }
  document.getElementById('storyProgress').querySelector('div').style.width = '0%';
  document.getElementById('storyReplyInput').value = '';
}

function startStoryTimer() {
  clearInterval(storyTimer);
  const start = Date.now();
  const bar = document.getElementById('storyProgress').querySelector('div');
  storyTimer = setInterval(() => {
    const pct = Math.min(100, ((Date.now() - start) / STORY_TTL) * 100);
    bar.style.width = pct + '%';
    if (pct >= 100) {
      if (storyIndex + 1 < storyQueue.length) { storyIndex++; renderStory(storyIndex); startStoryTimer(); }
      else closeStoryViewer();
    }
  }, 100);
}

function closeStoryViewer() {
  clearInterval(storyTimer);
  document.getElementById('storyViewer').classList.add('hidden');
}

async function sendStoryReply() {
  const input = document.getElementById('storyReplyInput');
  const content = input.value.trim();
  const s = storyQueue[storyIndex];
  if (!content || !s) return;
  try {
    const res = await apiFetch(`/api/stories/${s.id}/reply`, {
      method: 'POST',
      body: JSON.stringify({ content }),
    });
    input.value = '';
    showToast(res.mode === 'dm' ? 'Story reply sent as DM ✉️' : 'Story reply posted 📨');
  } catch (e) { showToast(e.message); }
}

// --- Global Search ---
async function globalSearch(raw) {
  const q = (raw || '').trim();
  if (!q) return;
  const input = document.getElementById('globalSearchInput');
  if (input) input.value = q;
  // hashtag → filter the public feed by category/tag
  if (/^#/.test(q)) {
    const tag = q.slice(1).toLowerCase();
    navTo('public');
    setTimeout(() => setFeedCategory(siteCategories.includes(tag) ? tag : ''), 50);
    showToast(`Filtering by #${tag}`);
    return;
  }
  // remote post URL → try to fetch and open it
  if (/^https?:\/\//.test(q)) {
    const m = q.match(/\/posts\/(\d+)/);
    if (m) return openThread(Number(m[1]));
    showToast('Only post URLs from this instance can be opened');
    return;
  }
  // handle → resolve
  if (q.startsWith('@') || q.includes('@')) {
    return importRemote(q);
  }
  // keyword → local + remote people search
  return loadExplore(q);
}

// --- Trending Hashtags ---
async function loadTrending() {
  const card = document.getElementById('trendingCard');
  if (!card) return;
  try {
    const resp = await fetch('/api/timelines/public?limit=50&scope=local', { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!resp.ok) return;
    const posts = await resp.json();
    const counts = {};
    (posts || []).forEach(p => {
      (p.category || '').split(/[ #,]+/).concat((p.content || '').match(/#([\w]+)/g) || []).forEach(t => {
        const tag = (t || '').replace(/^#/, '').trim().toLowerCase();
        if (tag && tag.length < 32) counts[tag] = (counts[tag] || 0) + 1;
      });
    });
    const top = Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, 8);
    if (!top.length) { card.classList.add('hidden'); return; }
    card.classList.remove('hidden');
    document.getElementById('trendingTags').innerHTML = top.map(([tag, n]) => `
      <button onclick="globalSearch('#${jsStr(tag)}')" class="w-full flex items-center justify-between text-xs hover:text-brand-500 transition">
        <span class="text-brand-500"><i class="fa-solid fa-hashtag mr-1"></i>${escapeHtml(tag)}</span>
        <span class="text-neutral-400">${n}</span>
      </button>`).join('');
  } catch { card.classList.add('hidden'); }
}

// --- Web Push Notifications ---
function registerServiceWorkerPush() {
  if (!('serviceWorker' in navigator) || !('PushManager' in window) || !currentUser) return;
  navigator.serviceWorker.ready.then(async reg => {
    const sub = await reg.pushManager.getSubscription();
    if (sub) syncPushSubscriptionToServer(sub);
    updatePushToggle();
    if (Notification.permission === 'default' && !localStorage.getItem('fedi_push_dismissed')) {
      document.getElementById('pushBanner').classList.remove('hidden');
    }
  }).catch(() => {});
}

function dismissPushBanner() {
  localStorage.setItem('fedi_push_dismissed', '1');
  document.getElementById('pushBanner').classList.add('hidden');
}

async function syncPushSubscriptionToServer(sub) {
  try {
    const keys = sub.toJSON();
    await apiFetch('/api/v1/push/subscription', {
      method: 'POST',
      body: JSON.stringify({ endpoint: sub.endpoint, p256dh: keys.keys?.p256dh || '', auth: keys.keys?.auth || '' }),
    });
  } catch {}
}

async function enableWebPush() {
  if (!currentUser) return openAuthModal('login');
  try {
    const pub = await apiFetch('/api/v1/push/public_key');
    if (!pub.public_key) {
      showToast('Push disabled by admin (VAPID not configured)');
      dismissPushBanner();
      return;
    }
    const perm = await Notification.requestPermission();
    if (perm !== 'granted') return;
    const reg = await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (!sub) {
      sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: pub.public_key });
    }
    await syncPushSubscriptionToServer(sub);
    dismissPushBanner();
    updatePushToggle();
    showToast('Notifications enabled 🔔');
  } catch (e) { showToast(e.message); }
}

async function updatePushToggle() {
  const label = document.getElementById('pushToggleLabel');
  if (!label) { return; }
  let enabled = false;
  try {
    if ('serviceWorker' in navigator && 'PushManager' in window) {
      const reg = await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.getSubscription();
      enabled = !!sub && Notification.permission === 'granted';
    }
  } catch {}
  label.textContent = enabled ? 'On' : 'Off';
}

async function toggleWebPushSetting() {
  if (!currentUser) return openAuthModal('login');
  try {
    if ('serviceWorker' in navigator && 'PushManager' in window) {
      const reg = await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.getSubscription();
      if (sub) {
        // Turn off
        await apiFetch('/api/v1/push/subscription', { method: 'DELETE' });
        await sub.unsubscribe();
        updatePushToggle();
        showToast('Notifications disabled 🔕');
        return;
      }
    }
    // Turn on
    if (Notification.permission !== 'granted' && Notification.permission !== 'denied') {
      document.getElementById('pushBanner').classList.remove('hidden');
      closeSettings();
      return;
    }
    await enableWebPush();
  } catch (e) { showToast(e.message); }
}

// The API returns public algorithms plus the signed-in user's private algorithms.
async function loadSiteAlgorithms() {
  try {
    siteAlgorithms = await apiFetch('/api/algorithms');
    if (feedState.view === 'public' || feedState.view === 'home') renderCategoryTabs();
  } catch {}
}

// --- Appearance (admin-configurable colours) ---
function applyAppearance(a) {
  if (!a) return;
  const root = document.documentElement;
  root.style.setProperty('--brand-500', a.brand_500);
  root.style.setProperty('--brand-600', a.brand_600);
  root.style.setProperty('--brand-700', a.brand_700);
  root.style.setProperty('--bg-light', a.bg_light);
  root.style.setProperty('--bg-dark', a.bg_dark);
  try { localStorage.setItem('fedi_appearance', JSON.stringify(a)); } catch {}
}

// --- Local cache helpers ---
async function cacheUsage() {
  let bytes = 0;
  let entries = 0;
  if ('caches' in window) {
    const names = await caches.keys();
    for (const name of names) {
      const cache = await caches.open(name);
      for (const req of await cache.keys()) {
        const res = await cache.match(req);
        if (!res) continue;
        const buf = await res.clone().arrayBuffer().catch(() => null);
        if (buf) bytes += buf.byteLength;
      }
    }
    entries = names.length;
  }
  // LocalStorage API mirrors count too: they are what makes revisits instant.
  Object.keys(localStorage)
    .filter(k => k.startsWith(API_CACHE_PREFIX))
    .forEach(k => { bytes += (localStorage.getItem(k) || '').length; entries += 1; });
  return { bytes, entries };
}

async function refreshCacheUsage() {
  const label = document.getElementById('cacheUsageLabel');
  if (!label) return;
  const usage = await cacheUsage();
  const mb = (usage.bytes / (1024 * 1024)).toFixed(2);
  label.textContent = `${mb} MB cached`;
}

async function clearLocalCache() {
  try {
    // A live worker keeps serving this page until reload, so silence its caching
    // before purging or an in-flight asset request recreates a cache.
    if ('serviceWorker' in navigator) {
      const ctrl = navigator.serviceWorker.controller;
      const regs = await navigator.serviceWorker.getRegistrations();
      if (ctrl) {
        await new Promise(resolve => {
          const done = () => {
            navigator.serviceWorker.removeEventListener('message', onMsg);
            resolve();
          };
          const onMsg = e => { if (e.data === 'CACHES_CLEARED') done(); };
          navigator.serviceWorker.addEventListener('message', onMsg);
          ctrl.postMessage('CLEAR_CACHES');
          setTimeout(done, 1500);
        });
      }
      await Promise.all(regs.map(r => r.unregister()));
    }
    if ('caches' in window) {
      const names = await caches.keys();
      await Promise.all(names.map(n => caches.delete(n)));
    }
    clearApiCache();
    localCacheDisabled = true;
    showToast('Local cache cleared 🧹 Reload to re-enable offline caching');
    await refreshCacheUsage();
  } catch (e) {
    showToast(e.message);
  }
}

function updateAuthUI() {
  const authEls = document.querySelectorAll('.auth-only');
  const composeDesktopBtn = document.getElementById('composeDesktopBtn');
  const guestBox = document.getElementById('guestBox');
  const userBox = document.getElementById('userBox');
  const adminBtn = document.getElementById('adminNavBtn');
  const profileAvatar = document.getElementById('mobileProfileAvatar');
  const verifyBanner = document.getElementById('verifyBanner');
  if (verifyBanner) {
    const show = !!currentUser && instanceEmail.ok && currentUser.email_verified === false;
    verifyBanner.classList.toggle('hidden', !show);
    verifyBanner.classList.toggle('flex', show);
  }

  if (currentUser) {
    authEls.forEach(el => el.classList.remove('hidden'));
    if (composeDesktopBtn) composeDesktopBtn.classList.remove('hidden');
    if (adminBtn) adminBtn.classList.toggle('hidden', !currentUser.is_admin);
    guestBox.classList.add('hidden');
    userBox.classList.remove('hidden');
    document.getElementById('sideAvatar').src = currentUser.avatar_url;
    document.getElementById('sideAvatar').onerror = () => {
      const box = document.getElementById('sideAvatar');
      box.outerHTML = avatarBadgeHtml(currentUser.display_name || currentUser.username, 'w-10 h-10');
    };
    document.getElementById('sideDisplayName').textContent = currentUser.display_name;
    document.getElementById('sideAcct').textContent = `@${currentUser.acct}`;
    if (profileAvatar) {
      profileAvatar.src = currentUser.avatar_url;
      profileAvatar.alt = `@${currentUser.acct} menu`;
      profileAvatar.onerror = () => {
        const box = document.getElementById('mobileProfileAvatar');
        box.outerHTML = avatarBadgeHtml(currentUser.display_name || currentUser.username, 'w-7 h-7');
      };
    }
    parseTwemoji(userBox);
    refreshNotificationsBadge();
  } else {
    authEls.forEach(el => el.classList.add('hidden'));
    if (adminBtn) adminBtn.classList.add('hidden');
    guestBox.classList.remove('hidden');
    userBox.classList.add('hidden');
    if (profileAvatar) {
      profileAvatar.src = '/static/default-avatar.svg';
      profileAvatar.alt = 'Menu';
    }
  }
}

// --- Navigation ---
async function navTo(view) {
  currentView = view;
  document.querySelectorAll('.nav-btn').forEach(btn => {
    btn.classList.toggle('bg-brand-500/10', btn.dataset.nav === view);
    btn.classList.toggle('text-brand-500', btn.dataset.nav === view);
  });
  document.querySelectorAll('.bot-nav-btn').forEach(btn => {
    const map = { public: 'public', home: 'home', explore: 'explore', algorithms: 'algorithms', notifications: 'notifications' };
    btn.classList.toggle('text-brand-500', map[btn.dataset.navBot] === view);
  });

  const titleEl = document.getElementById('viewTitle');
  const container = document.getElementById('mainContent');
  container.innerHTML = `<div class="text-center py-10 text-slate-400">Loading...</div>`;

  const showFeedTabs = view === 'public' || view === 'home';
  document.getElementById('feedTabs').classList.toggle('hidden', !showFeedTabs);

  if (showFeedTabs) {
    feedState = {
      view,
      category: '',
      algoId: null,
      scope: 'all',
      replies: view === 'public' ? storedReplyFilter() : 'include',
      offset: 0,
      loading: false,
      done: false,
    };
    renderCategoryTabs();
    renderReplyFilter();
    renderFeedScope();
    loadStoriesBar();
  }

  if (view === 'public') {
    renderFeedTitle();
    await loadFeed(true);
  } else if (view === 'home') {
    titleEl.innerHTML = '<i class="fa-solid fa-house mr-2 text-brand-500"></i>Following';
    await loadFeed(true);
  } else if (view === 'notifications') {
    titleEl.innerHTML = '<i class="fa-solid fa-bell mr-2 text-brand-500"></i>Notifications';
    await loadNotifications();
  } else if (view === 'explore') {
    titleEl.innerHTML = '<i class="fa-solid fa-magnifying-glass mr-2 text-brand-500"></i>Explore People';
    await loadExplore();
  } else if (view === 'algorithms') {
    titleEl.innerHTML = '<i class="fa-solid fa-code mr-2 text-brand-500"></i>Custom Algorithms (Lua)';
    await loadAlgorithms();
    await loadSiteAlgorithms();
  } else if (view === 'admin') {
    titleEl.innerHTML = '<i class="fa-solid fa-shield-halved mr-2 text-amber-500"></i>Admin Panel';
    await loadAdminPanel();
  } else if (view === 'bookmarks') {
    titleEl.innerHTML = '<i class="fa-regular fa-bookmark mr-2 text-brand-500"></i>Bookmarks';
    await loadBookmarks();
  }
  parseTwemoji(document.getElementById('viewHeader'));
}

// --- Feed tabs, reply filter, infinite scroll ---
const PAGE_SIZE = 20;

function storedReplyFilter() {
  // Replies stay hidden on the public timeline until the visitor opts in.
  return localStorage.getItem(REPLY_FILTER_KEY) === '0' ? 'include' : 'exclude';
}

function applyStoredReplyFilter() {
  renderReplyFilter();
}

function renderCategoryTabs() {
  const el = document.getElementById('categoryTabs');
  if (!el) return;
  const tabs = [{ key: '', label: 'All', icon: 'fa-layer-group' }].concat(
    siteCategories.map(c => ({ key: c, label: c.charAt(0).toUpperCase() + c.slice(1), icon: categoryIcon(c) }))
  );
  const algoTabs = siteAlgorithms.map(a => ({
    algoId: a.id,
    label: a.name,
    icon: a.is_public ? 'fa-code' : 'fa-lock',
    title: a.is_public ? (a.description || 'Custom Lua algorithm') : (a.description || 'Your private custom algorithm'),
  }));
  const btn = (t, active) => `
    <button onclick="${t.algoId ? `setFeedAlgorithm(${t.algoId})` : `setFeedCategory('${t.key}')`}" ${t.algoId ? `data-algo="${t.algoId}"` : `data-cat="${t.key}"`} ${t.title ? `title="${escapeHtml(t.title)}"` : ''} class="cat-tab shrink-0 px-3 py-1.5 rounded-xl text-xs font-semibold border transition flex items-center gap-1.5 ${active ? 'bg-brand-500 text-white border-brand-500' : 'border-neutral-200 dark:border-neutral-800 hover:bg-neutral-100 dark:hover:bg-neutral-900'}">
      <i class="fa-solid ${t.icon}"></i>${escapeHtml(t.label)}
    </button>`;
  el.innerHTML = tabs.map(t => btn(t, !feedState.algoId && feedState.category === t.key)).join('')
    + (algoTabs.length
      ? `<span class="algo-group-label shrink-0 self-center px-1 text-[10px] font-bold uppercase tracking-wider text-neutral-400">
           <i class="fa-solid fa-wand-magic-sparkles mr-1 text-brand-500"></i>Algorithms
         </span>`
        + algoTabs.map(t => btn(t, feedState.algoId === t.algoId)).join('')
      : '');
}

function categoryIcon(c) {
  return {
    general: 'fa-comment', gaming: 'fa-gamepad', tech: 'fa-microchip', music: 'fa-music',
    art: 'fa-palette', news: 'fa-newspaper', sports: 'fa-futbol', food: 'fa-utensils',
    science: 'fa-flask', nsfw: 'fa-triangle-exclamation',
  }[c] || 'fa-hashtag';
}

function renderReplyFilter() {
  document.querySelectorAll('.reply-filter-btn').forEach(btn => {
    const active = btn.dataset.replyFilter === feedState.replies;
    btn.classList.toggle('bg-[#ffffff]', active);
    btn.classList.toggle('dark:bg-neutral-800', active);
    btn.classList.toggle('shadow-sm', active);
    btn.classList.toggle('text-neutral-500', !active);
  });
  const hint = document.getElementById('feedHint');
  if (hint) {
    hint.innerHTML = feedState.replies === 'exclude'
      ? '<i class="fa-solid fa-eye-slash mr-1"></i>Replies hidden'
      : feedState.replies === 'only'
        ? '<i class="fa-solid fa-reply mr-1"></i>Replies only'
        : '<i class="fa-solid fa-eye mr-1"></i>Replies shown';
  }
}

// Local vs Federated timeline scope
function renderFeedTitle() {
  const titleEl = document.getElementById('viewTitle');
  if (!titleEl) return;
  const label = feedState.scope === 'federated' ? 'Federated Timeline' : feedState.scope === 'local' ? 'Local Timeline' : 'Home Timeline';
  titleEl.innerHTML = `<i class="fa-solid fa-earth-americas mr-2 text-brand-500"></i>${label}`;
}

function renderFeedScope() {
  document.querySelectorAll('.feed-scope-btn').forEach(btn => {
    const active = btn.dataset.feedScope === feedState.scope;
    btn.classList.toggle('bg-[#ffffff]', active);
    btn.classList.toggle('dark:bg-neutral-800', active);
    btn.classList.toggle('shadow-sm', active);
    btn.classList.toggle('text-neutral-500', !active);
  });
}
function setFeedScope(scope) {
  if (feedState.scope === scope) return;
  feedState.scope = scope;
  renderFeedScope();
  if (feedState.view === 'public') renderFeedTitle();
  loadFeed(true);
}

// Scroll the horizontally clipped category bar.
function scrollCategories(dir) {
  const el = document.getElementById('categoryTabs');
  if (!el) return;
  el.scrollBy({ left: dir * 160, behavior: 'smooth' });
}

function setFeedCategory(cat) {
  if (feedState.category === cat && !feedState.algoId) return;
  feedState.category = cat;
  feedState.algoId = null;
  renderCategoryTabs();
  loadFeed(true);
}

function setFeedAlgorithm(algoId) {
  if (feedState.algoId === algoId) return;
  feedState.algoId = algoId;
  feedState.category = '';
  renderCategoryTabs();
  loadFeed(true);
}

function setReplyFilter(mode) {
  feedState.replies = mode;
  if (feedState.view === 'public') {
    // '0' records an explicit opt-in; anything else keeps replies hidden.
    localStorage.setItem(REPLY_FILTER_KEY, mode === 'include' ? '0' : '1');
  }
  renderReplyFilter();
  loadFeed(true);
}

function feedEndpoint() {
  if (feedState.algoId) {
    const params = new URLSearchParams({
      limit: String(PAGE_SIZE),
      offset: String(feedState.offset),
      replies: feedState.replies,
    });
    return `/api/timelines/algorithm/${feedState.algoId}?${params.toString()}`;
  }
  const base = feedState.view === 'home' ? '/api/timelines/home' : '/api/timelines/public';
  const params = new URLSearchParams({
    limit: String(PAGE_SIZE),
    offset: String(feedState.offset),
    replies: feedState.replies,
  });
  if (feedState.category) params.set('category', feedState.category);
  if (feedState.scope) params.set('scope', feedState.scope);
  return `${base}?${params.toString()}`;
}

async function loadFeed(reset = false) {
  const container = document.getElementById('mainContent');
  if (feedState.loading) return;
  if (feedState.done && !reset) return;
  feedState.loading = true;

  if (reset) {
    feedState.offset = 0;
    feedState.done = false;
    container.innerHTML = `<div class="text-center py-10 text-slate-400">Loading...</div>`;
  }

  const sentinel = document.getElementById('feedSentinel');
  if (sentinel) sentinel.innerHTML = `<span class="text-xs text-slate-400">Loading more…</span>`;

  try {
    const posts = await apiFetch(feedEndpoint());
    if (reset) container.innerHTML = '';
    if (!posts.length) {
      feedState.done = true;
      if (reset) {
        container.innerHTML = `
          <div class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-10 text-center text-slate-400">
            <div class="text-3xl mb-2">🌱</div>
            <p class="font-medium">No posts here yet. Be the first to say hello!</p>
          </div>`;
        parseTwemoji(container);
      }
    } else {
      const html = posts.map(renderPostCard).join('');
      if (reset) container.innerHTML = html;
      else container.insertAdjacentHTML('beforeend', html);
      feedState.offset += posts.length;
      if (posts.length < PAGE_SIZE) feedState.done = true;
      parseTwemoji(container);
    }
    renderFeedSentinel();
  } catch (e) {
    feedState.done = true;
    if (reset) {
      container.innerHTML = `<div class="p-6 text-center text-rose-500">${escapeHtml(e.message)}</div>`;
    } else {
      showToast(e.message);
    }
  } finally {
    feedState.loading = false;
  }
}

function renderFeedSentinel() {
  const container = document.getElementById('mainContent');
  if (!container) return;
  // When the list rendered zero posts, the empty-state card already speaks for
  // itself; skip the "all caught up" footer so the two don't duplicate.
  const hasPosts = !!container.querySelector('article[id^="post-"]');
  let sentinel = document.getElementById('feedSentinel');
  if (!sentinel) {
    sentinel = document.createElement('div');
    sentinel.id = 'feedSentinel';
    sentinel.className = 'py-6 text-center text-xs text-slate-400';
    container.appendChild(sentinel);
  }
  sentinel.textContent = feedState.done && hasPosts ? 'You are all caught up 🌿' : '';
}

function initInfiniteScroll() {
  if (!('IntersectionObserver' in window)) return;
  const container = document.getElementById('mainContent');
  const observer = new IntersectionObserver(entries => {
    entries.forEach(entry => {
      if (!entry.isIntersecting) return;
      if (!['public', 'home'].includes(currentView)) return;
      if (feedState.loading || feedState.done) return;
      loadFeed(false);
    });
  }, { rootMargin: '400px 0px' });
  // Observe the main column so appended posts keep triggering pagination.
  const anchor = document.createElement('div');
  anchor.id = 'scrollAnchor';
  anchor.className = 'h-px w-full';
  container.after(anchor);
  observer.observe(anchor);
}

async function refreshCurrentView() {
  clearApiCache();
  if (currentView === 'profile' && currentProfileUser) {
    await openProfile(currentProfileUser);
  } else {
    await navTo(currentView);
  }
  await loadInstanceStats();
}

// --- Timelines & Posts ---
async function loadTimeline(endpoint) {
  const container = document.getElementById('mainContent');
  try {
    const posts = await apiFetch(endpoint);
    if (!posts.length) {
      container.innerHTML = `
        <div class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-10 text-center text-slate-400">
          <div class="text-3xl mb-2">🌱</div>
          <p class="font-medium">No posts yet. Be the first to say hello!</p>
        </div>`;
      parseTwemoji(container);
      return;
    }
    container.innerHTML = posts.map(renderPostCard).join('');
    parseTwemoji(container);
  } catch (e) {
    container.innerHTML = `<div class="p-6 text-center text-rose-500">${escapeHtml(e.message)}</div>`;
  }
}

function mediaGridHtml(mediaList) {
  const items = mediaList || [];
  if (!items.length) return '';
  return `<div class="mt-3 grid gap-2 ${items.length === 1 ? 'grid-cols-1' : items.length === 2 ? 'grid-cols-2' : 'grid-cols-2 sm:grid-cols-3'}">
    ${items.map(m => {
      const url = escapeHtml(m.url);
      const alt = escapeHtml(m.alt_text || '');
      if (m.media_type === 'video') {
        return `<video src="${url}" controls preload="metadata" class="rounded-xl w-full max-h-80 object-contain border border-slate-200 dark:border-slate-800"></video>`;
      }
      return `<img src="${url}" alt="${alt}" loading="lazy" class="rounded-xl w-full h-40 sm:h-48 object-cover border border-slate-200 dark:border-slate-800 hover:opacity-90 transition cursor-zoom-in" onclick="openLightbox('${url}')" />`;
    }).join('')}
  </div>`;
}

// Lightweight link preview: extract the first bare http(s) URL in content.
function linkPreviewHtml(content) {
  const m = (content || '').match(/https?:\/\/[^\s<>"']+/);
  if (!m) return '';
  const url = m[0].replace(/[),.]+$/, '');
  const host = (() => { try { return new URL(url).hostname; } catch { return url; } })();
  return `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer" class="mt-2 flex items-center gap-2 px-3 py-2 rounded-xl border border-neutral-200 dark:border-neutral-800 hover:bg-neutral-100 dark:hover:bg-neutral-900 transition text-xs text-neutral-500">
    <i class="fa-solid fa-arrow-up-right-from-square text-brand-500"></i>
    <span class="truncate">${escapeHtml(host)}</span>
  </a>`;
}

function openLightbox(url) {
  const lb = document.getElementById('lightbox');
  if (!lb) return;
  document.getElementById('lightboxImg').src = url;
  lb.classList.remove('hidden');
}
function closeLightbox() { document.getElementById('lightbox')?.classList.add('hidden'); }

// The ... context menu per post
let contextMenuPost = null;
function togglePostMenu(postId) {
  const menu = document.getElementById(`postMenu-${postId}`);
  if (!menu) return;
  const open = menu.classList.contains('hidden');
  document.querySelectorAll('.post-menu').forEach(m => m.classList.add('hidden'));
  if (open) {
    contextMenuPost = postId;
    menu.classList.remove('hidden');
  } else contextMenuPost = null;
}
document.addEventListener('click', e => {
  if (!e.target.closest('.post-menu-trigger')) {
    contextMenuPost = null;
    document.querySelectorAll('.post-menu').forEach(m => m.classList.add('hidden'));
  }
});
function postMenuHtml(p) {
  const isOwner = currentUser && currentUser.id === p.author.id;
  return `<div class="relative">
    <button onclick="togglePostMenu(${p.id})" class="post-menu-trigger w-8 h-8 rounded-full hover:bg-neutral-100 dark:hover:bg-neutral-900 text-neutral-500" aria-label="More actions"><i class="fa-solid fa-ellipsis"></i></button>
    <div id="postMenu-${p.id}" class="post-menu hidden absolute right-0 top-9 z-20 w-44 bg-[#ffffff] dark:bg-[#1c1c1c] rounded-xl border border-neutral-200 dark:border-neutral-700 shadow-xl text-sm py-1">
      <button onclick="copyPostLink(${p.id})" class="w-full text-left px-3 py-2 hover:bg-neutral-100 dark:hover:bg-neutral-900 flex items-center gap-2"><i class="fa-solid fa-link w-4 text-brand-500"></i>Copy Link</button>
${isOwner || (currentUser && currentUser.is_admin) ? `<button onclick="togglePin(${p.id})" class="w-full text-left px-3 py-2 hover:bg-neutral-100 dark:hover:bg-neutral-900 flex items-center gap-2"><i class="fa-solid fa-thumbtack w-4 ${p.pinned ? 'text-brand-500' : 'text-neutral-400'}"></i>${p.pinned ? 'Unpin from profile' : 'Pin to profile'}</button>` : ''}
      ${p.ap_id ? `<a href="${escapeHtml(p.ap_id)}" target="_blank" rel="noopener" class="w-full block text-left px-3 py-2 hover:bg-neutral-100 dark:hover:bg-neutral-900 flex items-center gap-2"><i class="fa-solid fa-arrow-up-right-from-square w-4 text-neutral-400"></i>View Original</a>` : ''}
      ${!isOwner ? `<button onclick="toggleMute('${jsStr(p.author.username)}',${p.id})" class="w-full text-left px-3 py-2 hover:bg-neutral-100 dark:hover:bg-neutral-900 flex items-center gap-2"><i class="fa-solid fa-user-slash w-4 text-amber-500"></i>Mute @${escapeHtml(p.author.username)}</button>` : ''}
      ${isOwner ? `<button onclick="deletePost(${p.id})" class="w-full text-left px-3 py-2 hover:bg-neutral-100 dark:hover:bg-neutral-900 flex items-center gap-2 text-rose-500"><i class="fa-regular fa-trash-can w-4"></i>Delete</button>` : ''}
    </div>
  </div>`;
}
function copyPostLink(postId) {
  togglePostMenu(postId);
  const url = `${window.location.origin}/posts/${postId}`;
  copyText(url).then(ok => showToast(ok ? 'Link copied 🔗' : url));
}
async function toggleMute(username, postId) {
  togglePostMenu(postId);
  if (!currentUser) return openAuthModal('login');
  try {
    const res = await apiFetch(`/api/users/${encodeURIComponent(username)}/mute`, { method: 'POST' });
    showToast(res.muted ? `Muted @${username} 🚫` : `Unmuted @${username}`);
    if (res.muted) { const el = document.getElementById(`post-${postId}`); if (el) el.remove(); }
  } catch (e) { showToast(e.message); }
}

function renderPostCard(p) {
  const isOwner = currentUser && currentUser.id === p.author.id;
  const cwHtml = p.content_warning
    ? `<div class="mb-2">
        <button onclick="this.parentElement.querySelector('.cw-body').classList.toggle('hidden')" class="w-full px-3 py-1.5 rounded-xl bg-amber-500/10 border border-amber-500/30 text-amber-500 text-xs font-medium flex items-center justify-between gap-2">
          <span>⚠️ CW: ${escapeHtml(p.content_warning)}</span>
          <span><i class="fa-solid fa-chevron-down"></i></span>
        </button>
        <div class="cw-body hidden mt-2">${escapeHtml(p.content)}</div>
      </div>`
    : '';
  const bodySafe = cwHtml ? '' : escapeHtml(p.content);
  const catHtml = p.category && p.category !== 'general'
    ? `<button onclick="setFeedCategory('${jsStr(p.category)}')" class="mt-2 inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-brand-500/10 text-brand-500 text-[10px] font-semibold uppercase tracking-wide hover:bg-brand-500/20 transition"><i class="fa-solid ${categoryIcon(p.category)}"></i>${escapeHtml(p.category)}</button>`
    : '';
  const replyHint = p.in_reply_to_id
    ? `<span class="text-[10px] text-neutral-400"><i class="fa-solid fa-reply mr-1"></i>reply</span>`
    : '';
  const pinHint = p.pinned
    ? `<span class="text-[10px] text-brand-500 font-semibold" title="Pinned to profile"><i class="fa-solid fa-thumbtack mr-1"></i>pinned</span>`
    : '';
  const mediaHtml = mediaGridHtml(p.media);
  const linkHtml = linkPreviewHtml(p.content);
  const bodyHtml = cwHtml ? '' : escapeHtml(p.content);

  return `
    <article id="post-${p.id}" class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 shadow-sm fade-in">
      <div class="flex items-start gap-3">
        <div onclick="openProfile('${jsStr(p.author.username)}')" class="cursor-pointer">${avatarImgHtml(p.author.display_name || p.author.username, p.author.avatar_url, 'w-11 h-11', 'border border-neutral-200 dark:border-neutral-800')}</div>
        <div class="flex-1 min-w-0">
          <div class="flex items-center justify-between gap-2">
            <div class="flex items-center gap-2 min-w-0 cursor-pointer" onclick="openProfile('${jsStr(p.author.username)}')">
              <span class="font-bold text-sm truncate hover:underline">${escapeHtml(p.author.display_name)}</span>
              <span class="text-xs text-neutral-500 truncate">@${escapeHtml(p.author.acct)}</span>
              ${pinHint}
              ${replyHint}
            </div>
            <div class="flex items-center gap-1 shrink-0">
              <span class="text-xs text-neutral-400">${timeAgo(p.created_at)}</span>
              ${postMenuHtml(p)}
            </div>
          </div>

          ${cwHtml}
          ${bodyHtml ? `<div class="mt-1.5 text-[15px] leading-relaxed whitespace-pre-wrap break-words cursor-pointer" onclick="openThread(${p.id})">${bodyHtml}</div>` : ''}
          ${linkHtml}
          ${catHtml}
          ${mediaHtml}

          <!-- Unified action row: Reply, Boost, Favorite, Bookmark, Share -->
          <div class="mt-3 pt-2 grid grid-cols-5 gap-1 text-neutral-500 text-xs border-t border-neutral-200 dark:border-neutral-800">
              <button onclick="startReply(${p.id}, '${jsStr(p.author.username)}')" class="flex flex-col items-center gap-1 py-1.5 rounded-lg hover:bg-brand-500/10 hover:text-brand-500 transition" title="Reply">
                <i class="fa-regular fa-comment"></i><span>${p.replies_count}</span>
              </button>
              <button onclick="toggleBoost(${p.id})" id="boost-btn-${p.id}" class="flex flex-col items-center gap-1 py-1.5 rounded-lg hover:bg-emerald-500/10 hover:text-emerald-500 transition ${p.boosted ? 'text-emerald-500' : ''}" title="Boost">
                <i class="fa-solid fa-retweet"></i><span id="boost-cnt-${p.id}">${p.boosts_count}</span>
              </button>
              <button onclick="toggleLike(${p.id})" id="like-btn-${p.id}" class="flex flex-col items-center gap-1 py-1.5 rounded-lg hover:bg-rose-500/10 hover:text-rose-500 transition ${p.liked ? 'text-rose-500' : ''}" title="Favorite">
                <i class="${p.liked ? 'fa-solid' : 'fa-regular'} fa-heart"></i><span id="like-cnt-${p.id}">${p.likes_count}</span>
              </button>
              <button onclick="toggleBookmark(${p.id})" id="bookmark-btn-${p.id}" class="flex flex-col items-center gap-1 py-1.5 rounded-lg hover:bg-amber-500/10 hover:text-amber-500 transition ${p.bookmarked ? 'text-amber-500' : ''}" title="Bookmark">
                <i id="bookmark-ico-${p.id}" class="${p.bookmarked ? 'fa-solid' : 'fa-regular'} fa-bookmark"></i><span>Save</span>
              </button>
              <button onclick="openShareModal(${p.id})" class="flex flex-col items-center gap-1 py-1.5 rounded-lg hover:bg-brand-500/10 hover:text-brand-500 transition" title="Share">
                <i class="fa-solid fa-share-nodes"></i><span>Share</span>
              </button>
          </div>
          ${!isOwner ? `<div class="mt-1 flex justify-end">
            <button onclick="openReportModal({ postId: ${p.id}, userId: ${p.author.id}, label: 'Reporting post by @${jsStr(p.author.username)}' })" class="text-neutral-400 hover:text-rose-500 transition text-[10px]" title="Report post"><i class="fa-regular fa-flag mr-1"></i>Report</button>
          </div>` : ''}
        </div>
      </div>
    </article>`;
}

async function toggleBookmark(postId) {
  if (!currentUser) return openAuthModal('login');
  try {
    const res = await apiFetch(`/api/posts/${postId}/bookmark`, { method: 'POST' });
    const btn = document.getElementById(`bookmark-btn-${postId}`);
    btn.classList.toggle('text-amber-500', res.bookmarked);
    document.getElementById(`bookmark-ico-${postId}`).className = `${res.bookmarked ? 'fa-solid' : 'fa-regular'} fa-bookmark`;
  } catch (e) { showToast(e.message); }
}

// --- Post Actions ---
async function submitPost() {
  const input = document.getElementById('postContent');
  const content = input.value.trim();
  const cw = document.getElementById('cwInput').value.trim();
  const visibility = document.getElementById('postVisibility').value;
  const category = document.getElementById('postCategory')?.value || 'general';
  if (!content && !uploadedMedia.length) return showToast('Write something first!');

  try {
    await apiFetch('/api/posts', {
      method: 'POST',
      body: JSON.stringify({
        content,
        content_warning: cw,
        visibility,
        category,
        in_reply_to_id: replyToPostId,
        media_ids: uploadedMedia.map(m => m.id),
      }),
    });
    input.value = '';
    document.getElementById('cwInput').value = '';
    document.getElementById('cwInput').classList.add('hidden');
    document.getElementById('charCount').textContent = '0 / 5000';
    uploadedMedia = [];
    document.getElementById('mediaPreview').innerHTML = '';
    closeComposer();
    showToast('Posted! 🚀');
    await refreshCurrentView();
  } catch (e) {
    showToast(e.message);
  }
}

async function toggleLike(postId) {
  if (!currentUser) return openAuthModal('login');
  try {
    const res = await apiFetch(`/api/posts/${postId}/like`, { method: 'POST' });
    const btn = document.getElementById(`like-btn-${postId}`);
    btn.innerHTML = `<i class="${res.liked ? 'fa-solid' : 'fa-regular'} fa-heart"></i><span id="like-cnt-${postId}">${res.likes_count}</span>`;
    btn.classList.toggle('text-rose-500', res.liked);
    btn.classList.toggle('font-bold', res.liked);
  } catch (e) {
    showToast(e.message);
  }
}

async function toggleBoost(postId) {
  if (!currentUser) return openAuthModal('login');
  try {
    const res = await apiFetch(`/api/posts/${postId}/boost`, { method: 'POST' });
    const btn = document.getElementById(`boost-btn-${postId}`);
    document.getElementById(`boost-cnt-${postId}`).textContent = res.boosts_count;
    btn.classList.toggle('text-emerald-500', res.boosted);
    btn.classList.toggle('font-bold', res.boosted);
  } catch (e) {
    showToast(e.message);
  }
}

async function deletePost(postId) {
  try {
    await apiFetch(`/api/posts/${postId}`, { method: 'DELETE' });
    document.getElementById(`post-${postId}`)?.remove();
    showToast('Post deleted');
    loadInstanceStats();
  } catch (e) {
    showToast(e.message);
  }
}

function openComposer() {
  if (!currentUser) return openAuthModal('login');
  document.getElementById('composeModal').classList.remove('hidden');
  document.getElementById('postContent').focus();
}

function closeComposer() {
  document.getElementById('composeModal').classList.add('hidden');
  clearReply();
}

function startReply(postId, username) {
  if (!currentUser) return openAuthModal('login');
  replyToPostId = postId;
  document.getElementById('replyBanner').classList.remove('hidden');
  document.getElementById('replyBannerText').textContent = `Replying to @${username}`;
  document.getElementById('composeModal').classList.remove('hidden');
  document.getElementById('postContent').focus();
}

function clearReply() {
  replyToPostId = null;
  document.getElementById('replyBanner').classList.add('hidden');
}

let threadPrevView = null; // timeline/profile view to return to from a thread
// Back from a thread: re-enter the view we came from (navTo only covers the sidebar views).
function threadBackAction() {
  if (threadPrevView === 'profile' && currentProfileUser) return openProfile(currentProfileUser);
  if (threadPrevView) return navTo(threadPrevView);
  history.back();
}
async function openThread(postId) {
  if (currentView !== 'thread') threadPrevView = currentView; // keep the landing view across refresh
  currentView = 'thread';
  // Back button: return to the view we came from.
  const titleEl = document.getElementById('viewTitle');
  titleEl.innerHTML = `<button onclick="threadBackAction()" class="inline-flex items-center gap-1.5 mr-2 text-sm font-semibold text-brand-500 hover:underline" title="Back"><i class="fa-solid fa-arrow-left"></i>Back</button><i class="fa-regular fa-comments mr-2 text-brand-500"></i>Thread`;
  document.getElementById('feedTabs').classList.add('hidden');
  const container = document.getElementById('mainContent');
  try {
    const data = await apiFetch(`/api/posts/${postId}`);
    // --- Inline reply composer (below the original post, above replies) ---
    const replyBox = currentUser ? inlineReplyComposerHtml(postId, data.author?.username || '') : '';
    // --- Original Post with detailed metadata ---
    let html = `<div class="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-wide text-neutral-400 px-1">
        <i class="fa-solid fa-thumbtack text-brand-500"></i>Original Post
      </div>`;
    html += renderMetaRow(data);
    html += renderPostCard(data);
    html += replyBox;
    html += `<div class="flex items-center justify-between gap-2 px-1 pt-2">
        <span class="text-[11px] font-semibold uppercase tracking-wide text-neutral-400">
          <i class="fa-solid fa-comments mr-1 text-brand-500"></i>Replies (${(data.replies || []).length})
        </span>
        <button onclick="openThread(${postId})" class="text-xs text-brand-500 hover:underline"><i class="fa-solid fa-rotate-right mr-1"></i>Refresh</button>
      </div>`;
    if (data.replies && data.replies.length) {
      html += `<div class="pl-4 sm:pl-6 border-l-2 border-brand-500/30 space-y-3">${data.replies.map(renderPostCard).join('')}</div>`;
    } else {
      html += `<div class="text-center py-6 text-xs text-slate-400">No replies yet. Be the first to reply.</div>`;
    }
    container.innerHTML = html;
    parseTwemoji(container);
  } catch (e) {
    container.innerHTML = `<div class="p-6 text-center text-rose-500">${escapeHtml(e.message)}</div>`;
  }
}

// Detailed metadata row shown above the original post in a thread: full timestamp + visibility.
function renderMetaRow(p) {
  return `<div class="flex flex-wrap items-center gap-x-3 gap-y-1 px-1 pb-2 mb-1 border-b border-neutral-200 dark:border-neutral-800 text-[11px] text-neutral-500">
    <span title="${escapeHtml(p.created_at || '')}"><i class="fa-regular fa-clock mr-1"></i>${escapeHtml(fullTimestamp(p.created_at))}</span>
    ${p.author?.acct ? `<span class="hidden sm:inline">·</span><span class="hidden sm:inline">@${escapeHtml(p.author.acct)}</span>` : ''}
    ${visibilityBadgeHtml(p.visibility)}
  </div>`;
}

// Inline reply composer: media upload, CW toggle, visibility selector, submit.
function inlineReplyComposerHtml(postId, username) {
  return `<div class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-brand-500/30 p-3">
    <div class="flex items-center gap-2 mb-2 text-xs">
      <i class="fa-solid fa-feather-pointed text-brand-500"></i>
      <span class="font-semibold">Reply to <span class="text-brand-500">@${escapeHtml(username)}</span></span>
    </div>
    <textarea id="inlineReplyInput" rows="2" placeholder="Write a reply…"
      class="w-full bg-transparent resize-none outline-none text-sm placeholder-neutral-400"></textarea>
    <div id="inlineReplyCwWrap" class="hidden mb-2">
      <input id="inlineReplyCw" type="text" placeholder="Content warning (optional)" class="w-full px-3 py-1.5 rounded-xl bg-neutral-100 dark:bg-neutral-900 text-sm outline-none" />
    </div>
    <div id="inlineReplyMediaPreview" class="flex flex-wrap gap-2 mb-2"></div>
    <div class="flex items-center justify-between gap-2 pt-2 border-t border-neutral-200 dark:border-neutral-800">
      <div class="flex items-center gap-1.5">
        <label class="cursor-pointer p-2 rounded-xl hover:bg-neutral-100 dark:hover:bg-neutral-900 text-sm text-neutral-500" title="Attach image or video">
          <i class="fa-regular fa-image"></i>
          <input id="inlineReplyMediaFile" type="file" accept="image/*,video/*" class="hidden" onchange="handleInlineReplyMedia(this)" />
        </label>
        <button type="button" onclick="document.getElementById('inlineReplyCwWrap').classList.toggle('hidden')" class="px-2.5 py-1.5 rounded-xl hover:bg-neutral-100 dark:hover:bg-neutral-900 text-xs font-semibold text-neutral-500" title="Content Warning">
          <i class="fa-solid fa-triangle-exclamation mr-1"></i>CW
        </button>
        <select id="inlineReplyVis" class="text-xs bg-neutral-100 dark:bg-neutral-900 rounded-xl px-2 py-1.5 outline-none border border-neutral-200 dark:border-neutral-800">
          <option value="public">Public</option>
          <option value="unlisted">Unlisted</option>
          <option value="followers">Followers</option>
          <option value="direct">Direct</option>
        </select>
      </div>
      <button onclick="submitInlineReply(${postId})" class="px-4 py-2 rounded-xl bg-brand-500 hover:bg-brand-600 text-white font-semibold text-xs">
        <i class="fa-solid fa-paper-plane mr-1"></i>Reply
      </button>
    </div>
  </div>`;
}

let inlineReplyMedia = [];
function handleInlineReplyMedia(input) {
  const file = input.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append('file', file);
  apiFetch('/api/media/upload', { method: 'POST', body: fd })
    .then(media => {
      inlineReplyMedia.push(media);
      document.getElementById('inlineReplyMediaPreview').innerHTML = inlineReplyMedia.map((m, i) =>
        `<div class="relative">${mediaThumbnailHtml(m)}
          <button onclick="removeSelectedMedia(${i})" class="absolute -top-1.5 -right-1.5 w-5 h-5 rounded-full bg-rose-500 text-white text-xs">×</button></div>`
      ).join('');
      showToast(media.media_type === 'video' ? 'Video attached 🎬' : 'Image attached 🖼️');
    })
    .catch(e => showToast(e.message));
  input.value = '';
}
function removeSelectedMedia(i) {
  inlineReplyMedia.splice(i, 1);
  document.getElementById('inlineReplyMediaPreview').innerHTML = inlineReplyMedia.map((m, idx) =>
    `<div class="relative">${mediaThumbnailHtml(m)}
      <button onclick="removeSelectedMedia(${idx})" class="absolute -top-1.5 -right-1.5 w-5 h-5 rounded-full bg-rose-500 text-white text-xs">×</button></div>`
  ).join('');
}
async function submitInlineReply(postId) {
  if (!currentUser) return openAuthModal('login');
  const input = document.getElementById('inlineReplyInput');
  const content = input.value.trim();
  if (!content && !inlineReplyMedia.length) return showToast('Write a reply first!');
  try {
    await apiFetch('/api/posts', {
      method: 'POST',
      body: JSON.stringify({
        content,
        content_warning: document.getElementById('inlineReplyCw')?.value.trim() || '',
        visibility: document.getElementById('inlineReplyVis')?.value || 'public',
        in_reply_to_id: postId,
        media_ids: inlineReplyMedia.map(m => m.id),
      }),
    });
    inlineReplyMedia = [];
    showToast('Reply posted 💬');
    await openThread(postId);
  } catch (e) { showToast(e.message); }
}

// --- Media Upload ---
function mediaThumbnailHtml(m) {
  const url = escapeHtml(m.url);
  if (m.media_type === 'video') {
    return `<video src="${url}" class="w-16 h-16 object-cover rounded-xl border border-neutral-200 dark:border-neutral-800" muted playsinline preload="metadata"></video>`;
  }
  return `<img src="${url}" class="w-16 h-16 object-cover rounded-xl border border-neutral-200 dark:border-neutral-800" />`;
}

async function handleMediaUpload(input) {
  const file = input.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append('file', file);
  try {
    const media = await apiFetch('/api/media/upload', { method: 'POST', body: fd });
    uploadedMedia.push(media);
    renderMediaPreview();
    showToast(media.media_type === 'video' ? 'Video attached 🎬' : 'Image attached 🖼️');
  } catch (e) {
    showToast(e.message);
  }
  input.value = '';
}

function renderMediaPreview() {
  const el = document.getElementById('mediaPreview');
  el.innerHTML = uploadedMedia.map((m, idx) => `
    <div class="relative">
      ${mediaThumbnailHtml(m)}
      <button onclick="removeMedia(${idx})" class="absolute -top-1.5 -right-1.5 w-5 h-5 rounded-full bg-rose-500 text-white text-xs">✕</button>
    </div>
  `).join('');
}

function removeMedia(idx) {
  uploadedMedia.splice(idx, 1);
  renderMediaPreview();
}

// --- Emoji Picker & CW ---
function initEmojiPicker() {
  const picker = document.getElementById('emojiPicker');
  picker.innerHTML = QUICK_EMOJIS.map(e =>
    `<button type="button" onclick="insertEmoji('${e}')" class="p-1.5 rounded-lg hover:bg-white dark:hover:bg-slate-700 transition">${e}</button>`
  ).join('');
  parseTwemoji(picker);
}

function toggleEmojiPicker() {
  document.getElementById('emojiPicker').classList.toggle('hidden');
}

function insertEmoji(e) {
  const ta = document.getElementById('postContent');
  ta.value += e;
  ta.focus();
  document.getElementById('charCount').textContent = `${ta.value.length} / 5000`;
}

function toggleCW() {
  document.getElementById('cwInput').classList.toggle('hidden');
}

// --- Profile & Explore ---
async function openProfile(username) {
  if (!username) return;
  currentView = 'profile';
  currentProfileUser = username;
  document.getElementById('viewTitle').innerHTML = `<i class="fa-solid fa-user mr-2 text-brand-500"></i>@${escapeHtml(username)}`;
  const container = document.getElementById('mainContent');
  try {
    const data = await apiFetch(`/api/users/${encodeURIComponent(username)}`);
    const u = data.user;
    const isSelf = currentUser && currentUser.username === u.username;
    const followBtn = isSelf
      ? `<button onclick="openEditProfile()" class="px-4 py-1.5 rounded-xl border border-neutral-300 dark:border-neutral-700 text-xs font-semibold"><i class="fa-solid fa-pen-to-square mr-1"></i>Edit Profile</button>`
      : `<div class="flex items-center gap-2">
           <button onclick="toggleFollow('${jsStr(u.username)}')" id="followBtn" class="px-4 py-1.5 rounded-xl ${u.is_following ? 'bg-neutral-200 dark:bg-neutral-800' : 'bg-brand-500 text-white'} text-xs font-semibold">${u.is_following ? 'Following ✓' : (u.follow_pending ? 'Requested ⏳' : 'Follow +')}</button>
           <button onclick="openReportModal({ userId: ${u.id}, label: 'Reporting user @${jsStr(u.username)}' })" class="px-2.5 py-1.5 rounded-xl border border-neutral-300 dark:border-neutral-700 text-neutral-500 hover:text-rose-500 text-xs" title="Report user"><i class="fa-regular fa-flag"></i></button>
         </div>`;

    const bannerHtml = u.header_url
      ? `<img src="${escapeHtml(u.header_url)}" class="w-full h-36 sm:h-44 object-cover" alt="Profile banner" />`
      : `<div class="w-full h-28 bg-gradient-to-r from-brand-600/30 to-purple-600/30"></div>`;

    let html = `
      <div class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 overflow-hidden shadow-sm fade-in">
        ${bannerHtml}
        <div class="p-5">
          <div class="flex items-start justify-between gap-4">
            <div class="flex items-center gap-4 -mt-10">
              ${avatarImgHtml(u.display_name || u.username, u.avatar_url, 'w-20 h-20', 'border-4 border-[#ffffff] dark:border-[#000000]')}
              <div class="pt-6">
                <h2 class="font-bold text-lg">${escapeHtml(u.display_name)}</h2>
                <div class="text-xs text-neutral-500">@${escapeHtml(u.acct)}</div>
              </div>
            </div>
            ${followBtn}
          </div>
          ${u.bio ? `<p class="mt-3 text-sm text-neutral-600 dark:text-neutral-300">${escapeHtml(u.bio)}</p>` : ''}
          <div class="mt-4 flex gap-5 text-xs text-neutral-500">
            <button onclick="openFollowList('${jsStr(u.username)}','followers')" class="hover:text-brand-500 transition" title="View followers"><strong class="text-neutral-900 dark:text-white">${u.followers_count}</strong> Followers</button>
            <button onclick="openFollowList('${jsStr(u.username)}','following')" class="hover:text-brand-500 transition" title="View following"><strong class="text-neutral-900 dark:text-white">${u.following_count}</strong> Following</button>
            <span><strong class="text-neutral-900 dark:text-white">${data.posts.length}</strong> Posts</span>
          </div>
        </div>
      </div>`;
    html += data.posts.length
      ? data.posts.map(renderPostCard).join('')
      : '';
    const ownIds = new Set(data.posts.map(p => p.id));
    const boosted = (data.boosted || []).filter(p => !ownIds.has(p.id));
    if (!u.is_remote && boosted.length) {
      html += `<div class="px-1 pt-2 text-[11px] font-semibold uppercase tracking-wide text-neutral-400">
          <i class="fa-solid fa-retweet mr-1 text-emerald-500"></i>Boosted
        </div>`;
      html += boosted.map(renderBoostCard).join('');
    }
    if (u.is_remote) {
      const remote = data.remote_posts || [];
      // Locally-mirrored posts already rendered above; only the live outbox
      // extras need their own header, and the empty state must not claim there
      // are no posts when the mirror had some.
      if (remote.length) {
        html += `<div class="flex items-center justify-between px-1 pt-2 text-[11px] font-semibold uppercase tracking-wide text-neutral-400">
            <span><i class="fa-solid fa-earth-americas mr-1 text-brand-500"></i>Latest from ${escapeHtml(u.domain)}</span>
            <a href="${escapeHtml(u.remote_url || u.ap_id || '#')}" target="_blank" rel="noopener" class="normal-case text-brand-500 hover:underline">Open original</a>
          </div>`;
        html += remote.map(r => renderRemotePost(r, u)).join('');
      } else if (!data.posts.length) {
        html += `<div class="text-center py-8 text-neutral-400 text-sm">No public posts available from this server yet.</div>`;
      }
    } else if (!data.posts.length && !boosted.length) {
      html += `<div class="text-center py-8 text-neutral-400 text-sm">No posts yet.</div>`;
    }
    container.innerHTML = html;
    parseTwemoji(container);
  } catch (e) {
    showToast(e.message);
  }
}

function renderBoostCard(p) {
  return `
    <div class="flex items-center gap-2 px-2 -mb-2 text-[11px] text-neutral-500">
      <i class="fa-solid fa-retweet text-emerald-500"></i>
      <span>Boosted ${timeAgo(p.boosted_at)} ago</span>
    </div>` + renderPostCard(p);
}

function renderRemotePost(r, u) {
  return `
    <article class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 shadow-sm fade-in">
      <div class="flex items-start gap-3">
        ${avatarImgHtml(u.display_name || u.username, u.avatar_url, 'w-11 h-11', 'border border-neutral-200 dark:border-neutral-800')}
        <div class="flex-1 min-w-0">
          <div class="flex items-center justify-between gap-2">
            <div class="flex items-center gap-2 min-w-0">
              <span class="font-bold text-sm truncate">${escapeHtml(u.display_name)}</span>
              <span class="text-xs text-neutral-500 truncate">@${escapeHtml(u.acct)}</span>
            </div>
            <span class="text-xs text-neutral-400 shrink-0">${timeAgo(r.published)}</span>
          </div>
          ${r.content_warning ? `<div class="mb-2 px-3 py-1.5 rounded-xl bg-amber-500/10 border border-amber-500/30 text-amber-500 text-xs font-medium">⚠️ CW: ${escapeHtml(r.content_warning)}</div>` : ''}
          <div class="mt-1.5 text-[15px] leading-relaxed whitespace-pre-wrap break-words">${escapeHtml(r.content)}</div>
          <div class="mt-3 pt-2 flex items-center gap-3 text-xs text-neutral-500">
            <a href="${escapeHtml(r.url)}" target="_blank" rel="noopener" class="hover:text-brand-500"><i class="fa-solid fa-arrow-up-right-from-square mr-1"></i>View on origin</a>
            <button onclick="openShareModalRemote('${jsStr(r.url)}')" class="hover:text-brand-500"><i class="fa-solid fa-share-nodes mr-1"></i>Share</button>
          </div>
        </div>
      </div>
    </article>`;
}

function openShareModalRemote(url) {
  shareTargetId = null;
  document.getElementById('shareUrlInput').value = url;
  const nativeBtn = document.getElementById('shareNativeBtn');
  if (nativeBtn) nativeBtn.classList.toggle('hidden', !navigator.share);
  document.getElementById('shareModal').classList.remove('hidden');
  document.getElementById('shareModal').dataset.remoteUrl = url;
}

async function toggleFollow(username) {
  if (!currentUser) return openAuthModal('login');
  try {
    const res = await apiFetch(`/api/users/${encodeURIComponent(username)}/follow`, { method: 'POST' });
    await openProfile(username);
    showToast(res.following ? `Followed @${username}` : `Unfollowed @${username}`);
  } catch (e) {
    showToast(e.message);
  }
}

async function loadExplore(query = '') {
  const container = document.getElementById('mainContent');
  const q = (query || '').trim();
  // Doing an active search: run the smart resolver.
  if (q) {
    return smartExploreQuery(q, container);
  }
  // Empty query: show a unified search box + "Suggested & Active Accounts".
  container.innerHTML = `
    <div class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-3 shadow-sm">
      <div class="flex items-center gap-2">
        <i class="fa-solid fa-magnifying-glass text-brand-500"></i>
        <input id="userSearchInput" type="text" placeholder="Search by name or keyword…"
          class="flex-1 bg-transparent outline-none text-sm px-2"
          onkeydown="if(event.key==='Enter')loadExplore(this.value)" />
        <button onclick="loadExplore(document.getElementById('userSearchInput').value)"
          class="px-4 py-1.5 rounded-xl bg-brand-500 hover:bg-brand-600 text-white text-xs font-semibold shrink-0">Search</button>
      </div>
      <p class="text-[11px] text-slate-400 px-2 pt-2">Search by name, keyword, or full
        <span class="font-mono">@user@domain</span> handle across the Fediverse.</p>
    </div>`;
  try {
    const data = await apiFetch('/api/users/search?q=&limit=20');
    const local = data.local || [];
    container.innerHTML += `
      <div class="px-1 pt-3 pb-1 text-xs font-semibold text-slate-500"><i class="fa-solid fa-user-plus mr-1.5 text-brand-500"></i>Suggested & Active Accounts</div>
      <div class="text-center py-6 text-slate-400 text-sm">Loading suggested accounts…</div>`;
    // Suggested = local users first, then recently added remote accounts.
    const suggested = local;
    const listHtml = suggested.length
      ? suggested.map(u => userCardHtml(u)).join('')
      : `<div class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-6 text-center text-slate-400 text-sm">No accounts yet — be the first to join!</div>`;
    container.innerHTML = container.innerHTML.replace(
      '<div class="text-center py-6 text-slate-400 text-sm">Loading suggested accounts…</div>', listHtml);
  } catch (e) {
    showToast(e.message);
  }
  parseTwemoji(container);
}

// Smart query: handle/URL → fetch; keyword → search; always render search box.
async function smartExploreQuery(q, container) {
  let html = `
    <div class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-3 shadow-sm">
      <div class="flex items-center gap-2">
        <i class="fa-solid fa-magnifying-glass text-brand-500"></i>
        <input id="userSearchInput" type="text" value="${escapeHtml(q)}"
          placeholder="Search by name, keyword, or @user@domain…"
          class="flex-1 bg-transparent outline-none text-sm px-2"
          onkeydown="if(event.key==='Enter')loadExplore(this.value)" />
        <button onclick="loadExplore(document.getElementById('userSearchInput').value)"
          class="px-4 py-1.5 rounded-xl bg-brand-500 hover:bg-brand-600 text-white text-xs font-semibold shrink-0">Search</button>
      </div>
      <p class="text-[11px] text-slate-400 px-2 pt-2">Search by name, keyword, or full
        <span class="font-mono">@user@domain</span> handle across the Fediverse.</p>
    </div>`;
  container.innerHTML = html;

  try {
    // Handle or actor/post URL → resolve via ActivityPub/WebFinger.
    if (q.startsWith('@') || /@[\w.-]+\.[a-z]{2,}/i.test(q) || /^https?:\/\//.test(q)) {
      const handle = q.replace(/^@/, '');
      if (/^https?:\/\//.test(q)) {
        // Post URL on our instance → thread; remote actor URL → resolve.
        const m = q.match(/\/posts\/(\d+)/);
        if (m) { container.innerHTML = html; return openThread(Number(m[1])); }
        showToast('Fetching remote account…');
      }
      const user = await apiFetch(`/api/users/resolve?handle=${encodeURIComponent(handle)}`);
      container.innerHTML = html + userCardHtml(user);
      parseTwemoji(container);
      return;
    }

    // Plain keyword → local + federated account search.
    const data = await apiFetch(`/api/users/search?q=${encodeURIComponent(q)}&limit=10`);
    const users = data.local || [];
    const remote = data.remote || [];
    if (!users.length && !remote.length) {
      container.innerHTML = html + `
        <div class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-8 text-center text-sm text-slate-400">
          <div class="text-3xl mb-2">🔍</div>No users found for “${escapeHtml(q)}”.
        </div>`;
      parseTwemoji(container);
      return;
    }
    if (users.length) {
      container.innerHTML += `<div class="px-1 pt-3 pb-1 text-xs font-semibold text-slate-500">On this server</div>`;
      container.innerHTML += users.map(u => userCardHtml(u)).join('');
    }
    if (remote.length) {
      container.innerHTML += `<div class="px-1 pt-3 pb-1 text-xs font-semibold text-slate-500">Across the Fediverse</div>`;
      container.innerHTML += remote.map(r => `
        <div class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-4 flex items-center gap-3">
          ${avatarImgHtml(r.display_name || r.acct, r.avatar_url, 'w-11 h-11', '')}
          <div class="min-w-0 flex-1">
            <div class="font-bold text-sm truncate">${escapeHtml(r.display_name)}</div>
            <div class="text-xs text-slate-500 truncate">@${escapeHtml(r.acct)}</div>
            ${r.bio ? `<div class="text-xs text-slate-400 truncate mt-0.5">${escapeHtml(r.bio)}</div>` : ''}
          </div>
          <button onclick="importRemote('${jsStr(r.acct)}')" class="text-xs px-3 py-1.5 rounded-xl bg-brand-500 hover:bg-brand-600 text-white font-semibold shrink-0">Follow</button>
        </div>`).join('');
    }
    parseTwemoji(container);
  } catch (e) {
    container.innerHTML = html + `<div class="p-6 text-center text-rose-500 text-sm">${escapeHtml(e.message)}</div>`;
  }
}

function userCardHtml(u) {
  const isRemote = !!u.is_remote;
  const followBtn = isRemote
    ? `<button onclick="event.stopPropagation(); importRemote('${jsStr(u.acct)}')" class="text-xs px-3 py-1.5 rounded-xl bg-brand-500 hover:bg-brand-600 text-white font-semibold shrink-0">Follow</button>`
    : `<button onclick="event.stopPropagation(); toggleFollow('${jsStr(u.username)}')" class="text-xs px-3 py-1.5 rounded-xl border border-neutral-300 dark:border-neutral-700 hover:bg-neutral-100 dark:hover:bg-neutral-900 shrink-0">Follow</button>`;
  return `
    <div onclick="openProfile('${jsStr(u.username)}')" class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-4 flex items-center gap-3 cursor-pointer hover:border-brand-500 transition">
      ${avatarImgHtml(u.display_name || u.username, u.avatar_url, 'w-11 h-11', '')}
      <div class="min-w-0 flex-1">
        <div class="font-bold text-sm truncate">${escapeHtml(u.display_name)}</div>
        <div class="text-xs text-slate-500 truncate">@${escapeHtml(u.acct)}${isRemote ? ' <span class="text-[10px] px-1 rounded bg-brand-500/15 text-brand-500">remote</span>' : ''}</div>
        ${u.bio ? `<div class="text-xs text-slate-400 truncate mt-0.5">${escapeHtml(u.bio)}</div>` : ''}
      </div>
      ${followBtn}
    </div>`;
}

async function importRemote(acct) {
  showToast('Adding @' + acct + '…');
  try {
    const user = await apiFetch(`/api/users/resolve?handle=${encodeURIComponent(acct)}`);
    showToast('Added @' + acct);
    await openProfile(user.username);
  } catch (e) {
    showToast(e.message, /reject|authorized|signed/i.test(e.message) ? 'error' : 'info');
  }
}

// --- Notifications ---
async function refreshNotificationsBadge() {
  if (!currentUser) return;
  try {
    const notifs = await apiFetch('/api/notifications');
    const unread = notifs.filter(n => !n.read).length;
    const badge = document.getElementById('notifBadge');
    if (unread > 0) {
      badge.textContent = unread;
      badge.classList.remove('hidden');
    } else {
      badge.classList.add('hidden');
    }
  } catch {}
}

async function loadNotifications() {
  const container = document.getElementById('mainContent');
  try {
    const notifs = await apiFetch('/api/notifications');
    await apiFetch('/api/notifications/read', { method: 'POST' });
    document.getElementById('notifBadge').classList.add('hidden');
    if (!notifs.length) {
      container.innerHTML = `<div class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-8 text-center text-slate-400">No notifications yet 🔔</div>`;
      parseTwemoji(container);
      return;
    }
    const icons = { like: '❤️ liked your post', boost: '🔁 boosted your post', reply: '💬 replied to your post', follow: '👤 followed you', mention: '📣 mentioned you' };
    container.innerHTML = notifs.map(n => `
      <div class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-4 flex items-center justify-between gap-3">
        <div class="flex items-center gap-3">
          <img src="${escapeHtml(n.from_user?.avatar_url || '/static/default-avatar.svg')}" class="w-9 h-9 rounded-full object-cover" />
          <div class="text-sm">
            <span class="font-bold cursor-pointer hover:underline" onclick="openProfile('${jsStr(n.from_user?.username || '')}')">${escapeHtml(n.from_user?.display_name || 'Someone')}</span>
            <span class="text-slate-500"> ${icons[n.type] || n.type}</span>
          </div>
        </div>
        <span class="text-xs text-slate-400">${timeAgo(n.created_at)}</span>
      </div>
    `).join('');
    parseTwemoji(container);
  } catch (e) {
    showToast(e.message);
  }
}

async function loadBookmarks() {
  const container = document.getElementById('mainContent');
  try {
    const posts = await apiFetch('/api/bookmarks');
    if (!posts.length) {
      container.innerHTML = `<div class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-8 text-center text-slate-400">No bookmarks yet 🔖</div>`;
      parseTwemoji(container);
      return;
    }
    container.innerHTML = posts.map(renderPostCard).join('');
    parseTwemoji(container);
  } catch (e) {
    container.innerHTML = `<div class="p-6 text-center text-rose-500">${escapeHtml(e.message)}</div>`;
  }
}

// --- Auth & Edit Profile Modals ---
function openAuthModal(mode = 'login') {
  authMode = mode;
  const reg = document.getElementById('registerFields');
  const title = document.getElementById('authTitle');
  const sw = document.getElementById('authSwitchBtn');
  document.getElementById('authError').classList.add('hidden');

  if (mode === 'register') {
    reg.classList.remove('hidden');
    title.textContent = 'Create Account';
    sw.textContent = 'Already have an account? Sign In';
  } else {
    reg.classList.add('hidden');
    title.textContent = 'Sign In';
    sw.textContent = 'Need an account? Register';
  }
  document.getElementById('authModal').classList.remove('hidden');
}

function closeAuthModal() {
  document.getElementById('authModal').classList.add('hidden');
}

function switchAuthMode() {
  openAuthModal(authMode === 'login' ? 'register' : 'login');
}

async function submitAuth(e) {
  e.preventDefault();
  const username = document.getElementById('authUsername').value.trim();
  const password = document.getElementById('authPassword').value;
  const errEl = document.getElementById('authError');
  errEl.classList.add('hidden');

  try {
    let data;
    if (authMode === 'register') {
      const email = document.getElementById('authEmail').value.trim();
      const display_name = document.getElementById('authDisplayName').value.trim();
      data = await apiFetch('/api/auth/register', {
        method: 'POST',
        body: JSON.stringify({ username, email, password, display_name }),
      });
    } else {
      data = await apiFetch('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      });
    }
    token = data.token;
    currentUser = data.user;
    localStorage.setItem('fedi_token', token);
    closeAuthModal();
    updateAuthUI();
    await loadInstanceStats();
    await refreshCurrentView();
    registerServiceWorkerPush();
    if (data.verification_email_sent) showToast('Check your inbox to verify your email 📧');
    else showToast(`Welcome, @${currentUser.username}! 🎉`);
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove('hidden');
  }
}

function logout() {
  token = '';
  currentUser = null;
  localStorage.removeItem('fedi_token');
  updateAuthUI();
  navTo('public');
  showToast('Signed out');
}

// --- Passwordless magic-link sign-in ---
function openMagicModal() {
  closeAuthModal();
  document.getElementById('magicError').classList.add('hidden');
  document.getElementById('magicRequestStep').classList.remove('hidden');
  document.getElementById('magicSentStep').classList.add('hidden');
  document.getElementById('magicProfileStep').classList.add('hidden');
  document.getElementById('magicModal').classList.remove('hidden');
  document.getElementById('magicEmail').focus();
}
function closeMagicModal() {
  document.getElementById('magicModal').classList.add('hidden');
}
async function requestMagicLink() {
  const email = document.getElementById('magicEmail').value.trim();
  const errEl = document.getElementById('magicError');
  errEl.classList.add('hidden');
  try {
    await apiFetch('/api/auth/magic-link', { method: 'POST', body: JSON.stringify({ email }) });
    document.getElementById('magicRequestStep').classList.add('hidden');
    document.getElementById('magicSentStep').classList.remove('hidden');
  } catch (e) {
    errEl.textContent = e.message;
    errEl.classList.remove('hidden');
  }
}
let magicSignupToken = '';
async function completeMagicSignup() {
  const errEl = document.getElementById('magicError');
  errEl.classList.add('hidden');
  try {
    const data = await apiFetch('/api/auth/magic-link/register', {
      method: 'POST',
      body: JSON.stringify({
        signup_token: magicSignupToken,
        username: document.getElementById('magicUsername').value.trim(),
        display_name: document.getElementById('magicDisplayName').value.trim(),
      }),
    });
    finishLogin(data.token, data.user);
    closeMagicModal();
    showToast(`Welcome, @${data.user.username}! 🎉`);
  } catch (e) {
    errEl.textContent = e.message;
    errEl.classList.remove('hidden');
  }
}
async function togglePin(postId) {
  togglePostMenu(postId);
  try {
    const res = await apiFetch(`/api/posts/${postId}/pin`, { method: 'POST' });
    showToast(res.pinned ? 'Pinned to profile 📌' : 'Unpinned');
    refreshCurrentView();
  } catch (e) { showToast(e.message, 'error'); }
}
async function adminUploadLogo(input) {
  const file = input.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append('file', file);
  try {
    const res = await apiFetch('/api/admin/logo', { method: 'POST', body: fd });
    showToast('Logo updated 🖼️');
    loadInstanceStats();
    loadAdminPanel();
  } catch (e) { showToast(e.message, 'error'); }
}
async function adminDeleteLogo() {
  try {
    await apiFetch('/api/admin/logo', { method: 'DELETE' });
    showToast('Logo removed');
    loadInstanceStats();
    loadAdminPanel();
  } catch (e) { showToast(e.message, 'error'); }
}
// Swap the globe icon for the admin-uploaded instance logo in both headers.
function applyInstanceLogo(url) {
  if (!url) return;
  document.querySelectorAll('a .fa-globe').forEach(icon => {
    const img = document.createElement('img');
    img.src = url;
    img.alt = 'Logo';
    img.className = icon.className.replace('fa-globe', '') + ' object-contain';
    img.style.maxHeight = '1.6em';
    icon.replaceWith(img);
  });
}

// --- Followers / Following list view ---
async function openFollowList(username, kind) {
  currentView = 'followlist';
  const title = kind === 'followers' ? 'Followers' : 'Following';
  document.getElementById('viewTitle').innerHTML = `<i class="fa-solid fa-users mr-2 text-brand-500"></i>@${escapeHtml(username)} · ${title}`;
  const container = document.getElementById('mainContent');
  container.innerHTML = `<div class="text-center py-10 text-slate-400">Loading…</div>`;
  try {
    const users = await apiFetch(`/api/users/${encodeURIComponent(username)}/${kind}_list`);
    container.innerHTML = users.length
      ? `<div class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 divide-y divide-neutral-200 dark:divide-neutral-800">` +
        users.map(u => `
          <div class="flex items-center justify-between gap-3 p-4">
            <div class="flex items-center gap-3 min-w-0 cursor-pointer" onclick="openProfile('${jsStr(u.username)}')">
              ${avatarImgHtml(u.display_name, u.avatar_url, 'w-10 h-10')}
              <div class="min-w-0">
                <div class="font-bold text-sm truncate">${escapeHtml(u.display_name)}</div>
                <div class="text-xs text-neutral-500 truncate">@${escapeHtml(u.acct)}${u.is_remote ? ' <span class="text-[10px] px-1 rounded bg-brand-500/15 text-brand-500">remote</span>' : ''}</div>
              </div>
            </div>
          </div>`).join('') + `</div>`
      : `<div class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 p-8 text-center text-slate-400">Nobody here yet.</div>`;
    parseTwemoji(container);
  } catch (e) {
    container.innerHTML = `<div class="p-6 text-center text-rose-500">${escapeHtml(e.message)}</div>`;
  }
}

// --- Change email ---
async function submitChangeEmail() {
  const errEl = document.getElementById('changeEmailError');
  errEl.classList.add('hidden');
  try {
    const res = await apiFetch('/api/auth/me/email', {
      method: 'POST',
      body: JSON.stringify({
        password: document.getElementById('changeEmailPassword').value,
        email: document.getElementById('changeEmailValue').value.trim(),
      }),
    });
    closeChangeEmailModal();
    if (currentUser) { currentUser.email = res.email; currentUser.email_verified = res.verified; }
    updateAuthUI();
    showToast(res.verified ? 'Email updated & verified ✅' : 'Email updated — check your inbox to verify 📧');
  } catch (e) {
    errEl.textContent = e.message;
    errEl.classList.remove('hidden');
  }
}
function openChangeEmailModal() {
  document.getElementById('changeEmailValue').value = currentUser?.email || '';
  document.getElementById('changeEmailPassword').value = '';
  document.getElementById('changeEmailError').classList.add('hidden');
  document.getElementById('changeEmailModal').classList.remove('hidden');
}
function closeChangeEmailModal() {
  document.getElementById('changeEmailModal').classList.add('hidden');
}

async function resendVerification() {
  try {
    const res = await apiFetch('/api/auth/resend-verification', { method: 'POST' });
    showToast(res.already_verified ? 'Already verified ✅' : 'Verification email sent 📧');
    if (res.already_verified && currentUser) { currentUser.email_verified = true; updateAuthUI(); }
    else if (currentUser) showToast('Verification email sent 📧');
  } catch (e) { showToast(e.message, 'error'); }
}
// Shared tail of every successful login path.
function finishLogin(newToken, user) {
  token = newToken;
  currentUser = user;
  localStorage.setItem('fedi_token', token);
  updateAuthUI();
  loadInstanceStats();
  refreshCurrentView();
  registerServiceWorkerPush();
}

// --- Emailed link landing: /?verify=... (confirm email) or /?magic=... (sign in) ---
async function handleEmailLinks() {
  const params = new URLSearchParams(window.location.search);
  const verifyTok = params.get('verify');
  const magicTok = params.get('magic');
  if (verifyTok) {
    history.replaceState(null, '', '/');
    try {
      const data = await apiFetch('/api/auth/verify-email', { method: 'POST', body: JSON.stringify({ token: verifyTok }) });
      finishLogin(data.token, data.user);
      showToast('Email verified ✅');
    } catch (e) {
      showToast(e.message, 'error');
    }
  } else if (magicTok) {
    history.replaceState(null, '', '/');
    try {
      const data = await apiFetch('/api/auth/magic-link/consume', { method: 'POST', body: JSON.stringify({ token: magicTok }) });
      if (data.needs_profile) {
        // New email: ask for username/display name, bound to a one-time ticket.
        magicSignupToken = data.signup_token;
        document.getElementById('magicRequestStep').classList.add('hidden');
        document.getElementById('magicSentStep').classList.add('hidden');
        document.getElementById('magicProfileStep').classList.remove('hidden');
        document.getElementById('magicModal').classList.remove('hidden');
        document.getElementById('magicUsername').value = '';
        document.getElementById('magicDisplayName').value = '';
        document.getElementById('magicUsername').focus();
      } else {
        finishLogin(data.token, data.user);
        showToast(`Welcome back, @${data.user.username}! 🎉`);
      }
    } catch (e) {
      showToast(e.message, 'error');
    }
  }
}

function openEditProfile() {
  if (!currentUser) return;
  document.getElementById('editDisplayName').value = currentUser.display_name || '';
  document.getElementById('editBio').value = currentUser.bio || '';
  document.getElementById('editAvatarUrl').value = '';
  document.getElementById('editAvatarPreview').src = currentUser.avatar_url || '/static/default-avatar.svg';
  const bannerPrev = document.getElementById('editBannerPreview');
  if (currentUser.header_url) {
    bannerPrev.src = currentUser.header_url;
    bannerPrev.classList.remove('hidden');
  } else {
    bannerPrev.classList.add('hidden');
  }
  document.getElementById('profileModal').classList.remove('hidden');
}

async function uploadProfileImage(input, kind) {
  const file = input.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append('file', file);
  try {
    const endpoint = kind === 'banner' ? '/api/auth/me/banner' : '/api/auth/me/avatar';
    currentUser = await apiFetch(endpoint, { method: 'POST', body: fd });
    if (kind === 'banner') {
      const bp = document.getElementById('editBannerPreview');
      bp.src = currentUser.header_url;
      bp.classList.remove('hidden');
      showToast('Banner updated 🖼️');
    } else {
      document.getElementById('editAvatarPreview').src = currentUser.avatar_url;
      showToast('Avatar updated 📸');
    }
    updateAuthUI();
    await refreshCurrentView();
  } catch (err) {
    showToast(err.message);
  }
  input.value = '';
}

// --- Share ---
function postUrl(postId) {
  const modal = document.getElementById('shareModal');
  if (!postId && modal?.dataset.remoteUrl) return modal.dataset.remoteUrl;
  return `${window.location.origin}/posts/${postId}`;
}

function openShareModal(postId) {
  shareTargetId = postId;
  const modal = document.getElementById('shareModal');
  delete modal.dataset.remoteUrl;
  const url = postUrl(postId);
  document.getElementById('shareUrlInput').value = url;
  modal.classList.remove('hidden');
  parseTwemoji(modal);
}

function closeShareModal() {
  const modal = document.getElementById('shareModal');
  modal.classList.add('hidden');
  delete modal.dataset.remoteUrl;
  shareTargetId = null;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const input = document.getElementById('shareUrlInput');
    input.value = text;
    input.select();
    return false;
  }
}

async function shareCopyLink() {
  const url = postUrl(shareTargetId);
  const ok = await copyText(url);
  showToast(ok ? 'Link copied 🔗' : url);
}

async function shareNative() {
  if (!navigator.share) return shareCopyLink();
  try {
    await navigator.share({ title: 'Fediverse Post', url: postUrl(shareTargetId) });
    closeShareModal();
  } catch {}
}

function shareMastodon() {
  const url = postUrl(shareTargetId);
  window.open(`https://share.joinmastodon.org/?text=${encodeURIComponent(url)}`, '_blank', 'noopener');
}

async function shareBoost() {
  const id = shareTargetId;
  closeShareModal();
  if (id) await toggleBoost(id);
  else showToast('Remote posts can be boosted from their origin server');
}

async function sharePost(postId) {
  openShareModal(postId);
}

// --- Settings ---
function openSettings() {
  if (!currentUser) return openAuthModal('login');
  const modal = document.getElementById('settingsModal');
  modal.classList.remove('hidden');
  document.getElementById('settingsHandle').textContent = `@${currentUser.acct}`;
  document.getElementById('settingsCurrentPassword').value = '';
  document.getElementById('settingsNewPassword').value = '';
  document.getElementById('settingsConfirmPassword').value = '';
  document.getElementById('settingsDeletePassword').value = '';
  document.getElementById('settingsThemeLabel').textContent =
    document.documentElement.classList.contains('dark') ? 'Dark' : 'Light';
  settingsTab('account');
  refreshCacheUsage();
  updatePushToggle();
  parseTwemoji(modal);
}

function closeSettings() {
  document.getElementById('settingsModal').classList.add('hidden');
}

function settingsTab(tab) {
  ['account', 'appearance', 'data'].forEach(name => {
    const section = document.getElementById(`settings${name.charAt(0).toUpperCase()}${name.slice(1)}`);
    if (section) section.classList.toggle('hidden', name !== tab);
  });
  document.querySelectorAll('.settings-tab').forEach(btn => {
    const active = btn.dataset.settingsTab === tab;
    btn.classList.toggle('bg-[#ffffff]', active);
    btn.classList.toggle('dark:bg-neutral-800', active);
    btn.classList.toggle('shadow-sm', active);
    btn.classList.toggle('text-neutral-500', !active);
  });
  if (tab === 'data') refreshCacheUsage();
}

async function submitPasswordChange(e) {
  e.preventDefault();
  const current = document.getElementById('settingsCurrentPassword').value;
  const next = document.getElementById('settingsNewPassword').value;
  const confirm = document.getElementById('settingsConfirmPassword').value;
  if (next !== confirm) return showToast('New passwords do not match');
  try {
    const res = await apiFetch('/api/auth/me/password', {
      method: 'POST',
      body: JSON.stringify({ current_password: current, new_password: next }),
    });
    showToast(res.message || 'Password updated');
    document.getElementById('settingsCurrentPassword').value = '';
    document.getElementById('settingsNewPassword').value = '';
    document.getElementById('settingsConfirmPassword').value = '';
  } catch (err) {
    showToast(err.message);
  }
}

async function resolveFediHandle() {
  const input = document.getElementById('fediHandleInput') || document.getElementById('userSearchInput');
  const handle = input ? input.value.trim() : '';
  if (!handle) return showToast('Enter user@server.tld');
  showToast('Looking up…');
  try {
    const user = await apiFetch(`/api/users/resolve?handle=${encodeURIComponent(handle)}`);
    await openProfile(user.username);
  } catch (e) {
    showToast(e.message);
  }
}

async function exportMyData() {
  try {
    const data = await apiFetch('/api/auth/me/export', { method: 'POST' });
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `pyfediverse-${data.account.username}.json`;
    a.click();
    URL.revokeObjectURL(url);
    showToast('Export downloaded 📦');
  } catch (e) {
    showToast(e.message);
  }
}

async function deleteMyAccount() {
  const password = document.getElementById('settingsDeletePassword').value;
  if (!password) return showToast('Enter your password to confirm');
  if (!confirm('Delete your account and all posts? This cannot be undone.')) return;
  try {
    await apiFetch('/api/auth/me', { method: 'DELETE', body: JSON.stringify({ password }) });
    closeSettings();
    logout();
    showToast('Account deleted');
  } catch (e) {
    showToast(e.message);
  }
}

// --- Admin colour customiser ---
async function loadAppearanceInputs() {
  try {
    const a = await apiFetch('/api/appearance');
    document.getElementById('colorBrand500').value = a.brand_500;
    document.getElementById('colorBrand600').value = a.brand_600;
    document.getElementById('colorBrand700').value = a.brand_700;
    document.getElementById('colorBgLight').value = a.bg_light;
    document.getElementById('colorBgDark').value = a.bg_dark;
  } catch {}
}

async function saveAppearance() {
  const payload = {
    brand_500: document.getElementById('colorBrand500').value,
    brand_600: document.getElementById('colorBrand600').value,
    brand_700: document.getElementById('colorBrand700').value,
    bg_light: document.getElementById('colorBgLight').value,
    bg_dark: document.getElementById('colorBgDark').value,
  };
  try {
    const a = await apiFetch('/api/admin/appearance', { method: 'PUT', body: JSON.stringify(payload) });
    applyAppearance(a);
    showToast('Site colours saved 🎨');
  } catch (e) {
    showToast(e.message);
  }
}

async function resetAppearance() {
  try {
    const a = await apiFetch('/api/admin/appearance', { method: 'DELETE' });
    applyAppearance(a);
    await loadAppearanceInputs();
    showToast('Colours reset');
  } catch (e) {
    showToast(e.message);
  }
}

function openReportModal({ postId = null, userId = null, label = '' }) {
  if (!currentUser) return openAuthModal('login');
  reportTarget = { postId, userId };
  document.getElementById('reportTargetLabel').textContent = label || 'Report inappropriate content';
  document.getElementById('reportReason').value = '';
  document.getElementById('reportModal').classList.remove('hidden');
}

function closeReportModal() {
  document.getElementById('reportModal').classList.add('hidden');
}

async function submitReport(e) {
  e.preventDefault();
  const category = document.getElementById('reportCategory').value;
  const reason = document.getElementById('reportReason').value.trim();
  if (!reason) return showToast('Please provide a reason');
  try {
    await apiFetch('/api/reports', {
      method: 'POST',
      body: JSON.stringify({
        post_id: reportTarget.postId,
        target_user_id: reportTarget.userId,
        category,
        reason,
      }),
    });
    closeReportModal();
    showToast('Report submitted. Thank you for keeping the server safe 🛡️');
  } catch (err) {
    showToast(err.message);
  }
}

function closeProfileModal() {
  document.getElementById('profileModal').classList.add('hidden');
}

function submitProfileUpdate(e) {
  return _submitProfileUpdate(e);
}

// --- Custom Lua Algorithms (UGC) ---
let cachedAlgorithms = [];

async function loadAlgorithms() {
  const container = document.getElementById('mainContent');
  try {
    const [algos, tpl] = await Promise.all([
      apiFetch('/api/algorithms'),
      apiFetch('/api/algorithms/template'),
    ]);
    cachedAlgorithms = algos;

    const createBox = currentUser ? `
      <div class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 shadow-sm space-y-3">
        <div class="flex items-center justify-between">
          <h2 class="font-bold text-sm"><i class="fa-solid fa-plus-circle mr-1.5 text-brand-500"></i>Create Custom Lua Algorithm</h2>
          <span class="text-[11px] text-neutral-500">Define <code>score(post)</code></span>
        </div>
        <input id="algoName" type="text" placeholder="Algorithm name (e.g. Hot & Fresh)" class="w-full px-3 py-2 rounded-xl bg-neutral-100 dark:bg-neutral-900 outline-none text-sm" />
        <input id="algoDesc" type="text" placeholder="Short description of how it ranks posts" class="w-full px-3 py-2 rounded-xl bg-neutral-100 dark:bg-neutral-900 outline-none text-sm" />
        <textarea id="algoCode" rows="7" class="w-full px-3 py-2 rounded-xl bg-neutral-100 dark:bg-neutral-900 outline-none text-xs font-mono">${escapeHtml(tpl.lua_code)}</textarea>
        <div class="flex items-center justify-between">
          <label class="text-xs flex items-center gap-2 text-neutral-500">
            <input id="algoPublic" type="checkbox" checked class="rounded" /> Share publicly (UGC)
          </label>
          <button onclick="createAlgorithm()" class="px-4 py-2 rounded-xl bg-brand-500 hover:bg-brand-600 text-white text-xs font-semibold">
            <i class="fa-solid fa-save mr-1"></i>Publish Algorithm
          </button>
        </div>
      </div>` : `
      <div class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 text-xs text-neutral-500">
        Sign in to create and publish your own Lua feed algorithms!
      </div>`;

    const listHtml = algos.length ? algos.map(a => `
      <div class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 shadow-sm space-y-2 fade-in">
        <div class="flex items-start justify-between gap-2">
          <div>
            <div class="font-bold text-sm flex items-center gap-2">
              <span>${escapeHtml(a.name)}</span>
              ${!a.is_public ? '<span class="px-2 py-0.5 text-[10px] rounded-full bg-neutral-200 dark:bg-neutral-800">Private</span>' : ''}
            </div>
            <div class="text-xs text-neutral-500">by @${escapeHtml(a.author.username)} • ${a.uses_count} runs</div>
          </div>
          <div class="flex items-center gap-2">
            <button onclick="viewAlgoCode(${a.id})" class="px-3 py-1.5 rounded-xl border border-neutral-300 dark:border-neutral-700 hover:bg-neutral-100 dark:hover:bg-neutral-900 text-xs font-medium">
              <i class="fa-solid fa-code mr-1"></i>View Code
            </button>
            <button onclick="runAlgorithmFeed(${a.id}, '${jsStr(a.name)}')" class="px-3 py-1.5 rounded-xl bg-brand-500 hover:bg-brand-600 text-white text-xs font-semibold">
              <i class="fa-solid fa-play mr-1"></i>Use Feed
            </button>
          </div>
        </div>
        ${a.description ? `<p class="text-xs text-neutral-500 dark:text-neutral-400">${escapeHtml(a.description)}</p>` : ''}
      </div>
    `).join('') : '<div class="text-center py-8 text-neutral-400 text-sm">No algorithms published yet. Create the first one above!</div>';

    container.innerHTML = createBox + listHtml;
    parseTwemoji(container);
  } catch (e) {
    container.innerHTML = `<div class="p-6 text-center text-rose-500">${escapeHtml(e.message)}</div>`;
  }
}

async function createAlgorithm() {
  const name = document.getElementById('algoName').value.trim();
  const description = document.getElementById('algoDesc').value.trim();
  const lua_code = document.getElementById('algoCode').value;
  const is_public = document.getElementById('algoPublic').checked;
  if (!name) return showToast('Algorithm name is required');
  try {
    await apiFetch('/api/algorithms', {
      method: 'POST',
      body: JSON.stringify({ name, description, lua_code, is_public }),
    });
    showToast('Lua algorithm published! 🚀');
    await loadAlgorithms();
    await loadSiteAlgorithms();
  } catch (e) {
    showToast(e.message);
  }
}

function viewAlgoCode(algoId) {
  const algo = cachedAlgorithms.find(a => a.id === algoId);
  if (!algo) return;
  document.getElementById('codeModalTitle').innerHTML = `<i class="fa-solid fa-code mr-2 text-brand-500"></i>${escapeHtml(algo.name)}`;
  document.getElementById('codeModalAuthor').textContent = `Author: @${algo.author.username} • Language: Lua`;
  document.getElementById('codeModalContent').textContent = algo.lua_code;
  document.getElementById('codeModal').classList.remove('hidden');
}

function closeCodeModal() {
  document.getElementById('codeModal').classList.add('hidden');
}

async function runAlgorithmFeed(algoId, name) {
  currentView = 'algo_feed';
  document.getElementById('viewTitle').innerHTML = `<i class="fa-solid fa-wand-magic-sparkles mr-2 text-brand-500"></i>Feed: ${escapeHtml(name)}`;
  await loadTimeline(`/api/timelines/algorithm/${algoId}`);
}

// --- Admin Panel ---
async function loadAdminPanel() {
  const container = document.getElementById('mainContent');
  if (!currentUser || !currentUser.is_admin) {
    container.innerHTML = '<div class="p-8 text-center text-rose-500">Admin access required.</div>';
    return;
  }
  try {
    const data = await apiFetch('/api/admin/overview');
    const usersHtml = data.users.map(u => `
      <div class="flex items-center justify-between gap-2 py-2 border-b border-neutral-200 dark:border-neutral-800 last:border-0 text-xs">
        <div class="min-w-0">
          <span class="font-bold">@${escapeHtml(u.username)}</span>
          ${u.is_admin ? '<span class="ml-1 px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-500 text-[10px]">ADMIN</span>' : ''}
          ${u.is_banned ? '<span class="ml-1 px-1.5 py-0.5 rounded bg-rose-500/20 text-rose-500 text-[10px]">BANNED</span>' : ''}
        </div>
        ${u.id !== currentUser.id ? `
          <div class="flex gap-1.5 shrink-0">
            <button onclick="adminTogglePromote(${u.id})" class="px-2 py-1 rounded-lg border border-neutral-300 dark:border-neutral-700 hover:bg-neutral-100 dark:hover:bg-neutral-900">
              ${u.is_admin ? 'Demote' : 'Promote'}
            </button>
            <button onclick="adminToggleBan(${u.id})" class="px-2 py-1 rounded-lg ${u.is_banned ? 'bg-emerald-500 text-white' : 'bg-rose-500 text-white'}">
              ${u.is_banned ? 'Unban' : 'Ban'}
            </button>
          </div>
        ` : '<span class="text-neutral-400">You</span>'}
      </div>
    `).join('');

    const reportsHtml = data.reports.length ? data.reports.map(r => `
      <div class="py-2.5 border-b border-neutral-200 dark:border-neutral-800 last:border-0 text-xs space-y-1">
        <div class="flex items-center justify-between">
          <span class="font-bold">#${r.id} [${escapeHtml(r.category)}] • <span class="uppercase">${escapeHtml(r.status)}</span></span>
          <div class="flex gap-1.5">
            <button onclick="adminResolveReport(${r.id}, 'resolved')" class="px-2 py-0.5 rounded bg-emerald-500/20 text-emerald-500">Resolve</button>
            <button onclick="adminResolveReport(${r.id}, 'dismissed')" class="px-2 py-0.5 rounded bg-neutral-500/20 text-neutral-400">Dismiss</button>
          </div>
        </div>
        <div class="text-neutral-500">${escapeHtml(r.reason)} (post_id=${r.post_id ?? '-'}, user_id=${r.target_user_id ?? '-'})</div>
      </div>
    `).join('') : '<div class="text-xs text-neutral-400 py-2">No reports.</div>';

    const defedHtml = data.blocked_domains.length ? data.blocked_domains.map(b => `
      <div class="flex items-center justify-between py-2 border-b border-neutral-200 dark:border-neutral-800 last:border-0 text-xs">
        <div>
          <span class="font-mono font-bold">${escapeHtml(b.domain)}</span>
          ${b.reason ? `<span class="text-neutral-500 ml-2">— ${escapeHtml(b.reason)}</span>` : ''}
        </div>
        <button onclick="adminUndefederate(${b.id})" class="px-2 py-1 rounded-lg text-rose-500 hover:bg-rose-500/10">Remove</button>
      </div>
    `).join('') : '<div class="text-xs text-neutral-400 py-2">No defederated domains.</div>';

    container.innerHTML = `
      <div class="space-y-4 fade-in">
        <div class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
          <h2 class="font-bold text-sm mb-2"><i class="fa-solid fa-users-gear mr-1.5 text-brand-500"></i>Users</h2>
          ${usersHtml}
        </div>
        <div class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4">
          <h2 class="font-bold text-sm mb-2"><i class="fa-solid fa-flag mr-1.5 text-rose-500"></i>Reports</h2>
          ${reportsHtml}
        </div>
        <div class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 space-y-3">
          <h2 class="font-bold text-sm"><i class="fa-solid fa-ban mr-1.5 text-rose-500"></i>Defederated Domains</h2>
          <div class="flex gap-2">
            <input id="defedDomain" type="text" placeholder="evil.example" class="flex-1 px-3 py-1.5 rounded-xl bg-neutral-100 dark:bg-neutral-900 outline-none text-xs" />
            <input id="defedReason" type="text" placeholder="Reason (optional)" class="flex-1 px-3 py-1.5 rounded-xl bg-neutral-100 dark:bg-neutral-900 outline-none text-xs" />
            <button onclick="adminDefederate()" class="px-3 py-1.5 rounded-xl bg-rose-500 text-white text-xs font-semibold">Defederate</button>
          </div>
          ${defedHtml}
        </div>
        <div class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 space-y-3">
          <h2 class="font-bold text-sm"><i class="fa-solid fa-image mr-1.5 text-brand-500"></i>Instance Logo</h2>
          <div class="flex items-center gap-3">
            <img id="adminLogoPreview" src="${escapeHtml(data.logo_url || '')}" class="w-10 h-10 rounded-xl object-contain border border-neutral-200 dark:border-neutral-800 ${data.logo_url ? '' : 'hidden'}" alt="Current logo" />
            <label class="flex-1 cursor-pointer px-3 py-2 rounded-xl border border-neutral-300 dark:border-neutral-700 hover:bg-neutral-100 dark:hover:bg-neutral-900 text-xs font-semibold text-center">
              <i class="fa-solid fa-upload mr-1"></i>Upload logo
              <input id="adminLogoFile" type="file" accept="image/*" class="hidden" onchange="adminUploadLogo(this)" />
            </label>
            ${data.logo_url ? `<button onclick="adminDeleteLogo()" class="px-3 py-2 rounded-xl text-rose-500 hover:bg-rose-500/10 text-xs">Remove</button>` : ''}
          </div>
        </div>
        <div class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 space-y-3">
          <h2 class="font-bold text-sm"><i class="fa-solid fa-palette mr-1.5 text-brand-500"></i>Site Colours</h2>
          <p class="text-xs text-neutral-500">Colours apply to every visitor of this instance.</p>
          <div class="grid grid-cols-2 gap-2 text-xs">
            <label class="flex items-center justify-between gap-2 px-3 py-2 rounded-xl border border-neutral-200 dark:border-neutral-800">
              <span>Brand</span><input id="colorBrand500" type="color" class="w-8 h-8 rounded cursor-pointer bg-transparent border-0" />
            </label>
            <label class="flex items-center justify-between gap-2 px-3 py-2 rounded-xl border border-neutral-200 dark:border-neutral-800">
              <span>Brand hover</span><input id="colorBrand600" type="color" class="w-8 h-8 rounded cursor-pointer bg-transparent border-0" />
            </label>
            <label class="flex items-center justify-between gap-2 px-3 py-2 rounded-xl border border-neutral-200 dark:border-neutral-800">
              <span>Brand deep</span><input id="colorBrand700" type="color" class="w-8 h-8 rounded cursor-pointer bg-transparent border-0" />
            </label>
            <label class="flex items-center justify-between gap-2 px-3 py-2 rounded-xl border border-neutral-200 dark:border-neutral-800">
              <span>Light bg</span><input id="colorBgLight" type="color" class="w-8 h-8 rounded cursor-pointer bg-transparent border-0" />
            </label>
            <label class="flex items-center justify-between gap-2 px-3 py-2 rounded-xl border border-neutral-200 dark:border-neutral-800">
              <span>Dark bg</span><input id="colorBgDark" type="color" class="w-8 h-8 rounded cursor-pointer bg-transparent border-0" />
            </label>
          </div>
          <div class="flex gap-2">
            <button onclick="saveAppearance()" class="flex-1 py-2 rounded-xl bg-brand-500 hover:bg-brand-600 text-white text-xs font-semibold">Save Colours</button>
            <button onclick="resetAppearance()" class="px-3 py-2 rounded-xl border border-neutral-300 dark:border-neutral-700 text-xs">Reset</button>
          </div>
        </div>
      </div>`;
    loadAppearanceInputs();
    parseTwemoji(container);
  } catch (e) {
    container.innerHTML = `<div class="p-6 text-center text-rose-500">${escapeHtml(e.message)}</div>`;
  }
}

async function adminToggleBan(uid) {
  try {
    await apiFetch(`/api/admin/users/${uid}/ban`, { method: 'POST' });
    await loadAdminPanel();
  } catch (e) { showToast(e.message); }
}

async function adminTogglePromote(uid) {
  try {
    await apiFetch(`/api/admin/users/${uid}/promote`, { method: 'POST' });
    await loadAdminPanel();
  } catch (e) { showToast(e.message); }
}

async function adminResolveReport(rid, status) {
  try {
    await apiFetch(`/api/admin/reports/${rid}/status`, { method: 'POST', body: JSON.stringify({ status }) });
    await loadAdminPanel();
  } catch (e) { showToast(e.message); }
}

async function adminDefederate() {
  const domain = document.getElementById('defedDomain').value.trim();
  const reason = document.getElementById('defedReason').value.trim();
  if (!domain) return showToast('Enter a domain');
  try {
    await apiFetch('/api/admin/defederate', { method: 'POST', body: JSON.stringify({ domain, reason }) });
    await loadAdminPanel();
  } catch (e) { showToast(e.message); }
}

async function adminUndefederate(id) {
  try {
    await apiFetch(`/api/admin/defederate/${id}`, { method: 'DELETE' });
    await loadAdminPanel();
  } catch (e) { showToast(e.message); }
}

async function _submitProfileUpdate(e) {
  e.preventDefault();
  const payload = {
    display_name: document.getElementById('editDisplayName').value,
    bio: document.getElementById('editBio').value,
  };
  const av = document.getElementById('editAvatarUrl').value.trim();
  if (av) payload.avatar_url = av;
  try {
    currentUser = await apiFetch('/api/auth/me', { method: 'PUT', body: JSON.stringify(payload) });
    closeProfileModal();
    updateAuthUI();
    await refreshCurrentView();
    showToast('Profile updated ✨');
  } catch (err) {
    showToast(err.message);
  }
}
