"""Render the MCP App dashboard for DeepSeek/Token Plan/Copilot usage and token speed."""

from __future__ import annotations

import json


def build_dashboard_html(initial_snapshot: dict, endpoint: str = "http://127.0.0.1:41438/usage.json") -> str:
    initial = json.dumps(initial_snapshot, ensure_ascii=False).replace("</", "<\\/")
    endpoint_json = json.dumps(endpoint)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src http://127.0.0.1:41438;">
<title>Codex 用量与速度</title>
<style>
  :root {{
    color-scheme: light dark;
    --bg: #f5f7fb;
    --card: #ffffff;
    --border: #e2e8f0;
    --text: #0f172a;
    --muted: #64748b;
    --accent: #2563eb;
    --success: #16a34a;
    --warning: #d97706;
    --danger: #dc2626;
    --bar-bg: #e2e8f0;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #0b1020;
      --card: #111827;
      --border: #263244;
      --text: #e5e7eb;
      --muted: #94a3b8;
      --accent: #60a5fa;
      --success: #4ade80;
      --warning: #fbbf24;
      --danger: #f87171;
      --bar-bg: #1f2937;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font: 13px/1.45 -apple-system, BlinkMacSystemFont, "PingFang SC", "Segoe UI", sans-serif;
  }}
  .wrap {{ padding: 14px; display: flex; flex-direction: column; gap: 12px; }}
  header {{ display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }}
  h1 {{ margin: 0; font-size: 17px; letter-spacing: -.01em; }}
  h2 {{ margin: 0 0 8px; font-size: 13px; color: var(--muted); font-weight: 600; }}
  .sub {{ margin-top: 2px; color: var(--muted); font-size: 11px; }}
  button {{
    border: 1px solid var(--border);
    background: var(--card);
    color: var(--text);
    border-radius: 8px;
    padding: 5px 10px;
    cursor: pointer;
    font: inherit;
  }}
  button:hover {{ border-color: var(--accent); }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 10px; }}
  .card, .table-card {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 12px;
    min-width: 0;
  }}
  .label {{ color: var(--muted); font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: .03em; }}
  .value {{ margin-top: 4px; font-size: 21px; line-height: 1.2; font-weight: 700; overflow-wrap: anywhere; }}
  .detail {{ margin-top: 6px; color: var(--muted); font-size: 11px; overflow-wrap: anywhere; }}
  .value.ok {{ color: var(--success); }}
  .value.warn {{ color: var(--warning); }}
  .value.bad {{ color: var(--danger); }}
  .progress {{ margin-top: 8px; height: 6px; border-radius: 999px; background: var(--bar-bg); overflow: hidden; }}
  .progress > div {{ height: 100%; width: 0; border-radius: inherit; background: var(--success); transition: width .25s ease; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 11px; }}
  th, td {{ text-align: right; padding: 5px 4px; border-bottom: 1px solid var(--border); white-space: nowrap; }}
  th:first-child, td:first-child, th:nth-child(2), td:nth-child(2) {{ text-align: left; }}
  th {{ color: var(--muted); font-weight: 600; }}
  tr:last-child td {{ border-bottom: 0; }}
  .empty {{ color: var(--muted); padding: 8px 0; }}
  .table-wrap {{ overflow-x: auto; }}
  .dot {{ display: inline-block; width: 6px; height: 6px; border-radius: 50%; background: var(--success); margin-right: 4px; }}
  .dot.err {{ background: var(--danger); }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>Codex 用量与速度</h1>
      <div class="sub"><span class="dot" id="status-dot"></span><span id="updated">正在加载…</span></div>
    </div>
    <button id="refresh" type="button">刷新</button>
  </header>
  <section class="grid">
    <article class="card">
      <div class="label">DeepSeek 余额</div>
      <div class="value" id="ds-value">—</div>
      <div class="detail" id="ds-detail"></div>
    </article>
    <article class="card">
      <div class="label">Token Plan 余量</div>
      <div class="value" id="tp-value">—</div>
      <div class="progress"><div id="tp-bar"></div></div>
      <div class="detail" id="tp-detail"></div>
    </article>
    <article class="card">
      <div class="label">GitHub Copilot</div>
      <div class="value" id="cp-value">—</div>
      <div class="progress"><div id="cp-bar"></div></div>
      <div class="detail" id="cp-detail"></div>
    </article>
    <article class="card">
      <div class="label">Token 速度</div>
      <div class="value" id="sp-value">—</div>
      <div class="detail" id="sp-detail"></div>
    </article>
  </section>
  <section class="table-card">
    <h2>最近回合</h2>
    <div class="table-wrap">
      <table>
        <thead><tr><th>时间</th><th>模型</th><th>输出</th><th>耗时</th><th>首字</th><th>tok/s</th></tr></thead>
        <tbody id="turns"></tbody>
      </table>
    </div>
    <div class="empty" id="turns-empty">暂无已完成的回合</div>
  </section>
</div>
<script>
const ENDPOINT = {endpoint_json};
const PLAN_NAMES = {{
  individual_max: "Copilot Max", individual_pro: "Copilot Pro", individual_free: "Copilot Free",
  individual: "Copilot", business: "Copilot Business", enterprise: "Copilot Enterprise"
}};
let snapshot = {initial};
let loading = false;

function setText(id, text) {{ document.getElementById(id).textContent = text; }}
function setValue(id, text, cls) {{
  const node = document.getElementById(id);
  node.textContent = text;
  node.className = "value" + (cls ? " " + cls : "");
}}
function moneySymbol(currency) {{
  return {{ CNY: "¥", USD: "$" }}[currency] || ((currency || "") + " ");
}}
function amount(value) {{
  const n = Number(value || 0);
  return n.toLocaleString("zh-CN", {{ minimumFractionDigits: 2, maximumFractionDigits: 2 }});
}}
function compact(value) {{
  const n = Number(value || 0);
  return Number.isInteger(n) ? String(n) : n.toFixed(1);
}}
function planName(plan) {{ return PLAN_NAMES[plan] || plan || "Copilot"; }}
function formatTime(ts) {{
  if (!ts) return "—";
  try {{ return new Date(ts * 1000).toLocaleTimeString("zh-CN", {{ hour12: false }}); }}
  catch (_) {{ return "—"; }}
}}

function renderDeepSeek(ds) {{
  ds = ds || {{}};
  if (!ds.ok) {{
    setValue("ds-value", "不可用", "bad");
    setText("ds-detail", ds.error || "无法获取 DeepSeek 余额");
    return;
  }}
  const symbol = moneySymbol(ds.currency);
  setValue("ds-value", symbol + amount(ds.total), ds.available === false ? "warn" : "ok");
  const state = ds.available === false ? "账户不可用" : "可用";
  const stale = ds.stale ? " · 使用缓存" : "";
  setText("ds-detail", `${{state}} · 充值 ${{symbol}}${{amount(ds.topped_up)}} · 赠送 ${{symbol}}${{amount(ds.granted)}}${{stale}}`);
}}

function renderTokenPlan(tp) {{
  tp = tp || {{}};
  const bar = document.getElementById("tp-bar");
  if (!tp.ok) {{
    const unconfigured = String(tp.error || "").includes("未配置");
    setValue("tp-value", unconfigured ? "未配置" : "不可用", unconfigured ? "warn" : "bad");
    setText("tp-detail", tp.error || "无法获取 Token Plan 额度");
    bar.style.width = "0";
    return;
  }}
  if (!tp.has_quota) {{
    setValue("tp-value", "无额度数据", "");
    setText("tp-detail", "控制台未返回额度窗口");
    bar.style.width = "0";
    return;
  }}
  const percent = Math.max(0, Math.min(100, Number(tp.remaining_percent || 0)));
  const used = Number(tp.used_percent || 0);
  const primary = tp.primary || {{}};
  const cls = percent <= 0 ? "bad" : percent < 15 ? "warn" : "ok";
  const resetTime = primary.reset_time ? new Date(primary.reset_time) : null;
  const reset = resetTime && !Number.isNaN(resetTime.getTime())
    ? ` · 重置 ${{resetTime.toLocaleDateString("zh-CN")}}`
    : "";
  const stale = tp.stale ? " · 使用缓存" : "";
  setValue("tp-value", `Token Plan 剩余 ${{compact(percent)}}%`, cls);
  setText("tp-detail", `本月已用 ${{compact(used)}}%${{reset}}${{stale}}`);
  bar.style.width = percent + "%";
  bar.style.background = cls === "bad" ? "var(--danger)" : cls === "warn" ? "var(--warning)" : "var(--success)";
}}

function renderCopilot(cp) {{
  cp = cp || {{}};
  const bar = document.getElementById("cp-bar");
  if (!cp.ok) {{
    setValue("cp-value", "不可用", "bad");
    setText("cp-detail", cp.error || "无法获取 Copilot 额度");
    bar.style.width = "0";
    return;
  }}
  const plan = planName(cp.plan);
  const premium = cp.premium || {{}};
  const reset = cp.reset_date ? ` · 重置 ${{cp.reset_date}}` : "";
  const stale = cp.stale ? " · 使用缓存" : "";
  if (premium.unlimited) {{
    setValue("cp-value", plan + " 无限", "ok");
    setText("cp-detail", "高级请求无限" + reset + stale);
    bar.style.width = "100%";
    bar.style.background = "var(--success)";
    return;
  }}
  const percent = Math.max(0, Math.min(100, Number(premium.percent_remaining || 0)));
  const used = Number(premium.used || 0);
  const entitlement = Number(premium.entitlement || 0);
  const remaining = Number(premium.remaining_credits || 0);
  const cls = percent <= 0 ? "bad" : percent < 15 ? "warn" : "ok";
  const suffix = entitlement > 0 ? `（已用 ${{compact(used)}}/${{compact(entitlement)}}）` : "";
  setValue("cp-value", `${{plan}} 剩余 ${{percent.toFixed(0)}}%`, cls);
  setText("cp-detail", `剩余 ${{compact(remaining)}}${{suffix}}${{reset}}${{stale}}`);
  bar.style.width = percent + "%";
  bar.style.background = cls === "bad" ? "var(--danger)" : cls === "warn" ? "var(--warning)" : "var(--success)";
}}

function renderSpeed(speed) {{
  const latest = speed && speed.latest;
  const live = speed && speed.live;
  const liveValue = live && live.tokens_per_second != null ? Number(live.tokens_per_second) : null;
  const latestValue = latest && latest.tokens_per_second != null ? Number(latest.tokens_per_second) : null;
  if (!(liveValue > 0) && latestValue == null) {{
    setValue("sp-value", "暂无速度", "");
    setText("sp-detail", "完成一轮对话后显示");
    return;
  }}
  const value = liveValue > 0 ? liveValue : latestValue;
  setValue("sp-value", value.toFixed(0) + " tok/s", "ok");
  const parts = [];
  if (liveValue > 0) parts.push(`实时 ${{liveValue.toFixed(0)}} tok/s`);
  if (live && live.active && !(liveValue > 0)) parts.push("等待首字");
  if (latest) {{
    if (latest.decode_tokens_per_second != null) parts.push(`解码 ${{Number(latest.decode_tokens_per_second).toFixed(0)}} tok/s`);
    if (latest.ttft_ms) parts.push(`首字 ${{(latest.ttft_ms / 1000).toFixed(2)}}s`);
    parts.push(`输出 ${{latest.output_tokens}} tok`);
    if (latest.model) parts.push(latest.model);
  }} else if (live) {{
    parts.push(`已输出 ${{live.tokens || 0}} tok`);
    if (live.model) parts.push(live.model);
  }}
  setText("sp-detail", parts.join(" · "));
}}

function renderTurns(speed) {{
  const body = document.getElementById("turns");
  const empty = document.getElementById("turns-empty");
  const recent = (speed && speed.recent) || [];
  body.replaceChildren();
  if (!recent.length) {{
    empty.style.display = "";
    return;
  }}
  empty.style.display = "none";
  for (const item of [...recent].reverse()) {{
    const row = document.createElement("tr");
    const cells = [
      formatTime(item.completed_at),
      item.model || "—",
      `${{item.output_tokens}}${{item.reasoning_tokens ? " (R" + item.reasoning_tokens + ")" : ""}}`,
      item.duration_ms ? (item.duration_ms / 1000).toFixed(2) + "s" : "—",
      item.ttft_ms ? (item.ttft_ms / 1000).toFixed(2) + "s" : "—",
      item.tokens_per_second != null ? Number(item.tokens_per_second).toFixed(0) : "—",
    ];
    for (const value of cells) {{
      const td = document.createElement("td");
      td.textContent = value;
      row.appendChild(td);
    }}
    body.appendChild(row);
  }}
}}

function render(data, error) {{
  snapshot = data || snapshot || {{}};
  renderDeepSeek(snapshot.deepseek);
  renderTokenPlan(snapshot.token_plan);
  renderCopilot(snapshot.copilot);
  renderSpeed(snapshot.speed);
  renderTurns(snapshot.speed);
  const dot = document.getElementById("status-dot");
  dot.className = "dot" + (error ? " err" : "");
  const stamp = snapshot.fetched_at ? new Date(snapshot.fetched_at * 1000).toLocaleTimeString("zh-CN", {{ hour12: false }}) : "—";
  setText("updated", error ? `刷新失败：${{error}} · 显示上次数据` : `更新于 ${{stamp}}`);
}}

async function load() {{
  if (loading) return;
  loading = true;
  try {{
    const response = await fetch(ENDPOINT + "?t=" + Date.now(), {{ cache: "no-store" }});
    if (!response.ok) throw new Error("HTTP " + response.status);
    const data = await response.json();
    render(data, null);
  }} catch (error) {{
    render(snapshot, error.message || String(error));
  }} finally {{
    loading = false;
  }}
}}

document.getElementById("refresh").addEventListener("click", load);
render(snapshot, null);
load();
setInterval(load, 3000);
</script>
</body>
</html>
"""
