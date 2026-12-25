"use strict";
// All text is set with textContent. No answer, document text or question is ever read as HTML.
const $ = (id) => document.getElementById(id);
const talk = $("talk");
let conversation = "", count = 0, stop = null;

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

// ---- a small part of Markdown: paragraphs, lists, tables, bold, source numbers
function inline(parent, text, n) {
  for (const part of text.split(/(\*\*[^*]+\*\*|\[S\d+(?:\s*,\s*S\d+)*\]|`[^`]+`)/)) {
    if (/^\*\*.+\*\*$/.test(part)) inline(parent.appendChild(el("strong")), part.slice(2, -2), n);
    else if (/^`.+`$/.test(part)) parent.append(el("code", part.slice(1, -1)));
    else if (/^\[S\d/.test(part)) for (const s of part.match(/S\d+/g)) {
      const a = el("a", "[" + s + "]");
      a.href = "#a" + n + "-" + s;
      parent.appendChild(el("sup")).append(a);
    } else if (part) parent.append(part);
  }
}
function table(rows, n) {
  const box = el("div", null, "scroll"), t = box.appendChild(el("table"));
  rows.forEach((cells, i) => {
    const tr = t.appendChild(el("tr"));
    cells.forEach((c) => inline(tr.appendChild(el(i ? "td" : "th")), String(c), n));
  });
  return box;
}
function markdown(parent, text, n) {
  const lines = text.split("\n");
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trim();
    if (!line) continue;
    if (line.startsWith("|")) {
      const rows = [];
      for (; i < lines.length && lines[i].trim().startsWith("|"); i++) {
        const cells = lines[i].trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
        if (!cells.every((c) => /^:?-+:?$/.test(c))) rows.push(cells);
      }
      i--;
      parent.append(table(rows, n));
    } else if (/^([-*]|\d+\.)\s/.test(line)) {
      const list = parent.appendChild(el(/^\d/.test(line) ? "ol" : "ul"));
      for (; i < lines.length && /^\s*([-*]|\d+\.)\s/.test(lines[i]); i++) inline(list.appendChild(el("li")), lines[i].replace(/^\s*([-*]|\d+\.)\s+/, ""), n);
      i--;
    } else inline(parent.appendChild(el(line.startsWith("#") ? "h2" : "p")), line.replace(/^#+\s*/, ""), n);
  }
}

// ---- the answer
const num = (v) => v.toLocaleString("en-US", { maximumFractionDigits: 3 });
const valueText = (r) => r.value === null ? "missing: " + (r.missing || []).join("; ") : num(r.value) + (r.unit === "ratio" ? "" : r.unit === "percent" ? " %" : " " + r.unit);

function show(box, a, n) {
  box.textContent = "";
  const kinds = [...new Set(a.sources.map((s) => s.kind))].filter((k) => k === "external" || k === "internal");
  if (kinds.length) {
    const tags = box.appendChild(el("div", null, "tags"));
    kinds.forEach((k) => tags.append(el("span", k === "external" ? "External data: annual reports" : "Internal data: our bank", "tag " + k)));
  }
  a.warnings.forEach((w) => box.append(el("p", w, "warning")));
  markdown(box, a.text, n);
  if (a.note) box.append(el("p", a.note, "note"));
  if (a.sources.length) {
    const s = box.appendChild(el("div", null, "sources"));
    s.append(el("strong", "Sources"));
    a.sources.forEach((x) => { const d = s.appendChild(el("div", x.id + "  " + x.text)); d.id = "a" + n + "-" + x.id; });
  }
  a.calculations.forEach((c) => {
    const d = box.appendChild(el("details"));
    d.append(el("summary", "Calculation by the application: " + c.ratio), el("p", c.formula));
    d.append(table([["Company", "Year", "Result", "Figures used"], ...c.results.map((r) => [r.company, r.fiscal_year, valueText(r),
      r.figures_used.map((f) => f.figure + " " + f.fiscal_year + ": " + num(f.amount) + " " + f.unit).join("; ")])], n));
  });
  const d = box.appendChild(el("details")), ol = el("ol");
  d.append(el("summary", "How this answer was found"), ol);
  a.steps.forEach((s) => ol.append(el("li", s.tool + " " + JSON.stringify(s.input) + (s.ok ? "" : " (refused)"))));
  d.append(el("p", a.model_calls + " calls to Claude, " + Math.round(a.seconds) + " seconds, USD " + a.usd.toFixed(4)));
}

function stepText(s) {
  if (s.tool === "check") return "Checking the answer…";
  const values = Object.values(s.input).flat().filter((v) => v !== null).join(", ").replaceAll("_", " ");
  return s.tool.replaceAll("_", " ") + (values ? ": " + values : "") + "…";
}

async function ask(question) {
  const n = ++count, box = el("div", null, "answer");
  if ($("hello")) $("hello").remove();
  talk.append(el("div", question, "ask"), box);
  const busy = box.appendChild(el("div", "Reading the question…", "busy"));
  box.scrollIntoView({ block: "end" });
  $("send").disabled = true;
  const control = stop = new AbortController();
  let done = false;
  const handle = (m) => {
    if (m.type === "start") conversation = m.conversation;
    else if (m.type === "step") busy.textContent = stepText(m);
    else {
      done = true;
      if (m.type === "answer") show(box, m, n);
      else { box.textContent = ""; box.append(el("p", m.error, "error")); }
      box.previousElementSibling.scrollIntoView({ block: "start" });
    }
  };
  try {
    const r = await fetch("api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question, conversation }), signal: control.signal });
    if (!r.ok) throw new Error((await r.json()).error);
    const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
    for (let rest = ""; ;) {
      const { value, done: end } = await reader.read();
      if (end) break;
      const lines = (rest + value).split("\n");
      rest = lines.pop();
      lines.forEach((l) => handle(JSON.parse(l)));
    }
    if (!done) throw new Error("The connection ended before the answer was complete.");
  } catch (e) {
    if (e.name !== "AbortError") { box.textContent = ""; box.append(el("p", e instanceof TypeError ? "The application does not answer. Is app.py still running?" : e.message, "error")); }
  } finally {
    if (stop === control) { $("send").disabled = false; stop = null; }
  }
}

$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("question").value.trim();
  if (!q || $("send").disabled) return;
  $("question").value = "";
  ask(q);
});
$("question").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("form").requestSubmit(); } });
$("new").addEventListener("click", () => {
  if (stop) stop.abort();
  stop = null; conversation = ""; $("send").disabled = false;
  talk.textContent = "";
  const p = el("p", "New conversation. Ask about a company in plain English."); p.id = "hello";
  talk.append(p);
  $("question").focus();
});

fetch("api/about").then((r) => r.json()).then((a) => {
  const fill = (id, items) => { $(id).textContent = ""; items.forEach((x) => $(id).append(el("li", x))); };
  fill("companies", a.companies.length ? a.companies : ["The database does not answer yet."]);
  fill("facts", a.facts);
  a.ratios.forEach((r) => $("ratios").append(el("dt", r.name), el("dd", r.meaning)));
  $("about").textContent = "Bank: " + a.bank + ". Bank records are as of " + a.today + ". Model: " + a.model + ".";
}).catch(() => {});
$("question").focus();
