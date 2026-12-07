const ALLOWED_NEXT = {
  New: ["New", "Scheduled", "Cancelled"],
  Scheduled: ["Scheduled", "In Progress", "Cancelled"],
  "In Progress": ["In Progress", "Completed", "Cancelled"],
  Completed: ["Completed", "Cancelled"],
  Cancelled: ["Cancelled"],
};

const DISMISSED_KEY = "dismissedImportReport";

function storageGet(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}
function storageSet(key, val) {
  try { localStorage.setItem(key, val); } catch {}
}
function storageRemove(key) {
  try { localStorage.removeItem(key); } catch {}
}

let users = [];
let currentUser = null;
let sortBy = "due_on";
let sortDir = "asc";

const $ = (id) => document.getElementById(id);

function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (currentUser) headers["X-User-Id"] = String(currentUser.id);
  const res = await fetch(path, { ...options, headers });
  if (!res.ok) {
    let msg = `Request failed (${res.status})`;
    try {
      const data = await res.json();
      if (data.detail) msg = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
    } catch {}
    throw new Error(msg);
  }
  return res;
}

function buildFilterParams() {
  const params = new URLSearchParams();
  const search = $("search-input").value.trim();
  const status = $("filter-status").value;
  const town = $("filter-town").value;
  const priority = $("filter-priority").value;
  if (search) params.set("search", search);
  if (status) params.set("status", status);
  if (town) params.set("town", town);
  if (priority) params.set("priority", priority);
  return params;
}

function buildFilterQuery() {
  const params = buildFilterParams();
  params.set("sort_by", sortBy);
  params.set("sort_dir", sortDir);
  return params.toString();
}

function updateSortIndicators() {
  document.querySelectorAll("th.sortable").forEach((th) => {
    th.classList.remove("asc", "desc");
    if (th.dataset.sort === sortBy) th.classList.add(sortDir);
  });
}

async function loadUsers() {
  const res = await fetch("/api/users");
  users = await res.json();

  const signinList = $("signin-list");
  signinList.innerHTML = users
    .map(
      (u) =>
        `<button class="btn" data-id="${u.id}"><strong>${esc(u.name)}</strong> <span class="muted">(${esc(u.role)})</span></button>`
    )
    .join("");
  signinList.querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => selectUser(Number(btn.dataset.id)));
  });

  const switcher = $("user-switcher");
  switcher.innerHTML = users
    .map((u) => `<option value="${u.id}">${esc(u.name)} (${esc(u.role)})</option>`)
    .join("");

  renderTechOptions(true);
}

// Rebuild technician dropdown; omits Unassigned when status is Completed.
function renderTechOptions(allowUnassigned, selectedId = "") {
  const techSelect = $("wo-tech");
  const prev = selectedId !== "" ? String(selectedId) : techSelect.value;
  const techs = users.filter((u) => u.role === "technician");
  techSelect.innerHTML =
    (allowUnassigned ? `<option value="">Unassigned</option>` : "") +
    techs.map((t) => `<option value="${t.id}">${esc(t.name)}</option>`).join("");
  techSelect.required = !allowUnassigned;
  if (prev && [...techSelect.options].some((opt) => opt.value === prev)) {
    techSelect.value = prev;
  } else if (!allowUnassigned && techs.length) {
    techSelect.value = String(techs[0].id);
  } else {
    techSelect.value = "";
  }
}

function selectUser(userId) {
  currentUser = users.find((u) => u.id === userId) || users[0];
  $("user-switcher").value = String(currentUser.id);
  $("signin-modal").classList.add("hidden");
  $("btn-import").classList.toggle("hidden", currentUser.role !== "dispatcher");
  $("filter-town").value = "";
  refreshAll();
}

async function refreshAll() {
  await Promise.all([loadSummary(), loadOrders()]);
}

async function loadSummary() {
  const qs = buildFilterParams().toString();
  const data = await (await api(`/api/summary${qs ? `?${qs}` : ""}`)).json();
  const avg = data.avg_days_open !== null ? data.avg_days_open : "—";
  const cards = [
    ["New", data.by_status["New"]],
    ["Scheduled", data.by_status["Scheduled"]],
    ["In Progress", data.by_status["In Progress"]],
    ["Completed", data.by_status["Completed"]],
    ["Cancelled", data.by_status["Cancelled"]],
    ["Past Due", data.past_due, data.past_due > 0 ? "warn" : ""],
    ["Avg Days Open", avg],
  ];
  $("summary-bar").innerHTML = cards
    .map(
      ([label, val, cls]) =>
        `<div class="card ${cls || ""}"><div class="label">${esc(label)}</div><div class="value">${esc(val)}</div></div>`
    )
    .join("");

  const townSelect = $("filter-town");
  const prevTown = townSelect.value;
  townSelect.innerHTML =
    `<option value="">All Towns</option>` +
    data.towns.map((t) => `<option value="${esc(t)}">${esc(t)}</option>`).join("");
  townSelect.value = prevTown;

  renderImportBanner(data.last_import);
}

// Fingerprint report in localStorage so dismissal persists across reloads
// but automatically reappears if a new CSV is imported.
function renderImportBanner(report) {
  const el = $("import-report");
  const fingerprint = report ? JSON.stringify(report) : "";
  if (
    !report ||
    (!report.normalized.length && !report.rejected.length) ||
    storageGet(DISMISSED_KEY) === fingerprint
  ) {
    el.classList.add("hidden");
    return;
  }
  const normItems = report.normalized
    .map((n) => `<li>Row ${n.row} (${esc(n.id)}): ${esc(n.notes)}</li>`)
    .join("");
  const rejItems = report.rejected
    .map((r) => `<li>Row ${r.row}${r.id ? ` (${esc(r.id)})` : ""}: ${esc(r.reason)}</li>`)
    .join("");
  el.innerHTML = `
    <div class="banner-header">
      <strong>CSV Import Summary: ${report.imported} imported, ${report.normalized.length} normalized, ${report.rejected.length} rejected</strong>
      <button id="dismiss-banner" class="btn-icon" aria-label="Dismiss">&times;</button>
    </div>
    ${normItems ? `<div>Normalized:<ul>${normItems}</ul></div>` : ""}
    ${rejItems ? `<div>Rejected:<ul>${rejItems}</ul></div>` : ""}
  `;
  el.classList.remove("hidden");
  $("dismiss-banner").addEventListener("click", () => {
    storageSet(DISMISSED_KEY, fingerprint);
    el.classList.add("hidden");
  });
}

async function loadOrders() {
  const qs = buildFilterQuery();
  const orders = await (await api(`/api/work-orders${qs ? `?${qs}` : ""}`)).json();
  const tbody = $("orders-body");
  $("empty-state").classList.toggle("hidden", orders.length > 0);
  tbody.innerHTML = orders
    .map(
      (o) => `
      <tr class="${o.past_due ? "past-due-row" : ""}">
        <td><strong>${esc(o.id)}</strong></td>
        <td>${esc(o.customer)}</td>
        <td>${esc(o.town)}</td>
        <td>${esc(o.issue)}</td>
        <td><span class="badge ${o.priority.toLowerCase()}">${esc(o.priority)}</span></td>
        <td>${esc(o.status)}</td>
        <td>${esc(o.assigned_to || "—")}</td>
        <td>${esc(o.created_on)}</td>
        <td>${esc(o.due_on)}${o.past_due ? `<span class="badge past-due">PAST DUE</span>` : ""}</td>
        <td class="row-actions">
          <button class="btn btn-small" data-edit="${esc(o.id)}">Edit</button>
          <button class="btn btn-small" data-log="${esc(o.id)}">Log</button>
        </td>
      </tr>`
    )
    .join("");

  tbody.querySelectorAll("button[data-edit]").forEach((btn) => {
    btn.addEventListener("click", () => openEditModal(btn.dataset.edit));
  });
  tbody.querySelectorAll("button[data-log]").forEach((btn) => {
    btn.addEventListener("click", () => openLogModal(btn.dataset.log));
  });
}

function setStatusOptions(currentStatus, isNew) {
  const options = isNew
    ? ["New", "Scheduled", "In Progress", "Completed", "Cancelled"]
    : ALLOWED_NEXT[currentStatus] || [currentStatus];
  $("wo-status").innerHTML = options.map((s) => `<option value="${s}">${s}</option>`).join("");
  $("wo-status").value = currentStatus;
}

function openNewModal() {
  $("order-modal-title").textContent = "New Work Order";
  $("wo-id").value = "";
  $("wo-customer").value = "";
  $("wo-town").value = "";
  $("wo-issue").value = "";
  $("wo-priority").value = "Medium";
  setStatusOptions("New", true);
  renderTechOptions(true, currentUser.role === "technician" ? currentUser.id : "");
  $("wo-tech").disabled = currentUser.role === "technician";
  const today = new Date().toISOString().slice(0, 10);
  $("wo-due").min = today;
  $("wo-due").value = today;
  $("form-error").classList.add("hidden");
  $("order-modal").classList.remove("hidden");
}

async function openEditModal(woId) {
  const o = await (await api(`/api/work-orders/${encodeURIComponent(woId)}`)).json();
  $("order-modal-title").textContent = `Edit ${o.id}`;
  $("wo-id").value = o.id;
  $("wo-customer").value = o.customer;
  $("wo-town").value = o.town;
  $("wo-issue").value = o.issue;
  $("wo-priority").value = o.priority;
  setStatusOptions(o.status, false);
  renderTechOptions(o.status !== "Completed", o.technician_id || "");
  $("wo-tech").disabled = currentUser.role === "technician";
  $("wo-due").min = o.created_on;
  $("wo-due").value = o.due_on;
  $("form-error").classList.add("hidden");
  $("order-modal").classList.remove("hidden");
}

async function openLogModal(woId) {
  const o = await (await api(`/api/work-orders/${encodeURIComponent(woId)}`)).json();
  $("log-modal-title").textContent = `Audit Log — ${o.id}`;
  $("audit-list").innerHTML = o.audit_log
    .map(
      (a) =>
        `<li><strong>${esc(a.field)}</strong>: ${a.old_value !== null ? `${esc(a.old_value)} &rarr; ` : ""}${esc(a.new_value)} <span class="muted">(${esc(a.actor)}, ${esc(a.changed_at)})</span></li>`
    )
    .join("");
  $("log-modal").classList.remove("hidden");
}

function closeOrderModal() {
  $("order-modal").classList.add("hidden");
}

async function saveOrder(e) {
  e.preventDefault();
  const errEl = $("form-error");
  errEl.classList.add("hidden");

  const woId = $("wo-id").value;
  const payload = {
    customer: $("wo-customer").value.trim(),
    town: $("wo-town").value.trim(),
    issue: $("wo-issue").value.trim(),
    priority: $("wo-priority").value,
    status: $("wo-status").value,
    technician_id: $("wo-tech").value ? Number($("wo-tech").value) : null,
    due_on: $("wo-due").value,
  };

  if (!payload.customer || !payload.town || !payload.issue) {
    errEl.textContent = "Customer, town, and issue cannot be blank.";
    errEl.classList.remove("hidden");
    return;
  }

  try {
    const path = woId ? `/api/work-orders/${encodeURIComponent(woId)}` : "/api/work-orders";
    const method = woId ? "PUT" : "POST";
    await api(path, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    closeOrderModal();
    await refreshAll();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
}

async function exportCsv() {
  const qs = buildFilterQuery();
  const res = await api(`/api/work-orders/export${qs ? `?${qs}` : ""}`);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "work_orders.csv";
  a.click();
  URL.revokeObjectURL(url);
}

async function uploadCsv(e) {
  e.preventDefault();
  const errEl = $("import-error");
  errEl.classList.add("hidden");
  const file = $("csv-file").files[0];
  if (!file) return;
  if (!file.name.toLowerCase().endsWith(".csv")) {
    errEl.textContent = "Only .csv files are allowed.";
    errEl.classList.remove("hidden");
    return;
  }
  if (file.size > 1_048_576) {
    errEl.textContent = "File exceeds 1 MB limit.";
    errEl.classList.remove("hidden");
    return;
  }

  const formData = new FormData();
  formData.append("file", file);
  try {
    await api("/api/work-orders/import", { method: "POST", body: formData });
    storageRemove(DISMISSED_KEY);
    $("import-modal").classList.add("hidden");
    $("csv-file").value = "";
    await loadUsers();
    $("user-switcher").value = String(currentUser.id);
    await refreshAll();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
}

// Wire events
$("user-switcher").addEventListener("change", (e) => selectUser(Number(e.target.value)));
$("search-input").addEventListener("input", refreshAll);
$("filter-status").addEventListener("change", refreshAll);
$("filter-town").addEventListener("change", refreshAll);
$("filter-priority").addEventListener("change", refreshAll);
document.querySelectorAll("th.sortable").forEach((th) => {
  th.addEventListener("click", () => {
    const col = th.dataset.sort;
    if (sortBy === col) {
      sortDir = sortDir === "asc" ? "desc" : "asc";
    } else {
      sortBy = col;
      sortDir = "asc";
    }
    updateSortIndicators();
    loadOrders();
  });
});
updateSortIndicators();
$("btn-new").addEventListener("click", openNewModal);
$("btn-export").addEventListener("click", exportCsv);
$("btn-import").addEventListener("click", () => {
  $("import-error").classList.add("hidden");
  $("import-modal").classList.remove("hidden");
});
$("wo-status").addEventListener("change", (e) => {
  renderTechOptions(e.target.value !== "Completed");
});
$("order-modal-close").addEventListener("click", closeOrderModal);
$("order-cancel").addEventListener("click", closeOrderModal);
$("order-form").addEventListener("submit", saveOrder);
$("log-modal-close").addEventListener("click", () => $("log-modal").classList.add("hidden"));
$("log-close-btn").addEventListener("click", () => $("log-modal").classList.add("hidden"));
$("import-modal-close").addEventListener("click", () => $("import-modal").classList.add("hidden"));
$("import-cancel").addEventListener("click", () => $("import-modal").classList.add("hidden"));
$("import-form").addEventListener("submit", uploadCsv);

loadUsers();
