/* TSun Controller — dashboard app (vanilla JS, no build step) */
(() => {
  "use strict";

  // ------------------------------------------------------------ state
  const BASE_URL = (window.TSUN && window.TSUN.baseUrl) || location.origin;
  const UID_RE = /^\d{5,15}$/;
  let currentView = "dashboard";
  const expandedJobs = new Set();
  const hist = { page: 1, size: 25, total: 0, rows: [] };
  let logsAuto = true;
  const pendingMutations = new Set();
  const loadingViews = new Set();
  const queuedViews = new Set();
  const loadedViews = new Set();
  const viewErrors = new Map();
  let lastStatus = null;
  let statusPending = false;
  let drawerOpen = false;
  let overlayReturnFocus = null;
  const mobileNav = window.matchMedia("(max-width: 900px)");

  const $ = (id) => document.getElementById(id);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
  const fmt = (n) => Number(n || 0).toLocaleString();
  const vibrate = (p) => { if (navigator.vibrate) navigator.vibrate(p); };
  const icon = (name) => {
    const paths = {
      clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
      play: '<path d="m8 5 11 7-11 7z"/>',
      pause: '<path d="M8 5v14M16 5v14"/>',
      refresh: '<path d="M20 7v5h-5M4 17v-5h5M6 7a7 7 0 0 1 12-1l2 3M4 15l2 3a7 7 0 0 0 12-1"/>',
      trash: '<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7"/>',
      heart: '<path d="M12 20.5C6.7 17 3 13.7 3 10.4 3 7.9 5 6.2 7.3 6.2c1.8 0 3.3.9 4 2.2h1.4c.7-1.3 2.2-2.2 4-2.2 2.3 0 4.3 1.7 4.3 4.2 0 3.3-3.7 6.6-9 10.1z"/>',
      calendar: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M8 3v4M16 3v4M3 11h18"/>',
      edit: '<path d="M4 20h4L19 9a2.1 2.1 0 0 0-3-3L5 17z"/><path d="M13.5 6.5l3 3"/>',
      logs: '<path d="M8 6h13M8 12h13M8 18h13"/><path d="M3.5 6h.01M3.5 12h.01M3.5 18h.01"/>',
    };
    return `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name]}</svg>`;
  };
  const scrollBehavior = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth";

  // ------------------------------------------------------- player identity
  // Same-origin proxy avoids browser/ad-blocker rules for the external avatar host.
  const avatarUrl = (uid) => ((window.TSUN && window.TSUN.avatarUrl) || "").replace("{uid}", encodeURIComponent(uid));
  const initialOf = (name) => esc((name || "?").trim().charAt(0).toUpperCase() || "?");
  function avatarHtml(uid, name, cls = "avatar sm") {
    const initial = initialOf(name);
    return `<span class="${cls} has-img" data-initial="${initial}">` +
      `<span class="avatar-fallback" aria-hidden="true">${initial}</span>` +
      `<img class="avatar-img" src="${avatarUrl(uid)}" alt="" loading="lazy"></span>`;
  }
  // If the remote avatar fails, fall back to the initial letter in-place.
  document.addEventListener("error", (e) => {
    const img = e.target;
    if (img && img.classList && img.classList.contains("avatar-img")) {
      const box = img.closest(".avatar");
      if (box) box.classList.remove("has-img");
      img.remove();
    }
  }, true);
  const playerNames = new Map();
  async function hydrateNames(root) {
    const nodes = Array.from(root.querySelectorAll("[data-player-name]"));
    if (!nodes.length) return;
    const missing = [...new Set(nodes.map((n) => n.dataset.playerUid).filter((u) => u && !playerNames.has(u)))];
    if (missing.length) {
      try {
        const data = await api(`/api/players?uids=${missing.join(",")}`);
        for (const [uid, info] of Object.entries(data.players || {})) {
          if (info && info.name) playerNames.set(uid, info.name);
        }
      } catch { /* keep the stored name if the identity service is unreachable */ }
    }
    for (const n of nodes) {
      const name = playerNames.get(n.dataset.playerUid);
      if (name) n.textContent = name;
    }
  }

  // ------------------------------------------------------------ api
  async function api(path, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    let body = opts.body;
    if (opts.json !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(opts.json);
    }
    const method = opts.method || "GET";
    const mutation = method !== "GET";
    if (mutation && pendingMutations.has(path)) throw new Error("This action is already in progress.");
    if (mutation) pendingMutations.add(path);
    try {
      const res = await fetch(path, { method, headers, body });
      if (res.status === 401) { window.location.href = "/login"; const e = new Error("Your session ended. Sign in again."); e.code = 401; throw e; }
      let data;
      try { data = await res.json(); } catch { throw new Error("The server returned an unreadable response. Try refreshing."); }
      if (!res.ok) {
        const e = new Error((data && data.error) || `Request failed (HTTP ${res.status}).`);
        e.code = res.status;
        throw e;
      }
      if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("The server returned an invalid response. Try refreshing.");
      return data;
    } finally {
      if (mutation) pendingMutations.delete(path);
    }
  }

  // ------------------------------------------------------------ ui helpers
  let toastTimer;
  function toast(msg) {
    const t = $("toast");
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove("show"), 2400);
  }

  async function copy(text, msg) {
    // Clipboard API first; on non-secure pages (or when it is denied)
    // fall back to the legacy textarea copy — never a prompt popup.
    try {
      await navigator.clipboard.writeText(text);
      toast(msg || "Copied");
      return;
    } catch { /* fall through to the legacy copy */ }
    try {
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      const ok = document.execCommand("copy");
      area.remove();
      toast(ok ? (msg || "Copied") : "Couldn't copy");
    } catch { toast("Couldn't copy"); }
  }

  const confirmState = { resolver: null };
  function syncOverlays() {
    const modalOpen = !$("confirmModal").hidden;
    $("appShell").inert = modalOpen;
    $("sidebar").inert = mobileNav.matches && !drawerOpen;
    [$("main"), document.querySelector(".topbar"), document.querySelector("footer")].forEach((node) => {
      if (node) node.inert = drawerOpen && mobileNav.matches;
    });
    document.body.style.overflow = modalOpen || drawerOpen ? "hidden" : "";
  }
  function setDrawer(open) {
    drawerOpen = open && mobileNav.matches;
    $("appShell").classList.toggle("nav-open", drawerOpen);
    $("navBackdrop").hidden = !drawerOpen;
    $("menuToggle").setAttribute("aria-expanded", String(drawerOpen));
    syncOverlays();
    if (drawerOpen) $("menuClose").focus();
  }
  function confirmBox(title, body, yesLabel = "Confirm") {
    if (confirmState.resolver) return Promise.resolve(false);
    overlayReturnFocus = document.activeElement;
    $("confirmTitle").textContent = title;
    $("confirmBody").textContent = body || "";
    $("confirmYes").textContent = yesLabel;
    $("confirmModal").hidden = false;
    syncOverlays();
    $("confirmNo").focus();
    return new Promise((resolve) => { confirmState.resolver = resolve; });
  }
  function closeConfirm(val) {
    $("confirmModal").hidden = true;
    syncOverlays();
    if (overlayReturnFocus && overlayReturnFocus.isConnected) overlayReturnFocus.focus();
    if (confirmState.resolver) { confirmState.resolver(val); confirmState.resolver = null; }
  }
  document.addEventListener("keydown", (event) => {
    const overlay = !$("confirmModal").hidden ? $("confirmModal") : drawerOpen ? $("sidebar") : null;
    if (!overlay) return;
    if (event.key === "Escape") {
      event.preventDefault();
      if (drawerOpen) { setDrawer(false); $("menuToggle").focus(); }
      else closeConfirm(false);
    }
    if (event.key !== "Tab") return;
    const nodes = Array.from(overlay.querySelectorAll('a[href], button, input, select, [tabindex="0"]'))
      .filter((node) => !node.disabled && node.getClientRects().length);
    const first = nodes[0], last = nodes[nodes.length - 1];
    if (!first) { event.preventDefault(); return; }
    if (event.shiftKey && (document.activeElement === first || !overlay.contains(document.activeElement))) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && (document.activeElement === last || !overlay.contains(document.activeElement))) {
      event.preventDefault(); first.focus();
    }
  });
  $("confirmYes").addEventListener("click", () => closeConfirm(true));
  $("confirmNo").addEventListener("click", () => closeConfirm(false));
  $("confirmModal").addEventListener("click", (e) => { if (e.target === $("confirmModal")) closeConfirm(false); });

  function timeAgo(ts) {
    const s = Math.floor((Date.now() / 1000 - ts));
    if (s < 0) return "just now";
    if (s < 60) return `${s}s ago`;
    if (s < 3600) return `${Math.floor(s / 60)}m ago`;
    if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
    return `${Math.floor(s / 86400)}d ago`;
  }
  function fmtDateTime(ts) {
    return new Date(ts * 1000).toLocaleString(undefined, {
      month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
    });
  }
  function fmtDay(ts) {
    if (!ts) return "—";
    return new Date(ts * 1000).toLocaleDateString(undefined, {
      month: "short", day: "numeric", year: "numeric",
    });
  }
  function toDateInput(ts) {
    if (!ts) return "";
    return new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Karachi", year: "numeric", month: "2-digit", day: "2-digit",
    }).format(new Date(ts * 1000));
  }
  function fmtUptime(s) {
    const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
    if (d) return `${d}d ${h}h ${m}m`;
    if (h) return `${h}h ${m}m`;
    return `${m}m`;
  }
  function fmtDuration(sec) {
    sec = Math.max(0, Math.floor(sec));
    const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600),
      m = Math.floor((sec % 3600) / 60), s = sec % 60;
    if (d) return `${d}d ${h}h`;
    if (h) return `${h}h ${String(m).padStart(2, "0")}m`;
    if (m) return `${m}m ${String(s).padStart(2, "0")}s`;
    return `${s}s`;
  }
  const pct = (part, whole) => (whole > 0 ? Math.round((part / whole) * 100) : 0);

  function setPill(ok, text) {
    const pill = $("statusPill");
    pill.classList.toggle("off", !ok);
    $("statusPillText").textContent = text || (ok ? "Online" : "Offline");
  }

  function updateAccessLinks() {
    $("exportBtn").href = "/api/history/export";
    $("exampleUrl").textContent = `${BASE_URL}/like?uid=123456789&server_name=PK`;
  }

  // ------------------------------------------------------------ router
  const VIEWS = ["dashboard", "send", "jobs", "history", "analytics", "accounts", "logs", "settings"];
  const VIEW_LABELS = { dashboard: "Overview", send: "Send likes", jobs: "Scheduled jobs", history: "History", analytics: "Likes analytics", accounts: "Accounts & tokens", logs: "Live logs", settings: "Settings" };
  function routeFromHash() { return (location.hash || "#/dashboard").replace(/^#\//, "").split("?")[0]; }
  function go(view) {
    if (routeFromHash() === view) activateView(view);
    else location.hash = `#/${view}`;
  }

  function activateView(view) {
    if (!VIEWS.includes(view)) view = "dashboard";
    currentView = view;
    VIEWS.forEach((v) => { $(`view-${v}`).hidden = v !== view; });
    $$(".tab").forEach((tab) => {
      const active = tab.dataset.view === view;
      tab.classList.toggle("active", active);
      if (active) tab.setAttribute("aria-current", "page");
      else tab.removeAttribute("aria-current");
    });
    $("pageTitle").textContent = VIEW_LABELS[view];
    document.title = `${VIEW_LABELS[view]} · TSun Controller`;
    const fromDrawer = drawerOpen;
    setDrawer(false);
    if (fromDrawer) $("pageTitle").focus();
    showViewState(view);
    loadView(view);
  }

  function showViewState(view) {
    if (view !== currentView) return;
    const error = viewErrors.get(view);
    const loading = loadingViews.has(view);
    const notice = $("viewNotice");
    const quietRefresh = loading && !error && loadedViews.has(view);
    notice.hidden = !error && (!loading || quietRefresh);
    notice.dataset.state = error ? (loadedViews.has(view) ? "stale" : "error") : "loading";
    $("viewNoticeText").textContent = error
      ? `${loadedViews.has(view) ? "Some information may be out of date. " : ""}${error}`
      : loadedViews.has(view) ? "Refreshing this view…" : "Loading your workspace…";
    $("retryView").hidden = !error;
    $("retryView").disabled = loading;
    $("refreshView").disabled = loading;
    $(`view-${view}`).setAttribute("aria-busy", String(loading));
  }

  // ------------------------------------------------------------ skeletons
  // First-load placeholders that mirror each view's real layout, so the
  // page never sits blank/empty while Supabase data is on its way. Shown
  // only until a view's first successful load; quiet refreshes keep the
  // existing "Refreshing…" notice instead.
  const sklLine = (w, extra = "") => `<div class="skl skl-line" style="width:${w}%${extra}"></div>`;
  const sklFeedRows = (n, tag = "div") => Array.from({ length: n }, () => `
    <${tag} class="skl-row" data-skl><div class="skl skl-avatar"></div>
      <div class="skl-grow">${sklLine(45)}${sklLine(70)}</div>
      <div class="skl skl-line" style="width:52px"></div>
    </${tag}>`).join("");
  const sklStatCards = (n) => `<div class="stat-grid">${Array.from({ length: n }, () => `
    <div class="stat-card">${sklLine(45)}<div class="skl skl-num"></div>${sklLine(65)}</div>`).join("")}
    </div>`;
  const sklChartCard = (h = 188) => `<div class="card">${sklLine(30)}<div class="skl skl-chart" style="height:${h}px"></div></div>`;
  const sklTableCard = (rows) => `<div class="card">${sklLine(25)}${sklFeedRows(rows)}</div>`;
  const SKELETONS = {
    dashboard: () => `${sklStatCards(4)}
      <div class="grid-2">${sklChartCard()}${sklTableCard(4)}</div>
      <div class="grid-2"><div class="card">${sklLine(30)}${sklFeedRows(4)}</div><div class="card">${sklLine(30)}${sklFeedRows(4)}</div></div>`,
    jobs: () => `<div class="job-list">${Array.from({ length: 6 }, () => `
      <div class="job-card">${sklLine(55)}${sklLine(75, ";margin-top:8px")}
        <div class="job-stats" style="margin-top:14px">
          <div class="skl" style="height:44px"></div><div class="skl" style="height:44px"></div><div class="skl" style="height:44px"></div>
        </div>${sklLine(60, ";margin-top:14px")}</div>`).join("")}
      </div>`,
    analytics: () => `${sklStatCards(5)}
      ${sklTableCard(6)}
      <div class="grid-2">${sklChartCard(150)}${sklChartCard(150)}</div>`,
    accounts: () => `<div class="card">${sklLine(30)}<div class="skl skl-meter"></div>${sklLine(55)}</div>
      <div class="account-grid">${Array.from({ length: 4 }, () => `
        <div class="account-card">${sklLine(50)}${sklLine(70, ";margin-top:8px")}
          <div class="skl skl-meter"></div>${sklLine(45)}</div>`).join("")}
      </div>`,
    settings: () => `<div class="card">${sklLine(20)}${sklFeedRows(3)}</div><div class="card">${sklLine(20)}${sklFeedRows(2)}</div>`,
  };
  // Views whose form/static shell is useful instantly get inline rows in
  // the exact list the loader is about to fill instead of a full overlay.
  const SKELETON_INLINE = {
    send: () => { $("sendRecent").innerHTML = sklFeedRows(4, "li"); $("sendRecentEmpty").style.display = "none"; },
    history: () => { $("historyBody").innerHTML = Array.from({ length: 8 }, () => `<tr data-skl><td colspan="7"><div class="skl skl-line" style="width:100%"></div></td></tr>`).join(""); $("historyEmpty").style.display = "none"; $("histTopBody").innerHTML = Array.from({ length: 5 }, () => `<tr data-skl><td colspan="6"><div class="skl skl-line" style="width:100%"></div></td></tr>`).join(""); $("histTopEmpty").style.display = "none"; },
    logs: () => { $("logList").innerHTML = Array.from({ length: 8 }, (_, i) => `<li data-skl><div class="skl skl-line" style="width:${55 + (i % 4) * 11}%"></div></li>`).join(""); $("logsEmpty").style.display = "none"; },
  };
  function showSkeleton(view) {
    const section = $(`view-${view}`);
    if (!section || section.querySelector(".skl-view")) return;
    if (SKELETONS[view]) {
      const node = document.createElement("div");
      node.className = "skl-view";
      node.setAttribute("aria-hidden", "true");
      node.innerHTML = SKELETONS[view]();
      const head = section.querySelector(".view-head");
      if (head) head.after(node); else section.prepend(node);
      section.classList.add("skl-active");
    } else if (SKELETON_INLINE[view]) {
      SKELETON_INLINE[view]();
    }
  }
  function hideSkeleton(view, failed = false) {
    const section = $(`view-${view}`);
    if (!section) return;
    section.querySelector(".skl-view")?.remove();
    section.classList.remove("skl-active");
    section.querySelectorAll("[data-skl]").forEach((node) => node.remove());
    // Inline skeletons hid the "empty" note; bring it back only when the
    // load failed — on success the renderer already set it correctly.
    if (failed) {
      const empty = { send: "sendRecentEmpty", history: "historyEmpty", logs: "logsEmpty" }[view];
      if (empty && $(empty)) $(empty).style.display = "";
    }
  }

  async function loadView(view = currentView, force = false) {
    if (loadingViews.has(view)) { if (force) queuedViews.add(view); return; }
    if (view === "logs" && !logsAuto) return;
    const loaders = { dashboard: loadDashboard, send: loadSendRecent, jobs: () => loadJobs(force), history: loadHistory, analytics: loadAnalytics, accounts: loadAccounts, logs: loadLogs, settings: loadSettings };
    loadingViews.add(view);
    viewErrors.delete(view);
    const firstLoad = !loadedViews.has(view);
    if (firstLoad) showSkeleton(view);
    showViewState(view);
    try {
      await loaders[view]();
      loadedViews.add(view);
      if (view === currentView) $("lastUpdated").textContent = `Updated ${new Date().toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}`;
    } catch (error) {
      if (error.code !== 401) viewErrors.set(view, error.message || "Could not connect. Check your connection and retry.");
    } finally {
      if (firstLoad) hideSkeleton(view, viewErrors.has(view));
      loadingViews.delete(view);
      showViewState(view);
      if (queuedViews.delete(view)) await loadView(view, true);
    }
  }

  function applyStatus(status) {
    lastStatus = status;
    setPill(true);
    $("appVersion").textContent = `v${status.version}`;
    $("jobsBadge").hidden = !status.jobs.active;
    $("jobsBadge").textContent = status.jobs.active;
    ["qaRefreshTokens", "qaForceRefresh", "accRefresh", "accForce"].forEach((id) => {
      $(id).disabled = status.worker.refresh_busy || pendingMutations.has("/api/tokens/refresh");
    });
  }
  async function refreshStatus() {
    if (statusPending) return;
    statusPending = true;
    try { applyStatus(await api("/api/status")); }
    catch (error) { setPill(false, error.code === 401 ? "Signed out" : "Unavailable"); }
    finally { statusPending = false; }
  }

  window.addEventListener("hashchange", () => activateView(routeFromHash()));
  $$(".tab").forEach((tab) => tab.addEventListener("click", (event) => {
    if (routeFromHash() === tab.dataset.view) { event.preventDefault(); activateView(tab.dataset.view); }
  }));
  document.querySelector(".skip-link").addEventListener("click", (event) => {
    event.preventDefault();
    $("main").focus();
  });
  $("menuToggle").addEventListener("click", () => setDrawer(!drawerOpen));
  ["menuClose", "navBackdrop"].forEach((id) => $(id).addEventListener("click", () => { setDrawer(false); $("menuToggle").focus(); }));
  mobileNav.addEventListener("change", () => setDrawer(false));
  $("refreshView").addEventListener("click", () => { refreshStatus(); loadView(); });
  const themeToggle = $("themeToggle");
  const syncThemeToggle = () => {
    const mono = document.documentElement.dataset.theme === "mono";
    themeToggle.setAttribute("aria-pressed", String(mono));
    themeToggle.title = mono ? "Pastel theme" : "Black & white theme";
    const themeMeta = document.querySelector('meta[name="theme-color"]');
    if (themeMeta) themeMeta.setAttribute("content", mono ? "#fdfcf8" : "#f6cfd9");
  };
  themeToggle.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "mono" ? "pastel" : "mono";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("tsun-theme", next); } catch (e) { /* storage unavailable */ }
    syncThemeToggle();
  });
  syncThemeToggle();
  $("retryView").addEventListener("click", () => { refreshStatus(); loadView(); });

  // ============================================================ CUSTOM SELECT
  // A Select composed from the same four behaviors Vercel's UI SDK builds
  // one from — popup (anchored, flips, dismisses on outside click / Esc),
  // listbox (arrow keys, Home/End), typeahead (type letters to jump) and
  // selection (single choice, committed on Enter/click). The native
  // <select> stays in the DOM as the source of truth: every existing
  // .value read and "change" listener keeps working untouched.
  const csRegistry = new Map();
  let csOpenEntry = null;

  function csOptions(entry) {
    return Array.from(entry.sel.options).map((opt, i) => ({ label: opt.textContent, value: opt.value, i }));
  }
  function csRender(entry) {
    const { sel, btn, label, pop } = entry;
    const opts = csOptions(entry);
    label.textContent = opts.length && sel.selectedIndex >= 0 ? opts[sel.selectedIndex].label : "—";
    btn.classList.toggle("cs-empty", !opts.length);
    btn.disabled = sel.disabled;
    btn.setAttribute("aria-label", sel.getAttribute("aria-label") || label.textContent);
    pop.innerHTML = opts.map((o) =>
      `<div class="cs-opt" role="option" id="${entry.uid}-${o.i}" data-i="${o.i}" aria-selected="${o.i === sel.selectedIndex}">` +
      `<span class="cs-check" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="m4.5 12.5 5 5 10-11"/></svg></span>` +
      `<span>${esc(o.label)}</span></div>`).join("");
    entry.active = sel.selectedIndex >= 0 ? sel.selectedIndex : 0;
  }
  function csMarkActive(entry) {
    entry.pop.querySelectorAll(".cs-opt").forEach((el) => {
      const on = Number(el.dataset.i) === entry.active;
      el.classList.toggle("active", on);
      if (on) el.scrollIntoView({ block: "nearest" });
    });
    entry.btn.setAttribute("aria-activedescendant", `${entry.uid}-${entry.active}`);
  }
  function csOpen(entry) {
    if (entry.btn.disabled) return;
    csRender(entry);
    if (!csOptions(entry).length) return;
    if (csOpenEntry && csOpenEntry !== entry) csClose(csOpenEntry, false);
    entry.pop.hidden = false;
    entry.btn.setAttribute("aria-expanded", "true");
    const rect = entry.btn.getBoundingClientRect();
    entry.pop.classList.toggle("up", window.innerHeight - rect.bottom < 280 && rect.top > 280);
    csMarkActive(entry);
    csOpenEntry = entry;
  }
  function csClose(entry, refocus = true) {
    entry.pop.hidden = true;
    entry.btn.setAttribute("aria-expanded", "false");
    entry.btn.removeAttribute("aria-activedescendant");
    if (csOpenEntry === entry) csOpenEntry = null;
    if (refocus) entry.btn.focus();
  }
  function csCommit(entry, idx) {
    const { sel } = entry;
    if (idx < 0 || idx >= sel.options.length) return;
    if (sel.selectedIndex !== idx) {
      sel.selectedIndex = idx;
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    }
    csRender(entry);
  }
  function csTypeahead(entry, char) {
    const now = Date.now();
    if (now - entry.typeTime > 600) entry.typeBuf = "";
    entry.typeTime = now;
    entry.typeBuf += char.toLowerCase();
    const opts = csOptions(entry);
    const start = (csOpenEntry === entry ? entry.active : entry.sel.selectedIndex) + 1;
    for (let n = 0; n < opts.length; n++) {
      const o = opts[(start + n) % opts.length];
      if (o.label.toLowerCase().startsWith(entry.typeBuf)) {
        if (csOpenEntry === entry) { entry.active = o.i; csMarkActive(entry); }
        else csCommit(entry, o.i);
        return;
      }
    }
  }
  function buildCustomSelect(sel) {
    if (csRegistry.has(sel)) return;
    const wrap = document.createElement("span");
    wrap.className = "cs" + (sel.classList.contains("flat") ? " flat" : "");
    sel.parentNode.insertBefore(wrap, sel);
    wrap.appendChild(sel);
    sel.classList.add("cs-native");
    sel.tabIndex = -1;
    sel.setAttribute("aria-hidden", "true");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "cs-btn";
    btn.setAttribute("aria-haspopup", "listbox");
    btn.setAttribute("aria-expanded", "false");
    btn.innerHTML = `<span class="cs-label"></span><svg class="cs-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>`;
    const pop = document.createElement("div");
    pop.className = "cs-pop";
    pop.setAttribute("role", "listbox");
    pop.hidden = true;
    wrap.appendChild(btn);
    wrap.appendChild(pop);
    const entry = { sel, wrap, btn, pop, label: btn.querySelector(".cs-label"), uid: `cs-${sel.id || Math.random().toString(36).slice(2, 7)}`, active: 0, typeBuf: "", typeTime: 0 };
    csRegistry.set(sel, entry);
    csRender(entry);
    sel.addEventListener("focus", () => btn.focus());
    new MutationObserver(() => csRender(entry)).observe(sel, { childList: true });
    btn.addEventListener("click", () => { if (entry.pop.hidden) csOpen(entry); else csClose(entry); });
    btn.addEventListener("keydown", (e) => {
      const open = !entry.pop.hidden;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (!open) { csOpen(entry); return; }
        entry.active = Math.min(csOptions(entry).length - 1, Math.max(0, entry.active + (e.key === "ArrowDown" ? 1 : -1)));
        csMarkActive(entry);
      } else if (open && e.key === "Home") { e.preventDefault(); entry.active = 0; csMarkActive(entry); }
      else if (open && e.key === "End") { e.preventDefault(); entry.active = csOptions(entry).length - 1; csMarkActive(entry); }
      else if (open && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); csCommit(entry, entry.active); csClose(entry); }
      else if (!open && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); csOpen(entry); }
      else if (open && e.key === "Escape") { e.preventDefault(); csClose(entry); }
      else if (open && e.key === "Tab") { csClose(entry, false); }
      else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) { csTypeahead(entry, e.key); }
    });
    pop.addEventListener("pointerdown", (e) => {
      const opt = e.target.closest(".cs-opt");
      if (!opt) return;
      e.preventDefault();
      csCommit(entry, Number(opt.dataset.i));
      csClose(entry);
    });
    pop.addEventListener("pointermove", (e) => {
      const opt = e.target.closest(".cs-opt");
      if (opt && Number(opt.dataset.i) !== entry.active) { entry.active = Number(opt.dataset.i); csMarkActive(entry); }
    });
  }
  function syncCustomSelect(sel) { const entry = csRegistry.get(sel); if (entry) csRender(entry); }
  $$("select.select").forEach((sel) => { try { buildCustomSelect(sel); } catch (err) { /* native select stays usable */ } });
  document.addEventListener("pointerdown", (e) => {
    if (csOpenEntry && !csOpenEntry.wrap.contains(e.target)) csClose(csOpenEntry, false);
  });

  // Roving focus for the sidebar tabs (UI SDK createRovingFocus pattern):
  // arrow keys move between views, Home/End jump to the ends.
  const tabList = $$(".tab");
  document.querySelector(".tabs")?.addEventListener("keydown", (e) => {
    const idx = tabList.indexOf(document.activeElement);
    if (idx < 0) return;
    let next = null;
    if (e.key === "ArrowDown" || e.key === "ArrowRight") next = (idx + 1) % tabList.length;
    else if (e.key === "ArrowUp" || e.key === "ArrowLeft") next = (idx - 1 + tabList.length) % tabList.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = tabList.length - 1;
    if (next !== null) { e.preventDefault(); tabList[next].focus(); }
  });

  // ============================================================ DASHBOARD
  async function loadDashboard() {
    const results = await Promise.allSettled([
      api("/api/status"), api("/api/stats"), api("/api/history?limit=5"),
    ]);
    const [status, stats, recent] = results.map((result) => result.status === "fulfilled" ? result.value : null);
    if (!status) {
      setPill(false, "Unavailable");
      throw results[0].reason;
    }
    applyStatus(status);
    $("statLikesToday").textContent = fmt(status.likes.today);
    $("statRunsToday").textContent = `${fmt(status.likes.today_runs)} runs today`;
    $("statLikesTotal").textContent = fmt(status.likes.total);
    const totalRuns = status.likes.total_runs || 0;
    const okRate = stats && stats.success_runs + stats.failed_runs > 0 ? pct(stats.success_runs, stats.success_runs + stats.failed_runs) : null;
    $("statTotalRuns").textContent = `${fmt(totalRuns)} runs${okRate === null ? "" : ` · ${okRate}% successful`}`;
    $("statJobsActive").textContent = `${fmt(status.jobs.active)}/${fmt(status.jobs.total)}`;
    $("statJobRuns").textContent = `${fmt(status.jobs.runs)} runs · +${fmt(status.jobs.given)} likes`;
    $("statTokens").textContent = `${fmt(status.tokens.valid)}/${fmt(status.tokens.cached)}`;
    $("statAccounts").textContent = `${fmt(status.accounts.total)} accounts`;

    $("jobsBadge").hidden = !status.jobs.active;
    $("jobsBadge").textContent = status.jobs.active;

    $("sysUptime").textContent = `uptime ${fmtUptime(status.uptime_s)}`;
    $("sysWorker").textContent = `tokens: ${status.worker.initial_refresh_done ? "ready" : "warming up"}`;
    $("sysScheduler").textContent = `scheduler: ${status.scheduler.started ? "on" : "off"}`
      + (status.scheduler.running_jobs.length ? ` · ${status.scheduler.running_jobs.length} running` : "");
    $("sysCache").textContent = `cache: ${fmt(status.liked_cache.players)} players / ${fmt(status.liked_cache.marks)} marks`;

    if (stats) {
      renderChart(stats.daily || []);
      renderServerTable(stats.by_server || []);
      renderTopPlayers(stats.top_players || []);
    }
    if (recent && recent.rows) renderFeed($("recentFeed"), $("recentEmpty"), recent.rows);
    const failed = results.find((result) => result.status === "rejected");
    if (failed) throw failed.reason;
  }

  const lineChartStates = new WeakMap();
  let lineChartSerial = 0;
  const lineChartObserver = new ResizeObserver((entries) => {
    for (const entry of entries) {
      if (lineChartStates.has(entry.target)) drawLineChart(entry.target);
    }
  });

  document.addEventListener("pointerdown", (event) => {
    if (event.target.closest(".line-point")) return;
    $$(".line-tooltip").forEach((tooltip) => { tooltip.hidden = true; });
  });

  function smoothLinePath(points) {
    if (points.length === 1) return `M ${points[0].x} ${points[0].y}`;
    let path = `M ${points[0].x} ${points[0].y}`;
    for (let i = 0; i < points.length - 1; i += 1) {
      const p0 = points[i - 1] || points[i];
      const p1 = points[i];
      const p2 = points[i + 1];
      const p3 = points[i + 2] || p2;
      const low = Math.min(p1.y, p2.y), high = Math.max(p1.y, p2.y);
      const c1x = p1.x + (p2.x - p0.x) / 6;
      const c1y = Math.max(low, Math.min(high, p1.y + (p2.y - p0.y) / 6));
      const c2x = p2.x - (p3.x - p1.x) / 6;
      const c2y = Math.max(low, Math.min(high, p2.y - (p3.y - p1.y) / 6));
      path += ` C ${c1x.toFixed(2)} ${c1y.toFixed(2)}, ${c2x.toFixed(2)} ${c2y.toFixed(2)}, ${p2.x.toFixed(2)} ${p2.y.toFixed(2)}`;
    }
    return path;
  }

  function drawLineChart(wrap) {
    const state = lineChartStates.get(wrap);
    if (!state || !state.items.length) return;
    const width = Math.round(wrap.clientWidth);
    if (width < 120) return;
    const compact = wrap.classList.contains("compact");
    const height = compact ? 176 : 214;
    const left = 42, right = 12, top = 30, bottom = height - 30;
    const plotWidth = width - left - right, plotHeight = bottom - top;
    const peak = Math.max(1, ...state.items.map((item) => item.value));
    const roughMax = peak * 1.1;
    const magnitude = 10 ** Math.floor(Math.log10(roughMax));
    const scaled = roughMax / magnitude;
    const upper = Math.max(2, (scaled <= 1 ? 1 : scaled <= 2 ? 2 : scaled <= 5 ? 5 : 10) * magnitude);
    const points = state.items.map((item, index) => ({
      ...item,
      x: state.items.length === 1 ? left + plotWidth / 2 : left + index * plotWidth / (state.items.length - 1),
      y: bottom - item.value / upper * plotHeight,
    }));
    const line = smoothLinePath(points);
    const area = `${line} L ${points[points.length - 1].x.toFixed(2)} ${bottom} L ${points[0].x.toFixed(2)} ${bottom} Z`;
    const gradientId = `likes-line-fill-${++lineChartSerial}`;
    const labelCount = Math.min(points.length, Math.max(2, Math.floor(plotWidth / 76) + 1));
    const labelIndexes = new Set(Array.from({ length: labelCount }, (_, index) =>
      Math.round(index * (points.length - 1) / Math.max(1, labelCount - 1))));
    const yLabels = [upper, upper / 2, 0].map((value) => {
      const y = bottom - value / upper * plotHeight;
      return `<text class="line-axis-label" x="${left - 9}" y="${(y + 3).toFixed(2)}" text-anchor="end">${fmt(value)}</text>`;
    }).join("");
    const xLabels = points.map((point, index) => {
      if (!labelIndexes.has(index)) return "";
      const anchor = index === 0 ? "start" : index === points.length - 1 ? "end" : "middle";
      return `<text class="line-axis-label" x="${point.x.toFixed(2)}" y="${height - 8}" text-anchor="${anchor}">${esc(point.label)}</text>`;
    }).join("");
    const circles = points.map((point) => `<circle class="line-point" cx="${point.x.toFixed(2)}" cy="${point.y.toFixed(2)}" r="4" tabindex="0" role="img" aria-label="${esc(point.full)}: ${fmt(point.value)} likes"></circle>`).join("");
    // Value labels are always visible (no hover needed). On dense charts
    // only the x-label subset is labelled, to keep them readable.
    const valueIndexes = points.length <= 16 ? new Set(points.map((_, i) => i)) : labelIndexes;
    const values = points.map((point, index) => {
      if (!valueIndexes.has(index)) return "";
      const anchor = index === 0 ? "start" : index === points.length - 1 ? "end" : "middle";
      return `<text class="line-value" data-vi="${index}" x="${point.x.toFixed(2)}" y="${(point.y - 10).toFixed(2)}" text-anchor="${anchor}">${fmt(point.value)}</text>`;
    }).join("");
    wrap.innerHTML = `<svg class="line-svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="group" aria-label="${esc(state.title)}">
      <title>${esc(state.title)}</title>
      <defs><linearGradient id="${gradientId}" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stop-color="var(--accent)" stop-opacity=".3"></stop><stop offset="100%" stop-color="var(--accent)" stop-opacity=".04"></stop></linearGradient></defs>
      ${yLabels}${xLabels}
      <path class="line-area" d="${area}" fill="url(#${gradientId})"></path>
      <path class="line-stroke" d="${line}"></path>
      ${circles}${values}
    </svg><div class="line-tooltip" role="tooltip" hidden></div>`;
    const tooltip = wrap.querySelector(".line-tooltip");
    wrap.querySelectorAll(".line-point").forEach((point, index) => {
      const item = points[index];
      const show = () => {
        wrap.querySelectorAll(".line-point.active").forEach((active) => active.classList.remove("active"));
        wrap.querySelectorAll(".line-value.active").forEach((active) => active.classList.remove("active"));
        point.classList.add("active");
        wrap.querySelector(`.line-value[data-vi="${index}"]`)?.classList.add("active");
        tooltip.innerHTML = `<strong>${fmt(item.value)} likes</strong><span>${esc(item.full)}</span>`;
        tooltip.hidden = false;
        const half = tooltip.offsetWidth / 2;
        tooltip.style.left = `${Math.max(half + 4, Math.min(width - half - 4, item.x))}px`;
        const above = item.y - tooltip.offsetHeight - 14;
        tooltip.style.top = `${above >= 4 ? above : item.y + 14}px`;
      };
      const hide = () => {
        if (document.activeElement === point) return;
        point.classList.remove("active");
        wrap.querySelector(`.line-value[data-vi="${index}"]`)?.classList.remove("active");
        tooltip.hidden = true;
      };
      point.addEventListener("mouseenter", show);
      point.addEventListener("mouseleave", hide);
      point.addEventListener("focus", show);
      point.addEventListener("blur", () => {
        point.classList.remove("active");
        wrap.querySelector(`.line-value[data-vi="${index}"]`)?.classList.remove("active");
        tooltip.hidden = true;
      });
      point.addEventListener("pointerdown", show);
    });
  }

  function renderLineChart(wrap, items, options) {
    const normalized = items.map((item) => ({
      label: String(options.label(item)),
      full: String(options.full ? options.full(item) : item.label || options.label(item)),
      value: Math.max(0, Number(options.value(item)) || 0),
    }));
    lineChartStates.set(wrap, {
      items: normalized,
      title: options.title || "Likes history",
    });
    lineChartObserver.observe(wrap);
    if (!normalized.length) {
      wrap.innerHTML = `<p class="empty chart-empty">${esc(options.empty || "No activity in this range yet.")}</p>`;
      return;
    }
    drawLineChart(wrap);
  }

  function renderChart(daily) {
    const wrap = $("barChart");
    const days = daily;
    $("chartTotal").textContent = `${fmt(days.reduce((sum, day) => sum + day.likes, 0))} likes · server dates`;
    renderLineChart(wrap, days, {
      label: (d) => new Date(`${d.day}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" }),
      full: (d) => new Date(`${d.day}T12:00:00`).toLocaleDateString(undefined, { month: "long", day: "numeric", year: "numeric" }),
      value: (d) => d.likes,
      title: "Daily likes activity over the last 7 days",
      empty: "Your activity will appear here after the first recorded run.",
    });
  }

  function renderServerTable(byServer) {
    const body = $("serverTable").querySelector("tbody");
    $("serverEmpty").classList.toggle("hidden", byServer.length > 0);
    body.innerHTML = byServer.map((s) => `<tr>
      <td><span class="srv-chip">${esc(s.server)}</span></td>
      <td class="td-num">${fmt(s.runs)}</td>
      <td class="td-num">${fmt(s.ok_runs)}</td>
      <td class="td-num h-likes pos">+${fmt(s.likes)}</td>
    </tr>`).join("");
  }

  function renderTopPlayers(players) {
    const wrap = $("topPlayers");
    $("topEmpty").style.display = players.length ? "none" : "";
    wrap.innerHTML = players.map((p) => `<li>
      ${avatarHtml(p.uid, p.player)}
      <span class="h-main">
        <span class="h-name" data-player-name data-player-uid="${esc(p.uid)}">${esc(p.player || `UID ${p.uid}`)}</span>
        <span class="h-sub">${esc(p.uid)} · ${esc(p.server)} · ${fmt(p.runs)} runs</span>
      </span>
      <span class="h-likes pos">+${fmt(p.likes)}</span>
    </li>`).join("");
    hydrateNames(wrap);
  }

  function renderFeed(listEl, emptyEl, rows) {
    emptyEl.style.display = rows.length ? "none" : "";
    listEl.innerHTML = rows.map((r) => `<li>
      ${avatarHtml(r.uid, r.player, `avatar sm ${r.ok ? "" : "grey"}`)}
      <span class="h-main">
        <span class="h-name" data-player-name data-player-uid="${esc(r.uid)}">${esc(r.player || `UID ${r.uid}`)}</span>
        <span class="h-sub">${esc(r.uid)} · ${esc(r.server)} · ${timeAgo(r.ts)}${r.source === "job" ? " · job" : ""}${r.ok && r.likes_after ? ` · ${fmt(r.likes_before)} → ${fmt(r.likes_after)} likes` : ""}</span>
      </span>
      <span class="h-likes ${r.given > 0 ? "pos" : r.ok ? "zero" : "neg"}">${r.ok ? (r.given > 0 ? `+${fmt(r.given)}` : "0") : "Failed"}</span>
    </li>`).join("");
    hydrateNames(listEl);
  }

  // quick actions
  $("qaRefreshTokens").addEventListener("click", () => triggerRefresh(false));
  $("qaForceRefresh").addEventListener("click", () => triggerRefresh(true));
  async function triggerRefresh(force) {
    const buttons = ["qaRefreshTokens", "qaForceRefresh", "accRefresh", "accForce"].map($);
    if (buttons.some((button) => button.disabled)) return;
    buttons.forEach((button) => { button.disabled = true; });
    try {
      await api("/api/tokens/refresh", { method: "POST", json: { force } });
      toast(force ? "Full token refresh started" : "Token refresh started");
      await refreshStatus();
      await loadView();
    } catch (e) { if (e.code !== 401) toast(e.message); }
    finally { buttons.forEach((button) => { button.disabled = !!(lastStatus && lastStatus.worker.refresh_busy); }); }
  }
  $("qaClearCache").addEventListener("click", async () => {
    if (!(await confirmBox("Clear like cache?", "Accounts will be able to like the same players again.", "Clear"))) return;
    try { await api("/api/clear-cache", { method: "POST" }); toast("Like cache cleared"); }
    catch (e) { if (e.code !== 401) toast(e.message); }
  });
  $("qaNewJob").addEventListener("click", () => { go("jobs"); activateView("jobs"); openJobForm(); });
  $("dashAllHistory").addEventListener("click", () => go("history"));

  // ============================================================ SEND
  const form = $("likeForm"), uidInput = $("uid"), uidWrap = $("uidWrap"), uidHint = $("uidHint");
  const sendBtn = $("sendBtn"), output = $("output");
  const defaultHint = uidHint.textContent;
  const sendBtnHTML = sendBtn.innerHTML;
  let busy = false;

  function selectedServer(frm) {
    const r = frm.querySelector('input[name="server"]:checked');
    return r ? r.value : null;
  }
  function setServer(code) {
    const r = form.querySelector(`input[name="server"][value="${code}"]`);
    if (r) r.checked = true;
  }
  setServer(localStorage.getItem("tc:server") || "PK");

  uidInput.addEventListener("input", () => {
    const digits = uidInput.value.replace(/\D/g, "");
    if (digits !== uidInput.value) uidInput.value = digits;
    setUidError(null);
  });
  function setUidError(msg) {
    uidWrap.classList.toggle("invalid", !!msg);
    uidHint.classList.toggle("error", !!msg);
    uidHint.textContent = msg || defaultHint;
    uidInput.setAttribute("aria-invalid", msg ? "true" : "false");
  }
  if (navigator.clipboard && navigator.clipboard.readText) {
    $("pasteBtn").hidden = false;
    $("pasteBtn").addEventListener("click", async () => {
      try {
        const digits = (await navigator.clipboard.readText()).replace(/\D/g, "").slice(0, 15);
        if (!digits) return toast("No UID in clipboard");
        uidInput.value = digits;
        setUidError(null);
      } catch { toast("Clipboard access denied"); }
    });
  }

  function setBusy(on, seconds) {
    busy = on;
    sendBtn.disabled = on;
    if (!on) { sendBtn.innerHTML = sendBtnHTML; return; }
    sendBtn.replaceChildren(el("span", "spinner"), el("span", null, `Sending… ${seconds || 0}s`));
  }
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };

  function renderLoading(uid, server) {
    const card = el("div", "card status-card");
    const body = el("div", "loading-body");
    body.append(el("span", "spinner"));
    const txt = el("div");
    txt.append(el("p", "status-title", "Sending likes…"));
    txt.append(el("p", "status-sub", `UID ${uid} · ${server} server`));
    body.append(txt);
    const bar = el("div", "bar"); bar.append(el("span"));
    card.append(body, bar, el("p", "note", "Keep this page open. Sending can take a minute or two."));
    output.replaceChildren(card);
  }

  function playerBlock(name, uid) {
    const wrap = el("div", "player");
    wrap.innerHTML = `${avatarHtml(uid, name, "avatar")}
      <div class="player-info">
        <p class="player-name" data-player-name data-player-uid="${esc(uid)}">${esc(name || "Unknown player")}</p>
        <button type="button" class="uid-btn"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg>UID ${esc(uid)}</button>
      </div>`;
    wrap.querySelector(".uid-btn").addEventListener("click", () => copy(String(uid), "UID copied"));
    return wrap;
  }

  function renderResult(d, server, seconds) {
    const given = Number(d.LikesGivenByAPI) || 0;
    const ok = given > 0;
    const card = el("div", "card status-card");
    const head = el("div", "status-head");
    head.append(el("span", `badge ${ok ? "success" : "warn"}`, ok ? "Likes sent" : "No new likes"));
    head.append(el("span", "meta", `${server} · ${seconds}s`));
    card.append(head, playerBlock(d.PlayerNickname, d.UID));

    const big = el("div", "big");
    big.append(el("span", `big-num ${ok ? "success" : "warn"}`, `${given > 0 ? "+" : ""}${fmt(given)}`));
    big.append(el("span", "big-label", given === 1 ? "like added" : "likes added"));
    card.append(big);

    const stats = el("div", "stats-split");
    const stat = (label, value) => {
      const s = el("div", "stat-box");
      s.append(el("p", "stat-label", label), el("p", "stat-value", fmt(value)));
      return s;
    };
    const arrow = el("span", "arrow");
    arrow.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>';
    stats.append(stat("Before", d.LikesbeforeCommand), arrow, stat("After", d.LikesafterCommand));
    card.append(stats);

    if (!ok) card.append(el("p", "note", "No new likes — this player has likely already received likes today. Try again after the daily reset, or clear the like cache from Settings."));

    const m = /(\d+)\s*\/\s*(\d+)/.exec(d.remains || "");
    if (m) {
      const left = +m[1], total = +m[2];
      const q = el("div", "quota");
      const row = el("div", "quota-row");
      row.append(el("span", null, "Daily requests left"), el("strong", null, `${fmt(left)} / ${fmt(total)}`));
      const bar = el("div", "bar"); const fill = el("span");
      fill.style.setProperty("--w", `${Math.max(2, (left / total) * 100)}%`);
      bar.append(fill);
      q.append(row, bar);
      card.append(q);
    }

    const btns = el("div", "btn-row");
    const share = el("button", "btn", "Share");
    share.type = "button";
    share.addEventListener("click", async () => {
      const text = `Free Fire likes for ${d.PlayerNickname} (UID ${d.UID}, ${server}): +${d.LikesGivenByAPI} likes · ${fmt(d.LikesbeforeCommand)} → ${fmt(d.LikesafterCommand)}\n${location.origin}`;
      if (navigator.share) { try { await navigator.share({ text }); } catch {} }
      else copy(text, "Result copied");
    });
    const again = el("button", "btn", "New UID");
    again.type = "button";
    again.addEventListener("click", () => {
      uidInput.value = "";
      output.replaceChildren();
      window.scrollTo({ top: 0, behavior: scrollBehavior() });
      uidInput.focus();
    });
    btns.append(share, again);
    card.append(btns);
    output.replaceChildren(card);
    hydrateNames(card);
  }

  function renderError(title, message, canRetry) {
    const card = el("div", "card status-card");
    const head = el("div", "status-head");
    head.append(el("span", "badge danger", "Failed"));
    card.append(head);
    const txt = el("div");
    txt.append(el("p", "status-title", title), el("p", "status-sub", message));
    card.append(txt);
    if (canRetry) {
      const b = el("button", "btn", "Try again");
      b.type = "button";
      b.addEventListener("click", () => form.requestSubmit());
      const row = el("div", "btn-row"); row.append(b);
      card.append(row);
    }
    output.replaceChildren(card);
  }

  function errorInfo(status, data) {
    const msg = (data && data.error) ? String(data.error) : "";
    if (status === 429) return ["Daily limit reached", "You've used all your requests for today. Come back after midnight.", false];
    if (status === 401) return ["Signed out", "Your session ended. Sign in again.", false];
    if (/invalid uid/i.test(msg)) return ["Player not found", "Double-check the UID and make sure the right server is selected.", true];
    if (/token cache not ready/i.test(msg)) return ["Server is warming up", "We're still preparing accounts. Please try again in a minute.", true];
    if (status === 504 || status === 408) return ["Request timed out", "The server took too long. Please try again.", true];
    return ["Something went wrong", msg || `Unexpected response from the server (HTTP ${status}).`, true];
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy) return;
    const uid = uidInput.value.trim();
    const server = selectedServer(form);
    if (!UID_RE.test(uid)) {
      setUidError(uid ? "UID should be 5–15 digits." : "Enter a player UID.");
      vibrate(40);
      uidInput.focus();
      return;
    }
    if (!server) { toast("Pick a server"); return; }

    localStorage.setItem("tc:server", server);
    uidInput.blur();
    renderLoading(uid, server);
    output.scrollIntoView({ behavior: scrollBehavior(), block: "start" });

    const started = Date.now();
    const elapsed = () => Math.round((Date.now() - started) / 1000);
    setBusy(true, 0);
    const tick = setInterval(() => setBusy(true, elapsed()), 1000);

    let res, data = null;
    try {
      const q = new URLSearchParams({ uid, server_name: server });
      res = await fetch(`/like?${q}`, { headers: { Accept: "application/json" } });
      try { data = await res.json(); } catch {}
    } catch {
      clearInterval(tick); setBusy(false);
      renderError(navigator.onLine ? "Connection failed" : "You're offline", "Check your internet connection and try again.", true);
      vibrate([40, 60, 40]);
      return;
    }
    clearInterval(tick); setBusy(false);

    if (res.ok && data && !data.error && data.status !== 0 && data.UID != null) {
      renderResult(data, server, elapsed());
      vibrate(Number(data.LikesGivenByAPI) > 0 ? 60 : [30, 50, 30]);
      loadView("send");
    } else {
      const [title, msg, retry] = errorInfo(res.status, data);
      renderError(title, msg, retry);
      if (res.status === 401) window.location.href = "/login";
      vibrate([40, 60, 40]);
    }
    output.scrollIntoView({ behavior: scrollBehavior(), block: "start" });
  });

  async function loadSendRecent() {
    const r = await api("/api/history?limit=8");
    renderFeed($("sendRecent"), $("sendRecentEmpty"), r.rows || []);
  }
  $("sendViewAll").addEventListener("click", () => go("history"));

  // ============================================================ JOBS
  const jobForm = $("jobForm");
  $("jobFormToggle").addEventListener("click", () => {
    jobForm.hidden ? openJobForm() : closeJobForm();
  });
  function openJobForm() {
    jobForm.hidden = false;
    $("jobFormToggle").textContent = "Close form";
    $("jobFormToggle").setAttribute("aria-expanded", "true");
    setJobPreview(null);
    $("jobUid").focus();
  }
  function closeJobForm() {
    jobForm.hidden = true;
    jobForm.reset();
    $("jobEditId").value = "";
    $("jobSubmit").textContent = "Create job";
    $("jobFormToggle").textContent = "New job";
    $("jobFormToggle").setAttribute("aria-expanded", "false");
    $("jobFormError").hidden = true;
    $("jobUidWrap").classList.remove("invalid");
    $("jobUid").removeAttribute("aria-invalid");
    $("jobInterval").removeAttribute("aria-invalid");
    setKind("interval");
    $("jobInterval").value = 60;
    $("jobIntervalUnit").value = "1";
    syncCustomSelect($("jobIntervalUnit"));
    $("jobInterval").max = "4320";
    $("jobDaily").value = "09:00";
    $("jobMaxRuns").value = 0;
    $("jobTargetLikes").value = 0;
    $("jobExpiry").value = "";
    $("jobEnabled").checked = true;
    setJobPreview(null);
    $("jobFormToggle").focus();
  }
  jobForm.addEventListener("invalid", (event) => {
    jobError(event.target.id === "jobInterval" ? "Choose an interval between 1 minute and 3 days." : event.target.validationMessage);
  }, true);
  $("jobCancel").addEventListener("click", closeJobForm);

  // Live player detection: name + avatar come from the player API, not a field.
  function setJobPreview(info, uid) {
    const box = $("jobPlayerPreview");
    if (!info || !uid) {
      box.innerHTML = '<span class="avatar sm grey">?</span><span class="player-preview-name muted">Enter a UID to auto-detect</span>';
      return;
    }
    box.innerHTML = `${avatarHtml(uid, info.name, "avatar sm")}<span class="player-preview-name">${esc(info.name || `UID ${uid}`)}</span>`;
  }
  let detectTimer = null;
  let detectSeq = 0;
  $("jobUid").addEventListener("input", () => {
    clearTimeout(detectTimer);
    const uid = $("jobUid").value.trim();
    if (!UID_RE.test(uid)) { setJobPreview(null); return; }
    detectTimer = setTimeout(async () => {
      const seq = ++detectSeq;
      setJobPreview({ name: "" }, uid);
      $("jobPlayerPreview").classList.add("loading");
      try {
        const info = await api(`/api/player/${uid}`);
        if (seq === detectSeq) setJobPreview(info, uid);
      } catch {
        if (seq === detectSeq) setJobPreview({ name: "" }, uid);
      } finally {
        if (seq === detectSeq) $("jobPlayerPreview").classList.remove("loading");
      }
    }, 350);
  });

  function setKind(kind) {
    $$("#jobKindSeg .seg-btn").forEach((button) => {
      button.classList.toggle("active", button.dataset.kind === kind);
      button.setAttribute("aria-pressed", String(button.dataset.kind === kind));
    });
    $("jobIntervalField").hidden = kind !== "interval";
    $("jobDailyField").hidden = kind !== "daily";
    $("jobInterval").disabled = kind !== "interval";
    $("jobIntervalUnit").disabled = kind !== "interval";
    syncCustomSelect($("jobIntervalUnit"));
    $("jobDaily").disabled = kind !== "daily";
  }
  $("jobIntervalUnit").addEventListener("change", () => {
    $("jobInterval").max = String(4320 / Number($("jobIntervalUnit").value));
  });
  function jobError(message, field) {
    $("jobFormError").textContent = message;
    $("jobFormError").hidden = false;
    if (field) { field.setAttribute("aria-invalid", "true"); field.focus(); }
  }
  $$("#jobKindSeg .seg-btn").forEach((b) => b.addEventListener("click", () => setKind(b.dataset.kind)));

  jobForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if ($("jobSubmit").disabled) return;
    $("jobFormError").hidden = true;
    const editId = $("jobEditId").value;
    const uid = $("jobUid").value.trim();
    if (!UID_RE.test(uid)) { jobError("Player UID must be 5–15 digits.", $("jobUid")); $("jobUidWrap").classList.add("invalid"); return; }
    $("jobUidWrap").classList.remove("invalid");
    $("jobUid").removeAttribute("aria-invalid");

    const kind = document.querySelector("#jobKindSeg .seg-btn.active").dataset.kind;
    const intervalMinutes = kind === "interval" ? Number($("jobInterval").value) * Number($("jobIntervalUnit").value) : 60;
    if (!Number.isInteger(intervalMinutes) || intervalMinutes < 1 || intervalMinutes > 4320) {
      jobError("Choose an interval between 1 minute and 3 days.", $("jobInterval"));
      return;
    }
    $("jobInterval").removeAttribute("aria-invalid");
    const payload = {
      uid,
      server: $("jobServer").value,
      kind,
      interval_minutes: intervalMinutes,
      daily_time: $("jobDaily").value || "09:00",
      max_runs: Number($("jobMaxRuns").value) || 0,
      target_likes: Number($("jobTargetLikes").value) || 0,
      expires_at: $("jobExpiry").value || "",
      enabled: $("jobEnabled").checked,
      note: $("jobNote").value.trim(),
    };
    $("jobSubmit").disabled = true;
    $("jobCancel").disabled = true;
    $("jobFormToggle").disabled = true;
    try {
      if (editId) {
        await api(`/api/jobs/${editId}`, { method: "PATCH", json: payload });
        toast("Job updated");
      } else {
        await api("/api/jobs", { method: "POST", json: payload });
        toast("Job created");
      }
      closeJobForm();
      await loadView("jobs", true);
      $("jobFormToggle").disabled = false;
      $("jobFormToggle").focus();
    } catch (err) { if (err.code !== 401) jobError(err.message); }
    finally {
      $("jobSubmit").disabled = false;
      $("jobCancel").disabled = false;
      $("jobFormToggle").disabled = false;
    }
  });

  function scheduleText(job) {
    if (job.kind === "daily") return `daily at ${esc(job.daily_time)} PKT`;
    const m = job.interval_minutes;
    if (m % 1440 === 0) return `every ${m / 1440 === 1 ? "" : m / 1440 + " "}day${m / 1440 > 1 ? "s" : ""}`;
    if (m % 60 === 0) return `every ${m / 60 === 1 ? "" : m / 60 + " "}hour${m / 60 > 1 ? "s" : ""}`;
    return `every ${m} min`;
  }

  let jobsSignature = "";
  async function loadJobs(force = false) {
    const data = await api("/api/jobs");
    const jobs = data.jobs || [];
    $("jobsEmpty").style.display = jobs.length ? "none" : "";
    $("jobsBadge").hidden = !data.stats || !data.stats.active;
    if (data.stats) $("jobsBadge").textContent = data.stats.active;
    const runAllBtn = $("runAllJobs");
    if (runAllBtn) {
      runAllBtn.disabled = !!data.run_all;
      const label = runAllBtn.querySelector("span");
      if (label) label.textContent = data.run_all ? "Running all…" : "Run all active";
    }

    const signature = JSON.stringify(jobs);
    if (!force && (signature === jobsSignature || $("jobList").contains(document.activeElement))) {
      for (const id of expandedJobs) await loadJobLogs(id);
      return;
    }
    jobsSignature = signature;
    const existingIds = new Set(jobs.map((job) => job.id));
    expandedJobs.forEach((id) => { if (!existingIds.has(id)) expandedJobs.delete(id); });
    $("jobList").innerHTML = jobs.map((j) => {
      const running = j.running;
      const nextHtml = running
        ? '<span class="job-next">running now…</span>'
        : j.enabled
          ? `<span class="job-next countdown" data-countdown="${j.next_run || 0}"></span>`
          : '<span class="job-next" style="color:var(--subtle)">paused</span>';
      const lastHtml = j.last_run
        ? (j.last_ok === 1 ? `<b class="h-likes pos">+${fmt(j.last_given)}</b>` : j.last_ok === 0 ? '<b class="h-likes neg">failed</b>' : "—")
        : '<span class="muted">—</span>';
      const runsHtml = `${fmt(j.runs_done)}${j.max_runs > 0 ? ` / ${fmt(j.max_runs)}` : ""}`;
      const totalHtml = j.last_likes_after
        ? `<span title="Last successful run: ${fmt(j.last_likes_before)} → ${fmt(j.last_likes_after)}">${fmt(j.last_likes_after)}</span>`
        : '<span class="muted">—</span>';
      const totalSub = j.last_likes_after
        ? `<p class="stat-sub">${fmt(j.last_likes_before)} → ${fmt(j.last_likes_after)}</p>`
        : '<p class="stat-sub">no runs yet</p>';
      const targetHtml = j.target_likes > 0 ? `<span class="badge info">${icon("heart")} stop @ ${fmt(j.target_likes)}</span>` : "";
      const expired = j.expires_at && (Date.now() / 1000) >= j.expires_at;
      const expiryHtml = j.expires_at ? `<span class="badge ${expired ? "warn" : "info"}">${icon("calendar")} ${expired ? "expired" : "expires"} ${fmtDay(j.expires_at)}</span>` : "";
      const title = j.player || j.name || `UID ${j.uid}`;
      return `<div class="job-card ${j.enabled ? "" : "paused"}" data-job="${j.id}">
        <div class="job-top">
          ${avatarHtml(j.uid, title, "avatar sm job-avatar")}
          <div class="job-id">
            <div class="job-name" title="${esc(title)}">${esc(title)}</div>
            <div class="job-target">${esc(j.uid)} · <span class="srv-chip">${esc(j.server)}</span></div>
          </div>
          <label class="switch" title="${j.enabled ? "Pause" : "Enable"}">
            <input type="checkbox" data-act="toggle" aria-label="Enable ${esc(title)}" ${j.enabled ? "checked" : ""}>
            <span class="track"></span>
          </label>
        </div>
        <div class="job-meta">
          <span class="badge info">${icon("clock")} ${scheduleText(j)}</span>
          ${targetHtml}
          ${expiryHtml}
          ${j.enabled ? "" : '<span class="badge warn">paused</span>'}
          ${j.running ? '<span class="badge success">running</span>' : ""}
        </div>
        <div class="job-sched">Next: ${nextHtml}</div>
        <div class="job-stats">
          <div class="job-stat"><p class="stat-label">Runs</p><p class="stat-value">${runsHtml}</p></div>
          <div class="job-stat"><p class="stat-label">Today</p><p class="stat-value"><b class="h-likes pos">+${fmt(j.today_likes || 0)}</b></p><p class="stat-sub">${j.last_run ? `last run ${lastHtml}` : "no runs yet"}</p></div>
          <div class="job-stat"><p class="stat-label">Total likes</p><p class="stat-value">${totalHtml}</p>${totalSub}</div>
        </div>
        ${j.note ? `<p class="note small">${esc(j.note)}</p>` : ""}
        <div class="job-actions">
          <button class="btn small" data-act="run" title="Run now" aria-label="Run now" ${running ? "disabled" : ""}>${icon("play")}</button>
          <button class="btn small" data-act="logs" title="Logs" aria-label="Logs" aria-expanded="${expandedJobs.has(j.id)}" aria-controls="job-logs-${j.id}">${icon("logs")}</button>
          <button class="btn small" data-act="edit" title="Edit" aria-label="Edit">${icon("edit")}</button>
          <button class="btn small danger" data-act="delete" title="Delete" aria-label="Delete">${icon("trash")}</button>
        </div>
        <div class="job-logs" id="job-logs-${j.id}" data-logs="${j.id}" ${expandedJobs.has(j.id) ? "" : "hidden"}>
          <h4>Run history</h4><div class="loglist-sm" data-logbody="${j.id}">Loading…</div>
        </div>
      </div>`;
    }).join("");

    tickCountdowns();
    for (const id of expandedJobs) await loadJobLogs(id);
  }

  $("runAllJobs").addEventListener("click", async () => {
    const btn = $("runAllJobs");
    if (btn.disabled) return;
    if (!(await confirmBox("Run all active jobs?", "Every enabled cron job will run now, one by one. Paused and expired jobs are skipped.", "Run all"))) return;
    btn.disabled = true;
    try {
      const data = await api("/api/jobs/run-all", { method: "POST" });
      const skipped = (data.skipped || []).length;
      toast(`Run all started — ${data.count} job(s) queued${skipped ? `, ${skipped} skipped` : ""}`);
      await loadView("jobs", true);
    } catch (err) { if (err.code !== 401) toast(err.message); }
    finally { btn.disabled = false; }
  });

  $("jobList").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-act]");
    if (!btn) return;
    const card = btn.closest("[data-job]");
    const jobId = Number(card.dataset.job);
    const act = btn.dataset.act;
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      if (act === "run") {
        await api(`/api/jobs/${jobId}/run`, { method: "POST" });
        toast("Job started");
        await loadView("jobs", true);
      } else if (act === "delete") {
        const job = await api(`/api/jobs/${jobId}/logs`).catch(() => null);
        const name = (job && job.job && job.job.name) || `#${jobId}`;
        if (!(await confirmBox("Delete job?", `“${name}” and its run logs will be removed.`, "Delete"))) return;
        await api(`/api/jobs/${jobId}`, { method: "DELETE" });
        toast("Job deleted");
        await loadView("jobs", true);
        $("jobFormToggle").focus();
      } else if (act === "edit") {
        const data = await api(`/api/jobs/${jobId}/logs`);
        fillJobForm(data.job);
        openJobForm();
        window.scrollTo({ top: 0, behavior: scrollBehavior() });
      } else if (act === "logs") {
        if (expandedJobs.has(jobId)) expandedJobs.delete(jobId);
        else expandedJobs.add(jobId);
        const expanded = expandedJobs.has(jobId);
        btn.setAttribute("aria-expanded", String(expanded));
        card.querySelector(".job-logs").hidden = !expanded;
        if (expanded) await loadJobLogs(jobId);
      }
    } catch (err) { if (err.code !== 401) toast(err.message); }
    finally {
      btn.disabled = false;
      if (!btn.isConnected && act !== "delete") {
        const replacement = document.querySelector(`[data-job="${jobId}"] [data-act="${act}"]`);
        if (replacement && !replacement.disabled) replacement.focus();
        else $("jobFormToggle").focus();
      }
    }
  });

  $("jobList").addEventListener("change", async (e) => {
    const input = e.target.closest('input[data-act="toggle"]');
    if (!input) return;
    if (input.disabled) return;
    const jobId = Number(input.closest("[data-job]").dataset.job);
    const enabled = input.checked;
    input.disabled = true;
    try {
      await api(`/api/jobs/${jobId}`, { method: "PATCH", json: { enabled } });
      toast(enabled ? "Job enabled" : "Job paused");
    } catch (err) { input.checked = !enabled; if (err.code !== 401) toast(err.message); }
    finally {
      input.disabled = false;
      await loadView("jobs", true);
      const replacement = document.querySelector(`[data-job="${jobId}"] [data-act="toggle"]`);
      if (replacement) replacement.focus();
    }
  });

  function fillJobForm(j) {
    $("jobEditId").value = j.id;
    $("jobUid").value = j.uid;
    setJobPreview({ name: j.player || j.name }, j.uid);
    $("jobServer").value = j.server;
    $("jobMaxRuns").value = j.max_runs || 0;
    $("jobTargetLikes").value = j.target_likes || 0;
    $("jobExpiry").value = toDateInput(j.expires_at);
    $("jobNote").value = j.note || "";
    $("jobEnabled").checked = !!j.enabled;
    setKind(j.kind);
    if (j.kind === "daily") {
      $("jobDaily").value = j.daily_time || "09:00";
    } else {
      const m = j.interval_minutes || 60;
      let unit = "1", val = m;
      if (m % 1440 === 0) { unit = "1440"; val = m / 1440; }
      else if (m % 60 === 0) { unit = "60"; val = m / 60; }
      $("jobInterval").value = val;
      $("jobIntervalUnit").value = unit;
      $("jobInterval").max = String(4320 / Number(unit));
    }
    $("jobFormError").hidden = true;
    $("jobSubmit").textContent = "Save changes";
    syncCustomSelect($("jobServer"));
    syncCustomSelect($("jobIntervalUnit"));
  }

  async function loadJobLogs(jobId) {
    try {
      const data = await api(`/api/jobs/${jobId}/logs?limit=12`);
      const body = document.querySelector(`[data-logbody="${jobId}"]`);
      const wrap = document.querySelector(`[data-logs="${jobId}"]`);
      if (!body || !wrap) return;
      wrap.hidden = !expandedJobs.has(jobId);
      body.innerHTML = (data.logs || []).length ? `<ul class="loglist">${data.logs.map((l) => {
        const detail = /(^|\s)(external|local)=/.test(l.detail || "") ? "" : (l.detail || "");
        return `
          <li class="${l.ok ? "ok" : "error"}">
            <span class="log-time">${fmtDateTime(l.ts)}</span>
            <span class="log-msg">${l.ok ? `+${fmt(l.given)} likes` : "Failed"} · ${esc(l.duration_s)}s${detail ? ` · ${esc(detail)}` : ""}</span>
          </li>`;
      }).join("")}</ul>` : '<p class="empty">No runs logged yet.</p>';
    } catch (error) {
      const body = document.querySelector(`[data-logbody="${jobId}"]`);
      if (body) body.textContent = error.message || "Unable to load run history.";
    }
  }

  function tickCountdowns() {
    $$("[data-countdown]").forEach((n) => {
      const left = Number(n.dataset.countdown) - Date.now() / 1000;
      n.textContent = left <= 0 ? "due any moment…" : `in ${fmtDuration(left)} (${fmtDateTime(Number(n.dataset.countdown))})`;
    });
  }
  setInterval(tickCountdowns, 1000);

  // ============================================================ HISTORY
  let searchDebounce;
  let historyRequest = 0;
  async function requestHistory() {
    viewErrors.delete("history");
    try { await loadHistory(); }
    catch (error) { if (error.code !== 401) viewErrors.set("history", error.message); }
    showViewState("history");
  }
  $("histSearch").addEventListener("input", () => {
    historyRequest++;
    clearTimeout(searchDebounce);
    searchDebounce = setTimeout(() => { hist.page = 1; requestHistory(); }, 350);
  });
  ["histServer", "histSource", "histDays", "histPageSize"].forEach((id) =>
    $(id).addEventListener("change", () => { hist.page = 1; hist.size = Number($("histPageSize").value); requestHistory(); }));
  $("histPrev").addEventListener("click", () => { if (hist.page > 1) { hist.page--; requestHistory(); } });
  $("histNext").addEventListener("click", () => {
    if (hist.page * hist.size < hist.total) { hist.page++; requestHistory(); }
  });

  async function loadHistory() {
    const requestId = ++historyRequest;
    const params = new URLSearchParams({
      limit: hist.size,
      offset: (hist.page - 1) * hist.size,
    });
    const q = $("histSearch").value.trim();
    if (q) params.set("q", q);
    if ($("histServer").value) params.set("server", $("histServer").value);
    if ($("histSource").value) params.set("source", $("histSource").value);
    if ($("histDays").value !== "0") params.set("days", $("histDays").value);

    let data;
    try { data = await api(`/api/history?${params}`); }
    catch (error) { if (requestId !== historyRequest) return; throw error; }
    if (requestId !== historyRequest) return;
    const lastPage = Math.max(1, Math.ceil(data.total / hist.size));
    if (hist.page > lastPage) { hist.page = lastPage; return loadHistory(); }
    hist.total = data.total;
    hist.rows = data.rows;
    const rows = data.rows || [];
    $("historyEmpty").style.display = rows.length ? "none" : "";
    $("historyBody").innerHTML = rows.map((r) => `<tr>
      <td class="td-num muted">${fmtDateTime(r.ts)}</td>
      <td><div class="td-player">${avatarHtml(r.uid, r.player, "avatar xs")}<span class="td-player-text"><b data-player-name data-player-uid="${esc(r.uid)}">${esc(r.player || "Unknown")}</b><div class="muted small">${esc(r.uid)}</div></span></div></td>
      <td><span class="srv-chip">${esc(r.server)}</span></td>
      <td class="td-num"><b class="${r.given > 0 ? "h-likes pos" : r.ok ? "h-likes zero" : "h-likes neg"}">${r.ok ? (r.given > 0 ? `+${fmt(r.given)}` : "0") : "Failed"}</b></td>
      <td class="td-num muted">${fmt(r.likes_before)} → <b class="h-after">${fmt(r.likes_after)}</b></td>
      <td>${r.source === "job" ? `<span class="src-chip job">job${r.job_id ? " #" + r.job_id : ""}</span>` : '<span class="src-chip">manual</span>'}</td>
      <td><div class="td-actions">
        <button class="icon-btn" data-resend="${esc(r.uid)}|${esc(r.server)}" title="Send again" aria-label="Send again to ${esc(r.player || r.uid)}">${icon("refresh")}</button>
        <button class="icon-btn" data-delhist="${Number(r.id)}" title="Delete record" aria-label="Delete record for ${esc(r.player || r.uid)}">${icon("trash")}</button>
      </div></td>
    </tr>`).join("");
    hydrateNames($("historyBody"));

    const pages = Math.max(1, Math.ceil(hist.total / hist.size));
    $("histPageInfo").textContent = hist.total
      ? `page ${hist.page} / ${pages} · ${fmt(hist.total)} records` : "0 records";
    $("histPrev").disabled = hist.page <= 1;
    $("histNext").disabled = hist.page >= pages;
    renderHistTop();
  }

  // Top 10 accounts (all time, with today's summed total per account).
  // Independent of the history filters; a stats failure never breaks History.
  async function renderHistTop() {
    let stats;
    try { stats = await api("/api/stats"); } catch (error) { return; }
    const players = (stats.top_players || []).slice(0, 10);
    $("histTopEmpty").style.display = players.length ? "none" : "";
    $("histTopBody").innerHTML = players.map((p, i) => `<tr>
      <td class="td-num muted">${i + 1}</td>
      <td><div class="td-player">${avatarHtml(p.uid, p.player, "avatar xs")}<span class="td-player-text"><b data-player-name data-player-uid="${esc(p.uid)}">${esc(p.player || "Unknown")}</b><div class="muted small">${esc(p.uid)}</div></span></div></td>
      <td><span class="srv-chip">${esc(p.server)}</span></td>
      <td class="td-num"><b class="h-likes pos">+${fmt(p.today_likes || 0)}</b></td>
      <td class="td-num"><b class="h-likes pos">+${fmt(p.likes)}</b></td>
      <td class="td-num">${fmt(p.runs)}</td>
    </tr>`).join("");
    hydrateNames($("histTopBody"));
  }

  $("historyBody").addEventListener("click", async (e) => {
    const resend = e.target.closest("[data-resend]");
    if (resend) {
      const [uid, server] = resend.dataset.resend.split("|");
      go("send");
      uidInput.value = uid;
      setServer(server);
      setUidError(null);
      toast("UID filled — tap Send");
      return;
    }
    const del = e.target.closest("[data-delhist]");
    if (del) {
      const id = del.dataset.delhist;
      if (!(await confirmBox("Delete record?", "This history entry will be removed.", "Delete"))) return;
      try { await api(`/api/history?id=${id}`, { method: "DELETE" }); toast("Deleted"); await requestHistory(); $("histSearch").focus(); }
      catch (err) { if (err.code !== 401) toast(err.message); }
    }
  });

  $("wipeHistory").addEventListener("click", async () => {
    if (!(await confirmBox("Wipe all history?", "Every recorded like run will be permanently deleted. Jobs are kept.", "Wipe"))) return;
    try { await api("/api/history?all=1", { method: "DELETE" }); toast("History wiped"); hist.page = 1; await requestHistory(); }
    catch (err) { if (err.code !== 401) toast(err.message); }
  });

  // ============================================================ ACCOUNTS
  $("accRefresh").addEventListener("click", () => triggerRefresh(false));
  $("accForce").addEventListener("click", () => triggerRefresh(true));

  async function loadAccounts() {
    const data = await api("/api/accounts");
    const t = data.tokens;
    const ready = Math.max(0, t.valid - t.expiring_soon);
    $("tokenSummary").textContent = t.cached ? `${fmt(t.valid)} valid, including ${fmt(t.expiring_soon)} expiring soon · ${fmt(t.expired)} expired` : "No tokens cached yet";
    const total = Math.max(1, t.cached);
    const segs = [
      ["m-valid", ready, "Ready >1h"],
      ["m-expiring", t.expiring_soon, "Expiring <1h"],
      ["m-expired", t.expired, "Expired"],
    ];
    $("tokenMeter").innerHTML = segs.map(([cls, val]) =>
      `<span class="${cls}" style="width:${(val / total) * 100}%"></span>`).join("");
    $("tokenLegend").innerHTML = segs.map(([cls, val, label]) =>
      `<span><i class="${cls}"></i>${label}: <b>${fmt(val)}</b></span>`).join("");

    $("accountGrid").innerHTML = (data.groups || []).map((g) => {
      const cov = pct(g.tokens_valid, Math.max(1, g.accounts));
      return `<div class="account-card ${g.exists ? "" : "missing"}">
        <div class="job-top">
          <div>
            <div class="job-name">${esc(g.label)}</div>
            <div class="account-file">${esc(g.file)}</div>
          </div>
          ${g.exists ? "" : '<span class="badge warn">file missing</span>'}
        </div>
        <div class="account-nums">
          <div class="stat-box"><p class="stat-label">Accounts</p><p class="stat-value">${fmt(g.accounts)}</p></div>
          <div class="stat-box"><p class="stat-label">Tokens ready</p><p class="stat-value">${fmt(g.tokens_valid)}</p></div>
        </div>
        <div class="meter"><span class="m-valid" style="width:${cov}%"></span><span class="m-missing" style="width:${100 - cov}%"></span></div>
        <div class="meter-legend"><span><i class="m-valid"></i>${cov}% covered</span><span><i class="m-missing"></i>${fmt(g.tokens_missing)} missing</span></div>
        <div class="job-meta">${g.servers.map((s) => `<span class="srv-chip">${esc(s)}</span>`).join("")}</div>
      </div>`;
    }).join("");
  }

  // ============================================================ ANALYTICS
  const an = { kind: "month", weekKey: null, monthKey: null, data: null, periodReq: 0, uidReq: 0, uid: null };

  async function loadAnalytics() {
    const data = await api("/api/analytics");
    if (currentView !== "analytics") return;
    an.data = data;
    const overview = data.overview || {};
    const periods = data.periods || {};
    renderAnalyticsOverview(overview);
    const weeks = periods.weeks || [];
    const months = periods.months || [];
    if (!an.weekKey || !weeks.some((p) => p.key === an.weekKey)) {
      const current = weeks.find((p) => p.current) || weeks[weeks.length - 1];
      an.weekKey = current ? current.key : null;
    }
    if (!an.monthKey || !months.some((p) => p.key === an.monthKey)) {
      const current = months.find((p) => p.current) || months[months.length - 1];
      an.monthKey = current ? current.key : null;
    }
    fillPeriodSelect($("anWeekSelect"), weeks, an.weekKey);
    fillPeriodSelect($("anMonthSelect"), months, an.monthKey);
    renderPeriodHistory("week", weeks, $("anWeekChart"), $("anWeekSummary"));
    renderPeriodHistory("month", months, $("anMonthChart"), $("anMonthSummary"));
    renderAnalyticsUids(overview.by_uid || []);
    const key = an.kind === "week" ? an.weekKey : an.monthKey;
    if (key) await loadAnalyticsPeriod(an.kind, key, true);
    if (an.uid) await loadAnalyticsUid(an.uid.uid, an.uid.server, true);
  }

  function renderAnalyticsOverview(o) {
    const period = (name) => o[name] || { likes: 0, runs: 0, label: "—" };
    const today = period("today");
    const week = period("week");
    const fifteen = period("period15");
    const month = period("month");
    const all = o.all_time || {};
    $("anToday").textContent = fmt(today.likes);
    $("anTodaySub").textContent = `${fmt(today.runs)} runs today`;
    $("anWeek").textContent = fmt(week.likes);
    $("anWeekSub").textContent = `${week.label} · ${fmt(week.runs)} runs`;
    $("anPeriod15").textContent = fmt(fifteen.likes);
    $("anPeriod15Sub").textContent = `${fifteen.label} · ${fmt(fifteen.runs)} runs`;
    $("anMonth").textContent = fmt(month.likes);
    $("anMonthSub").textContent = `${month.label} · ${fmt(month.runs)} runs`;
    $("anAllTime").textContent = fmt(all.likes);
    $("anAllTimeSub").textContent = `${fmt(all.runs)} runs${all.first_ts ? ` · since ${fmtDay(all.first_ts)}` : ""}`;
    $("anUpdated").textContent = `${o.timezone || "Asia/Karachi"} · updated ${new Date().toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}`;
  }

  function fillPeriodSelect(select, items, selected) {
    select.innerHTML = items.map((p) =>
      `<option value="${esc(p.key)}">${esc(p.label)}${p.current ? " (current)" : ""}</option>`).join("");
    if (selected && items.some((p) => p.key === selected)) select.value = selected;
    syncCustomSelect(select);
  }

  function renderBars(listEl, items, labelFn, valueFn) {
    const max = Math.max(1, ...items.map(valueFn));
    listEl.innerHTML = items.length ? items.map((p) => {
      const value = valueFn(p);
      const height = value > 0 ? Math.max(2, Math.round((value / max) * 100)) : 0;
      return `<div class="bcol" aria-label="${esc(p.label || "")}: ${fmt(value)} likes">
        <span class="bval">${fmt(value)}</span>
        <div class="btrack" aria-hidden="true"><div class="bfill ${value ? "" : "zero"}" style="--bar-size:${height}%"></div></div>
        <span class="blabel">${esc(labelFn(p))}</span>
      </div>`;
    }).join("") : `<p class="empty chart-empty">No activity in this range yet.</p>`;
  }

  function shortPeriodLabel(kind, item) {
    if (kind === "month") {
      return new Date(`${item.key}-01T12:00:00`).toLocaleDateString(undefined, { month: "short" });
    }
    return new Date(`${item.key}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }

  function renderPeriodHistory(kind, items, chartEl, summaryEl) {
    const recent = items.slice(-12);
    renderLineChart(chartEl, recent, {
      label: (p) => shortPeriodLabel(kind, p),
      full: (p) => p.label || shortPeriodLabel(kind, p),
      value: (p) => p.likes,
      title: kind === "week" ? "Weekly likes history" : "Monthly likes history",
    });
    const total = items.reduce((sum, p) => sum + p.likes, 0);
    summaryEl.textContent = items.length
      ? `${fmt(total)} likes across ${fmt(items.length)} ${kind === "week" ? "weeks" : "months"} · select a period to inspect it`
      : "No history yet.";
  }

  function renderAnalyticsUids(rows) {
    const term = $("anSearch").value.trim().toLowerCase();
    // Default view: the Top 10 accounts (rows arrive sorted by all-time
    // likes, biggest first). Searching searches every account, not just
    // the top 10, so any UID can still be found.
    const filtered = term ? rows.filter((r) =>
      r.uid.includes(term)
      || (r.player || "").toLowerCase().includes(term)
      || (r.server || "").toLowerCase().includes(term)) : rows.slice(0, 10);
    $("anUidEmpty").textContent = rows.length ? "No UID matches your search." : "No likes recorded yet.";
    $("anUidEmpty").style.display = filtered.length ? "none" : "";
    $("anUidBody").innerHTML = filtered.map((r) => `<tr class="an-row" data-uid="${esc(r.uid)}" data-server="${esc(r.server)}" tabindex="0" role="button" title="View ${esc(r.player || r.uid)} history">
      <td class="td-num">${esc(r.uid)}</td>
      <td><div class="td-player">${avatarHtml(r.uid, r.player, "avatar xs")}<span class="td-player-text" data-player-name data-player-uid="${esc(r.uid)}">${esc(r.player || "Unknown")}</span></div></td>
      <td><span class="srv-chip">${esc(r.server)}</span></td>
      <td class="td-num">${fmt(r.today)}</td>
      <td class="td-num">${fmt(r.week)}</td>
      <td class="td-num">${fmt(r.period15)}</td>
      <td class="td-num">${fmt(r.month)}</td>
      <td class="td-num h-likes pos">+${fmt(r.all_time)}</td>
    </tr>`).join("");
    hydrateNames($("anUidBody"));
    const sum = (key) => filtered.reduce((total, row) => total + Number(row[key] || 0), 0);
    $("anUidTotals").innerHTML = filtered.length ? `<tr class="an-totals">
      <td colspan="3">${term ? "Matching" : (rows.length > 10 ? "Top 10 UIDs" : "All UIDs")} · ${fmt(filtered.length)}</td>
      <td class="td-num">${fmt(sum("today"))}</td>
      <td class="td-num">${fmt(sum("week"))}</td>
      <td class="td-num">${fmt(sum("period15"))}</td>
      <td class="td-num">${fmt(sum("month"))}</td>
      <td class="td-num h-likes pos">+${fmt(sum("all_time"))}</td>
    </tr>` : "";
  }

  async function loadAnalyticsPeriod(kind, key, quiet) {
    const requestId = ++an.periodReq;
    let data;
    try {
      data = await api(`/api/analytics/period?kind=${encodeURIComponent(kind)}&key=${encodeURIComponent(key)}`);
    } catch (error) {
      if (!quiet) throw error;
      return;
    }
    if (requestId !== an.periodReq || currentView !== "analytics") return;
    renderPeriodDetail(data);
  }

  function renderPeriodDetail(data) {
    $("anPeriodTitle").textContent = data.kind === "week" ? "Week detail" : "Month detail";
    $("anPeriodRange").textContent = data.label || "—";
    $("anPeriodKind").textContent = data.kind === "week" ? "Calendar week" : "Calendar month";
    $("anPeriodLikes").textContent = fmt(data.likes);
    $("anPeriodRuns").textContent = fmt(data.runs);
    $("anPeriodPlayers").textContent = fmt(data.players);
    renderLineChart($("anPeriodChart"), data.daily || [], {
      label: (d) => new Date(`${d.day}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" }),
      full: (d) => new Date(`${d.day}T12:00:00`).toLocaleDateString(undefined, { month: "long", day: "numeric", year: "numeric" }),
      value: (d) => d.likes,
      title: `${data.kind === "week" ? "Week" : "Month"} detail daily likes`,
    });
    const rows = data.by_uid || [];
    $("anPeriodEmpty").style.display = rows.length ? "none" : "";
    $("anPeriodBody").innerHTML = rows.map((r) => `<tr>
      <td class="td-num">${esc(r.uid)}</td>
      <td><div class="td-player">${avatarHtml(r.uid, r.player, "avatar xs")}<span class="td-player-text" data-player-name data-player-uid="${esc(r.uid)}">${esc(r.player || "Unknown")}</span></div></td>
      <td><span class="srv-chip">${esc(r.server)}</span></td>
      <td class="td-num h-likes pos">+${fmt(r.likes)}</td>
      <td class="td-num">${fmt(r.runs)}</td>
      <td class="td-num muted">${r.last_ts ? fmtDateTime(r.last_ts) : "—"}</td>
    </tr>`).join("");
    hydrateNames($("anPeriodBody"));
  }

  async function loadAnalyticsUid(uid, server, quiet, knownName) {
    const requestId = ++an.uidReq;
    // Show the card instantly with what the row already knows; the stats
    // and chart fill in when the (now single-query) request lands, so a
    // click never feels like a multi-second wait.
    an.uid = { uid, server };
    $("anUidCard").hidden = false;
    $("anUidTitle").textContent = knownName || `UID ${uid}`;
    $("anUidTitle").dataset.playerName = "";
    $("anUidTitle").dataset.playerUid = uid;
    $("anUidSub").textContent = `UID ${uid}${server ? ` · ${server}` : ""} · loading…`;
    $("anUidStats").innerHTML = ["Today", "This week", "15 days", "This month", "All time"]
      .map((label) => `<div class="stat-box"><p class="stat-label">${label}</p><p class="stat-value">…</p></div>`).join("");
    $("anUidChart").innerHTML = `<p class="empty chart-empty">Loading history…</p>`;
    let data;
    try {
      const params = new URLSearchParams({ uid });
      if (server) params.set("server", server);
      data = await api(`/api/analytics/uid?${params}`);
    } catch (error) {
      if (requestId === an.uidReq && !quiet) {
        $("anUidSub").textContent = `UID ${uid}${server ? ` · ${server}` : ""}`;
        $("anUidChart").innerHTML = `<p class="empty chart-empty">Could not load this player. Try again.</p>`;
        throw error;
      }
      return;
    }
    if (requestId !== an.uidReq || currentView !== "analytics") return;
    an.uid = { uid, server };
    $("anUidCard").hidden = false;
    $("anUidTitle").textContent = data.player || `UID ${uid}`;
    $("anUidTitle").dataset.playerName = "";
    $("anUidTitle").dataset.playerUid = uid;
    hydrateNames($("anUidCard"));
    $("anUidSub").textContent = `UID ${uid}${data.server ? ` · ${data.server}` : ""}${data.first_ts ? ` · since ${fmtDay(data.first_ts)}` : ""}`;
    const stats = [
      ["Today", data.today], ["This week", data.week], ["15 days", data.period15],
      ["This month", data.month], ["All time", data.all_time],
    ];
    $("anUidStats").innerHTML = stats.map(([label, value]) =>
      `<div class="stat-box"><p class="stat-label">${label}</p><p class="stat-value">${fmt(value)}</p></div>`).join("");
    renderBars($("anUidChart"), (data.weeks || []).slice(-12),
      (p) => new Date(`${p.key}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" }),
      (p) => p.likes);
  }

  $("anSearch").addEventListener("input", () => {
    if (an.data) renderAnalyticsUids(an.data.overview?.by_uid || []);
  });
  $("anWeekSelect").addEventListener("change", async (event) => {
    an.weekKey = event.target.value;
    an.kind = "week";
    try { await loadAnalyticsPeriod("week", an.weekKey); }
    catch (error) { if (error.code !== 401) toast(error.message); }
  });
  $("anMonthSelect").addEventListener("change", async (event) => {
    an.monthKey = event.target.value;
    an.kind = "month";
    try { await loadAnalyticsPeriod("month", an.monthKey); }
    catch (error) { if (error.code !== 401) toast(error.message); }
  });
  $("anUidBody").addEventListener("click", (event) => {
    const row = event.target.closest("[data-uid]");
    if (!row) return;
    loadAnalyticsUid(row.dataset.uid, row.dataset.server, false, row.querySelector("[data-player-name]")?.textContent?.trim()).catch((error) => {
      if (error.code !== 401) toast(error.message);
    });
  });
  $("anUidBody").addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const row = event.target.closest("[data-uid]");
    if (!row) return;
    event.preventDefault();
    loadAnalyticsUid(row.dataset.uid, row.dataset.server, false, row.querySelector("[data-player-name]")?.textContent?.trim()).catch((error) => {
      if (error.code !== 401) toast(error.message);
    });
  });
  $("anUidShare").addEventListener("click", async () => {
    if (!an.uid) { toast("Select a player first"); return; }
    let share;
    try {
      share = await api("/api/share", { method: "POST", json: { uid: an.uid.uid, server: an.uid.server } });
    } catch (error) {
      if (error.code !== 401) toast(error.message);
      return;
    }
    await copy(share.url, "Share link copied");
  });
  $("anUidClose").addEventListener("click", () => {
    an.uid = null;
    $("anUidCard").hidden = true;
  });

  // ============================================================ LOGS
  function setLogsLive(live) {
    logsAuto = live;
    $("logAuto").innerHTML = `${icon(live ? "pause" : "play")} ${live ? "Pause" : "Resume live"}`;
    $("logAuto").setAttribute("aria-pressed", String(live));
  }
  $("logAuto").addEventListener("click", () => {
    setLogsLive(!logsAuto);
    if (logsAuto) loadView("logs");
  });
  $("logLevel").addEventListener("change", renderLogs);
  $("logCopy").addEventListener("click", () => {
    const level = $("logLevel").value;
    const rows = level ? logBuffer.filter((l) => l.level === level) : logBuffer;
    if (!rows.length) { toast("No log lines to copy"); return; }
    const text = rows.slice(0, 50).map((l) =>
      `${new Date(l.ts * 1000).toLocaleString()} [${l.level}] ${l.src || "app"}: ${l.msg}`
    ).join("\n");
    copy(text, "Copied latest 50 log lines");
  });
  $("logClear").addEventListener("click", () => {
    setLogsLive(false);
    logBuffer = [];
    renderLogs();
    toast("View cleared and paused. Server logs are unchanged.");
  });
  let logBuffer = [];

  async function loadLogs() {
    if (!logsAuto) return;
    const data = await api("/api/logs?limit=200");
    if (!logsAuto) return;
    logBuffer = data.logs || [];
    renderLogs();
  }

  function renderLogs() {
    const level = $("logLevel").value;
    const rows = level ? logBuffer.filter((l) => l.level === level) : logBuffer;
    $("logsEmpty").style.display = rows.length ? "none" : "";
    $("logsEmpty").textContent = logsAuto ? "No log events match this view." : "Live updates paused. Resume to load server logs.";
    $("logList").innerHTML = rows.map((l) => `<li class="${esc(l.level)}">
      <span class="log-time">${new Date(l.ts * 1000).toLocaleTimeString()}</span>
      <span class="log-src">${esc(l.src || "app")}</span>
      <span class="log-msg">${esc(l.msg)}</span>
    </li>`).join("");
  }

  // ============================================================ SETTINGS
  $("copyExample").addEventListener("click", () => copy($("exampleUrl").textContent, "URL copied"));

  async function loadSettings() {
    $("baseUrl").textContent = BASE_URL;
    const s = await api("/api/status");
    applyStatus(s);
    $("dailyLimit").textContent = `${fmt(s.daily_limit)} / day / IP`;
    $("aboutVersion").textContent = `v${s.version}`;
    $("aboutScheduler").textContent = s.scheduler.started ? "running" : "stopped";
  }

  $("dzClearCache").addEventListener("click", async () => {
    if (!(await confirmBox("Clear like cache?", "Accounts will be able to like the same players again.", "Clear"))) return;
    try { await api("/api/clear-cache", { method: "POST" }); toast("Like cache cleared"); }
    catch (e) { if (e.code !== 401) toast(e.message); }
  });
  $("dzResetQuotas").addEventListener("click", async () => {
    if (!(await confirmBox("Reset IP quotas?", "All per-IP daily counters go back to zero.", "Reset"))) return;
    try { await api("/api/reset-quotas", { method: "POST" }); toast("Quotas reset"); }
    catch (e) { if (e.code !== 401) toast(e.message); }
  });
  $("dzWipeHistory").addEventListener("click", () => $("wipeHistory").click());

  // ============================================================ polling
  let pollTick = 0;
  setInterval(() => {
    if (document.hidden) return;
    pollTick++;
    if (currentView === "dashboard" && pollTick % 3 === 0) loadView();
    if (currentView === "analytics" && pollTick % 3 === 0) loadView();
    if (currentView === "jobs" && pollTick % 4 === 0) loadView();
    if (currentView === "logs") loadView();
    if (currentView === "accounts" && pollTick % 12 === 0) loadView();
    if (pollTick % 6 === 0) refreshStatus();
  }, 5000);

  // offline indicator
  window.addEventListener("online", () => { refreshStatus(); loadView(); });
  window.addEventListener("offline", () => setPill(false, "Offline"));

  // ------------------------------------------------------------ boot
  updateAccessLinks();
  $("pageTitle").tabIndex = -1;
  setKind("interval");
  setLogsLive(true);
  activateView(routeFromHash());
  if (currentView !== "dashboard" && currentView !== "settings") refreshStatus();
})();
