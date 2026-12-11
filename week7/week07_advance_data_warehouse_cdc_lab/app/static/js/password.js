/*
 * Password screens: forced change and emailed reset link share one form.
 * Loaded after the page script; uses portalDialog, apiRequest, escapeHTML, Toast.
 */

const PASSWORD_RULES = [
    ['14 or more characters', value => value.length >= 14],
    ['Upper and lower case letters', value => /[a-z]/.test(value) && /[A-Z]/.test(value)],
    ['A number', value => /\d/.test(value)],
    ['A symbol', value => /[^A-Za-z0-9]/.test(value)]
];

const passwordInput = (id, label, autocomplete) => `
    <div class="ui-field"><label class="form-label" for="${id}">${label}</label>
        <div class="pw-wrap"><input class="form-control" id="${id}" type="password" maxlength="256" autocomplete="${autocomplete}" spellcheck="false" autocapitalize="none">
        <button type="button" class="pw-eye" data-target="${id}" aria-label="Show ${label.toLowerCase()}" aria-pressed="false"><i class="bi bi-eye" aria-hidden="true"></i></button></div></div>`;

/** New + confirm fields with a live checklist. `current` adds the current-password field. */
function passwordForm({ current = '', next, confirm }) {
    const rule = (text, name) => `<li data-rule="${name}"><i class="bi bi-circle" aria-hidden="true"></i><span>${text}</span></li>`;
    return `${current ? passwordInput(current, 'Current password', 'current-password') : ''}
        ${passwordInput(next, 'New password', 'new-password')}
        ${passwordInput(confirm, 'Confirm new password', 'new-password')}
        <ul class="pw-rules" aria-label="Password requirements">${PASSWORD_RULES.map(([text], i) => rule(text, i)).join('')}${rule('Both new passwords match', 'match')}</ul>
        <p class="form-text mb-3">You cannot reuse your last 5 passwords.</p>`;
}

function bindPasswordForm(popup, { next, confirm }) {
    const value = id => popup.querySelector('#' + id).value;
    const refresh = () => {
        const password = value(next);
        const passed = { match: Boolean(password) && password === value(confirm) };
        PASSWORD_RULES.forEach(([, test], i) => { passed[i] = test(password); });
        popup.querySelectorAll('[data-rule]').forEach(item => {
            const ok = passed[item.dataset.rule];
            item.classList.toggle('is-met', ok);
            item.querySelector('i').className = `bi ${ok ? 'bi-check-circle-fill' : 'bi-circle'}`;
        });
    };
    popup.querySelectorAll('.pw-wrap input').forEach(input => {
        input.addEventListener('input', () => { refresh(); Swal.resetValidationMessage(); });
        input.addEventListener('keydown', event => { if (event.key === 'Enter') Swal.clickConfirm(); });
    });
    popup.querySelectorAll('.pw-eye').forEach(button => button.addEventListener('click', () => {
        const input = popup.querySelector('#' + button.dataset.target);
        const show = input.type === 'password';
        input.type = show ? 'text' : 'password';
        button.setAttribute('aria-pressed', String(show));
        button.setAttribute('aria-label', button.getAttribute('aria-label').replace(show ? 'Show' : 'Hide', show ? 'Hide' : 'Show'));
        button.querySelector('i').className = `bi ${show ? 'bi-eye-slash' : 'bi-eye'}`;
    }));
}

/** Returns the passwords, or throws the message to show. */
function readPasswordForm({ current = '', next, confirm }) {
    const value = id => document.getElementById(id)?.value || '';
    if (current && !value(current)) throw new Error('Enter your current password.');
    const password = value(next);
    const missing = PASSWORD_RULES.find(([, test]) => !test(password));
    if (missing) throw new Error(`The new password needs: ${missing[0].toLowerCase()}.`);
    if (current && password === value(current)) throw new Error('The new password must be different from the current one.');
    if (password !== value(confirm)) throw new Error('The new passwords do not match.');
    return { current: current ? value(current) : '', password };
}

async function requirePasswordChange(user) {
    if (!user?.must_change_password) return true;
    const fields = { current: 'firstLoginCurrentPassword', next: 'firstLoginNewPassword', confirm: 'firstLoginConfirmPassword' };
    const result = await portalDialog({
        icon: 'bi-shield-lock', title: 'Change your password', locked: true,
        subtitle: user.password_expired ? 'Your password is more than 60 days old.' : 'Set your own password to continue.',
        confirmText: 'Update password', cancelText: 'Sign out', focus: '#' + fields.current, width: 500,
        body: passwordForm(fields),
        didOpen: popup => bindPasswordForm(popup, fields),
        preConfirm: () => {
            const { current, password } = readPasswordForm(fields);
            return apiRequest('/api/auth/change-password', {
                method: 'POST', body: JSON.stringify({ current_password: current, new_password: password })
            });
        }
    });
    if (!result.isConfirmed) {
        await signOut(); // Reloads the page.
        return new Promise(() => {});
    }
    // The password change invalidated the previous token.
    accessToken = result.value.access_token;
    sessionStorage.setItem('loan_access_token', accessToken);
    applyIdentity({ ...user, ...(result.value.user || {}), must_change_password: false });
    Toast.fire({ icon: 'success', title: 'Password updated' });
    return true;
}

async function openPasswordReset(token) {
    const fields = { next: 'resetNewPassword', confirm: 'resetConfirmPassword' };
    const result = await portalDialog({
        icon: 'bi-key', title: 'Create a new password', subtitle: 'This link works once and expires after 30 minutes.', locked: true,
        confirmText: 'Reset password', cancelText: 'Cancel', focus: '#' + fields.next, width: 500,
        body: passwordForm(fields),
        didOpen: popup => bindPasswordForm(popup, fields),
        preConfirm: () => apiRequest('/api/auth/password-reset/complete', {
            method: 'POST', body: JSON.stringify({ token, new_password: readPasswordForm(fields).password })
        })
    });
    if (result.isConfirmed) await successAlert('Password reset', 'Your password has been updated. You can now sign in.');
}
