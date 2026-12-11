/*
 * One dialog system for the whole portal. Loaded before the page script.
 * Every SweetAlert modal gets the same shell, button order and button styles;
 * portalDialog() builds the standard header and body.
 */
(function () {
    'use strict';

    const baseFire = Swal.fire;
    const DANGER_COLORS = ['#c52f45', '#c43d4b', '#c45b5b', '#dc2626'];

    const joinClass = (...names) => names.filter(Boolean).join(' ');

    Swal.fire = function (...args) {
        // Toast.fire() comes from a mixin and keeps its own layout.
        if (this !== Swal && this !== undefined && this !== window.Swal) return baseFire.apply(this, args);

        const options = typeof args[0] === 'object' && args[0] !== null
            ? { ...args[0] }
            : { title: args[0], text: args[1], icon: args[2] };
        if (options.toast) return baseFire.call(Swal, options);

        const custom = options.customClass || {};
        const danger = options.tone === 'danger'
            || (options.icon !== 'error' && DANGER_COLORS.includes(String(options.confirmButtonColor).toLowerCase()));
        delete options.tone;
        delete options.confirmButtonColor;
        delete options.cancelButtonColor;
        delete options.background;

        return baseFire.call(Swal, {
            ...options,
            backdrop: true,
            heightAuto: false,
            buttonsStyling: false,
            reverseButtons: true, // Cancel on the left, action on the right, everywhere.
            customClass: {
                ...custom,
                popup: joinClass('ui-dialog', custom.popup),
                actions: joinClass('ui-dialog-actions', custom.actions),
                confirmButton: joinClass('ui-btn', danger ? 'ui-btn-danger' : 'ui-btn-primary', custom.confirmButton),
                cancelButton: joinClass('ui-btn ui-btn-secondary', custom.cancelButton)
            }
        });
    };

    /**
     * Standard dialog: icon + title + subtitle header, body, right-aligned actions.
     * preConfirm may throw; the message is shown and the user's input is kept.
     */
    window.portalDialog = function ({ icon = 'bi-info-circle', tone = 'primary', title, subtitle = '', body = '',
        confirmText = 'Confirm', cancelText = 'Cancel', showConfirm = true, showCancel = true,
        width = 560, locked = false, focus, didOpen, preConfirm }) {
        return Swal.fire({
            html: `
                <section class="ui-dialog-shell">
                    <header class="ui-dialog-head">
                        <span class="ui-dialog-icon tone-${tone}" aria-hidden="true"><i class="bi ${icon}"></i></span>
                        <div>
                            <h2 id="uiDialogTitle">${title}</h2>
                            ${subtitle ? `<p>${subtitle}</p>` : ''}
                        </div>
                    </header>
                    <div class="ui-dialog-body">${body}</div>
                </section>`,
            tone,
            width,
            padding: 0,
            showConfirmButton: showConfirm,
            showCancelButton: showCancel,
            confirmButtonText: confirmText,
            cancelButtonText: cancelText,
            focusConfirm: false,
            showLoaderOnConfirm: Boolean(preConfirm),
            allowOutsideClick: () => !locked && !Swal.isLoading(),
            allowEscapeKey: () => !locked && !Swal.isLoading(),
            customClass: { popup: 'ui-dialog-standard' },
            didOpen: popup => {
                popup.setAttribute('aria-labelledby', 'uiDialogTitle');
                if (didOpen) didOpen(popup);
                const target = focus && popup.querySelector(focus);
                if (target) target.focus();
                popup.querySelector('.swal2-html-container').scrollTop = 0; // Open at the top.
            },
            preConfirm: preConfirm && (async () => {
                try {
                    return await preConfirm();
                } catch (error) {
                    Swal.showValidationMessage(escapeHTML(error.message || 'The request could not be completed.'));
                    return false;
                }
            })
        });
    };

    window.dialogField = ({ id, label, type = 'text', value = '', hint = '', required = true, options, rows, attrs = '' }) => {
        const mark = required ? ' <span class="text-danger" aria-hidden="true">*</span>' : ' <small class="text-muted">(optional)</small>';
        const described = hint ? ` aria-describedby="${id}Hint"` : '';
        let control;
        if (options) {
            control = `<select class="form-select" id="${id}"${described} ${attrs}>${options.map(([key, text]) =>
                `<option value="${escapeHTML(key)}" ${String(key) === String(value) ? 'selected' : ''}>${escapeHTML(text)}</option>`).join('')}</select>`;
        } else if (rows) {
            control = `<textarea class="form-control" id="${id}" rows="${rows}"${described} ${attrs}>${escapeHTML(value)}</textarea>`;
        } else {
            control = `<input class="form-control" id="${id}" type="${type}" value="${escapeHTML(value)}" autocomplete="off"${described} ${attrs}>`;
        }
        return `<div class="ui-field"><label class="form-label" for="${id}">${escapeHTML(label)}${mark}</label>${control}${hint
            ? `<div class="form-text" id="${id}Hint">${escapeHTML(hint)}</div>` : ''}</div>`;
    };

    window.dialogNote = (tone, icon, html) =>
        `<div class="ui-note tone-${tone}"><i class="bi ${icon}" aria-hidden="true"></i><div>${html}</div></div>`;

    window.dialogFacts = facts =>
        `<dl class="ui-facts">${facts.map(([label, value]) => `<div><dt>${escapeHTML(label)}</dt><dd>${value}</dd></div>`).join('')}</dl>`;

    window.fieldValue = (id, minimum, message) => {
        const value = (document.getElementById(id)?.value || '').trim();
        if (value.length < minimum) {
            document.getElementById(id)?.focus();
            throw new Error(message);
        }
        return value;
    };
})();
