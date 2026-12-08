// Small markdown renderer for report text: headings, lists, tables, code, quotes, bold, italics, code spans and http links. Builds DOM nodes, never HTML.
(function () {
"use strict";
const el = (tag, attrs, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  for (const c of kids.flat(Infinity)) e.append(c && c.nodeType ? c : document.createTextNode(String(c)));
  return e;
};
const INLINE_SRC = /`([^`]+)`|\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)|(?:^|(?<=[\s(]))\*([^*\s][^*]*)\*(?=[\s).,;:]|$)/;
function inline(text) {
  const out = [], INLINE = new RegExp(INLINE_SRC.source, "g");  // fresh per call: the bold branch recurses
  let last = 0, m;
  while ((m = INLINE.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    if (m[1] != null) out.push(el("code", {}, m[1]));
    else if (m[2] != null) out.push(el("strong", {}, inline(m[2])));
    else if (m[3] != null) out.push(el("a", { href: m[4], target: "_blank", rel: "noopener" }, m[3]));
    else out.push(el("em", {}, m[5]));
    last = INLINE.lastIndex;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
const ITEM = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
window.renderMarkdown = function (text) {
  const root = document.createDocumentFragment();
  const lines = (text || "").split("\n");
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (/^\s*(```|~~~)/.test(line)) {
      const body = [];
      for (i++; i < lines.length && !/^\s*(```|~~~)/.test(lines[i]); i++) body.push(lines[i]);
      i++;
      root.append(el("pre", {}, el("code", {}, body.join("\n"))));
      continue;
    }
    const hm = /^(#{1,6})\s+(.*?)\s*#*$/.exec(line);
    if (hm) { root.append(el("h" + Math.min(6, hm[1].length + 1), { class: "md-h" }, inline(hm[2]))); i++; continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { root.append(el("hr")); i++; continue; }
    if (/^\s*\|/.test(line)) {
      const rows = [];
      for (; i < lines.length && /^\s*\|/.test(lines[i]); i++) rows.push(lines[i]);
      const body = rows.filter((r) => !/^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(r));
      const [head, ...rest] = body.map(cells);
      root.append(el("div", { class: "md-tablewrap" }, el("table", { class: "md-table" },
        el("thead", {}, el("tr", {}, head.map((c) => el("th", {}, inline(c))))),
        el("tbody", {}, rest.map((r) => el("tr", {}, r.map((c) => el("td", {}, inline(c)))))))));
      continue;
    }
    if (ITEM.test(line)) {
      const ul = el("div", { class: "md-list" });
      for (; i < lines.length && lines[i].trim() && (ITEM.test(lines[i]) || /^\s+\S/.test(lines[i])); i++) {
        const m = ITEM.exec(lines[i]);
        if (m) ul.append(el("div", { class: "md-li", style: "margin-left:" + Math.min(4, Math.floor(m[1].length / 2)) * 16 + "px" }, el("span", { class: "md-b" }, /\d/.test(m[2]) ? m[2] : "•"), el("span", {}, inline(m[3]))));
        else ul.lastChild.lastChild.append(" ", ...inline(lines[i].trim()));
      }
      root.append(ul);
      continue;
    }
    if (/^\s*>/.test(line)) {
      const body = [];
      for (; i < lines.length && /^\s*>/.test(lines[i]); i++) body.push(lines[i].replace(/^\s*>\s?/, ""));
      root.append(el("blockquote", {}, inline(body.join(" "))));
      continue;
    }
    const para = [];
    for (; i < lines.length && lines[i].trim() && !ITEM.test(lines[i]) && !/^(#{1,6}\s|\s*(```|~~~)|\s*\||\s*>)/.test(lines[i]); i++) para.push(lines[i].trim());
    root.append(el("p", {}, inline(para.join(" "))));
  }
  return root;
};
})();
