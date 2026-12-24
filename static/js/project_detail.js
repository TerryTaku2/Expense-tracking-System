const projectId = document.querySelector("main").dataset.projectId;
const projectTitle = document.getElementById("project-title");
const projectName = document.getElementById("project-name");
const errorBanner = document.getElementById("error-banner");
const activityList = document.getElementById("project-activity");
const activityEmpty = document.getElementById("project-activity-empty");
const dateFrom = document.getElementById("activity-date-from");
const dateTo = document.getElementById("activity-date-to");
const editBackdrop = document.getElementById("edit-activity-backdrop");
const editForm = document.getElementById("edit-activity-form");
const entryForm = document.getElementById("project-entry-form");
const entryDate = document.getElementById("entry-date");
const entryCategoryField = document.getElementById("entry-category-field");
const entrySubmitButton = document.getElementById("entry-submit-btn");

let currentActivity = [];
let entryType = "expense";

function todayISO() {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}

function showError(message) {
  errorBanner.textContent = message;
  errorBanner.classList.add("visible");
}

function clearError() {
  errorBanner.classList.remove("visible");
}

function formatDate(iso) {
  const [year, month, day] = iso.split("-").map(Number);
  return new Date(year, month - 1, day).toLocaleDateString(undefined, {
    weekday: "long",
    month: "long",
    day: "numeric",
    year: "numeric",
  });
}

function formatTime(createdAt) {
  return new Date(createdAt.replace(" ", "T")).toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
  });
}

async function loadProject() {
  const project = await apiCall(`/api/projects/${projectId}`);
  projectTitle.textContent = project.name;
  projectName.value = project.name;
  document.title = `${project.name} | T-Tech Connect`;
  document.getElementById("project-sales").textContent = formatMoney(project.sales);
  document.getElementById("project-expenses").textContent = formatMoney(project.expenses);
  const profit = document.getElementById("project-profit");
  profit.textContent = formatMoney(project.profit);
  profit.style.color = project.profit < 0 ? "var(--danger)" : "var(--success)";
}

function buildActivityUrl() {
  const params = new URLSearchParams();
  if (dateFrom.value) params.set("date_from", dateFrom.value);
  if (dateTo.value) params.set("date_to", dateTo.value);
  const query = params.toString();
  return `/api/projects/${projectId}/activity${query ? `?${query}` : ""}`;
}

function renderActivity(activity) {
  currentActivity = activity;
  activityEmpty.style.display = activity.length ? "none" : "block";
  if (!activity.length) {
    activityList.innerHTML = "";
    return;
  }

  const byDate = new Map();
  for (const entry of activity) {
    if (!byDate.has(entry.date)) byDate.set(entry.date, []);
    byDate.get(entry.date).push(entry);
  }

  activityList.innerHTML = Array.from(byDate.entries())
    .map(([day, entries]) => {
      const sales = entries.reduce((total, entry) => total + (entry.type === "sale" ? entry.amount : 0), 0);
      const expenses = entries.reduce((total, entry) => total + (entry.type === "expense" ? entry.amount : 0), 0);
      const profit = sales - expenses;
      const profitColor = profit < 0 ? "var(--danger)" : "var(--success)";
      const entryRows = entries
        .map((entry) => {
          const isSale = entry.type === "sale";
          const icon = isSale
            ? '<span class="category-dot project-sale-icon"><svg class="icon"><use href="#icon-income"/></svg></span>'
            : categoryDot(entry.category || "Other");
          const meta = isSale ? "Sale" : `Expense · ${escapeHtml(entry.category || "Other")}`;
          const sign = isSale ? "+" : "−";
          return `
            <li class="expense-item project-activity-item">
              ${icon}
              <div class="expense-info">
                <div class="expense-desc">${escapeHtml(entry.description)}</div>
                <div class="expense-meta">${meta} · ${formatTime(entry.created_at)}</div>
              </div>
              <div class="expense-amount ${isSale ? "income" : ""}">${sign}${formatMoney(entry.amount)}</div>
              <div class="row-actions">
                <button type="button" class="edit-btn activity-edit" data-id="${entry.id}" data-type="${entry.type}" title="Edit entry" aria-label="Edit entry">
                  <svg class="icon"><use href="#icon-edit"/></svg>
                </button>
                <button type="button" class="delete-btn activity-delete" data-id="${entry.id}" data-type="${entry.type}" title="Delete entry" aria-label="Delete entry">
                  <svg class="icon"><use href="#icon-delete"/></svg>
                </button>
              </div>
            </li>
          `;
        })
        .join("");

      return `
        <section class="project-day">
          <header class="project-day-header">
            <h3>${formatDate(day)}</h3>
            <div class="project-day-totals">
              <span>Sales <strong>${formatMoney(sales)}</strong></span>
              <span>Expenses <strong>${formatMoney(expenses)}</strong></span>
              <span style="color:${profitColor};">Profit <strong>${formatMoney(profit)}</strong></span>
            </div>
          </header>
          <ul class="expense-list">${entryRows}</ul>
        </section>
      `;
    })
    .join("");
}

async function loadActivity() {
  try {
    renderActivity(await apiCall(buildActivityUrl()));
    clearError();
  } catch (err) {
    showError(err.message);
  }
}

async function refreshProject() {
  await Promise.all([loadProject(), loadActivity()]);
}

document.getElementById("activity-filter-btn").addEventListener("click", loadActivity);
document.getElementById("activity-clear-btn").addEventListener("click", () => {
  dateFrom.value = "";
  dateTo.value = "";
  loadActivity();
});

entryDate.value = todayISO();
document.getElementById("project-entry-types").addEventListener("click", (event) => {
  const button = event.target.closest("[data-entry-type]");
  if (!button) return;
  entryType = button.dataset.entryType;
  document.querySelectorAll("#project-entry-types .setup-option").forEach((option) => {
    option.classList.toggle("active", option.dataset.entryType === entryType);
  });
  entryCategoryField.style.display = entryType === "expense" ? "flex" : "none";
  entrySubmitButton.textContent = entryType === "sale" ? "Add sale" : "Add expense";
});

entryForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await apiCall(`/api/projects/${projectId}/activity`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        type: entryType,
        date: entryDate.value,
        description: document.getElementById("entry-description").value,
        amount: document.getElementById("entry-amount").value,
        category: document.getElementById("entry-category").value,
      }),
    });
    document.getElementById("entry-description").value = "";
    document.getElementById("entry-amount").value = "";
    document.getElementById("entry-category").value = "";
    await refreshProject();
    showToast(`${entryType === "sale" ? "Sale" : "Expense"} added`, { type: "success" });
  } catch (err) {
    showError(err.message);
  }
});

document.getElementById("rename-project-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await apiCall(`/api/projects/${projectId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: projectName.value }),
    });
    await loadProject();
    showToast("Project renamed", { type: "success" });
    clearError();
  } catch (err) {
    showError(err.message);
  }
});

document.getElementById("delete-project-btn").addEventListener("click", async () => {
  if (!confirm("Remove this project? Its sales and expenses will stay in your tracker, but will no longer count toward a project total.")) {
    return;
  }
  try {
    await apiCall(`/api/projects/${projectId}`, { method: "DELETE" });
    window.location.href = "/projects";
  } catch (err) {
    showError(err.message);
  }
});

function openEditModal(entry) {
  document.getElementById("edit-activity-id").value = entry.id;
  document.getElementById("edit-activity-type").value = entry.type;
  document.getElementById("edit-activity-description").value = entry.description;
  document.getElementById("edit-activity-amount").value = entry.amount;
  const categoryField = document.getElementById("edit-activity-category-field");
  categoryField.style.display = entry.type === "expense" ? "flex" : "none";
  document.getElementById("edit-activity-category").value = entry.category || "";
  document.getElementById("edit-activity-title").textContent = entry.type === "sale" ? "Edit sale" : "Edit expense";
  editBackdrop.style.display = "flex";
}

function closeEditModal() {
  editBackdrop.style.display = "none";
}

document.getElementById("edit-activity-cancel").addEventListener("click", closeEditModal);
editBackdrop.addEventListener("click", (event) => {
  if (event.target === editBackdrop) closeEditModal();
});

editForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const id = document.getElementById("edit-activity-id").value;
  const type = document.getElementById("edit-activity-type").value;
  const description = document.getElementById("edit-activity-description").value;
  const amount = document.getElementById("edit-activity-amount").value;
  const isSale = type === "sale";
  try {
    await apiCall(`/api/${isSale ? "income" : "expenses"}/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(isSale
        ? { description, amount }
        : {
            description,
            amount,
            category: document.getElementById("edit-activity-category").value,
            project_id: projectId,
          }),
    });
    closeEditModal();
    await refreshProject();
    showToast(`${isSale ? "Sale" : "Expense"} updated`, { type: "success" });
  } catch (err) {
    showError(err.message);
  }
});

activityList.addEventListener("click", async (event) => {
  const editButton = event.target.closest(".activity-edit");
  if (editButton) {
    const entry = currentActivity.find(
      (item) => item.id === Number(editButton.dataset.id) && item.type === editButton.dataset.type
    );
    if (entry) openEditModal(entry);
    return;
  }

  const deleteButton = event.target.closest(".activity-delete");
  if (!deleteButton) return;
  const id = deleteButton.dataset.id;
  const type = deleteButton.dataset.type;
  if (type === "sale" && !confirm("Delete this sale? This cannot be undone.")) return;

  try {
    await apiCall(`/api/${type === "sale" ? "income" : "expenses"}/${id}`, { method: "DELETE" });
    await refreshProject();
    if (type === "expense") {
      showToast("Expense deleted", {
        actionLabel: "Undo",
        onAction: async () => {
          try {
            await apiCall(`/api/expenses/${id}/restore`, { method: "POST" });
            await refreshProject();
            showToast("Expense restored");
          } catch (err) {
            showError(err.message);
          }
        },
      });
    } else {
      showToast("Sale deleted");
    }
  } catch (err) {
    showError(err.message);
  }
});

refreshProject().catch((err) => showError(err.message));
