// Shared behaviour of the admin pages: buttons that start downloads, and the
// list of downloads in progress. Texts come from window.T, set by each page.
"use strict";

function escapeHTML(value) {
  const div = document.createElement("div");
  div.textContent = value ?? "";
  return div.innerHTML.replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function formatSize(bytes) {
  if (!bytes) return window.T.sizeUnknown;
  if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toFixed(1) + " GB";
  return Math.max(1, Math.round(bytes / 1024 ** 2)) + " MB";
}

async function postJSON(url, body) {
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body || {}),
    });
    return await response.json();
  } catch (e) {
    return { error: window.T.failed };
  }
}

// Any element with data-post starts that request when clicked.
document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-post]");
  if (!button) return;
  if (button.dataset.confirm && !confirm(button.dataset.confirm)) return;
  button.disabled = true;
  const data = await postJSON(button.dataset.post, JSON.parse(button.dataset.body || "{}"));
  if (data.error) {
    button.disabled = false;
    alert(data.error);
    return;
  }
  button.textContent = window.T.added;
  Jobs.refresh();
});

const Jobs = {
  known: new Set(),
  timer: null,

  async refresh() {
    clearTimeout(this.timer);
    const box = document.getElementById("jobs");
    if (!box) return;
    let jobs = [];
    try {
      jobs = (await (await fetch("/admin/downloads/active")).json()).jobs;
    } catch (e) {
      this.timer = setTimeout(() => this.refresh(), 5000);
      return;
    }

    const active = new Set(jobs.map((j) => j.id));
    const finished = [...this.known].filter((id) => !active.has(id));
    this.known = active;
    let reload = false;
    for (const id of finished) {
      const job = await (await fetch(`/admin/downloads/${id}/status`)).json();
      if (job.success) reload = true;
      else if (job.error && !job.cancelled) this.showError(job.label, job.error);
    }
    // Reload to show new content, but not while an error is still on screen.
    if (reload && !active.size && !document.querySelector("#job-errors .flash")) {
      location.reload();
      return;
    }

    box.hidden = !jobs.length;
    document.getElementById("job-list").innerHTML = jobs.map((job) => `
      <div class="row">
        <div style="flex:1">
          <strong>${escapeHTML(job.label)}</strong>
          <span class="muted">${job.state === "queued" ? escapeHTML(window.T.waiting)
            : Math.round(job.pct) + "%" + (job.speed ? " · " + formatSize(job.speed * 1024) + "/s" : "")}</span>
          <div class="progress"><div style="width:${job.pct}%"></div></div>
        </div>
        <button type="button" class="secondary" data-cancel="${escapeHTML(job.id)}">${escapeHTML(window.T.cancel)}</button>
      </div>`).join("");

    if (jobs.length) this.timer = setTimeout(() => this.refresh(), 1500);
  },

  showError(label, message) {
    const area = document.getElementById("job-errors");
    const note = document.createElement("div");
    note.className = "flash flash-error";
    note.textContent = `${label}: ${message}`;
    area.appendChild(note);
  },
};

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-cancel]");
  if (!button) return;
  button.disabled = true;
  await fetch(`/admin/downloads/${button.dataset.cancel}/cancel`, { method: "POST" });
  Jobs.refresh();
});

Jobs.refresh();
