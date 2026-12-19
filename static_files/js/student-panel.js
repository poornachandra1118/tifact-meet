/* ============================================================
   Academy LMS — Student Panel UI Controller (Django Production)
   1. Mobile Bottom-Center Half-Circle Radial Menu
   2. Live Status Filter Pill Bars
   3. Single-Question 15-MCQ Exam Engine + 3x5 Palette (Active & Review)
   ============================================================ */

document.addEventListener('DOMContentLoaded', function () {
    initRadialMobileMenu();
    initFilterPillBars();
    initDjangoSingleQuestionExam();
});

/* ── 1. Mobile Bottom-Center Half-Circle Radial Menu ── */
function initRadialMobileMenu() {
    var dock = document.getElementById('spRadialDock');
    var fab = document.getElementById('spRadialFab');
    var backdrop = document.getElementById('spRadialBackdrop');
    if (!dock || !fab) return;

    var iconEl = fab.querySelector('.fab-icon');
    var textEl = fab.querySelector('.fab-text');

    function setOpen(open) {
        dock.classList.toggle('is-open', open);
        if (backdrop) backdrop.classList.toggle('is-open', open);
        fab.setAttribute('aria-expanded', open ? 'true' : 'false');
        if (iconEl) iconEl.className = open ? 'bi bi-x-lg fab-icon' : 'bi bi-grid-fill fab-icon';
        if (textEl) textEl.textContent = open ? 'Close' : 'Menu';
    }

    fab.addEventListener('click', function () {
        setOpen(!dock.classList.contains('is-open'));
    });

    if (backdrop) {
        backdrop.addEventListener('click', function () {
            setOpen(false);
        });
    }

    document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape' && dock.classList.contains('is-open')) {
            setOpen(false);
        }
    });
}

/* ── 2. Status Filter Pill Bars ── */
function initFilterPillBars() {
    document.querySelectorAll('.sp-filter-bar[data-filter-target]').forEach(function (bar) {
        var targetId = bar.getAttribute('data-filter-target');
        var container = document.getElementById(targetId);
        if (!container) return;

        var items = Array.from(container.querySelectorAll('[data-filter-status]'));
        var pills = Array.from(bar.querySelectorAll('.sp-filter-pill[data-filter-value]'));

        function refreshCounts() {
            pills.forEach(function (pill) {
                var val = pill.getAttribute('data-filter-value');
                var cntEl = pill.querySelector('.pill-count');
                if (!cntEl) return;
                var count = val === 'all'
                    ? items.length
                    : items.filter(function (el) { return el.getAttribute('data-filter-status') === val; }).length;
                cntEl.textContent = count;
            });
        }

        function applyFilter(val) {
            pills.forEach(function (p) {
                p.classList.toggle('active', p.getAttribute('data-filter-value') === val);
            });
            items.forEach(function (el) {
                var match = val === 'all' || el.getAttribute('data-filter-status') === val;
                el.style.display = match ? '' : 'none';
            });
        }

        pills.forEach(function (pill) {
            pill.addEventListener('click', function () {
                applyFilter(pill.getAttribute('data-filter-value'));
            });
        });

        refreshCounts();
    });
}

/* ── 3. Single-Question 15-MCQ Exam Engine + 3x5 Question Palette ── */
function initDjangoSingleQuestionExam() {
    var workspace = document.getElementById('sp-exam-workspace');
    if (!workspace) return;

    var slides = Array.from(workspace.querySelectorAll('.sp-q-slide'));
    var tiles = Array.from(workspace.querySelectorAll('.sp-q-tile'));
    if (!slides.length) return;

    var isReview = workspace.getAttribute('data-exam-mode') === 'review';
    var total = slides.length;
    var currentIdx = 0;

    var prevBtn = document.getElementById('sp-prev-btn');
    var clearBtn = document.getElementById('sp-clear-btn');
    var nextBtn = document.getElementById('sp-next-btn');
    var formEl = document.getElementById('sp-exam-submit-form');
    var counterEl = document.getElementById('answered-counter');
    var paletteText = document.getElementById('sp-palette-progress-text');
    var paletteFill = document.getElementById('sp-palette-progress-fill');

    function getSlideCheckedRadio(slide) {
        return slide ? slide.querySelector('input.exam-radio:checked') : null;
    }

    function updateProgressAndPalette() {
        var answered = 0;
        slides.forEach(function (slide, idx) {
            var tile = tiles[idx];
            if (!tile) return;
            tile.classList.toggle('is-current', idx === currentIdx);

            if (!isReview) {
                var checked = getSlideCheckedRadio(slide);
                if (checked) answered++;
                tile.classList.toggle('is-answered', !!checked);

                var statusBadge = slide.querySelector('.sp-slide-status');
                if (statusBadge) {
                    if (checked) {
                        statusBadge.className = 'sp-badge sp-badge-emerald sp-slide-status';
                        statusBadge.innerHTML = '<i class="bi bi-check-circle-fill"></i> Answered (' + checked.value + ')';
                    } else {
                        statusBadge.className = 'sp-badge sp-badge-slate sp-slide-status';
                        statusBadge.textContent = 'Not Answered';
                    }
                }
            }
        });

        if (!isReview) {
            if (counterEl) counterEl.textContent = answered + ' / ' + total;
            if (paletteText) paletteText.textContent = answered + '/' + total;
            if (paletteFill) paletteFill.style.width = (total > 0 ? Math.round((answered / total) * 100) : 0) + '%';
        }
    }

    function showSlide(idx) {
        currentIdx = Math.max(0, Math.min(total - 1, idx));
        slides.forEach(function (slide, i) {
            slide.classList.toggle('is-active', i === currentIdx);
        });

        if (prevBtn) prevBtn.disabled = currentIdx === 0;
        if (clearBtn) {
            if (isReview) {
                clearBtn.style.display = 'none';
            } else {
                clearBtn.disabled = !getSlideCheckedRadio(slides[currentIdx]);
            }
        }
        if (nextBtn) {
            var isLast = currentIdx === total - 1;
            if (isReview) {
                nextBtn.disabled = isLast;
                nextBtn.innerHTML = isLast ? 'Last Question' : 'Next <i class="bi bi-arrow-right"></i>';
            } else if (isLast) {
                nextBtn.disabled = false;
                nextBtn.innerHTML = '<i class="bi bi-send-check-fill"></i> Submit Examination';
            } else {
                nextBtn.disabled = false;
                nextBtn.innerHTML = 'Next <i class="bi bi-arrow-right"></i>';
            }
        }

        updateProgressAndPalette();
    }

    tiles.forEach(function (tile, idx) {
        tile.addEventListener('click', function () {
            showSlide(idx);
        });
    });

    slides.forEach(function (slide) {
        slide.querySelectorAll('input.exam-radio').forEach(function (radio) {
            radio.addEventListener('change', function () {
                showSlide(currentIdx);
            });
        });
    });

    if (prevBtn) {
        prevBtn.addEventListener('click', function () {
            if (currentIdx > 0) showSlide(currentIdx - 1);
        });
    }

    if (clearBtn && !isReview) {
        clearBtn.addEventListener('click', function () {
            var checked = getSlideCheckedRadio(slides[currentIdx]);
            if (checked) {
                checked.checked = false;
                showSlide(currentIdx);
            }
        });
    }

    if (nextBtn) {
        nextBtn.addEventListener('click', function () {
            if (currentIdx < total - 1) {
                showSlide(currentIdx + 1);
            } else if (!isReview && formEl) {
                if (typeof formEl.requestSubmit === 'function') {
                    formEl.requestSubmit();
                } else if (confirm('Submit your examination answers? You cannot change answers after submitting.')) {
                    formEl.submit();
                }
            }
        });
    }

    showSlide(0);
}
