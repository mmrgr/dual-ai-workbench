export function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatInline(escapedLine) {
  const codeSpans = [];
  let text = escapedLine.replace(/`([^`]+)`/g, (_m, code) => {
    const idx = codeSpans.length;
    codeSpans.push(`<code>${code}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });

  // Markdown links: [label](https://...)
  text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_m, label, url) => {
    return `<button type="button" class="md-link" data-open-url="${url}" title="${url}">${label}</button>`;
  });

  // Bare URLs (not inside HTML attribute quotes)
  text = text.replace(/(^|[\s(（])(https?:\/\/[^\s<>"')）]+)/g, (_m, lead, url) => {
    return `${lead}<button type="button" class="md-link" data-open-url="${url}" title="${url}">${url}</button>`;
  });

  text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<em>$2</em>");

  return text.replace(/\u0000CODE(\d+)\u0000/g, (_m, idx) => codeSpans[Number(idx)] || "");
}

export function renderMarkdown(rawText) {
  const src = String(rawText ?? "").replace(/\r\n/g, "\n").trim();
  if (!src) return `<div class="muted">暂无正文输出。</div>`;

  const lines = src.split("\n");
  const out = [];
  let i = 0;
  let listType = null;
  let paragraph = [];

  const flushParagraph = () => {
    if (!paragraph.length) return;
    out.push(`<p>${paragraph.map((l) => formatInline(esc(l))).join("<br>")}</p>`);
    paragraph = [];
  };

  const closeList = () => {
    if (!listType) return;
    out.push(`</${listType}>`);
    listType = null;
  };

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (trimmed.startsWith("```")) {
      flushParagraph();
      closeList();
      const lang = trimmed.slice(3).trim();
      const codeLines = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i += 1;
      }
      const codeStr = codeLines.join("\n");
      out.push(
        `<div class="md-code-wrap"><div class="md-code-bar"><span>${esc(lang || "code")}</span><button type="button" class="btn btn-xs btn-ghost" data-copy-text="${esc(codeStr)}">复制</button></div><pre class="md-pre"><code>${esc(codeStr)}</code></pre></div>`
      );
      i += 1;
      continue;
    }

    if (!trimmed) {
      flushParagraph();
      closeList();
      i += 1;
      continue;
    }

    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      flushParagraph();
      closeList();
      out.push("<hr>");
      i += 1;
      continue;
    }

    const heading = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (heading) {
      flushParagraph();
      closeList();
      const level = heading[1].length;
      out.push(`<h${level + 1}>${formatInline(esc(heading[2]))}</h${level + 1}>`);
      i += 1;
      continue;
    }

    const quote = trimmed.match(/^>\s?(.*)$/);
    if (quote) {
      flushParagraph();
      closeList();
      const quoteLines = [quote[1]];
      while (i + 1 < lines.length && lines[i + 1].trim().startsWith(">")) {
        i += 1;
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
      }
      out.push(`<blockquote>${quoteLines.map((l) => formatInline(esc(l))).join("<br>")}</blockquote>`);
      i += 1;
      continue;
    }

    const ul = trimmed.match(/^[-*+]\s+(.+)$/);
    if (ul) {
      flushParagraph();
      if (listType !== "ul") {
        closeList();
        listType = "ul";
        out.push("<ul>");
      }
      out.push(`<li>${formatInline(esc(ul[1]))}</li>`);
      i += 1;
      continue;
    }

    const ol = trimmed.match(/^\d+[.)]\s+(.+)$/);
    if (ol) {
      flushParagraph();
      if (listType !== "ol") {
        closeList();
        listType = "ol";
        out.push("<ol>");
      }
      out.push(`<li>${formatInline(esc(ol[1]))}</li>`);
      i += 1;
      continue;
    }

    closeList();
    paragraph.push(line);
    i += 1;
  }

  flushParagraph();
  closeList();
  return `<div class="md-body">${out.join("")}</div>`;
}

export function renderDiff(diffStat, diffPatch) {
  const combined = [diffStat, diffPatch].filter(Boolean).join("\n\n");
  if (!combined.trim()) return "";
  const lines = combined.split(/\r?\n/).map((line) => {
    if (line.startsWith("+") && !line.startsWith("+++")) {
      return `<span class="diff-line diff-add">${esc(line)}</span>`;
    }
    if (line.startsWith("-") && !line.startsWith("---")) {
      return `<span class="diff-line diff-del">${esc(line)}</span>`;
    }
    if (line.startsWith("@@") || line.startsWith("diff --git")) {
      return `<span class="diff-line diff-hunk">${esc(line)}</span>`;
    }
    return `<span class="diff-line">${esc(line)}</span>`;
  });
  return `<pre class="diff-box">${lines.join("\n")}</pre>`;
}
