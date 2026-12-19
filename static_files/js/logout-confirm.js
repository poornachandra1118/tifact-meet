// Global Logout Confirmation Dialog (SweetAlert2 with zero-dependency offline fallback)
// Intercepts logout links across Admin, Super Admin, Branch, Trainer, and Student panels.
(function () {
    'use strict';

    if (window.__LMS_LOGOUT_CONFIRM_BOUND__) return;
    window.__LMS_LOGOUT_CONFIRM_BOUND__ = true;

    function isLightPanel() {
        return !!(document.body && document.body.classList.contains('sp-body'));
    }

    function showFallbackConfirm(logoutUrl, panelLabel, isLight) {
        var existing = document.getElementById('lms-logout-swal-overlay');
        if (existing) existing.remove();

        var overlay = document.createElement('div');
        overlay.id = 'lms-logout-swal-overlay';
        overlay.setAttribute('role', 'dialog');
        overlay.setAttribute('aria-modal', 'true');
        overlay.setAttribute('aria-labelledby', 'lms-logout-swal-title');
        overlay.style.cssText =
            'position:fixed;inset:0;z-index:2100;display:flex;align-items:center;justify-content:center;' +
            'padding:1rem;background:rgba(2,6,23,0.68);backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px);';

        var cardBg = isLight ? '#ffffff' : '#0f172a';
        var cardColor = isLight ? '#0f172a' : '#f8fafc';
        var subColor = isLight ? '#475569' : '#94a3b8';
        var borderCol = isLight ? 'rgba(15,23,42,0.12)' : 'rgba(255,255,255,0.14)';
        var cancelBg = isLight ? '#e2e8f0' : '#1e293b';
        var cancelColor = isLight ? '#1e293b' : '#e2e8f0';

        overlay.innerHTML =
            '<div style="width:100%;max-width:420px;background:' + cardBg + ';color:' + cardColor + ';' +
            'border:1px solid ' + borderCol + ';border-radius:20px;padding:1.75rem 1.5rem;text-align:center;' +
            'box-shadow:0 24px 60px rgba(0,0,0,0.45);">' +
                '<div style="width:68px;height:68px;border-radius:50%;margin:0 auto 1rem;' +
                'border:4px solid #f59e0b;color:#f59e0b;display:flex;align-items:center;justify-content:center;' +
                'font-size:2rem;font-weight:700;background:rgba(245,158,11,0.12);">!</div>' +
                '<h4 id="lms-logout-swal-title" style="margin:0 0 0.5rem;font-weight:700;font-size:1.25rem;">' +
                    'Are you sure you want to logout?' +
                '</h4>' +
                '<p style="margin:0 0 1.4rem;font-size:0.9rem;color:' + subColor + ';">' +
                    'You will be signed out of the ' + panelLabel + '.' +
                '</p>' +
                '<div style="display:flex;gap:0.75rem;justify-content:center;flex-wrap:wrap;">' +
                    '<button type="button" id="lms-logout-cancel-btn" style="padding:0.55rem 1.35rem;border-radius:10px;' +
                    'border:1px solid ' + borderCol + ';background:' + cancelBg + ';color:' + cancelColor + ';' +
                    'font-weight:600;font-size:0.9rem;cursor:pointer;">Cancel</button>' +
                    '<button type="button" id="lms-logout-ok-btn" style="padding:0.55rem 1.45rem;border-radius:10px;' +
                    'border:none;background:linear-gradient(135deg,#ef4444,#dc2626);color:#ffffff;' +
                    'font-weight:600;font-size:0.9rem;cursor:pointer;box-shadow:0 6px 18px rgba(239,68,68,0.35);">' +
                    'OK, Logout</button>' +
                '</div>' +
            '</div>';

        function closeDialog() {
            document.removeEventListener('keydown', onKeyDown);
            overlay.remove();
        }
        function onKeyDown(evt) {
            if (evt.key === 'Escape') closeDialog();
        }

        overlay.addEventListener('click', function (evt) {
            if (evt.target === overlay) closeDialog();
        });
        document.addEventListener('keydown', onKeyDown);
        document.body.appendChild(overlay);

        var cancelBtn = document.getElementById('lms-logout-cancel-btn');
        var okBtn = document.getElementById('lms-logout-ok-btn');
        if (cancelBtn) {
            cancelBtn.addEventListener('click', closeDialog);
            cancelBtn.focus();
        }
        if (okBtn) {
            okBtn.addEventListener('click', function () {
                closeDialog();
                window.location.href = logoutUrl;
            });
        }
    }

    function confirmLogout(logoutUrl, panelLabel) {
        var label = panelLabel || 'current panel';
        var light = isLightPanel();

        if (window.Swal && typeof window.Swal.fire === 'function') {
            window.Swal.fire({
                title: 'Are you sure you want to logout?',
                text: 'You will be signed out of the ' + label + '.',
                icon: 'warning',
                showCancelButton: true,
                confirmButtonText: 'OK, Logout',
                cancelButtonText: 'Cancel',
                confirmButtonColor: '#ef4444',
                cancelButtonColor: light ? '#64748b' : '#334155',
                reverseButtons: true,
                focusCancel: true,
                background: light ? '#ffffff' : '#0f172a',
                color: light ? '#0f172a' : '#f8fafc',
                customClass: {
                    popup: 'rounded-4 shadow-lg'
                }
            }).then(function (result) {
                if (result && result.isConfirmed) {
                    window.location.href = logoutUrl;
                }
            });
            return;
        }

        showFallbackConfirm(logoutUrl, label, light);
    }

    document.addEventListener('click', function (e) {
        if (!e.target || !e.target.closest) return;
        var link = e.target.closest('a[data-confirm-logout], a[href$="/logout/"], a[href*="/logout?"]');
        if (!link) return;
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;

        var href = link.getAttribute('href');
        if (!href || href === '#') return;

        e.preventDefault();
        e.stopPropagation();
        var panelLabel = link.getAttribute('data-logout-panel') || 'panel';
        confirmLogout(href, panelLabel);
    });
})();
