(() => {
  "use strict";

  const $ = id => document.getElementById(id);

  const state = {
    villages: [],
    users: [],
    notifications: [],
  };

  function showMessage(el, text) {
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

  function populateVillageSelects(villages) {
    const targets = [$("filter-village"), $("user-village"), $("test-village"), $("demo-village")];
    for (const select of targets) {
      const current = select.value;
      const firstLabel = select.id === "filter-village" ? "All villages" : "Select a village…";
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
  }

  function renderOverview(overview) {
    const { admin, users, notifications, email_safety, warning_summary } = overview;
    $("admin-identity").textContent = `${admin.full_name} · SUPER_ADMIN`;
    $("admin-identity").hidden = false;
    $("btn-logout").hidden = false;

    $("kpi-total-users").textContent = String(users.total_users);
    $("kpi-users-meta").textContent =
      `${users.active_users} active · ${users.email_eligible_users} verified opt-in`;

    $("kpi-total-villages").textContent = String(users.total_villages_with_users);
    $("kpi-villages-meta").textContent =
      `${users.active_villages_with_users} with active residents · 102 master villages`;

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

    $("kpi-total-emails").textContent = String(notifications.total);
    $("kpi-emails-meta").textContent =
      `${notifications.sent} sent · ${notifications.failed} failed · ${notifications.test_emails} demo/test`;

    const safetyText = email_safety.automatic_real_alerts_active
      ? `Automatic real warning emails ACTIVE via ${email_safety.provider} (${email_safety.smtp_host}). Simulated rainfall scenarios remain strictly blocked.`
      : `Automatic real warning emails are DISABLED (${email_safety.safety_note}) Provider: ${email_safety.provider}.`;
    $("safety-banner-text").textContent = safetyText;
  }

  function renderUsers(records) {
    const tbody = $("users-tbody");
    tbody.replaceChildren();
    if (!records.length) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 6;
      cell.className = "empty-cell";
      cell.textContent = "No matching resident users.";
      row.append(cell);
      tbody.append(row);
      return;
    }

    for (const user of records) {
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      const strong = document.createElement("strong");
      strong.textContent = user.full_name;
      const emailSpan = document.createElement("span");
      emailSpan.className = "sub-meta mono";
      emailSpan.textContent = user.email + (user.phone_number ? ` · ${user.phone_number}` : "");
      tdName.append(strong, emailSpan);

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

      const tdCreated = document.createElement("td");
      tdCreated.className = "sub-meta";
      tdCreated.textContent = formatDate(user.created_at);

      const tdActions = document.createElement("td");
      const wrap = document.createElement("div");
      wrap.className = "row-actions";

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "btn-xs";
      editBtn.textContent = "Edit";
      editBtn.addEventListener("click", () => startEditUser(user));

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

      tr.append(tdName, tdVillage, tdPrefs, tdStatus, tdCreated, tdActions);
      tbody.append(tr);
    }
  }

  function renderNotifications(records) {
    const tbody = $("notifications-tbody");
    tbody.replaceChildren();
    if (!records.length) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 6;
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
      if (item.is_test) {
        const testBadge = document.createElement("span");
        testBadge.className = "badge badge-test";
        testBadge.textContent = "DEMO / TEST";
        notifGroup.append(testBadge);
      }
      tdVillage.append(notifGroup);

      const tdRecipient = document.createElement("td");
      tdRecipient.className = "mono cell-wrap";
      tdRecipient.textContent = item.recipient_email;

      const tdStatus = document.createElement("td");
      const statusBadge = document.createElement("span");
      statusBadge.className = `badge badge-${item.status}`;
      statusBadge.textContent = `${String(item.status).toUpperCase()} (${item.attempt_count})`;
      tdStatus.append(statusBadge);

      const tdResp = document.createElement("td");
      tdResp.className = "sub-meta cell-wrap";
      tdResp.textContent = item.error_message || item.provider_response || item.provider;

      const tdAction = document.createElement("td");
      if (item.status === "failed") {
        const retryBtn = document.createElement("button");
        retryBtn.type = "button";
        retryBtn.className = "btn-xs";
        retryBtn.textContent = "Retry";
        retryBtn.addEventListener("click", () => retryNotification(item.notification_id));
        tdAction.append(retryBtn);
      } else {
        tdAction.textContent = "—";
      }

      tr.append(tdTime, tdVillage, tdRecipient, tdStatus, tdResp, tdAction);
      tbody.append(tr);
    }
  }

  function resetUserForm() {
    $("user-id").value = "";
    $("user-form").reset();
    $("user-email-enabled").checked = true;
    $("user-email-verified").checked = false;
    $("user-status").value = "active";
    $("user-form-heading").textContent = "Add Resident";
    $("user-form-submit").textContent = "Save Resident";
    $("btn-cancel-edit").hidden = true;
    showMessage($("user-form-error"), "");
    showMessage($("user-form-success"), "");
    $("user-form-heading").scrollIntoView({ behavior: "smooth", block: "nearest" });
    $("user-name").focus();
  }

  function startEditUser(user) {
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
    $("btn-cancel-edit").hidden = false;
    showMessage($("user-form-error"), "");
    showMessage($("user-form-success"), "");
    $("user-form-heading").scrollIntoView({ behavior: "smooth", block: "nearest" });
    $("user-name").focus();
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
    const query = params.toString() ? `?${params}` : "";
    const data = await apiFetch(`/api/admin/notifications${query}`);
    state.notifications = data.records;
    renderNotifications(state.notifications);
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
    await Promise.all([loadUsers(), loadNotifications()]);
  }

  function clearDashboardView() {
    state.users = [];
    state.notifications = [];
    $("admin-identity").textContent = "";
    $("kpi-total-users").textContent = "0";
    $("kpi-users-meta").textContent = "0 active · 0 verified opt-in";
    $("kpi-total-villages").textContent = "0";
    $("kpi-villages-meta").textContent = "0 with active residents · 102 master villages";
    $("kpi-warning-stages").textContent = "—";
    $("kpi-total-emails").textContent = "0";
    $("kpi-emails-meta").textContent = "0 sent · 0 failed · 0 demo/test";
    $("safety-banner-text").textContent = "Authentication required.";
    renderUsers([]);
    renderNotifications([]);
    resetUserForm();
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
      $("admin-identity").hidden = true;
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
    const action = user.account_status === "active" ? "deactivate" : "activate";
    try {
      await apiFetch(`/api/admin/users/${encodeURIComponent(user.user_id)}/${action}`, {
        method: "POST",
      });
      await loadDashboard();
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
    if (!window.confirm(`Delete resident ${user.full_name} (${user.email})?`)) return;
    try {
      await apiFetch(`/api/admin/users/${encodeURIComponent(user.user_id)}`, {
        method: "DELETE",
      });
      if ($("user-id").value === user.user_id) resetUserForm();
      await loadDashboard();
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

  $("btn-new-user").addEventListener("click", resetUserForm);
  $("btn-cancel-edit").addEventListener("click", resetUserForm);

  $("user-form").addEventListener("submit", async event => {
    event.preventDefault();
    showMessage($("user-form-error"), "");
    showMessage($("user-form-success"), "");
    const userId = $("user-id").value;
    const body = {
      full_name: $("user-name").value.trim(),
      email: $("user-email").value.trim(),
      phone_number: $("user-phone").value.trim() || null,
      village_lgd_code: $("user-village").value,
      account_status: $("user-status").value,
      email_notifications_enabled: $("user-email-enabled").checked,
      email_verified: $("user-email-verified").checked,
    };
    try {
      if (userId) {
        const saved = await apiFetch(`/api/admin/users/${encodeURIComponent(userId)}`, {
          method: "PATCH",
          body: JSON.stringify(body),
        });
        resetUserForm();
        showMessage(
          $("user-form-success"),
          `Resident updated (${saved.village_name} — LGD ${saved.village_lgd_code}).`
        );
      } else {
        const saved = await apiFetch("/api/admin/users", {
          method: "POST",
          body: JSON.stringify(body),
        });
        resetUserForm();
        showMessage(
          $("user-form-success"),
          `Resident added (${saved.village_name} — LGD ${saved.village_lgd_code}).`
        );
      }
      await loadDashboard();
    } catch (error) {
      if (error.status === 401) {
        handleUnauthorized();
        return;
      }
      showMessage($("user-form-error"), error.message || "Could not save resident.");
    }
  });

  $("test-email-form").addEventListener("submit", async event => {
    event.preventDefault();
    showMessage($("test-email-error"), "");
    showMessage($("test-email-success"), "");
    try {
      const result = await apiFetch("/api/admin/notifications/test-email", {
        method: "POST",
        body: JSON.stringify({
          recipient_email: $("test-recipient-email").value.trim(),
          recipient_name: $("test-recipient-name").value.trim() || null,
          village_lgd_code: $("test-village").value,
          stage: $("test-stage").value,
        }),
      });
      const notif = result.notification || {};
      if (notif.status === "sent") {
        showMessage(
          $("test-email-success"),
          `TEST EMAIL sent to ${notif.recipient_email} (${notif.provider_response || "SMTP"}).`
        );
      } else {
        showMessage(
          $("test-email-error"),
          `Test email delivery failed (${notif.error_message || "provider error"}).`
        );
      }
      await loadDashboard();
    } catch (error) {
      if (error.status === 401) {
        handleUnauthorized();
        return;
      }
      showMessage($("test-email-error"), error.message || "Test email request failed.");
    }
  });

  $("demo-scenario-form").addEventListener("submit", async event => {
    event.preventDefault();
    showMessage($("demo-error"), "");
    showMessage($("demo-success"), "");
    const demoLevel = $("demo-level").value || null;
    try {
      const result = await apiFetch("/api/admin/notifications/demo-scenario", {
        method: "POST",
        body: JSON.stringify({
          village_lgd_code: $("demo-village").value,
          demo_level: demoLevel,
          rainfall_scenario: $("demo-rainfall-scenario").value,
          send_emails: $("demo-send-emails").checked,
          reset_demo_baseline: $("demo-reset-baseline").checked,
        }),
      });
      const stage = result.warning ? result.warning.stage.toUpperCase() : result.current_stage;
      showMessage(
        $("demo-success"),
        `DEMO SCENARIO (${result.status}): stage=${stage} · eligible=${result.recipient_count ?? 0} · sent=${result.sent_count ?? 0} · failed=${result.failed_count ?? 0}`
      );
      await loadDashboard();
    } catch (error) {
      if (error.status === 401) {
        handleUnauthorized();
        return;
      }
      showMessage($("demo-error"), error.message || "Demo scenario request failed.");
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
