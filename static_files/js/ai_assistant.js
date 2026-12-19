(function () {
    'use strict';

    const cfgEl = document.getElementById('ai-assistant-config');
    if (!cfgEl) return;

    let config;
    try {
        config = JSON.parse(cfgEl.textContent);
    } catch (err) {
        return;
    }

    const state = {
        activeSessionId: config.activeSessionId,
        sessions: Array.isArray(config.sessions) ? config.sessions : [],
        messages: Array.isArray(config.initialMessages) ? config.initialMessages : [],
        contextMemory: config.contextMemory || {},
        suggestedQuestions: Array.isArray(config.suggestedQuestions) ? config.suggestedQuestions : [],
        busy: false,
    };

    const elHistoryPane = document.getElementById('ai-history-pane');
    const elHistoryList = document.getElementById('ai-history-list');
    const elMessages = document.getElementById('ai-messages');
    const elContextBar = document.getElementById('ai-context-bar');
    const elContextChips = document.getElementById('ai-context-chips');
    const elErrorBanner = document.getElementById('ai-error-banner');
    const elErrorText = document.getElementById('ai-error-text');
    const elErrorClose = document.getElementById('ai-error-close');
    const elComposerForm = document.getElementById('ai-composer-form');
    const elQueryInput = document.getElementById('ai-query-input');
    const elSendBtn = document.getElementById('ai-send-btn');
    const elNewChatBtn = document.getElementById('ai-new-chat-btn');
    const elClearChatBtn = document.getElementById('ai-clear-chat-btn');
    const elToggleHistoryBtn = document.getElementById('ai-toggle-history-btn');
    const elCloseHistoryBtn = document.getElementById('ai-close-history-btn');
    const elQuickPrompts = document.getElementById('ai-quick-prompts');

    function getCsrfToken() {
        const input = elComposerForm ? elComposerForm.querySelector('input[name="csrfmiddlewaretoken"]') : null;
        if (input && input.value) return input.value;
        const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
        return match ? decodeURIComponent(match[1]) : '';
    }

    function escapeHtml(str) {
        return String(str == null ? '' : str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function formatPlainTextHtml(text) {
        const safe = escapeHtml(text || '');
        return safe
            .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
            .replace(/\n/g, '<br>');
    }

    function buildSessionUrl(template, sessionId) {
        return template.replace('00000000-0000-0000-0000-000000000000', encodeURIComponent(sessionId));
    }

    function showError(msg) {
        if (!elErrorBanner || !elErrorText) return;
        elErrorText.textContent = msg || 'Something went wrong. Please try again.';
        elErrorBanner.classList.remove('d-none');
    }

    function hideError() {
        if (!elErrorBanner) return;
        elErrorBanner.classList.add('d-none');
    }

    function scrollToBottom() {
        if (!elMessages) return;
        elMessages.scrollTop = elMessages.scrollHeight;
    }

    function autoResizeInput() {
        if (!elQueryInput) return;
        elQueryInput.style.height = 'auto';
        elQueryInput.style.height = Math.min(elQueryInput.scrollHeight, 130) + 'px';
    }

    function setBusy(isBusy) {
        state.busy = isBusy;
        if (elSendBtn) elSendBtn.disabled = isBusy;
        if (elQueryInput) elQueryInput.disabled = isBusy;
        if (elNewChatBtn) elNewChatBtn.disabled = isBusy;
        if (elClearChatBtn) elClearChatBtn.disabled = isBusy;
    }

    function renderContextBar() {
        if (!elContextBar || !elContextChips) return;
        const mem = state.contextMemory || {};
        const chips = [];
        if (mem.batch_title) chips.push({ icon: 'bi-collection', label: 'Batch: ' + mem.batch_title });
        if (mem.course_title) chips.push({ icon: 'bi-book', label: 'Course: ' + mem.course_title });
        if (mem.subcourse_name) chips.push({ icon: 'bi-layers', label: 'Subcourse: ' + mem.subcourse_name });

        if (!chips.length) {
            elContextBar.classList.add('d-none');
            elContextChips.innerHTML = '';
            return;
        }

        elContextBar.classList.remove('d-none');
        elContextChips.innerHTML = chips
            .map(function (c) {
                return '<span class="ai-ctx-chip"><i class="bi ' + c.icon + ' me-1"></i>' + escapeHtml(c.label) + '</span>';
            })
            .join('');
    }

    function renderHistoryList() {
        if (!elHistoryList) return;
        if (!state.sessions.length) {
            elHistoryList.innerHTML = '<div class="text-secondary small p-3 text-center">No conversations yet.</div>';
            return;
        }

        elHistoryList.innerHTML = state.sessions
            .map(function (s) {
                const isActive = s.id === state.activeSessionId;
                return (
                    '<div class="ai-history-item ' + (isActive ? 'active' : '') + '" data-session-id="' + escapeHtml(s.id) + '">' +
                        '<div class="ai-history-item-body">' +
                            '<div class="ai-history-title" title="' + escapeHtml(s.title) + '">' +
                                '<i class="bi bi-chat-dots me-2 text-info"></i>' + escapeHtml(s.title) +
                            '</div>' +
                            '<div class="ai-history-meta">' + escapeHtml(s.updated_at || '') + '</div>' +
                        '</div>' +
                        '<button type="button" class="ai-history-delete-btn" data-delete-session="' + escapeHtml(s.id) + '" title="Delete conversation" aria-label="Delete conversation">' +
                            '<i class="bi bi-trash3"></i>' +
                        '</button>' +
                    '</div>'
                );
            })
            .join('');
    }

    function buildStructuredExtrasHtml(msg) {
        let html = '';

        // KPI strip
        if (Array.isArray(msg.kpis) && msg.kpis.length) {
            html += '<div class="ai-kpi-grid">';
            msg.kpis.forEach(function (kpi) {
                const tone = escapeHtml(kpi.tone || 'primary');
                html += (
                    '<div class="ai-kpi-card ai-kpi-' + tone + '">' +
                        '<div class="ai-kpi-label">' + escapeHtml(kpi.label) + '</div>' +
                        '<div class="ai-kpi-value">' + escapeHtml(kpi.value) + '</div>' +
                    '</div>'
                );
            });
            html += '</div>';
        }

        // Data Tables
        if (Array.isArray(msg.tables) && msg.tables.length) {
            msg.tables.forEach(function (tbl) {
                const cols = Array.isArray(tbl.columns) ? tbl.columns : [];
                const rows = Array.isArray(tbl.rows) ? tbl.rows : [];
                html += '<div class="ai-table-block">';
                if (tbl.title) {
                    html += '<div class="ai-table-title"><i class="bi bi-table me-1 text-info"></i>' + escapeHtml(tbl.title) + '</div>';
                }
                html += '<div class="table-responsive"><table class="table table-dark table-sm align-middle mb-0 ai-data-table">';
                if (cols.length) {
                    html += '<thead><tr>' + cols.map(function (c) { return '<th>' + escapeHtml(c) + '</th>'; }).join('') + '</tr></thead>';
                }
                html += '<tbody>';
                if (rows.length) {
                    rows.forEach(function (row) {
                        html += '<tr>' + row.map(function (cell) { return '<td>' + escapeHtml(cell) + '</td>'; }).join('') + '</tr>';
                    });
                } else {
                    html += '<tr><td colspan="' + Math.max(cols.length, 1) + '" class="text-secondary text-center py-2">No matching records</td></tr>';
                }
                html += '</tbody></table></div></div>';
            });
        }

        // Recommendations list
        if (Array.isArray(msg.recommendations) && msg.recommendations.length) {
            html += '<div class="ai-rec-block">';
            html += '<div class="ai-rec-title"><i class="bi bi-lightbulb-fill text-warning me-1"></i>Recommended Actions</div>';
            html += '<ul class="ai-rec-list">';
            msg.recommendations.forEach(function (rec) {
                html += '<li>' + formatPlainTextHtml(rec) + '</li>';
            });
            html += '</ul></div>';
        }

        // RAG Source Citations
        if (Array.isArray(msg.sources) && msg.sources.length) {
            html += '<div class="ai-sources-block">';
            html += '<span class="ai-sources-label"><i class="bi bi-database-check me-1"></i>RAG Sources:</span>';
            msg.sources.forEach(function (src) {
                html += '<span class="ai-source-pill">' + escapeHtml(src) + '</span>';
            });
            html += '</div>';
        }

        // Follow-up Suggestion Chips
        if (Array.isArray(msg.followups) && msg.followups.length) {
            html += '<div class="ai-followups-block">';
            msg.followups.forEach(function (fq) {
                html += '<button type="button" class="ai-followup-chip" data-prompt="' + escapeHtml(fq) + '"><i class="bi bi-arrow-return-right me-1"></i>' + escapeHtml(fq) + '</button>';
            });
            html += '</div>';
        }

        return html;
    }

    function createMessageElement(msg, animateTypewriter) {
        const isUser = msg.sender === 'user';
        const wrapper = document.createElement('div');
        wrapper.className = 'ai-msg-row ' + (isUser ? 'ai-msg-user' : 'ai-msg-assistant');

        const avatarIcon = isUser ? 'bi-person-fill' : 'bi-stars';
        const senderLabel = isUser ? (config.actorName || 'You') : 'Ti-fact AI Assistant';

        const bubbleHtml = (
            '<div class="ai-msg-avatar ' + (isUser ? 'user' : 'assistant') + '">' +
                '<i class="bi ' + avatarIcon + '"></i>' +
            '</div>' +
            '<div class="ai-msg-bubble ' + (isUser ? 'user' : 'assistant') + '">' +
                '<div class="ai-msg-header">' +
                    '<span class="ai-msg-sender">' + escapeHtml(senderLabel) + '</span>' +
                    '<span class="ai-msg-time">' + escapeHtml(msg.created_at || '') + '</span>' +
                '</div>' +
                '<div class="ai-msg-text"></div>' +
                '<div class="ai-msg-extras"></div>' +
            '</div>'
        );
        wrapper.innerHTML = bubbleHtml;

        const textEl = wrapper.querySelector('.ai-msg-text');
        const extrasEl = wrapper.querySelector('.ai-msg-extras');

        if (!animateTypewriter || isUser) {
            textEl.innerHTML = formatPlainTextHtml(msg.content);
            if (!isUser) {
                extrasEl.innerHTML = buildStructuredExtrasHtml(msg);
            }
            return wrapper;
        }

        // Smooth chunked streaming reveal for newly received assistant responses
        const fullText = String(msg.content || '');
        const extrasHtml = buildStructuredExtrasHtml(msg);
        extrasEl.style.opacity = '0';

        let cursor = 0;
        const step = Math.max(4, Math.ceil(fullText.length / 45));

        function tick() {
            cursor = Math.min(fullText.length, cursor + step);
            textEl.innerHTML = formatPlainTextHtml(fullText.slice(0, cursor));
            scrollToBottom();
            if (cursor < fullText.length) {
                window.requestAnimationFrame(tick);
            } else {
                extrasEl.innerHTML = extrasHtml;
                extrasEl.style.transition = 'opacity .25s ease';
                extrasEl.style.opacity = '1';
                scrollToBottom();
            }
        }
        window.requestAnimationFrame(tick);
        return wrapper;
    }

    function renderWelcomeState() {
        const cardsHtml = state.suggestedQuestions
            .map(function (q) {
                return (
                    '<button type="button" class="ai-welcome-card" data-prompt="' + escapeHtml(q) + '">' +
                        '<i class="bi bi-chat-square-text text-info me-2"></i>' +
                        '<span>' + escapeHtml(q) + '</span>' +
                    '</button>'
                );
            })
            .join('');

        elMessages.innerHTML = (
            '<div class="ai-welcome">' +
                '<div class="ai-welcome-badge"><i class="bi bi-stars me-1"></i>Retrieval-Augmented Generation (Live DB)</div>' +
                '<h3 class="h5 fw-bold text-white mt-2 mb-1">How can I help you today, ' + escapeHtml(config.actorName || 'there') + '?</h3>' +
                '<p class="text-secondary small mb-3">Ask natural-language questions about courses, batches, trainers, exam performance, or learning recommendations. Every answer is retrieved live from your authorized institute records.</p>' +
                '<div class="ai-welcome-grid">' + cardsHtml + '</div>' +
            '</div>'
        );
    }

    function renderMessages() {
        if (!elMessages) return;
        if (!state.messages.length) {
            renderWelcomeState();
            return;
        }
        elMessages.innerHTML = '';
        state.messages.forEach(function (msg) {
            elMessages.appendChild(createMessageElement(msg, false));
        });
        scrollToBottom();
    }

    function appendLoadingIndicator() {
        const row = document.createElement('div');
        row.className = 'ai-msg-row ai-msg-assistant';
        row.id = 'ai-loading-indicator';
        row.innerHTML = (
            '<div class="ai-msg-avatar assistant"><i class="bi bi-stars"></i></div>' +
            '<div class="ai-msg-bubble assistant ai-loading-bubble">' +
                '<div class="d-flex align-items-center gap-2">' +
                    '<div class="ai-dots"><span></span><span></span><span></span></div>' +
                    '<span class="small text-secondary">Retrieving live institute data &amp; analyzing...</span>' +
                '</div>' +
            '</div>'
        );
        elMessages.appendChild(row);
        scrollToBottom();
        return row;
    }

    function upsertSessionInList(sessionObj) {
        if (!sessionObj || !sessionObj.id) return;
        const idx = state.sessions.findIndex(function (s) { return s.id === sessionObj.id; });
        if (idx >= 0) {
            state.sessions.splice(idx, 1);
        }
        state.sessions.unshift(sessionObj);
        state.activeSessionId = sessionObj.id;
        renderHistoryList();
    }

    async function sendQuery(rawText) {
        const query = String(rawText || '').trim();
        if (!query || state.busy) return;

        hideError();
        setBusy(true);

        // Remove welcome screen if currently empty
        if (!state.messages.length) {
            elMessages.innerHTML = '';
        }

        // Optimistically render user bubble
        const tempUserMsg = {
            sender: 'user',
            content: query,
            created_at: 'Just now',
        };
        elMessages.appendChild(createMessageElement(tempUserMsg, false));
        const loadingRow = appendLoadingIndicator();

        if (elQueryInput) {
            elQueryInput.value = '';
            autoResizeInput();
        }

        try {
            const resp = await fetch(config.urls.send, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                },
                body: JSON.stringify({
                    session_id: state.activeSessionId,
                    query: query,
                }),
            });

            const data = await resp.json().catch(function () { return {}; });
            if (loadingRow && loadingRow.parentNode) loadingRow.parentNode.removeChild(loadingRow);

            if (!resp.ok || !data.ok) {
                showError(data.error || 'Could not get a response from the AI Assistant.');
                if (!state.messages.length) renderWelcomeState();
                return;
            }

            state.messages.push(data.user_message);
            state.messages.push(data.assistant_message);
            state.contextMemory = data.context_memory || {};
            upsertSessionInList(data.session);
            renderContextBar();

            elMessages.appendChild(createMessageElement(data.assistant_message, true));
            scrollToBottom();
        } catch (err) {
            if (loadingRow && loadingRow.parentNode) loadingRow.parentNode.removeChild(loadingRow);
            showError('Network error while contacting AI Assistance. Please check your connection and try again.');
        } finally {
            setBusy(false);
            if (elQueryInput) elQueryInput.focus();
        }
    }

    async function loadSession(sessionId) {
        if (!sessionId || state.busy) return;
        hideError();
        setBusy(true);
        try {
            const url = buildSessionUrl(config.urls.sessionTemplate, sessionId);
            const resp = await fetch(url, { method: 'GET' });
            const data = await resp.json().catch(function () { return {}; });
            if (!resp.ok || !data.ok) {
                showError(data.error || 'Unable to load that conversation.');
                return;
            }
            state.activeSessionId = data.session.id;
            state.messages = Array.isArray(data.messages) ? data.messages : [];
            state.contextMemory = (data.session && data.session.context_memory) || {};
            renderHistoryList();
            renderContextBar();
            renderMessages();
            if (elHistoryPane) elHistoryPane.classList.remove('open');
        } catch (err) {
            showError('Unable to load conversation history.');
        } finally {
            setBusy(false);
        }
    }

    async function createNewSession() {
        if (state.busy) return;
        hideError();
        setBusy(true);
        try {
            const resp = await fetch(config.urls.newSession, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                },
                body: JSON.stringify({}),
            });
            const data = await resp.json().catch(function () { return {}; });
            if (!resp.ok || !data.ok) {
                showError(data.error || 'Could not start a new conversation.');
                return;
            }
            state.messages = [];
            state.contextMemory = {};
            upsertSessionInList(data.session);
            renderContextBar();
            renderMessages();
            if (elHistoryPane) elHistoryPane.classList.remove('open');
            if (elQueryInput) elQueryInput.focus();
        } catch (err) {
            showError('Network error while creating a new chat.');
        } finally {
            setBusy(false);
        }
    }

    async function clearCurrentSession() {
        if (state.busy || !state.activeSessionId) return;
        hideError();
        setBusy(true);
        try {
            const resp = await fetch(config.urls.clearSession, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                },
                body: JSON.stringify({ session_id: state.activeSessionId }),
            });
            const data = await resp.json().catch(function () { return {}; });
            if (!resp.ok || !data.ok) {
                showError(data.error || 'Could not clear the conversation.');
                return;
            }
            state.messages = [];
            state.contextMemory = {};
            upsertSessionInList(data.session);
            renderContextBar();
            renderMessages();
        } catch (err) {
            showError('Network error while clearing the chat.');
        } finally {
            setBusy(false);
        }
    }

    async function deleteSession(sessionId) {
        if (state.busy || !sessionId) return;
        hideError();
        setBusy(true);
        try {
            const url = buildSessionUrl(config.urls.deleteTemplate, sessionId);
            const resp = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken(),
                },
                body: JSON.stringify({}),
            });
            const data = await resp.json().catch(function () { return {}; });
            if (!resp.ok || !data.ok) {
                showError(data.error || 'Could not delete the conversation.');
                return;
            }
            state.sessions = state.sessions.filter(function (s) { return s.id !== sessionId; });
            if (data.active_session) {
                upsertSessionInList(data.active_session);
                state.messages = Array.isArray(data.messages) ? data.messages : [];
                state.contextMemory = data.active_session.context_memory || {};
            }
            renderHistoryList();
            renderContextBar();
            renderMessages();
        } catch (err) {
            showError('Network error while deleting the conversation.');
        } finally {
            setBusy(false);
        }
    }

    // Event wiring
    if (elComposerForm) {
        elComposerForm.addEventListener('submit', function (e) {
            e.preventDefault();
            sendQuery(elQueryInput ? elQueryInput.value : '');
        });
    }

    if (elQueryInput) {
        elQueryInput.addEventListener('input', autoResizeInput);
        elQueryInput.addEventListener('keydown', function (e) {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                sendQuery(elQueryInput.value);
            }
        });
    }

    if (elNewChatBtn) elNewChatBtn.addEventListener('click', createNewSession);
    if (elClearChatBtn) elClearChatBtn.addEventListener('click', clearCurrentSession);
    if (elErrorClose) elErrorClose.addEventListener('click', hideError);

    if (elToggleHistoryBtn && elHistoryPane) {
        elToggleHistoryBtn.addEventListener('click', function () {
            elHistoryPane.classList.toggle('open');
        });
    }
    if (elCloseHistoryBtn && elHistoryPane) {
        elCloseHistoryBtn.addEventListener('click', function () {
            elHistoryPane.classList.remove('open');
        });
    }

    // Delegated click for suggested prompts, welcome cards, and follow-up chips
    document.addEventListener('click', function (e) {
        const promptBtn = e.target.closest('[data-prompt]');
        if (promptBtn) {
            const promptText = promptBtn.getAttribute('data-prompt');
            if (promptText) sendQuery(promptText);
            return;
        }

        const delBtn = e.target.closest('[data-delete-session]');
        if (delBtn) {
            e.stopPropagation();
            deleteSession(delBtn.getAttribute('data-delete-session'));
            return;
        }

        const histItem = e.target.closest('.ai-history-item[data-session-id]');
        if (histItem) {
            const sid = histItem.getAttribute('data-session-id');
            if (sid && sid !== state.activeSessionId) {
                loadSession(sid);
            } else if (elHistoryPane) {
                elHistoryPane.classList.remove('open');
            }
        }
    });

    // Initial paint
    renderHistoryList();
    renderContextBar();
    renderMessages();
})();
