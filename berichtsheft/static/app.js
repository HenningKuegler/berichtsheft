/* bApp Berichtsheft – single page frontend for the local backend. */
"use strict";

// =============================================================================
// Helpers
// =============================================================================

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function h(value) {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

function parseISODate(iso) {
    if (!iso) return null;
    const [y, m, d] = String(iso).slice(0, 10).split("-").map(Number);
    return new Date(y, m - 1, d);
}

function toISODate(d) {
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function fmtDate(iso) {
    const d = parseISODate(iso);
    return d ? d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" }) : "";
}

function fmtDateLong(iso, withYear = true) {
    const d = parseISODate(iso);
    if (!d) return "";
    const opts = { day: "numeric", month: "long" };
    if (withYear) opts.year = "numeric";
    return d.toLocaleDateString("de-DE", opts);
}

function fmtDateWeekday(iso) {
    const d = parseISODate(iso);
    return d ? d.toLocaleDateString("de-DE", { weekday: "short", day: "numeric", month: "long", year: "numeric" }) : "";
}

function fmtDateTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    return d.toLocaleString("de-DE", { dateStyle: "medium", timeStyle: "short" });
}

function truncateWords(text, n) {
    const words = String(text || "").split(/\s+/).filter(Boolean);
    return words.length > n ? words.slice(0, n).join(" ") + " …" : words.join(" ");
}

function textPreview(text, n) {
    // Like Django's linebreaksbr|truncatewords: keep line breaks.
    let count = 0;
    const out = [];
    for (const line of String(text || "").split("\n")) {
        const words = line.split(/\s+/).filter(Boolean);
        if (count + words.length > n) {
            out.push(h(words.slice(0, n - count).join(" ")) + " …");
            return out.join("<br>");
        }
        count += words.length;
        out.push(h(words.join(" ")));
    }
    return out.join("<br>").replace(/(<br>){3,}/g, "<br><br>");
}

function debounce(fn, ms) {
    let t;
    return (...args) => {
        clearTimeout(t);
        t = setTimeout(() => fn(...args), ms);
    };
}

const INTERVALS = { other: "anderes", daily: "täglich", weekly: "wöchentlich", monthly: "monatlich" };
const PDF_MODES = { a4: "A4-Seiten", pageless: "Endlos (eine durchgehende Seite)" };

// =============================================================================
// API
// =============================================================================

class ApiError extends Error {
    constructor(status, data) {
        super((data && data.message) || `Fehler ${status}`);
        this.status = status;
        this.data = data || {};
    }
}

async function api(method, url, body, { raw = false } = {}) {
    const opts = { method, headers: { "X-Bapp": "1" } };
    if (body instanceof FormData) {
        opts.body = body;
    } else if (body !== undefined) {
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(body);
    }
    let resp;
    try {
        resp = await fetch(url, opts);
    } catch (e) {
        throw new ApiError(0, { error: "offline", message: "Keine Verbindung zur lokalen Anwendung. Läuft sie noch?" });
    }
    if (raw && resp.ok) return resp;
    let data = null;
    const ct = resp.headers.get("Content-Type") || "";
    if (ct.includes("application/json")) data = await resp.json();
    if (!resp.ok) {
        const err = new ApiError(resp.status, data);
        if (data && data.error === "no_file") {
            S.status = { file: null };
            navigate("#/setup");
        }
        throw err;
    }
    return data;
}

// =============================================================================
// Global state
// =============================================================================

const S = {
    status: null, // /api/status
    data: null, // /api/data
    dirty: false, // edit form has unsaved changes
    view: null, // {name, refresh(), onExternalChange()}
};

function deps() {
    return (S.data?.departments || []).slice().sort((a, b) => a.name.localeCompare(b.name, "de"));
}
function activeDeps() {
    return deps().filter((d) => !d.deleted_at);
}
function depName(id) {
    const d = (S.data?.departments || []).find((x) => x.id === id);
    return d ? d.name + (d.deleted_at ? " (gelöscht)" : "") : "";
}
function activeReports() {
    return (S.data?.reports || []).filter((r) => !r.deleted_at);
}
function profile() {
    return S.data?.profile || {};
}
function eingereichtChoices() {
    return [...new Set(activeReports().map((r) => r.eingereicht_bei).filter(Boolean))].sort((a, b) => a.localeCompare(b, "de"));
}

async function loadData() {
    S.data = await api("GET", "/api/data");
    // Own changes must not be treated as external changes by the poller:
    if (S.status) S.status.revision = S.data.revision;
    updateChrome();
    return S.data;
}

// =============================================================================
// UI primitives: toasts, modals, banners
// =============================================================================

function toast(message, type = "success") {
    const el = document.createElement("div");
    el.className = `toast align-items-center text-bg-${type} border-0`;
    el.setAttribute("role", "status");
    el.innerHTML = `<div class="d-flex"><div class="toast-body">${h(message)}</div>
        <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast" aria-label="Schließen"></button></div>`;
    $("#toasts").appendChild(el);
    const t = new bootstrap.Toast(el, { delay: type === "danger" ? 8000 : 3500 });
    el.addEventListener("hidden.bs.toast", () => el.remove());
    t.show();
}

function showError(e) {
    console.error(e);
    toast(e.message || String(e), "danger");
}

/**
 * Show a modal. `buttons`: [{text, cls, value}]. Resolves with the value of the
 * clicked button (or null when dismissed). `onRender(el, close)` may wire up the body.
 */
function modal({ title, body, buttons = [], size = "", onRender, static: isStatic = false }) {
    return new Promise((resolve) => {
        const el = document.createElement("div");
        el.className = "modal fade";
        el.tabIndex = -1;
        el.innerHTML = `
        <div class="modal-dialog modal-dialog-scrollable ${size}">
          <div class="modal-content">
            <div class="modal-header"><h5 class="modal-title">${title}</h5>
              <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Schließen"></button></div>
            <div class="modal-body">${body}</div>
            ${buttons.length ? `<div class="modal-footer">${buttons
                .map((b, i) => `<button type="button" class="btn ${b.cls || "btn-secondary"}" data-idx="${i}">${b.text}</button>`)
                .join("")}</div>` : ""}
          </div>
        </div>`;
        $("#modal-root").appendChild(el);
        const m = new bootstrap.Modal(el, isStatic ? { backdrop: "static" } : {});
        let result = null;
        const close = (value) => {
            result = value;
            m.hide();
        };
        $$(".modal-footer button", el).forEach((btn) =>
            btn.addEventListener("click", async () => {
                const b = buttons[Number(btn.dataset.idx)];
                if (b.handler) {
                    const r = await b.handler(el);
                    if (r === false) return; // keep open
                    close(r === undefined ? b.value : r);
                } else close(b.value);
            })
        );
        el.addEventListener("hidden.bs.modal", () => {
            el.remove();
            resolve(result);
        });
        el.addEventListener("shown.bs.modal", () => {
            const focus = $("[autofocus]", el);
            if (focus) focus.focus();
        });
        if (onRender) onRender(el, close);
        m.show();
    });
}

async function confirmDialog(message, { title = "Bestätigen", okText = "OK", okClass = "btn-primary" } = {}) {
    const r = await modal({
        title: h(title),
        body: `<p class="mb-0">${message}</p>`,
        buttons: [
            { text: "Abbrechen", cls: "btn-secondary", value: false },
            { text: okText, cls: okClass, value: true },
        ],
    });
    return r === true;
}

async function promptDialog(title, { label = "", value = "", okText = "OK", placeholder = "" } = {}) {
    let input;
    const r = await modal({
        title: h(title),
        body: `<form><label class="form-label">${h(label)}</label>
               <input class="form-control" autofocus value="${h(value)}" placeholder="${h(placeholder)}"></form>`,
        buttons: [
            { text: "Abbrechen", cls: "btn-secondary", value: null },
            { text: okText, cls: "btn-primary", handler: () => input.value.trim() || false },
        ],
        onRender: (el, close) => {
            input = $("input", el);
            $("form", el).addEventListener("submit", (ev) => {
                ev.preventDefault();
                if (input.value.trim()) close(input.value.trim());
            });
        },
    });
    return r;
}

function setBanner(id, html, type = "warning") {
    let el = document.getElementById("banner-" + id);
    if (!html) {
        if (el) el.remove();
        return;
    }
    if (!el) {
        el = document.createElement("div");
        el.id = "banner-" + id;
        $("#banner-area").appendChild(el);
    }
    el.className = `alert alert-${type} d-flex align-items-center gap-2`;
    el.innerHTML = html;
}

// =============================================================================
// PDF helpers
// =============================================================================

function pdfModeDefault() {
    return profile().pdf_mode || "a4";
}

function openReportPdf(id, mode, download = false) {
    const url = `/api/reports/${encodeURIComponent(id)}/pdf?mode=${encodeURIComponent(mode || pdfModeDefault())}${download ? "&download=1" : ""}`;
    if (download) {
        const a = document.createElement("a");
        a.href = url;
        a.download = "";
        document.body.appendChild(a);
        a.click();
        a.remove();
    } else {
        window.open(url, "_blank");
    }
}

async function postPdf(url, body, { download = false, filename = "nachweise.pdf" } = {}) {
    // Open the window synchronously so that popup blockers allow it.
    const win = download ? null : window.open("", "_blank");
    if (win) win.document.write("<p style='font-family:sans-serif;padding:2rem'>PDF wird erstellt …</p>");
    try {
        const resp = await api("POST", url, body, { raw: true });
        const blob = await resp.blob();
        const objUrl = URL.createObjectURL(blob);
        const cd = resp.headers.get("Content-Disposition") || "";
        const m = cd.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i);
        if (m) filename = decodeURIComponent(m[1]);
        if (download) {
            const a = document.createElement("a");
            a.href = objUrl;
            a.download = filename;
            document.body.appendChild(a);
            a.click();
            a.remove();
        } else if (win) {
            win.location.href = objUrl;
        } else {
            window.open(objUrl, "_blank");
        }
        setTimeout(() => URL.revokeObjectURL(objUrl), 120000);
    } catch (e) {
        if (win) win.close();
        showError(e);
    }
}

function pdfMenu(idAttr) {
    // Dropdown items for "PDF" actions; handled by delegated click handler.
    return `
      <li><h6 class="dropdown-header">Ansehen</h6></li>
      <li><button class="dropdown-item" data-pdf="view" data-mode="a4" ${idAttr}><i class="bi bi-file-earmark-pdf"></i> A4-Seiten</button></li>
      <li><button class="dropdown-item" data-pdf="view" data-mode="pageless" ${idAttr}><i class="bi bi-arrows-expand"></i> Endlos</button></li>
      <li><hr class="dropdown-divider"></li>
      <li><h6 class="dropdown-header">Herunterladen</h6></li>
      <li><button class="dropdown-item" data-pdf="download" data-mode="a4" ${idAttr}><i class="bi bi-download"></i> A4-Seiten</button></li>
      <li><button class="dropdown-item" data-pdf="download" data-mode="pageless" ${idAttr}><i class="bi bi-download"></i> Endlos</button></li>`;
}

// =============================================================================
// Router
// =============================================================================

const routes = [
    [/^$/, viewDashboard],
    [/^setup$/, viewSetup],
    [/^reports$/, viewReportList],
    [/^reports\/new$/, (p, q) => viewReportEdit(null, q)],
    [/^reports\/([\w-]+)$/, (p) => viewReportEdit(p[1])],
    [/^departments$/, viewDepartments],
    [/^trash$/, viewTrash],
    [/^missing$/, viewMissing],
    [/^settings$/, () => viewSettings("profile")],
    [/^settings\/(file|import)$/, (p) => viewSettings(p[1])],
];

let lastHash = location.hash;

function parseHash() {
    const raw = location.hash.replace(/^#\/?/, "");
    const [path, query] = raw.split("?");
    return { path: path.replace(/\/$/, ""), query: new URLSearchParams(query || "") };
}

function navigate(hash) {
    if (location.hash === hash) route();
    else location.hash = hash;
}

async function route() {
    lastHash = location.hash;
    S.dirty = false;
    S.view = null;
    $("#page-hint")?.remove();
    const { path, query } = parseHash();
    if (!S.status?.file && path !== "setup") {
        history.replaceState(null, "", "#/setup");
        lastHash = "#/setup";
        return route();
    }
    $$("[data-nav]").forEach((a) => {
        const nav = a.dataset.nav;
        a.classList.toggle("active", nav === "" ? path === "" : path.startsWith(nav));
    });
    for (const [re, fn] of routes) {
        const m = path.match(re);
        if (m) {
            try {
                await fn(m, query);
            } catch (e) {
                if (!(e instanceof ApiError && e.data.error === "no_file")) {
                    showError(e);
                    $("#main").innerHTML = `<div class="alert alert-danger">${h(e.message)}</div>`;
                }
            }
            window.scrollTo(0, 0);
            return;
        }
    }
    $("#main").innerHTML = `<h1>Seite nicht gefunden</h1><p><a href="#/">Zum Dashboard</a></p>`;
}

window.addEventListener("hashchange", async () => {
    if (S.dirty) {
        const target = location.hash;
        history.replaceState(null, "", lastHash);
        const ok = await confirmDialog("Es gibt ungespeicherte Änderungen. Seite trotzdem verlassen?", {
            title: "Ungespeicherte Änderungen",
            okText: "Verwerfen und verlassen",
            okClass: "btn-danger",
        });
        if (!ok) return;
        S.dirty = false;
        location.hash = target;
        return;
    }
    route();
});

window.addEventListener("beforeunload", (e) => {
    if (S.dirty) {
        e.preventDefault();
        e.returnValue = "";
    }
});

// =============================================================================
// Chrome (navbar etc.) and sync polling
// =============================================================================

function updateChrome() {
    const hasFile = !!S.status?.file;
    document.body.classList.toggle("no-file", !hasFile);
    const ind = $("#file-indicator");
    if (hasFile) {
        const st = S.status;
        const cls = st.unavailable ? "error" : "";
        ind.innerHTML = `<span class="sync-dot ${cls}"></span>${h(st.name || "")}`;
        ind.title = `${st.file}\nZuletzt geändert: ${fmtDateTime(st.updated_at)}${st.last_writer ? " von " + st.last_writer : ""}`;
    }
    const trash = (S.data?.reports || []).filter((r) => r.deleted_at).length + (S.data?.departments || []).filter((d) => d.deleted_at).length;
    const badge = $("#trash-count");
    badge.textContent = trash;
    badge.classList.toggle("d-none", !trash || !hasFile);
    const p = profile();
    $("#nav-user").textContent = hasFile ? [p.first_name, p.last_name].filter(Boolean).join(" ") : "";

    // Banners
    if (hasFile && S.status.unavailable) {
        setBanner("unavailable", `<i class="bi bi-exclamation-octagon"></i><div>${h(S.status.error)}</div>`, "danger");
    } else setBanner("unavailable", null);
    const copies = (hasFile && S.status.conflict_copies) || [];
    if (copies.length) {
        setBanner(
            "conflicts",
            `<i class="bi bi-exclamation-triangle"></i><div class="flex-grow-1">Der Sync-Dienst hat ${copies.length === 1 ? "eine Konfliktkopie" : copies.length + " Konfliktkopien"} der Datei angelegt (z.&nbsp;B. <code>${h(copies[0].name)}</code>). Änderungen darin können zusammengeführt werden.</div>
             <a class="btn btn-sm btn-warning" href="#/settings/file">Ansehen</a>`
        );
    } else setBanner("conflicts", null);
}

async function pollStatus() {
    let st;
    try {
        st = await api("GET", "/api/status");
    } catch (e) {
        setBanner("offline", `<i class="bi bi-plug"></i><div>${h(e.message)}</div>`, "danger");
        return;
    }
    setBanner("offline", null);
    const prev = S.status;
    S.status = st;
    if (!st.file) {
        updateChrome();
        if (parseHash().path !== "setup") navigate("#/setup");
        return;
    }
    const changed = prev && prev.file === st.file && prev.revision !== st.revision && !st.unavailable;
    const fileChanged = !prev || prev.file !== st.file;
    if (changed || fileChanged || (prev?.unavailable && !st.unavailable)) {
        try {
            await loadData();
        } catch (e) {
            return;
        }
        if (S.view) {
            if (S.dirty || !S.view.refresh) {
                S.view.onExternalChange?.();
            } else {
                S.view.refresh();
            }
        }
    }
    updateChrome();
}

// =============================================================================
// View: Setup (choose / create data file)
// =============================================================================

async function viewSetup() {
    const info = await api("GET", "/api/setup/info");
    const main = $("#main");
    const recent = info.recent || [];
    main.innerHTML = `
    <div class="row justify-content-center"><div class="col-xl-9">
      <h1 class="mb-1">Willkommen bei bApp</h1>
      <p class="text-body-secondary mb-4">Alle Nachweise, Abteilungen und Einstellungen werden in <strong>einer Datei</strong> gespeichert.
        Liegt diese Datei in einem gemeinsamen bzw. synchronisierten Ordner (Netzlaufwerk, Nextcloud, OneDrive, Dropbox, …),
        können mehrere Rechner gleichzeitig damit arbeiten.</p>
      ${info.error ? `<div class="alert alert-warning">${h(info.error)}</div>` : ""}
      ${recent.length ? `
      <div class="card mb-4"><div class="card-header fw-semibold"><i class="bi bi-clock-history"></i> Zuletzt verwendet</div>
        <ul class="list-group list-group-flush">
        ${recent.map((r) => `
          <li class="list-group-item d-flex align-items-center gap-3 ${r.exists ? "recent-file" : ""}" data-path="${h(r.path)}">
            <i class="bi bi-file-earmark-text fs-4 ${r.exists ? "text-primary" : "text-body-tertiary"}"></i>
            <div class="flex-grow-1"><div class="fw-semibold">${h(r.name)}</div><div class="small text-body-secondary fs-path">${h(r.path)}</div>
              ${r.exists ? "" : `<div class="small text-danger">Datei nicht gefunden</div>`}</div>
            <button class="btn btn-sm btn-outline-secondary forget" title="Aus Liste entfernen"><i class="bi bi-x-lg"></i></button>
          </li>`).join("")}
        </ul></div>` : ""}
      <div class="row g-4">
        <div class="col-md-6"><div class="card h-100"><div class="card-body d-flex flex-column">
          <h5 class="card-title"><i class="bi bi-folder2-open text-primary"></i> Vorhandene Datei öffnen</h5>
          <p class="card-text small text-body-secondary">Z.&nbsp;B. eine Datei, die du auf einem anderen Rechner angelegt hast.</p>
          <form id="open-form" class="mt-auto">
            <div class="input-group mb-2">
              <input class="form-control" name="path" placeholder="Pfad zur Datei (.json)" required>
              <button class="btn btn-outline-secondary" type="button" id="open-browse" title="Durchsuchen"><i class="bi bi-three-dots"></i></button>
            </div>
            ${info.native_dialog ? `<button class="btn btn-link btn-sm px-0 mb-2" type="button" id="open-native"><i class="bi bi-window"></i> Systemdialog verwenden</button>` : ""}
            <div><button class="btn btn-primary" type="submit">Öffnen</button></div>
          </form>
        </div></div></div>
        <div class="col-md-6"><div class="card h-100"><div class="card-body d-flex flex-column">
          <h5 class="card-title"><i class="bi bi-file-earmark-plus text-success"></i> Neue Datei anlegen</h5>
          <p class="card-text small text-body-secondary">Danach kannst du dein Profil einrichten und Daten aus der alten bApp importieren.</p>
          <form id="create-form" class="mt-auto">
            <label class="form-label small mb-1">Ordner</label>
            <div class="input-group mb-2">
              <input class="form-control" name="dir" value="${h(info.documents)}" required>
              <button class="btn btn-outline-secondary" type="button" id="create-browse" title="Ordner wählen"><i class="bi bi-three-dots"></i></button>
            </div>
            <label class="form-label small mb-1">Dateiname</label>
            <input class="form-control mb-2" name="filename" value="berichtsheft.json" required>
            ${info.native_dialog ? `<button class="btn btn-link btn-sm px-0 mb-2" type="button" id="create-native"><i class="bi bi-window"></i> Systemdialog verwenden</button>` : ""}
            <div><button class="btn btn-success" type="submit">Anlegen</button></div>
          </form>
        </div></div></div>
      </div>
    </div></div>`;

    const openPath = async (path) => {
        try {
            await api("POST", "/api/setup/open", { path });
            await afterFileChange();
            navigate("#/");
            toast("Datei geöffnet.");
        } catch (e) {
            showError(e);
        }
    };
    const createPath = async (path, overwrite = false) => {
        try {
            await api("POST", "/api/setup/create", { path, overwrite });
        } catch (e) {
            if (e.data?.message?.includes("existiert bereits") && !overwrite) {
                const choice = await modal({
                    title: "Datei existiert bereits",
                    body: `<p>Die Datei <code>${h(path)}</code> existiert bereits.</p>`,
                    buttons: [
                        { text: "Abbrechen", value: null },
                        { text: "Vorhandene Datei öffnen", cls: "btn-primary", value: "open" },
                    ],
                });
                if (choice === "open") return openPath(path);
                return;
            }
            return showError(e);
        }
        await afterFileChange();
        toast("Neue Datei angelegt.");
        navigate("#/settings?welcome=1");
    };

    $$(".recent-file").forEach((li) =>
        li.addEventListener("click", (ev) => {
            if (ev.target.closest(".forget")) return;
            openPath(li.dataset.path);
        })
    );
    $$(".forget").forEach((btn) =>
        btn.addEventListener("click", async (ev) => {
            ev.stopPropagation();
            await api("POST", "/api/setup/forget", { path: btn.closest("li").dataset.path });
            viewSetup();
        })
    );
    const openForm = $("#open-form");
    openForm.addEventListener("submit", (ev) => {
        ev.preventDefault();
        openPath(openForm.path.value.trim());
    });
    $("#open-browse").addEventListener("click", async () => {
        const p = await fileBrowser({ mode: "file", start: openForm.path.value || info.documents, title: "Berichtsheft-Datei öffnen", ext: [".json"] });
        if (p) {
            openForm.path.value = p;
            openPath(p);
        }
    });
    $("#open-native")?.addEventListener("click", async () => {
        const p = await nativeDialog("open", openForm.path.value || info.documents);
        if (p) openPath(p);
    });
    const createForm = $("#create-form");
    const joinPath = (dir, name) => (dir.endsWith("/") || dir.endsWith("\\") ? dir + name : dir + (dir.includes("\\") ? "\\" : "/") + name);
    createForm.addEventListener("submit", (ev) => {
        ev.preventDefault();
        createPath(joinPath(createForm.dir.value.trim(), createForm.filename.value.trim()));
    });
    $("#create-browse").addEventListener("click", async () => {
        const p = await fileBrowser({ mode: "dir", start: createForm.dir.value, title: "Ordner für die neue Datei wählen" });
        if (p) createForm.dir.value = p;
    });
    $("#create-native")?.addEventListener("click", async () => {
        const p = await nativeDialog("save", createForm.dir.value);
        if (p) createPath(p, true);
    });
}

async function afterFileChange() {
    S.status = await api("GET", "/api/status");
    await loadData();
    updateChrome();
}

async function nativeDialog(mode, initial) {
    try {
        const r = await api("POST", "/api/fs/native", { mode, initial });
        return r.path || null;
    } catch (e) {
        showError(e);
        return null;
    }
}

/**
 * In-app file browser (works on every platform, also without a desktop
 * file dialog). mode: "file" | "dir". Resolves with the selected path or null.
 */
function fileBrowser({ mode = "file", start = "", title = "Datei wählen", ext = null }) {
    let current = null;
    let selected = null;
    let el;
    const load = async (path) => {
        let r;
        try {
            r = await api("GET", "/api/fs/list?path=" + encodeURIComponent(path || ""));
        } catch (e) {
            showError(e);
            if (current) return;
            r = await api("GET", "/api/fs/list");
        }
        current = r;
        selected = mode === "dir" ? r.path : null;
        const files = mode === "file" ? r.files.filter((f) => !ext || ext.some((x) => f.name.toLowerCase().endsWith(x))) : [];
        $(".fs-current", el).value = r.path;
        $(".fs-places", el).innerHTML =
            r.places.map((p) => `<button class="btn btn-sm btn-outline-secondary" data-go="${h(p.path)}"><i class="bi bi-folder"></i> ${h(p.name)}</button>`).join("") +
            r.roots.map((p) => `<button class="btn btn-sm btn-outline-secondary" data-go="${h(p)}"><i class="bi bi-hdd"></i> ${h(p)}</button>`).join("");
        $(".fs-list", el).innerHTML =
            (r.parent ? `<li class="list-group-item" data-dir="${h(r.parent)}"><i class="bi bi-arrow-90deg-up"></i> ..</li>` : "") +
            r.dirs.map((d) => `<li class="list-group-item" data-dir="${h(d.path)}"><i class="bi bi-folder-fill text-warning"></i> ${h(d.name)}</li>`).join("") +
            files.map((f) => `<li class="list-group-item d-flex justify-content-between" data-file="${h(f.path)}"><span><i class="bi bi-file-earmark-text text-primary"></i> ${h(f.name)}</span><small class="text-body-secondary">${(f.size / 1024).toFixed(1)} KB · ${new Date(f.mtime * 1000).toLocaleDateString("de-DE")}</small></li>`).join("") +
            (!r.dirs.length && !files.length ? `<li class="list-group-item text-body-secondary fst-italic">Leer</li>` : "");
        $(".fs-selected", el).textContent = selected || "";
    };
    return modal({
        title: h(title),
        size: "modal-lg",
        body: `
          <div class="d-flex flex-wrap gap-2 mb-2 fs-places"></div>
          <form class="input-group input-group-sm mb-2 fs-go"><input class="form-control fs-path fs-current">
            <button class="btn btn-outline-secondary" type="submit">Gehe zu</button>
            <button class="btn btn-outline-secondary fs-mkdir" type="button" title="Neuer Ordner"><i class="bi bi-folder-plus"></i></button></form>
          <ul class="list-group fs-list"></ul>
          <div class="small mt-2">Auswahl: <span class="fs-selected fs-path"></span></div>`,
        buttons: [
            { text: "Abbrechen", value: null },
            { text: mode === "dir" ? "Diesen Ordner wählen" : "Auswählen", cls: "btn-primary", handler: () => selected || false },
        ],
        onRender: (modalEl, close) => {
            el = modalEl;
            el.addEventListener("click", (ev) => {
                const go = ev.target.closest("[data-go]");
                const dir = ev.target.closest("[data-dir]");
                const file = ev.target.closest("[data-file]");
                if (go) load(go.dataset.go);
                else if (dir) load(dir.dataset.dir);
                else if (file) {
                    $$("[data-file]", el).forEach((x) => x.classList.remove("selected"));
                    file.classList.add("selected");
                    selected = file.dataset.file;
                    $(".fs-selected", el).textContent = selected;
                }
            });
            el.addEventListener("dblclick", (ev) => {
                const file = ev.target.closest("[data-file]");
                if (file) close(file.dataset.file);
            });
            $(".fs-go", el).addEventListener("submit", (ev) => {
                ev.preventDefault();
                load($(".fs-current", el).value);
            });
            $(".fs-mkdir", el).addEventListener("click", async () => {
                const name = window.prompt("Name des neuen Ordners:");
                if (!name) return;
                try {
                    const r = await api("POST", "/api/fs/mkdir", { path: current.path, name });
                    load(r.path);
                } catch (e) {
                    showError(e);
                }
            });
            load(start);
        },
    });
}

// =============================================================================
// View: Dashboard
// =============================================================================

function periodText(start, end) {
    if (profile().interval === "daily" || start === end) return fmtDateWeekday(start);
    return `${fmtDateLong(start, false)} – ${fmtDateLong(end)}`;
}

async function viewDashboard() {
    const ov = await api("GET", "/api/overview");
    const p = profile();
    const name = p.first_name || p.last_name;
    const needsSetup = !p.start_date || !p.first_name || !p.last_name;
    $("#main").innerHTML = `
    <h1>Dashboard</h1>
    <p class="mb-3">Willkommen${name ? ", " + h(name) : ""}!</p>
    ${needsSetup ? `<div class="alert alert-info d-flex align-items-center gap-3"><i class="bi bi-info-circle fs-4"></i>
        <div class="flex-grow-1">Trage in den <a href="#/settings">Einstellungen</a> deinen Namen, den Ausbildungsbeginn und das Nachweis-Intervall ein,
        damit aktuelle und fehlende Nachweise erkannt werden. Daten aus der alten bApp kannst du <a href="#/settings/import">hier importieren</a>.</div></div>` : ""}
    <div class="row g-3">
      <div class="col-lg-6">
        <div class="border rounded mb-3 p-3">
          <h2 class="h3">Aktueller Nachweis</h2>
          ${ov.current ? `
            <p>${h(periodText(ov.current.datum_start, ov.current.datum_ende))} · Nr. ${h(ov.current.nummer)}
              ${ov.current.fertig ? `<span class="badge text-bg-success">fertig</span>` : `<span class="badge text-bg-secondary">in Arbeit</span>`}</p>
            <a href="#/reports/${h(ov.current.id)}" class="btn btn-outline-primary"><i class="bi bi-pencil"></i> Nachweis bearbeiten</a>`
            : ov.current_period ? `
            <p>Du hast für den aktuellen Zeitraum (${h(periodText(...ov.current_period))}) noch keinen Nachweis erstellt!</p>
            <a href="#/reports/new?date=${h(toISODate(new Date()))}" class="btn btn-outline-success"><i class="bi bi-file-earmark-plus"></i> Nachweis erstellen</a>`
            : `<p>Kein Intervall festgelegt.</p><a href="#/reports/new" class="btn btn-outline-success"><i class="bi bi-file-earmark-plus"></i> Nachweis erstellen</a>`}
        </div>
        ${ov.missing.length ? `
        <div class="border rounded mb-3 p-3">
          <h2 class="h3">Fehlende Nachweise</h2>
          <p>Es fehlen Nachweise für die folgenden Zeiten:</p>
          <table class="table table-striped table-hover align-middle">
            <thead><tr><th>Datum/Zeitraum</th><th class="text-center">Nachweis hinzufügen</th></tr></thead>
            <tbody>${ov.missing.slice(0, 5).map((m) => `
              <tr><td>${h(periodText(m.start, m.end))}</td>
              <td class="text-center"><a class="btn btn-outline-success btn-sm" title="Fehlenden Nachweis erstellen" href="#/reports/new?date=${h(m.start)}"><i class="bi bi-file-earmark-plus"></i></a></td></tr>`).join("")}
            </tbody></table>
          <div class="d-flex justify-content-between align-items-center px-2">
            <span><span class="fw-semibold">${ov.missing.length}</span> fehlende Nachweise</span>
            <a href="#/missing" class="btn btn-outline-primary"><i class="bi bi-file-earmark-text"></i> Übersicht: fehlende Nachweise</a>
          </div>
        </div>` : ""}
      </div>
      <div class="col-lg-6">
        <div class="border rounded mb-3 p-3">
          <h2 class="h3">Vorherige Nachweise</h2>
          ${ov.recent.length ? ov.recent.map((r) => `
            <div class="d-flex justify-content-between align-items-center mb-2">
              <span>${h(periodText(r.datum_start, r.datum_ende))} <span class="text-body-secondary">· Nr. ${h(r.nummer)}</span></span>
              <a href="#/reports/${h(r.id)}" class="btn btn-outline-primary btn-sm"><i class="bi bi-pencil"></i> Bearbeiten</a>
            </div>`).join("") : `<p>Du hast noch keine Nachweise erstellt!</p>`}
          <hr>
          <a href="#/reports" class="btn btn-outline-primary"><i class="bi bi-file-earmark-text"></i> Zur Nachweis-Übersicht</a>
        </div>
        <div class="border rounded mb-3 p-3">
          <h2 class="h5">Statistik</h2>
          ${statsHtml()}
        </div>
      </div>
    </div>`;
    S.view = { name: "dashboard", refresh: () => viewDashboard() };
}

function statsHtml() {
    const rs = activeReports();
    const fertig = rs.filter((r) => r.fertig).length;
    const signed = rs.filter((r) => r.unterschrieben).length;
    const submitted = rs.filter((r) => r.eingereicht_bei).length;
    const pct = (n) => (rs.length ? Math.round((n / rs.length) * 100) : 0);
    const bar = (label, n, cls) => `
      <div class="mb-2"><div class="d-flex justify-content-between small"><span>${label}</span><span>${n} / ${rs.length}</span></div>
      <div class="progress" role="progressbar" aria-valuenow="${pct(n)}" aria-valuemin="0" aria-valuemax="100" style="height:.5rem"><div class="progress-bar ${cls}" style="width:${pct(n)}%"></div></div></div>`;
    return bar("Fertig geschrieben", fertig, "bg-primary") + bar("Eingereicht", submitted, "bg-info") + bar("Unterschrieben", signed, "bg-success");
}

// =============================================================================
// View: Missing reports
// =============================================================================

async function viewMissing() {
    const ov = await api("GET", "/api/overview");
    $("#main").innerHTML = `
    <h1>Fehlende Nachweise</h1>
    ${ov.missing.length ? `
    <table class="table table-striped table-hover align-middle">
      <thead><tr><th>Datum/Zeitraum</th><th class="col-actions">Aktionen</th></tr></thead>
      <tbody>${ov.missing.map((m) => `<tr><td>${h(periodText(m.start, m.end))}</td>
        <td class="col-actions"><a class="btn btn-primary btn-sm w-100" href="#/reports/new?date=${h(m.start)}" title="Fehlenden Nachweis erstellen">Hinzufügen</a></td></tr>`).join("")}
      </tbody></table>` : `<p>Es fehlen keine Nachweise. 🎉</p>`}`;
    S.view = { name: "missing", refresh: () => viewMissing() };
}

// =============================================================================
// View: Report list
// =============================================================================

const LIST = {
    q: "", date: "", unfinished: false, unsubmitted: false, unsigned: false,
    nummer: "", from: "", to: "", jahr: "", kw_from: "", kw_to: "", aw_from: "", aw_to: "",
    eingereicht: "", dep: "", page: 1, per: 25, sort: "desc", selected: new Set(), advanced: false,
};

function filterReports() {
    const F = LIST;
    const q = F.q.trim().toLowerCase();
    const inRange = (v, a, b) => (a === "" || Number(v) >= Number(a)) && (b === "" || Number(v) <= Number(b));
    let rs = activeReports().filter((r) => {
        if (q && !(`${r.betrieb}\n${r.schule}`.toLowerCase().includes(q))) return false;
        if (F.date && !(r.datum_start <= F.date && (r.datum_ende || r.datum_start) >= F.date)) return false;
        if (F.unfinished && r.fertig) return false;
        if (F.unsubmitted && r.eingereicht_bei) return false;
        if (F.unsigned && r.unterschrieben) return false;
        if (F.nummer !== "" && Number(r.nummer) !== Number(F.nummer)) return false;
        if (F.from && (r.datum_ende || r.datum_start) < F.from) return false;
        if (F.to && r.datum_start > F.to) return false;
        if (F.jahr && String(r.datum_start).slice(0, 4) !== F.jahr) return false;
        if (!inRange(r.kalenderwoche, F.kw_from, F.kw_to)) return false;
        if (!inRange(r.ausbildungswoche, F.aw_from, F.aw_to)) return false;
        if (F.eingereicht && r.eingereicht_bei !== F.eingereicht) return false;
        if (F.dep && r.department_id !== F.dep) return false;
        return true;
    });
    rs.sort((a, b) => (Number(a.ausbildungswoche) - Number(b.ausbildungswoche)) || a.datum_start.localeCompare(b.datum_start) || (Number(a.nummer) - Number(b.nummer)));
    if (F.sort === "desc") rs.reverse();
    return rs;
}

function activeFilterCount() {
    const F = LIST;
    return ["nummer", "from", "to", "jahr", "kw_from", "kw_to", "aw_from", "aw_to", "eingereicht", "dep"].filter((k) => F[k] !== "").length;
}

async function viewReportList() {
    const years = [...new Set(activeReports().map((r) => String(r.datum_start).slice(0, 4)))].sort();
    const F = LIST;
    $("#main").innerHTML = `<div id="list-view">
    <div class="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-3">
      <h1 class="mb-0">Meine Nachweise</h1>
      <div class="d-flex gap-2">
        <div class="btn-group">
          <button class="btn btn-outline-secondary dropdown-toggle" data-bs-toggle="dropdown" title="Alle gefilterten Nachweise als ein PDF exportieren"><i class="bi bi-file-earmark-pdf"></i> Alle exportieren</button>
          <ul class="dropdown-menu dropdown-menu-end">${pdfMenu('data-scope="filtered"')}</ul>
        </div>
        <a href="#/reports/new" class="btn btn-success"><i class="bi bi-plus-lg"></i> Nachweis hinzufügen</a>
      </div>
    </div>
    <form id="filter-form" autocomplete="off">
      <div class="d-flex flex-wrap justify-content-between gap-3 mb-2">
        <div class="d-flex flex-wrap gap-2 align-items-center">
          <div class="form-floating"><input type="search" name="q" class="form-control" style="min-width: 320px" placeholder="" id="f-q" value="${h(F.q)}"><label for="f-q">🔍 Textsuche</label></div>
          <div class="form-floating"><input type="date" name="date" class="form-control" id="f-date" value="${h(F.date)}"><label for="f-date">Datum</label></div>
          <button type="button" class="btn btn-outline-secondary position-relative" data-bs-toggle="collapse" data-bs-target="#adv-filters" id="adv-toggle">
            <i class="bi bi-funnel"></i> Weitere Filter
            <span class="position-absolute top-0 start-100 translate-middle badge rounded-pill text-bg-primary ${activeFilterCount() ? "" : "d-none"}" id="adv-count">${activeFilterCount()}</span>
          </button>
          <button type="button" class="btn btn-link" id="f-reset">Zurücksetzen</button>
        </div>
        <div class="d-flex flex-wrap gap-2 align-items-center">
          <span class="small">Nach Status filtern:</span>
          <input type="checkbox" class="btn-check" id="f-unfinished" name="unfinished" ${F.unfinished ? "checked" : ""}>
          <label class="btn btn-outline-primary" for="f-unfinished" title="Nur Nachweise, die noch nicht fertig geschrieben sind">nicht fertig</label>
          <input type="checkbox" class="btn-check" id="f-unsubmitted" name="unsubmitted" ${F.unsubmitted ? "checked" : ""}>
          <label class="btn btn-outline-primary" for="f-unsubmitted" title="Nur Nachweise, die noch nicht eingereicht wurden">nicht eingereicht</label>
          <input type="checkbox" class="btn-check" id="f-unsigned" name="unsigned" ${F.unsigned ? "checked" : ""}>
          <label class="btn btn-outline-primary" for="f-unsigned" title="Nur Nachweise, die noch nicht unterschrieben wurden">nicht unterschrieben</label>
        </div>
      </div>
      <div class="collapse ${F.advanced ? "show" : ""}" id="adv-filters"><div class="card card-body mb-2"><div class="row g-2">
        <div class="col-6 col-md-2"><label class="form-label small mb-0">Nachweisnummer</label><input type="number" min="0" name="nummer" class="form-control form-control-sm" value="${h(F.nummer)}"></div>
        <div class="col-6 col-md-2"><label class="form-label small mb-0">Zeitraum von</label><input type="date" name="from" class="form-control form-control-sm" value="${h(F.from)}"></div>
        <div class="col-6 col-md-2"><label class="form-label small mb-0">Zeitraum bis</label><input type="date" name="to" class="form-control form-control-sm" value="${h(F.to)}"></div>
        <div class="col-6 col-md-2"><label class="form-label small mb-0">Jahr</label><select name="jahr" class="form-select form-select-sm"><option value="">---------</option>${years.map((y) => `<option ${F.jahr === y ? "selected" : ""}>${h(y)}</option>`).join("")}</select></div>
        <div class="col-6 col-md-2"><label class="form-label small mb-0">Eingereicht bei</label><select name="eingereicht" class="form-select form-select-sm"><option value="">---------</option>${eingereichtChoices().map((n) => `<option ${F.eingereicht === n ? "selected" : ""}>${h(n)}</option>`).join("")}</select></div>
        <div class="col-6 col-md-2"><label class="form-label small mb-0">Abteilung</label><select name="dep" class="form-select form-select-sm"><option value="">---------</option>${deps().map((d) => `<option value="${h(d.id)}" ${F.dep === d.id ? "selected" : ""}>${h(depName(d.id))}</option>`).join("")}</select></div>
        <div class="col-6 col-md-2"><label class="form-label small mb-0">Kalenderwoche von</label><input type="number" min="0" name="kw_from" class="form-control form-control-sm" value="${h(F.kw_from)}"></div>
        <div class="col-6 col-md-2"><label class="form-label small mb-0">Kalenderwoche bis</label><input type="number" min="0" name="kw_to" class="form-control form-control-sm" value="${h(F.kw_to)}"></div>
        <div class="col-6 col-md-2"><label class="form-label small mb-0">Ausbildungswoche von</label><input type="number" min="0" name="aw_from" class="form-control form-control-sm" value="${h(F.aw_from)}"></div>
        <div class="col-6 col-md-2"><label class="form-label small mb-0">Ausbildungswoche bis</label><input type="number" min="0" name="aw_to" class="form-control form-control-sm" value="${h(F.aw_to)}"></div>
      </div></div></div>
    </form>
    <div id="bulk-bar"></div>
    <div id="result-area"></div></div>`;

    const form = $("#filter-form");
    const readForm = () => {
        for (const el of form.elements) {
            if (!el.name) continue;
            F[el.name] = el.type === "checkbox" ? el.checked : el.value;
        }
        F.page = 1;
        $("#adv-count").textContent = activeFilterCount();
        $("#adv-count").classList.toggle("d-none", !activeFilterCount());
        renderResults();
    };
    form.addEventListener("input", debounce(readForm, 150));
    form.addEventListener("change", readForm);
    form.addEventListener("submit", (ev) => ev.preventDefault());
    $("#adv-filters").addEventListener("shown.bs.collapse", () => (F.advanced = true));
    $("#adv-filters").addEventListener("hidden.bs.collapse", () => (F.advanced = false));
    $("#f-reset").addEventListener("click", () => {
        Object.assign(F, { q: "", date: "", unfinished: false, unsubmitted: false, unsigned: false, nummer: "", from: "", to: "", jahr: "", kw_from: "", kw_to: "", aw_from: "", aw_to: "", eingereicht: "", dep: "", page: 1 });
        viewReportList();
    });
    $("#list-view").addEventListener("click", onListClick);
    renderResults();
    S.view = { name: "reports", refresh: renderResults };
}

function renderResults() {
    const area = $("#result-area");
    if (!area) return;
    const F = LIST;
    const rows = filterReports();
    const ids = new Set(activeReports().map((r) => r.id));
    for (const id of [...F.selected]) if (!ids.has(id)) F.selected.delete(id);
    const pages = Math.max(1, Math.ceil(rows.length / F.per));
    F.page = Math.min(F.page, pages);
    const pageRows = rows.slice((F.page - 1) * F.per, F.page * F.per);
    const allChecked = pageRows.length && pageRows.every((r) => F.selected.has(r.id));
    const icon = (v) => v ? `<i class="bi bi-check-circle status-icon text-success" title="ja"></i>` : `<i class="bi bi-x-circle status-icon text-danger" title="nein"></i>`;

    area.innerHTML = rows.length ? `
    <div class="table-responsive">
    <table class="table table-striped table-hover align-middle">
      <thead><tr>
        <th class="col-check"><input class="form-check-input" type="checkbox" id="check-all" ${allChecked ? "checked" : ""} title="Alle auf dieser Seite auswählen"></th>
        <th>Nr.</th><th>Jahr</th><th>Woche</th><th>Zeitraum</th><th>Betriebliche Tätigkeiten</th><th>Berufsschule</th>
        <th class="text-center">Fertig</th><th>Eingereicht bei</th><th class="text-center">Unter&shy;schrieben</th><th class="col-actions">Aktionen</th>
      </tr></thead>
      <tbody>${pageRows.map((r) => `
        <tr data-id="${h(r.id)}">
          <td class="col-check"><input class="form-check-input row-check" type="checkbox" ${F.selected.has(r.id) ? "checked" : ""}></td>
          <td>${h(r.nummer)}</td>
          <td>${h(r.jahr)}</td>
          <td>${h(r.ausbildungswoche)}</td>
          <td><span class="text-nowrap">${h(fmtDateLong(r.datum_start))}</span><br><span class="text-nowrap">${h(fmtDateLong(r.datum_ende))}</span>
              ${r.department_id ? `<br><span class="badge text-bg-light border">${h(depName(r.department_id))}</span>` : ""}</td>
          <td class="text-break col-text">${textPreview(r.betrieb, 30)}</td>
          <td class="text-break col-text">${textPreview(r.schule, 10)}</td>
          <td class="text-center">${icon(r.fertig)}</td>
          <td>${h(r.eingereicht_bei)}</td>
          <td class="text-center">${icon(r.unterschrieben)}</td>
          <td class="col-actions"><div class="d-grid gap-1">
            <a href="#/reports/${h(r.id)}" class="btn btn-primary btn-sm" title="Nachweis bearbeiten">Bearbeiten</a>
            <div class="btn-group btn-group-sm">
              <button class="btn btn-outline-success finish-btn" title="Nachweis abschließen"><i class="bi bi-check-circle"></i></button>
              <button class="btn btn-outline-primary" data-pdf="download" data-id="${h(r.id)}" title="PDF herunterladen (Standardmodus)"><i class="bi bi-download"></i></button>
              <button class="btn btn-outline-primary dropdown-toggle dropdown-toggle-split" data-bs-toggle="dropdown" title="Weitere PDF-Optionen"></button>
              <ul class="dropdown-menu dropdown-menu-end">${pdfMenu(`data-id="${h(r.id)}"`)}</ul>
            </div>
          </div></td>
        </tr>`).join("")}
      </tbody>
    </table></div>
    <div class="d-flex flex-wrap justify-content-between align-items-center gap-2">
      <span class="text-body-secondary small">${rows.length} Nachweis${rows.length === 1 ? "" : "e"}${rows.length !== activeReports().length ? ` (von ${activeReports().length})` : ""}</span>
      <nav><ul class="pagination mb-0">${paginationHtml(F.page, pages)}</ul></nav>
      <select class="form-select form-select-sm w-auto" id="per-page" title="Einträge pro Seite">
        ${[10, 25, 50, 100].map((n) => `<option value="${n}" ${F.per === n ? "selected" : ""}>${n} pro Seite</option>`).join("")}
      </select>
      <select class="form-select form-select-sm w-auto" id="sort-order">
        <option value="desc" ${F.sort === "desc" ? "selected" : ""}>Neueste zuerst</option>
        <option value="asc" ${F.sort === "asc" ? "selected" : ""}>Älteste zuerst</option>
      </select>
    </div>` : `<p class="text-body-secondary py-4">${activeReports().length ? "Keine Nachweise gefunden, die den Filtern entsprechen." : 'Noch keine Nachweise vorhanden. <a href="#/reports/new">Jetzt den ersten erstellen</a> oder <a href="#/settings/import">aus der alten bApp importieren</a>.'}</p>`;

    $("#per-page")?.addEventListener("change", (ev) => { F.per = Number(ev.target.value); F.page = 1; renderResults(); });
    $("#sort-order")?.addEventListener("change", (ev) => { F.sort = ev.target.value; renderResults(); });
    $("#check-all")?.addEventListener("change", (ev) => {
        pageRows.forEach((r) => (ev.target.checked ? F.selected.add(r.id) : F.selected.delete(r.id)));
        renderResults();
    });
    $$(".row-check", area).forEach((cb) => cb.addEventListener("change", () => {
        const id = cb.closest("tr").dataset.id;
        cb.checked ? F.selected.add(id) : F.selected.delete(id);
        renderBulkBar();
    }));
    renderBulkBar();
}

function paginationHtml(page, pages) {
    if (pages <= 1) return "";
    const items = [];
    const add = (p, label = p, disabled = false, active = false) =>
        items.push(`<li class="page-item ${disabled ? "disabled" : ""} ${active ? "active" : ""}"><button class="page-link" data-page="${p}">${label}</button></li>`);
    add(page - 1, "&laquo;", page === 1);
    let last = 0;
    for (let p = 1; p <= pages; p++) {
        if (p === 1 || p === pages || Math.abs(p - page) <= 2) {
            if (p - last > 1) items.push(`<li class="page-item disabled"><span class="page-link">…</span></li>`);
            add(p, p, false, p === page);
            last = p;
        }
    }
    add(page + 1, "&raquo;", page === pages);
    return items.join("");
}

function renderBulkBar() {
    const bar = $("#bulk-bar");
    if (!bar) return;
    const n = LIST.selected.size;
    bar.innerHTML = n ? `
      <div class="alert alert-primary d-flex flex-wrap align-items-center gap-2 py-2 bulk-bar">
        <strong>${n} ausgewählt</strong>
        <div class="btn-group btn-group-sm">
          <button class="btn btn-primary dropdown-toggle" data-bs-toggle="dropdown"><i class="bi bi-file-earmark-pdf"></i> Als PDF</button>
          <ul class="dropdown-menu">${pdfMenu('data-scope="selected"')}</ul>
        </div>
        <button class="btn btn-sm btn-outline-success" data-bulk="fertig"><i class="bi bi-check2"></i> Als fertig markieren</button>
        <button class="btn btn-sm btn-outline-success" data-bulk="finish"><i class="bi bi-check-circle"></i> Abschließen …</button>
        <button class="btn btn-sm btn-outline-danger" data-bulk="delete"><i class="bi bi-trash"></i> In den Papierkorb</button>
        <button class="btn btn-sm btn-link ms-auto" data-bulk="clear">Auswahl aufheben</button>
      </div>` : "";
}

async function onListClick(ev) {
    const F = LIST;
    const pageBtn = ev.target.closest("[data-page]");
    if (pageBtn) {
        F.page = Number(pageBtn.dataset.page);
        renderResults();
        return;
    }
    const pdfBtn = ev.target.closest("[data-pdf]");
    if (pdfBtn) {
        const mode = pdfBtn.dataset.mode || pdfModeDefault();
        const download = pdfBtn.dataset.pdf === "download";
        if (pdfBtn.dataset.id) return openReportPdf(pdfBtn.dataset.id, mode, download);
        const ids = pdfBtn.dataset.scope === "selected" ? [...F.selected] : filterReports().map((r) => r.id);
        if (!ids.length) return toast("Keine Nachweise zum Exportieren.", "warning");
        return postPdf("/api/pdf", { ids, mode, download }, { download });
    }
    const finishBtn = ev.target.closest(".finish-btn");
    if (finishBtn) {
        const id = finishBtn.closest("tr").dataset.id;
        return finishDialog([id]);
    }
    const bulk = ev.target.closest("[data-bulk]");
    if (bulk) {
        const ids = [...F.selected];
        try {
            switch (bulk.dataset.bulk) {
                case "clear":
                    F.selected.clear();
                    return renderResults();
                case "fertig":
                    await api("POST", "/api/reports/bulk", { ids, set: { fertig: true } });
                    toast(`${ids.length} Nachweis(e) als fertig markiert.`);
                    break;
                case "finish":
                    return finishDialog(ids);
                case "delete":
                    if (!(await confirmDialog(`${ids.length} Nachweis(e) in den Papierkorb verschieben?`, { okText: "Verschieben", okClass: "btn-danger" }))) return;
                    for (const id of ids) await api("DELETE", `/api/reports/${id}`);
                    F.selected.clear();
                    toast(`${ids.length} Nachweis(e) in den Papierkorb verschoben.`);
                    break;
            }
            await loadData();
            renderResults();
        } catch (e) {
            showError(e);
        }
    }
}

async function finishDialog(ids) {
    const choices = eingereichtChoices();
    let form;
    const r = await modal({
        title: ids.length > 1 ? `${ids.length} Nachweise abschließen` : "Nachweis abschließen",
        body: `<form>
            <p>Bitte wählen Sie aus, bei wem der Nachweis eingereicht wurde:</p>
            <select class="form-select" name="choice" aria-label="Eingereicht bei"><option value="">---------</option>
              ${choices.map((c) => `<option>${h(c)}</option>`).join("")}</select>
            <hr><p>Oder einen neuen Namen eingeben:</p>
            <input type="text" class="form-control" name="neu" aria-label="Neuer Wert">
            <p class="small text-body-secondary mt-3 mb-0">Der Nachweis wird als <em>fertig</em> und <em>unterschrieben</em> markiert.</p></form>`,
        buttons: [
            { text: "Abbrechen", value: null },
            { text: "Bestätigen", cls: "btn-primary", handler: () => ({ eingereicht_bei: form.neu.value.trim() || form.choice.value }) },
        ],
        onRender: (el) => (form = $("form", el)),
    });
    if (!r) return;
    try {
        for (const id of ids) await api("POST", `/api/reports/${id}/finish`, r);
        toast(ids.length > 1 ? `${ids.length} Nachweise abgeschlossen.` : "Nachweis abgeschlossen.");
        await loadData();
        S.view?.refresh?.();
    } catch (e) {
        showError(e);
    }
}

// =============================================================================
// View: Report edit / create
// =============================================================================

async function viewReportEdit(id, query) {
    let report;
    const isNew = !id;
    if (isNew) {
        const date = query?.get("date");
        report = await api("GET", "/api/reports/defaults" + (date ? "?date=" + encodeURIComponent(date) : ""));
    } else {
        report = (S.data.reports || []).find((r) => r.id === id);
        if (!report) {
            $("#main").innerHTML = `<div class="alert alert-warning">Der Nachweis wurde nicht gefunden (evtl. auf einem anderen Gerät endgültig gelöscht).</div><a href="#/reports">Zur Übersicht</a>`;
            return;
        }
    }
    let baseRev = report.rev;
    const trashed = !!report.deleted_at;
    const field = (name, label, type = "number", extra = "") => `
        <div class="col-6 col-md-3"><label class="form-label fw-semibold" for="r-${name}">${label}</label>
        <input type="${type}" class="form-control" id="r-${name}" name="${name}" value="${h(report[name] ?? "")}" ${type === "number" ? 'min="0"' : ""} required ${extra}>
        <div class="invalid-feedback"></div></div>`;

    $("#main").innerHTML = `
    <div class="d-flex flex-wrap justify-content-between align-items-center mb-3 gap-2">
      <h1 class="mb-0">${isNew ? "Nachweis erstellen" : `Nachweis #${h(report.nummer)} bearbeiten`}</h1>
      ${isNew ? "" : `<span class="small text-body-secondary">Zuletzt geändert: ${h(fmtDateTime(report.updated_at))}</span>`}
    </div>
    ${trashed ? `<div class="alert alert-warning d-flex align-items-center gap-3"><i class="bi bi-trash fs-4"></i><div class="flex-grow-1">Dieser Nachweis liegt im Papierkorb.</div><button class="btn btn-success" id="restore-btn">Wiederherstellen</button></div>` : ""}
    <div id="external-change"></div>
    <form id="report-form" novalidate>
      <fieldset>
        <div class="row g-3 mb-2">
          ${field("nummer", "Nummer")}
          ${field("jahr", "Jahr")}
          ${field("kalenderwoche", "Kalenderwoche")}
          ${field("ausbildungswoche", "Ausbildungswoche")}
        </div>
        <div class="row g-3 mb-2">
          ${field("datum_start", "Vom", "date")}
          ${field("datum_ende", "Bis", "date")}
          <div class="col-12 col-md-6"><label class="form-label fw-semibold" for="r-department_id">Abteilung</label>
            <div class="input-group">
              <select class="form-select" id="r-department_id" name="department_id">
                <option value="">---------</option>
                ${deps().filter((d) => !d.deleted_at || d.id === report.department_id).map((d) => `<option value="${h(d.id)}" ${d.id === report.department_id ? "selected" : ""}>${h(depName(d.id))}</option>`).join("")}
              </select>
              <button class="btn btn-outline-success" type="button" id="add-dep" title="Neue Abteilung anlegen"><i class="bi bi-plus-lg"></i></button>
            </div><div class="invalid-feedback d-block"></div></div>
        </div>
        <div class="row g-3 align-items-center mb-2">
          <div class="col-6 col-md-3"><div class="form-check form-switch">
            <input class="form-check-input" type="checkbox" role="switch" id="r-fertig" name="fertig" ${report.fertig ? "checked" : ""}>
            <label class="form-check-label" for="r-fertig">Fertig geschrieben</label></div></div>
          <div class="col-6 col-md-3"><div class="form-check form-switch">
            <input class="form-check-input" type="checkbox" role="switch" id="r-unterschrieben" name="unterschrieben" ${report.unterschrieben ? "checked" : ""}>
            <label class="form-check-label" for="r-unterschrieben">Unterschrieben?</label></div></div>
          <div class="col-12 col-md-6"><label class="form-label" for="r-eingereicht_bei">Eingereicht bei</label>
            <input class="form-control" id="r-eingereicht_bei" name="eingereicht_bei" list="eingereicht-list" maxlength="100" value="${h(report.eingereicht_bei || "")}">
            <datalist id="eingereicht-list">${eingereichtChoices().map((c) => `<option value="${h(c)}">`).join("")}</datalist></div>
        </div>
      </fieldset>
      <hr>
      <fieldset>
        <div class="mb-3"><label class="form-label fw-semibold" for="r-betrieb">Betriebliche Tätigkeiten</label>
          <textarea class="form-control autosize" id="r-betrieb" name="betrieb" rows="10">${h(report.betrieb || "")}</textarea></div>
        <div class="mb-3"><label class="form-label fw-semibold" for="r-schule">Berufsschule</label>
          <textarea class="form-control autosize" id="r-schule" name="schule" rows="6">${h(report.schule || "")}</textarea></div>
      </fieldset>
      <div class="d-flex flex-wrap gap-2 align-items-center">
        <button type="submit" class="btn btn-primary" ${trashed ? "disabled" : ""}><i class="bi bi-save"></i> Speichern</button>
        ${isNew ? `<button type="button" class="btn btn-outline-primary" id="save-new"><i class="bi bi-plus"></i> Speichern und weiteren erstellen</button>` : ""}
        <div class="btn-group">
          <button type="button" class="btn btn-info" data-preview="${h(pdfModeDefault())}" title="Vorschau der PDF-/Druckansicht"><i class="bi bi-eye"></i> Vorschau</button>
          <button type="button" class="btn btn-info dropdown-toggle dropdown-toggle-split" data-bs-toggle="dropdown"></button>
          <ul class="dropdown-menu">
            <li><button type="button" class="dropdown-item" data-preview="a4"><i class="bi bi-file-earmark-pdf"></i> Vorschau A4-Seiten</button></li>
            <li><button type="button" class="dropdown-item" data-preview="pageless"><i class="bi bi-arrows-expand"></i> Vorschau Endlos</button></li>
          </ul>
        </div>
        <a href="#/reports" class="btn btn-outline-secondary">Abbrechen</a>
        <span class="kbd-hint text-body-secondary">Strg+S speichert</span>
        ${isNew || trashed ? "" : `<button type="button" class="btn btn-outline-danger ms-auto" id="delete-btn"><i class="bi bi-trash"></i> Löschen</button>`}
      </div>
    </form>
    <div id="page-hint" class="d-none"></div>`;

    const form = $("#report-form");
    const values = () => ({
        nummer: form.nummer.value,
        jahr: form.jahr.value,
        kalenderwoche: form.kalenderwoche.value,
        ausbildungswoche: form.ausbildungswoche.value,
        datum_start: form.datum_start.value,
        datum_ende: form.datum_ende.value,
        department_id: form.department_id.value || null,
        fertig: form.fertig.checked,
        unterschrieben: form.unterschrieben.checked,
        eingereicht_bei: form.eingereicht_bei.value,
        betrieb: form.betrieb.value,
        schule: form.schule.value,
    });
    const initial = JSON.stringify(values());
    const markDirty = () => (S.dirty = JSON.stringify(values()) !== initial);

    // Autosize textareas
    const autosize = (ta) => {
        ta.style.height = "auto";
        ta.style.height = Math.max(ta.scrollHeight + 2, 140) + "px";
    };
    $$("textarea.autosize", form).forEach((ta) => {
        autosize(ta);
        ta.addEventListener("input", () => autosize(ta));
    });

    // Auto-fill dependent fields when the start date changes
    form.datum_start.addEventListener("change", () => {
        const d = parseISODate(form.datum_start.value);
        if (!d) return;
        form.jahr.value = d.getFullYear();
        form.kalenderwoche.value = isoWeek(d);
        if (profile().interval === "weekly" && (!form.datum_ende.value || form.datum_ende.value < form.datum_start.value)) {
            const fri = new Date(d);
            fri.setDate(d.getDate() + ((5 - d.getDay() + 7) % 7));
            form.datum_ende.value = toISODate(fri);
        }
        if (profile().start_date) {
            const sd = parseISODate(profile().start_date);
            form.ausbildungswoche.value = Math.max(0, Math.floor((mondayOf(d) - mondayOf(sd)) / (7 * 864e5)) + 1);
        }
    });

    // Page count hint (how many A4 pages the report will need)
    const hint = $("#page-hint");
    const updateHint = debounce(async () => {
        if (!form.betrieb.value.trim() && !form.schule.value.trim()) return hint.classList.add("d-none");
        try {
            const r = await api("POST", "/api/pdf/pages", { report: { ...values(), id: report.id } });
            hint.classList.remove("d-none");
            hint.classList.toggle("warn", r.pages > 1);
            hint.textContent = `A4: ${r.pages} Seite${r.pages === 1 ? "" : "n"}`;
            hint.title = r.pages > 1 ? "Der Nachweis passt nicht auf eine A4-Seite. Im A4-Modus wird er sauber auf mehrere Seiten verteilt." : "Der Nachweis passt auf eine A4-Seite.";
        } catch (e) { /* ignore */ }
    }, 700);
    form.addEventListener("input", () => {
        markDirty();
        updateHint();
    });
    form.addEventListener("change", markDirty);
    updateHint();

    const showErrors = (errors = {}) => {
        $$(".is-invalid", form).forEach((el) => el.classList.remove("is-invalid"));
        for (const [name, msg] of Object.entries(errors)) {
            const input = form.elements[name];
            if (!input) continue;
            input.classList.add("is-invalid");
            const fb = input.closest("div[class*=col]")?.querySelector(".invalid-feedback");
            if (fb) fb.textContent = msg;
        }
        const first = $(".is-invalid", form);
        if (first) first.focus();
    };

    const save = async ({ force = false, andNew = false } = {}) => {
        const body = { ...values(), base_rev: baseRev, force };
        try {
            const saved = isNew ? await api("POST", "/api/reports", body) : await api("PUT", `/api/reports/${report.id}`, body);
            S.dirty = false;
            await loadData();
            toast(`Nachweis ${isNew ? "erfolgreich erstellt" : "erfolgreich bearbeitet"}.`);
            if (andNew) navigate("#/reports/new");
            else if (isNew) navigate(`#/reports/${saved.id}`);
            else {
                baseRev = saved.rev;
                navigate("#/reports");
            }
        } catch (e) {
            if (e.data?.error === "validation") {
                showErrors(e.data.errors);
                toast(e.data.message, "danger");
            } else if (e.data?.error === "conflict") {
                const choice = await modal({
                    title: "Konflikt beim Speichern",
                    body: `<p>Dieser Nachweis wurde inzwischen auf einem anderen Gerät geändert
                      (${h(fmtDateTime(e.data.current.updated_at))}).</p>
                      <p class="mb-0">Möchtest du deine Version speichern (die andere Änderung wird überschrieben) oder die andere Version laden (deine Änderungen gehen verloren)?</p>`,
                    buttons: [
                        { text: "Abbrechen", value: null },
                        { text: "Andere Version laden", cls: "btn-outline-primary", value: "reload" },
                        { text: "Meine Version speichern", cls: "btn-danger", value: "force" },
                    ],
                });
                if (choice === "force") save({ force: true, andNew });
                else if (choice === "reload") {
                    S.dirty = false;
                    await loadData();
                    viewReportEdit(report.id);
                }
            } else showError(e);
        }
    };

    form.addEventListener("submit", (ev) => {
        ev.preventDefault();
        save();
    });
    $("#save-new")?.addEventListener("click", () => save({ andNew: true }));
    $$("[data-preview]").forEach((btn) =>
        btn.addEventListener("click", () => postPdf("/api/pdf/preview", { report: { ...values(), id: report.id || "preview" }, mode: btn.dataset.preview }))
    );
    $("#add-dep").addEventListener("click", async () => {
        const name = await promptDialog("Neue Abteilung", { label: "Abteilungsname", okText: "Anlegen" });
        if (!name) return;
        try {
            const dep = await api("POST", "/api/departments", { name });
            await loadData();
            const sel = form.department_id;
            const opt = new Option(dep.name, dep.id, true, true);
            sel.add(opt);
            markDirty();
            toast("Abteilung angelegt.");
        } catch (e) {
            showError(e.data?.errors?.name ? new Error(e.data.errors.name) : e);
        }
    });
    $("#delete-btn")?.addEventListener("click", async () => {
        if (!(await confirmDialog(`Nachweis #${h(report.nummer)} in den Papierkorb verschieben?`, { okText: "Löschen", okClass: "btn-danger" }))) return;
        try {
            await api("DELETE", `/api/reports/${report.id}`);
            S.dirty = false;
            await loadData();
            toast(`Nachweis '#${report.nummer}' erfolgreich gelöscht.`);
            navigate("#/reports");
        } catch (e) {
            showError(e);
        }
    });
    $("#restore-btn")?.addEventListener("click", async () => {
        try {
            await api("POST", `/api/reports/${report.id}/restore`);
            await loadData();
            toast("Nachweis wiederhergestellt!");
            viewReportEdit(report.id);
        } catch (e) {
            showError(e);
        }
    });
    form.addEventListener("keydown", (ev) => {
        if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
            ev.preventDefault();
            save();
        }
    });

    const onExternalChange = () => {
        if (isNew) return;
        const fresh = (S.data.reports || []).find((r) => r.id === report.id);
        if (!fresh) {
            $("#external-change").innerHTML = `<div class="alert alert-danger">Dieser Nachweis wurde auf einem anderen Gerät endgültig gelöscht.</div>`;
        } else if (fresh.rev !== baseRev) {
            $("#external-change").innerHTML = `<div class="alert alert-warning d-flex align-items-center gap-3"><i class="bi bi-arrow-repeat fs-4"></i>
              <div class="flex-grow-1">Dieser Nachweis wurde gerade auf einem anderen Gerät geändert.</div>
              <button class="btn btn-sm btn-warning" id="reload-report">Neu laden${S.dirty ? " (eigene Änderungen verwerfen)" : ""}</button></div>`;
            $("#reload-report").addEventListener("click", () => {
                S.dirty = false;
                viewReportEdit(report.id);
            });
        }
    };
    S.view = {
        name: "edit",
        onExternalChange,
        refresh: () => {
            // No local changes: just reload the form when the record changed elsewhere.
            const fresh = (S.data.reports || []).find((r) => r.id === report.id);
            if (!isNew && (!fresh || fresh.rev !== baseRev)) {
                if (fresh) viewReportEdit(report.id);
                else onExternalChange();
            }
        },
    };
    if (!isNew) form.betrieb.focus();
}

function mondayOf(d) {
    const m = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    m.setDate(m.getDate() - ((m.getDay() + 6) % 7));
    return m;
}

function isoWeek(d) {
    const t = new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()));
    const day = t.getUTCDay() || 7;
    t.setUTCDate(t.getUTCDate() + 4 - day);
    const yearStart = new Date(Date.UTC(t.getUTCFullYear(), 0, 1));
    return Math.ceil(((t - yearStart) / 864e5 + 1) / 7);
}

// =============================================================================
// View: Departments
// =============================================================================

async function viewDepartments() {
    const list = activeDeps();
    const counts = {};
    activeReports().forEach((r) => r.department_id && (counts[r.department_id] = (counts[r.department_id] || 0) + 1));
    $("#main").innerHTML = `
    <div class="d-flex justify-content-between align-items-center mb-3">
      <h1 class="mb-0">Meine Abteilungen</h1>
      <button class="btn btn-success" id="dep-add"><i class="bi bi-plus-lg"></i> Abteilung hinzufügen</button>
    </div>
    ${list.length ? `
    <table class="table table-striped table-hover align-middle">
      <thead><tr><th>Abteilungsname</th><th>Nachweise</th><th class="col-actions">Aktionen</th></tr></thead>
      <tbody>${list.map((d) => `
        <tr data-id="${h(d.id)}"><td>${h(d.name)}</td>
          <td><a href="#/reports" class="dep-filter">${counts[d.id] || 0}</a></td>
          <td class="col-actions"><div class="d-flex gap-1">
            <button class="btn btn-primary btn-sm dep-edit">Bearbeiten</button>
            <button class="btn btn-outline-danger btn-sm dep-delete" title="In den Papierkorb"><i class="bi bi-trash"></i></button></div></td></tr>`).join("")}
      </tbody></table>` : `<p class="text-body-secondary">Noch keine Abteilungen angelegt.</p>`}`;

    $("#dep-add").addEventListener("click", async () => {
        const name = await promptDialog("Abteilung erstellen", { label: "Abteilungsname", okText: "Anlegen" });
        if (!name) return;
        try {
            await api("POST", "/api/departments", { name });
            await loadData();
            toast("Abteilung erfolgreich erstellt.");
            viewDepartments();
        } catch (e) {
            showError(e.data?.errors?.name ? new Error(e.data.errors.name) : e);
        }
    });
    $$("tr[data-id]").forEach((tr) => {
        const dep = list.find((d) => d.id === tr.dataset.id);
        $(".dep-edit", tr).addEventListener("click", async () => {
            const name = await promptDialog("Abteilung bearbeiten", { label: "Abteilungsname", value: dep.name, okText: "Speichern" });
            if (!name) return;
            try {
                await api("PUT", `/api/departments/${dep.id}`, { name, base_rev: dep.rev });
                await loadData();
                toast("Abteilung erfolgreich bearbeitet.");
                viewDepartments();
            } catch (e) {
                showError(e.data?.errors?.name ? new Error(e.data.errors.name) : e);
            }
        });
        $(".dep-delete", tr).addEventListener("click", async () => {
            if (!(await confirmDialog(`Abteilung '${h(dep.name)}' in den Papierkorb verschieben?`, { okText: "Löschen", okClass: "btn-danger" }))) return;
            await api("DELETE", `/api/departments/${dep.id}`);
            await loadData();
            toast(`Abteilung '${dep.name}' erfolgreich gelöscht.`);
            viewDepartments();
        });
        $(".dep-filter", tr).addEventListener("click", () => {
            Object.assign(LIST, { dep: dep.id, page: 1, advanced: true });
        });
    });
    S.view = { name: "departments", refresh: () => viewDepartments() };
}

// =============================================================================
// View: Trash
// =============================================================================

async function viewTrash() {
    const reports = (S.data.reports || []).filter((r) => r.deleted_at).sort((a, b) => b.deleted_at.localeCompare(a.deleted_at));
    const departments = (S.data.departments || []).filter((d) => d.deleted_at);
    const total = reports.length + departments.length;
    const card = (coll, rec, title, info) => `
      <div class="card mb-3" data-coll="${coll}" data-id="${h(rec.id)}"><div class="card-body">
        <div class="d-flex flex-wrap justify-content-between gap-2">
          <h5 class="card-title my-auto">${h(title)}</h5>
          <div>
            ${coll === "reports" ? `<a href="#/reports/${h(rec.id)}" class="btn btn-outline-primary">Anzeigen</a>` : ""}
            <button class="btn btn-outline-success restore-btn">Wiederherstellen</button>
            <button class="btn btn-danger delete-btn ms-md-5">Löschen</button>
          </div>
        </div>
        ${info.map(([k, v]) => `<div><strong>${h(k)}:</strong> ${h(v)}</div>`).join("")}
        <div class="small text-body-secondary">Gelöscht am ${h(fmtDateTime(rec.deleted_at))}</div>
      </div></div>`;
    $("#main").innerHTML = `
    <div class="d-flex justify-content-between">
      <h1>Papierkorb</h1>
      ${total ? `<button class="btn btn-outline-danger m-2" id="empty-trash">Papierkorb leeren</button>` : ""}
    </div>
    ${total ? `
      ${reports.length ? `<div class="p-2"><h2>Nachweise: <span>${reports.length}</span></h2>
        ${reports.map((r) => card("reports", r, `Nachweis #${r.nummer}`, [
            ["Nummer", r.nummer],
            ["Datum", r.datum_ende && r.datum_ende !== r.datum_start ? `${fmtDateLong(r.datum_start)} - ${fmtDateLong(r.datum_ende)}` : fmtDateLong(r.datum_start)],
            ["Aktivität", truncateWords(r.betrieb, 10)],
            ["Unterschrieben", r.unterschrieben ? "✅" : "❌"],
        ])).join("")}</div>` : ""}
      ${departments.length ? `<div class="p-2"><h2>Abteilungen: <span>${departments.length}</span></h2>
        ${departments.map((d) => card("departments", d, d.name, [])).join("")}</div>` : ""}
    ` : `<p class="p-2">Der Papierkorb ist leer.</p>`}`;

    $("#empty-trash")?.addEventListener("click", async () => {
        if (!(await confirmDialog("Alle Einträge im Papierkorb endgültig löschen? Das kann nicht rückgängig gemacht werden.", { okText: "Endgültig löschen", okClass: "btn-danger" }))) return;
        await api("POST", "/api/trash/empty");
        await loadData();
        toast("Papierkorb geleert!");
        navigate("#/reports");
    });
    $$(".card[data-id]").forEach((c) => {
        const { coll, id } = c.dataset;
        $(".restore-btn", c).addEventListener("click", async () => {
            try {
                await api("POST", `/api/${coll}/${id}/restore`);
                await loadData();
                toast("Wiederhergestellt!");
                viewTrash();
            } catch (e) {
                showError(e);
            }
        });
        $(".delete-btn", c).addEventListener("click", async () => {
            if (!(await confirmDialog("Diesen Eintrag endgültig löschen?", { okText: "Endgültig löschen", okClass: "btn-danger" }))) return;
            try {
                await api("DELETE", `/api/${coll}/${id}/hard`);
                await loadData();
                viewTrash();
            } catch (e) {
                showError(e);
            }
        });
    });
    S.view = { name: "trash", refresh: () => viewTrash() };
}

// =============================================================================
// View: Settings (profile, file & sync, import)
// =============================================================================

async function viewSettings(tab) {
    const welcome = parseHash().query.get("welcome");
    $("#main").innerHTML = `
    <h1>Einstellungen</h1>
    ${welcome ? `<div class="alert alert-success"><i class="bi bi-stars"></i> Die neue Datei ist angelegt. Trage jetzt deine Daten ein –
      oder <a href="#/settings/import">übernimm sie aus der alten bApp</a>.</div>` : ""}
    <ul class="nav nav-tabs mb-3">
      <li class="nav-item"><a class="nav-link ${tab === "profile" ? "active" : ""}" href="#/settings"><i class="bi bi-person"></i> Profil</a></li>
      <li class="nav-item"><a class="nav-link ${tab === "file" ? "active" : ""}" href="#/settings/file"><i class="bi bi-arrow-repeat"></i> Datei &amp; Synchronisation</a></li>
      <li class="nav-item"><a class="nav-link ${tab === "import" ? "active" : ""}" href="#/settings/import"><i class="bi bi-box-arrow-in-down"></i> Import aus alter bApp</a></li>
    </ul>
    <div id="settings-body"></div>`;
    if (tab === "file") return settingsFile();
    if (tab === "import") return settingsImport();
    return settingsProfile();
}

const SIG_CONTROLS = [
    { name: "signature_scale", label: "Größe", unit: "%", min: 10, max: 400, step: 5, def: 100 },
    { name: "signature_rotation", label: "Drehung", unit: "°", min: -180, max: 180, step: 1, def: 0 },
    { name: "signature_offset_x", label: "Nach rechts", unit: "mm", min: -60, max: 60, step: 0.5, def: 0 },
    { name: "signature_offset_y", label: "Nach oben", unit: "mm", min: -30, max: 30, step: 0.5, def: 0 },
];

function settingsProfile() {
    const p = profile();
    const body = $("#settings-body");
    body.innerHTML = `
    <form id="profile-form" class="row g-3" style="max-width: 900px">
      <div class="col-md-6"><label class="form-label" for="p-first">Vorname</label><input class="form-control" id="p-first" name="first_name" value="${h(p.first_name)}"></div>
      <div class="col-md-6"><label class="form-label" for="p-last">Nachname</label><input class="form-control" id="p-last" name="last_name" value="${h(p.last_name)}"></div>
      <div class="col-md-6"><label class="form-label" for="p-start">Startdatum</label><input type="date" class="form-control" id="p-start" name="start_date" value="${h(p.start_date || "")}">
        <div class="form-text">Startdatum der Ausbildung. Wird benötigt für die Errechnung von Datumsangaben der Nachweise.</div></div>
      <div class="col-md-6"><label class="form-label" for="p-interval">Nachweis-Intervall</label>
        <select class="form-select" id="p-interval" name="interval">${Object.entries(INTERVALS).map(([k, v]) => `<option value="${k}" ${p.interval === k ? "selected" : ""}>${v}</option>`).join("")}</select>
        <div class="form-text">Intervall, wie häufig Nachweise erstellt werden sollten.</div></div>
      <div class="col-md-6"><label class="form-label" for="p-pdf">Standard-PDF-Modus</label>
        <select class="form-select" id="p-pdf" name="pdf_mode">${Object.entries(PDF_MODES).map(([k, v]) => `<option value="${k}" ${p.pdf_mode === k ? "selected" : ""}>${v}</option>`).join("")}</select>
        <div class="form-text"><strong>A4-Seiten:</strong> sauber auf A4 umgebrochen, mit Kopf-/Fußzeile auf Folgeseiten. <strong>Endlos:</strong> eine durchgehende Seite pro Nachweis, so lang wie nötig.</div></div>
      <div class="col-12"><hr><h5>Unterschrift</h5></div>
      <div class="col-md-6">
        <label class="form-label">Signatur</label>
        <div class="d-flex align-items-center gap-3 mb-2">
          ${p.signature ? `<img src="${h(p.signature)}" class="signature-preview" alt="Signatur">` : `<span class="text-body-secondary small">Keine Signatur hinterlegt.</span>`}
          ${p.signature ? `<button type="button" class="btn btn-sm btn-outline-danger" id="sig-remove">Entfernen</button>` : ""}
        </div>
        <input type="file" class="form-control" id="sig-file" accept="image/png,image/jpeg,image/gif,image/webp">
        <div class="form-text">Bild deiner Unterschrift (am besten PNG mit transparentem Hintergrund).</div>
      </div>
      <div class="col-md-6">
        <label class="form-label" for="p-place">Ort (Unterschrift)</label><input class="form-control" id="p-place" name="signature_place" value="${h(p.signature_place)}">
        <div class="form-text">Der bei der Unterschrift einzufügende Ort.</div>
        <div class="form-check form-switch mt-3">
          <input class="form-check-input" type="checkbox" role="switch" id="p-apply" name="apply_signature" ${p.apply_signature ? "checked" : ""}>
          <label class="form-check-label" for="p-apply">Automatisch Signatur einfügen</label>
          <div class="form-text">Ob die Signatur automatisch eingefügt werden soll (Vorschau/Download).</div>
        </div>
      </div>
      ${p.signature ? `
      <div class="col-12"><h6 class="mt-2">Position der Signatur im PDF</h6></div>
      <div class="col-lg-6">
        ${SIG_CONTROLS.map((c) => `
        <div class="row g-2 align-items-center mb-2">
          <label class="col-4 col-form-label col-form-label-sm" for="p-${c.name}">${c.label}</label>
          <div class="col-5"><input type="range" class="form-range sig-ctl" data-name="${c.name}" min="${c.min}" max="${c.max}" step="${c.step}" value="${h(p[c.name] ?? c.def)}"></div>
          <div class="col-3"><div class="input-group input-group-sm">
            <input type="number" class="form-control sig-ctl" id="p-${c.name}" name="${c.name}" data-name="${c.name}" min="${c.min}" max="${c.max}" step="${c.step}" value="${h(p[c.name] ?? c.def)}">
            <span class="input-group-text">${c.unit}</span></div></div>
        </div>`).join("")}
        <div class="d-flex gap-2 mt-2">
          <button type="button" class="btn btn-sm btn-outline-secondary" id="sig-reset"><i class="bi bi-arrow-counterclockwise"></i> Zurücksetzen</button>
          <button type="button" class="btn btn-sm btn-info" id="sig-pdf"><i class="bi bi-eye"></i> PDF-Vorschau</button>
        </div>
        <div class="form-text">Die Vorschau rechts entspricht ungefähr dem Unterschriftenfeld im PDF; die PDF-Vorschau zeigt das exakte Ergebnis (auch ungespeichert).</div>
      </div>
      <div class="col-lg-6">
        <div class="sig-cell-preview">
          <div class="sig-cell-top">
            <img id="sig-live" src="${h(p.signature)}" alt="Signatur">
            <div class="sig-cell-date">${h(p.signature_place ? p.signature_place + ", " : "")}${h(new Date().toLocaleDateString("de-DE", { weekday: "short", day: "2-digit", month: "2-digit", year: "numeric" }))}</div>
          </div>
          <div class="sig-cell-label"><strong><em>Auszubildender</em></strong><br><small>Unterschrift und Datum</small></div>
        </div>
      </div>` : ""}
      <div class="col-12"><button class="btn btn-primary" type="submit">Aktualisieren</button></div>
    </form>`;
    const form = $("#profile-form");

    // Signature placement: keep range + number in sync and update the live preview
    const sigValues = () => Object.fromEntries(SIG_CONTROLS.map((c) => [c.name, Number(form.elements[c.name]?.value ?? c.def)]));
    const updateSigPreview = () => {
        const img = $("#sig-live");
        if (!img || !img.naturalWidth) return;
        const v = sigValues();
        // Fit into the same box as the PDF (75 x 13 mm), then transform around the centre
        const fit = Math.min(75 / img.naturalWidth, 13 / img.naturalHeight);
        img.style.width = img.naturalWidth * fit + "mm";
        img.style.height = img.naturalHeight * fit + "mm";
        img.style.transform = `translate(${v.signature_offset_x}mm, ${-v.signature_offset_y}mm) rotate(${v.signature_rotation}deg) scale(${v.signature_scale / 100})`;
    };
    $$(".sig-ctl", form).forEach((el) =>
        el.addEventListener("input", () => {
            $$(`.sig-ctl[data-name="${el.dataset.name}"]`, form).forEach((o) => o !== el && (o.value = el.value));
            updateSigPreview();
        })
    );
    $("#sig-live")?.addEventListener("load", updateSigPreview);
    updateSigPreview();
    $("#sig-reset")?.addEventListener("click", () => {
        SIG_CONTROLS.forEach((c) => $$(`.sig-ctl[data-name="${c.name}"]`, form).forEach((o) => (o.value = c.def)));
        updateSigPreview();
    });
    $("#sig-pdf")?.addEventListener("click", () => {
        const sample = activeReports().slice().sort((a, b) => b.datum_start.localeCompare(a.datum_start))[0] || {
            nummer: 1, jahr: new Date().getFullYear(), kalenderwoche: 1, ausbildungswoche: 1,
            datum_start: toISODate(new Date()), datum_ende: toISODate(new Date()), betrieb: "Beispieltext", schule: "",
        };
        postPdf("/api/pdf/preview", {
            report: sample,
            mode: "a4",
            profile: { ...sigValues(), apply_signature: true, signature_place: form.signature_place.value },
        });
    });
    form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        try {
            await api("PUT", "/api/profile", {
                first_name: form.first_name.value,
                last_name: form.last_name.value,
                start_date: form.start_date.value || null,
                interval: form.interval.value,
                pdf_mode: form.pdf_mode.value,
                signature_place: form.signature_place.value,
                apply_signature: form.apply_signature.checked,
                ...(form.elements.signature_scale ? sigValues() : {}),
            });
            await loadData();
            toast("Profil gespeichert.");
        } catch (e) {
            showError(e);
        }
    });
    $("#sig-file").addEventListener("change", async (ev) => {
        const file = ev.target.files[0];
        if (!file) return;
        const fd = new FormData();
        fd.append("file", file);
        try {
            await api("POST", "/api/profile/signature", fd);
            await loadData();
            toast("Signatur gespeichert.");
            settingsProfile();
        } catch (e) {
            showError(e);
        }
    });
    $("#sig-remove")?.addEventListener("click", async () => {
        await api("DELETE", "/api/profile/signature");
        await loadData();
        settingsProfile();
    });
    S.view = { name: "settings", refresh: null, onExternalChange: null };
}

async function settingsFile() {
    const st = S.status;
    const body = $("#settings-body");
    const copies = st.conflict_copies || [];
    body.innerHTML = `
    <div style="max-width: 900px">
      <div class="card mb-4"><div class="card-body">
        <h5 class="card-title">Aktuelle Datei</h5>
        <p class="fs-path mb-1">${h(st.file)}</p>
        <p class="small text-body-secondary mb-3">Revision ${h(st.revision)} · zuletzt geändert ${h(fmtDateTime(st.updated_at))}${st.last_writer ? ` von <strong>${h(st.last_writer)}</strong>` : ""} · dieses Gerät: ${h(st.client)}</p>
        <button class="btn btn-outline-primary" id="switch-file-2"><i class="bi bi-folder2-open"></i> Andere Datei öffnen / neue anlegen</button>
      </div></div>
      <div class="card mb-4"><div class="card-body">
        <h5 class="card-title">Mehrere Geräte synchronisieren</h5>
        <p class="mb-2">Öffne auf jedem Gerät <strong>dieselbe Datei</strong> – z.&nbsp;B. auf einem Netzlaufwerk oder in einem synchronisierten Ordner
          (Nextcloud, OneDrive, Dropbox, Syncthing …). Jede Änderung wird sofort in die Datei geschrieben; die anderen Geräte
          übernehmen Änderungen automatisch innerhalb weniger Sekunden.</p>
        <ul class="small text-body-secondary mb-0">
          <li>Gleichzeitige Änderungen an <em>verschiedenen</em> Nachweisen werden zusammengeführt.</li>
          <li>Wird <em>derselbe</em> Nachweis auf zwei Geräten bearbeitet, fragt die App beim Speichern nach, welche Version gelten soll.</li>
          <li>Legt ein Sync-Dienst eine Konfliktkopie an, kann sie unten zusammengeführt werden.</li>
          <li>Vor der ersten Änderung des Tages wird lokal eine Sicherung der Datei angelegt.</li>
        </ul>
      </div></div>
      <div class="card mb-4"><div class="card-body">
        <h5 class="card-title">Andere Berichtsheft-Datei zusammenführen</h5>
        ${copies.length ? `<div class="alert alert-warning"><p class="mb-2">Gefundene Konfliktkopien:</p>
          <ul class="list-unstyled mb-0">${copies.map((c) => `<li class="d-flex align-items-center gap-2 mb-1"><code class="flex-grow-1">${h(c.name)}</code>
            <button class="btn btn-sm btn-warning merge-copy" data-path="${h(c.path)}">Zusammenführen &amp; Kopie löschen</button></li>`).join("")}</ul></div>` : ""}
        <p class="small text-body-secondary">Übernimmt Nachweise, Abteilungen und Profil aus einer anderen Datei dieser App. Bei gleichen Einträgen gewinnt die zuletzt geänderte Version.</p>
        <div class="input-group" style="max-width: 700px">
          <input class="form-control" id="merge-path" placeholder="Pfad zur anderen Datei">
          <button class="btn btn-outline-secondary" id="merge-browse"><i class="bi bi-three-dots"></i></button>
          <button class="btn btn-primary" id="merge-run">Zusammenführen</button>
        </div>
      </div></div>
    </div>`;
    $("#switch-file-2").addEventListener("click", switchFile);
    const merge = async (path, deleteAfter) => {
        try {
            const r = await api("POST", "/api/merge", { path, delete_after: deleteAfter });
            await loadData();
            S.status = await api("GET", "/api/status");
            updateChrome();
            toast(`Zusammengeführt: ${r.added} neu, ${r.updated} aktualisiert, ${r.removed} entfernt${r.profile ? ", Profil übernommen" : ""}.`);
            settingsFile();
        } catch (e) {
            showError(e);
        }
    };
    $$(".merge-copy").forEach((b) => b.addEventListener("click", () => merge(b.dataset.path, true)));
    $("#merge-browse").addEventListener("click", async () => {
        const p = await fileBrowser({ mode: "file", start: st.file, title: "Andere Berichtsheft-Datei wählen", ext: [".json"] });
        if (p) $("#merge-path").value = p;
    });
    $("#merge-run").addEventListener("click", () => {
        const p = $("#merge-path").value.trim();
        if (p) merge(p, false);
    });
    S.view = { name: "settings-file", refresh: null };
}

async function settingsImport() {
    const body = $("#settings-body");
    const info = await api("GET", "/api/setup/info");
    body.innerHTML = `
    <div style="max-width: 900px">
      <p>Übernimmt Nachweise, Abteilungen und Profildaten aus der alten (Django-)bApp in die aktuell geöffnete Datei.
        Unterstützt werden die <strong>Datenbankdatei</strong> der alten App (<code>db/db.sqlite3</code>) sowie ein
        <strong>JSON-Backup</strong> (<code>manage.py dumpdata</code>, z.&nbsp;B. <code>backup.json</code>).
        Ein erneuter Import erzeugt keine Duplikate.</p>
      <div class="card mb-3"><div class="card-body">
        <h5 class="card-title">1. Datei auswählen</h5>
        <div class="input-group mb-2">
          <input class="form-control" id="imp-path" placeholder="Pfad zu db.sqlite3 oder backup.json">
          <button class="btn btn-outline-secondary" id="imp-browse" title="Durchsuchen"><i class="bi bi-three-dots"></i></button>
          ${info.native_dialog ? `<button class="btn btn-outline-secondary" id="imp-native" title="Systemdialog"><i class="bi bi-window"></i></button>` : ""}
          <button class="btn btn-primary" id="imp-inspect">Datei lesen</button>
        </div>
        <div class="small text-body-secondary">… oder hochladen: <input type="file" id="imp-upload" class="form-control form-control-sm d-inline-block w-auto" accept=".sqlite3,.sqlite,.db,.json"></div>
        <div class="form-text">Tipp: Wird die Datenbank direkt ausgewählt, wird auch die Signatur aus dem <code>media</code>-Ordner der alten App gefunden.</div>
      </div></div>
      <div id="imp-step2"></div>
    </div>`;
    const showUsers = (r) => {
        const step = $("#imp-step2");
        step.innerHTML = `
        <div class="card"><div class="card-body">
          <h5 class="card-title">2. Benutzer wählen</h5>
          <p class="small text-body-secondary">Gefunden: ${r.kind === "sqlite" ? "SQLite-Datenbank" : "JSON-Dump"} mit ${r.users.length} Benutzer(n).</p>
          <div class="list-group mb-3">${r.users.map((u, i) => `
            <label class="list-group-item d-flex gap-3">
              <input class="form-check-input flex-shrink-0" type="radio" name="imp-user" value="${h(u.id)}" ${i === 0 ? "checked" : ""}>
              <span><strong>${h(u.username)}</strong> ${u.name ? `(${h(u.name)})` : ""}<br>
              <small class="text-body-secondary">${u.reports} Nachweise${u.reports_deleted ? `, ${u.reports_deleted} im Papierkorb` : ""}, ${u.departments} Abteilungen${u.has_signature ? ", Signatur" : ""}</small></span>
            </label>`).join("")}</div>
          <div class="form-check"><input class="form-check-input" type="checkbox" id="imp-profile" checked>
            <label class="form-check-label" for="imp-profile">Profil übernehmen (Name, Ausbildungsbeginn, Intervall, Signatur)</label></div>
          <div class="form-check mb-3"><input class="form-check-input" type="checkbox" id="imp-deleted" checked>
            <label class="form-check-label" for="imp-deleted">Einträge aus dem Papierkorb übernehmen (landen wieder im Papierkorb)</label></div>
          <button class="btn btn-success" id="imp-run"><i class="bi bi-box-arrow-in-down"></i> Importieren</button>
          <div id="imp-result" class="mt-3"></div>
        </div></div>`;
        $("#imp-run").addEventListener("click", async () => {
            const btn = $("#imp-run");
            btn.disabled = true;
            try {
                const stats = await api("POST", "/api/import/run", {
                    token: r.token,
                    user_id: $("input[name=imp-user]:checked").value,
                    import_profile: $("#imp-profile").checked,
                    include_deleted: $("#imp-deleted").checked,
                });
                await loadData();
                $("#imp-result").innerHTML = `<div class="alert alert-success mb-0">
                  <strong>Import abgeschlossen.</strong><br>
                  ${stats.reports} Nachweise importiert${stats.reports_skipped ? `, ${stats.reports_skipped} bereits vorhanden (übersprungen)` : ""}.<br>
                  ${stats.departments} Abteilungen angelegt${stats.departments_reused ? `, ${stats.departments_reused} vorhandene zugeordnet` : ""}.<br>
                  ${stats.profile ? "Profil übernommen." : ""} ${stats.signature ? "Signatur übernommen." : ""}
                  ${stats.signature_missing ? `<br><span class="text-warning-emphasis">Die Signatur-Datei wurde nicht gefunden – bitte im Profil erneut hochladen.</span>` : ""}
                  <div class="mt-2"><a href="#/reports" class="btn btn-sm btn-success">Zu den Nachweisen</a></div></div>`;
                toast("Import abgeschlossen.");
            } catch (e) {
                btn.disabled = false;
                showError(e);
            }
        });
    };
    const inspect = async (payload) => {
        try {
            showUsers(await api("POST", "/api/import/inspect", payload));
        } catch (e) {
            $("#imp-step2").innerHTML = "";
            showError(e);
        }
    };
    $("#imp-inspect").addEventListener("click", () => {
        const p = $("#imp-path").value.trim();
        if (p) inspect({ path: p });
    });
    $("#imp-browse").addEventListener("click", async () => {
        const p = await fileBrowser({ mode: "file", start: $("#imp-path").value, title: "Daten der alten bApp wählen", ext: [".sqlite3", ".sqlite", ".db", ".json"] });
        if (p) {
            $("#imp-path").value = p;
            inspect({ path: p });
        }
    });
    $("#imp-native")?.addEventListener("click", async () => {
        const p = await nativeDialog("legacy", $("#imp-path").value);
        if (p) {
            $("#imp-path").value = p;
            inspect({ path: p });
        }
    });
    $("#imp-upload").addEventListener("change", (ev) => {
        const f = ev.target.files[0];
        if (!f) return;
        const fd = new FormData();
        fd.append("file", f);
        inspect(fd);
    });
    S.view = { name: "settings-import", refresh: null };
}

async function switchFile() {
    if (!(await confirmDialog("Die aktuelle Datei schließen und eine andere öffnen oder neu anlegen?", { okText: "Weiter" }))) return;
    await api("POST", "/api/setup/close");
    S.status = { file: null };
    S.data = null;
    updateChrome();
    navigate("#/setup");
}

// =============================================================================
// Boot
// =============================================================================

$("#switch-file").addEventListener("click", switchFile);
$("#quit-app").addEventListener("click", async () => {
    if (S.dirty && !(await confirmDialog("Es gibt ungespeicherte Änderungen. Trotzdem beenden?", { okText: "Beenden", okClass: "btn-danger" }))) return;
    if (!S.dirty && !(await confirmDialog("Die Anwendung (lokaler Server) beenden?", { okText: "Beenden", okClass: "btn-danger" }))) return;
    S.dirty = false;
    try {
        await api("POST", "/api/shutdown");
    } catch (e) { /* ignore */ }
    clearInterval(pollTimer);
    document.body.innerHTML = `<div class="container py-5 text-center"><h1>bApp wurde beendet.</h1><p>Dieses Fenster kann geschlossen werden.</p></div>`;
});

let pollTimer = null;

(async function boot() {
    try {
        S.status = await api("GET", "/api/status");
        if (S.status.file && !S.status.unavailable) await loadData();
    } catch (e) {
        showError(e);
    }
    updateChrome();
    await route();
    pollTimer = setInterval(pollStatus, 3000);
})();
