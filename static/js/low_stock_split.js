/* global fetch, sessionStorage, localStorage, window, document, AbortController */
/*
 * Low Stock & Out of Stock — two-panel card (Batch level | Product level)
 *
 * Works with the shell in _low_stock_split.html:
 *   #lowStockSplitRoot      (data-category="all" | "<category>")
 *   #lowStockSplitBody
 *   #lowStockSplitSubtitle
 *
 * Public API (unchanged):
 *   LowStockSplit.init({ rootId, category })
 *   LowStockSplit.fetchData()   // re-fetch + re-render (call after deleting something)
 *   LowStockSplit.refresh()     // alias of fetchData
 *
 * Rows are clickable (mouse, Enter, Space): they jump to the Products page and
 * auto-open that product's batches via sessionStorage
 * (autoOpenProduct / autoOpenBatches / autoHighlightBatch).
 */
(function () {
    'use strict';

    const LOW_STOCK_SPLIT = {};
    const STYLE_ID = 'lsx-styles';
    const CACHE_PREFIX = 'lowStockSplit:';
    const FETCH_TIMEOUT_MS = 15000;

    const state = {
        rootId: 'lowStockSplitRoot',
        category: 'all',
        data: null,
        fromCache: false,
        loading: false,
        bound: false
    };

    // ------------------------------------------------------------------
    // Styles (injected once, scoped with the "lsx-" prefix — no Tailwind needed)
    // ------------------------------------------------------------------
    const CSS = `
    .lsx-card{--lsx-head:#1B5E20;--lsx-accent:#2E7D32;--lsx-surface:var(--bg-secondary,#ffffff);
        background:var(--lsx-surface);color:inherit;border:1px solid rgba(128,128,128,.25);
        border-radius:18px;padding:18px;display:flex;flex-direction:column;height:100%;
        box-sizing:border-box;box-shadow:0 1px 3px rgba(0,0,0,.05);transition:box-shadow .2s}
    .lsx-card:hover{box-shadow:0 8px 22px rgba(0,0,0,.09)}
    .lsx-card *,.lsx-card *::before,.lsx-card *::after{box-sizing:border-box}
    [data-theme="dark"] .lsx-card,.dark .lsx-card,.dark-theme .lsx-card,.dark-mode .lsx-card{
        --lsx-head:#A5D6A7;--lsx-accent:#66BB6A}

    .lsx-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;
        padding-bottom:12px;margin-bottom:14px;border-bottom:1px solid rgba(128,128,128,.25);flex-shrink:0}
    .lsx-title{margin:0;font-size:1.05rem;font-weight:800;color:var(--lsx-head);display:flex;align-items:center;gap:8px}
    .lsx-title i{color:#F59E0B}
    .lsx-head-right{display:flex;align-items:center;gap:8px}
    .lsx-chip{font-size:.68rem;font-weight:800;text-transform:uppercase;letter-spacing:.05em;
        padding:4px 10px;border-radius:999px;border:1px solid rgba(128,128,128,.3);background:rgba(128,128,128,.08)}
    .lsx-refresh{width:32px;height:32px;border-radius:10px;border:0!important;cursor:pointer;
        background:rgba(128,128,128,.14)!important;color:inherit!important;
        display:inline-flex;align-items:center;justify-content:center;font-size:.8rem}
    .lsx-refresh:hover{background:rgba(46,125,50,.2)!important}

    .lsx-body{flex:1;min-height:0;overflow-y:auto;max-height:70vh;padding-right:2px}

    .lsx-strip{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px}
    .lsx-pill{display:inline-flex;align-items:center;gap:6px;padding:5px 12px;border-radius:999px;
        font-size:.78rem;font-weight:700;border:1px solid transparent}
    .lsx-pill-low{background:rgba(245,158,11,.14);color:#D97706;border-color:rgba(245,158,11,.4)}
    .lsx-pill-out{background:rgba(239,68,68,.14);color:#DC2626;border-color:rgba(239,68,68,.4)}
    .lsx-pill-batch{background:rgba(128,128,128,.1);border-color:rgba(128,128,128,.3)}
    .lsx-pill-cached{background:rgba(217,119,6,.14);color:#D97706;border-color:rgba(217,119,6,.4)}

    .lsx-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}
    .lsx-panel{border:1px solid rgba(128,128,128,.22);border-radius:14px;padding:12px;background:rgba(128,128,128,.04)}
    .lsx-panel-title{margin:0 0 10px;font-size:.9rem;font-weight:800;color:var(--lsx-head)}
    .lsx-sec{margin-bottom:12px}
    .lsx-sec:last-child{margin-bottom:0}
    .lsx-sec-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:6px;
        font-size:.74rem;font-weight:800;text-transform:uppercase;letter-spacing:.05em;opacity:.8}
    .lsx-count{min-width:22px;text-align:center;padding:1px 7px;border-radius:999px;
        background:rgba(128,128,128,.18);font-size:.72rem}
    .lsx-list{display:flex;flex-direction:column;gap:6px}
    .lsx-none{font-size:.78rem;opacity:.55;padding:4px 2px}

    .lsx-row{display:flex;align-items:center;justify-content:space-between;gap:10px;
        padding:9px 12px;border-radius:10px;background:rgba(128,128,128,.08);
        border-left:4px solid var(--lsx-sev,#F59E0B);cursor:pointer;outline:none;
        transition:background .15s,transform .15s,box-shadow .15s}
    .lsx-row:hover{background:rgba(46,125,50,.16);transform:translateX(2px)}
    .lsx-row:focus-visible{background:rgba(46,125,50,.16);box-shadow:0 0 0 2px var(--lsx-accent)}
    .lsx-sev-low{--lsx-sev:#F59E0B}
    .lsx-sev-out{--lsx-sev:#EF4444}
    .lsx-row-main{min-width:0;flex:1}
    .lsx-row-name{font-size:.88rem;font-weight:800;color:var(--lsx-head);
        white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .lsx-brand{font-weight:600;opacity:.7}
    .lsx-row-sub{font-size:.74rem;opacity:.72;margin-top:2px;
        white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .lsx-qty{font-size:1.3rem;font-weight:900;line-height:1;color:var(--lsx-sev,#F59E0B);
        min-width:2ch;text-align:right;flex-shrink:0}

    .lsx-state{text-align:center;padding:30px 12px}
    .lsx-state-icon{font-size:2rem;margin-bottom:8px}
    .lsx-state p{margin:3px 0}
    .lsx-state .lsx-sub{font-size:.8rem;opacity:.7}
    .lsx-state-ok .lsx-state-title{color:var(--lsx-accent);font-weight:800}
    .lsx-state-err .lsx-state-title{color:#DC2626;font-weight:800}
    .lsx-retry{margin-top:10px;height:34px;padding:0 16px;border:0!important;border-radius:10px;cursor:pointer;
        font-size:.8rem;font-weight:800;background:#2E7D32!important;color:#fff!important}

    .lsx-skel{height:52px;border-radius:10px;margin-bottom:8px;
        background:linear-gradient(90deg,rgba(128,128,128,.08) 25%,rgba(128,128,128,.18) 50%,rgba(128,128,128,.08) 75%);
        background-size:200% 100%;animation:lsxShimmer 1.3s linear infinite}
    @keyframes lsxShimmer{from{background-position:200% 0}to{background-position:-200% 0}}
    `;

    function injectStyles() {
        if (document.getElementById(STYLE_ID)) return;
        const style = document.createElement('style');
        style.id = STYLE_ID;
        style.textContent = CSS;
        document.head.appendChild(style);
    }

    // ------------------------------------------------------------------
    // Helpers
    // ------------------------------------------------------------------
    function escapeHtml(str) {
        if (str === null || str === undefined) return '';
        return String(str).replace(/[&<>"']/g, function (c) {
            return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c];
        });
    }

    function categoryTargetPage(category) {
        return (category && String(category).toLowerCase() === 'screen')
            ? '/products/screens'
            : '/products';
    }

    function normalizePath(p) {
        return String(p || '').replace(/\/+$/, '') || '/';
    }

    function normalizeLevel(level) {
        return {
            low_stock: Array.isArray(level && level.low_stock) ? level.low_stock : [],
            out_of_stock: Array.isArray(level && level.out_of_stock) ? level.out_of_stock : []
        };
    }

    function getRoot() {
        return document.getElementById(state.rootId);
    }

    // ------------------------------------------------------------------
    // Rows
    // ------------------------------------------------------------------
    function brandHtml(brand) {
        return brand ? ' <span class="lsx-brand">(' + escapeHtml(brand) + ')</span>' : '';
    }

    function batchRow(b, sev) {
        const page = categoryTargetPage(b.category);
        const qty = b.remaining_quantity;
        return '<div class="lsx-row lsx-sev-' + sev + '" role="button" tabindex="0"' +
            ' aria-label="Open ' + escapeHtml(b.name) + ' batch ' + escapeHtml(b.batch_id) + '"' +
            ' data-nav="' + escapeHtml(page) + '"' +
            ' data-product="' + escapeHtml(b.name) + '"' +
            ' data-category="' + escapeHtml(b.category) + '"' +
            ' data-batch-id="' + escapeHtml(b.batch_id) + '">' +
            '<div class="lsx-row-main">' +
                '<div class="lsx-row-name">' + escapeHtml(b.name) + brandHtml(b.brand) + '</div>' +
                '<div class="lsx-row-sub">Batch #' + escapeHtml(b.batch_id) + ' · ' + escapeHtml(qty) + ' left · ' + escapeHtml(b.category) + '</div>' +
            '</div>' +
            '<div class="lsx-qty">' + escapeHtml(qty) + '</div>' +
        '</div>';
    }

    function productRow(p, sev) {
        const page = categoryTargetPage(p.category);
        const batches = Number(p.batch_count) || 0;
        return '<div class="lsx-row lsx-sev-' + sev + '" role="button" tabindex="0"' +
            ' aria-label="Open ' + escapeHtml(p.name) + '"' +
            ' data-nav="' + escapeHtml(page) + '"' +
            ' data-product="' + escapeHtml(p.name) + '"' +
            ' data-category="' + escapeHtml(p.category) + '">' +
            '<div class="lsx-row-main">' +
                '<div class="lsx-row-name">' + escapeHtml(p.name) + brandHtml(p.brand) + '</div>' +
                '<div class="lsx-row-sub">' + escapeHtml(p.total_remaining) + ' total · ' + batches + ' batch' + (batches !== 1 ? 'es' : '') + ' · ' + escapeHtml(p.category) + '</div>' +
            '</div>' +
            '<div class="lsx-qty">' + escapeHtml(p.total_remaining) + '</div>' +
        '</div>';
    }

    function renderSection(title, items, renderer, sev) {
        return '<div class="lsx-sec">' +
            '<div class="lsx-sec-head"><span>' + title + '</span><span class="lsx-count">' + items.length + '</span></div>' +
            '<div class="lsx-list">' +
                (items.length
                    ? items.map(function (it) { return renderer(it, sev); }).join('')
                    : '<div class="lsx-none">None</div>') +
            '</div></div>';
    }

    // ------------------------------------------------------------------
    // Render states
    // ------------------------------------------------------------------
    function renderSkeleton() {
        return '<div class="lsx-skel"></div><div class="lsx-skel"></div><div class="lsx-skel"></div>';
    }

    function renderSplit(data, fromCache) {
        const bl = normalizeLevel(data.batch_level);
        const pl = normalizeLevel(data.product_level);

        const productLow = pl.low_stock.length;
        const productOut = pl.out_of_stock.length;
        const batchCount = bl.low_stock.length + bl.out_of_stock.length;

        const cachedPill = fromCache ? '<span class="lsx-pill lsx-pill-cached">⏳ Cached</span>' : '';

        if (productLow + productOut + batchCount === 0) {
            return '<div class="lsx-state lsx-state-ok">' +
                '<div class="lsx-state-icon">✅</div>' +
                '<p class="lsx-state-title">Stock levels are healthy</p>' +
                '<p class="lsx-sub">Nothing is at or below the low-stock threshold.</p>' +
                (fromCache ? '<p>' + cachedPill + '</p>' : '') +
            '</div>';
        }

        return '<div class="lsx-strip">' +
                '<span class="lsx-pill lsx-pill-low">⚠️ ' + productLow + ' low-stock product' + (productLow !== 1 ? 's' : '') + '</span>' +
                '<span class="lsx-pill lsx-pill-out">📭 ' + productOut + ' out of stock</span>' +
                '<span class="lsx-pill lsx-pill-batch">📦 ' + batchCount + ' batch' + (batchCount !== 1 ? 'es' : '') + ' need attention</span>' +
                cachedPill +
            '</div>' +
            '<div class="lsx-grid">' +
                '<section class="lsx-panel">' +
                    '<h3 class="lsx-panel-title">📦 Batch Level</h3>' +
                    renderSection('⚠️ Low Stock Batches', bl.low_stock, batchRow, 'low') +
                    renderSection('📭 Out of Stock Batches', bl.out_of_stock, batchRow, 'out') +
                '</section>' +
                '<section class="lsx-panel">' +
                    '<h3 class="lsx-panel-title">📦 Product Level</h3>' +
                    renderSection('⚠️ Low Stock Products', pl.low_stock, productRow, 'low') +
                    renderSection('📭 Out of Stock Products', pl.out_of_stock, productRow, 'out') +
                '</section>' +
            '</div>';
    }

    function renderError(message) {
        return '<div class="lsx-state lsx-state-err">' +
            '<div class="lsx-state-icon">⚠️</div>' +
            '<p class="lsx-state-title">Could not load low stock data</p>' +
            '<p class="lsx-sub">' + escapeHtml(message || '') + '</p>' +
            '<button type="button" class="lsx-retry" data-lsx-refresh>🔄 Retry</button>' +
        '</div>';
    }

    function paint() {
        const body = document.getElementById('lowStockSplitBody');
        const subtitle = document.getElementById('lowStockSplitSubtitle');
        if (!body || !state.data) return;

        body.innerHTML = renderSplit(state.data, state.fromCache);

        if (subtitle) {
            const catLabel = state.category === 'all' ? 'All products' : state.category;
            const threshold = state.data.threshold !== undefined ? ' · threshold ≤ ' + state.data.threshold : '';
            subtitle.textContent = catLabel + threshold + (state.fromCache ? ' · cached' : '');
        }
    }

    function setSpinning(on) {
        const icon = document.querySelector('#' + state.rootId + ' [data-lsx-refresh] i');
        if (icon) icon.classList.toggle('fa-spin', !!on);
    }

    // ------------------------------------------------------------------
    // Navigation (restored): click / Enter / Space on a row
    // ------------------------------------------------------------------
    function activateRow(row) {
        const page = row.dataset.nav;
        const product = row.dataset.product;
        const batchId = row.dataset.batchId;

        try {
            sessionStorage.setItem('autoOpenProduct', product);
            sessionStorage.setItem('autoOpenBatches', 'true');
            if (batchId) sessionStorage.setItem('autoHighlightBatch', batchId);
            else sessionStorage.removeItem('autoHighlightBatch');
        } catch (e) {
            console.warn('sessionStorage unavailable', e);
        }

        // Same page -> re-open inline, otherwise navigate
        if (normalizePath(window.location.pathname) === normalizePath(page)) {
            if (typeof window.triggerAutoOpenInline === 'function') {
                window.triggerAutoOpenInline();
            } else {
                window.location.reload();
            }
        } else {
            window.location.href = page;
        }
    }

    function bindEvents(root) {
        if (state.bound) return;
        state.bound = true;

        root.addEventListener('click', function (e) {
            if (e.target.closest('[data-lsx-refresh]')) {
                LOW_STOCK_SPLIT.fetchData();
                return;
            }
            const row = e.target.closest('.lsx-row');
            if (row && root.contains(row)) activateRow(row);
        });

        root.addEventListener('keydown', function (e) {
            if (e.key !== 'Enter' && e.key !== ' ') return;
            const row = e.target.closest('.lsx-row');
            if (row && root.contains(row)) {
                e.preventDefault();
                activateRow(row);
            }
        });

        window.addEventListener('online', function () { LOW_STOCK_SPLIT.fetchData(); });
    }

    // ------------------------------------------------------------------
    // Data
    // ------------------------------------------------------------------
    function cacheKey() { return CACHE_PREFIX + state.category; }

    function saveCache(data) {
        try { localStorage.setItem(cacheKey(), JSON.stringify({ t: Date.now(), data: data })); } catch (e) {}
    }
    function loadCache() {
        try {
            const raw = localStorage.getItem(cacheKey());
            return raw ? (JSON.parse(raw).data || null) : null;
        } catch (e) { return null; }
    }

    async function request(category) {
        const url = '/api/low_stock/split?category=' + encodeURIComponent(category || 'all');
        const ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
        const timer = setTimeout(function () { if (ctrl) ctrl.abort(); }, FETCH_TIMEOUT_MS);
        try {
            const res = await fetch(url, { credentials: 'include', signal: ctrl ? ctrl.signal : undefined });
            if (!res.ok) throw new Error('HTTP ' + res.status);
            const json = await res.json();
            if (!json.success) throw new Error(json.error || 'Unknown error');
            return json;
        } finally {
            clearTimeout(timer);
        }
    }

    LOW_STOCK_SPLIT.fetchData = async function () {
        const body = document.getElementById('lowStockSplitBody');
        if (!body || state.loading) return;
        state.loading = true;
        setSpinning(true);

        if (!state.data) body.innerHTML = renderSkeleton();

        try {
            if (!navigator.onLine) throw new Error('You are offline');
            const data = await request(state.category);
            state.data = data;
            state.fromCache = false;
            saveCache(data);
            paint();
        } catch (e) {
            console.warn('Low stock split failed:', e);
            if (!state.data) {
                const cached = loadCache();
                if (cached) state.data = cached;
            }
            if (state.data) {
                state.fromCache = true;
                paint();
            } else {
                body.innerHTML = renderError(e && e.message);
            }
        } finally {
            state.loading = false;
            setSpinning(false);
        }
    };

    LOW_STOCK_SPLIT.refresh = function () { return LOW_STOCK_SPLIT.fetchData(); };

    LOW_STOCK_SPLIT.init = function (opts) {
        opts = opts || {};
        state.rootId = opts.rootId || 'lowStockSplitRoot';
        const root = getRoot();
        if (!root) return Promise.resolve();

        state.category = opts.category || root.dataset.category || 'all';
        injectStyles();
        root.classList.add('lsx-card');
        bindEvents(root);
        return LOW_STOCK_SPLIT.fetchData();
    };

    window.LowStockSplit = LOW_STOCK_SPLIT;
})();