/**
 * SLR Web Application — Frontend Logic
 * Manages stage navigation, API calls, file uploads, progress streaming,
 * and result rendering.
 */

(function () {
  "use strict";

  // ═══════════════════════════════════════════════════════════════════════
  // State
  // ═══════════════════════════════════════════════════════════════════════
  const S = {
    providers: {},
    defaults: {},
    info: {},
    models: {},
    config: {
      provider: "",
      api_key: "",
      model: "",
      base_url: "",
    },
    refFilePath: "",
    refFileName: "",
    refCount: 0,
    pdfFolder: "",
    pdfCount: 0,
    workspace: null,
    workspaceExports: [],
reviewSummary: null,
    lastQueueMeta: null,
    lastImportSummary: null,
    exclusionReasons: [],
    pollingInterval: null,
    eventSource: null,
    refState: { page: 1, perPage: 50, q: "" },
    refTotal: 0,
    refFilteredTotal: 0,
    recentWorkspaces: [],
    fieldSpecs: [],
    fieldSpecsConfirmed: false,
    fieldSpecsRevision: 0,
    extractionResults: [],
  };

  // ═══════════════════════════════════════════════════════════════════════
  // Helpers
  // ═══════════════════════════════════════════════════════════════════════
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => document.querySelectorAll(sel);

  function t(key, fallback, vars) {
    if (globalThis.SLR_I18N) return globalThis.SLR_I18N.t(key, fallback, vars);
    return fallback.replace(/\{(\w+)\}/g, (match, name) => vars && Object.hasOwn(vars, name) ? String(vars[name]) : match);
  }

  function translationVars(vars) {
    return vars ? `data-i18n-vars="${escHtml(JSON.stringify(vars))}"` : "";
  }

  function localized(key, fallback, vars) {
    return `<span data-i18n="${key}"${vars ? ` ${translationVars(vars)}` : ""}>${escHtml(t(key, fallback, vars))}</span>`;
  }

  function setLocalizedText(el, key, fallback, vars) {
    if (el.dataset) {
      el.dataset.i18n = key;
      if (vars) el.dataset.i18nVars = JSON.stringify(vars);
      else delete el.dataset.i18nVars;
    }
    el.textContent = t(key, fallback, vars);
  }

  function showToast(message, type = "info") {
    const container = $("#toastContainer");
    if (!container) return;
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    
    // Icons based on type
    let icon = "";
    if (type === "success") icon = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 6L9 17l-5-5"/></svg>`;
    else if (type === "error") icon = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>`;
    else icon = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>`;

    toast.innerHTML = `${icon} <span>${escHtml(message)}</span>`;
    container.appendChild(toast);

    setTimeout(() => {
      toast.classList.add("fade-out");
      toast.addEventListener("animationend", () => toast.remove());
    }, 4000);
  }

  function setButtonLoading(btn, isLoading, key = "loading", fallback = "Loading...") {
    if (!btn) return;
    if (isLoading) {
      if (!btn.dataset.i18nBusy) btn.dataset.originalText = btn.innerHTML;
      btn.dataset.i18nBusy = "true";
      btn.disabled = true;
      btn.innerHTML = `<span class="spinner"></span> ${localized(key, fallback)}`;
    } else {
      btn.disabled = false;
      if (btn.dataset.i18nBusy) {
        btn.innerHTML = btn.dataset.originalText;
        delete btn.dataset.originalText;
        delete btn.dataset.i18nBusy;
        globalThis.SLR_I18N?.applyTranslations(btn);
      }
    }
  }

  async function api(path, opts = {}) {
    const defaults = { headers: { "Content-Type": "application/json" } };
    if (opts.body && typeof opts.body === "object" && !(opts.body instanceof FormData)) {
      opts.body = JSON.stringify(opts.body);
    }
    if (opts.body instanceof FormData) {
      delete defaults.headers["Content-Type"];
    }
    const resp = await fetch(path, { ...defaults, ...opts });
    if (!resp.ok && resp.headers.get("content-type")?.includes("json")) {
      const err = await resp.json();
      throw new Error(err.error || `HTTP ${resp.status}`);
    }
    return resp;
  }

  function formatNumber(n) {
    if (n === undefined || n === null) return "—";
    return Number(n).toLocaleString();
  }

  const REVIEW_STATUS_LABELS = {
    pending: ["pending", "Pending"],
    suggested: ["suggested", "Suggested"],
    included: ["included", "Included"],
    excluded: ["excluded", "Excluded"],
    maybe: ["maybe", "Maybe"],
    failed: ["failed", "Failed"],
  };

  function statusLabel(value) {
    if (Object.hasOwn(REVIEW_STATUS_LABELS, value)) return t(...REVIEW_STATUS_LABELS[value]);
    return value || t("allStatuses", "All statuses");
  }

  function stageLabel(stage) {
    return stage === "full_text" ? t("fullText", "Full text") : t("titleAbstract", "Title/abstract");
  }

  const ORIGIN_LABELS = {
    imported_reference: ["importedReferences", "Imported references"],
    pdf_only: ["pdfOnly", "PDF-only records"],
    manual: ["manualRecords", "Manual records"],
  };

  function originLabel(origin) {
    if (Object.hasOwn(ORIGIN_LABELS, origin)) return t(...ORIGIN_LABELS[origin]);
    return origin || t("allOrigins", "All origins");
  }

  function decisionClass(decision) {
    const d = (decision || "").toLowerCase();
    if (d.includes("include")) return "include";
    if (d.includes("exclude")) return "exclude";
    if (d.includes("maybe")) return "maybe";
    if (d.includes("flag") || d.includes("human")) return "flag";
    if (d.includes("error") || d.includes("fail")) return "error";
    return "";
  }

  const DECISION_LABELS = {
    "Likely Include": ["likelyInclude", "Likely Include"],
    "Likely Exclude": ["likelyExclude", "Likely Exclude"],
    "Flag for Review": ["flagReview", "Flag for Review"],
    "Flag for Human Review": ["flagHuman", "Flag for Human Review"],
    "Error": ["error", "Error"],
    "Include": ["includeAction", "Include"],
    "Exclude": ["excludeAction", "Exclude"],
    "Maybe": ["maybe", "Maybe"],
    "include": ["includeDecision", "include"],
    "exclude": ["excludeDecision", "exclude"],
    "maybe": ["maybeDecision", "maybe"],
    "failed": ["failedDecision", "failed"],
    "included": ["includedDecision", "included"],
    "excluded": ["excludedDecision", "excluded"],
  };

  function decisionBadge(decision) {
    const cls = decisionClass(decision);
    const label = Object.hasOwn(DECISION_LABELS, decision) ? localized(...DECISION_LABELS[decision]) : escHtml(decision || "—");
    return `<span class="decision-badge ${cls}">${label}</span>`;
  }

  function escHtml(s) {
    const d = document.createElement("div");
    d.textContent = s || "";
    return d.innerHTML.replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function logLine(key, fallback, vars) {
    const log = $("#processLog");
    if (!log) return;
    const time = new Date().toLocaleTimeString();
    log.innerHTML += `<div class="log-line"><span class="log-time">${time}</span>${localized(key, fallback, vars)}</div>`;
    log.scrollTop = log.scrollHeight;
  }

  // ═══════════════════════════════════════════════════════════════════════
  // Workspace shell
  // ═══════════════════════════════════════════════════════════════════════
function updateWorkspaceUI(payload) {
    const isOpen = !!(payload && payload.is_open && payload.workspace);
    const previousWorkspaceId = S.workspace?.workspace_id;
    S.workspace = isOpen ? payload.workspace : null;
    if (previousWorkspaceId !== S.workspace?.workspace_id) renderExtractionResults([]);

    const nameEl = $("#workspaceName");
    const metaEl = $("#workspaceMeta");
    const modeEl = $("#workspaceModePill");
    const titleEl = $("#workspaceReviewTitle");
    const closeBtn = $("#closeWorkspaceBtn");
    if (!nameEl || !metaEl || !closeBtn) return;

    if (!isOpen) {
      if (modeEl) setLocalizedText(modeEl, "legacyModeActive", "Legacy Mode - one-off run");
      setLocalizedText(nameEl, "noWorkspace", "No workspace open");
      setLocalizedText(metaEl, "legacyModeActiveNote", "Not saved as a persistent review project");
      if (titleEl) setLocalizedText(titleEl, "noReviewTitle", "Review title: not saved");
      closeBtn.disabled = true;
      const reviewCard = $("#workspaceReviewCard");
      if (reviewCard) reviewCard.style.display = "none";
      const exportCard = $("#workspaceExportCard");
      if (exportCard) exportCard.style.display = "none";
      const onboarding = $("#workspaceOnboarding");
      if (onboarding) onboarding.style.display = "";
      const progress = $("#workspaceProgressPanel");
      if (progress) progress.style.display = "none";
      hideStartForms();
      return;
    }

    const counts = payload.workspace.counts || {};
    if (modeEl) setLocalizedText(modeEl, "workspaceModeActive", "Workspace Mode - saved locally");
    if (payload.workspace.name) setLocalizedText(nameEl, "", payload.workspace.name);
    else setLocalizedText(nameEl, "workspace", "Workspace");
    setLocalizedText(metaEl, "workspaceCounts", "Saved locally on this computer | {records} active records | {pdfs} PDFs", {
      records: formatNumber(counts.active_unique_records || counts.records || 0),
      pdfs: formatNumber(counts.pdfs || 0),
    });
    if (titleEl) {
      const title = payload.workspace.review_title || payload.workspace.name;
      if (title) setLocalizedText(titleEl, "workspaceReviewTitle", "Review title: {title}", { title });
      else setLocalizedText(titleEl, "untitledWorkspaceTitle", "Review title: Workspace");
    }
    closeBtn.disabled = false;
    S.pdfFolder = payload.workspace.pdf_folder || "workspace:pdfs";
    const onboarding = $("#workspaceOnboarding");
    if (onboarding) onboarding.style.display = "none";
    const exportCard = $("#workspaceExportCard");
    if (exportCard) exportCard.style.display = "block";
    renderWorkspaceProgress();
  }

  function hideStartForms() {
    const form = $("#newWorkspaceForm");
    if (form) form.style.display = "none";
  }

  function renderWorkspaceProgress() {
    const panel = $("#workspaceProgressPanel");
    const grid = $("#workspaceProgressGrid");
    const empty = $("#workspaceProgressEmptyStates");
    if (!panel || !grid) return;
    if (!S.workspace) {
      panel.style.display = "none";
      return;
    }

    const counts = S.workspace.counts || {};
    const origins = counts.records_by_origin || {};
    const activeOrigins = counts.active_records_by_origin || origins;
    const statusCounts = (S.reviewSummary && S.reviewSummary.by_status) || counts.review_items_by_status || {};
    const aiCount = (S.reviewSummary && S.reviewSummary.ai_suggestion_count) ?? counts.ai_suggestions ?? 0;
    const humanCount = (S.reviewSummary && S.reviewSummary.human_decision_count) ?? counts.human_decisions ?? 0;
    const rawImported = counts.raw_imported_records ?? origins.imported_reference ?? 0;
    const activeUnique = counts.active_unique_records ?? counts.records ?? 0;
    const activeImported = activeOrigins.imported_reference ?? origins.imported_reference ?? 0;
    const duplicateRecords = counts.duplicate_records ?? counts.duplicate_source_records ?? 0;
    const items = [
      [t("workspace", "Workspace"), t("workspaceOpenedState", "Created/opened")],
      [t("sourcesImported", "Sources imported"), counts.sources || 0],
      [t("parsedRows", "Parsed reference rows"), rawImported],
      [t("activeImported", "Active unique imported refs"), activeImported],
      [t("duplicatesHidden", "Duplicate records hidden"), duplicateRecords],
      [t("pdfOnly", "PDF-only records"), activeOrigins.pdf_only || 0],
      [t("manualRecords", "Manual records"), activeOrigins.manual || 0],
      [t("totalWorkspaceRecords", "Total workspace records"), counts.records || 0],
      [t("pdfsUploaded", "PDFs uploaded"), counts.pdfs || 0],
      [t("reviewItems", "Review items"), counts.review_items || 0],
      [t("aiSuggestions", "AI suggestions"), aiCount],
      [t("humanDecisions", "Human decisions"), humanCount],
      [t("pendingItems", "Pending review items"), statusCounts.pending || 0],
      [t("progressDecisions", "Included / Excluded / Maybe"), `${formatNumber(statusCounts.included || 0)} / ${formatNumber(statusCounts.excluded || 0)} / ${formatNumber(statusCounts.maybe || 0)}`],
    ];

    grid.innerHTML = items.map(([label, value]) => `
      <div class="workspace-progress-stat">
        <span class="workspace-progress-label">${escHtml(label)}</span>
        <span class="workspace-progress-value">${escHtml(String(typeof value === "number" ? formatNumber(value) : value))}</span>
      </div>
    `).join("");
    if (empty) {
      const messages = [];
      if (!rawImported) messages.push(t("noReferencesYet", "No references imported yet."));
      if (!(counts.pdfs || 0)) messages.push(t("noPdfsYet", "No PDFs uploaded yet."));
      if (!aiCount) messages.push(t("noSuggestionsYet", "No AI suggestions yet. Run screening to generate suggestions."));
      if (!humanCount) messages.push(t("noHumanDecisionsYet", "No human decisions yet. Review suggested items to finalize decisions."));
      empty.innerHTML = messages.map((message) => `<span>${escHtml(message)}</span>`).join("");
    }
    panel.style.display = "block";
  }

async function refreshRecentWorkspaces() {
    const select = $("#workspaceRecentSelect");
    if (select) select.innerHTML = `<option value="">${t("recent", "Recent")}</option>`;
    let recent = [];
    try {
      const resp = await api("/api/workspaces/recent");
      const data = await resp.json();
      recent = data.recent || [];
      S.recentWorkspaces = recent;
      if (select) {
        select.innerHTML = `<option value="">${t("recent", "Recent")}</option>` + recent.map((item) =>
          `<option value="${escHtml(item.workspace_id)}">${escHtml(item.name)}</option>`
        ).join("");
      }
    } catch (e) {
      S.recentWorkspaces = [];
    }
    renderRecentWorkspaceCards(recent);
  }

  function renderRecentWorkspaceCards(recent) {
    const wrap = $("#recentWorkspaceCards");
    if (!wrap) return;
    if (!recent || !recent.length) {
      wrap.innerHTML = `<div class="recent-workspace-empty">${localized("noRecentWorkspaces", "No recent workspaces on this computer yet. Create a new one above.")}</div>`;
      return;
    }
    wrap.innerHTML = recent.map((item) => {
      const title = item.review_title || item.name;
      const reviewType = item.review_type ? reviewTypeLabel(item.review_type) : "";
      const opened = item.last_opened_at ? formatDateShort(item.last_opened_at) : "";
      return `
        <button class="recent-workspace-card" type="button" data-workspace-id="${escHtml(item.workspace_id)}" data-i18n-title="openRecentWorkspace" title="${escHtml(t("openRecentWorkspace", "Open this workspace"))}">
          <span class="recent-workspace-title">${title ? escHtml(title) : localized("untitledReview", "Untitled review")}</span>
          ${item.review_title && item.name ? `<span class="recent-workspace-name">${escHtml(item.name)}</span>` : ""}
          <span class="recent-workspace-tags">
            ${reviewType ? `<span class="origin-badge">${reviewType}</span>` : ""}
            <span class="origin-badge">${localized("localOnly", "Local only")}</span>
          </span>
          ${opened ? `<span class="recent-workspace-opened">${localized("lastOpened", "Last opened: {date}", { date: opened })}</span>` : ""}
        </button>
      `;
    }).join("");
  }

  function reviewTypeLabel(value) {
    switch (value) {
      case "systematic_review": return localized("systematicReview", "Systematic review");
      case "scoping_review": return localized("scopingReview", "Scoping review");
      case "other": return localized("otherReview", "Other");
      default: return escHtml(value);
    }
  }

  function formatDateShort(iso) {
    if (!iso) return "";
    try {
      const d = new Date(iso.endsWith("Z") ? iso : iso + "Z");
      if (isNaN(d.getTime())) return iso;
      return d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
    } catch (e) {
      return iso;
    }
  }

  async function refreshWorkspaceState() {
    try {
      const resp = await api("/api/workspaces/current");
      const data = await resp.json();
      updateWorkspaceUI(data);
      await refreshRecentWorkspaces();
      if (data.is_open) {
        await refreshRefTable();
        await refreshPdfList();
        await loadReviewQueue();
        await loadWorkspaceExportsSummary();
      }
    } catch (e) {
      updateWorkspaceUI({ is_open: false, workspace: null });
    }
  }

function initWorkspace() {
    const createBtn = $("#createWorkspaceBtn");
    const openBtn = $("#openWorkspaceBtn");
    const closeBtn = $("#closeWorkspaceBtn");
    const startNew = $("#startNewWorkspaceBtn");
    const startOpen = $("#startOpenWorkspaceBtn");
    const continueLegacy = $("#continueLegacyBtn");
    const onboardingFocus = $("#workspaceOnboardingFocusBtn");

    if (onboardingFocus) {
      onboardingFocus.addEventListener("click", () => {
        showNewWorkspaceForm();
      });
    }

    if (startNew) {
      startNew.addEventListener("click", () => {
        showNewWorkspaceForm();
      });
    }

    if (startOpen) {
      startOpen.addEventListener("click", async () => {
        const open = $("#openWorkspaceArea");
        if (!open) return;
        open.style.display = "block";
        await refreshRecentWorkspaces();
        open.scrollIntoView({ behavior: "smooth", block: "start" });
        const form = $("#newWorkspaceForm");
        if (form) form.style.display = "none";
      });
    }

    if (continueLegacy) {
      continueLegacy.addEventListener("click", () => {
        const configureTab = document.querySelector('.stage-tab[data-stage="configure"]');
        if (configureTab) configureTab.click();
        $("#stage-configure")?.scrollIntoView({ behavior: "smooth", block: "start" });
        showToast(t("legacyContinueToast", "Continuing in Legacy Mode. This is a one-off run, not a persistent review project."), "info");
      });
    }

    function showNewWorkspaceForm() {
      const form = $("#newWorkspaceForm");
      if (!form) return;
      form.style.display = "block";
      form.scrollIntoView({ behavior: "smooth", block: "start" });
      const titleInput = $("#reviewTitleInput");
      if (titleInput) titleInput.focus();
    }

    const cardsWrap = $("#recentWorkspaceCards");
    if (cardsWrap) {
      cardsWrap.addEventListener("click", (e) => {
        const card = e.target.closest("[data-workspace-id]");
        if (!card) return;
        openWorkspaceById(card.dataset.workspaceId, card);
      });
    }

    if (createBtn) {
      createBtn.addEventListener("click", async () => {
        const reviewTitle = ($("#reviewTitleInput")?.value || "").trim();
        const reviewType = ($("#reviewTypeSelect")?.value || "").trim() || undefined;
        const reviewQuestion = ($("#reviewQuestionInput")?.value || "").trim() || undefined;
        const reviewerName = ($("#reviewerNameInput")?.value || "").trim() || undefined;
        const path = ($("#workspacePathInput")?.value || "").trim() || undefined;
        const name = ($("#workspaceNameInput")?.value || "").trim() || undefined;
        if (!path && !reviewTitle && !name) {
          showToast(t("titleRequired", "Enter a review title to create a workspace."), "error");
          $("#reviewTitleInput")?.focus();
          return;
        }
        setButtonLoading(createBtn, true, "creating", "Creating...");
        try {
          const resp = await api("/api/workspaces/create", {
            method: "POST",
            body: {
              path,
              name,
              review_title: reviewTitle || undefined,
              review_type: reviewType,
              review_question: reviewQuestion,
              reviewer_name: reviewerName,
            },
          });
          const data = await resp.json();
          if (data.error) throw new Error(data.error);
          updateWorkspaceUI(data);
          await refreshRecentWorkspaces();
          const configureTab = document.querySelector('.stage-tab[data-stage="configure"]');
          if (configureTab) configureTab.click();
          showToast(t("workspaceCreated", "Workspace created."), "success");
        } catch (e) {
          showToast(t("workspaceCreateFailure", "Workspace create failed: {message}", { message: e.message }), "error");
        }
        setButtonLoading(createBtn, false);
      });
    }

    if (openBtn) {
      openBtn.addEventListener("click", async () => {
        const manualPath = ($("#openWorkspacePathInput")?.value || "").trim();
        if (!manualPath) {
          showToast(t("pickRecentWorkspace", "Pick a recent workspace above, or enter a folder path in the advanced section."), "error");
          return;
        }
        setButtonLoading(openBtn, true, "opening", "Opening...");
        try {
          const resp = await api("/api/workspaces/open", {
            method: "POST",
            body: { path: manualPath },
          });
          const data = await resp.json();
          if (data.error) throw new Error(data.error);
          await afterWorkspaceOpened(data);
        } catch (e) {
          showToast(t("workspaceOpenFailure", "Workspace open failed: {message}", { message: e.message }), "error");
        }
        setButtonLoading(openBtn, false);
      });
    }

    openWorkspaceById = async (workspaceId, card) => {
      if (!workspaceId) return;
      if (card) setButtonLoading(card, true, "opening", "Opening...");
      let data = null;
      try {
        const resp = await api("/api/workspaces/open", {
          method: "POST",
          body: { workspace_id: workspaceId },
        });
        data = await resp.json();
        if (data.error) throw new Error(data.error);
        await afterWorkspaceOpened(data);
      } catch (e) {
        showToast(t("workspaceOpenFailure", "Workspace open failed: {message}", { message: e.message }), "error");
        if (data && data.error && /not found|does not exist/i.test(data.error || "")) {
          // Offer to drop from recent list if it no longer exists
          readonlyDropRecent(workspaceId, t("workspaceMissing", "This workspace no longer exists on this computer."));
        }
      }
      if (card) setButtonLoading(card, false);
    };

    if (closeBtn) {
      closeBtn.addEventListener("click", async () => {
        try {
          const resp = await api("/api/workspaces/close", { method: "POST" });
          const data = await resp.json();
          updateWorkspaceUI(data);
          S.refFilePath = "";
          S.refFileName = "";
          S.refCount = 0;
          S.pdfFolder = "";
          S.pdfCount = 0;
          S.reviewSummary = null;
          S.workspaceExports = [];
          S.lastQueueMeta = null;
          S.lastImportSummary = null;
          S.refState = { page: 1, perPage: 50, q: "" };
          S.refTotal = 0;
          S.refFilteredTotal = 0;
          $("#refTableCard").style.display = "none";
          $("#pdfListCard").style.display = "none";
          const reviewCard = $("#workspaceReviewCard");
          if (reviewCard) reviewCard.style.display = "none";
          const exportCard = $("#workspaceExportCard");
          if (exportCard) exportCard.style.display = "none";
          renderImportSummary(null);
          $("#parseStats").innerHTML = "";
          setLocalizedText($("#pdfUploadStatus"), "", "");
          $("#parseBtn").disabled = true;
          $("#dedupBtn").disabled = true;
          const startScreenBtn = $("#startScreenBtn");
          if (startScreenBtn) startScreenBtn.disabled = true;
          $("#startProcessBtn").disabled = true;
          showToast(t("workspaceClosed", "Workspace closed"), "info");
        } catch (e) {
          showToast(t("workspaceCloseFailure", "Workspace close failed: {message}", { message: e.message }), "error");
        }
      });
    }
  }

  let openWorkspaceById = null;

  async function afterWorkspaceOpened(data) {
    updateWorkspaceUI(data);
    await refreshRecentWorkspaces();
    await refreshRefTable();
    await refreshPdfList();
    await loadReviewQueue();
    await loadWorkspaceExportsSummary();
    showToast(t("workspaceOpened", "Workspace opened."), "success");
  }

  async function readonlyDropRecent(workspaceId, message) {
    // Best-effort: reload recent list so the card disappears if the backend
    // already pruned it. The backend keeps recent paths local-only and never
    // exposes absolute paths, so we do not delete files here.
    await refreshRecentWorkspaces();
    showToast(message, "info");
  }

  // ═══════════════════════════════════════════════════════════════════════
  // Stage navigation
  // ═══════════════════════════════════════════════════════════════════════
  function initStages() {
    $$(".stage-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        const stage = tab.dataset.stage;
        $$(".stage-tab").forEach((t) => t.classList.remove("active"));
        tab.classList.add("active");
        $$(".stage").forEach((s) => s.classList.remove("active"));
        $(`#stage-${stage}`).classList.add("active");
        if (stage === "results") loadResults();
      });
    });
  }

  // ═══════════════════════════════════════════════════════════════════════
  // Provider configuration (Stage 1)
  // ═══════════════════════════════════════════════════════════════════════
  async function loadProviders() {
    try {
      const resp = await api("/api/providers");
      const data = await resp.json();
      S.providers = data.providers || [];
      S.defaults = data.defaults || {};
      S.info = data.info || {};
      S.models = data.models || {};

      const sel = $("#providerSelect");
      sel.innerHTML = S.providers.map((p) => `<option value="${p}">${p}</option>`).join("");

      sel.addEventListener("change", onProviderChange);
      onProviderChange();
      renderProviderList();
    } catch (e) {
      console.error("Failed to load providers:", e);
    }
  }

  // Returns the effective model: custom input wins over dropdown
  function getActiveModel() {
    const custom = ($("#customModelInput").value || "").trim();
    return custom || $("#modelSelect").value;
  }

  // Sync visual state when custom model input changes
  function updateCustomModelUI() {
    const custom = ($("#customModelInput").value || "").trim();
    const modelSel = $("#modelSelect");
    const clearBtn = $("#customModelClear");
    const hint = $("#customModelHint");

    if (custom) {
      modelSel.classList.add("model-overridden");
      clearBtn.style.display = "block";
      // Show active badge if not already there
      let badge = $("#customModelBadge");
      if (!badge) {
        badge = document.createElement("div");
        badge.id = "customModelBadge";
        badge.className = "custom-model-active-badge";
        hint.insertAdjacentElement("afterend", badge);
      }
      setLocalizedText(badge, "activeCustomModel", "↳ Using: {model}", { model: custom });
    } else {
      modelSel.classList.remove("model-overridden");
      clearBtn.style.display = "none";
      const badge = $("#customModelBadge");
      if (badge) badge.remove();
    }
    S.config.model = getActiveModel();
  }

  function onProviderChange() {
    const p = $("#providerSelect").value;
    S.config.provider = p;

    const modelSel = $("#modelSelect");
    const models = S.models[p] || [];
    const defaultModel = S.defaults[p] || models[0] || "";
    modelSel.innerHTML = models.map((m) =>
      `<option value="${m}" ${m === defaultModel ? "selected" : ""}>${m}</option>`
    ).join("");

    // Clear custom model when switching providers so old custom doesn't carry over
    $("#customModelInput").value = "";
    updateCustomModelUI();
    S.config.model = getActiveModel();

    const info = S.info[p] || {};
    const needsUrl = !!info.show_base_url;
    $("#baseUrlGroup").style.display = needsUrl ? "block" : "none";
    if (needsUrl && !$("#baseUrlInput").value) {
      $("#baseUrlInput").value = info.base_url || "";
    } else if (!needsUrl) {
      $("#baseUrlInput").value = "";
    }

    const privacyLabels = {
      local_only: ["localOnly", "Local only"],
      direct_cloud: ["directCloud", "Direct cloud provider"],
      router_third_party: ["routerThirdParty", "Router / third party"],
      custom_endpoint: ["customEndpoint", "Custom endpoint"],
    };
    const infoHtml = [];
    if (info.privacy_label) {
      infoHtml.push(`<p class="privacy-label privacy-${info.privacy_level}">${Object.hasOwn(privacyLabels, info.privacy_level) ? localized(...privacyLabels[info.privacy_level]) : escHtml(info.privacy_label)}</p>`);
    }
    if (info.privacy_note) {
      infoHtml.push(`<p class="privacy-note">${info.privacy_note === "Paper text is sent through OpenRouter before reaching the selected model provider." ? localized("openRouterPrivacy", "Paper text is sent through OpenRouter before reaching the selected model provider.") : escHtml(info.privacy_note)}</p>`);
    }
    if (info.website && info.website !== "Custom") {
      infoHtml.push(`<p>${localized("providerWebsite", "Website:")} <a href="${info.website}" target="_blank" rel="noopener">${info.website}</a></p>`);
    }
    if (info.requires_api_key === false) {
      infoHtml.push(`<p style="color:var(--accept)">${localized("noApiKey", "No API key required.")}</p>`);
    }
    if (info.free_tier === true) {
      infoHtml.push(`<p style="color:var(--accept)">${localized("freeTier", "Free tier available.")}</p>`);
    }
    if (info.model_id_guidance && info.model_id_guidance.latest_alias_warning) {
      infoHtml.push(`<p class="privacy-note">${info.model_id_guidance.latest_alias_warning === "Latest aliases are convenient but reduce reproducibility." ? localized("modelAliasWarning", "Latest aliases are convenient but reduce reproducibility.") : escHtml(info.model_id_guidance.latest_alias_warning)}</p>`);
    }
    $("#providerInfo").innerHTML = infoHtml.join("") || `<p class="info-muted">${localized("providerSelectDetails", "Select a provider to see details.")}</p>`;
  }

  function renderProviderList() {
    const el = $("#providerQuickList");
    el.innerHTML = S.providers.map((p) => {
      const info = S.info[p] || {};
      let badge = "paid";
      let label = localized("paid", "Paid");
      if (info.free_tier === true) { badge = "free"; label = localized("free", "Free"); }
      else if (info.free_tier === "Varies") { badge = "trial"; label = localized("varies", "Varies"); }
      return `<div class="provider-quick-item">
        <span class="pqi-name">${p}</span>
        <span class="pqi-badge ${badge}">${label}</span>
      </div>`;
    }).join("");
  }

  function initConfigHandlers() {
    // Toggle password visibility
    $("#toggleKeyBtn").addEventListener("click", () => {
      const inp = $("#apiKeyInput");
      inp.type = inp.type === "password" ? "text" : "password";
    });

    // Model dropdown change
    $("#modelSelect").addEventListener("change", () => {
      S.config.model = getActiveModel();
    });

    // Custom model input
    $("#customModelInput").addEventListener("input", updateCustomModelUI);
    $("#customModelInput").addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        $("#customModelInput").value = "";
        updateCustomModelUI();
      }
    });

    // Clear button
    $("#customModelClear").addEventListener("click", () => {
      $("#customModelInput").value = "";
      updateCustomModelUI();
      $("#customModelInput").focus();
    });

    // Test connection
    $("#testConnBtn").addEventListener("click", async () => {
      const btn = $("#testConnBtn");
      const res = $("#testResult");
      const dot = $("#statusDot");
      const txt = $("#statusText");

      S.config.api_key = $("#apiKeyInput").value;
      S.config.base_url = $("#baseUrlInput").value;
      S.config.model = getActiveModel();
      S.config.provider = $("#providerSelect").value;

      setButtonLoading(btn, true, "testing", "Testing...");
      setLocalizedText(res, "", "");
      res.className = "test-result";
      dot.className = "status-dot testing";
      setLocalizedText(txt, "testing", "Testing...");

      try {
        const resp = await api("/api/provider/test", {
          method: "POST",
          body: {
            provider: S.config.provider,
            api_key: S.config.api_key,
            model: S.config.model,
            base_url: S.config.base_url || undefined,
          },
        });
        const data = await resp.json();
        if (data.success) {
          const tokenCount = /^Tokens used: (\d+)$/.exec(data.message)?.[1];
          if (tokenCount !== undefined) {
            setLocalizedText(res, "connectedTokens", "Connected — Tokens used: {count}", { count: tokenCount });
          } else {
            setLocalizedText(res, "connectedResult", "Connected — {message}", { message: data.message });
          }
          res.className = "test-result success";
          dot.className = "status-dot connected";
          setLocalizedText(txt, "connectedModel", "{provider} / {model}", { provider: S.config.provider, model: S.config.model });
          showToast(t("connectionOk", "Connection successful"), "success");
        } else {
          if (data.message === "Empty response") {
            setLocalizedText(res, "connectionEmpty", "Failed — Empty response");
          } else {
            setLocalizedText(res, "connectionFailedMessage", "Failed — {message}", { message: data.message });
          }
          res.className = "test-result error";
          dot.className = "status-dot error";
          setLocalizedText(txt, "connectionFailed", "Connection failed");
          showToast(t("connectionFailed", "Connection failed"), "error");
        }
      } catch (e) {
        setLocalizedText(res, "errorMessage", "Error: {message}", { message: e.message });
        res.className = "test-result error";
        dot.className = "status-dot error";
        setLocalizedText(txt, "error", "Error");
        showToast(t("testConnectionError", "Error testing connection: {message}", { message: e.message }), "error");
      }
      setButtonLoading(btn, false);
    });
  }

  // ═══════════════════════════════════════════════════════════════════════
  // Reference upload (Stage 2)
  // ═══════════════════════════════════════════════════════════════════════
  function initRefUpload() {
    const zone = $("#refUploadZone");
    const input = $("#refFileInput");

    zone.addEventListener("click", () => input.click());
    zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("dragover"); });
    zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
    zone.addEventListener("drop", (e) => {
      e.preventDefault();
      zone.classList.remove("dragover");
      if (e.dataTransfer.files.length) {
        input.files = e.dataTransfer.files;
        uploadRefFile(e.dataTransfer.files[0]);
      }
    });
    input.addEventListener("change", () => {
      if (input.files.length) uploadRefFile(input.files[0]);
    });
  }

  async function uploadRefFile(file) {
    const status = $("#refUploadStatus");
    setLocalizedText(status, "uploadingReference", "Uploading {file}...", { file: file.name });

    const fd = new FormData();
    fd.append("file", file);
    try {
      const resp = await api("/api/references/upload", { method: "POST", body: fd });
      const data = await resp.json();
      if (data.error) {
        setLocalizedText(status, "errorMessage", "Error: {message}", { message: data.error });
        showToast(data.error, "error");
        return;
      }
      S.refFilePath = data.path;
      S.refFileName = data.original_filename || data.filename || file.name;
      setLocalizedText(status, "referenceUploadedDetails", "Uploaded: {file} ({size} KB)", { file: data.original_filename || data.filename || file.name, size: (data.size / 1024).toFixed(1) });
      showToast(t("referenceUploaded", "Reference file uploaded"), "success");
      $("#parseBtn").disabled = false;
    } catch (e) {
      setLocalizedText(status, "uploadFailure", "Upload failed: {message}", { message: e.message });
      showToast(t("uploadFailed", "Upload failed"), "error");
    }
  }

  function renderImportSummary(summary) {
    const panel = $("#importSummaryPanel");
    if (!panel) return;
    if (!summary) {
      panel.style.display = "none";
      panel.innerHTML = "";
      return;
    }

    const workspaceCounts = (S.workspace && S.workspace.counts) || {};
    const origins = workspaceCounts.records_by_origin || {};
    const activeOrigins = workspaceCounts.active_records_by_origin || origins;
    const parsedRows = summary.parsedRows ?? summary.recordsImported ?? workspaceCounts.raw_imported_records ?? 0;
    const savedRecords = summary.savedWorkspaceRecords ?? workspaceCounts.records ?? summary.recordsImported ?? 0;
    const activeUnique = summary.activeUniqueRecords ?? workspaceCounts.active_unique_records ?? activeOrigins.imported_reference ?? summary.kept ?? parsedRows;
    const duplicates = summary.duplicateRecords ?? summary.duplicates ?? workspaceCounts.duplicate_records ?? 0;
    const doiDuplicates = summary.doiDuplicates ?? 0;
    const fuzzyDuplicates = summary.fuzzyDuplicates ?? 0;
    const sourceCountText = S.workspace
      ? formatNumber(workspaceCounts.sources || summary.sourceCount || 0)
      : localized("legacyImport", "Not persisted in legacy mode");
    const nextAction = summary.dedupRun
      ? localized("afterDedup", "Next suggested action: start screening the deduplicated records.")
      : localized("beforeDedup", "Next suggested action: run deduplication, then start screening.");
    const mainCopy = summary.dedupRun
      ? localized("importDedupCopy", "Parsed {rows} reference rows. Saved {records} active unique records after deduplication. {duplicates} duplicate records remain stored for audit/provenance but are hidden from active screening.", { rows: formatNumber(parsedRows), records: formatNumber(activeUnique), duplicates: formatNumber(duplicates) })
      : localized("importParseCopy", "Parsed {rows} reference rows. Saved {records} workspace records. Run deduplication before screening if this file came from multiple databases.", { rows: formatNumber(parsedRows), records: formatNumber(savedRecords) });

    panel.innerHTML = `
      <div class="import-summary-main">
        <div>
          <h4>${localized("importSummary", "Import summary")}</h4>
          <p>${summary.filename ? escHtml(summary.filename) : localized("referenceFile", "Reference file")} ${localized("parsedSuccessfully", "parsed successfully.")} ${mainCopy}</p>
        </div>
        <div class="import-summary-actions">
          <button class="btn btn-sm btn-secondary" type="button" data-import-action="records">${localized("viewImported", "View imported records")}</button>
          <button class="btn btn-sm btn-secondary" type="button" data-import-action="duplicates" ${summary.dedupRun && duplicates ? "" : "disabled"}>${localized("viewDuplicates", "View duplicates")}</button>
          <button class="btn btn-sm btn-primary" type="button" data-import-action="screen">${localized("startScreening", "Start screening")}</button>
        </div>
      </div>
      <div class="import-summary-grid">
        <span><strong>${summary.filename ? escHtml(summary.filename) : localized("referenceFile", "Reference file")}</strong> ${localized("importedFile", "imported file")}</span>
        <span><strong>${formatNumber(parsedRows)}</strong> ${localized("importRows", "parsed rows")}</span>
        <span><strong>${formatNumber(savedRecords)}</strong> ${localized("importSaved", "saved workspace records")}</span>
        <span><strong>${formatNumber(activeUnique)}</strong> ${localized("importActive", "active unique records")}</span>
        <span><strong>${formatNumber(duplicates)}</strong> ${localized("importDuplicatesHidden", "duplicate records hidden")}</span>
        <span><strong>${formatNumber(doiDuplicates)}</strong> ${localized("importDoiDupes", "DOI duplicates")}</span>
        <span><strong>${formatNumber(fuzzyDuplicates)}</strong> ${localized("importFuzzyDupes", "fuzzy-title duplicates")}</span>
        <span><strong>${sourceCountText}</strong> ${localized("sourceCountLabel", "sources imported")}</span>
      </div>
      <p class="import-summary-next">${nextAction}</p>
    `;
    panel.style.display = "block";
  }

  function initImportSummaryActions() {
    const panel = $("#importSummaryPanel");
    if (!panel) return;
    panel.addEventListener("click", (e) => {
      const button = e.target.closest("[data-import-action]");
      if (!button) return;
      const action = button.dataset.importAction;
      if (action === "records") {
        $("#refTableCard")?.scrollIntoView({ behavior: "smooth", block: "start" });
      } else if (action === "duplicates") {
        showToast(t("duplicateDetails", "Duplicate details are summarized in the deduplication counts for now."), "info");
      } else if (action === "screen") {
        $("#screenCriteria")?.focus();
        $("#startScreenBtn")?.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    });
  }

  function initRefActions() {
    // Parse
    $("#parseBtn").addEventListener("click", async () => {
      const btn = $("#parseBtn");
      const stats = $("#parseStats");
      setButtonLoading(btn, true, "parsing", "Parsing...");
      stats.innerHTML = "";
      try {
        const resp = await api("/api/references/parse", {
          method: "POST",
          body: { path: S.refFilePath },
        });
        const data = await resp.json();
        if (data.error) throw new Error(data.error);
        S.refCount = data.count;
        const workspaceCounts = data.workspace && data.workspace.summary ? data.workspace.summary.counts || {} : {};
        S.lastImportSummary = {
          filename: S.refFileName,
          recordsImported: data.count,
          parsedRows: data.count,
          savedWorkspaceRecords: data.workspace ? data.workspace.record_count : data.count,
          activeUniqueRecords: workspaceCounts.active_unique_records ?? data.count,
          duplicateRecords: workspaceCounts.duplicate_records ?? 0,
          sourceCount: workspaceCounts.sources || 0,
          dedupRun: false,
        };
stats.innerHTML = `<span class="stat-chip">${localized("parsedCount", "{count} records found", { count: data.count })}</span>`;
        $("#dedupBtn").disabled = false;
        $("#startScreenBtn").disabled = false;
        S.refState = { page: 1, perPage: S.refState.perPage || 50, q: "" };
        const search = $("#refSearchInput");
        if (search) search.value = "";
        await refreshRefTable();
        if (data.workspace && data.workspace.summary) {
          updateWorkspaceUI({ is_open: true, workspace: data.workspace.summary });
          await loadReviewQueue();
        }
        renderImportSummary(S.lastImportSummary);
        showToast(t("parsedToast", "Successfully parsed {count} references", { count: data.count }), "success");
      } catch (e) {
        stats.innerHTML = `<span style="color:var(--reject)">${escHtml(e.message)}</span>`;
        showToast(t("parseFailure", "Parse failed: {message}", { message: e.message }), "error");
      }
      setButtonLoading(btn, false);
    });

    // Deduplicate
    $("#dedupBtn").addEventListener("click", async () => {
      const btn = $("#dedupBtn");
      const stats = $("#parseStats");
      setButtonLoading(btn, true, "deduplicating", "Deduplicating...");
      try {
        const resp = await api("/api/references/deduplicate", {
          method: "POST",
          body: { threshold: 90 },
        });
        const data = await resp.json();
        if (data.error) throw new Error(data.error);
        const s = data.stats;
        const workspaceCounts = data.workspace && data.workspace.summary ? data.workspace.summary.counts || {} : {};
        S.refCount = data.remaining;
        if (data.workspace && data.workspace.summary) {
          updateWorkspaceUI({ is_open: true, workspace: data.workspace.summary });
        }
        S.lastImportSummary = {
          ...(S.lastImportSummary || { filename: S.refFileName, recordsImported: s.total_before }),
          recordsImported: s.total_before,
          parsedRows: workspaceCounts.raw_imported_records ?? s.total_before,
          savedWorkspaceRecords: workspaceCounts.records ?? s.total_before,
          activeUniqueRecords: workspaceCounts.active_unique_records ?? s.total_after,
          duplicateRecords: workspaceCounts.duplicate_records ?? (s.removed_doi + s.removed_fuzzy),
          duplicates: s.removed_doi + s.removed_fuzzy,
          doiDuplicates: s.removed_doi,
          fuzzyDuplicates: s.removed_fuzzy,
          kept: s.total_after,
          sourceCount: workspaceCounts.sources || 0,
          dedupRun: true,
        };
        stats.innerHTML = `
          <span class="stat-chip">${localized("dedupImported", "{count} imported", { count: s.total_before })}</span>
          <span class="stat-chip exclude">${localized("dedupDuplicates", "{count} duplicates", { count: s.removed_doi + s.removed_fuzzy })}</span>
          <span class="stat-chip include">${localized("dedupUnique", "{count} unique", { count: s.total_after })}</span>
        `;
renderImportSummary(S.lastImportSummary);
        showToast(t("dedupToast", "Removed {count} duplicates", { count: s.removed_doi + s.removed_fuzzy }), "success");
        S.refState.page = 1;
        await refreshRefTable();
        if (S.workspace) await loadReviewQueue();
      } catch (e) {
        stats.innerHTML += ` <span style="color:var(--reject)">${escHtml(e.message)}</span>`;
        showToast(t("dedupFailure", "Deduplication failed: {message}", { message: e.message }), "error");
      }
      setButtonLoading(btn, false);
    });
  }

  async function refreshRefTable() {
    const st = S.refState;
    const params = new URLSearchParams();
    params.set("page", String(st.page));
    params.set("per_page", String(st.perPage));
    if (st.q) params.set("q", st.q);
    try {
      const resp = await api(`/api/references/list?${params.toString()}`);
      const data = await resp.json();
      S.refTotal = data.total || 0;
      S.refFilteredTotal = data.filtered_total != null ? data.filtered_total : data.total || 0;
      renderRefTable(data.records || [], data);
    } catch (e) {
      console.error(e);
    }
  }

  function renderRefTable(records, meta) {
    const card = $("#refTableCard");
    const body = $("#refTableBody");
    const showingEl = $("#refShowing");
    const emptyState = $("#refEmptyState");
    const card2 = $("#refTableCard");
    const totalForShowing = (meta && meta.filtered_total != null) ? meta.filtered_total : (meta && meta.total) || S.refFilteredTotal || S.refTotal || 0;
    const visible = records.length;
    if (showingEl) setLocalizedText(showingEl, ...(meta?.query
      ? ["refsShowingFiltered", "Showing {visible} of {total} records matching filter"]
      : ["refsShowing", "Showing {visible} of {total} records"]), {
      visible: formatNumber(visible), total: formatNumber(totalForShowing),
    });

    if (!records || !records.length) {
      if (body) {
        body.innerHTML = `<tr><td colspan="6">
          <div class="empty-state">
            <h3>${(meta && meta.query) ? localized("noFilterMatches", "No Records Match This Filter") : localized("noReferencesTable", "No References Imported")}</h3>
            <p>${(meta && meta.query) ? localized("noMatchReferencesHelp", "No records match this search. Clear the filter to see all imported references.") : localized("emptyReferencesHelp", "No references imported yet. Upload and parse a reference file to populate the list.")}</p>
            ${(meta && meta.query) ? `<button class="btn btn-sm btn-secondary" type="button" id="refEmptyClearBtn">${localized("clearFilter", "Clear filter")}</button>` : ""}
          </div>
        </td></tr>`;
        const clr = $("#refEmptyClearBtn");
        if (clr) clr.addEventListener("click", clearRefFilter);
      }
      if (card) card.style.display = "block";
      if (emptyState) emptyState.style.display = "none";
      updateRefPager(meta);
      return;
    }
    if (card) card.style.display = "block";
    if (emptyState) emptyState.style.display = "none";
    const startIdx = ((S.refState.page - 1) * S.refState.perPage);
    body.innerHTML = records.map((r, i) => `
      <tr>
        <td>${startIdx + i + 1}</td>
        <td class="cell-truncate">${escHtml(r.title)}</td>
        <td class="cell-truncate">${escHtml(r.authors)}</td>
        <td>${escHtml(r.year)}</td>
        <td>${r.decision ? decisionBadge(r.decision) : "—"}</td>
        <td class="cell-truncate">${escHtml(r.rationale || "")}</td>
      </tr>
    `).join("");
    updateRefPager(meta);
  }

  function updateRefPager(meta) {
    const prev = $("#refPrevPageBtn");
    const next = $("#refNextPageBtn");
    const info = $("#refPageInfo");
    const page = S.refState.page;
    const filtered = (meta && meta.filtered_total != null) ? meta.filtered_total : S.refFilteredTotal || 0;
    const perPage = S.refState.perPage;
    const totalPages = Math.max(1, Math.ceil((filtered || 0) / perPage));
    if (info) setLocalizedText(info, "pageOf", "Page {page} of {total}", { page: formatNumber(page), total: formatNumber(totalPages) });
    if (prev) prev.disabled = page <= 1;
    if (next) next.disabled = page >= totalPages;
  }

  function clearRefFilter() {
    S.refState.q = "";
    S.refState.page = 1;
    const search = $("#refSearchInput");
    if (search) search.value = "";
    refreshRefTable();
  }

  function initRefListControls() {
    const search = $("#refSearchInput");
    const pageSize = $("#refPageSize");
    const clear = $("#refClearFilterBtn");
    const prev = $("#refPrevPageBtn");
    const next = $("#refNextPageBtn");
    if (search) {
      let debounceId = null;
      search.addEventListener("input", () => {
        if (debounceId) clearTimeout(debounceId);
        debounceId = setTimeout(() => {
          S.refState.q = (search.value || "").trim();
          S.refState.page = 1;
          refreshRefTable();
        }, 300);
      });
    }
    if (pageSize) {
      pageSize.addEventListener("change", () => {
        S.refState.perPage = parseInt(pageSize.value, 10) || 50;
        S.refState.page = 1;
        refreshRefTable();
      });
    }
    if (clear) clear.addEventListener("click", clearRefFilter);
    if (prev) prev.addEventListener("click", () => {
      if (S.refState.page > 1) { S.refState.page--; refreshRefTable(); }
    });
    if (next) next.addEventListener("click", () => {
      S.refState.page++; refreshRefTable();
    });
  }

  // ═══════════════════════════════════════════════════════════════════════
  // Abstract screening (Stage 2)
  // ═══════════════════════════════════════════════════════════════════════
  function initScreening() {
    let pollId = null;

    $("#startScreenBtn").addEventListener("click", async () => {
      S.config.api_key = $("#apiKeyInput").value;
      S.config.provider = $("#providerSelect").value;
      S.config.model = getActiveModel();
      S.config.base_url = $("#baseUrlInput").value;

      const criteria = $("#screenCriteria").value;
      if (!criteria.trim()) {
        showToast(t("screenCriteriaRequired", "Please enter screening criteria before starting."), "error");
        return;
      }

      setButtonLoading($("#startScreenBtn"), true, "screeningBusy", "Screening...");
      $("#stopScreenBtn").disabled = false;
      $("#screenProgressSection").style.display = "block";
      updateScreenProgress(0, S.refCount);

      try {
        const startResponse = await api("/api/screening/start", {
          method: "POST",
          body: {
            provider: S.config.provider,
            api_key: S.config.api_key,
            model: S.config.model,
            base_url: S.config.base_url || undefined,
            criteria: criteria,
            rate_delay: 0.5,
          },
        });
        const started = await startResponse.json();
        const expectedTotal = started.total;
        if (pollId) clearInterval(pollId);

        pollId = setInterval(async () => {
          try {
            const resp = await api("/api/screening/results?status=1");
            const data = await resp.json();
            const done = data.total;
            updateScreenProgress(done, expectedTotal);
            renderScreeningInRefTable(data.results);

            if (!data.active || done >= expectedTotal) {
              clearInterval(pollId);
              setButtonLoading($("#startScreenBtn"), false);
              $("#stopScreenBtn").disabled = true;
              if (data.error) showToast(data.error, 'error');
              if (S.workspace) await loadReviewQueue();
            }
          } catch (e) { /* ignore polling errors */ }
        }, 2000);
      } catch (e) {
        showToast(t("screeningFailure", "Screening failed: {message}", { message: e.message }), "error");
        setButtonLoading($("#startScreenBtn"), false);
        $("#stopScreenBtn").disabled = true;
      }
    });

    $("#stopScreenBtn").addEventListener("click", async () => {
      await api("/api/screening/stop", { method: "POST" });
      if (pollId) clearInterval(pollId);
      $("#stopScreenBtn").disabled = true;
      setButtonLoading($("#startScreenBtn"), false);
      showToast(t("screenStopped", "Screening stopped"), "info");
    });

    $("#exportScreeningBtn").addEventListener("click", async () => {
      try {
        const resp = await api("/api/screening/export", {
          method: "POST",
          body: { format: "xlsx" },
        });
        const blob = await resp.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = "abstract_screening.xlsx";
        a.click();
        URL.revokeObjectURL(url);
        showToast(t("exportOk", "Export successful!"), "success");
      } catch (e) {
        showToast(t("exportFailure", "Export failed: {message}", { message: e.message }), "error");
      }
    });
  }

  function updateScreenProgress(done, total) {
    const pct = total > 0 ? Math.round((done / total) * 100) : 0;
    const bar = $("#screenProgressBar");
    const txt = $("#screenProgressText");
    bar.style.width = pct + "%";
    txt.textContent = `${done}/${total} (${pct}%)`;

    const stats = $("#screenStats");
    stats.innerHTML = `<span class="stat-chip">${localized("screenedCount", "{done} screened of {total}", { done, total })}</span>`;
  }

  function renderScreeningInRefTable(results) {
    if (!results || !results.length) return;
    const rows = $$("#refTableBody tr");
    results.forEach((r, i) => {
      if (rows[i]) {
        const cells = rows[i].querySelectorAll("td");
        if (cells[4]) cells[4].innerHTML = decisionBadge(r.decision);
        if (cells[5]) cells[5].innerHTML = escHtml(r.rationale || "");
      }
    });
  }

  // ═══════════════════════════════════════════════════════════════════════
  // PDF upload & processing (Stage 3)
  // ═══════════════════════════════════════════════════════════════════════
  function initPdfUpload() {
    const zone  = $("#pdfUploadZone");
    const input = $("#pdfFileInput");

    zone.addEventListener("click", () => input.click());
    zone.addEventListener("dragover",  (e) => { e.preventDefault(); zone.classList.add("dragover"); });
    zone.addEventListener("dragleave", ()  => zone.classList.remove("dragover"));
    zone.addEventListener("drop", (e) => {
      e.preventDefault();
      zone.classList.remove("dragover");
      if (e.dataTransfer.files.length) uploadPdfs(e.dataTransfer.files);
    });
    input.addEventListener("change", () => {
      if (input.files.length) uploadPdfs(input.files);
    });

    // "Add More" button re-triggers the hidden file input
    $("#addMorePdfsBtn").addEventListener("click", () => input.click());

    $("#includeSubfoldersCheck").addEventListener("change", refreshPdfList);

    // Clear All
    $("#clearAllPdfsBtn").addEventListener("click", async () => {
      if (!confirm(t("removeAllPdfs", "Remove all uploaded PDFs?"))) return;
      try {
        await api("/api/pdfs/clear", { method: "POST" });
        S.pdfFolder = "";
        S.pdfCount  = 0;
        $("#pdfListCard").style.display = "none";
        setLocalizedText($("#pdfUploadStatus"), "", "");
        $("#startProcessBtn").disabled = true;
        showToast(t("pdfsCleared", "All PDFs cleared"), "info");
      } catch (e) {
        showToast(t("clearPdfError", "Could not clear PDFs: {message}", { message: e.message }), "error");
      }
    });
  }

  async function uploadPdfs(files) {
    const status = $("#pdfUploadStatus");
    const pdfs = Array.from(files).filter(f => f.name.toLowerCase().endsWith(".pdf"));
    if (!pdfs.length) { showToast(t("noSelectedPdfs", "No PDF files selected"), "error"); return; }

    setLocalizedText(status, "", "");
    status.innerHTML = `<span class="spinner"></span> ${localized("uploadingPdfs", "Uploading {count} file(s)…", { count: pdfs.length })}`;

    const fd = new FormData();
    pdfs.forEach(f => fd.append("files", f));

    try {
      const resp = await api("/api/pdfs/upload", { method: "POST", body: fd });
      const data = await resp.json();
      if (data.error) {
        setLocalizedText(status, "errorMessage", "Error: {message}", { message: data.error });
        showToast(data.error, "error");
        return;
      }
      S.pdfFolder = data.folder;
      setLocalizedText(status, "", "");
      showToast(t("pdfsUploadedToast", "{count} PDF(s) uploaded", { count: data.count }), "success");
      await refreshPdfList();
      if (data.workspace) await refreshWorkspaceState();
    } catch (e) {
      setLocalizedText(status, "uploadFailure", "Upload failed: {message}", { message: e.message });
      showToast(t("uploadFailure", "Upload failed: {message}", { message: e.message }), "error");
    }
  }

  async function refreshPdfList() {
    try {
      const includeSubfolders = $("#includeSubfoldersCheck").checked;
      const resp = await api(`/api/pdfs/list?include_subfolders=${includeSubfolders ? "1" : "0"}`);
      const data = await resp.json();
      renderPdfList(data.files || []);
    } catch (e) {
      console.error("Could not refresh PDF list:", e);
    }
  }

  function renderPdfList(files) {
    const card  = $("#pdfListCard");
    const body  = $("#pdfTableBody");
    const badge = $("#pdfCountBadge");
    const emptyState = $("#pdfEmptyState");

    S.pdfCount = files.length;
    badge.textContent = files.length;

    if (!files.length) {
      card.style.display = "none";
      $("#startProcessBtn").disabled = true;
      if (emptyState) emptyState.style.display = "block";
      return;
    }
    if (emptyState) emptyState.style.display = "none";
    if ($("#stopProcessBtn").disabled) $("#startProcessBtn").disabled = false;

    card.style.display = "block";
    body.innerHTML = files.map((f, i) => `
      <tr>
        <td style="color:var(--ink-muted);font-family:var(--font-mono);font-size:0.8rem">${i + 1}</td>
        <td class="pdf-filename">${escHtml(f.display_name || f.name)}</td>
        <td class="pdf-size">${formatBytes(f.size)}</td>
        <td>
          <div style="display:flex;gap:var(--sp-2)">
            <button class="pdf-action-btn" data-action="view" data-name="${escHtml(f.name)}" data-display="${escHtml(f.display_name || f.name)}" data-i18n-title="pdfViewTitle" title="${escHtml(t("pdfViewTitle", "Open PDF in new tab"))}">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>
              ${localized("viewPdf", "View")}
            </button>
            <button class="pdf-action-btn del" data-action="delete" data-name="${escHtml(f.name)}" data-display="${escHtml(f.display_name || f.name)}" data-i18n-title="pdfDeleteTitle" title="${escHtml(t("pdfDeleteTitle", "Delete this PDF"))}">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4h6v2"/></svg>
              ${localized("deletePdf", "Delete")}
            </button>
          </div>
        </td>
      </tr>
    `).join("");

    // Wire up per-row actions via event delegation
    body.querySelectorAll(".pdf-action-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        const action = btn.dataset.action;
        const name   = btn.dataset.name;
        const displayName = btn.dataset.display || name;
        if (action === "view") {
          window.open(`/api/pdfs/file/${encodeURIComponent(name)}`, "_blank");
        } else if (action === "delete") {
          if (!confirm(t("deletePdfConfirm", "Delete \"{file}\"?", { file: displayName }))) return;
          try {
            const resp = await api("/api/pdfs/delete", {
              method: "POST",
              body: {
                filename: name,
                include_subfolders: $("#includeSubfoldersCheck").checked,
              },
            });
            const data = await resp.json();
            if (data.error) { showToast(data.error, "error"); return; }
            showToast(t("deletedPdf", "Deleted {file}", { file: displayName }), "info");
            await refreshPdfList();
            if (data.remaining === 0) $("#startProcessBtn").disabled = true;
          } catch (e) {
            showToast(t("deletePdfError", "Delete failed: {message}", { message: e.message }), "error");
          }
        }
      });
    });
  }

  function formatBytes(bytes) {
    if (bytes === 0) return "0 B";
    const k = 1024;
    const sizes = ["B", "KB", "MB", "GB"];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + " " + sizes[i];
  }

  function draftFieldNames() {
    return $("#extractionFields").value.split("\n").map((line) => line.trim()).filter(Boolean);
  }

  function canConfirmFieldSpecs() {
    const names = S.fieldSpecs.map(({ name }) => name.toLowerCase().replace(/[ -]/g, "_"));
    return names.length > 0 && new Set(names).size === names.length &&
      S.fieldSpecs.every(({ name, include }) => name.trim() && include.trim());
  }

  function renderFieldConfirmation() {
    const status = $("#fieldGuidanceStatus");
    status.className = `status-badge ${S.fieldSpecsConfirmed ? "included" : "maybe"}`;
    setLocalizedText(status, ...(S.fieldSpecsConfirmed
      ? ["fieldConfirmed", "Confirmed — will be used for extraction"]
      : ["fieldDraft", "Draft — not yet applied"]));
    $("#confirmFieldSpecsBtn").disabled = S.fieldSpecsConfirmed || !canConfirmFieldSpecs();
  }

  function renderFieldSpecs() {
    $("#fieldGuidanceList").innerHTML = S.fieldSpecs.map((spec, index) => `
      <div class="field-guidance-card" data-field-index="${index}">
        <div class="field-guidance-heading">
          <h4>${escHtml(spec.name)}</h4>
          <button class="btn btn-secondary btn-sm" data-remove-field type="button"
            data-i18n-aria-label="removeField" aria-label="${escHtml(t("removeField", "Remove {field}", { field: spec.name }))}" ${translationVars({ field: spec.name })}>${localized("remove", "Remove")}</button>
        </div>
        <div class="field-guidance-boundaries">
          <label>${localized("includeAction", "Include")} <span class="info-muted">${localized("requiredToConfirm", "(required to confirm)")}</span>
            <textarea class="input-textarea" rows="3" data-boundary="include">${escHtml(spec.include)}</textarea>
          </label>
          <label>${localized("excludeAction", "Exclude")}
            <textarea class="input-textarea" rows="3" data-boundary="exclude">${escHtml(spec.exclude)}</textarea>
          </label>
        </div>
      </div>`).join("");
    renderFieldConfirmation();
  }

  function showFieldGuidanceWarnings(warnings) {
    const box = $("#fieldGuidanceWarnings");
    box.innerHTML = warnings.length
      ? `<strong>${localized("fieldWarnings", "Field guidance warnings")}</strong><ul>${warnings.map((warning) => `<li>${escHtml(warning)}</li>`).join("")}</ul>`
      : "";
    box.hidden = warnings.length === 0;
  }

  function markFieldSpecsEdited() {
    S.fieldSpecsConfirmed = false;
    S.fieldSpecsRevision++;
    queueSettingsSave();
  }

  function initFieldGuidance() {
    const namesInput = $("#extractionFields");
    const list = $("#fieldGuidanceList");
    const generateBtn = $("#generateFieldGuidanceBtn");

    namesInput.addEventListener("input", () => {
      const names = draftFieldNames();
      if (names.length === S.fieldSpecs.length && names.every((name, i) => name === S.fieldSpecs[i].name)) return;
      const draftsByName = new Map();
      for (const spec of S.fieldSpecs) {
        if (!draftsByName.has(spec.name)) draftsByName.set(spec.name, []);
        draftsByName.get(spec.name).push(spec);
      }
      S.fieldSpecs = names.map((name) => draftsByName.get(name)?.shift() || { name, include: "", exclude: "" });
      markFieldSpecsEdited();
      showFieldGuidanceWarnings([]);
      renderFieldSpecs();
    });

    list.addEventListener("input", (e) => {
      const boundary = e.target.dataset.boundary;
      if (!boundary) return;
      const card = e.target.closest("[data-field-index]");
      S.fieldSpecs[Number(card.dataset.fieldIndex)][boundary] = e.target.value;
      markFieldSpecsEdited();
      renderFieldConfirmation();
    });

    list.addEventListener("click", (e) => {
      const button = e.target.closest("[data-remove-field]");
      if (!button) return;
      const index = Number(button.closest("[data-field-index]").dataset.fieldIndex);
      S.fieldSpecs.splice(index, 1);
      namesInput.value = S.fieldSpecs.map(({ name }) => name).join("\n");
      markFieldSpecsEdited();
      showFieldGuidanceWarnings([]);
      renderFieldSpecs();
      namesInput.focus();
    });

    $("#confirmFieldSpecsBtn").addEventListener("click", () => {
      if (!canConfirmFieldSpecs()) return;
      S.fieldSpecsConfirmed = true;
      renderFieldConfirmation();
      flushSettingsSave();
    });

    generateBtn.addEventListener("click", async () => {
      if (!S.fieldSpecs.length) {
        showToast(t("fieldRequired", "Enter at least one extraction field."), "error");
        namesInput.focus();
        return;
      }
      const revision = S.fieldSpecsRevision;
      const workspaceId = S.workspace?.workspace_id;
      const screeningCriteria = $("#pdfScreenPrompt").value.trim() || $("#screenCriteria").value;
      setButtonLoading(generateBtn, true, "generatingGuidance", "Generating guidance…");
      try {
        const response = await api("/api/extraction/guidance", { method: "POST", body: {
          provider: $("#providerSelect").value,
          api_key: $("#apiKeyInput").value,
          model: getActiveModel(),
          base_url: $("#baseUrlInput").value || undefined,
          screening_criteria: screeningCriteria,
          review_question: S.workspace?.review_question || undefined,
          fields: S.fieldSpecs,
        } });
        const data = await response.json();
        if (revision !== S.fieldSpecsRevision || workspaceId !== S.workspace?.workspace_id ||
            screeningCriteria !== ($("#pdfScreenPrompt").value.trim() || $("#screenCriteria").value)) {
          showToast(t("fieldDraftChanged", "The draft or screening context changed. Generate guidance again for the current draft."));
          return;
        }
        S.fieldSpecs = S.fieldSpecs.map((spec, index) => ({
          name: spec.name,
          include: data.fields[index].include,
          exclude: data.fields[index].exclude,
        }));
        markFieldSpecsEdited();
        showFieldGuidanceWarnings(data.warnings);
        renderFieldSpecs();
      } catch (e) {
        showToast(t("fieldGuidanceError", "Field guidance failed: {message}", { message: e.message }), "error");
      } finally {
        setButtonLoading(generateBtn, false);
      }
    });
  }

  function initProcessing() {
    let pollId = null;

    $("#startProcessBtn").addEventListener("click", async () => {
      S.config.api_key = $("#apiKeyInput").value;
      S.config.provider = $("#providerSelect").value;
      S.config.model = getActiveModel();
      S.config.base_url = $("#baseUrlInput").value;

      const fieldSpecs = S.fieldSpecsConfirmed && canConfirmFieldSpecs() ? S.fieldSpecs : undefined;
      const fields = fieldSpecs ? fieldSpecs.map(({ name }) => name) : draftFieldNames();

      const body = {
        provider: S.config.provider,
        api_key: S.config.api_key,
        model: S.config.model,
        base_url: S.config.base_url || undefined,
        pdf_folder: S.pdfFolder,
        parallel: $("#parallelCheck").checked,
        max_workers: parseInt($("#workersInput").value) || 3,
        rate_delay: parseFloat($("#rateDelayInput").value) || 1.0,
        two_stage: $("#twoStageCheck").checked,
        cache_enabled: $("#cacheCheck").checked,
        include_subfolders: $("#includeSubfoldersCheck").checked,
        screening_prompt: $("#pdfScreenPrompt").value || undefined,
        extraction_fields: fields.length ? fields : undefined,
        extraction_field_specs: fieldSpecs,
      };

      setButtonLoading($("#startProcessBtn"), true, "processingBusy", "Processing...");
      $("#stopProcessBtn").disabled = false;
      $("#monitorCard").style.display = "block";
      $("#processLog").innerHTML = "";
      logLine("processingStartLog", "Processing started...");

      try {
        const resp = await api("/api/processing/start", { method: "POST", body });
        const data = await resp.json();
        if (data.error) throw new Error(data.error);

        logLine("pdfsQueued", "{count} PDFs queued", { count: data.total });

        pollId = setInterval(async () => {
          try {
            const r = await api("/api/processing/status");
            const d = await r.json();
            updateProcessMonitor(d);
            if (d.error) {
              clearInterval(pollId);
              logLine("processingFailure", "Processing failed: {message}", { message: d.error });
              setButtonLoading($("#startProcessBtn"), false);
              $("#stopProcessBtn").disabled = true;
              loadResults();
              showToast(t("processingFailure", "Processing failed: {message}", { message: d.error }), "error");
              return;
            }
            if (!d.active) {
              clearInterval(pollId);
              if (d.report_errors && d.report_errors.length) {
                logLine("processingReportWarning", "Processing completed, but report generation needs attention: {message}", { message: d.report_errors.join("; ") });
              } else {
                logLine("processingCompleteLog", "Processing complete.");
              }
              setButtonLoading($("#startProcessBtn"), false);
              $("#stopProcessBtn").disabled = true;
              loadResults();
              showToast(d.report_errors && d.report_errors.length ? t("processingCompleteWithWarnings", "Processing complete with report warnings") : t("processingCompleteToast", "Processing complete"), d.report_errors && d.report_errors.length ? "error" : "success");
            }
          } catch (e) { /* ignore */ }
        }, 2000);
      } catch (e) {
        logLine("errorMessage", "Error: {message}", { message: e.message });
        showToast(t("processingFailure", "Processing failed: {message}", { message: e.message }), "error");
        setButtonLoading($("#startProcessBtn"), false);
        $("#stopProcessBtn").disabled = true;
      }
    });

    $("#stopProcessBtn").addEventListener("click", async () => {
      await api("/api/processing/stop", { method: "POST" });
      if (pollId) clearInterval(pollId);
      logLine("stopRequested", "Stop requested...");
      $("#stopProcessBtn").disabled = true;
      showToast(t("processingStopped", "Processing stopped"), "info");
      setTimeout(() => { setButtonLoading($("#startProcessBtn"), false); }, 2000);
    });
  }

  function updateProcessMonitor(d) {
    const stats = d.stats || {};
    const counters = d.counters || {};
    const total = counters.total_files || stats.total_files || 1;
    const processed = counters.processed_files ?? stats.processed_files ?? 0;
    const pct = Math.round((processed / total) * 100);

    const bar = $("#processProgressBar");
    bar.style.width = pct + "%";
    $("#processProgressText").textContent = `${processed}/${total} (${pct}%)`;

    $("#kpiProcessed").textContent = processed;
    $("#kpiInclude").textContent = counters.included ?? stats.likely_include ?? 0;
    $("#kpiExclude").textContent = counters.excluded ?? stats.likely_exclude ?? 0;
    $("#kpiFlag").textContent = counters.flagged ?? ((stats.flag_for_review || 0) + (stats.flag_for_human_review || 0));
    $("#kpiTokens").textContent = formatNumber(stats.total_api_tokens);

    if (stats.total_processing_time > 0 && processed > 0) {
      const fpm = (processed / (stats.total_processing_time / 60)).toFixed(1);
      $("#kpiRate").textContent = fpm;
    }

    if (stats.current_file) {
      logLine("processingFile", "Processing: {file}", { file: stats.current_file });
    }
  }

  // ═══════════════════════════════════════════════════════════════════════
  // Workspace review queue
  // ═══════════════════════════════════════════════════════════════════════
  const QUEUE_BADGE_LABELS = {
    pending: ["queueBadge_pending", "pending"],
    suggested: ["queueBadge_suggested", "suggested"],
    included: ["queueBadge_included", "included"],
    excluded: ["queueBadge_excluded", "excluded"],
    maybe: ["queueBadge_maybe", "maybe"],
    failed: ["queueBadge_failed", "failed"],
  };

  function statusBadge(status) {
    const clean = (status || "pending").toLowerCase();
    const label = Object.hasOwn(QUEUE_BADGE_LABELS, clean) ? localized(...QUEUE_BADGE_LABELS[clean]) : escHtml(clean);
    return `<span class="status-badge ${escHtml(clean)}">${label}</span>`;
  }

  function renderReviewSummary(summary) {
    const el = $("#reviewSummaryChips");
    if (!el) return;
    const counts = (summary && summary.by_status) || {};
    const order = ["pending", "suggested", "included", "excluded", "maybe", "failed"];
    el.innerHTML = order.map((key) => `
      <span class="review-summary-chip">${localized(...QUEUE_BADGE_LABELS[key])} ${formatNumber(counts[key] || 0)}</span>
    `).join("");
  }

  function reviewFilterQuery() {
    const params = new URLSearchParams();
    const stage = $("#reviewStageFilter") ? $("#reviewStageFilter").value : "";
    const status = $("#reviewStatusFilter") ? $("#reviewStatusFilter").value : "";
    const origin = $("#reviewOriginFilter") ? $("#reviewOriginFilter").value : "";
    if (stage) params.set("stage", stage);
    if (status) params.set("status", status);
    if (origin) params.set("origin", origin);
    const text = params.toString();
    return text ? `?${text}` : "";
  }

  async function loadReviewQueue() {
    const card = $("#workspaceReviewCard");
    if (!card) return;
    if (!S.workspace) {
      card.style.display = "none";
      return;
    }

    try {
      const resp = await api(`/api/workspace/review/queue${reviewFilterQuery()}`);
      const data = await resp.json();
      if (data.error) throw new Error(data.error);
      S.reviewSummary = data.summary || null;
      S.lastQueueMeta = data;
      if (S.workspace && data.workspace_counts) {
        S.workspace.counts = { ...(S.workspace.counts || {}), ...data.workspace_counts };
      }
      S.exclusionReasons = (data.summary && data.summary.exclusion_reasons) || [];
      renderReviewSummary(S.reviewSummary);
      renderReviewQueueContext(data);
      renderWorkspaceProgress();
      renderReviewQueue(data.items || [], data);
      card.style.display = "block";
    } catch (e) {
      card.style.display = "none";
    }
  }

  function renderReviewQueueContext(data) {
    const meta = $("#reviewQueueMeta");
    const explanation = $("#reviewQueueExplanation");
    if (!meta || !explanation) return;

    const filter = data.current_filter || {};
    const counts = data.workspace_counts || (S.workspace && S.workspace.counts) || {};
    const origins = data.records_by_origin || data.active_records_by_origin || counts.active_records_by_origin || counts.records_by_origin || {};
    const visible = data.visible_count ?? (data.items || []).length;
    const total = data.total_count ?? visible;
    const activeReviewItems = data.active_review_item_count ?? (S.reviewSummary && S.reviewSummary.total_count) ?? counts.review_items ?? total;
    const activeUniqueRecords = data.active_unique_records ?? counts.active_unique_records ?? 0;
    const duplicateRecords = data.duplicate_records ?? counts.duplicate_records ?? 0;
    const activeImported = data.imported_reference_records ?? origins.imported_reference ?? 0;
    const pdfOnly = data.pdf_only_records ?? origins.pdf_only ?? 0;
    const manualRecords = data.manual_records ?? origins.manual ?? 0;
    const stage = filter.stage || "";
    const status = filter.status || "";
    const origin = filter.record_origin || "";
    const activeFilters = [
      stage ? t("queueStageFilterDesc", "Stage = {value}", { value: stageLabel(stage) }) : "",
      status ? t("queueStatusFilterDesc", "Status = {value}", { value: statusLabel(status) }) : "",
      origin ? t("queueOriginFilterDesc", "Origin = {value}", { value: originLabel(origin) }) : "",
    ].filter(Boolean);

meta.innerHTML = [
      t("queueStageDesc", "Stage: {value}", { value: stage ? stageLabel(stage) : t("allStages", "All stages") }),
      t("queueStatusDesc", "Status: {value}", { value: statusLabel(status) }),
      t("queueOriginDesc", "Origin: {value}", { value: originLabel(origin) }),
      t("visibleReviewItems", "Visible review items: {value}", { value: formatNumber(visible) }),
      t("activeReviewItems", "Active review items: {value}", { value: formatNumber(activeReviewItems) }),
      t("activeUniqueRecords", "Active unique records: {value}", { value: formatNumber(activeUniqueRecords) }),
      t("queueActiveImported", "Active unique imported refs: {value}", { value: formatNumber(activeImported) }),
      t("queuePdfOnly", "PDF-only records: {value}", { value: formatNumber(pdfOnly) }),
      t("queueManual", "Manual records: {value}", { value: formatNumber(manualRecords) }),
      t("queueDuplicatesHidden", "Duplicates hidden: {value}", { value: formatNumber(duplicateRecords) }),
    ].map((text) => `<span>${escHtml(text)}</span>`).join("");

    const showingEl = $("#reviewQueueShowing");
    if (showingEl) {
      delete showingEl.dataset.i18n;
      showingEl.textContent = t("queueShowing", "Showing {visible} of {total} review items", { visible: formatNumber(visible), total: formatNumber(activeReviewItems) });
    }

    const duplicateCopy = duplicateRecords
      ? t("queueDuplicateCopy", " {value} duplicate records are stored for audit but hidden from active screening.", { value: formatNumber(duplicateRecords) })
      : "";
    if (origin === "pdf_only") {
      explanation.textContent = t("queuePdfOnlyCopy", "Showing {visible} PDF-only records. These were created from PDFs without imported reference metadata, are usable in the review queue, and are counted separately from imported database/reference records.", { visible: formatNumber(visible) }) + duplicateCopy;
    } else if (!activeReviewItems) {
      explanation.textContent = t("queueNoItems", "No review items yet. Import references and run screening to create review items.");
    } else if (!visible && activeFilters.length) {
      explanation.textContent = t("queueNoMatch", "No records match this filter. Clear filters to see all items.") + duplicateCopy;
    } else if (activeFilters.length) {
      explanation.textContent = t("queueFilteredCopy", "Showing {visible} of {total} active review items because {filters}.", { visible: formatNumber(visible), total: formatNumber(activeReviewItems), filters: activeFilters.join(t("filterJoin", " and ")) }) + duplicateCopy;
    } else {
      explanation.textContent = t("queueActiveCopy", "Showing {visible} of {total} active review items. AI suggestions must be checked before use.", { visible: formatNumber(visible), total: formatNumber(activeReviewItems) }) + duplicateCopy;
    }
  }

  function renderDecisionBlock(decision, kind) {
    const label = kind === "ai" ? localized("aiDecisionBlock", "AI suggestion — not final") : localized("humanDecisionBlock", "Human decision — final");
    if (!decision) {
      const text = kind === "ai" ? localized("noAiSuggestion", "No AI suggestion yet") : localized("needsHuman", "Needs human review");
      return `<div class="review-decision-block empty">
        <div class="review-decision-label">${label}</div>
        <span class="info-muted">${text}</span>
      </div>`;
    }
    const meta = [decision.provider, decision.model].filter(Boolean).join(" / ");
    return `
      <div class="review-decision-block ${kind === "human" ? "human" : "ai"}">
        <div class="review-decision-label">${label}</div>
        ${decisionBadge(decision.decision)}
        ${decision.rationale ? `<div class="review-rationale-text">${escHtml(decision.rationale)}</div>` : ""}
        ${meta ? `<div class="review-item-meta">${escHtml(meta)}</div>` : ""}
      </div>
    `;
  }

  const DEFAULT_REASON_LABELS = {
    wrong_population: ["exclusion_wrong_population", "Wrong population"],
    wrong_intervention: ["exclusion_wrong_intervention", "Wrong intervention or exposure"],
    wrong_comparator: ["exclusion_wrong_comparator", "Wrong comparator"],
    wrong_outcome: ["exclusion_wrong_outcome", "Wrong outcome"],
    wrong_study_design: ["exclusion_wrong_study_design", "Wrong study design"],
    not_empirical: ["exclusion_not_empirical", "Not empirical research"],
    outside_scope: ["exclusion_outside_scope", "Outside date, language, or topic scope"],
    full_text_unavailable: ["exclusion_full_text_unavailable", "Full text unavailable"],
    duplicate: ["exclusion_duplicate", "Duplicate record"],
  };

  function reviewReasonOptions(selected = "") {
    const options = S.exclusionReasons.map((reason) => {
      const builtin = Object.hasOwn(DEFAULT_REASON_LABELS, reason.reason_id) && DEFAULT_REASON_LABELS[reason.reason_id];
      const label = builtin && builtin[1] === reason.label ? builtin : null;
      return `<option value="${escHtml(reason.reason_id)}" ${reason.reason_id === selected ? "selected" : ""}
        ${label ? `data-i18n="${label[0]}"` : ""}>${escHtml(label ? t(...label) : reason.label)}</option>`;
    }).join("");
    return `<option value="" data-i18n="exclusionReason">${escHtml(t("exclusionReason", "Exclusion reason"))}</option>${options}`;
  }

  function renderReviewQueue(items, data = {}) {
    const body = $("#reviewQueueBody");
    if (!body) return;
    if (!items.length) {
      const total = data.active_review_item_count ?? data.total_count ?? 0;
      const currentFilter = data.current_filter || {};
      const hasFilter = !!(currentFilter.stage || currentFilter.status || currentFilter.record_origin);
      const message = total
        ? localized("queueNoMatch", "No records match this filter. Clear filters to see all items.")
        : localized("queueNoItems", "No review items yet. Import references and run screening to create review items.");
      body.innerHTML = `<tr><td colspan="6">
        <div class="empty-state">
          <h3>${hasFilter ? localized("noFilterMatches", "No Records Match This Filter") : localized("emptyQueueHeading", "No Review Items Yet")}</h3>
          <p>${message}</p>
          ${hasFilter ? `<button class="btn btn-sm btn-secondary" type="button" id="emptyClearReviewFiltersBtn">${localized("clearFilters", "Clear filters")}</button>` : ""}
        </div>
      </td></tr>`;
      const clear = $("#emptyClearReviewFiltersBtn");
      if (clear) clear.addEventListener("click", clearReviewFilters);
      return;
    }

    body.innerHTML = items.map((item) => {
      const ai = item.latest_ai_suggestion;
      const human = item.latest_human_decision;
      const title = item.display_title || item.title || item.pdf_display_name || item.record_id;
      const pdfState = item.pdf_state === "deleted" ? localized("pdfDeleted", "PDF deleted") : item.scope_type === "legacy_unknown" ? localized("historicalScope", "Historical scope unknown") : "";
      const meta = [item.authors, item.year, item.pdf_display_name].filter(Boolean).map(escHtml).concat(pdfState || []).join(" · ");
      const origin = item.record_origin || "";
      const reasonSelected = human && human.exclusion_reason_id ? human.exclusion_reason_id : "";
      const isFullText = item.stage === "full_text";
      const hasHuman = human ? "1" : "0";
      const acceptDisabled = !ai || ai.decision === "failed" ? "disabled" : "";
      return `
        <tr data-item="${escHtml(item.item_id)}" data-stage="${escHtml(item.stage)}" data-has-human="${hasHuman}">
          <td>
            <div class="review-item-title">${escHtml(title)}</div>
            ${meta ? `<div class="review-item-meta">${meta}</div>` : ""}
            ${origin ? `<div class="review-item-meta"><span class="origin-badge ${escHtml(origin)}">${Object.hasOwn(ORIGIN_LABELS, origin) ? localized(...ORIGIN_LABELS[origin]) : escHtml(origin)}</span></div>` : ""}
            ${origin === "pdf_only" ? `<div class="review-origin-note">${localized("pdfOnlyExplanation", "This record was created from a PDF without imported reference metadata. It is usable in the review queue and counted separately from imported database/reference records.")}</div>` : ""}
          </td>
          <td><span class="review-stage">${item.stage === "full_text" ? localized("fullText", "Full text") : localized("titleAbstract", "Title/abstract")}</span></td>
          <td>${statusBadge(item.status)}</td>
          <td>${renderDecisionBlock(ai, "ai")}</td>
          <td>${renderDecisionBlock(human, "human")}</td>
          <td>
            <textarea class="input-textarea review-rationale" rows="1" data-i18n-placeholder="reasonPlaceholder" placeholder="${escHtml(t("reasonPlaceholder", "Rationale or note"))}"></textarea>
            <select class="input-select input-sm review-reason-select" ${isFullText ? "" : "disabled"}>
              ${reviewReasonOptions(reasonSelected)}
            </select>
            ${isFullText ? `<div class="review-action-hint">${localized("fullTextReasonRequired", "Full-text exclusions should include a reason.")}</div>` : ""}
            <div class="review-action-row">
              <button class="btn btn-secondary" type="button" data-review-action="accept" ${acceptDisabled}>${localized("finalizeSuggestion", "Finalize from suggestion")}</button>
              <button class="btn btn-secondary" type="button" data-review-action="include">${localized("includeAction", "Include")}</button>
              <button class="btn btn-danger" type="button" data-review-action="exclude">${localized("excludeAction", "Exclude")}</button>
              <button class="btn btn-secondary" type="button" data-review-action="maybe">${localized("maybe", "Maybe")}</button>
            </div>
          </td>
        </tr>
      `;
    }).join("");
  }

  function clearReviewFilters() {
    if ($("#reviewStageFilter")) $("#reviewStageFilter").value = "";
    if ($("#reviewStatusFilter")) $("#reviewStatusFilter").value = "";
    if ($("#reviewOriginFilter")) $("#reviewOriginFilter").value = "";
    loadReviewQueue();
  }

  async function submitReviewAction(button) {
    const row = button.closest("tr");
    if (!row) return;
    const action = button.dataset.reviewAction;
    const itemId = row.dataset.item;
    const stage = row.dataset.stage;
    const hasHuman = row.dataset.hasHuman === "1";
    const rationale = row.querySelector(".review-rationale")?.value || "";
    const reason = row.querySelector(".review-reason-select")?.value || "";

    if (stage === "full_text" && action === "exclude" && !reason) {
      showToast(t("chooseExclusionReason", "Choose an exclusion reason for full-text excludes."), "error");
      return;
    }

    const endpoint = action === "accept"
      ? "/api/workspace/review/accept-ai"
      : (hasHuman ? "/api/workspace/review/override" : "/api/workspace/review/decision");
    const body = {
      review_item_id: itemId,
      rationale,
    };
    if (action !== "accept") body.decision = action;
    if (reason) body.exclusion_reason_id = reason;

    setButtonLoading(button, true, "saving", "Saving...");
    try {
      const resp = await api(endpoint, { method: "POST", body });
      const data = await resp.json();
      if (data.error) throw new Error(data.error);
      showToast(t("reviewSaved", "Review decision saved"), "success");
      await loadReviewQueue();
    } catch (e) {
      showToast(t("decisionSaveFailure", "Decision failed: {message}", { message: e.message }), "error");
    }
    setButtonLoading(button, false);
  }

  function initReviewQueue() {
    const stage = $("#reviewStageFilter");
    const filter = $("#reviewStatusFilter");
    const origin = $("#reviewOriginFilter");
    const refresh = $("#refreshReviewQueueBtn");
    const clear = $("#clearReviewFiltersBtn");
    const showAll = $("#showAllReviewItemsBtn");
    const body = $("#reviewQueueBody");
    if (stage) stage.addEventListener("change", loadReviewQueue);
    if (filter) filter.addEventListener("change", loadReviewQueue);
    if (origin) origin.addEventListener("change", loadReviewQueue);
    if (refresh) refresh.addEventListener("click", loadReviewQueue);
    if (clear) clear.addEventListener("click", clearReviewFilters);
    if (showAll) showAll.addEventListener("click", clearReviewFilters);
    if (body) {
      body.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-review-action]");
        if (btn) submitReviewAction(btn);
      });
    }
  }

  // Workspace exports
  async function loadWorkspaceExportsSummary() {
    const card = $("#workspaceExportCard");
    if (!card) return;
    if (!S.workspace) {
      card.style.display = "none";
      return;
    }
    card.style.display = "block";
    try {
      const resp = await api("/api/workspace/exports/summary");
      const data = await resp.json();
      const latest = data.latest_export || null;
      S.workspaceExports = latest ? [latest] : [];
      renderWorkspaceExports(latest, data.counts || null);
    } catch (e) {
      setLocalizedText($("#workspaceExportMeta"), "workspaceExportUnavailable", "Workspace export status unavailable.");
      $("#workspaceExportFiles").innerHTML = "";
    }
  }

  async function loadWorkspaceExportsList() {
    if (!S.workspace) return;
    try {
      const resp = await api("/api/workspace/exports/list");
      const data = await resp.json();
      S.workspaceExports = data.exports || [];
      renderWorkspaceExports(S.workspaceExports[0] || null, null);
    } catch (e) {
      showToast(t("workspaceExportListError", "Could not load workspace exports: {message}", { message: e.message }), "error");
    }
  }

  function renderWorkspaceExports(latest, counts) {
    const meta = $("#workspaceExportMeta");
    const files = $("#workspaceExportFiles");
    if (!meta || !files) return;

    const countData = counts && counts.counts ? counts.counts : {};
    const aiOnly = countData.ai_only_unfinalized_suggestions ? countData.ai_only_unfinalized_suggestions.value : null;
    const activeImported = countData.active_unique_imported_references ? countData.active_unique_imported_references.value : null;
    const countText = counts
      ? localized("exportCountSnapshot", "Current PRISMA-ready count snapshot: {imported} active unique imported references; {ai} AI-only unfinalized suggestions.", { imported: formatNumber(activeImported), ai: formatNumber(aiOnly) })
      : "";

    setLocalizedText(meta, "", "");
    if (!latest) {
      meta.innerHTML = countText || localized("noWorkspaceExport", "No workspace export generated yet.");
      files.innerHTML = "";
      return;
    }

    meta.innerHTML = `${localized("latestExport", "Latest export: {date}.", { date: latest.created_at || latest.export_id })} ${countText}`;
    const exportId = latest.export_id || "";
    files.innerHTML = (latest.files || []).map((file) => `
      <button class="workspace-export-file" type="button"
              data-export-id="${escHtml(exportId)}"
              data-export-filename="${escHtml(file.filename)}">
        <span>${escHtml(file.filename)}</span>
        <small>${localized("bytes", "{size} bytes", { size: formatNumber(file.bytes || 0) })}</small>
      </button>
    `).join("");
  }

  async function generateWorkspaceExports() {
    const btn = $("#generateWorkspaceExportsBtn");
    if (!S.workspace) {
      showToast(t("workspaceExportNeedsWorkspace", "Open a workspace before generating workspace exports."), "error");
      return;
    }
    setButtonLoading(btn, true, "generating", "Generating...");
    try {
      const resp = await api("/api/workspace/exports/generate", { method: "POST", body: {} });
      const data = await resp.json();
      const latest = data.export || null;
      S.workspaceExports = latest ? [latest] : [];
      renderWorkspaceExports(latest, null);
      showToast(t("workspaceExportGenerated", "Workspace exports generated."), "success");
    } catch (e) {
      showToast(t("workspaceExportError", "Workspace export failed: {message}", { message: e.message }), "error");
    }
    setButtonLoading(btn, false);
  }

  async function downloadWorkspaceExport(exportId, filename) {
    try {
      const resp = await fetch(`/api/workspace/exports/download/${encodeURIComponent(exportId)}/${encodeURIComponent(filename)}`);
      if (!resp.ok) {
        let message = `HTTP ${resp.status}`;
        if (resp.headers.get("content-type")?.includes("json")) {
          const err = await resp.json();
          message = err.error || message;
        }
        throw new Error(message);
      }
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      showToast(t("downloadError", "Download failed: {message}", { message: e.message }), "error");
    }
  }

  function initWorkspaceExports() {
    const generateBtn = $("#generateWorkspaceExportsBtn");
    const refreshBtn = $("#refreshWorkspaceExportsBtn");
    const files = $("#workspaceExportFiles");
    if (generateBtn) generateBtn.addEventListener("click", generateWorkspaceExports);
    if (refreshBtn) refreshBtn.addEventListener("click", loadWorkspaceExportsList);
    if (files) {
      files.addEventListener("click", (e) => {
        const button = e.target.closest(".workspace-export-file");
        if (!button) return;
        downloadWorkspaceExport(button.dataset.exportId || "", button.dataset.exportFilename || "");
      });
    }
  }

  // ═══════════════════════════════════════════════════════════════════════
  // Results (Stage 4)
  // ═══════════════════════════════════════════════════════════════════════
  function initResults() {
    // Result tab switching
    $$(".res-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        $$(".res-tab").forEach((t) => t.classList.remove("active"));
        $$(".res-panel").forEach((p) => p.classList.remove("active"));
        tab.classList.add("active");
        $(`#panel-${tab.dataset.restab}`).classList.add("active");
      });
    });

    // Filter
    $("#decisionFilter").addEventListener("change", filterResults);
    $("#searchResults").addEventListener("input", filterResults);
    $("#extractionSearchInput").addEventListener("input", filterExtractionResults);
    $("#extractionNeedsReviewOnly").addEventListener("change", filterExtractionResults);
    $("#extractionTableBody").addEventListener("click", (e) => {
      if (e.target.closest("a")) {
        e.stopPropagation();
        return;
      }
      const row = e.target.closest("[data-extraction-index]");
      if (row) showExtractionModal(S.extractionResults[Number(row.dataset.extractionIndex)], row.querySelector("button"));
    });
    renderExtractionResults([]);

    // Export buttons
    $("#exportScreeningXlsx").addEventListener("click", () => exportProcessing("screening"));
    $("#exportExtractionXlsx").addEventListener("click", () => exportProcessing("extraction"));
    initReviewQueue();
    initWorkspaceExports();
  }

  async function loadResults() {
    const workspaceId = S.workspace?.workspace_id;
    try {
      const resp = await api("/api/processing/results");
      const data = await resp.json();
      if (workspaceId !== S.workspace?.workspace_id) return;
      renderScreeningResults(data.screening || []);
      renderExtractionResults(data.extraction || []);
      updateProcessingSummary(data.screening || []);
      if (S.workspace) await loadReviewQueue();
      if (S.workspace) await loadWorkspaceExportsSummary();
    } catch (e) {
      console.error("Failed to load results:", e);
    }
  }

  const SCREENING_STAGE_LABELS = {
    "Title/Abstract": ["resultAbstract", "Title/Abstract"],
    "Full-text": ["resultFullText", "Full-text"],
  };

  function screeningStage(stage) {
    return Object.hasOwn(SCREENING_STAGE_LABELS, stage) ? localized(...SCREENING_STAGE_LABELS[stage]) : escHtml(stage || "");
  }

  const PDF_TEXT_STATUS_LABELS = {
    ok: ["pdfTextOk", "ok"],
    encrypted: ["pdfTextEncrypted", "encrypted"],
    no_extractable_text: ["pdfTextEmpty", "no_extractable_text"],
    error: ["pdfTextError", "error"],
    unknown: ["pdfTextUnknown", "unknown"],
  };

  function pdfTextStatus(status) {
    return Object.hasOwn(PDF_TEXT_STATUS_LABELS, status) ? localized(...PDF_TEXT_STATUS_LABELS[status]) : escHtml(status);
  }

  function renderScreeningResults(results) {
    const body = $("#screeningTableBody");
    if (!results || !results.length) {
      body.innerHTML = `<tr><td colspan="6">
        <div class="empty-state">
          <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/><polyline points="10 9 9 9 8 9"/></svg>
          <h3>${localized("noScreeningResults", "No Screening Results")}</h3>
          <p>${localized("noScreeningResultsHelp", "Process some PDFs or references first to see results here.")}</p>
        </div>
      </td></tr>`;
      return;
    }
    body.innerHTML = results.map((r) => {
      const filename = r.display_filename || r.filename || "";
      const reason = r.reasoning || r.rationale || r.error || "";
      const searchText = `${filename} ${r.title || ""} ${reason}`.toLowerCase();
      return `
      <tr data-decision="${escHtml(r.decision || "")}" data-search="${escHtml(searchText)}">
        <td class="cell-truncate">${escHtml(filename)}</td>
        <td>${decisionBadge(r.decision)}</td>
        <td>${screeningStage(r.stage)}</td>
        <td class="cell-truncate">${escHtml(reason)}</td>
        <td style="font-family:var(--font-mono);font-size:0.8rem">${r.processing_time ? r.processing_time.toFixed(1) + "s" : "—"}</td>
        <td style="font-family:var(--font-mono);font-size:0.8rem">${formatNumber(r.api_tokens_used)}</td>
      </tr>
    `;
    }).join("");

    // Row click for detail modal
    body.querySelectorAll("tr").forEach((row, i) => {
      row.addEventListener("click", () => showDetailModal(results[i]));
    });
  }

  const EVIDENCE_STATUSES = {
    pass: { labelKey: "groundVerified", label: "Verified", tone: "included", verified: true },
    pass_fragmented: { labelKey: "groundVerified", label: "Verified", tone: "included", verified: true, detailKey: "groundFragmentedDetail", detail: "Verified in multiple fragments" },
    partial: { labelKey: "groundPartial", label: "Partial", tone: "maybe", review: true, detailKey: "groundPartialDetail", detail: "Only part of the quote could be verified" },
    fail: { labelKey: "groundReview", label: "Needs review", tone: "excluded", review: true, detailKey: "groundFailedDetail", detail: "Quote could not be verified" },
    language_mismatch: { labelKey: "groundReview", label: "Needs review", tone: "excluded", review: true, detailKey: "groundLanguageDetail", detail: "Quote language differs from the paper" },
    too_short: { labelKey: "groundReview", label: "Needs review", tone: "maybe", review: true, detailKey: "groundShortDetail", detail: "Quote is too short to verify" },
    no_excerpt: { labelKey: "groundReview", label: "Needs review", tone: "maybe", review: true, detailKey: "groundMissingDetail", detail: "No quote was supplied for this answer" },
    not_reported: { labelKey: "groundUnreported", label: "Not reported", tone: "" },
  };

  function primaryExtractionFields(result) {
    if (Array.isArray(result.field_order) && result.field_order.length) return result.field_order;
    const fields = result.fields || {};
    return Object.keys(fields).filter((name) => !(name.endsWith("_quote") && Object.hasOwn(fields, name.slice(0, -6))));
  }

  function evidenceStatus(evidence) {
    const status = evidence?.status;
    return Object.hasOwn(EVIDENCE_STATUSES, status) ? EVIDENCE_STATUSES[status] : { labelKey: "groundUnchecked", label: "Not checked", tone: "" };
  }

  function physicalPages(evidence) {
    const pages = String(evidence?.matched_pages || "").split(",").map((value) => value.trim());
    return [...new Set(pages.filter((value) => /^\d+$/.test(value)).map(Number)
      .filter((page) => Number.isSafeInteger(page) && page > 0))];
  }

  function pdfFileUrl(filename, page) {
    const segments = (filename || "").replace(/\\/g, "/").split("/");
    if (segments.some((segment) => !segment || segment === "." || segment === "..")) return "";
    const path = segments.map((segment) => encodeURIComponent(segment)).join("/");
    return `/api/pdfs/file/${path}${page ? `#page=${page}` : ""}`;
  }

  function evidencePageLinks(result, evidence, expanded = false) {
    const filename = result.server_filename || result.filename;
    return physicalPages(evidence).map((page) => {
      const url = pdfFileUrl(filename, page);
      const [key, fallback] = expanded ? ["evidencePageExpanded", "Page {page}"] : ["evidencePage", "p. {page}"];
      return url ? `<a class="evidence-page" data-i18n="${key}" ${translationVars({ page })} href="${escHtml(url)}" target="_blank" rel="noopener">${escHtml(t(key, fallback, { page }))}</a>` : "";
    }).join("");
  }

  function evidenceBadge(evidence) {
    const { labelKey, label, tone, detailKey, detail } = evidenceStatus(evidence);
    return `<span class="status-badge evidence-status ${tone}" data-i18n="${labelKey}"${detail ? ` data-i18n-title="${detailKey}" title="${escHtml(t(detailKey, detail))}"` : ""}>${escHtml(t(labelKey, label))}</span>`;
  }

  function groundingCounts(results) {
    const counts = { verified: 0, located: 0, locatedVerified: 0, locatedPartial: 0, review: 0, notReported: 0 };
    for (const result of results) {
      for (const evidence of Object.values(result.evidence_grounding || {})) {
        const status = evidenceStatus(evidence);
        const hasPages = physicalPages(evidence).length > 0;
        if (status.verified) {
          counts.verified++;
          if (hasPages) counts.locatedVerified++;
        } else if (evidence?.status === "partial" && hasPages) {
          counts.locatedPartial++;
        }
        if (hasPages) counts.located++;
        if (status.review) counts.review++;
        if (evidence?.status === "not_reported") counts.notReported++;
      }
    }
    return counts;
  }

  function paperEvidenceChip(result) {
    const { verified, review, notReported } = groundingCounts([result]);
    const total = primaryExtractionFields(result).length;
    const status = verified || review || notReported ? localized("paperGrounding", "{verified}/{total} verified · {review} review", { verified, total, review }) : localized("noPaperGrounding", "No checks recorded");
    return `<span class="evidence-paper-chip${review ? " evidence-paper-chip-review" : ""}">${status}</span>`;
  }

  function renderExtractionGroundingSummary(results) {
    const { verified, located, locatedVerified, locatedPartial, review, notReported } = groundingCounts(results);
    const pageDetail = locatedPartial > 0
      ? ` <span class="evidence-metric-detail">${t("pagesLocatedDetail", "({verified} verified · {partial} partial)", { verified: formatNumber(locatedVerified), partial: formatNumber(locatedPartial) })}</span>`
      : "";
    const metrics = [
      [t("groundVerified", "Verified"), verified, "included", "", ""],
      [
        t("pagesLocated", "Physical Pages Located"),
        located,
        "",
        t("pagesLocatedHint", "Fields with clickable physical PDF page locations (includes verified and partial matches)"),
        pageDetail,
      ],
      [t("groundReviewSummary", "Needs Review"), review, "maybe", "", ""],
      [t("groundUnreportedSummary", "Not Reported"), notReported, "", "", ""],
    ];
    $("#extractionGroundingSummary").innerHTML = metrics.map(([label, count, tone, hint, extra]) =>
      `<span class="status-badge evidence-status ${tone}"${hint ? ` title="${hint}"` : ""}>${label} <strong>${formatNumber(count)}</strong>${extra}</span>`
    ).join("");
  }

  function renderExtractionResults(results) {
    S.extractionResults = results;
    const head = $("#extractionHead");
    const body = $("#extractionTableBody");
    renderExtractionGroundingSummary(results);

    if (!results.length) {
      head.innerHTML = "";
      body.innerHTML = `<tr><td>
        <div class="empty-state">
          <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3" y="3" width="18" height="18" rx="2" ry="2"/><line x1="3" y1="9" x2="21" y2="9"/><line x1="9" y1="21" x2="9" y2="9"/></svg>
          <h3>${localized("noExtractionData", "No Extraction Data")}</h3>
          <p>${localized("noExtractionDataHelp", "Run full-text processing on PDFs to extract data.")}</p>
        </div>
      </td></tr>`;
      return;
    }

    const keys = [...new Set(results.flatMap(primaryExtractionFields))];
    head.innerHTML = `<th scope="col" data-i18n="file">${t("file", "File")}</th>${keys.map((name) => `<th scope="col">${escHtml(name.replace(/_/g, " "))}</th>`).join("")}
      <th scope="col" data-i18n="evidence">${t("evidence", "Evidence")}</th><th scope="col" data-i18n="inspect">${t("inspect", "Inspect")}</th>`;

    body.innerHTML = results.map((result, index) => {
      const filename = result.display_filename || result.filename || "";
      const fields = result.fields || {};
      const cells = keys.map((name) => {
        const evidence = result.evidence_grounding?.[name];
        if (!evidence && !Object.hasOwn(fields, name)) return "<td>—</td>";
        return `<td${evidenceStatus(evidence).review ? ' class="extraction-cell-review"' : ""}>
          <div class="extraction-value">${escHtml(String(fields[name] ?? "—"))}</div>
          <div class="evidence-trace">${evidenceBadge(evidence)}${evidencePageLinks(result, evidence)}</div>
        </td>`;
      });
      return `<tr class="extraction-row" data-extraction-index="${index}">
        <td class="extraction-file">${filename ? escHtml(filename) : localized("paper", "Paper")}</td>${cells.join("")}
        <td>${paperEvidenceChip(result)}</td>
        <td><button class="btn btn-secondary btn-sm" type="button" ${filename ? `data-i18n-aria-label="inspectPaper" aria-label="${escHtml(t("inspectPaper", "Inspect {file}", { file: filename }))}" ${translationVars({ file: filename })}` : ""} data-i18n="inspect">${t("inspect", "Inspect")}</button></td>
      </tr>`;
    }).join("") + `<tr id="extractionNoMatches" hidden><td colspan="${keys.length + 3}">
        <div class="empty-state"><h3>${localized("noExtractionMatches", "No matching papers")}</h3><p>${localized("noExtractionMatchesHelp", "Change the search text or turn off Needs Review Only.")}</p></div>
      </td></tr>`;
    filterExtractionResults();
  }

  function filterExtractionResults() {
    const noMatches = $("#extractionNoMatches");
    if (!noMatches) return;
    const search = $("#extractionSearchInput").value.trim().toLowerCase();
    const reviewOnly = $("#extractionNeedsReviewOnly").checked;
    let visible = 0;
    $$("#extractionTableBody [data-extraction-index]").forEach((row) => {
      const result = S.extractionResults[Number(row.dataset.extractionIndex)];
      const matchesReview = !reviewOnly || Object.values(result.evidence_grounding || {}).some((item) => evidenceStatus(item).review);
      const fields = result.fields || {};
      const fieldLabels = primaryExtractionFields(result).map((name) => name.replace(/_/g, " "));
      const matchesSearch = !search || [result.display_filename, result.filename, ...fieldLabels, ...Object.values(fields)]
        .some((value) => String(value ?? "").toLowerCase().includes(search));
      row.hidden = !(matchesReview && matchesSearch);
      if (!row.hidden) visible++;
    });
    noMatches.hidden = visible > 0;
  }

  function showExtractionModal(result, returnFocus) {
    const fileUrl = pdfFileUrl(result.server_filename || result.filename);
    const time = typeof result.processing_time === "number" ? `${result.processing_time.toFixed(2)} s` : "—";
    const fields = result.fields || {};
    const cards = primaryExtractionFields(result).map((name) => {
      const evidence = result.evidence_grounding?.[name];
      const status = evidenceStatus(evidence);
      const answer = Object.hasOwn(fields, name) ? fields[name] ?? "—" : "—";
      const quote = fields[`${name}_quote`];
      const quoteMissing = ["no_excerpt", "not_reported"].includes(evidence?.status);
      const fragments = quoteMissing || quote == null || quote === "" ? [] : String(quote).split(" ... ");
      return `<section class="extraction-evidence-card${status.review ? " extraction-cell-review" : ""}">
        <div class="extraction-evidence-heading"><h4>${escHtml(name.replace(/_/g, " "))}</h4>
          <div class="evidence-trace">${evidenceBadge(evidence)}${evidencePageLinks(result, evidence, true)}</div>
        </div>
        ${status.detail ? `<p class="extraction-evidence-note info-muted" data-i18n="${status.detailKey}">${escHtml(t(status.detailKey, status.detail))}</p>` : ""}
        <div class="detail-label">${localized("extractedAnswer", "Extracted answer")}</div>
        <div class="extraction-full-answer">${escHtml(String(answer))}</div>
        <div class="detail-label">${localized("verbatimQuote", "Verbatim quote")}</div>
        ${fragments.length ? `<blockquote class="extraction-quote">${fragments.map((fragment) => `<p>${escHtml(fragment)}</p>`).join(`<span class="extraction-quote-gap" data-i18n-aria-label="omittedQuote" aria-label="${escHtml(t("omittedQuote", "Omitted text"))}">…</span>`)}</blockquote>` : `<p class="info-muted">${localized("noQuote", "No quote recorded.")}</p>`}
      </section>`;
    }).join("");
    const html = `<div class="extraction-modal-meta">
        ${fileUrl ? `<a class="btn btn-secondary btn-sm" href="${escHtml(fileUrl)}" target="_blank" rel="noopener">${localized("openPdf", "Open PDF")}</a>` : ""}
        <span>${localized("evidenceTime", "Processing time {time}", { time })}</span><span>${localized("evidenceTokens", "Tokens used {count}", { count: formatNumber(result.api_tokens_used) })}</span>${paperEvidenceChip(result)}
      </div>${cards}`;
    const title = result.display_filename || result.filename;
    openDetailModal(title || t("extractionEvidence", "Extraction Evidence"), html, returnFocus, true);
    if (!title) setLocalizedText($("#modalTitle"), "extractionEvidence", "Extraction Evidence");
  }

  function updateProcessingSummary(screening) {
    if (!screening.length) return;
    const total = screening.length;
    let inc = 0, exc = 0;
    screening.forEach((r) => {
      const d = (r.decision || "").toLowerCase();
      if (d.includes("include")) inc++;
      if (d.includes("exclude")) exc++;
    });

    $("#processingIdentified").textContent = total;
    $("#processingScreened").textContent = total;
    $("#processingIncluded").textContent = inc;
    $("#processingExcluded").textContent = exc;
  }

  function filterResults() {
    const decision = $("#decisionFilter").value;
    const search = ($("#searchResults").value || "").toLowerCase();
    $$("#screeningTableBody tr").forEach((row) => {
      const matchDecision = !decision || row.dataset.decision === decision;
      const matchSearch = !search || (row.dataset.search || "").includes(search);
      row.style.display = matchDecision && matchSearch ? "" : "none";
    });
  }

  function showDetailModal(result) {
    let html = "";

    const fields = [
      ["decision", "Decision", result.decision, decisionBadge],
      ["stage", "Stage", result.stage, screeningStage],
      ["reasoning", "Reasoning", result.reasoning],
      ["notes", "Notes", result.notes],
      ["error", "Error", result.error],
      ["extractionStatus", "Extraction Status", result.extraction_status, pdfTextStatus],
      ["screeningTime", "Processing Time", result.processing_time ? result.processing_time.toFixed(2) + "s" : "—"],
      ["screeningTokens", "Tokens Used", formatNumber(result.api_tokens_used)],
      ["textLength", "Text Length", formatNumber(result.text_length)],
    ];

    fields.forEach(([key, label, value, render = (value) => escHtml(String(value))]) => {
      if (value) {
        html += `<div class="detail-row">
          <div class="detail-label" data-i18n="${key}">${t(key, label)}</div>
          <div class="detail-value">${render(value)}</div>
        </div>`;
      }
    });

    const title = result.display_filename || result.filename;
    openDetailModal(title || t("paperDetails", "Paper Details"), html);
    if (!title) setLocalizedText($("#modalTitle"), "paperDetails", "Paper Details");
  }

  async function exportProcessing(which) {
    try {
      const resp = await api("/api/processing/export", {
        method: "POST",
        body: { which },
      });
      if (!resp.ok) {
        const err = await resp.json();
        showToast(t("exportFailure", "Export failed: {message}", { message: err.error || t("unknownError", "Unknown error") }), "error");
        return;
      }
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${which}_results.xlsx`;
      a.click();
      URL.revokeObjectURL(url);
      showToast(t("exportOk", "Export successful!"), "success");
    } catch (e) {
      showToast(t("exportFailure", "Export failed: {message}", { message: e.message }), "error");
    }
  }

  // ═══════════════════════════════════════════════════════════════════════
  // Modal
  // ═══════════════════════════════════════════════════════════════════════
  let modalReturnFocus = null;

  function openDetailModal(title, content, returnFocus = document.activeElement, expanded = false) {
    const modal = $("#detailModal");
    setLocalizedText($("#modalTitle"), "", title);
    $("#modalBody").innerHTML = content;
    $("#modalBody").scrollTop = 0;
    modal.querySelector(".modal").classList.toggle("modal-extraction", expanded);
    modalReturnFocus = returnFocus;
    modal.classList.add("open");
    $("#modalClose").focus();
  }

  function initModal() {
    const modal = $("#detailModal");
    const close = () => {
      modal.classList.remove("open");
      modalReturnFocus?.focus();
      modalReturnFocus = null;
    };
    $("#modalClose").addEventListener("click", close);
    modal.addEventListener("click", (e) => {
      if (e.target === modal) close();
    });
    document.addEventListener("keydown", (e) => {
      if (!modal.classList.contains("open")) return;
      if (e.key === "Escape") close();
      if (e.key !== "Tab") return;
      const focusable = [...modal.querySelectorAll("button:not(:disabled), a[href]")];
      const first = focusable[0];
      const last = focusable.at(-1);
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    });
  }

  // ═══════════════════════════════════════════════════════════════════════
  // Settings persistence
  // ═══════════════════════════════════════════════════════════════════════
  async function loadSettings() {
    try {
      const resp = await api("/api/settings");
      const data = await resp.json();
      if (data.provider) {
        $("#providerSelect").value = data.provider;
        onProviderChange();
      }
      if (data.model) {
        setTimeout(() => { $("#modelSelect").value = data.model; }, 100);
      }
      if (data.base_url) {
        $("#baseUrlInput").value = data.base_url;
      }
      if (data.custom_model) {
        $("#customModelInput").value = data.custom_model;
        updateCustomModelUI();
      }
      if (data.screening_criteria) {
        $("#screenCriteria").value = data.screening_criteria;
      }
      if (S.fieldSpecsRevision === 0 && Array.isArray(data.extraction_field_specs)) {
        S.fieldSpecs = data.extraction_field_specs.filter((spec) => typeof spec?.name === "string" && spec.name.trim())
          .map(({ name, include, exclude }) => ({
            name: name.trim(),
            include: typeof include === "string" ? include : "",
            exclude: typeof exclude === "string" ? exclude : "",
          }));
        $("#extractionFields").value = S.fieldSpecs.map(({ name }) => name).join("\n");
        renderFieldSpecs();
      }
    } catch (e) { /* no saved settings */ }
  }

  let settingsSaveTimer = null;
  let settingsSaveRequest = Promise.resolve();

  function queueSettingsSave() {
    clearTimeout(settingsSaveTimer);
    settingsSaveTimer = setTimeout(flushSettingsSave, 300);
  }

  function flushSettingsSave(keepalive = false) {
    if (settingsSaveTimer === null) return;
    clearTimeout(settingsSaveTimer);
    settingsSaveTimer = null;
    const body = {
      provider: $("#providerSelect").value,
      model: $("#modelSelect").value,
      custom_model: ($("#customModelInput").value || "").trim(),
      base_url: $("#baseUrlInput").value,
      screening_criteria: $("#screenCriteria").value,
      extraction_field_specs: S.fieldSpecs.map((spec) => ({ ...spec })),
    };
    settingsSaveRequest = settingsSaveRequest.then(() =>
      api("/api/settings", { method: "POST", body, keepalive })
    ).catch(() => {});
  }

  function autoSaveSettings() {
    $("#providerSelect").addEventListener("change", queueSettingsSave);
    $("#modelSelect").addEventListener("change", queueSettingsSave);
    $("#customModelInput").addEventListener("blur", queueSettingsSave);
    $("#screenCriteria").addEventListener("blur", queueSettingsSave);
    $("#extractionFields").addEventListener("change", () => flushSettingsSave());
    $("#fieldGuidanceList").addEventListener("change", () => flushSettingsSave());
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") flushSettingsSave(true);
    });
  }

  // ═══════════════════════════════════════════════════════════════════════
  // Enhance buttons — use the user's LLM to improve screening criteria and prompts
  // ═══════════════════════════════════════════════════════════════════════
  function initEnhanceButtons() {
    // Each .btn-enhance carries data-target (textarea id) and data-type (api field type)
    $$(".btn-enhance").forEach((btn) => {
      // Revert buttons
      const barId = btn.dataset.target + "RevertBar";
      const bar   = $(`#${barId}`);
      if (bar) {
        const revertBtn = bar.querySelector(".btn-revert");
        if (revertBtn) {
          revertBtn.addEventListener("click", () => {
            const ta = $(`#${revertBtn.dataset.target}`);
            const savedKey = `__enhance_orig_${revertBtn.dataset.target}`;
            if (ta && ta.dataset[savedKey.replace("__enhance_orig_", "enhanceOrig")]) {
              ta.value = ta.dataset[savedKey.replace("__enhance_orig_", "enhanceOrig")];
              delete ta.dataset[savedKey.replace("__enhance_orig_", "enhanceOrig")];
            }
            bar.style.display = "none";
          });
        }
      }

      btn.addEventListener("click", async () => {
        const targetId = btn.dataset.target;
        const ftype    = btn.dataset.type;
        const ta       = $(`#${targetId}`);
        const revertBar = $(`#${targetId}RevertBar`);
        if (!ta) return;

        const content = ta.value.trim();
        if (!content) {
          showToast(t("enhanceEmpty", "Write something first — the field is empty."), "error");
          return;
        }

        // Collect current AI config
        const provider = $("#providerSelect").value;
        const apiKey   = $("#apiKeyInput").value.trim();
        const model    = getActiveModel();
        const baseUrl  = $("#baseUrlInput").value.trim();

        if (!provider || !apiKey) {
          showToast(t("enhanceConfigRequired", "Set up your AI provider in Stage 1 first."), "error");
          return;
        }

        // Save original for revert
        ta.dataset.enhanceOrig = ta.value;
        if (revertBar) revertBar.style.display = "none";

        // Loading state
        setButtonLoading(btn, true, "enhancing", "Enhancing…");
        ta.classList.add("enhancing");

        try {
          const resp = await api("/api/enhance", {
            method: "POST",
            body: {
              content,
              type:     ftype,
              provider,
              api_key:  apiKey,
              model,
              base_url: baseUrl || undefined,
            },
          });
          const data = await resp.json();
          if (data.error) throw new Error(data.error);

          ta.value = data.enhanced;
          // Trigger change so auto-save picks it up
          ta.dispatchEvent(new Event("input", { bubbles: true }));

          if (revertBar) revertBar.style.display = "flex";
          showToast(t("enhanceOk", "Content enhanced successfully!"), "success");
        } catch (e) {
          // Restore original on failure
          ta.value = ta.dataset.enhanceOrig || ta.value;
          showToast(t("enhanceError", "Enhance failed: {message}", { message: e.message }), "error");
        } finally {
          ta.classList.remove("enhancing");
          setButtonLoading(btn, false);
        }
      });
    });
  }

  // ═══════════════════════════════════════════════════════════════════════
  // Help drawer
  // ═══════════════════════════════════════════════════════════════════════
  function initHelp() {
    const drawer   = $("#helpDrawer");
    const backdrop = $("#helpBackdrop");
    const trigger  = $("#helpTrigger");
    const closeBtn = $("#helpClose");

    if (!drawer) return;

    function openHelp() {
      drawer.classList.add("open");
      backdrop.classList.add("open");
      drawer.setAttribute("aria-hidden", "false");
      closeBtn.focus();
    }
    function closeHelp() {
      drawer.classList.remove("open");
      backdrop.classList.remove("open");
      drawer.setAttribute("aria-hidden", "true");
      trigger && trigger.focus();
    }

    trigger  && trigger.addEventListener("click", openHelp);
    closeBtn && closeBtn.addEventListener("click", closeHelp);
    backdrop && backdrop.addEventListener("click", closeHelp);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && drawer.classList.contains("open")) closeHelp();
    });

    // Topic switching
    $$(".help-nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const topic = btn.dataset.topic;
        $$(".help-nav-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        $$(".help-topic").forEach((s) => s.classList.remove("active"));
        const panel = $(`#htopic-${topic}`);
        if (panel) {
          panel.classList.add("active");
          // scroll content area to top
          const content = $("#helpContent");
          if (content) {
            content.dataset.topic = topic;
            content.scrollTop = 0;
          }
        }
      });
    });
  }

  // ═══════════════════════════════════════════════════════════════════════
  // Init
  // ═══════════════════════════════════════════════════════════════════════
  function initLanguage() {
    const i18n = globalThis.SLR_I18N;
    if (!i18n) return;
    $("#langToggleBtn")?.addEventListener("click", () => {
      i18n.setLang(i18n.getLang() === "zh" ? "en" : "zh");
    });
    i18n.onChange(() => {
      renderExtractionGroundingSummary(S.extractionResults);
      if (!S.workspace) return;
      renderWorkspaceProgress();
      if (S.lastQueueMeta) renderReviewQueueContext(S.lastQueueMeta);
    });
    i18n.applyTranslations();
  }

  document.addEventListener("DOMContentLoaded", async () => {
    initLanguage();
    initStages();
    initWorkspace();
    initConfigHandlers();
initRefUpload();
    initImportSummaryActions();
    initRefActions();
    initRefListControls();
    initScreening();
    initPdfUpload();
    initFieldGuidance();
    initProcessing();
    initResults();
    initModal();
    initHelp();
    initEnhanceButtons();

    await loadProviders();
    await loadSettings();
    await refreshWorkspaceState();
    autoSaveSettings();
  });
})();
