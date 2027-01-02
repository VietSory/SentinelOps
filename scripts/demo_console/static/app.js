"use strict";

const elements = Object.fromEntries([
  "drill", "cards", "mode", "refresh", "refresh-status", "result", "deployment-status", "oom-status",
  "terminal-status", "terminal-output", "selector", "ecommerce", "education", "shop-services", "school-services",
  "effects", "effect-hint", "impact", "blocked", "target-list", "inject", "clear-fault", "clear-selection", "fixed-heading",
].map(id => [id, document.getElementById(id)]));
const cards = new Map();
let current = null;
let pairedMode;
let pending = false;
let polling = false;
let generation = 0;

function node(tag, className, text) {
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = text;
  return element;
}

function clock(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Time unavailable" : date.toLocaleTimeString("en-US");
}

const SCRIPT_ACTIONS = {"deploy-bad-image": "deployment", "oom": "oom", "payment-gradual-fault": "gradual_fault",
  "deploy-gradual-image": "gradual_image", "reset-demo": "reset"};
const SCRIPT_LABELS = {deployment: "Image deployment", oom: "Isolated OOM", gradual_fault: "Gradual latency fault",
  gradual_image: "Payment v2 release", reset: "Demo reset"};

function scriptFor(action, data) {
  const key = SCRIPT_ACTIONS[action.id];
  return key ? (data.scripts?.[key] ?? data[key] ?? null) : null;
}

function runnerBusy(data) {
  return Object.values(data.scripts ?? {deployment: data.deployment, oom: data.oom}).some(runner => runner?.state === "running");
}

function blockReason(action, data) {
  if (!data.enabled) return "Actions require DEMO_CONSOLE_ENABLE_FAULTS=true at startup.";
  if (pending || data.busy || runnerBusy(data)) return "Wait for the current action or script to finish.";
  if (action.available !== true) return action.unavailable_reason || "Scenario readiness is unavailable.";
  const runner = scriptFor(action, data);
  if (action.id in SCRIPT_ACTIONS && !runner?.configured) {
    return runner?.configuration_error || "The scenario runner is not configured.";
  }
  return "";
}

const names = {
  payment: "Ecommerce · Payment", inventory: "Ecommerce · Inventory",
  grades: "Education · Grades", courses: "Education · Courses",
};

const routes = {
  payment: "POST /v1/payments/charge", inventory: "GET /v1/inventory/{sku}",
  grades: "GET /v1/grades", courses: "GET /v1/courses",
};

function impactText(action) {
  if (action.id === "oom") return "Isolated workload only. Recovery requires operator approval.";
  return action.services.map(name => names[name]).join(" + ");
}

function selectedTargets() {
  return [elements.ecommerce.value, elements.education.value].filter(Boolean).flatMap(value => value.split("+"));
}

function matchingAction(effect) {
  const targets = selectedTargets();
  if (!current?.pair_education || !targets.length) return null;
  return current.actions.find(action => action.fault && action.scope &&
    action.services.length === targets.length && targets.every(name => action.services.includes(name)) &&
    (action.fault.mode === "latency" ? String(action.fault.delay_ms) : action.fault.mode) === effect);
}

function configuredRate(rate) {
  if (rate < 0.01) return "<1%";
  if (rate > 0.99 && rate < 1) return ">99%";
  return rate.toLocaleString("en-US", {style: "percent", maximumFractionDigits: 1});
}

function renderServices(container, services, selected) {
  const rows = services.map(name => {
    const value = current?.services[name];
    const row = node("div", "service", "");
    row.classList.toggle("chosen", selected.includes(name));
    const label = node("div", "", "");
    label.append(node("strong", "", names[name].split(" · ")[1]), node("code", "", routes[name]));
    const status = !value?.ok ? "Unavailable"
      : value.mode === "healthy" ? (name === "payment" ? "No HTTP override" : "No fault")
      : value.mode === "latency" ? `+${value.delay_ms} ms`
      : value.error_rate ? `+${value.delay_ms} ms · ${configuredRate(value.error_rate)} HTTP 503`
      : "HTTP 503";
    const badge = node("span", `service-mode ${!value?.ok ? "unknown" : value.mode}`, status);
    if (name === "payment" && value?.mode === "healthy") badge.classList.add("neutral");
    row.append(label, badge);
    if (value?.error) row.append(node("small", "", value.error));
    return row;
  });
  container.replaceChildren(...rows);
}

function renderSelection() {
  const selected = selectedTargets();
  const locked = !current || pending;
  renderServices(elements["shop-services"], ["payment", "inventory"], selected);
  renderServices(elements["school-services"], ["grades", "courses"], selected);
  elements.ecommerce.disabled = elements.education.disabled = locked;
  elements["clear-selection"].disabled = locked || !selected.length;
  const effects = elements.effects.querySelectorAll("input");
  for (const input of effects) input.disabled = locked || !matchingAction(input.value);
  const effect = elements.effects.querySelector(":checked")?.value;
  const action = matchingAction(effect);
  const reset = matchingAction("healthy");
  const reason = action && blockReason(action, current);
  const resetReason = reset && blockReason(reset, current);
  elements["effect-hint"].textContent = !current || !selected.length ? "" : !matchingAction("950")
    ? "Bulk selections support HTTP 503 and reset only."
    : !matchingAction("2000") ? "The 2,000 ms delay is available for Payment and Grades only." : "";
  elements.impact.textContent = !current ? "Console disconnected" : !selected.length ? "Select at least one service"
    : action ? action.title : "Choose an available fault type";
  elements["target-list"].textContent = selected.map(name => names[name]).join("  /  ");
  const missing = selected.filter(name => !current?.services[name]?.ok);
  elements.blocked.textContent = current && missing.length
    ? "Unavailable target(s) · " + missing.map(name => names[name]).join(", ") +
      (reset && !resetReason ? ". Reset can only reach the other selected services." : "")
    : reason || resetReason || "";
  elements.inject.disabled = !action || Boolean(reason);
  elements.inject.textContent = !action ? "Inject fault" : action.fault.mode === "error" ? "Inject HTTP 503"
    : `Inject +${action.fault.delay_ms.toLocaleString("en-US")} ms`;
  elements["clear-fault"].disabled = !reset || Boolean(resetReason);
}

elements.selector.addEventListener("change", renderSelection);
elements["clear-selection"].addEventListener("click", () => {
  elements.ecommerce.value = elements.education.value = "";
  renderSelection();
  elements.ecommerce.focus();
});
elements.inject.addEventListener("click", () => apply(matchingAction(elements.effects.querySelector(":checked")?.value)));
elements["clear-fault"].addEventListener("click", () => apply(matchingAction("healthy")));

function regressionHint(data) {
  const faults = Object.keys(names).filter(name => data.services[name]?.ok && data.services[name].mode !== "healthy");
  if (faults.length) {
    return "Reset HTTP faults first: " + faults.map(name => names[name].split(" · ")[1]).join(", ") +
      ". Wait for recovery before starting a new drill.";
  }
  return "Once the evidence qualifies, approve or reject the Payment rollback in Remediation. Grades has no rollback proposal.";
}

function buildCards(actions, paired) {
  for (const action of actions) {
    if (cards.has(action.id)) {
      cards.get(action.id).action = action;
      continue;
    }
    const card = node("article", "card", "");
    card.dataset.actionId = action.id;
    if (paired && action.id === "deploy-bad-image") {
      card.id = "payment-rollback";
      card.tabIndex = -1;
    }
    if (action.id === "recover") card.classList.add("recovery");
    const state = node("p", "state", "Current state unavailable.");
    const match = node("p", "match", "");
    const label = action.id === "recover" ? "Reset fault modes"
      : action.id === "reset-demo" ? "Reset demo"
      : action.id === "deploy-gradual-image" ? "Deploy Payment v2"
      : action.id === "deploy-bad-image" ? "Deploy regression image"
      : action.id === "oom" ? "Trigger isolated OOM" : "Inject fault";
    const button = node("button", "", label);
    button.type = "button";
    button.disabled = true;
    button.setAttribute("aria-label", action.title);
    button.addEventListener("click", () => apply(cards.get(action.id).action));
    if (paired && ["deploy-bad-image", "deploy-gradual-image", "oom"].includes(action.id)) {
      card.append(node("span", "review-label", action.id === "oom" ? "Memory recovery review" : "Payment rollback review"));
    }
    card.append(node("h2", "", action.title));
    if (paired) card.append(node("p", "scope", impactText(action)));
    card.append(node("p", "description", action.description), state, match, button);
    elements.cards.append(card);
    cards.set(action.id, {card, state, match, button, action});
  }
  elements.cards.setAttribute("aria-busy", "false");
}

function describeRunner(name, runner) {
  if (!runner) return `${name}: current runner status is unavailable.`;
  if (runner.state === "running") return `${name}: the script is running. All actions stay locked until it finishes.`;
  if (runner.state === "exited") return `${name}: the script exited with code ${runner.returncode}. Review its output and recovery evidence.`;
  return `${name}: ${runner.configuration_error || "configured; no script has run in this console session."}`;
}

function renderTerminal(data) {
  const terminal = data.terminal;
  if (!terminal || !Array.isArray(terminal.entries)) {
    elements["terminal-status"].textContent = "Execution journal unavailable from this server.";
    elements["terminal-status"].className = "terminal-status error";
    return;
  }
  const lines = [];
  for (const entry of terminal.entries.slice(-200)) {
    const prefix = `#${entry.sequence} ${clock(entry.at)} · ${entry.action_id} · ${entry.state}`;
    lines.push(`[${prefix}]`);
    if (entry.command) lines.push(`$ ${entry.command}`);
    if (entry.detail) lines.push(String(entry.detail));
    lines.push("");
  }
  for (const [key, label] of Object.entries(SCRIPT_LABELS)) {
    const log = terminal.logs?.[key];
    if (log) lines.push(`── ${label} · latest script output ──`, String(log), "");
  }
  const output = elements["terminal-output"];
  const follow = output.scrollHeight - output.scrollTop - output.clientHeight < 40;
  const text = lines.join("\n") || "No commands have run in this console session. Choose an available scenario to see its commands and output here.";
  if (output.textContent !== text) {
    output.textContent = text;
    if (follow) output.scrollTop = output.scrollHeight;
  }
  elements["terminal-status"].textContent = `${runnerBusy(data) || data.busy ? "Running" : "Ready"} · ${terminal.entries.length} journal entries · observed ${clock(data.checked_at)}`;
  elements["terminal-status"].className = "terminal-status";
}

function renderDrill(report) {
  const box = elements.drill;
  box.hidden = !report;
  box.replaceChildren();
  if (!report) return;
  box.append(node("strong", "", `Drill ${report.id.slice(0, 8)} · ${report.verdict}`));
  const time = value => value ? clock(value) : "—";
  const rows = node("div", "drill-rows", "");
  for (const [name, row] of Object.entries(report.rows || {})) {
    if (!row.expected && !row.reasons.length) continue;
    const detail = node("div", "", "");
    const lead = row.lead_seconds;
    detail.append(node("strong", "", `${row.workspace} · ${name}`),
      node("p", "", `Confirmed ${time(row.confirmed_at)} · SLO breach ${time(row.first_breach_at)}`),
      node("p", "", `ML warning ${time(row.warning_at)} · ${lead == null ? "Lead unavailable" :
        Math.abs(lead) + " s " + (lead < 0 ? "late" : "early")}`),
      node("p", "", `RCA ${row.root || "—"} · Recovered ${time(row.recovered_at)}`));
    if (row.reasons.length) detail.append(node("p", "hint", row.reasons.join(" · ")));
    rows.append(detail);
  }
  box.append(rows, node("p", "hint", report.through ?
    [`Observed through ${time(report.through)}`, ...report.reasons].join(" · ") :
    "Waiting for completed minutes from both workspaces."));
}

function render(data) {
  if (pairedMode !== undefined && pairedMode !== Boolean(data.pair_education)) {
    window.location.reload();
    return;
  }
  pairedMode = Boolean(data.pair_education);
  current = data;
  elements.selector.hidden = elements["fixed-heading"].hidden = !pairedMode;
  buildCards(pairedMode ? data.actions.filter(action => !action.fault) : data.actions, pairedMode);
  renderDrill(data.drill);
  if (data.pair_education) {
    document.querySelector(".page-heading p").hidden = true;
    document.querySelector(".warning p").textContent = "Verify the cluster and port-forwards before injecting faults.";
    document.querySelector(".context").textContent = "EKS dev · sentinelops-b-actions / sentinelops-education";
    renderSelection();
  }
  elements.mode.textContent = data.enabled ? "Fault injection enabled" : "Read only · Fault injection off";
  elements.mode.className = `badge ${data.enabled ? "on" : "off"}`;
  const currentIds = new Set(data.actions.map(action => action.id));
  for (const {card, state, match, button, action} of cards.values()) {
    if (!currentIds.has(action.id)) {
      button.disabled = true;
      state.textContent = "This scenario is no longer available from the server.";
      state.classList.add("error");
      card.classList.remove("active");
      match.textContent = "";
      continue;
    }
    const states = action.services.map(service => [service, data.services[service]]);
    const runner = scriptFor(action, data);
    const showRunner = pairedMode || ["oom", "reset-demo", "deploy-gradual-image"].includes(action.id);
    state.textContent = showRunner
      ? describeRunner(SCRIPT_LABELS[SCRIPT_ACTIONS[action.id]], runner)
      : states.map(([service, value]) => value?.ok
        ? `${service}: mode=${value.mode}, delay=${value.delay_ms} ms\nObserved at ${clock(value.observed_at)}`
        : `${service}: Unavailable\n${value?.error || "Current fault mode is unknown."}`).join("\n\n");
    state.classList.toggle("error", showRunner ? !runner?.configured : states.some(([, value]) => !value?.ok));
    const matches = Boolean(action.fault) && states.length > 0 && states.every(([, value]) => value?.ok
      && value.mode === action.fault.mode && value.delay_ms === action.fault.delay_ms);
    card.classList.toggle("active", matches);
    const reason = blockReason(action, data);
    const regression = pairedMode && ["deploy-bad-image", "deploy-gradual-image"].includes(action.id);
    match.textContent = reason || (regression ? regressionHint(data) : action.id === "oom"
      ? "Dedicated OOM workload only. Review and approve recovery in the Operator UI."
      : action.id === "deploy-bad-image" ? "Check the deployed image and recovery evidence separately."
      : matches ? "The observed fault mode matches this scenario." : "Ready to run.");
    button.disabled = Boolean(reason);
    button.title = reason;
  }
  elements["deployment-status"].textContent = describeRunner("Image deployment", data.deployment);
  elements["oom-status"].textContent = describeRunner("Isolated OOM", data.oom);
  renderTerminal(data);
  const failed = Object.values(data.services).some(value => !value.ok);
  elements["refresh-status"].textContent = `${failed ? "Some fault modes are unavailable" : Object.keys(data.services).length + " services checked"} · ${clock(data.checked_at)} · refreshes every 5 seconds`;
}

function unavailable(message) {
  renderDrill(null);
  current = null;
  if (pairedMode) renderSelection();
  elements.mode.textContent = "Console disconnected";
  elements.mode.className = "badge error";
  elements["refresh-status"].textContent = message;
  elements["deployment-status"].textContent = "Image deployment: current script status is unknown.";
  elements["oom-status"].textContent = "Isolated OOM: current script status is unknown.";
  elements["terminal-status"].textContent = "Disconnected · output below is the last observed snapshot.";
  elements["terminal-status"].className = "terminal-status error";
  for (const {card, state, match, button} of cards.values()) {
    state.textContent = "Unavailable. Current scenario state is unknown.";
    state.classList.add("error");
    card.classList.remove("active");
    match.textContent = "";
    button.disabled = true;
  }
}

async function refresh() {
  if (pending || polling) return;
  polling = true;
  const started = generation;
  try {
    const response = await fetch("/api/status", {cache: "no-store", signal: AbortSignal.timeout(12000)});
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (started === generation) render(data);
  } catch (error) {
    if (started === generation) unavailable(`Cannot reach the console. Check the local server or port-forward. (${error.message})`);
  } finally {
    polling = false;
    if (started !== generation && !pending && !current) refresh();
  }
}

async function apply(action) {
  if (!current || !action || blockReason(action, current)) return;
  const paired = current.pair_education;
  let impact = "Development only. This action will disrupt the service.";
  if (action.id === "oom") {
    impact = impactText(action);
  } else if (paired) {
    const targets = action.services.map(name => names[name] + " — " + routes[name] +
      (current.services[name]?.ok ? "" : " (unavailable)"));
    impact = [action.description, "", ...targets].join("\n");
  }
  if ((paired || action.id !== "recover") && !window.confirm(`${action.title}\n\n${impact}\nContinue?`)) return;
  pending = true;
  generation += 1;
  render(current);
  elements.result.className = "";
  elements.result.textContent = `Sending ${action.title}…`;
  try {
    const response = await fetch(`/api/actions/${action.id}`, {
      method: "POST", headers: {"X-Console-Action": "apply", ...(paired ? {"X-Console-Scope": action.scope} : {})},
      signal: AbortSignal.timeout(paired ? 120000 : 30000),
    });
    const data = await response.json();
    const details = data.results ? Object.entries(data.results).map(([service, value]) =>
      `${paired ? names[service] : service}: ${value.acknowledged ? "Request accepted" : value.error}`).join("\n") : "";
    elements.result.textContent = [action.title, data.message || data.detail || `HTTP ${response.status}`, details].filter(Boolean).join("\n");
    elements.result.className = response.ok ? "" : "error";
  } catch (error) {
    elements.result.className = "error";
    elements.result.textContent = `Response lost (${error.message}). The action may have taken effect. Check the current scenario state and execution output before retrying.`;
  } finally {
    generation += 1;
    // Keep buttons disabled until the next fresh observation, even after POST 200.
    current = null;
    for (const {button} of cards.values()) button.disabled = true;
    pending = false;
    await refresh();
  }
}

elements.refresh.addEventListener("click", refresh);
setInterval(refresh, 5000);
refresh();
