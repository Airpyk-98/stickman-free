import { initializeApp } from "https://www.gstatic.com/firebasejs/11.6.0/firebase-app.js";
import {
  getAuth,
  GoogleAuthProvider,
  signInWithPopup,
  signOut,
  onAuthStateChanged,
} from "https://www.gstatic.com/firebasejs/11.6.0/firebase-auth.js";
import {
  getFirestore,
  doc,
  setDoc,
  deleteDoc,
  collection,
  query,
  where,
  orderBy,
  onSnapshot,
} from "https://www.gstatic.com/firebasejs/11.6.0/firebase-firestore.js";

// ============================================================================
// Firebase Configuration (Stickman Free)
// ============================================================================
const FIREBASE_CONFIG = /*__FIREBASE_CONFIG__*/ {
  apiKey: "",
  authDomain: "stickman-free.firebaseapp.com",
  projectId: "stickman-free",
  storageBucket: "stickman-free.firebasestorage.app",
  messagingSenderId: "",
  appId: "",
};

const DEFAULT_GH_REPO = "Airpyk-98/stickman-free";

const app = initializeApp(FIREBASE_CONFIG);
const auth = getAuth(app);
const db = getFirestore(app);
const googleProvider = new GoogleAuthProvider();

// ============================================================================
// App State
// ============================================================================
const state = {
  user: null,
  activeTab: "studio",
  durationMinutes: 1,
  aspectRatio: "16:9",
  config: {
    nvidia_api_key: "",
    selected_model: "",
    github_repo: DEFAULT_GH_REPO,
    github_pat: "",
  },
  modelsCache: {
    status: "idle",
    models: [],
    error: null,
  },
  draftSelectedModel: "",
  jobs: [],
  selectedJobId: null,
  unsubs: [],
};

// ============================================================================
// DOM Helpers
// ============================================================================
const $ = (id) => document.getElementById(id);

let toastTimer = null;
function showToast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 2800);
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function makeJobId() {
  const rand = Math.random().toString(36).slice(2, 8);
  return `sf_${Date.now()}_${rand}`;
}

function switchTab(tabName) {
  state.activeTab = tabName;
  const titles = { studio: "Studio", logs: "Logs", settings: "Settings" };
  $("nav-screen-title").textContent = titles[tabName] || "Studio";

  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
  document.querySelectorAll(".tab-item").forEach((b) => {
    const on = b.dataset.tab === tabName;
    b.classList.toggle("active", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
  });
}

// ============================================================================
// GitHub Actions Workflow Dispatch Bridge
// ============================================================================
async function triggerGitHubWorkflow(workflowFile, inputs) {
  const repo = (state.config.github_repo || DEFAULT_GH_REPO).trim();
  const pat = (state.config.github_pat || "").trim();
  if (!pat) {
    throw new Error("Missing GitHub Workflow Token in Settings.");
  }
  const url = `https://api.github.com/repos/${repo}/actions/workflows/${workflowFile}/dispatches`;
  const resp = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${pat}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ ref: "main", inputs }),
  });
  if (!resp.ok) {
    const body = await resp.text().catch(() => "");
    throw new Error(`GitHub Actions dispatch failed (${resp.status}): ${body.slice(0, 180)}`);
  }
}

// ============================================================================
// Firestore Realtime Listeners (Cross-Device Sync)
// ============================================================================
function clearListeners() {
  state.unsubs.forEach((fn) => {
    try { fn(); } catch {}
  });
  state.unsubs = [];
}

function attachListeners(uid) {
  clearListeners();

  // 1. User settings (NVIDIA NIM key, selected model, GitHub Actions token)
  const cfgRef = doc(db, "users", uid, "settings", "config");
  state.unsubs.push(
    onSnapshot(cfgRef, (snap) => {
      const data = snap.exists() ? snap.data() : {};
      state.config = {
        nvidia_api_key: data.nvidia_api_key || "",
        selected_model: data.selected_model || "",
        github_repo: data.github_repo || DEFAULT_GH_REPO,
        github_pat: data.github_pat || "",
      };
      if (!state.draftSelectedModel) {
        state.draftSelectedModel = state.config.selected_model;
      }
      renderSettingsUI();
      renderStudioReadiness();
    })
  );

  // 2. Cached NVIDIA NIM Models List
  const cacheRef = doc(db, "users", uid, "settings", "models_cache");
  state.unsubs.push(
    onSnapshot(cacheRef, (snap) => {
      const data = snap.exists() ? snap.data() : {};
      state.modelsCache = {
        status: data.status || "idle",
        models: Array.isArray(data.models) ? data.models : [],
        error: data.error || null,
        updated_at: data.updated_at || null,
      };
      renderModelsUI();
    })
  );

  // 3. User's Stickman Video Jobs (Live Progress, Logs & Completed Library)
  const jobsQ = query(
    collection(db, "automations"),
    where("uid", "==", uid),
    orderBy("created_at", "desc")
  );
  state.unsubs.push(
    onSnapshot(
      jobsQ,
      (snap) => {
        state.jobs = snap.docs.map((d) => ({ id: d.id, ...d.data() }));
        if (!state.selectedJobId && state.jobs.length > 0) {
          state.selectedJobId = state.jobs[0].id;
        } else if (state.selectedJobId && !state.jobs.some((j) => j.id === state.selectedJobId)) {
          state.selectedJobId = state.jobs[0]?.id || null;
        }
        renderJobsUI();
      },
      (err) => {
        console.error("Jobs listener error:", err);
      }
    )
  );
}

// ============================================================================
// UI Renderers
// ============================================================================
function renderStudioReadiness() {
  const hasKey = !!state.config.nvidia_api_key;
  const hasModel = !!state.config.selected_model;
  const hasPat = !!state.config.github_pat;

  $("studio-model-label").textContent = hasModel ? state.config.selected_model : "Not selected";

  const banner = $("setup-banner");
  if (hasKey && hasModel && hasPat) {
    banner.classList.add("hidden");
  } else {
    banner.classList.remove("hidden");
    const missing = [];
    if (!hasKey) missing.push("NVIDIA NIM key");
    if (!hasModel) missing.push("AI model");
    if (!hasPat) missing.push("GitHub server token");
    $("setup-banner-title").textContent = "Setup required before rendering";
    $("setup-banner-text").textContent = `Missing: ${missing.join(", ")}. Configure once in Settings — syncs across all devices.`;
  }
}

function renderSettingsUI() {
  if (document.activeElement !== $("input-nvidia-key")) {
    $("input-nvidia-key").value = state.config.nvidia_api_key;
  }
  if (document.activeElement !== $("input-gh-repo")) {
    $("input-gh-repo").value = state.config.github_repo || DEFAULT_GH_REPO;
  }
  if (document.activeElement !== $("input-gh-pat")) {
    $("input-gh-pat").value = state.config.github_pat;
  }
  $("bridge-status").textContent = state.config.github_pat
    ? `${state.config.github_repo || DEFAULT_GH_REPO} · Connected`
    : "Token needed";
}

function renderModelsUI() {
  const { status, models, error } = state.modelsCache;
  const loadBtn = $("btn-load-models");
  const isLoading = status === "loading";
  loadBtn.disabled = isLoading;
  loadBtn.querySelector(".btn-spinner").classList.toggle("hidden", !isLoading);
  loadBtn.querySelector(".btn-label").textContent = isLoading
    ? "Loading models from NVIDIA NIM..."
    : "Save Key & Load Available Models";

  const statusEl = $("models-status");
  if (status === "loading") {
    statusEl.textContent = "GitHub Actions is querying NVIDIA NIM /v1/models (~15 seconds)...";
  } else if (status === "error") {
    statusEl.textContent = `Error: ${error || "Failed to load models."}`;
  } else if (status === "ready") {
    statusEl.textContent = `Loaded ${models.length} models from NVIDIA NIM. Saved in cloud.`;
  } else {
    statusEl.textContent = "Tap above after entering your key to load all models available on your account.";
  }

  $("models-count").textContent = `${models.length} loaded`;

  const term = ($("input-model-search").value || "").trim().toLowerCase();
  const filtered = term
    ? models.filter((m) => m.id.toLowerCase().includes(term) || (m.owned_by || "").toLowerCase().includes(term))
    : models;

  const listEl = $("models-list");
  if (filtered.length === 0) {
    listEl.innerHTML = `<div class="models-empty">${
      models.length === 0
        ? "Save your NVIDIA NIM key and tap Load Available Models."
        : "No models match your search."
    }</div>`;
  } else {
    const current = state.draftSelectedModel || state.config.selected_model;
    listEl.innerHTML = filtered
      .map((m) => {
        const selected = m.id === current;
        const badge = m.recommended ? " · Recommended" : "";
        return `
          <button type="button" class="model-option ${selected ? "selected" : ""}" data-model-id="${escapeHtml(m.id)}" role="radio" aria-checked="${selected}">
            <span class="model-option-info">
              <span class="model-id">${escapeHtml(m.id)}</span>
              <span class="model-owner">${escapeHtml(m.owned_by || "nvidia")}${badge}</span>
            </span>
            <svg class="model-check" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <polyline points="4 10.5 8 14.5 16 6.5"/>
            </svg>
          </button>`;
      })
      .join("");
  }

  const saveBtn = $("btn-save-model");
  saveBtn.disabled = !state.draftSelectedModel;
  saveBtn.textContent =
    state.draftSelectedModel && state.draftSelectedModel === state.config.selected_model
      ? `Saved: ${state.draftSelectedModel}`
      : state.draftSelectedModel
      ? `Save Model: ${state.draftSelectedModel}`
      : "Save Selected Model";
}

function renderJobsUI() {
  const activeJob = state.jobs.find((j) => j.status === "running" || j.status === "queued");
  const completedJobs = state.jobs.filter((j) => j.status === "completed" && j.asset_url);

  // Tab indicator dot
  $("logs-tab-dot").classList.toggle("hidden", !activeJob);

  // Active banner in Studio
  const activeCard = $("active-job-card");
  if (activeJob) {
    activeCard.classList.remove("hidden");
    const pct = Number(activeJob.progress || 0);
    $("active-job-title").textContent = activeJob.title || "Stickman Explainer";
    $("active-job-pct").textContent = `${pct}%`;
    $("active-job-bar").style.width = `${pct}%`;
    $("active-job-milestone").textContent = activeJob.current_milestone || "Running on GitHub Actions...";
  } else {
    activeCard.classList.add("hidden");
  }

  // Completed Library in Studio
  $("library-count").textContent = `${completedJobs.length} ${completedJobs.length === 1 ? "video" : "videos"}`;
  $("library-empty").classList.toggle("hidden", completedJobs.length > 0);
  const libEl = $("library-list");
  libEl.innerHTML = completedJobs
    .map((job) => {
      const isPortrait = job.aspect_ratio === "9:16";
      const durText = job.actual_duration_seconds
        ? `${Math.round(job.actual_duration_seconds)}s`
        : `${job.duration_minutes || 1}m`;
      return `
        <article class="video-card">
          <video class="video-player ${isPortrait ? "portrait" : ""}" controls playsinline preload="metadata" ${
        job.poster_url ? `poster="${escapeHtml(job.poster_url)}"` : ""
      } src="${escapeHtml(job.asset_url)}"></video>
          <div class="video-card-body">
            <h3 class="video-card-title">${escapeHtml(job.title)}</h3>
            <p class="video-card-meta">${escapeHtml(durText)} · ${escapeHtml(job.aspect_ratio || "16:9")} · ${escapeHtml(job.model || "NVIDIA NIM")}</p>
            <div class="video-card-actions">
              <button type="button" class="btn-secondary-sm btn-copy-url" data-url="${escapeHtml(job.asset_url)}">Copy Video URL</button>
              <a class="btn-ghost-sm" href="${escapeHtml(job.asset_url)}" target="_blank" rel="noopener noreferrer">Download MP4</a>
            </div>
          </div>
        </article>`;
    })
    .join("");

  // Logs Tab
  const hasJobs = state.jobs.length > 0;
  $("logs-empty").classList.toggle("hidden", hasJobs);
  $("logs-content").classList.toggle("hidden", !hasJobs);
  if (!hasJobs) return;

  const chipsEl = $("job-chips");
  chipsEl.innerHTML = state.jobs
    .slice(0, 15)
    .map((j) => {
      const active = j.id === state.selectedJobId;
      return `<button type="button" class="job-chip ${active ? "active" : ""}" data-job-id="${escapeHtml(j.id)}">${escapeHtml(j.title || j.id)}</button>`;
    })
    .join("");

  const sel = state.jobs.find((j) => j.id === state.selectedJobId) || state.jobs[0];
  if (!sel) return;

  const pct = Number(sel.progress || 0);
  const st = sel.status || "queued";
  $("log-job-title").textContent = sel.title || "Untitled";
  $("log-job-meta").textContent = `${sel.duration_minutes || 1} min · ${sel.aspect_ratio || "16:9"} · ${sel.model || "NVIDIA NIM"}`;

  const badge = $("log-status-badge");
  badge.textContent = st;
  badge.className = `status-badge ${st}`;

  $("log-progress-bar").style.width = `${pct}%`;
  $("log-progress-pct").textContent = `${pct}%`;
  $("log-milestone").textContent = sel.current_milestone || "Queued...";

  const isRunning = st === "running" || st === "queued";
  $("btn-log-cancel").classList.toggle("hidden", !isRunning);
  $("btn-log-copy").classList.toggle("hidden", !sel.asset_url);
  $("btn-log-open").classList.toggle("hidden", !sel.asset_url);
  if (sel.asset_url) $("btn-log-open").href = sel.asset_url;
  $("btn-log-delete").classList.toggle("hidden", isRunning);

  // Embedded Video Preview in Logs when completed
  const vidWrap = $("log-video-wrap");
  const vidPlayer = $("log-video-player");
  if (sel.status === "completed" && sel.asset_url) {
    vidWrap.classList.remove("hidden");
    if (vidPlayer.src !== sel.asset_url) {
      vidPlayer.src = sel.asset_url;
      if (sel.poster_url) vidPlayer.poster = sel.poster_url;
      vidPlayer.classList.toggle("portrait", sel.aspect_ratio === "9:16");
    }
  } else {
    vidWrap.classList.add("hidden");
  }

  // Live Console
  const logs = Array.isArray(sel.logs) ? sel.logs : [];
  $("log-line-count").textContent = `${logs.length} ${logs.length === 1 ? "event" : "events"}`;
  const box = $("console-box");
  box.innerHTML = logs.length
    ? logs.map((ln) => `<div class="console-line">${escapeHtml(ln)}</div>`).join("")
    : `<div class="console-line" style="color:#8E8E93">Waiting for GitHub Actions runner output...</div>`;
  box.scrollTop = box.scrollHeight;

  // Script Preview
  const spWrap = $("script-preview-wrap");
  if (sel.script_preview) {
    spWrap.classList.remove("hidden");
    $("script-preview").textContent = sel.script_preview;
  } else {
    spWrap.classList.add("hidden");
  }
}

// ============================================================================
// Actions
// ============================================================================
async function cancelJob(jobId) {
  if (!jobId) return;
  try {
    await setDoc(
      doc(db, "automations", jobId),
      {
        cancel_requested: true,
        status: "cancelled",
        current_milestone: "Cancellation requested by user...",
        updated_at: new Date().toISOString(),
      },
      { merge: true }
    );
    showToast("Cancel signal sent");
  } catch (err) {
    showToast(`Cancel failed: ${err.message}`);
  }
}

async function copyUrl(url) {
  try {
    await navigator.clipboard.writeText(url);
    showToast("Video URL copied");
  } catch {
    showToast("Copy failed — tap Download MP4");
  }
}

// ============================================================================
// Event Bindings
// ============================================================================
$("btn-google-signin").addEventListener("click", async () => {
  $("auth-error").classList.add("hidden");
  try {
    await signInWithPopup(auth, googleProvider);
  } catch (err) {
    $("auth-error").textContent = err.message || "Google Sign-In failed.";
    $("auth-error").classList.remove("hidden");
  }
});

$("btn-signout").addEventListener("click", async () => {
  clearListeners();
  await signOut(auth);
  showToast("Signed out");
});

$("btn-user-pill").addEventListener("click", () => switchTab("settings"));
$("btn-go-settings").addEventListener("click", () => switchTab("settings"));
$("btn-model-shortcut").addEventListener("click", () => switchTab("settings"));

document.querySelectorAll(".tab-item").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

// Duration segmented control
document.querySelectorAll("[data-dur]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("[data-dur]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const val = btn.dataset.dur;
    if (val === "custom") {
      $("custom-dur-wrap").classList.remove("hidden");
      state.durationMinutes = parseFloat($("input-custom-dur").value) || 1.5;
    } else {
      $("custom-dur-wrap").classList.add("hidden");
      state.durationMinutes = parseFloat(val);
    }
    const words = Math.round(state.durationMinutes * 130);
    $("duration-word-hint").textContent = `~${words} words · ${state.durationMinutes} min`;
  });
});

$("input-custom-dur").addEventListener("input", () => {
  const v = Math.max(0.5, Math.min(10, parseFloat($("input-custom-dur").value) || 1));
  state.durationMinutes = v;
  $("duration-word-hint").textContent = `~${Math.round(v * 130)} words · ${v} min`;
});

// Aspect segmented control
document.querySelectorAll("[data-aspect]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("[data-aspect]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.aspectRatio = btn.dataset.aspect;
  });
});

// Secret visibility toggles
$("btn-toggle-nvidia").addEventListener("click", () => {
  const el = $("input-nvidia-key");
  el.type = el.type === "password" ? "text" : "password";
});
$("btn-toggle-gh").addEventListener("click", () => {
  const el = $("input-gh-pat");
  el.type = el.type === "password" ? "text" : "password";
});

// Save NVIDIA key & Load Models via GitHub Actions
$("btn-load-models").addEventListener("click", async () => {
  if (!state.user) return;
  const key = $("input-nvidia-key").value.trim();
  const pat = ($("input-gh-pat").value || state.config.github_pat).trim();
  const repo = ($("input-gh-repo").value || state.config.github_repo || DEFAULT_GH_REPO).trim();

  if (!key) {
    showToast("Enter your NVIDIA NIM API key first");
    $("input-nvidia-key").focus();
    return;
  }
  try {
    await setDoc(
      doc(db, "users", state.user.uid, "settings", "config"),
      {
        nvidia_api_key: key,
        github_repo: repo,
        ...(pat ? { github_pat: pat } : {}),
        updated_at: new Date().toISOString(),
      },
      { merge: true }
    );
    state.config.nvidia_api_key = key;
    if (pat) state.config.github_pat = pat;
    state.config.github_repo = repo;

    if (!pat) {
      showToast("Key saved! Add GitHub Token below to load models.");
      $("input-gh-pat").focus();
      return;
    }

    await setDoc(
      doc(db, "users", state.user.uid, "settings", "models_cache"),
      { status: "loading", error: null, updated_at: new Date().toISOString() },
      { merge: true }
    );
    await triggerGitHubWorkflow("fetch-models.yml", { uid: state.user.uid });
    showToast("Loading models from NVIDIA NIM...");
  } catch (err) {
    showToast(err.message);
  }
});

// Model Search & Pick
$("input-model-search").addEventListener("input", () => renderModelsUI());

$("models-list").addEventListener("click", (e) => {
  const opt = e.target.closest(".model-option");
  if (!opt) return;
  state.draftSelectedModel = opt.dataset.modelId;
  renderModelsUI();
});

$("btn-save-model").addEventListener("click", async () => {
  if (!state.user || !state.draftSelectedModel) return;
  try {
    await setDoc(
      doc(db, "users", state.user.uid, "settings", "config"),
      {
        selected_model: state.draftSelectedModel,
        updated_at: new Date().toISOString(),
      },
      { merge: true }
    );
    showToast("Default model saved");
  } catch (err) {
    showToast(`Save failed: ${err.message}`);
  }
});

// Save GitHub Bridge Config
$("btn-save-bridge").addEventListener("click", async () => {
  if (!state.user) return;
  const repo = ($("input-gh-repo").value || DEFAULT_GH_REPO).trim();
  const pat = $("input-gh-pat").value.trim();
  if (!pat) {
    showToast("Paste your GitHub Workflow Token");
    return;
  }
  try {
    await setDoc(
      doc(db, "users", state.user.uid, "settings", "config"),
      {
        github_repo: repo,
        github_pat: pat,
        updated_at: new Date().toISOString(),
      },
      { merge: true }
    );
    showToast("GitHub Actions server saved");
  } catch (err) {
    showToast(`Save failed: ${err.message}`);
  }
});

// Start Video Generation Job
$("studio-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.user) return;
  const errEl = $("studio-error");
  errEl.classList.add("hidden");

  const title = $("input-title").value.trim();
  if (!title) {
    errEl.textContent = "Enter a video title to start.";
    errEl.classList.remove("hidden");
    $("input-title").focus();
    return;
  }
  if (!state.config.nvidia_api_key || !state.config.selected_model || !state.config.github_pat) {
    errEl.textContent = "Finish saving your NVIDIA NIM key, model, and GitHub token in Settings first.";
    errEl.classList.remove("hidden");
    switchTab("settings");
    return;
  }

  const btn = $("btn-generate");
  btn.disabled = true;
  btn.querySelector(".btn-spinner").classList.remove("hidden");
  btn.querySelector(".btn-label").textContent = "Dispatching to GitHub Actions...";

  const jobId = makeJobId();
  const now = new Date().toISOString();
  try {
    await setDoc(doc(db, "automations", jobId), {
      uid: state.user.uid,
      title,
      duration_minutes: Number(state.durationMinutes) || 1,
      aspect_ratio: state.aspectRatio,
      voice: $("select-voice").value || "af_heart",
      model: state.config.selected_model,
      fps: 30,
      status: "queued",
      progress: 0,
      current_milestone: "Queued — starting GitHub Actions render node...",
      logs: [`[${now.slice(11, 19)}] Job created for "${title}" (${state.durationMinutes}m)`],
      cancel_requested: false,
      asset_url: null,
      poster_url: null,
      srt_url: null,
      asset_type: "video",
      created_at: now,
      updated_at: now,
    });

    await triggerGitHubWorkflow("generate-video.yml", { job_id: jobId });
    state.selectedJobId = jobId;
    $("input-title").value = "";
    showToast("Render started on GitHub Actions");
    switchTab("logs");
  } catch (err) {
    errEl.textContent = err.message || "Failed to trigger GitHub Actions.";
    errEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.querySelector(".btn-spinner").classList.add("hidden");
    btn.querySelector(".btn-label").textContent = "Generate Stickman Video";
  }
});

// Active Job & Log Tab Buttons
$("btn-open-logs").addEventListener("click", () => {
  const active = state.jobs.find((j) => j.status === "running" || j.status === "queued");
  if (active) state.selectedJobId = active.id;
  renderJobsUI();
  switchTab("logs");
});

$("btn-cancel-active").addEventListener("click", () => {
  const active = state.jobs.find((j) => j.status === "running" || j.status === "queued");
  if (active) cancelJob(active.id);
});

$("job-chips").addEventListener("click", (e) => {
  const chip = e.target.closest(".job-chip");
  if (!chip) return;
  state.selectedJobId = chip.dataset.jobId;
  renderJobsUI();
});

$("btn-log-cancel").addEventListener("click", () => cancelJob(state.selectedJobId));
$("btn-log-copy").addEventListener("click", () => {
  const sel = state.jobs.find((j) => j.id === state.selectedJobId);
  if (sel?.asset_url) copyUrl(sel.asset_url);
});
$("btn-log-delete").addEventListener("click", async () => {
  if (!state.selectedJobId) return;
  try {
    await deleteDoc(doc(db, "automations", state.selectedJobId));
    showToast("Job deleted");
  } catch (err) {
    showToast(`Delete failed: ${err.message}`);
  }
});

$("library-list").addEventListener("click", (e) => {
  const btn = e.target.closest(".btn-copy-url");
  if (btn) copyUrl(btn.dataset.url);
});

// ============================================================================
// Firebase Auth State Observer
// ============================================================================
onAuthStateChanged(auth, (user) => {
  state.user = user || null;
  if (user) {
    $("auth-view").classList.add("hidden");
    $("main-shell").classList.remove("hidden");

    const name = user.displayName || "Creator";
    const initials = name
      .split(/\s+/)
      .map((s) => s[0])
      .join("")
      .slice(0, 2)
      .toUpperCase();
    $("user-initials").textContent = initials || "SF";
    $("settings-name").textContent = name;
    $("settings-email").textContent = user.email || "";

    if (user.photoURL) {
      $("user-avatar").src = user.photoURL;
      $("user-avatar").classList.add("loaded");
      $("user-initials").classList.add("hidden");
      $("settings-avatar").src = user.photoURL;
    } else {
      $("user-avatar").classList.remove("loaded");
      $("user-initials").classList.remove("hidden");
    }

    attachListeners(user.uid);
  } else {
    clearListeners();
    $("main-shell").classList.add("hidden");
    $("auth-view").classList.remove("hidden");
  }
});
