const $ = id => document.getElementById(id);
let planId = null, offset = 0, total = 0;
let renderedStatus = null;
let resumeKind = null;
let shownJob = null;
let refreshVersion = 0;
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

  if (folderKind === "destination") {
    $("currentFolder").textContent +=
      result.writable ? " — Writable" : " — Read-only";
  }

  $("choose").disabled = folderKind === "destination"
    ? !result.writable
    : !folderPath;
  $("folderList").replaceChildren();
  $("folderAddress").value = folderPath;
  $("folderError").textContent = "";

  $("folderMedia").hidden = folderKind !== "source";
  $("mediaFiles").replaceChildren();

  const media = result.media || [];

  $("mediaInfo").textContent = media.length
    ? (result.more_media ? "Showing first 50 files" : media.length + " files")
    : "No media files in this folder";

  for (const filename of media) {
    const item = document.createElement("li");
    item.textContent = filename;
    $("mediaFiles").append(item);
  }

  for (const folder of result.folders) {
    const button = document.createElement("button");
    button.textContent = "📁 " + folder.split("/").pop();

    if (folderKind === "destination") {
      const writable = result.folder_access?.[folder];

      button.textContent += writable
        ? " — Writable"
        : " — Read-only";

      button.style.color = writable ? "#34d399" : "#cbd5e1";
    }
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
      strategy: $("strategy").value,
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

  if (resumeKind) {
    if (!confirm("Resume the interrupted job?")) return;

    try {
      await api("/api/resume", {
        scan_id: shownJob,
        visual_limit: globeDensity()
      });

      await refresh();
    } catch (error) {
      showError(error);
    }

    return;
  }

  if (!planId || !confirm("Copy files according to the reviewed plan?")) return;

  try {
    await api("/api/approve", {
      plan_id: planId,
      visual_limit: globeDensity()
    });
    await refresh();
  } catch (error) {
    showError(error);
  }
};

async function refresh() {
  const version = ++refreshVersion;
  const state = await api("/api/state");

  if (version !== refreshVersion) return;

  const locked = state.status !== "idle";

  if (locked && shownJob !== state.scan_id) {
    $("source").value = state.source || "";
    $("destination").value = state.destination || "";
    $("strategy").value = state.strategy || "date";
    $("limit").value = String(state.limit ?? 0);
    shownJob = state.scan_id;
  }

  if (!locked && renderedStatus !== "idle") {
    $("source").value = "";
    $("destination").value = state.default_destination || "";
    $("strategy").value = "date";
    $("limit").value = "0";

    planId = null;
    offset = 0;
    shownJob = null;
  }

  renderedStatus = state.status;
  const busy = [
    "scanning", "planning", "copying", "awaiting_decision"
  ].includes(state.status);

  $("status").textContent = state.status;
  $("message").textContent = state.message || "";
  renderPipeline(state);
  renderCopyDecision(state);

  $("discardFailedJob").hidden =
    state.status !== "error" || Boolean(state.resume_kind);

  $("copyFailureReport").hidden =
    !state.plan_id ||
    !(
      state.failed ||
      ["error", "awaiting_decision", "complete_with_errors"]
        .includes(state.status)
    );

  if (state.plan_id) {
    $("copyFailureReport").href =
      "/api/failures?plan=" + encodeURIComponent(state.plan_id);
  }
  $("scan").disabled = locked || uploading;
  $("newJob").disabled = busy || uploading || !locked;
  $("stopJob").disabled = !busy || Boolean(state.stop_requested);

  if (busy && state.stop_requested) {
    $("message").textContent = "Stopping safely...";
  }

  for (const id of [
    "source",
    "destination",
    "strategy",
    "limit",
    "browseSource",
    "browseDestination",
    "browsePC"
  ]) {
    $(id).disabled = locked || uploading;
  }
  resumeKind = ["interrupted", "cancelled", "error", "complete_with_errors"]
      .includes(state.status)
    && ["scan", "copy"].includes(state.resume_kind)
      ? state.resume_kind
      : null;

  $("approve").textContent =
    resumeKind === "scan" ? "Resume scan" :
    resumeKind === "copy"
      ? (state.status === "complete_with_errors"
        ? "Retry failed files"
        : "Resume copy")
      :
    "Approve and copy";

  $("approve").disabled =
    (state.status !== "ready" && !resumeKind) || uploading;

  if (
    ["copying", "complete", "complete_with_errors"].includes(state.status) &&
    !state.stop_requested &&
    state.checkpoint_hits !== undefined
  ) {
    const n = value => Number(value || 0).toLocaleString();

    $("message").textContent =
      `${n(state.done)} / ${n(state.total)} processed · ` +
      `${n(state.copied)} newly copied · ` +
      `${n(state.rehashed_existing)} reverified · ` +
      `${n(state.checkpoint_hits)} checkpoints reused · ` +
      `${n(state.failed)} failed` +
      (state.saved_checkpoints
        ? ` · ${n(state.saved_checkpoints)} saved checkpoints`
        : "");
  }

  $("progress").value =
    ["complete", "complete_with_errors"].includes(state.status) ? 100 :
    state.total ? 100 * state.done / state.total : 0;

  if (state.summary) {
    $("files").textContent = state.summary.files;
    const copying =
      ["copying", "awaiting_decision", "complete", "complete_with_errors"]
        .includes(state.status) ||
      state.resume_kind === "copy";

    $("copies").textContent = copying
      ? (state.copy_targets_verified ?? state.copied ?? 0)
      : state.summary.copy;

    $("copies").previousElementSibling.textContent =
      copying ? "Copy targets verified" : "To copy";
    $("duplicates").textContent = state.summary.duplicates;
    $("existing").textContent = state.summary.already_present;
    $("size").textContent = formatBytes(state.summary.copy_bytes);
  } else {
    $("files").textContent = "0";
    $("copies").textContent = "0";
    $("copies").previousElementSibling.textContent = "To copy";
    $("duplicates").textContent = "0";
    $("existing").textContent = "0";
    $("size").textContent = "0 B";
  }

  if (state.status === "ready" && state.plan_id !== planId) {
    planId = state.plan_id;
    offset = 0;

  }

  await syncVisualization(state);

  if (version !== refreshVersion) return;

  syncVerifiedFlights(state);

  if (state.status === "idle") {
    $("visualization").hidden = true;
  }


}

$("stopJob").onclick = async () => {
  try {
    $("stopJob").disabled = true;
    await api("/api/stop", {scan_id: shownJob});
    await refresh();
  } catch (error) {
    showError(error);
  }
};

$("newJob").onclick = async () => {
  if (
    (["ready", "error", "complete_with_errors"].includes(renderedStatus)
      || resumeKind) &&
    !confirm("Discard this job and start a new one? Completed copies will remain.")
  ) return;

  try {
    $("newJob").disabled = true;
    await api("/api/reset", {});
    await refresh();
  } catch (error) {
    showError(error);
  }
};

let pendingDecision = null;
let decisionSubmitting = false;

const copyDialog = $("copyErrorDialog");

copyDialog.addEventListener("cancel", event => {
  event.preventDefault();
});

function decisionButtons(disabled) {
  copyDialog.querySelectorAll("[data-copy-action]")
    .forEach(button => button.disabled = disabled);
}

function renderCopyDecision(state) {
  const pending = state.pending_error;

  if (state.status !== "awaiting_decision" || !pending) {
    if (copyDialog.open) copyDialog.close();

    pendingDecision = null;
    decisionSubmitting = false;
    return;
  }

  if (pendingDecision?.token !== pending.token) {
    pendingDecision = {
      token: pending.token,
      scan_id: state.scan_id,
      plan_id: state.plan_id
    };

    decisionSubmitting = false;

    $("decisionRequestError").textContent = "";
  }

  $("decisionFilename").textContent = pending.source;
  $("decisionError").textContent = pending.error;

  $("decisionProgress").textContent =
    `${state.done || 0} / ${state.total || 0} files processed`;

  decisionButtons(decisionSubmitting || Boolean(state.stop_requested));

  if (!copyDialog.open) copyDialog.showModal();
}

async function submitCopyDecision(action) {
  if (!pendingDecision || decisionSubmitting) return;

  decisionSubmitting = true;
  decisionButtons(true);

  try {
    await api("/api/error-action", {
      ...pendingDecision,
      action
    });

    await refresh();

  } catch (error) {
    decisionSubmitting = false;
    decisionButtons(false);
    $("decisionRequestError").textContent = error.message;
  }
}

copyDialog.querySelectorAll("[data-copy-action]")
  .forEach(button => {
    button.onclick = () =>
      submitCopyDecision(button.dataset.copyAction);
  });

$("discardFailedJob").onclick = () => $("newJob").click();

refresh().catch(showError);
setInterval(() => refresh().catch(showError), 1500);

let uploading = false;

$("browsePC").onclick = () => {
  if (!uploading) $("pcFiles").click();
};

$("pcFiles").onchange = async () => {
  const files = Array.from($("pcFiles").files).filter(
    file => file.size > 0 &&
      /\.(jpg|jpeg|png|heic|heif|webp|gif|bmp|tif|tiff|mov|mp4|m4v|3gp|avi|mkv|webm|json)$/i
        .test(file.name)
  );

  if (!files.length) return;

  const size = files.reduce((total, file) => total + file.size, 0);

  if (files.length > 1000 || size > 2 * 1024 ** 3) {
    $("uploadStatus").textContent =
      "Select a smaller folder: limit 1000 files or 2 GiB.";
    $("pcFiles").value = "";
    return;
  }

  if (!confirm(
    `Upload ${files.length} files (${formatBytes(size)}) to server staging?`
  )) {
    $("pcFiles").value = "";
    return;
  }

  let session = null;
  let transferred = 0;

  uploading = true;
  $("browsePC").disabled = true;
  $("scan").disabled = true;
  $("approve").disabled = true;
  $("uploadProgress").hidden = false;
  $("uploadProgress").value = 0;

  try {
    session = await api("/api/upload/start", {
      count: files.length,
      size
    });

    for (const [index, file] of files.entries()) {
      const path = file.webkitRelativePath || file.name;

      $("uploadStatus").textContent =
        `Uploading ${index + 1} of ${files.length}: ${file.name}`;

      const response = await fetch(
        "/api/upload/file?id=" + session.id +
        "&path=" + encodeURIComponent(path),
        {
          method: "POST",
          headers: {"Content-Type": "application/octet-stream"},
          body: file
        }
      );

      const result = await response.json();

      if (!response.ok) throw new Error(result.error);

      transferred += file.size;
      $("uploadProgress").value = transferred / size * 100;
    }

    const result = await api("/api/upload/finish", {
      id: session.id
    });

    session = null;

    $("source").value = result.source;
    $("uploadStatus").textContent =
      "Upload complete. Ready to scan and preview.";

  } catch (error) {
    if (session) {
      await api("/api/upload/cancel", {
        id: session.id
      }).catch(() => {});
    }

    $("uploadStatus").textContent =
      "Upload failed: " + error.message;

  } finally {
    uploading = false;
    $("browsePC").disabled = false;
    $("pcFiles").value = "";
    refresh().catch(showError);
  }
};

let visualPlanId = null;
let globeTiles = [];
let globeGroups = {};
let globeRotation = 0;
let globeFrame = null;
let globeLastFrame = 0;
let globeReplay = null;
let globeGeneration = 0;
let visualLoading = false;
let visualMode = null;
let visualOffset = 0;
let visualNext = 0;
let activeVisualDensity = 0;

function globeDensity() {
  return Number($("globeDensity").value) || 192;
}

try {
  const saved = localStorage.getItem("photoorganiser.visual-density");

  if (["48", "96", "192", "320"].includes(saved)) {
    $("globeDensity").value = saved;
  }
} catch {}

$("globeDensity").onchange = () => {
  try {
    localStorage.setItem(
      "photoorganiser.visual-density",
      $("globeDensity").value
    );
  } catch {}

  visualNext = 0;
  refresh().catch(showError);
};

const reducedMotion = window.matchMedia(
  "(prefers-reduced-motion: reduce)"
).matches;

async function syncVisualization(state) {
  if (["scanning", "planning"].includes(state.status)) {
    if (visualLoading || document.hidden) return;

    $("globeDensity").disabled = false;
    visualLoading = true;

    try {
      const data = await api(
        "/api/live-visualization?limit=" + globeDensity()
      );

      if (data.id) paintLiveGlobe(data);
    } finally {
      visualLoading = false;
    }

    return;
  }

  const valid = [
    "ready", "copying", "awaiting_decision", "complete", "complete_with_errors"
  ].includes(state.status);

  if (!valid) {
    $("visualization").hidden = true;

    if (globeFrame !== null) cancelAnimationFrame(globeFrame);

    globeFrame = null;
    globeReplay = null;
    visualPlanId = null;
    visualMode = null;
    globeGeneration++;

    document.querySelectorAll(".photo-flight")
      .forEach(img => img.remove());

    return;
  }

  const mode = state.status === "ready" ? "preview" : "copy";

  const density = mode === "copy"
    ? (state.visual_limit || 192)
    : globeDensity();

  $("globeDensity").disabled = mode === "copy";

  const changed =
    visualPlanId !== state.plan_id ||
    visualMode !== mode ||
    activeVisualDensity !== density;

  const cycle =
    mode === "preview" &&
    !globeReplay &&
    !reducedMotion &&
    performance.now() >= visualNext;

  if (
    !state.plan_id ||
    visualLoading ||
    document.hidden ||
    (!changed && !cycle)
  ) return;

  visualLoading = true;

  try {
    const offset = changed ? 0 : visualOffset;

    const data = await api(
      "/api/visualization?mode=" + mode +
      "&limit=" + density +
      "&offset=" + offset
    );

    if (data.id !== state.plan_id || !data.items.length) return;

    if (changed || globeTiles.length !== data.items.length) {
      visualPlanId = data.id;
      visualMode = mode;
      activeVisualDensity = density;

      if (mode === "copy") {
        verifiedPlanId = null;
      }

      buildOfflineGlobe(data);

    } else {
      updateRollingTiles(data);
    }

    visualOffset = data.next_offset || 0;
    visualNext = performance.now() + 2500;

    if (mode === "preview") {
      $("visualization").querySelector(".viz-header p").textContent =
        `${globeTiles.length} visible · ${Number(data.total ?? state.summary?.files ?? data.items.length).toLocaleString()} total files`;
    }

  } finally {
    visualLoading = false;
  }
}


function updateRollingTiles(data) {
  const wanted = new Set(data.items.map(item => item.id));
  const existing = new Set(globeTiles.map(tile => tile.id));

  const newcomers = data.items.filter(item => !existing.has(item.id));

  for (const tile of globeTiles) {
    tile.alive = true;

    if (wanted.has(tile.id)) continue;

    const item = newcomers.shift();

    if (!item) continue;

    tile.id = item.id;
    tile.group = item.group;
    tile.img.src = `/api/thumb/${item.id}?plan=${data.id}`;

    if (!reducedMotion) {
      tile.img.animate(
        [{opacity: 0.1}, {opacity: 1}],
        {duration: 500}
      );
    }
  }
}


function buildOfflineGlobe(data) {
  liveScanId = null;
  $("replayGlobe").disabled = false;

  $("visualization").querySelector("h2").textContent =
    "Organization preview";

  $("visualization").querySelector(".viz-header p").textContent =
    "Preview the actual destination folders";

  globeGeneration++;
  document.querySelectorAll(".photo-flight")
    .forEach(img => img.remove());

  $("globeStage").replaceChildren();
  $("globeGroups").replaceChildren();

  globeTiles = [];
  globeGroups = {};

  const golden = Math.PI * (3 - Math.sqrt(5));
  const count = data.items.length;

  for (const [i, item] of data.items.entries()) {
    const y = count === 1 ? 0 : 1 - 2 * i / (count - 1);
    const r = Math.sqrt(1 - y * y);
    const angle = golden * i;

    const img = document.createElement("img");
    img.className = "globe-tile";
    img.alt = "";
    img.src = `/api/thumb/${item.id}?plan=${data.id}`;

    $("globeStage").append(img);

    globeTiles.push({
      img,
      id: item.id,
      group: item.group,
      x: r * Math.cos(angle),
      y,
      z: r * Math.sin(angle),
      alive: true
    });
  }

  for (const [name, count] of Object.entries(data.groups)) {
    const card = document.createElement("div");
    card.className = "globe-group";

    const title = document.createElement("strong");
    title.textContent = name === "_Review" ? "Needs review" : name;

    const caption = document.createElement("small");
    caption.textContent = count.toLocaleString() + " planned files";

    const slot = document.createElement("div");
    slot.className = "globe-slot";

    card.append(title, caption, slot);
    $("globeGroups").append(card);

    globeGroups[name] = slot;
  }

  $("visualization").hidden = false;

  if (globeFrame === null) {
    globeFrame = requestAnimationFrame(drawOfflineGlobe);
  }
}

/* Optimized sphere based on the upstream animation engine */

function drawOfflineGlobe(now) {
  if ($("visualization").hidden) {
    globeFrame = null;
    return;
  }

  const dt = Math.max(0, Math.min(50, now - globeLastFrame));
  globeLastFrame = now;

  if (!reducedMotion) {
    globeRotation += dt * 0.00035;
  }

  const rect = $("globeStage").getBoundingClientRect();
  const cx = rect.width / 2;
  const cy = rect.height / 2;
  const R = Math.min(cx, cy) * 0.78;

  const tilt = reducedMotion
    ? 0.15
    : Math.sin(now / 4000) * 0.35;

  // Calculate rotation only once per frame.
  const ca = Math.cos(globeRotation);
  const sa = Math.sin(globeRotation);
  const cb = Math.cos(tilt);
  const sb = Math.sin(tilt);

  // Prepare a bounded batch of photo flights.
  const batch = [];

  const replayDue = globeReplay && now >= globeReplay.next;
  const copyDue = verifiedQueue.length && now >= verifiedNext;

  if (replayDue || copyDue) {
    let budget = Math.max(
      0,
      Math.min(3, 18 - document.querySelectorAll(".photo-flight").length)
    );

    while (budget > 0) {
      let tile;

      if (replayDue && globeReplay) {
        tile = globeTiles[globeReplay.index++];

        if (!tile) {
          globeReplay = null;
          break;
        }
      } else if (copyDue) {
        tile = verifiedQueue.shift();
      }

      if (!tile) break;

      const target = globeGroups[tile.group];

      if (tile.alive && target) {
        batch.push({
          tile,
          end: target.getBoundingClientRect()
        });
        budget--;
      }
    }

    if (globeReplay) globeReplay.next = now + 30;
    verifiedNext = now + 30;
  }

  // Original Fibonacci-sphere projection.
  for (const t of globeTiles) {
    if (!t.alive) continue;

    const x = t.x * ca + t.z * sa;
    let z = -t.x * sa + t.z * ca;
    const y = t.y * cb - z * sb;

    z = t.y * sb + z * cb;

    const depth = (z + 1) / 2;

    t.s = 0.45 + depth * 0.75;
    t.sx = cx + x * R;
    t.sy = cy + y * R;

    t.img.style.transform =
      `translate3d(${(t.sx - 18).toFixed(1)}px,` +
      `${(t.sy - 18).toFixed(1)}px,0) ` +
      `scale(${t.s.toFixed(3)})`;

    t.img.style.opacity =
      (0.25 + depth * 0.75).toFixed(2);

    const layer = String(Math.round(depth * 100));

    if (t.img.style.zIndex !== layer) {
      t.img.style.zIndex = layer;
    }
  }

  // Animate after calculating positions.
  for (const flight of batch) {
    flyOfflinePhoto(flight.tile, rect, flight.end);
  }

  globeFrame = requestAnimationFrame(drawOfflineGlobe);
}

function flyOfflinePhoto(tile, rect, end) {
  const target = globeGroups[tile.group];

  if (!target || !tile.alive) return;

  rect = rect || $("globeStage").getBoundingClientRect();
  end = end || target.getBoundingClientRect();

  const generation = globeGeneration;

  const size = 36 * (tile.s || 1);
  const sx = rect.left + tile.sx;
  const sy = rect.top + tile.sy;

  const mx = (sx + end.left) / 2
    + (Math.random() - 0.5) * 120;

  const my = (sy + end.top) / 2
    - 60 - Math.random() * 80;

  tile.alive = false;
  tile.img.style.opacity = 0;

  const img = document.createElement("img");

  img.className = "photo-flight";
  img.alt = "";
  img.src = tile.img.src;
  img.style.width = img.style.height = size + "px";

  document.body.append(img);

  const animation = img.animate([
    {
      transform:
        `translate3d(${sx-size/2}px,${sy-size/2}px,0)`
    },
    {
      transform:
        `translate3d(${mx-size/2}px,${my-size/2}px,0) ` +
        `scale(1.2) rotate(${(Math.random()-0.5)*50}deg)`,
      offset: 0.45
    },
    {
      transform:
        `translate3d(${end.left}px,${end.top}px,0) ` +
        `scale(${36/size})`
    }
  ], {
    duration: 650 + Math.random() * 400,
    easing: "cubic-bezier(.55,0,.25,1)"
  });

  animation.onfinish = () => {
    if (generation !== globeGeneration) {
      img.remove();
      return;
    }

    // Reuse the flight image instead of creating another.
    img.className = "";
    img.style.cssText = "";

    target.append(img);

    while (target.children.length > 4) {
      target.firstElementChild.remove();
    }
  };

  animation.oncancel = () => img.remove();
}

$("replayGlobe").onclick = () => {
  globeGeneration++;
  document.querySelectorAll(".photo-flight")
    .forEach(img => img.remove());

  for (const tile of globeTiles) {
    tile.alive = true;
    tile.img.style.opacity = 1;
  }

  for (const slot of Object.values(globeGroups)) {
    slot.replaceChildren();
  }

  if (reducedMotion) {
    for (const tile of globeTiles) {
      const img = document.createElement("img");
      img.src = tile.img.src;
      globeGroups[tile.group].replaceChildren(img);
    }
    return;
  }

  globeReplay = {
    index: 0,
    next: performance.now() + 200
  };
};

let liveScanId = null;

function paintLiveGlobe(data) {
  $("visualization").hidden = false;
  $("replayGlobe").disabled = true;

  $("visualization").querySelector("h2").textContent =
    "Analyzing your photo library";

  $("visualization").querySelector(".viz-header p").textContent =
    "Building previews and reading photo metadata";

  if (liveScanId !== data.id) {
    liveScanId = data.id;
    visualPlanId = null;
    globeReplay = null;
    globeGeneration++;

    globeTiles = [];
    globeGroups = {};

    $("globeStage").replaceChildren();
    $("globeGroups").replaceChildren();

    const card = document.createElement("div");
    card.className = "globe-group";

    const label = document.createElement("strong");
    label.id = "liveScanCount";

    card.append(label);
    $("globeGroups").append(card);
  }

  $("liveScanCount").textContent =
    `${Number(data.done ?? 0).toLocaleString()} of ${data.total || "?"} scanned`;

  const wanted = new Set(data.items);
  const existing = new Set(globeTiles.map(tile => tile.id));

  const newcomers = data.items.filter(id => !existing.has(id));

  for (const tile of globeTiles) {
    if (wanted.has(tile.id)) continue;

    if (!newcomers.length) {
      tile.img.remove();
      tile.alive = false;
      continue;
    }

    const id = newcomers.shift();

    tile.id = id;
    tile.img.src = `/api/live-thumb/${id}?scan=${data.id}`;
  }

  globeTiles = globeTiles.filter(tile => tile.alive);

  for (const id of newcomers) {
    const img = document.createElement("img");

    img.className = "globe-tile";
    img.alt = "";
    img.src = `/api/live-thumb/${id}?scan=${data.id}`;

    $("globeStage").append(img);

    globeTiles.push({
      img,
      id,
      x: 0,
      y: 0,
      z: 0,
      alive: true
    });
  }

  const golden = Math.PI * (3 - Math.sqrt(5));
  const count = globeTiles.length;

  globeTiles.forEach((tile, i) => {
    const y = count === 1 ? 0 : 1 - 2*i/(count-1);
    const r = Math.sqrt(1-y*y);

    tile.x = r * Math.cos(golden*i);
    tile.y = y;
    tile.z = r * Math.sin(golden*i);
  });

  if (globeFrame === null) {
    globeFrame = requestAnimationFrame(drawOfflineGlobe);
  }
}


async function navigateAddress() {
  try {
    await browse($("folderAddress").value);
  } catch (error) {
    $("folderError").textContent = error.message;
  }
}

$("goFolder").onclick = navigateAddress;

$("folderAddress").onkeydown = event => {
  if (event.key === "Enter") {
    event.preventDefault();
    navigateAddress();
  }
};

let verifiedPlanId = null;
let verifiedSeen = new Set();
let verifiedQueue = [];
let verifiedNext = 0;

function syncVerifiedFlights(state) {
  if (state.status === "scanning") {
    verifiedPlanId = null;
    verifiedSeen.clear();
    verifiedQueue = [];
    return;
  }

  if (![
    "copying", "awaiting_decision", "complete", "complete_with_errors"
  ].includes(state.status)) return;
  if (
    !state.plan_id ||
    visualPlanId !== state.plan_id ||
    visualMode !== "copy"
  ) return;

  if (verifiedPlanId !== state.plan_id) {
    verifiedPlanId = state.plan_id;
    verifiedSeen = new Set();
    verifiedQueue = [];
    globeReplay = null;
    globeGeneration++;

    document.querySelectorAll(".photo-flight")
      .forEach(img => img.remove());

    for (const tile of globeTiles) {
      tile.alive = true;
      tile.img.style.opacity = 1;
    }

    for (const slot of Object.values(globeGroups)) {
      slot.replaceChildren();
    }
  }

  for (const id of state.verified_sample_ids || []) {
    if (verifiedSeen.has(id)) continue;

    verifiedSeen.add(id);

    const tile = globeTiles.find(t => t.id === id);

    if (tile) {
      if (reducedMotion) {
        tile.alive = false;
        tile.img.style.opacity = 0;

        const image = document.createElement("img");
        image.src = tile.img.src;

        const slot = globeGroups[tile.group];

        if (slot) {
          slot.append(image);

          while (slot.children.length > 4) {
            slot.firstElementChild.remove();
          }
        }
      } else {
        verifiedQueue.push(tile);
      }
    }
  }

  $("visualization").querySelector("h2").textContent =
    state.status === "complete"
      ? "Organization complete"
      : state.status === "complete_with_errors"
        ? "Completed with file errors"
        : state.status === "awaiting_decision"
          ? "Awaiting your decision"
          : "Organizing your photo library";

  $("visualization").querySelector(".viz-header p").textContent =
    `${Math.max(0, (state.done || 0) - (state.failed || 0))} verified ` +
    `of ${state.total || 0} files · ${state.failed || 0} failed`;

  $("replayGlobe").disabled =
    ["copying", "awaiting_decision"].includes(state.status)
    || verifiedQueue.length > 0;
}

let pipelineLastPhase = -1;

function renderPipeline(state) {
  const phase = {
    idle: -1,
    scanning: 0,
    planning: 1,
    ready: 2,
    copying: 3,
    awaiting_decision: 3,
    complete_with_errors: 3,
    complete: 4
  };

  let current = phase[state.status] ?? pipelineLastPhase;

  if (state.status !== "error") {
    pipelineLastPhase = current;
  }

  const steps = $("pipeline").querySelectorAll("li");

  steps.forEach((step, index) => {
    const caption = step.querySelector("small");

    if (index < current) {
      step.dataset.status = "done";
      caption.textContent = "Completed";

    } else if (index === current) {
      step.dataset.status =
        ["error", "complete_with_errors"].includes(state.status)
          ? "error" : "active";

      if (state.status === "error") {
        caption.textContent = "Stopped";
      } else if (state.status === "awaiting_decision") {
        caption.textContent = "Awaiting file decision";
      } else if (state.status === "complete_with_errors") {
        caption.textContent = `Completed with ${state.failed || 0} errors`;
      } else if (state.status === "ready") {
        caption.textContent = "Awaiting approval";
      } else if (state.total &&
          ["scanning", "copying"].includes(state.status)) {
        caption.textContent =
          `${state.done} / ${state.total} files`;
      } else {
        caption.textContent = "Processing";
      }

    } else {
      step.dataset.status = "waiting";
      caption.textContent = "Waiting";
    }
  });
}

/* Personal dashboard appearance preferences */

(() => {
  const storageKey = "photoorganiser.appearance.v1";

  const defaults = {
    title: "PhotoOrganiser",
    theme: "cyber"
  };

  const themes = new Set([
    "cyber", "aurora", "synthwave", "midnight"
  ]);

  const dialog = document.getElementById("settingsDialog");
  const titleInput = document.getElementById("settingTitle");
  const themeInput = document.getElementById("settingTheme");
  const error = document.getElementById("settingsError");

  function validate(value) {
    return {
      title: typeof value?.title === "string"
        ? value.title.trim().slice(0, 60) || defaults.title
        : defaults.title,
      theme: themes.has(value?.theme)
        ? value.theme
        : defaults.theme
    };
  }

  let preferences = { ...defaults };

  try {
    preferences = validate(
      JSON.parse(localStorage.getItem(storageKey) || "{}")
    );
  } catch {
    // Invalid or unavailable storage must not stop the app.
  }

  function applyAppearance(value) {
    document.getElementById("brandTitle").textContent =
      value.title;

    document.title = value.title;

    document.documentElement.dataset.palette =
      value.theme;
  }

  function populateSettings(value) {
    titleInput.value = value.title;
    themeInput.value = value.theme;
    error.textContent = "";
  }

  applyAppearance(preferences);

  document.getElementById("openSettings").onclick = () => {
    populateSettings(preferences);
    dialog.showModal();
  };

  themeInput.onchange = () => {
    document.documentElement.dataset.palette =
      themeInput.value;
  };

  document.getElementById("closeSettings").onclick = () => {
    dialog.close();
  };

  document.getElementById("resetSettings").onclick = () => {
    populateSettings(defaults);
    document.documentElement.dataset.palette = defaults.theme;
  };

  dialog.addEventListener("close", () => {
    applyAppearance(preferences);
  });

  document.getElementById("settingsForm")
    .addEventListener("submit", event => {
      event.preventDefault();

      const next = validate({
        title: titleInput.value,
        theme: themeInput.value
      });

      try {
        localStorage.setItem(storageKey, JSON.stringify(next));
      } catch {
        error.textContent =
          "Unable to save browser preferences.";
        return;
      }

      preferences = next;
      applyAppearance(preferences);
      dialog.close();
    });
})();



/* Installation-specific default destination */
api("/api/state").then(state => {
  const field = document.getElementById("destination");
  if (state.default_destination && !field.value) {
    field.value = state.default_destination;
    field.placeholder = state.default_destination;
  }
}).catch(() => {});
