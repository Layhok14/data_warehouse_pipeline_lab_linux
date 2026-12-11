/*
 * Loan review, maker-checker requests and session control.
 * Loaded after the page script; uses its apiRequest, escapeHTML, money, Toast,
 * currentUser and accessToken. The API enforces every rule shown here.
 */

// =========================================================
// LOAN REVIEW
// =========================================================

const LOAN_ACTIONS = {
    APPROVED: { label: 'Approve', icon: 'bi-check2-circle', tone: 'success', button: 'ui-btn-success',
        title: 'Approve application', comment: 'Credit rationale', hint: 'Summarise the basis for approval.' },
    REJECTED: { label: 'Reject', icon: 'bi-x-circle', tone: 'danger', button: 'ui-btn-danger-outline',
        title: 'Reject application', comment: 'Decision comment', hint: 'Explain the decision for the credit file.' },
    DISBURSED: { label: 'Disburse', icon: 'bi-cash-coin', tone: 'primary', button: 'ui-btn-primary',
        title: 'Confirm disbursement', comment: 'Payment reference', hint: 'Enter the transfer or voucher reference.' },
    CANCELLED: { label: 'Cancel application', icon: 'bi-slash-circle', tone: 'warning', button: 'ui-btn-secondary',
        title: 'Cancel application', comment: 'Comment', hint: 'Record why the application is withdrawn.' }
};

const LOAN_REASON_LABELS = {};

const EVENT_LABELS = {
    CREATED: ['Application submitted', 'bi-send', 'primary'],
    FIRST_APPROVAL: ['First approval given', 'bi-check2', 'success'],
    EDITED: ['Details amended', 'bi-pencil', 'warning'],
    APPROVED: ['Approved', 'bi-check2-circle', 'success'],
    REJECTED: ['Rejected', 'bi-x-circle', 'danger'],
    DISBURSED: ['Disbursed', 'bi-cash-coin', 'primary'],
    CANCELLED: ['Cancelled', 'bi-slash-circle', 'neutral'],
    PENDING: ['Returned to pending', 'bi-arrow-counterclockwise', 'neutral']
};

const readable = value => {
    const text = String(value ?? '').replaceAll('_', ' ').toLowerCase();
    return text.charAt(0).toUpperCase() + text.slice(1);
};

const dateTime = value => value ? new Date(value).toLocaleString([], {
    year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—';

function indicativeInstalment(amount, annualRate, months) {
    const rate = Number(annualRate) / 1200;
    const principal = Number(amount);
    return rate ? principal * rate / (1 - Math.pow(1 + rate, -months)) : principal / months;
}

function loanStages(loan) {
    const status = loan.loan_status;
    const closed = status === 'REJECTED' || status === 'CANCELLED';
    const decided = ['APPROVED', 'DISBURSED', 'REJECTED'].includes(status);
    const stages = [
        ['Submitted', 'done'],
        [status === 'REJECTED' ? 'Rejected' : 'Credit decision',
            status === 'REJECTED' ? 'failed' : decided ? 'done' : closed ? 'off' : 'current'],
        [status === 'CANCELLED' ? 'Cancelled' : 'Disbursement',
            status === 'CANCELLED' ? 'failed' : status === 'DISBURSED' ? 'done' : status === 'APPROVED' ? 'current' : 'off']
    ];
    return `<ol class="ui-stages" aria-label="Application progress">${stages.map(([label, state], index) =>
        `<li class="is-${state}"><span>${state === 'done' ? '<i class="bi bi-check-lg"></i>'
            : state === 'failed' ? '<i class="bi bi-x-lg"></i>' : index + 1}</span>${label}</li>`).join('')}</ol>`;
}

function loanTimeline(events) {
    if (!events.length) return '<p class="text-muted small mb-0">No history recorded.</p>';
    return `<ol class="ui-timeline">${[...events].reverse().map(event => {
        const [label, icon, tone] = EVENT_LABELS[event.event_type] || EVENT_LABELS[event.new_status]
            || [readable(event.event_type), 'bi-dot', 'neutral'];
        return `<li><span class="ui-timeline-icon tone-${tone}" aria-hidden="true"><i class="bi ${icon}"></i></span><div>
            <strong>${label}</strong>${event.reason_code ? ` · ${escapeHTML(LOAN_REASON_LABELS[event.reason_code] || readable(event.reason_code))}` : ''}
            <small>${escapeHTML(event.actor_username)}${event.actor_role ? ` (${escapeHTML(readable(event.actor_role))})` : ''} · ${dateTime(event.created_at)}</small>
            ${event.comment ? `<p>${escapeHTML(event.comment)}</p>` : ''}</div></li>`;
    }).join('')}</ol>`;
}

async function reviewLoan(loanId) {
    let loan;
    try {
        loan = await apiRequest(`/api/loans/${Number(loanId)}`);
    } catch (error) {
        if (error.status !== 401) errorAlert('Unable to Open Application', error.message);
        return;
    }
    loan.actions.forEach(action => Object.assign(LOAN_REASON_LABELS, action.reason_codes));

    const approvals = loan.approvals_required > 1 && loan.loan_status === 'PENDING'
        ? dialogNote('warning', 'bi-people', `<strong>Two approvals required.</strong> Amount is above ${money(loan.dual_approval_threshold)}. ${loan.approvals_obtained} of ${loan.approvals_required} obtained.`)
        : '';
    const pending = loan.change_pending
        ? dialogNote('warning', 'bi-hourglass-split', `<strong>${loan.change_pending === 'LOAN_DELETE' ? 'Deletion' : 'Amendment'} awaiting approval.</strong> Decisions are paused until it is resolved.`)
        : '';
    const blocked = [...new Set(loan.actions.filter(a => !a.allowed && !loan.change_pending).map(a => a.blocked_reason))];

    portalDialog({
        icon: 'bi-file-earmark-text', title: `Application ${escapeHTML(loan.application_number)}`,
        subtitle: `${statusBadge(loan.loan_status)} <span>Submitted ${dateTime(loan.created_at)}</span>`,
        width: 760, showConfirm: false, cancelText: 'Close',
        body: `
            ${loanStages(loan)}
            ${pending}${approvals}
            ${dialogFacts([
                ['Customer', escapeHTML(loan.customer_name)], ['Phone', escapeHTML(loan.phone)], ['City', escapeHTML(loan.city)],
                ['Product', escapeHTML(loan.product_name)], ['Amount', money(loan.loan_amount)],
                ['Tenor', `${Number(loan.tenor_months)} months`],
                ['Interest rate', `${Number(loan.annual_interest_rate)}% p.a.`],
                ['Indicative instalment', `${money(indicativeInstalment(loan.loan_amount, loan.annual_interest_rate, loan.tenor_months))} / month`],
                ['Last updated', dateTime(loan.updated_at)]
            ])}
            <div class="ui-purpose"><span>Purpose</span>${escapeHTML(loan.loan_purpose)}</div>
            ${loan.actions.length ? `
                <h3 class="ui-section-title">Available actions</h3>
                <div class="ui-action-row">${loan.actions.map(action => {
                    const config = LOAN_ACTIONS[action.status];
                    return `<button type="button" class="ui-btn ${config.button}" data-loan-action="${action.status}" ${action.allowed ? '' : 'disabled'}>
                        <i class="bi ${config.icon}" aria-hidden="true"></i> ${config.label}</button>`;
                }).join('')}</div>
                ${blocked.map(reason => dialogNote('neutral', 'bi-lock', escapeHTML(reason))).join('')}` : ''}
            <h3 class="ui-section-title">History</h3>
            ${loanTimeline(loan.events)}`,
        didOpen: popup => popup.querySelectorAll('[data-loan-action]').forEach(button =>
            button.addEventListener('click', () => decideLoan(loan, button.dataset.loanAction)))
    });
}

async function decideLoan(loan, status) {
    const config = LOAN_ACTIONS[status];
    const codes = Object.entries(loan.actions.find(action => action.status === status)?.reason_codes || {});
    const final = status !== 'APPROVED';
    const result = await portalDialog({
        icon: config.icon, tone: config.tone === 'danger' ? 'danger' : config.tone,
        title: config.title, subtitle: escapeHTML(loan.application_number),
        confirmText: config.label, cancelText: 'Back', focus: 'select, textarea',
        body: `
            ${dialogFacts([['Customer', escapeHTML(loan.customer_name)], ['Product', escapeHTML(loan.product_name)], ['Amount', money(loan.loan_amount)]])}
            ${codes.length ? dialogField({ id: 'decisionReason', label: 'Reason', options: [['', 'Select a reason'], ...codes] }) : ''}
            ${dialogField({ id: 'decisionComment', label: config.comment, rows: 3, hint: config.hint, attrs: 'maxlength="500"' })}
            ${final ? dialogNote('warning', 'bi-exclamation-triangle', 'This is final and cannot be reversed.') : ''}`,
        preConfirm: () => {
            const payload = { loan_status: status, expected_updated_at: loan.updated_at };
            if (codes.length) payload.reason_code = fieldValue('decisionReason', 1, 'Select a reason.');
            payload.comment = fieldValue('decisionComment', 5, `${config.comment} needs at least 5 characters.`);
            return apiRequest(`/api/loans/${Number(loan.loan_id)}/status`, { method: 'PATCH', body: JSON.stringify(payload) });
        }
    });
    if (!result.isConfirmed) return reviewLoan(loan.loan_id);
    const done = result.value.status === status;
    addPortalNotification(done ? `Application ${readable(status).toLowerCase()}` : 'First approval recorded',
        `${loan.application_number}: ${result.value.message}`, done ? 'success' : 'info');
    Toast.fire({ icon: done ? 'success' : 'info', title: done ? `${loan.application_number} ${status.toLowerCase()}` : 'First approval recorded' });
    await loadLoans();
}

// =========================================================
// MAKER-CHECKER REQUESTS
// =========================================================

const reasonField = (hint = 'The approver sees this reason.') =>
    dialogField({ id: 'requestReason', label: 'Business reason', rows: 2, hint, attrs: 'maxlength="500"' });
const reasonValue = () => fieldValue('requestReason', 8, 'Business reason needs at least 8 characters.');
const approvalNote = text => dialogNote('primary', 'bi-people', `<strong>Requires independent approval.</strong> ${text}`);

function requestSubmitted(title, message) {
    addPortalNotification(title, message, 'info');
    Toast.fire({ icon: 'info', title: 'Submitted for approval' });
}

function cachedLoan(loanId) {
    const loan = window.loanRecordCache?.get(Number(loanId));
    if (!loan) errorAlert('Application Not Found', 'Refresh the loan list and try again.');
    return loan;
}

async function deleteLoan(loanId) {
    const loan = cachedLoan(loanId);
    if (!loan) return;
    const result = await portalDialog({
        icon: 'bi-trash3', tone: 'danger', title: 'Request deletion', subtitle: escapeHTML(loan.application_number),
        confirmText: 'Request deletion', focus: '#requestReason',
        body: `
            ${dialogFacts([['Customer', escapeHTML(loan.customer_name)], ['Product', escapeHTML(loan.product_name)], ['Amount', money(loan.loan_amount)]])}
            ${reasonField()}
            ${approvalNote('Once approved, the application is removed permanently. The customer record and audit history are kept.')}`,
        preConfirm: () => apiRequest(`/api/loans/${Number(loanId)}`, { method: 'DELETE', body: JSON.stringify({ reason: reasonValue() }) })
    });
    if (!result.isConfirmed) return;
    requestSubmitted('Deletion submitted for approval', `${loan.application_number} stays active until an administrator approves the request.`);
    await loadLoans();
}

async function editLoan(loanId) {
    const loan = cachedLoan(loanId);
    if (!loan) return;
    let products;
    try {
        products = await apiRequest('/api/products');
    } catch (error) {
        errorAlert('Unable to Edit Application', error.message);
        return;
    }
    const result = await portalDialog({
        icon: 'bi-pencil-square', title: 'Request amendment', subtitle: escapeHTML(loan.application_number),
        confirmText: 'Submit for approval', width: 680, focus: '#editCustomerName',
        body: `
            <h3 class="ui-section-title">Customer record <small>Shared with the customer's other applications</small></h3>
            <div class="ui-grid">
                ${dialogField({ id: 'editCustomerName', label: 'Customer name', value: loan.customer_name, attrs: 'maxlength="150"' })}
                ${dialogField({ id: 'editCustomerPhone', label: 'Phone number', value: loan.phone, attrs: 'maxlength="30"' })}
                ${dialogField({ id: 'editCustomerCity', label: 'City', value: loan.city, attrs: 'maxlength="100"' })}
            </div>
            <h3 class="ui-section-title">This application</h3>
            <div class="ui-grid">
                ${dialogField({ id: 'editLoanProduct', label: 'Loan product', value: loan.product_code, options: products.map(p => [p.product_code, p.product_name]) })}
                ${dialogField({ id: 'editLoanAmount', label: 'Requested amount (USD)', type: 'number', value: Number(loan.loan_amount), attrs: 'min="0.01" max="10000000" step="0.01"' })}
            </div>
            ${reasonField()}
            ${approvalNote('Current details stay in force until approved. An approved amendment voids any first approval.')}`,
        preConfirm: () => {
            const payload = {
                customer_name: fieldValue('editCustomerName', 2, 'Enter a customer name.'),
                phone: fieldValue('editCustomerPhone', 6, 'Enter a valid phone number.'),
                city: fieldValue('editCustomerCity', 2, 'Enter a city.'),
                product_code: fieldValue('editLoanProduct', 1, 'Select a loan product.'),
                loan_amount: Number(fieldValue('editLoanAmount', 1, 'Enter the requested amount.'))
            };
            if (!(payload.loan_amount > 0 && payload.loan_amount <= 10000000)) {
                throw new Error('Enter an amount between 0.01 and 10,000,000.');
            }
            const unchanged = payload.customer_name === loan.customer_name && payload.phone === loan.phone
                && payload.city === loan.city && payload.product_code === loan.product_code
                && payload.loan_amount === Number(loan.loan_amount);
            if (unchanged) throw new Error('Change at least one field before submitting.');
            payload.reason = reasonValue();
            return apiRequest(`/api/loans/${Number(loanId)}`, { method: 'PATCH', body: JSON.stringify(payload) });
        }
    });
    if (!result.isConfirmed) return;
    requestSubmitted('Amendment submitted for approval', `${loan.application_number} keeps its current details until the request is approved.`);
    await loadLoans();
}

// ---- Platform users

function manageableUser(userId) {
    const user = adminUsersCache.find(item => Number(item.user_id) === Number(userId));
    if (user?.role === 'SUPERADMIN') {
        Toast.fire({ icon: 'warning', title: 'Superadmin accounts are protected' });
        return null;
    }
    return user || null;
}

const userFacts = user => dialogFacts([['Account', escapeHTML(user.username)], ['Role', escapeHTML(readable(user.role))],
    ['Status', user.is_active ? 'Active' : 'Inactive']]);

const submitUserChange = (userId, changes) =>
    apiRequest(`/api/admin/users/${Number(userId)}`, { method: 'PATCH', body: JSON.stringify({ ...changes, reason: reasonValue() }) });

async function editUserAccount(userId) {
    const user = manageableUser(userId);
    if (!user) return;
    const result = await portalDialog({
        icon: 'bi-person-gear', title: 'Edit account', subtitle: escapeHTML(user.username),
        confirmText: 'Submit for approval', focus: '#editAccountUsername',
        body: `
            ${dialogField({ id: 'editAccountUsername', label: 'Username', value: user.username, hint: '3–80 letters, numbers, dots, underscores or hyphens.', attrs: 'maxlength="80" autocapitalize="none" spellcheck="false"' })}
            ${dialogField({ id: 'editAccountEmail', label: 'Work email', type: 'email', value: user.email || '', required: false, hint: 'Needed for password recovery.', attrs: 'maxlength="254"' })}
            ${reasonField()}${approvalNote('Another administrator must approve this change.')}`,
        preConfirm: () => {
            const username = fieldValue('editAccountUsername', 3, 'Enter a username.').toLowerCase();
            const email = document.getElementById('editAccountEmail').value.trim().toLowerCase();
            if (!/^[a-z0-9_.-]{3,80}$/.test(username)) throw new Error('Username contains invalid characters.');
            const changes = {};
            if (username !== String(user.username).toLowerCase()) changes.username = username;
            if (email !== String(user.email || '').toLowerCase()) {
                if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) throw new Error('Enter a valid email address.');
                changes.email = email;
            }
            if (!Object.keys(changes).length) throw new Error('Change the username or email before submitting.');
            return submitUserChange(userId, changes);
        }
    });
    if (!result.isConfirmed) return;
    requestSubmitted('Account change submitted', `Changes to ${user.username} are awaiting approval.`);
    await loadAdminConsole();
}

async function changeUserRole(userId) {
    const user = manageableUser(userId);
    if (!user) return;
    const result = await portalDialog({
        icon: 'bi-shield-lock', title: 'Change role', subtitle: escapeHTML(user.username),
        confirmText: 'Submit for approval', focus: '#changeRole',
        body: `${dialogField({ id: 'changeRole', label: 'New role', options: assignableRoles(), value: user.role, hint: ' ' })}
            ${reasonField()}${approvalNote('Access changes after another administrator approves.')}`,
        didOpen: popup => bindRoleHelp(popup, 'changeRole'),
        preConfirm: () => {
            const role = document.getElementById('changeRole').value;
            if (role === user.role) throw new Error('Select a different role.');
            return submitUserChange(userId, { role });
        }
    });
    if (!result.isConfirmed) return;
    requestSubmitted('Role change submitted', `${user.username}'s role change is awaiting approval.`);
    await loadAdminConsole();
}

async function toggleUser(userId, isActive) {
    const user = manageableUser(userId);
    if (!user) return;
    const verb = isActive ? 'activate' : 'deactivate';
    const result = await portalDialog({
        icon: isActive ? 'bi-person-check' : 'bi-person-dash', tone: isActive ? 'primary' : 'danger',
        title: `Request to ${verb} account`, subtitle: escapeHTML(user.username),
        confirmText: 'Submit for approval', focus: '#requestReason',
        body: `${userFacts(user)}${reasonField()}${approvalNote(isActive ? 'The user can sign in after approval.' : 'The user loses access after approval.')}`,
        preConfirm: () => submitUserChange(userId, { is_active: isActive })
    });
    if (!result.isConfirmed) return;
    requestSubmitted('Account status change submitted', `The request to ${verb} ${user.username} is awaiting approval.`);
    await loadAdminConsole();
}

async function deleteUser(userId) {
    const user = manageableUser(userId);
    if (!user) return;
    const result = await portalDialog({
        icon: 'bi-person-x', tone: 'danger', title: 'Request account deletion', subtitle: escapeHTML(user.username),
        confirmText: 'Request deletion', focus: '#requestReason',
        body: `${userFacts(user)}${reasonField()}${approvalNote('Once approved, the account is removed permanently. Audit history is kept.')}`,
        preConfirm: () => apiRequest(`/api/admin/users/${Number(userId)}`, { method: 'DELETE', body: JSON.stringify({ reason: reasonValue() }) })
    });
    if (!result.isConfirmed) return;
    requestSubmitted('Account deletion submitted', `${user.username} stays active until the request is approved.`);
    await loadAdminConsole();
}

async function resetUserPassword(userId) {
    const user = manageableUser(userId);
    if (!user) return;
    const result = await portalDialog({
        icon: 'bi-key', title: 'Request password reset', subtitle: escapeHTML(user.username),
        confirmText: 'Submit for approval', focus: '#adminResetPassword',
        body: `
            ${passwordField('adminResetPassword')}
            ${reasonField()}
            ${approvalNote('The temporary password works after approval and must be changed at the next sign-in. Share it through a secure channel.')}`,
        didOpen: popup => bindPasswordField(popup, 'adminResetPassword'),
        preConfirm: () => {
            const password = document.getElementById('adminResetPassword').value;
            if (!strongPassword(password)) {
                throw new Error('The temporary password does not meet the requirements.');
            }
            return submitUserChange(userId, { password });
        }
    });
    if (!result.isConfirmed) return;
    requestSubmitted('Password reset submitted', `The password reset for ${user.username} is awaiting approval.`);
    await loadAdminConsole();
}

// ---- Approval queue

$('privilegedApprovalRows')?.addEventListener('click', async event => {
    const button = event.target.closest('[data-approval-decision]');
    const item = button && privilegedApprovalCache.find(x => String(x.approval_id) === button.dataset.approvalId);
    if (!item) return;
    const approve = button.dataset.approvalDecision === 'APPROVE';
    const result = await portalDialog({
        icon: approve ? 'bi-shield-check' : 'bi-shield-x', tone: approve ? 'success' : 'danger',
        title: approve ? 'Approve request' : 'Reject request',
        subtitle: `${escapeHTML(REQUEST_LABELS[item.action_type] || readable(item.action_type))}`,
        confirmText: approve ? 'Approve and apply' : 'Reject request', focus: '#reviewComment',
        body: `
            ${dialogFacts([['Target', escapeHTML(item.target_label || item.target_type)], ['Requested by', escapeHTML(item.requested_by_username)], ['Requested', dateTime(item.requested_at)]])}
            <div class="ui-purpose"><span>Business reason</span>${escapeHTML(item.reason)}</div>
            ${approvalChangeHtml(item)}
            ${dialogField({ id: 'reviewComment', label: 'Reviewer comment', rows: 3, required: !approve, attrs: 'maxlength="1000"' })}
            ${dialogNote(approve ? 'warning' : 'neutral', 'bi-info-circle', approve ? 'The change is applied immediately.' : 'Nothing changes and the request is closed.')}`,
        preConfirm: () => {
            const comment = approve ? document.getElementById('reviewComment').value.trim()
                : fieldValue('reviewComment', 5, 'Explain the rejection (at least 5 characters).');
            return apiRequest(`/api/admin/privileged-approvals/${Number(item.approval_id)}/review`, {
                method: 'POST', body: JSON.stringify({ decision: approve ? 'APPROVE' : 'REJECT', comment })
            });
        }
    });
    if (result.isConfirmed) Toast.fire({ icon: 'success', title: approve ? 'Approved and applied' : 'Request rejected' });
    await loadAdminConsole();
});

// =========================================================
// SESSION CONTROL: idle sign-out and token renewal
// =========================================================

const IDLE_LIMIT_MS = 15 * 60 * 1000;
const IDLE_WARNING_MS = 60 * 1000;
const RENEW_EVERY_MS = 10 * 60 * 1000;
let lastActivityAt = Date.now();
let lastRenewAt = Date.now();

['pointerdown', 'keydown', 'wheel', 'touchstart'].forEach(name =>
    document.addEventListener(name, () => {
        if (!document.getElementById('idleWarning')) lastActivityAt = Date.now();
    }, { passive: true }));

function closeIdleWarning() {
    document.getElementById('idleWarning')?.remove();
}

function openIdleWarning() {
    const overlay = document.createElement('div');
    overlay.id = 'idleWarning';
    overlay.className = 'ui-idle';
    overlay.innerHTML = `<div role="alertdialog" aria-modal="true" aria-labelledby="idleTitle" aria-describedby="idleText">
        <h2 id="idleTitle">Still there?</h2>
        <p id="idleText">You will be signed out in <strong id="idleSeconds"></strong> seconds to protect customer data.</p>
        <button type="button" class="ui-btn ui-btn-primary">Stay signed in</button></div>`;
    document.body.appendChild(overlay);
    const button = overlay.querySelector('button');
    button.addEventListener('click', () => {
        lastActivityAt = Date.now();
        closeIdleWarning();
    });
    button.focus();
}

async function endIdleSession() {
    closeIdleWarning();
    try { await apiRequest('/api/auth/logout', { method: 'POST' }); } catch (_) { /* Local sign-out still applies. */ }
    accessToken = null;
    sessionStorage.removeItem('loan_access_token');
    sessionStorage.removeItem('loan_active_workspace');
    sessionStorage.setItem('loan_signout_message', 'You were signed out after 15 minutes of inactivity.');
    window.location.reload();
}

setInterval(async () => {
    if (!accessToken) {
        lastActivityAt = Date.now();
        return closeIdleWarning();
    }
    const idle = Date.now() - lastActivityAt;
    if (idle >= IDLE_LIMIT_MS) return endIdleSession();
    if (idle >= IDLE_LIMIT_MS - IDLE_WARNING_MS) {
        if (!document.getElementById('idleWarning')) openIdleWarning();
        document.getElementById('idleSeconds').textContent = Math.ceil((IDLE_LIMIT_MS - idle) / 1000);
    }
    if (idle < RENEW_EVERY_MS && Date.now() - lastRenewAt >= RENEW_EVERY_MS) {
        lastRenewAt = Date.now();
        try {
            const renewed = await apiRequest('/api/auth/refresh', { method: 'POST' });
            if (accessToken) {
                accessToken = renewed.access_token;
                sessionStorage.setItem('loan_access_token', accessToken);
            }
        } catch (_) { /* An expired session is handled by apiRequest. */ }
    }
}, 1000);
