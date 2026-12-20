const $ = id => document.getElementById(id);
let planId = null, offset = 0, total = 0;
let folderKind = "source", folderPath = "";

async function api(url, data) {
  const options = data === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(data)
  };

  const response = await fetch(url, options);
  const result = await response.json();

  if (!response.ok) throw new Error(result.error);
  return result;
}

function formatBytes(n) {
  if (!n) return "0 B";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  const i = Math.min(4, Math.floor(Math.log(n) / Math.log(1024)));
  return (n / Math.pow(1024, i)).toFixed(1) + " " + units[i];
}

async function browse(path) {
  const result = await api(
    "/api/folders?kind=" + folderKind +
    "&path=" + encodeURIComponent(path)
  );

  folderPath = result.path === "." ? "" : result.path;
  $("currentFolder").textContent = "/" + folderPath;
  $("folderList").replaceChildren();

  for (const folder of result.folders) {
    const button = document.createElement("button");
    button.textContent = "📁 " + folder.split("/").pop();
    button.onclick = () => browse(folder).catch(showError);
    $("folderList").append(button);
  }
}

function showError(error) {
  $("message").textContent = error.message;
}

async function openBrowser(kind) {
  folderKind = kind;
  await browse("");
  $("browser").showModal();
}

$("browseSource").onclick = () => openBrowser("source").catch(showError);
$("browseDestination").onclick = () => openBrowser("destination").catch(showError);
$("closeBrowser").onclick = () => $("browser").close();

$("up").onclick = () =>
  browse(folderPath.split("/").slice(0, -1).join("/")).catch(showError);

$("choose").onclick = () => {
  $(folderKind).value = folderPath;
  $("browser").close();
};

$("scan").onclick = async () => {
  try {
    await api("/api/scan", {
      source: $("source").value,
      destination: $("destination").value,
      limit: Number($("limit").value)
    });
    offset = 0;
    planId = null;
    await refresh();
  } catch (error) {
    showError(error);
  }
};

$("approve").onclick = async () => {
  if (!planId || !confirm("Copy files according to the reviewed plan?")) return;

  try {
    await api("/api/approve", {plan_id: planId});
    await refresh();
  } catch (error) {
    showError(error);
  }
};

async function loadPlan() {
  const result = await api("/api/plan?offset=" + offset);
  total = result.total;
  $("entries").replaceChildren();

  for (const entry of result.entries) {
    const row = document.createElement("tr");

    for (const key of ["status", "source", "target"]) {
      const cell = document.createElement("td");
      cell.textContent = entry[key];
      row.append(cell);
    }
    $("entries").append(row);
  }

  $("review").hidden = false;
  $("page").textContent =
    (offset + 1) + "–" + Math.min(offset + 100, total) + " of " + total;
  $("previous").disabled = offset === 0;
  $("next").disabled = offset + 100 >= total;
}

$("previous").onclick = () => {
  offset = Math.max(0, offset - 100);
  loadPlan().catch(showError);
};

$("next").onclick = () => {
  offset += 100;
  loadPlan().catch(showError);
};

async function refresh() {
  const state = await api("/api/state");
  const busy = ["scanning", "planning", "copying"].includes(state.status);

  $("status").textContent = state.status;
  $("message").textContent = state.message || "";
  $("scan").disabled = busy;
  $("approve").disabled = state.status !== "ready";

  $("progress").value = state.status === "complete" ? 100 :
    state.total ? 100 * state.done / state.total : 0;

  if (state.summary) {
    $("files").textContent = state.summary.files;
    $("copies").textContent = state.summary.copy;
    $("duplicates").textContent = state.summary.duplicates;
    $("existing").textContent = state.summary.already_present;
    $("size").textContent = formatBytes(state.summary.copy_bytes);
  }

  if (state.status === "ready" && state.plan_id !== planId) {
    planId = state.plan_id;
    offset = 0;
    await loadPlan();
  }

  if (state.status === "scanning") {
    $("review").hidden = true;
  }
}

refresh().catch(showError);
setInterval(() => refresh().catch(showError), 1500);
