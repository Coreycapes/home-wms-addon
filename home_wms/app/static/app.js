/* Home WMS — Mobile-first Material You Frontend (Ingress-safe relative paths) */
(() => {
  const state = {
    zones: [],
    zoneTree: [],
    currentFilter: "",
    currentZoneId: "",
    searchQuery: "",
    lastUndoId: null,
    toastTimer: null,
    qrScanner: null,
    upcScanner: null,
    receiptData: null,
  };

  // Detect QR landing route (/c/CODE or /b/CODE) cleanly
  function detectBaseAndLanding() {
    const path = window.location.pathname;
    const match = path.match(/^(.*)\/([cb])\/([A-Za-z0-9]+)\/?$/);
    if (match) {
      const prefix = match[1].replace(/\/$/, "");
      return { apiBase: `${prefix}/`, landingType: match[2], landingCode: match[3].toUpperCase() };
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
    if (tabName === "grocery") loadGrocery();
    if (tabName === "settings") { loadZones(); loadSettings(); }
  }
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  // Add-mode sub-tabs
  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mode = btn.dataset.addMode;
      document.querySelectorAll(".mode-btn").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".add-card").forEach((c) => c.classList.toggle("active", c.id === `mode-${mode}`));
      if (mode !== "upc") stopScanner("upc");
    });
  });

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

      // Render zones tree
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
                <button class="btn btn-outline btn-sm" style="width:auto;" onclick="window._showBinLabel(${node.id}, '${esc(node.name).replace(/'/g, "\\'")}', '${esc(node.short_code)}')">Bin QR</button>
              </div>
            </div>`;
          for (const ch of node.children || []) {
            html += renderNode(ch, true);
          }
          return html;
        };
        treeEl.innerHTML = state.zoneTree.map((n) => renderNode(n, false)).join("") || `<p class="muted">No zones yet.</p>`;
      }
    } catch (e) {
      showToast(`Could not load zones: ${e.message}`);
    }
  }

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

  window._showLotLabel = (lotId, title, code) => {
    const imgUrl = apiUrl(`api/labels/lot/${lotId}.png?t=${Date.now()}`);
    openModal(
      `QR Label: ${title}`,
      `<p class="muted">Formatted for Nelko P21 (14×40 mm @ 203 DPI). Short code: <strong>${esc(code)}</strong></p>
       <img src="${imgUrl}" class="label-preview" alt="QR Label">
       <div class="row-actions" style="justify-content:center;margin-top:12px;">
         <a class="btn btn-outline" style="width:auto;" href="${imgUrl}" download="label-${esc(code)}.png">Download PNG</a>
         <button class="btn btn-teal" onclick="window._printLot(${lotId})">Print to P21</button>
       </div>`
    );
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
      const list = document.getElementById("items-list");
      if (!data.items.length) {
        list.innerHTML = `<div class="empty-state"><strong>No items found</strong><p class="mt-6">Tap <strong>Snap</strong> below to add groceries, leftovers, or household supplies.</p></div>`;
        return;
      }

      list.innerHTML = data.items.map((item) => {
        const barClass = item.is_low ? (item.total_qty <= 0 ? "bf-red" : "bf-amber") : "bf-green";
        const badges = [];
        if (item.is_low) badges.push(`<span class="badge b-red">Low</span>`);
        if (item.days_left !== null) {
          if (item.days_left < 0) badges.push(`<span class="badge b-red">Expired</span>`);
          else if (item.days_left <= 3) badges.push(`<span class="badge b-amber">${item.days_left}d left</span>`);
          else if (item.days_left <= 7) badges.push(`<span class="badge b-gray">${item.days_left}d</span>`);
        }
        if (item.opened_count > 0) badges.push(`<span class="badge b-blue">Opened</span>`);
        if (item.leftover_count > 0) badges.push(`<span class="badge b-gray">Leftover</span>`);
        const priceText = item.latest_price ? ` · $${Number(item.latest_price.price).toFixed(2)}` : "";
        return `
          <div class="item-card" onclick="window._openItemDetail(${item.id})">
            <div class="item-top">
              <div>
                <div class="item-title">${esc(item.name)}</div>
                <div class="item-meta">${esc(item.zone_name || item.category)} · ${item.total_qty} ${esc(item.unit)} (par ${item.par_level})${priceText}</div>
              </div>
              <div class="badges">${badges.join("") || `<span class="badge b-green">Stocked</span>`}</div>
            </div>
            <div class="bar-track"><div class="bar-fill ${barClass}" style="width:${Math.max(4, item.stock_pct)}%;"></div></div>
          </div>`;
      }).join("");
    } catch (e) {
      showToast(`Failed to load pantry: ${e.message}`);
    }
  }

  document.getElementById("pantry-search").addEventListener("input", (e) => {
    state.searchQuery = e.target.value.trim();
    loadPantry();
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

  // Item Detail Modal (Lots, Label Preview, Price History, Delete)
  window._openItemDetail = async (itemId) => {
    try {
      const item = await apiFetch(`api/items/${itemId}`);
      const lotsHtml = (item.lots || []).length
        ? item.lots.map((l) => `
          <div class="zone-row">
            <div>
              <strong>${l.quantity} ${esc(item.unit)}</strong> · <code>${esc(l.short_code)}</code>
              <div class="muted">${esc(l.status)}${l.effective_expiry ? ` · Exp ${esc(l.effective_expiry.slice(0, 10))}` : ""}${l.notes ? ` · ${esc(l.notes)}` : ""}</div>
            </div>
            <div class="row-actions">
              <button class="btn btn-outline btn-sm" style="width:auto;" onclick="window._showLotLabel(${l.id}, '${esc(item.name).replace(/'/g, "\\'")}', '${esc(l.short_code)}')">QR</button>
              <button class="btn btn-amber btn-sm" onclick="window._quickLotAction('${esc(l.short_code)}','open',${item.id})">Open</button>
              <button class="btn btn-green btn-sm" onclick="window._quickLotAction('${esc(l.short_code)}','consume',${item.id})">-1</button>
            </div>
          </div>`).join("")
        : `<p class="muted">No active stock lots. Out of stock!</p>`;

      const prices = item.price_history || [];
      const priceHtml = prices.length
        ? `<table class="price-table"><thead><tr><th>Date</th><th>Store</th><th>Price</th><th>Unit</th></tr></thead><tbody>` +
          prices.map((p) => `<tr><td>${esc(p.purchased_at)}</td><td>${esc(p.store || "—")}</td><td>$${Number(p.price).toFixed(2)}</td><td>$${Number(p.unit_price ?? p.price).toFixed(2)}</td></tr>`).join("") +
          `</tbody></table>`
        : `<p class="muted mt-6">No prices logged yet — add a receipt or price to track inflation &amp; compare stores.</p>`;

      openModal(
        item.name,
        `<div class="badges" style="justify-content:flex-start;margin-bottom:10px;">
           <span class="badge b-gray">${esc(item.zone_name || item.category)}</span>
           <span class="badge b-gray">Par: ${item.par_level} · Buy: ${item.restock_qty}</span>
           ${item.open_shelf_life_days ? `<span class="badge b-blue">Good ${item.open_shelf_life_days}d after opening</span>` : ""}
           ${item.barcode ? `<span class="badge b-gray">UPC: ${esc(item.barcode)}</span>` : ""}
         </div>
         <h3 class="mt-8">Active Lots</h3>
         <div class="mt-8">${lotsHtml}</div>
         <div class="row-actions mt-12">
           <button class="btn btn-teal btn-sm" onclick="window._quickRestockLot(${item.id})">+ Add Stock (+1)</button>
           <button class="btn btn-red btn-sm" onclick="window._deleteItem(${item.id})">Delete Item</button>
         </div>
         <hr class="divider mt-16">
         <h3>Price History</h3>
         ${priceHtml}`
      );
    } catch (e) {
      showToast(e.message);
    }
  };

  window._quickLotAction = async (code, action, itemId) => {
    try {
      const res = await apiFetch(`api/scan/${code}/${action}`, { method: "POST" });
      showToast(res.message, res.action_id);
      await loadPantry();
      window._openItemDetail(itemId);
    } catch (e) {
      showToast(e.message);
    }
  };

  window._quickRestockLot = async (itemId) => {
    try {
      await apiFetch(`api/items/${itemId}/lots`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ quantity: 1 }),
      });
      showToast("Added +1 stock!");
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

  // Leftover form
  document.getElementById("lo-storage").addEventListener("change", (e) => {
    document.getElementById("lo-days").value = e.target.value === "freezer" ? 90 : 4;
  });
  document.getElementById("leftover-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await apiFetch("api/leftovers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: document.getElementById("lo-name").value.trim(),
          storage: document.getElementById("lo-storage").value,
          shelf_life_days: Number(document.getElementById("lo-days").value || 4),
          zone_id: document.getElementById("lo-zone").value ? Number(document.getElementById("lo-zone").value) : null,
        }),
      });
      document.getElementById("lo-name").value = "";
      loadPantry();
      window._showLotLabel(res.lot.id, res.name, res.lot.short_code);
    } catch (err) {
      showToast(err.message);
    }
  });

  // Manual Item Form
  document.getElementById("manual-item-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const numOrNull = (id) => {
      const v = document.getElementById(id).value;
      return v === "" ? null : Number(v);
    };
    try {
      const res = await apiFetch("api/items", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: document.getElementById("mi-name").value.trim(),
          initial_quantity: Number(document.getElementById("mi-qty").value || 1),
          unit: document.getElementById("mi-unit").value.trim() || "pcs",
          zone_id: numOrNull("mi-zone"),
          barcode: document.getElementById("mi-barcode").value.trim() || null,
          par_level: Number(document.getElementById("mi-par").value || 1),
          restock_qty: Number(document.getElementById("mi-restock").value || 1),
          expiry_date: document.getElementById("mi-expiry").value || null,
          open_shelf_life_days: numOrNull("mi-open-days"),
          price: numOrNull("mi-price"),
          store: document.getElementById("mi-store").value.trim() || null,
        }),
      });
      e.target.reset();
      showToast(`Saved ${res.name}!`);
      if (res.created_lot) {
        window._showLotLabel(res.created_lot.id, res.name, res.created_lot.short_code);
      }
      loadPantry();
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
        const firstLot = (res.active_lots || [])[0];
        out.innerHTML = `
          <div class="zone-row" style="flex-direction:column;align-items:stretch;">
            <div><strong>${esc(item.name)}</strong> <span class="badge b-green">Already in Pantry</span>
              <div class="muted">${res.total_qty} ${esc(item.unit)} · ${esc(item.zone_name)}</div>
            </div>
            <div class="row-actions mt-8">
              <button class="btn btn-teal btn-sm" onclick="window._quickRestockLot(${item.id})">+1 Restock</button>
              ${firstLot ? `<button class="btn btn-amber btn-sm" onclick="window._quickLotAction('${esc(firstLot.short_code)}','open',${item.id})">Mark Opened</button>
              <button class="btn btn-green btn-sm" onclick="window._quickLotAction('${esc(firstLot.short_code)}','consume',${item.id})">Consumed (-1)</button>` : ""}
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
        out.innerHTML = `<p class="muted">${esc(res.message || "Barcode not found.")} Try Manual Add or Product Photo!</p>`;
      }
    } catch (e) {
      out.innerHTML = `<p class="muted">Error: ${esc(e.message)}</p>`;
    }
  }
  document.getElementById("upc-lookup-btn").addEventListener("click", () => {
    const val = document.getElementById("upc-input").value.trim();
    if (val) lookupUPC(val);
  });

  // Camera Scanners (graceful fallback if library or camera unavailable)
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

  function startScanner(kind, onDecoded) {
    const box = document.getElementById(kind === "qr" ? "qr-camera-box" : "upc-camera-box");
    if (typeof Html5Qrcode === "undefined") {
      showToast("Camera library unavailable offline — use the text box instead.");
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
    ).catch((err) => {
      box.classList.add("hidden");
      showToast(`Camera unavailable: ${err}`);
    });
  }

  document.getElementById("upc-camera-btn").addEventListener("click", () => {
    startScanner("upc", (text) => {
      document.getElementById("upc-input").value = text;
      lookupUPC(text);
    });
  });

  document.getElementById("qr-camera-btn").addEventListener("click", () => {
    startScanner("qr", (text) => {
      const m = text.match(/\/([cb])\/([A-Za-z0-9]+)/);
      const code = m ? m[2].toUpperCase() : text.trim().toUpperCase();
      document.getElementById("scan-code-input").value = code;
      performScan(code);
    });
  });

  // Scan QR resolution & giant tactile card
  async function performScan(code) {
    const el = document.getElementById("scan-result");
    el.innerHTML = `<p class="muted">Loading ${esc(code)}…</p>`;
    try {
      const data = await apiFetch(`api/scan/${encodeURIComponent(code)}`);
      renderScanDetail(data);
    } catch (e) {
      el.innerHTML = `<div class="empty-state"><strong>Not Found</strong><p class="mt-6">${esc(e.message)}</p></div>`;
    }
  }

  function renderScanDetail(data) {
    const el = document.getElementById("scan-result");
    if (data.type === "bin") {
      const rows = (data.lots || []).map((l) => `
        <div class="zone-row">
          <div>
            <strong>${esc(l.item_name)}</strong> (${l.quantity} ${esc(l.item_unit)})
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
    const exp = lot.opened_expiry_date || lot.expiry_date;
    el.innerHTML = `
      <div class="scan-hero">
        <span class="badge ${lot.status === "consumed" ? "b-red" : lot.status === "opened" ? "b-amber" : "b-green"}">${esc(lot.status.toUpperCase())}</span>
        <h2 class="mt-8">${esc(item.name)}</h2>
        <p class="muted">${esc(zone ? zone.name : item.category)} · ${lot.quantity} ${esc(item.unit)} in this container · Code: <code>${esc(lot.short_code)}</code></p>
        ${exp ? `<p class="mt-6" style="font-size:13px;font-weight:700;color:#B45309;">Best by ${esc(exp.slice(0, 10))}</p>` : ""}
        <div class="scan-actions">
          <button class="btn btn-amber btn-lg" onclick="window._scanAct('${esc(lot.short_code)}','open')">Mark Opened</button>
          <button class="btn btn-green btn-lg" onclick="window._scanAct('${esc(lot.short_code)}','consume')">Consumed (-1)</button>
          <button class="btn btn-outline" onclick="window._showLotLabel(${lot.id}, '${esc(item.name).replace(/'/g, "\\'")}', '${esc(lot.short_code)}')">View 14×40 mm QR Label</button>
        </div>
      </div>`;
  }

  window._scanAct = async (code, action) => {
    try {
      const res = await apiFetch(`api/scan/${encodeURIComponent(code)}/${action}`, { method: "POST" });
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
    if (code) performScan(code);
  });

  // AI Receipt Scanning
  document.getElementById("receipt-parse-btn").addEventListener("click", async () => {
    const input = document.getElementById("receipt-file");
    const status = document.getElementById("receipt-status");
    const results = document.getElementById("receipt-results");
    if (!input.files.length) {
      showToast("Pick or snap a receipt photo first.");
      return;
    }
    status.textContent = "Analyzing receipt with AI…";
    results.innerHTML = "";
    const fd = new FormData();
    fd.append("file", input.files[0]);
    try {
      const data = await apiFetch("api/ai/receipt", { method: "POST", body: fd });
      state.receiptData = data;
      const items = data.items || [];
      status.textContent = `Found ${items.length} item(s)${data.store ? ` at ${data.store}` : ""} (${data.provider}).`;
      if (!items.length) return;
      results.innerHTML =
        items.map((it, idx) => `
          <label class="zone-row" style="cursor:pointer;">
            <div style="display:flex;align-items:center;gap:10px;">
              <input type="checkbox" class="rec-check" data-idx="${idx}" checked style="width:18px;height:18px;accent-color:#0D9488;">
              <div>
                <strong>${esc(it.name)}</strong>
                <div class="muted">${it.quantity || 1} ${esc(it.unit || "pcs")} · ${esc(it.suggested_zone || it.category || "Pantry")}${it.price != null ? ` · $${Number(it.price).toFixed(2)}` : ""}</div>
              </div>
            </div>
          </label>`).join("") +
        `<button class="btn btn-teal btn-lg mt-12" id="receipt-save-btn">Save Selected to Pantry</button>`;
      document.getElementById("receipt-save-btn").addEventListener("click", async () => {
        const chosen = [];
        document.querySelectorAll(".rec-check").forEach((cb) => {
          if (cb.checked) chosen.push(items[Number(cb.dataset.idx)]);
        });
        if (!chosen.length) return;
        const saved = await apiFetch("api/items/batch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            store: data.store || null,
            purchased_at: data.purchased_at || null,
            items: chosen,
          }),
        });
        showToast(`Imported ${saved.created_count} item(s)!`);
        results.innerHTML = "";
        status.textContent = "";
        loadPantry();
      });
    } catch (e) {
      status.textContent = e.message;
    }
  });

  // AI Product Photo Identification
  document.getElementById("product-parse-btn").addEventListener("click", async () => {
    const input = document.getElementById("product-file");
    const status = document.getElementById("product-status");
    const out = document.getElementById("product-result");
    if (!input.files.length) {
      showToast("Pick or snap a product photo first.");
      return;
    }
    status.textContent = "Identifying product…";
    out.innerHTML = "";
    const fd = new FormData();
    fd.append("file", input.files[0]);
    try {
      const p = await apiFetch("api/ai/product", { method: "POST", body: fd });
      status.textContent = `Identified via ${p.provider}`;
      out.innerHTML = `
        <div class="zone-row" style="flex-direction:column;align-items:stretch;">
          <div><strong>${esc(p.name)}</strong><div class="muted">${esc(p.suggested_zone || p.category)} · ${esc(p.unit || "pcs")}</div></div>
          <button class="btn btn-teal mt-8" id="save-photo-item">Add to Pantry</button>
        </div>`;
      document.getElementById("save-photo-item").addEventListener("click", async () => {
        const created = await apiFetch("api/items", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: p.name,
            category: p.suggested_zone || p.category || "Pantry",
            unit: p.unit || "pcs",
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

  // Grocery & Google Keep Sync
  async function loadGrocery() {
    try {
      const data = await apiFetch("api/grocery");
      const banner = document.getElementById("grocery-sync-banner");
      if (data.ha_configured) {
        banner.innerHTML = `Connected to <strong>${esc(data.ha_todo_entity)}</strong> · ${data.pending_count} pending (${data.unsynced_count} waiting to sync).`;
      } else {
        banner.innerHTML = `Local queue active (${data.pending_count} pending). Add your Home Assistant token in <strong>Settings</strong> to sync with Google Keep!`;
      }
      const el = document.getElementById("grocery-list");
      if (!data.items.length) {
        el.innerHTML = `<p class="muted">Your grocery list is empty. Items automatically appear here when stock drops below par level.</p>`;
        return;
      }
      el.innerHTML = data.items.map((g) => `
        <div class="grocery-row ${g.status === "done" ? "done" : ""}">
          <div>
            <div class="g-name">${esc(g.item_name)}${g.quantity > 1 ? ` × ${g.quantity}` : ""}</div>
            <div class="muted">${g.ha_synced ? "Synced to Keep ✓" : g.last_error ? `Sync error: ${esc(g.last_error)}` : "Pending sync"}</div>
          </div>
          <div class="row-actions">
            ${g.status === "pending" ? `<button class="btn btn-green btn-sm" onclick="window._groceryDone(${g.id})">Got It</button>` : ""}
            <button class="btn btn-outline btn-sm" style="width:auto;" onclick="window._groceryDel(${g.id})">×</button>
          </div>
        </div>`).join("");
    } catch (e) {
      showToast(e.message);
    }
  }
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
      body: JSON.stringify({ item_name: name, quantity: qty, sync_now: true }),
    });
    document.getElementById("grocery-input").value = "";
    document.getElementById("grocery-qty").value = 1;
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
                `<button class="missing-pill" onclick="window._addMissing('${esc(mi).replace(/'/g, "\\'")}')">+ Keep: ${esc(mi)}</button>`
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
      body: JSON.stringify({ item_name: name, quantity: 1, sync_now: true }),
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
      document.getElementById("set-gemini-model").value = s.gemini_model || "gemini-2.5-flash";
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
      msg.textContent = res.connected
        ? `Connected! Found ${(res.todo_entities || []).length} todo list(s).`
        : res.message;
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

  async function refreshAll() {
    await Promise.all([loadZones(), loadPantry(), loadSettings()]);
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
    if (mode === "auto") {
      delete document.documentElement.dataset.theme;
    } else {
      document.documentElement.dataset.theme = mode;
    }
    try {
      localStorage.setItem(THEME_KEY, mode);
    } catch (e) {}

    const active = effectiveTheme(mode);
    const isDark = active === "dark";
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
    const next = effectiveTheme(currentPref) === "dark" ? "light" : "dark";
    applyTheme(next);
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
