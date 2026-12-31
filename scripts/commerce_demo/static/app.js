(function () {
  "use strict";

  const PRODUCT_IMAGES = {
    "sku-001": "/static/sku-001.webp",
    "sku-002": "/static/sku-002.webp",
    "sku-003": "/static/sku-003.webp",
  };

  const state = {
    catalog: [],
    category: "all",
    query: "",
    orderIds: new Map(),
    paymentHolds: new Map(),
    holdTimer: null,
    catalogReady: false,
    cart: new Map(), // sku -> quantity
    draftQty: new Map(), // sku -> stepper value
    receipts: [],
    submitting: false,
    toastTimer: null,
  };

  const vndFmt = new Intl.NumberFormat("vi-VN", {
    style: "currency",
    currency: "VND",
    maximumFractionDigits: 0,
  });

  const els = {
    refreshBtn: document.getElementById("refresh-btn"),
    cartToggle: document.getElementById("cart-toggle"),
    heroCartBtn: document.getElementById("hero-cart-btn"),
    cartClose: document.getElementById("cart-close"),
    cartCount: document.getElementById("cart-count"),
    cartDrawer: document.getElementById("cart-drawer"),
    drawerSubtitle: document.getElementById("drawer-subtitle"),
    cartItems: document.getElementById("cart-items"),
    summaryQty: document.getElementById("summary-qty"),
    summaryVnd: document.getElementById("summary-vnd"),
    openConfirmBtn: document.getElementById("open-confirm-btn"),
    catalogCount: document.getElementById("catalog-count"),
    filterButtons: Array.from(document.querySelectorAll(".pill-btn")),
    searchInput: document.getElementById("search-input"),
    searchClear: document.getElementById("search-clear"),
    resetFiltersBtn: document.getElementById("reset-filters-btn"),
    emptyFilter: document.getElementById("empty-filter"),
    productGrid: document.getElementById("product-grid"),
    globalAlert: document.getElementById("global-alert"),
    navOrdersLink: document.getElementById("nav-orders-link"),
    ordersSection: document.getElementById("orders"),
    receiptList: document.getElementById("receipt-list"),
    clearReceiptsBtn: document.getElementById("clear-receipts-btn"),
    backdrop: document.getElementById("backdrop"),
    confirmModal: document.getElementById("confirm-modal"),
    confirmClose: document.getElementById("confirm-close"),
    confirmCancel: document.getElementById("confirm-cancel-btn"),
    confirmItems: document.getElementById("confirm-items"),
    confirmVnd: document.getElementById("confirm-vnd"),
    confirmError: document.getElementById("confirm-error"),
    confirmSubmit: document.getElementById("confirm-submit-btn"),
    confirmSubmitText: document.getElementById("confirm-submit-text"),
    toast: document.getElementById("toast"),
  };

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (k === "class") node.className = v;
        else if (k === "text") node.textContent = v;
        else node.setAttribute(k, v);
      }
    }
    if (children) {
      for (const child of children) {
        if (child) node.appendChild(child);
      }
    }
    return node;
  }

  function svgEl(tag, attrs, children) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        node.setAttribute(k, v);
      }
    }
    if (children) {
      for (const child of children) node.appendChild(child);
    }
    return node;
  }

  function createFallbackArt(kind, label) {
    const aria = label || "Hình minh họa sản phẩm";
    if (kind === "keyboard") {
      return svgEl("svg", { class: "fallback-art", viewBox: "0 0 220 120", role: "img", "aria-label": aria }, [
        svgEl("rect", { x: "10", y: "22", width: "200", height: "78", rx: "12", fill: "#0b1220" }),
        svgEl("rect", { x: "18", y: "30", width: "184", height: "62", rx: "8", fill: "#1e293b" }),
        ...Array.from({ length: 10 }, (_, i) =>
          svgEl("rect", {
            x: String(25 + i * 17),
            y: "37",
            width: "13",
            height: "12",
            rx: "2.5",
            fill: i === 9 ? "#1d4ed8" : "#f8fafc",
          })
        ),
        ...Array.from({ length: 9 }, (_, i) =>
          svgEl("rect", {
            x: String(30 + i * 17.5),
            y: "54",
            width: "13",
            height: "12",
            rx: "2.5",
            fill: "#e2e8f0",
          })
        ),
        svgEl("rect", { x: "25", y: "71", width: "28", height: "12", rx: "2.5", fill: "#2563eb" }),
        svgEl("rect", { x: "58", y: "71", width: "92", height: "12", rx: "2.5", fill: "#f8fafc" }),
        svgEl("rect", { x: "155", y: "71", width: "39", height: "12", rx: "2.5", fill: "#e2e8f0" }),
      ]);
    }
    if (kind === "mouse") {
      return svgEl("svg", { class: "fallback-art", viewBox: "0 0 220 120", role: "img", "aria-label": aria }, [
        svgEl("ellipse", { cx: "110", cy: "102", rx: "48", ry: "8", fill: "#cbd5e1" }),
        svgEl("rect", { x: "78", y: "14", width: "64", height: "86", rx: "32", fill: "#0b1220" }),
        svgEl("rect", { x: "83", y: "19", width: "54", height: "76", rx: "27", fill: "#1e293b" }),
        svgEl("line", { x1: "110", y1: "19", x2: "110", y2: "52", stroke: "#475569", "stroke-width": "2" }),
        svgEl("rect", { x: "106", y: "30", width: "8", height: "18", rx: "4", fill: "#2563eb" }),
        svgEl("circle", { cx: "110", cy: "72", r: "4", fill: "#e2e8f0" }),
      ]);
    }
    return svgEl("svg", { class: "fallback-art", viewBox: "0 0 220 120", role: "img", "aria-label": aria }, [
      svgEl("path", { d: "M12 60 H58", stroke: "#0b1220", "stroke-width": "6", "stroke-linecap": "round" }),
      svgEl("rect", { x: "2", y: "53", width: "16", height: "14", rx: "3", fill: "#2563eb" }),
      svgEl("rect", { x: "56", y: "34", width: "152", height: "52", rx: "12", fill: "#0b1220" }),
      svgEl("rect", { x: "63", y: "41", width: "138", height: "38", rx: "8", fill: "#334155" }),
      svgEl("rect", { x: "76", y: "54", width: "22", height: "12", rx: "2", fill: "#0b1220", stroke: "#94a3b8", "stroke-width": "1.5" }),
      svgEl("rect", { x: "108", y: "54", width: "22", height: "12", rx: "2", fill: "#0b1220", stroke: "#94a3b8", "stroke-width": "1.5" }),
      svgEl("rect", { x: "140", y: "55", width: "18", height: "10", rx: "4", fill: "#0b1220", stroke: "#3b82f6", "stroke-width": "1.5" }),
      svgEl("circle", { cx: "182", cy: "60", r: "4.5", fill: "#e2e8f0" }),
    ]);
  }

  function createMediaFrame(sku, artKind, altText) {
    const frame = el("div", { class: "media-frame" });
    const src = PRODUCT_IMAGES[sku];
    if (src) {
      const img = el("img", {
        src,
        alt: altText,
        loading: "eager",
        decoding: "async",
      });
      img.addEventListener("error", () => {
        frame.textContent = "";
        frame.appendChild(createFallbackArt(artKind, altText));
      }, { once: true });
      frame.appendChild(img);
    } else {
      frame.appendChild(createFallbackArt(artKind, altText));
    }
    return frame;
  }

  function showToast(message) {
    els.toast.textContent = message;
    els.toast.classList.remove("hidden");
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      els.toast.classList.add("hidden");
    }, 3200);
  }

  function setGlobalAlert(message, withRetry) {
    els.globalAlert.textContent = "";
    if (!message) {
      els.globalAlert.classList.add("hidden");
      return;
    }
    els.globalAlert.appendChild(el("span", { text: message }));
    if (withRetry) {
      const retryBtn = el("button", { type: "button", class: "btn btn-secondary btn-sm", text: "Thử lại" });
      retryBtn.addEventListener("click", () => {
        void loadCatalog();
      });
      els.globalAlert.appendChild(retryBtn);
    }
    els.globalAlert.classList.remove("hidden");
  }

  function stockLabel(item) {
    if (item.stock_status === "in_stock") return `Còn ${item.stock}`;
    if (item.stock_status === "out_of_stock") return "Hết hàng";
    if (item.stock_status === "not_seeded") return "Chưa mở bán";
    return "Chưa cập nhật";
  }

  function normalizeText(value) {
    return (value || "")
      .toLowerCase()
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "");
  }

  function makeRequestId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return `req-${window.crypto.randomUUID()}`;
    }
    return `req-${Date.now()}-${Math.random().toString(16).slice(2, 12)}`;
  }

  function findItem(sku) {
    return state.catalog.find((item) => item.sku === sku);
  }

  function filteredCatalog() {
    const q = normalizeText(state.query.trim());
    return state.catalog.filter((item) => {
      if (state.category !== "all" && item.category !== state.category) return false;
      if (!q) return true;
      const haystack = normalizeText(`${item.name} ${item.english_name || ""} ${item.category || ""} ${item.sku}`);
      return haystack.includes(q);
    });
  }

  function cartTotals() {
    let qty = 0;
    let vnd = 0;
    for (const [sku, count] of state.cart.entries()) {
      const item = findItem(sku);
      if (!item) continue;
      qty += count;
      vnd += item.price_vnd * count;
    }
    return { qty, vnd };
  }

  async function loadCatalog() {
    setGlobalAlert("", false);
    try {
      const resp = await fetch("/api/catalog", { headers: { Accept: "application/json" } });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (!Array.isArray(data.items) || [...state.cart.keys()].some(
        (sku) => !data.items.some((item) => item.sku === sku)
      )) throw new Error("Incomplete catalog");
      state.catalog = data.items;
      state.catalogReady = true;
      for (const item of state.catalog) {
        if (!state.draftQty.has(item.sku)) state.draftQty.set(item.sku, 1);
        const existing = state.cart.get(item.sku) || 0;
        // Missing inventory is not proof that this item is sold out.
        if (item.stock_status === "unavailable") continue;
        if (!item.available && existing > 0) {
          state.cart.delete(item.sku);
        } else if (typeof item.stock === "number" && existing > item.stock) {
          state.cart.set(item.sku, item.stock);
        }
      }
      if (data.inventory_degraded) {
        setGlobalAlert("Tạm thời chưa đồng bộ được số lượng tồn kho mới nhất. Vui lòng thử lại sau ít phút.", true);
      }
      renderCatalog();
      renderCart();
    } catch (_err) {
      state.catalogReady = false;
      els.catalogCount.textContent = "Chưa tải được";
      setGlobalAlert("Không thể tải danh sách sản phẩm lúc này. Vui lòng thử lại.", true);
      els.productGrid.textContent = "";
    }
  }

  function renderCatalog() {
    const items = filteredCatalog();
    els.catalogCount.textContent = `${items.length} sản phẩm`;
    els.productGrid.textContent = "";

    if (items.length === 0) {
      els.emptyFilter.classList.remove("hidden");
      return;
    }
    els.emptyFilter.classList.add("hidden");

    for (const item of items) {
      const maxQty = item.available && typeof item.stock === "number" ? Math.min(100, item.stock) : 0;
      let currentQty = state.draftQty.get(item.sku) || 1;
      if (maxQty > 0 && currentQty > maxQty) currentQty = maxQty;
      if (maxQty === 0) currentQty = 0;
      state.draftQty.set(item.sku, currentQty || 1);

      const qtyVal = el("span", { class: "qty-val", text: String(currentQty) });
      const decBtn = el("button", {
        type: "button",
        class: "qty-btn",
        "aria-label": `Giảm số lượng ${item.name}`,
        text: "−",
      });
      const incBtn = el("button", {
        type: "button",
        class: "qty-btn",
        "aria-label": `Tăng số lượng ${item.name}`,
        text: "+",
      });
      if (!item.available) {
        decBtn.disabled = true;
        incBtn.disabled = true;
      }
      decBtn.addEventListener("click", () => {
        const next = Math.max(1, (state.draftQty.get(item.sku) || 1) - 1);
        state.draftQty.set(item.sku, next);
        qtyVal.textContent = String(next);
      });
      incBtn.addEventListener("click", () => {
        const next = Math.min(maxQty || 1, (state.draftQty.get(item.sku) || 1) + 1);
        state.draftQty.set(item.sku, next);
        qtyVal.textContent = String(next);
      });

      const addBtn = el("button", {
        type: "button",
        class: "btn btn-primary btn-add",
        text: item.available ? "Thêm vào giỏ" : stockLabel(item),
      });
      addBtn.disabled = !item.available;
      addBtn.addEventListener("click", () => {
        const pick = state.draftQty.get(item.sku) || 1;
        const already = state.cart.get(item.sku) || 0;
        const next = already + pick;
        if (next > maxQty) {
          showToast(`Chỉ còn ${maxQty} sản phẩm ${item.name}.`);
          return;
        }
        state.cart.set(item.sku, next);
        renderCart();
        showToast(`Đã thêm ${pick} × ${item.name} vào giỏ hàng.`);
      });

      const mediaWrap = el("div", { class: "product-media" }, [
        createMediaFrame(item.sku, item.art, item.name),
      ]);
      if (item.badge) {
        mediaWrap.appendChild(el("span", { class: "product-tag", text: item.badge }));
      }

      const bodyChildren = [
        el("div", { class: "product-meta" }, [
          el("span", { class: "product-category", text: item.category || "Phụ kiện" }),
          el("span", { class: `stock-pill stock-${item.stock_status}` }, [
            el("span", { class: "stock-dot", "aria-hidden": "true" }),
            el("span", { text: stockLabel(item) }),
          ]),
        ]),
        el("h3", { class: "product-title", text: item.name }),
        el("p", { class: "product-desc", text: item.description }),
      ];

      if (!item.available && item.stock_status === "unavailable") {
        bodyChildren.push(el("p", { class: "product-note", text: "Không thể kiểm tra tồn kho sản phẩm này lúc này." }));
      } else if (item.stock_status === "not_seeded") {
        bodyChildren.push(el("p", { class: "product-note", text: "Sản phẩm hiện chưa sẵn sàng để đặt mua." }));
      }

      bodyChildren.push(
        el("div", { class: "product-price-row" }, [
          el("span", { class: "price-vnd tabular", text: vndFmt.format(item.price_vnd) }),
          el("span", { class: "product-sku", text: item.sku.toUpperCase() }),
        ]),
        el("div", { class: "product-actions" }, [
          el("div", { class: "qty-stepper" }, [decBtn, qtyVal, incBtn]),
          addBtn,
        ])
      );

      els.productGrid.appendChild(
        el("article", { class: "product-card" }, [
          mediaWrap,
          el("div", { class: "product-body" }, bodyChildren),
        ])
      );
    }
  }

  function renderCart() {
    const totals = cartTotals();
    els.cartCount.textContent = String(totals.qty);
    els.drawerSubtitle.textContent = `${totals.qty} sản phẩm`;
    els.summaryQty.textContent = `${totals.qty} sản phẩm`;
    els.summaryVnd.textContent = vndFmt.format(totals.vnd);
    els.openConfirmBtn.disabled = totals.qty === 0 || state.submitting;

    els.cartItems.textContent = "";
    if (totals.qty === 0) {
      els.cartItems.appendChild(
        el("div", { class: "drawer-empty" }, [
          svgEl("svg", { class: "icon icon-lg", viewBox: "0 0 24 24", "aria-hidden": "true", fill: "none", stroke: "currentColor", "stroke-width": "1.6", "stroke-linecap": "round", "stroke-linejoin": "round" }, [
            svgEl("path", { d: "M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z" }),
            svgEl("path", { d: "M3 6h18" }),
            svgEl("path", { d: "M16 10a4 4 0 0 1-8 0" }),
          ]),
          el("p", { text: "Giỏ hàng đang trống" }),
          el("span", { class: "muted", text: "Chọn sản phẩm yêu thích để thêm vào giỏ." }),
        ])
      );
      return;
    }

    for (const [sku, count] of state.cart.entries()) {
      const item = findItem(sku);
      if (!item) continue;
      const maxQty = typeof item.stock === "number" ? Math.min(100, item.stock) : count;

      const decBtn = el("button", { type: "button", class: "qty-btn", "aria-label": `Giảm ${item.name}`, text: "−" });
      const incBtn = el("button", { type: "button", class: "qty-btn", "aria-label": `Tăng ${item.name}`, text: "+" });
      const rmBtn = el("button", { type: "button", class: "cart-remove", text: "Xóa" });

      decBtn.addEventListener("click", () => {
        if (count <= 1) state.cart.delete(sku);
        else state.cart.set(sku, count - 1);
        renderCart();
      });
      incBtn.addEventListener("click", () => {
        if (count >= maxQty) {
          showToast(`Số lượng tối đa hiện có là ${maxQty}.`);
          return;
        }
        state.cart.set(sku, count + 1);
        renderCart();
      });
      rmBtn.addEventListener("click", () => {
        state.cart.delete(sku);
        renderCart();
      });

      els.cartItems.appendChild(
        el("div", { class: "cart-line" }, [
          el("div", { class: "cart-thumb" }, [createMediaFrame(item.sku, item.art, item.name)]),
          el("div", { class: "cart-line-content" }, [
            el("div", { class: "cart-line-top" }, [
              el("div", null, [
                el("div", { class: "cart-line-title", text: item.name }),
                el("div", { class: "cart-line-meta tabular", text: `${vndFmt.format(item.price_vnd)} / sản phẩm` }),
              ]),
              rmBtn,
            ]),
            el("div", { class: "cart-line-bottom" }, [
              el("div", { class: "qty-stepper" }, [
                decBtn,
                el("span", { class: "qty-val", text: String(count) }),
                incBtn,
              ]),
              el("strong", { class: "tabular", text: vndFmt.format(item.price_vnd * count) }),
            ]),
          ]),
        ])
      );
    }
  }

  function renderReceipts() {
    if (state.receipts.length === 0) {
      els.ordersSection.classList.add("hidden");
      els.navOrdersLink.classList.add("hidden");
      els.receiptList.textContent = "";
      return;
    }
    els.ordersSection.classList.remove("hidden");
    els.navOrdersLink.classList.remove("hidden");
    els.receiptList.textContent = "";

    for (const r of state.receipts) {
      if (r.ok) {
        els.receiptList.appendChild(
          el("article", { class: "receipt-card" }, [
            el("div", { class: "receipt-head" }, [
              el("strong", { text: `${r.name} × ${r.quantity}` }),
              el("span", { class: "stock-pill stock-in_stock" }, [
                el("span", { class: "stock-dot", "aria-hidden": "true" }),
                el("span", { text: "Đặt hàng thành công" }),
              ]),
            ]),
            el("div", { class: "receipt-grid" }, [
              el("div", { class: "receipt-field" }, [
                el("span", { text: "Mã đơn hàng" }),
                el("strong", { text: r.checkout_id }),
              ]),
              el("div", { class: "receipt-field" }, [
                el("span", { text: "Mã thanh toán" }),
                el("strong", { text: r.payment_id }),
              ]),
              el("div", { class: "receipt-field" }, [
                el("span", { text: "Tổng thanh toán" }),
                el("strong", { class: "tabular", text: vndFmt.format(r.total_vnd) }),
              ]),
            ]),
          ])
        );
      } else {
        els.receiptList.appendChild(
          el("article", { class: "receipt-card receipt-error" }, [
            el("div", { class: "receipt-head" }, [
              el("strong", { text: `${r.name} × ${r.quantity}` }),
              el("span", { class: "stock-pill stock-unavailable" }, [
                el("span", { class: "stock-dot", "aria-hidden": "true" }),
                el("span", { text: "Chưa hoàn tất" }),
              ]),
            ]),
            el("p", { class: "product-note", text: r.message }),
          ])
        );
      }
    }
  }

  function openCartDrawer() {
    els.cartDrawer.classList.add("open");
    els.cartDrawer.setAttribute("aria-hidden", "false");
    els.cartToggle.setAttribute("aria-expanded", "true");
    els.backdrop.classList.remove("hidden");
    els.cartClose.focus();
  }

  function closeCartDrawer() {
    els.cartDrawer.classList.remove("open");
    els.cartDrawer.setAttribute("aria-hidden", "true");
    els.cartToggle.setAttribute("aria-expanded", "false");
    if (els.confirmModal.classList.contains("hidden")) {
      els.backdrop.classList.add("hidden");
    }
  }

  function openConfirmModal() {
    const totals = cartTotals();
    if (totals.qty === 0 || state.submitting) return;
    els.confirmError.classList.add("hidden");
    els.confirmError.textContent = "";
    renderConfirmation();
    closeCartDrawer();
    els.backdrop.classList.remove("hidden");
    els.confirmModal.classList.remove("hidden");
    (els.confirmSubmit.disabled ? els.confirmCancel : els.confirmSubmit).focus();
  }

  function needsStockUpdate() {
    return !state.catalogReady || [...state.cart.keys()].some((sku) => !findItem(sku)?.available);
  }

  function paymentHoldUntil() {
    return Math.max(0, ...[...state.cart.keys()].map((sku) => state.paymentHolds.get(sku) || 0));
  }

  function renderConfirmation() {
    els.confirmItems.textContent = "";
    for (const [sku, count] of state.cart.entries()) {
      const item = findItem(sku);
      if (!item) continue;
      els.confirmItems.appendChild(
        el("div", { class: "confirm-item" }, [
          el("span", { text: `${item.name} × ${count}` }),
          el("strong", { class: "tabular", text: vndFmt.format(item.price_vnd * count) }),
        ])
      );
    }
    els.confirmVnd.textContent = vndFmt.format(cartTotals().vnd);

    clearTimeout(state.holdTimer);
    const remaining = paymentHoldUntil() - Date.now();
    const refresh = needsStockUpdate();
    els.confirmSubmit.disabled = state.submitting || (!refresh && remaining > 0);
    els.confirmSubmitText.textContent = refresh ? "Cập nhật tồn kho"
      : remaining > 0 ? "Chờ xác nhận" : "Đặt hàng ngay";
    if (remaining > 0) {
      els.confirmError.textContent = "Chưa xác nhận được đơn hàng. Vui lòng kiểm tra giao dịch trước khi đặt lại. "
        + "Tạm khóa đặt lại sản phẩm này trong " + Math.ceil(remaining / 60000) + " phút.";
      state.holdTimer = setTimeout(() => {
        if (state.submitting) return;
        els.confirmError.textContent = "Vui lòng kiểm tra giao dịch trước khi đặt lại.";
        renderConfirmation();
      }, Math.min(remaining, 60000));
    }
    if (refresh) {
      els.confirmError.textContent += " Chưa cập nhật được tồn kho. Giỏ hàng vẫn được giữ.";
    }
    if (refresh || remaining > 0) els.confirmError.classList.remove("hidden");
  }

  function closeConfirmModal() {
    if (state.submitting) return;
    clearTimeout(state.holdTimer);
    els.confirmModal.classList.add("hidden");
    els.backdrop.classList.add("hidden");
    els.cartToggle.focus();
  }

  async function submitOrders() {
    if (state.submitting || state.cart.size === 0) return;
    const refresh = needsStockUpdate();
    if (!refresh && paymentHoldUntil() > Date.now()) return;
    state.submitting = true;
    els.confirmSubmit.disabled = true;
    els.confirmCancel.disabled = true;
    els.confirmClose.disabled = true;
    els.openConfirmBtn.disabled = true;
    els.confirmSubmitText.textContent = refresh ? "Đang cập nhật..." : "Đang xử lý...";
    els.confirmError.textContent = "";
    els.confirmError.classList.add("hidden");

    // Refresh is GET-only. The customer must explicitly confirm any new total.
    const lines = refresh ? [] : Array.from(state.cart.entries());
    let anyFailure = false;
    let successCount = 0;

    for (const [sku, quantity] of lines) {
      const item = findItem(sku);
      const name = item ? item.name : sku;
      const key = JSON.stringify([sku, quantity]);
      if (!state.orderIds.has(key)) state.orderIds.set(key, makeRequestId());
      try {
        const resp = await fetch("/api/checkout", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({
            sku,
            quantity,
            client_request_id: state.orderIds.get(key),
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok && data.checkout_id && data.payment_id) {
          state.receipts.unshift({ ok: true, ...data });
          state.cart.delete(sku);
          state.orderIds.delete(key);
          successCount += 1;
        } else {
          anyFailure = true;
          if (resp.status >= 500 && data.order_hold_seconds > 0) {
            state.paymentHolds.set(sku, Date.now() + data.order_hold_seconds * 1000);
          }
          const msg = data.message || "Không thể hoàn tất đơn hàng. Vui lòng thử lại.";
          state.receipts.unshift({ ok: false, sku, name, quantity, message: msg });
          els.confirmError.textContent = msg;
          els.confirmError.classList.remove("hidden");
          break;
        }
      } catch (_err) {
        anyFailure = true;
        const msg = "Mất kết nối. Chưa xác nhận được trạng thái đơn hàng.";
        state.receipts.unshift({ ok: false, sku, name, quantity, message: msg });
        els.confirmError.textContent = msg;
        els.confirmError.classList.remove("hidden");
        break;
      }
    }

    await loadCatalog();
    state.submitting = false;
    els.confirmSubmit.disabled = false;
    els.confirmCancel.disabled = false;
    els.confirmClose.disabled = false;
    els.confirmSubmitText.textContent = "Đặt hàng ngay";

    renderCart();
    renderReceipts();

    if (anyFailure || refresh) {
      if (state.cart.size) renderConfirmation();
      else closeConfirmModal();
    } else {
      closeConfirmModal();
      showToast(`Đã xác nhận thành công ${successCount} đơn hàng.`);
      els.ordersSection.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  // Filter & Search events
  for (const btn of els.filterButtons) {
    btn.addEventListener("click", () => {
      state.category = btn.getAttribute("data-category") || "all";
      for (const other of els.filterButtons) {
        const active = other === btn;
        other.classList.toggle("active", active);
        other.setAttribute("aria-pressed", String(active));
      }
      renderCatalog();
    });
  }

  els.searchInput.addEventListener("input", () => {
    state.query = els.searchInput.value;
    els.searchClear.classList.toggle("hidden", !state.query);
    renderCatalog();
  });

  els.searchClear.addEventListener("click", () => {
    state.query = "";
    els.searchInput.value = "";
    els.searchClear.classList.add("hidden");
    els.searchInput.focus();
    renderCatalog();
  });

  els.resetFiltersBtn.addEventListener("click", () => {
    state.category = "all";
    state.query = "";
    els.searchInput.value = "";
    els.searchClear.classList.add("hidden");
    for (const btn of els.filterButtons) {
      const active = btn.getAttribute("data-category") === "all";
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
    renderCatalog();
  });

  // Core UI events
  els.refreshBtn.addEventListener("click", async () => {
    els.refreshBtn.disabled = true;
    await loadCatalog();
    els.refreshBtn.disabled = false;
    showToast("Đã cập nhật tồn kho mới nhất.");
  });
  els.cartToggle.addEventListener("click", openCartDrawer);
  els.heroCartBtn.addEventListener("click", openCartDrawer);
  els.cartClose.addEventListener("click", closeCartDrawer);
  els.openConfirmBtn.addEventListener("click", openConfirmModal);
  els.confirmClose.addEventListener("click", closeConfirmModal);
  els.confirmCancel.addEventListener("click", closeConfirmModal);
  els.confirmSubmit.addEventListener("click", submitOrders);
  els.clearReceiptsBtn.addEventListener("click", () => {
    state.receipts = [];
    renderReceipts();
  });
  els.backdrop.addEventListener("click", () => {
    if (!els.confirmModal.classList.contains("hidden")) closeConfirmModal();
    else closeCartDrawer();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      if (!els.confirmModal.classList.contains("hidden")) closeConfirmModal();
      else if (els.cartDrawer.classList.contains("open")) closeCartDrawer();
    }
  });

  // Init
  loadCatalog();
})();
