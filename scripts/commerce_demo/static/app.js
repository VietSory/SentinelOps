(function () {
  "use strict";

  const state = {
    catalog: [],
    cart: new Map(), // sku -> quantity
    draftQty: new Map(), // sku -> stepper value on card
    receipts: [],
    submitting: false,
    toastTimer: null,
  };

  const vndFmt = new Intl.NumberFormat("vi-VN", {
    style: "currency",
    currency: "VND",
    maximumFractionDigits: 0,
  });
  const usdFmt = new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });

  const els = {
    statusPill: document.getElementById("service-status"),
    statusText: document.getElementById("service-status-text"),
    metaInventory: document.getElementById("meta-inventory"),
    metaCheckout: document.getElementById("meta-checkout"),
    refreshBtn: document.getElementById("refresh-btn"),
    cartToggle: document.getElementById("cart-toggle"),
    cartClose: document.getElementById("cart-close"),
    cartCount: document.getElementById("cart-count"),
    cartDrawer: document.getElementById("cart-drawer"),
    cartItems: document.getElementById("cart-items"),
    summaryQty: document.getElementById("summary-qty"),
    summaryUsd: document.getElementById("summary-usd"),
    summaryVnd: document.getElementById("summary-vnd"),
    openConfirmBtn: document.getElementById("open-confirm-btn"),
    catalogSummary: document.getElementById("catalog-summary"),
    productGrid: document.getElementById("product-grid"),
    globalAlert: document.getElementById("global-alert"),
    receiptSection: document.getElementById("receipt-section"),
    receiptList: document.getElementById("receipt-list"),
    clearReceiptsBtn: document.getElementById("clear-receipts-btn"),
    backdrop: document.getElementById("backdrop"),
    confirmModal: document.getElementById("confirm-modal"),
    confirmClose: document.getElementById("confirm-close"),
    confirmCancel: document.getElementById("confirm-cancel-btn"),
    confirmItems: document.getElementById("confirm-items"),
    confirmUsd: document.getElementById("confirm-usd"),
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
      for (const child of children) {
        node.appendChild(child);
      }
    }
    return node;
  }

  function createProductArt(kind) {
    if (kind === "keyboard") {
      return svgEl("svg", { viewBox: "0 0 220 120", role: "img", "aria-label": "Minh họa bàn phím cơ" }, [
        svgEl("rect", { x: "10", y: "22", width: "200", height: "78", rx: "12", fill: "#0f172a" }),
        svgEl("rect", { x: "18", y: "30", width: "184", height: "62", rx: "8", fill: "#1e293b" }),
        ...Array.from({ length: 10 }, (_, i) =>
          svgEl("rect", { x: String(25 + i * 17), y: "37", width: "13", height: "12", rx: "2.5", fill: i === 9 ? "#ea580c" : "#f8fafc" })
        ),
        ...Array.from({ length: 9 }, (_, i) =>
          svgEl("rect", { x: String(30 + i * 17.5), y: "54", width: "13", height: "12", rx: "2.5", fill: "#e2e8f0" })
        ),
        svgEl("rect", { x: "25", y: "71", width: "28", height: "12", rx: "2.5", fill: "#10b981" }),
        svgEl("rect", { x: "58", y: "71", width: "92", height: "12", rx: "2.5", fill: "#f8fafc" }),
        svgEl("rect", { x: "155", y: "71", width: "39", height: "12", rx: "2.5", fill: "#e2e8f0" }),
      ]);
    }
    if (kind === "mouse") {
      return svgEl("svg", { viewBox: "0 0 220 120", role: "img", "aria-label": "Minh họa chuột không dây" }, [
        svgEl("ellipse", { cx: "110", cy: "102", rx: "48", ry: "8", fill: "#cbd5e1" }),
        svgEl("rect", { x: "78", y: "14", width: "64", height: "86", rx: "32", fill: "#0f172a" }),
        svgEl("rect", { x: "83", y: "19", width: "54", height: "76", rx: "27", fill: "#1e293b" }),
        svgEl("line", { x1: "110", y1: "19", x2: "110", y2: "52", stroke: "#475569", "stroke-width": "2" }),
        svgEl("rect", { x: "106", y: "30", width: "8", height: "18", rx: "4", fill: "#10b981" }),
        svgEl("circle", { cx: "110", cy: "72", r: "4", fill: "#ea580c" }),
      ]);
    }
    return svgEl("svg", { viewBox: "0 0 220 120", role: "img", "aria-label": "Minh họa bộ chuyển đổi USB-C" }, [
      svgEl("path", { d: "M12 60 H58", stroke: "#0f172a", "stroke-width": "6", "stroke-linecap": "round" }),
      svgEl("rect", { x: "2", y: "53", width: "16", height: "14", rx: "3", fill: "#10b981" }),
      svgEl("rect", { x: "56", y: "34", width: "152", height: "52", rx: "12", fill: "#0f172a" }),
      svgEl("rect", { x: "63", y: "41", width: "138", height: "38", rx: "8", fill: "#334155" }),
      svgEl("rect", { x: "76", y: "54", width: "22", height: "12", rx: "2", fill: "#0f172a", stroke: "#94a3b8", "stroke-width": "1.5" }),
      svgEl("rect", { x: "108", y: "54", width: "22", height: "12", rx: "2", fill: "#0f172a", stroke: "#94a3b8", "stroke-width": "1.5" }),
      svgEl("rect", { x: "140", y: "55", width: "18", height: "10", rx: "4", fill: "#0f172a", stroke: "#10b981", "stroke-width": "1.5" }),
      svgEl("circle", { cx: "182", cy: "60", r: "4.5", fill: "#ea580c" }),
    ]);
  }

  function showToast(message) {
    els.toast.textContent = message;
    els.toast.classList.remove("hidden");
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      els.toast.classList.add("hidden");
    }, 3200);
  }

  function setGlobalAlert(msg) {
    if (!msg) {
      els.globalAlert.classList.add("hidden");
      els.globalAlert.textContent = "";
      return;
    }
    els.globalAlert.textContent = msg;
    els.globalAlert.classList.remove("hidden");
  }

  function stockLabel(item) {
    if (item.stock_status === "in_stock") return `Còn ${item.stock}`;
    if (item.stock_status === "out_of_stock") return "Hết hàng";
    if (item.stock_status === "not_seeded") return "Chưa có SKU";
    return "Mất kết nối";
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

  function cartTotals() {
    let qty = 0;
    let vnd = 0;
    let usd = 0;
    for (const [sku, count] of state.cart.entries()) {
      const item = findItem(sku);
      if (!item) continue;
      qty += count;
      vnd += item.price_vnd * count;
      usd += item.price_usd * count;
    }
    return { qty, vnd, usd: Math.round(usd * 100) / 100 };
  }

  async function loadStatus() {
    try {
      const resp = await fetch("/api/status", { headers: { Accept: "application/json" } });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      const inv = data.services && data.services["inventory-service"];
      const chk = data.services && data.services["checkout-service"];
      els.metaInventory.textContent = inv ? `127.0.0.1:${inv.port} (${inv.ready ? "sẵn sàng" : "chưa sẵn sàng"})` : "inventory-service";
      els.metaCheckout.textContent = chk ? `127.0.0.1:${chk.port} (${chk.ready ? "sẵn sàng" : "chưa sẵn sàng"})` : "checkout-service";

      els.statusPill.classList.remove("status-loading", "status-ready", "status-degraded");
      if (data.status === "ready") {
        els.statusPill.classList.add("status-ready");
        els.statusText.textContent = "Dịch vụ sẵn sàng";
      } else {
        els.statusPill.classList.add("status-degraded");
        els.statusText.textContent = "Kết nối hạn chế";
      }
    } catch (_err) {
      els.statusPill.classList.remove("status-loading", "status-ready");
      els.statusPill.classList.add("status-degraded");
      els.statusText.textContent = "Lỗi kiểm tra trạng thái";
    }
  }

  async function loadCatalog() {
    setGlobalAlert("");
    try {
      const resp = await fetch("/api/catalog", { headers: { Accept: "application/json" } });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      state.catalog = Array.isArray(data.items) ? data.items : [];
      for (const item of state.catalog) {
        if (!state.draftQty.has(item.sku)) state.draftQty.set(item.sku, 1);
        const existing = state.cart.get(item.sku) || 0;
        if (!item.available && existing > 0) {
          state.cart.delete(item.sku);
        } else if (typeof item.stock === "number" && existing > item.stock) {
          state.cart.set(item.sku, item.stock);
        }
      }
      if (data.inventory_degraded) {
        setGlobalAlert("Một hoặc nhiều sản phẩm chưa đọc được tồn kho từ inventory-service. Vui lòng kiểm tra port forward và bấm Làm mới.");
      }
      const readyCount = state.catalog.filter((x) => x.available).length;
      els.catalogSummary.textContent = `${readyCount}/${state.catalog.length} sản phẩm còn hàng`;
      renderCatalog();
      renderCart();
    } catch (_err) {
      els.catalogSummary.textContent = "Không tải được danh mục";
      setGlobalAlert("Không kết nối được tới máy chủ cửa hàng cục bộ.");
      els.productGrid.textContent = "";
    }
  }

  function renderCatalog() {
    els.productGrid.textContent = "";
    for (const item of state.catalog) {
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
        text: item.available ? "Thêm vào giỏ" : "Không khả dụng",
      });
      addBtn.disabled = !item.available;
      addBtn.addEventListener("click", () => {
        const pick = state.draftQty.get(item.sku) || 1;
        const already = state.cart.get(item.sku) || 0;
        const next = already + pick;
        if (next > maxQty) {
          showToast(`Chỉ còn ${maxQty} sản phẩm ${item.name} trong kho.`);
          return;
        }
        state.cart.set(item.sku, next);
        renderCart();
        showToast(`Đã thêm ${pick} × ${item.name} vào giỏ.`);
      });

      const bodyChildren = [
        el("div", { class: "product-meta-row" }, [
          el("span", { class: "sku-tag", text: item.sku }),
          el("span", { class: `stock-pill stock-${item.stock_status}`, text: stockLabel(item) }),
        ]),
        el("h3", { class: "product-title", text: item.name }),
        el("span", { class: "product-en", text: item.upstream_name || item.english_name }),
        el("p", { class: "product-desc", text: item.description }),
      ];
      if (item.stock_note) {
        bodyChildren.push(el("p", { class: "product-note", text: item.stock_note }));
      }
      bodyChildren.push(
        el("div", { class: "price-block" }, [
          el("span", { class: "price-vnd tabular", text: vndFmt.format(item.price_vnd) }),
          el("span", { class: "price-usd tabular", text: `${usdFmt.format(item.price_usd)} API` }),
        ]),
        el("div", { class: "product-controls" }, [
          el("div", { class: "qty-stepper" }, [decBtn, qtyVal, incBtn]),
          addBtn,
        ])
      );

      const card = el("article", { class: "product-card" }, [
        el("div", { class: "product-art" }, [
          el("span", { class: "product-badge", text: item.badge || item.category }),
          createProductArt(item.art),
        ]),
        el("div", { class: "product-body" }, bodyChildren),
      ]);
      els.productGrid.appendChild(card);
    }
  }

  function renderCart() {
    const totals = cartTotals();
    els.cartCount.textContent = String(totals.qty);
    els.summaryQty.textContent = `${totals.qty} sản phẩm`;
    els.summaryUsd.textContent = `${usdFmt.format(totals.usd)} USD`;
    els.summaryVnd.textContent = vndFmt.format(totals.vnd);
    els.openConfirmBtn.disabled = totals.qty === 0 || state.submitting;

    els.cartItems.textContent = "";
    if (totals.qty === 0) {
      els.cartItems.appendChild(
        el("div", { class: "empty-state" }, [
          svgEl("svg", { class: "icon icon-lg", viewBox: "0 0 24 24", "aria-hidden": "true", fill: "none", stroke: "currentColor", "stroke-width": "1.75" }, [
            svgEl("path", { d: "M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z" }),
            svgEl("path", { d: "M3 6h18" }),
            svgEl("path", { d: "M16 10a4 4 0 0 1-8 0" }),
          ]),
          el("p", { text: "Giỏ hàng đang trống." }),
          el("span", { class: "muted", text: "Chọn sản phẩm bên cạnh để bắt đầu đặt đơn demo." }),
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
          showToast(`Tồn kho tối đa hiện tại là ${maxQty}.`);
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
          el("div", { class: "cart-line-top" }, [
            el("div", null, [
              el("div", { class: "cart-line-title", text: item.name }),
              el("span", { class: "muted tabular", text: `${item.sku} · ${vndFmt.format(item.price_vnd)} / sp` }),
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
        ])
      );
    }
  }

  function renderReceipts() {
    if (state.receipts.length === 0) {
      els.receiptSection.classList.add("hidden");
      els.receiptList.textContent = "";
      return;
    }
    els.receiptSection.classList.remove("hidden");
    els.receiptList.textContent = "";
    for (const r of state.receipts) {
      if (r.ok) {
        els.receiptList.appendChild(
          el("article", { class: "receipt-card" }, [
            el("div", { class: "receipt-head" }, [
              el("strong", { text: `${r.name} × ${r.quantity}` }),
              el("span", { class: "stock-pill stock-in_stock", text: `Hoàn tất (${r.status})` }),
            ]),
            el("div", { class: "receipt-grid" }, [
              el("div", { class: "receipt-field" }, [
                el("span", { text: "Mã đơn (checkout_id)" }),
                el("strong", { text: r.checkout_id }),
              ]),
              el("div", { class: "receipt-field" }, [
                el("span", { text: "Mã thanh toán demo (payment_id)" }),
                el("strong", { text: r.payment_id }),
              ]),
              el("div", { class: "receipt-field" }, [
                el("span", { text: "Tổng tiền (chốt server)" }),
                el("strong", { text: `${vndFmt.format(r.total_vnd)} (${usdFmt.format(r.total_usd)} ${r.currency})` }),
              ]),
              el("div", { class: "receipt-field" }, [
                el("span", { text: "Correlation ID" }),
                el("strong", { text: r.correlation_id }),
              ]),
            ]),
          ])
        );
      } else {
        els.receiptList.appendChild(
          el("article", { class: "receipt-card receipt-error" }, [
            el("div", { class: "receipt-head" }, [
              el("strong", { text: `${r.name} × ${r.quantity}` }),
              el("span", { class: "stock-pill stock-unavailable", text: `Thất bại (${r.statusCode})` }),
            ]),
            el("p", { class: "product-note", text: r.message }),
          ])
        );
      }
    }
  }

  function openCartDrawer() {
    els.cartDrawer.classList.add("open");
    els.cartToggle.setAttribute("aria-expanded", "true");
    if (window.innerWidth < 1024) els.backdrop.classList.remove("hidden");
  }

  function closeCartDrawer() {
    els.cartDrawer.classList.remove("open");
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
    els.confirmItems.textContent = "";
    for (const [sku, count] of state.cart.entries()) {
      const item = findItem(sku);
      if (!item) continue;
      els.confirmItems.appendChild(
        el("div", { class: "confirm-item" }, [
          el("span", { text: `${item.name} (${item.sku}) × ${count}` }),
          el("strong", { class: "tabular", text: vndFmt.format(item.price_vnd * count) }),
        ])
      );
    }
    els.confirmUsd.textContent = `${usdFmt.format(totals.usd)} USD`;
    els.confirmVnd.textContent = vndFmt.format(totals.vnd);
    closeCartDrawer();
    els.backdrop.classList.remove("hidden");
    els.confirmModal.classList.remove("hidden");
    els.confirmSubmit.focus();
  }

  function closeConfirmModal() {
    if (state.submitting) return;
    els.confirmModal.classList.add("hidden");
    els.backdrop.classList.add("hidden");
    els.openConfirmBtn.focus();
  }

  async function submitOrders() {
    if (state.submitting || state.cart.size === 0) return;
    state.submitting = true;
    els.confirmSubmit.disabled = true;
    els.confirmCancel.disabled = true;
    els.confirmClose.disabled = true;
    els.openConfirmBtn.disabled = true;
    els.confirmSubmitText.textContent = "Đang gửi đơn hàng...";
    els.confirmError.classList.add("hidden");

    const lines = Array.from(state.cart.entries());
    let anyFailure = false;
    let successCount = 0;

    for (const [sku, quantity] of lines) {
      const item = findItem(sku);
      const name = item ? item.name : sku;
      try {
        const resp = await fetch("/api/checkout", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({
            sku,
            quantity,
            client_request_id: makeRequestId(),
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok && data.checkout_id && data.payment_id) {
          state.receipts.unshift({ ok: true, ...data });
          state.cart.delete(sku);
          successCount += 1;
        } else {
          anyFailure = true;
          state.receipts.unshift({
            ok: false,
            sku,
            name,
            quantity,
            statusCode: resp.status,
            message: data.message || "Không đặt được đơn hàng từ checkout-service.",
          });
          els.confirmError.textContent = data.message || `Đơn ${name} thất bại (HTTP ${resp.status}).`;
          els.confirmError.classList.remove("hidden");
          break;
        }
      } catch (_err) {
        anyFailure = true;
        state.receipts.unshift({
          ok: false,
          sku,
          name,
          quantity,
          statusCode: "NETWORK",
          message: "Lỗi mạng hoặc quá thời gian chờ khi gọi máy chủ cục bộ.",
        });
        els.confirmError.textContent = "Lỗi mạng hoặc quá thời gian chờ. Không tạo đơn giả.";
        els.confirmError.classList.remove("hidden");
        break;
      }
    }

    state.submitting = false;
    els.confirmSubmit.disabled = false;
    els.confirmCancel.disabled = false;
    els.confirmClose.disabled = false;
    els.confirmSubmitText.textContent = "Xác nhận đặt đơn (Demo)";

    renderCart();
    renderReceipts();
    await loadCatalog();
    await loadStatus();

    if (!anyFailure) {
      closeConfirmModal();
      showToast(`Đã tạo thành công ${successCount} đơn hàng demo từ checkout-service.`);
      els.receiptSection.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  // Events
  els.refreshBtn.addEventListener("click", async () => {
    els.refreshBtn.disabled = true;
    await Promise.all([loadStatus(), loadCatalog()]);
    els.refreshBtn.disabled = false;
    showToast("Đã cập nhật tồn kho mới nhất.");
  });
  els.cartToggle.addEventListener("click", openCartDrawer);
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
  loadStatus();
  loadCatalog();
})();
