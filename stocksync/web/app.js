"use strict";

const icons = {
  brand: '<path d="M4 8.5 12 4l8 4.5-8 4.5-8-4.5Z"/><path d="m4 12.5 8 4.5 8-4.5M4 16.5l8 4.5 8-4.5"/>',
  grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  box: '<path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9m-4-16 8 4.5"/>',
  history: '<path d="M3 11a9 9 0 1 1 2.6 7.4M3 4v7h7m2-4v5l3 2"/>',
  database: '<ellipse cx="12" cy="5.5" rx="7.5" ry="3"/><path d="M4.5 5.5v12c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3v-12m-15 6c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3"/>',
  chevron: '<path d="m9 6 6 6-6 6"/>',
  close: '<path d="m6 6 12 12M6 18 18 6"/>',
  sliders: '<path d="M4 6h7m4 0h5M4 12h3m4 0h9M4 18h10m4 0h2M11 3v6m-4 0v6m7 0v6"/>',
  sync: '<path d="M20 6v5h-5M4 18v-5h5m10.5-2a7.5 7.5 0 0 0-13-3.5M4.5 13a7.5 7.5 0 0 0 13 3.5"/>',
  storage: '<path d="M3 21V8l9-5 9 5v13M3 21h18m-14 0V11h10v10M7 15h10m-10 3h10"/>',
  store: '<path d="M4 10v10h16V10M3 10l2-6h14l2 6M3 10a3 3 0 0 0 6 0 3 3 0 0 0 6 0 3 3 0 0 0 6 0m-11 10v-5h4v5"/>',
  arrow: '<path d="M3 12h17m-5-5 5 5-5 5"/>',
  compare: '<path d="M4 8h16l-4-4M20 16H4l4 4"/>',
  check: '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
  alert: '<path d="M12 8v5m0 3h.01"/><circle cx="12" cy="12" r="9"/>',
  search: '<circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 4 4"/>',
  edit: '<path d="m4 16 11-11 4 4-11 11H4v-4Zm9-9 4 4M4 20h16"/>',
};

const q = (selector) => document.querySelector(selector);
const escapeText = (value) => String(value ?? "—").replace(/[&<>"']/g, (c) =>
  ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const icon = (id) => '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + icons[id] + "</svg>";
const statusNames = {
  updated: "Обновлено", unchanged: "Совпадает", pending: "Ожидает", error: "На сверку",
  running: "В процессе", success: "Завершён", partial: "С ошибками", interrupted: "Прерван",
};
const pages = {
  overview: ["Обзор", "Синхронизация остатков", "Сверка запасов склада и маркетплейса"],
  catalog: ["Каталог", "Каталог товаров", "Текущие остатки в обеих системах"],
  history: ["История", "История операций", "Результаты ручных и автоматических проходов"],
};
const time = new Intl.DateTimeFormat("ru", {hour: "2-digit", minute: "2-digit", second: "2-digit"});
const date = new Intl.DateTimeFormat("ru", {day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"});
const dialog = q("#dialog");
let state;
let comparison;
let page = "overview";
let query = "";
let filter = "all";
let requestPending = false;
let refreshId = 0;
let signature = "";

function badge(status, text = statusNames[status]) {
  return '<span class="status ' + escapeText(status) + '">' + escapeText(text) + "</span>";
}

function label(trigger) {
  return trigger === "manual" ? "Вручную" : "По таймеру";
}

async function api(path, body) {
  const options = body === undefined ? undefined : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
  };
  const response = await fetch(path, path === "/api/state" ? {headers: {"X-StockSync": "1"}} : options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

function message(text, error = false) {
  const box = q("#feedback");
  box.textContent = text;
  box.hidden = !text;
  box.classList.toggle("error", error);
}

function countdown() {
  const node = q("#countdown");
  if (node) node.textContent = state.countdown === null ? "Приостановлена" : "Следующий через " + state.countdown + " с";
}

function controls() {
  const running = Boolean(state?.runs.some((r) => r.status === "running"));
  q("#sync").disabled = requestPending || running;
  q("#scenarios").disabled = requestPending || running;
  q("#sync-label").textContent = running || requestPending ? "Выполняется…" : "Синхронизировать";
  q("#sync").classList.toggle("spin", running || requestPending);
}

async function refresh(force = false) {
  const id = ++refreshId;
  const current = await api("/api/state");
  const stamp = JSON.stringify([current.settings, current.stock, current.runs]);
  if (id !== refreshId) return;
  if (!force && stamp === signature) {
    state = current;
    countdown();
    return;
  }
  const recent = current.runs[0];
  const outcome = recent?.finished && recent.revision === current.settings.revision
    ? await api("/api/runs/" + recent.id) : null;
  if (id !== refreshId) return;
  state = current;
  comparison = outcome;
  signature = stamp;
  render();
}

function product(row, editable) {
  const style = row.category === "Аксессуары" ? " accessory" : row.category === "Канцелярия" ? " stationery" : "";
  const contents = '<span class="product-mark' + style + '"><span aria-hidden="true">' +
    escapeText(row.mark) + '</span></span><div><b>' + escapeText(row.name) +
    "</b><small>" + escapeText(row.sku) + "</small></div>";
  return editable ? '<button class="product product-edit" type="button" aria-label="Изменить остаток · ' +
    escapeText(row.name) + '" data-edit="' + escapeText(row.sku) + '">' + contents + icon("edit") + "</button>" :
    '<div class="product">' + contents + "</div>";
}

function number(value) {
  return '<td class="number">' + escapeText(value) + "</td>";
}

function delta(value) {
  const cls = value > 0 ? " increase" : value < 0 ? " decrease" : "";
  return '<td class="number delta' + cls + '">' + (value > 0 ? "+" + value : value === 0 ? "—" : "−" + -value) + "</td>";
}

function comparisonPanel(cat = false) {
  const subtitle = cat ? "Количество в каждой системе" :
    comparison ? "Проход №" + comparison.id + " · " + time.format(new Date(comparison.finished)) : "Остатки перед сверкой";
  return '<section class="panel comparison"><div class="panel-heading"><div><h2>' +
    (cat ? "Товары" : "Сравнение остатков") + "</h2><p>" + subtitle + '</p></div><div class="toolbar">' +
    '<label class="search"><span>' + icon("search") + '</span><input id="query" type="search" aria-label="Поиск по названию или артикулу" placeholder="Поиск товара"></label>' +
    '<select aria-label="Фильтр по состоянию" id="filter"><option value="all">Все товары</option>' +
    '<option value="different">Расхождения</option><option value="error">На сверку</option></select></div></div>' +
    '<div class="table-wrap" tabindex="0" role="region" aria-label="Таблица остатков"><table><thead><tr><th scope="col">Товар</th>' +
    '<th scope="col" class="number">Склад</th><th scope="col" class="number">' + (cat ? "Маркетплейс" : "До") + "</th>" +
    (!cat ? '<th scope="col" class="number">После</th>' : "") +
    '<th scope="col" class="number">' + (!cat && comparison ? "Изменение" : "Разница") +
    '</th><th scope="col">Статус</th></tr></thead><tbody id="stock-rows"></tbody></table></div>' +
    '<div class="table-footer" id="stock-total"></div></section>';
}

function renderRows() {
  if (!q("#stock-rows")) return;
  const cat = page === "catalog";
  const term = query.trim().toLocaleLowerCase("ru");
  const items = new Map((cat ? [] : comparison?.items ?? []).map((p) => [p.sku, p]));
  const differenceCount = (row) => row.warehouse !== row.market;
  const rows = state.stock.filter((row) => {
    const text = (row.sku + " " + row.name).toLocaleLowerCase("ru");
    const error = row.held || items.get(row.sku)?.status === "error";
    return text.includes(term) && (filter === "all" || (filter === "error" ? error : differenceCount(row)));
  });
  q("#stock-rows").innerHTML = rows.map((row) => {
    const result = items.get(row.sku);
    const status = result?.status ?? (row.held ? "error" : differenceCount(row) ? "pending" : "unchanged");
    const diff = result ? result.after - result.before : row.warehouse - row.market;
    const extra = cat ? "" : number(result?.after);
    return "<tr><td>" + product(row, cat) + "</td>" + number(row.warehouse) + number(result?.before ?? row.market) +
      extra + delta(diff) + '<td title="' + escapeText(result?.detail ?? "") + '">' + badge(status) + "</td></tr>";
  }).join("") || '<tr><td colspan="' + (cat ? 5 : 6) + '" class="empty">Товары не найдены.</td></tr>';
  q("#stock-total").textContent = "Показано " + rows.length + " из " + state.stock.length + " товаров";
}

function stats() {
  const data = [
    ["Товары", state.stock.length, "В локальном каталоге", "box"],
    ["Расхождения", state.stock.filter((p) => p.warehouse !== p.market).length, "Между системами", "compare"],
    ["Обновлено", comparison?.items.filter((p) => p.status === "updated").length ?? "—", "За последний проход", "check"],
    ["Ошибки", comparison?.items.filter((p) => p.status === "error").length ?? "—", "За последний проход", "alert"],
  ];
  return '<dl class="metrics">' + data.map(([name, value, note, mark]) =>
    '<div class="metric panel"><dt>' + name + '</dt><dd>' + value + '</dd><span class="metric-icon">' +
    icon(mark) + "</span><small>" + note + "</small></div>").join("") + "</dl>";
}

function relationship() {
  return '<section class="panel flow" aria-label="Схема синхронизации"><div class="flow-route">' +
    '<div class="node"><span class="node-icon">' + icon("storage") +
    '</span><div><strong>Складской учёт</strong><small>Источник остатков</small></div></div><span class="arrow">' +
    icon("arrow") + '</span><div class="node"><span class="node-icon">' + icon("store") +
    '</span><div><strong>Маркетплейс</strong><small>Витрина симулятора</small></div></div></div>' +
    '<div class="auto"><span class="auto-text">Автосинхронизация <small id="countdown"></small></span>' +
    '<button type="button" class="toggle" role="switch" aria-label="Автосинхронизация" aria-checked="' +
    Boolean(state.settings.automatic) + '" id="automatic"></button></div></section>';
}

function recentRuns() {
  const items = state.runs.slice(0, 4).map((run) =>
    '<li><button type="button" class="run-row" data-run="' + run.id + '"><span class="history-icon">' +
    icon("history") + '</span><div><b>Проход №' + run.id + "</b><small>" + label(run.trigger) +
    " · " + time.format(new Date(run.started)) + "</small></div>" + badge(run.status) + "</button></li>").join("");
  return '<section class="panel"><div class="panel-heading"><h2>Последние проходы</h2>' +
    '<a class="text-link" href="#history" aria-label="Вся история">Все' + icon("chevron") + "</a></div>" +
    (items ? '<ul class="run-list">' + items + "</ul>" : '<p class="empty">Проходы появятся после первой синхронизации.</p>') + "</section>";
}

function scenarioSummary() {
  const [name, description] = state.scenarios[state.settings.scenario];
  return '<section class="panel"><div class="panel-heading"><h2>Активный сценарий</h2></div>' +
    '<div class="scenario-summary"><strong>' + escapeText(name) + "</strong><p>" + escapeText(description) + "</p></div></section>";
}

function fullHistory() {
  if (!state.runs.length) return '<section class="panel"><p class="empty">Проходы появятся после первой синхронизации.</p></section>';
  return '<section class="panel history-full"><div class="panel-heading"><div><h2>Проходы</h2>' +
    '<p>Последние 50 операций</p></div></div><div class="table-wrap" tabindex="0" role="region" aria-label="История проходов">' +
    '<table><thead><tr><th scope="col">Проход</th><th scope="col">Время</th><th scope="col">Запуск</th>' +
    '<th scope="col">Сценарий</th><th scope="col">Статус</th><th scope="col" class="number">Обновлено</th><th scope="col" class="number">Ошибки</th></tr></thead><tbody>' +
    state.runs.map((r) => '<tr><td><button class="button secondary" type="button" data-run="' + r.id + '">№ ' +
      r.id + "</button></td><td>" + date.format(new Date(r.started)) + "</td><td>" + label(r.trigger) +
      "</td><td>" + escapeText(state.scenarios[r.scenario][0]) + "</td><td>" + badge(r.status) + "</td>" +
      number(r.updated) + number(r.errors) + "</tr>").join("") + "</tbody></table></div></section>";
}

function render() {
  if (!state) return;
  q("#workspace-name").textContent = state.public ? "Публичный демостенд" : "Локальный демостенд";
  q("#workspace-detail").textContent = state.public ? "Данные вашей сессии" : "Вымышленные данные";
  const active = document.activeElement;
  const focus = ["query", "filter", "automatic"].includes(active.id) ? active.id : null;
  const selection = focus === "query" ? [active.selectionStart, active.selectionEnd] : null;
  q("#content").innerHTML = page === "overview"
    ? relationship() + stats() + '<div class="details-grid">' + comparisonPanel() +
      '<div class="aside-panels">' + recentRuns() + scenarioSummary() + "</div></div>"
    : page === "catalog" ? comparisonPanel(true) : fullHistory();
  if (q("#query")) {
    q("#query").value = query;
    q("#filter").value = filter;
    renderRows();
  }
  if (focus && q("#" + focus)) {
    q("#" + focus).focus({preventScroll: true});
    if (selection && selection[0] !== null) q("#query").setSelectionRange(...selection);
  }
  countdown();
  controls();
}

async function openRun(id) {
  const run = await api("/api/runs/" + id);
  const names = new Map(state.stock.map((p) => [p.sku, p.name]));
  const events = run.items.flatMap((p) => p.events.map((event) => "<li><b>" + escapeText(p.sku) +
    "</b> · " + escapeText(event) + "</li>"));
  q("#dialog-title").textContent = "Проход №" + run.id;
  q("#dialog-body").innerHTML = '<p class="run-trigger">' + badge(run.status) + ' · ' + escapeText(label(run.trigger)) +
    ' · ' + escapeText(state.scenarios[run.scenario][0]) + '</p><div class="table-wrap" tabindex="0" role="region" aria-label="Результаты прохода">' +
    '<table class="detail-table"><thead><tr><th scope="col">Товар</th><th scope="col" class="number">Склад</th><th scope="col" class="number">До</th>' +
    '<th scope="col" class="number">После</th><th scope="col">Результат</th></tr></thead><tbody>' +
    run.items.map((p) => "<tr><td>" + escapeText(names.get(p.sku) ?? p.sku) + "</td>" + number(p.target) +
      number(p.before) + number(p.after) + "<td>" + badge(p.status) + "<p>" +
      escapeText(p.detail || (p.status === "unchanged" ? "Количество уже актуально." : "Обработка продолжается.")) +
      "</p></td></tr>").join("") + "</tbody></table></div>" +
    (events.length ? '<details class="audit" open><summary>Повторы и контрольные чтения</summary><ul>' + events.join("") + "</ul></details>" : "");
  if (!dialog.open) dialog.showModal();
}

function openScenarios() {
  if (!state) return;
  q("#dialog-title").textContent = "Демонстрационные сценарии";
  q("#dialog-body").innerHTML = '<form id="scenario-form"><fieldset class="scenario-grid" aria-label="Сценарий">' +
    Object.entries(state.scenarios).map(([id, [name, detail]]) => '<label class="scenario-option">' +
      '<input type="radio" name="scenario" value="' + escapeText(id) + '"' +
      (state.settings.scenario === id ? " checked" : "") + "><span><b>" + escapeText(name) +
      "</b><small>" + escapeText(detail) + "</small></span></label>").join("") +
    '</fieldset><div class="dialog-actions"><p class="hint">Загрузка заменит текущие остатки симулятора.</p>' +
    '<button type="submit" class="button primary">Загрузить сценарий</button></div><p id="scenario-error" class="feedback error" hidden role="alert"></p></form>';
  dialog.showModal();
}

function openStock(sku) {
  const row = state.stock.find((p) => p.sku === sku);
  if (!row) return;
  q("#dialog-title").textContent = "Складской остаток";
  q("#dialog-body").innerHTML = '<form id="stock-form" data-sku="' + escapeText(sku) +
    '"><p class="run-trigger"><b>' + escapeText(row.name) + "</b> · " + escapeText(row.sku) + '</p>' +
    '<label class="quantity-field">Количество на складе<input type="number" name="quantity" min="0" max="100000" step="1" ' +
    'required value="' + row.warehouse + '" autofocus></label><div class="dialog-actions">' +
    '<p class="hint">На витрине сейчас ' + row.market + ' шт.</p><button class="button primary" type="submit">Сохранить</button></div>' +
    '<p id="scenario-error" class="feedback error" hidden role="alert"></p></form>';
  dialog.showModal();
}

function navigate() {
  const candidate = location.hash.slice(1);
  if (candidate === "main") return;
  page = Object.hasOwn(pages, candidate) ? candidate : "overview";
  const [crumb, title, subtitle] = pages[page];
  q("#crumb").textContent = crumb;
  q("#page-title").textContent = title;
  q("#subtitle").textContent = subtitle;
  document.title = "StockSync · " + crumb;
  for (const link of document.querySelectorAll("[data-page]")) {
    if (link.dataset.page === page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  query = "";
  filter = "all";
  render();
}

q("#sync").addEventListener("click", async () => {
  requestPending = true;
  controls();
  message("");
  try {
    const {run} = await api("/api/sync", {});
    await refresh(true);
    const latest = state.runs.find((r) => r.id === run);
    if (latest) message("Проход №" + run + ". Обновлено " + latest.updated + ", ошибок " + latest.errors + ".");
  } catch (error) {
    message(error.message, true);
  } finally {
    requestPending = false;
    controls();
  }
});
q("#scenarios").addEventListener("click", openScenarios);
q("#content").addEventListener("click", async (event) => {
  const run = event.target.closest("[data-run]");
  const edit = event.target.closest("[data-edit]");
  const automatic = event.target.closest("#automatic");
  try {
    if (run) await openRun(run.dataset.run);
    if (edit) openStock(edit.dataset.edit);
    if (automatic) {
      automatic.disabled = true;
      try {
        await api("/api/automatic", {enabled: !Boolean(state.settings.automatic)});
        await refresh(true);
      } finally {
        automatic.disabled = false;
      }
    }
  } catch (error) {
    message(error.message, true);
  }
});
q("#content").addEventListener("input", (event) => {
  if (event.target.id === "query") query = event.target.value;
  else if (event.target.id === "filter") filter = event.target.value;
  else return;
  renderRows();
});
dialog.addEventListener("submit", async (event) => {
  const form = event.target;
  const stockEdit = form.id === "stock-form";
  if (!stockEdit && form.id !== "scenario-form") return;
  event.preventDefault();
  const button = form.querySelector("button");
  const error = q("#scenario-error");
  button.disabled = true;
  error.hidden = true;
  try {
    const data = new FormData(form);
    if (stockEdit) await api("/api/stock", {sku: form.dataset.sku, quantity: Number(data.get("quantity"))});
    else await api("/api/scenario", {scenario: data.get("scenario")});
    await refresh(true);
    dialog.close();
    message(stockEdit ? "Складской остаток сохранён. Витрина обновится после сверки." :
      "Сценарий загружен. Сравнение обновлено.");
  } catch (problem) {
    error.textContent = problem.message;
    error.hidden = false;
  } finally {
    button.disabled = false;
  }
});

for (const node of document.querySelectorAll("[data-icon]")) node.innerHTML = icon(node.dataset.icon);
window.addEventListener("hashchange", navigate);
navigate();
refresh().catch((error) => message(error.message, true));
setInterval(() => {
  if (!requestPending && !dialog.open && document.visibilityState === "visible") {
    refresh().catch((error) => message(error.message, true));
  }
}, 2000);
