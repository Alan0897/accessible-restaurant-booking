(() => {
  "use strict";

  const MODAL_IDS = [
    "confirmModal",
    "suggestModal",
    "unavailableModal",
    "cancelModal",
    "notificationsModal",
    "settingsModal",
  ];
  const SEAT_FRIENDLY_MARK = "★";
  const DEFAULT_WHEELCHAIR_SEAT = "A1 一樓輪椅友善四人桌";
  const DEFAULT_REGULAR_SEAT = "B1 一樓一般窗邊四人座";
  const SETTINGS_INPUT_MAP = {
    restaurant_name: "setRestaurantName",
    phone: "setPhone",
    address: "setAddress",
    ramp_title: "setRampTitle",
    ramp_detail: "setRampDetail",
    table_title: "setTableTitle",
    table_detail: "setTableDetail",
    restroom_title: "setRestroomTitle",
    restroom_detail: "setRestroomDetail",
  };

  const state = {
    statusFilter: "all",
    dateFilter: "",
    wheelchairOnly: false,
    reservations: [],
    activeReservation: null,
    settings: null,
    loading: false,
    pendingRequests: 0,
    modalTrigger: null,
  };

  const $ = (id) => document.getElementById(id);

  // ---------------------------------------------------------------------------
  // 基本工具
  // ---------------------------------------------------------------------------
  function escapeHtml(value) {
    if (value === null || value === undefined) return "";
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  let toastTimer = null;
  function showToast(message, type = "info") {
    const toastEl = $("toast");
    clearTimeout(toastTimer);
    toastEl.textContent = message;
    toastEl.className = `toast toast-${type}`;
    toastEl.hidden = false;
    requestAnimationFrame(() => toastEl.classList.add("show"));
    toastTimer = setTimeout(() => {
      toastEl.classList.remove("show");
      setTimeout(() => {
        toastEl.hidden = true;
      }, 220);
    }, 3400);
  }

  function formatDateISO(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function todayISO() {
    return formatDateISO(new Date());
  }

  function weekdayZh(str) {
    const parts = String(str || "").split("-").map(Number);
    if (parts.length !== 3 || parts.some(Number.isNaN)) return "";
    const d = new Date(parts[0], parts[1] - 1, parts[2]);
    return "週" + "日一二三四五六"[d.getDay()];
  }

  function formatTs(ts) {
    return String(ts || "").slice(0, 16);
  }

  async function api(url, options = {}) {
    const opts = { ...options, headers: { Accept: "application/json", ...(options.headers || {}) } };
    if (options.body && !opts.headers["Content-Type"]) opts.headers["Content-Type"] = "application/json";
    let resp;
    try {
      resp = await fetch(url, opts);
    } catch (_) {
      const e = new Error("網路連線異常，請確認網路後再試。");
      e.network = true;
      throw e;
    }
    if (resp.status === 401) {
      window.location.href = "/staff/login";
      const e = new Error("登入狀態已失效，請重新登入。");
      e.status = 401;
      throw e;
    }
    let data = {};
    try {
      data = await resp.json();
    } catch (_) {
      data = {};
    }
    if (!resp.ok) {
      const e = new Error(data.error || `操作失敗（${resp.status}）`);
      e.status = resp.status;
      e.code = data.code;
      e.field = data.field;
      e.data = data;
      throw e;
    }
    return data;
  }

  // ---------------------------------------------------------------------------
  // 清單載入與輪詢
  // ---------------------------------------------------------------------------
  const reservationList = $("reservationList");
  const syncStatus = $("syncStatus");

  function updateStats(stats) {
    $("statPending").textContent = stats.pending ?? 0;
    $("statSuggested").textContent = stats.alternative_offered ?? 0;
    $("statWheelchair").textContent = stats.wheelchair_active ?? 0;
    $("statConfirmed").textContent = stats.confirmed ?? 0;
    document.querySelectorAll("#statusFilterTabs [data-count]").forEach((el) => {
      const key = el.dataset.count;
      el.textContent = stats[key] ?? 0;
    });
  }

  async function loadReservations({ manual = false, silent = false } = {}) {
    if (state.loading) return;
    state.loading = true;
    reservationList.setAttribute("aria-busy", "true");
    const params = new URLSearchParams({ status: state.statusFilter });
    if (state.dateFilter) params.set("date", state.dateFilter);
    if (state.wheelchairOnly) params.set("wheelchair", "1");

    try {
      const data = await api(`/api/staff/reservations?${params.toString()}`);
      updateStats(data.stats || {});
      state.reservations = data.reservations || [];
      renderReservations(state.reservations);
      const now = new Date();
      syncStatus.textContent = `上次更新 ${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}:${String(now.getSeconds()).padStart(2, "0")}`;
      if (manual && !silent) showToast("已重新整理訂位清單", "info");
    } catch (err) {
      if (err.status === 401) return;
      syncStatus.textContent = "連線異常，稍後自動重試";
      if (manual) showToast(err.message || "載入訂位清單失敗", "error");
    } finally {
      state.loading = false;
      reservationList.setAttribute("aria-busy", "false");
    }
  }

  function anyModalOpen() {
    return MODAL_IDS.some((id) => !$(id).hidden);
  }

  setInterval(() => {
    // 僅在頁面可見、沒有載入中且沒有開啟 Modal 時自動更新，避免打斷店員操作
    if (document.hidden || state.loading || anyModalOpen()) return;
    loadReservations({ silent: true });
  }, 10000);

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !state.loading && !anyModalOpen()) loadReservations({ silent: true });
  });

  // ---------------------------------------------------------------------------
  // 清單渲染
  // ---------------------------------------------------------------------------
  function statusMeta(status) {
    const map = {
      PENDING: { label: "待確認", cls: "badge-pending" },
      ALTERNATIVE_OFFERED: { label: "等待顧客回覆", cls: "badge-suggested" },
      CONFIRMED: { label: "已確認", cls: "badge-confirmed" },
      CANCELLED: { label: "已取消", cls: "badge-closed" },
      UNAVAILABLE: { label: "無法安排", cls: "badge-unavailable" },
    };
    return map[status] || { label: status, cls: "badge-closed" };
  }

  function buildActionButtons(res) {
    const id = res.id;
    let buttons = "";
    if (res.status === "PENDING") {
      buttons = `
        <button type="button" class="btn btn-primary btn-sm" data-action="confirm" data-id="${id}">✓ 確認原時段</button>
        <button type="button" class="btn btn-amber btn-sm" data-action="suggest" data-id="${id}">⇄ 提供替代時段</button>
        <button type="button" class="btn btn-outline-danger btn-sm" data-action="unavailable" data-id="${id}">✕ 無法安排</button>`;
    } else if (res.status === "ALTERNATIVE_OFFERED") {
      buttons = `
        <button type="button" class="btn btn-amber btn-sm" data-action="suggest" data-id="${id}">✎ 更新替代時段</button>
        <button type="button" class="btn btn-outline-danger btn-sm" data-action="cancel" data-id="${id}">✕ 取消訂位</button>`;
    } else if (res.status === "CONFIRMED") {
      buttons = `
        <button type="button" class="btn btn-outline-danger btn-sm" data-action="cancel" data-id="${id}">✕ 取消已確認訂位</button>`;
    }
    buttons += `<button type="button" class="btn btn-ghost btn-sm" data-action="notifications" data-id="${id}">通知紀錄</button>`;
    return buttons;
  }

  function buildResultMeta(res) {
    const parts = [];
    if (res.status === "ALTERNATIVE_OFFERED") {
      parts.push(
        `<span class="staff-offer-highlight"><strong>替代時段：</strong>${escapeHtml(res.suggested_date || res.dining_date)} ${escapeHtml(res.suggested_time)}（原 ${escapeHtml(res.dining_date)} ${escapeHtml(res.time_slot)}）</span>`
      );
      if (res.assigned_seat) parts.push(`<span><strong>預留座位：</strong>${escapeHtml(res.assigned_seat)}</span>`);
    } else if (res.status === "CONFIRMED") {
      if (res.assigned_seat) parts.push(`<span><strong>已安排座位：</strong>${escapeHtml(res.assigned_seat)}</span>`);
    } else if (res.status === "UNAVAILABLE" || res.status === "CANCELLED") {
      if (res.cancel_reason) parts.push(`<span><strong>取消原因：</strong>${escapeHtml(res.cancel_reason)}</span>`);
      if (res.cancelled_by) {
        const who = res.cancelled_by === "staff" ? "店員" : res.cancelled_by === "customer" ? "顧客" : res.cancelled_by;
        parts.push(`<span><strong>取消方：</strong>${escapeHtml(who)}</span>`);
      }
    }
    if (res.accepted_at) parts.push(`<span><strong>接受替代時段：</strong>${escapeHtml(formatTs(res.accepted_at))}</span>`);
    if (res.status === "CONFIRMED" && res.confirmed_at && !res.accepted_at) {
      parts.push(`<span><strong>確認時間：</strong>${escapeHtml(formatTs(res.confirmed_at))}</span>`);
    }
    if (res.staff_note) {
      parts.push(`<span class="staff-reply-inline"><strong>店家回覆：</strong>${escapeHtml(res.staff_note)}</span>`);
    }
    if (!parts.length) return "";
    return `<div class="staff-result-meta">${parts.join("")}</div>`;
  }

  function renderReservations(list) {
    if (!list.length) {
      const hasFilter = state.statusFilter !== "all" || state.dateFilter || state.wheelchairOnly;
      reservationList.innerHTML = `
        <div class="card empty-staff-card">
          <h3>${hasFilter ? "目前篩選條件下沒有訂位紀錄" : "目前尚無訂位紀錄"}</h3>
          <p>${hasFilter ? "請切換上方狀態標籤、清除日期篩選，或取消「只看輪椅需求」。" : "顧客送出訂位後，會自動出現在此清單。"}</p>
        </div>`;
      return;
    }

    reservationList.innerHTML = list
      .map((res) => {
        const meta = statusMeta(res.status);
        const wcBadge = res.has_wheelchair
          ? `<span class="wc-badge">
               <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
                 <circle cx="10" cy="17" r="4"/><path d="M10 13V7a2 2 0 1 1 4 0v4h4l2 5"/><circle cx="13" cy="4" r="1.5"/>
               </svg>
               ♿ 輪椅需求（×${escapeHtml(res.wheelchair_count)}）
             </span>`
          : `<span class="regular-badge">一般訂位</span>`;

        const tagsHtml = res.accessibility_tags && res.accessibility_tags.length
          ? `<div class="staff-tags">${res.accessibility_tags.map((t) => `<span class="staff-tag">${escapeHtml(t)}</span>`).join("")}</div>`
          : "";
        const seatRemovalTag = res.need_seat_removal
          ? `<span class="staff-tag staff-tag-warn">需移開座椅預留輪椅空間</span>`
          : "";
        const noteHtml = res.accessibility_notes
          ? `<p class="staff-cust-note"><strong>顧客備註：</strong>${escapeHtml(res.accessibility_notes)}</p>`
          : "";
        const waitingHint = res.status === "ALTERNATIVE_OFFERED"
          ? `<p class="waiting-hint">⏳ 已提出替代時段，等待顧客於專屬頁面接受或婉拒；顧客回覆後清單會自動更新。</p>`
          : "";
        const previewUrl = res.status_url || `/r/${res.query_token}`;

        return `
          <article class="card staff-order-card ${res.has_wheelchair ? "has-wc-highlight" : ""}" data-id="${res.id}">
            <div class="order-top">
              <div class="order-id-group">
                <span class="booking-code mono">${escapeHtml(res.booking_code)}</span>
                <span class="status-badge ${meta.cls}">${meta.label}</span>
                ${wcBadge}
                ${res.need_seat_removal ? `<span class="regular-badge">需移開座椅</span>` : ""}
              </div>
              <a href="${escapeHtml(previewUrl)}" target="_blank" rel="noopener" class="customer-preview-link">顧客畫面預覽 ↗</a>
            </div>

            <div class="order-main">
              <div class="order-customer">${escapeHtml(res.customer_name)} <span class="order-phone">${escapeHtml(res.phone)}</span></div>
              <div class="order-datetime">
                <strong>${escapeHtml(res.dining_date)}（${weekdayZh(res.dining_date)}）</strong> ・ 期望時段 <strong>${escapeHtml(res.time_slot)}</strong> ・ <strong>${escapeHtml(res.party_size)}</strong> 位
              </div>
            </div>

            ${(tagsHtml || seatRemovalTag) ? `<div class="staff-tags">${tagsHtml}${seatRemovalTag}</div>` : ""}
            ${noteHtml}
            ${buildResultMeta(res)}
            ${waitingHint}

            <div class="order-actions">${buildActionButtons(res)}</div>
          </article>`;
      })
      .join("");
  }

  // ---------------------------------------------------------------------------
  // Modal 共用
  // ---------------------------------------------------------------------------
  function focusableIn(container) {
    return Array.from(
      container.querySelectorAll(
        'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
      )
    ).filter((el) => el.offsetParent !== null);
  }

  function openModal(id, trigger) {
    const modal = $(id);
    state.modalTrigger = trigger || document.activeElement;
    modal.hidden = false;
    document.body.classList.add("modal-open");
    const dialog = modal.querySelector(".modal-dialog");
    const focusables = focusableIn(dialog);
    const preferred = dialog.querySelector("[data-autofocus]") || focusables[0];
    if (preferred) preferred.focus();
  }

  function closeModal(id) {
    const modal = $(id);
    if (!modal || modal.hidden) return;
    modal.hidden = true;
    if (!anyModalOpen()) document.body.classList.remove("modal-open");
    if (state.modalTrigger && state.modalTrigger.isConnected) {
      state.modalTrigger.focus({ preventScroll: true });
    }
    state.modalTrigger = null;
  }

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });

  MODAL_IDS.forEach((id) => {
    const modal = $(id);
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeModal(id);
    });
  });

  document.addEventListener("keydown", (e) => {
    const openModals = MODAL_IDS.filter((id) => !$(id).hidden);
    if (!openModals.length) return;
    const topModal = $(openModals[openModals.length - 1]);
    if (e.key === "Escape") {
      e.preventDefault();
      closeModal(openModals[openModals.length - 1]);
      return;
    }
    if (e.key === "Tab") {
      const dialog = topModal.querySelector(".modal-dialog");
      const items = focusableIn(dialog);
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }
  });

  function showModalError(id, message) {
    const el = $(id);
    if (!el) return;
    el.textContent = message || "";
    el.hidden = !message;
  }

  function clearModalError(id) {
    showModalError(id, "");
  }

  function setBtnBusy(btn, busy, busyText) {
    if (!btn) return;
    if (busy) {
      btn.dataset.origText = btn.textContent;
      btn.textContent = busyText || "處理中…";
      btn.disabled = true;
    } else {
      if (btn.dataset.origText) {
        btn.textContent = btn.dataset.origText;
        delete btn.dataset.origText;
      }
      btn.disabled = false;
    }
  }

  function lockModalButtons(modalId, busy, submitBtn, busyText) {
    const modal = $(modalId);
    modal.querySelectorAll("button").forEach((b) => {
      if (b !== submitBtn) b.disabled = busy;
    });
    if (submitBtn) setBtnBusy(submitBtn, busy, busyText);
  }

  // ---------------------------------------------------------------------------
  // 座位選項與預設文字
  // ---------------------------------------------------------------------------
  function applySeatOptions(selectEl, res) {
    const options = Array.from(selectEl.options);
    let firstFriendly = "";
    let firstAny = options.length ? options[0].value : "";
    options.forEach((opt) => {
      const friendly = opt.textContent.includes(SEAT_FRIENDLY_MARK);
      if (friendly && !firstFriendly) firstFriendly = opt.value;
      opt.disabled = Boolean(res.has_wheelchair && !friendly);
    });
    let desired;
    if (res.has_wheelchair) {
      desired = res.assigned_seat && Array.from(selectEl.options).some((o) => o.value === res.assigned_seat && !o.disabled)
        ? res.assigned_seat
        : firstFriendly || DEFAULT_WHEELCHAIR_SEAT;
    } else {
      desired = res.assigned_seat && Array.from(selectEl.options).some((o) => o.value === res.assigned_seat)
        ? res.assigned_seat
        : DEFAULT_REGULAR_SEAT;
    }
    if (!Array.from(selectEl.options).some((o) => o.value === desired && !o.disabled)) {
      desired = firstAny;
    }
    selectEl.value = desired;
  }

  function defaultConfirmNote(res, seat) {
    const s = state.settings || {};
    if (res.has_wheelchair) {
      return `已為您保留一樓「${seat}」，${s.ramp_title || "正門無台階平緩斜坡"}可順暢直達，桌邊已預留輪椅停靠空間，期待您的光臨。`;
    }
    return `已為您安排「${seat}」，期待您的光臨。`;
  }

  function defaultSuggestNote(res, date, time, seat) {
    const datePart = date && date !== res.dining_date ? `${date} ` : "";
    return `原時段 ${res.dining_date} ${res.time_slot} 暫無合適座位，誠摯建議改為 ${datePart}${time}（為您保留 ${seat}），請問是否方便配合？`;
  }

  // ---------------------------------------------------------------------------
  // 卡片操作事件委派
  // ---------------------------------------------------------------------------
  reservationList.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-action]");
    if (!btn) return;
    const id = parseInt(btn.dataset.id, 10);
    const res = state.reservations.find((r) => r.id === id);
    if (!res) {
      showToast("找不到此筆訂位資料，請重新整理清單", "error");
      return;
    }
    state.activeReservation = res;
    const action = btn.dataset.action;
    if (action === "confirm") openConfirmModal(res, btn);
    else if (action === "suggest") openSuggestModal(res, btn);
    else if (action === "unavailable") openUnavailableModal(res, btn);
    else if (action === "cancel") openCancelModal(res, btn);
    else if (action === "notifications") openNotificationsModal(res, btn);
  });

  // ---------------------------------------------------------------------------
  // Modal 1: 確認原時段
  // ---------------------------------------------------------------------------
  const confirmSeatSelect = $("confirmSeatSelect");
  const confirmStaffNote = $("confirmStaffNote");

  function openConfirmModal(res, trigger) {
    clearModalError("confirmModalError");
    $("confirmModalTitle").textContent = "確認原時段並分配座位";
    $("confirmModalSummary").textContent =
      `${res.booking_code}｜${res.customer_name}（${res.party_size} 位）｜${res.dining_date} ${res.time_slot}` +
      (res.has_wheelchair ? `｜輪椅 ×${res.wheelchair_count}` : "｜一般訂位");
    $("confirmSeatHint").textContent = res.has_wheelchair
      ? "輪椅需求訂位僅能安排一樓輪椅友善座位（A1–A3），非友善座位已停用。"
      : "可安排任一區域座位；若同行親友需要無障礙空間，建議選擇 ★ 輪椅友善座位。";
    applySeatOptions(confirmSeatSelect, res);
    const autoNote = defaultConfirmNote(res, confirmSeatSelect.value);
    confirmStaffNote.value = autoNote;
    confirmStaffNote.dataset.autoNote = autoNote;
    confirmStaffNote.dataset.dirty = "";
    openModal("confirmModal", trigger);
  }

  confirmSeatSelect.addEventListener("change", () => {
    const res = state.activeReservation;
    if (!res) return;
    const auto = defaultConfirmNote(res, confirmSeatSelect.value);
    if (!confirmStaffNote.dataset.dirty || confirmStaffNote.value === confirmStaffNote.dataset.autoNote) {
      confirmStaffNote.value = auto;
    }
    confirmStaffNote.dataset.autoNote = auto;
  });

  confirmStaffNote.addEventListener("input", () => {
    confirmStaffNote.dataset.dirty = confirmStaffNote.value !== confirmStaffNote.dataset.autoNote ? "1" : "";
  });

  $("confirmModalForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = state.activeReservation;
    if (!res) return;
    clearModalError("confirmModalError");
    const assigned_seat = confirmSeatSelect.value;
    const staff_note = confirmStaffNote.value.trim();
    if (!assigned_seat) {
      showModalError("confirmModalError", "請選擇要分配的座位區域。");
      confirmSeatSelect.focus();
      return;
    }
    if (res.has_wheelchair && !Array.from(confirmSeatSelect.selectedOptions).every((o) => o.textContent.includes(SEAT_FRIENDLY_MARK))) {
      showModalError("confirmModalError", "此訂位含輪椅需求，僅能安排一樓輪椅友善座位（A1–A3）。");
      confirmSeatSelect.focus();
      return;
    }
    if (staff_note.length > 300) {
      showModalError("confirmModalError", "確認備註請勿超過 300 個字。");
      confirmStaffNote.focus();
      return;
    }

    const submitBtn = $("confirmSubmitBtn");
    lockModalButtons("confirmModal", true, submitBtn, "確認中…");
    try {
      const data = await api(`/api/staff/reservations/${res.id}/confirm`, {
        method: "POST",
        body: JSON.stringify({ assigned_seat, staff_note }),
      });
      closeModal("confirmModal");
      showToast(data.message || `已確認 ${res.booking_code}`, "success");
      await loadReservations({ silent: true });
    } catch (err) {
      showModalError("confirmModalError", err.message || "確認失敗，請稍後再試。");
      if (err.status === 409) loadReservations({ silent: true });
    } finally {
      lockModalButtons("confirmModal", false, submitBtn);
    }
  });

  // ---------------------------------------------------------------------------
  // Modal 2: 提供／更新替代時段
  // ---------------------------------------------------------------------------
  const suggestDateInput = $("suggestDateInput");
  const suggestTimeSelect = $("suggestTimeSelect");
  const suggestSeatSelect = $("suggestSeatSelect");
  const suggestStaffNote = $("suggestStaffNote");
  const btnShiftEarlier = $("btnShiftEarlier");
  const btnShiftLater = $("btnShiftLater");
  const shiftHint = $("shiftHint");

  function slotIndex(time) {
    return Array.from(suggestTimeSelect.options).findIndex((o) => o.value === time);
  }

  function pickInitialSuggestTime(res) {
    if (res.status === "ALTERNATIVE_OFFERED" && res.suggested_time && slotIndex(res.suggested_time) >= 0) {
      return res.suggested_time;
    }
    const idx = slotIndex(res.time_slot);
    const times = Array.from(suggestTimeSelect.options).map((o) => o.value);
    if (idx > 0) return times[idx - 1];
    if (idx >= 0 && idx < times.length - 1) return times[idx + 1];
    return times[0];
  }

  function updateShiftButtons() {
    const idx = slotIndex(suggestTimeSelect.value);
    btnShiftEarlier.disabled = idx <= 0;
    btnShiftLater.disabled = idx < 0 || idx >= suggestTimeSelect.options.length - 1;
    const baseLabel = state.activeReservation && state.activeReservation.status === "ALTERNATIVE_OFFERED"
      ? "目前建議時段"
      : "原期望時段";
    $("quickShiftLabel").textContent = `快捷調整（以${baseLabel}鄰近的可用時段為準）`;
  }

  function currentSeatIsValidFor(res, seat) {
    if (!seat) return false;
    const option = Array.from(suggestSeatSelect.options).find((o) => o.value === seat);
    if (!option || option.disabled) return false;
    if (res.has_wheelchair && !option.textContent.includes(SEAT_FRIENDLY_MARK)) return false;
    return true;
  }

  function refreshSuggestAutoNote(force = false) {
    const res = state.activeReservation;
    if (!res) return;
    const auto = defaultSuggestNote(res, suggestDateInput.value, suggestTimeSelect.value, suggestSeatSelect.value);
    if (force || !suggestStaffNote.dataset.dirty || suggestStaffNote.value === suggestStaffNote.dataset.autoNote) {
      suggestStaffNote.value = auto;
    }
    suggestStaffNote.dataset.autoNote = auto;
  }

  function openSuggestModal(res, trigger) {
    clearModalError("suggestModalError");
    const isUpdate = res.status === "ALTERNATIVE_OFFERED";
    $("suggestModalTitle").textContent = isUpdate ? "更新替代用餐時段" : "提出替代用餐時段";
    $("suggestSubmitBtn").textContent = isUpdate ? "更新替代時段並通知顧客" : "送出替代時段給顧客確認";
    $("suggestModalSummary").textContent =
      `${res.booking_code}｜${res.customer_name}（${res.party_size} 位）｜原期望 ${res.dining_date} ${res.time_slot}` +
      (res.has_wheelchair ? `｜輪椅 ×${res.wheelchair_count}` : "｜一般訂位");

    const today = todayISO();
    suggestDateInput.min = today;
    const preferredDate = res.suggested_date || res.dining_date;
    suggestDateInput.value = preferredDate < today ? today : preferredDate;

    suggestTimeSelect.value = pickInitialSuggestTime(res);
    applySeatOptions(suggestSeatSelect, res);
    if (isUpdate && res.assigned_seat && currentSeatIsValidFor(res, res.assigned_seat)) {
      suggestSeatSelect.value = res.assigned_seat;
    }

    shiftHint.textContent = "可連續點擊，每次調整 30 分鐘（僅限餐廳營業時段）。";
    updateShiftButtons();
    suggestStaffNote.dataset.dirty = "";
    refreshSuggestAutoNote(true);
    openModal("suggestModal", trigger);
  }

  function shiftSuggestTime(deltaMinutes) {
    const idx = slotIndex(suggestTimeSelect.value);
    if (idx < 0) return;
    const options = Array.from(suggestTimeSelect.options);
    const parts = suggestTimeSelect.value.split(":").map(Number);
    const currentMinutes = parts[0] * 60 + parts[1];
    const target = currentMinutes + deltaMinutes;
    let best = -1;
    let bestDiff = Infinity;
    options.forEach((opt, i) => {
      const p = opt.value.split(":").map(Number);
      const diff = Math.abs(p[0] * 60 + p[1] - target);
      if (diff < bestDiff && diff <= 30) {
        best = i;
        bestDiff = diff;
      }
    });
    if (best < 0 || best === idx) {
      showToast(deltaMinutes < 0 ? "已無更早的營業時段" : "已無更晚的營業時段", "warning");
      return;
    }
    suggestTimeSelect.value = options[best].value;
    shiftHint.textContent = `已調整為 ${suggestTimeSelect.value}（${deltaMinutes < 0 ? "提早" : "延後"} 30 分鐘）。`;
    updateShiftButtons();
    refreshSuggestAutoNote();
  }

  btnShiftEarlier.addEventListener("click", () => shiftSuggestTime(-30));
  btnShiftLater.addEventListener("click", () => shiftSuggestTime(30));

  [suggestDateInput, suggestTimeSelect, suggestSeatSelect].forEach((el) => {
    el.addEventListener("change", () => {
      updateShiftButtons();
      refreshSuggestAutoNote();
    });
  });

  suggestStaffNote.addEventListener("input", () => {
    suggestStaffNote.dataset.dirty = suggestStaffNote.value !== suggestStaffNote.dataset.autoNote ? "1" : "";
  });

  $("suggestModalForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = state.activeReservation;
    if (!res) return;
    clearModalError("suggestModalError");
    const suggested_date = suggestDateInput.value;
    const suggested_time = suggestTimeSelect.value;
    const assigned_seat = suggestSeatSelect.value;
    const staff_note = suggestStaffNote.value.trim();

    if (!/^\d{4}-\d{2}-\d{2}$/.test(suggested_date)) {
      showModalError("suggestModalError", "請選擇有效的替代日期。");
      suggestDateInput.focus();
      return;
    }
    if (suggested_date < todayISO()) {
      showModalError("suggestModalError", "替代日期不可早於今天。");
      suggestDateInput.focus();
      return;
    }
    if (!suggested_time) {
      showModalError("suggestModalError", "請選擇替代時段。");
      suggestTimeSelect.focus();
      return;
    }
    if (suggested_date === res.dining_date && suggested_time === res.time_slot) {
      showModalError("suggestModalError", "替代時段不可與原期望時段相同，請調整日期或時段。");
      suggestTimeSelect.focus();
      return;
    }
    if (res.has_wheelchair && !currentSeatIsValidFor(res, assigned_seat)) {
      showModalError("suggestModalError", "此訂位含輪椅需求，僅能預留一樓輪椅友善座位（A1–A3）。");
      suggestSeatSelect.focus();
      return;
    }
    if (!assigned_seat) {
      showModalError("suggestModalError", "請選擇要為顧客預留的座位。");
      suggestSeatSelect.focus();
      return;
    }
    if (staff_note.length > 300) {
      showModalError("suggestModalError", "替代時段說明請勿超過 300 個字。");
      suggestStaffNote.focus();
      return;
    }

    const submitBtn = $("suggestSubmitBtn");
    const busyText = res.status === "ALTERNATIVE_OFFERED" ? "更新中…" : "送出中…";
    lockModalButtons("suggestModal", true, submitBtn, busyText);
    try {
      const data = await api(`/api/staff/reservations/${res.id}/suggest`, {
        method: "POST",
        body: JSON.stringify({ suggested_date, suggested_time, assigned_seat, staff_note }),
      });
      closeModal("suggestModal");
      showToast(data.message || `已提出替代時段 ${suggested_time}`, "success");
      await loadReservations({ silent: true });
    } catch (err) {
      showModalError("suggestModalError", err.message || "送出替代時段失敗，請稍後再試。");
      if (err.status === 409) loadReservations({ silent: true });
    } finally {
      lockModalButtons("suggestModal", false, submitBtn);
    }
  });

  // ---------------------------------------------------------------------------
  // Modal 3: 無法安排
  // ---------------------------------------------------------------------------
  function openUnavailableModal(res, trigger) {
    clearModalError("unavailableModalError");
    $("unavailableModalSummary").textContent =
      `${res.booking_code}｜${res.customer_name}｜${res.dining_date} ${res.time_slot}｜${res.party_size} 位` +
      (res.has_wheelchair ? `｜輪椅 ×${res.wheelchair_count}` : "");
    $("unavailableStaffNote").value =
      "非常抱歉，該時段一樓輪椅友善座位與全區桌位皆已額滿，建議您改選其他日期或時段預約，我們將優先為您安排。";
    openModal("unavailableModal", trigger);
  }

  $("unavailableModalForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = state.activeReservation;
    if (!res) return;
    clearModalError("unavailableModalError");
    const noteEl = $("unavailableStaffNote");
    const staff_note = noteEl.value.trim();
    if (!staff_note) {
      showModalError("unavailableModalError", "請填寫要顯示給顧客的婉拒原因說明。");
      noteEl.focus();
      return;
    }
    if (staff_note.length > 300) {
      showModalError("unavailableModalError", "婉拒原因請勿超過 300 個字。");
      noteEl.focus();
      return;
    }
    const submitBtn = $("unavailableSubmitBtn");
    lockModalButtons("unavailableModal", true, submitBtn, "處理中…");
    try {
      const data = await api(`/api/staff/reservations/${res.id}/unavailable`, {
        method: "POST",
        body: JSON.stringify({ staff_note }),
      });
      closeModal("unavailableModal");
      showToast(data.message || `已將 ${res.booking_code} 標記為無法安排`, "info");
      await loadReservations({ silent: true });
    } catch (err) {
      showModalError("unavailableModalError", err.message || "操作失敗，請稍後再試。");
      if (err.status === 409) loadReservations({ silent: true });
    } finally {
      lockModalButtons("unavailableModal", false, submitBtn);
    }
  });

  // ---------------------------------------------------------------------------
  // Modal 4: 店員取消訂位（替代時段待回覆／已確認）
  // ---------------------------------------------------------------------------
  function openCancelModal(res, trigger) {
    clearModalError("cancelModalError");
    const isOffered = res.status === "ALTERNATIVE_OFFERED";
    $("cancelModalTitle").textContent = isOffered ? "取消替代時段安排" : "取消已確認訂位";
    $("cancelModalSummary").textContent =
      `${res.booking_code}｜${res.customer_name}｜${res.dining_date} ${res.time_slot}｜${res.party_size} 位` +
      (isOffered
        ? `｜已提出替代 ${res.suggested_date || res.dining_date} ${res.suggested_time}，取消後顧客將看到已取消狀態`
        : "｜座位將被釋出，顧客的專屬頁面會同步顯示已取消");
    $("cancelStaffNote").value =
      "因店內臨時狀況，很抱歉需取消您的訂位，建議您改選其他日期或時段，我們將優先為您安排。";
    openModal("cancelModal", trigger);
  }

  $("cancelModalForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const res = state.activeReservation;
    if (!res) return;
    clearModalError("cancelModalError");
    const noteEl = $("cancelStaffNote");
    const staff_note = noteEl.value.trim();
    if (!staff_note) {
      showModalError("cancelModalError", "請填寫要顯示給顧客的取消原因說明。");
      noteEl.focus();
      return;
    }
    if (staff_note.length > 300) {
      showModalError("cancelModalError", "取消原因請勿超過 300 個字。");
      noteEl.focus();
      return;
    }
    const submitBtn = $("cancelSubmitBtn");
    lockModalButtons("cancelModal", true, submitBtn, "取消中…");
    try {
      const data = await api(`/api/staff/reservations/${res.id}/cancel`, {
        method: "POST",
        body: JSON.stringify({ staff_note }),
      });
      closeModal("cancelModal");
      showToast(data.message || `已取消訂位 ${res.booking_code}`, "info");
      await loadReservations({ silent: true });
    } catch (err) {
      showModalError("cancelModalError", err.message || "取消失敗，請稍後再試。");
      if (err.status === 409) loadReservations({ silent: true });
    } finally {
      lockModalButtons("cancelModal", false, submitBtn);
    }
  });

  // ---------------------------------------------------------------------------
  // Modal 5: 通知紀錄
  // ---------------------------------------------------------------------------
  async function openNotificationsModal(res, trigger) {
    $("notificationsModalTitle").textContent = "通知紀錄（模擬發送）";
    $("notificationsModalSummary").textContent = `${res.booking_code}｜${res.customer_name}｜${res.phone}`;
    const body = $("notificationsModalBody");
    body.innerHTML = `<p class="notification-empty">正在載入通知紀錄…</p>`;
    openModal("notificationsModal", trigger);
    try {
      const data = await api(`/api/staff/reservations/${res.id}/notifications`);
      const list = data.notifications || [];
      if (!list.length) {
        body.innerHTML = `<p class="notification-empty">此訂位尚無通知紀錄。</p>`;
        return;
      }
      body.innerHTML = `<ol class="notification-items">${list
        .map(
          (n) => `
          <li class="notification-item">
            <div class="notif-head">
              <span class="channel-badge channel-${escapeHtml(n.channel)}">${escapeHtml(n.channel_label)}</span>
              <strong class="notif-event">${escapeHtml(n.event_label)}</strong>
              <span class="notif-time">${escapeHtml(formatTs(n.created_at))}</span>
            </div>
            <div class="notif-meta">收件人：${escapeHtml(n.recipient)} ・ 狀態：${n.status === "mocked" ? "模擬發送（未實際送出）" : escapeHtml(n.status)}</div>
            <p class="notif-msg">${escapeHtml(n.message)}</p>
          </li>`
        )
        .join("")}</ol>`;
    } catch (err) {
      body.innerHTML = `<p class="notification-empty" role="alert">${escapeHtml(err.message || "載入通知紀錄失敗。")}</p>`;
    }
  }

  // ---------------------------------------------------------------------------
  // Modal 6: 餐廳無障礙資訊設定
  // ---------------------------------------------------------------------------
  function populateSettingsForm(settings) {
    if (!settings) return;
    Object.entries(SETTINGS_INPUT_MAP).forEach(([key, id]) => {
      const el = $(id);
      if (el) el.value = settings[key] || "";
    });
  }

  async function loadSettings() {
    try {
      const data = await api("/api/staff/settings");
      state.settings = data.settings;
      populateSettingsForm(data.settings);
      return true;
    } catch (err) {
      if (err.status !== 401) showToast(err.message || "載入餐廳設定失敗", "error");
      return false;
    }
  }

  $("settingsBtn").addEventListener("click", async (e) => {
    clearModalError("settingsError");
    populateSettingsForm(state.settings);
    openModal("settingsModal", e.currentTarget);
    await loadSettings();
  });

  $("settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    clearModalError("settingsError");
    const payload = {};
    for (const [key, id] of Object.entries(SETTINGS_INPUT_MAP)) {
      const el = $(id);
      const value = el.value.trim();
      if (!value) {
        showModalError("settingsError", "所有餐廳無障礙資訊欄位皆為必填，請補齊後再儲存。");
        el.focus();
        return;
      }
      payload[key] = value;
    }
    const submitBtn = $("settingsSubmitBtn");
    lockModalButtons("settingsModal", true, submitBtn, "儲存中…");
    try {
      const data = await api("/api/staff/settings", { method: "PUT", body: JSON.stringify(payload) });
      state.settings = data.settings;
      populateSettingsForm(data.settings);
      closeModal("settingsModal");
      showToast(data.message || "餐廳無障礙資訊已更新", "success");
    } catch (err) {
      showModalError("settingsError", err.message || "儲存設定失敗，請稍後再試。");
    } finally {
      lockModalButtons("settingsModal", false, submitBtn);
    }
  });

  // ---------------------------------------------------------------------------
  // 篩選列事件
  // ---------------------------------------------------------------------------
  $("statusFilterTabs").addEventListener("click", (e) => {
    const tab = e.target.closest(".filter-tab");
    if (!tab) return;
    document.querySelectorAll("#statusFilterTabs .filter-tab").forEach((t) => {
      const active = t === tab;
      t.classList.toggle("active", active);
      t.setAttribute("aria-pressed", String(active));
    });
    state.statusFilter = tab.dataset.status;
    loadReservations();
  });

  const dateFilterInput = $("dateFilter");
  const clearDateBtn = $("clearDateBtn");
  dateFilterInput.addEventListener("change", () => {
    state.dateFilter = dateFilterInput.value;
    clearDateBtn.hidden = !state.dateFilter;
    loadReservations();
  });
  clearDateBtn.addEventListener("click", () => {
    dateFilterInput.value = "";
    state.dateFilter = "";
    clearDateBtn.hidden = true;
    loadReservations();
  });

  $("wheelchairOnlyToggle").addEventListener("change", (e) => {
    state.wheelchairOnly = e.currentTarget.checked;
    loadReservations();
  });

  $("refreshListBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    const orig = btn.textContent;
    btn.textContent = "更新中…";
    await loadReservations({ manual: true });
    btn.disabled = false;
    btn.textContent = orig;
  });

  $("resetDemoBtn").addEventListener("click", async () => {
    if (!window.confirm("確定要重置為初始 6 筆 Demo 測試資料嗎？\n（將清除目前所有訂位與通知紀錄，餐廳資訊設定會保留）")) return;
    try {
      const data = await api("/api/staff/demo/reset", { method: "POST" });
      showToast(data.message || "已重置 Demo 資料", "success");
      state.statusFilter = "all";
      state.dateFilter = "";
      state.wheelchairOnly = false;
      dateFilterInput.value = "";
      clearDateBtn.hidden = true;
      $("wheelchairOnlyToggle").checked = false;
      document.querySelectorAll("#statusFilterTabs .filter-tab").forEach((t) => {
        const active = t.dataset.status === "all";
        t.classList.toggle("active", active);
        t.setAttribute("aria-pressed", String(active));
      });
      await loadReservations({ silent: true });
    } catch (err) {
      showToast(err.message || "重置 Demo 資料失敗", "error");
    }
  });

  // ---------------------------------------------------------------------------
  // 初始化
  // ---------------------------------------------------------------------------
  loadSettings();
  loadReservations();
})();
