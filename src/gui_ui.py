"""零依赖本地 Web 图形化管理界面（单页 HTML/CSS/SVG/JS，无外部 CDN）。"""

from __future__ import annotations

import json


def render_dashboard_html(csrf_token: str) -> str:
    token_js = json.dumps(csrf_token)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>RUC Course Selector · 本地控制台</title>
<style>
  :root {{
    --bg: #0b1120;
    --panel: #111827;
    --panel-2: #172033;
    --border: #243044;
    --text: #e5ecf6;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --accent-2: #22d3ee;
    --ok: #22c55e;
    --warn: #f59e0b;
    --bad: #ef4444;
    --radius: 12px;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    background: radial-gradient(circle at top right, #16243d 0%, var(--bg) 52%);
    color: var(--text);
    line-height: 1.5;
  }}
  .wrap {{ max-width: 1280px; margin: 0 auto; padding: 20px; }}
  header {{
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 16px; margin-bottom: 18px;
  }}
  .brand h1 {{ margin: 0; font-size: 20px; letter-spacing: .2px; display: flex; align-items: center; gap: 10px; }}
  .brand p {{ margin: 3px 0 0; color: var(--muted); font-size: 13px; }}
  .badge {{
    display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px;
    border-radius: 999px; font-size: 12px; font-weight: 600; border: 1px solid var(--border);
    background: var(--panel-2);
  }}
  .badge.ok {{ color: #86efac; border-color: rgba(34,197,94,.4); background: rgba(34,197,94,.12); }}
  .badge.warn {{ color: #fde68a; border-color: rgba(245,158,11,.4); background: rgba(245,158,11,.12); }}
  .badge.bad {{ color: #fca5a5; border-color: rgba(239,68,68,.4); background: rgba(239,68,68,.12); }}
  .dot {{ width: 8px; height: 8px; border-radius: 50%; background: currentColor; }}
  .grid {{ display: grid; gap: 14px; }}
  .grid-3 {{ grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); }}
  .grid-2 {{ grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); }}
  .card {{
    background: rgba(17,24,39,.92); border: 1px solid var(--border); border-radius: var(--radius);
    padding: 16px; box-shadow: 0 8px 24px rgba(0,0,0,.22);
  }}
  .card h2 {{
    margin: 0 0 12px; font-size: 15px; display: flex; align-items: center;
    justify-content: space-between; gap: 8px; color: #f1f5f9;
  }}
  .kpi {{ font-size: 26px; font-weight: 700; letter-spacing: -.3px; }}
  .sub {{ font-size: 12px; color: var(--muted); }}
  .row {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }}
  .bar {{ height: 7px; background: #1f2a3e; border-radius: 999px; overflow: hidden; margin-top: 8px; }}
  .bar > span {{ display: block; height: 100%; background: linear-gradient(90deg, var(--accent), var(--ok)); transition: width .3s; }}
  button {{
    cursor: pointer; border: 1px solid var(--border); background: var(--panel-2); color: var(--text);
    padding: 7px 12px; border-radius: 8px; font-size: 13px; font-weight: 500; transition: .15s;
  }}
  button:hover {{ border-color: var(--accent); background: #1e293b; }}
  button.primary {{ background: #0284c7; border-color: #0ea5e9; color: #fff; }}
  button.primary:hover {{ background: #0369a1; }}
  button.danger {{ background: rgba(239,68,68,.16); border-color: rgba(239,68,68,.45); color: #fecaca; }}
  button.danger:hover {{ background: rgba(239,68,68,.28); }}
  button.sm {{ padding: 4px 9px; font-size: 12px; }}
  button:disabled {{ opacity: .5; cursor: not-allowed; }}
  input, select {{
    background: #0d1526; color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 7px 10px; font-size: 13px; outline: none;
  }}
  input:focus, select:focus {{ border-color: var(--accent); }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 6px; border-bottom: 1px solid rgba(36,48,68,.65); vertical-align: middle; }}
  th {{ color: var(--muted); font-weight: 500; font-size: 12px; }}
  .toggles {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px; }}
  .toggle-item {{
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 9px 11px; border: 1px solid var(--border); border-radius: 10px; background: #0f172a;
    font-size: 13px;
  }}
  .switch {{ position: relative; width: 38px; height: 22px; flex-shrink: 0; }}
  .switch input {{ opacity: 0; width: 0; height: 0; }}
  .slider {{
    position: absolute; inset: 0; background: #334155; border-radius: 999px; transition: .2s; cursor: pointer;
  }}
  .slider::before {{
    content: ""; position: absolute; width: 16px; height: 16px; left: 3px; top: 3px;
    background: #fff; border-radius: 50%; transition: .2s;
  }}
  .switch input:checked + .slider {{ background: var(--ok); }}
  .switch input:checked + .slider::before {{ transform: translateX(16px); }}
  .form-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 10px; margin-top: 12px; }}
  .field label {{ display: block; font-size: 12px; color: var(--muted); margin-bottom: 4px; }}
  .field input, .field select {{ width: 100%; }}
  pre.logs {{
    margin: 0; background: #070b14; border: 1px solid var(--border); border-radius: 10px;
    padding: 12px; max-height: 250px; overflow: auto; font-size: 12px; color: #cbd5e1;
    white-space: pre-wrap; word-break: break-all;
  }}
  .svg-box {{ background: #0d1526; border: 1px solid var(--border); border-radius: 10px; padding: 10px; }}
  .toast {{
    position: fixed; right: 20px; bottom: 20px; background: #1e293b; border: 1px solid var(--accent);
    color: var(--text); padding: 10px 14px; border-radius: 10px; font-size: 13px;
    box-shadow: 0 12px 30px rgba(0,0,0,.45); opacity: 0; transform: translateY(8px);
    transition: .2s; pointer-events: none; z-index: 99;
  }}
  .toast.show {{ opacity: 1; transform: translateY(0); }}
  .warn-banner {{
    margin-bottom: 14px; padding: 9px 14px; border-radius: 10px; font-size: 12.5px;
    background: rgba(245,158,11,.1); border: 1px solid rgba(245,158,11,.35); color: #fde68a;
  }}
  .mt {{ margin-top: 14px; }}
  .empty {{ color: var(--muted); font-size: 13px; padding: 12px 0; }}
  .cap-wrap {{ min-width: 90px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <h1>RUC Course Selector <span class="badge ok"><span class="dot"></span>127.0.0.1 本地控制台</span></h1>
      <p>零外部依赖 · CSRF 令牌保护 · 绝不在接口或页面暴露 Cookie / TOKEN 原文</p>
    </div>
    <div class="row">
      <span id="sessionBadge" class="badge warn"><span class="dot"></span>检测中</span>
      <button onclick="checkSession()">校验会话</button>
      <button onclick="reauthSession()">Tier 2 静默续登</button>
      <button class="primary" onclick="launchChoose()">浏览器登录采集</button>
    </div>
  </header>

  <div class="warn-banner">
    ⚠️ 提示：本项目仅面向即选即得（时间优先、可选可退）阶段，自动化选课可能违反校规，请自行评估风险；所有会话与目标均仅保存在本地 <code>.data/</code>。
  </div>

  <div class="grid grid-3">
    <section class="card">
      <h2>会话与 JWT 寿命 <span id="tplCount" class="sub">-</span></h2>
      <div class="kpi" id="jwtTtl">-</div>
      <div class="sub" id="sessionSub">正在读取本地会话摘要…</div>
      <div class="bar"><span id="jwtBar" style="width:0%"></span></div>
    </section>

    <section class="card">
      <h2>抢课守护引擎 <span id="selBadge" class="badge"><span class="dot"></span>idle</span></h2>
      <div class="kpi" id="selPolls">0 <span class="sub">轮询</span></div>
      <div class="sub" id="selMeta">提交 0 · 错误 0 · 待选 0</div>
      <div class="row mt">
        <button class="primary sm" onclick="apiPost('/api/selector/start')">启动抢课</button>
        <button class="danger sm" onclick="apiPost('/api/selector/stop')">停止抢课</button>
        <span id="awakeBadge" class="sub">防休眠：关闭</span>
      </div>
    </section>

    <section class="card">
      <h2>全局放课观测器（只读） <span id="obsBadge" class="badge"><span class="dot"></span>idle</span></h2>
      <div class="kpi" id="obsPolls">0 <span class="sub">采样</span></div>
      <div class="sub" id="obsMeta">分类 0 · 课程 0 · 变动 0 · 错误 0</div>
      <div class="row mt">
        <button class="primary sm" onclick="apiPost('/api/observer/start')">启动观测</button>
        <button class="danger sm" onclick="apiPost('/api/observer/stop')">停止观测</button>
      </div>
    </section>
  </div>

  <div class="grid grid-2 mt">
    <section class="card">
      <h2>按课程编号 / 关键词查课（只读）</h2>
      <div class="row">
        <input id="qCode" placeholder="kcbh / kth / 教学班ID（可逗号分隔）" style="flex:1;min-width:190px" />
        <input id="qKeyword" placeholder="课程名关键词（可选）" style="width:150px" />
        <input id="qCategory" placeholder="分类名（可选）" style="width:120px" />
        <button class="primary" id="btnSearch" onclick="searchCourses()">查询</button>
      </div>
      <div id="searchResult" class="mt empty">输入编号或关键词后点击查询，可一键加入待选列表（自动写入对应子分类模板）。</div>
    </section>

    <section class="card">
      <h2>当前待选目标课程 <button class="sm" onclick="refreshAll()">刷新</button></h2>
      <div id="targetsBox" class="empty">暂无目标课程。</div>
    </section>
  </div>

  <section class="card mt">
    <h2>
      功能开关与扩展插件（.data/config.json）
      <button class="primary sm" onclick="saveConfig()">保存配置</button>
    </h2>
    <div id="togglesGrid" class="toggles"></div>
    <div class="form-grid">
      <div class="field">
        <label>运行时间窗</label>
        <select id="cfgSchedule">
          <option value="window_24h_5min">window_24h_5min（全天整5分钟±30s）</option>
          <option value="window_5min">window_5min（07–23点整5分钟±30s）</option>
          <option value="always">always（持续轮询）</option>
        </select>
      </div>
      <div class="field"><label>抢课轮询间隔 (s)</label><input id="cfgInterval" type="number" step="0.1" min="0.1" /></div>
      <div class="field"><label>抢课限速 (req/s)</label><input id="cfgRps" type="number" step="0.5" min="0.1" /></div>
      <div class="field"><label>Burst 连击次数</label><input id="cfgBurstCount" type="number" min="1" /></div>
      <div class="field"><label>Burst 间隔 (s)</label><input id="cfgBurstInterval" type="number" step="0.05" min="0.05" /></div>
      <div class="field">
        <label>提交方式 (submit_mode)</label>
        <select id="cfgSubmitMode">
          <option value="api">api（直接发请求，最快）</option>
          <option value="hybrid">hybrid（API 优先，未知错误回退点击）</option>
          <option value="click">click（浏览器点击选课+自动确认弹窗）</option>
        </select>
      </div>
      <div class="field"><label>CDP 调试端口（可选）</label><input id="cfgCdpPort" type="number" placeholder="click/hybrid 使用" /></div>
      <div class="field"><label>观测采样周期 (s)</label><input id="cfgObsInterval" type="number" step="0.5" min="0.5" /></div>
      <div class="field"><label>观测限速 (req/s)</label><input id="cfgObsRps" type="number" step="0.1" min="0.1" /></div>
      <div class="field"><label>Webhook 地址（可选）</label><input id="cfgWebhook" placeholder="飞书 / 钉钉 / Bark URL" /></div>
      <div class="field"><label>HTTP 代理（可选）</label><input id="cfgProxy" placeholder="默认留空直连" /></div>
    </div>
    <div class="mt">
      <div class="sub" style="margin-bottom:6px">本地扩展插件（<code>extensions/</code> 与 <code>.data/extensions/</code>）</div>
      <div id="extGrid" class="toggles"></div>
    </div>
  </section>

  <div class="grid grid-2 mt">
    <section class="card">
      <h2>放号规律统计可视化 <span id="anaMeta" class="sub">-</span></h2>
      <div class="row" style="margin-bottom:10px">
        <span class="badge" id="ana5min">5min 富集: -</span>
        <span class="badge" id="ana10min">10min 富集: -</span>
        <span class="badge" id="anaDay">日间/夜间: -</span>
      </div>
      <div class="sub" style="margin-bottom:4px">mod_300 每 30 秒分桶（full_to_open 满员放出）</div>
      <div class="svg-box" id="chartMod300"></div>
      <div class="sub" style="margin:10px 0 4px">24 小时分布（满员放出）</div>
      <div class="svg-box" id="chartHourly"></div>
      <div id="topCourses" class="mt"></div>
    </section>

    <section class="card">
      <h2>实时日志（已脱敏） <button class="sm" onclick="refreshLogs()">刷新</button></h2>
      <pre id="logsBox" class="logs">暂无日志…</pre>
    </section>
  </div>
</div>
<div id="toast" class="toast"></div>

<script>
window.__GUI_TOKEN__ = {token_js};

const FLAG_LABELS = {{
  enable_selector: "启用抢课引擎",
  enable_observer: "默认开启观测器",
  enable_auto_renew: "JWT 自动续期 (Tier 1)",
  enable_profile_reauth: "rememberMe 静默重登 (Tier 2)",
  enable_watch_session: "会话热重载 (watch-session)",
  enable_watch_targets: "目标热重载 (watch-targets)",
  enable_burst: "Burst 连击抢课策略",
  enable_dry_run: "Dry-Run 演练模式（不提交）",
  enable_webhook: "Webhook 告警推送",
  enable_keep_awake: "本机防休眠（Windows）",
  enable_plugins: "启用扩展插件体系",
}};

let configInitialized = false;

function esc(v) {{
  return String(v ?? "").replace(/[&<>"']/g, s => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[s]));
}}

function toast(msg, isErr=false) {{
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.borderColor = isErr ? "var(--bad)" : "var(--accent)";
  el.classList.add("show");
  clearTimeout(window.__tt);
  window.__tt = setTimeout(() => el.classList.remove("show"), 3200);
}}

async function apiFetch(url, opts={{}}) {{
  const headers = Object.assign({{}}, opts.headers || {{}});
  if (opts.method && opts.method !== "GET") {{
    headers["X-GUI-Token"] = window.__GUI_TOKEN__;
    if (opts.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
  }}
  const res = await fetch(url, Object.assign({{}}, opts, {{ headers }}));
  let data = {{}};
  try {{ data = await res.json(); }} catch {{}}
  if (!res.ok) throw new Error(data.error || `HTTP ${{res.status}}`);
  return data;
}}

async function apiPost(url, body={{}}) {{
  try {{
    const data = await apiFetch(url, {{ method: "POST", body: JSON.stringify(body) }});
    toast(data.message || "操作成功");
    await refreshAll();
    return data;
  }} catch (e) {{
    toast(e.message, true);
  }}
}}

async function checkSession() {{ await apiPost("/api/session/check"); }}
async function reauthSession() {{ toast("正在尝试 Tier 2 静默重登…"); await apiPost("/api/session/reauth"); }}
async function launchChoose() {{ toast("已在后台拉起浏览器，请手动完成登录并点击选课。"); await apiPost("/api/session/choose", {{observe_only: false}}); }}

function badgeState(el, state) {{
  el.innerHTML = `<span class="dot"></span>${{esc(state)}}`;
  el.className = "badge " + (["running","observing","ok"].includes(state) ? "ok" : ["waiting_session","starting"].includes(state) ? "warn" : (["session_expired","error"].includes(state) ? "bad" : ""));
}}

function renderOverview(d) {{
  const s = d.session || {{}};
  const badge = document.getElementById("sessionBadge");
  if (!s.present) {{
    badge.className = "badge bad";
    badge.innerHTML = '<span class="dot"></span>未配置会话';
    document.getElementById("jwtTtl").textContent = "未登录";
    document.getElementById("sessionSub").textContent = "请点击右上角「浏览器登录采集」";
    document.getElementById("jwtBar").style.width = "0%";
  }} else {{
    const rem = s.token_remaining_seconds;
    const hrs = rem != null ? (rem / 3600) : null;
    const pct = rem != null ? Math.max(0, Math.min(100, rem / 43200 * 100)) : 0;
    badge.className = "badge " + (rem > 1800 ? "ok" : (rem > 0 ? "warn" : "bad"));
    badge.innerHTML = `<span class="dot"></span>${{rem > 0 ? "会话就绪" : "令牌已过期"}}`;
    document.getElementById("jwtTtl").textContent = hrs != null ? `${{hrs.toFixed(2)}} h` : "未知";
    document.getElementById("sessionSub").textContent = `提交模板：${{s.has_submit_template ? "已配置" : "缺失"}} · ${{(rem ?? 0).toFixed(0)}}s`;
    document.getElementById("jwtBar").style.width = `${{pct}}%`;
  }}
  document.getElementById("tplCount").textContent = `${{s.templates_count ?? 0}} 个分类模板`;

  const sel = d.selector || {{}};
  badgeState(document.getElementById("selBadge"), sel.state || "idle");
  document.getElementById("selPolls").innerHTML = `${{sel.polls_total ?? 0}} <span class="sub">轮询</span>`;
  document.getElementById("selMeta").textContent = `提交 ${{sel.submits_total ?? 0}} · 错误 ${{sel.errors_total ?? 0}} · 待选 ${{(sel.active_targets || []).length}}`;
  document.getElementById("awakeBadge").textContent = `防休眠：${{d.keep_awake_active ? "开启中" : (d.keep_awake_supported ? "未开启" : "当前系统不支持")}}`;

  const obs = d.observer || {{}};
  badgeState(document.getElementById("obsBadge"), obs.state || "idle");
  document.getElementById("obsPolls").innerHTML = `${{obs.polls_total ?? 0}} <span class="sub">采样</span>`;
  document.getElementById("obsMeta").textContent = `分类 ${{obs.categories_count ?? 0}} · 课程 ${{obs.tracked_courses ?? 0}} · 变动 ${{obs.events_total ?? 0}} · 错误 ${{obs.errors_total ?? 0}}`;

  const targets = d.targets || [];
  const tBox = document.getElementById("targetsBox");
  if (!targets.length) {{
    tBox.className = "empty";
    tBox.textContent = "暂无目标课程。可通过左侧按编号查询并一键添加。";
  }} else {{
    tBox.className = "";
    tBox.innerHTML = `<table><thead><tr><th>课程/教学班</th><th>编号</th><th>教师</th><th>ID</th><th></th></tr></thead><tbody>` +
      targets.map((t, i) => `<tr><td><b>${{esc(t.class_name)}}</b><div class="sub">${{esc(t.course_name)}}</div></td><td>${{esc(t.kcbh || "-")}}</td><td>${{esc(t.teachers)}}</td><td><code>${{esc(t.teaching_class_id)}}</code></td><td><button class="danger sm" onclick="deleteTarget(${{i+1}})">删除</button></td></tr>`).join("") +
      `</tbody></table>`;
  }}

  if (!configInitialized && d.config) {{
    configInitialized = true;
    const f = d.config.features || {{}};
    document.getElementById("togglesGrid").innerHTML = Object.keys(FLAG_LABELS).map(k => `
      <label class="toggle-item">
        <span>${{FLAG_LABELS[k]}}</span>
        <span class="switch"><input type="checkbox" data-flag="${{k}}" ${{f[k] ? "checked" : ""}} /><span class="slider"></span></span>
      </label>`).join("");
    document.getElementById("cfgSchedule").value = d.config.schedule_mode || "window_24h_5min";
    document.getElementById("cfgInterval").value = d.config.query_interval_seconds ?? 1.0;
    document.getElementById("cfgRps").value = d.config.global_requests_per_second ?? 3.0;
    document.getElementById("cfgBurstCount").value = d.config.burst_count ?? 3;
    document.getElementById("cfgBurstInterval").value = d.config.burst_interval_seconds ?? 0.25;
    document.getElementById("cfgSubmitMode").value = d.config.submit_mode || "api";
    document.getElementById("cfgCdpPort").value = d.config.cdp_port || "";
    document.getElementById("cfgObsInterval").value = d.config.observer_interval_seconds ?? 4.0;
    document.getElementById("cfgObsRps").value = d.config.observer_rps ?? 1.5;
    document.getElementById("cfgWebhook").value = d.config.webhook_url || "";
    document.getElementById("cfgProxy").value = d.config.proxy_url || "";

    const exts = d.extensions || [];
    const enabledSet = new Set(d.config.enabled_extensions || []);
    document.getElementById("extGrid").innerHTML = exts.length ? exts.map(x => `
      <label class="toggle-item">
        <div><b>${{esc(x.name)}}</b><div class="sub">${{esc(x.description)}}</div></div>
        <span class="switch"><input type="checkbox" data-ext="${{esc(x.name)}}" ${{enabledSet.has(x.name) ? "checked" : ""}} /><span class="slider"></span></span>
      </label>`).join("") : '<div class="empty">未发现扩展插件。</div>';
  }}
}}

async function saveConfig() {{
  const features = {{}};
  document.querySelectorAll("[data-flag]").forEach(el => {{ features[el.dataset.flag] = el.checked; }});
  const enabled_extensions = [];
  document.querySelectorAll("[data-ext]").forEach(el => {{ if (el.checked) enabled_extensions.push(el.dataset.ext); }});
  const patch = {{
    features,
    enabled_extensions,
    schedule_mode: document.getElementById("cfgSchedule").value,
    query_interval_seconds: parseFloat(document.getElementById("cfgInterval").value || "1"),
    global_requests_per_second: parseFloat(document.getElementById("cfgRps").value || "3"),
    burst_count: parseInt(document.getElementById("cfgBurstCount").value || "3", 10),
    burst_interval_seconds: parseFloat(document.getElementById("cfgBurstInterval").value || "0.25"),
    submit_mode: document.getElementById("cfgSubmitMode").value,
    cdp_port: document.getElementById("cfgCdpPort").value.trim() ? parseInt(document.getElementById("cfgCdpPort").value.trim(), 10) : null,
    observer_interval_seconds: parseFloat(document.getElementById("cfgObsInterval").value || "4"),
    observer_rps: parseFloat(document.getElementById("cfgObsRps").value || "1.5"),
    webhook_url: document.getElementById("cfgWebhook").value.trim() || null,
    proxy_url: document.getElementById("cfgProxy").value.trim() || null,
  }};
  configInitialized = false;
  await apiPost("/api/config", patch);
}}

async function searchCourses() {{
  const btn = document.getElementById("btnSearch");
  btn.disabled = true;
  btn.textContent = "查询中…";
  try {{
    const data = await apiFetch("/api/courses/search", {{
      method: "POST",
      body: JSON.stringify({{
        codes: document.getElementById("qCode").value.trim(),
        keyword: document.getElementById("qKeyword").value.trim(),
        category: document.getElementById("qCategory").value.trim(),
      }})
    }});
    const box = document.getElementById("searchResult");
    const items = data.matches || [];
    if (!items.length) {{
      box.className = "mt empty";
      box.textContent = "未匹配到任何教学班。" + (data.unmatched_codes?.length ? ` 未命中：${{data.unmatched_codes.join(", ")}}` : "");
      return;
    }}
    box.className = "mt";
    box.innerHTML = `<table><thead><tr><th>课程/教学班</th><th>编号 / 班号</th><th>余量</th><th></th></tr></thead><tbody>` +
      items.map(m => {{
        const max = m.xxrs || 0, cur = m.xkrs || 0;
        const pct = max > 0 ? Math.min(100, cur / max * 100) : 0;
        return `<tr><td><b>${{esc(m.class_name)}}</b><div class="sub">${{esc(m.category_label)}} · ${{esc(m.teachers)}} · ${{esc(m.time)}}</div></td>` +
          `<td><code>${{esc(m.kcbh)}}</code><div class="sub">${{esc(m.kth)}}</div></td>` +
          `<td class="cap-wrap">${{cur}}/${{max}}<div class="bar"><span style="width:${{pct}}%;background:${{cur < max ? 'var(--ok)' : 'var(--warn)'}}"></span></div></td>` +
          `<td><button class="primary sm" onclick="addTarget('${{esc(m.teaching_class_id)}}')">加入</button></td></tr>`;
      }}).join("") + `</tbody></table>`;
  }} catch (e) {{
    toast(e.message, true);
  }} finally {{
    btn.disabled = false;
    btn.textContent = "查询";
  }}
}}

async function addTarget(id) {{
  await apiPost("/api/targets/add", {{ teaching_class_id: id }});
}}

async function deleteTarget(idx) {{
  try {{
    const data = await apiFetch(`/api/targets/${{idx}}`, {{ method: "DELETE" }});
    toast(data.message || "已删除");
    await refreshAll();
  }} catch (e) {{
    toast(e.message, true);
  }}
}}

function svgBars(values, labels) {{
  const max = Math.max(1, ...values);
  const w = 520, h = 110, pad = 18;
  const bw = (w - pad * 2) / values.length;
  const bars = values.map((v, i) => {{
    const bh = Math.round((v / max) * (h - 32));
    const x = pad + i * bw + 2;
    const y = h - 20 - bh;
    return `<rect x="${{x}}" y="${{y}}" width="${{Math.max(4, bw - 4)}}" height="${{bh}}" rx="3" fill="${{v > 0 ? '#38bdf8' : '#1e293b'}}" />` +
           (v > 0 ? `<text x="${{x + (bw-4)/2}}" y="${{Math.max(10, y - 3)}}" text-anchor="middle" font-size="9" fill="#e5ecf6">${{v}}</text>` : "") +
           `<text x="${{x + (bw-4)/2}}" y="${{h - 6}}" text-anchor="middle" font-size="8.5" fill="#94a3b8">${{labels[i]}}</text>`;
  }}).join("");
  return `<svg viewBox="0 0 ${{w}} ${{h}}" width="100%" height="${{h}}">${{bars}}</svg>`;
}}

async function refreshAnalyze() {{
  try {{
    const a = await apiFetch("/api/analyze");
    document.getElementById("anaMeta").textContent = `${{a.duration_hours ?? 0}}h · ${{a.categories_seen ?? 0}} 分类 · ${{a.total_change_events ?? 0}} 变动`;
    const f = a.full_to_open_boundary || {{}};
    document.getElementById("ana5min").textContent = `5min 富集: ${{f.near_5min_enrichment ?? 0}}x (${{f.near_5min_count ?? 0}}/${{f.count ?? 0}})`;
    document.getElementById("ana10min").textContent = `10min 富集: ${{f.near_10min_enrichment ?? 0}}x (${{f.near_10min_count ?? 0}}/${{f.count ?? 0}})`;
    const dvn = a.day_vs_night || {{}};
    document.getElementById("anaDay").textContent = `日间/夜间: ${{dvn.day_07_23?.full_to_open ?? 0}} / ${{dvn.night_23_07?.full_to_open ?? 0}}`;
    const b300 = f.mod_300_30s_buckets || new Array(10).fill(0);
    document.getElementById("chartMod300").innerHTML = svgBars(b300, b300.map((_, i) => `${{i*30}}s`));
    const hourly = Array.from({{length:24}}, (_, h) => (a.hourly?.[String(h).padStart(2,"0")]?.full_to_open ?? 0));
    document.getElementById("chartHourly").innerHTML = svgBars(hourly, hourly.map((_, i) => i % 2 === 0 ? String(i).padStart(2,"0") : ""));
    const top = a.top_released_courses || [];
    document.getElementById("topCourses").innerHTML = top.length ? `<div class="sub">放出最频繁课程 Top ${{top.length}}：${{top.map(x => `${{esc(x.course)}}(${{x.count}})`).join(" · ")}}</div>` : "";
  }} catch {{}}
}}

async function refreshLogs() {{
  try {{
    const d = await apiFetch("/api/logs?lines=80");
    const el = document.getElementById("logsBox");
    el.textContent = (d.lines || []).join("\\n") || "暂无日志…";
    el.scrollTop = el.scrollHeight;
  }} catch {{}}
}}

async function refreshAll() {{
  try {{
    const ov = await apiFetch("/api/overview");
    renderOverview(ov);
  }} catch {{}}
  await Promise.all([refreshAnalyze(), refreshLogs()]);
}}

refreshAll();
setInterval(refreshAll, 5000);
</script>
</body>
</html>
"""
