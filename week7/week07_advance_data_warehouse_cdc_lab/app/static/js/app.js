/* Application shell: session, navigation, loan list and settings. */

        // =========================================================
        // COMMON UTILITIES
        // =========================================================

        const $ = id => document.getElementById(id);



        const money = value =>
            '$' + Number(value || 0).toLocaleString(undefined, {
                minimumFractionDigits: 2,
                maximumFractionDigits: 2
            });

        /**
         * Checks a form marked novalidate and shows messages under each field, in the
         * portal's style. Returns true when every field is valid.
         */
        function validateForm(form) {
            let first = null;
            form.querySelectorAll('input, select, textarea').forEach(field => {
                const host = field.closest('.input-group, .auth-input-wrap') || field;
                if (host.nextElementSibling?.classList.contains('field-error')) host.nextElementSibling.remove();
                field.classList.remove('is-invalid');
                field.removeAttribute('aria-invalid');
                if (field.disabled || field.checkValidity()) return;
                const label = field.dataset.label
                    || (form.querySelector(`label[for="${field.id}"]`)?.textContent || 'this field').replace('*', '').trim().toLowerCase();
                const v = field.validity;
                const message = v.valueMissing ? `Enter ${label}.`
                    : v.tooShort ? `Use at least ${field.minLength} characters.`
                    : v.rangeUnderflow ? `Enter at least ${field.min}.`
                    : v.rangeOverflow ? `Enter at most ${Number(field.max).toLocaleString()}.`
                    : v.stepMismatch ? 'Use at most two decimal places.'
                    : v.badInput ? 'Enter a number.'
                    : field.validationMessage;
                const note = document.createElement('div');
                note.className = 'field-error';
                note.id = `${field.id || field.name}-error`;
                note.innerHTML = `<i class="bi bi-exclamation-circle" aria-hidden="true"></i> ${escapeHTML(message)}`;
                host.insertAdjacentElement('afterend', note);
                field.classList.add('is-invalid');
                field.setAttribute('aria-invalid', 'true');
                field.setAttribute('aria-describedby', note.id);
                first = first || field;
            });
            if (first) first.focus();
            return !first;
        }

        // Messages disappear as soon as the field is corrected.
        document.addEventListener('input', event => {
            const field = event.target;
            if (!field.classList?.contains('is-invalid') || !field.checkValidity()) return;
            field.classList.remove('is-invalid');
            field.removeAttribute('aria-invalid');
            const host = field.closest('.input-group, .auth-input-wrap') || field;
            if (host.nextElementSibling?.classList.contains('field-error')) host.nextElementSibling.remove();
        });

        function escapeHTML(value) {
            return String(value ?? '').replace(/[&<>"']/g, char => ({
                '&': '&amp;',
                '<': '&lt;',
                '>': '&gt;',
                '"': '&quot;',
                "'": '&#39;'
            })[char]);
        }

        let accessToken = sessionStorage.getItem('loan_access_token');
        let sessionExpiryNoticeActive = false;

        class ApiRequestError extends Error {
            constructor(message, status) {
                super(message);
                this.name = 'ApiRequestError';
                this.status = status;
            }
        }

        function handleExpiredSession() {
            // A 401 from a protected endpoint means the current login is no
            // longer valid. Do not treat it as a business/API loading error.
            if (sessionExpiryNoticeActive) return;
            sessionExpiryNoticeActive = true;

            accessToken = null;
            currentUser = null;
            sessionStorage.removeItem('loan_access_token');

            const gate = $('authGate');
            const errorBox = $('authError');
            if (gate) gate.style.display = 'flex';
            if (errorBox) {
                errorBox.textContent = 'Your session has expired. Please sign in again to continue.';
            }

            // Keep the sign-in screen available even if the notification is
            // dismissed or the alert library is unavailable.
            if (window.Swal) {
                Swal.fire({
                    icon: 'info',
                    title: 'Session expired',
                    text: 'For your security, your session has ended. Please sign in again to continue.',
                    confirmButtonText: 'Continue to sign in',
                    confirmButtonColor: getComputedStyle(document.documentElement)
                        .getPropertyValue('--accent').trim() || '#4263eb',
                    allowOutsideClick: false,
                    allowEscapeKey: false,
                    heightAuto: false
                }).then(() => {
                    $('authUsername')?.focus();
                    sessionExpiryNoticeActive = false;
                });
            } else {
                sessionExpiryNoticeActive = false;
                $('authUsername')?.focus();
            }
        }

        function apiErrorMessage(data, status) {
            if (Array.isArray(data.detail)) {
                return data.detail.map(item => {
                    const field = (item.loc || []).filter(part => part !== 'body').join('.');
                    return `${field ? field.replaceAll('_', ' ') + ': ' : ''}${item.msg || 'Invalid value'}`;
                }).join('; ');
            }
            return data.detail || data.message || `Request failed (${status})`;
        }

        async function apiRequest(url, options = {}) {
            const headers = new Headers(options.headers || {});

            if (accessToken) {
                headers.set('Authorization', `Bearer ${accessToken}`);
            }

            if (options.body && !headers.has('Content-Type')) {
                headers.set('Content-Type', 'application/json');
            }

            const response = await fetch(url, { ...options, headers });
            const data = await response.json().catch(() => ({}));

            if (!response.ok) {
                const error = new ApiRequestError(
                    apiErrorMessage(data, response.status),
                    response.status
                );

                // Invalid credentials during login should remain a login-form
                // validation error, not trigger the expired-session workflow.
                if (response.status === 401 && url !== '/api/auth/login') {
                    handleExpiredSession();
                }

                throw error;
            }

            return data;
        }

        // =========================================================
        // SWEETALERT CONFIGURATION
        // =========================================================

        const Toast = Swal.mixin({
            toast: true,
            position: 'top-end',
            showConfirmButton: false,
            timer: 4200,
            timerProgressBar: true,
            showClass: { popup: 'premium-toast-show' },
            hideClass: { popup: 'premium-toast-hide' },
            customClass: {
                popup: 'premium-portal-toast',
                title: 'premium-portal-toast-title',
                icon: 'premium-portal-toast-icon',
                timerProgressBar: 'premium-portal-toast-progress'
            },
            didOpen: toast => {
                toast.addEventListener('mouseenter', Swal.stopTimer);
                toast.addEventListener('mouseleave', Swal.resumeTimer);
            }
        });

        function successAlert(title, message) {
            return Swal.fire({
                icon: 'success',
                iconHtml: `<svg class="portal-check-svg" viewBox="0 0 64 64" aria-hidden="true" focusable="false">
  <circle cx="32" cy="32" r="27" fill="none" stroke="currentColor" stroke-opacity=".18" stroke-width="3.5"/>
  <path d="M18 33.5 27.5 43 47 22.5" fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>
</svg>`,
                title,
                text: message,
                confirmButtonText: 'Continue',
                confirmButtonColor: '#2563eb',
                customClass: { popup: 'portal-action-popup', title: 'portal-action-title',
                    htmlContainer: 'portal-action-content', confirmButton: 'portal-action-confirm' },
                buttonsStyling: true,
                heightAuto: false
            });
        }

        function errorAlert(title, message) {
            return Swal.fire({
                icon: 'error',
                // Use a self-contained SVG so global SweetAlert icon pseudo-elements
                // cannot distort the error mark into the crossed/hammer-like shape.
                iconHtml: `<svg class="portal-error-svg" viewBox="0 0 64 64" aria-hidden="true" focusable="false">
                    <circle cx="32" cy="32" r="27" fill="none" stroke="currentColor" stroke-width="3.5"/>
                    <path d="M22 22 42 42M42 22 22 42" fill="none" stroke="currentColor" stroke-width="4.5" stroke-linecap="round"/>
                </svg>`,
                title,
                text: message,
                confirmButtonText: 'Close',
                confirmButtonColor: '#dc2626',
                customClass: { popup: 'portal-action-popup', title: 'portal-action-title',
                    htmlContainer: 'portal-action-content', confirmButton: 'portal-action-confirm',
                    icon: 'portal-error-icon' },
                buttonsStyling: true,
                heightAuto: false
            });
        }

        function loadingAlert(title, message) {
            Swal.fire({
                title,
                text: message,
                allowOutsideClick: false,
                allowEscapeKey: false,
                showConfirmButton: false,
                didOpen: () => Swal.showLoading()
            });
        }

        // =========================================================
        // LOAD LOAN PRODUCTS
        // =========================================================

        async function loadProducts() {
            try {
                const products = await apiRequest('/api/products');

                $('product').innerHTML = products.map(item => `
                    <option value="${escapeHTML(item.product_code)}">
                        ${escapeHTML(item.product_name)}
                        (${escapeHTML(item.annual_interest_rate)}% p.a.)
                    </option>
                `).join('');

                if (!products.length) {
                    $('product').innerHTML = '<option value="">No products available</option>';
                }
            } catch (error) {
                $('product').innerHTML = '<option value="">Unable to load products</option>';
                errorAlert('Product Loading Failed', error.message);
            }
        }

        // =========================================================
        // SUBMIT LOAN APPLICATION
        // =========================================================

        $('loanForm').addEventListener('submit', async event => {
            event.preventDefault();
            if (!validateForm(event.target)) return;

            const button = $('submitBtn');
            if (button.disabled) return;

            button.disabled = true;
            const originalText = button.innerHTML;
            button.innerHTML = '<span class="spinner-border spinner-border-sm me-2"></span>Submitting...';

            const form = event.target;
            const payload = Object.fromEntries(new FormData(form).entries());

            payload.loan_amount = Number(payload.loan_amount);
            payload.tenor_months = Number(payload.tenor_months);

            try {
                loadingAlert(
                    'Submitting Application',
                    'Saving the application...'
                );

                const result = await apiRequest('/api/loans', {
                    method: 'POST',
                    body: JSON.stringify(payload)
                });

                Swal.close();
                addPortalNotification(
                    'Loan application created',
                    `Application ${result.application_number || ''} was successfully submitted.`,
                    'success'
                );
                form.reset();
                await loadProducts();

                await Swal.fire({
                    icon: 'success',
                    iconHtml: `<svg class="portal-check-svg" viewBox="0 0 64 64" aria-hidden="true" focusable="false">
  <circle cx="32" cy="32" r="27" fill="none" stroke="currentColor" stroke-opacity=".18" stroke-width="3.5"/>
  <path d="M18 33.5 27.5 43 47 22.5" fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>
</svg>`,
                    title: 'Application submitted',
                    html: `
                        <div class="text-start p-2">
                            <div class="text-center mb-3">
                                <div class="text-success fs-1">
                                    <i class="bi bi-check-circle-fill"></i>
                                </div>
                                <div class="fw-bold text-success">
                                    Sent for credit review
                                </div>
                            </div>

                            <div class="info-panel">
                                <div class="small muted mb-1">Application Number</div>
                                <div class="fs-5 fw-bold text-primary">
                                    ${escapeHTML(result.application_number)}
                                </div>
                                <hr>
                                <div class="d-flex justify-content-between">
                                    <span class="muted">Loan ID</span>
                                    <strong>${escapeHTML(result.loan_id)}</strong>
                                </div>
                                <div class="d-flex justify-content-between mt-2">
                                    <span class="muted">Status</span>
                                    <span class="status-badge status-pending">
                                        ${escapeHTML(result.status)}
                                    </span>
                                </div>
                            </div>
                        </div>
                    `,
                    confirmButtonText: 'Done',
                    confirmButtonColor: '#2563eb',
                    width: 540,
                    padding: '28px 30px 24px',
                    heightAuto: false,
                    customClass: {
                        popup: 'portal-action-popup portal-result-popup',
                        title: 'portal-action-title',
                        htmlContainer: 'portal-action-content',
                        confirmButton: 'portal-action-confirm'
                    },
                    buttonsStyling: true
                });

            } catch (error) {
                Swal.close();
                errorAlert('Application not submitted', error.message);
            } finally {
                button.disabled = false;
                button.innerHTML = originalText;
            }
        });

        // =========================================================
        // STATUS BADGE
        // =========================================================

        function statusBadge(value) {
            const status = String(value || '');
            const classes = {
                PENDING: 'status-pending',
                APPROVED: 'status-approved',
                REJECTED: 'status-rejected',
                DISBURSED: 'status-disbursed',
                CANCELLED: 'status-cancelled'
            };

            const cssClass = classes[status] || 'status-cancelled';

            return `
                <span class="status-badge ${cssClass}">
                    <i class="bi bi-circle-fill" style="font-size:6px"></i>
                    ${escapeHTML(status.charAt(0) + status.slice(1).toLowerCase())}
                </span>
            `;
        }

        // =========================================================
        // LOAD LOAN APPLICATIONS
        // =========================================================

        let loanRequestId = 0;
        let loanSearchTimer;
        $('loanSearch').addEventListener('input', () => {
            clearTimeout(loanSearchTimer);
            loanSearchTimer = setTimeout(loadLoans, 300);
        });

        async function loadLoans() {
            const rows = $('loanRows');

            rows.innerHTML = `
                <tr>
                    <td colspan="7" class="text-center py-4">
                        <div class="spinner-border spinner-border-sm text-primary"></div>
                        <span class="muted ms-2">Loading applications...</span>
                    </td>
                </tr>
            `;

            try {
                const status = $('statusFilter').value;
                const params = new URLSearchParams();
                const search = $('loanSearch').value.trim();
                if (status) params.set('status', status);
                if (search) params.set('search', search);
                const request = ++loanRequestId;
                const loans = await apiRequest('/api/loans?' + params);
                if (request !== loanRequestId) return; // A newer search is already running.
                $('loanCount').textContent = loans.length >= 250
                    ? 'Showing the latest 250 applications. Search to narrow the list.'
                    : `${loans.length} application${loans.length === 1 ? '' : 's'}`;

                window.loanRecordCache = new Map(loans.map(loan => [Number(loan.loan_id), loan]));

                if (!loans.length) {
                    rows.innerHTML = `
                        <tr>
                            <td colspan="7" class="text-center py-5 muted">
                                <i class="bi bi-inbox fs-2 d-block mb-2"></i>
                                No loan applications found.
                            </td>
                        </tr>
                    `;
                    return;
                }

                rows.innerHTML = loans.map(loan => `
                    <tr>
                        <td data-label="Application">
                            <div><div class="fw-bold">${escapeHTML(loan.application_number)}</div>
                            ${loan.change_pending ? '<span class="badge text-bg-warning">Change awaiting approval</span>' : ''}</div>
                        </td>
                        <td data-label="Customer">
                            <div><div class="fw-semibold">${escapeHTML(loan.customer_name)}</div>
                            <div class="small muted">${escapeHTML(loan.city)}</div></div>
                        </td>
                        <td data-label="Product">${escapeHTML(loan.product_name)}</td>
                        <td data-label="Amount" class="num fw-semibold">${money(loan.loan_amount)}</td>
                        <td data-label="Status">${statusBadge(loan.loan_status)}</td>
                        <td data-label="Submitted" class="text-nowrap">${new Date(loan.created_at).toLocaleDateString([], { year: 'numeric', month: 'short', day: 'numeric' })}</td>
                        <td>
                            <div class="loan-row-actions">
                                <button type="button" class="btn btn-sm btn-outline-primary" onclick="reviewLoan(${Number(loan.loan_id)})"
                                    aria-label="Review ${escapeHTML(loan.application_number)}"><i class="bi bi-eye"></i> Review</button>
                                ${canManageLoans('edit') && loan.can_edit ? `
                                    <button type="button" class="btn btn-sm btn-outline-secondary" onclick="editLoan(${Number(loan.loan_id)})"
                                        title="Request amendment" aria-label="Request amendment of ${escapeHTML(loan.application_number)}"><i class="bi bi-pencil-square"></i></button>` : ''}
                                ${canManageLoans('delete') && loan.can_delete ? `
                                    <button type="button" class="btn btn-sm btn-outline-danger" onclick="deleteLoan(${Number(loan.loan_id)})"
                                        title="Request deletion" aria-label="Request deletion of ${escapeHTML(loan.application_number)}"><i class="bi bi-trash3"></i></button>` : ''}
                            </div>
                        </td>
                    </tr>
                `).join('');

            } catch (error) {
                // The shared API handler has already opened the sign-in gate
                // for an expired/invalid JWT. Do not show a misleading loan
                // loading error or leave the user on a broken table.
                if (error.status === 401) {
                    rows.innerHTML = `
                        <tr>
                            <td colspan="7" class="text-center text-muted py-4">
                                <i class="bi bi-shield-lock fs-4 d-block mb-2"></i>
                                Sign in again to view loan applications.
                            </td>
                        </tr>
                    `;
                    return;
                }

                rows.innerHTML = `
                    <tr>
                        <td colspan="7" class="text-center text-danger py-4">
                            ${escapeHTML(error.message)}
                        </td>
                    </tr>
                `;
                errorAlert('Unable to Load Loans', error.message);
            }
        }

        // Custom roles carry explicit permissions; built-in roles do not.
        // Keep aligned with FastAPI require_roles, which is the real boundary.
        function customRoleCan(feature, action) {
            const actions = currentUser?.permissions?.[feature];
            return Array.isArray(actions) && actions.includes(action);
        }

        function canManageLoans(action) {
            return ['SUPERADMIN', 'ADMIN', 'LOAN_OFFICER'].includes(
                String(currentUser?.role || '').toUpperCase()
            ) || customRoleCan('loans', action);
        }

        // =========================================================
        // RUN INCREMENTAL ETL
        // =========================================================

        async function runEtl() {
            const button = $('etlBtn');
            button.disabled = true;

            const originalText = button.innerHTML;
            button.innerHTML = `
                <span class="spinner-border spinner-border-sm me-2"></span>
                Processing...
            `;

            try {
                loadingAlert(
                    'Refreshing Portfolio Data',
                    'This usually takes a few seconds.'
                );

                const result = await apiRequest('/api/etl/run', {
                    method: 'POST'
                });

                Swal.close();

                await Swal.fire({
                    icon: 'success',
                    iconHtml: `<svg class="portal-check-svg" viewBox="0 0 64 64" aria-hidden="true" focusable="false">
  <circle cx="32" cy="32" r="27" fill="none" stroke="currentColor" stroke-opacity=".18" stroke-width="3.5"/>
  <path d="M18 33.5 27.5 43 47 22.5" fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>
</svg>`,
                    title: 'Portfolio data refreshed',
                    html: `
                        <p class="mb-3">
                            Analytics now include the latest applications.
                        </p>
                        <div class="etl-output-wrap">
                            <div class="small fw-bold mb-2">Run details</div>
                            <pre class="etl-output" id="etlOutput"></pre>
                        </div>
                    `,
                    width: 760,
                    padding: '28px 30px 24px',
                    heightAuto: false,
                    confirmButtonText: 'View Dashboard',
                    confirmButtonColor: '#2563eb',
                    customClass: {
                        popup: 'portal-action-popup portal-etl-popup',
                        title: 'portal-action-title',
                        htmlContainer: 'portal-action-content',
                        confirmButton: 'portal-action-confirm'
                    },
                    buttonsStyling: true,
                    didOpen: () => {
                        $('etlOutput').textContent = result.output || result.message;
                    }
                });

                await loadAnalytics();

            } catch (error) {
                Swal.close();
                errorAlert('Data Refresh Failed', error.message);
            } finally {
                button.disabled = false;
                button.innerHTML = originalText;
            }
        }

        // =========================================================
        // COLLAPSIBLE DESKTOP SIDEBAR
        // =========================================================

        function applySidebarState(collapsed) {
            document.body.classList.toggle('sidebar-collapsed', collapsed);
            // Icons alone need a tooltip.
            document.querySelectorAll('.side-nav > .nav-link, .sidebar-tool-button').forEach(item => {
                item.title = collapsed ? item.textContent.trim() : '';
            });
            const button = $('desktopSidebarToggle');
            if (button) {
                button.setAttribute('aria-label', collapsed ? 'Expand sidebar' : 'Collapse sidebar');
                button.title = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
                const icon = button.querySelector('i');
                if (icon) {
                    icon.className = collapsed
                        ? 'bi bi-layout-sidebar'
                        : 'bi bi-layout-sidebar-inset';
                }
            }
        }

        function toggleSidebar() {
            const collapsed = !document.body.classList.contains('sidebar-collapsed');
            localStorage.setItem('loan_app_sidebar_collapsed', String(collapsed));
            applySidebarState(collapsed);
        }

        applySidebarState(localStorage.getItem('loan_app_sidebar_collapsed') === 'true');

        // =========================================================
        // DYNAMIC WORKSPACE HEADER
        // =========================================================

        const workspaceViews = {
            apply: {
                nav: 'New Application',
                eyebrow: 'Loan operations',
                title: 'New Loan Application',
                description: 'Create and submit a new customer loan application.'
            },
            manage: {
                nav: 'Manage Loans',
                eyebrow: 'Loan operations',
                title: 'Manage Loan Applications',
                description: 'Review, decide and disburse loan applications.'
            },
            analytics: {
                nav: 'Portfolio Analytics',
                eyebrow: 'Business intelligence',
                title: 'Portfolio Analytics',
                description: 'Track volumes, decisions and requested amounts across the portfolio.'
            },
            cdc: {
                nav: 'CDC Control Room',
                eyebrow: 'Data operations',
                title: 'CDC Control Room',
                description: 'Follow database changes from PostgreSQL to the warehouse.'
            },
            admin: {
                nav: 'Administration',
                eyebrow: 'Platform administration',
                title: 'Administration',
                description: 'Manage users, approve changes and review activity.'
            }
        };

        function updateWorkspace(tabId, { remember = true } = {}) {
            const view = workspaceViews[tabId];
            if (!view) return;

            $('workspaceCrumb').textContent = view.nav;
            $('workspaceEyebrow').textContent = view.eyebrow;
            $('workspaceTitle').textContent = view.title;
            $('workspaceDescription').textContent = view.description;

            document.querySelectorAll('.side-nav .nav-link').forEach(link => {
                const active = link.getAttribute('data-bs-target') === `#${tabId}`;
                link.classList.toggle('active', active);
                link.setAttribute('aria-selected', String(active));
            });

            // Remember the active workspace so a browser refresh returns to this page.
            if (!remember) return;
            try {
                sessionStorage.setItem('loan_active_workspace', tabId);
            } catch (_) {}
        }

        function restoreWorkspaceTab() {
            const savedTab = sessionStorage.getItem('loan_active_workspace');
            const allowedTabs = ['apply', 'manage', 'analytics', 'cdc', 'admin'];
            if (!allowedTabs.includes(savedTab)) return;

            const tabLink = document.querySelector(`.side-nav .nav-link[data-bs-target="#${savedTab}"]`);
            if (!tabLink || tabLink.style.display === 'none' || tabLink.offsetParent === null) return;

            if (window.bootstrap?.Tab) {
                bootstrap.Tab.getOrCreateInstance(tabLink).show();
            } else {
                tabLink.click();
            }
            updateWorkspace(savedTab);
        }

        // Tabs load on click; a tab opened from code needs its data loaded too.
        function loadActiveWorkspace() {
            const target = document.querySelector('.side-nav .nav-link.active')?.getAttribute('data-bs-target');
            if (target === '#manage') return loadLoans();
            if (target === '#analytics') return loadAnalytics();
            if (target === '#cdc') return loadCdc();
            if (target === '#admin') return loadAdminConsole();
        }

        document.addEventListener('DOMContentLoaded', () => {
            document.querySelectorAll('.side-nav [data-bs-toggle="pill"]').forEach(link => {
                link.addEventListener('shown.bs.tab', event => {
                    const target = event.target.getAttribute('data-bs-target');
                    if (target) updateWorkspace(target.slice(1));
                });
            });

            const initiallyActive = document.querySelector('.side-nav .nav-link.active');
            const initialTarget = initiallyActive?.getAttribute('data-bs-target') || '#apply';
            // Do not overwrite the saved workspace before it is restored.
            updateWorkspace(initialTarget.slice(1), { remember: false });
        });

        // =========================================================
        // ADMIN CONSOLE
        // =========================================================

        let currentUser = null;
        const ROLE_LABELS = { SUPERADMIN: 'Superadmin', ADMIN: 'Administrator', LOAN_OFFICER: 'Loan Officer', CREDIT_MANAGER: 'Credit Manager',
            LOAN_OPERATIONS: 'Loan Operations', ANALYST: 'Analyst', DEMO: 'Demo User' };

        function applyIdentity(user) {
            currentUser = user;

            const username = String(user.username || 'User');
            const initials = username
                .split(/[._-]+|\s+/)
                .filter(Boolean)
                .slice(0, 2)
                .map(part => part.charAt(0).toUpperCase())
                .join('') || 'U';
            const role = ROLE_LABELS[user.role] || String(user.role || 'User').replaceAll('_', ' ').toLowerCase().replace(/^./, c => c.toUpperCase());

            $('profileInitials').textContent = initials;
            $('profileCardInitials').textContent = initials;
            $('profileCardUsername').textContent = username;
            $('profileCardRole').textContent = role;
            $('profileCardUsernameDetail').textContent = username;

            // Role-driven navigation: never show a page or action the role cannot use.
            const roleCode = String(user.role || '').toUpperCase();
            const roleAccess = {
                SUPERADMIN: { apply:true, manage:true, analytics:true, admin:true, users:true, createUser:true, roles:true, roleBuilder:true, audit:true, approvals:true, etl:true },
                ADMIN:      { apply:true, manage:true, analytics:true, admin:true, users:true, createUser:true, roles:true, roleBuilder:false, audit:true, approvals:true, etl:true },
                LOAN_OFFICER:{ apply:true, manage:true, analytics:false, admin:false, users:false, createUser:false, roles:false, roleBuilder:false, audit:false, approvals:false, etl:false },
                ANALYST:    { apply:false, manage:true, analytics:true, admin:false, users:false, createUser:false, roles:false, roleBuilder:false, audit:false, approvals:false, etl:false },
                DEMO:       { apply:true, manage:true, analytics:false, admin:false, users:false, createUser:false, roles:false, roleBuilder:false, audit:false, approvals:false, etl:false }
            };
            const access = roleAccess[roleCode] || {
                apply: customRoleCan('loans', 'create'),
                manage: customRoleCan('loans', 'view'),
                analytics: customRoleCan('analytics', 'view')
            };
            const setVisible = (element, visible) => { if (element) { element.hidden = !visible; element.style.display = visible ? '' : 'none'; } };
            const navApply = document.querySelector('.side-nav [data-bs-target="#apply"]');
            const navManage = document.querySelector('.side-nav [data-bs-target="#manage"]');
            const navAnalytics = document.querySelector('.side-nav [data-bs-target="#analytics"]');
            setVisible(navApply, !!access.apply);
            setVisible(navManage, !!access.manage);
            setVisible(navAnalytics, !!access.analytics);
            const canCdc = ['SUPERADMIN', 'ADMIN', 'DEMO'].includes(roleCode);
            setVisible($('cdcNav'), canCdc);
            setVisible($('adminNav'), !!access.admin);
            setVisible($('sidebarSettingsBtn'), true); // personal preferences remain available to all roles
            setVisible($('etlBtn'), !!access.etl);
            // If a restored/default tab is not authorized, move to the first allowed workspace.
            const activeTarget = document.querySelector('.side-nav .nav-link.active')?.getAttribute('data-bs-target');
            if (activeTarget === '#apply' && !access.apply || activeTarget === '#manage' && !access.manage || activeTarget === '#analytics' && !access.analytics || activeTarget === '#cdc' && !canCdc || activeTarget === '#admin' && !access.admin) {
                const fallback = access.apply ? navApply : access.manage ? navManage : access.analytics ? navAnalytics : null;
                if (fallback) bootstrap.Tab.getOrCreateInstance(fallback).show();
            }
            // A role without any workspace must not see the default tab's content.
            const hasWorkspace = access.apply || access.manage || access.analytics || access.admin;
            document.querySelectorAll('.tab-pane').forEach(pane => {
                if (['apply', 'manage', 'analytics', 'cdc', 'admin'].includes(pane.id)) {
                    pane.classList.toggle('d-none', !hasWorkspace);
                }
            });
            renderNotificationCount();
        }

        // =========================================================
        // LIGHT / DARK THEME
        // =========================================================

        function applyTheme(theme) {
            const selectedTheme = theme === 'dark' ? 'dark' : 'light';
            document.documentElement.setAttribute('data-theme', selectedTheme);

            const icon = $('themeToggleIcon');
            const label = $('themeToggleLabel');
            const button = $('themeToggle');

            if (icon) {
                icon.className = selectedTheme === 'dark'
                    ? 'bi bi-sun'
                    : 'bi bi-moon-stars';
            }

            if (label) {
                label.textContent = selectedTheme === 'dark'
                    ? 'Light mode'
                    : 'Dark mode';
            }

            if (button) {
                button.setAttribute(
                    'aria-label',
                    selectedTheme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'
                );
                button.title = selectedTheme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode';
            }
        }

        async function openPortalSettings() {
            const currentTheme = document.documentElement.getAttribute('data-theme') || 'light';
            const savedAccent = localStorage.getItem('loan_app_accent') || 'blue';
            const accent = getComputedStyle(document.documentElement)
                .getPropertyValue('--accent').trim() || '#4263eb';
            const colors = [
                { value: 'blue', name: 'Blue', hex: '#4263eb' },
                { value: 'emerald', name: 'Emerald', hex: '#10a879' },
                { value: 'violet', name: 'Violet', hex: '#8052df' },
                { value: 'teal', name: 'Teal', hex: '#0d9ca6' },
                { value: 'rose', name: 'Rose', hex: '#e05279' },
                { value: 'amber', name: 'Amber', hex: '#d99520' }
            ];
            const result = await Swal.fire({
                title: '',
                html: `
                    <section class="settings-panel">
                        <header class="settings-hero">
                            <div class="settings-hero-icon"><i class="bi bi-sliders2"></i></div>
                            <div>
                                <div class="settings-heading">Settings</div>
                                <div class="settings-intro">Personalize the look and feel of your Digital Loan Portal.</div>
                            </div>
                        </header>
                        <div class="settings-content">
                            <section class="settings-section">
                                <div class="settings-section-head">
                                    <span class="settings-section-title">Appearance</span>
                                    <span class="settings-section-note">Choose your workspace theme</span>
                                </div>
                                <div class="settings-theme-grid">
                                    <label class="settings-theme-option ${currentTheme === 'light' ? 'selected' : ''}" id="settingsThemeLight">
                                        <input type="radio" name="portalThemeChoice" value="light" ${currentTheme === 'light' ? 'checked' : ''} hidden>
                                        <div class="settings-theme-preview">
                                            <div class="settings-preview-rail"></div>
                                            <div class="settings-preview-main"><div class="settings-preview-bar"></div><div class="settings-preview-card"></div></div>
                                        </div>
                                        <div class="settings-theme-label-row">
                                            <div><div class="settings-theme-name">Light mode</div><div class="settings-theme-desc">Bright and clear</div></div>
                                            <span class="settings-selected-check"><i class="bi bi-check"></i></span>
                                        </div>
                                    </label>
                                    <label class="settings-theme-option ${currentTheme === 'dark' ? 'selected' : ''}" id="settingsThemeDark">
                                        <input type="radio" name="portalThemeChoice" value="dark" ${currentTheme === 'dark' ? 'checked' : ''} hidden>
                                        <div class="settings-theme-preview dark">
                                            <div class="settings-preview-rail"></div>
                                            <div class="settings-preview-main"><div class="settings-preview-bar"></div><div class="settings-preview-card"></div></div>
                                        </div>
                                        <div class="settings-theme-label-row">
                                            <div><div class="settings-theme-name">Dark mode</div><div class="settings-theme-desc">Easy on the eyes</div></div>
                                            <span class="settings-selected-check"><i class="bi bi-check"></i></span>
                                        </div>
                                    </label>
                                </div>
                            </section>
                            <section class="settings-section">
                                <div class="settings-section-head">
                                    <span class="settings-section-title">Accent color</span>
                                    <span class="settings-section-note">Personalize highlights and buttons</span>
                                </div>
                                <div class="settings-color-grid">
                                    ${colors.map(color => `
                                        <button type="button" class="settings-color-option ${savedAccent === color.value ? 'selected' : ''}" data-settings-accent="${color.value}" aria-pressed="${savedAccent === color.value}">
                                            <span class="settings-color-dot" style="background:${color.hex}"></span>
                                            <span class="settings-color-name">${color.name}</span>
                                        </button>
                                    `).join('')}
                                </div>
                            </section>
                            <div class="settings-footnote">
                                <i class="bi bi-shield-check"></i>
                                <span>Your preferences are saved in this browser and applied when you return to the portal.</span>
                            </div>
                        </div>
                    </section>`,
                confirmButtonText: '<i class="bi bi-check2 me-1"></i> Save preferences',
                confirmButtonColor: accent,
                showCancelButton: true,
                cancelButtonText: 'Cancel',
                width: 650,
                padding: 0,
                heightAuto: false,
                customClass: { popup: 'settings-swal-popup' },
                didOpen: () => {
                    const themeOptions = document.querySelectorAll('input[name="portalThemeChoice"]');
                    themeOptions.forEach(input => {
                        input.addEventListener('change', () => {
                            document.querySelectorAll('.settings-theme-option').forEach(card => card.classList.remove('selected'));
                            input.closest('.settings-theme-option')?.classList.add('selected');
                        });
                    });
                    document.querySelectorAll('[data-settings-accent]').forEach(button => {
                        button.addEventListener('click', () => {
                            document.querySelectorAll('[data-settings-accent]').forEach(option => {
                                const selected = option === button;
                                option.classList.toggle('selected', selected);
                                option.setAttribute('aria-pressed', String(selected));
                            });
                        });
                    });
                },
                preConfirm: () => ({
                    theme: document.querySelector('input[name="portalThemeChoice"]:checked')?.value || 'light',
                    accent: document.querySelector('[data-settings-accent].selected')?.dataset.settingsAccent || 'blue'
                })
            });

            if (!result.isConfirmed || !result.value) return;
            localStorage.setItem('loan_app_theme', result.value.theme);
            applyTheme(result.value.theme);
            if (typeof setAccentColor === 'function') {
                setAccentColor(result.value.accent);
            }
            Toast.fire({ icon: 'success', title: 'Preferences saved' });
        }

        // Apply the saved preference on every page load.
        applyTheme(localStorage.getItem('loan_app_theme') || 'light');

        // =========================================================
        // USER-PERSONALIZED ACCENT COLOR
        // =========================================================
        const allowedAccentColors = ['blue', 'emerald', 'violet', 'teal', 'rose', 'amber'];

        function applyAccentColor(color) {
            const selected = allowedAccentColors.includes(color) ? color : 'blue';
            document.documentElement.setAttribute('data-accent', selected);

            document.querySelectorAll('[data-accent-choice]').forEach(button => {
                button.setAttribute('aria-pressed', String(button.dataset.accentChoice === selected));
            });

            const dot = $('accentCurrentDot');
            if (dot) dot.style.background = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim();
        }

        function setAccentColor(color) {
            if (!allowedAccentColors.includes(color)) return;
            localStorage.setItem('loan_app_accent', color);
            applyAccentColor(color);
            closeAccentMenu();
        }

        function closeAccentMenu() {
            const menu = $('accentMenu');
            const trigger = $('accentTrigger');
            if (menu) menu.hidden = true;
            if (trigger) trigger.setAttribute('aria-expanded', 'false');
        }

        document.addEventListener('click', event => {
            const picker = $('accentPicker');
            if (picker && !picker.contains(event.target)) closeAccentMenu();
        });

        document.addEventListener('keydown', event => {
            if (event.key === 'Escape') closeAccentMenu();
        });

        // Restore the user's preferred accent on page load.
        applyAccentColor(localStorage.getItem('loan_app_accent') || 'blue');

        function toggleProfileCard() {
            const card = $('profileCard');
            const trigger = $('profileTrigger');
            const willOpen = card.hidden;

            card.hidden = !willOpen;
            trigger.setAttribute('aria-expanded', String(willOpen));
        }

        document.addEventListener('click', event => {
            const card = $('profileCard');
            const trigger = $('profileTrigger');

            if (card && !card.hidden &&
                !card.contains(event.target) &&
                !trigger.contains(event.target)) {
                card.hidden = true;
                trigger.setAttribute('aria-expanded', 'false');
            }
        });

        document.addEventListener('keydown', event => {
            if (event.key === 'Escape' && $('profileCard') && !$('profileCard').hidden) {
                $('profileCard').hidden = true;
                $('profileTrigger').setAttribute('aria-expanded', 'false');
                $('profileTrigger').focus();
            }
        });

        // =========================================================
        // SIGN OUT
        // =========================================================

        async function signOut() {
            try {
                if (accessToken) {
                    await apiRequest('/api/auth/logout', { method: 'POST' });
                }
            } catch (_) {
                // Clear the local session even if the server-side logout request fails.
            }

            accessToken = null;
            currentUser = null;
            sessionStorage.removeItem('loan_access_token');
            sessionStorage.removeItem('loan_active_workspace');

            sessionStorage.setItem('loan_signout_message', 'You have signed out.');
            window.location.reload();
        }

        // =========================================================
        // INITIALIZE APPLICATION
        // =========================================================

        document.addEventListener('DOMContentLoaded', async () => {
            const resetToken = new URLSearchParams(window.location.search).get('reset_token');
            if (resetToken) {
                history.replaceState({}, document.title, window.location.pathname);
                await openPasswordReset(resetToken);
            }
            const gate = $('authGate');
            const form = $('authForm');
            const errorBox = $('authError');

            // Bind Forgot Password immediately, before any asynchronous session restoration.
            // This keeps the control responsive even if /api/auth/me or workspace loading is slow.
            const forgotPasswordLink = $('forgotPasswordLink');
            if (forgotPasswordLink) {
                forgotPasswordLink.addEventListener('click', async event => {
                    event.preventDefault();
                    event.stopPropagation();
                    try {
                        let username = '';
                        if (window.Swal && typeof window.Swal.fire === 'function') {
                            const promptResult = await window.Swal.fire({
                                title: 'Reset your password',
                                text: 'Enter your username. If the account is active and has a registered email address, we will send a secure reset link.',
                                input: 'text', inputLabel: 'Username', inputPlaceholder: 'Enter your username',
                                inputAttributes: { autocomplete: 'username', maxlength: 80, autocapitalize: 'off' },
                                showCancelButton: true, confirmButtonText: 'Send reset link',
                                confirmButtonColor: '#4263eb'
                            });
                            if (!promptResult.isConfirmed) return;
                            username = String(promptResult.value || '').trim();
                        } else {
                            username = String(window.prompt('Enter your username to request a password reset:') || '').trim();
                            if (!username) return;
                        }
                        if (!username) {
                            if (window.Swal) await window.Swal.fire('Username required', 'Enter your username and try again.', 'warning');
                            else window.alert('Enter your username and try again.');
                            return;
                        }
                        const response = await apiRequest('/api/auth/password-reset/request', {
                            method: 'POST', headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ username })
                        });
                        const message = response?.message || 'If the account is active and has a registered email address, reset instructions will be sent.';
                        if (window.Swal) await window.Swal.fire('Check your email', message, 'info');
                        else window.alert(message);
                    } catch (error) {
                        console.error('Forgot password request failed:', error);
                        const message = error?.message || 'Unable to request password reset. Please try again.';
                        if (window.Swal) await window.Swal.fire('Password reset unavailable', message, 'error');
                        else window.alert(message);
                    }
                });
            }

            async function finishAuthenticatedSession(user, { showWelcome = false } = {}) {
                const requiredFirstLoginPasswordChange = Boolean(user?.must_change_password);
                applyIdentity(user);
                gate.style.display = 'none';

                // Do not call protected workspace APIs until the mandatory
                // first-login password change has completed successfully.
                if (requiredFirstLoginPasswordChange) {
                    await requirePasswordChange(user);
                    user = { ...user, must_change_password: false };
                    applyIdentity(user);
                }

                const canApply = ['SUPERADMIN', 'ADMIN', 'LOAN_OFFICER', 'DEMO'].includes(
                    String(user?.role || '').toUpperCase()) || customRoleCan('loans', 'create');
                if (canApply) await loadProducts();
                restoreWorkspaceTab();
                loadActiveWorkspace();
                startActivityAlerts();

                // The password-change confirmation already acknowledges first login.
                // Avoid stacking a second large welcome dialog immediately afterward.
                if (showWelcome && !requiredFirstLoginPasswordChange) {
                    const last = user?.last_login_at ? new Date(user.last_login_at).toLocaleString() : null;
                    Toast.fire({
                        icon: 'success',
                        title: `Welcome, ${escapeHTML(user?.username || '')}`,
                        text: last ? `Last sign-in: ${last}` : 'This is your first sign-in.'
                    });
                }
            }

            async function validateSession() {
                if (!accessToken) return false;
                try {
                    const user = await apiRequest('/api/auth/me');
                    return user;
                } catch (_) {
                    accessToken = null;
                    currentUser = null;
                    sessionStorage.removeItem('loan_access_token');
                    return false;
                }
            }

            const restoredUser = await validateSession();
            document.body.classList.remove('auth-pending');
            $('appLoading').style.display = 'none';

            if (restoredUser) {
                try {
                    await finishAuthenticatedSession(restoredUser);
                } catch (error) {
                    console.error('Session restoration failed:', error);
                    if (error.status === 401) {
                        accessToken = null;
                        currentUser = null;
                        sessionStorage.removeItem('loan_access_token');
                        gate.style.display = 'flex';
                    } else {
                        errorAlert('Unable to restore session', error.message || 'Please refresh and sign in again.');
                    }
                }
            } else {
                gate.style.display = 'flex';
                errorBox.textContent = sessionStorage.getItem('loan_signout_message') || '';
                sessionStorage.removeItem('loan_signout_message');
            }


            form.addEventListener('submit', async event => {
                event.preventDefault();
                errorBox.textContent = '';
                if (!validateForm(form)) return;
                const button = form.querySelector('button[type="submit"]');
                button.disabled = true;

                try {
                    const result = await apiRequest('/api/auth/login', {
                        method: 'POST',
                        body: JSON.stringify({
                            username: $('authUsername').value,
                            password: $('authPassword').value
                        })
                    });

                    accessToken = result.access_token;
                    sessionStorage.setItem('loan_access_token', accessToken);
                    await finishAuthenticatedSession(result.user, { showWelcome: true });
                } catch (error) {
                    document.body.classList.remove('signin-welcome-active');
                    errorBox.textContent = error.message || 'Sign-in failed';
                } finally {
                    button.disabled = false;
                }
            });
        });

        // =========================================================
        // MOBILE NAVIGATION
        // =========================================================

        function setMobileMenu(open) {
            $('sidebar').classList.toggle('open', open);
            $('sidebarBackdrop').hidden = !open;
            $('mobileToggle')?.setAttribute('aria-expanded', String(open));
        }
        $('mobileToggle')?.addEventListener('click', () => setMobileMenu(!$('sidebar').classList.contains('open')));
        $('sidebarBackdrop').addEventListener('click', () => setMobileMenu(false));
        document.addEventListener('keydown', event => {
            if (event.key === 'Escape' && $('sidebar').classList.contains('open')) setMobileMenu(false);
        });

        document.querySelectorAll('.side-nav .nav-link').forEach(link => {
            link.addEventListener('click', () => {
                document.querySelectorAll('.side-nav .nav-link').forEach(item => {
                    item.classList.remove('active');
                });

                link.classList.add('active');
                setMobileMenu(false);
            });
        });

