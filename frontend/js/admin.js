(() => {
  "use strict";

  const $ = id => document.getElementById(id);

  const STAGE_SUBJECT_LABELS = {
    green: "Normal Status Update",
    yellow: "Watch Risk Alert",
    orange: "Prepare Risk Alert",
    red: "High Risk Alert",
  };

  const state = {
    villages: [],
    users: [],
    notifications: [],
    sensors: [],
    notificationsLimit: 10,
    activeModalId: null,
  };

  function showMessage(el, text) {
    if (!el) return;
    el.textContent = text;
    el.hidden = !text;
  }

  async function apiFetch(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const response = await fetch(path, {
      credentials: "same-origin",
      ...options,
      headers,
    });
    let payload = {};
    try {
      payload = await response.json();
    } catch {
      payload = {};
    }
    if (!response.ok) {
      const error = new Error(payload.detail || `HTTP ${response.status}`);
      error.status = response.status;
      throw error;
    }
    return payload;
  }

  function formatDate(value) {
    if (!value) return "—";
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? String(value) : parsed.toLocaleString();
  }

  function openModal(modalId, focusEl = null) {
    closeAllModals();
    const modal = $(modalId);
    if (!modal) return;
    modal.hidden = false;
    state.activeModalId = modalId;
    document.body.classList.add("modal-open");
    if (focusEl && typeof focusEl.focus === "function") {
      focusEl.focus();
    }
  }

  function closeModal(modalId) {
    const modal = $(modalId);
    if (!modal) return;
    modal.hidden = true;
    if (state.activeModalId === modalId) {
      state.activeModalId = null;
    }
    if (!document.querySelector(".modal-backdrop:not([hidden])")) {
      document.body.classList.remove("modal-open");
    }
  }

  function closeAllModals() {
    for (const modal of document.querySelectorAll(".modal-backdrop")) {
      modal.hidden = true;
    }
    state.activeModalId = null;
    document.body.classList.remove("modal-open");
  }

  function populateVillageSelects(villages) {
    const targets = [$("filter-village"), $("user-village"), $("test-village"), $("demo-village"), $("sensor-assign-village")];
    for (const select of targets) {
      if (!select) continue;
      const current = select.value;
      const firstLabel = select.id === "filter-village"
        ? "All villages"
        : select.id === "sensor-assign-village"
          ? "Unassigned (TEST / BENCH only)"
          : "Select a village…";
      select.replaceChildren();
      const blank = document.createElement("option");
      blank.value = "";
      blank.textContent = firstLabel;
      select.append(blank);
      for (const v of villages) {
        const opt = document.createElement("option");
        opt.value = v.village_lgd_code;
        opt.textContent = `${v.village_name_en} — LGD ${v.village_lgd_code} (${v.taluk_name_en})`;
        select.append(opt);
      }
      if (current) select.value = current;
    }
    updateTestSubjectPreview();
  }

  function updateTestSubjectPreview() {
    const preview = $("test-subject-preview");
    if (!preview) return;
    const villageCode = $("test-village").value;
    const stage = $("test-stage").value || "orange";
    const match = state.villages.find(v => v.village_lgd_code === villageCode);
    const villageName = match ? match.village_name_en : "[Selected Village]";
    const subjectLabel = STAGE_SUBJECT_LABELS[stage] || "Prepare Risk Alert";
    preview.textContent = `[TEST EMAIL] FloodGuard Warning — ${subjectLabel} for ${villageName}`;
  }

  function renderOverview(overview) {
    const { users, notifications, warning_summary } = overview;
    $("btn-logout").hidden = false;

    $("kpi-total-users").textContent = String(users.total_users);
    $("kpi-users-meta").textContent =
      `${users.total_villages_with_users} villages covered · 102 master`;

    $("kpi-active-users").textContent = String(users.active_users);
    $("kpi-active-meta").textContent =
      `${users.email_eligible_users} verified opt-in`;

    $("kpi-total-emails").textContent = String(notifications.total);
    $("kpi-emails-meta").textContent =
      `${notifications.sent} sent · ${notifications.failed} failed`;

    const counts = warning_summary.stage_counts || {};
    const stageContainer = $("kpi-warning-stages");
    stageContainer.replaceChildren();
    for (const stage of ["green", "yellow", "orange", "red"]) {
      const badge = document.createElement("span");
      badge.className = `badge badge-${stage}`;
      badge.textContent = `${stage.toUpperCase()}: ${counts[stage] || 0}`;
      stageContainer.append(badge);
    }
    $("kpi-warning-meta").textContent = warning_summary.mode_label || "Current-conditions mode";
  }

  function renderUsers(records) {
    const tbody = $("users-tbody");
    tbody.replaceChildren();
    $("users-count-pill").textContent = `${records.length} ${records.length === 1 ? "resident" : "residents"}`;

    if (!records.length) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 6;
      cell.className = "empty-cell";

      const emptyWrap = document.createElement("div");
      emptyWrap.className = "empty-state";
      const msg = document.createElement("p");
      const hasFilters = Boolean(
        $("filter-search").value.trim() || $("filter-village").value || $("filter-status").value
      );
      msg.textContent = hasFilters
        ? "No residents match the current search or filters."
        : "No residents registered yet.";
      const addBtn = document.createElement("button");
      addBtn.type = "button";
      addBtn.className = "btn-primary btn-sm";
      addBtn.textContent = "+ Add Resident";
      addBtn.addEventListener("click", openAddResidentModal);

      emptyWrap.append(msg, addBtn);
      cell.append(emptyWrap);
      row.append(cell);
      tbody.append(row);
      return;
    }

    for (const user of records) {
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      const strong = document.createElement("strong");
      strong.textContent = user.full_name;
      tdName.append(strong);
      if (user.phone_number) {
        const phoneSpan = document.createElement("span");
        phoneSpan.className = "sub-meta mono";
        phoneSpan.textContent = user.phone_number;
        tdName.append(phoneSpan);
      }

      const tdEmail = document.createElement("td");
      tdEmail.className = "mono cell-wrap";
      tdEmail.textContent = user.email;

      const tdVillage = document.createElement("td");
      const villageName = document.createElement("span");
      villageName.className = "village-cell-name";
      villageName.textContent = user.village_name;
      const codeSpan = document.createElement("span");
      codeSpan.className = "sub-meta mono";
      codeSpan.textContent = `LGD ${user.village_lgd_code}`;
      tdVillage.append(villageName, codeSpan);

      const tdPrefs = document.createElement("td");
      const prefGroup = document.createElement("div");
      prefGroup.className = "badge-group";
      const optBadge = document.createElement("span");
      optBadge.className = `badge ${user.email_notifications_enabled ? "badge-active" : "badge-inactive"}`;
      optBadge.textContent = user.email_notifications_enabled ? "Opted In" : "Opted Out";
      const verBadge = document.createElement("span");
      verBadge.className = `badge ${user.email_verified ? "badge-active" : "badge-yellow"}`;
      verBadge.textContent = user.email_verified ? "Verified" : "Unverified";
      prefGroup.append(optBadge, verBadge);
      tdPrefs.append(prefGroup);

      const tdStatus = document.createElement("td");
      const statusBadge = document.createElement("span");
      statusBadge.className = `badge badge-${user.account_status}`;
      statusBadge.textContent = user.account_status.toUpperCase();
      tdStatus.append(statusBadge);

      const tdActions = document.createElement("td");
      const wrap = document.createElement("div");
      wrap.className = "row-actions";

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "btn-xs";
      editBtn.textContent = "Edit";
      editBtn.addEventListener("click", () => openEditResidentModal(user));

      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "btn-xs";
      toggleBtn.textContent = user.account_status === "active" ? "Deactivate" : "Activate";
      toggleBtn.addEventListener("click", () => toggleUserStatus(user));

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn-xs btn-xs-danger";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", () => deleteUser(user));

      wrap.append(editBtn, toggleBtn, delBtn);
      tdActions.append(wrap);

      tr.append(tdName, tdEmail, tdVillage, tdPrefs, tdStatus, tdActions);
      tbody.append(tr);
    }
  }

  function resolveNotificationType(item) {
    const subject = String(item.subject || "");
    if (subject.startsWith("[DEMO SCENARIO]")) {
      return { label: "DEMO", cls: "badge-demo" };
    }
    if (item.is_test) {
      return { label: "TEST", cls: "badge-test" };
    }
    return { label: "ALERT", cls: "badge-active" };
  }

  function renderNotifications(records) {
    const tbody = $("notifications-tbody");
    tbody.replaceChildren();
    const isExpanded = state.notificationsLimit > 10;
    $("notifications-count-pill").textContent = isExpanded
      ? `Showing ${records.length}`
      : `Recent ${Math.min(records.length, 10)}`;
    $("btn-notifications-view-all").textContent = isExpanded ? "Show Recent" : "View All";

    if (!records.length) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 5;
      cell.className = "empty-cell";
      cell.textContent = "No email notifications recorded yet.";
      row.append(cell);
      tbody.append(row);
      return;
    }

    for (const item of records) {
      const tr = document.createElement("tr");

      const tdTime = document.createElement("td");
      tdTime.className = "sub-meta";
      tdTime.textContent = formatDate(item.sent_at || item.created_at);

      const tdRecipient = document.createElement("td");
      tdRecipient.className = "mono cell-wrap";
      tdRecipient.textContent = item.recipient_email;

      const tdVillage = document.createElement("td");
      const notifGroup = document.createElement("div");
      notifGroup.className = "badge-group";
      const notifVillage = document.createElement("span");
      notifVillage.className = "village-cell-name";
      notifVillage.textContent = item.village_name;
      const stageBadge = document.createElement("span");
      stageBadge.className = `badge badge-${item.warning_stage}`;
      stageBadge.textContent = String(item.warning_stage).toUpperCase();
      notifGroup.append(notifVillage, stageBadge);
      tdVillage.append(notifGroup);

      const tdType = document.createElement("td");
      const typeInfo = resolveNotificationType(item);
      const typeBadge = document.createElement("span");
      typeBadge.className = `badge ${typeInfo.cls}`;
      typeBadge.textContent = typeInfo.label;
      tdType.append(typeBadge);

      const tdStatus = document.createElement("td");
      const statusStack = document.createElement("div");
      statusStack.className = "status-stack";
      const statusRow = document.createElement("div");
      statusRow.className = "status-row";

      const statusBadge = document.createElement("span");
      statusBadge.className = `badge badge-${item.status}`;
      statusBadge.textContent = `${String(item.status).toUpperCase()} (${item.attempt_count})`;
      statusRow.append(statusBadge);

      if (item.status === "failed") {
        const retryBtn = document.createElement("button");
        retryBtn.type = "button";
        retryBtn.className = "btn-xs";
        retryBtn.textContent = "Retry";
        retryBtn.addEventListener("click", () => retryNotification(item.notification_id));
        statusRow.append(retryBtn);
      }

      statusStack.append(statusRow);
      const detailText = item.error_message || item.provider_response || item.provider;
      if (detailText) {
        const detail = document.createElement("span");
        detail.className = "sub-meta cell-wrap";
        detail.textContent = detailText;
        statusStack.append(detail);
      }
      tdStatus.append(statusStack);

      tr.append(tdTime, tdRecipient, tdVillage, tdType, tdStatus);
      tbody.append(tr);
    }
  }

  function resetUserFormFields() {
    $("user-id").value = "";
    $("user-form").reset();
    $("user-email-enabled").checked = true;
    $("user-email-verified").checked = false;
    $("user-status").value = "active";
    $("user-form-heading").textContent = "Add Resident";
    $("user-form-submit").textContent = "Save Resident";
    showMessage($("user-form-error"), "");
  }

  function openAddResidentModal() {
    resetUserFormFields();
    openModal("resident-modal", $("user-name"));
  }

  function openEditResidentModal(user) {
    $("user-id").value = user.user_id;
    $("user-name").value = user.full_name;
    $("user-email").value = user.email;
    $("user-phone").value = user.phone_number || "";
    $("user-village").value = user.village_lgd_code;
    $("user-status").value = user.account_status;
    $("user-email-enabled").checked = Boolean(user.email_notifications_enabled);
    $("user-email-verified").checked = Boolean(user.email_verified);
    $("user-form-heading").textContent = "Edit Resident";
    $("user-form-submit").textContent = "Update Resident";
    showMessage($("user-form-error"), "");
    openModal("resident-modal", $("user-name"));
  }

  function openTestEmailModal() {
    showMessage($("test-email-error"), "");
    showMessage($("test-email-success"), "");
    updateTestSubjectPreview();
    openModal("test-email-modal", $("test-recipient-email"));
  }

  function openDemoScenarioModal() {
    showMessage($("demo-error"), "");
    showMessage($("demo-success"), "");
    openModal("demo-scenario-modal", $("demo-village"));
  }

  async function loadUsers() {
    const params = new URLSearchParams();
    const search = $("filter-search").value.trim();
    const village = $("filter-village").value;
    const status = $("filter-status").value;
    if (search) params.set("search", search);
    if (village) params.set("village_lgd_code", village);
    if (status) params.set("account_status", status);
    const query = params.toString() ? `?${params}` : "";
    const data = await apiFetch(`/api/admin/users${query}`);
    state.users = data.records;
    renderUsers(state.users);
  }

  async function loadNotifications() {
    const params = new URLSearchParams();
    const status = $("filter-notification-status").value;
    if (status) params.set("status", status);
    params.set("limit", String(state.notificationsLimit));
    const data = await apiFetch(`/api/admin/notifications?${params}`);
    state.notifications = data.records;
    renderNotifications(state.notifications);
  }

  async function loadSensors() {
    const data = await apiFetch("/api/admin/sensors");
    state.sensors = data.records || [];
    renderSensors(state.sensors);
  }

  function renderSensors(records) {
    const tbody = $("sensors-tbody");
    if (!tbody) return;
    tbody.replaceChildren();
    $("sensors-count-pill").textContent = `${records.length} ${records.length === 1 ? "sensor" : "sensors"}`;
    if (!records.length) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 6;
      cell.className = "empty-cell";
      cell.textContent = "No ESP32 sensors registered yet.";
      row.append(cell);
      tbody.append(row);
      return;
    }
    for (const sensor of records) {
      const tr = document.createElement("tr");

      const tdId = document.createElement("td");
      const idStrong = document.createElement("strong");
      idStrong.className = "mono";
      idStrong.textContent = sensor.sensor_id;
      const nameMeta = document.createElement("span");
      nameMeta.className = "sub-meta";
      nameMeta.textContent = sensor.sensor_name;
      tdId.append(idStrong, nameMeta);

      const tdClass = document.createElement("td");
      const classBadge = document.createElement("span");
      classBadge.className = `badge ${sensor.is_test ? "badge-test" : "badge-active"}`;
      classBadge.textContent = sensor.record_class || (sensor.is_test ? "TEST / BENCH" : "PRODUCTION");
      tdClass.append(classBadge);

      const tdVillage = document.createElement("td");
      if (sensor.village_lgd_code) {
        const vName = document.createElement("span");
        vName.className = "village-cell-name";
        vName.textContent = sensor.village?.village_name_en || sensor.village_lgd_code;
        const vCode = document.createElement("span");
        vCode.className = "sub-meta mono";
        vCode.textContent = `LGD ${sensor.village_lgd_code}`;
        tdVillage.append(vName, vCode);
      } else {
        const un = document.createElement("span");
        un.className = "sub-meta";
        un.textContent = "Unassigned";
        tdVillage.append(un);
      }

      const tdReading = document.createElement("td");
      const latest = sensor.latest || null;
      if (latest) {
        const m = document.createElement("strong");
        m.className = "mono";
        m.textContent = `${Number(latest.soil_moisture_percent).toFixed(1)}%`;
        const adc = document.createElement("span");
        adc.className = "sub-meta mono";
        adc.textContent = latest.raw_value != null ? `Raw ADC ${latest.raw_value}` : formatDate(latest.received_at);
        tdReading.append(m, adc);
      } else {
        tdReading.className = "sub-meta";
        tdReading.textContent = "No reading";
      }

      const tdStatus = document.createElement("td");
      const stBadge = document.createElement("span");
      const st = String(sensor.status || "no_data").toLowerCase();
      stBadge.className = `badge ${st === "online" ? "badge-active" : st === "stale" ? "badge-yellow" : "badge-inactive"}`;
      stBadge.textContent = st.replace("_", " ").toUpperCase();
      tdStatus.append(stBadge);

      const tdActions = document.createElement("td");
      const assignBtn = document.createElement("button");
      assignBtn.type = "button";
      assignBtn.className = "btn-xs";
      assignBtn.textContent = "Assign Village";
      assignBtn.addEventListener("click", () => openSensorAssignModal(sensor));
      tdActions.append(assignBtn);

      tr.append(tdId, tdClass, tdVillage, tdReading, tdStatus, tdActions);
      tbody.append(tr);
    }
  }

  function openSensorAssignModal(sensor) {
    $("sensor-assign-id").value = sensor.sensor_id;
    $("sensor-assign-display-id").value = sensor.sensor_id;
    $("sensor-assign-name").value = sensor.sensor_name || sensor.sensor_id;
    $("sensor-assign-village").value = sensor.village_lgd_code || "";
    $("sensor-assign-lat").value = sensor.latitude ?? "";
    $("sensor-assign-lng").value = sensor.longitude ?? "";
    $("sensor-assign-is-test").checked = Boolean(sensor.is_test);
    showMessage($("sensor-assign-error"), "");
    openModal("sensor-assign-modal", $("sensor-assign-village"));
  }

  async function loadDashboard() {
    if (!state.villages.length) {
      const villageResp = await apiFetch("/api/villages?limit=102");
      state.villages = (villageResp.records || []).slice().sort((a, b) =>
        a.village_name_en.localeCompare(b.village_name_en)
      );
      populateVillageSelects(state.villages);
    }
    const overview = await apiFetch("/api/admin/overview");
    renderOverview(overview);
    await Promise.all([loadUsers(), loadNotifications(), loadSensors()]);
  }

  function clearDashboardView() {
    closeAllModals();
    state.users = [];
    state.notifications = [];
    state.sensors = [];
    state.notificationsLimit = 10;
    $("kpi-total-users").textContent = "0";
    $("kpi-users-meta").textContent = "0 villages covered · 102 master";
    $("kpi-active-users").textContent = "0";
    $("kpi-active-meta").textContent = "0 verified opt-in";
    $("kpi-total-emails").textContent = "0";
    $("kpi-emails-meta").textContent = "0 sent · 0 failed";
    $("kpi-warning-stages").textContent = "—";
    renderUsers([]);
    renderNotifications([]);
    renderSensors([]);
    resetUserFormFields();
    showMessage($("users-feedback"), "");
    showMessage($("users-table-error"), "");
    showMessage($("notifications-table-error"), "");
    showMessage($("test-email-error"), "");
    showMessage($("test-email-success"), "");
    showMessage($("demo-error"), "");
    showMessage($("demo-success"), "");
  }

  function setAuthState(mode, loginMessage = "") {
    const checking = mode === "checking";
    const authenticated = mode === "authenticated";
    $("auth-checking-view").hidden = !checking;
    $("login-view").hidden = checking || authenticated;
    $("dashboard-view").hidden = !authenticated;
    $("btn-logout").hidden = !authenticated;
    if (!authenticated) {
      if (mode === "unauthenticated") {
        clearDashboardView();
      }
      showMessage($("login-error"), loginMessage);
    } else {
      showMessage($("login-error"), "");
    }
  }

  function handleUnauthorized() {
    setAuthState(
      "unauthenticated",
      "Your Super Admin session expired. Please sign in again."
    );
  }

  async function toggleUserStatus(user) {
    showMessage($("users-table-error"), "");
    showMessage($("users-feedback"), "");
    const action = user.account_status === "active" ? "deactivate" : "activate";
    try {
      await apiFetch(`/api/admin/users/${encodeURIComponent(user.user_id)}/${action}`, {
        method: "POST",
      });
      await loadDashboard();
      showMessage(
        $("users-feedback"),
        `Resident ${user.full_name} ${action === "activate" ? "activated" : "deactivated"}.`
      );
    } catch (error) {
      if (error.status === 401) {
        handleUnauthorized();
        return;
      }
      showMessage($("users-table-error"), error.message || "Could not update resident status.");
    }
  }

  async function deleteUser(user) {
    showMessage($("users-table-error"), "");
    showMessage($("users-feedback"), "");
    if (!window.confirm(`Delete resident ${user.full_name} (${user.email})?`)) return;
    try {
      await apiFetch(`/api/admin/users/${encodeURIComponent(user.user_id)}`, {
        method: "DELETE",
      });
      if ($("user-id").value === user.user_id) resetUserFormFields();
      await loadDashboard();
      showMessage($("users-feedback"), `Resident ${user.full_name} deleted.`);
    } catch (error) {
      if (error.status === 401) {
        handleUnauthorized();
        return;
      }
      showMessage($("users-table-error"), error.message || "Could not delete resident.");
    }
  }

  async function retryNotification(notificationId) {
    showMessage($("notifications-table-error"), "");
    try {
      await apiFetch(`/api/admin/notifications/${encodeURIComponent(notificationId)}/retry`, {
        method: "POST",
      });
      await loadDashboard();
    } catch (error) {
      if (error.status === 401) {
        handleUnauthorized();
        return;
      }
      showMessage($("notifications-table-error"), error.message || "Could not retry email.");
    }
  }

  $("login-form").addEventListener("submit", async event => {
    event.preventDefault();
    const submitBtn = $("login-submit");
    submitBtn.disabled = true;
    showMessage($("login-error"), "");
    try {
      await apiFetch("/api/admin/auth/login", {
        method: "POST",
        body: JSON.stringify({
          email: $("login-email").value.trim(),
          password: $("login-password").value,
        }),
      });
      $("login-password").value = "";
      setAuthState("authenticated");
      await loadDashboard();
    } catch (error) {
      setAuthState("unauthenticated", error.message || "Sign in failed.");
    } finally {
      submitBtn.disabled = false;
    }
  });

  $("btn-logout").addEventListener("click", async () => {
    try {
      await apiFetch("/api/admin/auth/logout", { method: "POST" });
    } catch {
      // Clear local UI state even if the session already expired server-side.
    } finally {
      setAuthState("unauthenticated");
    }
  });

  $("btn-refresh").addEventListener("click", () => {
    loadDashboard().catch(err => {
      if (err.status === 401) handleUnauthorized();
    });
  });

  $("btn-new-user").addEventListener("click", openAddResidentModal);
  $("btn-table-add-user").addEventListener("click", openAddResidentModal);
  $("btn-open-test-email").addEventListener("click", openTestEmailModal);
  $("btn-open-demo-scenario").addEventListener("click", openDemoScenarioModal);

  for (const btn of document.querySelectorAll("[data-close-modal]")) {
    btn.addEventListener("click", () => closeModal(btn.getAttribute("data-close-modal")));
  }

  for (const backdrop of document.querySelectorAll(".modal-backdrop")) {
    backdrop.addEventListener("click", event => {
      if (event.target === backdrop) closeModal(backdrop.id);
    });
  }

  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && state.activeModalId) {
      closeModal(state.activeModalId);
    }
  });

  $("user-form").addEventListener("submit", async event => {
    event.preventDefault();
    showMessage($("user-form-error"), "");
    showMessage($("users-feedback"), "");
    const submitBtn = $("user-form-submit");
    const userId = $("user-id").value;
    const isEdit = Boolean(userId);
    const body = {
      full_name: $("user-name").value.trim(),
      email: $("user-email").value.trim(),
      phone_number: $("user-phone").value.trim() || null,
      village_lgd_code: $("user-village").value,
      account_status: $("user-status").value,
      email_notifications_enabled: $("user-email-enabled").checked,
      email_verified: $("user-email-verified").checked,
    };

    if (!body.full_name || !body.email || !body.village_lgd_code) {
      showMessage($("user-form-error"), "Full Name, Email Address, and Village are required.");
      return;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = isEdit ? "Updating…" : "Saving…";
    try {
      const saved = isEdit
        ? await apiFetch(`/api/admin/users/${encodeURIComponent(userId)}`, {
            method: "PATCH",
            body: JSON.stringify(body),
          })
        : await apiFetch("/api/admin/users", {
            method: "POST",
            body: JSON.stringify(body),
          });
      closeModal("resident-modal");
      resetUserFormFields();
      await loadDashboard();
      showMessage(
        $("users-feedback"),
        `Resident ${isEdit ? "updated" : "added"}: ${saved.full_name} (${saved.village_name} — LGD ${saved.village_lgd_code}).`
      );
    } catch (error) {
      if (error.status === 401) {
        handleUnauthorized();
        return;
      }
      showMessage($("user-form-error"), error.message || "Could not save resident.");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = $("user-id").value ? "Update Resident" : "Save Resident";
    }
  });

  $("test-village").addEventListener("change", updateTestSubjectPreview);
  $("test-stage").addEventListener("change", updateTestSubjectPreview);

  $("test-email-form").addEventListener("submit", async event => {
    event.preventDefault();
    const submitBtn = $("test-email-submit");
    if (submitBtn.disabled) return;
    showMessage($("test-email-error"), "");
    showMessage($("test-email-success"), "");

    const recipientEmail = $("test-recipient-email").value.trim();
    const villageCode = $("test-village").value;
    if (!recipientEmail || !villageCode) {
      showMessage($("test-email-error"), "Recipient email address and village are required.");
      return;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = "Sending…";
    try {
      const result = await apiFetch("/api/admin/notifications/test-email", {
        method: "POST",
        body: JSON.stringify({
          recipient_email: recipientEmail,
          recipient_name: $("test-recipient-name").value.trim() || null,
          village_lgd_code: villageCode,
          stage: $("test-stage").value,
        }),
      });
      const notif = result.notification || {};
      if (notif.status === "sent") {
        showMessage(
          $("test-email-success"),
          `[TEST EMAIL] Queued for ${notif.recipient_email}. Provider response: ${notif.provider_response || "SMTP accepted"}. Final delivery must be verified in Brevo Transactional Logs and the recipient inbox/spam.`
        );
      } else {
        showMessage(
          $("test-email-error"),
          `Test email failed (${notif.error_message || "provider error"}).`
        );
      }
      await loadDashboard();
    } catch (error) {
      if (error.status === 401) {
        handleUnauthorized();
        return;
      }
      showMessage($("test-email-error"), error.message || "Test email request failed.");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Send Test Email";
    }
  });

  $("demo-scenario-form").addEventListener("submit", async event => {
    event.preventDefault();
    const submitBtn = $("demo-submit");
    if (submitBtn.disabled) return;
    showMessage($("demo-error"), "");
    showMessage($("demo-success"), "");

    const villageCode = $("demo-village").value;
    if (!villageCode) {
      showMessage($("demo-error"), "Please select a village for the demonstration scenario.");
      return;
    }

    const sendEmails = $("demo-send-emails").checked;
    if (
      sendEmails &&
      !window.confirm(
        "Send [DEMO SCENARIO] emails to verified residents in the selected village? These emails are clearly labelled as simulated demonstration alerts."
      )
    ) {
      return;
    }

    const demoLevel = $("demo-level").value || null;
    submitBtn.disabled = true;
    submitBtn.textContent = "Running…";
    try {
      const result = await apiFetch("/api/admin/notifications/demo-scenario", {
        method: "POST",
        body: JSON.stringify({
          village_lgd_code: villageCode,
          demo_level: demoLevel,
          rainfall_scenario: $("demo-rainfall-scenario").value,
          send_emails: sendEmails,
          reset_demo_baseline: $("demo-reset-baseline").checked,
        }),
      });
      const stage = result.warning ? result.warning.stage.toUpperCase() : result.current_stage;
      showMessage(
        $("demo-success"),
        `SIMULATED DEMO SCENARIO (${result.status}): stage=${stage} · eligible=${result.recipient_count ?? 0} · sent=${result.sent_count ?? 0} · failed=${result.failed_count ?? 0}`
      );
      await loadDashboard();
    } catch (error) {
      if (error.status === 401) {
        handleUnauthorized();
        return;
      }
      showMessage($("demo-error"), error.message || "Demo scenario request failed.");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Run Demo Scenario";
    }
  });

  $("filter-search").addEventListener("input", () => {
    loadUsers().catch(err => {
      if (err.status === 401) handleUnauthorized();
    });
  });
  $("filter-village").addEventListener("change", () => {
    loadUsers().catch(err => {
      if (err.status === 401) handleUnauthorized();
    });
  });
  $("filter-status").addEventListener("change", () => {
    loadUsers().catch(err => {
      if (err.status === 401) handleUnauthorized();
    });
  });
  $("filter-notification-status").addEventListener("change", () => {
    loadNotifications().catch(err => {
      if (err.status === 401) handleUnauthorized();
    });
  });
  $("btn-notifications-view-all").addEventListener("click", () => {
    state.notificationsLimit = state.notificationsLimit > 10 ? 10 : 500;
    loadNotifications().catch(err => {
      if (err.status === 401) handleUnauthorized();
    });
  });

  $("sensor-assign-form").addEventListener("submit", async event => {
    event.preventDefault();
    showMessage($("sensor-assign-error"), "");
    showMessage($("sensors-feedback"), "");
    const sensorId = $("sensor-assign-id").value;
    const submitBtn = $("sensor-assign-submit");
    const latRaw = $("sensor-assign-lat").value.trim();
    const lngRaw = $("sensor-assign-lng").value.trim();
    const villageCode = $("sensor-assign-village").value || null;
    const isTest = $("sensor-assign-is-test").checked;

    if (!isTest && !villageCode) {
      showMessage($("sensor-assign-error"), "Production sensors require a village assignment.");
      return;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = "Saving…";
    try {
      const saved = await apiFetch(`/api/admin/sensors/${encodeURIComponent(sensorId)}`, {
        method: "PATCH",
        body: JSON.stringify({
          sensor_name: $("sensor-assign-name").value.trim(),
          village_lgd_code: villageCode,
          latitude: latRaw ? Number(latRaw) : null,
          longitude: lngRaw ? Number(lngRaw) : null,
          is_test: isTest,
        }),
      });
      closeModal("sensor-assign-modal");
      await loadSensors();
      showMessage(
        $("sensors-feedback"),
        saved.village_lgd_code
          ? `Sensor ${saved.sensor_id} assigned to ${saved.village?.village_name_en || saved.village_lgd_code} (${saved.record_class}).`
          : `Sensor ${saved.sensor_id} updated as Unassigned (${saved.record_class}).`
      );
    } catch (error) {
      if (error.status === 401) {
        handleUnauthorized();
        return;
      }
      showMessage($("sensor-assign-error"), error.message || "Could not update sensor assignment.");
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Save Assignment";
    }
  });

  async function init() {
    setAuthState("checking");
    try {
      await apiFetch("/api/admin/auth/me");
      setAuthState("authenticated");
      await loadDashboard();
    } catch {
      setAuthState("unauthenticated");
    }
  }

  init();
})();
