/*
 * Administration: Users, Approvals, Roles, Activity.
 * Loaded after the page script and before workflow.js.
 */

let adminUsersCache = [];
let adminAuditCache = [];
let adminActivityAuditCache = [];
let adminRoleCatalogue = [];
let privilegedApprovalCache = [];
let adminUserStatus = 'all';
let adminLogKind = 'activity';
let adminLogLimit = 50;

const ROLE_HELP = {
    SUPERADMIN: ['Superadmin', 'Owns the platform and custom roles.'],
    ADMIN: ['Administrator', 'Manages users and approves changes. Backup for loan decisions.'],
    LOAN_OFFICER: ['Loan Officer', 'Submits applications and requests changes. Cannot approve or disburse.'],
    CREDIT_MANAGER: ['Credit Manager', 'Approves or rejects applications submitted by others.'],
    LOAN_OPERATIONS: ['Loan Operations', 'Disburses approved applications.'],
    ANALYST: ['Analyst', 'Views applications and analytics. Cannot change anything.'],
    DEMO: ['Demo User', 'Tries the portal with demo data.']
};

// Only permissions the API enforces are offered.
const ROLE_PERMISSIONS = [
    ['loans', 'view', 'View applications'],
    ['loans', 'create', 'Submit applications'],
    ['loans', 'edit', 'Request amendments and cancel'],
    ['loans', 'delete', 'Request deletion'],
    ['loans', 'approve', 'Approve or reject'],
    ['loans', 'disburse', 'Disburse'],
    ['customers', 'view', 'See full phone numbers'],
    ['analytics', 'view', 'View portfolio analytics']
];

const plain = value => {
    const text = String(value ?? '').replaceAll('_', ' ').toLowerCase();
    return text.charAt(0).toUpperCase() + text.slice(1);
};
const when = value => value ? new Date(value).toLocaleString([], {
    year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '';
const roleName = code => adminRoleCatalogue.find(role => role.role_code === code && !ROLE_HELP[code])?.role_name
    || ROLE_HELP[code]?.[0] || plain(code);
const roleText = code => ROLE_HELP[code]?.[1]
    || adminRoleCatalogue.find(role => role.role_code === code)?.description || '';
const assignableRoles = () => adminRoleCatalogue.filter(role => role.is_active && role.role_code !== 'SUPERADMIN')
    .map(role => [role.role_code, roleName(role.role_code)]);
const isLocked = user => user.locked_until && new Date(user.locked_until) > new Date();
const canUnlock = user => currentUser?.role === 'SUPERADMIN' && isLocked(user);
const lockMinutes = user => Math.max(1, Math.ceil((new Date(user.locked_until) - Date.now()) / 60000));
const emptyState = (icon, title, text) =>
    `<div class="adm-empty"><i class="bi ${icon}" aria-hidden="true"></i><strong>${title}</strong><span>${text}</span></div>`;

async function loadAdminConsole() {
    if (!currentUser || !['ADMIN', 'SUPERADMIN'].includes(currentUser.role)) return;
    try {
        const [users, signIns, activities, roles] = await Promise.all([
            apiRequest('/api/admin/users'),
            apiRequest('/api/admin/auth-audit?limit=500'),
            apiRequest('/api/admin/activity-audit?limit=1000'),
            apiRequest('/api/admin/roles')
        ]);
        [adminUsersCache, adminAuditCache, adminActivityAuditCache, adminRoleCatalogue] = [users, signIns, activities, roles];
        const filter = $('adminRoleFilter');
        const selected = filter.value;
        filter.innerHTML = '<option value="">All roles</option>' + roles.map(role =>
            `<option value="${escapeHTML(role.role_code)}">${escapeHTML(roleName(role.role_code))}</option>`).join('');
        filter.value = selected;
        renderAdminUsers();
        renderAdminRoles();
        renderAdminLog();
        await loadPrivilegedApprovals();
    } catch (error) {
        if (error.status !== 401) errorAlert('Administration could not load', error.message);
    }
}

// =========================================================
// USERS
// =========================================================

function renderAdminUsers() {
    const groups = {
        all: () => true,
        active: user => user.is_active && !isLocked(user),
        locked: user => user.is_active && isLocked(user),
        inactive: user => !user.is_active
    };
    document.querySelectorAll('[data-user-status]').forEach(chip => {
        const key = chip.dataset.userStatus;
        chip.classList.toggle('active', key === adminUserStatus);
        chip.setAttribute('aria-pressed', String(key === adminUserStatus));
        chip.querySelector('span').textContent = adminUsersCache.filter(groups[key]).length;
    });
    const query = $('adminUserSearch').value.trim().toLowerCase();
    const role = $('adminRoleFilter').value;
    const users = adminUsersCache.filter(user => groups[adminUserStatus](user)
        && (!role || user.role === role)
        && (!query || `${user.username} ${user.email || ''}`.toLowerCase().includes(query)));

    $('adminUsersRows').innerHTML = users.map(user => {
        const self = Number(user.user_id) === Number(currentUser?.user_id);
        const [status, tone] = !user.is_active ? ['Inactive', 'status-cancelled'] : isLocked(user) ? ['Locked', 'status-rejected'] : ['Active', 'status-approved'];
        return `<tr>
            <td data-label="User"><div class="adm-user"><span class="adm-avatar" aria-hidden="true">${escapeHTML(user.username.slice(0, 2).toUpperCase())}</span>
                <div><strong>${escapeHTML(user.username)}</strong>${self ? ' <span class="badge text-bg-primary">You</span>' : ''}
                <small>${user.email ? escapeHTML(user.email) : 'No email, cannot recover password'}</small></div></div></td>
            <td data-label="Role">${escapeHTML(roleName(user.role))}</td>
            <td data-label="Status"><div><span class="status-badge ${tone}">${status}</span>${status === 'Locked' ? `<small class="adm-lock">${lockMinutes(user)} min left</small>` : ''}</div></td>
            <td data-label="Last sign-in">${when(user.last_login_at) || 'Never'}</td>
            <td class="num"><div class="loan-row-actions">${canUnlock(user) ? `<button type="button" class="btn btn-sm btn-primary" onclick="unlockUser(${Number(user.user_id)})"
                aria-label="Unlock ${escapeHTML(user.username)}"><i class="bi bi-unlock" aria-hidden="true"></i> Unlock</button>` : ''}<button type="button" class="btn btn-sm btn-outline-primary" onclick="manageUser(${Number(user.user_id)})"
                aria-label="Manage ${escapeHTML(user.username)}">Manage</button></div></td>
        </tr>`;
    }).join('') || `<tr><td colspan="5">${emptyState('bi-person-x', 'No users found', 'Change the search or filters.')}</td></tr>`;
}

function manageUser(userId) {
    const user = adminUsersCache.find(item => Number(item.user_id) === Number(userId));
    if (!user) return;
    const self = Number(user.user_id) === Number(currentUser?.user_id);
    const superadmin = user.role === 'SUPERADMIN';
    const actions = [...(canUnlock(user) ? [['bi-unlock', 'Unlock account', 'Allow sign-in now. Takes effect immediately.', () => unlockUser(userId)]] : []), ...(superadmin ? [] : [
        ['bi-pencil-square', 'Edit details', 'Change username or email', () => editUserAccount(userId)],
        ['bi-shield-lock', 'Change role', `Now: ${escapeHTML(roleName(user.role))}`, () => changeUserRole(userId)],
        ['bi-key', 'Reset password', isLocked(user) ? 'Sets a temporary password and unlocks the account' : 'Set a temporary password', () => resetUserPassword(userId)],
        ...(self ? [] : [
            user.is_active
                ? ['bi-person-dash', 'Deactivate', 'Block sign-in and keep the account', () => toggleUser(userId, false)]
                : ['bi-person-check', 'Activate', 'Allow sign-in again', () => toggleUser(userId, true)],
            ['bi-trash3', 'Delete', 'Remove the account permanently', () => deleteUser(userId), 'danger']
        ])
    ])];
    portalDialog({
        icon: 'bi-person', title: escapeHTML(user.username), subtitle: escapeHTML(roleName(user.role)),
        showConfirm: false, cancelText: 'Close', width: 520,
        body: `${isLocked(user) && !canUnlock(user) ? dialogNote('warning', 'bi-lock', `Locked for ${lockMinutes(user)} more min. Ask a Superadmin to unlock it now.`) : ''}
               ${superadmin ? dialogNote('neutral', 'bi-lock', 'Superadmin accounts are protected and cannot be changed here.')
                : dialogNote('primary', 'bi-people', canUnlock(user) ? 'Changes other than unlocking need approval from another administrator.' : 'Every change needs approval from another administrator.')}
               <div class="adm-actions">${actions.map(([icon, title, text, , tone], index) => `
                <button type="button" class="adm-action ${tone ? 'is-' + tone : ''}" data-index="${index}">
                    <i class="bi ${icon}" aria-hidden="true"></i><span><strong>${title}</strong><small>${text}</small></span>
                    <i class="bi bi-chevron-right" aria-hidden="true"></i></button>`).join('')}</div>`,
        didOpen: popup => popup.querySelectorAll('.adm-action').forEach(button =>
            button.addEventListener('click', () => actions[Number(button.dataset.index)][3]()))
    });
}

async function unlockUser(userId) {
    const user = adminUsersCache.find(item => Number(item.user_id) === Number(userId));
    if (!user) return;
    const result = await portalDialog({
        icon: 'bi-unlock', title: 'Unlock account', subtitle: escapeHTML(user.username), confirmText: 'Unlock now', focus: '#requestReason',
        body: `${dialogFacts([['Account', escapeHTML(user.username)], ['Role', escapeHTML(roleName(user.role))], ['Unlocks by itself in', `${lockMinutes(user)} min`]])}
            ${dialogField({ id: 'requestReason', label: 'Reason', rows: 2, hint: 'Recorded in the audit log.', attrs: 'maxlength="500"' })}
            <label class="adm-confirm"><input type="checkbox" class="form-check-input" id="unlockVerified"> I have verified that the request came from this person.</label>
            ${dialogNote('primary', 'bi-info-circle', 'The user can sign in right away with their current password. If they forgot it, reset the password instead.')}`,
        preConfirm: () => {
            const reason = fieldValue('requestReason', 8, 'Reason needs at least 8 characters.');
            if (!$('unlockVerified').checked) throw new Error("Verify the person's identity first.");
            return apiRequest(`/api/admin/users/${Number(userId)}/unlock`, { method: 'POST', body: JSON.stringify({ reason }) });
        }
    });
    if (result.isConfirmed) {
        addPortalNotification('Account unlocked', `${user.username} can sign in now.`, 'success');
        Toast.fire({ icon: 'success', title: 'Account unlocked' });
    }
    await loadAdminConsole();
}

function generatePassword() {
    const sets = ['ABCDEFGHJKLMNPQRSTUVWXYZ', 'abcdefghijkmnpqrstuvwxyz', '23456789', '!@#$%*?-_'];
    const pick = text => text[crypto.getRandomValues(new Uint32Array(1))[0] % text.length];
    const chars = [...sets.map(pick), ...Array.from({ length: 12 }, () => pick(sets.join('')))];
    for (let i = chars.length - 1; i > 0; i--) {
        const j = crypto.getRandomValues(new Uint32Array(1))[0] % (i + 1);
        [chars[i], chars[j]] = [chars[j], chars[i]];
    }
    return chars.join('');
}

const strongPassword = value => value.length >= 14 && /[a-z]/.test(value) && /[A-Z]/.test(value)
    && /\d/.test(value) && /[^A-Za-z0-9]/.test(value);

const passwordField = id => `
    <div class="ui-field"><label class="form-label" for="${id}">Temporary password <span class="text-danger" aria-hidden="true">*</span></label>
        <div class="adm-password"><input class="form-control" id="${id}" type="text" maxlength="128" autocomplete="off" spellcheck="false" value="${escapeHTML(generatePassword())}" aria-describedby="${id}Hint">
        <button type="button" class="ui-btn ui-btn-secondary" data-generate>New</button>
        <button type="button" class="ui-btn ui-btn-secondary" data-copy>Copy</button></div>
        <div class="form-text" id="${id}Hint">Copy it now and share it securely. The user must change it at first sign-in.</div></div>`;

function bindPasswordField(popup, id) {
    const input = popup.querySelector('#' + id);
    popup.querySelector('[data-generate]').addEventListener('click', () => { input.value = generatePassword(); });
    popup.querySelector('[data-copy]').addEventListener('click', async event => {
        const button = event.currentTarget;
        try { await navigator.clipboard.writeText(input.value); } catch { input.select(); document.execCommand('copy'); }
        button.textContent = 'Copied';
    });
}

function bindRoleHelp(popup, id) {
    const select = popup.querySelector('#' + id);
    const show = () => { popup.querySelector(`#${id}Hint`).textContent = roleText(select.value); };
    select.addEventListener('change', show);
    show();
}

async function addUser() {
    const result = await portalDialog({
        icon: 'bi-person-plus', title: 'Add user', confirmText: 'Add user', focus: '#newUsername',
        body: `${dialogField({ id: 'newUsername', label: 'Username', hint: 'For example sokha.chan', attrs: 'maxlength="80" autocapitalize="none" spellcheck="false"' })}
            ${dialogField({ id: 'newUserEmail', label: 'Work email', type: 'email', hint: 'Used for password recovery', attrs: 'maxlength="254"' })}
            ${dialogField({ id: 'newRole', label: 'Role', options: assignableRoles(), value: 'LOAN_OFFICER', hint: ' ' })}
            ${passwordField('newPassword')}`,
        didOpen: popup => { bindPasswordField(popup, 'newPassword'); bindRoleHelp(popup, 'newRole'); },
        preConfirm: () => {
            const username = fieldValue('newUsername', 3, 'Enter a username of at least 3 characters.').toLowerCase();
            if (!/^[a-z0-9_.-]+$/.test(username)) throw new Error('Use only letters, numbers, dots, underscores or hyphens in the username.');
            const email = fieldValue('newUserEmail', 6, 'Enter a work email.');
            if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) throw new Error('Enter a valid email address.');
            const password = $('newPassword').value;
            if (!strongPassword(password)) throw new Error('The password needs 14+ characters with uppercase, lowercase, a number and a symbol.');
            return apiRequest('/api/admin/users', { method: 'POST', body: JSON.stringify({ username, email, password, role: $('newRole').value }) });
        }
    });
    if (!result.isConfirmed) return;
    addPortalNotification('User added', `${result.value.username} can now sign in.`, 'success');
    Toast.fire({ icon: 'success', title: 'User added' });
    await loadAdminConsole();
}

// =========================================================
// APPROVALS
// =========================================================

const REQUEST_LABELS = {
    LOAN_EDIT: 'Amend application', LOAN_DELETE: 'Delete application', USER_EDIT: 'Change user',
    USER_DELETE: 'Delete user', USER_PASSWORD_RESET: 'Reset password'
};

function displayValue(key, value) {
    if (value === null || value === undefined || value === '') return '—';
    if (key === 'loan_amount') return money(value);
    if (key === 'role') return escapeHTML(roleName(value));
    if (key === 'is_active') return value ? 'Active' : 'Inactive';
    return escapeHTML(value);
}

function approvalChangeHtml(item) {
    const proposed = item.proposed_change || {};
    if (['LOAN_DELETE', 'USER_DELETE'].includes(item.action_type)) return '';
    if (item.action_type === 'USER_PASSWORD_RESET') return '<p class="adm-hint">A new temporary password will be set.</p>';
    const current = item.current_values;
    const rows = Object.keys(proposed).filter(key => !current || String(current[key]) !== String(proposed[key])
        && !(key === 'loan_amount' && Number(current[key]) === Number(proposed[key])));
    if (!rows.length) return '<p class="adm-hint">No difference from the current record.</p>';
    const names = { is_active: 'Status', product_code: 'Product', loan_amount: 'Amount' };
    return `<div class="adm-diff">${rows.map(key => `<div><span>${names[key] || plain(key)}</span>
        ${current ? `<del>${displayValue(key, current[key])}</del><i class="bi bi-arrow-right" aria-label="changes to"></i>` : ''}
        <strong>${displayValue(key, proposed[key])}</strong></div>`).join('')}</div>`;
}

async function loadPrivilegedApprovals() {
    if (!currentUser || !['ADMIN', 'SUPERADMIN'].includes(currentUser.role)) return;
    const host = $('privilegedApprovalRows');
    try {
        const status = $('privilegedApprovalStatus').value;
        const [shown, pending] = await Promise.all([
            apiRequest(`/api/admin/privileged-approvals?status=${encodeURIComponent(status)}&limit=300`),
            status === 'PENDING' ? null : apiRequest('/api/admin/privileged-approvals?status=PENDING&limit=300')
        ]);
        privilegedApprovalCache = shown;
        const waiting = (pending || shown).filter(item => Number(item.requested_by_user_id) !== Number(currentUser.user_id)).length;
        $('privilegedApprovalTabCount').textContent = waiting;
        $('privilegedApprovalTabCount').hidden = !waiting;
        $('adminApprovalNotice').hidden = !waiting;
        $('adminApprovalNoticeText').textContent = `${waiting} request${waiting === 1 ? ' is' : 's are'} waiting for your approval.`;
        host.innerHTML = shown.map(item => {
            const own = Number(item.requested_by_user_id) === Number(currentUser.user_id);
            return `<article class="adm-request">
                <div class="adm-request-main">
                    <h3>${REQUEST_LABELS[item.action_type] || plain(item.action_type)}: ${escapeHTML(item.target_label || item.target_id)}
                        <span class="approval-status-pill approval-status-${escapeHTML(item.status.toLowerCase())}">${plain(item.status)}</span></h3>
                    <p class="adm-hint">${escapeHTML(item.requested_by_username)} · ${when(item.requested_at)}</p>
                    <p class="adm-reason">“${escapeHTML(item.reason)}”</p>
                    ${approvalChangeHtml(item)}
                    ${item.reviewed_by_username ? `<p class="adm-hint">Reviewed by ${escapeHTML(item.reviewed_by_username)}${item.review_comment ? `: ${escapeHTML(item.review_comment)}` : ''}</p>` : ''}
                </div>
                ${item.status !== 'PENDING' ? '' : own ? '<p class="adm-hint adm-request-side">Waiting for another administrator</p>' : `
                <div class="adm-request-side">
                    <button type="button" class="btn btn-success" data-approval-decision="APPROVE" data-approval-id="${Number(item.approval_id)}">Approve</button>
                    <button type="button" class="btn btn-outline-danger" data-approval-decision="REJECT" data-approval-id="${Number(item.approval_id)}">Reject</button>
                </div>`}
            </article>`;
        }).join('') || emptyState('bi-check2-circle', status === 'PENDING' ? 'Nothing to approve' : 'No requests', status === 'PENDING' ? 'New requests will appear here.' : 'Choose a different status.');
    } catch (error) {
        host.innerHTML = dialogNote('danger', 'bi-exclamation-triangle', escapeHTML(error.message));
    }
}

// =========================================================
// ROLES
// =========================================================

function renderAdminRoles() {
    const counts = code => adminUsersCache.filter(user => user.role === code).length;
    const order = Object.keys(ROLE_HELP);
    const roles = [...adminRoleCatalogue].sort((a, b) =>
        (order.indexOf(a.role_code) + 1 || 99) - (order.indexOf(b.role_code) + 1 || 99));
    const superadmin = currentUser?.role === 'SUPERADMIN';
    $('addRoleBtn').hidden = !superadmin;
    $('adminRoleRows').innerHTML = roles.map(role => {
        const custom = !role.is_system;
        const grants = ROLE_PERMISSIONS.filter(([feature, action]) => role.permissions?.[feature]?.includes?.(action)).map(item => item[2]);
        return `<tr>
            <td data-label="Role"><div><strong>${escapeHTML(roleName(role.role_code))}</strong>${custom ? ' <span class="badge text-bg-light">Custom</span>' : ''}</div></td>
            <td data-label="What they can do">${escapeHTML(custom && grants.length ? grants.join(', ') : roleText(role.role_code))}</td>
            <td data-label="Users" class="num">${counts(role.role_code)}</td>
            <td class="num">${custom && superadmin ? `<button type="button" class="btn btn-sm btn-outline-danger" onclick="deleteRole(${Number(role.role_id)})"
                ${counts(role.role_code) ? 'disabled title="Move its users to another role first"' : ''}>Delete</button>` : ''}</td>
        </tr>`;
    }).join('');
}

async function addRole() {
    const result = await portalDialog({
        icon: 'bi-shield-plus', title: 'Add role', confirmText: 'Add role', focus: '#customRoleName',
        body: `${dialogField({ id: 'customRoleName', label: 'Role name', hint: 'For example Senior Loan Reviewer', attrs: 'maxlength="60"' })}
            ${dialogField({ id: 'customRoleDescription', label: 'Description', required: false, attrs: 'maxlength="240"' })}
            <fieldset class="adm-checks"><legend class="form-label">This role can</legend>${ROLE_PERMISSIONS.map(([feature, action, text]) => `
                <label><input type="checkbox" class="form-check-input" value="${feature}.${action}" ${feature === 'loans' && action === 'view' ? 'checked' : ''}> ${text}</label>`).join('')}</fieldset>`,
        preConfirm: () => {
            const name = fieldValue('customRoleName', 2, 'Enter a role name.');
            const code = name.toUpperCase().replace(/[^A-Z0-9]+/g, '_').replace(/^[^A-Z]+|_+$/g, '').slice(0, 30);
            if (code.length < 2) throw new Error('The role name must contain letters.');
            const permissions = {};
            document.querySelectorAll('.adm-checks input:checked').forEach(box => {
                const [feature, action] = box.value.split('.');
                (permissions[feature] ||= []).push(action);
            });
            if (!Object.keys(permissions).length) throw new Error('Select at least one permission.');
            if (permissions.loans && !permissions.loans.includes('view')) permissions.loans.unshift('view');
            return apiRequest('/api/admin/roles', { method: 'POST', body: JSON.stringify({
                role_code: code, role_name: name, description: $('customRoleDescription').value.trim(), permissions }) });
        }
    });
    if (!result.isConfirmed) return;
    Toast.fire({ icon: 'success', title: 'Role added' });
    await loadAdminConsole();
}

async function deleteRole(roleId) {
    const role = adminRoleCatalogue.find(item => Number(item.role_id) === Number(roleId));
    const result = await portalDialog({
        icon: 'bi-trash3', tone: 'danger', title: 'Delete role', subtitle: escapeHTML(role?.role_name || ''), confirmText: 'Delete role',
        body: dialogNote('warning', 'bi-exclamation-triangle', 'This cannot be undone.'),
        preConfirm: () => apiRequest(`/api/admin/roles/${Number(roleId)}`, { method: 'DELETE' })
    });
    if (!result.isConfirmed) return;
    Toast.fire({ icon: 'success', title: 'Role deleted' });
    await loadAdminConsole();
}

// =========================================================
// ACTIVITY
// =========================================================

function adminLogRows() {
    const query = $('adminLogSearch').value.trim().toLowerCase();
    const failedOnly = $('adminLogResult').value === 'failed';
    const hideViews = $('adminLogChanges').checked;
    const rows = adminLogKind === 'activity'
        ? adminActivityAuditCache.filter(item => !hideViews || !['View', 'Read', 'Session'].includes(item.action)).map(item => ({
            time: item.created_at, user: item.username, what: item.summary || item.activity_label || item.resource,
            failed: Number(item.http_status) >= 400, from: item.ip_address || '—' }))
        : adminAuditCache.map(item => ({
            time: item.created_at, user: item.username, what: plain(item.event_type),
            failed: /FAILED|BLOCKED/.test(item.event_type), from: item.actor && item.actor !== item.username ? `By ${item.actor}` : '—' }));
    return rows.filter(row => (!failedOnly || row.failed) && (!query || `${row.user} ${row.what}`.toLowerCase().includes(query)));
}

function renderAdminLog() {
    document.querySelectorAll('[data-log-kind]').forEach(chip => {
        chip.classList.toggle('active', chip.dataset.logKind === adminLogKind);
        chip.setAttribute('aria-pressed', String(chip.dataset.logKind === adminLogKind));
    });
    $('adminLogChangesWrap').hidden = adminLogKind !== 'activity';
    const rows = adminLogRows();
    $('adminLogRows').innerHTML = rows.slice(0, adminLogLimit).map(row => `<tr>
        <td data-label="Time" class="text-nowrap">${when(row.time)}</td>
        <td data-label="User"><strong>${escapeHTML(row.user || 'Unknown')}</strong></td>
        <td data-label="What happened">${escapeHTML(row.what)}</td>
        <td data-label="Result"><span class="status-badge ${row.failed ? 'status-rejected' : 'status-approved'}">${row.failed ? 'Failed' : 'Success'}</span></td>
        <td data-label="Source">${escapeHTML(row.from)}</td></tr>`).join('')
        || `<tr><td colspan="5">${emptyState('bi-journal', 'No records', 'Change the search or filters.')}</td></tr>`;
    $('adminLogCount').textContent = `Showing ${Math.min(rows.length, adminLogLimit)} of ${rows.length}`;
    $('adminLogMore').hidden = rows.length <= adminLogLimit;
}

function downloadCsv(name, header, rows) {
    const cell = value => {
        let text = String(value ?? '');
        if (/^[\s]*[=+@\-]/.test(text)) text = "'" + text; // Prevent spreadsheet formulas.
        return `"${text.replace(/"/g, '""')}"`;
    };
    const url = URL.createObjectURL(new Blob(['﻿' + [header, ...rows].map(row => row.map(cell).join(',')).join('\r\n')],
        { type: 'text/csv;charset=utf-8' }));
    const link = Object.assign(document.createElement('a'), { href: url, download: `${name}-${new Date().toISOString().slice(0, 10)}.csv` });
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function exportAdminLog() {
    const rows = adminLogRows();
    if (!rows.length) return Toast.fire({ icon: 'info', title: 'Nothing to export' });
    downloadCsv(`portal-${adminLogKind}`, ['Time', 'User', 'What happened', 'Result', 'Source'],
        rows.map(row => [row.time, row.user, row.what, row.failed ? 'Failed' : 'Success', row.from]));
}

// =========================================================
// EVENTS
// =========================================================

$('adminUserSearch').addEventListener('input', renderAdminUsers);
$('adminRoleFilter').addEventListener('change', renderAdminUsers);
document.querySelectorAll('[data-user-status]').forEach(chip => chip.addEventListener('click', () => {
    adminUserStatus = chip.dataset.userStatus;
    renderAdminUsers();
}));
document.querySelectorAll('[data-log-kind]').forEach(chip => chip.addEventListener('click', () => {
    adminLogKind = chip.dataset.logKind;
    adminLogLimit = 50;
    renderAdminLog();
}));
['adminLogSearch', 'adminLogResult', 'adminLogChanges'].forEach(id => $(id).addEventListener('input', () => {
    adminLogLimit = 50;
    renderAdminLog();
}));
$('adminLogMore').addEventListener('click', () => { adminLogLimit += 50; renderAdminLog(); });
$('privilegedApprovalStatus').addEventListener('change', loadPrivilegedApprovals);
$('adminApprovalNoticeBtn').addEventListener('click', () => bootstrap.Tab.getOrCreateInstance($('admin-approvals-tab')).show());
