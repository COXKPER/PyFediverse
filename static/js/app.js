// PyFediverse Frontend — AJAX + Tailwind + Twemoji
let token = localStorage.getItem('fedi_token') || '';
let currentUser = null;
let currentView = 'public';
let currentProfileUser = null;
let replyToPostId = null;
let uploadedMedia = [];
let authMode = 'login';
let reportTarget = { postId: null, userId: null };

const QUICK_EMOJIS = ['😀','😂','🥰','🥳','🤔','🔥','✨','🚀','🌐','💜','👍','🙌','🎉','👀','💯','☕','🌈','🐾'];

// --- Helpers ---
function escapeHtml(str) {
  const div = document.createElement('div');
  div.textContent = str || '';
  return div.innerHTML;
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

function showToast(msg) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.classList.remove('hidden');
  parseTwemoji(t);
  setTimeout(() => t.classList.add('hidden'), 2800);
}

async function apiFetch(url, options = {}) {
  const headers = options.headers || {};
  if (token) headers['Authorization'] = `Bearer ${token}`;
  if (!(options.body instanceof FormData) && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }
  const res = await fetch(url, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Error ${res.status}`);
  return data;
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
  if (token) {
    try {
      currentUser = await apiFetch('/api/auth/me');
    } catch {
      token = '';
      localStorage.removeItem('fedi_token');
    }
  }
  updateAuthUI();
  await navTo('public');
  parseTwemoji(document.body);
});

async function loadInstanceStats() {
  try {
    const info = await apiFetch('/api/instance');
    document.getElementById('statUsers').textContent = info.users_count;
    document.getElementById('statPosts').textContent = info.posts_count;
    if (info.description) {
      document.getElementById('instanceDescription').textContent = info.description;
    }
  } catch {}
}

function updateAuthUI() {
  const authEls = document.querySelectorAll('.auth-only');
  const guestBox = document.getElementById('guestBox');
  const userBox = document.getElementById('userBox');
  const mobileBtn = document.getElementById('mobileAuthBtn');
  const adminBtn = document.getElementById('adminNavBtn');

  if (currentUser) {
    authEls.forEach(el => el.classList.remove('hidden'));
    if (adminBtn) adminBtn.classList.toggle('hidden', !currentUser.is_admin);
    guestBox.classList.add('hidden');
    userBox.classList.remove('hidden');
    document.getElementById('sideAvatar').src = currentUser.avatar_url;
    document.getElementById('sideDisplayName').textContent = currentUser.display_name;
    document.getElementById('sideAcct').textContent = `@${currentUser.acct}`;
    if (mobileBtn) {
      mobileBtn.textContent = `@${currentUser.username}`;
      mobileBtn.onclick = () => openProfile(currentUser.username);
    }
    parseTwemoji(userBox);
    refreshNotificationsBadge();
  } else {
    authEls.forEach(el => el.classList.add('hidden'));
    if (adminBtn) adminBtn.classList.add('hidden');
    guestBox.classList.remove('hidden');
    userBox.classList.add('hidden');
    if (mobileBtn) {
      mobileBtn.textContent = 'Sign in';
      mobileBtn.onclick = () => openAuthModal('login');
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

  const titleEl = document.getElementById('viewTitle');
  const container = document.getElementById('mainContent');
  container.innerHTML = `<div class="text-center py-10 text-slate-400">Loading...</div>`;

  if (view === 'public') {
    titleEl.innerHTML = '<i class="fa-solid fa-earth-americas mr-2 text-brand-500"></i>Public Timeline';
    await loadTimeline('/api/timelines/public');
  } else if (view === 'home') {
    titleEl.innerHTML = '<i class="fa-solid fa-house mr-2 text-brand-500"></i>Home Feed';
    await loadTimeline('/api/timelines/home');
  } else if (view === 'notifications') {
    titleEl.innerHTML = '<i class="fa-solid fa-bell mr-2 text-brand-500"></i>Notifications';
    await loadNotifications();
  } else if (view === 'explore') {
    titleEl.innerHTML = '<i class="fa-solid fa-magnifying-glass mr-2 text-brand-500"></i>Explore People';
    await loadExplore();
  } else if (view === 'algorithms') {
    titleEl.innerHTML = '<i class="fa-solid fa-code mr-2 text-brand-500"></i>Custom Algorithms (Lua)';
    await loadAlgorithms();
  } else if (view === 'admin') {
    titleEl.innerHTML = '<i class="fa-solid fa-shield-halved mr-2 text-amber-500"></i>Admin Panel';
    await loadAdminPanel();
  }
  parseTwemoji(document.getElementById('viewHeader'));
}

async function refreshCurrentView() {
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

function renderPostCard(p) {
  const isOwner = currentUser && currentUser.id === p.author.id;
  const cwHtml = p.content_warning
    ? `<div class="mb-2 px-3 py-1.5 rounded-xl bg-amber-500/10 border border-amber-500/30 text-amber-500 text-xs font-medium">⚠️ CW: ${escapeHtml(p.content_warning)}</div>`
    : '';
  const mediaHtml = p.media && p.media.length
    ? `<div class="mt-3 grid ${p.media.length > 1 ? 'grid-cols-2' : 'grid-cols-1'} gap-2">
        ${p.media.map(m => `<img src="${escapeHtml(m.url)}" alt="${escapeHtml(m.alt_text)}" class="rounded-xl max-h-80 w-full object-cover border border-slate-200 dark:border-slate-800" loading="lazy" />`).join('')}
       </div>`
    : '';

  return `
    <article id="post-${p.id}" class="bg-[#ffffff] dark:bg-[#000000] rounded-2xl border border-neutral-200 dark:border-neutral-800 p-4 shadow-sm fade-in">
      <div class="flex items-start gap-3">
        <img src="${escapeHtml(p.author.avatar_url)}" onclick="openProfile('${escapeHtml(p.author.username)}')" class="w-11 h-11 rounded-full object-cover cursor-pointer border border-neutral-200 dark:border-neutral-800" alt="avatar" />
        <div class="flex-1 min-w-0">
          <div class="flex items-center justify-between gap-2">
            <div class="flex items-center gap-2 min-w-0 cursor-pointer" onclick="openProfile('${escapeHtml(p.author.username)}')">
              <span class="font-bold text-sm truncate hover:underline">${escapeHtml(p.author.display_name)}</span>
              <span class="text-xs text-neutral-500 truncate">@${escapeHtml(p.author.acct)}</span>
            </div>
            <span class="text-xs text-neutral-400 shrink-0">${timeAgo(p.created_at)}</span>
          </div>

          ${cwHtml}
          <div class="mt-1.5 text-[15px] leading-relaxed whitespace-pre-wrap break-words">${escapeHtml(p.content)}</div>
          ${mediaHtml}

          <div class="mt-3 pt-2 flex items-center justify-between text-neutral-500 text-xs">
            <div class="flex items-center gap-4 sm:gap-5">
              <button onclick="startReply(${p.id}, '${escapeHtml(p.author.username)}')" class="flex items-center gap-1.5 hover:text-brand-500 transition" title="Reply">
                <i class="fa-regular fa-comment"></i><span>${p.replies_count}</span>
              </button>
              <button onclick="toggleBoost(${p.id})" id="boost-btn-${p.id}" class="flex items-center gap-1.5 hover:text-emerald-500 transition ${p.boosted ? 'text-emerald-500 font-bold' : ''}" title="Boost">
                <i class="fa-solid fa-retweet"></i><span id="boost-cnt-${p.id}">${p.boosts_count}</span>
              </button>
              <button onclick="toggleLike(${p.id})" id="like-btn-${p.id}" class="flex items-center gap-1.5 hover:text-rose-500 transition ${p.liked ? 'text-rose-500 font-bold' : ''}" title="Like">
                <i class="${p.liked ? 'fa-solid' : 'fa-regular'} fa-heart"></i><span id="like-cnt-${p.id}">${p.likes_count}</span>
              </button>
              <button onclick="sharePost(${p.id})" class="flex items-center gap-1.5 hover:text-brand-500 transition" title="Share">
                <i class="fa-solid fa-share-nodes"></i>
              </button>
              <button onclick="openThread(${p.id})" class="hover:text-brand-500 transition">Thread</button>
            </div>
            <div class="flex items-center gap-3">
              ${!isOwner ? `<button onclick="openReportModal({ postId: ${p.id}, userId: ${p.author.id}, label: 'Reporting post by @${escapeHtml(p.author.username)}' })" class="text-neutral-400 hover:text-rose-500 transition" title="Report post"><i class="fa-regular fa-flag"></i></button>` : ''}
              ${isOwner ? `<button onclick="deletePost(${p.id})" class="text-neutral-400 hover:text-rose-500 transition" title="Delete post"><i class="fa-regular fa-trash-can"></i></button>` : ''}
            </div>
          </div>
        </div>
      </div>
    </article>`;
}

// --- Post Actions ---
async function submitPost() {
  const input = document.getElementById('postContent');
  const content = input.value.trim();
  const cw = document.getElementById('cwInput').value.trim();
  const visibility = document.getElementById('postVisibility').value;
  if (!content && !uploadedMedia.length) return showToast('Write something first!');

  try {
    await apiFetch('/api/posts', {
      method: 'POST',
      body: JSON.stringify({
        content,
        content_warning: cw,
        visibility,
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
    clearReply();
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

function startReply(postId, username) {
  if (!currentUser) return openAuthModal('login');
  replyToPostId = postId;
  document.getElementById('replyBanner').classList.remove('hidden');
  document.getElementById('replyBannerText').textContent = `Replying to @${username}`;
  document.getElementById('postContent').focus();
}

function clearReply() {
  replyToPostId = null;
  document.getElementById('replyBanner').classList.add('hidden');
}

async function openThread(postId) {
  currentView = 'thread';
  document.getElementById('viewTitle').textContent = '💬 Thread';
  const container = document.getElementById('mainContent');
  try {
    const data = await apiFetch(`/api/posts/${postId}`);
    let html = renderPostCard(data);
    if (data.replies && data.replies.length) {
      html += `<div class="pl-6 border-l-2 border-brand-500/30 space-y-3 mt-3">${data.replies.map(renderPostCard).join('')}</div>`;
    } else {
      html += `<div class="text-center py-6 text-xs text-slate-400">No replies yet.</div>`;
    }
    container.innerHTML = html;
    parseTwemoji(container);
  } catch (e) {
    showToast(e.message);
  }
}

// --- Media Upload ---
async function handleMediaUpload(input) {
  const file = input.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append('file', file);
  try {
    const media = await apiFetch('/api/media/upload', { method: 'POST', body: fd });
    uploadedMedia.push(media);
    renderMediaPreview();
    showToast('Image attached 🖼️');
  } catch (e) {
    showToast(e.message);
  }
  input.value = '';
}

function renderMediaPreview() {
  const el = document.getElementById('mediaPreview');
  el.innerHTML = uploadedMedia.map((m, idx) => `
    <div class="relative">
      <img src="${escapeHtml(m.url)}" class="w-20 h-20 object-cover rounded-xl border border-slate-300 dark:border-slate-700" />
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
           <button onclick="toggleFollow('${escapeHtml(u.username)}')" id="followBtn" class="px-4 py-1.5 rounded-xl ${u.is_following ? 'bg-neutral-200 dark:bg-neutral-800' : 'bg-brand-500 text-white'} text-xs font-semibold">${u.is_following ? 'Following ✓' : 'Follow +'}</button>
           <button onclick="openReportModal({ userId: ${u.id}, label: 'Reporting user @${escapeHtml(u.username)}' })" class="px-2.5 py-1.5 rounded-xl border border-neutral-300 dark:border-neutral-700 text-neutral-500 hover:text-rose-500 text-xs" title="Report user"><i class="fa-regular fa-flag"></i></button>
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
              <img src="${escapeHtml(u.avatar_url)}" class="w-20 h-20 rounded-full object-cover border-4 border-[#ffffff] dark:border-[#000000] bg-neutral-200 dark:bg-neutral-800" />
              <div class="pt-6">
                <h2 class="font-bold text-lg">${escapeHtml(u.display_name)}</h2>
                <div class="text-xs text-neutral-500">@${escapeHtml(u.acct)}</div>
              </div>
            </div>
            ${followBtn}
          </div>
          ${u.bio ? `<p class="mt-3 text-sm text-neutral-600 dark:text-neutral-300">${escapeHtml(u.bio)}</p>` : ''}
          <div class="mt-4 flex gap-5 text-xs text-neutral-500">
            <span><strong class="text-neutral-900 dark:text-white">${u.followers_count}</strong> Followers</span>
            <span><strong class="text-neutral-900 dark:text-white">${u.following_count}</strong> Following</span>
            <span><strong class="text-neutral-900 dark:text-white">${data.posts.length}</strong> Posts</span>
          </div>
        </div>
      </div>`;
    html += data.posts.length
      ? data.posts.map(renderPostCard).join('')
      : `<div class="text-center py-8 text-neutral-400 text-sm">No posts yet.</div>`;
    container.innerHTML = html;
    parseTwemoji(container);
  } catch (e) {
    showToast(e.message);
  }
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
  try {
    const users = await apiFetch(`/api/users?q=${encodeURIComponent(query)}`);
    let html = `
      <div class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-3 flex gap-2">
        <input id="userSearchInput" type="text" value="${escapeHtml(query)}" placeholder="Search people by username or name..." class="flex-1 bg-transparent outline-none text-sm px-2" onkeydown="if(event.key==='Enter')loadExplore(this.value)" />
        <button onclick="loadExplore(document.getElementById('userSearchInput').value)" class="px-4 py-1.5 rounded-xl bg-brand-500 text-white text-xs font-semibold">Search</button>
      </div>`;
    if (!users.length) {
      html += `<div class="text-center py-8 text-slate-400 text-sm">No users found.</div>`;
    } else {
      html += users.map(u => `
        <div onclick="openProfile('${escapeHtml(u.username)}')" class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-4 flex items-center gap-3 cursor-pointer hover:border-brand-500 transition">
          <img src="${escapeHtml(u.avatar_url)}" class="w-11 h-11 rounded-full object-cover" />
          <div class="min-w-0 flex-1">
            <div class="font-bold text-sm truncate">${escapeHtml(u.display_name)}</div>
            <div class="text-xs text-slate-500 truncate">@${escapeHtml(u.acct)}</div>
            ${u.bio ? `<div class="text-xs text-slate-400 truncate mt-0.5">${escapeHtml(u.bio)}</div>` : ''}
          </div>
          <span class="text-xs text-brand-500 font-semibold">View →</span>
        </div>
      `).join('');
    }
    container.innerHTML = html;
    parseTwemoji(container);
  } catch (e) {
    showToast(e.message);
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
    const icons = { like: '❤️ liked your post', boost: '🔁 boosted your post', reply: '💬 replied to your post', follow: '👤 followed you' };
    container.innerHTML = notifs.map(n => `
      <div class="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 p-4 flex items-center justify-between gap-3">
        <div class="flex items-center gap-3">
          <img src="${escapeHtml(n.from_user?.avatar_url || '/static/default-avatar.svg')}" class="w-9 h-9 rounded-full object-cover" />
          <div class="text-sm">
            <span class="font-bold cursor-pointer hover:underline" onclick="openProfile('${escapeHtml(n.from_user?.username || '')}')">${escapeHtml(n.from_user?.display_name || 'Someone')}</span>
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
    showToast(`Welcome, @${currentUser.username}! 🎉`);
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

async function sharePost(postId) {
  const url = `${window.location.origin}/posts/${postId}`;
  if (navigator.share) {
    try {
      await navigator.share({ title: 'Fediverse Post', url });
      return;
    } catch {}
  }
  try {
    await navigator.clipboard.writeText(url);
    showToast('Post link copied to clipboard 🔗');
  } catch {
    showToast(url);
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
            <button onclick="runAlgorithmFeed(${a.id}, '${escapeHtml(a.name)}')" class="px-3 py-1.5 rounded-xl bg-brand-500 hover:bg-brand-600 text-white text-xs font-semibold">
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
      </div>`;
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
