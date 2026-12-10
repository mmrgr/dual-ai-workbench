"""Convert Gemini and ChatGPT HTML response fragments to clean Markdown with citations."""

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit


_VOID = set("area base br col embed hr img input link meta param source track wbr".split())
_OMIT = {"button", "script", "style", "svg", "template"}
_BLOCK = set("article blockquote div h1 h2 h3 h4 h5 h6 hr ol p pre section table ul".split())
_CHROME_TEXT = re.compile(r"^(?:copy(?:\s+code)?|copied!?|复制(?:代码)?|已复制)$", re.I)


@dataclass
class _Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.root = _Node("root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, dict(attrs))
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _hidden(node: _Node) -> bool:
    return (
        node.tag in _OMIT
        or "hidden" in node.attrs
        or node.attrs.get("aria-hidden") == "true"
        or node.attrs.get("data-testid") in {"copy-code-button", "code-copy-button"}
    )


def _text(node) -> str:
    if isinstance(node, str):
        return node
    if _hidden(node):
        return ""
    if node.tag == "br":
        return "\n"
    return "".join(map(_text, node.children))


def _fence(text: str, minimum: int = 1) -> str:
    length = max((len(run) for run in re.findall(r"\x60+", text)), default=0)
    return "\x60" * max(minimum, length + 1)


def _join_inline(parts) -> str:
    result = []
    for part in parts:
        if part:
            if result and result[-1].endswith((" ", "\n")):
                part = part.lstrip(" ")
            if part.startswith("\n") and result:
                result[-1] = result[-1].rstrip(" ")
            if part:
                result.append(part)
    return "".join(result)


def _find_code_block(node: _Node) -> tuple[_Node, str]:
    """Locate inner <code> element and any header language badge inside ChatGPT/Gemini <pre>."""
    code = None
    header_lang = ""

    def visit(cur: _Node):
        nonlocal code, header_lang
        if _hidden(cur):
            return
        if cur.tag == "code" and code is None:
            code = cur
            return
        if cur.tag in {"span", "div"} and not any(isinstance(c, _Node) and c.tag == "code" for c in cur.children):
            txt = _text(cur).strip()
            if txt and not _CHROME_TEXT.match(txt) and re.fullmatch(r"[\w+#.-]{1,24}", txt) and not header_lang:
                header_lang = txt
        for child in cur.children:
            if isinstance(child, _Node):
                visit(child)

    visit(node)
    return (code or node), header_lang


class _Renderer:
    def __init__(self, base_url: str):
        self.base_url = base_url
        self.sources: dict[str, None] = {}

    def render(self, nodes, separator: str = "\n\n") -> str:
        blocks, inline = [], []

        def flush():
            value = _join_inline(inline).strip()
            if value:
                blocks.append(value)
            inline.clear()

        for node in nodes:
            if isinstance(node, _Node) and node.tag in _BLOCK:
                flush()
                value = self.node(node)
                if value:
                    blocks.append(value)
            else:
                inline.append(self.node(node))
        flush()
        return separator.join(blocks)

    def node(self, node) -> str:
        if isinstance(node, str):
            return re.sub(r"\s+", " ", node)
        if _hidden(node):
            return ""
        tag = node.tag
        if tag == "br":
            return "\n"
        if tag == "hr":
            return "---"
        if tag == "pre":
            code, header_lang = _find_code_block(node)
            lang = code.attrs.get("data-language") or node.attrs.get("data-language") or ""
            if not lang:
                classes = " ".join((node.attrs.get("class") or "", code.attrs.get("class") or ""))
                match = re.search(r"(?:^|\s)(?:language|lang)-([\w+#.-]+)", classes)
                lang = match[1] if match else header_lang
            text = _text(code)
            fence = _fence(text, 3)
            newline = "" if text.endswith("\n") else "\n"
            language = re.match(r"[\w+#.-]+", lang.strip())
            return f"{fence}{language[0] if language else ''}\n{text}{newline}{fence}"
        if tag == "code":
            text = _text(node).replace("\n", " ")
            fence = _fence(text)
            pad = " " if text.startswith((" ", "\x60")) or text.endswith((" ", "\x60")) else ""
            return f"{fence}{pad}{text}{pad}{fence}" if text else ""
        if tag in {"ol", "ul"}:
            lines = []
            start = node.attrs.get("start") or "1"
            number = int(start) if start.isdecimal() else 1
            for item in node.children:
                if not isinstance(item, _Node) or item.tag != "li" or _hidden(item):
                    continue
                marker = f"{number}. " if tag == "ol" else "- "
                number += 1
                parts = self.render(item.children, separator="\n").split("\n")
                lines.append(marker + parts[0])
                lines.extend(" " * len(marker) + line if line else "" for line in parts[1:])
            return "\n".join(lines)
        if tag == "table":
            return self.table(node)
        if tag in _BLOCK:
            value = self.render(node.children)
            if tag == "blockquote":
                return "\n".join(f"> {line}" if line else ">" for line in value.split("\n")) if value else ""
            if re.fullmatch(r"h[1-6]", tag) and value:
                return "#" * int(tag[1]) + " " + value
            return value

        value = (
            self.render(node.children)
            if any(isinstance(child, _Node) and child.tag in _BLOCK for child in node.children)
            else _join_inline(self.node(child) for child in node.children)
        )
        if tag in {"strong", "b", "em", "i"} and value.strip():
            marker = "**" if tag in {"strong", "b"} else "*"
            return value[:len(value) - len(value.lstrip())] + marker + value.strip() + marker + value[len(value.rstrip()):]
        if tag == "a" and node.attrs.get("href"):
            try:
                link = node.attrs["href"].strip()
                href = urljoin(self.base_url, link) if link else ""
                url = urlsplit(href)
            except ValueError:
                return value
            if url.scheme in {"http", "https"} and url.hostname:
                if not link.startswith("#"):
                    self.sources[href] = None
            elif url.scheme or href.startswith("//") or not href:
                return value
            dest = href.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
            return f"[{value.strip() or href}]({dest})"
        return value

    def table(self, node: _Node) -> str:
        rows = []

        def visit(container: _Node):
            for child in container.children:
                if not isinstance(child, _Node) or _hidden(child):
                    continue
                if child.tag in {"thead", "tbody", "tfoot"}:
                    visit(child)
                if child.tag == "tr":
                    cells = [
                        c for c in child.children
                        if isinstance(c, _Node) and c.tag in {"td", "th"} and not _hidden(c)
                    ]
                    if cells:
                        rows.append((any(c.tag == "th" for c in cells), [
                            " ".join(self.render(c.children).split()).replace("|", r"\|") for c in cells
                        ]))

        visit(node)
        if not rows:
            return ""
        width = max(len(cells) for _, cells in rows)
        header = rows.pop(0)[1] if rows[0][0] else [""] * width
        values = [header, ["---"] * width, *(cells for _, cells in rows)]
        return "\n".join("| " + " | ".join(row + [""] * (width - len(row))) + " |" for row in values)


def html_to_markdown(html: str, base_url: str = "") -> tuple[str, list[str]]:
    """Return Markdown and unique HTTP(S) source URLs in document order."""
    parser = _Parser()
    parser.feed(html)
    parser.close()
    renderer = _Renderer(base_url)
    return renderer.render(parser.root.children), list(renderer.sources)
