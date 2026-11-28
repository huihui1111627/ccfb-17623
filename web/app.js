/* coresim 前端：原生 JS + 手绘 SVG，无外部依赖。 */
"use strict";

const state = { meta: null, services: [], detail: {}, fleet: null };

const $ = (sel) => document.querySelector(sel);
const fmt = (n) => (n === null || n === undefined) ? "—" :
  (typeof n === "number" ? n.toLocaleString("en-US", { maximumFractionDigits: 2 }) : n);
const statusPill = (s) => `<span class="pill ${s}">${s}</span>`;

async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(url + " -> " + r.status);
  return r.json();
}

// ------------------------------------------------------------- SVG 折线图

function lineChart(el, opts) {
  // opts: { x:[], series:[{name,color,data:[],yMax?}], hLine?:{value,color,label} }
  const W = 620, H = 300, PAD = { l: 58, r: 54, t: 18, b: 42 };
  const xs = opts.x;
  const allVals = opts.series.flatMap(s => s.data).filter(v => v !== null);
  let yMax = opts.yMax || Math.max(...allVals) * 1.12;
  if (opts.hLine) yMax = Math.max(yMax, opts.hLine.value * 1.08);
  const yMin = 0;
  const px = (i) => PAD.l + i * (W - PAD.l - PAD.r) / Math.max(1, xs.length - 1);
  const py = (v) => H - PAD.b - (v - yMin) * (H - PAD.t - PAD.b) / (yMax - yMin);

  let svg = `<svg class="chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">`;
  // 网格 + y 轴刻度
  for (let g = 0; g <= 4; g++) {
    const v = yMin + (yMax - yMin) * g / 4;
    const y = py(v);
    svg += `<line class="axis-line" x1="${PAD.l}" x2="${W - PAD.r}" y1="${y}" y2="${y}"/>`;
    svg += `<text class="axis-label" x="${PAD.l - 8}" y="${y + 4}" text-anchor="end">${fmt(Math.round(v))}</text>`;
  }
  // x 轴刻度
  xs.forEach((x, i) => {
    svg += `<text class="axis-label" x="${px(i)}" y="${H - PAD.b + 18}" text-anchor="middle">${x}</text>`;
  });
  svg += `<text class="axis-label" x="${(W) / 2}" y="${H - 6}" text-anchor="middle">宿主机逻辑核数</text>`;
  // 参考线
  if (opts.hLine) {
    const y = py(opts.hLine.value);
    svg += `<line class="oom-line" x1="${PAD.l}" x2="${W - PAD.r}" y1="${y}" y2="${y}"/>`;
    svg += `<text class="axis-label" fill="${opts.hLine.color}" x="${W - PAD.r}" y="${y - 6}" text-anchor="end">${opts.hLine.label}</text>`;
  }
  // 数据线
  opts.series.forEach(s => {
    const pts = s.data.map((v, i) => v === null ? null : `${px(i)},${py(v)}`).filter(Boolean).join(" ");
    svg += `<polyline fill="none" stroke="${s.color}" stroke-width="2.4" points="${pts}"/>`;
    s.data.forEach((v, i) => {
      if (v === null) return;
      svg += `<circle cx="${px(i)}" cy="${py(v)}" r="3.6" fill="${s.color}">
        <title>${xs[i]}核 · ${s.name}: ${fmt(v)}</title></circle>`;
    });
  });
  svg += `</svg>`;
  el.innerHTML = svg;
}

function barChart(el, opts) {
  // opts: { labels:[], groups:[{color,data:[]}] }
  const W = 620, H = 300, PAD = { l: 58, r: 20, t: 18, b: 48 };
  const yMax = Math.max(...opts.groups.flatMap(g => g.data)) * 1.15;
  const py = (v) => H - PAD.b - v * (H - PAD.t - PAD.b) / yMax;
  const band = (W - PAD.l - PAD.r) / opts.labels.length;
  const gw = band / (opts.groups.length + 1);
  let svg = `<svg class="chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">`;
  for (let g = 0; g <= 4; g++) {
    const v = yMax * g / 4, y = py(v);
    svg += `<line class="axis-line" x1="${PAD.l}" x2="${W - PAD.r}" y1="${y}" y2="${y}"/>`;
    svg += `<text class="axis-label" x="${PAD.l - 8}" y="${y + 4}" text-anchor="end">${fmt(Math.round(v))}</text>`;
  }
  opts.labels.forEach((lab, i) => {
    const x0 = PAD.l + i * band + band * 0.18;
    opts.groups.forEach((grp, j) => {
      const v = grp.data[i], x = x0 + j * gw, y = py(v);
      svg += `<rect x="${x}" y="${y}" width="${gw * 0.9}" height="${H - PAD.b - y}" rx="2" fill="${grp.color}">
        <title>${lab} · ${grp.name}: ${fmt(v)}</title></rect>`;
    });
    svg += `<text class="axis-label" x="${x0 + band * 0.3}" y="${H - PAD.b + 18}" text-anchor="middle">${lab}</text>`;
  });
  svg += `</svg>`;
  el.innerHTML = svg;
}

// ------------------------------------------------------------- 数据加载

async function init() {
  [state.meta, state.services, state.fleet] = await Promise.all([
    getJSON("/api/meta"), getJSON("/api/services"), getJSON("/api/fleet"),
  ]);
  const c = state.meta.container;
  $("#env-banner").textContent =
    `容器限额 ${c.cpu_limit} 核 / ${c.mem_mb}MB · 宿主机档位 ${state.meta.hosts.map(h => h.cores + "c").join(" / ")} · 集群 ${state.fleet.fleet_size} 服务`;

  const options = state.services.map(s =>
    `<option value="${s.key}">${s.name} [${s.image.split(":")[1]}]</option>`).join("");
  ["service-select", "curve-select", "config-select"].forEach(id => {
    $("#" + id).innerHTML = options;
    $("#" + id).addEventListener("change", () => renderAll($("#" + id).value));
  });
  document.querySelectorAll("nav button").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("nav button").forEach(b => b.classList.remove("active"));
      document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
      btn.classList.add("active");
      $("#tab-" + btn.dataset.tab).classList.add("active");
    });
  });
  $("#fleet-filter").addEventListener("input", renderFleet);
  $("#level-filter").addEventListener("change", renderFleet);
  await renderAll(state.services[0].key);
  renderFleet();
}

async function renderAll(serviceKey) {
  ["service-select", "curve-select", "config-select"].forEach(id => $("#" + id).value = serviceKey);
  const detail = await getJSON("/api/service/" + serviceKey);
  state.detail[serviceKey] = detail;
  renderServiceTab(detail);
  renderCurvesTab(detail);
  renderConfigTab(detail);
}

// ------------------------------------------------------------- Tab 1

function renderServiceTab(detail) {
  const svc = detail.service;
  $("#service-meta").innerHTML = `
    <div class="card"><h3>${svc.name}
      ${svc.configured ? '<span class="badge-configured">已显式配置</span>'
                       : '<span class="badge-plain">默认 sizing</span>'}</h3>
      <table>
        <tr><td class="l">镜像</td><td class="mono l">${svc.image}</td>
            <td class="l">语言</td><td class="l">${svc.language}</td></tr>
        <tr><td class="l">单请求工作量</td><td class="mono">${svc.work_ms} ms</td>
            <td class="l">入口速率</td><td class="mono">${svc.arrival_rps} req/s</td></tr>
        <tr><td class="l">说明</td><td class="l note" colspan="3">${svc.note}</td></tr>
      </table></div>`;

  const sim96 = detail.sims.find(s => s.host_cores === 96);
  const sim8 = detail.sims[0];
  const kpi = (v, k, bad, good) =>
    `<div class="card kpi ${bad ? "bad" : good ? "good" : ""}"><div class="v">${v}</div><div class="k">${k}</div></div>`;
  $("#service-kpis").innerHTML =
    kpi(sim96.total_threads, "96核宿主机线程数", sim96.total_threads > 4 * sim96.quota_cpus) +
    kpi(fmt(sim96.total_mem_mb) + "MB", "96核宿主机预留内存", sim96.oom, !sim96.oom && sim96.mem_ratio < 0.6) +
    kpi(fmt(sim96.latency_ms) + "ms", "96核宿主机延迟", sim96.status !== "ok" && sim96.status !== "ok-high") +
    kpi(statusPill(sim96.status), "96核宿主机状态", sim96.oom || sim96.status === "saturated") +
    kpi(sim8.total_threads, "8核宿主机线程数") +
    kpi(fmt(sim8.total_mem_mb) + "MB", "8核宿主机预留内存", sim8.oom, !sim8.oom);

  // 逐组件表（每个宿主机一个小表）
  $("#component-tables").innerHTML = detail.sims.map(sim => `
    <h4>${sim.host_name}（物理 ${sim.host_cores} 核 / ${sim.host_mem_mb}MB，容器限额 ${sim.quota_cpus} 核 / ${sim.limit_mb}MB）</h4>
    <table><thead><tr>
      <th class="l">组件</th><th>版本</th><th>CPU探测</th><th>内存探测</th>
      <th>视图核数</th><th>视图内存</th><th>线程</th><th>活跃线程</th><th>预留MB</th>
    </tr></thead><tbody>
    ${sim.rows.map(r => `<tr>
      <td class="l">${r.name}</td><td class="mono">${r.version}</td>
      <td>${r.cpu_aware ? '<span class="pill aware">cgroup</span>' : '<span class="pill blind">宿主机</span>'}</td>
      <td>${r.mem_aware ? '<span class="pill aware">cgroup</span>' : '<span class="pill blind">宿主机</span>'}</td>
      <td class="mono">${r.view_cpus}</td><td class="mono">${fmt(r.view_mem_mb)}</td>
      <td class="mono">${r.threads}</td><td class="mono">${r.runnable_threads}</td>
      <td class="mono">${fmt(r.mem_mb)}</td></tr>`).join("")}
    <tr style="font-weight:600;background:var(--panel2)">
      <td class="l">聚合（逐行求和）</td><td></td><td></td><td></td><td></td><td></td>
      <td class="mono">${sim.total_threads}</td><td class="mono">${sim.total_runnable}</td>
      <td class="mono">${fmt(sim.total_mem_mb)}</td></tr>
    </tbody></table>`).join("");

  $("#host-summary-table tbody").innerHTML = detail.sims.map(s => `<tr>
    <td class="l">${s.host_name}</td><td class="mono">${s.quota_cpus}</td>
    <td class="mono">${s.total_threads}</td><td class="mono">${s.total_runnable}</td>
    <td class="mono">${fmt(s.total_mem_mb)}</td>
    <td class="mono" style="color:${s.mem_ratio > 1 ? "var(--red)" : s.mem_ratio > .85 ? "var(--amber)" : ""}">${(s.mem_ratio * 100).toFixed(0)}%</td>
    <td class="mono">${(s.cs_overhead * 100).toFixed(1)}%</td>
    <td class="mono">${(s.cache_penalty * 100).toFixed(1)}%</td>
    <td class="mono">${s.service_time_ms}</td><td class="mono">${s.pwait}</td>
    <td class="mono">${fmt(s.latency_ms)}</td><td class="mono">${fmt(s.throughput)}</td>
    <td>${statusPill(s.status)}</td></tr>`).join("");
}

// ------------------------------------------------------------- Tab 2

function renderCurvesTab(detail) {
  const sims = detail.sims;
  const xs = sims.map(s => s.host_cores);
  lineChart($("#latency-chart"), {
    x: xs,
    series: [{ name: "延迟", color: "#4ea1ff", data: sims.map(s => s.latency_ms) }],
    hLine: { value: 500, color: "#e5534b", label: "OOM/饱和 500ms" },
  });
  lineChart($("#throughput-chart"), {
    x: xs,
    series: [
      { name: "实际吞吐", color: "#3fbf7f", data: sims.map(s => s.throughput) },
      { name: "入口速率", color: "#8494a8", data: sims.map(() => detail.service.arrival_rps) },
    ],
  });
  lineChart($("#threads-chart"), {
    x: xs,
    series: [
      { name: "总线程", color: "#a371f7", data: sims.map(s => s.total_threads) },
      { name: "活跃线程", color: "#e0a83e", data: sims.map(s => s.total_runnable) },
    ],
    hLine: { value: detail.sims[0].quota_cpus, color: "#e5534b", label: "限额核 2" },
  });
  lineChart($("#mem-chart"), {
    x: xs,
    series: [{ name: "预留内存", color: "#e0a83e", data: sims.map(s => s.total_mem_mb) }],
    hLine: { value: detail.sims[0].limit_mb, color: "#e5534b", label: "限额 4096MB" },
  });

  const base = sims[0];
  const bad = sims.find(s => s.oom || s.status === "saturated" ||
    (base.latency_ms && s.latency_ms > 2 * base.latency_ms));
  $("#inflection").innerHTML = bad ? `
    <p>首发问题档位：<b style="color:var(--red)">${bad.host_name}（${bad.host_cores} 核）</b></p>
    <ul class="reasons">
      ${bad.oom ? `<li>预留内存 ${fmt(bad.total_mem_mb)}MB 超过容器限额 ${bad.limit_mb}MB，触发 OOM Kill，吞吐归零</li>` : ""}
      ${bad.status === "saturated" ? `<li>${bad.total_runnable} 个活跃线程争抢 ${bad.quota_cpus} 个限额核，排队系统饱和，吞吐降到 ${fmt(bad.throughput)} rps</li>` : ""}
      ${!bad.oom && bad.status !== "saturated" ? `<li>延迟 ${fmt(bad.latency_ms)}ms 较老宿主机 ${fmt(base.latency_ms)}ms 翻倍：上下文切换损失 ${(bad.cs_overhead * 100).toFixed(1)}%，缓存失效 ${(bad.cache_penalty * 100).toFixed(1)}%</li>` : ""}
      <li>根因：组件按探测到的 <b>${bad.rows.filter(r => !r.cpu_aware).map(r => r.name).join("、") || "宿主机规格"}</b> 开线程/留内存，而探测值来自宿主机而非 cgroup 限额</li>
    </ul>` :
    `<p style="color:var(--green)">所有宿主机档位均健康，无线程/内存超订拐点。</p>`;
}

// ------------------------------------------------------------- Tab 3

function renderConfigTab(detail) {
  $("#knob-list").innerHTML = detail.knobs.map(k => `
    <div class="knob"><span class="flag">${k.flag}</span>
      <span class="val">${k.value}</span>
      <span class="desc">[${k.target}] ${k.description}</span></div>`).join("");

  const hardenedKey = detail.service.key + "-hardened";
  const hardened = state.services.find(s => s.key === hardenedKey);
  const tbody = $("#harden-table tbody");
  if (!hardened) {
    tbody.innerHTML = "";
    $("#harden-note").textContent =
      "该服务未内置加固版样例；按上方清单配置后，引擎在 configured 模式下对所有宿主机返回完全一致的线程数、内存与延迟（见 python-ml-api / go-billing 的加固版）。";
    return;
  }
  getJSON("/api/service/" + hardenedKey).then(h => {
    tbody.innerHTML = detail.sims.map((s, i) => {
      const h2 = h.sims[i];
      const danger = s.oom || s.status === "saturated";
      return `<tr>
        <td class="l">${s.host_name}</td>
        <td class="mono" style="color:${danger ? "var(--red)" : ""}">${s.total_threads}</td>
        <td class="mono" style="color:${s.oom ? "var(--red)" : ""}">${fmt(s.total_mem_mb)}</td>
        <td class="mono">${fmt(s.latency_ms)}</td>
        <td class="mono" style="color:var(--green)">${h2.total_threads}</td>
        <td class="mono" style="color:var(--green)">${fmt(h2.total_mem_mb)}</td>
        <td class="mono" style="color:var(--green)">${fmt(h2.latency_ms)}</td></tr>`;
    }).join("");
    const lats = new Set(h.sims.map(s => s.latency_ms));
    const mems = new Set(h.sims.map(s => s.total_mem_mb));
    $("#harden-note").textContent =
      `加固版在 6 档宿主机上延迟取值集合 = {${[...lats].join(", ")}}，内存集合 = {${[...mems].join(", ")}}MB —— 完全一致，与宿主机核数解耦。`;
  });
}

// ------------------------------------------------------------- Tab 4

function renderFleet() {
  const f = $("#fleet-filter").value.toLowerCase();
  const level = $("#level-filter").value;
  const recs = state.fleet.records.filter(r =>
    (!f || r.service_name.toLowerCase().includes(f) || r.image.toLowerCase().includes(f)) &&
    (!level || r.level === level));
  const sum = state.fleet.summary;
  $("#fleet-summary").innerHTML = Object.entries(sum).map(([k, v]) =>
    `<span class="pill ${k}">${k}: ${v}</span>`).join("") +
    `<span class="pill low">总计: ${state.fleet.fleet_size}</span>`;
  $("#fleet-table tbody").innerHTML = recs.slice(0, 320).map((r, i) => `
    <tr style="cursor:pointer" data-key="${r.service_key.replace(/-[0-9]{3}$/, "")}">
      <td class="l mono">${i + 1}</td>
      <td class="l">${r.service_name}${r.configured ? ' <span class="badge-configured">已配置</span>' : ""}</td>
      <td class="l mono" style="font-size:11px">${r.image}</td>
      <td class="mono"><b>${r.score}</b></td>
      <td>${statusPill(r.level)}</td>
      <td class="mono">${r.worst_host ? r.worst_host.replace("host-", "") : "—"}</td>
      <td class="mono">${r.threads_on_96}</td>
      <td class="mono" style="color:${r.oom_on_96 ? "var(--red)" : ""}">${fmt(r.mem_mb_on_96)}</td>
      <td class="mono">${r.latency_ratio_96_vs_8}×</td>
      <td class="l note" style="max-width:340px">${(r.reasons[0] || "—")}</td>
    </tr>`).join("");
  $("#fleet-table tbody").querySelectorAll("tr").forEach(tr => {
    tr.addEventListener("click", () => {
      const baseKey = tr.dataset.key;
      if (state.services.some(s => s.key === baseKey)) {
        document.querySelector('nav button[data-tab="service"]').click();
        $("#service-select").value = baseKey;
        renderAll(baseKey);
      }
    });
  });
}

init().catch(err => {
  document.body.insertAdjacentHTML("afterbegin",
    `<div style="background:var(--red);color:#fff;padding:12px 28px">加载失败: ${err.message}</div>`);
});
