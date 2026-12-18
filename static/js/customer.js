(() => {
  "use strict";

  const STATE_TERMINAL = new Set(["UNAVAILABLE", "CANCELLED"]);
  const DEMO_CODES = ["RES-1001", "RES-1002", "RES-1003", "RES-1005", "RES-1006"];

  const state = {
    current: null,
    currentToken: null,
    restaurantInfo: null,
    wheelchairCount: 1,
    pollTimer: null,
    loadingAction: false,
    lastSignature: "",
    multiList: [],
    submitting: false,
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
    if (!toastEl) return;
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
    }, 3600);
  }

  function announce(message) {
    const el = $("statusAnnouncer");
    if (!el) return;
    el.textContent = "";
    setTimeout(() => {
      el.textContent = message;
    }, 30);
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

  function parseISODate(str) {
    const parts = String(str || "").split("-").map(Number);
    if (parts.length !== 3 || parts.some(Number.isNaN)) return null;
    return new Date(parts[0], parts[1] - 1, parts[2]);
  }

  function weekdayZh(str) {
    const d = parseISODate(str);
    if (!d) return "";
    return "週" + "日一二三四五六"[d.getDay()];
  }

  function formatDateLabel(str) {
    if (!str) return "";
    return `${str}（${weekdayZh(str)}）`;
  }

  function formatTimeStamp(ts) {
    if (!ts) return "";
    return String(ts).slice(0, 16);
  }

  function normalizePhone(value) {
    return String(value || "").replace(/[\s\-()]/g, "");
  }

  function signatureOf(res) {
    return JSON.stringify([
      res.status,
      res.dining_date,
      res.time_slot,
      res.suggested_date,
      res.suggested_time,
      res.assigned_seat,
      res.staff_note,
      res.cancel_reason,
      res.cancelled_by,
      res.updated_at,
    ]);
  }

  async function api(url, options = {}) {
    const opts = { ...options, headers: { Accept: "application/json", ...(options.headers || {}) } };
    if (options.body && !opts.headers["Content-Type"]) {
      opts.headers["Content-Type"] = "application/json";
    }
    let resp;
    try {
      resp = await fetch(url, opts);
    } catch (err) {
      const e = new Error("網路連線異常，請確認網路後再試。");
      e.network = true;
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

  function absoluteStatusUrl(res) {
    if (!res) return "";
    if (res.status_url) return new URL(res.status_url, window.location.origin).href;
    if (res.query_token) return new URL(`/r/${res.query_token}`, window.location.origin).href;
    return "";
  }

  // ---------------------------------------------------------------------------
  // Toast / 分頁
  // ---------------------------------------------------------------------------
  const tabBtnBook = $("tabBtnBook");
  const tabBtnTrack = $("tabBtnTrack");
  const viewBook = $("viewBook");
  const viewTrack = $("viewTrack");

  function switchTab(tabName, { updateUrl = true } = {}) {
    const isBook = tabName === "book";
    [tabBtnBook, tabBtnTrack].forEach((btn) => {
      const active = btn === (isBook ? tabBtnBook : tabBtnTrack);
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
      btn.tabIndex = active ? 0 : -1;
    });
    viewBook.hidden = !isBook;
    viewTrack.hidden = isBook;
    viewBook.classList.toggle("active", isBook);
    viewTrack.classList.toggle("active", !isBook);

    if (isBook) {
      stopPolling();
      if (updateUrl && window.location.pathname.startsWith("/r/")) {
        window.history.replaceState({}, "", "/");
      }
    } else {
      if (updateUrl && state.current) {
        const url = state.current.status_url || (state.current.query_token ? `/r/${state.current.query_token}` : "/");
        window.history.replaceState({}, "", url);
      }
      startPolling();
    }
    const content = document.querySelector(".app-content");
    if (content) content.scrollTo({ top: 0, behavior: "auto" });
  }

  tabBtnBook.addEventListener("click", () => switchTab("book"));
  tabBtnTrack.addEventListener("click", () => switchTab("track"));
  document.querySelector(".app-tabs").addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const target = viewBook.hidden ? tabBtnBook : tabBtnTrack;
    target.focus();
    switchTab(viewBook.hidden ? "book" : "track", { updateUrl: false });
  });

  function scrollToTop() {
    const content = document.querySelector(".app-content");
    if (content) content.scrollTo({ top: 0, behavior: "auto" });
    window.scrollTo({ top: 0, behavior: "auto" });
  }

  // ---------------------------------------------------------------------------
  // 裝飾用時鐘
  // ---------------------------------------------------------------------------
  function updatePhoneClock() {
    const el = $("phoneClock");
    if (!el) return;
    const now = new Date();
    el.textContent = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;
  }

  // ---------------------------------------------------------------------------
  // 表單
  // ---------------------------------------------------------------------------
  const bookingForm = $("bookingForm");
  const diningDateInput = $("diningDate");
  const partySizeSelect = $("partySize");
  const customerNameInput = $("customerName");
  const customerPhoneInput = $("customerPhone");
  const accessibilityNotesInput = $("accessibilityNotes");
  const hasWheelchairCheckbox = $("hasWheelchair");
  const wheelchairDetails = $("wheelchairDetails");
  const wheelchairCard = $("wheelchairCard");
  const wcCountDisplay = $("wcCountDisplay");
  const wcDecBtn = $("wcDecBtn");
  const wcIncBtn = $("wcIncBtn");
  const needSeatRemovalCheckbox = $("needSeatRemoval");
  const submitBookingBtn = $("submitBookingBtn");
  const submitBtnLabel = $("submitBtnLabel");
  const formErrorSummary = $("formErrorSummary");

  const FIELD_MAP = {
    customer_name: { input: customerNameInput, error: "errCustomerName" },
    phone: { input: customerPhoneInput, error: "errCustomerPhone" },
    dining_date: { input: diningDateInput, error: "errDiningDate" },
    time_slot: { input: null, error: "errTimeSlot" },
    party_size: { input: partySizeSelect, error: "errPartySize" },
    wheelchair_count: { input: wcIncBtn, error: "errWheelchairCount" },
    accessibility_notes: { input: accessibilityNotesInput, error: "errAccessibilityNotes" },
  };

  function initDates() {
    const now = new Date();
    diningDateInput.min = formatDateISO(now);
    const tomorrow = new Date(now);
    tomorrow.setDate(now.getDate() + 1);
    diningDateInput.value = formatDateISO(tomorrow);
  }

  function setFieldError(errorId, message, inputEl = null) {
    const original = FIELD_MAP[Object.keys(FIELD_MAP).find((k) => FIELD_MAP[k].error === errorId)];
    const el = $(errorId);
    if (el) {
      el.textContent = message || "";
      el.hidden = !message;
    }
    const target = inputEl || (original && original.input);
    if (target) {
      if (message) target.setAttribute("aria-invalid", "true");
      else target.removeAttribute("aria-invalid");
    }
    if (errorId === "errTimeSlot") {
      document.querySelectorAll('#timeSlotGroup input[type="radio"]').forEach((r) => {
        if (message) r.setAttribute("aria-invalid", "true");
        else r.removeAttribute("aria-invalid");
      });
    }
  }

  function clearAllFieldErrors() {
    Object.values(FIELD_MAP).forEach(({ error }) => setFieldError(error, ""));
    formErrorSummary.hidden = true;
    formErrorSummary.textContent = "";
  }

  function setFormSummary(message) {
    if (!message) {
      formErrorSummary.hidden = true;
      formErrorSummary.textContent = "";
      return;
    }
    formErrorSummary.textContent = message;
    formErrorSummary.hidden = false;
  }

  function getSelectedTimeSlot() {
    const checked = document.querySelector('#timeSlotGroup input[name="time_slot"]:checked');
    return checked ? checked.value : "";
  }

  function setSelectedTimeSlot(value) {
    const input = document.querySelector(`#timeSlotGroup input[name="time_slot"][value="${value}"]`);
    if (input) input.checked = true;
  }

  function clampWheelchairCount() {
    const max = Math.max(1, parseInt(partySizeSelect.value, 10) || 1);
    if (state.wheelchairCount > max) state.wheelchairCount = max;
    if (state.wheelchairCount < 1) state.wheelchairCount = 1;
  }

  function syncWheelchairUI() {
    const checked = hasWheelchairCheckbox.checked;
    wheelchairDetails.hidden = !checked;
    wheelchairCard.classList.toggle("is-active", checked);
    needSeatRemovalCheckbox.disabled = !checked;
    clampWheelchairCount();
    wcCountDisplay.textContent = `${state.wheelchairCount} 台`;
    const max = Math.max(1, parseInt(partySizeSelect.value, 10) || 1);
    wcDecBtn.disabled = state.wheelchairCount <= 1;
    wcIncBtn.disabled = state.wheelchairCount >= max;
    if (!checked) setFieldError("errWheelchairCount", "");
  }

  hasWheelchairCheckbox.addEventListener("change", () => {
    if (hasWheelchairCheckbox.checked && state.wheelchairCount < 1) state.wheelchairCount = 1;
    if (hasWheelchairCheckbox.checked && !needSeatRemovalCheckbox.dataset.touched) {
      // 預設不強制勾選，由顧客自行決定是否移開座椅
    }
    syncWheelchairUI();
  });

  wcDecBtn.addEventListener("click", () => {
    if (state.wheelchairCount > 1) {
      state.wheelchairCount -= 1;
      setFieldError("errWheelchairCount", "");
      syncWheelchairUI();
    }
  });

  wcIncBtn.addEventListener("click", () => {
    const max = Math.max(1, parseInt(partySizeSelect.value, 10) || 1);
    if (state.wheelchairCount < max) {
      state.wheelchairCount += 1;
      setFieldError("errWheelchairCount", "");
      syncWheelchairUI();
    } else {
      showToast("輪椅數量不可超過用餐總人數", "warning");
    }
  });

  partySizeSelect.addEventListener("change", () => {
    setFieldError("errPartySize", "");
    syncWheelchairUI();
  });

  diningDateInput.addEventListener("change", () => setFieldError("errDiningDate", ""));
  customerNameInput.addEventListener("input", () => setFieldError("errCustomerName", ""));
  customerPhoneInput.addEventListener("input", () => setFieldError("errCustomerPhone", ""));
  accessibilityNotesInput.addEventListener("input", () => setFieldError("errAccessibilityNotes", ""));
  document.querySelectorAll('#timeSlotGroup input[name="time_slot"]').forEach((r) => {
    r.addEventListener("change", () => setFieldError("errTimeSlot", ""));
  });

  function validateForm() {
    clearAllFieldErrors();
    const errors = [];
    const addError = (field, message) => {
      const map = FIELD_MAP[field];
      if (map) setFieldError(map.error, message);
      errors.push({ field, message });
    };

    const name = customerNameInput.value.trim();
    if (!name) addError("customer_name", "請填寫訂位人姓名。");
    else if (name.length > 40) addError("customer_name", "姓名請勿超過 40 個字。");

    const phoneNorm = normalizePhone(customerPhoneInput.value);
    if (!/^\d{8,15}$/.test(phoneNorm)) addError("phone", "請填寫正確的聯絡手機號碼（8–15 碼數字）。");

    const dateVal = diningDateInput.value;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(dateVal)) {
      addError("dining_date", "請選擇用餐日期。");
    } else if (dateVal < todayISO()) {
      addError("dining_date", "不可選擇過去的日期，請改選今天或之後的日期。");
    }

    const party = parseInt(partySizeSelect.value, 10);
    if (!Number.isInteger(party) || party < 1 || party > 20) addError("party_size", "請選擇 1 至 20 人的用餐人數。");

    const slot = getSelectedTimeSlot();
    if (!slot) addError("time_slot", "請選擇期望用餐時段。");

    if (hasWheelchairCheckbox.checked) {
      const max = Number.isInteger(party) && party > 0 ? party : 20;
      if (!Number.isInteger(state.wheelchairCount) || state.wheelchairCount < 1 || state.wheelchairCount > max) {
        addError("wheelchair_count", `輪椅數量須介於 1 至 ${max} 台之間（不可大於用餐人數）。`);
      }
    }

    const notes = accessibilityNotesInput.value.trim();
    if (notes.length > 300) addError("accessibility_notes", "備註內容請勿超過 300 個字。");

    if (errors.length) {
      setFormSummary(`尚有 ${errors.length} 個欄位需要修正，請依下方提示調整後再送出。`);
      const first = errors[0];
      const map = FIELD_MAP[first.field];
      let focusEl = map && map.input;
      if (first.field === "time_slot") focusEl = document.querySelector('#timeSlotGroup input[name="time_slot"]');
      if (focusEl && typeof focusEl.focus === "function") focusEl.focus();
      showToast("請檢查表單標示的欄位", "error");
      return null;
    }

    const accessibilityTags = Array.from(
      document.querySelectorAll('input[name="accessibility_tags"]:checked')
    ).map((el) => el.value);

    return {
      customer_name: name,
      phone: customerPhoneInput.value.trim(),
      dining_date: dateVal,
      time_slot: slot,
      party_size: party,
      has_wheelchair: hasWheelchairCheckbox.checked,
      wheelchair_count: hasWheelchairCheckbox.checked ? state.wheelchairCount : 0,
      need_seat_removal: hasWheelchairCheckbox.checked && needSeatRemovalCheckbox.checked,
      accessibility_tags: accessibilityTags,
      accessibility_notes: notes,
    };
  }

  function setSubmitting(busy) {
    state.submitting = busy;
    submitBookingBtn.disabled = busy;
    bookingForm.setAttribute("aria-busy", String(busy));
    submitBtnLabel.textContent = busy ? "送出申請中，請稍候…" : "送出無障礙訂位申請";
  }

  bookingForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (state.submitting) return;
    const payload = validateForm();
    if (!payload) return;

    setSubmitting(true);
    try {
      const data = await api("/api/reservations", { method: "POST", body: JSON.stringify(payload) });
      const res = data.reservation;
      setSubmitting(false);
      showToast(`訂位申請已送出！編號 ${res.booking_code}`, "success");
      openReservation(res, { scrollTop: true, focusHeading: true, announceText: "訂位申請已送出，等待店家確認。" });
    } catch (err) {
      setSubmitting(false);
      handleApiFormError(err, "送出訂位失敗，請稍後再試。");
    }
  });

  function handleApiFormError(err, fallback) {
    const message = (err && err.message) || fallback;
    if (err && err.field && FIELD_MAP[err.field]) {
      const map = FIELD_MAP[err.field];
      setFieldError(map.error, message);
      setFormSummary(message);
      let focusEl = map.input;
      if (err.field === "time_slot") focusEl = document.querySelector('#timeSlotGroup input[name="time_slot"]');
      if (focusEl && typeof focusEl.focus === "function") focusEl.focus();
    } else {
      setFormSummary(message);
    }
    showToast(message, "error");
  }

  function resetBookingForm({ keepContact = false } = {}) {
    if (!keepContact) {
      customerNameInput.value = "";
      customerPhoneInput.value = "";
    }
    initDates();
    partySizeSelect.value = "4";
    setSelectedTimeSlot("18:30");
    hasWheelchairCheckbox.checked = false;
    needSeatRemovalCheckbox.checked = false;
    accessibilityNotesInput.value = "";
    document.querySelectorAll('input[name="accessibility_tags"]').forEach((el) => {
      el.checked = false;
    });
    state.wheelchairCount = 1;
    syncWheelchairUI();
    clearAllFieldErrors();
  }

  // 復原先前輸入（重新訂位時只保留姓名／手機，其餘回到預設）
  function prepareRebooking() {
    const prev = state.current;
    resetBookingForm({ keepContact: true });
    if (prev) {
      customerNameInput.value = prev.customer_name || "";
      customerPhoneInput.value = prev.phone || "";
    }
    switchTab("book");
    diningDateInput.focus();
  }

  // ---------------------------------------------------------------------------
  // 餐廳無障礙資訊（預覽卡與動線指引共用）
  // ---------------------------------------------------------------------------
  async function loadRestaurantInfo() {
    try {
      const info = await api("/api/restaurant-info");
      state.restaurantInfo = info;
      applyRestaurantInfo(info);
    } catch (_) {
      // 保留伺服器端渲染的靜態預設內容
    }
  }

  function applyRestaurantInfo(info) {
    if (!info || !Array.isArray(info.facilities)) return;
    info.facilities.forEach((f) => {
      const article = document.querySelector(`#facilityList [data-facility="${f.key}"]`);
      if (!article) return;
      const titleEl = article.querySelector(".facility-title");
      const detailEl = article.querySelector(".facility-detail");
      if (titleEl) titleEl.textContent = f.title;
      if (detailEl) detailEl.textContent = f.detail;
    });
  }

  function getFacility(key) {
    if (state.restaurantInfo && Array.isArray(state.restaurantInfo.facilities)) {
      const found = state.restaurantInfo.facilities.find((f) => f.key === key);
      if (found) return found;
    }
    const el = document.querySelector(`#facilityList [data-facility="${key}"]`);
    return {
      key,
      title: (el && el.querySelector(".facility-title") ? el.querySelector(".facility-title").textContent : "") || key,
      detail: (el && el.querySelector(".facility-detail") ? el.querySelector(".facility-detail").textContent : "") || "",
    };
  }

  function facilityIcon(key) {
    if (key === "ramp") {
      return `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3 20h18"/><path d="M4 17L20 9"/><path d="M16 7l4 2-1 4"/></svg>`;
    }
    if (key === "table") {
      return `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 9h16"/><path d="M6 9v10"/><path d="M18 9v10"/><path d="M9 14h6"/></svg>`;
    }
    return `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="4" y="3" width="16" height="18" rx="2"/><circle cx="12" cy="9" r="2"/><path d="M9 17v-3a3 3 0 0 1 6 0v3"/></svg>`;
  }

  function buildFacilityListHtml() {
    return ["ramp", "table", "restroom"]
      .map((key) => {
        const f = getFacility(key);
        return `
          <article class="facility-item">
            <div class="facility-icon facility-icon-${key === "ramp" ? "green" : key === "table" ? "amber" : "blue"}" aria-hidden="true">${facilityIcon(key)}</div>
            <div>
              <h4 class="facility-title">${escapeHtml(f.title)}</h4>
              <p class="facility-detail">${escapeHtml(f.detail)}</p>
            </div>
          </article>`;
      })
      .join("");
  }

  // ---------------------------------------------------------------------------
  // 查詢
  // ---------------------------------------------------------------------------
  const lookupForm = $("lookupForm");
  const lookupInput = $("lookupInput");
  const lookupError = $("lookupError");
  const multiMatchBox = $("multiMatchBox");
  const trackEmptyState = $("trackEmptyState");
  const statusResultContainer = $("statusResultContainer");

  function setLookupError(message) {
    lookupError.textContent = message || "";
    lookupError.hidden = !message;
    if (message) lookupInput.setAttribute("aria-invalid", "true");
    else lookupInput.removeAttribute("aria-invalid");
  }

  async function performLookup(query, { quiet = false } = {}) {
    const q = String(query || "").trim();
    setLookupError("");
    if (!q) {
      setLookupError("請輸入訂位編號（例如 RES-1001）或手機號碼。");
      lookupInput.focus();
      return;
    }
    try {
      const data = await api(`/api/reservations/lookup?q=${encodeURIComponent(q)}`);
      const list = data.reservations || [];
      if (!list.length) {
        setLookupError("找不到符合的訂位紀錄，請確認訂位編號或手機號碼。");
        return;
      }
      state.multiList = list;
      if (list.length > 1) renderMultiMatchList(list, list[0].booking_code);
      else multiMatchBox.hidden = true;
      openReservation(list[0], { scrollTop: false, updateUrl: true, keepMulti: list.length > 1 });
    } catch (err) {
      setLookupError(err.message || "查詢失敗，請稍後再試。");
      if (!quiet) showToast(err.message || "查詢失敗，請稍後再試。", "error");
    }
  }

  function renderMultiMatchList(list, activeCode) {
    multiMatchBox.innerHTML = `
      <div class="multi-match-title" id="multiMatchTitle">找到 ${list.length} 筆訂位紀錄，點選切換查看：</div>
      <div class="multi-match-list" role="group" aria-labelledby="multiMatchTitle">
        ${list
          .map(
            (r) => `
          <button type="button" class="multi-match-item ${r.booking_code === activeCode ? "active" : ""}"
                  data-code="${escapeHtml(r.booking_code)}" aria-pressed="${r.booking_code === activeCode}">
            <span class="multi-match-main"><strong>${escapeHtml(r.booking_code)}</strong>・${escapeHtml(r.dining_date)} ${escapeHtml(r.time_slot)}・${escapeHtml(r.customer_name)}</span>
            <span class="mini-status mini-${escapeHtml(r.status.toLowerCase())}">${escapeHtml(r.status_short_label || r.status)}</span>
          </button>`
          )
          .join("")}
      </div>`;
    multiMatchBox.hidden = false;
    multiMatchBox.querySelectorAll(".multi-match-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        const match = state.multiList.find((item) => item.booking_code === btn.dataset.code);
        if (!match) return;
        multiMatchBox.querySelectorAll(".multi-match-item").forEach((b) => {
          const active = b === btn;
          b.classList.toggle("active", active);
          b.setAttribute("aria-pressed", String(active));
        });
        openReservation(match, { scrollTop: false, updateUrl: true, keepMulti: true });
      });
    });
  }

  lookupForm.addEventListener("submit", (e) => {
    e.preventDefault();
    performLookup(lookupInput.value);
  });

  function setupQuickLinks() {
    document.querySelectorAll(".quick-chip[data-code]").forEach((btn) => {
      if (!btn.dataset.bound) {
        btn.dataset.bound = "1";
        btn.addEventListener("click", () => {
          const code = btn.dataset.code;
          if (!DEMO_CODES.includes(code)) return;
          lookupInput.value = code;
          switchTab("track", { updateUrl: false });
          performLookup(code);
        });
      }
    });
  }

  // ---------------------------------------------------------------------------
  // 開啟／渲染一筆訂位
  // ---------------------------------------------------------------------------
  function openReservation(res, { scrollTop = true, updateUrl = true, focusHeading = false, announceText = "", keepMulti = false } = {}) {
    state.current = res;
    state.currentToken = res.query_token;
    state.lastSignature = signatureOf(res);
    if (!keepMulti) multiMatchBox.hidden = true;
    setLookupError("");
    trackEmptyState.hidden = true;
    statusResultContainer.hidden = false;
    lookupInput.value = res.booking_code;
    if (updateUrl) {
      const url = res.status_url || `/r/${res.query_token}`;
      window.history.replaceState({}, "", url);
    }
    renderReservation(res);
    if (scrollTop) scrollToTop();
    if (focusHeading) focusStatusHeading();
    if (announceText) announce(announceText);
    else announce(`目前狀態：${res.status_label}`);
    document.title = `${res.status_short_label}｜${res.booking_code}｜森食光餐廳`;
    startPolling();
  }

  function focusStatusHeading() {
    const heading = statusResultContainer.querySelector(".status-heading");
    if (!heading) return;
    heading.setAttribute("tabindex", "-1");
    heading.focus({ preventScroll: true });
  }

  function renderReservation(res) {
    state.current = res;
    state.currentToken = res.query_token;
    state.lastSignature = signatureOf(res);
    statusResultContainer.innerHTML = buildStatusHtml(res);
    bindStatusEvents(res);
  }

  function buildStatusHtml(res) {
    if (res.status === "PENDING") return buildPendingHtml(res);
    if (res.status === "ALTERNATIVE_OFFERED") return buildAlternativeHtml(res);
    if (res.status === "CONFIRMED") return buildConfirmedHtml(res);
    if (res.status === "UNAVAILABLE") return buildUnavailableHtml(res);
    return buildCancelledHtml(res);
  }

  function buildShareCard(res) {
    const absolute = absoluteStatusUrl(res);
    return `
      <section class="share-link-card" aria-label="專屬狀態查詢連結">
        <div class="share-link-head">
          <div>
            <span class="share-link-label">訂位編號</span>
            <strong class="booking-code-text mono">${escapeHtml(res.booking_code)}</strong>
          </div>
          <span class="share-link-badge">專屬查詢連結</span>
        </div>
        <div class="share-link-row">
          <input type="text" class="share-link-input" id="shareLinkInput" readonly
                 value="${escapeHtml(absolute)}" aria-label="專屬狀態查詢連結" />
          <button type="button" class="btn btn-secondary btn-copy" id="btnCopyLink">複製連結</button>
        </div>
        <p class="share-link-note">請儲存此連結或加入書籤，關閉網頁後仍可回來查看最新進度。</p>
      </section>`;
  }

  function buildSummaryDetails(res) {
    const wcText = res.has_wheelchair
      ? `輪椅 × ${res.wheelchair_count} 台${res.need_seat_removal ? "・需移開座椅" : ""}`
      : "一般訂位（無輪椅需求）";
    const tagsHtml =
      res.accessibility_tags && res.accessibility_tags.length
        ? `<div class="summary-tags" aria-label="無障礙需求標籤">${res.accessibility_tags
            .map((t) => `<span class="summary-tag">${escapeHtml(t)}</span>`)
            .join("")}</div>`
        : "";
    const notesHtml = res.accessibility_notes
      ? `<div class="summary-note-box"><strong>顧客備註：</strong>${escapeHtml(res.accessibility_notes)}</div>`
      : "";
    return `
      <div class="summary-grid" aria-label="訂位摘要">
        <div class="summary-cell">
          <span class="cell-label">訂位編號</span>
          <span class="cell-value mono">${escapeHtml(res.booking_code)}</span>
        </div>
        <div class="summary-cell">
          <span class="cell-label">訂位人</span>
          <span class="cell-value">${escapeHtml(res.customer_name)}（${escapeHtml(res.phone)}）</span>
        </div>
        <div class="summary-cell">
          <span class="cell-label">用餐日期與時段</span>
          <span class="cell-value">${escapeHtml(res.dining_date)} ${escapeHtml(res.time_slot)}</span>
        </div>
        <div class="summary-cell">
          <span class="cell-label">人數與輪椅需求</span>
          <span class="cell-value">${escapeHtml(res.party_size)} 位・${escapeHtml(wcText)}</span>
        </div>
      </div>
      ${tagsHtml}
      ${notesHtml}`;
  }

  function buildFloorplanSvg(res, seatLabel) {
    const titleId = `floorplanTitle-${res.booking_code}`;
    const seatShort = (seatLabel || "一樓友善區").split(" ")[0] || "A1";
    return `
      <div class="floorplan-box">
        <svg viewBox="0 0 340 165" class="floorplan-svg" role="img" aria-labelledby="${escapeHtml(titleId)}">
          <title id="${escapeHtml(titleId)}">餐廳一樓平緩斜坡、友善座位與無障礙廁所動線示意圖</title>
          <rect x="8" y="8" width="324" height="149" rx="12" fill="#F4F7F5" stroke="#C8D6CE" stroke-width="1.5"/>
          <rect x="16" y="106" width="96" height="38" rx="8" fill="#E8F3EC" stroke="#1B4D3A" stroke-width="1.5"/>
          <text x="64" y="122" text-anchor="middle" font-size="10.5" font-weight="700" fill="#1B4D3A">正門左側斜坡</text>
          <text x="64" y="135" text-anchor="middle" font-size="9" fill="#3E5548">平緩無台階入口</text>
          <line x1="112" y1="125" x2="144" y2="125" stroke="#9A4A12" stroke-width="3" stroke-dasharray="4 3"/>
          <text x="128" y="146" text-anchor="middle" font-size="9" fill="#8A3F0B">自動感應門</text>
          <path d="M144 125 L202 125 L202 74" fill="none" stroke="#1B4D3A" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
          <polygon points="202,68 197,77 207,77" fill="#1B4D3A"/>
          <path d="M202 95 L108 95 L108 62" fill="none" stroke="#1D5D8C" stroke-width="2" stroke-dasharray="4 3"/>
          <polygon points="108,56 104,64 112,64" fill="#1D5D8C"/>
          <rect x="155" y="20" width="158" height="48" rx="9" fill="#1B4D3A"/>
          <text x="234" y="40" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">${escapeHtml(seatShort)} 友善座位區</text>
          <text x="234" y="55" text-anchor="middle" font-size="9" fill="#D5EAE0">寬走道・輪椅好停靠</text>
          <rect x="22" y="20" width="112" height="36" rx="8" fill="#EBF4FA" stroke="#1D5D8C" stroke-width="1.5"/>
          <text x="78" y="36" text-anchor="middle" font-size="10" font-weight="700" fill="#1D5D8C">一樓無障礙廁所</text>
          <text x="78" y="49" text-anchor="middle" font-size="8.5" fill="#2F5975">平面直達・免上樓</text>
        </svg>
      </div>`;
  }

  function buildRouteGuide(res) {
    const seatLabel = res.assigned_seat || "一樓座位區";
    const ramp = getFacility("ramp");
    const table = getFacility("table");
    const restroom = getFacility("restroom");
    const seatStepText = res.has_wheelchair
      ? `${escapeHtml(table.detail)} 我們已為您預留輪椅停靠與迴轉空間。`
      : `${escapeHtml(table.detail)} 您的座位位於一樓平整地面，同行親友可安心入座。`;
    return `
      <section class="route-guide-card" aria-label="入店與無障礙設施動線指引">
        <div class="route-guide-header">
          <span class="route-pill">出門前必看</span>
          <h3>入店與設施動線指引</h3>
          <p>讓您從下車到入座都能輕鬆順暢、無須現場摸索。</p>
        </div>
        ${buildFloorplanSvg(res, seatLabel)}
        <ol class="route-steps">
          <li class="route-step">
            <span class="step-num" aria-hidden="true">1</span>
            <div>
              <h4>入店動線：${escapeHtml(ramp.title)}</h4>
              <p>${escapeHtml(ramp.detail)}</p>
            </div>
          </li>
          <li class="route-step">
            <span class="step-num" aria-hidden="true">2</span>
            <div>
              <h4>座位資訊：${escapeHtml(seatLabel)}</h4>
              <p>${seatStepText}</p>
            </div>
          </li>
          <li class="route-step">
            <span class="step-num" aria-hidden="true">3</span>
            <div>
              <h4>廁所位置：${escapeHtml(restroom.title)}</h4>
              <p>${escapeHtml(restroom.detail)}</p>
            </div>
          </li>
        </ol>
      </section>`;
  }

  function buildRouteDetails(res) {
    return `
      <details class="route-details">
        <summary>查看無障礙動線說明</summary>
        <div class="route-details-body">
          <div class="facility-list">${buildFacilityListHtml()}</div>
          <p class="route-details-tip">確認訂位後，將依您的座位區域顯示完整入店動線圖與指引。</p>
        </div>
      </details>`;
  }

  function buildPendingHtml(res) {
    const reassure = res.has_wheelchair
      ? "店員正在為您確認 <strong>一樓輪椅友善座位空間</strong>（含桌下淨高與輪椅停靠空間），確認後將立即更新座位區域與完整入店動線。"
      : "店員正在為您確認該時段座位配置，確認後將立即更新於此頁面，敬請稍候。";
    return `
      <article class="card status-card status-pending animate-fade-up">
        <div class="status-banner banner-pending">
          <span class="status-icon" aria-hidden="true">
            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
              <circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>
            </svg>
          </span>
          <div>
            <div class="status-kicker">目前狀態：等待店家確認</div>
            <h2 class="status-heading"><span aria-hidden="true">⏳</span> 訂位申請已送出</h2>
          </div>
        </div>
        <p class="reassure-box">${reassure}</p>
        ${buildShareCard(res)}
        <div class="status-actions-row">
          <button type="button" class="btn btn-secondary js-action-btn" id="btnRefreshStatus">重新整理進度</button>
          <button type="button" class="btn btn-ghost-danger js-action-btn" id="btnCancelPending">取消此訂位申請</button>
        </div>
        <p class="auto-refresh-note"><span class="pulse-dot" aria-hidden="true"></span>此頁每 10 秒自動更新，也可手動重新整理</p>
        ${buildRouteDetails(res)}
        ${buildSummaryDetails(res)}
      </article>`;
  }

  function buildAlternativeHtml(res) {
    const newDate = res.suggested_date || res.dining_date;
    return `
      <article class="card status-card status-suggested animate-fade-up">
        <div class="status-banner banner-suggested">
          <span class="status-icon" aria-hidden="true">
            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
              <path d="M9 18h6"/><path d="M10 22h4"/>
              <path d="M12 2a7 7 0 0 0-4 12.7c.6.5 1 1.2 1 2V17h6v-.3c0-.8.4-1.5 1-2A7 7 0 0 0 12 2z"/>
            </svg>
          </span>
          <div>
            <div class="status-kicker">需要您的回覆</div>
            <h2 class="status-heading"><span aria-hidden="true">💡</span> 店家提供替代時段</h2>
          </div>
        </div>

        <p class="suggested-intro">您原期望的時段目前合適座位已滿，店家已為您優先保留以下替代時段與座位，請確認是否方便配合：</p>

        <div class="slot-compare-box" role="group" aria-label="原期望時段與建議替代時段比較">
          <div class="slot-old">
            <span class="slot-label">原期望時段</span>
            <span class="slot-date">${escapeHtml(formatDateLabel(res.dining_date))}</span>
            <span class="slot-time">${escapeHtml(res.time_slot)}</span>
            <span class="slot-tag">原時段已滿</span>
          </div>
          <div class="slot-arrow" aria-hidden="true">→</div>
          <div class="slot-new">
            <span class="slot-label">建議替代時段</span>
            <span class="slot-date">${escapeHtml(formatDateLabel(newDate))}</span>
            <span class="slot-time">${escapeHtml(res.suggested_time)}</span>
            <span class="slot-tag">優先為您保留</span>
          </div>
        </div>

        <div class="reserved-seat-pill">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"/><circle cx="12" cy="10" r="3"/>
          </svg>
          預留座位：<strong>${escapeHtml(res.assigned_seat || "一樓友善座位")}</strong>
        </div>

        ${res.staff_note ? `<div class="staff-reply-bubble"><strong>店家說明：</strong>${escapeHtml(res.staff_note)}</div>` : ""}

        <div class="suggest-cta-stack">
          <button type="button" class="btn btn-primary btn-block btn-lg js-action-btn" id="btnAcceptSuggested">
            ✓ 接受新時段（${escapeHtml(res.suggested_time)}）並確認
          </button>
          <button type="button" class="btn btn-outline-danger btn-block btn-lg js-action-btn" id="btnRejectSuggested">
            無法配合，取消訂位
          </button>
        </div>
        <p class="suggest-note">接受後將立即確認座位並顯示完整入店動線；若無法配合，取消後此保留時段將釋出，需重新訂位。</p>

        ${buildShareCard(res)}
        ${buildRouteDetails(res)}
        ${buildSummaryDetails(res)}
      </article>`;
  }

  function buildConfirmedHtml(res) {
    const seatLabel = res.assigned_seat || "一樓座位區";
    const acceptedLine = res.accepted_at
      ? `<p class="conf-meta">已於 ${escapeHtml(formatTimeStamp(res.accepted_at))} 接受替代時段並完成確認</p>`
      : "";
    const guideHtml = res.has_wheelchair
      ? buildRouteGuide(res)
      : `
        <section class="general-seat-card" aria-label="一般座位安排">
          <h3>您的座位安排</h3>
          <p>已為您保留 <strong>${escapeHtml(seatLabel)}</strong>（${escapeHtml(res.party_size)} 位）。本館一樓全區為平整地面，同行親友可安心入座。</p>
        </section>
        <details class="route-details route-details-standalone">
          <summary>查看無障礙設施與動線說明（同行親友參考）</summary>
          <div class="route-details-body">${buildRouteGuide(res)}</div>
        </details>`;

    return `
      <article class="card status-card status-confirmed animate-fade-up">
        <div class="status-banner banner-confirmed">
          <span class="status-icon" aria-hidden="true">
            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4">
              <path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/>
            </svg>
          </span>
          <div>
            <div class="status-kicker">預約成功・歡迎光臨</div>
            <h2 class="status-heading"><span aria-hidden="true">✅</span> 訂位已確認</h2>
          </div>
        </div>

        <div class="confirmed-highlight">
          <div class="conf-row">
            <div>
              <span class="conf-label">最終用餐時間</span>
              <div class="conf-big">${escapeHtml(formatDateLabel(res.dining_date))} ${escapeHtml(res.time_slot)}</div>
            </div>
            <div class="conf-party">${escapeHtml(res.party_size)} 位</div>
          </div>
          <div class="conf-seat-row">
            <span>已安排座位區域</span>
            <strong>${escapeHtml(seatLabel)}</strong>
          </div>
          ${acceptedLine}
        </div>

        ${res.staff_note ? `<div class="staff-reply-bubble bubble-green"><strong>店員貼心叮嚀：</strong>${escapeHtml(res.staff_note)}</div>` : ""}

        ${buildShareCard(res)}
        ${guideHtml}

        <div class="status-actions-row">
          <button type="button" class="btn btn-secondary js-action-btn" id="btnRefreshStatus">重新整理狀態</button>
          <button type="button" class="btn btn-ghost-danger js-action-btn" id="btnCancelConfirmed">取消已確認訂位</button>
        </div>
        <p class="auto-refresh-note"><span class="pulse-dot" aria-hidden="true"></span>此頁每 10 秒自動更新；若需取消已確認訂位，請按上方按鈕並再次確認</p>
        ${buildSummaryDetails(res)}
      </article>`;
  }

  function buildUnavailableHtml(res) {
    return `
      <article class="card status-card status-closed animate-fade-up">
        <div class="status-banner banner-closed">
          <span class="status-icon" aria-hidden="true">
            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
              <circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/>
            </svg>
          </span>
          <div>
            <div class="status-kicker">訂位未成立</div>
            <h2 class="status-heading"><span aria-hidden="true">❌</span> 目前無法安排</h2>
          </div>
        </div>
        ${res.staff_note ? `<div class="staff-reply-bubble"><strong>店家說明：</strong>${escapeHtml(res.staff_note)}</div>` : ""}
        <p class="reassure-box">目前該時段沒有合適的座位安排，真的很抱歉。您可以重新選擇其他日期或時段，我們將優先為您確認。</p>
        ${buildSummaryDetails(res)}
        <div class="suggest-cta-stack">
          <button type="button" class="btn btn-primary btn-block btn-lg js-action-btn" id="btnRebook">重新選擇其他日期／時段</button>
        </div>
      </article>`;
  }

  function buildCancelledHtml(res) {
    const reasonHtml = res.cancel_reason
      ? `<div class="staff-reply-bubble"><strong>取消原因：</strong>${escapeHtml(res.cancel_reason)}</div>`
      : "";
    const staffNoteHtml = res.cancelled_by === "staff" && res.staff_note
      ? `<div class="staff-reply-bubble"><strong>店家說明：</strong>${escapeHtml(res.staff_note)}</div>`
      : "";
    return `
      <article class="card status-card status-closed animate-fade-up">
        <div class="status-banner banner-closed">
          <span class="status-icon" aria-hidden="true">
            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
              <circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/>
            </svg>
          </span>
          <div>
            <div class="status-kicker">訂位已取消</div>
            <h2 class="status-heading">已取消本次訂位</h2>
          </div>
        </div>
        ${reasonHtml}
        ${staffNoteHtml}
        <p class="reassure-box">此訂位已取消，店家保留的時段已釋出。若仍需要用餐，歡迎重新選擇日期與時段。</p>
        ${buildSummaryDetails(res)}
        <div class="suggest-cta-stack">
          <button type="button" class="btn btn-primary btn-block btn-lg js-action-btn" id="btnRebook">重新選擇日期／時段訂位</button>
        </div>
      </article>`;
  }

  // ---------------------------------------------------------------------------
  // 狀態頁互動
  // ---------------------------------------------------------------------------
  function bindStatusEvents(res) {
    const copyBtn = $("btnCopyLink");
    if (copyBtn) copyBtn.addEventListener("click", () => copyShareLink(copyBtn));

    const refreshBtn = $("btnRefreshStatus");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", async () => {
        refreshBtn.disabled = true;
        refreshBtn.textContent = "更新中…";
        await refreshCurrentBooking(true);
        if (refreshBtn.isConnected) {
          refreshBtn.disabled = false;
          refreshBtn.textContent = "重新整理進度";
        }
      });
    }

    const cancelPending = $("btnCancelPending");
    if (cancelPending) {
      cancelPending.addEventListener("click", async () => {
        const ok = await openConfirmDialog({
          title: "確定要取消這筆訂位申請嗎？",
          message: "取消後此申請將失效；若日後仍需要用餐，需重新送出訂位。",
          confirmText: "確定取消申請",
          cancelText: "先不要，保留申請",
        });
        if (ok) respondToBooking("cancel", cancelPending);
      });
    }

    const acceptBtn = $("btnAcceptSuggested");
    if (acceptBtn) acceptBtn.addEventListener("click", () => respondToBooking("accept", acceptBtn));

    const rejectBtn = $("btnRejectSuggested");
    if (rejectBtn) {
      rejectBtn.addEventListener("click", async () => {
        const ok = await openConfirmDialog({
          title: "無法配合替代時段？",
          message: "確定要取消本次訂位嗎？取消後店家為您保留的替代時段將釋出，需重新訂位。",
          confirmText: "確定取消訂位",
          cancelText: "先不要，我再想想",
        });
        if (ok) respondToBooking("cancel", rejectBtn);
      });
    }

    const cancelConfirmed = $("btnCancelConfirmed");
    if (cancelConfirmed) {
      cancelConfirmed.addEventListener("click", async () => {
        const ok = await openConfirmDialog({
          title: "確定要取消已確認的訂位嗎？",
          message: "取消後為您保留的座位與時段將被釋出，需重新訂位。",
          confirmText: "確定取消訂位",
          cancelText: "先不要，保留訂位",
        });
        if (ok) respondToBooking("cancel", cancelConfirmed);
      });
    }

    const rebookBtn = $("btnRebook");
    if (rebookBtn) rebookBtn.addEventListener("click", prepareRebooking);
  }

  function setActionBusy(busy, triggerBtn, busyText) {
    statusResultContainer.querySelectorAll(".js-action-btn").forEach((b) => {
      b.disabled = busy;
    });
    if (!triggerBtn) return;
    if (busy) {
      triggerBtn.dataset.origHtml = triggerBtn.innerHTML;
      triggerBtn.textContent = busyText || "處理中，請稍候…";
    } else if (triggerBtn.isConnected && triggerBtn.dataset.origHtml) {
      triggerBtn.innerHTML = triggerBtn.dataset.origHtml;
      delete triggerBtn.dataset.origHtml;
    }
  }

  async function respondToBooking(action, triggerBtn) {
    if (state.loadingAction || !state.current) return;
    const res = state.current;
    state.loadingAction = true;
    setActionBusy(true, triggerBtn, action === "accept" ? "正在確認新時段…" : "正在取消訂位…");
    try {
      const data = await api(`/api/reservations/${encodeURIComponent(res.booking_code)}/respond`, {
        method: "POST",
        body: JSON.stringify({ action, token: res.query_token }),
      });
      const updated = data.reservation;
      renderReservation(updated);
      scrollToTop();
      focusStatusHeading();
      if (action === "accept") {
        showToast("已接受替代時段，訂位確認完成！", "success");
        announce(`已接受替代時段，訂位已確認：${updated.dining_date} ${updated.time_slot}，座位 ${updated.assigned_seat}`);
      } else {
        showToast("已取消此筆訂位", "info");
        announce(`訂位已取消。${updated.cancel_reason || ""}`);
      }
      document.title = `${updated.status_short_label}｜${updated.booking_code}｜森食光餐廳`;
      startPolling();
    } catch (err) {
      showToast(err.message || "操作失敗，請稍後再試。", "error");
      if (err.status === 409 || err.status === 404) {
        const ok = await refreshCurrentBooking(false);
        if (ok && state.current) {
          announce(`訂位狀態已更新為：${state.current.status_label}`);
        }
      }
    } finally {
      state.loadingAction = false;
      if (triggerBtn && triggerBtn.isConnected) setActionBusy(false, triggerBtn);
      else statusResultContainer.querySelectorAll(".js-action-btn").forEach((b) => (b.disabled = false));
    }
  }

  async function copyShareLink(btn) {
    const input = $("shareLinkInput");
    if (!input) return;
    const text = input.value;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        input.focus();
        input.select();
        const ok = document.execCommand("copy");
        if (!ok) throw new Error("copy failed");
      }
      const original = btn.textContent;
      btn.textContent = "已複製 ✓";
      showToast("已複製專屬查詢連結", "success");
      announce("已複製專屬查詢連結");
      setTimeout(() => {
        if (btn.isConnected) btn.textContent = original;
      }, 2000);
    } catch (_) {
      input.focus();
      input.select();
      showToast("請長按上方連結並選擇「複製」", "warning");
    }
  }

  // ---------------------------------------------------------------------------
  // 刷新與輪詢
  // ---------------------------------------------------------------------------
  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function startPolling() {
    stopPolling();
    if (!state.current || !state.currentToken) return;
    if (STATE_TERMINAL.has(state.current.status)) return;
    state.pollTimer = setInterval(async () => {
      if (document.hidden || state.loadingAction) return;
      if (viewTrack.hidden) return;
      if (document.querySelector(".modal-backdrop:not([hidden])")) return;
      await refreshCurrentBooking(false);
    }, 10000);
  }

  async function refreshCurrentBooking(manual) {
    if (!state.currentToken) return false;
    try {
      const data = await api(`/api/reservations/by-token/${encodeURIComponent(state.currentToken)}`);
      const fresh = data.reservation;
      const prev = state.current;
      const changed = signatureOf(fresh) !== state.lastSignature;
      if (!changed) {
        if (manual) showToast("目前已是最新狀態", "info");
        return true;
      }
      const prevStatus = prev ? prev.status : "";
      const scroller = document.querySelector(".app-content");
      const useWindowScroll = window.matchMedia("(max-width: 619px)").matches;
      const prevScroll = useWindowScroll ? window.scrollY : scroller ? scroller.scrollTop : 0;
      renderReservation(fresh);
      if (prevStatus && prevStatus !== fresh.status) {
        scrollToTop();
        focusStatusHeading();
        announce(`訂位狀態已更新為：${fresh.status_label}`);
        if (manual) showToast(`狀態已更新為「${fresh.status_short_label}」`, "success");
      } else {
        if (useWindowScroll) window.scrollTo({ top: prevScroll, behavior: "auto" });
        else if (scroller) scroller.scrollTop = prevScroll;
        if (manual) showToast("已取得最新回覆內容", "success");
        else announce("店家已更新替代時段內容");
      }
      document.title = `${fresh.status_short_label}｜${fresh.booking_code}｜森食光餐廳`;
      startPolling();
      return true;
    } catch (err) {
      if (err.status === 404) {
        stopPolling();
        showToast(err.message || "找不到此訂位紀錄，連結可能已失效。", "error");
      } else if (manual) {
        showToast(err.message || "更新狀態失敗，請稍後再試。", "error");
      }
      return false;
    }
  }

  // ---------------------------------------------------------------------------
  // 二次確認 Dialog（A11y：focus trap / Esc / 還原焦點）
  // ---------------------------------------------------------------------------
  const confirmDialog = $("confirmDialog");
  const confirmTitle = $("confirmDialogTitle");
  const confirmMessage = $("confirmDialogMessage");
  const confirmOk = $("confirmDialogOk");
  const confirmCancel = $("confirmDialogCancel");
  const confirmClose = $("confirmDialogClose");
  let confirmResolver = null;
  let confirmPrevFocus = null;

  function openConfirmDialog({ title, message, confirmText = "確定", cancelText = "先不要", danger = true }) {
    return new Promise((resolve) => {
      confirmResolver = resolve;
      confirmPrevFocus = document.activeElement;
      confirmTitle.textContent = title || "請確認操作";
      confirmMessage.textContent = message || "";
      confirmOk.textContent = confirmText || "確定";
      confirmCancel.textContent = cancelText || "先不要";
      confirmOk.className = `btn btn-block ${danger ? "btn-danger" : "btn-primary"}`;
      confirmDialog.hidden = false;
      document.body.classList.add("modal-open");
      confirmCancel.focus();
    });
  }

  function closeConfirmDialog(result) {
    if (confirmDialog.hidden) return;
    confirmDialog.hidden = true;
    document.body.classList.remove("modal-open");
    const resolver = confirmResolver;
    confirmResolver = null;
    if (confirmPrevFocus && confirmPrevFocus.isConnected) {
      confirmPrevFocus.focus({ preventScroll: true });
    }
    if (resolver) resolver(result);
  }

  confirmOk.addEventListener("click", () => closeConfirmDialog(true));
  confirmCancel.addEventListener("click", () => closeConfirmDialog(false));
  confirmClose.addEventListener("click", () => closeConfirmDialog(false));
  confirmDialog.addEventListener("click", (e) => {
    if (e.target === confirmDialog) closeConfirmDialog(false);
  });
  document.addEventListener("keydown", (e) => {
    if (confirmDialog.hidden) return;
    if (e.key === "Escape") {
      e.preventDefault();
      closeConfirmDialog(false);
      return;
    }
    if (e.key === "Tab") {
      const focusables = Array.from(confirmDialog.querySelectorAll("button:not([disabled])"));
      if (!focusables.length) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }
  });

  // ---------------------------------------------------------------------------
  // 初始化
  // ---------------------------------------------------------------------------
  async function loadByToken(token) {
    switchTab("track", { updateUrl: false });
    try {
      const data = await api(`/api/reservations/by-token/${encodeURIComponent(token)}`);
      openReservation(data.reservation, { scrollTop: false, updateUrl: false });
    } catch (err) {
      stopPolling();
      trackEmptyState.hidden = true;
      statusResultContainer.hidden = false;
      statusResultContainer.innerHTML = `
        <article class="card status-card">
          <div class="status-banner banner-closed">
            <span class="status-icon" aria-hidden="true">
              <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
                <circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/>
              </svg>
            </span>
            <div>
              <div class="status-kicker">連結無法使用</div>
              <h2 class="status-heading">找不到此專屬連結的訂位</h2>
            </div>
          </div>
          <p class="reassure-box">${escapeHtml(err.message || "此連結可能已失效。")} 請改用上方查詢欄輸入訂位編號或手機號碼。</p>
        </article>`;
    }
  }

  function init() {
    updatePhoneClock();
    setInterval(updatePhoneClock, 30000);
    initDates();
    syncWheelchairUI();
    setupQuickLinks();
    loadRestaurantInfo();

    const initialToken = (document.body.dataset.initialToken || "").trim();
    if (initialToken) {
      loadByToken(initialToken);
      return;
    }

    const params = new URLSearchParams(window.location.search);
    const code = (params.get("code") || "").trim();
    if (code) {
      lookupInput.value = code;
      switchTab("track", { updateUrl: false });
      performLookup(code, { quiet: true });
      return;
    }
    switchTab("book", { updateUrl: false });
  }

  init();
})();
