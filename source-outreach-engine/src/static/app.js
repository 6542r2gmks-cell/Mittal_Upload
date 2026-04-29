const state = {
  modules: [],
  currentModule: "pipeline",
  rows: [],
  filteredRows: [],
  selectedRow: null,
  selectedIds: new Set(),
  summary: null,
  detailTab: "overview",
  detailData: null,
  discoveryRuns: [],
  discoverySources: [],
  includeDiscardedCandidates: false,
  llmCooldownUntilMs: 0,
  llmCooldownMessage: "",
  latestSyncOperation: null,
  showAddOrgContactForm: false,
  addContactContextKey: "",
};

const q = (id) => document.getElementById(id);
const qa = (selector) => Array.from(document.querySelectorAll(selector));
const esc = (value) => String(value ?? "")
  .replaceAll("&", "&amp;")
  .replaceAll("<", "&lt;")
  .replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;")
  .replaceAll("'", "&#39;");

async function apiGet(url) {
  const response = await fetch(url);
  const payload = await response.json();
  if (!response.ok || !payload.ok) {
    const message = payload?.error?.message || response.statusText;
    const details = payload?.error?.details || {};
    handleLlmUnavailable(payload?.error?.code, message, details);
    setStatus(message);
    throw new Error(message);
  }
  return payload.data;
}

async function apiPost(url, payload) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload || {}),
  });
  const body = await response.json();
  if (!response.ok || !body.ok) {
    const message = body?.error?.message || response.statusText;
    const details = body?.error?.details || {};
    handleLlmUnavailable(body?.error?.code, message, details);
    setStatus(message);
    throw new Error(message);
  }
  return body.data;
}

function llmCooldownActive() {
  return Number(state.llmCooldownUntilMs || 0) > Date.now();
}

function handleLlmUnavailable(code, message, details = {}) {
  if (code !== "llm_unavailable") return;
  const retryAfterSeconds = Number(details?.retry_after_seconds || 0);
  if (retryAfterSeconds > 0) {
    state.llmCooldownUntilMs = Date.now() + retryAfterSeconds * 1000;
    state.llmCooldownMessage = message || "Draft generation is currently in cooldown.";
    window.setTimeout(() => {
      if (!llmCooldownActive()) {
        state.llmCooldownMessage = "";
        updateActionState();
      }
    }, retryAfterSeconds * 1000 + 250);
  } else {
    state.llmCooldownUntilMs = Date.now() + 60000;
    state.llmCooldownMessage = message || "Draft generation is currently unavailable.";
  }
  setStatus(state.llmCooldownMessage);
  updateActionState();
}

function moduleConfig(name) {
  return {
    "today-queue": { url: "/api/today-queue", title: "Today Queue", description: "Work the highest-priority operator tasks across discovery, drafts, and replies from one list.", primary: true },
    "pipeline": { url: "/api/pipeline", title: "Pipeline", description: "Inspect thread health, exceptions, and pipeline state across the workspace.", primary: false },
    "draft-studio": { url: "/api/drafts", title: "Draft Studio", description: "Review, tighten, and stage only the drafts that are truly ready.", primary: true },
    "response-monitor": { url: "/api/responses", title: "Response Monitor", description: "Verify real replies, clear mismatches, and keep transactional noise out of operator review.", primary: true },
    "discovery-lab": { url: "/api/discovery/candidates", title: "Discovery Lab", description: "Triage new organizations, capture missing emails, and decide what is ready to promote.", primary: true },
    "form-queue": { url: "/api/forms", title: "Contact Form Sprint", description: "Move through validated form-only leads quickly: build copy, open the form, submit, and advance.", primary: true },
    "suppression-manager": { url: "/api/suppressions", title: "Suppression", description: "View and maintain the suppression list.", primary: false },
    "raw-data": { url: "/api/raw/csv", title: "Raw Data", description: "Inspect exports and raw data sources when needed.", primary: false },
  }[name];
}

function rowSelectionId(row) {
  if (row.review_id) return Number(row.review_id);
  if (row.draft_id) return Number(row.draft_id);
  if (row.thread_id) return Number(row.thread_id);
  return Number(row.contact_id || row.id || 0);
}

function rowSelectionType(row) {
  if (row.review_id) return "review";
  if (row.draft_id) return "draft";
  if (row.thread_id) return "thread";
  if (row.contact_id) return "contact";
  if (row.id) return "record";
  return "record";
}

function rowSelectionKey(row) {
  return `${rowSelectionType(row)}:${rowSelectionId(row)}`;
}

async function restoreSelectionAfterRefresh(selectionKey = "", fallbackContactId = 0) {
  const match = state.rows.find((row) => rowSelectionKey(row) === selectionKey)
    || state.rows.find((row) => Number(row.contact_id || row.id || 0) === Number(fallbackContactId || 0))
    || state.filteredRows[0]
    || state.rows[0]
    || null;
  state.selectedRow = match;
  await renderDetail();
  renderTable();
}

function rowStage(row) {
  return row.thread_status || row.workflow_stage || row.status || row.decision || row.auto_outcome || row.reply_outcome || "record";
}

function sourceDomain(row) {
  const explicit = String(row.domain || "").trim().toLowerCase();
  if (explicit) return explicit;
  const source = String(row.source_url || "").trim();
  if (!source) return "unknown-source";
  try {
    return new URL(source).hostname.replace(/^www\./, "").toLowerCase() || "unknown-source";
  } catch {
    return "unknown-source";
  }
}

function normalizeOrganizationKey(value) {
  return String(value || "")
    .toLowerCase()
    .replaceAll("&", " and ")
    .replace(/[^a-z0-9]+/g, " ")
    .replace(/\b(the|inc|llc|ltd|co|company|magazine|museum|center|centre)\b/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function discoveryEmailRank(email) {
  const local = String(email || "").split("@")[0].toLowerCase();
  if (!local) return -100;
  let score = 20;
  if (["press", "media", "editor", "editorial", "communications", "communication", "programs", "education", "outreach"].includes(local)) score += 12;
  if (["info", "hello", "contact", "team", "news", "support"].includes(local)) score -= 4;
  if (["security", "privacy", "legal", "records", "foia", "subscriptions", "orders", "tickets", "webmaster", "complaint", "complaints", "hotline"].includes(local)) score -= 14;
  if (/(complaint|complaints|security|privacy|foia|records|webmaster)/.test(local)) score -= 10;
  if (/[._]/.test(local)) score += 2;
  return score;
}

function moduleColumns(name) {
  const config = {
    "today-queue": ["organization", "email", "operator_state", "queue_kind", "why_here", "recommended_action"],
    "pipeline": ["organization", "contact_name", "primary_email", "operator_state", "success_state", "next_followup_due_at", "recommended_action", "thread_reason"],
    "draft-studio": ["organization", "contact_name", "email", "operator_state", "touch_type", { key: "draft_status_label", label: "draft stage" }, { key: "draft_provenance_label", label: "copy source" }, "recommended_action", "subject", "updated_at"],
    "response-monitor": ["crm_organization", "crm_email", "reply_from_email", "last_response_at", "review_bucket", "reply_excerpt", "classification_reason", "recommended_action", "draft_blocked"],
    "discovery-lab": [
      { key: "organization", label: "organization" },
      { key: "website", label: "website" },
      { key: "email", label: "email" },
      { key: "contact_name", label: "contact" },
      { key: "contact_quality_label", label: "contact quality" },
      { key: "operator_state", label: "state" },
      { key: "subcategory", label: "subcategory" },
      { key: "confidence_score", label: "confidence" },
      { key: "recommended_action", label: "next step" },
    ],
    "form-queue": [
      "organization",
      { key: "source_url", label: "contact form" },
      "thread_status",
      "operator_state",
      "recommended_action",
      "last_contacted_at",
    ],
    "suppression-manager": ["organization", "email", "domain", "reason", "created_at"],
    "raw-data": ["name", "location", "kind"],
  };
  return config[name] || Object.keys(state.filteredRows[0] || {}).slice(0, 8);
}

function columnKey(column) {
  return typeof column === "string" ? column : column.key;
}

function columnLabel(column) {
  return typeof column === "string" ? column.replaceAll("_", " ") : column.label || column.key.replaceAll("_", " ");
}

function columnValue(row, key) {
  if (!row) return "";
  if (key === "website") return row.website_url || row.website || row.source_url || row.contact_url || "";
  if (key === "email") return row.email || row.primary_email || "";
  if (key === "draft_status_label") return row.draft_status_label || "";
  if (key === "draft_provenance_label") return row.draft_provenance_label || "";
  if (key === "crm_organization") return row.crm_organization || row.organization || "";
  if (key === "crm_email") return row.crm_email || row.email || row.primary_email || "";
  if (key === "reply_from_email") return row.reply_from_email || "";
  if (key === "contact") return row.contact_name || row.contact || "";
  if (key === "state") return row.state || row.decision || row.status || row.workflow_stage || row.auto_outcome || row.reply_outcome || "";
  if (key === "confidence_score") return row.confidence_score ?? row.confidence ?? "";
  if (key === "contact_quality_label") return row.contact_quality_label || "";
  if (key === "source_url") return row.source_url || row.contact_url || "";
  return row[key];
}

function discoveryLeadState(row) {
  return row.state || row.decision || row.status || row.workflow_stage || row.auto_outcome || row.reply_outcome || "";
}

function discoveryLeadSummaryItems(row) {
  const validationPage = row.source_url || row.contact_url || row.website_url || row.website || "";
  return [
    ["Organization", row.organization || ""],
    ["Website", row.website_url || row.website || row.source_url || row.contact_url || ""],
    ["Validation page", validationPage],
    ["Email", row.email || row.primary_email || ""],
    ["Contact", row.contact_name || ""],
    ["Contact quality", row.contact_quality_label || ""],
    ["Quality reason", row.contact_quality_reason || ""],
    ["Best org email", row.org_best_email || row.email || ""],
    ["Org leads", row.org_contact_count || 1],
    ["Already contacted", row.already_contacted ? "yes" : "no"],
    ["Subcategory", row.subcategory || ""],
    ["Playbook", row.segment_playbook_label || ""],
    ["Confidence", row.confidence_score ?? row.confidence ?? ""],
    ["State", row.operator_state || discoveryLeadState(row)],
    ["Why this is here", row.why_here || ""],
    ["Recommended action", row.recommended_action || ""],
  ];
}

function humanizeQueueKind(value) {
  return {
    reply_needs_verification: "Reply needs verification",
    ready_to_promote: "Ready to promote",
    promoted_no_draft: "Promoted/no draft",
    ready_to_stage: "Ready to stage",
    needs_review: "Needs review",
    response_attention: "Response attention",
  }[String(value || "")] || String(value || "").replaceAll("_", " ");
}

function humanizeOperatorState(value) {
  return {
    ready_to_promote: "ready to promote",
    promoted_no_draft: "promoted/no draft",
    needs_review: "needs review",
    ready_to_stage: "ready to stage",
    ready_to_send: "ready to send",
    needs_verification: "needs verification",
    ignored_noise: "ignored noise",
    rejected_unmatched: "rejected unmatched",
    needs_followup: "needs follow-up",
    follow_up_due: "follow-up due",
  }[String(value || "")] || String(value || "").replaceAll("_", " ");
}

function humanizeDraftProvenance(value) {
  return {
    llm: "LLM",
    llm_cached: "LLM cached",
    fallback: "Fallback",
    generated: "Generated",
    manual: "Manual",
  }[String(value || "")] || String(value || "").replaceAll("_", " ");
}

function formatCell(key, value) {
  if (["decision", "workflow_stage", "draft_status", "auto_outcome", "status", "reply_outcome", "state", "operator_state", "resulting_thread_status", "success_state", "review_bucket"].includes(key)) {
    const label = key === "operator_state"
      ? humanizeOperatorState(value)
      : key === "review_bucket"
        ? humanizeOperatorState(value)
        : String(value || "");
    return `<span class="pill ${esc(String(value || ""))}">${esc(label)}</span>`;
  }
  if (["thread_status", "success_state", "touch_type"].includes(key)) {
    return `<span class="pill ${esc(String(value || ""))}">${esc(value)}</span>`;
  }
  if (key === "draft_status_label") {
    const raw = String(value || "").toLowerCase().replaceAll(" ", "_");
    return `<span class="pill light ${esc(raw)}">${esc(String(value || ""))}</span>`;
  }
  if (key === "draft_provenance_label") {
    const raw = String(value || "").toLowerCase().replaceAll(" ", "_");
    return `<span class="pill light ${esc(raw)}">${esc(String(value || ""))}</span>`;
  }
  if (key === "contact_quality_label") {
    const raw = String(value || "").toLowerCase().replaceAll(" ", "_");
    return `<span class="pill light ${esc(raw)}">${esc(String(value || ""))}</span>`;
  }
  if (key === "queue_kind") {
    return `<span class="pill light ${esc(String(value || ""))}">${esc(humanizeQueueKind(value))}</span>`;
  }
  if (key === "draft_blocked") {
    return `<span class="pill ${value ? "declined" : "queued"}">${value ? "blocked" : "open"}</span>`;
  }
  if (key === "website") {
    const url = String(value?.website_url || value?.source_url || value?.website || value?.contact_url || value || "");
    const label = String(value?.website_label || value?.website_url || value?.source_url || value?.website || value?.contact_url || value || "");
    return url ? `<a href="${esc(url)}" data-external="true" target="_blank" rel="noopener">${esc(label)}</a>` : "";
  }
  if (["email", "crm_email", "reply_from_email"].includes(key)) {
    const text = String(value ?? "");
    return text ? `<a href="mailto:${esc(text)}" data-external="true">${esc(text)}</a>` : "";
  }
  if (key === "source_url") {
    const text = String(value ?? "");
    return text ? `<a href="${esc(text)}" data-external="true" target="_blank" rel="noopener">${esc(text)}</a>` : "";
  }
  const text = String(value ?? "");
  const wide = ["subject", "notes", "source_url", "decision_reason", "next_action", "thread_reason", "recommended_action", "why_here", "classification_reason", "reply_excerpt"].includes(key);
  return `<span class="${wide ? "cell-wide" : "cell-standard"}" title="${esc(text)}">${esc(text)}</span>`;
}

function socialSignalLabel(row) {
  const text = String(row?.evidence_snippet || row?.notes || "");
  const match = text.match(/Social signals:\s*([^.]*)/i);
  return match ? match[1].trim() : "";
}

function discoveryGroups(rows) {
  const groups = new Map();
  for (const row of rows) {
    const domain = sourceDomain(row);
    if (!groups.has(domain)) {
      groups.set(domain, []);
    }
    groups.get(domain).push(row);
  }
  return [...groups.entries()]
    .map(([domain, items]) => ({
      domain,
      items: items.sort((a, b) => (b.confidence_score || 0) - (a.confidence_score || 0) || String(a.organization || "").localeCompare(String(b.organization || ""))),
    }))
    .sort((a, b) => b.items.length - a.items.length || a.domain.localeCompare(b.domain));
}

function organizationGroupKey(row) {
  const organization = String(row.organization || "").trim();
  return normalizeOrganizationKey(organization) || sourceDomain(row) || "unknown-organization";
}

function organizationGroups(rows) {
  const groups = new Map();
  for (const row of rows) {
    const key = organizationGroupKey(row);
    if (!groups.has(key)) {
      groups.set(key, []);
    }
    groups.get(key).push(row);
  }
  return [...groups.entries()]
    .map(([organizationKey, items]) => ({
      organizationKey,
      organization: items
        .map((item) => String(item.organization || "").trim())
        .filter(Boolean)
        .sort((a, b) => b.length - a.length)[0] || items[0]?.website_label || sourceDomain(items[0]) || "Unknown organization",
      items: items.sort((a, b) =>
        discoveryEmailRank(b.email) - discoveryEmailRank(a.email)
        || (b.confidence_score || 0) - (a.confidence_score || 0)
        || String(a.email || "").localeCompare(String(b.email || ""))
      ),
    }))
    .sort((a, b) => {
      const aBest = Math.max(...a.items.map((item) => item.confidence_score || 0), 0);
      const bBest = Math.max(...b.items.map((item) => item.confidence_score || 0), 0);
      return bBest - aBest || b.items.length - a.items.length || a.organization.localeCompare(b.organization);
    });
}

function setStatus(message) {
  q("statusBox").textContent = typeof message === "string" ? message : JSON.stringify(message, null, 2);
}

function autoReviewSummary(operation) {
  if (!operation) return {};
  const raw = operation.summary || {};
  return raw?.result || raw;
}

function autoReviewStatusMessage(operation) {
  const summary = autoReviewSummary(operation);
  const counts = summary.counts || {};
  if ((operation?.status || "") === "running") {
    const current = summary.current_item || {};
    const currentLabel = current.organization || current.validation_url || "queued discovery sites";
    return `Auto reviewing discovery backlog: ${summary.processed || 0}/${summary.total_candidates || 0} checked. Current: ${currentLabel}`;
  }
  if ((operation?.status || "") === "failed") {
    return operation?.error_message || "Discovery auto review failed.";
  }
  return `Auto review completed: ${counts.ready_to_promote || 0} ready to promote, ${counts.contact_form_ready || 0} contact forms prepared, ${counts.direct_contacts_added || 0} stale rows replaced, ${counts.retry_later || 0} retry later.`;
}

function syncSummary(operation) {
  if (!operation) return {};
  const raw = operation.summary || {};
  if (operation.operation_type === "sync_workspace" && raw?.result && !raw?.steps) {
    return raw.result;
  }
  return raw;
}

function syncOverallStatus(operation) {
  if (!operation) return "idle";
  return String(syncSummary(operation).overall_status || operation.status || "idle");
}

function syncStepLabel(step) {
  return {
    sync_workspace: "Syncing workspace",
    sync_sent: "Syncing sent mail",
    sync_inbox: "Syncing inbox",
    review: "Refreshing review state",
  }[step] || step || "Syncing workspace";
}

function formatStamp(value) {
  if (!value) return "";
  try {
    return new Date(value).toLocaleString();
  } catch {
    return String(value);
  }
}

function renderSyncStatus(operation = state.latestSyncOperation) {
  const card = q("syncStatusCard");
  if (!card) return;
  const visible = ["today-queue", "draft-studio", "response-monitor"].includes(state.currentModule);
  card.hidden = !visible;
  if (!visible) return;

  state.latestSyncOperation = operation || null;
  const summary = syncSummary(operation);
  const overall = syncOverallStatus(operation);
  const currentStep = summary.current_step || operation?.operation_type || "";
  const steps = Array.isArray(summary.steps) ? summary.steps : [];
  const title = q("syncStatusTitle");
  const meta = q("syncStatusMeta");
  const pill = q("syncStatusPill");
  const stepsBox = q("syncStatusSteps");

  card.classList.remove("running", "completed", "partial_failure", "failed", "idle");
  card.classList.add(overall || "idle");
  pill.textContent = overall.replaceAll("_", " ");
  pill.className = `pill light ${esc(overall)}`;

  if (!operation) {
    title.textContent = "Workspace sync is idle";
    meta.textContent = "No mailbox sync has been run yet. Use Sync Workspace to reconcile sent mail, inbox replies, and review state in one pass.";
    stepsBox.innerHTML = "";
    return;
  }

  if (overall === "running") {
    title.textContent = currentStep ? syncStepLabel(currentStep) : "Syncing workspace";
  } else if (overall === "partial_failure") {
    title.textContent = "Workspace sync finished with partial failures";
  } else if (overall === "failed") {
    title.textContent = "Workspace sync failed";
  } else {
    title.textContent = "Workspace sync completed";
  }

  const started = formatStamp(summary.started_at || operation.started_at);
  const completed = formatStamp(summary.completed_at || operation.completed_at);
  const metaBits = [];
  if (started) metaBits.push(`Started ${started}`);
  if (completed) metaBits.push(`Completed ${completed}`);
  if (overall === "running" && currentStep) metaBits.push(`Current step: ${syncStepLabel(currentStep)}`);
  if (operation.recovery_reason) metaBits.push(operation.recovery_reason);
  if (!metaBits.length) metaBits.push("No sync timing is available yet.");
  meta.textContent = metaBits.join(" • ");

  stepsBox.innerHTML = steps.length ? steps.map((step) => {
    const stepStatus = String(step.status || "idle");
    const spinner = stepStatus === "running" ? `<span class="sync-spinner" aria-hidden="true"></span>` : "";
    const stepSummaryText = step.error || step.summary || (stepStatus === "running" ? "Working..." : "");
    const stamps = [
      step.started_at ? `Started ${formatStamp(step.started_at)}` : "",
      step.completed_at ? `Completed ${formatStamp(step.completed_at)}` : "",
    ].filter(Boolean).join(" • ");
    return `
      <div class="sync-step-row ${esc(stepStatus)}">
        <div class="sync-step-head">
          <strong>${spinner}${esc(step.label || syncStepLabel(step.step))}</strong>
          <span class="pill light ${esc(stepStatus)}">${esc(stepStatus.replaceAll("_", " "))}</span>
        </div>
        <div class="sync-step-summary">${esc(stepSummaryText || "No details yet.")}</div>
        ${stamps ? `<div class="sync-step-times">${esc(stamps)}</div>` : ""}
      </div>
    `;
  }).join("") : `<div class="sync-step-row"><div class="sync-step-summary">No sync steps have been recorded yet.</div></div>`;
}

function todayQueueSlices(rows = state.rows) {
  const all = Array.isArray(rows) ? rows : [];
  return [
    {
      key: "",
      label: "All tasks",
      count: all.length,
      note: "Everything currently in the operator worklist.",
      apply() {
        q("decisionFilter").value = "";
        q("stageFilter").value = "";
      },
      active() {
        return !q("decisionFilter").value && !q("stageFilter").value;
      },
    },
    {
      key: "reply_needs_verification",
      label: "Needs verification",
      count: all.filter((row) => String(row.queue_kind || "") === "reply_needs_verification").length,
      note: "Replies that need a quick evidence pass.",
      apply() {
        q("decisionFilter").value = "needs_verification";
        q("stageFilter").value = "reply_needs_verification";
      },
      active() {
        return q("stageFilter").value === "reply_needs_verification";
      },
    },
    {
      key: "bounce_recovery",
      label: "Bounce recovery",
      count: all.filter((row) => String(row.queue_kind || "") === "bounce_recovery").length,
      note: "Contacts that need a replacement org email.",
      apply() {
        q("decisionFilter").value = "bounced";
        q("stageFilter").value = "bounce_recovery";
      },
      active() {
        return q("stageFilter").value === "bounce_recovery";
      },
    },
    {
      key: "ready_to_promote",
      label: "Ready to promote",
      count: all.filter((row) => String(row.queue_kind || "") === "ready_to_promote").length,
      note: "Discovery orgs ready to move into CRM.",
      apply() {
        q("decisionFilter").value = "ready_to_promote";
        q("stageFilter").value = "ready_to_promote";
      },
      active() {
        return q("stageFilter").value === "ready_to_promote";
      },
    },
    {
      key: "promoted_no_draft",
      label: "Promoted/no draft",
      count: all.filter((row) => String(row.queue_kind || "") === "promoted_no_draft").length,
      note: "Threads that still need first-touch copy.",
      apply() {
        q("decisionFilter").value = "promoted_no_draft";
        q("stageFilter").value = "promoted_no_draft";
      },
      active() {
        return q("stageFilter").value === "promoted_no_draft";
      },
    },
    {
      key: "needs_review",
      label: "Needs review",
      count: all.filter((row) => String(row.queue_kind || "") === "needs_review").length,
      note: "Drafts to tighten before approval.",
      apply() {
        q("decisionFilter").value = "needs_review";
        q("stageFilter").value = "needs_review";
      },
      active() {
        return q("stageFilter").value === "needs_review";
      },
    },
    {
      key: "ready_to_stage",
      label: "Ready to stage",
      count: all.filter((row) => String(row.queue_kind || "") === "ready_to_stage").length,
      note: "Ready-to-stage drafts that can be staged next.",
      apply() {
        q("decisionFilter").value = "";
        q("stageFilter").value = "ready_to_stage";
      },
      active() {
        return q("stageFilter").value === "ready_to_stage";
      },
    },
  ];
}

function renderTodayQueueFocus() {
  const card = q("todayQueueFocus");
  const grid = q("todayQueueFocusGrid");
  const meta = q("todayQueueFocusMeta");
  if (!card || !grid || !meta) return;
  const visible = state.currentModule === "today-queue";
  card.hidden = !visible;
  if (!visible) return;

  const slices = todayQueueSlices(state.rows);
  const focusedWork = slices.filter((slice) => slice.key).reduce((sum, slice) => sum + slice.count, 0);
  meta.textContent = `${focusedWork} focused tasks across ${state.rows.length} queue items. Start with the left-most slice that has work.`;
  grid.innerHTML = slices.map((slice) => `
    <button class="lane-focus-btn ${slice.active() ? "active" : ""}" data-today-slice="${esc(slice.key)}" type="button">
      <span class="lane-focus-label">${esc(slice.label)}</span>
      <span class="lane-focus-value">${esc(slice.count)}</span>
      <span class="lane-focus-note">${esc(slice.note)}</span>
    </button>
  `).join("");
  for (const button of qa("[data-today-slice]")) {
    button.addEventListener("click", () => {
      const slice = slices.find((item) => item.key === (button.dataset.todaySlice || ""));
      if (!slice) return;
      slice.apply();
      applyFilters();
    });
  }
}

function renderResponseAudit() {
  const card = q("responseAuditCard");
  const grid = q("responseAuditGrid");
  const meta = q("responseAuditMeta");
  if (!card || !grid || !meta) return;
  const visible = state.currentModule === "response-monitor";
  card.hidden = !visible;
  if (!visible) return;

  const rows = Array.isArray(state.rows) ? state.rows : [];
  const bucketCount = (bucket) => rows.filter((row) => String(row.review_bucket || "") === bucket).length;
  const remapped = rows.filter((row) => ["manual_remap", "manual_confirm"].includes(String(row.matched_by || ""))).length;
  const cards = [
    { label: "Needs verification", value: bucketCount("needs_verification"), note: "Plausible outreach replies that still need a human pass." },
    { label: "Confirmed replies", value: bucketCount("confirmed_replies"), note: "Canonical thread-owned replies already mapped into CRM." },
    { label: "Ignored noise", value: bucketCount("ignored_noise"), note: "Transactional or newsletter mail filtered out of operator work." },
    { label: "Rejected/unmatched", value: bucketCount("rejected_unmatched"), note: "Inbox items kept for audit but not tied to a valid outreach thread." },
    { label: "Remapped", value: remapped, note: "Replies that were confirmed or corrected manually." },
  ];
  meta.textContent = `${cards[0].value} item(s) still need verification. ${cards[2].value} noisy inbox item(s) are filtered out of the live reply queue.`;
  grid.innerHTML = cards.map((item) => `
    <div class="lane-focus-btn audit-card">
      <span class="lane-focus-label">${esc(item.label)}</span>
      <span class="lane-focus-value">${esc(item.value)}</span>
      <span class="lane-focus-note">${esc(item.note)}</span>
    </div>
  `).join("");
}

function activeModuleForRow(row) {
  if (!row) return state.currentModule;
  return row.source_module || state.currentModule;
}

function isBouncedRow(row = state.selectedRow) {
  return Boolean(row?.is_bounced || state.detailData?.is_bounced);
}

function discoveryContextRow(row = state.selectedRow) {
  return activeModuleForRow(row) === "discovery-lab" ? row : null;
}

function resetAddContactForm(row = state.selectedRow) {
  const discoveryRow = discoveryContextRow(row);
  state.addContactContextKey = discoveryRow ? rowSelectionKey(discoveryRow) : "";
  if (q("addOrganizationBox")) q("addOrganizationBox").value = discoveryRow?.organization || "";
  if (q("addSourceUrlBox")) q("addSourceUrlBox").value = discoveryRow?.source_url || discoveryRow?.website_url || discoveryRow?.website || "";
  if (q("addContactNameBox")) q("addContactNameBox").value = "";
  if (q("addContactEmailBox")) q("addContactEmailBox").value = "";
  if (q("addContactNotesBox")) q("addContactNotesBox").value = "";
}

function selectedLeadEmail() {
  return String(q("leadEmailQuickBox")?.value || q("contactEmailBox")?.value || "").trim();
}

function originalLeadEmail(row = state.selectedRow) {
  return String(
    row?.email
    || row?.primary_email
    || state.detailData?.contact?.email
    || state.detailData?.email
    || ""
  ).trim();
}

function syncLeadEmailInputs(value = "") {
  if (q("leadEmailQuickBox")) q("leadEmailQuickBox").value = value;
  if (q("contactEmailBox")) q("contactEmailBox").value = value;
}

function renderLeadEmailShell(row = state.selectedRow) {
  const shell = q("leadEmailShell");
  if (!shell) return;
  if (!row) {
    shell.hidden = true;
    if (q("leadEmailCurrentMeta")) q("leadEmailCurrentMeta").textContent = "No lead selected.";
    if (q("leadEmailHint")) q("leadEmailHint").textContent = "Paste a better email here or load one from alternate organization emails, then apply the change.";
    return;
  }
  shell.hidden = false;
  const moduleName = activeModuleForRow(row);
  const original = originalLeadEmail(row);
  const edited = selectedLeadEmail() || original;
  const changed = edited && edited !== original;
  const currentMeta = q("leadEmailCurrentMeta");
  if (currentMeta) {
    if (original) {
      currentMeta.innerHTML = changed
        ? `Current saved email: <strong>${esc(original)}</strong>. Pending change: <strong>${esc(edited)}</strong>.`
        : `Current saved email: <strong>${esc(original)}</strong>.`;
    } else {
      currentMeta.innerHTML = changed
        ? `No direct email is saved yet. Pending email: <strong>${esc(edited)}</strong>.`
        : "No direct email is saved yet. Paste a better address here to use it for this lead.";
    }
  }
  const hint = q("leadEmailHint");
  if (hint) {
    if (moduleName === "discovery-lab") {
      hint.textContent = "Paste a better email here or load one from alternates, then click Apply Email Change. Use Save Full Lead Edit only when you also changed name, notes, or validation page.";
    } else if (isBouncedRow(row)) {
      hint.textContent = "Load or paste a replacement email here. Apply Email Change saves the new address; Swap Email + Return To Queue also restores drafting when the thread is eligible.";
    } else {
      hint.textContent = "Paste a better email here or load one from alternates, then click Apply Email Change. This updates the lead without making you hunt through the full editor.";
    }
  }
}

function renderContactFormHelperShell(detail = state.detailData || {}, row = state.selectedRow) {
  const shell = q("contactFormHelperShell");
  if (!shell) return;
  const helper = detail?.contact_form_helper || {};
  const visible = Boolean(helper.is_contact_form);
  shell.hidden = !visible;
  if (!visible) return;
  const validationPage = helper.validation_page || row?.source_url || row?.contact_url || "";
  const lastSummary = helper.last_manual_outreach_at
    ? `${formatStamp(helper.last_manual_outreach_at) || helper.last_manual_outreach_at}${helper.last_manual_outreach_status ? ` • ${helper.last_manual_outreach_status}` : ""}`
    : "No manual submission logged yet";
  const assistSummary = helper.assist_started_at
    ? `${formatStamp(helper.assist_started_at) || helper.assist_started_at}${helper.assist_contact_url ? ` • ${helper.assist_contact_url}` : ""}`
    : "No assisted open logged yet";
  if (q("contactFormHelperMeta")) {
    q("contactFormHelperMeta").textContent = helper.helper_copy || "Use the validated page, paste the draft copy, and mark the submission once it is complete.";
  }
  if (q("contactFormValidationBox")) q("contactFormValidationBox").value = validationPage;
  if (q("contactFormLastBox")) q("contactFormLastBox").value = lastSummary;
  if (q("contactFormAssistBox")) q("contactFormAssistBox").value = assistSummary;
}

function renderDealTrackerShell(detail = state.detailData || {}, row = state.selectedRow) {
  const shell = q("dealTrackerShell");
  if (!shell) return;
  const visible = Boolean(selectedContactId() || row?.contact_id);
  shell.hidden = !visible;
  if (!visible) return;
  const deal = detail?.deal_tracker || {};
  if (q("dealStageBox")) q("dealStageBox").value = deal.stage || "new";
  if (q("dealNextActionBox")) q("dealNextActionBox").value = deal.next_action || "";
  if (q("dealNotesBox")) q("dealNotesBox").value = deal.notes || "";
}

function renderDiscoveryAddContactShell(row = state.selectedRow) {
  const shell = q("addContactShell");
  const createBtn = q("createOrgContactBtn");
  if (!shell) return;
  const discoveryRow = discoveryContextRow(row);
  const visible = Boolean(discoveryRow && state.showAddOrgContactForm);
  shell.hidden = !visible;
  if (!visible) return;
  if (q("addOrganizationBox")) {
    q("addOrganizationBox").value = discoveryRow.organization || q("organizationBox")?.value || "";
  }
  if (q("addSourceUrlBox") && !q("addSourceUrlBox").value.trim()) {
    q("addSourceUrlBox").value = discoveryRow.source_url || discoveryRow.website_url || discoveryRow.website || "";
  }
  if (createBtn) {
    createBtn.disabled = !discoveryRow;
  }
}

function openAddContactForm() {
  const row = discoveryContextRow();
  if (!row?.id) {
    setStatus("Select a discovery organization row first.");
    return;
  }
  state.showAddOrgContactForm = true;
  resetAddContactForm(row);
  renderDiscoveryAddContactShell(row);
  updateActionState();
  q("addContactNameBox")?.focus();
  q("addContactShell")?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  setStatus("Type the new contact in the Add Another Contact box, then click Create Org Contact.");
}

function closeAddContactForm() {
  state.showAddOrgContactForm = false;
  resetAddContactForm();
  renderDiscoveryAddContactShell();
  updateActionState();
}

async function refreshAndSelectDiscoveryCandidate(candidateId) {
  await refreshAll("discovery-lab");
  const match = state.rows.find((row) => Number(row.id || 0) === Number(candidateId));
  if (!match) return;
  state.selectedRow = match;
  await renderDetail();
  renderTable();
}

function neighboringDiscoveryCandidateId(candidateId) {
  const visibleRows = state.filteredRows.filter((row) => Number(row.id || 0));
  const currentIndex = visibleRows.findIndex((row) => Number(row.id || 0) === Number(candidateId || 0));
  if (currentIndex === -1) return Number(visibleRows[0]?.id || 0);
  const neighbor = visibleRows[currentIndex + 1] || visibleRows[currentIndex - 1] || visibleRows[0] || null;
  return Number(neighbor?.id || 0);
}

async function focusDiscoveryCandidate(candidateId = 0) {
  const preferredId = Number(candidateId || 0);
  const match = preferredId ? state.rows.find((row) => Number(row.id || 0) === preferredId) : null;
  state.selectedRow = match || state.filteredRows[0] || null;
  await renderDetail();
  renderTable();
}

async function openTodayQueueSlice(operatorState = "", stage = "", statusMessage = "") {
  await loadModule("today-queue");
  q("decisionFilter").value = operatorState;
  q("stageFilter").value = stage;
  applyFilters();
  state.selectedRow = state.filteredRows[0] || null;
  await renderDetail();
  renderTable();
  if (statusMessage) {
    setStatus(statusMessage);
  }
}

function renderBounceBanner(row) {
  const box = q("bounceBanner");
  if (!box) return;
  const detail = state.detailData || {};
  const bounced = Boolean(row?.is_bounced || detail.is_bounced);
  box.hidden = !bounced;
  if (!bounced) {
    box.innerHTML = "";
    return;
  }
  const reason = row?.bounce_reason || detail.bounce_reason || "This address bounced and is blocked for drafting.";
  const eventAt = row?.bounce_event_at || detail.bounce_event_at || "";
  const alternateCount = Number(row?.alternate_email_count || detail.alternate_email_count || 0);
  const blockedNote = row?.draftable_after_swap || detail.draftable_after_swap
    ? "A replacement email should let us restore or recreate the draft."
    : "Save the replacement email first, then we can check whether the thread is still draftable.";
  box.innerHTML = `
    <div class="bounce-banner-card">
      <div class="bounce-banner-head">
        <span class="pill bounced">bounced</span>
        <strong>Current address needs recovery</strong>
      </div>
      <div class="bounce-banner-copy">${esc(reason)}</div>
      <div class="bounce-banner-meta">
        ${eventAt ? `<span>Bounced ${esc(formatStamp(eventAt) || eventAt)}</span>` : ""}
        <span>${esc(String(alternateCount))} alternate ${alternateCount === 1 ? "email" : "emails"} available</span>
      </div>
      <div class="bounce-banner-copy subtle">${esc(blockedNote)}</div>
    </div>
  `;
}

function renderDraftLintBox(lint = [], promptVersion = "") {
  const box = q("draftLintBox");
  if (!box) return;
  if (Array.isArray(lint) && lint.length) {
    box.textContent = `${lint.map((item) => `[${String(item.level || "info").toUpperCase()}] ${item.message || item.code || "Draft lint warning"}`).join("\n")}\nPrompt version: ${promptVersion || "n/a"}`;
    return;
  }
  box.textContent = `No draft lint warnings.\nPrompt version: ${promptVersion || "n/a"}`;
}

function renderModules() {
  const primaryOrder = ["today-queue", "discovery-lab", "form-queue", "draft-studio", "response-monitor"];
  const primary = state.modules
    .filter((item) => moduleConfig(item.name)?.primary)
    .sort((a, b) => primaryOrder.indexOf(a.name) - primaryOrder.indexOf(b.name));
  const secondary = state.modules.filter((item) => !moduleConfig(item.name)?.primary);

  q("primaryModuleList").innerHTML = primary.map((module) => `
    <button class="module-button ${state.currentModule === module.name ? "active" : ""}" data-module="${esc(module.name)}">
      ${esc(module.title)}
      <small>${esc(module.description)}</small>
    </button>
  `).join("");
  q("secondaryModuleList").innerHTML = secondary.map((module) => `
    <button class="module-button ${state.currentModule === module.name ? "active" : ""}" data-module="${esc(module.name)}">
      ${esc(module.title)}
      <small>${esc(module.description)}</small>
    </button>
  `).join("");

  for (const button of qa(".module-button")) {
    button.addEventListener("click", async () => {
      await loadModule(button.dataset.module);
      q("sidebar").classList.remove("mobile-open");
    });
  }
}

function configureModuleActions(name) {
  const topBar = q("topActionBar");
  const visibility = {
    syncWorkspaceBtn: ["today-queue", "draft-studio", "response-monitor", "pipeline"],
    syncAdvancedControls: ["today-queue", "draft-studio", "response-monitor", "pipeline"],
    syncInboxBtn: ["today-queue", "draft-studio", "response-monitor", "pipeline"],
    rebuildDraftsBtn: ["today-queue", "draft-studio"],
    stageApprovedBtn: ["today-queue", "draft-studio"],
    restageDraftsBtn: ["today-queue", "draft-studio"],
    syncSentBtn: ["today-queue", "pipeline", "draft-studio", "response-monitor"],
  };
  if (topBar) {
    topBar.hidden = name === "discovery-lab";
  }
  for (const [id, modules] of Object.entries(visibility)) {
    const el = q(id);
    if (!el) continue;
    el.hidden = !modules.includes(name);
  }
  renderSyncStatus(state.latestSyncOperation);

  const batchVisibility = {
    selectVisibleBtn: ["today-queue", "pipeline", "draft-studio", "response-monitor"],
    selectApprovedBtn: ["today-queue", "draft-studio"],
    clearSelectionBtn: ["today-queue", "pipeline", "draft-studio", "response-monitor"],
    batchReviewBtn: ["today-queue", "draft-studio"],
    batchHoldBtn: ["today-queue", "draft-studio"],
    batchArchiveBtn: ["today-queue", "draft-studio"],
    batchQueueBtn: ["today-queue", "draft-studio"],
    approveAndStageSelectedBtn: ["today-queue", "draft-studio"],
  };
  for (const [id, modules] of Object.entries(batchVisibility)) {
    const el = q(id);
    if (!el) continue;
    el.hidden = !modules.includes(name);
  }
}

function configureDetailTabs(name) {
  const visibleTabs = {
    "today-queue": new Set(["overview", "draft", "timeline", "actions"]),
    "discovery-lab": new Set(["overview", "timeline"]),
    "draft-studio": new Set(["overview", "draft", "timeline", "actions"]),
    "form-queue": new Set(["overview", "draft", "timeline", "actions"]),
    "response-monitor": new Set(["overview", "timeline", "actions"]),
  }[name] || new Set(["overview", "draft", "timeline", "actions"]);

  for (const button of qa(".detail-tab")) {
    button.hidden = !visibleTabs.has(button.dataset.tab);
  }
  for (const panel of qa(".detail-panel")) {
    panel.hidden = !visibleTabs.has(panel.dataset.panel);
  }
  if (!visibleTabs.has(state.detailTab)) {
    setDetailTab(visibleTabs.has("overview") ? "overview" : [...visibleTabs][0]);
  }
}

function preferredLandingModule(summary) {
  if ((summary?.today_queue_count || 0) > 0) return "today-queue";
  if ((summary?.local_draft_count || 0) > 0) return "draft-studio";
  if ((summary?.candidate_inbox_count || 0) > 0) return "discovery-lab";
  if ((summary?.responded_count || 0) > 0) return "response-monitor";
  return "pipeline";
}

function statsConfig(summary) {
  if (state.currentModule === "draft-studio") {
    return {
      cards: [
        ["Drafts To Build", summary.promoted_no_draft_count || 0],
        ["Needs Review", summary.draft_needs_review_count || 0],
        ["Ready To Stage", summary.ready_to_stage_count || 0],
        ["Staged In Drafts", summary.staged_drafts || 0],
        ["Follow-Ups Due", summary.followup_due_count || 0],
      ],
      meta: `${summary.promoted_no_draft_count || 0} promoted threads still need a draft, ${summary.draft_needs_review_count || 0} drafts need edits or approval, ${summary.ready_to_stage_count || 0} are approved and waiting to stage, ${summary.staged_drafts || 0} are already in the IMAP Drafts folder, and ${summary.followup_due_count || 0} threads are due for a follow-up.`,
    };
  }
  if (state.currentModule === "response-monitor") {
    return {
      cards: [
        ["Needs Verification", summary.reply_needs_verification_count || 0],
        ["Replies", summary.responded_count || 0],
        ["Positive", summary.positive_count || 0],
        ["Declined", summary.declined_count || 0],
        ["Bounced", summary.bounced_count || 0],
      ],
      meta: `${summary.reply_needs_verification_count || 0} replies still need review, ${summary.responded_count || 0} mapped replies are on record, ${summary.positive_count || 0} are positive, ${summary.declined_count || 0} are declined, and ${summary.bounced_count || 0} bounce events have been recorded.`,
    };
  }
  if (state.currentModule === "discovery-lab") {
    return {
      cards: [
        ["Active Orgs", summary.active_org_count || 0],
        ["Target Orgs", summary.discovery_target_org_count || 75],
        ["Ready To Promote", summary.candidate_shortlist_count || 0],
        ["Discovery Inbox", summary.candidate_inbox_count || 0],
        ["Added Today", summary.discovery_added_today || 0],
      ],
      meta: `${summary.active_org_count || 0} active discovery organizations are in the backlog against a target of ${summary.discovery_target_org_count || 75}. ${summary.candidate_shortlist_count || 0} are ready to promote and ${summary.candidate_inbox_count || 0} candidates remain in Discovery Lab.`,
    };
  }
  if (state.currentModule === "form-queue") {
    return {
      cards: [
        ["Form Leads", summary.form_queue_count || 0],
        ["Need First Touch", summary.form_queue_new_count || 0],
        ["Need Follow-Up", summary.form_queue_followup_due_count || 0],
        ["Waiting On Reply", summary.form_queue_waiting_count || 0],
        ["Replies To Verify", summary.reply_needs_verification_count || 0],
      ],
      meta: `${summary.form_queue_count || 0} validated contact-form threads are in the sprint lane. ${summary.form_queue_new_count || 0} need a first touch, ${summary.form_queue_followup_due_count || 0} need one follow-up, and ${summary.form_queue_waiting_count || 0} are already waiting on replies.`,
    };
  }
  return {
    cards: [
      ["New Prospects", summary.new_prospect_count],
      ["First Touch Sent", summary.first_touch_sent_count],
      ["Follow-Up Due", summary.followup_due_count],
      ["Replies", summary.responded_count],
      ["Positive", summary.positive_count],
    ],
    meta: `${summary.today_queue_count || 0} items in Today Queue, ${summary.local_draft_count} active drafts, ${summary.archived_draft_count} archived, ${summary.responded_count} replied, ${summary.candidate_inbox_count} discovery candidates, ${summary.active_org_count || 0}/${summary.discovery_target_org_count || 75} active discovery orgs.`,
  };
}

function renderStats(summary) {
  state.summary = summary;
  state.latestSyncOperation = summary.latest_sync_operation || null;
  const config = statsConfig(summary);
  const cards = config.cards;
  q("statsGrid").innerHTML = cards.map(([label, value]) => `
    <div class="stat-card">
      <div class="section-label">${esc(label)}</div>
      <b>${esc(value)}</b>
    </div>
  `).join("");

  q("heroMeta").textContent = config.meta;

  if (summary.imap_stale_warning) {
    const latest = summary.latest_local_draft_updated_at || "unknown";
    q("draftWarningHint").textContent = `IMAP Drafts is behind local drafts. ${summary.unstaged_local_drafts} local drafts are not staged. Latest local edit: ${latest}. Use Stage Ready Drafts or Restage Current Batch.`;
  } else {
    q("draftWarningHint").textContent = `Draft sync is current. ${summary.staged_drafts} drafts are marked staged in IMAP.`;
  }

  const discoveryStatus = summary.discovery_status || {};
  renderSyncStatus(summary.latest_sync_operation || null);
  if (summary.discovery_active_operation) {
    const payload = summary.discovery_active_operation.payload || {};
    const source = payload.source_name || payload.source_type || payload.mode || "discovery";
    const operationType = String(summary.discovery_active_operation.operation_type || "");
    q("discoveryHint").textContent = operationType === "auto_review_discovery"
      ? `Auto review is checking queued discovery websites for ${source}. Active org backlog: ${discoveryStatus.active_org_count || 0}/${discoveryStatus.target_org_count || 75}.`
      : `Discovery is already running for ${source} and new discovery requests will reuse that active run until it completes. Active org backlog: ${discoveryStatus.active_org_count || 0}/${discoveryStatus.target_org_count || 75}.`;
    return;
  }
  if (discoveryStatus.last_run_status === "skipped_backlog_full") {
    q("discoveryHint").textContent = `Daily discovery refill skipped because the backlog is already full at ${discoveryStatus.active_org_count || 0}/${discoveryStatus.target_org_count || 75} active organizations.`;
    return;
  }
  const latest = summary.latest_discovery;
  if (latest) {
    if (!latest.has_structured_metrics) {
      q("discoveryHint").textContent = `Latest discovery "${latest.keyword}" does not have structured diagnostics. Run discovery again to capture funnel metrics.`;
      return;
    }
    const reasons = Object.entries(latest.rejected_reasons || {}).slice(0, 3).map(([name, value]) => `${name}: ${value}`).join(" | ") || "No top rejections recorded";
    q("discoveryHint").textContent = `Latest discovery "${latest.source_name || latest.keyword}" reviewed ${latest.sites_considered || latest.seed_urls || 0} curated sites, fetched ${latest.pages_fetched} pages, queued ${latest.review_candidate_rows} candidates, and most often rejected for: ${reasons}.`;
  } else {
    q("discoveryHint").textContent = "Discovery diagnostics will appear here after a run.";
  }
}

function renderDiscoveryWorkbench() {
  const workbench = q("discoveryWorkbench");
  if (!workbench) return;
  const active = state.currentModule === "discovery-lab";
  workbench.hidden = !active;
  if (!active) {
    return;
  }
  const latest = state.discoveryRuns[0];
  const discoveryStatus = state.summary?.discovery_status || {};
  q("discoverSourceType").value = latest?.source_type || "museums";
  const filteredSources = state.discoverySources.filter((item) => item.source_type === q("discoverSourceType").value);
  q("discoverCuratedSource").innerHTML = filteredSources.length
    ? filteredSources.map((item) => `<option value="${esc(item.source_name)}">${esc(item.source_name)}</option>`).join("")
    : `<option value="">No curated source</option>`;
  if (filteredSources.length && !filteredSources.some((item) => item.source_name === q("discoverCuratedSource").value)) {
    q("discoverCuratedSource").value = latest?.source_name || filteredSources[0].source_name;
  }
  q("discoverBox").value = "";
  q("includeDiscardedToggle").checked = state.includeDiscardedCandidates;

  q("discoveryRunCards").innerHTML = `
    <div class="run-card">
      <div class="section-label">Active Orgs</div>
      <b>${esc(discoveryStatus.active_org_count || 0)}</b>
    </div>
    <div class="run-card">
      <div class="section-label">Target Orgs</div>
      <b>${esc(discoveryStatus.target_org_count || 75)}</b>
    </div>
    <div class="run-card">
      <div class="section-label">Added Today</div>
      <b>${esc(discoveryStatus.added_today || 0)}</b>
    </div>
    <div class="run-card">
      <div class="section-label">Worker</div>
      <b>${esc(discoveryStatus.active_operation ? "running" : "idle")}</b>
    </div>
    <div class="run-card">
      <div class="section-label">Daily Refill</div>
      <b>${esc(discoveryStatus.last_run_status || "not run")}</b>
    </div>
    <div class="run-card">
      <div class="section-label">Discovery LLM</div>
      <b>${esc((discoveryStatus.llm_budget?.remaining ?? 0))}/${esc((discoveryStatus.llm_budget?.budget ?? 0))}</b>
    </div>
    ${latest ? `
    <div class="run-card">
      <div class="section-label">Curated Sites</div>
      <b>${esc(latest.sites_considered || latest.seed_urls || 0)}</b>
    </div>
    <div class="run-card">
      <div class="section-label">Pages Fetched</div>
      <b>${esc(latest.pages_fetched || 0)}</b>
    </div>
    <div class="run-card">
      <div class="section-label">Candidates Queued</div>
      <b>${esc(latest.review_candidate_rows || 0)}</b>
    </div>
    <div class="run-card">
      <div class="section-label">Rejected</div>
      <b>${esc(latest.discarded_rows || 0)}</b>
    </div>
    <div class="run-card">
      <div class="section-label">Pending</div>
      <b>${esc(state.summary?.candidate_pending_count || 0)}</b>
    </div>
    <div class="run-card">
      <div class="section-label">Good Leads</div>
      <b>${esc(state.summary?.candidate_shortlist_count || 0)}</b>
    </div>
    <div class="run-card">
      <div class="section-label">Retry Later</div>
      <b>${esc(state.summary?.candidate_deferred_count || 0)}</b>
    </div>
    ` : `<div class="run-card"><div class="section-label">Latest Run</div><b>None yet</b></div>`}
  `;

  q("recentRunSelect").innerHTML = state.discoveryRuns.length ? `
    <option value="">Choose a recent run</option>
    ${state.discoveryRuns.slice(0, 10).map((run, index) => `
      <option value="${index}">${esc(run.source_name || run.keyword || `Run ${index + 1}`)} • ${esc(run.review_candidate_rows || 0)} queued</option>
    `).join("")}
  ` : `<option value="">No runs loaded</option>`;

  q("discoveryRunsTable").innerHTML = state.discoveryRuns.length ? `
    <table>
      <thead>
        <tr>
          <th>Source</th>
          <th>Sites</th>
          <th>Pages</th>
          <th>Queued</th>
          <th>Rejected</th>
        </tr>
      </thead>
      <tbody>
        ${state.discoveryRuns.slice(0, 8).map((run, index) => `
          <tr data-run-index="${index}">
            <td>${esc(run.source_name || run.keyword)}</td>
            <td>${esc(run.sites_considered || run.seed_urls || 0)}</td>
            <td>${esc(run.pages_fetched || 0)}</td>
            <td>${esc(run.review_candidate_rows || 0)}</td>
            <td>${esc(run.discarded_rows || 0)}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  ` : `<div class="hint">Recent discovery runs will appear here.</div>`;

  const loadRun = (run) => {
    if (!run) return;
    q("discoverSourceType").value = run.source_type || "museums";
    renderDiscoveryWorkbench();
    q("discoverCuratedSource").value = run.source_name || "";
    const reasons = Object.entries(run.rejected_reasons || {}).map(([key, value]) => `${key}: ${value}`).join("\n");
    setStatus({
      source_name: run.source_name || run.keyword,
      source_type: run.source_type,
      sites_considered: run.sites_considered || run.seed_urls,
      pages_fetched: run.pages_fetched,
      browser_fetches: run.browser_fetches,
      contact_pages_fetched: run.contact_pages_fetched,
      review_candidate_rows: run.review_candidate_rows,
      inserted_rows: run.inserted_rows,
      rejected_reasons: reasons,
    });
  };

  for (const row of qa("#discoveryRunsTable tbody tr")) {
    row.addEventListener("click", () => {
      loadRun(state.discoveryRuns[Number(row.dataset.runIndex)]);
    });
  }

  q("recentRunSelect").onchange = () => loadRun(state.discoveryRuns[Number(q("recentRunSelect").value)]);
  q("discoverSourceType").onchange = () => renderDiscoveryWorkbench();
}

function setDetailTab(name) {
  state.detailTab = name;
  for (const button of qa(".detail-tab")) {
    button.classList.toggle("active", button.dataset.tab === name);
  }
  for (const panel of qa(".detail-panel")) {
    panel.classList.toggle("active", panel.dataset.panel === name);
  }
}

function applyFilters() {
  const search = q("searchBox").value.trim().toLowerCase();
  const decision = q("decisionFilter").value.trim();
  const stage = q("stageFilter").value.trim();
  state.filteredRows = state.rows.filter((row) => {
    const haystack = Object.values(row).map((value) => String(value ?? "").toLowerCase()).join(" ");
    const rowDecision = String(row.decision || "").toUpperCase();
    const rowStageValue = String(row.workflow_stage || row.status || row.auto_outcome || "").toLowerCase();
    if (state.currentModule === "today-queue") {
      const operatorState = String(row.operator_state || "").toLowerCase();
      const queueKind = String(row.queue_kind || "").toLowerCase();
      const sourceModule = String(row.source_module || "").toLowerCase();
      const stageMatch = !stage || queueKind === stage || sourceModule === stage;
      return (!search || haystack.includes(search)) && (!decision || operatorState === decision) && stageMatch;
    }
    if (state.currentModule === "discovery-lab") {
      const rowState = String(row.operator_state || row.state || "").toLowerCase();
      const needsManualEmail = !String(row.email || "").trim();
      const alreadyContacted = Boolean(row.already_contacted);
      const stageMatch = !stage || (
        (stage === "needs_manual_email" && needsManualEmail)
        || (stage === "already_contacted" && alreadyContacted)
        || (stage === "ready_to_promote" && rowState === "ready_to_promote")
        || (stage === "reviewed_keep" && rowState === "reviewed_keep")
        || (stage === "suppressed" && rowState === "suppressed")
        || (stage === "new_orgs" && ["new", "researching"].includes(rowState))
      );
      return (!search || haystack.includes(search)) && (!decision || rowState === decision) && stageMatch;
    }
    if (state.currentModule === "draft-studio") {
      const operatorState = String(row.operator_state || "").toLowerCase();
      const draftStatus = String(row.status || "").toLowerCase();
      const touchType = String(row.touch_type || "").toLowerCase();
      const stageMatch = !stage || (
        (stage === "first_touch" && touchType === "first_touch")
        || (stage === "followup_1" && touchType === "followup_1")
        || (stage === "ready_to_stage" && operatorState === "ready_to_stage")
        || (stage === "edited" && draftStatus === "edited")
        || (stage === "queued" && draftStatus === "queued")
        || (stage === "staged_in_drafts" && draftStatus === "staged")
      );
      return (!search || haystack.includes(search)) && (!decision || operatorState === decision) && stageMatch;
    }
    if (state.currentModule === "form-queue") {
      const threadStatus = String(row.thread_status || "").toLowerCase();
      const operatorState = String(row.operator_state || row.thread_status || "").toLowerCase();
      const stageMatch = !stage || threadStatus === stage;
      return (!search || haystack.includes(search)) && (!decision || operatorState === decision || threadStatus === decision) && stageMatch;
    }
    if (state.currentModule === "response-monitor") {
      const operatorState = String(row.operator_state || "").toLowerCase();
      const classificationSource = String(row.classification_source || "").toLowerCase();
      const reviewBucket = String(row.review_bucket || "").toLowerCase();
      const stageMatch = !stage || (
        (stage === "blocked" && Boolean(row.draft_blocked))
        || (stage === "keyword" && classificationSource === "keyword")
        || (stage === "llm" && classificationSource === "llm")
        || (stage === "manual" && classificationSource === "manual")
        || (stage === "unmapped" && !String(row.matched_by || "").trim())
        || (stage === "ignored_noise" && reviewBucket === "ignored_noise")
        || (stage === "rejected_unmatched" && reviewBucket === "rejected_unmatched")
      );
      return (!search || haystack.includes(search)) && (!decision || operatorState === decision) && stageMatch;
    }
    return (!search || haystack.includes(search)) && (!decision || rowDecision === decision) && (!stage || rowStageValue === stage);
  });
  renderTodayQueueFocus();
  renderResponseAudit();
  renderTable();
}

function configureModuleFilters(name) {
  if (name === "today-queue") {
    q("searchBox").placeholder = "Search today queue";
    q("decisionFilter").innerHTML = `
      <option value="">All operator states</option>
      <option value="needs_verification">Needs verification</option>
      <option value="ready_to_promote">Ready to promote</option>
      <option value="promoted_no_draft">Promoted/no draft</option>
      <option value="needs_review">Needs review</option>
      <option value="ready_to_send">Ready to send</option>
      <option value="queued">Queued</option>
    `;
    q("stageFilter").innerHTML = `
      <option value="">All queue slices</option>
      <option value="reply_needs_verification">Reply needs verification</option>
      <option value="ready_to_promote">Ready to promote</option>
      <option value="promoted_no_draft">Promoted/no draft</option>
      <option value="needs_review">Needs review</option>
      <option value="ready_to_stage">Ready to stage</option>
      <option value="discovery-lab">Discovery items</option>
      <option value="draft-studio">Draft items</option>
        <option value="response-monitor">Response items</option>
      `;
    renderTodayQueueFocus();
    return;
  }
  if (name === "discovery-lab") {
    q("searchBox").placeholder = "Search discovery queue";
    q("decisionFilter").innerHTML = `
      <option value="">All intake states</option>
      <option value="new">New</option>
      <option value="researching">Researching</option>
      <option value="ready_to_promote">Ready to promote</option>
      <option value="reviewed_keep">Reviewed keep</option>
      <option value="retry_later">Retry later</option>
      <option value="reviewed_skip">Reviewed skip</option>
      <option value="suppressed">Suppressed</option>
    `;
    q("stageFilter").innerHTML = `
      <option value="">All queue slices</option>
      <option value="new_orgs">New orgs</option>
      <option value="needs_manual_email">Needs manual email</option>
      <option value="ready_to_promote">Ready to promote</option>
      <option value="reviewed_keep">Reviewed keep</option>
      <option value="already_contacted">Already contacted</option>
      <option value="suppressed">Suppressed</option>
    `;
    return;
  }
  if (name === "draft-studio") {
    q("searchBox").placeholder = "Search active draft queue";
    q("decisionFilter").innerHTML = `
      <option value="">All draft states</option>
      <option value="ready_to_stage">Ready to stage</option>
      <option value="ready_to_send">Ready to send</option>
      <option value="needs_review">Needs review</option>
      <option value="follow_up_due">Follow-up due</option>
      <option value="queued">Queued</option>
    `;
    q("stageFilter").innerHTML = `
      <option value="">All draft slices</option>
      <option value="first_touch">First touch</option>
      <option value="followup_1">Follow-up</option>
      <option value="ready_to_stage">Ready to stage</option>
      <option value="edited">Edited</option>
      <option value="queued">Queued</option>
      <option value="staged_in_drafts">Staged in drafts folder</option>
    `;
    return;
  }
  if (name === "form-queue") {
    q("searchBox").placeholder = "Search contact form sprint";
    q("decisionFilter").innerHTML = `
      <option value="">All form states</option>
      <option value="new">Needs first touch</option>
      <option value="followup_due">Needs follow-up</option>
      <option value="sent_first_touch">Waiting on reply</option>
      <option value="bounced">Bounced</option>
    `;
    q("stageFilter").innerHTML = `
      <option value="">All form slices</option>
      <option value="new">First-touch forms</option>
      <option value="followup_due">Follow-up forms</option>
      <option value="sent_first_touch">Waiting on reply</option>
    `;
    return;
  }
  if (name === "response-monitor") {
    q("searchBox").placeholder = "Search response evidence";
    q("decisionFilter").innerHTML = `
      <option value="">All reply states</option>
      <option value="needs_verification">Needs verification</option>
      <option value="ignored_noise">Ignored noise</option>
      <option value="rejected_unmatched">Rejected / unmatched</option>
      <option value="positive">Positive</option>
      <option value="declined">Declined / opt-out</option>
      <option value="needs_followup">Needs follow-up</option>
      <option value="replied">Replied</option>
    `;
    q("stageFilter").innerHTML = `
      <option value="">All evidence types</option>
      <option value="blocked">Follow-up blocked</option>
      <option value="keyword">Keyword classified</option>
      <option value="llm">LLM classified</option>
      <option value="manual">Manual classified</option>
      <option value="unmapped">Needs thread mapping</option>
      <option value="ignored_noise">Ignored noise</option>
      <option value="rejected_unmatched">Rejected / unmatched</option>
    `;
    return;
  }
  q("searchBox").placeholder = "Search current queue";
  q("decisionFilter").innerHTML = `
    <option value="">All decisions</option>
    <option value="SEND">SEND</option>
    <option value="REVIEW">REVIEW</option>
    <option value="HOLD">HOLD</option>
  `;
  q("stageFilter").innerHTML = `
    <option value="">All stages</option>
    <option value="new">new</option>
    <option value="sent_first_touch">sent_first_touch</option>
    <option value="followup_due">followup_due</option>
    <option value="followup_queued">followup_queued</option>
    <option value="replied">replied</option>
    <option value="suppressed">suppressed</option>
    <option value="closed">closed</option>
  `;
  renderTodayQueueFocus();
}

function renderTable() {
  const box = q("tableWrap");
  if (state.currentModule === "discovery-lab") {
    return renderDiscoveryLeadInbox(box);
  }
  const selectedCount = [...state.selectedIds].filter((value) => {
    if (state.currentModule === "draft-studio") return value.startsWith("draft:");
    if (["command-center", "form-queue"].includes(state.currentModule)) return value.startsWith("contact:");
    if (state.currentModule === "response-monitor") return value.startsWith("contact:") || value.startsWith("thread:") || value.startsWith("review:");
    return true;
  }).length;
  q("tableCount").textContent = `${state.filteredRows.length} rows${selectedCount ? ` • ${selectedCount} selected` : ""}`;
  if (!state.filteredRows.length) {
    box.innerHTML = `<div class="status-box">No rows match the current filters.</div>`;
    return;
  }

  const columns = moduleColumns(state.currentModule);
  const visibleKeys = state.filteredRows
    .map((row) => `${rowSelectionType(row)}:${rowSelectionId(row)}`)
    .filter((value) => !value.endsWith(":0"));
  const allVisibleSelected = visibleKeys.length > 0 && visibleKeys.every((value) => state.selectedIds.has(value));

  box.innerHTML = `
    <table>
      <thead>
        <tr>
          <th><input id="selectAllRows" type="checkbox" ${allVisibleSelected ? "checked" : ""}></th>
          ${columns.map((column) => `<th>${esc(columnLabel(column))}</th>`).join("")}
        </tr>
      </thead>
      <tbody>
        ${state.filteredRows.map((row, index) => `
          <tr data-row-index="${index}" class="${state.selectedRow === row ? "active" : ""}">
            <td><input class="row-check" data-row-id="${esc(rowSelectionId(row))}" data-row-type="${esc(rowSelectionType(row))}" type="checkbox" ${state.selectedIds.has(`${rowSelectionType(row)}:${rowSelectionId(row)}`) ? "checked" : ""}></td>
            ${columns.map((column) => {
              const key = columnKey(column);
              const value = columnValue(row, key);
              return `<td>${formatCell(key, value)}</td>`;
            }).join("")}
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;

  const selectAll = q("selectAllRows");
  if (selectAll) {
    selectAll.addEventListener("change", () => {
      for (const row of state.filteredRows) {
        const rowId = rowSelectionId(row);
        if (!rowId) continue;
        const selectionKey = `${rowSelectionType(row)}:${rowId}`;
        if (selectAll.checked) state.selectedIds.add(selectionKey);
        else state.selectedIds.delete(selectionKey);
      }
      renderTable();
    });
  }

  for (const rowEl of qa("tbody tr")) {
    rowEl.addEventListener("click", async (event) => {
      if (event.target.classList.contains("row-check")) return;
      state.selectedRow = state.filteredRows[Number(rowEl.dataset.rowIndex)];
      await renderDetail();
      renderTable();
    });
  }
  for (const checkbox of qa(".row-check")) {
    checkbox.addEventListener("change", () => {
      const value = Number(checkbox.dataset.rowId || 0);
      const rowType = checkbox.dataset.rowType || "record";
      if (!value) return;
      const selectionKey = `${rowType}:${value}`;
      if (checkbox.checked) state.selectedIds.add(selectionKey);
      else state.selectedIds.delete(selectionKey);
      renderTable();
    });
  }
  for (const anchor of qa('a[data-external="true"]')) {
    anchor.addEventListener("click", (event) => event.stopPropagation());
  }
}

function renderDiscoveryLeadInbox(box) {
  q("tableCount").textContent = `${state.filteredRows.length} leads • ${organizationGroups(state.filteredRows).length} organizations`;
  if (!state.filteredRows.length) {
    box.innerHTML = `<div class="status-box">No leads match the current filters.</div>`;
    return;
  }
  const groups = organizationGroups(state.filteredRows);
  box.innerHTML = `
    <div class="hint">
      Discovery workflow: open the website, decide if the organization is a fit, use <strong>Mark Ready</strong>, <strong>Review Org</strong>, or <strong>Suppress Org</strong>, then <strong>Promote Candidate</strong> for the orgs you want in the outreach pipeline. <strong>Mark Ready</strong> keeps the org in a ready-to-promote state without generating a draft. For manual extraction leads, save the email in the right panel first, then promote. Promotion now keeps you in <strong>Discovery Lab</strong>; open <strong>Promoted / No Draft</strong> to find promoted threads still waiting on copy, and use <strong>Draft Studio</strong> only when you are ready to review drafted messages.
    </div>
    ${groups.map((group, index) => {
    const first = group.items[0];
    const domain = sourceDomain(first);
    const website = first.source_url || first.website_url || "";
    const bestEmail = first.email || "";
    const bestContact = first.contact_name || "";
    const contactQuality = first.contact_quality_label || "";
    const socialSignals = socialSignalLabel(first);
    const emailCount = group.items.filter((row) => String(row.email || "").trim()).length;
    const orgState = first.org_state || first.operator_state || first.state || "new";
    const alreadyContacted = Boolean(first.already_contacted);
    return `
      <section class="discovery-group">
        <header class="discovery-group-header">
          <div>
            <div class="discovery-group-title">${esc(group.organization)}</div>
            <div class="discovery-group-meta">${esc(group.items.length)} leads • ${esc(emailCount)} emails • ${esc(first.source_type || "")} • ${esc(domain)} • <strong>${esc(orgState)}</strong>${alreadyContacted ? " • already contacted" : ""}</div>
            ${bestEmail ? `<div class="discovery-group-meta"><strong>Best email:</strong> ${esc(bestEmail)}${bestContact ? ` • <strong>Contact:</strong> ${esc(bestContact)}` : ""}</div>` : ""}
            ${contactQuality ? `<div class="discovery-group-meta"><strong>Contact quality:</strong> ${esc(contactQuality)}${first.contact_quality_reason ? ` • ${esc(first.contact_quality_reason)}` : ""}</div>` : ""}
            ${socialSignals ? `<div class="discovery-group-meta"><strong>Short-form signals:</strong> ${esc(socialSignals)}</div>` : ""}
          </div>
          <div class="discovery-group-actions">
            ${website ? `<a class="button-like" href="${esc(website)}" target="_blank" rel="noopener" data-external="true">Open Website</a>` : ""}
            ${bestEmail ? `<button class="button-like copy-email-btn" data-email="${esc(bestEmail)}">Copy Best Email</button>` : ""}
            <button class="button-like review-org-btn" data-org="${esc(group.organization)}" data-domain="${esc(domain)}">Review Org</button>
            <button class="button-like danger-outline suppress-org-btn" data-org="${esc(group.organization)}" data-domain="${esc(domain)}">Suppress Org</button>
          </div>
        </header>
        <table>
          <thead>
            <tr>
              <th>Email</th>
              <th>Contact</th>
              <th>Quality</th>
              <th>Subcategory</th>
              <th>Confidence</th>
              <th>State</th>
            </tr>
          </thead>
          <tbody>
            ${group.items.map((row, rowIndex) => `
              <tr data-discovery-index="${index}:${rowIndex}" class="${state.selectedRow === row ? "active" : ""}">
                <td>${formatCell("email", row.email || "")}</td>
                <td>${formatCell("contact_name", row.contact_name || "")}</td>
                <td>${formatCell("contact_quality_label", row.contact_quality_label || "")}</td>
                <td>${formatCell("subcategory", row.subcategory || "")}</td>
                <td>${formatCell("confidence_score", row.confidence_score || "")}</td>
                <td>${formatCell("operator_state", row.operator_state || row.state || "")}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </section>
    `;
  }).join("")}
  `;

  for (const rowEl of qa("[data-discovery-index]")) {
    rowEl.addEventListener("click", async () => {
      const [groupIndex, rowIndex] = String(rowEl.dataset.discoveryIndex || "0:0").split(":").map((value) => Number(value));
      const group = groups[groupIndex];
      if (!group) return;
      state.selectedRow = group.items[rowIndex];
      setDetailTab("overview");
      await renderDetail();
      renderTable();
    });
  }
  for (const button of qa(".suppress-org-btn")) {
    button.addEventListener("click", async (event) => {
      event.preventDefault();
      event.stopPropagation();
      await handleSuppressDiscoveryOrganization(button.dataset.org || "", button.dataset.domain || "");
    });
  }
  for (const button of qa(".review-org-btn")) {
    button.addEventListener("click", async (event) => {
      event.preventDefault();
      event.stopPropagation();
      await handleReviewDiscoveryOrganization(button.dataset.org || "", button.dataset.domain || "");
    });
  }
  for (const button of qa(".copy-email-btn")) {
    button.addEventListener("click", async (event) => {
      event.preventDefault();
      event.stopPropagation();
      const email = String(button.dataset.email || "").trim();
      if (!email) return;
      await navigator.clipboard.writeText(email);
      setStatus(`Copied ${email} to clipboard.`);
    });
  }
}

function renderDiscoveryGroupedTable(box, columns) {
  const groups = discoveryGroups(state.filteredRows);
  q("tableCount").textContent = `${state.filteredRows.length} candidates • ${groups.length} source groups`;
  box.innerHTML = `
    <table>
      <thead>
        <tr>
          <th></th>
          ${columns.map((column) => `<th>${esc(columnLabel(column))}</th>`).join("")}
        </tr>
      </thead>
      <tbody>
        ${groups.map((group) => {
          const expanded = state.expandedDiscoveryGroups.has(group.domain);
          const decisions = [...new Set(group.items.map((item) => item.decision || "pending"))].join(", ");
          const bestScore = Math.max(...group.items.map((item) => Number(item.confidence_score || 0)), 0);
          return `
            <tr class="group-row" data-group-domain="${esc(group.domain)}">
              <td colspan="${columns.length + 1}">
                <div class="group-row-summary">
                  <strong>${expanded ? "−" : "+"} ${esc(group.domain)}</strong>
                  <span>${esc(group.items.length)} candidates</span>
                  <span>Best score ${esc(bestScore)}</span>
                  <span>${esc(decisions)}</span>
                  <span>${esc(group.items[0]?.decision_reason || "")}</span>
                </div>
              </td>
            </tr>
            ${expanded ? group.items.map((row, index) => `
              <tr data-row-index="${state.filteredRows.indexOf(row)}" class="candidate-row ${state.selectedRow === row ? "active" : ""}">
                <td><input class="row-check" data-row-id="${esc(rowSelectionId(row))}" data-row-type="${esc(rowSelectionType(row))}" type="checkbox" ${state.selectedIds.has(`${rowSelectionType(row)}:${rowSelectionId(row)}`) ? "checked" : ""}></td>
                ${columns.map((column) => {
                  const key = columnKey(column);
                  const value = columnValue(row, key);
                  return `<td>${formatCell(key, value)}</td>`;
                }).join("")}
              </tr>
            `).join("") : ""}
          `;
        }).join("")}
      </tbody>
    </table>
  `;

  for (const rowEl of qa(".group-row")) {
    rowEl.addEventListener("click", () => {
      const domain = rowEl.dataset.groupDomain;
      if (state.expandedDiscoveryGroups.has(domain)) {
        state.expandedDiscoveryGroups.delete(domain);
      } else {
        state.expandedDiscoveryGroups.add(domain);
      }
      renderTable();
    });
  }
  for (const rowEl of qa(".candidate-row")) {
    rowEl.addEventListener("click", async (event) => {
      if (event.target.classList.contains("row-check")) return;
      state.selectedRow = state.filteredRows[Number(rowEl.dataset.rowIndex)];
      await renderDetail();
      renderTable();
    });
  }
  for (const checkbox of qa(".row-check")) {
    checkbox.addEventListener("change", () => {
      const value = Number(checkbox.dataset.rowId || 0);
      const rowType = checkbox.dataset.rowType || "record";
      if (!value) return;
      const selectionKey = `${rowType}:${value}`;
      if (checkbox.checked) state.selectedIds.add(selectionKey);
      else state.selectedIds.delete(selectionKey);
      renderTable();
    });
  }
  for (const anchor of qa('a[data-external="true"]')) {
    anchor.addEventListener("click", (event) => event.stopPropagation());
  }
}

function selectedContactId() {
  return Number(state.selectedRow?.contact_id || 0);
}

function selectedThreadId() {
  return Number(state.selectedRow?.thread_id || 0);
}

function selectedDraftId() {
  return Number(state.selectedRow?.draft_id || 0);
}

function isContactFormRow(row = state.selectedRow) {
  return String(row?.source_contact_method || "").trim().toLowerCase() === "contact_form";
}

function isDiscoveryContactFormCandidate(row = state.selectedRow) {
  const discoveryRow = discoveryContextRow(row);
  if (!discoveryRow) return false;
  const email = String(discoveryRow?.email || "").trim().toLowerCase();
  if (["contact form", "contact_form", "form only", "contact-form"].includes(email)) return true;
  if (email) return false;
  const sourceUrl = String(discoveryRow?.source_url || discoveryRow?.website_url || "").trim().toLowerCase();
  const notes = String(discoveryRow?.review_notes || discoveryRow?.decision_reason || "").trim().toLowerCase();
  return Boolean(
    (sourceUrl && sourceUrl.includes("contact"))
    || notes.includes("contact form")
    || notes.includes("contact-form-only")
    || notes.includes("contact form path")
  );
}

function updateActionState() {
  const activeModule = state.currentModule === "today-queue" ? activeModuleForRow(state.selectedRow) : state.currentModule;
  const hasContact = Boolean(selectedContactId());
  const hasDraft = Boolean(selectedDraftId());
  const hasThread = Boolean(selectedThreadId());
  const hasReview = Boolean(state.selectedRow?.review_id);
  const hasLead = Boolean(state.selectedRow);
  const isCandidate = activeModule === "discovery-lab" && Boolean(state.selectedRow?.id);
  const bounced = isBouncedRow();
  const contactForm = isContactFormRow();
  const discoveryBusy = Boolean(state.summary?.discovery_active_operation);

  const moduleVisibility = {
    openSourceBtn: ["discovery-lab", "draft-studio", "response-monitor", "pipeline", "form-queue"],
    copyOutreachBtn: ["discovery-lab", "draft-studio", "response-monitor", "pipeline", "form-queue"],
    copyWebsiteBtn: ["discovery-lab", "draft-studio", "response-monitor", "pipeline", "form-queue"],
    previewDraftBtn: ["draft-studio", "pipeline", "response-monitor", "form-queue"],
    saveContactBtn: ["discovery-lab", "draft-studio", "response-monitor", "pipeline", "form-queue"],
    addOrgContactBtn: ["discovery-lab", "today-queue"],
    markContactFormBtn: ["discovery-lab"],
    regenerateDraftBtn: ["draft-studio"],
    startFormAssistBtn: ["draft-studio", "form-queue"],
    autoSubmitFormBtn: ["draft-studio", "form-queue"],
    saveAndStageDraftBtn: ["draft-studio", "form-queue"],
    promoteCandidateBtn: ["discovery-lab"],
    shortlistCandidateBtn: ["discovery-lab"],
    reviewCandidateBtn: ["discovery-lab"],
    deferCandidateBtn: ["discovery-lab"],
    rejectCandidateBtn: ["discovery-lab"],
    saveOverrideBtn: ["draft-studio", "response-monitor", "pipeline", "form-queue"],
    clearOverrideBtn: ["draft-studio", "response-monitor", "pipeline", "form-queue"],
    suppressBtn: ["draft-studio", "response-monitor", "pipeline", "form-queue"],
    unsuppressBtn: ["draft-studio", "response-monitor", "pipeline", "form-queue"],
    removeDraftBtn: ["draft-studio"],
    moveToReviewBtn: ["draft-studio"],
    holdDraftBtn: ["draft-studio"],
    markBouncedBtn: ["draft-studio", "response-monitor", "pipeline"],
    returnToQueueBtn: ["today-queue", "draft-studio", "response-monitor", "pipeline"],
    archiveDraftBtn: ["draft-studio"],
    logManualBtn: ["pipeline", "form-queue"],
    mergeContactBtn: ["pipeline", "response-monitor"],
    useAlternateEmailBtn: ["draft-studio", "discovery-lab", "response-monitor", "pipeline"],
    confirmResponseMatchBtn: ["response-monitor"],
    remapResponseMatchBtn: ["response-monitor"],
    rejectResponseMatchBtn: ["response-monitor"],
    saveDealTrackerBtn: ["draft-studio", "response-monitor", "pipeline", "form-queue", "today-queue"],
  };
  for (const [id, modules] of Object.entries(moduleVisibility)) {
    const el = q(id);
    if (!el) continue;
    el.hidden = !modules.includes(activeModule);
  }

  const contactButtons = ["openSourceBtn", "copyOutreachBtn", "previewDraftBtn", "saveOverrideBtn", "clearOverrideBtn", "suppressBtn", "unsuppressBtn", "saveContactBtn", "addOrgContactBtn", "logManualBtn", "mergeContactBtn", "useAlternateEmailBtn", "saveDealTrackerBtn"];
  const draftButtons = ["saveAndStageDraftBtn", "regenerateDraftBtn", "startFormAssistBtn", "autoSubmitFormBtn", "removeDraftBtn", "moveToReviewBtn", "holdDraftBtn", "markBouncedBtn", "returnToQueueBtn", "archiveDraftBtn"];
  const candidateButtons = ["promoteCandidateBtn", "markContactFormBtn", "shortlistCandidateBtn", "reviewCandidateBtn", "deferCandidateBtn", "rejectCandidateBtn"];
  const responseReviewButtons = ["confirmResponseMatchBtn", "remapResponseMatchBtn", "rejectResponseMatchBtn"];
  const batchDraftButtons = ["batchReviewBtn", "batchHoldBtn", "batchArchiveBtn", "batchQueueBtn"];
  const discoveryRunButtons = ["discoverBtn", "dailyRefillBtn", "discoverDeeperBtn", "autoReviewDiscoveryBtn"];

  for (const id of contactButtons) {
    const el = q(id);
    if (!el) continue;
    el.disabled = activeModule === "discovery-lab" ? !hasLead : (!hasContact && id !== "openSourceBtn");
  }
  const copyWebsiteBtn = q("copyWebsiteBtn");
  if (copyWebsiteBtn) {
    copyWebsiteBtn.disabled = activeModule === "discovery-lab" ? !hasLead : !hasContact;
  }
  for (const id of draftButtons) {
    const el = q(id);
    if (!el) continue;
    const allowFormQueueSubmit = id === "saveAndStageDraftBtn" && activeModule === "form-queue" && contactForm && hasContact;
    el.disabled = !allowFormQueueSubmit && !hasDraft && !(id === "returnToQueueBtn" && hasContact);
  }
  for (const id of batchDraftButtons) {
    const el = q(id);
    if (!el) continue;
    const draftCount = [...state.selectedIds].filter((value) => value.startsWith("draft:")).length;
    el.hidden = draftCount === 0 || !["draft-studio", "today-queue"].includes(state.currentModule);
  }
  
  if (q("approveAndStageSelectedBtn")) {
    const draftCount = [...state.selectedIds].filter((value) => value.startsWith("draft:")).length;
    q("approveAndStageSelectedBtn").hidden = draftCount === 0 || !["draft-studio", "today-queue"].includes(state.currentModule);
  }
  if (q("clearSelectionBtn")) {
    q("clearSelectionBtn").hidden = state.selectedIds.size === 0;
  }
  for (const id of candidateButtons) {
    const el = q(id);
    if (!el) continue;
    el.disabled = !isCandidate;
  }
  for (const id of discoveryRunButtons) {
    const el = q(id);
    if (!el) continue;
    el.disabled = discoveryBusy;
  }
  for (const id of responseReviewButtons) {
    const el = q(id);
    if (!el) continue;
    el.disabled = !hasReview;
  }
  const replyOutcome = q("replyOutcome");
  if (replyOutcome) {
    replyOutcome.disabled = !(hasContact || hasThread);
  }
  const llmBlocked = llmCooldownActive();
  const rebuildDraftsBtn = q("rebuildDraftsBtn");
  if (rebuildDraftsBtn) {
    const targetedRows = promotedNoDraftRebuildRows();
    const targetedCount = targetedRows.length;
    if (state.currentModule === "today-queue") {
      rebuildDraftsBtn.textContent = targetedCount > 0 ? `Build Missing Drafts (${targetedCount})` : "Build Missing Drafts";
      rebuildDraftsBtn.disabled = rebuildDraftsBtn.disabled || targetedCount === 0;
      rebuildDraftsBtn.title = targetedCount > 0
        ? "Build drafts only for promoted threads that still have no active draft."
        : "Select or filter Today Queue rows down to promoted/no draft items first.";
    } else {
      rebuildDraftsBtn.textContent = "Rebuild Drafts";
      if (!llmBlocked && rebuildDraftsBtn.title && rebuildDraftsBtn.title.includes("promoted threads")) {
        rebuildDraftsBtn.title = "";
      }
    }
  }
  for (const id of ["previewDraftBtn", "regenerateDraftBtn", "rebuildDraftsBtn", "promoteCandidateBtn"]) {
    const el = q(id);
    if (!el) continue;
    const baseDisabled = el.disabled;
    el.disabled = baseDisabled || llmBlocked;
    if (llmBlocked) {
      el.title = state.llmCooldownMessage || "Draft generation is currently in cooldown.";
    } else if (el.title && el.title.includes("cooldown")) {
      el.title = "";
    }
  }
  const syncRunning = ["running"].includes(syncOverallStatus(state.latestSyncOperation));
  for (const id of ["syncWorkspaceBtn", "syncSentBtn", "syncInboxBtn"]) {
    const el = q(id);
    if (!el) continue;
    el.disabled = syncRunning;
  }
  const syncWorkspaceBtn = q("syncWorkspaceBtn");
  if (syncWorkspaceBtn) {
    syncWorkspaceBtn.textContent = syncRunning ? "Syncing Workspace..." : "Sync Workspace";
  }
  const selectedModule = activeModuleForRow(state.selectedRow);
  const openSourceBtn = q("openSourceBtn");
  if (openSourceBtn) {
    openSourceBtn.textContent = selectedModule === "discovery-lab"
      ? "Open Validation Page"
      : ((["draft-studio", "form-queue"].includes(selectedModule) && contactForm) ? "Open Contact Form" : "Open Website");
  }
  const copyOutreachBtn = q("copyOutreachBtn");
  if (copyOutreachBtn) {
    copyOutreachBtn.textContent = selectedModule === "discovery-lab"
      ? "Copy Email"
      : ((["draft-studio", "form-queue"].includes(selectedModule) && contactForm) ? "Copy Form Pack" : "Copy Draft Text");
  }
  if (copyWebsiteBtn) {
    copyWebsiteBtn.textContent = selectedModule === "discovery-lab"
      ? "Copy Validation Page"
      : ((["draft-studio", "form-queue"].includes(selectedModule) && contactForm) ? "Copy Form Page" : "Copy Website");
  }
  q("saveContactBtn").textContent = selectedModule === "discovery-lab"
    ? "Save Full Lead Edit"
    : (bounced ? "Save Full Contact Edit" : "Save Full Edit");
  const applyLeadEmailBtn = q("applyLeadEmailBtn");
  if (applyLeadEmailBtn) {
    const hasTarget = selectedModule === "discovery-lab" ? hasLead : hasContact;
    const editedEmail = selectedLeadEmail();
    const originalEmail = originalLeadEmail();
    applyLeadEmailBtn.disabled = !hasTarget || !editedEmail || editedEmail === originalEmail;
    applyLeadEmailBtn.textContent = bounced ? "Save Replacement Email" : "Apply Email Change";
  }
  const addOrgContactBtn = q("addOrgContactBtn");
  if (addOrgContactBtn) {
    const canAddOrgContact = activeModuleForRow(state.selectedRow) === "discovery-lab" && hasLead;
    addOrgContactBtn.disabled = !canAddOrgContact;
    addOrgContactBtn.textContent = state.showAddOrgContactForm ? "Adding Another Contact..." : "Add Another Contact";
  }
  const cancelAddOrgContactBtn = q("cancelAddOrgContactBtn");
  if (cancelAddOrgContactBtn) {
    cancelAddOrgContactBtn.hidden = !state.showAddOrgContactForm;
  }
  const createOrgContactBtn = q("createOrgContactBtn");
  if (createOrgContactBtn) {
    const canCreateOrgContact = activeModuleForRow(state.selectedRow) === "discovery-lab" && hasLead && state.showAddOrgContactForm;
    createOrgContactBtn.disabled = !canCreateOrgContact;
  }
  const markContactFormBtn = q("markContactFormBtn");
  if (markContactFormBtn) {
    const ready = isCandidate && Boolean(q("sourceUrlBox")?.value.trim() || state.selectedRow?.source_url || state.selectedRow?.website_url);
    markContactFormBtn.disabled = !ready;
    markContactFormBtn.textContent = isDiscoveryContactFormCandidate() ? "Contact Form Ready" : "Mark Contact Form";
  }
  const useAlternateBtn = q("useAlternateEmailBtn");
  if (useAlternateBtn) {
    useAlternateBtn.textContent = bounced
      ? "Load Alternate Into Form"
      : selectedModule === "draft-studio"
        ? "Switch Draft Email"
        : "Use Selected Email";
  }
  const returnBtn = q("returnToQueueBtn");
  if (returnBtn) {
    returnBtn.textContent = bounced ? "Swap Email + Return To Queue" : "Return To Queue";
    returnBtn.disabled = !hasContact;
  }
  const previewDraftBtn = q("previewDraftBtn");
  if (previewDraftBtn) {
    previewDraftBtn.textContent = contactForm ? "Build Form Copy" : "Build Draft";
  }
  const autoSubmitFormBtn = q("autoSubmitFormBtn");
  if (autoSubmitFormBtn) {
    autoSubmitFormBtn.hidden = !["draft-studio", "form-queue"].includes(selectedModule) || !contactForm;
    autoSubmitFormBtn.disabled = !contactForm || !hasDraft || !String(state.selectedRow?.source_url || state.selectedRow?.contact_url || "").trim();
    autoSubmitFormBtn.textContent = "Audit & Auto Submit Form";
    autoSubmitFormBtn.title = "Runs a browser audit first. Captcha, unclear required fields, or unconfirmed success are routed back for human help.";
  }
  const startFormAssistBtn = q("startFormAssistBtn");
  if (startFormAssistBtn) {
    startFormAssistBtn.hidden = !["draft-studio", "form-queue"].includes(selectedModule) || !contactForm;
    startFormAssistBtn.disabled = !contactForm || !hasDraft || !String(state.selectedRow?.source_url || state.selectedRow?.contact_url || "").trim();
    startFormAssistBtn.textContent = "Open Form + Copy Pack";
    startFormAssistBtn.title = "Logs an assisted handoff, opens the validation page, and copies the exact subject/body pack. Use Capture Submitted Form after you submit.";
  }
  const saveAndStageDraftBtn = q("saveAndStageDraftBtn");
  if (saveAndStageDraftBtn) {
    saveAndStageDraftBtn.textContent = contactForm ? "Capture Submitted Form & Next" : "Save & Stage Draft";
    saveAndStageDraftBtn.disabled = (!hasDraft && !(contactForm && hasContact)) || (contactForm && !String(state.selectedRow?.source_url || state.selectedRow?.contact_url || "").trim());
  }
  renderDiscoveryAddContactShell(state.selectedRow);
  renderLeadEmailShell(state.selectedRow);
}

function renderDetailChecklist(row) {
  const box = q("detailChecklist");
  if (!box) return;
  if (!row) {
    box.innerHTML = `
      <div class="checklist-card">
        <div class="checklist-label">Next step</div>
        <strong>Select a record</strong>
        <p>Pick a row in the current lane to see why it is here and what the recommended operator action is.</p>
      </div>
    `;
    return;
  }
  const operatorState = row.operator_state || row.state || row.status || row.thread_status || "new";
  const whyHere = row.why_here || row.thread_reason || "This record is waiting on operator review.";
  const recommendedAction = row.recommended_action || "Inspect the record and choose the next action.";
  box.innerHTML = `
    <div class="checklist-card">
      <div class="checklist-label">Operator state</div>
      <strong><span class="pill ${esc(String(operatorState))}">${esc(operatorState)}</span></strong>
      <p>${esc(whyHere)}</p>
    </div>
    <div class="checklist-card">
      <div class="checklist-label">Recommended action</div>
      <strong>${esc(recommendedAction)}</strong>
      <p>${esc(row.next_action || row.classification_reason || row.reason || "")}</p>
    </div>
  `;
}

function responseDetailItems(row) {
  const items = [
    ["CRM organization", row.crm_organization || row.organization || ""],
    ["CRM email", row.crm_email || row.primary_email || row.email || ""],
    ["Reply from", row.reply_from_email || ""],
    ["Sender", row.reply_sender || ""],
    ["Review bucket", row.review_bucket || ""],
    ["AI outcome", row.reply_outcome || row.response_match_outcome || ""],
    ["Match confidence", row.match_confidence || ""],
    ["Operator state", row.operator_state || ""],
    ["Why classified this way", row.classification_reason || ""],
    ["Matched by", row.matched_by || ""],
    ["Match reason", row.match_reason || ""],
    ["Keyword hit", row.keyword_hit || ""],
    ["Ignore reason", row.ignore_reason || ""],
    ["Draft blocked", row.draft_blocked ? "yes" : "no"],
    ["Resulting thread status", row.resulting_thread_status || row.thread_status || ""],
    ["Recommended action", row.recommended_action || ""],
    ["Last reply", row.last_response_at || row.reply_received_at || ""],
    ["Review state", row.review_state || ""],
  ];
  if (row.is_bounced) {
    items.push(["Bounce reason", row.bounce_reason || "Current email bounced"]);
    items.push(["Bounce recovery", `${row.alternate_email_count || 0} alternate email(s) available`]);
  }
  return items;
}

function draftDetailItems(row) {
  const items = [
    ["Contact", row.contact_name || ""],
    ["Email", row.primary_email || row.email || ""],
    ["Operator state", row.operator_state || ""],
    ["Copy source", row.draft_provenance_label || humanizeDraftProvenance(row.draft_provenance || "")],
    ["Copy reason", row.draft_provenance_reason || ""],
    ["Playbook", row.segment_playbook_label || ""],
    ["Why this is here", row.why_here || row.thread_reason || ""],
    ["Recommended action", row.recommended_action || ""],
    ["Sent count", row.sent_count || 0],
    ["Follow-up count", row.followup_count || 0],
    ["Last outbound", row.last_outbound_at || row.last_contacted_at || ""],
    ["Campaign", row.campaign_name || ""],
    ["Updated", row.updated_at || row.draft_updated_at || row.created_at || ""],
  ];
  if (row.is_bounced) {
    items.push(["Bounce reason", row.bounce_reason || "Current email bounced"]);
    items.push(["Recovery path", `${row.alternate_email_count || 0} alternate email(s) ready`]);
  }
  return items;
}

function genericDetailItems(row) {
  const items = [
    ["Contact", row.contact_name || ""],
    ["Email", row.primary_email || row.email || ""],
    ["Operator state", row.operator_state || row.thread_status || row.workflow_stage || ""],
    ["Playbook", row.segment_playbook_label || ""],
    ["Why this is here", row.why_here || row.thread_reason || ""],
    ["Recommended action", row.recommended_action || ""],
    ["Sent count", row.sent_count || 0],
    ["Follow-up count", row.followup_count || 0],
    ["Last outbound", row.last_outbound_at || row.last_contacted_at || ""],
    ["Website", row.source_url || ""],
    ["Priority", `${row.priority_label || ""} ${row.priority_score || ""}`.trim()],
  ];
  if (row.is_bounced) {
    items.push(["Bounce reason", row.bounce_reason || "Current email bounced"]);
    items.push(["Recovery path", `${row.alternate_email_count || 0} alternate email(s) ready`]);
  }
  return items;
}

function renderDetailSummary(row) {
  if (!row) {
    q("detailTitle").textContent = "No selection";
    q("selectedStage").textContent = "No selection";
    q("detailSummary").innerHTML = `<div class="detail-item"><b>Selection</b>Select a lead from the inbox to inspect and triage it.</div>`;
    renderDetailChecklist(null);
    updateActionState();
    return;
  }
  const detailModule = activeModuleForRow(row);
  q("detailTitle").textContent = detailModule === "discovery-lab"
    ? (row.organization || row.website || row.source_url || row.contact_name || `Lead ${row.id || ""}`)
    : (row.organization || row.contact_name || row.email || `Record ${row.id || ""}`);
  q("selectedStage").textContent = detailModule === "discovery-lab" ? (row.operator_state || discoveryLeadState(row)) : (row.operator_state || rowStage(row));
  const items = detailModule === "discovery-lab"
    ? discoveryLeadSummaryItems(row)
    : detailModule === "response-monitor"
      ? responseDetailItems(row)
      : detailModule === "draft-studio"
        ? draftDetailItems(row)
        : genericDetailItems(row);
  if (row.prompt_version) {
    items.push(["Prompt version", row.prompt_version]);
  }
  if (Array.isArray(row.lint) && row.lint.length) {
    items.push(["Draft lint", `${row.lint.length} warning(s)`]);
  }
  if (row.is_bounced) {
    items.push(["Draftable after swap", row.draftable_after_swap ? "yes" : "no"]);
  }
  q("detailSummary").innerHTML = items.map(([label, value]) => `<div class="detail-item"><b>${esc(label)}</b>${esc(value)}</div>`).join("");
  renderDetailChecklist(row);
  renderBounceBanner(row);
  updateActionState();
}

function formatTimelineEvents(events = []) {
  if (!Array.isArray(events) || !events.length) {
    return "No timeline events yet.";
  }
  return events.map((event) => {
    const stamp = event.created_at || event.updated_at || event.occurred_at || event.received_at || event.sent_at || "";
    const label = event.event_type || event.touch_type || event.status || event.kind || "event";
    const note = event.notes || event.reason || event.subject || event.body_excerpt || event.message_id || "";
    return `${stamp}  ${label}${note ? `\n  ${note}` : ""}`;
  }).join("\n\n");
}

function formatResponseReview(row, detail) {
  const review = detail?.reply_review || detail?.review || {};
  const lines = [
    `CRM organization: ${row.crm_organization || row.organization || "-"}`,
    `CRM email: ${row.crm_email || row.email || "-"}`,
    `Reply from: ${review.reply_from_email || row.reply_from_email || "-"}`,
    `Reply subject: ${review.reply_subject || row.reply_subject || "-"}`,
    `Sender: ${review.reply_sender || row.reply_sender || "-"}`,
    `Received: ${review.reply_received_at || row.reply_received_at || row.last_response_at || "-"}`,
    `Review bucket: ${review.review_bucket || row.review_bucket || "-"}`,
    `Matched by: ${review.matched_by || row.matched_by || "-"}`,
    `Confidence: ${review.match_confidence || row.match_confidence || "-"}`,
    `Match reason: ${review.match_reason || row.match_reason || "-"}`,
    `Classification source: ${review.classification_source || row.classification_source || "-"}`,
    `Classification reason: ${review.classification_reason || row.classification_reason || "-"}`,
    `Keyword hit: ${review.keyword_hit || row.keyword_hit || "-"}`,
    `Ignore reason: ${review.ignore_reason || row.ignore_reason || "-"}`,
    `AI outcome: ${row.reply_outcome || row.response_match_outcome || "-"}`,
    `Bounced: ${row.is_bounced ? "yes" : "no"}`,
    `Draft blocked: ${(row.draft_blocked ? "yes" : "no")}`,
    `Resulting thread status: ${row.resulting_thread_status || row.thread_status || "-"}`,
    "",
    "Reply excerpt:",
    review.reply_excerpt || row.reply_excerpt || "-",
    "",
    "Timeline:",
    formatTimelineEvents(detail?.timeline || []),
  ];
  return lines.join("\n");
}

function renderDraftWorkflowBanner(row) {
  const box = q("draftWorkflowBanner");
  if (!box) return;
  if (!row || activeModuleForRow(row) !== "draft-studio") {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  if (isContactFormRow(row)) {
    const formUrl = row.source_url || row.contact_url || row.website_url || "";
    box.hidden = false;
    box.innerHTML = `
      <strong>Contact form workflow</strong>
      <div>This lead uses a validated contact form instead of a direct email. Review the copy below, open the form page, paste the message, then click <em>Mark Contact Form Submitted</em> so reply monitoring starts for this thread.</div>
      <div>${formUrl ? `Form page: ${esc(formUrl)}` : "Add the exact contact form page before submitting."}</div>
    `;
    return;
  }
  const provenance = row.draft_provenance_label || humanizeDraftProvenance(row.draft_provenance || "");
  const playbook = row.segment_playbook_label || "";
  if (provenance || playbook) {
    box.hidden = false;
    box.innerHTML = `
      <strong>Draft quality signal</strong>
      <div>${provenance ? `Copy source: ${esc(provenance)}.` : ""}${playbook ? ` Playbook: ${esc(playbook)}.` : ""}</div>
      <div>${esc(row.draft_provenance_reason || row.segment_playbook_reason || "Review the tone and fit before staging.")}</div>
    `;
    return;
  }
  box.hidden = true;
  box.innerHTML = "";
}

async function renderDetail() {
  let row = state.selectedRow;
  state.detailData = null;
  renderDetailSummary(row);
  if (!row) {
    state.showAddOrgContactForm = false;
    resetAddContactForm(null);
    renderDiscoveryAddContactShell(null);
    q("timelineBox").textContent = "Select a record to inspect the timeline.";
    q("alternateEmailSelect").innerHTML = `<option value="">No alternate email loaded</option>`;
    syncLeadEmailInputs("");
    renderLeadEmailShell(null);
    renderContactFormHelperShell({}, null);
    renderDealTrackerShell({}, null);
    renderBounceBanner(null);
    renderDraftLintBox([], "");
    renderDraftWorkflowBanner(null);
    return;
  }

  if (row.draft_id) {
    const draftDetail = await apiGet(`/api/draft/${row.draft_id}`);
    row = { ...row, ...draftDetail };
    state.selectedRow = row;
    renderDetailSummary(row);
  }

  q("reasonBox").value = row.reason || row.decision_reason || "";
  q("contactNameBox").value = row.contact_name || "";
  q("organizationBox").value = row.organization || "";
  syncLeadEmailInputs(row.email || row.primary_email || "");
  q("categoryBox").value = row.category || "";
  q("subcategoryBox").value = row.subcategory || "";
  q("sourceUrlBox").value = row.source_url || row.contact_url || row.website_url || row.website || "";
  q("contactNotesBox").value = row.review_notes || row.notes || row.evidence_snippet || "";
  q("draftSubjectBox").value = row.subject || "";
  q("draftBodyBox").value = row.body || "";
  q("manualUrlBox").value = row.source_url || row.contact_url || row.website_url || row.website || "";
  q("replyOutcome").value = row.reply_outcome || "";
  q("followupDueBox").value = (row.followup_due_at || "").slice(0, 10);
  q("nextActionBox").value = row.next_action || "";
  q("overrideDecision").value = row.decision === "HOLD" ? "HOLD" : row.decision === "REVIEW" ? "REVIEW" : "SEND";
  renderDraftLintBox(row.lint || [], row.prompt_version || "");
  renderDraftWorkflowBanner(row);
  renderContactFormHelperShell({}, row);
  renderDealTrackerShell({}, row);
  if (activeModuleForRow(row) !== "discovery-lab") {
    state.showAddOrgContactForm = false;
  }
  const addContextChanged = rowSelectionKey(row) !== state.addContactContextKey;
  if (!state.showAddOrgContactForm || addContextChanged) {
    resetAddContactForm(row);
  }
  renderDiscoveryAddContactShell(row);
  if (q("responseReviewContactBox")) q("responseReviewContactBox").value = row.contact_id || "";
  if (q("responseReviewThreadBox")) q("responseReviewThreadBox").value = row.thread_id || "";

  if (row.contact_id) {
    const detail = await apiGet(`/api/contact/${row.contact_id}/detail`);
    state.detailData = detail;
    row = { ...row, ...(detail.contact || {}), ...detail, ...(detail.reply_review || {}) };
    state.selectedRow = row;
    syncLeadEmailInputs(row.email || row.primary_email || "");
    renderDetailSummary(row);
    renderDraftWorkflowBanner(row);
    renderContactFormHelperShell(detail, row);
    renderDealTrackerShell(detail, row);
    const alternateEmails = detail.alternate_emails || [];
    q("alternateEmailSelect").innerHTML = alternateEmails.length
      ? `<option value="">Choose alternate organization email</option>${alternateEmails.map((item) => `<option value="${esc(item.email || "")}" data-contact-name="${esc(item.contact_name || "")}" data-source-url="${esc(item.source_url || item.website_url || "")}" data-match-type="${esc(item.match_type || "")}" data-confidence="${esc(String(item.confidence_score || ""))}" data-state="${esc(item.state || "")}">${esc(item.email || "")}${item.contact_name ? ` • ${esc(item.contact_name)}` : ""}${item.match_type ? ` • ${esc(String(item.match_type).replaceAll("_", " "))}` : ""}</option>`).join("")}`
      : `<option value="">No alternate email loaded</option>`;
  } else {
    q("alternateEmailSelect").innerHTML = `<option value="">No alternate email loaded</option>`;
  }
  renderLeadEmailShell(row);

  if (row.review_id) {
    const detail = await apiGet(`/api/response-review/${row.review_id}`);
    state.detailData = { ...(state.detailData || {}), ...detail };
    row = { ...row, ...(detail.review || {}), ...(detail.reply_review || {}) };
    state.selectedRow = row;
    renderDetailSummary(row);
    renderDraftWorkflowBanner(row);
    renderContactFormHelperShell(state.detailData, row);
    renderDealTrackerShell(state.detailData, row);
    q("timelineBox").textContent = formatResponseReview(row, detail);
  } else if (row.thread_id) {
    const detail = await apiGet(`/api/thread/${row.thread_id}`);
    state.detailData = { ...(state.detailData || {}), ...detail };
    row = { ...row, ...(detail.reply_review || {}) };
    state.selectedRow = row;
    renderDetailSummary(row);
    renderDraftWorkflowBanner(row);
    renderContactFormHelperShell(state.detailData, row);
    renderDealTrackerShell(state.detailData, row);
    q("timelineBox").textContent = activeModuleForRow(row) === "response-monitor"
      ? formatResponseReview(row, detail)
      : formatTimelineEvents(detail.timeline || []);
  } else if (row.contact_id) {
    renderContactFormHelperShell(state.detailData, row);
    renderDealTrackerShell(state.detailData, row);
    q("timelineBox").textContent = activeModuleForRow(row) === "response-monitor"
      ? formatResponseReview(row, state.detailData)
      : formatTimelineEvents(state.detailData.timeline || []);
  } else if (activeModuleForRow(row) === "discovery-lab") {
    const [detail, runs] = await Promise.all([
      apiGet(`/api/discovery/candidate/${row.id}`),
      apiGet("/api/discovery/runs"),
    ]);
    q("contactNotesBox").value = detail.review_notes || q("contactNotesBox").value;
    q("timelineBox").textContent = `Lead evidence:\n${detail.evidence_snippet || detail.decision_reason || "-"}\n\nRecent discovery runs:\n${runs.slice(0, 5).map((run) => `${run.started_at || ""}  ${run.source_name || run.keyword}  (${run.status}, ${run.result_count})`).join("\n") || "No recent runs."}`;
    renderContactFormHelperShell({}, row);
    renderDealTrackerShell({}, row);
  } else {
    q("timelineBox").textContent = formatTimelineEvents(state.detailData?.timeline || []) || JSON.stringify(row, null, 2);
  }
  renderBounceBanner(row);
  renderDiscoveryAddContactShell(row);
}

async function loadModule(name) {
  const tableWrap = q("tableWrap");
  const scrollTop = tableWrap ? tableWrap.scrollTop : 0;
  const pageScroll = window.scrollY;
  const prevTab = state.detailTab;
  const prevIds = new Set(state.selectedIds);
  const prevRowKey = state.selectedRow ? rowSelectionKey(state.selectedRow) : null;

  state.currentModule = name;
  document.body.dataset.module = name;
  if (state.summary) {
    renderStats(state.summary);
  }
  renderModules();
  const config = moduleConfig(name);
  q("moduleEyebrow").textContent = name === "today-queue"
    ? "Daily operator lane"
    : name === "discovery-lab"
      ? "Discover lane"
      : name === "form-queue"
        ? "Contact form lane"
        : name === "draft-studio"
          ? "Draft lane"
          : name === "response-monitor"
            ? "Responses lane"
            : "Workspace lane";
  q("moduleTitle").textContent = config.title;
  q("moduleDescription").textContent = config.description;
  configureModuleFilters(name);
  configureModuleActions(name);
  configureDetailTabs(name);
  if (name === "discovery-lab") {
    const [runs, candidates, sources] = await Promise.all([
      apiGet("/api/discovery/runs"),
      apiGet(`/api/discovery/candidates${state.includeDiscardedCandidates ? "?include_discarded=true" : ""}`),
      apiGet("/api/discovery/sources"),
    ]);
    state.discoveryRuns = runs;
    state.discoverySources = sources;
    state.rows = candidates;
  } else {
    state.discoveryRuns = [];
    state.discoverySources = [];
    state.rows = await apiGet(config.url);
  }
  state.filteredRows = [...state.rows];
  q("searchBox").value = "";
  q("decisionFilter").value = "";
  q("stageFilter").value = "";
  
  state.selectedIds = prevIds;
  state.selectedRow = prevRowKey ? state.rows.find((r) => rowSelectionKey(r) === prevRowKey) || null : null;
  
  applyFilters();
  renderDiscoveryWorkbench();
  renderResponseAudit();
  if (name === "discovery-lab") {
    setDetailTab("overview");
  } else if (name === "today-queue") {
    setDetailTab("overview");
  } else if (name === "draft-studio") {
    setDetailTab("draft");
  } else if (name === "form-queue") {
    setDetailTab("draft");
  } else if (name === "response-monitor") {
    setDetailTab("overview");
  } else {
    setDetailTab(prevTab || "overview");
  }
  await renderDetail();

  if (tableWrap) tableWrap.scrollTop = Math.max(0, scrollTop - 100);
  window.scrollTo(0, pageScroll);
}

async function refreshAll(moduleName = state.currentModule) {
  renderStats(await apiGet("/api/summary"));
  await loadModule(moduleName);
}

async function pollOperation(operationId, moduleName = state.currentModule) {
  for (;;) {
    const operation = await apiGet(`/api/operation/${operationId}`);
    if (["sync_workspace", "sync_sent", "sync_inbox", "review"].includes(operation.operation_type)) {
      state.latestSyncOperation = operation;
      renderSyncStatus(operation);
      const overall = syncOverallStatus(operation);
      if (overall === "running") {
        const summary = syncSummary(operation);
        setStatus(`${syncStepLabel(summary.current_step)}...`);
      } else if (overall === "partial_failure") {
        setStatus(operation.error_message || "Workspace sync completed with partial failures.");
      } else if (overall === "failed") {
        setStatus(operation.error_message || "Workspace sync failed.");
      } else {
        setStatus("Workspace sync completed.");
      }
  } else if (operation.operation_type === "auto_review_discovery") {
    setStatus(autoReviewStatusMessage(operation));
  } else if (operation.operation_type === "submit_contact_forms") {
    const result = operation?.summary?.result || {};
    if (operation.status === "running") {
      setStatus("Auditing and submitting contact forms one at a time...");
    } else {
      setStatus(result.summary || `Contact-form automation completed: ${result.submitted || 0} submitted, ${result.needs_user_assistance || 0} need help.`);
    }
  } else if (operation.status === "failed" && operation.error_message) {
    setStatus(operation.error_message);
    } else {
      setStatus(operation);
    }
    updateActionState();
    if (operation.status !== "running") {
      await refreshAll(moduleName);
      return operation;
    }
    await new Promise((resolve) => window.setTimeout(resolve, 1200));
  }
}

async function startOperation(operationType, payload, moduleName) {
  const labels = {
    sync_workspace: "Starting workspace sync...",
    submit_contact_forms: "Starting contact-form automation...",
  };
  setStatus(labels[operationType] || `Starting ${operationType}...`);
  const operation = await apiPost("/api/operations", { operation_type: operationType, payload });
  if (["sync_workspace", "sync_sent", "sync_inbox", "review"].includes(operationType)) {
    state.latestSyncOperation = operation;
    renderSyncStatus(operation);
    updateActionState();
  }
  return pollOperation(operation.id, moduleName);
}

function selectVisibleRows() {
  for (const row of state.filteredRows) {
    const rowId = rowSelectionId(row);
    if (!rowId) continue;
    state.selectedIds.add(`${rowSelectionType(row)}:${rowId}`);
  }
  renderTable();
}

function selectApprovedDrafts() {
  for (const row of state.filteredRows) {
    if (rowSelectionType(row) !== "draft") continue;
    if (row.status !== "approved") continue;
    state.selectedIds.add(`draft:${rowSelectionId(row)}`);
  }
  renderTable();
  setStatus("Selected drafts that are ready to stage in the current filtered view.");
}

function clearSelection() {
  state.selectedIds.clear();
  renderTable();
}

function promotedNoDraftRebuildRows() {
  const selectedRows = [...state.selectedIds]
    .map((key) => state.rows.find((row) => rowSelectionKey(row) === key) || null)
    .filter(Boolean);
  const selectedPromoted = selectedRows.filter((row) => String(row.queue_kind || row.operator_state || "") === "promoted_no_draft");
  if (selectedPromoted.length) return selectedPromoted;
  if (state.selectedRow && String(state.selectedRow.queue_kind || state.selectedRow.operator_state || "") === "promoted_no_draft") {
    return [state.selectedRow];
  }
  if (state.currentModule === "today-queue") {
    return state.filteredRows.filter((row) => String(row.queue_kind || "") === "promoted_no_draft");
  }
  return [];
}

function promotedNoDraftRebuildPayload() {
  const rows = promotedNoDraftRebuildRows();
  return {
    rows,
    payload: {
      mode: "promoted_no_draft",
      contact_ids: [...new Set(rows.map((row) => Number(row.contact_id || 0)).filter(Boolean))],
      thread_ids: [...new Set(rows.map((row) => Number(row.thread_id || 0)).filter(Boolean))],
    },
  };
}

async function handleRebuildDrafts() {
  const targeted = promotedNoDraftRebuildPayload();
  if (targeted.rows.length) {
    await startOperation("rebuild_drafts", targeted.payload, state.currentModule);
    return;
  }
  if (state.currentModule === "today-queue") {
    setStatus("Filter Today Queue to promoted/no draft rows or select the promoted threads you want to build.");
    return;
  }
  await startOperation("rebuild_drafts", {}, "draft-studio");
}

async function handleApproveAndStageSelected() {
  const ids = [...state.selectedIds].filter((value) => value.startsWith("draft:")).map((value) => Number(value.split(":")[1])).filter(Boolean);
  if (!ids.length) {
    return setStatus("Select one or more draft rows first.");
  }
  await apiPost("/api/drafts/approve", { draft_ids: ids });
  await startOperation("stage_drafts", { draft_ids: ids, scope: "selected" }, "draft-studio");
}

// handleStageSelected Removed as redundant

async function handleStageApproved() {
  await startOperation("stage_drafts", { scope: "approved_all" }, "draft-studio");
}

async function handleRestageCurrentBatch() {
  await startOperation("restage_current_drafts", { clear_imap_folder: true }, "draft-studio");
}

function buildDiscoveryPayload(runDeeper = false) {
  return {
    keywords: [],
    source_type: q("discoverSourceType").value.trim(),
    source_name: q("discoverCuratedSource").value.trim(),
    seed_input: q("discoverBox").value.trim(),
    run_deeper: runDeeper,
  };
}

async function runDiscovery(runDeeper = false) {
  const payload = buildDiscoveryPayload(runDeeper);
  if (!payload.source_type || !payload.source_name) {
    return setStatus("Choose a source type and curated source before running discovery.");
  }
  const operation = await apiPost("/api/discovery/run", payload);
  return pollOperation(operation.id, "discovery-lab");
}

async function runDailyRefill() {
  const operation = await apiPost("/api/discovery/run", { mode: "daily_refill" });
  return pollOperation(operation.id, "discovery-lab");
}

async function runAutoReviewDiscovery() {
  const candidateIds = state.filteredRows
    .filter((row) => activeModuleForRow(row) === "discovery-lab" && Number(row.id || 0) > 0)
    .map((row) => Number(row.id || 0))
    .slice(0, 20);
  if (!candidateIds.length) {
    return setStatus("No visible discovery rows are available for auto review.");
  }
  const operation = await apiPost("/api/discovery/run", {
    mode: "auto_review",
    source_type: q("discoverSourceType").value || "",
    candidate_ids: candidateIds,
    limit: candidateIds.length,
  });
  setStatus(`Starting auto review for ${candidateIds.length} visible discovery lead${candidateIds.length === 1 ? "" : "s"}...`);
  return pollOperation(operation.id, "discovery-lab");
}

async function handleContactUpdate() {
  if (activeModuleForRow(state.selectedRow) === "discovery-lab") {
    const candidateId = Number(state.selectedRow?.id || 0);
    if (!candidateId) return setStatus("Select a discovery lead first.");
    await apiPost(`/api/discovery/candidate/${candidateId}/update`, {
      email: selectedLeadEmail(),
      contact_name: q("contactNameBox").value.trim(),
      organization: q("organizationBox").value.trim(),
      category: q("categoryBox").value.trim(),
      subcategory: q("subcategoryBox").value.trim(),
      source_url: q("sourceUrlBox").value.trim(),
      review_notes: q("contactNotesBox").value.trim(),
    });
    await refreshAndSelectDiscoveryCandidate(candidateId);
    setStatus(`Saved this lead${selectedLeadEmail() ? ` with ${selectedLeadEmail()}` : ""}.`);
    return;
  }
  const selectionKey = rowSelectionKey(state.selectedRow || {});
  const contactId = selectedContactId();
  if (!contactId) return setStatus("Select a contact row first.");
  await apiPost(`/api/contact/${contactId}/update`, {
    email: selectedLeadEmail(),
    contact_name: q("contactNameBox").value.trim(),
    organization: q("organizationBox").value.trim(),
    category: q("categoryBox").value.trim(),
    subcategory: q("subcategoryBox").value.trim(),
    source_url: q("sourceUrlBox").value.trim(),
    notes: q("contactNotesBox").value.trim(),
  });
  await refreshAll(state.currentModule);
  await restoreSelectionAfterRefresh(selectionKey, contactId);
  setStatus(`Saved this lead${selectedLeadEmail() ? ` with ${selectedLeadEmail()}` : ""}.`);
}

async function handleSaveDealTracker() {
  const contactId = selectedContactId();
  if (!contactId) return setStatus("Select a contact row first.");
  const selectionKey = rowSelectionKey(state.selectedRow || {});
  await apiPost(`/api/contact/${contactId}/deal`, {
    stage: q("dealStageBox")?.value || "new",
    next_action: q("dealNextActionBox")?.value.trim() || "",
    notes: q("dealNotesBox")?.value.trim() || "",
  });
  await refreshAll(state.currentModule);
  await restoreSelectionAfterRefresh(selectionKey, contactId);
  setStatus("Saved the sales tracker for this lead.");
}

async function handleApplyLeadEmail() {
  const email = selectedLeadEmail();
  if (!email) return setStatus("Paste the better email address first.");
  syncLeadEmailInputs(email);
  if (activeModuleForRow(state.selectedRow) === "discovery-lab") {
    const candidateId = Number(state.selectedRow?.id || 0);
    if (!candidateId) return setStatus("Select a discovery lead first.");
    await apiPost(`/api/discovery/candidate/${candidateId}/update`, {
      email,
      contact_name: q("contactNameBox").value.trim(),
      organization: q("organizationBox").value.trim(),
      category: q("categoryBox").value.trim(),
      subcategory: q("subcategoryBox").value.trim(),
      source_url: q("sourceUrlBox").value.trim(),
      review_notes: q("contactNotesBox").value.trim(),
    });
    await refreshAndSelectDiscoveryCandidate(candidateId);
    setStatus(`Updated this discovery lead to ${email}.`);
    return;
  }
  const selectionKey = rowSelectionKey(state.selectedRow || {});
  const contactId = selectedContactId();
  if (!contactId) return setStatus("Select a contact row first.");
  await apiPost(`/api/contact/${contactId}/update`, {
    email,
    contact_name: q("contactNameBox").value.trim(),
    organization: q("organizationBox").value.trim(),
    category: q("categoryBox").value.trim(),
    subcategory: q("subcategoryBox").value.trim(),
    source_url: q("sourceUrlBox").value.trim(),
    notes: q("contactNotesBox").value.trim(),
  });
  await refreshAll(state.currentModule);
  await restoreSelectionAfterRefresh(selectionKey, contactId);
  setStatus(`Updated this lead to ${email}.`);
}

async function handleAddOrgContact() {
  if (activeModuleForRow(state.selectedRow) !== "discovery-lab") {
    return setStatus("Select a discovery organization row first.");
  }
  const candidateId = Number(state.selectedRow?.id || 0);
  if (!candidateId) return setStatus("Select a discovery lead first.");
  const contactName = q("addContactNameBox").value.trim();
  const email = q("addContactEmailBox").value.trim();
  if (!contactName && !email) {
    openAddContactForm();
    return;
  }
  const result = await apiPost(`/api/discovery/candidate/${candidateId}/add-contact`, {
    email,
    contact_name: contactName,
    organization: q("addOrganizationBox").value.trim() || q("organizationBox").value.trim(),
    category: q("categoryBox").value.trim(),
    subcategory: q("subcategoryBox").value.trim(),
    source_url: q("addSourceUrlBox").value.trim() || q("sourceUrlBox").value.trim(),
    review_notes: q("addContactNotesBox").value.trim(),
  });
  const candidate = result.candidate || result;
  closeAddContactForm();
  await refreshAndSelectDiscoveryCandidate(candidate.id);
  setStatus(`Added ${candidate.contact_name || candidate.email} to ${candidate.organization || "the organization"} for review.`);
}

function handleUseAlternateEmail() {
  const select = q("alternateEmailSelect");
  const option = select?.selectedOptions?.[0];
  const email = option?.value || "";
  if (!email) return setStatus("Choose an alternate organization email first.");
  const selectedModule = activeModuleForRow(state.selectedRow);
  const contactName = option?.dataset?.contactName || q("contactNameBox").value.trim();
  const sourceUrl = option?.dataset?.sourceUrl || q("sourceUrlBox").value.trim();
  syncLeadEmailInputs(email);
  if (contactName) {
    q("contactNameBox").value = contactName;
  }
  if (sourceUrl) {
    q("sourceUrlBox").value = sourceUrl;
  }
  const matchType = String(option.dataset.matchType || "").replaceAll("_", " ");
  if (selectedModule === "draft-studio" && selectedContactId() && !isBouncedRow()) {
    return apiPost(`/api/contact/${selectedContactId()}/update`, {
      email,
      contact_name: contactName,
      organization: q("organizationBox").value.trim(),
      category: q("categoryBox").value.trim(),
      subcategory: q("subcategoryBox").value.trim(),
      source_url: sourceUrl,
      notes: q("contactNotesBox").value.trim(),
    }).then(async () => {
      await refreshAll("draft-studio");
      setStatus(`Switched this draft to ${email}${matchType ? ` (${matchType})` : ""}. Review the copy, then stage when ready.`);
    });
  }
  setStatus(
    isBouncedRow()
      ? `Loaded alternate email ${email}${matchType ? ` (${matchType})` : ""}. Use Save Replacement Email to update the record, or Swap Email + Return To Queue to recover this bounced contact.`
      : `Loaded alternate email ${email}${matchType ? ` (${matchType})` : ""}. Click Apply Email Change to switch this lead to the new address.`
  );
}

async function handleDraftQueueAction(action) {
  const draftId = selectedDraftId();
  const contactId = selectedContactId();
  const reason = q("reasonBox").value.trim();
  if (action === "queue" && contactId) {
    await apiPost(`/api/contact/${contactId}/return-to-queue`, { reason });
    await refreshAll("draft-studio");
    return;
  }
  if (!draftId) return setStatus("Select a draft row first.");
  const endpointMap = {
    remove: "remove",
    review: "review",
    hold: "hold",
    archive: "archive",
    queue: "queue",
  };
  await apiPost(`/api/draft/${draftId}/${endpointMap[action]}`, { reason });
  await refreshAll("draft-studio");
}

async function handleReturnToQueue() {
  const contactId = selectedContactId();
  if (!contactId) return setStatus("Select a contact row first.");
  const payload = {
    email: q("contactEmailBox").value.trim(),
    contact_name: q("contactNameBox").value.trim(),
    organization: q("organizationBox").value.trim(),
    category: q("categoryBox").value.trim(),
    subcategory: q("subcategoryBox").value.trim(),
    source_url: q("sourceUrlBox").value.trim(),
    notes: q("contactNotesBox").value.trim(),
    reason: q("reasonBox").value.trim() || "Returned to queue from UI",
  };
  const result = isBouncedRow()
    ? await apiPost(`/api/contact/${contactId}/swap-email-and-queue`, payload)
    : await apiPost(`/api/contact/${contactId}/return-to-queue`, { reason: payload.reason });
  await refreshAll(state.currentModule);
  setStatus(result.reason || (result.restored ? "Draft restored to queue." : result.created ? "New draft created and returned to queue." : "Contact returned to queue."));
}

async function handleBatchDraftAction(action) {
  const draftIds = [...state.selectedIds]
    .filter((value) => value.startsWith("draft:"))
    .map((value) => Number(value.split(":")[1]))
    .filter(Boolean);
  if (!draftIds.length) return setStatus("Select one or more draft rows first.");
  await apiPost("/api/drafts/action", {
    action,
    draft_ids: draftIds,
    reason: q("reasonBox").value.trim(),
  });
  await refreshAll("draft-studio");
}

async function handleMarkBounced() {
  const contactId = selectedContactId();
  if (!contactId) return setStatus("Select a contact row first.");
  const result = await apiPost(`/api/contact/${contactId}/mark-bounced`, {
    reason: q("reasonBox").value.trim() || "Marked bounced from UI",
  });
  await refreshAll(state.currentModule);
  setStatus(result.recommended_action || result.reason || "Contact marked bounced.");
}

async function handleDecision(action) {
  const contactId = selectedContactId();
  if (!contactId) return setStatus("Select a contact row first.");
  if (action === "save") {
    await apiPost(`/api/contact/${contactId}/override`, { decision: q("overrideDecision").value, reason: q("reasonBox").value.trim() || "manual override" });
  } else if (action === "clear") {
    await apiPost(`/api/contact/${contactId}/clear-override`, {});
  } else if (action === "suppress") {
    await apiPost(`/api/contact/${contactId}/suppress`, { reason: q("reasonBox").value.trim() || "Suppressed from UI" });
  } else if (action === "unsuppress") {
    await apiPost(`/api/contact/${contactId}/unsuppress`, {});
  }
  await startOperation("review", {}, state.currentModule);
}

async function handleReplyOutcome() {
  const threadId = selectedThreadId();
  const contactId = selectedContactId();
  const outcome = q("replyOutcome").value;
  if ((!contactId && !threadId) || !outcome) return;
  const url = threadId ? `/api/thread/${threadId}/classify-reply` : `/api/contact/${contactId}/reply-outcome`;
  await apiPost(url, {
    outcome,
    notes: q("reasonBox").value.trim(),
    followup_due_at: q("followupDueBox").value,
    next_action: q("nextActionBox").value.trim(),
  });
  await refreshAll("response-monitor");
}

async function handleSaveAndStageDraft() {
  if (isContactFormRow()) {
    const contactId = selectedContactId();
    if (!contactId) return setStatus("Select a contact row first.");
    const subject = q("draftSubjectBox").value.trim();
    const body = q("draftBodyBox").value.trim();
    const contactUrl = q("manualUrlBox").value.trim() || state.selectedRow?.source_url || state.selectedRow?.contact_url || "";
    if (!body) return setStatus("Build or edit the form copy before marking it submitted.");
    if (!contactUrl) return setStatus("Add the exact contact form page before marking this submission complete.");
    const nextContactId = state.currentModule === "form-queue" ? nextFormQueueContactId(contactId) : 0;
    const draftId = selectedDraftId();
    const result = draftId
      ? await apiPost(`/api/draft/${draftId}/submit-contact-form`, {
          subject,
          body,
          contact_url: contactUrl,
          notes: q("reasonBox").value.trim(),
          status: q("manualStatus")?.value || "submitted",
        })
      : await apiPost(`/api/contact/${contactId}/manual-outreach`, {
          channel: "contact_form",
          subject,
          body,
          contact_url: contactUrl,
          notes: q("reasonBox").value.trim(),
          status: q("manualStatus")?.value || "submitted",
        });
    if (state.currentModule === "form-queue") {
      await advanceFormQueueAfterSubmit(nextContactId, result.summary || "Contact form submission logged. Moved to the next form lead.");
      return;
    }
    await refreshAll(state.currentModule);
    setDetailTab("draft");
    setStatus(result.summary || "Contact form submission logged.");
    return;
  }
  const draftId = selectedDraftId();
  if (!draftId) return setStatus("Select a draft row first.");
  await apiPost(`/api/draft/${draftId}/save`, {
    subject: q("draftSubjectBox").value.trim(),
    body: q("draftBodyBox").value.trim(),
    status: "edited",
  });
  await apiPost(`/api/draft/${draftId}/approve`, {});
  await startOperation("stage_drafts", { draft_ids: [draftId], scope: "selected" }, "draft-studio");
}

async function handleAutoSubmitContactForm() {
  if (!isContactFormRow()) return setStatus("Select a contact-form lead first.");
  const draftId = selectedDraftId();
  if (!draftId) return setStatus("Build or select the contact-form draft before auto-submit.");
  const contactUrl = q("manualUrlBox")?.value.trim() || state.selectedRow?.source_url || state.selectedRow?.contact_url || "";
  if (!contactUrl) return setStatus("Add the exact contact form validation page before auto-submit.");
  await apiPost(`/api/draft/${draftId}/save`, {
    subject: q("draftSubjectBox").value.trim(),
    body: q("draftBodyBox").value.trim(),
    status: "edited",
  });
  const nextContactId = state.currentModule === "form-queue" ? nextFormQueueContactId(selectedContactId()) : 0;
  setStatus("Auditing the contact form page before any submit attempt...");
  const operation = await startOperation("submit_contact_forms", { draft_ids: [draftId], limit: 1 }, state.currentModule);
  const result = operation?.summary?.result || operation?.result || {};
  const first = (result.results || [])[0] || {};
  if (state.currentModule === "form-queue" && first.auto_submit_status === "submitted") {
    await advanceFormQueueAfterSubmit(nextContactId, result.summary || "Contact form auto-submitted. Moved to the next form lead.");
    return;
  }
  await refreshAll(state.currentModule);
  setStatus(first.reason || result.summary || "Contact form automation finished.");
}

async function handleStartFormAssist() {
  if (!isContactFormRow()) return setStatus("Select a contact-form lead first.");
  const draftId = selectedDraftId();
  if (!draftId) return setStatus("Build or select the contact-form draft before opening assisted submit.");
  const contactUrl = q("manualUrlBox")?.value.trim() || state.selectedRow?.source_url || state.selectedRow?.contact_url || "";
  if (!contactUrl) return setStatus("Add the exact contact form validation page before opening assisted submit.");
  await apiPost(`/api/draft/${draftId}/save`, {
    subject: q("draftSubjectBox").value.trim(),
    body: q("draftBodyBox").value.trim(),
    status: "edited",
  });
  const result = await apiPost(`/api/draft/${draftId}/start-contact-form-assist`, { contact_url: contactUrl });
  await navigator.clipboard.writeText(result.form_pack || `${result.subject || ""}\n\n${result.body || ""}`.trim());
  window.open(result.contact_url || contactUrl, "_blank", "noopener");
  await refreshAll(state.currentModule);
  setDetailTab("draft");
  setStatus("Opened the form and copied the form pack. After you complete CAPTCHA/submit, click Capture Submitted Form & Next so CRM records it.");
}

async function handleRegenerateDraft() {
  const draftId = selectedDraftId();
  if (!draftId) return setStatus("Select a draft row first.");
  await apiPost(`/api/draft/${draftId}/regenerate`, {});
  await refreshAll("draft-studio");
}

async function handleManualOutreach() {
  const contactId = selectedContactId();
  if (!contactId) return setStatus("Select a contact first.");
  const nextContactId = state.currentModule === "form-queue" ? nextFormQueueContactId(contactId) : 0;
  const result = await apiPost(`/api/contact/${contactId}/manual-outreach`, {
    channel: q("manualChannel").value,
    subject: q("draftSubjectBox").value.trim(),
    body: q("draftBodyBox").value.trim(),
    contact_url: q("manualUrlBox").value.trim(),
    notes: q("reasonBox").value.trim(),
    status: q("manualStatus").value,
  });
  if (state.currentModule === "form-queue") {
    await advanceFormQueueAfterSubmit(nextContactId, result.summary || "Manual contact-form outreach logged. Moved to the next form lead.");
    return;
  }
  await refreshAll("response-monitor");
  setStatus(result.summary || "Manual outreach logged.");
}

async function handleBatchDecision() {
  const ids = [...state.selectedIds]
    .filter((value) => value.startsWith("contact:") || value.startsWith("thread:"))
    .map((value) => Number(value.split(":")[1]))
    .filter(Boolean);
  if (!ids.length) return setStatus("Select one or more contact rows first.");
  const decision = q("overrideDecision").value;
  const reason = q("reasonBox").value.trim() || `Batch ${decision.toLowerCase()} from UI`;
  for (const contactId of ids) {
    const row = state.filteredRows.find((item) => Number(item.contact_id || item.thread_id) === contactId);
    const targetId = Number(row?.contact_id || contactId);
    await apiPost(`/api/contact/${targetId}/override`, { decision, reason });
  }
  await startOperation("review", {}, "pipeline");
}

async function handleBatchSuppress() {
  const ids = [...state.selectedIds]
    .filter((value) => value.startsWith("contact:") || value.startsWith("thread:"))
    .map((value) => Number(value.split(":")[1]))
    .filter(Boolean);
  if (!ids.length) return setStatus("Select one or more contact rows first.");
  const reason = q("reasonBox").value.trim() || "Batch suppressed from UI";
  for (const contactId of ids) {
    const row = state.filteredRows.find((item) => Number(item.contact_id || item.thread_id) === contactId);
    const targetId = Number(row?.contact_id || contactId);
    await apiPost(`/api/contact/${targetId}/suppress`, { reason });
  }
  await startOperation("review", {}, "pipeline");
}

async function handlePromoteCandidate() {
  const candidateId = Number(state.selectedRow?.id || 0);
  if (!candidateId) return setStatus("Select a discovery candidate row first.");
  const fallbackCandidateId = neighboringDiscoveryCandidateId(candidateId);
  closeAddContactForm();
  const result = await apiPost(`/api/discovery/candidate/${candidateId}/promote`, {});
  await refreshAll("discovery-lab");
  await focusDiscoveryCandidate(fallbackCandidateId);
  if (result?.draft_id) {
    if (result?.delivery_mode === "contact_form") {
      setStatus("Lead promoted. The contact-form workflow is ready in Draft Studio when you want to review it.");
    } else {
      setStatus("Lead promoted. Draft created and waiting in Draft Studio when you are ready.");
    }
    return;
  }
  if (result?.warning) {
    setStatus(`Lead promoted. Draft generation still needs attention: ${result.warning} Use Open Promoted / No Draft to review those threads.`);
  } else {
    setStatus("Lead promoted into the outreach pipeline. Use Open Promoted / No Draft to review threads still waiting on copy.");
  }
}

async function handleMarkContactForm() {
  const candidateId = Number(state.selectedRow?.id || 0);
  if (!candidateId) return setStatus("Select a discovery candidate row first.");
  const validationPage = q("sourceUrlBox").value.trim() || state.selectedRow?.source_url || state.selectedRow?.website_url || "";
  if (!validationPage) return setStatus("Add the exact validation page before marking this as a contact-form lead.");
  await apiPost(`/api/discovery/candidate/${candidateId}/mark-contact-form`, {
    reason: q("reasonBox").value.trim() || "Marked as contact-form-ready from Discovery Lab",
  });
  await refreshAll("discovery-lab");
  setStatus("Marked this discovery lead as contact-form-ready. You can promote it into the manual form workflow now.");
}

async function handleOpenPromotedNoDraft() {
  return openTodayQueueSlice(
    "promoted_no_draft",
    "promoted_no_draft",
    "Showing Today Queue items that were promoted but still need a first-touch draft."
  );
}

async function jumpToModuleRow(moduleName, predicate, detailTab = "overview") {
  await loadModule(moduleName);
  const match = state.rows.find(predicate) || null;
  if (!match) return false;
  state.selectedRow = match;
  setDetailTab(detailTab);
  await renderDetail();
  return true;
}

async function handleRejectCandidate() {
  const candidateId = Number(state.selectedRow?.id || 0);
  if (!candidateId) return setStatus("Select a discovery candidate row first.");
  await apiPost(`/api/discovery/candidate/${candidateId}/state`, { state: "junk", reason: q("reasonBox").value.trim() || "Marked junk from UI" });
  await refreshAll("discovery-lab");
}

async function handleCandidateDecision(nextState, fallbackReason) {
  const candidateId = Number(state.selectedRow?.id || 0);
  if (!candidateId) return setStatus("Select a discovery candidate row first.");
  await apiPost(`/api/discovery/candidate/${candidateId}/state`, {
    state: nextState,
    reason: q("reasonBox").value.trim() || fallbackReason,
  });
  await apiPost(`/api/discovery/candidate/${candidateId}/notes`, {
    review_notes: q("contactNotesBox").value.trim(),
  });
  await refreshAll("discovery-lab");
}

async function handleReviewDiscoveryOrganization(organization, domain) {
  if (!organization && !domain) return setStatus("No organization is available on this group.");
  const result = await apiPost("/api/discovery/organization/review", {
    organization,
    domain,
    reason: q("reasonBox").value.trim() || `Reviewed and cleared from Discovery Lab: ${organization || domain}`,
  });
  setStatus(result);
  await refreshAll("discovery-lab");
}

async function handleSuppressDiscoveryOrganization(organization, domain) {
  if (!organization && !domain) return setStatus("No organization is available on this group.");
  const result = await apiPost("/api/discovery/organization/suppress", {
    organization,
    domain,
    reason: q("reasonBox").value.trim() || `Suppressed from Discovery Lab: ${organization || domain}`,
  });
  setStatus(result);
  await refreshAll("discovery-lab");
}

async function handleMergeContact() {
  const sourceContactId = selectedContactId();
  const targetContactId = Number(q("mergeTargetBox").value || 0);
  if (!sourceContactId || !targetContactId) return setStatus("Select a source contact row and enter a target contact id.");
  if (sourceContactId === targetContactId) return setStatus("Source and target ids must be different.");
  await apiPost("/api/contact/merge", { source_contact_id: sourceContactId, target_contact_id: targetContactId });
  q("mergeTargetBox").value = "";
  await startOperation("review", {}, "command-center");
}

function openSource() {
  const selectedModule = activeModuleForRow(state.selectedRow);
  const preferredUrl = selectedModule === "discovery-lab"
    ? state.selectedRow?.source_url || state.selectedRow?.website_url
    : ((selectedModule === "form-queue" || isContactFormRow())
      ? state.selectedRow?.source_url || state.selectedRow?.contact_url || state.selectedRow?.website_url
      : state.selectedRow?.website_url || state.selectedRow?.source_url);
  const url = preferredUrl || state.selectedRow?.website || state.selectedRow?.contact_url;
  if (!url) return setStatus("No website URL on the selected row.");
  window.open(url, "_blank", "noopener");
}

async function copyOutreach() {
  if (activeModuleForRow(state.selectedRow) === "discovery-lab") {
    const text = state.selectedRow?.email || state.selectedRow?.primary_email || "";
    if (!text) return setStatus("No email address is available on the selected lead.");
    await navigator.clipboard.writeText(text);
    setStatus("Copied email address to clipboard.");
    return;
  }
  if (isContactFormRow() && ["draft-studio", "form-queue"].includes(activeModuleForRow(state.selectedRow))) {
    const subject = q("draftSubjectBox").value.trim();
    const body = q("draftBodyBox").value.trim();
    const contactUrl = q("manualUrlBox").value.trim() || state.selectedRow?.source_url || state.selectedRow?.contact_url || state.selectedRow?.website_url || "";
    if (!body) return setStatus("Build form copy first so there is something to copy.");
    const pack = [
      `Organization: ${state.selectedRow?.organization || ""}`,
      contactUrl ? `Contact form: ${contactUrl}` : "",
      subject ? `Subject: ${subject}` : "",
      "",
      "Message:",
      body,
    ].filter(Boolean).join("\n");
    await navigator.clipboard.writeText(pack);
    setStatus("Copied the form pack to clipboard.");
    return;
  }
  const text = q("draftBodyBox").value.trim();
  if (!text) return setStatus("No draft text available to copy.");
  await navigator.clipboard.writeText(text);
  setStatus("Copied outreach text to clipboard.");
}

async function copyWebsite() {
  const selectedModule = activeModuleForRow(state.selectedRow);
  const preferredUrl = selectedModule === "discovery-lab"
    ? state.selectedRow?.source_url || state.selectedRow?.website_url
    : ((selectedModule === "form-queue" || isContactFormRow())
      ? state.selectedRow?.source_url || state.selectedRow?.contact_url || state.selectedRow?.website_url
      : state.selectedRow?.website_url || state.selectedRow?.source_url);
  const text = preferredUrl || state.selectedRow?.website || state.selectedRow?.contact_url || "";
  if (!text) return setStatus("No website URL is available on the selected lead.");
  await navigator.clipboard.writeText(text);
  setStatus("Copied website URL to clipboard.");
}

function nextFormQueueContactId(currentContactId = 0) {
  const rows = state.filteredRows.filter((row) => Number(row.contact_id || 0));
  const currentIndex = rows.findIndex((row) => Number(row.contact_id || 0) === Number(currentContactId || 0));
  if (currentIndex === -1) return Number(rows[0]?.contact_id || 0);
  const nextRow = rows[currentIndex + 1] || rows[currentIndex - 1] || rows[0] || null;
  return Number(nextRow?.contact_id || 0);
}

async function advanceFormQueueAfterSubmit(nextContactId, summaryMessage) {
  await refreshAll("form-queue");
  const match = state.rows.find((row) => Number(row.contact_id || 0) === Number(nextContactId || 0)) || state.filteredRows[0] || null;
  state.selectedRow = match;
  setDetailTab("draft");
  await renderDetail();
  renderTable();
  setStatus(summaryMessage || "Contact form submission logged.");
}

async function previewDraft() {
  const contactId = selectedContactId();
  if (!contactId) return setStatus("Select a contact first.");
  const preview = await apiGet(`/api/preview-draft/${contactId}`);
  q("draftSubjectBox").value = preview.subject;
  q("draftBodyBox").value = preview.body;
  renderDraftLintBox(preview.lint || [], preview.prompt_version || "");
  setDetailTab("draft");
  const message = isContactFormRow()
    ? (preview.deterministic_fallback
        ? "Built local fallback form copy because the AI drafting route is temporarily unavailable."
        : "Built form copy for the selected contact-form lead.")
    : (preview.deterministic_fallback
        ? "Previewed a local fallback draft because the AI drafting route is temporarily unavailable."
        : "Previewed draft content for the selected contact.");
  setStatus(message);
}

function wireEvents() {
  q("searchBox").addEventListener("input", applyFilters);
  q("decisionFilter").addEventListener("change", applyFilters);
  q("stageFilter").addEventListener("change", applyFilters);

  const navToggleBtn = q("navToggleBtn");
  const navCloseBtn = q("navCloseBtn");
  const sidebar = q("sidebar");
  if (navToggleBtn && sidebar) navToggleBtn.addEventListener("click", () => sidebar.classList.add("mobile-open"));
  if (navCloseBtn && sidebar) navCloseBtn.addEventListener("click", () => sidebar.classList.remove("mobile-open"));

  q("syncWorkspaceBtn").addEventListener("click", () => startOperation("sync_workspace", {}, state.currentModule));
  q("syncInboxBtn").addEventListener("click", () => startOperation("sync_inbox", {}, "response-monitor"));
  q("rebuildDraftsBtn").addEventListener("click", handleRebuildDrafts);
  q("stageApprovedBtn").addEventListener("click", handleStageApproved);
  q("restageDraftsBtn").addEventListener("click", handleRestageCurrentBatch);
  q("syncSentBtn").addEventListener("click", () => startOperation("sync_sent", {}, "pipeline"));

  q("selectVisibleBtn").addEventListener("click", selectVisibleRows);
  q("selectApprovedBtn").addEventListener("click", selectApprovedDrafts);
  q("clearSelectionBtn").addEventListener("click", clearSelection);
  q("confirmResponseMatchBtn")?.addEventListener("click", async () => {
    if (!state.selectedRow?.review_id) return;
    await apiPost(`/api/response-review/${state.selectedRow.review_id}/confirm`, {});
    await refreshAll("response-monitor");
  });
  q("remapResponseMatchBtn")?.addEventListener("click", async () => {
    if (!state.selectedRow?.review_id) return;
    const contactId = Number(q("responseReviewContactBox")?.value || 0) || null;
    const threadId = Number(q("responseReviewThreadBox")?.value || 0) || null;
    await apiPost(`/api/response-review/${state.selectedRow.review_id}/remap`, { contact_id: contactId, thread_id: threadId });
    await refreshAll("response-monitor");
  });
  q("rejectResponseMatchBtn")?.addEventListener("click", async () => {
    if (!state.selectedRow?.review_id) return;
    await apiPost(`/api/response-review/${state.selectedRow.review_id}/reject`, { notes: q("reasonBox")?.value || "" });
    await refreshAll("response-monitor");
  });
  q("batchReviewBtn").addEventListener("click", () => handleBatchDraftAction("review"));
  q("batchHoldBtn").addEventListener("click", () => handleBatchDraftAction("hold"));
  q("batchArchiveBtn").addEventListener("click", () => handleBatchDraftAction("archive"));
  q("batchQueueBtn").addEventListener("click", () => handleBatchDraftAction("queue"));
  if (q("approveAndStageSelectedBtn")) q("approveAndStageSelectedBtn").addEventListener("click", handleApproveAndStageSelected);

  q("openSourceBtn").addEventListener("click", openSource);
  q("copyOutreachBtn").addEventListener("click", copyOutreach);
  q("copyWebsiteBtn").addEventListener("click", copyWebsite);
  q("previewDraftBtn").addEventListener("click", previewDraft);
  q("saveContactBtn").addEventListener("click", handleContactUpdate);
  q("saveDealTrackerBtn")?.addEventListener("click", handleSaveDealTracker);
  q("applyLeadEmailBtn").addEventListener("click", handleApplyLeadEmail);
  q("addOrgContactBtn").addEventListener("click", openAddContactForm);
  q("createOrgContactBtn").addEventListener("click", handleAddOrgContact);
  q("cancelAddOrgContactBtn").addEventListener("click", closeAddContactForm);
  q("useAlternateEmailBtn").addEventListener("click", handleUseAlternateEmail);
  q("leadEmailQuickBox").addEventListener("input", () => {
    q("contactEmailBox").value = q("leadEmailQuickBox").value;
    renderLeadEmailShell(state.selectedRow);
    updateActionState();
  });
  q("contactEmailBox").addEventListener("input", () => {
    q("leadEmailQuickBox").value = q("contactEmailBox").value;
    renderLeadEmailShell(state.selectedRow);
    updateActionState();
  });
  if (q("saveAndStageDraftBtn")) q("saveAndStageDraftBtn").addEventListener("click", handleSaveAndStageDraft);
  if (q("startFormAssistBtn")) q("startFormAssistBtn").addEventListener("click", handleStartFormAssist);
  if (q("autoSubmitFormBtn")) q("autoSubmitFormBtn").addEventListener("click", handleAutoSubmitContactForm);
    q("regenerateDraftBtn").addEventListener("click", handleRegenerateDraft);
    q("removeDraftBtn").addEventListener("click", () => handleDraftQueueAction("remove"));
    q("moveToReviewBtn").addEventListener("click", () => handleDraftQueueAction("review"));
    q("holdDraftBtn").addEventListener("click", () => handleDraftQueueAction("hold"));
    q("markBouncedBtn").addEventListener("click", handleMarkBounced);
    q("returnToQueueBtn").addEventListener("click", handleReturnToQueue);
    q("archiveDraftBtn").addEventListener("click", () => handleDraftQueueAction("archive"));
  q("saveOverrideBtn").addEventListener("click", () => handleDecision("save"));
  q("clearOverrideBtn").addEventListener("click", () => handleDecision("clear"));
  q("suppressBtn").addEventListener("click", () => handleDecision("suppress"));
  q("unsuppressBtn").addEventListener("click", () => handleDecision("unsuppress"));
  q("logManualBtn").addEventListener("click", handleManualOutreach);
  q("promoteCandidateBtn").addEventListener("click", handlePromoteCandidate);
  q("markContactFormBtn").addEventListener("click", handleMarkContactForm);
  q("shortlistCandidateBtn").addEventListener("click", () => handleCandidateDecision("ready_to_promote", "Marked as ready to promote"));
  q("reviewCandidateBtn").addEventListener("click", () => handleCandidateDecision("reviewed_skip", "Reviewed and cleared from the active Discovery Lab queue"));
  q("deferCandidateBtn").addEventListener("click", () => handleCandidateDecision("retry_later", "Keep for retry later"));
  q("rejectCandidateBtn").addEventListener("click", handleRejectCandidate);
  q("mergeContactBtn").addEventListener("click", handleMergeContact);
  q("replyOutcome").addEventListener("change", handleReplyOutcome);
  q("discoverBtn").addEventListener("click", () => {
    return runDiscovery(false);
  });
  q("autoReviewDiscoveryBtn").addEventListener("click", () => {
    return runAutoReviewDiscovery();
  });
  q("dailyRefillBtn").addEventListener("click", () => {
    return runDailyRefill();
  });
  q("discoverDeeperBtn").addEventListener("click", () => {
    return runDiscovery(true);
  });
  q("openPromotedNoDraftBtn").addEventListener("click", handleOpenPromotedNoDraft);
  q("reuseLatestDiscoveryBtn").addEventListener("click", () => {
    const latest = state.discoveryRuns[0];
    if (!latest) {
      return setStatus("No prior discovery run is available yet.");
    }
    q("discoverSourceType").value = latest.source_type || "museums";
    renderDiscoveryWorkbench();
    q("discoverCuratedSource").value = latest.source_name || q("discoverCuratedSource").value;
    setStatus(`Loaded latest discovery source "${latest.source_name || latest.keyword}" for another run.`);
  });
  q("loadRecentRunBtn").addEventListener("click", () => {
    const index = Number(q("recentRunSelect").value);
    if (!Number.isFinite(index)) return setStatus("Choose a recent run first.");
    const run = state.discoveryRuns[index];
    if (!run) return setStatus("Choose a recent run first.");
    q("discoverSourceType").value = run.source_type || "museums";
    renderDiscoveryWorkbench();
    q("discoverCuratedSource").value = run.source_name || q("discoverCuratedSource").value;
    setStatus(`Loaded ${run.source_name || run.keyword}.`);
  });
  q("includeDiscardedToggle").addEventListener("change", async () => {
    state.includeDiscardedCandidates = q("includeDiscardedToggle").checked;
    await loadModule("discovery-lab");
  });
  q("navToggleBtn").addEventListener("click", () => q("sidebar").classList.toggle("open"));

  for (const button of qa(".detail-tab")) {
    button.addEventListener("click", () => setDetailTab(button.dataset.tab));
  }
}

async function init() {
  state.modules = await apiGet("/api/modules");
  renderModules();
  wireEvents();
  const summary = await apiGet("/api/summary");
  renderStats(summary);
  state.currentModule = preferredLandingModule(summary);
  await loadModule(state.currentModule);
}

window.addEventListener("unhandledrejection", (event) => {
  const message = event?.reason?.message || String(event?.reason || "");
  if (message) {
    setStatus(message);
  }
  event.preventDefault();
});

init().catch((error) => {
  setStatus(error.message);
});
