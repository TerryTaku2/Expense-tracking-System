const projectForm = document.getElementById("project-form");
const projectName = document.getElementById("project-name");
const projectsList = document.getElementById("projects-list");
const projectsEmpty = document.getElementById("projects-empty");
const errorBanner = document.getElementById("error-banner");

function showError(message) {
  errorBanner.textContent = message;
  errorBanner.classList.add("visible");
}

function clearError() {
  errorBanner.classList.remove("visible");
}

function renderProjects(projects) {
  const totals = projects.reduce(
    (result, project) => ({
      sales: result.sales + project.sales,
      expenses: result.expenses + project.expenses,
      profit: result.profit + project.profit,
    }),
    { sales: 0, expenses: 0, profit: 0 }
  );

  document.getElementById("projects-sales").textContent = formatMoney(totals.sales);
  document.getElementById("projects-expenses").textContent = formatMoney(totals.expenses);
  const profitEl = document.getElementById("projects-profit");
  profitEl.textContent = formatMoney(totals.profit);
  profitEl.style.color = totals.profit < 0 ? "var(--danger)" : "var(--success)";

  projectsEmpty.style.display = projects.length ? "none" : "block";
  projectsList.innerHTML = projects
    .map((project) => {
      const profitColor = project.profit < 0 ? "var(--danger)" : "var(--success)";
      return `
        <article class="project-row">
          <div class="project-heading">
            <h3><a href="/projects/${project.id}">${escapeHtml(project.name)}</a></h3>
            <button type="button" class="delete-btn project-delete" data-id="${project.id}" title="Remove project" aria-label="Remove project">
              <svg class="icon"><use href="#icon-delete"/></svg>
            </button>
          </div>
          <div class="project-metrics">
            <div><span>Sales</span><strong>${formatMoney(project.sales)}</strong></div>
            <div><span>Expenses</span><strong>${formatMoney(project.expenses)}</strong></div>
            <div><span>Profit</span><strong style="color:${profitColor};">${formatMoney(project.profit)}</strong></div>
          </div>
          <div class="project-entry-count">${project.entry_count} transaction${project.entry_count === 1 ? "" : "s"}</div>
          <a class="project-open-link" href="/projects/${project.id}">View daily activity</a>
        </article>
      `;
    })
    .join("");
}

async function loadProjects() {
  try {
    const projects = await apiCall("/api/projects");
    renderProjects(projects);
    clearError();
  } catch (err) {
    showError(err.message);
  }
}

projectForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await apiCall("/api/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: projectName.value }),
    });
    projectName.value = "";
    await loadProjects();
    projectName.focus();
    showToast("Project added", { type: "success" });
  } catch (err) {
    showError(err.message);
  }
});

projectsList.addEventListener("click", async (event) => {
  const deleteButton = event.target.closest(".project-delete");
  if (!deleteButton) return;
  if (!confirm("Remove this project? Its sales and expenses will stay in your transaction history, but its stock items and movement history will be deleted.")) {
    return;
  }

  try {
    await apiCall(`/api/projects/${deleteButton.dataset.id}`, { method: "DELETE" });
    await loadProjects();
    showToast("Project removed");
  } catch (err) {
    showError(err.message);
  }
});

loadProjects();
