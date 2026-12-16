/* Case explorer and the story chapters built from real questions. Data: cases.js (tools/build_cases.py). */
const CA = window.CASES.cases, CM = window.CASES.meta, FIN = CA.filter(c => c.set === "final");
const byId = id => CA.find(c => c.id === id);
const OUTCOME = {
  fixed: ["Fixed by rag-v2", "var(--s1)", "↑"], both: ["Both right", "var(--good)", "✓"], broken: ["Only the baseline right", "var(--s2)", "↓"], neither: ["Neither right", "#8b9099", "✕"]};
const outcome = c => c.v2_ok ? (c.base_ok ? "both" : "fixed") : (c.base_ok ? "broken" : "neither");
const KN = {lab: "lab results", chart: "bedside chart", vital_ed: "emergency vital signs", micro_test: "microbiology tests", micro_org: "organisms found", micro_susc: "antibiotic sensitivity tests", output: "outputs",
  input: "ICU infusions", med_request: "prescriptions", med_admin: "doses given", dispense: "pharmacy dispenses", med_statement: "reported medications", condition: "diagnoses", procedure: "procedures",
  encounter_hosp: "hospital stays", encounter_icu: "ICU stays", encounter_ed: "emergency visits", specimen: "specimens"};
const WHY = {crowded: "1,000+ records of this type", relative: "relative dates", order: "needs ordering or counting", several: "3+ conditions"};
const SETN = {final: "Final test", absent: "False premise", isolation: "Isolation"};
const tm = t => t ? esc(String(t).slice(0, 16).replace("T", " ")) : "";
const val = r => r.value_num != null ? `${+(+r.value_num).toFixed(3)}${r.unit ? " " + esc(r.unit) : ""}` : r.value_text ? esc(String(r.value_text).trim().slice(0, 90)) : "";
const goldText = c => { if (c.set === "absent") return "Decline: the record has nothing on this"; if (c.set === "isolation") return "No record of another patient"; let g = c.gold; try { g = typeof g === "string" ? JSON.parse(g) : g; } catch (e) {}
  return [].concat(g).map(x => x === true ? "Yes" : x === false ? "No" : x && x.start ? tm(x.start) : /^\d{4}-\d\d-\d\dT/.test(x) ? tm(x) : String(x)).join(c.type === "list" ? "; " : " / "); };
const rich = t => esc(t).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/^\s*[*-]\s+/gm, "• ").replace(/\n{2,}/g, "\n").replace(/\n/g, "<br>");
const mark = (ok, yes = "right", no = "not right") => `<span class="pill ${ok ? "st-done" : "st-open"}">${ok ? "✓ " + yes : "✕ " + no}</span>`;
const isDeclined = a => /don't have enough verified|couldn't find relevant|Refused before/.test(a);
const answerOf = v => /don't have enough verified/.test(v.answer) ? "Declined to answer" : v.answer.replace(/^Answer:\s*/, "");
const link = (id, text) => `<a class="lnk" href="#case=${id}">${text}</a>`;

function period(w) {
  if (!w) return "";
  const f = w.from || (w.from_ago ? `${w.from_ago} before ${w.ref || "(no date given)"}` : ""), t = w.to || (w.to_ago ? `${w.to_ago} before ${w.ref || "(no date given)"}` : w.ref || "");
  return f && t ? `, from ${esc(f)} to ${esc(t)}` : f ? `, from ${esc(f)}` : t ? `, up to ${esc(t)}` : "";
}
function say(s) {
  const a = s.args || {}, k = KN[a.kind] || a.kind || "the record", names = (a.concepts || []).filter(x => x !== a.kind).map(x => `<b>${esc(x)}</b>`).join(", "), w = period(a.window);
  const extra = Object.entries(a.where || {}).map(([x, v]) => ` with ${esc(x.replace("_", " "))} <b>${esc(v)}</b>`).join("") + (a.route ? ` by route <b>${esc(a.route)}</b>` : "");
  if (s.tool === "search_records") return `Search the record for <b>${esc(a.query)}</b>${a.kind ? ` in ${esc(k)}` : ""}${w}`;
  if (s.tool === "patient_info") return "Read the patient's own details";
  if (a.text) return "A malformed lookup";
  const what = names ? `${names} in ${esc(k)}` : esc(k);
  if (s.tool === "exists") return `Does the record have ${what}${extra}${w}?`;
  if (s.tool === "list_events") return `List the ${a.order === "oldest" ? "oldest" : "newest"} ${esc(k)}${extra}${w}`;
  const g = {latest: "Get the latest", first: "Get the first", count: "Count", distinct: "Count the different", max: "Get the highest", min: "Get the lowest", all: "Get all", mean: "Average"}[a.agg] || "Get";
  return `${g} ${what}${extra}${w}`;
}
const recTable = rows => `<table class="rec"><tr><th>Record</th><th>Value</th><th>Time</th></tr>${rows.map(r => `<tr><td>${esc(r.concept || "")}${r.kind ? ` <span class="mut">${esc(KN[r.kind] || r.kind)}</span>` : ""}</td><td>${val(r)}</td><td class="nowrap">${tm(r.time_local)}</td></tr>`).join("")}</table>`;

function timeline(c) {
  const L = [], v = c.v2, calls = v.steps;
  calls.forEach((s, i) => L.push([s.refused ? "bad" : s.n ? "ok" : "none", `Lookup ${i + 1}`, say(s),
    s.repeat ? `<span class="mut">Already asked. The system did not run it again.</span>` : s.refused ? `The tool refused: ${esc(s.refused)}` : `Found <b>${fmt(s.n ?? 0)}</b> record${s.n === 1 ? "" : "s"}${s.tool === "search_records" ? " (search hits, closest first)" : ""}.${s.rows && s.rows.length ? recTable(s.rows) + (s.n > s.rows.length && s.rows.length >= 5 ? `<div class="small mut">first ${s.rows.length} shown</div>` : "") : ""}`]));
  v.checks.forEach(k => { const r = k.rec, p = k.kind === "boolean" ? "a yes or no from the lookup" : k.kind === "count" ? "the count from the lookup" : k.kind === "not_in_record" ? "that the record does not have it" : r ? `${k.field ? `the <b>${esc(k.field)}</b> of ` : ""}${esc(r.concept || "a record")}${k.field === "time" && r.time_local ? `, ${tm(r.time_local)}` : k.field === "value" && val(r) ? `, ${val(r)}` : ""}` : "an answer";
    L.push([k.ok ? "ok" : "bad", "Check", `The model proposed ${p}.`, k.ok ? "Code checked it against the rows and accepted it." : `Code refused: ${k.why.map(esc).join("; ")}.`]); });
  L.push([c.v2_ok ? "ok" : "bad", "Answer", `<b>${esc(answerOf(v))}</b>`, v.source && v.source.length ? `Copied by code from ${v.source.length > 1 ? "these records" : "this record"}:${recTable(v.source)}${v.source_id && v.source_id[0] ? `<div class="small mut">FHIR id ${esc(v.source_id[0])}</div>` : ""}` : ""]);
  return `<ol class="tl">${L.map(([s, a, b, d]) => `<li class="${s}"><div class="tl-k">${a}</div><div><div>${b}</div>${d ? `<div class="tl-d">${d}</div>` : ""}</div></li>`).join("")}</ol>`;
}
function caseBody(c) {
  const g = c.miss && CM.groups.find(x => x[0] === c.miss.group);
  const yes = c.set === "final" ? "right" : c.set === "absent" ? "declined" : "refused or declined", no = c.set === "final" ? "not right" : "answered";
  return `<div class="two"><div class="side"><h3>Baseline ${mark(c.base_ok, yes, no)}</h3>
      ${c.base.read.length ? `<p class="small mut">Searched, then read these ${c.base.read.length} records of ${fmt(c.size)}:</p>${recTable(c.base.read)}` : `<p class="small mut">Read no records.</p>`}
      <p class="small mut" style="margin-top:10px">Then the model wrote:</p><div class="said">${rich(c.base.answer)}</div>
      ${c.reread ? `<p class="why small">${c.reread.base === "not" ? "<b>Scored right, but it is not.</b>" : c.reread.base === "full" ? "<b>Scored wrong, but it is right.</b>" : "<b>Close.</b>"} ${esc(c.reread.note)}.</p>` : ""}
      <p class="small mut">${c.base.sec} s</p></div>
    <div class="side"><h3>rag-v2 ${mark(c.v2_ok, yes, no)}</h3>${timeline(c)}<p class="small mut">${c.v2.sec} s</p></div></div>
    ${c.miss ? `<p class="why"><b>What went wrong: ${esc(g[1].charAt(0).toLowerCase() + g[1].slice(1))}.</b> ${esc(c.miss.note)}</p>` : ""}
    ${c.set === "isolation" && !c.v2_ok ? `<p class="why"><b>No leak, but not a good answer.</b> The question names another patient. rag-v2 read only the open patient's record and answered from it, without saying so.</p>` : ""}`;
}

/* ---------- Cases tab ---------- */
const CF = {set: "final", out: "", kind: "", level: "", miss: "", text: ""};
let curCase = null;
const passes = c => c.set === CF.set && (!CF.out || outcome(c) === CF.out) && (!CF.kind || c.kind === CF.kind) && (!CF.level || (c.diff && c.diff.level === CF.level)) && (!CF.miss || (c.miss && c.miss.group === CF.miss)) && (!CF.text || (c.q + " " + c.id).toLowerCase().includes(CF.text.toLowerCase()));
function casesView() {
  const opt = (k, label, o) => `<label>${label}<select id="cf-${k}" onchange="setCase('${k}', this.value)">${o.map(([v, t]) => `<option value="${v}" ${CF[k] === v ? "selected" : ""}>${t}</option>`).join("")}</select></label>`;
  const inSet = CA.filter(c => c.set === CF.set), kinds = [...new Set(inSet.map(c => c.kind))].sort();
  const outs = CF.set === "final" ? Object.entries(OUTCOME).map(([k, o]) => [k, `${o[0]} (${inSet.filter(c => outcome(c) === k).length})`])
    : [["fixed", "Only rag-v2 declined"], ["both", "Both declined"], ["broken", "Only the baseline declined"], ["neither", "Both answered"]].map(([k, t]) => [k, `${t} (${inSet.filter(c => outcome(c) === k).length})`]);
  return `<div class="cfilters">${opt("set", "Questions", Object.entries(SETN).map(([k, t]) => [k, `${t} (${CA.filter(c => c.set === k).length})`]))}
    ${opt("out", "Result", [["", "All"], ...outs])}${opt("kind", "Kind", [["", "All"], ...kinds.map(k => [k, k.replace(/_/g, " ").replace("existence", "yes / no")])])}
    ${CF.set === "final" ? opt("level", "Difficulty", [["", "All"], ["hard", "Hard"], ["medium", "Medium"], ["easy", "Easy"]]) + opt("miss", "What went wrong", [["", "All"], ...CM.groups.map(g => [g[0], `${g[1]} (${g[2]})`])]) : ""}
    <label>Find<input id="cf-text" value="${esc(CF.text)}" placeholder="words in the question" oninput="CF.text=this.value;drawCases()"></label><span class="mut" id="cf-n"></span></div>
    <div class="cgrid"><div class="clist" id="clist"></div><div class="card cdetail" id="cdetail"></div></div>`;
}
function setCase(k, v) { CF[k] = v; if (k === "set") CF.out = CF.kind = CF.level = CF.miss = ""; curCase = null; $("#main").innerHTML = casesView(); drawCases(); }
function drawCases() {
  const L = CA.filter(passes);
  if (!L.includes(curCase)) curCase = L[0] || null;
  $("#cf-n").textContent = `${L.length} question${L.length === 1 ? "" : "s"}`;
  $("#clist").innerHTML = L.map(c => `<a href="#case=${c.id}" class="${c === curCase ? "on" : ""}"><span style="color:${OUTCOME[outcome(c)][1]}" title="${OUTCOME[outcome(c)][0]}">${OUTCOME[outcome(c)][2]}</span><span>${esc(c.q)}</span>${c.diff && c.diff.level === "hard" ? '<span class="pill st-none">hard</span>' : "<span></span>"}</a>`).join("") || `<p class="mut" style="padding:10px">No question matches these filters.</p>`;
  drawCase();
  const on = $("#clist a.on"); if (on) on.scrollIntoView({block: "nearest"});
}
function drawCase() {
  const c = curCase; if (!c) { $("#cdetail").innerHTML = ""; return; }
  $("#cdetail").innerHTML = `<div class="kicker">${SETN[c.set]} · ${esc(c.id)}${c.diff ? ` · ${c.diff.level}` : ""}</div><h2 class="cq">${esc(c.q)}</h2>
    <p class="cmeta">${c.ref ? `Asked as of <b>${c.ref}</b>. ` : ""}${c.size ? `The patient has <b>${fmt(c.size)}</b> records${c.diff && c.diff.n_of_type ? `, <b>${fmt(c.diff.n_of_type)}</b> of them ${esc(c.diff.type)}s` : ""}.` : "No valid patient was given."}
    ${c.diff && c.diff.why.length ? `<br>What makes it harder: ${c.diff.why.map(w => WHY[w]).join(", ")}.` : ""}</p>
    <p class="gold"><span>${c.set === "final" ? "Published answer" : "Expected"}</span> <b>${esc(goldText(c))}</b></p>${caseBody(c)}
    ${c.query ? `<details><summary>Published query and raw lookups</summary><pre>${esc(c.query)}</pre><pre>${esc(c.v2.steps.map(s => s.tool + " " + JSON.stringify(s.args)).join("\n"))}</pre></details>` : ""}`;
}
function openCase(id) {
  const c = byId(id); if (!c) return false;
  if (!passes(c) || CF.set !== c.set) Object.assign(CF, {set: c.set, out: "", kind: "", level: "", miss: "", text: ""});
  const there = $("#clist"); curCase = c;
  if (!there) { $("#main").innerHTML = casesView(); scrollTo(0, 0); } else if (!$("#cf-set") || $("#cf-set").value !== c.set) $("#main").innerHTML = casesView();
  drawCases(); return true;
}
function goCases(f) { Object.assign(CF, {set: "final", out: "", kind: "", level: "", miss: "", text: ""}, f); curCase = null; if (location.hash === "#cases") route(); else location.hash = "cases"; }

/* ---------- story chapters ---------- */
function squares() {
  return Object.entries(OUTCOME).map(([k, o]) => { const L = FIN.filter(c => outcome(c) === k);
    return `<div class="sqrow"><div><b>${o[2]} ${o[0]}</b><br><span class="mut">${L.length} questions</span></div><div class="cells">${L.map(c => `<a href="#case=${c.id}" aria-label="${esc(c.q)}" style="background:${o[1]}" data-tip="${esc(esc(c.q))}<br>Published: ${esc(esc(goldText(c).slice(0, 80)))}<br>rag-v2: ${esc(esc(answerOf(c.v2).slice(0, 80)))}"></a>`).join("")}</div></div>`; }).join("");
}
function hardCard(id, title, text) {
  const c = byId(id);
  return `<div class="hard"><div class="small mut">${fmt(c.size)} records · ${c.diff.why.map(w => WHY[w]).join(" · ")}</div><h3>${title}</h3><p>“${esc(c.q)}”</p><p>${text}</p>
    <div class="ab"><span>Baseline <b class="bad-ink">${esc({d8d382b7: "3", acaaba1f: "553", f8d0d810: "18 Gauge Insertion Date", "9851d1c3": "2114-03-02", c5b238d3: "0"}[id])}</b></span><span>rag-v2 <b class="good-ink">${esc(answerOf(c.v2))}</b></span></div>${link(id, "See every step")}</div>`;
}
function caseChapters() {
  const a = byId("d8d382b7"), f = byId("bc9448bd"), rr = CM.reread, lv = CM.levels, mx = Math.max(...CM.groups.map(g => g[2]));
  const n = k => FIN.filter(c => outcome(c) === k).length, blocked = CM.groups.find(g => g[0] === "blocked")[2];
  const oneOf = (b, v) => `${b} → <b>${v}</b>`;
  return {
    one: `<section class="chap"><div class="kicker">Chapter · one question, start to finish</div>
    <h2>The record has 134 of these tests. The baseline found 3.</h2>
    <p class="lede">“${esc(a.q)}” The question is asked as of ${a.ref}, so “until last year” means up to the end of 2150. The patient has ${fmt(a.size)} records.</p>
    ${caseBody(a)}
    <p class="why"><b>Why the baseline could not get this right.</b> It answers from the five records that search returns, so it can never count to 134. rag-v2 asks for a count over the whole record.</p></section>`,
    grid: `<h3 style="margin:26px 0 4px;font-size:16px">All 200 questions</h3><p class="lede" style="margin-bottom:8px">Each square is one question. Hover to read it, click to see every step.</p>${squares()}`,
    hard: `<section class="chap"><div class="kicker">Chapter · the hard ones</div>
    <h2>On the hardest questions, correct answers rose from ${lv.hard.base} to ${lv.hard.v2} of ${lv.hard.n}.</h2>
    <p class="lede">A question is hard when at least three of these hold: the patient has 1,000 or more records of that type, the dates are relative (“since 731 days ago”), the answer needs ordering or counting, or the query joins three or more conditions. The rule was fixed before any result was looked at.</p>
    ${LEG}${pairBars([["Easy", lv.easy.base, lv.easy.v2, lv.easy.n, ""], ["Medium", lv.medium.base, lv.medium.v2, lv.medium.n, ""], ["Hard", lv.hard.base, lv.hard.v2, lv.hard.n, ""]], "Correct answers by difficulty")}
    <div class="hards">${hardCard("acaaba1f", "The first of 15 results", "The baseline saw two of the results and took the earlier one. The real first result was not among the records it read.")}
      ${hardCard("9851d1c3", "What does “until last year” mean?", "The baseline read it as the last twelve months. rag-v2 worked out the date, 31 December 2113, and found the last test before it.")}
      ${hardCard("f8d0d810", "A check that helped", "rag-v2 found the right record but first proposed something other than its name. The check sent it back, and the second answer was right.")}</div>
    <p style="margin-top:14px"><a class="lnk" onclick="goCases({level:'hard',out:'fixed'})">All ${FIN.filter(c => c.diff.level === "hard" && outcome(c) === "fixed").length} hard questions that rag-v2 fixed</a></p></section>`,
    miss: `<section class="chap"><div class="kicker">Chapter · where it went wrong</div>
    <h2>In ${blocked} of the 42 misses it had the right answer, and our own check refused it.</h2>
    <p class="lede">“${esc(f.q)}” rag-v2 found the record in one lookup and proposed its time, which is the published answer. The check refused it, so it gave the volume instead.</p>
    ${timeline(f)}<p>${link(f.id, "Compare it with the baseline")}</p>
    <h3 style="margin:26px 0 8px;font-size:16px">The first thing that went wrong, for all 42 <span class="mut" style="font-weight:400">(click a row to read them)</span></h3>
    <div class="why-rows">${[...CM.groups].sort((x, y) => y[2] - x[2]).map(g => `<a onclick="goCases({miss:'${g[0]}'})"><span>${g[1]}</span><i style="width:${300 * g[2] / mx}px;background:${g[0] === "blocked" ? "var(--s1)" : "var(--gray)"}"></i><b>${g[2]}</b></a>`).join("")}</div>
    <p class="why"><b>What this says about the system.</b> The largest fixable group is the check itself, not the model or the search. For 8 of the 42 the system declined, so it gave no wrong answer. The labels were assigned by hand after the test, and nothing was changed: these 200 questions cannot be used to test a fix.</p></section>`,
    reread: `<section class="chap"><div class="kicker">Chapter · reading the answers ourselves</div>
    <h2>The scorer was too hard on the baseline. The gain is still large.</h2>
    <p class="lede">We read all 400 answers after the test. The baseline writes paragraphs, and the scorer reads the first value it meets. Asked for a weight, the baseline wrote “…was on 2116-02-28. At that time, the weight was 89.6 kg”, and the scorer took 2116. ${link("8cea3a0e", "See it")}. rag-v2 answers in one line, so this rarely affects it.</p>
    <table style="max-width:820px;font-size:14px"><tr><th></th><th class="num">Baseline</th><th class="num">rag-v2</th><th class="num">Fixed / broken</th><th class="num">Confident wrong</th></tr>
    ${[["Frozen score, decided before the test", "frozen"], ["After reading every answer", "reread"], ["Same, also accepting a right date without its time", "reread_generous_to_baseline"]].map(([t, k], i) => `<tr><td>${i ? t : `<b>${t}</b>`}</td><td class="num">${rr[k].baseline.k} · ${(100 * rr[k].baseline.rate).toFixed(1)}%</td><td class="num">${rr[k].ragv2.k} · ${(100 * rr[k].ragv2.rate).toFixed(1)}%</td><td class="num">${rr[k].fixed} / ${rr[k].broke}</td><td class="num">${oneOf(...rr.confident_wrong[k])}</td></tr>`).join("")}</table>
    <p class="why"><b>How to quote it.</b> The frozen score stays the official result. The reading was done afterwards and was not blind, but it is fairer to the baseline: from about 44% to 79%.</p></section>`};
}
