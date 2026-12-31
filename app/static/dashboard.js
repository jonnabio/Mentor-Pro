"use strict";
// T075 (ADR-043): tutor dashboard. Counts come from /api/tutor/dashboard; the plan is estimated here.
// Every request carries the tutor code of the tutor session (X-Tutor-Token).
{
const LV = [["easy", "Fácil"], ["medium", "Media"], ["hard", "Difícil"]];
const LABEL = {unpracticed: "Sin practicar", insufficient_evidence: "Evidencia insuficiente",
  needs_reinforcement: "Necesita refuerzo", in_progress: "En progreso", good_proficiency: "Buen dominio",
  consolidated_mastery: "Dominio consolidado"};
const Q_PER_OBJ = 14, REVIEW_SHARE = .25, PACE_WEEKS = 6, COVER_DAYS = 21;
const MON = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];
const $ = i => document.getElementById(i);
const esc = v => String(v).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const sum = (a, f) => a.reduce((s, x) => s + f(x), 0);
const pct = (a, b) => b ? Math.round(a / b * 100) : 0;
const lvName = l => LV.find(x => x[0] === l)[1];
const fmt = d => `${d.getDate()} ${MON[d.getMonth()]} ${d.getFullYear()}`;
const fmtS = d => `${d.getDate()} ${MON[d.getMonth()]}`;
const parse = s => { const [y, m, d] = s.split("-").map(Number); return new Date(y, m - 1, d); };
const addW = (d, w) => new Date(d.getTime() + w * 7 * 864e5);
const toast = t => { const e = $("toast"); e.textContent = t; e.classList.add("on"); clearTimeout(toast.h); toast.h = setTimeout(() => e.classList.remove("on"), 3800); };
const token = () => { try { return sessionStorage.getItem("mentorpro.tutor") || ""; } catch { return ""; } };

async function api(path, method = "GET", body) {
  const r = await fetch(path, {method, cache: "no-store", body: body ? JSON.stringify(body) : undefined,
    headers: {"Content-Type": "application/json", "X-Tutor-Token": token()}});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(r.status === 403 ? "Entrá primero en la consola del tutor con tu código." : data.message_es || "No se pudo completar.");
  return data;
}

let D, S = [], STAT = [], DONE = 4, MIN = 5, HIST = [], today, cfg, DEFAULT_TARGET;
const st = {sub: null, obj: null, lv: null};

function load(data) {
  D = data; today = parse(data.today); STAT = data.statuses; DEFAULT_TARGET = data.target.default; MIN = data.min_distinct || 5;
  DONE = Math.min(...data.mastered.map(m => STAT.indexOf(m)));
  cfg = {target: data.target.date, review: data.target.review_weeks};
  S = data.subjects.filter(s => s.objectives.length).map(s => {
    const objs = s.objectives.map(o => ({code: o.code, st: STAT.indexOf(o.status),
      acc: o.distinct ? o.first_correct / o.distinct : null, n: o.distinct, k: o.first_correct, cells: {}}));
    for (const c of s.cells) {
      const o = objs.find(x => x.code === c.objective_code);
      if (o) o.cells[c.difficulty] = {ap: c.eligible, unused: c.unused, used: c.eligible - c.unused,
        pend: c.pending_review, answered: c.answered, correct: c.correct, rate: c.used_recent / data.usage_days};
    }
    for (const o of objs) for (const [l] of LV) o.cells[l] ||= {ap: 0, unused: 0, used: 0, pend: 0, answered: 0, correct: 0, rate: 0};
    return {code: s.subject, name: s.name_es, objs, hist: s.history};
  });
  HIST = S.length ? S[0].hist.map((_, i) => sum(S, s => s.hist[i])) : [0];
  if (!S.find(s => s.code === st.sub)) st.sub = S[0]?.code;
  $("target").value = cfg.target; $("review").value = String(cfg.review);
  $("asof").textContent = `Datos de hoy, ${fmt(today)} · meta: ${data.target.scope === "program" ? "programa" : "predeterminada"}`;
}

// ---------- plan
function plan() {
  const target = parse(cfg.target), newEnd = addW(target, -cfg.review);
  const weeks = Math.max(.5, (newEnd - today) / (7 * 864e5));
  const total = sum(S, s => s.objs.length), done = sum(S, s => s.objs.filter(o => o.st >= DONE).length), left = total - done;
  const back = Math.min(PACE_WEEKS, HIST.length - 1);
  const pace = back > 0 ? Math.max(0, (HIST[HIST.length - 1] - HIST[HIST.length - 1 - back]) / back) : 0;
  const projWeeks = left === 0 ? 0 : pace > 0 ? left / pace : Infinity, proj = addW(today, isFinite(projWeeks) ? projWeeks : 0);
  const perSub = S.map(s => { const l = s.objs.filter(o => o.st < DONE).length; return {s, left: l, need: l / weeks}; });
  return {target, newEnd, weeks, total, done, left, need: left / weeks, pace, proj, projWeeks, perSub,
    qWeek: Math.ceil(left / weeks * Q_PER_OBJ / (1 - REVIEW_SHARE)), ok: isFinite(projWeeks) && proj <= newEnd};
}
const subPlan = (P, s) => P.perSub.find(x => x.s === s);
const qPerWeek = need => Math.ceil(need * Q_PER_OBJ / (1 - REVIEW_SHARE));
function schedule(P) {
  const map = {};
  for (const {s, left} of P.perSub) {
    const todo = s.objs.filter(o => o.st < DONE).sort((a, b) => (b.st === 2) - (a.st === 2));
    const step = P.weeks / Math.max(left, 1);
    todo.forEach((o, i) => map[s.code + o.code] = addW(today, Math.ceil(step * (i + 1))));
  }
  return map;
}

// ---------- bank
const cellsOf = s => s.objs.flatMap(o => LV.map(([l]) => o.cells[l]));
const tot = s => { const c = cellsOf(s); return {ap: sum(c, x => x.ap), unused: sum(c, x => x.unused), used: sum(c, x => x.used), pend: sum(c, x => x.pend), rate: sum(c, x => x.rate)}; };
const days = (unused, ap, rate) => ap === 0 ? -1 : rate > 0 ? Math.round(unused / rate) : Infinity;
const daysCell = c => days(c.unused, c.ap, c.rate);
const daysSub = s => { const t = tot(s); return days(t.unused, t.ap, t.rate); };
const dTxt = d => d < 0 ? "vacía" : isFinite(d) ? d + " d" : "sin uso";
const lvl = d => d < 0 ? "empty" : d <= 3 ? "bad" : d <= 10 ? "warn" : "ok";
const chip = {ok: ["ok", "Suficiente"], warn: ["warn", "Bajo"], bad: ["bad", "Reponer"], empty: ["bad", "Vacío"]};
const worst = s => { let w = null; for (const o of s.objs) for (const [l] of LV) { const d = daysCell(o.cells[l]); if (!w || d < w.d) w = {o: o.code, l, d}; } return w; };
const bankLevel = s => { const w = worst(s), d = daysSub(s); return w.d <= 3 || d <= 7 ? "bad" : d <= 21 ? "warn" : "ok"; };
const lowCells = s => s.objs.flatMap(o => LV.map(([l]) => ({o: o.code, l, c: o.cells[l], d: daysCell(o.cells[l])}))).filter(x => x.d <= 3).sort((a, b) => a.d - b.d);
const needFor = c => Math.max(1, Math.ceil(c.rate * COVER_DAYS) - c.unused, 3 - c.unused);
// T075b: below the minimum, show the count, not a percentage that looks like mastery.
const evid = o => o.n < MIN ? (o.n ? ` · ${o.n} de ${MIN} preguntas (${o.k} ${o.k === 1 ? "correcta" : "correctas"})` : "") : ` · ${Math.round(o.acc * 100)}%`;
const statusBar = objs => `<span class="stack" aria-hidden="true">${STAT.map((_, k) => { const n = objs.filter(o => o.st === k).length; return n ? `<i class="p${k}" style="width:${n / objs.length * 100}%"></i>` : ""; }).join("")}</span>`;

function header(P) {
  if (!S.length) { $("verdict").textContent = "Todavía no hay objetivos con banco medido"; return; }
  const b = [...S].sort((a, c) => daysSub(a) - daysSub(c))[0], w = worst(b);
  $("verdict").textContent = P.left === 0 ? `Todos los objetivos dominados; mantené el repaso hasta el ${fmtS(P.target)}`
    : P.ok ? `Al ritmo actual llega a la meta del ${fmtS(P.target)}; repón primero ${w.o} ${lvName(w.l).toLowerCase()}`
    : `Faltan ${P.left} objetivos: hay que dominar ${P.need.toFixed(1)} por semana para el ${fmtS(P.target)}`;
}

function kpis(P) {
  const T = S.map(tot), low = sum(S, s => lowCells(s).length);
  $("kpis").innerHTML = [["Objetivos dominados", `${P.done}/${P.total}`, pct(P.done, P.total) + "% del programa"],
    ["Semanas a la meta", Math.max(0, Math.round((P.target - today) / (7 * 864e5))), `materia nueva hasta ${fmtS(P.newEnd)}`],
    ["Ritmo necesario", P.need.toFixed(1), "objetivos por semana", !P.ok && P.left > 0],
    ["Ritmo actual", P.pace.toFixed(1), `objetivos por semana (${PACE_WEEKS} sem.)`],
    ["Preguntas sin usar", sum(T, t => t.unused), `${sum(T, t => t.used)} usadas · ${sum(T, t => t.pend)} pendientes`],
    ["Celdas por reponer", low, "objetivo × nivel con ≤3 días", low > 0]]
    .map(([k, v, n, a]) => `<div class="kpi${a ? " alert" : ""}"><span class="small">${k}</span><b>${v}</b><span class="small">${n}</span></div>`).join("");
}

function planCard(P) {
  $("planTitle").textContent = P.left === 0 ? "Programa completo: fase de repaso" : P.ok ? `En camino: proyección ${fmt(P.proj)}`
    : `Atrasado: ${isFinite(P.projWeeks) ? "al ritmo actual termina el " + fmt(P.proj) : "sin avance en las últimas semanas"}`;
  $("planSub").textContent = `Meta ${fmt(P.target)} · materia nueva hasta ${fmt(P.newEnd)} · repaso final ${cfg.review} semanas`;
  const hard = [...P.perSub].sort((a, b) => b.need - a.need)[0];
  $("pace").innerHTML = [["Objetivos por semana", P.need.toFixed(1), "para la meta"],
    ["Preguntas por semana", P.qWeek, `${Math.round(P.qWeek * REVIEW_SHARE)} de repaso espaciado`],
    ["Sesiones por semana", Math.ceil(P.qWeek / 15), "de 15 preguntas"],
    ["Más exigente", hard ? hard.s.name : "—", hard ? `${hard.need.toFixed(2)} objetivos/sem` : ""]]
    .map(([k, v, n]) => `<div><span class="small">${k}</span><b>${esc(v)}</b><span class="small">${esc(n)}</span></div>`).join("");
  draw();
}

function draw() {
  if (!D) return;
  const P = plan(), svg = $("chart"), W = svg.clientWidth || 600, H = 260, pl = 34, pr = 10, pt = 12, pb = 26, total = Math.max(P.total, 1);
  const start = addW(today, -(HIST.length - 1)), t0 = start.getTime(), t1 = P.target.getTime();
  const X = d => pl + (d.getTime() - t0) / (t1 - t0) * (W - pl - pr), Y = v => pt + (1 - v / total) * (H - pt - pb);
  const hist = HIST.map((v, i) => `${X(addW(start, i)).toFixed(1)},${Y(v).toFixed(1)}`).join(" ");
  const projEnd = isFinite(P.projWeeks) && P.proj < P.target ? P.proj : P.target;
  const projV = Math.min(P.total, P.done + P.pace * ((projEnd - today) / (7 * 864e5)));
  let g = `<rect x="${X(P.newEnd)}" y="${pt}" width="${Math.max(0, X(P.target) - X(P.newEnd))}" height="${H - pt - pb}" fill="var(--line)"/>`;
  [0, .25, .5, .75, 1].forEach(f => { const v = Math.round(total * f); g += `<line x1="${pl}" x2="${W - pr}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)"/><text x="${pl - 6}" y="${Y(v) + 4}" text-anchor="end" font-size="12" fill="var(--mute)">${v}</text>`; });
  for (let d = new Date(start.getFullYear(), start.getMonth() + 1, 1), i = 0; d <= P.target; d = new Date(d.getFullYear(), d.getMonth() + 1, 1), i++) {
    if (W < 520 && i % 2) continue;
    g += `<text x="${X(d)}" y="${H - 8}" text-anchor="middle" font-size="12" fill="var(--mute)">${MON[d.getMonth()]}</text>`;
  }
  g += `<line x1="${X(today)}" y1="${Y(P.done)}" x2="${X(P.newEnd)}" y2="${Y(P.total)}" stroke="var(--acc)" stroke-width="2.5"/>`;
  g += `<line x1="${X(today)}" y1="${Y(P.done)}" x2="${X(projEnd)}" y2="${Y(projV)}" stroke="var(--mute)" stroke-width="2" stroke-dasharray="5 4"/>`;
  g += `<polyline points="${hist}" fill="none" stroke="var(--ink)" stroke-width="3"/><circle cx="${X(today)}" cy="${Y(P.done)}" r="4" fill="var(--ink)"/>`;
  g += `<text x="${X(P.target) - 4}" y="${pt + 14}" text-anchor="end" font-size="12" fill="var(--ink)">Repaso · meta ${fmtS(P.target)}</text><text x="${X(today) + 6}" y="${Y(P.done) + 16}" font-size="12" fill="var(--ink)">Hoy: ${P.done}</text>`;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.innerHTML = g;
}
const ro = new ResizeObserver(() => draw()); ro.observe($("chart"));

function subjects(P) {
  $("statusLegend").innerHTML = STAT.map((s, k) => `<span><i class="p${k}"></i>${LABEL[s] || esc(s)}</span>`).join("");
  $("subjects").innerHTML = S.map(s => {
    const t = tot(s), d = daysSub(s), bl = bankLevel(s), w = worst(s), all = t.ap + t.pend, sp = subPlan(P, s);
    return `<button class="sub${st.sub === s.code ? " sel" : ""}" data-s="${esc(s.code)}" aria-pressed="${st.sub === s.code}">
<span class="top"><h3 style="margin:0">${esc(s.name)}</h3><span class="chip ${chip[bl][0]}">Banco: ${chip[bl][1]}</span></span>
<span class="two"><span class="big">${s.objs.length - sp.left}/${s.objs.length} <small>dominados</small></span><span class="big">${d < 0 ? 0 : isFinite(d) ? d : "—"} <small>días de banco</small></span></span>
${statusBar(s.objs)}
<span class="small">Necesita ${sp.need.toFixed(2)} objetivos/sem · ${qPerWeek(sp.need)} preguntas/sem</span>
<span class="stack" aria-hidden="true"><i class="c-used" style="width:${pct(t.used, all)}%"></i><i class="c-av" style="width:${pct(t.unused, all)}%"></i><i class="c-pend" style="width:${pct(t.pend, all)}%"></i></span>
<span class="small">Banco: ${t.used} usadas · ${t.unused} sin usar · ${t.pend} pendientes · urgente ${esc(w.o)} ${lvName(w.l).toLowerCase()}</span>
</button>`;
  }).join("");
}

function crumbs() {
  const s = S.find(x => x.code === st.sub); if (!s) { $("crumbs").innerHTML = ""; return; }
  let h = `<button data-go="all">Todo el programa</button><span>›</span><button data-go="sub">${esc(s.name)}</button>`;
  if (st.obj) h += `<span>›</span><b>${esc(st.obj)}${st.lv ? " · " + lvName(st.lv) : ""}</b>`;
  $("crumbs").innerHTML = h;
}

function mapT(P, sch) {
  const s = S.find(x => x.code === st.sub); if (!s) return;
  $("mapTitle").textContent = `${s.name}: avance y banco por objetivo`;
  $("map").innerHTML = `<thead><tr><th>Objetivo</th><th>Avance del estudiante</th><th>Semana plan</th>${LV.map(([, n]) => `<th>${n}</th>`).join("")}</tr></thead><tbody>${s.objs.map(o => {
    const due = sch[s.code + o.code];
    return `<tr><td class="name"><button class="act" style="min-height:36px;padding:4px 8px;border-width:1px" data-o="${esc(o.code)}">${esc(o.code)}</button></td><td><span class="prog"><span class="dot p${o.st}"></span>${LABEL[STAT[o.st]]}${evid(o)}</span></td><td class="wk">${due ? fmtS(due) : "Repaso"}</td>${LV.map(([l]) => {
      const c = o.cells[l], d = daysCell(c), k = lvl(d), sel = st.obj === o.code && st.lv === l;
      return `<td class="cell"><button class="s-${k}${sel ? " sel" : ""}" data-o="${esc(o.code)}" data-l="${l}" aria-label="${esc(o.code)} ${lvName(l)}: ${c.unused} de ${c.ap} sin usar, ${dTxt(d)}">${c.unused}/${c.ap}<small>${dTxt(d)}</small></button></td>`;
    }).join("")}</tr>`;
  }).join("")}</tbody>`;
}

function panel(P, sch) {
  const s = S.find(x => x.code === st.sub); if (!s) { $("panel").innerHTML = ""; return; }
  const sp = subPlan(P, s); let h;
  if (!st.obj) {
    const t = tot(s), bad = lowCells(s), qw = qPerWeek(sp.need), need = qw * Math.ceil(P.weeks), gap = Math.max(0, need - t.unused);
    h = `<p class="small" style="margin:0">Materia</p><h2>${esc(s.name)}</h2>
${STAT.map((x, k) => { const c = s.objs.filter(o => o.st === k).length; return `<div class="meter"><span>${LABEL[x]}</span><span class="bar"><i class="p${k}" style="width:${c / s.objs.length * 100}%"></i></span><span>${c}</span></div>`; }).join("")}
<h3 style="margin-top:14px">Plan semanal</h3>
<p style="margin:0">${sp.left} objetivos por dominar antes del ${fmtS(P.newEnd)}: <b>${sp.need.toFixed(2)} por semana</b>, unas <b>${qw} preguntas/sem</b> con repaso.</p>
<p style="margin:8px 0 0">El plan usa unas ${need} preguntas nuevas; el banco tiene ${t.unused} sin usar. ${gap ? `<b style="color:var(--acc)">Faltan ${gap}.</b>` : "Alcanza."}</p>
<h3 style="margin-top:14px">Banco por reponer (${bad.length})</h3>
${bad.length ? bad.map(x => `<button class="act" data-o="${esc(x.o)}" data-l="${x.l}" style="width:100%;margin-bottom:6px">${esc(x.o)} · ${lvName(x.l)} — ${dTxt(x.d)}</button>`).join("") : `<p class="small">Ninguna celda bajo el umbral.</p>`}
<div class="btns"><button class="act primary" data-a="bulk" ${bad.length ? "" : "disabled"}>Solicitar reposición de ${bad.length} celdas</button><a class="act" href="/tutor" style="text-decoration:none">Revisar ${t.pend} pendientes</a></div>`;
  } else {
    const o = s.objs.find(x => x.code === st.obj), due = sch[s.code + o.code];
    const ap = sum(LV, ([l]) => o.cells[l].ap), un = sum(LV, ([l]) => o.cells[l].unused);
    h = `<p class="small" style="margin:0">${esc(s.name)}</p><h2>${esc(o.code)}${st.lv ? " · " + lvName(st.lv) : ""}</h2>
<p class="prog" style="font-size:16px"><span class="dot p${o.st}"></span><b>${LABEL[STAT[o.st]]}</b>${evid(o)}${o.n >= MIN ? " en primer intento" : ""}</p>${o.n < MIN ? `<p class="small" style="margin:4px 0 0">El estado necesita ${MIN} preguntas distintas en primer intento; faltan ${MIN - o.n}.</p>` : ""}
<p style="margin:4px 0 0">${due ? `Dominar antes del <b>${fmt(due)}</b>.` : "Dominado: entra en repaso espaciado."} ${STAT[o.st] === "needs_reinforcement" ? "Prioridad: refuerzo con preguntas nuevas." : ""}</p>`;
    if (st.lv) {
      const c = o.cells[st.lv], d = daysCell(c), k = lvl(d), need = needFor(c);
      h += `<h3 style="margin-top:14px">Banco · ${lvName(st.lv)} <span class="chip ${chip[k][0]}">${chip[k][1]}</span></h3>
<div class="meter"><span>Aprobadas</span><span class="bar"><i style="width:100%"></i></span><span>${c.ap}</span></div>
<div class="meter"><span>Usadas</span><span class="bar"><i style="width:${pct(c.used, c.ap)}%"></i></span><span>${c.used}</span></div>
<div class="meter"><span>Pendientes</span><span class="bar"><i style="width:${pct(c.pend, Math.max(c.ap, 1))}%;background:var(--warn)"></i></span><span>${c.pend}</span></div>
<div class="meter"><span>Acierto</span><span class="bar"><i style="width:${pct(c.correct, c.answered)}%"></i></span><span>${pct(c.correct, c.answered)}%</span></div>
<p style="margin:10px 0 0">${d < 0 ? "No hay preguntas aprobadas." : isFinite(d) ? `Alcanza para <b>${d} días</b>.` : "Sin uso en los últimos 14 días."}</p>
<div class="btns"><button class="act primary" data-a="one" data-n="${need}">Solicitar ${need} preguntas nuevas</button><a class="act" href="/tutor" style="text-decoration:none">Revisar ${c.pend} pendientes</a></div>`;
    } else h += `<p class="small" style="margin-top:12px">Banco del objetivo: ${un} sin usar de ${ap}. Toca un nivel en la tabla para actuar.</p>`;
    h += `<p class="note">La solicitud queda en cola. El gasto necesita aprobación T055 y cada pregunta pasa revisión individual.</p>`;
  }
  $("panel").innerHTML = h;
}

function q() {
  const name = c => (S.find(s => s.code === c) || {name: c}).name;
  $("queue").innerHTML = D.pending.length ? D.pending.map(r => `<tr><td>${esc(name(r.subject))}</td><td class="name">${esc(r.objective_code)}</td><td>${lvName(r.difficulty)}</td><td>${r.source === "tutor_dashboard" ? "Pedido del tutor" : esc(r.trigger)}</td><td class="small">${r.status === "open" ? "Abierta · espera aprobación de gasto" : `Candidatas generadas · ${r.candidates}`}</td><td>${r.status === "open" ? "" : `<a href="/tutor">Revisar</a>`}</td></tr>`).join("")
    : `<tr><td colspan="6" class="small">No hay solicitudes abiertas.</td></tr>`;
}

function writing() {
  const w = D.writing, box = $("writing"); box.hidden = !w; if (!w) return;
  const a = w.activity, last = a.last_practice_at ? fmt(new Date(a.last_practice_at)) : "sin práctica";
  const mx = Math.max(1, ...a.levels.map(l => l.submitted));
  $("wKpis").innerHTML = [["Textos entregados", a.submitted, `${a.exercises_submitted} ejercicios`],
    ["Evaluaciones completadas", a.evaluations_completed, `${a.exercises_evaluated} ejercicios`],
    ["Por evaluar", a.evaluations_pending, "esperan al tutor", a.evaluations_pending > 0],
    ["Mejoras entregadas", a.improvements, `${a.improvements_pending} por evaluar`],
    ["Última práctica", last, ""]]
    .map(([k, v, n, al]) => `<div class="kpi${al ? " alert" : ""}"><span class="small">${k}</span><b>${esc(v)}</b><span class="small">${esc(n)}</span></div>`).join("");
  $("wLevels").innerHTML = a.levels.map(l => `<div class="meter"><span>Nivel ${esc(l.ordinal)}</span><span class="bar"><i style="width:${l.submitted / mx * 100}%"></i></span><span>${l.evaluated}/${l.submitted}</span></div>`).join("");
  $("wDims").innerHTML = w.dimensions.map(d => `<div class="meter"><span title="${esc(d.name_es)}">${esc(d.name_es)}</span><span class="bar"><i style="width:${d.latest_points_ratio == null ? 0 : d.latest_points_ratio * 100}%;background:var(--ok)"></i></span><span>${d.average_latest_points == null ? "—" : d.average_latest_points.toFixed(1)}</span></div>`).join("");
  $("wNote").textContent = `${w.coverage.evaluated || 0} de ${w.coverage.total} criterios con evaluación. ${w.notice_es}`;
}

function all() { const P = plan(), sch = schedule(P); header(P); kpis(P); planCard(P); subjects(P); writing(); crumbs(); mapT(P, sch); panel(P, sch); q(); }

async function refresh() {
  try { load(await api("/api/tutor/dashboard")); $("status").textContent = ""; all(); }
  catch (e) { $("status").textContent = e.message; }
}

async function request(cells) {
  const s = st.sub; let made = 0, kept = 0;
  try {
    for (const c of cells) {
      const r = await api("/api/tutor/dashboard/replenishment", "POST", {subject: s, objective_code: c.o, difficulty: c.l, requested: c.n});
      r.created ? made++ : kept++;
    }
    toast(`${made} solicitudes nuevas${kept ? `, ${kept} ya estaban abiertas` : ""}. Esperan aprobación de gasto.`);
    await refresh();
  } catch (e) { toast(e.message); }
}

$("target").addEventListener("change", e => { const v = e.target.value; if (v && parse(v) > addW(today, cfg.review)) { cfg.target = v; all(); } else { e.target.value = cfg.target; toast("La fecha debe quedar después del repaso final."); } });
$("review").addEventListener("change", e => { cfg.review = +e.target.value; all(); });
$("reset").addEventListener("click", () => { cfg.target = DEFAULT_TARGET; $("target").value = DEFAULT_TARGET; all(); });
$("save").addEventListener("click", async () => {
  try { const t = await api("/api/tutor/dashboard/target", "PUT", {target_date: cfg.target, review_weeks: cfg.review, scope: $("scope").value}); toast(`Meta guardada: ${fmt(parse(t.date))}, repaso ${t.review_weeks} semanas.`); await refresh(); }
  catch (e) { toast(e.message); }
});
document.addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b || !D || ["reset", "save"].includes(b.id)) return;
  if (b.dataset.s) { st.sub = b.dataset.s; st.obj = st.lv = null; all(); }
  else if (b.dataset.o) { st.obj = b.dataset.o; st.lv = b.dataset.l || null; all(); $("panel").scrollIntoView({block: "nearest"}); }
  else if (b.dataset.go) { if (b.dataset.go === "all") window.scrollTo({top: 0}); st.obj = st.lv = null; all(); }
  else if (b.dataset.a === "one") request([{o: st.obj, l: st.lv, n: +b.dataset.n}]);
  else if (b.dataset.a === "bulk") { const s = S.find(x => x.code === st.sub); request(lowCells(s).map(x => ({o: x.o, l: x.l, n: needFor(x.c)}))); }
});
refresh();
}
