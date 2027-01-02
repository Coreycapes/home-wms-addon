/* Home WMS v0.2.0 — Mobile-first Material You Frontend (Ingress-safe relative paths) */
(() => {
  const state = {
    zones: [],
    zoneTree: [],
    sources: [],
    recipesBrief: [],
    allItems: [],
    currentFilter: "",
    currentZoneId: "",
    searchQuery: "",
    recipeBooks: [],
    currentBookId: "",
    recipeFilter: "",
    recipeSearch: "",
    lastUndoId: null,
    toastTimer: null,
    qrScanner: null,
    upcScanner: null,
    receiptData: null,
    receiptFiles: [],
    productFile: null,
  };

  // Detect QR landing route (/c/CODE or /b/CODE) cleanly
  function detectBaseAndLanding() {
    const path = window.location.pathname;
    const match = path.match(/^(.*)\/([cb])\/([A-Za-z0-9]+)\/?$/);
    if (match) {
      const prefix = match[1].replace(/\/$/, "");
      return { apiBase: `${prefix}/`, landingType: match[2], landingCode: match[3].toUpperCase() };
    }
    if (/^\/api\/hassio_ingress\/[^/]+$/.test(path)) {
      return { apiBase: `${path}/`, landingType: null, landingCode: null };
    }
    const base = path.endsWith("/") ? path : path.replace(/[^/]*$/, "");
    return { apiBase: base || "/", landingType: null, landingCode: null };
  }

  const routeInfo = detectBaseAndLanding();

  function apiUrl(rel) {
    return routeInfo.apiBase + rel.replace(/^\//, "");
  }

  async function apiFetch(rel, options = {}) {
    const res = await fetch(apiUrl(rel), options);
    let data = null;
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) {
      data = await res.json();
    }
    if (!res.ok) {
      const detail = (data && (data.detail || data.message)) || `HTTP ${res.status}`;
      throw new Error(detail);
    }
    return data;
  }

  function esc(str) {
    const div = document.createElement("div");
    div.textContent = str == null ? "" : String(str);
    return div.innerHTML;
  }

  function jsEsc(str) {
    return esc(str).replace(/'/g, "&#39;");
  }

  // Delegated click handler for safe data-* actions (no inline JS string escaping / apostrophe bugs)
  document.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-action]");
    if (!btn) return;
    const act = btn.dataset.action;
    if (act === "show-bin-label") {
      window._showBinLabel(Number(btn.dataset.zoneId), btn.dataset.name || "", btn.dataset.code || "");
    } else if (act === "delete-zone") {
      window._deleteZone(Number(btn.dataset.zoneId), btn.dataset.name || "");
    } else if (act === "show-lot-label") {
      window._showLotLabel(Number(btn.dataset.lotId), btn.dataset.title || "", btn.dataset.code || "");
    } else if (act === "jump-create-item") {
      window._jumpToCreateItem(btn.dataset.name || "");
    } else if (act === "add-missing") {
      window._addMissing(btn.dataset.name || "");
    } else if (act === "remove-receipt-page") {
      const idx = Number(btn.dataset.idx);
      if (Number.isInteger(idx) && idx >= 0 && idx < state.receiptFiles.length) {
        state.receiptFiles.splice(idx, 1);
        renderReceiptPhotoQueue();
      }
    } else if (act === "clear-receipt-pages") {
      state.receiptFiles = [];
      renderReceiptPhotoQueue();
    }
  });

  // Debounce helper for search inputs
  function debounce(fn, ms = 200) {
    let t = null;
    return (...args) => {
      clearTimeout(t);
      t = setTimeout(() => fn(...args), ms);
    };
  }

  function sizeBadge(size) {
    return size ? `<span class="size-tag">${esc(size)}</span>` : "";
  }

  function numOrDefault(id, fallback) {
    const el = document.getElementById(id);
    if (!el) return fallback;
    const raw = String(el.value ?? "").trim();
    if (raw === "") return fallback;
    const n = Number(raw);
    return Number.isFinite(n) ? n : fallback;
  }

  function todayIsoLocal() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }

  function safeRecipeHref(raw) {
    const url = (raw || "").trim();
    if (!url) return "";
    // Block unsafe schemes; allow http(s) and app deep links like recipekeeper://
    if (/^(javascript|data|vbscript):/i.test(url)) return "";
    if (/^[a-z][a-z0-9+.-]*:\/\//i.test(url)) return url;
    return `https://${url}`;
  }

  function isHomemadeSource(name) {
    if (!name) return false;
    const low = name.trim().toLowerCase();
    if (low === "homemade") return true;
    const match = state.sources.find((s) => s.name.toLowerCase() === low);
    return Boolean(match && match.is_homemade);
  }

  function updateManualSourceUI() {
    const sel = document.getElementById("mi-source");
    const customInput = document.getElementById("mi-source-custom");
    const dateLabel = document.getElementById("mi-date-label");
    const dateInput = document.getElementById("mi-expiry");
    const recipeBox = document.getElementById("mi-recipe-box");
    if (!sel) return;

    const isCustom = sel.value === "__custom__";
    if (customInput) customInput.classList.toggle("hidden", !isCustom);
    const activeName = isCustom ? (customInput ? customInput.value : "") : sel.value;
    const homemade = isHomemadeSource(activeName);

    if (dateLabel) dateLabel.textContent = homemade ? "Date Made" : "Expiry Date";
    if (dateInput && homemade && !dateInput.value) {
      dateInput.value = todayIsoLocal();
    }
    if (recipeBox) recipeBox.classList.toggle("homemade-active", homemade);
  }

  async function loadSources() {
    try {
      const data = await apiFetch("api/sources");
      state.sources = data.sources || [];

      const sel = document.getElementById("mi-source");
      if (sel) {
        const prev = sel.value;
        sel.innerHTML = `<option value="">Select store / source…</option>` +
          state.sources.map((s) => `<option value="${esc(s.name)}">${esc(s.name)}</option>`).join("") +
          `<option value="__custom__">+ Add new store / source…</option>`;
        if (prev) sel.value = prev;
      }

      const listEl = document.getElementById("sources-list");
      if (listEl) {
        listEl.innerHTML = `<div class="source-chip-row">` + state.sources.map((s) => `
          <span class="source-pill">
            ${s.is_homemade ? "🏠 " : ""}${esc(s.name)}
            ${s.is_homemade ? "" : `<button type="button" title="Remove ${esc(s.name)}" onclick="window._deleteSource(${s.id})">×</button>`}
          </span>`).join("") + `</div>`;
      }
      updateManualSourceUI();
    } catch (e) {}
  }

  window._deleteSource = async (id) => {
    try {
      await apiFetch(`api/sources/${id}`, { method: "DELETE" });
      showToast("Source removed.");
      loadSources();
    } catch (e) {
      showToast(e.message);
    }
  };

  async function loadRecipesBrief() {
    try {
      const data = await apiFetch("api/recipes");
      state.recipesBrief = data.recipes || [];
      const fillSelect = (el) => {
        if (!el) return;
        const prev = el.value;
        el.innerHTML = `<option value="">None / External link below</option>` +
          state.recipesBrief.map((r) => `<option value="${r.id}">${esc(r.title)}</option>`).join("");
        if (prev) el.value = prev;
      };
      fillSelect(document.getElementById("lo-recipe-id"));
      fillSelect(document.getElementById("mi-recipe-id"));
    } catch (e) {}
  }

  function showToast(msg, undoActionId = null) {
    const toast = document.getElementById("toast");
    const msgEl = document.getElementById("toast-msg");
    const undoBtn = document.getElementById("toast-undo");
    msgEl.textContent = msg;
    state.lastUndoId = undoActionId;
    if (undoActionId) {
      undoBtn.classList.remove("hidden");
    } else {
      undoBtn.classList.add("hidden");
    }
    toast.classList.remove("hidden");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => toast.classList.add("hidden"), undoActionId ? 6500 : 3500);
  }

  document.getElementById("toast-undo").addEventListener("click", async () => {
    if (!state.lastUndoId) return;
    try {
      const res = await apiFetch(`api/actions/${state.lastUndoId}/undo`, { method: "POST" });
      showToast(res.message || "Action undone.");
      if (res.code) renderScanDetail(res);
      refreshAll();
    } catch (e) {
      showToast(`Undo failed: ${e.message}`);
    }
  });

  // Modal helpers
  function openModal(title, html) {
    document.getElementById("modal-title").textContent = title;
    document.getElementById("modal-body").innerHTML = html;
    document.getElementById("modal-backdrop").classList.remove("hidden");
  }
  function closeModal() {
    document.getElementById("modal-backdrop").classList.add("hidden");
  }
  document.getElementById("modal-close").addEventListener("click", closeModal);
  document.getElementById("modal-backdrop").addEventListener("click", (e) => {
    if (e.target.id === "modal-backdrop") closeModal();
  });

  // Navigation
  function switchTab(tabName) {
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    document.querySelectorAll(".nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabName);
    });
    const target = document.getElementById(`tab-${tabName}`);
    if (target) target.classList.add("active");
    if (tabName !== "scan") stopScanner("qr");
    if (tabName !== "add") stopScanner("upc");
    if (tabName === "pantry") loadPantry();
    if (tabName === "recipes") loadRecipesTab();
    if (tabName === "grocery") loadGrocery();
    if (tabName === "settings") { loadZones(); loadSettings(); }
  }
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  function switchAddMode(mode) {
    document.querySelectorAll(".mode-btn").forEach((b) => b.classList.toggle("active", b.dataset.addMode === mode));
    document.querySelectorAll(".add-card").forEach((c) => c.classList.toggle("active", c.id === `mode-${mode}`));
    if (mode !== "upc") stopScanner("upc");
  }
  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchAddMode(btn.dataset.addMode));
  });

  function jumpToCreateItem(prefillName = "") {
    switchTab("add");
    switchAddMode("manual");
    const nameInput = document.getElementById("mi-name");
    if (nameInput) {
      nameInput.value = prefillName;
      nameInput.focus();
      updateMatchBox("mi-matches", prefillName, { onSelect: openExistingFromAdd, hideCreateSelf: true });
    }
  }
  window._jumpToCreateItem = jumpToCreateItem;

  // Reusable Search-or-Create helper
  function findLocalItemMatches(query) {
    const q = (query || "").trim().toLowerCase();
    if (!q) return [];
    return state.allItems.filter((i) =>
      (i.name || "").toLowerCase().includes(q) ||
      (i.package_size || "").toLowerCase().includes(q) ||
      (i.barcode || "").toLowerCase().includes(q) ||
      (i.zone_name || "").toLowerCase().includes(q)
    ).slice(0, 6);
  }

  function renderItemMatches(query, container, opts = {}) {
    const q = (query || "").trim();
    if (!q) {
      container.classList.add("hidden");
      container.innerHTML = "";
      return;
    }
    const matches = findLocalItemMatches(q);
    container.innerHTML = "";

    for (const item of matches) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "match-item";
      btn.innerHTML = `
        <div>
          <strong>${esc(item.name)}</strong>${sizeBadge(item.package_size)}
          <div class="muted">${esc(item.zone_name || item.category)} · ${item.total_qty} ${esc(item.unit)}</div>
        </div>
        <span class="badge b-gray">${esc(opts.actionLabel || "Open")}</span>`;
      btn.addEventListener("click", () => opts.onSelect(item));
      container.appendChild(btn);
    }

    if (opts.extraCreateButtons) {
      for (const extra of opts.extraCreateButtons(q)) {
        const cb = document.createElement("button");
        cb.type = "button";
        cb.className = "match-create";
        cb.textContent = extra.label;
        cb.addEventListener("click", extra.onClick);
        container.appendChild(cb);
      }
    } else if (!opts.hideCreateSelf) {
      const cb = document.createElement("button");
      cb.type = "button";
      cb.className = "match-create";
      cb.textContent = matches.length
        ? `Not what you want? + Create "${q}" as a new item`
        : `+ Create "${q}" as a new item`;
      cb.addEventListener("click", () => {
        if (opts.onCreate) opts.onCreate(q);
        else jumpToCreateItem(q);
      });
      container.appendChild(cb);
    }

    if (container.children.length > 0) {
      container.classList.remove("hidden");
    } else {
      container.classList.add("hidden");
    }
  }

  function updateMatchBox(id, query, opts = {}) {
    const el = document.getElementById(id);
    if (el) renderItemMatches(query, el, opts);
  }

  function openExistingFromAdd(item) {
    document.getElementById("mi-matches").classList.add("hidden");
    document.getElementById("lo-matches").classList.add("hidden");
    window._openItemDetail(item.id);
  }

  // Zones loading & dropdown population
  async function loadZones() {
    try {
      const data = await apiFetch("api/zones");
      state.zones = data.zones || [];
      state.zoneTree = data.tree || [];

      const populateSelect = (el, placeholder, keepValue = true) => {
        if (!el) return;
        const prev = keepValue ? el.value : "";
        el.innerHTML = `<option value="">${esc(placeholder)}</option>`;
        for (const z of state.zones) {
          const opt = document.createElement("option");
          opt.value = z.id;
          opt.textContent = z.full_path || z.name;
          el.appendChild(opt);
        }
        if (prev) el.value = prev;
      };
      populateSelect(document.getElementById("pantry-zone-select"), "All Zones");
      populateSelect(document.getElementById("lo-zone"), "Auto (Fridge/Freezer)");
      populateSelect(document.getElementById("mi-zone"), "Select zone…");
      populateSelect(document.getElementById("zone-parent"), "Top-level Zone");

      const treeEl = document.getElementById("zones-tree");
      if (treeEl) {
        const renderNode = (node, isChild = false) => {
          let html = `
            <div class="zone-row ${isChild ? "child" : ""}">
              <div>
                <strong>${esc(node.name)}</strong>
                <div class="muted">${node.active_lot_count} lot(s) · Code: <code>${esc(node.short_code)}</code></div>
              </div>
              <div class="row-actions">
                <button class="btn btn-outline btn-sm" style="width:auto;" data-action="show-bin-label" data-zone-id="${node.id}" data-name="${esc(node.name)}" data-code="${esc(node.short_code)}">Bin QR</button>
                <button class="btn btn-red btn-sm" data-action="delete-zone" data-zone-id="${node.id}" data-name="${esc(node.name)}">Delete</button>
              </div>
            </div>`;
          for (const ch of node.children || []) html += renderNode(ch, true);
          return html;
        };
        treeEl.innerHTML = state.zoneTree.map((n) => renderNode(n, false)).join("") || `<p class="muted">No zones yet.</p>`;
      }
    } catch (e) {
      showToast(`Could not load zones: ${e.message}`);
    }
  }

  async function refreshAllItemsCache() {
    try {
      const data = await apiFetch("api/items");
      state.allItems = data.items || [];
    } catch (e) {}
  }

  window._deleteZone = async (zoneId, name) => {
    if (!confirm(`Delete "${name}"? Items inside will stay in your pantry (unassigned), and any sub-bins will move to top-level.`)) return;
    try {
      await apiFetch(`api/zones/${zoneId}`, { method: "DELETE" });
      if (String(state.currentZoneId) === String(zoneId)) {
        state.currentZoneId = "";
      }
      showToast(`Deleted "${name}".`);
      await Promise.all([loadZones(), loadPantry()]);
    } catch (e) {
      showToast(`Delete failed: ${e.message}`);
    }
  };

  window._showBinLabel = (zoneId, name, code) => {
    const imgUrl = apiUrl(`api/labels/bin/${zoneId}.png?t=${Date.now()}`);
    openModal(
      `Bin QR: ${name}`,
      `<p class="muted">Stick this 14×40 mm label on the bin or shelf. Scanning lists everything inside.</p>
       <img src="${imgUrl}" class="label-preview" alt="Bin QR Label">
       <div class="row-actions" style="justify-content:center;margin-top:12px;">
         <a class="btn btn-teal" href="${imgUrl}" download="bin-${esc(code)}.png">Download PNG</a>
         <button class="btn btn-outline" style="width:auto;" onclick="window._openScanCode('${esc(code)}')">Open Bin View</button>
       </div>`
    );
  };

  window._showLotLabel = async (lotId, title, code) => {
    const imgUrl = apiUrl(`api/labels/lot/${lotId}.png?t=${Date.now()}`);
    openModal(
      `QR Label: ${title}`,
      `<p class="muted">14×40 mm @ 203 DPI · Short code: <strong>${esc(code)}</strong></p>
       <img src="${imgUrl}" class="label-preview" alt="QR Label">
       <p id="qr-target-url" class="muted" style="text-align:center;font-size:12px;word-break:break-all;margin-top:4px;"></p>
       <div class="row-actions" style="justify-content:center;margin-top:12px;">
         <a class="btn btn-outline" style="width:auto;" href="${imgUrl}" download="label-${esc(code)}.png">Download PNG</a>
         <button class="btn btn-teal" onclick="window._printLot(${lotId})">Print</button>
       </div>`
    );
    try {
      const info = await apiFetch(`api/labels/lot/${lotId}/info`);
      const targetEl = document.getElementById("qr-target-url");
      if (targetEl && info && info.qr_url) {
        targetEl.innerHTML = `Scans to: <a href="${esc(info.qr_url)}" target="_blank" rel="noopener noreferrer" style="color:var(--teal);">${esc(info.qr_url)}</a>`;
      }
    } catch (e) {}
  };

  window._printLot = async (lotId) => {
    try {
      const res = await apiFetch(`api/labels/lot/${lotId}/print`, { method: "POST" });
      showToast(res.message || "Print job sent.");
    } catch (e) {
      showToast(e.message);
    }
  };

  window._openScanCode = async (code) => {
    closeModal();
    switchTab("scan");
    document.getElementById("scan-code-input").value = code;
    document.getElementById("scan-matches").classList.add("hidden");
    await performScan(code);
  };

  // Dashboard & Pantry
  async function loadPantry() {
    try {
      const dash = await apiFetch("api/dashboard");
      document.getElementById("sum-total").textContent = dash.total_items;
      document.getElementById("sum-low").textContent = dash.low_stock_count;
      document.getElementById("sum-expiring").textContent = dash.expiring_soon_count;
      document.getElementById("sum-opened").textContent = dash.opened_count;

      const params = new URLSearchParams();
      if (state.searchQuery) params.set("q", state.searchQuery);
      if (state.currentZoneId) params.set("zone_id", state.currentZoneId);
      if (state.currentFilter) params.set("filter", state.currentFilter);

      const data = await apiFetch(`api/items?${params.toString()}`);
      if (!state.searchQuery && !state.currentZoneId && !state.currentFilter) {
        state.allItems = data.items || [];
      }
      const list = document.getElementById("items-list");
      const promptEl = document.getElementById("pantry-create-prompt");

      if (!data.items.length) {
        list.innerHTML = `<div class="empty-state"><strong>No items found</strong><p class="mt-6">${state.searchQuery ? `Nothing matched "${esc(state.searchQuery)}".` : `Tap <strong>Snap</strong> below to add groceries, leftovers, or household supplies.`}</p></div>`;
      } else {
        list.innerHTML = data.items.map((item) => {
          const barClass = item.is_low ? (item.total_qty <= 0 ? "bf-red" : "bf-amber") : "bf-green";
          const badges = [];
          if (item.is_low) badges.push(`<span class="badge b-red">Low</span>`);
          if (item.days_left !== null) {
            if (item.days_left < 0) badges.push(`<span class="badge b-red">Expired</span>`);
            else if (item.days_left <= 3) badges.push(`<span class="badge b-amber">${item.days_left}d left</span>`);
            else if (item.days_left <= 7) badges.push(`<span class="badge b-gray">${item.days_left}d</span>`);
          }
          if (item.opened_qty > 0) {
            badges.push(`<span class="badge b-amber">${item.opened_qty} Opened</span>`);
            if (item.sealed_qty > 0) {
              badges.push(`<span class="badge b-green">${item.sealed_qty} Sealed</span>`);
            }
          } else if (item.sealed_qty > 0 && !badges.length) {
            badges.push(`<span class="badge b-green">${item.sealed_qty} Sealed</span>`);
          }
          if (item.leftover_count > 0) badges.push(`<span class="badge b-gray">Leftover</span>`);
          if (item.latest_date_made && isHomemadeSource(item.preferred_store || "")) {
            badges.push(`<span class="badge b-teal" style="background:var(--teal-soft);color:var(--teal);">Made ${esc(item.latest_date_made.slice(0, 10))}</span>`);
          }
          if (item.recipe_id || item.recipe_url) badges.push(`<span class="badge b-blue">Recipe</span>`);
          const priceText = item.latest_price ? ` · $${Number(item.latest_price.price).toFixed(2)}` : "";
          const srcText = item.preferred_store ? ` · ${esc(item.preferred_store)}` : "";
          return `
            <div class="item-card" onclick="window._openItemDetail(${item.id})">
              <div class="item-top">
                <div>
                  <div class="item-title">${esc(item.name)}${sizeBadge(item.package_size)}</div>
                  <div class="item-meta">${esc(item.zone_name || item.category)}${srcText} · ${item.total_qty} ${esc(item.unit)} (par ${item.par_level})${priceText}</div>
                </div>
                <div class="badges">${badges.join("") || `<span class="badge b-green">Stocked</span>`}</div>
              </div>
              <div class="bar-track"><div class="bar-fill ${barClass}" style="width:${Math.max(4, item.stock_pct)}%;"></div></div>
            </div>`;
        }).join("");
      }

      if (state.searchQuery) {
        promptEl.innerHTML = `<button type="button" class="create-banner-btn" id="pantry-create-btn">+ Create "${esc(state.searchQuery)}" as a new item</button>`;
        document.getElementById("pantry-create-btn").addEventListener("click", () => jumpToCreateItem(state.searchQuery));
      } else {
        promptEl.innerHTML = "";
      }
    } catch (e) {
      showToast(`Failed to load pantry: ${e.message}`);
    }
  }

  const debouncedLoadPantry = debounce(() => loadPantry(), 200);
  document.getElementById("pantry-search").addEventListener("input", (e) => {
    state.searchQuery = e.target.value.trim();
    debouncedLoadPantry();
  });
  document.getElementById("pantry-zone-select").addEventListener("change", (e) => {
    state.currentZoneId = e.target.value;
    loadPantry();
  });
  document.querySelectorAll("#filter-chips .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      state.currentFilter = chip.dataset.filter;
      document.querySelectorAll("#filter-chips .chip").forEach((c) => c.classList.toggle("active", c === chip));
      loadPantry();
    });
  });
  document.querySelectorAll(".sum-card").forEach((card) => {
    card.addEventListener("click", () => {
      const f = card.dataset.quickFilter === "all" ? "" : card.dataset.quickFilter;
      state.currentFilter = f;
      document.querySelectorAll("#filter-chips .chip").forEach((c) => c.classList.toggle("active", c.dataset.filter === f));
      loadPantry();
    });
  });

  // Item Detail Modal (Lots, Edit, Label Preview, Price History, Delete)
  window._openItemDetail = async (itemId) => {
    try {
      const item = await apiFetch(`api/items/${itemId}`);
      const fullLabel = item.package_size ? `${item.name} (${item.package_size})` : item.name;
      const allLots = item.lots || [];
      const openedLots = allLots.filter((l) => l.status === "opened");
      const sealedLots = allLots.filter((l) => l.status !== "opened");

      const renderLotRow = (l, isOpened) => {
        const qtyNum = Number(l.quantity || 0);
        const canSplitOpen = !isOpened && qtyNum > 1;
        const metaParts = [];
        if (isOpened) {
          if (l.opened_at) metaParts.push(`Opened ${esc(l.opened_at.slice(0, 10))}`);
        } else if (l.date_made) {
          metaParts.push(`Made ${esc(l.date_made.slice(0, 10))}`);
        }
        if (l.effective_expiry) metaParts.push(`Exp ${esc(l.effective_expiry.slice(0, 10))}`);
        if (l.notes) metaParts.push(esc(l.notes));
        const statusPill = isOpened
          ? `<span class="badge b-amber">Opened</span>`
          : `<span class="badge b-green">Sealed</span>`;
        const openBtn = isOpened
          ? ""
          : `<button class="btn btn-amber btn-sm" onclick="window._quickLotAction('${esc(l.short_code)}','open',${item.id},${canSplitOpen})">${canSplitOpen ? "Open 1" : "Open"}</button>`;
        return `
          <div class="zone-row ${isOpened ? "lot-row-opened" : "lot-row-sealed"}">
            <div>
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <strong>${l.quantity} ${esc(item.unit)}</strong>
                ${statusPill}
                <code>${esc(l.short_code)}</code>
              </div>
              <div class="muted mt-4" style="font-size:12px;">${metaParts.join(" · ") || (isOpened ? "Currently open" : "Unopened")}</div>
            </div>
            <div class="row-actions">
              <button class="btn btn-outline btn-sm" style="width:auto;" data-action="show-lot-label" data-lot-id="${l.id}" data-title="${esc(fullLabel)}" data-code="${esc(l.short_code)}">QR</button>
              ${openBtn}
              <button class="btn btn-green btn-sm" onclick="window._quickLotAction('${esc(l.short_code)}','consume',${item.id})">-1</button>
            </div>
          </div>`;
      };

      let lotsHtml = "";
      if (!allLots.length) {
        lotsHtml = `<p class="muted">No active stock lots. Out of stock!</p>`;
      } else {
        if (openedLots.length) {
          lotsHtml += `<div class="lot-section-head lot-head-opened"><span>Opened</span><span class="muted">${item.opened_qty ?? openedLots.length} ${esc(item.unit)}</span></div>`;
          lotsHtml += openedLots.map((l) => renderLotRow(l, true)).join("");
        }
        if (sealedLots.length) {
          lotsHtml += `<div class="lot-section-head lot-head-sealed"><span>Unopened / Sealed</span><span class="muted">${item.sealed_qty ?? sealedLots.length} ${esc(item.unit)}</span></div>`;
          lotsHtml += sealedLots.map((l) => renderLotRow(l, false)).join("");
        }
      }

      const prices = item.price_history || [];
      const priceHtml = prices.length
        ? `<table class="price-table"><thead><tr><th>Date</th><th>Store</th><th>Price</th><th>Unit</th></tr></thead><tbody>` +
          prices.map((p) => `<tr><td>${esc(p.purchased_at)}</td><td>${esc(p.store || "—")}</td><td>$${Number(p.price).toFixed(2)}</td><td>$${Number(p.unit_price ?? p.price).toFixed(2)}</td></tr>`).join("") +
          `</tbody></table>`
        : `<p class="muted mt-6">No prices logged yet — add a receipt or price to track inflation &amp; compare stores.</p>`;

      const zoneOpts = state.zones.map((z) =>
        `<option value="${z.id}" ${z.id === item.zone_id ? "selected" : ""}>${esc(z.full_path || z.name)}</option>`
      ).join("");
      const sourceOpts = state.sources.map((s) =>
        `<option value="${esc(s.name)}" ${(item.preferred_store || "").toLowerCase() === s.name.toLowerCase() ? "selected" : ""}>${esc(s.name)}</option>`
      ).join("");
      const recipeOpts = state.recipesBrief.map((r) =>
        `<option value="${r.id}" ${item.recipe_id === r.id ? "selected" : ""}>${esc(r.title)}</option>`
      ).join("");

      const safeUrl = safeRecipeHref(item.recipe_url);
      let recipeBanner = "";
      if (item.recipe_id) {
        recipeBanner = `<button class="btn btn-outline btn-sm mt-8" style="width:auto;" onclick="window._openRecipeDetail(${item.recipe_id})">📖 ${esc(item.recipe_title || "Open Built-in Recipe")}</button>`;
      }
      if (safeUrl) {
        recipeBanner += ` <a class="btn btn-teal btn-sm mt-8 recipe-link-btn" href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">↗ ${esc(item.recipe_title || "Open Recipe Link")}</a>`;
      }

      openModal(
        fullLabel,
        `<div class="badges" style="justify-content:flex-start;margin-bottom:10px;">
           <span class="badge b-gray">${esc(item.zone_name || item.category)}</span>
           ${item.preferred_store ? `<span class="badge b-gray">${esc(item.preferred_store)}</span>` : ""}
           ${item.package_size ? `<span class="badge b-blue">Size: ${esc(item.package_size)}</span>` : ""}
           <span class="badge b-gray">Unit: ${esc(item.unit)} · Par: ${item.par_level} · Buy: ${item.restock_qty}</span>
           ${item.open_shelf_life_days ? `<span class="badge b-blue">Good ${item.open_shelf_life_days}d after opening</span>` : ""}
           ${item.barcode ? `<span class="badge b-gray">UPC: ${esc(item.barcode)}</span>` : ""}
         </div>
         ${recipeBanner ? `<div class="row-actions" style="margin-bottom:10px;">${recipeBanner}</div>` : ""}
         ${lotsHtml}
         <div class="search-row mt-12">
           <input type="number" id="modal-add-qty" value="1" step="any" min="0" inputmode="decimal" style="max-width:96px;" aria-label="Quantity to add">
           <button class="btn btn-teal btn-sm" onclick="window._quickRestockLot(${item.id})">+ Add Stock</button>
           <button class="btn btn-outline btn-sm" style="width:auto;" onclick="document.getElementById('edit-item-form').classList.toggle('hidden')">Edit</button>
           <button class="btn btn-red btn-sm" onclick="window._deleteItem(${item.id})">Delete</button>
         </div>
         <form id="edit-item-form" class="form-stack hidden mt-12">
           <label>Name
             <input type="text" id="ei-name" value="${esc(item.name)}" required>
           </label>
           <div class="two-col">
             <label>Size
               <input type="text" id="ei-size" list="size-presets" value="${esc(item.package_size || "")}" placeholder="e.g., 1L, 500ml">
             </label>
             <label>Unit
               <input type="text" id="ei-unit" list="unit-presets" value="${esc(item.unit || "each")}">
             </label>
           </div>
           <div class="two-col">
             <label>Par Level
               <input type="number" id="ei-par" step="any" min="0" inputmode="decimal" value="${item.par_level}">
             </label>
             <label>Restock Qty (0 = off)
               <input type="number" id="ei-restock" step="any" min="0" inputmode="decimal" value="${item.restock_qty}">
             </label>
           </div>
           <div class="two-col">
             <label>Where it came from
               <select id="ei-source"><option value="">None</option>${sourceOpts}</select>
             </label>
             <label>Zone / Bin
               <select id="ei-zone"><option value="">No zone</option>${zoneOpts}</select>
             </label>
           </div>
           <div class="two-col">
             <label>Days After Opening
               <input type="number" id="ei-open-days" min="1" value="${item.open_shelf_life_days || ""}">
             </label>
             <label>UPC Barcode
               <input type="text" id="ei-barcode" value="${esc(item.barcode || "")}">
             </label>
           </div>
           <label>Built-in Recipe Link
             <select id="ei-recipe-id"><option value="">None</option>${recipeOpts}</select>
           </label>
           <div class="two-col">
             <label>Recipe Name
               <input type="text" id="ei-recipe-title" value="${esc(item.recipe_title || "")}" placeholder="Optional">
             </label>
             <label>Recipe Keeper / Web Link
               <input type="text" id="ei-recipe-url" value="${esc(item.recipe_url || "")}" placeholder="https://… or recipekeeper://…">
             </label>
           </div>
           <button type="submit" class="btn btn-teal">Save Changes</button>
         </form>
         <hr class="divider mt-16">
         <h3>Price History</h3>
         ${priceHtml}`
      );

      document.getElementById("edit-item-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        try {
          const zVal = document.getElementById("ei-zone").value;
          const odVal = document.getElementById("ei-open-days").value;
          const rVal = document.getElementById("ei-recipe-id").value;
          await apiFetch(`api/items/${item.id}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              name: document.getElementById("ei-name").value.trim(),
              package_size: document.getElementById("ei-size").value.trim() || null,
              unit: document.getElementById("ei-unit").value.trim() || "each",
              par_level: numOrDefault("ei-par", 0),
              restock_qty: numOrDefault("ei-restock", 0),
              preferred_store: document.getElementById("ei-source").value || null,
              zone_id: zVal ? Number(zVal) : null,
              open_shelf_life_days: odVal ? Number(odVal) : null,
              barcode: document.getElementById("ei-barcode").value.trim() || null,
              recipe_id: rVal ? Number(rVal) : null,
              recipe_title: document.getElementById("ei-recipe-title").value.trim() || null,
              recipe_url: document.getElementById("ei-recipe-url").value.trim() || null,
            }),
          });
          showToast("Item updated!");
          await loadPantry();
          window._openItemDetail(item.id);
        } catch (err) {
          showToast(err.message);
        }
      });
    } catch (e) {
      showToast(e.message);
    }
  };

  window._quickLotAction = async (code, action, itemId, splitOne = false) => {
    try {
      const opts = action === "open" && splitOne
        ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ split_one: true }) }
        : { method: "POST" };
      const res = await apiFetch(`api/scan/${code}/${action}`, opts);
      showToast(res.message, res.action_id);
      await loadPantry();
      window._openItemDetail(itemId);
    } catch (e) {
      showToast(e.message);
    }
  };

  window._quickRestockLot = async (itemId) => {
    try {
      const qty = numOrDefault("modal-add-qty", 1);
      await apiFetch(`api/items/${itemId}/lots`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ quantity: qty }),
      });
      showToast(`Added +${qty} stock!`);
      await loadPantry();
      window._openItemDetail(itemId);
    } catch (e) {
      showToast(e.message);
    }
  };

  window._deleteItem = async (itemId) => {
    if (!confirm("Delete this item and its lots?")) return;
    await apiFetch(`api/items/${itemId}`, { method: "DELETE" });
    closeModal();
    showToast("Item deleted.");
    loadPantry();
  };

  // Leftover form + Search-or-Create suggestions
  const loDateEl = document.getElementById("lo-date-made");
  if (loDateEl && !loDateEl.value) loDateEl.value = todayIsoLocal();

  document.getElementById("lo-name").addEventListener("input", (e) => {
    updateMatchBox("lo-matches", e.target.value, {
      actionLabel: "Existing",
      onSelect: openExistingFromAdd,
      hideCreateSelf: true,
    });
  });
  document.getElementById("lo-storage").addEventListener("change", (e) => {
    document.getElementById("lo-days").value = e.target.value === "freezer" ? 90 : 4;
  });
  document.getElementById("leftover-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const rId = document.getElementById("lo-recipe-id").value;
      const res = await apiFetch("api/leftovers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: document.getElementById("lo-name").value.trim(),
          package_size: document.getElementById("lo-size").value.trim() || null,
          quantity: numOrDefault("lo-qty", 1),
          unit: "each",
          storage: document.getElementById("lo-storage").value,
          date_made: document.getElementById("lo-date-made").value || todayIsoLocal(),
          shelf_life_days: numOrDefault("lo-days", 4),
          zone_id: document.getElementById("lo-zone").value ? Number(document.getElementById("lo-zone").value) : null,
          recipe_id: rId ? Number(rId) : null,
          recipe_title: document.getElementById("lo-recipe-title").value.trim() || null,
          recipe_url: document.getElementById("lo-recipe-url").value.trim() || null,
        }),
      });
      document.getElementById("lo-name").value = "";
      document.getElementById("lo-size").value = "";
      document.getElementById("lo-qty").value = "1";
      document.getElementById("lo-recipe-id").value = "";
      document.getElementById("lo-recipe-title").value = "";
      document.getElementById("lo-recipe-url").value = "";
      document.getElementById("lo-date-made").value = todayIsoLocal();
      document.getElementById("lo-matches").classList.add("hidden");
      await loadPantry();
      window._showLotLabel(res.lot.id, res.name, res.lot.short_code);
    } catch (err) {
      showToast(err.message);
    }
  });

  // Manual Item Form + Dynamic Source/Homemade "Date Made" + Search-or-Create
  document.getElementById("mi-source")?.addEventListener("change", updateManualSourceUI);
  document.getElementById("mi-source-custom")?.addEventListener("input", updateManualSourceUI);

  document.getElementById("mi-name").addEventListener("input", (e) => {
    updateMatchBox("mi-matches", e.target.value, {
      actionLabel: "Open / Restock",
      onSelect: openExistingFromAdd,
      hideCreateSelf: true,
    });
  });
  document.getElementById("manual-item-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const numOrNull = (id) => {
      const v = document.getElementById(id).value;
      return v === "" ? null : Number(v);
    };
    const srcSel = document.getElementById("mi-source").value;
    const chosenSource = (srcSel === "__custom__"
      ? document.getElementById("mi-source-custom").value
      : srcSel).trim() || null;
    const isHm = isHomemadeSource(chosenSource);
    const dateVal = document.getElementById("mi-expiry").value || null;
    const recipeIdVal = document.getElementById("mi-recipe-id").value;

    try {
      const res = await apiFetch("api/items", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: document.getElementById("mi-name").value.trim(),
          package_size: document.getElementById("mi-size").value.trim() || null,
          initial_quantity: numOrDefault("mi-qty", 0),
          unit: document.getElementById("mi-unit").value.trim() || "each",
          zone_id: numOrNull("mi-zone"),
          barcode: document.getElementById("mi-barcode").value.trim() || null,
          par_level: numOrDefault("mi-par", 0),
          restock_qty: numOrDefault("mi-restock", 0),
          expiry_date: isHm ? null : dateVal,
          date_made: isHm ? dateVal : null,
          open_shelf_life_days: numOrNull("mi-open-days"),
          price: numOrNull("mi-price"),
          store: chosenSource,
          preferred_store: chosenSource,
          recipe_id: recipeIdVal ? Number(recipeIdVal) : null,
          recipe_title: document.getElementById("mi-recipe-title").value.trim() || null,
          recipe_url: document.getElementById("mi-recipe-url").value.trim() || null,
        }),
      });
      e.target.reset();
      document.getElementById("mi-unit").value = "each";
      document.getElementById("mi-qty").value = "1";
      document.getElementById("mi-par").value = "1";
      document.getElementById("mi-restock").value = "1";
      document.getElementById("mi-matches").classList.add("hidden");
      await loadSources();
      updateManualSourceUI();
      const label = res.package_size ? `${res.name} (${res.package_size})` : res.name;
      showToast(`Saved ${label}!`);
      if (res.created_lot) {
        window._showLotLabel(res.created_lot.id, label, res.created_lot.short_code);
      }
      await loadPantry();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Hybrid UPC Barcode lookup
  async function lookupUPC(code) {
    const out = document.getElementById("upc-result");
    out.innerHTML = `<p class="muted">Looking up ${esc(code)}…</p>`;
    try {
      const res = await apiFetch(`api/barcode/${encodeURIComponent(code)}`);
      if (res.source === "local" && res.found) {
        const item = res.item;
        const activeLots = res.active_lots || [];
        const firstSealed = activeLots.find((l) => l.status === "sealed");
        const firstActive = activeLots.find((l) => l.status === "opened") || firstSealed;
        out.innerHTML = `
          <div class="zone-row" style="flex-direction:column;align-items:stretch;">
            <div><strong>${esc(item.name)}</strong>${sizeBadge(item.package_size)} <span class="badge b-green">Already in Pantry</span>
              <div class="muted">${res.total_qty} ${esc(item.unit)} · ${esc(item.zone_name)}</div>
            </div>
            <div class="row-actions mt-8">
              <button class="btn btn-teal btn-sm" onclick="window._quickRestockLot(${item.id})">+1 Restock</button>
              ${firstSealed ? `<button class="btn btn-amber btn-sm" onclick="window._quickLotAction('${esc(firstSealed.short_code)}','open',${item.id},${Number(firstSealed.quantity) > 1})">${Number(firstSealed.quantity) > 1 ? "Open 1" : "Mark Opened"}</button>` : ""}
              ${firstActive ? `<button class="btn btn-green btn-sm" onclick="window._quickLotAction('${esc(firstActive.short_code)}','consume',${item.id})">Consumed (-1)</button>` : ""}
            </div>
          </div>`;
      } else if (res.found) {
        out.innerHTML = `
          <div class="zone-row" style="flex-direction:column;align-items:stretch;">
            <div><strong>${esc(res.name)}</strong> <span class="badge b-blue">Open Food Facts</span>
              <div class="muted">${esc(res.quantity_text || "")} · Category: ${esc(res.category)}</div>
            </div>
            <button class="btn btn-teal mt-8" id="add-off-btn">Add to ${esc(res.category)}</button>
          </div>`;
        document.getElementById("add-off-btn").addEventListener("click", async () => {
          const created = await apiFetch("api/items", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              name: res.name,
              package_size: res.quantity_text || null,
              unit: "each",
              category: res.category,
              barcode: res.barcode,
              image_url: res.image_url,
              initial_quantity: 1,
            }),
          });
          showToast(`Added ${created.name}!`);
          loadPantry();
          lookupUPC(res.barcode);
        });
      } else {
        out.innerHTML = `<p class="muted">${esc(res.message || "Barcode not found.")}</p>
          <button type="button" class="create-banner-btn mt-8" onclick="window._jumpToCreateWithBarcode('${esc(code)}')">+ Create item with barcode ${esc(code)}</button>`;
      }
    } catch (e) {
      out.innerHTML = `<p class="muted">Error: ${esc(e.message)}</p>`;
    }
  }
  window._jumpToCreateWithBarcode = (barcode) => {
    switchTab("add");
    switchAddMode("manual");
    document.getElementById("mi-barcode").value = barcode;
    document.getElementById("mi-name").focus();
  };
  document.getElementById("upc-lookup-btn").addEventListener("click", () => {
    const val = document.getElementById("upc-input").value.trim();
    if (val) lookupUPC(val);
  });

  // Camera Scanners + Automatic Native Photo-Scan Fallback (works on plain HTTP & Ingress WebViews!)
  function stopScanner(kind) {
    const ref = kind === "qr" ? state.qrScanner : state.upcScanner;
    if (ref) {
      ref.stop().catch(() => {}).finally(() => {
        if (kind === "qr") state.qrScanner = null;
        else state.upcScanner = null;
      });
    }
    const box = document.getElementById(kind === "qr" ? "qr-camera-box" : "upc-camera-box");
    if (box) box.classList.add("hidden");
  }

  function triggerPhotoScan(kind) {
    const input = document.getElementById(kind === "qr" ? "qr-photo-input" : "upc-photo-input");
    if (input) {
      input.value = "";
      input.click();
    }
  }

  async function decodeBarcodeFile(file, onDecoded) {
    if (!file) return;
    showToast("Scanning photo for barcode/QR…");
    // 1. Try browser-native BarcodeDetector first when supported
    if ("BarcodeDetector" in window) {
      try {
        const bitmap = await createImageBitmap(file);
        const detector = new BarcodeDetector({
          formats: ["qr_code", "ean_13", "ean_8", "upc_a", "upc_e", "code_128", "code_39"],
        });
        const detected = await detector.detect(bitmap);
        if (detected && detected.length && detected[0].rawValue) {
          onDecoded(detected[0].rawValue);
          return;
        }
      } catch (e) {
        // Fall through to server decoder
      }
    }
    // 2. Server-side zxing-cpp decoder (works reliably over HTTP and HA Ingress!)
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await apiFetch("api/scan/decode-image", { method: "POST", body: fd });
      if (res && res.found && res.text) {
        onDecoded(res.text);
      } else {
        showToast((res && res.message) || "No barcode or QR code detected in that photo.");
      }
    } catch (err) {
      showToast(`Photo scan failed: ${err.message}`);
    }
  }

  function startScanner(kind, onDecoded) {
    const box = document.getElementById(kind === "qr" ? "qr-camera-box" : "upc-camera-box");
    const canStream = Boolean(
      window.isSecureContext &&
      navigator.mediaDevices &&
      typeof navigator.mediaDevices.getUserMedia === "function" &&
      typeof Html5Qrcode !== "undefined"
    );
    if (!canStream) {
      showToast("Opening camera photo scanner (live stream requires HTTPS)…");
      triggerPhotoScan(kind);
      return;
    }
    box.classList.remove("hidden");
    const scanner = new Html5Qrcode(box.id);
    if (kind === "qr") state.qrScanner = scanner;
    else state.upcScanner = scanner;
    scanner.start(
      { facingMode: "environment" },
      { fps: 10, qrbox: { width: 220, height: 220 } },
      (decodedText) => {
        stopScanner(kind);
        onDecoded(decodedText);
      },
      () => {}
    ).catch(() => {
      box.classList.add("hidden");
      showToast("Live camera blocked — opening camera photo scanner instead.");
      triggerPhotoScan(kind);
    });
  }

  function handleUpcDecoded(text) {
    document.getElementById("upc-input").value = text;
    lookupUPC(text);
  }

  function handleQrDecoded(text) {
    const m = text.match(/\/([cb])\/([A-Za-z0-9]+)/);
    const code = m ? m[2].toUpperCase() : text.trim().toUpperCase();
    document.getElementById("scan-code-input").value = code;
    performScan(code);
  }

  document.getElementById("upc-camera-btn").addEventListener("click", () => startScanner("upc", handleUpcDecoded));
  document.getElementById("upc-photo-btn")?.addEventListener("click", () => triggerPhotoScan("upc"));
  document.getElementById("upc-photo-input")?.addEventListener("change", (e) => {
    decodeBarcodeFile(e.target.files && e.target.files[0], handleUpcDecoded);
  });

  document.getElementById("qr-camera-btn").addEventListener("click", () => startScanner("qr", handleQrDecoded));
  document.getElementById("qr-photo-btn")?.addEventListener("click", () => triggerPhotoScan("qr"));
  document.getElementById("qr-photo-input")?.addEventListener("change", (e) => {
    decodeBarcodeFile(e.target.files && e.target.files[0], handleQrDecoded);
  });

  // Scan QR resolution + live Search-or-Create
  document.getElementById("scan-code-input").addEventListener("input", (e) => {
    const q = e.target.value.trim();
    updateMatchBox("scan-matches", q, {
      actionLabel: "Select",
      onSelect: (item) => {
        document.getElementById("scan-matches").classList.add("hidden");
        const firstLot = (item.lots || [])[0];
        if (firstLot) {
          performScan(firstLot.short_code);
        } else {
          window._openItemDetail(item.id);
        }
      },
    });
  });

  async function performScan(code) {
    const el = document.getElementById("scan-result");
    el.innerHTML = `<p class="muted">Loading ${esc(code)}…</p>`;
    try {
      const data = await apiFetch(`api/scan/${encodeURIComponent(code)}`);
      renderScanDetail(data);
    } catch (e) {
      el.innerHTML = `<div class="empty-state"><strong>Not Found</strong><p class="mt-6">${esc(e.message)}</p><button type="button" class="create-banner-btn mt-12" data-action="jump-create-item" data-name="${esc(code)}">+ Create "${esc(code)}" as a new item</button></div>`;
    }
  }

  function renderScanDetail(data) {
    const el = document.getElementById("scan-result");
    if (data.type === "bin") {
      const rows = (data.lots || []).map((l) => `
        <div class="zone-row">
          <div>
            <strong>${esc(l.item_name)}</strong>${sizeBadge(l.item_package_size)} (${l.quantity} ${esc(l.item_unit)})
            <div class="muted">${esc(l.status)} · <code>${esc(l.short_code)}</code></div>
          </div>
          <button class="btn btn-teal btn-sm" onclick="window._openScanCode('${esc(l.short_code)}')">Open</button>
        </div>`).join("");
      el.innerHTML = `
        <div class="scan-hero">
          <span class="badge b-blue">BIN QR · ${esc(data.code)}</span>
          <h2 class="mt-8">${esc(data.zone.name)}</h2>
          <p class="muted">${data.lot_count} active item(s) inside</p>
          <div class="mt-12" style="text-align:left;">${rows || `<p class="muted" style="text-align:center;">This bin is currently empty.</p>`}</div>
        </div>`;
      return;
    }

    const { lot, item, zone } = data;
    const fullLabel = item.package_size ? `${item.name} (${item.package_size})` : item.name;
    const exp = lot.opened_expiry_date || lot.expiry_date;
    const safeUrl = safeRecipeHref(item.recipe_url);
    const recipeBtn = item.recipe_id
      ? `<button class="btn btn-outline" onclick="window._openRecipeDetail(${item.recipe_id})">📖 ${esc(item.recipe_title || "Open Recipe")}</button>`
      : safeUrl
        ? `<a class="btn btn-outline recipe-link-btn" href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">↗ ${esc(item.recipe_title || "Open Recipe")}</a>`
        : "";
    const canSplitOpen = lot.status === "sealed" && Number(lot.quantity || 0) > 1;
    const openBtnHtml = lot.status === "sealed"
      ? `<button class="btn btn-amber btn-lg" onclick="window._scanAct('${esc(lot.short_code)}','open',${canSplitOpen})">${canSplitOpen ? `Open 1 (keep ${Number(lot.quantity) - 1} sealed)` : "Mark Opened"}</button>`
      : "";
    const consumeBtnHtml = lot.status !== "consumed"
      ? `<button class="btn btn-green btn-lg" onclick="window._scanAct('${esc(lot.short_code)}','consume')">Consumed (-1)</button>`
      : "";
    const alreadyOpenedNote = lot.status === "opened" && lot.opened_at
      ? `<p class="mt-6" style="font-size:12.5px;color:var(--muted);">Already opened on ${esc(lot.opened_at.slice(0, 10))}</p>`
      : "";
    el.innerHTML = `
      <div class="scan-hero">
        <span class="badge ${lot.status === "consumed" ? "b-red" : lot.status === "opened" ? "b-amber" : "b-green"}">${esc(lot.status.toUpperCase())}</span>
        <h2 class="mt-8">${esc(item.name)}${sizeBadge(item.package_size)}</h2>
        <p class="muted">${esc(zone ? zone.name : item.category)}${item.preferred_store ? ` · ${esc(item.preferred_store)}` : ""} · ${lot.quantity} ${esc(item.unit)} in this container · Code: <code>${esc(lot.short_code)}</code></p>
        ${alreadyOpenedNote}
        ${lot.date_made ? `<p class="mt-6" style="font-size:13px;font-weight:700;color:var(--teal);">Made ${esc(lot.date_made.slice(0, 10))}</p>` : ""}
        ${exp ? `<p class="mt-6" style="font-size:13px;font-weight:700;color:var(--badge-amber-ink);">Best by ${esc(exp.slice(0, 10))}</p>` : ""}
        <div class="scan-actions">
          ${openBtnHtml}
          ${consumeBtnHtml}
          ${recipeBtn}
          <button class="btn btn-outline" data-action="show-lot-label" data-lot-id="${lot.id}" data-title="${esc(fullLabel)}" data-code="${esc(lot.short_code)}">View 14×40 mm QR Label</button>
        </div>
      </div>`;
  }

  window._scanAct = async (code, action, splitOne = false) => {
    try {
      const opts = action === "open" && splitOne
        ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ split_one: true }) }
        : { method: "POST" };
      const res = await apiFetch(`api/scan/${encodeURIComponent(code)}/${action}`, opts);
      renderScanDetail(res);
      showToast(res.message || "Updated!", res.action_id);
      loadPantry();
      if (action === "consume") loadGrocery();
    } catch (e) {
      showToast(e.message);
    }
  };

  document.getElementById("scan-go-btn").addEventListener("click", () => {
    const code = document.getElementById("scan-code-input").value.trim().toUpperCase();
    document.getElementById("scan-matches").classList.add("hidden");
    if (code) performScan(code);
  });

  // Helper to wire Camera + Gallery pickers with thumbnail preview
  function wireImagePickers({ cameraBtnId, galleryBtnId, cameraInputId, galleryInputId, previewId, onFile }) {
    const camBtn = document.getElementById(cameraBtnId);
    const galBtn = document.getElementById(galleryBtnId);
    const camInput = document.getElementById(cameraInputId);
    const galInput = document.getElementById(galleryInputId);
    const preview = document.getElementById(previewId);

    function handlePicked(file) {
      if (!file) return;
      const mime = (file.type || "").toLowerCase();
      const fname = (file.name || "").toLowerCase();
      const looksLikeImage = !mime || mime.startsWith("image/") || /\.(jpe?g|png|webp|heic|heif|gif|bmp)$/.test(fname);
      if (!looksLikeImage) {
        showToast("Please select an image file (JPG, PNG, WebP, or HEIC).");
        return;
      }
      onFile(file);
      if (preview) {
        const url = URL.createObjectURL(file);
        preview.classList.remove("hidden");
        preview.innerHTML = `
          <div class="zone-row" style="gap:10px;align-items:center;">
            <img src="${url}" alt="Selected photo" style="width:48px;height:48px;object-fit:cover;border-radius:8px;border:1px solid var(--border);">
            <div style="min-width:0;flex:1;">
              <strong style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(file.name || "Photo ready")}</strong>
              <span class="muted">${Math.max(1, Math.round(file.size / 1024))} KB · Ready to analyze</span>
            </div>
          </div>`;
      }
    }

    camBtn?.addEventListener("click", () => { if (camInput) { camInput.value = ""; camInput.click(); } });
    galBtn?.addEventListener("click", () => { if (galInput) { galInput.value = ""; galInput.click(); } });
    camInput?.addEventListener("change", (e) => handlePicked(e.target.files && e.target.files[0]));
    galInput?.addEventListener("change", (e) => handlePicked(e.target.files && e.target.files[0]));
  }

  const MAX_RECEIPT_PAGES = 6;
  let receiptPreviewUrls = [];

  function isImageFile(file) {
    const mime = (file.type || "").toLowerCase();
    const fname = (file.name || "").toLowerCase();
    return !mime || mime.startsWith("image/") || /\.(jpe?g|png|webp|heic|heif|gif|bmp)$/.test(fname);
  }

  function renderReceiptPhotoQueue() {
    const preview = document.getElementById("receipt-preview");
    receiptPreviewUrls.forEach((u) => { try { URL.revokeObjectURL(u); } catch (e) {} });
    receiptPreviewUrls = [];
    if (!preview) return;
    if (!state.receiptFiles.length) {
      preview.innerHTML = "";
      preview.classList.add("hidden");
      return;
    }
    preview.classList.remove("hidden");
    const rows = state.receiptFiles.map((file, idx) => {
      const url = URL.createObjectURL(file);
      receiptPreviewUrls.push(url);
      return `
        <div class="zone-row receipt-page-strip">
          <img src="${url}" alt="Receipt page ${idx + 1}" style="width:44px;height:44px;object-fit:cover;border-radius:6px;border:1px solid var(--border);flex-shrink:0;">
          <div style="min-width:0;flex:1;">
            <strong style="display:block;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">Page ${idx + 1}: ${esc(file.name || "Photo")}</strong>
            <span class="muted" style="font-size:11.5px;">${Math.max(1, Math.round(file.size / 1024))} KB</span>
          </div>
          <button type="button" class="btn btn-outline btn-sm" style="width:auto;" data-action="remove-receipt-page" data-idx="${idx}" aria-label="Remove page ${idx + 1}">×</button>
        </div>`;
    }).join("");
    const clearBtn = state.receiptFiles.length > 1
      ? `<div style="display:flex;justify-content:space-between;align-items:center;margin-top:6px;">
           <span class="muted" style="font-size:12px;">${state.receiptFiles.length} / ${MAX_RECEIPT_PAGES} page(s) queued</span>
           <button type="button" class="btn btn-outline btn-sm" style="width:auto;" data-action="clear-receipt-pages">Clear all</button>
         </div>`
      : "";
    preview.innerHTML = `<div class="form-stack" style="gap:6px;">${rows}</div>${clearBtn}`;
  }

  function addReceiptFiles(fileList) {
    const incoming = Array.from(fileList || []);
    if (!incoming.length) return;
    let added = 0;
    let rejected = 0;
    let capped = false;
    for (const file of incoming) {
      if (!isImageFile(file)) {
        rejected += 1;
        continue;
      }
      if (state.receiptFiles.length >= MAX_RECEIPT_PAGES) {
        capped = true;
        break;
      }
      state.receiptFiles.push(file);
      added += 1;
    }
    if (rejected > 0) showToast("Skipped non-image file (pick JPG, PNG, WebP, or HEIC).");
    else if (capped) showToast(`Maximum ${MAX_RECEIPT_PAGES} receipt pages per scan.`);
    else if (added > 0 && state.receiptFiles.length > 1) showToast(`Added page ${state.receiptFiles.length} of receipt.`);
    renderReceiptPhotoQueue();
  }

  document.getElementById("receipt-camera-btn")?.addEventListener("click", () => {
    const el = document.getElementById("receipt-camera-file");
    if (el) { el.value = ""; el.click(); }
  });
  document.getElementById("receipt-gallery-btn")?.addEventListener("click", () => {
    const el = document.getElementById("receipt-file");
    if (el) { el.value = ""; el.click(); }
  });
  document.getElementById("receipt-camera-file")?.addEventListener("change", (e) => addReceiptFiles(e.target.files));
  document.getElementById("receipt-file")?.addEventListener("change", (e) => addReceiptFiles(e.target.files));

  wireImagePickers({
    cameraBtnId: "product-camera-btn",
    galleryBtnId: "product-gallery-btn",
    cameraInputId: "product-camera-file",
    galleryInputId: "product-file",
    previewId: "product-preview",
    onFile: (file) => { state.productFile = file; },
  });

  function resolveInitialZoneId(it) {
    if (it.matched_zone_id) return Number(it.matched_zone_id);
    const hint = (it.suggested_zone || it.category || "").trim().toLowerCase();
    if (hint) {
      const exact = state.zones.find((z) => z.name.toLowerCase() === hint);
      if (exact) return exact.id;
      const partial = state.zones.find((z) => z.name.toLowerCase().includes(hint));
      if (partial) return partial.id;
    }
    const pantry = state.zones.find((z) => z.name.toLowerCase() === "pantry");
    return pantry ? pantry.id : (state.zones[0] ? state.zones[0].id : "");
  }

  // AI Receipt Scanning (Multi-photo + Inline Edit + Smart Pantry Merge)
  document.getElementById("receipt-parse-btn").addEventListener("click", async () => {
    const status = document.getElementById("receipt-status");
    const results = document.getElementById("receipt-results");
    if (!state.receiptFiles.length) {
      showToast("Take a receipt photo or choose one from your gallery first.");
      return;
    }
    const count = state.receiptFiles.length;
    status.textContent = `Analyzing ${count} receipt photo${count > 1 ? "s" : ""} with AI…`;
    results.innerHTML = "";
    const fd = new FormData();
    state.receiptFiles.forEach((f) => fd.append("files", f));
    try {
      const data = await apiFetch("api/ai/receipt", { method: "POST", body: fd });
      state.receiptData = data;
      const items = data.items || [];
      const pagesLabel = data.page_count > 1 ? ` across ${data.page_count} pages` : "";
      const matchedCount = items.filter((it) => it.matched_item_id).length;
      status.textContent = `Found ${items.length} item(s)${pagesLabel}${data.store ? ` at ${data.store}` : ""}${matchedCount ? ` · ${matchedCount} matched existing pantry` : ""} (${data.provider}).`;
      if (!items.length) return;

      const sourceOpts = (state.sources || []).map((s) => `<option value="${esc(s.name)}"></option>`).join("");
      const cardsHtml = items.map((it, idx) => {
        const defaultZoneId = resolveInitialZoneId(it);
        const zoneOpts = state.zones.map((z) =>
          `<option value="${z.id}" ${Number(defaultZoneId) === z.id ? "selected" : ""}>${esc(z.name)}</option>`
        ).join("");
        const mergeOpts = `<option value="-1" ${!it.matched_item_id ? "selected" : ""}>Create new item</option>` +
          state.allItems.map((ex) => {
            const label = ex.package_size ? `${ex.name} (${ex.package_size})` : ex.name;
            return `<option value="${ex.id}" ${Number(it.matched_item_id) === ex.id ? "selected" : ""}>Merge: ${esc(label)}</option>`;
          }).join("");
        const isMerged = Boolean(it.matched_item_id);
        const badgeText = isMerged ? (it.match_confidence === "fuzzy" ? "Merge?" : "Merge") : "New";
        const badgeCls = isMerged ? "b-green" : "b-blue";
        const priceVal = it.price != null && it.price !== "" ? Number(it.price).toFixed(2) : "";
        return `
          <div class="receipt-edit-card" data-idx="${idx}">
            <div class="receipt-edit-head">
              <input type="checkbox" class="rec-check" checked aria-label="Include item ${idx + 1}">
              <input type="text" class="rec-name" value="${esc(it.name || "")}" placeholder="Item name">
              <span class="badge ${badgeCls} rec-badge">${badgeText}</span>
            </div>
            <div class="receipt-edit-grid-4">
              <label>Qty
                <input type="number" class="rec-qty" value="${esc(it.quantity ?? 1)}" step="any" min="0.01" inputmode="decimal">
              </label>
              <label>Unit
                <input type="text" class="rec-unit" value="${esc(it.unit || "each")}" list="unit-presets" placeholder="unit">
              </label>
              <label>Size
                <input type="text" class="rec-size" value="${esc(it.package_size || "")}" list="size-presets" placeholder="Size">
              </label>
              <label>Price ($)
                <input type="number" class="rec-price" value="${esc(priceVal)}" step="0.01" min="0" inputmode="decimal" placeholder="$">
              </label>
            </div>
            <div class="receipt-edit-grid-2">
              <label>Zone
                <select class="rec-zone">${zoneOpts}</select>
              </label>
              <label>Pantry Match
                <select class="rec-merge">${mergeOpts}</select>
              </label>
            </div>
          </div>`;
      }).join("");

      results.innerHTML = `
        <datalist id="receipt-sources-list">${sourceOpts}</datalist>
        <div class="receipt-trip-bar">
          <label>Store
            <input type="text" id="rec-store" list="receipt-sources-list" value="${esc(data.store || "")}" placeholder="e.g., Fresh Market">
          </label>
          <label>Purchase Date
            <input type="date" id="rec-date" value="${esc((data.purchased_at || "").slice(0, 10) || todayIsoLocal())}">
          </label>
        </div>
        <div class="form-stack mt-8" style="gap:8px;">${cardsHtml}</div>
        <button type="button" class="btn btn-teal btn-lg mt-12" id="receipt-save-btn">Save Selected to Pantry</button>`;

      // Live-update Merge / New badge when user changes the merge target
      results.querySelectorAll(".rec-merge").forEach((sel) => {
        sel.addEventListener("change", (ev) => {
          const card = ev.target.closest(".receipt-edit-card");
          const badge = card?.querySelector(".rec-badge");
          if (!badge) return;
          const isMerge = Number(ev.target.value) > 0;
          badge.textContent = isMerge ? "Merge" : "New";
          badge.classList.toggle("b-green", isMerge);
          badge.classList.toggle("b-blue", !isMerge);
        });
      });

      document.getElementById("receipt-save-btn").addEventListener("click", async () => {
        const chosen = [];
        results.querySelectorAll(".receipt-edit-card").forEach((card) => {
          if (!card.querySelector(".rec-check")?.checked) return;
          const orig = items[Number(card.dataset.idx)] || {};
          const name = card.querySelector(".rec-name").value.trim();
          if (!name) return;
          const qtyRaw = Number(card.querySelector(".rec-qty").value);
          const rawPrice = card.querySelector(".rec-price").value.trim();
          const zoneVal = card.querySelector(".rec-zone").value;
          const mergeVal = Number(card.querySelector(".rec-merge").value);
          chosen.push({
            name,
            package_size: card.querySelector(".rec-size").value.trim() || null,
            quantity: Number.isFinite(qtyRaw) && qtyRaw > 0 ? qtyRaw : 1,
            unit: card.querySelector(".rec-unit").value.trim() || "each",
            price: rawPrice === "" ? null : Number(rawPrice),
            zone_id: zoneVal ? Number(zoneVal) : null,
            category: orig.category || orig.suggested_zone || "Pantry",
            suggested_zone: orig.suggested_zone || null,
            shelf_life_days: orig.shelf_life_days || null,
            open_shelf_life_days: orig.open_shelf_life_days || null,
            merge_item_id: Number.isFinite(mergeVal) ? mergeVal : -1,
          });
        });
        if (!chosen.length) {
          showToast("Select at least one receipt item to save.");
          return;
        }
        const storeVal = document.getElementById("rec-store")?.value.trim() || null;
        const dateVal = document.getElementById("rec-date")?.value || null;
        try {
          const saved = await apiFetch("api/items/batch", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ store: storeVal, purchased_at: dateVal, items: chosen }),
          });
          const m = saved.merged_count || 0;
          const n = saved.created_new_count ?? (saved.created_count - m);
          const parts = [];
          if (m > 0) parts.push(`merged ${m} existing`);
          if (n > 0) parts.push(`added ${n} new`);
          showToast(`Saved! ${parts.join(", ") || `${saved.created_count} item(s)`}.`);
          state.receiptFiles = [];
          renderReceiptPhotoQueue();
          results.innerHTML = "";
          status.textContent = "";
          await Promise.all([loadPantry(), loadSources()]);
        } catch (saveErr) {
          showToast(saveErr.message);
        }
      });
    } catch (e) {
      status.textContent = e.message;
    }
  });

  // AI Product Photo Identification
  document.getElementById("product-parse-btn").addEventListener("click", async () => {
    const file = state.productFile
      || document.getElementById("product-file")?.files?.[0]
      || document.getElementById("product-camera-file")?.files?.[0];
    const status = document.getElementById("product-status");
    const out = document.getElementById("product-result");
    if (!file) { showToast("Take a product photo or choose one from your gallery first."); return; }
    status.textContent = "Identifying product…";
    out.innerHTML = "";
    const fd = new FormData();
    fd.append("file", file);
    try {
      const p = await apiFetch("api/ai/product", { method: "POST", body: fd });
      status.textContent = `Identified via ${p.provider}`;
      out.innerHTML = `
        <div class="zone-row" style="flex-direction:column;align-items:stretch;">
          <div><strong>${esc(p.name)}</strong>${sizeBadge(p.package_size)}<div class="muted">${esc(p.suggested_zone || p.category)} · ${esc(p.unit || "each")}</div></div>
          <button class="btn btn-teal mt-8" id="save-photo-item">Add to Pantry</button>
        </div>`;
      document.getElementById("save-photo-item").addEventListener("click", async () => {
        const created = await apiFetch("api/items", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: p.name,
            package_size: p.package_size || null,
            category: p.suggested_zone || p.category || "Pantry",
            unit: p.unit || "each",
            default_shelf_life_days: p.shelf_life_days || null,
            open_shelf_life_days: p.open_shelf_life_days || null,
            initial_quantity: 1,
          }),
        });
        showToast(`Added ${created.name}!`);
        loadPantry();
      });
    } catch (e) {
      status.textContent = e.message;
    }
  });

  // ===================== RECIPES & RECIPE KEEPER PRO =====================
  async function loadRecipesTab() {
    try {
      const booksData = await apiFetch("api/recipes/books");
      state.recipeBooks = booksData.books || [];
      const chips = document.getElementById("recipe-book-chips");
      let html = `<button class="chip ${state.currentBookId === "" ? "active" : ""}" data-book="">All Books</button>`;
      for (const b of state.recipeBooks) {
        html += `<button class="chip ${String(state.currentBookId) === String(b.id) ? "active" : ""}" data-book="${b.id}">${esc(b.name)} (${b.recipe_count})</button>`;
      }
      html += `<button class="chip" id="new-book-chip">+ New Book</button>`;
      chips.innerHTML = html;
      chips.querySelectorAll("[data-book]").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.currentBookId = btn.dataset.book;
          loadRecipesTab();
        });
      });
      document.getElementById("new-book-chip").addEventListener("click", openNewBookModal);

      const params = new URLSearchParams();
      if (state.currentBookId) params.set("book_id", state.currentBookId);
      if (state.recipeSearch) params.set("q", state.recipeSearch);
      if (state.recipeFilter === "favorite") params.set("favorite", "true");
      if (state.recipeFilter === "cookable") params.set("cookable", "true");

      const data = await apiFetch(`api/recipes?${params.toString()}`);
      const list = document.getElementById("recipes-list");
      const promptEl = document.getElementById("recipes-create-prompt");

      if (!data.recipes.length) {
        list.innerHTML = `<div class="empty-state"><strong>No recipes yet</strong><p class="mt-6">${state.recipeSearch ? `No recipes matched "${esc(state.recipeSearch)}".` : `Tap <strong>Import Keeper</strong> to bring in your Recipe Keeper Pro export (.zip), or tap <strong>+ New</strong>.`}</p></div>`;
      } else {
        list.innerHTML = data.recipes.map((r) => {
          const thumb = r.image_url
            ? `<img class="recipe-thumb" src="${apiUrl(r.image_url)}" alt="${esc(r.title)}">`
            : `<div class="recipe-thumb-placeholder">🍳</div>`;
          const matchBadge = r.total_ingredients > 0
            ? `<span class="badge ${r.match_pct >= 80 ? "b-green" : r.match_pct > 0 ? "b-amber" : "b-gray"}">${r.in_pantry_count}/${r.total_ingredients} in Pantry</span>`
            : "";
          const metaParts = [r.book_name, r.course || r.category, r.total_time || r.cook_time || r.prep_time, r.servings].filter(Boolean);
          return `
            <div class="recipe-card" onclick="window._openRecipeDetail(${r.id})">
              ${thumb}
              <div style="flex:1;min-width:0;">
                <div class="item-title">${r.is_favorite ? "⭐ " : ""}${esc(r.title)}</div>
                <div class="item-meta">${esc(metaParts.join(" · "))}</div>
                <div class="badges" style="justify-content:flex-start;margin-top:6px;">${matchBadge}</div>
              </div>
            </div>`;
        }).join("");
      }

      if (state.recipeSearch) {
        promptEl.innerHTML = `<button type="button" class="create-banner-btn" id="recipe-create-search-btn">+ Create "${esc(state.recipeSearch)}" Recipe</button>`;
        document.getElementById("recipe-create-search-btn").addEventListener("click", () => openRecipeFormModal(null, state.recipeSearch));
      } else {
        promptEl.innerHTML = "";
      }
    } catch (e) {
      showToast(`Could not load recipes: ${e.message}`);
    }
  }

  const debouncedLoadRecipes = debounce(() => loadRecipesTab(), 200);
  document.getElementById("recipe-search").addEventListener("input", (e) => {
    state.recipeSearch = e.target.value.trim();
    debouncedLoadRecipes();
  });
  document.querySelectorAll("#recipe-filter-chips .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      state.recipeFilter = chip.dataset.rfilter;
      document.querySelectorAll("#recipe-filter-chips .chip").forEach((c) => c.classList.toggle("active", c === chip));
      loadRecipesTab();
    });
  });

  function openNewBookModal() {
    openModal(
      "New Recipe Book",
      `<p class="muted">Recipe books stay strictly private inside Home WMS — ready to share with friends later when you choose.</p>
       <form id="new-book-form" class="form-stack mt-12">
         <label>Book Name
           <input type="text" id="rb-name" placeholder="e.g., Weeknight Soups, Baking, Family Favorites" required>
         </label>
         <label>Description (optional)
           <input type="text" id="rb-desc" placeholder="Short note about this book">
         </label>
         <button type="submit" class="btn btn-teal btn-lg">Create Book</button>
       </form>`
    );
    document.getElementById("new-book-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const created = await apiFetch("api/recipes/books", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: document.getElementById("rb-name").value.trim(),
            description: document.getElementById("rb-desc").value.trim() || null,
          }),
        });
        state.currentBookId = String(created.id);
        closeModal();
        showToast(`Created book "${created.name}"!`);
        loadRecipesTab();
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  function openImportKeeperModal() {
    const bookOpts = state.recipeBooks.map((b) => `<option value="${b.id}">${esc(b.name)}</option>`).join("");
    openModal(
      "Import from Recipe Keeper Pro",
      `<ol class="import-steps">
         <li>In <strong>Recipe Keeper Pro</strong>, go to <strong>Settings → Backup, Import &amp; Export → Export</strong>.</li>
         <li>Save the exported <strong>.zip</strong> file (includes <code>recipes.html</code> and your photos).</li>
         <li>Choose a recipe book below and upload the file. Re-importing updates matching titles without duplicating.</li>
       </ol>
       <form id="rk-import-form" class="form-stack">
         <label>Import into Book
           <select id="rk-book-select">${bookOpts}</select>
         </label>
         <label>Or Create New Book (optional)
           <input type="text" id="rk-new-book" placeholder="e.g., Recipe Keeper Backup">
         </label>
         <label class="file-drop">
           <input type="file" id="rk-file" accept=".zip,.rk,.html,.htm,.json" required>
           <span id="rk-file-label">Choose Recipe Keeper .zip / .rk / .html / .json</span>
         </label>
         <button type="submit" class="btn btn-teal btn-lg">Import Recipes</button>
         <div id="rk-status" class="muted"></div>
       </form>`
    );
    document.getElementById("rk-file").addEventListener("change", (e) => {
      const f = e.target.files[0];
      document.getElementById("rk-file-label").textContent = f ? `Selected: ${f.name}` : "Choose Recipe Keeper .zip / .rk / .html / .json";
    });
    document.getElementById("rk-import-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fileInput = document.getElementById("rk-file");
      const status = document.getElementById("rk-status");
      if (!fileInput.files.length) return;
      status.textContent = "Importing recipes & photos…";
      const fd = new FormData();
      fd.append("file", fileInput.files[0]);
      const newBook = document.getElementById("rk-new-book").value.trim();
      if (newBook) fd.append("new_book_name", newBook);
      else if (document.getElementById("rk-book-select").value) fd.append("book_id", document.getElementById("rk-book-select").value);
      try {
        const res = await apiFetch("api/recipes/import/recipe-keeper", { method: "POST", body: fd });
        closeModal();
        showToast(`Imported ${res.imported}, updated ${res.updated} (${res.images_saved} photos)!`);
        state.currentBookId = String(res.book_id);
        loadRecipesTab();
      } catch (err) {
        status.textContent = err.message;
      }
    });
  }

  function openRecipeFormModal(existing = null, prefillTitle = "") {
    const bookOpts = state.recipeBooks.map((b) =>
      `<option value="${b.id}" ${(existing ? existing.book_id === b.id : String(state.currentBookId) === String(b.id)) ? "selected" : ""}>${esc(b.name)}</option>`
    ).join("");
    const ingLines = existing ? (existing.ingredients || []).map((i) => i.raw_text).join("\n") : "";
    const stepLines = existing ? (existing.steps || []).map((s) => s.instruction).join("\n") : "";
    openModal(
      existing ? "Edit Recipe" : "New Recipe",
      `<form id="recipe-form" class="form-stack">
         <label>Title
           <input type="text" id="rf-title" value="${esc(existing ? existing.title : prefillTitle)}" required>
         </label>
         <div class="two-col">
           <label>Recipe Book
             <select id="rf-book">${bookOpts}</select>
           </label>
           <label>Course / Category
             <input type="text" id="rf-course" value="${esc(existing ? (existing.course || existing.category || "") : "")}" placeholder="e.g., Soup, Dinner">
           </label>
         </div>
         <div class="two-col">
           <label>Servings
             <input type="text" id="rf-servings" value="${esc(existing ? (existing.servings || "") : "")}" placeholder="e.g., 4 servings">
           </label>
           <label>Prep / Cook Time
             <input type="text" id="rf-cook" value="${esc(existing ? (existing.cook_time || existing.total_time || "") : "")}" placeholder="e.g., 30 min">
           </label>
         </div>
         <label>Ingredients (one per line)
           <textarea id="rf-ings" placeholder="1 tbsp olive oil&#10;2 cups vegetable broth">${esc(ingLines)}</textarea>
         </label>
         <label>Directions (one step per line)
           <textarea id="rf-steps" placeholder="Heat oil in pot.&#10;Simmer 20 minutes.">${esc(stepLines)}</textarea>
         </label>
         <label>Notes / Source (optional)
           <input type="text" id="rf-notes" value="${esc(existing ? (existing.notes || "") : "")}">
         </label>
         <button type="submit" class="btn btn-teal btn-lg">${existing ? "Save Recipe" : "Create Recipe"}</button>
       </form>`
    );
    document.getElementById("recipe-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        title: document.getElementById("rf-title").value.trim(),
        book_id: Number(document.getElementById("rf-book").value) || null,
        course: document.getElementById("rf-course").value.trim() || null,
        servings: document.getElementById("rf-servings").value.trim() || null,
        cook_time: document.getElementById("rf-cook").value.trim() || null,
        notes: document.getElementById("rf-notes").value.trim() || null,
        ingredients: document.getElementById("rf-ings").value.split("\n").map((s) => s.trim()).filter(Boolean),
        steps: document.getElementById("rf-steps").value.split("\n").map((s) => s.trim()).filter(Boolean),
      };
      try {
        if (existing) {
          await apiFetch(`api/recipes/${existing.id}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          showToast("Recipe updated!");
          loadRecipesTab();
          window._openRecipeDetail(existing.id);
        } else {
          const created = await apiFetch("api/recipes", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          showToast(`Saved "${created.title}"!`);
          loadRecipesTab();
          window._openRecipeDetail(created.id);
        }
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  window._openRecipeDetail = async (recipeId) => {
    try {
      const r = await apiFetch(`api/recipes/${recipeId}`);
      const imgHtml = r.image_url ? `<img class="recipe-hero-img" src="${apiUrl(r.image_url)}" alt="${esc(r.title)}">` : "";
      const metaBadges = [
        `<span class="badge b-gray">${esc(r.book_name)}</span>`,
        r.course ? `<span class="badge b-blue">${esc(r.course)}</span>` : "",
        r.servings ? `<span class="badge b-gray">${esc(r.servings)}</span>` : "",
        r.prep_time ? `<span class="badge b-gray">Prep ${esc(r.prep_time)}</span>` : "",
        r.cook_time ? `<span class="badge b-gray">Cook ${esc(r.cook_time)}</span>` : "",
        r.total_ingredients > 0 ? `<span class="badge ${r.match_pct >= 80 ? "b-green" : "b-amber"}">${r.in_pantry_count}/${r.total_ingredients} in Pantry</span>` : "",
      ].filter(Boolean).join("");

      const ingHtml = (r.ingredients || []).map((i) => `
        <div class="ing-row">
          <span>${esc(i.raw_text)}</span>
          ${i.in_pantry
            ? `<span class="badge b-green">In Pantry${i.matched_size ? ` (${esc(i.matched_size)})` : ""}</span>`
            : `<span class="badge b-amber">Missing</span>`}
        </div>`).join("") || `<p class="muted">No ingredients listed.</p>`;

      const stepHtml = (r.steps || []).map((s) => `<li>${esc(s.instruction)}</li>`).join("");
      const missingCount = (r.ingredients || []).filter((i) => !i.in_pantry).length;

      openModal(
        r.title,
        `${imgHtml}
         <div class="badges" style="justify-content:flex-start;margin-bottom:10px;">${metaBadges}</div>
         <div class="row-actions" style="flex-wrap:wrap;margin-bottom:12px;">
           <button class="btn btn-outline btn-sm" style="width:auto;" onclick="window._toggleRecipeFav(${r.id}, ${!r.is_favorite})">${r.is_favorite ? "★ Favorited" : "☆ Favorite"}</button>
           <button class="btn btn-outline btn-sm" style="width:auto;" id="edit-recipe-btn">Edit</button>
           ${missingCount > 0 ? `<button class="btn btn-keep btn-sm" onclick="window._addMissingRecipe(${r.id})">+ Add ${missingCount} Missing to Grocery</button>` : ""}
           <button class="btn btn-red btn-sm" onclick="window._deleteRecipe(${r.id})">Delete</button>
         </div>
         <h3>Ingredients</h3>
         <div class="mt-6">${ingHtml}</div>
         ${stepHtml ? `<hr class="divider mt-16"><h3>Directions</h3><ol class="step-list mt-8">${stepHtml}</ol>` : ""}
         ${r.notes ? `<hr class="divider mt-16"><h3>Notes</h3><p class="muted mt-6" style="white-space:pre-line;">${esc(r.notes)}</p>` : ""}
         ${r.source ? `<p class="muted mt-12">Source: ${esc(r.source)}</p>` : ""}`
      );
      document.getElementById("edit-recipe-btn").addEventListener("click", () => openRecipeFormModal(r));
    } catch (e) {
      showToast(e.message);
    }
  };

  window._toggleRecipeFav = async (id, fav) => {
    await apiFetch(`api/recipes/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_favorite: fav }),
    });
    loadRecipesTab();
    window._openRecipeDetail(id);
  };

  window._addMissingRecipe = async (id) => {
    try {
      const res = await apiFetch(`api/recipes/${id}/missing-to-grocery`, { method: "POST" });
      showToast(res.message);
      loadGrocery();
    } catch (e) {
      showToast(e.message);
    }
  };

  window._deleteRecipe = async (id) => {
    if (!confirm("Delete this recipe?")) return;
    await apiFetch(`api/recipes/${id}`, { method: "DELETE" });
    closeModal();
    showToast("Recipe deleted.");
    loadRecipesTab();
  };

  document.getElementById("recipe-import-btn").addEventListener("click", openImportKeeperModal);
  document.getElementById("recipe-new-btn").addEventListener("click", () => openRecipeFormModal(null, state.recipeSearch));

  // ===================== GROCERY & GOOGLE KEEP SYNC =====================
  document.getElementById("grocery-input").addEventListener("input", (e) => {
    const q = e.target.value.trim();
    updateMatchBox("grocery-matches", q, {
      actionLabel: "+ Grocery",
      onSelect: async (item) => {
        const qty = Number(document.getElementById("grocery-qty").value || 1);
        const res = await apiFetch("api/grocery", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            item_id: item.id,
            item_name: item.name,
            package_size: item.package_size || null,
            unit: item.unit || "each",
            quantity: qty,
            sync_now: true,
          }),
        });
        document.getElementById("grocery-input").value = "";
        document.getElementById("grocery-matches").classList.add("hidden");
        showToast(res.message);
        loadGrocery();
      },
      extraCreateButtons: (val) => [
        {
          label: `+ Add "${val}" directly to Grocery`,
          onClick: () => document.getElementById("grocery-add-form").requestSubmit(),
        },
        {
          label: `+ Create "${val}" in Pantry`,
          onClick: () => jumpToCreateItem(val),
        },
      ],
    });
  });

  async function loadGrocery() {
    try {
      const data = await apiFetch("api/grocery");
      const banner = document.getElementById("grocery-sync-banner");
      if (data.ha_configured) {
        banner.innerHTML = `Connected to <strong>${esc(data.ha_todo_entity)}</strong> · ${data.pending_count} pending (${data.unsynced_count} waiting to sync).`;
      } else {
        banner.innerHTML = `Local queue active (${data.pending_count} pending). Add your Home Assistant token in <strong>Settings</strong> to sync with Google Keep!`;
      }
      const bulkBar = document.getElementById("grocery-bulk-bar");
      if (bulkBar) {
        if (data.pending_count > 0) {
          bulkBar.classList.remove("hidden");
          bulkBar.innerHTML = `<button type="button" class="btn btn-teal btn-sm" style="width:100%;" id="grocery-restock-all-btn">Bought All → Restock Pantry (${data.pending_count})</button>`;
          document.getElementById("grocery-restock-all-btn")?.addEventListener("click", async () => {
            if (data.pending_count > 1 && !confirm(`Restock all ${data.pending_count} pending item(s) into Pantry?`)) return;
            try {
              const res = await apiFetch("api/grocery/restock-all", { method: "POST" });
              showToast(res.message);
              await Promise.all([loadGrocery(), loadPantry()]);
            } catch (err) {
              showToast(err.message);
            }
          });
        } else {
          bulkBar.classList.add("hidden");
          bulkBar.innerHTML = "";
        }
      }
      const el = document.getElementById("grocery-list");
      if (!data.items.length) {
        el.innerHTML = `<p class="muted">Your grocery list is empty. Items automatically appear here when stock drops below par level.</p>`;
        return;
      }
      el.innerHTML = data.items.map((g) => `
        <div class="grocery-row ${g.status === "done" ? "done" : ""}">
          <div>
            <div class="g-name">${esc(g.item_name)}${sizeBadge(g.package_size)}${g.quantity > 1 ? ` × ${g.quantity}` : ""}</div>
            <div class="muted">${g.ha_synced ? "Synced to Keep ✓" : g.last_error ? `Sync error: ${esc(g.last_error)}` : "Pending sync"}</div>
          </div>
          <div class="row-actions" style="flex-wrap:wrap;justify-content:flex-end;">
            ${g.status === "pending" ? `<button class="btn btn-teal btn-sm" onclick="window._groceryRestock(${g.id})">Bought &amp; Restock</button><button class="btn btn-outline btn-sm" style="width:auto;" onclick="window._groceryDone(${g.id})" title="Mark done without adding stock">Done</button>` : ""}
            <button class="btn btn-outline btn-sm" style="width:auto;" onclick="window._groceryDel(${g.id})" aria-label="Remove">×</button>
          </div>
        </div>`).join("");
    } catch (e) {
      showToast(e.message);
    }
  }
  window._groceryRestock = async (id) => {
    try {
      const res = await apiFetch(`api/grocery/${id}/restock`, { method: "POST" });
      showToast(res.message);
      await Promise.all([loadGrocery(), loadPantry()]);
    } catch (e) {
      showToast(e.message);
    }
  };
  window._groceryDone = async (id) => { await apiFetch(`api/grocery/${id}/done`, { method: "POST" }); loadGrocery(); };
  window._groceryDel = async (id) => { await apiFetch(`api/grocery/${id}`, { method: "DELETE" }); loadGrocery(); };

  document.getElementById("grocery-add-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = document.getElementById("grocery-input").value.trim();
    const qty = Number(document.getElementById("grocery-qty").value || 1);
    if (!name) return;
    const res = await apiFetch("api/grocery", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ item_name: name, quantity: qty, unit: "each", sync_now: true }),
    });
    document.getElementById("grocery-input").value = "";
    document.getElementById("grocery-qty").value = "1";
    document.getElementById("grocery-matches").classList.add("hidden");
    showToast(res.message);
    loadGrocery();
  });

  document.getElementById("sync-keep-btn").addEventListener("click", async () => {
    const res = await apiFetch("api/grocery/sync", { method: "POST" });
    showToast(res.message);
    loadGrocery();
  });

  // AI "What Can I Cook Tonight?"
  document.getElementById("cook-btn").addEventListener("click", async () => {
    const status = document.getElementById("meals-status");
    const out = document.getElementById("meals-results");
    status.textContent = "Checking your pantry & expiring items…";
    out.innerHTML = "";
    try {
      const data = await apiFetch("api/ai/meals", { method: "POST" });
      const meals = data.meals || [];
      status.textContent = `${meals.length} ideas via ${data.provider}`;
      out.innerHTML = meals.map((m) => `
        <div class="meal-card">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <strong>${esc(m.title)}</strong>
            <span class="badge b-gray">${m.time_mins || 20} min</span>
          </div>
          <p class="muted mt-6">${esc(m.quick_steps || "")}</p>
          ${(m.missing_ingredients || []).length
            ? `<div class="row-actions mt-8">${m.missing_ingredients.map((mi) =>
                `<button class="missing-pill" data-action="add-missing" data-name="${esc(mi)}">+ Keep: ${esc(mi)}</button>`
              ).join("")}</div>`
            : `<span class="badge b-green mt-8">You have everything!</span>`}
        </div>`).join("");
    } catch (e) {
      status.textContent = e.message;
    }
  });
  window._addMissing = async (name) => {
    const res = await apiFetch("api/grocery", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ item_name: name, quantity: 1, unit: "each", sync_now: true }),
    });
    showToast(res.message);
    loadGrocery();
  };

  // Zones create form
  document.getElementById("zone-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("api/zones", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: document.getElementById("zone-name").value.trim(),
          parent_id: document.getElementById("zone-parent").value ? Number(document.getElementById("zone-parent").value) : null,
        }),
      });
      document.getElementById("zone-name").value = "";
      showToast("Zone added!");
      loadZones();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Settings
  function toggleAiFields() {
    const v = document.getElementById("set-ai-provider").value;
    document.getElementById("ai-gemini-fields").classList.toggle("hidden", v !== "gemini_free");
    document.getElementById("ai-ollama-fields").classList.toggle("hidden", v !== "ollama_local");
  }
  document.getElementById("set-ai-provider").addEventListener("change", toggleAiFields);
  document.getElementById("set-todo-select").addEventListener("change", (e) => {
    document.getElementById("set-todo-entity").value = e.target.value;
  });

  async function loadSettings() {
    try {
      const s = await apiFetch("api/settings");
      document.getElementById("ha-external-fields").classList.toggle("hidden", Boolean(s.supervisor_mode));
      document.getElementById("set-ha-url").value = s.ha_url || "";
      document.getElementById("set-ha-token").value = s.ha_token || "";
      document.getElementById("set-todo-entity").value = s.ha_todo_entity || "todo.grocery_list";
      document.getElementById("set-auto-sync").checked = s.auto_sync_ha !== false;
      document.getElementById("set-ai-provider").value = s.ai_provider || "gemini_free";
      document.getElementById("set-gemini-key").value = s.gemini_api_key || "";
      document.getElementById("set-gemini-model").value = s.gemini_model || "gemini-3.5-flash-lite";
      document.getElementById("set-ollama-url").value = s.ollama_url || "http://127.0.0.1:11434";
      document.getElementById("set-ollama-model").value = s.ollama_model || "qwen2.5:3b";
      document.getElementById("set-printer-url").value = s.printer_bridge_url || "";
      document.getElementById("set-public-url").value = s.public_base_url || "";
      toggleAiFields();

      const aiChip = document.getElementById("ai-provider-chip");
      aiChip.textContent = s.ai_provider === "ollama_local" ? "Local Ollama" : s.ai_provider === "disabled" ? "AI Off" : "Gemini";
      const haChip = document.getElementById("ha-status-chip");
      haChip.textContent = s.ha_configured ? "Keep Ready" : "Local Mode";
    } catch (e) {
      showToast(e.message);
    }
  }

  document.getElementById("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ha_url: document.getElementById("set-ha-url").value.trim(),
          ha_token: document.getElementById("set-ha-token").value,
          ha_todo_entity: document.getElementById("set-todo-entity").value.trim(),
          auto_sync_ha: document.getElementById("set-auto-sync").checked,
          ai_provider: document.getElementById("set-ai-provider").value,
          gemini_api_key: document.getElementById("set-gemini-key").value,
          gemini_model: document.getElementById("set-gemini-model").value.trim(),
          ollama_url: document.getElementById("set-ollama-url").value.trim(),
          ollama_model: document.getElementById("set-ollama-model").value.trim(),
          printer_bridge_url: document.getElementById("set-printer-url").value.trim(),
          public_base_url: document.getElementById("set-public-url").value.trim(),
        }),
      });
      showToast("Settings saved!");
      loadSettings();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("test-ha-btn").addEventListener("click", async () => {
    const msg = document.getElementById("ha-test-msg");
    msg.textContent = "Testing…";
    try {
      const res = await apiFetch("api/settings/test-ha", { method: "POST" });
      msg.textContent = res.connected ? `Connected! Found ${(res.todo_entities || []).length} todo list(s).` : res.message;
      const sel = document.getElementById("set-todo-select");
      if ((res.todo_entities || []).length) {
        sel.innerHTML = res.todo_entities
          .map((t) => `<option value="${esc(t.entity_id)}">${esc(t.friendly_name)} (${esc(t.entity_id)})</option>`)
          .join("");
        const currentVal = document.getElementById("set-todo-entity").value;
        if (currentVal) sel.value = currentVal;
      }
    } catch (e) {
      msg.textContent = e.message;
    }
  });

  document.getElementById("check-printer-btn").addEventListener("click", async () => {
    const msg = document.getElementById("printer-test-msg");
    msg.textContent = "Scanning Bluetooth LE…";
    try {
      const res = await apiFetch("api/labels/printer-status");
      msg.textContent = res.message || (res.printer_found ? "Printer ready!" : "Printer not found.");
    } catch (e) {
      msg.textContent = e.message;
    }
  });

  document.getElementById("test-print-btn").addEventListener("click", async () => {
    const msg = document.getElementById("printer-test-msg");
    msg.textContent = "Sending test QR sticker…";
    try {
      const res = await apiFetch("api/labels/test-print", { method: "POST" });
      msg.textContent = res.message || "Done.";
      showToast(res.message || "Test print attempted.");
    } catch (e) {
      msg.textContent = e.message;
    }
  });

  // Sources create form
  document.getElementById("source-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("new-source-name");
    const name = input.value.trim();
    if (!name) return;
    try {
      await apiFetch("api/sources", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      input.value = "";
      showToast(`Added "${name}" to sources!`);
      loadSources();
    } catch (err) {
      showToast(err.message);
    }
  });

  async function refreshAll() {
    await Promise.all([loadZones(), loadSources(), loadRecipesBrief(), loadPantry(), loadSettings()]);
  }

  // Dark / Light / Auto Theme Controller
  const THEME_KEY = "home_wms_theme";
  const systemDarkQuery = window.matchMedia("(prefers-color-scheme: dark)");

  function effectiveTheme(pref) {
    if (pref === "dark" || pref === "light") return pref;
    return systemDarkQuery.matches ? "dark" : "light";
  }

  function applyTheme(pref) {
    const mode = pref === "dark" || pref === "light" ? pref : "auto";
    if (mode === "auto") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = mode;
    try { localStorage.setItem(THEME_KEY, mode); } catch (e) {}

    const isDark = effectiveTheme(mode) === "dark";
    const meta = document.getElementById("meta-theme-color");
    if (meta) meta.setAttribute("content", isDark ? "#0B1120" : "#0F766E");

    const topBtn = document.getElementById("theme-toggle-btn");
    if (topBtn) {
      topBtn.textContent = isDark ? "☀️" : "🌙";
      topBtn.title = isDark ? "Switch to light mode" : "Switch to dark mode";
    }
    const railIcon = document.getElementById("rail-theme-icon");
    const railLabel = document.getElementById("rail-theme-label");
    if (railIcon) railIcon.textContent = isDark ? "☀️" : "🌙";
    if (railLabel) railLabel.textContent = isDark ? "Light mode" : "Dark mode";

    const sel = document.getElementById("set-theme-select");
    if (sel) sel.value = mode;
  }

  function toggleThemeQuick() {
    const currentPref = localStorage.getItem(THEME_KEY) || "auto";
    applyTheme(effectiveTheme(currentPref) === "dark" ? "light" : "dark");
  }

  document.getElementById("theme-toggle-btn")?.addEventListener("click", toggleThemeQuick);
  document.getElementById("rail-theme-btn")?.addEventListener("click", toggleThemeQuick);
  document.getElementById("set-theme-select")?.addEventListener("change", (e) => applyTheme(e.target.value));
  systemDarkQuery.addEventListener?.("change", () => {
    if ((localStorage.getItem(THEME_KEY) || "auto") === "auto") applyTheme("auto");
  });
  applyTheme(localStorage.getItem(THEME_KEY) || "auto");

  // Initial load + handle direct QR code links (/c/A7K2 or /b/B4X9)
  (async () => {
    await refreshAll();
    if (routeInfo.landingCode) {
      switchTab("scan");
      document.getElementById("scan-code-input").value = routeInfo.landingCode;
      await performScan(routeInfo.landingCode);
    }
  })();
})();
