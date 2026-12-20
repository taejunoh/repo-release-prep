"""Offline README layout checks. Remote images are labels, never fetched."""

import base64
from html import escape
from html.parser import HTMLParser
from pathlib import Path
import sys
from urllib.parse import unquote, urlsplit

CSS = """
body{margin:0;color:#1f2328;background:white;font:16px/1.5 system-ui;overflow-wrap:anywhere}
article{max-width:850px;padding:16px;margin:auto}a{color:#0969da}
img{max-width:100%;object-fit:contain;vertical-align:middle}
h1,h2{line-height:1.25;padding-bottom:.3em;border-bottom:1px solid #8886}
h1{margin-top:0}table,pre{display:block;overflow:auto;overflow-wrap:normal}
table{border-collapse:collapse}td,th{border:1px solid #8886;padding:6px 12px}
pre,code,span{background:#80808020;padding:.2em .4em;border-radius:5px}
pre{padding:16px}span{font:12px system-ui;display:inline-block}small{color:#858585}
@media(prefers-color-scheme:dark){body{color:#f0f6fc;background:#0d1117}a{color:#58a6ff}}
"""
TAGS = set(
    "h1 h2 h3 h4 h5 h6 p a strong b em i del pre code ol ul li table thead tbody tr td th br hr blockquote details summary div kbd".split()
)
MIME = {
    ".png": "png",
    ".gif": "gif",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".svg": "svg+xml",
    ".webp": "webp",
}


class Preview(HTMLParser):
    def __init__(self, root):
        super().__init__()
        self.root = root
        self.parts = []
        self.errors = []
        self.omitted = 0

    def handle_data(self, text):
        self.parts.append(escape(text))

    def handle_endtag(self, tag):
        if tag in TAGS:
            self.parts.append(f"</{tag}>")

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in TAGS:
            align = attrs.get("align")
            extra = f' align="{align}"' if align in ("center", "right", "left") else ""
            self.parts.append(f"<{tag}{extra}>")
        elif tag == "img":
            src = attrs.get("src") or ""
            alt = escape(attrs.get("alt") or "Image")
            try:
                url = urlsplit(src)
                if url.scheme or url.netloc:
                    self.omitted += 1
                    self.parts.append(f"<span>{alt}</span>")
                    return
                path = (self.root / unquote(url.path)).resolve()
                mime = MIME.get(path.suffix.lower())
                if not (
                    mime
                    and path.is_relative_to(self.root)
                    and path.is_file()
                    and path.stat().st_size <= 20 * 1024 * 1024
                ):
                    raise ValueError
                data = base64.b64encode(path.read_bytes()).decode("ascii")
                size = "".join(
                    f' {k}="{v}"'
                    for k, v in attrs.items()
                    if k in ("width", "height") and v and v.isdecimal()
                )
                name = escape(str(path.relative_to(self.root)))
                self.parts.append(
                    f'<img data-path="{name}" alt="{alt}"{size} src="data:image/{mime};base64,{data}">'
                )
            except (OSError, ValueError, RuntimeError):
                self.errors.append(
                    f"Missing, unsafe, unsupported or oversized README image: {src[:150]}"
                )
                self.parts.append(f"<span>{alt}</span>")


def render(root: Path, out: Path) -> list[str]:
    from markdown_it import MarkdownIt
    from playwright.sync_api import sync_playwright

    root = root.resolve()
    readme = (root / "README.md").resolve()
    if not readme.is_relative_to(root):
        return ["README outside project"]
    doc = Preview(root)
    doc.feed(MarkdownIt().enable("table").render(readme.read_text(encoding="utf-8")))
    doc.close()
    label = f"Offline preview · {doc.omitted} remote images omitted"
    print(label, file=sys.stderr)
    html = (
        '<meta charset=utf-8><meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; img-src data:; style-src 'unsafe-inline'\">"
        f"<style>{CSS}</style><article><small>{label}</small>{''.join(doc.parts)}</article>"
    )
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome", args=["--disable-background-networking"]
        )
        page = browser.new_page(
            java_script_enabled=False, offline=True, service_workers="block"
        )
        page.route("**/*", lambda route: route.abort())
        page.set_content(html)
        for path in page.locator("img").evaluate_all(
            "imgs=>imgs.filter(i=>!i.naturalWidth).map(i=>i.dataset.path)"
        ):
            doc.errors.append(f"Cannot decode README image: {path}")
        for mode in ("light", "dark"):
            page.emulate_media(color_scheme=mode)
            for width in (390, 1024):
                page.set_viewport_size({"width": width, "height": 860})
                if page.evaluate("document.documentElement.scrollWidth") > width:
                    doc.errors.append(f"Horizontal overflow at {width}px ({mode})")
                page.screenshot(path=out / f"{mode}-{width}.png")
        browser.close()
    return list(dict.fromkeys(doc.errors))
