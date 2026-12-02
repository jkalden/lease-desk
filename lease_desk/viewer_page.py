"""The review page served by viewer.py: one HTML file, no external resources."""

PAGE = r"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>lease-desk Prüfen</title>
<style>
:root {
  --bg: #f6f5f2; --panel: #ffffff; --ink: #1d1d1b; --muted: #6b6a66; --line: #e3e1db;
  --dark: #2b2b29; --spot: #ffe3a3; --spot-ink: #7a4b00; --active: #ff7a1a;
  --quote: #d7e8ff; --quote-active: #9cc6ff; --ok: #1f7a4d; --err: #b3261e;
  --mono: ui-monospace, "Cascadia Mono", Consolas, monospace;
}
* { box-sizing: border-box; }
html, body { height: 100%; margin: 0; }
body { background: var(--bg); color: var(--ink);
  font: 15px/1.45 "Segoe UI", system-ui, -apple-system, sans-serif; display: flex;
  flex-direction: column; }
header { display: flex; align-items: center; gap: 14px; padding: 10px 16px;
  background: var(--panel); border-bottom: 1px solid var(--line); flex-wrap: wrap; }
.brand { font-weight: 650; letter-spacing: .2px; }
.brand span { color: var(--muted); font-weight: 400; margin-left: 4px; }
select, button, input { font: inherit; }
select { padding: 5px 8px; border: 1px solid var(--line); border-radius: 6px;
  background: #fff; max-width: min(420px, 100%); min-width: 0; }
.tabs { display: flex; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; }
.tabs button { border: 0; background: #fff; padding: 6px 12px; cursor: pointer; }
.tabs button + button { border-left: 1px solid var(--line); }
.tabs button.on { background: var(--dark); color: #fff; }
.tabs b { font-weight: 600; margin-left: 4px; }
.spacer { flex: 1; }
#overall { color: var(--muted); font-size: 13px; }
main { flex: 1; display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  min-height: 0; }
#left { background: var(--dark); display: flex; flex-direction: column; min-height: 0; }
.tools { display: flex; align-items: center; gap: 6px; padding: 8px 10px; color: #ddd;
  font-size: 13px; border-bottom: 1px solid #3a3a37; }
.tools button { background: #3a3a37; color: #eee; border: 0; border-radius: 5px;
  padding: 3px 9px; cursor: pointer; }
.tools button:hover { background: #4a4a46; }
.tools .grow { flex: 1; }
#imgwrap { flex: 1; overflow: auto; position: relative; }
#imgbox { position: relative; margin: 12px auto; width: 92%; }
#img { width: 100%; display: block; background: #fff; box-shadow: 0 2px 12px #0006; }
#pin { position: absolute; left: -2px; right: -2px; height: 0; border-top: 2px dashed
  var(--active); pointer-events: none; display: none; }
#pin::before { content: "\279C"; position: absolute; left: -26px; top: -15px;
  color: var(--active); font-size: 22px; }
#pin span { position: absolute; right: 0; top: -22px; background: var(--active); color: #fff;
  font-size: 11px; padding: 1px 6px; border-radius: 4px; }
#pdf { width: 100%; height: 100%; border: 0; background: #fff; }
#noimg { color: #bbb; padding: 40px; text-align: center; }
#right { display: flex; flex-direction: column; min-height: 0; border-left: 1px solid var(--line); }
#text { flex: 1; overflow: auto; padding: 8px 22px 30px 40px; }
.page { margin: 14px 0 26px; }
.phead { font-size: 12px; text-transform: uppercase; letter-spacing: .08em; color: var(--muted);
  border-bottom: 1px solid var(--line); padding-bottom: 4px; margin-bottom: 10px;
  cursor: pointer; display: flex; gap: 10px; }
.phead .src { text-transform: none; letter-spacing: 0; }
.ptext { white-space: pre-wrap; overflow-wrap: anywhere; font-family: var(--mono);
  font-size: 13.5px; line-height: 1.6; }
.spot { background: var(--spot); color: var(--spot-ink); border-radius: 3px; padding: 0 2px;
  cursor: pointer; position: relative; }
.spot.unread { font-style: italic; }
.spot.active { background: var(--active); color: #fff; box-shadow: 0 0 0 3px #ff7a1a40; }
.spot.active::before, .quote.active::before { content: "\279C"; position: absolute;
  left: -30px; top: -3px; font-size: 20px; color: var(--active); font-family: system-ui;
  animation: nudge 1s ease-in-out infinite; }
.quote { background: var(--quote); border-radius: 3px; position: relative; cursor: pointer; }
.quote.active { background: var(--quote-active); }
@keyframes nudge { 50% { transform: translateX(5px); } }
#bar { border-top: 1px solid var(--line); background: var(--panel); padding: 12px 18px 14px;
  box-shadow: 0 -4px 14px #0000000d; }
.where { font-size: 12px; color: var(--muted); margin-bottom: 4px; }
.what { font-size: 16px; margin-bottom: 4px; }
.what code { font-family: var(--mono); background: var(--spot); padding: 1px 5px;
  border-radius: 4px; }
.why { font-size: 13px; color: var(--muted); }
.ask { font-size: 14px; margin: 4px 0; }
.row { display: flex; gap: 8px; margin-top: 10px; flex-wrap: wrap; }
.row input { flex: 1 1 200px; min-width: 0; padding: 8px 10px; border: 1px solid #c9c6bd;
  border-radius: 7px; }
.row input:focus { outline: 2px solid var(--active); border-color: transparent; }
.btn { border: 1px solid #c9c6bd; background: #fff; border-radius: 7px; padding: 7px 12px;
  cursor: pointer; white-space: nowrap; }
.btn:hover { background: #f1efe9; }
.btn.primary { background: var(--dark); color: #fff; border-color: var(--dark); }
.btn.good { border-color: var(--ok); color: var(--ok); }
.choices { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }
.keys { font-size: 12px; color: var(--muted); margin-top: 8px; }
.keys kbd { font-family: var(--mono); background: #eee; border-radius: 3px; padding: 0 4px; }
.done { padding: 6px 0; }
.done strong { color: var(--ok); }
#toast { position: fixed; bottom: 18px; left: 50%; transform: translateX(-50%);
  background: var(--err); color: #fff; padding: 8px 14px; border-radius: 8px; display: none;
  max-width: 80vw; }
@media (max-width: 900px) {
  main { grid-template-columns: 1fr; grid-template-rows: 40vh minmax(0, 1fr); }
  #text { padding: 8px 12px 20px 34px; }
  #bar { max-height: 55vh; overflow: auto; }
}
</style>
</head>
<body>
<header>
  <div class="brand">lease-desk<span>Prüfen</span></div>
  <select id="doc" aria-label="Dokument"></select>
  <div class="tabs">
    <button data-mode="readings">Lesestellen<b id="nR"></b></button>
    <button data-mode="values">Werte<b id="nV"></b></button>
  </div>
  <div class="spacer"></div>
  <div id="overall"></div>
</header>
<main>
  <section id="left">
    <div class="tools">
      <button id="prev" title="vorige Seite">&#8249;</button>
      <span id="plabel"></span>
      <button id="next" title="nächste Seite">&#8250;</button>
      <span class="grow"></span>
      <button id="zout" title="kleiner">&minus;</button>
      <button id="zfit">Einpassen</button>
      <button id="zin" title="größer">+</button>
    </div>
    <div id="imgwrap">
      <div id="imgbox"><img id="img" alt=""><div id="pin"><span>ungefähr hier</span></div></div>
      <iframe id="pdf" hidden title="PDF"></iframe>
      <div id="noimg" hidden>Kein Bild für diese Seite.</div>
    </div>
  </section>
  <section id="right">
    <div id="text"></div>
    <div id="bar"></div>
  </section>
</main>
<div id="toast"></div>
<script>
const TOKEN = "__TOKEN__";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({"&": "&amp;", "<": "&lt;",
  ">": "&gt;", '"': "&quot;"}[c]));
let docs = [], doc = null, mode = "readings", pos = 0, shownPage = 1, zoom = 1;
const skipped = new Set();

async function api(path, body) {
  const opts = body ? {method: "POST", headers: {"Content-Type": "application/json",
    "X-Token": TOKEN}, body: JSON.stringify(body)} : {};
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Fehler");
  return data;
}
function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.style.display = "block";
  clearTimeout(toast.timer); toast.timer = setTimeout(() => t.style.display = "none", 4000);
}

// ---------------------------------------------------------------- items to answer
function readingItems() {
  const out = [];
  for (const p of doc.pages) p.spots.forEach((s, i) => out.push({page: p.page, i, ...s,
    key: `${p.page}:${s.start}:${s.mark}`}));
  return out;
}
function valueItems() {
  return doc.questions.map((q) => ({...q, page: q.pages[0] || 1, key: q.field}));
}
const items = () => (mode === "readings" ? readingItems() : valueItems());
function current() {
  const list = items();
  if (!list.length) return null;
  pos = Math.min(pos, list.length - 1);
  return list[pos];
}

// ---------------------------------------------------------------- quote search
function findQuote(text, quote) {
  if (!quote) return null;
  if (quote.includes(" … ")) {  // several quotes of a clause: point at the first found
    for (const part of quote.split(" … ")) {
      const r = findQuote(text, part);
      if (r) return r;
    }
    return null;
  }
  let at = text.indexOf(quote);
  if (at >= 0) return [at, at + quote.length];
  const words = quote.split(/\s+/).filter(Boolean).map((w) =>
    w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  if (!words.length) return null;
  const m = new RegExp(words.join("[\\s\\-]+")).exec(text);
  return m ? [m.index, m.index + m[0].length] : null;
}

// ---------------------------------------------------------------- rendering
function renderText() {
  const cur = current();
  let html = "";
  for (const p of doc.pages) {
    const ranges = [];
    if (mode === "readings") {
      p.spots.forEach((s) => ranges.push({start: s.start, end: s.start + s.mark.length,
        cls: "spot" + (s.reading === null ? " unread" : ""),
        label: s.reading === null ? "unleserlich" : s.reading,
        active: cur && cur.page === p.page && cur.start === s.start, key: s.start}));
    } else {
      doc.questions.forEach((q, n) => {
        if (!q.pages.includes(p.page)) return;
        const r = findQuote(p.text, q.quote);
        if (r) ranges.push({start: r[0], end: r[1], cls: "quote", label: null,
          active: cur && cur.field === q.field, key: n});
      });
    }
    ranges.sort((a, b) => a.start - b.start);
    let out = "", at = 0;
    for (const r of ranges) {
      if (r.start < at) continue;
      out += esc(p.text.slice(at, r.start));
      const inner = r.label === null ? esc(p.text.slice(r.start, r.end)) : esc(r.label);
      out += `<span class="${r.cls}${r.active ? " active" : ""}" data-key="${r.key}"` +
        ` data-page="${p.page}">${inner}</span>`;
      at = r.end;
    }
    out += esc(p.text.slice(at));
    const src = p.source === "ocr_llm" ? "Abschrift" : p.source === "text" ? "Textebene"
      : "noch nicht gelesen";
    html += `<div class="page" id="page-${p.page}"><div class="phead" data-page="${p.page}">` +
      `<span>Seite ${p.page}</span><span class="src">${src}</span></div>` +
      `<div class="ptext">${out || "<em>kein Text</em>"}</div></div>`;
  }
  $("text").innerHTML = html;
  for (const el of document.querySelectorAll(".spot, .quote")) {
    el.onclick = () => {
      const list = items();
      const page = +el.dataset.page;
      const idx = list.findIndex((it) => it.page === page && (mode === "readings"
        ? it.start === +el.dataset.key : doc.questions[+el.dataset.key].field === it.field));
      if (idx >= 0) { pos = idx; render(); }
    };
  }
  for (const el of document.querySelectorAll(".phead")) el.onclick = () => showPage(
    +el.dataset.page);
  const active = document.querySelector(".spot.active, .quote.active");
  if (active) active.scrollIntoView({block: "center", behavior: "smooth"});
}

function linesBefore(text, index) { return text.slice(0, index).split("\n").length - 1; }

function showPage(n, pinAt) {
  shownPage = Math.max(1, Math.min(n, doc.pages.length));
  $("plabel").textContent = `Seite ${shownPage} von ${doc.pages.length}`;
  const img = $("img"), pdf = $("pdf"), box = $("imgbox");
  const src = `/image/${encodeURIComponent(doc.doc_id)}/${shownPage}`;
  box.style.width = `${92 * zoom}%`;
  img.onerror = () => { box.hidden = true; pdf.hidden = false;
    pdf.src = `/pdf/${encodeURIComponent(doc.doc_id)}#page=${shownPage}`; };
  img.onload = () => { box.hidden = false; pdf.hidden = true; placePin(pinAt); };
  if (img.getAttribute("src") !== src) img.src = src; else placePin(pinAt);
}
function placePin(frac) {
  const pin = $("pin");
  if (frac === undefined || frac === null) { pin.style.display = "none"; return; }
  pin.style.display = "block";
  pin.style.top = `${Math.max(0.01, Math.min(0.99, frac)) * 100}%`;
  const wrap = $("imgwrap"), box = $("imgbox");
  wrap.scrollTo({top: box.offsetTop + box.offsetHeight * frac - wrap.clientHeight / 2,
    behavior: "smooth"});
}

function renderBar() {
  const cur = current(), bar = $("bar");
  if (!cur) {
    const left = docs.filter((d) => (mode === "readings" ? d.readings : d.values) > 0);
    let msg = mode === "readings" ? "Alle Lesestellen in diesem Dokument sind beantwortet."
      : doc.extracted ? "Keine offenen Werte in diesem Dokument."
      : "Werte gibt es erst, wenn <code>private extract</code> das Dokument ausgelesen hat.";
    if (left.length) msg += ` Offen sind noch: ${left.map((d) => esc(d.doc_id)).join(", ")}.`;
    else if (mode === "readings") msg += " In keinem Dokument sind Lesestellen offen; jetzt " +
      "kann <code>private extract</code> die Werte auslesen.";
    bar.innerHTML = `<div class="done"><strong>&#10003;</strong> ${msg}</div>`;
    return;
  }
  const n = items().length;
  if (mode === "readings") {
    const read = cur.reading === null ? "<em>nicht lesbar</em>"
      : `<code>${esc(cur.reading)}</code>`;
    bar.innerHTML = `<div class="where">Seite ${cur.page} &middot; Stelle ${pos + 1} von ${n}` +
      `${skipped.has(cur.key) ? " &middot; zurückgestellt" : ""}</div>` +
      `<div class="what">Gelesen: ${read}</div>` +
      `<div class="row"><input id="answer" placeholder="Was steht dort wirklich?" ` +
      `autocomplete="off">` +
      `<button class="btn primary" id="take">Übernehmen</button>` +
      (cur.reading === null ? "" : `<button class="btn good" id="confirm">Stimmt</button>`) +
      `<button class="btn" id="unread">Im Original unleserlich</button>` +
      `<button class="btn" id="skip">Später</button></div>` +
      `<div class="keys"><kbd>Enter</kbd> mit leerem Feld = Stimmt, mit Text = Übernehmen ` +
      `&middot; <kbd>Esc</kbd> = Später</div>`;
    $("take").onclick = () => sendReading("text");
    if ($("confirm")) $("confirm").onclick = () => sendReading("confirm");
    $("unread").onclick = () => sendReading("unreadable");
  } else {
    const asked = cur.asked.map((a) => `<div class="ask">Frage: ${esc(a)}</div>`).join("");
    const proposal = cur.proposal === null ? ""
      : `<div class="what">Vorschlag: <code>${esc(cur.proposal)}</code></div>`;
    const choices = cur.choices.length ? `<div class="choices">${cur.choices.map((c) =>
      `<button class="btn choice">${esc(c)}</button>`).join("")}</div>` : "";
    bar.innerHTML = `<div class="where">Seite ${cur.pages.join(", ") || "?"} &middot; Wert ` +
      `${pos + 1} von ${n}</div><div class="what"><strong>${esc(cur.label)}</strong></div>` +
      `<div class="why">${esc(cur.reason_text)}</div>${asked}${proposal}${choices}` +
      `<div class="row">` +
      (cur.scalar ? `<input id="answer" placeholder="Richtiger Wert" autocomplete="off">` +
        `<button class="btn primary" id="take">Korrektur übernehmen</button>` : "") +
      (cur.can_confirm ? `<button class="btn good" id="confirm">Stimmt</button>` : "") +
      (cur.scalar && cur.proposal !== null
        ? `<button class="btn" id="absent">Steht nicht im Vertrag</button>` : "") +
      (!cur.scalar ? `<button class="btn" id="wrong">Falsch</button>` : "") +
      `<button class="btn" id="skip">Später</button></div>` +
      `<div class="keys"><kbd>Enter</kbd> mit leerem Feld = Stimmt, mit Text = Korrektur ` +
      `&middot; <kbd>Esc</kbd> = Später</div>`;
    if ($("take")) $("take").onclick = () => sendValue("correct");
    if ($("confirm")) $("confirm").onclick = () => sendValue("confirm");
    if ($("absent")) $("absent").onclick = () => sendValue("absent");
    if ($("wrong")) $("wrong").onclick = () => sendValue("wrong");
    for (const b of document.querySelectorAll(".choice")) b.onclick = () =>
      sendValue("correct", b.textContent);
  }
  $("skip").onclick = skip;
  const input = $("answer");
  if (input) {
    input.focus();
    input.onkeydown = (e) => {
      if (e.key === "Escape") { e.preventDefault(); skip(); }
      if (e.key !== "Enter") return;
      e.preventDefault();
      const empty = !input.value.trim();
      if (mode === "readings") sendReading(empty ? "confirm" : "text");
      else sendValue(empty ? "confirm" : "correct");
    };
  }
}

function render() {
  const cur = current();
  renderText();
  renderBar();
  const page = doc.pages.find((p) => p.page === (cur ? cur.page : shownPage));
  let frac = null;
  if (cur && page && page.text) {
    const start = mode === "readings" ? cur.start : (findQuote(page.text, cur.quote) || [null])[0];
    if (start !== null) frac = (linesBefore(page.text, start) + 0.5) /
      Math.max(1, page.text.split("\n").length);
  }
  showPage(cur ? cur.page : shownPage, frac);
  $("nR").textContent = doc.pages.reduce((n, p) => n + p.spots.length, 0);
  $("nV").textContent = doc.questions.length;
  for (const b of document.querySelectorAll(".tabs button")) b.classList.toggle("on",
    b.dataset.mode === mode);
  const r = docs.reduce((n, d) => n + d.readings, 0), v = docs.reduce((n, d) => n + d.values, 0);
  $("overall").textContent = `Alle Dokumente: ${r} Lesestellen, ${v} Werte offen`;
}

// ---------------------------------------------------------------- actions
function skip() {
  const cur = current();
  if (!cur) return;
  skipped.add(cur.key);
  pos = (pos + 1) % items().length;
  render();
}
async function sendReading(action) {
  const cur = current();
  if (!cur) return;
  const text = $("answer") ? $("answer").value : "";
  try {
    doc = await api("/api/reading", {doc: doc.doc_id, page: cur.page, start: cur.start,
      mark: cur.mark, reading: cur.reading, action, text});
    await refreshDocs();
    render();
  } catch (e) { toast(e.message); }
}
async function sendValue(action, text) {
  const cur = current();
  if (!cur) return;
  if (text === undefined) text = $("answer") ? $("answer").value : "";
  try {
    doc = await api("/api/value", {doc: doc.doc_id, field: cur.field, action, text});
    await refreshDocs();
    render();
  } catch (e) { toast(e.message); }
}
async function refreshDocs() {
  docs = await api("/api/documents");
  const sel = $("doc"), chosen = doc ? doc.doc_id : null;
  sel.innerHTML = docs.map((d) => `<option value="${esc(d.doc_id)}">${esc(d.doc_id)} ` +
    `(${d.pages} S., ${d.readings} Lesestellen, ${d.values} Werte)</option>`).join("");
  if (chosen) sel.value = chosen;
}
async function openDoc(id) {
  doc = await api(`/api/document/${encodeURIComponent(id)}`);
  pos = 0; skipped.clear();
  $("doc").value = id;
  render();
}

$("doc").onchange = (e) => openDoc(e.target.value);
for (const b of document.querySelectorAll(".tabs button")) b.onclick = () => {
  mode = b.dataset.mode; pos = 0; render(); };
$("prev").onclick = () => showPage(shownPage - 1);
$("next").onclick = () => showPage(shownPage + 1);
$("zin").onclick = () => { zoom = Math.min(4, zoom * 1.25); showPage(shownPage); };
$("zout").onclick = () => { zoom = Math.max(0.5, zoom / 1.25); showPage(shownPage); };
$("zfit").onclick = () => { zoom = 1; showPage(shownPage); };

(async () => {
  await refreshDocs();
  if (!docs.length) { $("bar").textContent = "Keine Dokumente. Erst private ingest."; return; }
  const start = docs.find((d) => d.readings) || docs.find((d) => d.values) || docs[0];
  if (!start.readings && start.values) mode = "values";
  await openDoc(start.doc_id);
})();
</script>
</body>
</html>
"""
