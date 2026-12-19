// Academy LMS - Core Application JS (Session-based UI helpers, Status Filter Tabs, Combinational Search & Enhanced Dark Searchable Dropdowns)
(function () {
    'use strict';

    var LMS = window.LMS = window.LMS || {};

    /* ── Toast notification ────────────────── */
    LMS.toast = function (message, type) {
        type = type || 'info';
        var container = document.getElementById('toast-container');
        if (!container) {
            container = document.createElement('div');
            container.id = 'toast-container';
            container.className = 'position-fixed top-0 end-0 p-3';
            container.style.zIndex = '1090';
            document.body.appendChild(container);
        }
        var colors = { info: 'primary', success: 'success', error: 'danger', warning: 'warning' };
        var html = '<div class="toast align-items-center text-bg-' + (colors[type] || 'primary') +
            ' border-0 show mb-2" role="alert"><div class="d-flex"><div class="toast-body">' +
            message + '</div><button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button></div></div>';
        container.insertAdjacentHTML('beforeend', html);
        var t = container.lastElementChild;
        setTimeout(function () { if (t) t.remove(); }, 4500);
    };

    /* ── Date formatting ──────────────────── */
    LMS.formatDate = function (d) {
        if (!(d instanceof Date)) d = new Date(d);
        var months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
        return months[d.getMonth()] + ' ' + d.getDate() + ', ' + d.getFullYear();
    };

    LMS.formatTime = function (d) {
        if (!(d instanceof Date)) d = new Date(d);
        return d.getHours().toString().padStart(2, '0') + ':' + d.getMinutes().toString().padStart(2, '0');
    };

    function escapeHtml(str) {
        return String(str || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    function highlightMatches(label, query) {
        var safeLabel = escapeHtml(label);
        var q = (query || '').trim();
        if (!q) return safeLabel;
        var terms = q.split(/\s+/).filter(Boolean).map(function (t) {
            return t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        });
        if (!terms.length) return safeLabel;
        var re = new RegExp('(' + terms.join('|') + ')', 'gi');
        return safeLabel.replace(re, '<mark class="lms-opt-mark">$1</mark>');
    }

    /* ── Unified Status Filter Tabs + Combinational Search Engine ── */
    function getItemStatuses(el) {
        var raw = (el.getAttribute('data-filter-status') || '').trim().toLowerCase();
        return raw ? raw.split(/\s+/) : [];
    }

    function itemMatchesSearchBar(el, searchBar) {
        if (!searchBar) return true;
        var controls = Array.prototype.slice.call(searchBar.querySelectorAll('[data-search-field]'));
        for (var i = 0; i < controls.length; i++) {
            var ctrl = controls[i];
            var val = (ctrl.value || '').trim().toLowerCase();
            if (!val) continue;

            var field = (ctrl.getAttribute('data-search-field') || 'text').trim().toLowerCase();
            var mode = (ctrl.getAttribute('data-search-match') || 'contains').trim().toLowerCase();
            var attrVal = el.getAttribute('data-search-' + field);
            if (attrVal === null && field === 'text') {
                attrVal = el.textContent || '';
            }
            var haystack = (attrVal || '').trim().toLowerCase();

            if (mode === 'exact') {
                if (haystack !== val) return false;
            } else if (mode === 'token') {
                if (val === '__none__') {
                    if (haystack.replace(/\|/g, '').trim() !== '') return false;
                } else {
                    if (haystack.indexOf('|' + val + '|') === -1) return false;
                }
            } else if (mode === 'min') {
                var numItem = parseFloat(haystack || '0');
                var numMin = parseFloat(val || '0');
                if (isNaN(numItem) || numItem < numMin) return false;
            } else {
                var terms = val.split(/\s+/).filter(Boolean);
                for (var t = 0; t < terms.length; t++) {
                    if (haystack.indexOf(terms[t]) === -1) return false;
                }
            }
        }
        return true;
    }

    function hasActiveSearch(searchBar) {
        if (!searchBar) return false;
        var controls = Array.prototype.slice.call(searchBar.querySelectorAll('[data-search-field]'));
        return controls.some(function (ctrl) { return (ctrl.value || '').trim() !== ''; });
    }

    function applyCombinedFilter(targetId, forcedStatus) {
        if (!targetId) return;
        var statusBar = document.querySelector('.status-filter-bar[data-filter-target="' + targetId + '"]');
        var searchBar = document.querySelector('.table-search-bar[data-filter-target="' + targetId + '"]');
        var container = document.getElementById(targetId);

        var selectedStatus = 'all';
        if (statusBar) {
            if (typeof forcedStatus === 'string') {
                selectedStatus = forcedStatus.trim().toLowerCase();
            } else {
                var activeBtn = statusBar.querySelector('.filter-pill.active[data-filter-value]');
                selectedStatus = activeBtn ? (activeBtn.getAttribute('data-filter-value') || 'all').trim().toLowerCase() : 'all';
            }
            var buttons = Array.prototype.slice.call(statusBar.querySelectorAll('.filter-pill[data-filter-value]'));
            buttons.forEach(function (b) {
                var v = (b.getAttribute('data-filter-value') || '').trim().toLowerCase();
                b.classList.toggle('active', v === selectedStatus);
            });
        }

        if (!container) return;

        var items = Array.prototype.slice.call(container.querySelectorAll('[data-filter-status]'));
        var searchMatched = items.filter(function (el) { return itemMatchesSearchBar(el, searchBar); });

        if (statusBar) {
            var pillBtns = Array.prototype.slice.call(statusBar.querySelectorAll('.filter-pill[data-filter-value]'));
            pillBtns.forEach(function (btn) {
                var val = (btn.getAttribute('data-filter-value') || '').trim().toLowerCase();
                var count = val === 'all'
                    ? searchMatched.length
                    : searchMatched.filter(function (el) {
                        return getItemStatuses(el).indexOf(val) !== -1;
                    }).length;
                var badge = btn.querySelector('.pill-count');
                if (badge) badge.textContent = String(count);
            });
        }

        var visibleCount = 0;
        items.forEach(function (el) {
            var matchesSearch = searchMatched.indexOf(el) !== -1;
            var statuses = getItemStatuses(el);
            var matchesStatus = selectedStatus === 'all' || statuses.indexOf(selectedStatus) !== -1;
            var show = matchesSearch && matchesStatus;

            el.classList.toggle('d-none', !show);
            el.hidden = !show;
            el.style.display = show ? '' : 'none';
            if (show) visibleCount++;
        });

        if (searchBar) {
            var countEl = searchBar.querySelector('.search-match-count');
            if (countEl) {
                countEl.textContent = 'Showing ' + visibleCount + ' of ' + items.length;
            }
            var clearBtn = searchBar.querySelector('.clear-search-btn');
            if (clearBtn) {
                var active = hasActiveSearch(searchBar) || selectedStatus !== 'all';
                clearBtn.disabled = !active;
            }
        }

        var emptyNote = container.querySelector('.filter-empty-note');
        if (visibleCount === 0 && items.length > 0) {
            if (!emptyNote) {
                var isTbody = container.tagName === 'TBODY';
                emptyNote = document.createElement(isTbody ? 'tr' : 'div');
                emptyNote.className = isTbody ? 'filter-empty-note' : 'col-12 filter-empty-note';
                if (isTbody) {
                    emptyNote.innerHTML = '<td colspan="20" class="text-center text-secondary py-4 small">No matching records found for the selected search / filter criteria.</td>';
                } else {
                    emptyNote.textContent = 'No matching records found for the selected search / filter criteria.';
                }
                container.appendChild(emptyNote);
            }
            emptyNote.classList.remove('d-none');
            emptyNote.hidden = false;
            emptyNote.style.display = '';
        } else if (emptyNote) {
            emptyNote.classList.add('d-none');
            emptyNote.hidden = true;
            emptyNote.style.display = 'none';
        }

        var scroller = container.closest('.scroll-panel, .scroll-panel-sm, .scroll-panel-lg, .table-scroll');
        if (scroller) scroller.scrollTop = 0;
    }

    var delegatedBound = false;

    LMS.initFilterTabs = function () {
        var seenTargets = {};
        document.querySelectorAll('.status-filter-bar[data-filter-target], .table-search-bar[data-filter-target]').forEach(function (el) {
            var targetId = el.getAttribute('data-filter-target');
            if (targetId && !seenTargets[targetId]) {
                seenTargets[targetId] = true;
                applyCombinedFilter(targetId);
            }
        });

        if (!delegatedBound) {
            delegatedBound = true;

            document.addEventListener('click', function (evt) {
                if (!evt.target || !evt.target.closest) return;

                var clearBtn = evt.target.closest('.clear-search-btn');
                if (clearBtn) {
                    var sBar = clearBtn.closest('.table-search-bar[data-filter-target]');
                    var tId = (clearBtn.getAttribute('data-filter-target') || (sBar && sBar.getAttribute('data-filter-target')) || '').trim();
                    if (sBar) {
                        sBar.querySelectorAll('[data-search-field]').forEach(function (ctrl) {
                            ctrl.value = '';
                            if (ctrl.tagName === 'SELECT') LMS.syncSelectUI(ctrl);
                        });
                    }
                    if (tId) applyCombinedFilter(tId, 'all');
                    return;
                }

                var btn = evt.target.closest('.filter-pill[data-filter-value]');
                if (!btn) return;
                var bar = btn.closest('.status-filter-bar[data-filter-target]');
                if (!bar) return;
                evt.preventDefault();
                applyCombinedFilter(bar.getAttribute('data-filter-target'), btn.getAttribute('data-filter-value'));
            });

            function onSearchEvent(evt) {
                var ctrl = evt.target && evt.target.closest ? evt.target.closest('[data-search-field]') : null;
                if (!ctrl) return;
                var sBar = ctrl.closest('.table-search-bar[data-filter-target]');
                var tId = (ctrl.getAttribute('data-filter-target') || (sBar && sBar.getAttribute('data-filter-target')) || '').trim();
                if (tId) applyCombinedFilter(tId);
            }
            document.addEventListener('input', onSearchEvent);
            document.addEventListener('change', onSearchEvent);
        }
    };

    /* ── Enhanced Dark Searchable Dropdowns (Project-Wide) ── */
    var activeDropdown = null;
    var dropdownGlobalBound = false;

    function closeActiveDropdown() {
        if (!activeDropdown) return;
        var ctx = activeDropdown;
        activeDropdown = null;
        if (ctx.menu && ctx.menu.parentNode) {
            ctx.menu.classList.remove('is-open');
            ctx.menu.parentNode.removeChild(ctx.menu);
        }
        if (ctx.trigger) {
            ctx.trigger.classList.remove('is-open');
            ctx.trigger.setAttribute('aria-expanded', 'false');
        }
    }

    function positionMenu(trigger, menu, searchable) {
        if (!trigger || !menu) return;
        var rect = trigger.getBoundingClientRect();
        var vw = window.innerWidth || document.documentElement.clientWidth || 1024;
        var vh = window.innerHeight || document.documentElement.clientHeight || 768;

        var desiredWidth = Math.max(rect.width, searchable ? 230 : 165);
        desiredWidth = Math.min(desiredWidth, vw - 16);

        var left = rect.left;
        if (left + desiredWidth > vw - 8) {
            left = Math.max(8, vw - desiredWidth - 8);
        }

        menu.style.width = desiredWidth + 'px';
        menu.style.left = left + 'px';

        // Measure height once visible
        var menuHeight = menu.offsetHeight || 260;
        var spaceBelow = vh - rect.bottom - 10;
        var spaceAbove = rect.top - 10;

        if (spaceBelow >= Math.min(menuHeight, 180) || spaceBelow >= spaceAbove) {
            menu.style.top = (rect.bottom + 4) + 'px';
            menu.style.bottom = 'auto';
        } else {
            menu.style.top = Math.max(8, rect.top - menuHeight - 4) + 'px';
            menu.style.bottom = 'auto';
        }
    }

    LMS.syncSelectUI = function (select) {
        if (!select || !select._lmsTriggerLabel) return;
        var selectedOpt = select.options[select.selectedIndex];
        select._lmsTriggerLabel.textContent = selectedOpt ? selectedOpt.textContent.trim() : 'Select...';
        if (select._lmsTrigger) {
            select._lmsTrigger.disabled = !!select.disabled;
        }
    };

    function enhanceMultiSelect(select) {
        if (select.dataset.lmsEnhanced === '1') return;
        select.dataset.lmsEnhanced = '1';

        if (select.options.length <= 5) return;

        var searchWrap = document.createElement('div');
        searchWrap.className = 'input-group input-group-sm lms-multiselect-search';
        searchWrap.innerHTML =
            '<span class="input-group-text bg-dark border-secondary text-info"><i class="bi bi-search"></i></span>' +
            '<input type="text" class="form-control" placeholder="Search options (' + select.options.length + ')...">';

        var input = searchWrap.querySelector('input');
        select.parentNode.insertBefore(searchWrap, select);

        input.addEventListener('input', function () {
            var q = (input.value || '').trim().toLowerCase();
            var terms = q ? q.split(/\s+/).filter(Boolean) : [];
            Array.prototype.slice.call(select.options).forEach(function (opt) {
                var txt = (opt.textContent || '').toLowerCase();
                var match = true;
                for (var i = 0; i < terms.length; i++) {
                    if (txt.indexOf(terms[i]) === -1) { match = false; break; }
                }
                opt.hidden = !match;
                opt.style.display = match ? '' : 'none';
                opt.classList.toggle('lms-opt-matched', !!(q && match));
            });
        });
    }

    function enhanceSingleSelect(select) {
        if (select.dataset.lmsEnhanced === '1') {
            LMS.syncSelectUI(select);
            return;
        }
        select.dataset.lmsEnhanced = '1';

        var wrap = document.createElement('div');
        wrap.className = 'lms-select-wrap';
        // Preserve explicit inline width/min-width on wrapper so compact table selects keep exact sizing
        if (select.style.width) wrap.style.width = select.style.width;
        if (select.style.minWidth) wrap.style.minWidth = select.style.minWidth;

        var trigger = document.createElement('button');
        trigger.type = 'button';
        trigger.className = 'lms-dropdown-trigger' + (select.classList.contains('form-select-sm') ? ' is-sm' : '');
        trigger.setAttribute('aria-haspopup', 'listbox');
        trigger.setAttribute('aria-expanded', 'false');
        trigger.disabled = !!select.disabled;

        var labelSpan = document.createElement('span');
        labelSpan.className = 'lms-dropdown-label';
        var caret = document.createElement('i');
        caret.className = 'bi bi-chevron-down lms-dropdown-caret';
        trigger.appendChild(labelSpan);
        trigger.appendChild(caret);

        select.parentNode.insertBefore(wrap, select);
        wrap.appendChild(select);
        wrap.appendChild(trigger);
        select.classList.add('lms-select-native');
        select.tabIndex = -1;

        select._lmsTrigger = trigger;
        select._lmsTriggerLabel = labelSpan;
        LMS.syncSelectUI(select);

        select.addEventListener('change', function () {
            LMS.syncSelectUI(select);
        });

        function openDropdown() {
            if (select.disabled) return;
            if (activeDropdown && activeDropdown.select === select) {
                closeActiveDropdown();
                return;
            }
            closeActiveDropdown();

            var opts = Array.prototype.slice.call(select.options);
            var searchable = opts.length > 5;

            var menu = document.createElement('div');
            menu.className = 'lms-dropdown-menu is-open';
            menu.setAttribute('role', 'listbox');

            var searchInput = null;
            if (searchable) {
                var sw = document.createElement('div');
                sw.className = 'lms-dropdown-search-wrap';
                sw.innerHTML = '<i class="bi bi-search"></i>';
                searchInput = document.createElement('input');
                searchInput.type = 'text';
                searchInput.className = 'lms-dropdown-search';
                searchInput.placeholder = 'Search ' + opts.length + ' options...';
                sw.appendChild(searchInput);
                menu.appendChild(sw);
            }

            var listEl = document.createElement('div');
            listEl.className = 'lms-dropdown-list';
            menu.appendChild(listEl);

            var metaEl = null;
            if (searchable) {
                metaEl = document.createElement('div');
                metaEl.className = 'lms-dropdown-meta';
                menu.appendChild(metaEl);
            }

            var focusedIdx = -1;
            var renderedButtons = [];

            function renderOptions(query) {
                listEl.innerHTML = '';
                renderedButtons = [];
                focusedIdx = -1;

                var q = (query || '').trim().toLowerCase();
                var terms = q ? q.split(/\s+/).filter(Boolean) : [];
                var matchedCount = 0;

                opts.forEach(function (opt) {
                    var text = (opt.textContent || '').trim();
                    var lower = text.toLowerCase();
                    var match = true;
                    for (var i = 0; i < terms.length; i++) {
                        if (lower.indexOf(terms[i]) === -1) { match = false; break; }
                    }
                    if (!match) return;
                    matchedCount++;

                    var isSelected = (opt.value === select.value && opt.index === select.selectedIndex);
                    var optBtn = document.createElement('button');
                    optBtn.type = 'button';
                    optBtn.className = 'lms-dropdown-option' +
                        (isSelected ? ' is-selected' : '') +
                        (q && !isSelected ? ' is-search-match' : '');
                    optBtn.disabled = !!opt.disabled;
                    optBtn.setAttribute('role', 'option');
                    optBtn.setAttribute('aria-selected', isSelected ? 'true' : 'false');

                    var textHtml = q ? highlightMatches(text, query) : escapeHtml(text);
                    optBtn.innerHTML =
                        '<span class="text-truncate">' + textHtml + '</span>' +
                        (isSelected ? '<i class="bi bi-check2 text-info flex-shrink-0"></i>' : '');

                    optBtn.addEventListener('click', function (e) {
                        e.preventDefault();
                        e.stopPropagation();
                        if (opt.disabled) return;
                        var prevIndex = select.selectedIndex;
                        select.selectedIndex = opt.index;
                        select.value = opt.value;
                        LMS.syncSelectUI(select);
                        closeActiveDropdown();
                        trigger.focus();
                        if (prevIndex !== opt.index) {
                            select.dispatchEvent(new Event('change', { bubbles: true }));
                        }
                    });

                    listEl.appendChild(optBtn);
                    renderedButtons.push(optBtn);
                });

                if (matchedCount === 0) {
                    var emptyEl = document.createElement('div');
                    emptyEl.className = 'lms-dropdown-empty';
                    emptyEl.textContent = 'No matching options found.';
                    listEl.appendChild(emptyEl);
                }

                if (metaEl) {
                    metaEl.innerHTML = '<span>Showing ' + matchedCount + ' of ' + opts.length + '</span><span>Scroll to browse</span>';
                }
            }

            function moveFocus(delta) {
                if (!renderedButtons.length) return;
                if (focusedIdx >= 0 && renderedButtons[focusedIdx]) {
                    renderedButtons[focusedIdx].classList.remove('is-focused');
                }
                focusedIdx = (focusedIdx + delta + renderedButtons.length) % renderedButtons.length;
                var targetBtn = renderedButtons[focusedIdx];
                if (targetBtn) {
                    targetBtn.classList.add('is-focused');
                    if (targetBtn.scrollIntoView) targetBtn.scrollIntoView({ block: 'nearest' });
                }
            }

            menu.addEventListener('keydown', function (e) {
                if (e.key === 'ArrowDown') {
                    e.preventDefault();
                    moveFocus(1);
                } else if (e.key === 'ArrowUp') {
                    e.preventDefault();
                    moveFocus(-1);
                } else if (e.key === 'Enter') {
                    if (focusedIdx >= 0 && renderedButtons[focusedIdx]) {
                        e.preventDefault();
                        renderedButtons[focusedIdx].click();
                    } else if (renderedButtons.length === 1) {
                        e.preventDefault();
                        renderedButtons[0].click();
                    }
                } else if (e.key === 'Escape') {
                    e.preventDefault();
                    closeActiveDropdown();
                    trigger.focus();
                }
            });

            if (searchInput) {
                searchInput.addEventListener('input', function () {
                    renderOptions(searchInput.value);
                    positionMenu(trigger, menu, searchable);
                });
            }

            renderOptions('');

            // Append inside parent Bootstrap modal if present (respects Bootstrap focus trap) else body
            var host = (select.closest && select.closest('.modal')) || document.body;
            host.appendChild(menu);

            trigger.classList.add('is-open');
            trigger.setAttribute('aria-expanded', 'true');
            positionMenu(trigger, menu, searchable);

            // Scroll currently selected option into view
            var selItem = listEl.querySelector('.is-selected');
            if (selItem && selItem.scrollIntoView) selItem.scrollIntoView({ block: 'nearest' });

            activeDropdown = { select: select, trigger: trigger, menu: menu, searchable: searchable };

            if (searchInput) {
                setTimeout(function () { searchInput.focus(); }, 10);
            }
        }

        trigger.addEventListener('click', function (e) {
            e.preventDefault();
            e.stopPropagation();
            openDropdown();
        });

        trigger.addEventListener('keydown', function (e) {
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                openDropdown();
            }
        });
    }

    LMS.initEnhancedSelects = function (root) {
        var scope = root || document;
        if (!scope || !scope.querySelectorAll) return;

        scope.querySelectorAll('select:not([data-native-select="true"])').forEach(function (select) {
            if (select.multiple) {
                enhanceMultiSelect(select);
            } else {
                enhanceSingleSelect(select);
            }
        });

        if (!dropdownGlobalBound) {
            dropdownGlobalBound = true;

            document.addEventListener('click', function (e) {
                if (!activeDropdown) return;
                var target = e.target;
                if (activeDropdown.menu.contains(target) || activeDropdown.trigger.contains(target)) {
                    return;
                }
                closeActiveDropdown();
            });

            window.addEventListener('resize', function () {
                if (activeDropdown) {
                    positionMenu(activeDropdown.trigger, activeDropdown.menu, activeDropdown.searchable);
                }
            });

            window.addEventListener('scroll', function (e) {
                if (!activeDropdown) return;
                if (e.target && activeDropdown.menu && activeDropdown.menu.contains(e.target)) {
                    return;
                }
                positionMenu(activeDropdown.trigger, activeDropdown.menu, activeDropdown.searchable);
            }, true);

            // Keep pre-filled modal selects synced whenever any Bootstrap modal opens
            document.addEventListener('show.bs.modal', function (e) {
                closeActiveDropdown();
                var modal = e.target;
                if (modal && modal.querySelectorAll) {
                    setTimeout(function () {
                        modal.querySelectorAll('select').forEach(function (s) { LMS.syncSelectUI(s); });
                    }, 0);
                }
            });
        }
    };

    function boot() {
        LMS.initFilterTabs();
        LMS.initEnhancedSelects();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
})();
