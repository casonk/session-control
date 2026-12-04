document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) {
    return;
  }
  const value = button.getAttribute("data-copy") || "";
  try {
    await navigator.clipboard.writeText(value);
    const original = button.textContent;
    button.textContent = "Copied";
    window.setTimeout(() => {
      button.textContent = original;
    }, 1200);
  } catch {
    window.prompt("Copy command", value);
  }
});

const selectedSessionInputs = () => Array.from(document.querySelectorAll("[data-session-select]"));
const checkedSessionInputs = () => selectedSessionInputs().filter((input) => input.checked);

function syncBulkControls() {
  const selected = checkedSessionInputs();
  const actions = document.querySelectorAll("[data-selected-action]");
  actions.forEach((button) => {
    button.disabled = selected.length === 0;
  });

  const hasSelection = selected.length > 0;
  document.querySelector(".bulk-controls")?.classList.toggle("floating", hasSelection);
  document.querySelector(".shell")?.classList.toggle("has-selection", hasSelection);

  const selectAll = document.querySelector("[data-select-all]");
  if (!selectAll) {
    return;
  }
  const all = selectedSessionInputs();
  selectAll.checked = all.length > 0 && selected.length === all.length;
  selectAll.indeterminate = selected.length > 0 && selected.length < all.length;
}

document.addEventListener("change", (event) => {
  const selectAll = event.target.closest("[data-select-all]");
  if (selectAll) {
    selectedSessionInputs().forEach((input) => {
      input.checked = selectAll.checked;
    });
    syncBulkControls();
    return;
  }

  if (event.target.closest("[data-session-select]")) {
    syncBulkControls();
    return;
  }

  const target = event.target.closest("[data-model-target]");
  const input = target?.closest("[data-handoff-form]")?.querySelector("[data-model-input]");
  if (input) {
    // Each provider has its own models, so a name typed for the last target is dropped.
    input.value = "";
    input.setAttribute("list", `models-${target.value}`);
    input.placeholder = target.selectedOptions[0]?.dataset.modelPlaceholder || "";
  }
});

document.addEventListener("submit", (event) => {
  const form = event.target.closest("[data-bulk-form]");
  if (!form) {
    return;
  }
  form.querySelectorAll("input[name='session_id']").forEach((input) => input.remove());
  checkedSessionInputs().forEach((input) => {
    const hidden = document.createElement("input");
    hidden.type = "hidden";
    hidden.name = "session_id";
    hidden.value = input.value;
    form.appendChild(hidden);
  });
});

syncBulkControls();

function showMessage(message, category = "success") {
  if (!message) return;
  let messages = document.querySelector("[data-messages]");
  if (!messages) {
    messages = document.createElement("section");
    messages.className = "messages";
    messages.dataset.messages = "";
    messages.setAttribute("aria-live", "polite");
    document.querySelector("main")?.prepend(messages);
  }
  const item = document.createElement("div");
  item.className = `message ${category}`;
  item.textContent = message;
  messages.replaceChildren(item);
}

function syncVisibleCount() {
  const count = document.querySelectorAll("[data-session-id]").length;
  const label = document.querySelector("[data-visible-count]");
  if (label) label.textContent = `${count} visible session${count === 1 ? "" : "s"}`;
  const list = document.querySelector(".session-list");
  if (list && count === 0 && !list.querySelector(".empty")) {
    const empty = document.createElement("section");
    empty.className = "empty";
    empty.textContent = "No sessions matched.";
    list.append(empty);
  }
}

document.addEventListener("submit", async (event) => {
  const form = event.target.closest("[data-session-delete]");
  if (!form || form.dataset.busy === "true") return;
  event.preventDefault();
  form.dataset.busy = "true";
  const button = event.submitter || form.querySelector("button");
  if (button) button.disabled = true;
  try {
    const response = await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      credentials: "same-origin",
      headers: { "X-Requested-With": "fetch" },
    });
    const result = await response.json();
    for (const publicId of result.deleted_ids || []) {
      const row = [...document.querySelectorAll("[data-session-id]")]
        .find(item => item.dataset.sessionId === publicId);
      row?.remove();
    }
    syncBulkControls();
    syncVisibleCount();
    if (result.message) showMessage(result.message, "success");
    if (!response.ok || !result.ok) {
      showMessage((result.errors || []).join("; ") || result.error || `HTTP ${response.status}`, "error");
    }
  } catch (error) {
    showMessage(`Could not delete the session: ${error.message}`, "error");
  } finally {
    form.dataset.busy = "false";
    if (button && document.contains(button)) button.disabled = false;
  }
});

document.addEventListener("submit", async (event) => {
  const form = event.target.closest("[data-model-defaults]");
  if (!form || form.dataset.busy === "true") return;
  event.preventDefault();
  form.dataset.busy = "true";
  const button = event.submitter || form.querySelector("button");
  if (button) button.disabled = true;
  try {
    const response = await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      credentials: "same-origin",
      headers: { "X-Requested-With": "fetch" },
    });
    const result = await response.json();
    if (!response.ok || !result.ok) throw new Error(result.error || `HTTP ${response.status}`);
    for (const [provider, value] of Object.entries(result.defaults || {})) {
      const input = form.elements.namedItem(provider);
      if (input) input.value = value;
    }
    showMessage(result.message, "success");
  } catch (error) {
    showMessage(`Could not save model defaults: ${error.message}`, "error");
  } finally {
    form.dataset.busy = "false";
    if (button) button.disabled = false;
  }
});
