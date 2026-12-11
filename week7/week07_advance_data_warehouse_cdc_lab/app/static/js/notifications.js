/*
 * Notifications.
 * Everyone sees their own recent actions, kept in this browser.
 * Admin and Superadmin are also alerted to every other user's activity, read from the server.
 * Loaded after app.js and admin.js.
 */

const ALERT_POLL_MS = 20000;
const ALERT_VIEWS_KEY = 'loan_portal_alert_views';

let activityAlerts = [];
let activityUnread = 0;
let activityLatest = null;
let activityOwner = null;      // The administrator the loaded alerts belong to.
let announcedKeys = null;      // Unread alerts already announced; null before the first load.
let alertRequest = 0;
let notificationFilter = 'all';

const receivesAlerts = () => Boolean(accessToken) && ['ADMIN', 'SUPERADMIN'].includes(currentUser?.role);
const alertKey = item => `${item.source}-${item.id}`;
const alertViews = () => {
    try { return localStorage.getItem(ALERT_VIEWS_KEY) === '1'; } catch (_) { return false; }
};

// ---------- own actions ----------

function notificationStorageKey() {
    const identity = currentUser?.user_id ?? currentUser?.username ?? 'guest';
    return `loan_portal_notifications_${String(identity).toLowerCase()}`;
}

function getPortalNotifications() {
    try {
        const value = JSON.parse(localStorage.getItem(notificationStorageKey()) || '[]');
        return Array.isArray(value) ? value : [];
    } catch (_) { return []; }
}

function savePortalNotifications(items) {
    try { localStorage.setItem(notificationStorageKey(), JSON.stringify(items.slice(0, 60))); }
    catch (error) { console.warn('Unable to save portal notifications:', error); }
    renderNotificationCount();
}

function addPortalNotification(title, message, type = 'info') {
    const items = getPortalNotifications();
    items.unshift({
        id: `${Date.now()}-${Math.random().toString(16).slice(2)}`,
        title: String(title || 'Portal activity'),
        message: String(message || ''),
        type: ['success', 'warning', 'error', 'info'].includes(type) ? type : 'info',
        created_at: new Date().toISOString(),
        read: false
    });
    savePortalNotifications(items);
}

// ---------- alerts about other users ----------

function resetActivityAlerts() {
    activityAlerts = [];
    activityUnread = 0;
    activityLatest = null;
    announcedKeys = null;
    activityOwner = receivesAlerts() ? currentUser.user_id : null;
    notificationFilter = 'all';
}

async function loadActivityAlerts({ announce = false } = {}) {
    if (!receivesAlerts()) return;
    if (activityOwner !== currentUser.user_id) resetActivityAlerts();
    const owner = activityOwner;
    const request = ++alertRequest;
    const data = await apiRequest(`/api/admin/alerts?views=${alertViews()}`);
    // A newer request, or another user signing in, makes this answer stale.
    if (request !== alertRequest || !receivesAlerts() || owner !== currentUser.user_id) return;
    activityAlerts = data.items;
    activityUnread = data.unread;
    activityLatest = data.latest;
    renderNotificationCount();
    if (announce) announceAlerts();
    else announcedKeys = new Set(activityAlerts.map(alertKey));
}

function announceAlerts() {
    const fresh = activityAlerts.filter(item => item.unread && !announcedKeys?.has(alertKey(item)));
    // A toast would close an open dialog, so it waits for the next check.
    if (fresh.length && Swal.isVisible()) return;
    const first = announcedKeys === null;
    announcedKeys = new Set(activityAlerts.map(alertKey));
    if (!fresh.length || first) return;
    const failed = fresh.some(item => item.failed);
    Toast.fire({
        icon: failed ? 'warning' : 'info',
        titleText: fresh.length === 1 ? `${fresh[0].username || 'Unknown user'}: ${fresh[0].message}` : `${fresh.length} new user activities`,
        text: fresh.length === 1 ? undefined : `Latest: ${fresh[0].username || 'Unknown user'}, ${fresh[0].message}`
    });
}

function startActivityAlerts() {
    resetActivityAlerts();
    renderNotificationCount();
    loadActivityAlerts().catch(error => console.warn('Unable to load alerts:', error));
}

async function markNotificationsRead() {
    savePortalNotifications(getPortalNotifications().map(item => ({ ...item, read: true })));
    if (!receivesAlerts() || !activityLatest) return;
    await apiRequest('/api/admin/alerts/read', { method: 'POST', body: JSON.stringify(activityLatest) });
    await loadActivityAlerts();
}

setInterval(() => {
    if (!receivesAlerts() || currentUser.must_change_password || document.hidden) return;
    loadActivityAlerts({ announce: true })
        .then(() => { if (document.getElementById('notificationList')) renderNotificationCenter(); })
        .catch(() => { /* The next check tries again; an ended session is handled by apiRequest. */ });
}, ALERT_POLL_MS);

// ---------- bell and notification centre ----------

function unreadNotificationCount() {
    const own = getPortalNotifications().filter(item => !item.read).length;
    return own + (receivesAlerts() && activityOwner === currentUser.user_id ? activityUnread : 0);
}

function renderNotificationCount() {
    const badge = $('notificationCount');
    if (!badge) return;
    const count = unreadNotificationCount();
    badge.textContent = count > 99 ? '99+' : String(count);
    badge.style.display = count ? 'inline-grid' : 'none';
    badge.setAttribute('aria-label', `${count > 99 ? 'More than 99' : count} unread notification${count === 1 ? '' : 's'}`);
}

function notificationItems() {
    const own = getPortalNotifications().map(item => ({ ...item, unread: !item.read, mine: true }));
    if (!receivesAlerts()) return own;
    const users = activityAlerts.map(item => ({
        title: item.username || 'Unknown user',
        message: item.message,
        detail: item.role ? roleName(item.role) : 'No account',
        type: item.failed ? 'warning' : 'info',
        icon: item.failed ? 'exclamation-triangle' : item.source === 'sign_in' ? 'box-arrow-in-right' : 'person-check',
        failed: item.failed, created_at: item.created_at, unread: item.unread
    }));
    const rows = notificationFilter === 'failed' ? users.filter(item => item.failed)
        : notificationFilter === 'mine' ? own : [...users, ...own];
    return rows.sort((a, b) => new Date(b.created_at) - new Date(a.created_at));
}

function notificationRow(item) {
    const icons = { success: 'check-lg', warning: 'exclamation-triangle', error: 'x-lg', info: 'info-lg' };
    const type = icons[item.type] ? item.type : 'info';
    const date = new Date(item.created_at);
    const time = Number.isNaN(date.getTime()) ? 'Recently' : date.toLocaleString([], {
        month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit' });
    return `<article class="notification-item ${item.unread ? 'is-unread' : ''}">
        <div class="notification-item-icon ${type}"><i class="bi bi-${item.icon || icons[type]}" aria-hidden="true"></i></div>
        <div class="notification-item-body">
            <div class="notification-item-top">
                <div class="notification-item-title">${escapeHTML(item.title)}${item.mine && receivesAlerts() ? ' <span class="notification-own">You</span>' : ''}</div>
                ${item.unread ? '<span class="notification-new-dot" role="img" aria-label="Unread" title="Unread"></span>' : ''}
            </div>
            <div class="notification-item-message">${escapeHTML(item.message)}</div>
            <div class="notification-item-time">${escapeHTML([time, item.detail].filter(Boolean).join(' · '))}</div>
        </div></article>`;
}

function renderNotificationCenter() {
    const list = document.getElementById('notificationList');
    if (!list) return;
    const items = notificationItems();
    const unread = unreadNotificationCount();
    document.getElementById('notificationUnread').textContent = unread ? `${unread > 99 ? '99+' : unread} new` : 'All caught up';
    document.getElementById('notificationMarkAllRead').hidden = !unread;
    document.querySelectorAll('[data-notice-filter]').forEach(chip => {
        chip.classList.toggle('active', chip.dataset.noticeFilter === notificationFilter);
        chip.setAttribute('aria-pressed', String(chip.dataset.noticeFilter === notificationFilter));
    });
    list.innerHTML = items.map(notificationRow).join('') || `<div class="notification-empty">
        <div class="notification-empty-icon"><i class="bi bi-bell" aria-hidden="true"></i></div>
        <div class="notification-empty-title">Nothing here yet</div>
        <div class="notification-empty-copy">${notificationFilter === 'failed' ? 'No failed or refused actions.'
            : receivesAlerts() && notificationFilter === 'all' ? 'What users do in the portal will appear here.'
            : 'Your own actions will appear here.'}</div></div>`;
}

async function openNotifications() {
    const alerts = receivesAlerts();
    notificationFilter = 'all';
    const result = await Swal.fire({
        title: '',
        html: `<section class="notification-center">
            <header class="notification-center-head">
                <div class="notification-center-title">
                    <div class="notification-center-mark"><i class="bi bi-bell" aria-hidden="true"></i></div>
                    <div><div class="notification-center-heading">Notifications</div>
                        <div class="notification-center-subtitle">${alerts ? 'What users are doing in the portal' : 'Your latest portal activity'}</div></div>
                </div>
                <span class="notification-unread-pill" id="notificationUnread" aria-live="polite"></span>
            </header>
            <div class="notification-toolbar">
                ${alerts ? `<div class="adm-chips" role="group" aria-label="Show">
                    <button type="button" class="adm-chip" data-notice-filter="all">All</button>
                    <button type="button" class="adm-chip" data-notice-filter="failed">Failed</button>
                    <button type="button" class="adm-chip" data-notice-filter="mine">Mine</button></div>
                    <label class="form-check notification-views"><input class="form-check-input" type="checkbox" id="notificationViews" ${alertViews() ? 'checked' : ''}> Page views</label>`
                    : '<span class="notification-toolbar-label">Recent activity</span>'}
                <button type="button" class="notification-mark-read" id="notificationMarkAllRead"><i class="bi bi-check2-all me-1" aria-hidden="true"></i>Mark all as read</button>
            </div>
            <div class="notification-list" id="notificationList" tabindex="0" aria-label="Notifications"></div>
        </section>`,
        showConfirmButton: true,
        confirmButtonText: 'Done',
        showCancelButton: alerts,
        cancelButtonText: 'Full activity log',
        width: 620,
        padding: 0,
        heightAuto: false,
        customClass: { popup: 'notification-swal-popup' },
        didOpen: () => {
            renderNotificationCenter();
            const reload = () => loadActivityAlerts().then(renderNotificationCenter)
                .catch(error => console.warn('Unable to load alerts:', error));
            document.querySelectorAll('[data-notice-filter]').forEach(chip => chip.addEventListener('click', () => {
                notificationFilter = chip.dataset.noticeFilter;
                renderNotificationCenter();
            }));
            document.getElementById('notificationViews')?.addEventListener('change', event => {
                try { localStorage.setItem(ALERT_VIEWS_KEY, event.target.checked ? '1' : '0'); } catch (_) { /* Default applies. */ }
                reload();
            });
            document.getElementById('notificationMarkAllRead').addEventListener('click', async event => {
                event.target.closest('button').disabled = true;
                try { await markNotificationsRead(); }
                catch (error) { console.warn('Unable to mark alerts as read:', error); }
                const button = document.getElementById('notificationMarkAllRead');
                if (button) button.disabled = false;
                renderNotificationCenter();
            });
            if (alerts) reload();
        }
    });
    if (alerts && result.dismiss === Swal.DismissReason.cancel) {
        bootstrap.Tab.getOrCreateInstance($('adminNav')).show();
        bootstrap.Tab.getOrCreateInstance($('admin-activity-tab')).show();
    }
}

renderNotificationCount();
