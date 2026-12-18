/* Pasargard custom admin panel — vanilla JS, same-origin API /api/panel/ */
const $ = (id) => document.getElementById(id);
const GB = 1024 ** 3;
let token = localStorage.getItem("pg_panel_token") || "";
let adminName = localStorage.getItem("pg_panel_admin") || "";
let usersOffset = 0;
const PAGE = 20;
let currentUser = null; // user detail object
let groupsCache = null;

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
function fmtGB(bytes) {
  if (bytes == null) return "نامحدود";
  return (bytes / GB).toFixed(2) + " GB";
}
function fmtDate(iso) {
  if (!iso) return "—";
  try { return new Date(iso).toLocaleDateString("fa-IR"); } catch (e) { return iso; }
}
function fmtDateTime(iso) {
  if (!iso) return "—";
  try { return new Date(iso).toLocaleString("fa-IR"); } catch (e) { return iso; }
}
function show(el, on) { el.classList.toggle("hidden", !on); }
function showError(el, msg) { el.textContent = msg; show(el, true); }
function hideError(el) { show(el, false); }

async function api(path, opts) {
  opts = opts || {};
  const headers = { "Content-Type": "application/json" };
  if (token) headers["Authorization"] = "Bearer " + token;
  const res = await fetch(path, {
    method: opts.method || "GET",
    headers,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (res.status === 401) { logout(); throw new Error("نشست منقضی شد، دوباره وارد شوید"); }
  if (!res.ok) {
    const msg = (data && (data.detail || data.error)) || ("خطای " + res.status);
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data;
}

/* ---------- auth ---------- */
function showLogin() {
  show($("view-login"), true); show($("view-app"), false);
}
function showApp() {
  show($("view-login"), false); show($("view-app"), true);
  $("admin-name").textContent = adminName ? ("ادمین: " + adminName) : "";
}
function logout() {
  token = ""; adminName = "";
  localStorage.removeItem("pg_panel_token");
  localStorage.removeItem("pg_panel_admin");
  showLogin();
}
async function doLogin() {
  const u = $("login-user").value.trim();
  const p = $("login-pass").value;
  hideError($("login-error"));
  if (!u || !p) { showError($("login-error"), "نام کاربری و رمز را وارد کنید"); return; }
  $("login-btn").disabled = true;
  try {
    const d = await api("/api/panel/login", { method: "POST", body: { username: u, password: p } });
    token = d.token; adminName = d.admin;
    localStorage.setItem("pg_panel_token", token);
    localStorage.setItem("pg_panel_admin", adminName);
    localStorage.setItem("pg_panel_last_login", new Date().toISOString());
    showApp();
    loadSettings();
    switchTab("dashboard");
  } catch (e) {
    showError($("login-error"), e.message === "invalid_credentials" ? "نام کاربری یا رمز اشتباه است" : e.message);
  } finally { $("login-btn").disabled = false; }
}

/* ---------- tabs ---------- */
let destTimer = null;
let dashTimer = null;
let restrTimer = null;
let restrLastKey = "";
const TAB_TITLES_FA = { dashboard: "داشبورد", users: "کاربران", create: "ساخت کاربر", userdetail: "جزئیات کاربر", admins: "ادمین‌ها", destinations: "مقصدها", restrictions: "محدودیت‌ها", server: "سرور و نودها", settings: "تنظیمات پیشرفته" };
const TAB_TITLES_EN = { dashboard: "Dashboard", users: "Users", create: "Create User", userdetail: "User Detail", admins: "Admins", destinations: "Destinations", restrictions: "Restrictions", server: "Server & Nodes", settings: "Advanced Settings" };
let TAB_TITLES = TAB_TITLES_FA;
function switchTab(name) {
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.dataset.tab === name));
  ["dashboard", "users", "create", "userdetail", "admins", "destinations", "restrictions", "server", "settings"].forEach(n => show($("tab-" + n), n === name));
  $("page-title").textContent = TAB_TITLES[name] || "داشبورد";
  if (destTimer) { clearInterval(destTimer); destTimer = null; }
  if (dashTimer) { clearInterval(dashTimer); dashTimer = null; }
  if (restrTimer) { clearInterval(restrTimer); restrTimer = null; }
  if (name === "dashboard") {
    loadDashboard();
    dashTimer = setInterval(loadDashboard, 5000);
  }
  if (name === "users") { loadUsers(); dashTimer = setInterval(loadUsers, 15000); }
  if (name === "create") loadGroupsIntoForm();
  if (name === "admins") { loadAdmins(); dashTimer = setInterval(loadAdmins, 15000); }
  if (name === "server") { loadServer(); dashTimer = setInterval(loadServer, 20000); }
  if (name === "destinations") { loadDestinations(); destTimer = setInterval(loadDestinations, 30000); }
  if (name === "restrictions") { loadRestrictions(); restrTimer = setInterval(pollRestrStatus, 5000); }
}

/* ---------- dashboard ---------- */
async function loadDashboard() {
  hideError($("sys-error"));
  try {
    const [sys, nodes, inbounds, admins] = await Promise.all([
      api("/api/panel/system"),
      api("/api/panel/nodes"),
      api("/api/panel/inbounds"),
      api("/api/panel/admins").catch(() => null),
    ]);
    const adminCount = admins && Array.isArray(admins.admins) ? admins.admins.length
      : (Array.isArray(admins) ? admins.length : null);
    const memPct0 = sys.mem_total ? Math.round(sys.mem_used / sys.mem_total * 100) : 0;
    const diskFree = (sys.disk_total != null && sys.disk_used != null)
      ? fmtGB(sys.disk_total - sys.disk_used) : "—";
    const I = {
      users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.8-3.2 3.4-5 6.5-5s5.7 1.8 6.5 5"/><path d="M16 5.5a3.5 3.5 0 0 1 0 6.5"/>',
      active: '<path d="M20 6L9 17l-5-5"/>',
      blocked: '<circle cx="12" cy="12" r="9"/><path d="M5.5 5.5l13 13"/>',
      admin: '<path d="M12 3l7 3v5c0 4.5-3 8.5-7 10-4-1.5-7-5.5-7-10V6l7-3z"/>',
      online: '<path d="M5 12.5a10 10 0 0 1 14 0M8.5 16a5 5 0 0 1 7 0"/><circle cx="12" cy="19.5" r="1" fill="currentColor"/>',
      cpu: '<rect x="6" y="6" width="12" height="12" rx="2"/><rect x="10" y="10" width="4" height="4"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
      ram: '<rect x="2" y="7" width="20" height="9" rx="2"/><path d="M6 16v3M10 16v3M14 16v3M18 16v3M6 11h.01M10 11h.01M14 11h.01M18 11h.01"/>',
      disk: '<ellipse cx="12" cy="5.5" rx="8" ry="3"/><path d="M4 5.5v13c0 1.7 3.6 3 8 3s8-1.3 8-3v-13"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',
    };
    const icon = k => `<div class="stat-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${I[k]}</svg></div>`;
    const cards = [
      [tr("کل کاربران", "Total Users"), sys.total_user, "users", tr("همه حساب‌های ساخته‌شده", "All created accounts")],
      [tr("کاربران فعال", "Active Users"), sys.active_users, "active", tr("در حال استفاده از سرویس", "Currently using the service")],
      [tr("غیرفعال / مسدود", "Disabled / Blocked"), sys.disabled_users, "blocked", tr("دسترسی قطع‌شده", "Access revoked")],
      [tr("مدیران", "Admins"), adminCount, "admin", tr("ادمین‌های پنل", "Panel administrators")],
      [tr("آنلاین", "Online"), sys.online_users, "online", tr("هم‌اکنون متصل", "Connected right now")],
      [tr("مصرف CPU", "CPU Usage"), sys.cpu_usage == null ? "—" : sys.cpu_usage + "%", "cpu", (sys.cpu_cores || "—") + tr(" هسته", " cores")],
      [tr("مصرف RAM", "RAM Usage"), memPct0 + "%", "ram", fmtGB(sys.mem_used) + tr(" از ", " of ") + fmtGB(sys.mem_total)],
      [tr("فضای خالی دیسک", "Free Disk"), diskFree, "disk", tr("از ", "of ") + fmtGB(sys.disk_total)],
    ];
    $("stat-cards").innerHTML = cards.map(c =>
      `<div class="card stat">${icon(c[2])}<div class="num">${c[1] == null ? "—" : c[1]}</div><div class="lbl">${c[0]}</div><div class="sub">${c[3]}</div></div>`).join("");
    renderCharts(sys);
    loadGrowthChart();
    const so = $("side-online");
    if (so) so.textContent = sys.online_users == null ? "—" : sys.online_users;
    const memPct = sys.mem_total ? Math.round(sys.mem_used / sys.mem_total * 100) : 0;
    const diskPct = sys.disk_total ? Math.round(sys.disk_used / sys.disk_total * 100) : 0;
    $("resources").innerHTML =
      barRow("رم", fmtGB(sys.mem_used) + " از " + fmtGB(sys.mem_total), memPct) +
      barRow("دیسک", fmtGB(sys.disk_used) + " از " + fmtGB(sys.disk_total), diskPct) +
      barRow("CPU", (sys.cpu_usage == null ? "—" : sys.cpu_usage + "%") + " — " + (sys.cpu_cores || "") + " هسته",
        sys.cpu_usage || 0) +
      `<div class="muted small">نسخه پنل: ${esc(sys.version || "—")} — آپتایم: ${sys.uptime_seconds ? Math.round(sys.uptime_seconds / 3600) + " ساعت" : "—"}</div>`;
    $("traffic").innerHTML =
      `<div class="kv">
        <div class="item"><div class="k">دانلود کل</div><div class="v">${fmtGB(sys.incoming_bandwidth)}</div></div>
        <div class="item"><div class="k">آپلود کل</div><div class="v">${fmtGB(sys.outgoing_bandwidth)}</div></div>
      </div>`;
    const ns = (nodes && nodes.nodes) || [];
    $("nodes-list").innerHTML = ns.length ? ns.map(n =>
      `<div class="row"><span>${esc(n.name)}</span><span class="muted">${esc(n.address)}:${esc(n.port)} — ضریب ${esc(n.usage_coefficient)}</span></div>`).join("")
      : `<div class="muted">نودی نیست</div>`;
    const ib = Array.isArray(inbounds) ? inbounds : [];
    $("inbounds-list").innerHTML = ib.length
      ? ib.map(i => `<span class="tag">${esc(i.tag || i)}</span>`).join("")
      : `<div class="muted">اینباندی نیست</div>`;
  } catch (e) { showError($("sys-error"), e.message); }
}
/* ---------- dashboard charts (inline SVG, no library) ---------- */
const STATUS_SERIES = [
  ["فعال", "Active", "active_users", "#8b5cf6"],
  ["آنلاین", "Online", "online_users", "#ec4899"],
  ["محدود", "Limited", "limited_users", "#f59e0b"],
  ["منقضی", "Expired", "expired_users", "#f87171"],
  ["غیرفعال", "Disabled", "disabled_users", "#64748b"],
  ["در انتظار", "On Hold", "on_hold_users", "#38bdf8"],
];
function renderCharts(sys) {
  const data = STATUS_SERIES.map(([fa, en, key, color]) =>
    ({ label: tr(fa, en), key, color, value: Number(sys[key]) || 0 }));
  const total = Number(sys.total_user) || data.reduce((s, d) => s + d.value, 0);
  renderBars(data);
  renderDonut(data.filter(d => d.key !== "online_users"), total);
  const memPct = sys.mem_total ? Math.round(sys.mem_used / sys.mem_total * 100) : 0;
  const diskPct = sys.disk_total ? Math.round(sys.disk_used / sys.disk_total * 100) : 0;
  renderGauges([
    [tr("رم", "RAM"), memPct, "#8b5cf6"],
    [tr("دیسک", "Disk"), diskPct, "#ec4899"],
    ["CPU", Math.round(Number(sys.cpu_usage) || 0), "#f59e0b"],
  ]);
}
function renderBars(data) {
  const el = $("chart-bars");
  if (!el) return;
  const max = Math.max(1, ...data.map(d => d.value));
  const W = 320, H = 168, base = 138, bw = 26, gap = (W - data.length * bw) / (data.length + 1);
  let bars = "";
  data.forEach((d, i) => {
    const h = Math.max(3, Math.round((d.value / max) * 108));
    const x = gap + i * (bw + gap), y = base - h;
    bars += `<rect x="${x}" y="${y}" width="${bw}" height="${h}" rx="5" fill="${d.color}" opacity=".92">
      <animate attributeName="height" from="0" to="${h}" dur=".7s" fill="freeze"/>
      <animate attributeName="y" from="${base}" to="${y}" dur=".7s" fill="freeze"/></rect>
      <text x="${x + bw / 2}" y="${y - 6}" text-anchor="middle" class="chart-val">${d.value}</text>
      <text x="${x + bw / 2}" y="${base + 18}" text-anchor="middle" class="chart-lbl">${d.label}</text>`;
  });
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" class="chart-svg" dir="ltr">
    ${[0.25, 0.5, 0.75, 1].map(f => `<line x1="0" x2="${W}" y1="${base - 108 * f}" y2="${base - 108 * f}" class="chart-grid"/>`).join("")}
    <line x1="0" x2="${W}" y1="${base}" y2="${base}" class="chart-axis"/>${bars}</svg>`;
}
function renderDonut(data, total) {
  const el = $("chart-donut");
  if (!el) return;
  const sum = Math.max(1, data.reduce((s, d) => s + d.value, 0));
  const R = 62, C = 2 * Math.PI * R;
  let off = 0, segs = "";
  data.forEach(d => {
    if (!d.value) return;
    const frac = d.value / sum;
    segs += `<circle cx="90" cy="90" r="${R}" fill="none" stroke="${d.color}" stroke-width="17"
      stroke-dasharray="${Math.max(0, frac * C - 3)} ${C}" stroke-dashoffset="${-off * C}"
      transform="rotate(-90 90 90)" stroke-linecap="round"/>`;
    off += frac;
  });
  const legend = data.map(d =>
    `<div class="legend-row"><span class="dot" style="background:${d.color}"></span>
     <span>${d.label}</span><b>${d.value}</b>
     <span class="muted">${sum ? Math.round(d.value / sum * 100) : 0}٪</span></div>`).join("");
  el.innerHTML = `<div class="donut-wrap">
    <svg viewBox="0 0 180 180" class="donut-svg" dir="ltr">
      <circle cx="90" cy="90" r="${R}" fill="none" stroke="rgba(255,255,255,.06)" stroke-width="17"/>
      ${segs}
      <text x="90" y="88" text-anchor="middle" class="donut-num">${total}</text>
      <text x="90" y="108" text-anchor="middle" class="donut-lbl">${tr("کل کاربران", "Total Users")}</text>
    </svg><div class="legend">${legend}</div></div>`;
}
function renderGauges(items) {
  const el = $("chart-gauges");
  if (!el) return;
  el.innerHTML = `<div class="gauges">` + items.map(([label, pct, color]) => {
    const R = 34, C = 2 * Math.PI * R, p = Math.max(0, Math.min(100, pct));
    return `<div class="gauge">
      <svg viewBox="0 0 84 84" dir="ltr">
        <circle cx="42" cy="42" r="${R}" fill="none" stroke="rgba(255,255,255,.07)" stroke-width="8"/>
        <circle cx="42" cy="42" r="${R}" fill="none" stroke="${color}" stroke-width="8"
          stroke-linecap="round" stroke-dasharray="${p / 100 * C} ${C}"
          transform="rotate(-90 42 42)"/>
        <text x="42" y="47" text-anchor="middle" class="gauge-num">${p}٪</text>
      </svg><div class="gauge-lbl">${label}</div></div>`;
  }).join("") + `</div>`;
}
async function loadGrowthChart() {
  const el = $("chart-growth");
  if (!el) return;
  try {
    let users = [], offset = 0;
    while (offset < 2000) {
      const d = await api("/api/panel/users?limit=200&offset=" + offset);
      const batch = d.users || [];
      users = users.concat(batch);
      offset += batch.length;
      if (!batch.length || (d.total != null && offset >= d.total)) break;
    }
    const days = [];
    const now = new Date();
    for (let i = 13; i >= 0; i--) {
      const dt = new Date(now.getFullYear(), now.getMonth(), now.getDate() - i);
      days.push({ key: dt.toDateString(), label: dt.toLocaleDateString("fa-IR", { day: "numeric", month: "short" }), value: 0 });
    }
    const byKey = {};
    days.forEach(d => byKey[d.key] = d);
    users.forEach(u => {
      if (!u.created_at) return;
      const k = new Date(u.created_at).toDateString();
      if (byKey[k]) byKey[k].value++;
    });
    const max = Math.max(1, ...days.map(d => d.value));
    const W = 720, H = 190, base = 152, step = W / days.length;
    const pts = days.map((d, i) => [step * i + step / 2, base - (d.value / max) * 118]);
    const line = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
    const area = line + ` L${pts[pts.length - 1][0]} ${base} L${pts[0][0]} ${base} Z`;
    el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" class="chart-svg" dir="ltr">
      <defs><linearGradient id="growthFill" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stop-color="#ec4899" stop-opacity=".38"/>
        <stop offset="1" stop-color="#8b5cf6" stop-opacity=".02"/></linearGradient></defs>
      ${[0.33, 0.66, 1].map(f => `<line x1="0" x2="${W}" y1="${base - 118 * f}" y2="${base - 118 * f}" class="chart-grid"/>`).join("")}
      <path d="${area}" fill="url(#growthFill)"/>
      <path d="${line}" fill="none" stroke="#ec4899" stroke-width="2.4" stroke-linecap="round"/>
      ${pts.map((p, i) => `<circle cx="${p[0]}" cy="${p[1]}" r="3.4" fill="#0b0b16" stroke="#ec4899" stroke-width="2"/>
        <text x="${p[0]}" y="${p[1] - 9}" text-anchor="middle" class="chart-val">${days[i].value}</text>
        <text x="${p[0]}" y="${base + 20}" text-anchor="middle" class="chart-lbl">${days[i].label}</text>`).join("")}
    </svg>`;
  } catch (e) {
    el.innerHTML = `<div class="muted">نمودار رشد در دسترس نیست</div>`;
  }
}

/* ---------- toast / clock / quick search / export ---------- */
function toast(msg, ok) {
  const wrap = $("toast-wrap");
  if (!wrap || (window.PANEL_SETTINGS && !PANEL_SETTINGS.toasts)) return;
  const t = document.createElement("div");
  t.className = "toast" + (ok === false ? " err" : "");
  t.textContent = msg;
  wrap.appendChild(t);
  setTimeout(() => t.remove(), ((window.PANEL_SETTINGS || {}).toastSecs || 4) * 1000);
}
function tickClock() {
  const t = $("clock-time"), d = $("clock-date");
  if (!t) return;
  const now = new Date();
  const s = window.PANEL_SETTINGS || {};
  const loc = s.calendar === "greg" ? (s.faDigits ? "fa-IR-u-ca-gregory" : "en-US")
    : (s.faDigits === false ? "fa-IR-u-nu-latn" : "fa-IR");
  t.textContent = now.toLocaleTimeString(loc, { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: !!s.hour12 });
  if (d) d.textContent = now.toLocaleDateString(loc, { weekday: "long", day: "numeric", month: "long", year: "numeric" });
}
setInterval(tickClock, 1000);
tickClock();
document.addEventListener("keydown", e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    const ov = $("search-overlay");
    if (ov) { ov.classList.remove("hidden"); $("quick-search").focus(); }
  }
  if (e.key === "Escape") {
    const ov = $("search-overlay");
    if (ov) ov.classList.add("hidden");
  }
});
function barRow(label, text, pct) {
  const cls = pct >= 90 ? "bad" : pct >= 75 ? "warn" : "";
  return `<div class="bar-wrap"><div class="bar-label"><span>${label}</span><span>${esc(text)} (${pct}٪)</span></div>
    <div class="bar"><div class="${cls}" style="width:${Math.min(100, pct)}%"></div></div></div>`;
}

/* ---------- users list ---------- */
async function loadUsers() {
  hideError($("users-error"));
  const q = new URLSearchParams();
  q.set("limit", PAGE); q.set("offset", usersOffset);
  const s = $("search-input").value.trim();
  if (s) q.set("search", s);
  const st = $("status-filter").value;
  if (st) q.set("status", st);
  try {
    const d = await api("/api/panel/users?" + q.toString());
    const users = d.users || [];
    const total = d.total != null ? d.total : users.length;
    $("users-body").innerHTML = users.map(u => {
      const used = u.used_traffic || 0, lim = u.data_limit;
      const pct = lim ? Math.min(100, Math.round(used / lim * 100)) : 0;
      return `<tr data-user="${esc(u.username)}">
        <td><b>${esc(u.username)}</b>${u.coefficient && u.coefficient !== 1 ? ` <span class="badge" title="ضریب مصرف">×${esc(u.coefficient)}</span>` : ""}</td>
        <td><span class="badge ${esc(u.status)}">${statusFa(u.status)}</span></td>
        <td><div class="usage"><div>${fmtGB(used)} / ${fmtGB(lim)}</div>
          <div class="bar"><div style="width:${pct}%"></div></div></div></td>
        <td>${fmtDate(u.expire)}</td>
        <td>${u.online_at ? "آنلاین" : "—"}</td>
        <td><button class="btn" data-open="${esc(u.username)}">جزئیات</button></td>
      </tr>`;
    }).join("") || `<tr><td colspan="6" class="muted center">کاربری پیدا نشد</td></tr>`;
    $("page-info").textContent = `صفحه ${Math.floor(usersOffset / PAGE) + 1} — ${total} کاربر`;
    $("prev-page").disabled = usersOffset === 0;
    $("next-page").disabled = usersOffset + users.length >= total;
  } catch (e) { showError($("users-error"), e.message); }
}
function statusFa(s) {
  return { active: "فعال", disabled: "غیرفعال", expired: "منقضی", limited: "محدود", on_hold: "در انتظار" }[s] || s;
}

/* ---------- user detail ---------- */
async function openUser(username) {
  hideError($("detail-error"));
  switchTab("userdetail");
  $("detail-body").innerHTML = `<div class="muted">در حال بارگذاری...</div>`;
  try {
    const u = await api("/api/panel/user/" + encodeURIComponent(username));
    currentUser = u;
    renderDetail(u);
    loadHwids(u.id, username);
    loadVolumeHistory(username);
    loadUserRouting(u);
    loadUserLocation(u);
  } catch (e) { showError($("detail-error"), e.message); }
}
function renderDetail(u) {
  const used = u.used_traffic || 0, lim = u.data_limit;
  const remain = lim == null ? null : Math.max(0, lim - used);
  const pct = lim ? Math.min(100, Math.round(used / lim * 100)) : 0;
  const ps = u.proxy_settings || {};
  const cfgRows = [];
  if (u.subscription_url) cfgRows.push(cfgRow("لینک سابسکریپشن", u.subscription_url));
  const protos = [["vmess", "VMess ID"], ["vless", "VLESS ID"], ["trojan", "Trojan رمز"], ["shadowsocks", "Shadowsocks رمز"], ["hysteria", "Hysteria رمز"], ["masque", "MASQUE رمز"]];
  protos.forEach(([key, label]) => {
    const p = ps[key];
    if (!p) return;
    const val = p.id || p.password || p.auth || "";
    if (val) cfgRows.push(cfgRow(label, val));
  });
  $("detail-body").innerHTML = `
  <div class="card">
    <h3>${esc(u.username)} <span class="badge ${esc(u.status)}">${statusFa(u.status)}</span></h3>
    <div class="kv">
      <div class="item"><div class="k">مصرف‌شده</div><div class="v">${fmtGB(used)}</div></div>
      <div class="item"><div class="k">سقف حجم</div><div class="v">${fmtGB(lim)}</div></div>
      <div class="item"><div class="k">باقی‌مانده</div><div class="v">${remain == null ? "نامحدود" : fmtGB(remain)}</div></div>
      <div class="item"><div class="k">انقضا</div><div class="v">${fmtDate(u.expire)}</div></div>
      <div class="item"><div class="k">آخرین آنلاین</div><div class="v">${fmtDateTime(u.online_at)}</div></div>
      <div class="item"><div class="k">دستگاه‌ها (HWID)</div><div class="v">${u.hwid_count || 0}${u.hwid_limit ? " / " + u.hwid_limit : ""}</div></div>
      <div class="item"><div class="k">ساخته‌شده</div><div class="v">${fmtDateTime(u.created_at)}</div></div>
      <div class="item"><div class="k">یادداشت</div><div class="v">${esc(u.note || "—")}</div></div>
    </div>
    <div class="bar-wrap"><div class="bar-label"><span>مصرف</span><span>${pct}٪</span></div>
      <div class="bar"><div style="width:${pct}%"></div></div></div>
    <h4>کانفیگ‌ها</h4>
    ${cfgRows.join("") || `<div class="muted">کانفیگی نیست</div>`}
    <h4>عملیات</h4>
    <div class="actions">
      <button class="btn" id="act-toggle">${u.status === "disabled" ? "فعال کردن" : "غیرفعال کردن"}</button>
      <button class="btn" id="act-reset">ریست مصرف</button>
      <button class="btn" id="act-revoke">ابطال سابسکریپشن</button>
      <button class="btn danger" id="act-delete">حذف کاربر</button>
    </div>
    <h4>ویرایش سقف و انقضا</h4>
    <div class="inline-form">
      <div class="field"><label>سقف حجم (GB) — خالی = نامحدود</label><input id="ed-limit" type="number" min="0" step="0.1" value="${lim == null ? "" : (lim / GB).toFixed(2)}"></div>
      <div class="field"><label>تمدید (روز از امروز) — خالی = بدون تغییر</label><input id="ed-expire" type="number" min="0" step="1" placeholder="مثلاً 30"></div>
      <button class="btn primary" id="act-save">ذخیره</button>
    </div>
    <div id="detail-msg" class="hidden"></div>
  </div>

  <div class="card">
    <h3>ابزار حجم</h3>
    <div class="inline-form">
      <div class="field"><label>افزایش سقف حجم (GB)</label><input id="vol-add" type="number" min="0" step="0.1" placeholder="مثلاً 10"></div>
      <button class="btn primary" id="vol-add-btn">افزایش سقف</button>
    </div>
    <div class="inline-form" style="margin-top:12px">
      <div class="field"><label>تنظیم دستی مصرف (GB) — مصرف کاربر دقیقاً همین مقدار می‌شود</label><input id="vol-set" type="number" min="0" step="0.1" placeholder="مثلاً 10"></div>
      <button class="btn primary" id="vol-set-btn">تنظیم مصرف</button>
    </div>
    <div id="vol-msg" class="hidden"></div>
    <h4>سوابق حجم</h4>
    <div id="vol-history" class="list"><div class="muted">...</div></div>
  </div>

  <div class="card">
    <h3>ضریب مصرف</h3>
    <p class="muted small">ضریب یعنی مصرف واقعی کاربر چند برابر از حجمش کم شود. ضریب ۲ یعنی ۱ گیگ مصرف واقعی، ۲ گیگ کسر؛ ضریب ۰.۵ یعنی نصف. ضریب ۱ یعنی عادی. از لحظه ذخیره اعمال می‌شود و کسر اضافه حداکثر با یک دقیقه تأخیر می‌نشیند.</p>
    <div class="inline-form">
      <div class="field"><label>ضریب فعلی: ×${esc(u.coefficient != null ? u.coefficient : 1)}</label><input id="coeff-input" type="number" min="0.01" max="100" step="0.1" value="${esc(u.coefficient != null ? u.coefficient : 1)}"></div>
      <button class="btn primary" id="coeff-save">ذخیره ضریب</button>
    </div>
    <div id="coeff-msg" class="hidden"></div>
  </div>

  <div class="card">
    <h3>دستگاه‌های متصل</h3>
    <div id="hwid-list" class="list"><div class="muted">در حال بارگذاری...</div></div>
    <div class="actions"><button class="btn danger" id="hwid-reset">حذف همه دستگاه‌ها</button></div>
  </div>

  <div class="card">
    <h3>محدودیت و مسیریابی</h3>
    <p class="muted small">محدودیت سایت و دور زدن روی همه نودها اعمال می‌شود. WARP فقط روی نودهای main و Germany-KS هست؛ روی بقیه نودها قانون WARP نادیده گرفته می‌شود. بعد از ذخیره، اعمال روی نودها کمی طول می‌کشد؛ وضعیت را همین‌جا دنبال کن.</p>
    <div class="inline-form">
      <div class="field"><label>حالت</label><select id="rt-mode">
        <option value="none">بدون محدودیت</option>
        <option value="allowlist">فقط این سایت‌ها مجاز باشند</option>
        <option value="blocklist">این سایت‌ها مسدود باشند</option>
        <option value="warp">همه ترافیک از WARP بگذرد (دور زدن)</option>
        <option value="outbound">عبور از یک خروجی خاص</option>
      </select></div>
      <div class="field hidden" id="rt-outbound-wrap"><label>خروجی</label><select id="rt-outbound"></select></div>
    </div>
    <div id="rt-domains-wrap" class="hidden">
      <label>سایت‌ها — هر خط یک دامنه (مثلاً google.com)</label>
      <textarea id="rt-domains" dir="ltr" placeholder="google.com&#10;instagram.com"></textarea>
    </div>
    <div class="actions">
      <button class="btn primary" id="rt-save">ذخیره محدودیت</button>
      <button class="btn danger" id="rt-remove">حذف محدودیت</button>
    </div>
    <div id="rt-msg" class="hidden"></div>
    <div id="rt-apply" class="muted small"></div>
  </div>

  <div class="card">
    <h3>موقعیت (لوکیشن)</h3>
    <p class="muted small">موقعیت یعنی ترافیک کاربر از کدام کشور/نود رد شود. با انتخاب لوکیشن، گروه‌های کاربر فقط به گروه‌های آن لوکیشن تغییر می‌کند. بعضی گروه‌ها چند نود را پوشش می‌دهند؛ آن‌ها را جداگانه تیک بزن.</p>
    <div id="loc-current" class="muted">در حال بارگذاری...</div>
    <h4>انتخاب سریع لوکیشن</h4>
    <div id="loc-pick" class="loc-pick"></div>
    <h4>گروه‌ها</h4>
    <div id="loc-groups" class="checklist"></div>
    <div class="actions"><button class="btn primary" id="loc-save">ذخیره موقعیت</button></div>
    <div id="loc-msg" class="hidden"></div>
  </div>`;
  bindDetailActions(u);
}
function cfgRow(label, val) {
  return `<div class="cfg-row"><span class="muted" style="min-width:130px">${esc(label)}</span>
    <span class="val mono">${esc(val)}</span>
    <button class="btn" data-copy="${esc(val)}">کپی</button></div>`;
}
function detailMsg(html, ok) {
  const el = $("detail-msg");
  el.className = ok ? "ok" : "error";
  el.innerHTML = html; show(el, true);
}
function volMsg(html, ok) {
  const el = $("vol-msg");
  el.className = ok ? "ok" : "error";
  el.innerHTML = html; show(el, true);
}
function bindDetailActions(u) {
  $("act-toggle").onclick = async () => {
    if (!confirm(u.status === "disabled" ? "کاربر فعال شود؟" : "کاربر غیرفعال شود؟")) return;
    try {
      await api("/api/panel/user/" + encodeURIComponent(u.username) + "/disabled",
        { method: "PUT", body: { disabled: u.status !== "disabled" } });
      detailMsg("انجام شد", true); openUser(u.username);
    } catch (e) { detailMsg(esc(e.message), false); }
  };
  $("act-reset").onclick = async () => {
    if (!confirm("مصرف کاربر صفر شود؟")) return;
    try {
      await api("/api/panel/user/" + encodeURIComponent(u.username) + "/reset", { method: "POST" });
      detailMsg("مصرف ریست شد", true); openUser(u.username);
    } catch (e) { detailMsg(esc(e.message), false); }
  };
  $("act-revoke").onclick = async () => {
    if (!confirm("سابسکریپشن و کانفیگ‌های کاربر باطل شود؟")) return;
    try {
      await api("/api/panel/user/" + encodeURIComponent(u.username) + "/revoke-sub", { method: "POST" });
      detailMsg("سابسکریپشن باطل شد", true); openUser(u.username);
    } catch (e) { detailMsg(esc(e.message), false); }
  };
  $("act-delete").onclick = async () => {
    if (!confirm("کاربر «" + u.username + "» کاملاً حذف شود؟ این عمل برگشت‌پذیر نیست.")) return;
    try {
      await api("/api/panel/user/" + encodeURIComponent(u.username), { method: "DELETE" });
      switchTab("users");
    } catch (e) { detailMsg(esc(e.message), false); }
  };
  $("act-save").onclick = async () => {
    const body = {};
    const lim = $("ed-limit").value;
    body.data_limit_gb = lim === "" ? null : parseFloat(lim);
    const exp = $("ed-expire").value;
    if (exp !== "") body.expire_days = parseFloat(exp);
    try {
      await api("/api/panel/user/" + encodeURIComponent(u.username), { method: "PUT", body });
      detailMsg("ذخیره شد", true); openUser(u.username);
    } catch (e) { detailMsg(esc(e.message), false); }
  };
  $("coeff-save").onclick = async () => {
    const v = parseFloat($("coeff-input").value);
    const msg = $("coeff-msg");
    if (isNaN(v) || v < 0.01 || v > 100) {
      msg.className = "error"; msg.textContent = "ضریب باید بین ۰.۰۱ تا ۱۰۰ باشد"; show(msg, true);
      return;
    }
    try {
      await api("/api/panel/user/" + encodeURIComponent(u.username) + "/coefficient",
        { method: "POST", body: { coefficient: v } });
      msg.className = "ok"; msg.textContent = "ضریب ×" + v + " ذخیره شد"; show(msg, true);
      setTimeout(() => openUser(u.username), 800);
    } catch (e) {
      msg.className = "error"; msg.textContent = e.message; show(msg, true);
    }
  };
  $("vol-add-btn").onclick = () => doVolume(u.username, "add_limit", $("vol-add").value);
  $("vol-set-btn").onclick = () => {
    if (!confirm("مصرف کاربر دقیقاً روی مقدار واردشده تنظیم می‌شود. ادامه؟")) return;
    doVolume(u.username, "set_used", $("vol-set").value);
  };
  $("hwid-reset").onclick = async () => {
    if (!confirm("همه دستگاه‌های این کاربر حذف شوند؟")) return;
    try {
      await api("/api/panel/user/" + u.id + "/hwids/reset", { method: "POST" });
      loadHwids(u.id, u.username); openUser(u.username);
    } catch (e) { detailMsg(esc(e.message), false); }
  };
  $("rt-mode").onchange = updateRtFields;
  $("rt-save").onclick = saveUserRouting;
  $("rt-remove").onclick = removeUserRouting;
  $("loc-save").onclick = saveUserLocation;
}
async function doVolume(username, mode, gbVal) {
  const gb = parseFloat(gbVal);
  if (isNaN(gb) || gb < 0) { volMsg("مقدار گیگابایت معتبر وارد کنید", false); return; }
  volMsg("در حال انجام...", true);
  try {
    const d = await api("/api/panel/user/" + encodeURIComponent(username) + "/volume",
      { method: "POST", body: { mode, gb } });
    if (mode === "add_limit") {
      volMsg(`سقف حجم: ${d.old_limit_gb == null ? "نامحدود" : d.old_limit_gb + " GB"} ← ${d.new_limit_gb} GB — ${d.verified ? "تأیید شد ✓" : "⚠️ تأیید نشد، دوباره بررسی کنید"}`, d.verified);
    } else {
      let adminPart = "";
      if (d.creator_admin && d.creator_admin_new_used_gb != null) {
        adminPart = ` — مصرف ادمین سازنده (${esc(d.creator_admin)}) هم به ${d.creator_admin_new_used_gb} GB رسید`;
      }
      volMsg(`مصرف: ${d.old_used_gb} GB ← ${d.new_used_gb} GB${adminPart} — ${d.verified ? "تأیید شد ✓" : "⚠️ اعمال نشد، دوباره بررسی کنید"}`, d.verified);
    }
    loadVolumeHistory(username);
    openUser(username);
  } catch (e) { volMsg(esc(e.message), false); }
}
async function loadVolumeHistory(username) {
  try {
    const d = await api("/api/panel/volume-history?user=" + encodeURIComponent(username));
    const h = d.history || [];
    $("vol-history").innerHTML = h.length ? h.map(e =>
      `<div class="row"><span>${esc(e.ts ? new Date(e.ts).toLocaleString("fa-IR") : "")} — ${esc(e.admin || "")}</span>
       <span>${e.mode === "add_limit" ? "افزایش سقف" : "تنظیم مصرف"}: ${e.old_limit_gb != null ? e.old_limit_gb + " ← " + e.new_limit_gb + " GB" : (e.old_used_gb + " ← " + e.new_used_gb + " GB")}${e.creator_admin ? " — ادمین " + esc(e.creator_admin) : ""} ${e.applied ? "✓" : "✗"}</span></div>`).join("")
      : `<div class="muted">سابقه‌ای نیست</div>`;
  } catch (e) { $("vol-history").innerHTML = `<div class="muted">خطا در خواندن سوابق</div>`; }
}
async function loadHwids(userId, username) {
  try {
    const d = await api("/api/panel/user/" + userId + "/hwids");
    const list = d.hwids || d || [];
    const arr = Array.isArray(list) ? list : (list.hwids || []);
    $("hwid-list").innerHTML = arr.length ? arr.map(h =>
      `<div class="row"><span>${esc(h.device_model || h.hwid || "—")}<br>
        <span class="muted small">${esc(h.device_os || "")} ${esc(h.os_version || "")} — آخرین استفاده: ${fmtDateTime(h.last_used_at)}</span></span>
        <button class="btn danger" data-hwid="${esc(h.hwid)}" data-uid="${userId}">حذف</button></div>`).join("")
      : `<div class="muted">دستگاهی ثبت نشده</div>`;
  } catch (e) { $("hwid-list").innerHTML = `<div class="muted">خطا: ${esc(e.message)}</div>`; }
}

/* ---------- per-user routing ---------- */
const MODE_FA = { none: "بدون محدودیت", allowlist: "فقط سایت‌های مجاز", blocklist: "سایت‌های مسدود", warp: "همه از WARP", outbound: "خروجی خاص" };
let outboundsCache = null;
let locationsCache = null;
let locByNode = {};
let rolloutTimer = null;

async function loadOutbounds() {
  if (outboundsCache) return outboundsCache;
  const d = await api("/api/panel/user-routing/outbounds");
  outboundsCache = d.outbounds || [];
  return outboundsCache;
}
function rtMsg(html, ok) {
  const el = $("rt-msg");
  el.className = ok ? "ok" : "error";
  el.innerHTML = html; show(el, true);
}
function updateRtFields() {
  const mode = $("rt-mode").value;
  show($("rt-domains-wrap"), mode === "allowlist" || mode === "blocklist");
  show($("rt-outbound-wrap"), mode === "outbound");
}
async function loadUserRouting(u) {
  try {
    const [all, obs] = await Promise.all([api("/api/panel/user-routing"), loadOutbounds()]);
    const rule = (all.rules || []).find(r => r.user_id === u.id);
    const sel = $("rt-outbound");
    sel.innerHTML = obs.map(o => {
      const n = o.node_names.length;
      const note = n >= 22 ? "" : " — فقط " + n + " نود (" + o.node_names.slice(0, 3).join("، ") + (n > 3 ? "…" : "") + ")";
      return `<option value="${esc(o.tag)}">${esc(o.tag)}${esc(note)}</option>`;
    }).join("");
    const mode = rule ? rule.mode : "none";
    $("rt-mode").value = mode;
    $("rt-domains").value = rule ? (rule.domains || []).join("\n") : "";
    if (rule && rule.outbound) sel.value = rule.outbound;
    updateRtFields();
    if (rule) {
      const applied = rule.applies_to ? rule.applies_to.length : 0;
      const missing = (rule.missing_on_names || []).join("، ");
      $("rt-apply").innerHTML = "وضعیت: " + (rule.status === "live" ? "فعال" : "در حال اعمال...") +
        " — روی " + applied + " نود اعمال شده" +
        (missing ? " — اعمال نشده روی: " + esc(missing) : "") +
        (rule.updated_at ? " — آخرین تغییر: " + new Date(rule.updated_at * 1000).toLocaleString("fa-IR") : "");
    } else {
      $("rt-apply").textContent = "فعلاً محدودیتی ندارد.";
    }
  } catch (e) { rtMsg(esc(e.message), false); }
}
async function saveUserRouting() {
  const u = currentUser;
  if (!u) return;
  const mode = $("rt-mode").value;
  if (mode === "none") { removeUserRouting(); return; }
  const body = { user_id: u.id, mode };
  if (mode === "allowlist" || mode === "blocklist") body.domains = $("rt-domains").value.split("\n");
  if (mode === "outbound") body.outbound = $("rt-outbound").value;
  rtMsg("در حال ذخیره و اعمال روی نودها...", true);
  try {
    const d = await api("/api/panel/user-routing", { method: "POST", body });
    rtMsg(esc(d.note || "در حال اعمال..."), true);
    pollRollout($("rt-apply"), () => loadUserRouting(u));
  } catch (e) { rtMsg(esc(e.message), false); }
}
async function removeUserRouting() {
  const u = currentUser;
  if (!u) return;
  if (!confirm("محدودیت این کاربر حذف شود؟")) return;
  try {
    const d = await api("/api/panel/user-routing/" + u.id, { method: "DELETE" });
    rtMsg(esc(d.note || "در حال حذف..."), true);
    pollRollout($("rt-apply"), () => loadUserRouting(u));
  } catch (e) { rtMsg(esc(e.message), false); }
}
function pollRollout(statusEl, onDone) {
  if (rolloutTimer) clearInterval(rolloutTimer);
  rolloutTimer = setInterval(async () => {
    try {
      const d = await api("/api/panel/user-routing/status");
      const job = d.job;
      if (!d.running || !job) {
        clearInterval(rolloutTimer); rolloutTimer = null;
        if (job) {
          if (job.status === "done") { if (statusEl) statusEl.textContent = "اعمال شد ✓"; }
          else if (job.status === "failed") { if (statusEl) statusEl.textContent = "اعمال ناقص ماند: " + (job.error || ""); }
        }
        if (onDone) onDone();
        return;
      }
      const done = (job.results || []).filter(r => r.ok).length;
      if (statusEl) statusEl.textContent = "در حال اعمال... " + done + "/" + job.total + " نود انجام شد" + (job.current ? " — نود " + job.current : "");
    } catch (e) { /* keep polling */ }
  }, 5000);
}

/* ---------- restrictions tab ---------- */
async function loadRestrictions() {
  hideError($("restr-error"));
  try {
    const d = await api("/api/panel/user-routing");
    const rules = d.rules || [];
    const total = (d.cores || []).length || 22;
    $("restr-body").innerHTML = rules.length ? rules.map(r => {
      const detail = (r.mode === "allowlist" || r.mode === "blocklist")
        ? (r.domains || []).join("، ") : (r.mode === "outbound" ? r.outbound : (r.mode === "warp" ? "WARP" : "—"));
      const applies = r.applies_to ? r.applies_to.length : 0;
      const missing = (r.missing_on_names || []).join("، ");
      return `<tr>
        <td><b>${esc(r.username || ("#" + r.user_id))}</b></td>
        <td>${MODE_FA[r.mode] || r.mode}</td>
        <td class="mono">${esc(detail)}</td>
        <td>${applies}/${total} نود${missing ? `<br><span class="muted small">نشده روی: ${esc(missing)}</span>` : ""}</td>
        <td>${r.status === "live" ? "فعال" : "در حال اعمال"}</td>
        <td>${r.updated_at ? new Date(r.updated_at * 1000).toLocaleString("fa-IR") : "—"}</td>
        <td><button class="btn danger" data-restr-del="${r.user_id}">حذف</button></td>
      </tr>`;
    }).join("") : `<tr><td colspan="7" class="muted center">محدودیتی ثبت نشده</td></tr>`;
  } catch (e) { showError($("restr-error"), e.message); }
}
async function pollRestrStatus() {
  try {
    const d = await api("/api/panel/user-routing/status");
    const job = d.job;
    if (d.running && job) {
      const done = (job.results || []).filter(r => r.ok).length;
      $("restr-status").textContent = "در حال اعمال... " + done + "/" + job.total + " نود";
      restrLastKey = job.id + ":running";
    } else if (job) {
      const key = job.id + ":" + job.status;
      $("restr-status").textContent = job.status === "done" ? "آخرین اعمال: موفق ✓" : "آخرین اعمال: ناقص — " + (job.error || "");
      if (key !== restrLastKey) { restrLastKey = key; loadRestrictions(); }
    }
  } catch (e) { /* ignore */ }
}

/* ---------- location ---------- */
function locMsg(html, ok) {
  const el = $("loc-msg");
  el.className = ok ? "ok" : "error";
  el.innerHTML = html; show(el, true);
}
async function loadUserLocation(u) {
  try {
    if (!locationsCache) locationsCache = await api("/api/panel/locations");
    const loc = locationsCache;
    const byId = {};
    (loc.groups || []).forEach(g => byId[g.id] = g);
    const myGroups = u.group_ids || [];
    const myNodes = [...new Set(myGroups.flatMap(gid => (byId[gid] ? byId[gid].node_names : [])))].sort();
    $("loc-current").innerHTML = myNodes.length
      ? "موقعیت فعلی: " + myNodes.map(n => `<span class="tag">${esc(n)}</span>`).join("")
      : "این کاربر گروهی ندارد — موقعیت مشخص نیست.";
    locByNode = {};
    (loc.groups || []).forEach(g => {
      if (g.clean && g.node_ids.length === 1) {
        const nid = g.node_ids[0];
        if (!locByNode[nid]) locByNode[nid] = { name: g.node_names[0], groups: [] };
        locByNode[nid].groups.push(g.id);
      }
    });
    $("loc-pick").innerHTML = Object.entries(locByNode).map(([nid, v]) =>
      `<button class="btn" data-loc="${nid}">فقط ${esc(v.name)} <span class="muted small">(${v.groups.length} گروه)</span></button>`).join("")
      || `<div class="muted">لوکیشن تکی پیدا نشد</div>`;
    const mySet = new Set(myGroups);
    $("loc-groups").innerHTML = (loc.groups || []).filter(g => !g.is_disabled || mySet.has(g.id)).map(g => {
      const nodes = g.node_names.length ? g.node_names.join("، ") : "نامشخص";
      const mixed = g.node_names.length > 1 ? " — چند نود" : "";
      return `<label><input type="checkbox" value="${g.id}" ${mySet.has(g.id) ? "checked" : ""}> <span><b>${esc(g.name)}</b> <span class="muted small">— ${esc(nodes)}${mixed}</span></span></label>`;
    }).join("");
  } catch (e) {
    $("loc-current").textContent = "خطا در خواندن موقعیت: " + e.message;
  }
}
async function saveUserLocation() {
  const u = currentUser;
  if (!u) return;
  const gids = [...document.querySelectorAll("#loc-groups input:checked")].map(c => parseInt(c.value, 10));
  if (!gids.length) { locMsg("حداقل یک گروه انتخاب کن", false); return; }
  if (!confirm("گروه‌های کاربر به " + gids.length + " گروه تغییر کند؟")) return;
  try {
    await api("/api/panel/user/" + encodeURIComponent(u.username), { method: "PUT", body: { group_ids: gids } });
    locMsg("موقعیت ذخیره شد", true);
    openUser(u.username);
  } catch (e) { locMsg(esc(e.message), false); }
}

/* ---------- admins ---------- */
let adminsLoadedOnce = false;
async function loadAdmins() {
  hideError($("admins-error"));
  if (!adminsLoadedOnce)
    $("admins-body").innerHTML = `<tr><td colspan="8" class="muted center">در حال بارگذاری...</td></tr>`;
  try {
    const d = await api("/api/panel/admins?limit=100");
    const admins = d.admins || [];
    adminsLoadedOnce = true;
    const roles = {};
    admins.forEach(a => { if (a.role) roles[a.role.id] = a.role.name; });
    if (!roles[3]) roles[3] = "operator";
    const roleSel = $("na-role");
    if (roleSel && !roleSel.options.length) {
      roleSel.innerHTML = Object.entries(roles)
        .map(([id, name]) => `<option value="${id}"${id == 3 ? " selected" : ""}>${esc(name)}</option>`).join("");
    }
    // don't clobber inputs the admin is editing during auto-refresh
    const editing = document.activeElement &&
      document.activeElement.classList.contains("mini");
    if (editing) return;
    $("admins-body").innerHTML = admins.map(a => {
      const u = esc(a.username);
      const limitGB = a.data_limit == null ? "" : (a.data_limit / GB).toFixed(2);
      const pct = a.data_limit ? Math.min(100, Math.round(a.used_traffic / a.data_limit * 100)) : null;
      return `<tr><td><b>${u}</b>${a.coefficient && a.coefficient != 1 ? ` <span class="badge coeff">×${a.coefficient}</span>` : ""}</td>
       <td class="muted">${esc((a.role || {}).name || "—")}</td>
       <td>${a.total_users == null ? "—" : a.total_users}</td>
       <td>${fmtGB(a.used_traffic)}${pct != null ? ` <span class="muted small">(${pct}٪)</span>` : ""}</td>
       <td><input class="mini" type="number" min="0" step="any" id="al-${u}" value="${limitGB}" placeholder="نامحدود">
           <button class="btn mini" data-act="limit" data-u="${u}">ذخیره</button></td>
       <td><input class="mini" type="number" min="0.01" max="100" step="0.1" id="ac-${u}" value="${a.coefficient || 1}">
           <button class="btn mini" data-act="coeff" data-u="${u}">ذخیره</button></td>
       <td><span class="badge ${esc(a.status)}">${statusFa(a.status)}</span></td>
       <td>
         <button class="btn mini" data-act="toggle" data-u="${u}" data-s="${esc(a.status)}">${a.status === "disabled" ? "فعال‌سازی" : "غیرفعال"}</button>
         <button class="btn mini danger" data-act="del" data-u="${u}">حذف</button>
       </td></tr>`;
    }).join("") || `<tr><td colspan="8" class="muted center">ادمینی نیست</td></tr>`;
  } catch (e) { showError($("admins-error"), e.message); }
}
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-act]");
  if (!b) return;
  const u = b.dataset.u;
  try {
    if (b.dataset.act === "limit") {
      const v = $("al-" + u).value;
      await api("/api/panel/admin/" + encodeURIComponent(u), {
        method: "PUT", body: { data_limit_gb: v === "" ? null : Number(v) } });
      toast("سقف حجم ادمین " + u + " ذخیره شد");
    } else if (b.dataset.act === "coeff") {
      const v = Number($("ac-" + u).value);
      await api("/api/panel/admin/" + encodeURIComponent(u) + "/coefficient", {
        method: "POST", body: { coefficient: v } });
      toast(v === 1 ? "ضریب ادمین " + u + " حذف شد"
        : "ضریب ×" + v + " روی همه کاربرهای " + u + " اعمال می‌شود");
    } else if (b.dataset.act === "toggle") {
      const next = b.dataset.s === "disabled" ? "active" : "disabled";
      await api("/api/panel/admin/" + encodeURIComponent(u), {
        method: "PUT", body: { status: next } });
      toast("وضعیت ادمین " + u + " تغییر کرد");
    } else if (b.dataset.act === "del") {
      if (!confirm("ادمین " + u + " حذف شود؟ کاربرهایش حذف نمی‌شوند.")) return;
      await api("/api/panel/admin/" + encodeURIComponent(u), { method: "DELETE" });
      toast("ادمین " + u + " حذف شد");
    } else return;
    loadAdmins();
  } catch (err) { toast(err.message, false); }
});
const _naBtn = $("na-create");
if (_naBtn) _naBtn.addEventListener("click", async () => {
  const username = $("na-username").value.trim();
  const password = $("na-password").value;
  if (!username || !password) { toast("نام کاربری و رمز را وارد کن", false); return; }
  try {
    const body = { username, password, role_id: Number($("na-role").value || 3) };
    const limit = $("na-limit").value;
    if (limit !== "") body.data_limit_gb = Number(limit);
    await api("/api/panel/admin-create", { method: "POST", body });
    const coeff = $("na-coeff").value;
    if (coeff !== "" && Number(coeff) !== 1) {
      await api("/api/panel/admin/" + encodeURIComponent(username) + "/coefficient", {
        method: "POST", body: { coefficient: Number(coeff) } });
    }
    toast("ادمین " + username + " ساخته شد");
    $("na-username").value = ""; $("na-password").value = "";
    $("na-limit").value = ""; $("na-coeff").value = "";
    loadAdmins();
  } catch (err) {
    const msg = typeof err.message === "string" ? err.message : "خطا در ساخت ادمین";
    toast(msg.includes("special") ? "رمز باید حرف، عدد و علامت داشته باشد" : msg, false);
  }
});

/* ---------- pasarguard sections: nodes / groups / inbounds / hosts ---------- */
async function loadServer() {
  hideError($("server-error"));
  try {
    const [nodes, groups, inbounds, hosts, roles] = await Promise.all([
      api("/api/panel/nodes"), api("/api/panel/groups"),
      api("/api/panel/inbounds"), api("/api/panel/hosts"),
      api("/api/panel/admin-roles").catch(() => ({ roles: [] })),
    ]);
    $("roles-list").innerHTML = ((roles && roles.roles) || []).map(r =>
      `<span class="chip">${esc(r.name)}${r.is_owner ? " 👑" : ""}</span>`).join("")
      || `<span class="muted">نقشی نیست</span>`;
    const nodeList = Array.isArray(nodes) ? nodes : (nodes.nodes || []);
    $("nodes-body").innerHTML = nodeList.map(n =>
      `<tr><td><b>${esc(n.name)}</b></td><td class="ltr">${esc(n.address)}:${n.port || ""}</td>
       <td><span class="badge ${n.status === "connected" ? "active" : "expired"}">${n.status === "connected" ? "متصل" : esc(n.status || "—")}</span></td>
       <td>×${n.usage_coefficient == null ? 1 : n.usage_coefficient}</td>
       <td class="muted">${esc(n.xray_version || "—")}</td>
       <td>${fmtGB(n.uplink)}</td><td>${fmtGB(n.downlink)}</td></tr>`).join("")
      || `<tr><td colspan="7" class="muted center">نودی نیست</td></tr>`;
    const groupList = (groups && groups.groups) || [];
    $("groups-list").innerHTML = groupList.map(g =>
      `<span class="chip">${esc(g.name)}${g.users_count != null ? ` <b>${g.users_count}</b>` : ""}</span>`).join("")
      || `<span class="muted">گروهی نیست</span>`;
    const inboundList = Array.isArray(inbounds) ? inbounds
      : (inbounds.inbounds || inbounds.details || []);
    $("inbounds-list").innerHTML = inboundList.map(i =>
      `<span class="chip">${esc(i.tag || i.name || "")}</span>`).join("")
      || `<span class="muted">اینباندی نیست</span>`;
    const hostList = Array.isArray(hosts) ? hosts : (hosts.hosts || []);
    $("hosts-count").textContent = "(" + hostList.length + " هاست)";
    $("hosts-body").innerHTML = hostList.map(h =>
      `<tr><td>${esc(h.remark || "—")}</td><td class="ltr">${esc(h.address || "—")}</td>
       <td>${h.port || "—"}</td><td class="muted">${esc(h.inbound_tag || "—")}</td>
       <td class="muted ltr">${esc(h.sni || "—")}</td></tr>`).join("")
      || `<tr><td colspan="5" class="muted center">هاستی نیست</td></tr>`;
  } catch (e) { showError($("server-error"), e.message); }
}

/* ---------- destinations ---------- */
let destUsersLoaded = false;
async function loadDestinations() {
  hideError($("dest-error"));
  const uid = $("dest-user-filter").value;
  const qs = uid ? "?user_id=" + encodeURIComponent(uid) : "";
  try {
    if (!destUsersLoaded) {
      try {
        const users = await api("/api/panel/destinations/users");
        const sel = $("dest-user-filter");
        const cur = sel.value;
        sel.innerHTML = `<option value="">همه کاربران</option>` + (users.users || []).map(u =>
          `<option value="${u.user_id}">${esc(u.username || ("#" + u.user_id))} (${u.total_hits})</option>`).join("");
        sel.value = cur;
        destUsersLoaded = true;
      } catch (e) { /* dropdown stays on "همه" */ }
    }
    const [top, recent] = await Promise.all([
      api("/api/panel/destinations" + (qs ? qs + "&limit=50" : "?limit=50")),
      api("/api/panel/destinations/recent" + (qs ? qs + "&limit=100" : "?limit=100")),
    ]);
    const topRows = top.destinations || [];
    $("dest-top-body").innerHTML = topRows.length ? topRows.map(d =>
      `<tr><td class="mono">${esc(d.domain)}</td><td>${esc(d.username || ("#" + d.user_id))}</td>
       <td>${d.hits}</td><td>${d.last_seen ? new Date(d.last_seen * 1000).toLocaleString("fa-IR") : "—"}</td></tr>`).join("")
      : `<tr><td colspan="4" class="muted center">هنوز مقصدی ثبت نشده</td></tr>`;
    const recRows = recent.recent || [];
    $("dest-recent-body").innerHTML = recRows.length ? recRows.map(r =>
      `<tr><td>${new Date(r.ts * 1000).toLocaleString("fa-IR")}</td><td>${esc(r.username || ("#" + r.user_id))}</td>
       <td class="mono">${esc(r.dest)}</td><td>${esc(r.proto)}</td>
       <td>${r.accepted ? "قبول شد" : "رد شد"}</td></tr>`).join("")
      : `<tr><td colspan="5" class="muted center">اتصالی ثبت نشده</td></tr>`;
  } catch (e) { showError($("dest-error"), e.message); }
}

/* ---------- create user ---------- */
async function loadGroupsIntoForm() {
  if (groupsCache) return renderGroups(groupsCache);
  try {
    const d = await api("/api/panel/groups");
    groupsCache = (d.groups || []).filter(g => !g.is_disabled);
    renderGroups(groupsCache);
  } catch (e) { $("cu-groups").innerHTML = `<div class="muted">خطا در خواندن گروه‌ها</div>`; }
}
function renderGroups(groups) {
  $("cu-groups").innerHTML = groups.length ? groups.map(g =>
    `<label><input type="checkbox" value="${g.id}"> <span><b>${esc(g.name)}</b>
     <span class="muted small"> — ${esc((g.inbound_tags || []).join("، "))}</span></span></label>`).join("")
    : `<div class="muted">گروهی نیست</div>`;
}
async function doCreate() {
  hideError($("create-error")); show($("create-ok"), false);
  const username = $("cu-username").value.trim();
  if (!username) { showError($("create-error"), "نام کاربری را وارد کنید"); return; }
  const gids = [...document.querySelectorAll("#cu-groups input:checked")].map(c => parseInt(c.value, 10));
  const body = { username, group_ids: gids };
  const lim = $("cu-limit").value, exp = $("cu-expire").value, hw = $("cu-hwid").value;
  if (lim !== "") body.data_limit_gb = parseFloat(lim);
  if (exp !== "") body.expire_days = parseFloat(exp);
  if (hw !== "") body.hwid_limit = parseInt(hw, 10);
  const note = $("cu-note").value.trim();
  if (note) body.note = note;
  $("create-btn").disabled = true;
  try {
    const d = await api("/api/panel/user", { method: "POST", body });
    const ok = $("create-ok");
    ok.textContent = "کاربر «" + (d.username || username) + "» ساخته شد";
    show(ok, true);
    ["cu-username", "cu-limit", "cu-expire", "cu-hwid", "cu-note"].forEach(id => $(id).value = "");
    document.querySelectorAll("#cu-groups input:checked").forEach(c => c.checked = false);
  } catch (e) { showError($("create-error"), e.message); }
  finally { $("create-btn").disabled = false; }
}

/* ---------- global events ---------- */
document.addEventListener("click", (e) => {
  const cp = e.target.closest("[data-copy]");
  if (cp) {
    navigator.clipboard.writeText(cp.dataset.copy).then(() => {
      cp.textContent = "کپی شد ✓";
      setTimeout(() => cp.textContent = "کپی", 1500);
    });
    return;
  }
  const op = e.target.closest("[data-open]");
  if (op) { openUser(op.dataset.open); return; }
  const row = e.target.closest("tr[data-user]");
  if (row && !e.target.closest("button")) { openUser(row.dataset.user); return; }
  const dh = e.target.closest("[data-hwid]");
  if (dh) {
    if (!confirm("این دستگاه حذف شود؟")) return;
    api("/api/panel/user/" + dh.dataset.uid + "/hwids/" + encodeURIComponent(dh.dataset.hwid), { method: "DELETE" })
      .then(() => { if (currentUser) { loadHwids(currentUser.id, currentUser.username); openUser(currentUser.username); } })
      .catch(err => detailMsg(esc(err.message), false));
    return;
  }
  const rd = e.target.closest("[data-restr-del]");
  if (rd) {
    if (!confirm("محدودیت این کاربر حذف شود؟")) return;
    api("/api/panel/user-routing/" + rd.dataset.restrDel, { method: "DELETE" })
      .then(() => loadRestrictions())
      .catch(err => showError($("restr-error"), err.message));
    return;
  }
  const lp = e.target.closest("[data-loc]");
  if (lp) {
    const v = locByNode[lp.dataset.loc];
    if (!v) return;
    const want = new Set(v.groups);
    document.querySelectorAll("#loc-groups input").forEach(c => { c.checked = want.has(parseInt(c.value, 10)); });
    document.querySelectorAll("#loc-pick .btn").forEach(b => b.classList.toggle("on", b === lp));
    return;
  }
});
document.querySelectorAll(".tab").forEach(t => t.addEventListener("click", () => switchTab(t.dataset.tab)));
document.querySelectorAll("[data-goto]").forEach(b => b.addEventListener("click", () => switchTab(b.dataset.goto)));
$("login-btn").addEventListener("click", doLogin);
$("login-pass").addEventListener("keydown", e => { if (e.key === "Enter") doLogin(); });
$("logout-btn").addEventListener("click", logout);
$("search-btn").addEventListener("click", () => { usersOffset = 0; loadUsers(); });
$("search-input").addEventListener("keydown", e => { if (e.key === "Enter") { usersOffset = 0; loadUsers(); } });
$("status-filter").addEventListener("change", () => { usersOffset = 0; loadUsers(); });
$("prev-page").addEventListener("click", () => { usersOffset = Math.max(0, usersOffset - PAGE); loadUsers(); });
$("next-page").addEventListener("click", () => { usersOffset += PAGE; loadUsers(); });
$("create-btn").addEventListener("click", doCreate);
$("back-users").addEventListener("click", () => switchTab("users"));
$("dest-refresh").addEventListener("click", loadDestinations);
$("dest-user-filter").addEventListener("change", loadDestinations);

const _qs = $("quick-search");
if (_qs) _qs.addEventListener("keydown", e => {
  if (e.key === "Enter") {
    $("search-overlay").classList.add("hidden");
    switchTab("users");
    $("search-input").value = _qs.value.trim();
    usersOffset = 0;
    loadUsers();
  }
});
const _ov = $("search-overlay");
if (_ov) _ov.addEventListener("click", e => { if (e.target === _ov) _ov.classList.add("hidden"); });
const _exp = $("export-csv");
if (_exp) _exp.addEventListener("click", async () => {
  try {
    let users = [], offset = 0;
    while (offset < 5000) {
      const d = await api("/api/panel/users?limit=200&offset=" + offset);
      const batch = d.users || [];
      users = users.concat(batch);
      offset += batch.length;
      if (!batch.length || (d.total != null && offset >= d.total)) break;
    }
    const head = ["username", "status", "used_gb", "limit_gb", "coefficient", "expire", "created_at"];
    const rows = users.map(u => [
      u.username, u.status,
      ((u.used_traffic || 0) / GB).toFixed(3),
      u.data_limit == null ? "" : (u.data_limit / GB).toFixed(3),
      u.coefficient != null ? u.coefficient : 1,
      u.expire || "", u.created_at || "",
    ].map(v => `"${String(v).replace(/"/g, '""')}"`).join(","));
    const blob = new Blob(["\ufeff" + head.join(",") + "\n" + rows.join("\n")],
      { type: "text/csv;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "users.csv";
    a.click();
    URL.revokeObjectURL(a.href);
    toast("خروجی Excel آماده شد (" + users.length + " کاربر)");
  } catch (e) { toast(e.message, false); }
});

/* ---------- advanced settings ---------- */
const SETTINGS_DEFAULT = {
  mode: "dark", lang: "fa", accent: "#8b5cf6", gold: "#d4af37", cardAlpha: 3,
  font: "Vazirmatn", fontSize: 14, lineHeight: 1.8,
  sidebarCollapsed: false, sidebarW: 238, showClock: true, stickyHeader: false,
  animations: true, blur: true, glow: true, reduceMotion: false,
  showStats: true, showCharts: true, radius: 16,
  calendar: "fa", hour12: false, faDigits: true,
  toasts: true, toastSecs: 4, autosave: false,
};
let PANEL_SETTINGS = { ...SETTINGS_DEFAULT };
let savedSettings = { ...SETTINGS_DEFAULT };
window.PANEL_SETTINGS = PANEL_SETTINGS;

const I18N = {
  nav_dashboard: ["داشبورد", "Dashboard"], nav_users: ["کاربران", "Users"],
  nav_create: ["ساخت کاربر", "Create User"], nav_admins: ["ادمین‌ها", "Admins"],
  nav_destinations: ["مقصدها", "Destinations"], nav_restrictions: ["محدودیت‌ها", "Restrictions"],
  nav_settings: ["تنظیمات", "Settings"], nav_server: ["سرور و نودها", "Server & Nodes"],
  main_menu: ["منوی اصلی", "Main Menu"], brand: ["پنل مدیریت پاسارگارد", "PasarGuard Admin"],
  server_status: ["وضعیت سرور", "Server Status"], online_now: ["کاربران آنلاین الان:", "Online now:"],
  view_users: ["مشاهده کاربران", "View Users"],
  chart_activity: ["فعالیت کاربران", "User Activity"], chart_dist: ["توزیع وضعیت کاربران", "User Status"],
  chart_resources: ["منابع سرور", "Server Resources"],
  chart_growth: ["رشد کاربران — ثبت‌نام ۱۴ روز اخیر", "User Growth — last 14 days"],
  traffic: ["ترافیک کل", "Total Traffic"], nodes: ["نودها", "Nodes"], inbounds: ["اینباندها", "Inbounds"],
};
function tr(fa, en) { return (window.PANEL_SETTINGS && PANEL_SETTINGS.lang === "en") ? en : fa; }
const FONT_CSS = {
  Vazirmatn: "https://cdn.jsdelivr.net/gh/rastikerdar/vazirmatn@v33.003/Vazirmatn-font-face.css",
  Shabnam: "https://cdn.jsdelivr.net/gh/rastikerdar/shabnam-font@v5.0.1/dist/font-face.css",
  Sahel: "https://cdn.jsdelivr.net/gh/rastikerdar/sahel-font@v3.4.0/dist/font-face.css",
  Inter: "https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap",
  Roboto: "https://fonts.googleapis.com/css2?family=Roboto:wght@400;500;700&display=swap",
  Poppins: "https://fonts.googleapis.com/css2?family=Poppins:wght@400;500;600;700&display=swap",
};
function loadFont(name) {
  if (!FONT_CSS[name] || document.querySelector(`link[data-font="${name}"]`)) return;
  const l = document.createElement("link");
  l.rel = "stylesheet"; l.href = FONT_CSS[name]; l.dataset.font = name;
  document.head.appendChild(l);
}
function applySettings() {
  const s = PANEL_SETTINGS;
  const root = document.documentElement;
  const light = s.mode === "light" ||
    (s.mode === "system" && window.matchMedia("(prefers-color-scheme: light)").matches);
  document.body.classList.toggle("light", light);
  root.style.setProperty("--accent", s.accent);
  root.style.setProperty("--accent-solid", s.accent);
  root.style.setProperty("--gold", s.gold);
  root.style.setProperty("--radius", s.radius + "px");
  root.style.setProperty("--sidebar-w", s.sidebarW + "px");
  root.style.setProperty("--font-size", s.fontSize + "px");
  root.style.setProperty("--line-height", s.lineHeight);
  const alpha = Math.max(0, Math.min(30, Number(s.cardAlpha))) / 100;
  root.style.setProperty("--card", light
    ? `rgba(255,255,255,${0.35 + alpha})` : `rgba(255,255,255,${alpha})`);
  loadFont(s.font);
  document.body.style.fontFamily = `"${s.font}", Vazirmatn, Inter, Tahoma, sans-serif`;
  document.body.classList.toggle("sidebar-collapsed", !!s.sidebarCollapsed);
  document.body.classList.toggle("hide-clock", !s.showClock);
  document.body.classList.toggle("sticky-header", !!s.stickyHeader);
  document.body.classList.toggle("no-anim", !s.animations || !!s.reduceMotion);
  document.body.classList.toggle("no-blur", !s.blur);
  document.body.classList.toggle("no-glow", !s.glow);
  document.body.classList.toggle("hide-stats", !s.showStats);
  document.body.classList.toggle("hide-charts", !s.showCharts);
  const en = s.lang === "en";
  root.lang = en ? "en" : "fa";
  root.dir = en ? "ltr" : "rtl";
  TAB_TITLES = en ? TAB_TITLES_EN : TAB_TITLES_FA;
  document.querySelectorAll("[data-i18n]").forEach(el => {
    const pair = I18N[el.dataset.i18n];
    if (pair) el.textContent = en ? pair[1] : pair[0];
  });
  const active = document.querySelector(".tab.active");
  if (active) $("page-title").textContent = TAB_TITLES[active.dataset.tab] || TAB_TITLES.dashboard;
  if (active && active.dataset.tab === "dashboard" && token) loadDashboard();
  tickClock();
  syncSettingsUI();
}
function syncSettingsUI() {
  const s = PANEL_SETTINGS;
  document.querySelectorAll("[data-seg]").forEach(b =>
    b.classList.toggle("on", String(s[b.dataset.seg]) === b.dataset.val));
  document.querySelectorAll("[data-set]").forEach(el => {
    const k = el.dataset.set;
    if (el.type === "checkbox") el.checked = !!s[k];
    else el.value = s[k];
  });
  document.querySelectorAll(".swatch").forEach(el =>
    el.classList.toggle("on", el.dataset.accent.toLowerCase() === String(s.accent).toLowerCase()));
  const an = $("set-admin-name");
  if (an) an.textContent = adminName || "—";
  const ll = $("set-last-login");
  if (ll) {
    const v = localStorage.getItem("pg_panel_last_login");
    ll.textContent = v ? new Date(v).toLocaleString("fa-IR") : "—";
  }
}
async function persistSettings() {
  savedSettings = { ...PANEL_SETTINGS };
  try {
    localStorage.setItem("pg_panel_settings", JSON.stringify(PANEL_SETTINGS));
  } catch (e) {}
  if (token) {
    await api("/api/panel/settings", { method: "POST", body: { settings: PANEL_SETTINGS } });
  }
}
function settingsChanged() {
  applySettings();
  if (PANEL_SETTINGS.autosave) {
    persistSettings().catch(e => toast(e.message, false));
  }
}
document.querySelectorAll("[data-seg]").forEach(b => b.addEventListener("click", () => {
  PANEL_SETTINGS[b.dataset.seg] = b.dataset.val;
  settingsChanged();
}));
document.querySelectorAll("[data-set]").forEach(el => {
  el.addEventListener("input", () => {
    const k = el.dataset.set;
    PANEL_SETTINGS[k] = el.type === "checkbox" ? el.checked
      : (el.type === "range" ? Number(el.value) : el.value);
    settingsChanged();
  });
});
document.querySelectorAll(".swatch").forEach(el => el.addEventListener("click", () => {
  PANEL_SETTINGS.accent = el.dataset.accent;
  settingsChanged();
}));
const _save = $("set-save");
if (_save) _save.addEventListener("click", async () => {
  try { await persistSettings(); toast("تنظیمات ذخیره شد"); }
  catch (e) { toast(e.message, false); }
});
const _cancel = $("set-cancel");
if (_cancel) _cancel.addEventListener("click", () => {
  PANEL_SETTINGS = { ...savedSettings };
  window.PANEL_SETTINGS = PANEL_SETTINGS;
  applySettings();
  toast("تغییرات لغو شد");
});
const _reset = $("set-reset");
if (_reset) _reset.addEventListener("click", async () => {
  PANEL_SETTINGS = { ...SETTINGS_DEFAULT };
  window.PANEL_SETTINGS = PANEL_SETTINGS;
  applySettings();
  try { await persistSettings(); toast("تنظیمات به پیش‌فرض برگشت"); }
  catch (e) { toast(e.message, false); }
});
const _slogout = $("set-logout");
if (_slogout) _slogout.addEventListener("click", logout);
window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => {
  if (PANEL_SETTINGS.mode === "system") applySettings();
});
async function loadSettings() {
  let data = null;
  try { data = JSON.parse(localStorage.getItem("pg_panel_settings") || "null"); } catch (e) {}
  if (token) {
    try {
      const d = await api("/api/panel/settings");
      if (d && d.settings && Object.keys(d.settings).length) data = d.settings;
    } catch (e) {}
  }
  if (data && typeof data === "object") {
    PANEL_SETTINGS = { ...SETTINGS_DEFAULT, ...data };
    window.PANEL_SETTINGS = PANEL_SETTINGS;
  }
  savedSettings = { ...PANEL_SETTINGS };
  applySettings();
}

if (token) { showApp(); switchTab("dashboard"); } else { showLogin(); }
loadSettings();

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
