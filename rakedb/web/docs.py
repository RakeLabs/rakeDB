"""Serve the project documentation inside the web UI.

Markdown files are read from the repository ``docs/`` directory (or a packaged
copy / ``RAKEDB_DOCS_DIR``), rendered to HTML with syntax highlighting, and
linked into the app with a structured navigation tree.
"""

from __future__ import annotations

import os
import posixpath
import re
import sys
from pathlib import Path

from markdown_it import MarkdownIt
from pygments import highlight as _pygments_highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import TextLexer, get_lexer_by_name
from pygments.util import ClassNotFound

ASSET_SUFFIXES = frozenset({".png", ".svg", ".jpg", ".jpeg", ".gif", ".webp", ".ico"})
_LINK_RE = re.compile(r'(href|src)=(["\'])([^"\']+)\2')

# Display titles and order for the top-level documentation sections.
SECTION_ORDER: list[tuple[str, str]] = [
    ("overview", "Overview"),
    ("getting-started", "Getting started"),
    ("user-guide", "User guide"),
    ("sql-guide", "SQL reference"),
    ("developer-guide", "Developer guide"),
    ("reference", "Reference"),
    ("examples", "Examples"),
    ("images", "Diagrams and screenshots"),
]
SECTION_TITLES = dict(SECTION_ORDER)


def _highlight(code: str, lang: str, attrs: dict) -> str:
    try:
        lexer = get_lexer_by_name(lang, stripall=False) if lang else TextLexer()
    except ClassNotFound:
        lexer = TextLexer()
    return _pygments_highlight(code, lexer, HtmlFormatter(nowrap=True))


# Raw HTML in markdown is escaped (html=False): documentation is trusted, but
# rendering it as HTML should never become an injection vector.
_MD = MarkdownIt("commonmark", {"html": False, "linkify": False, "highlight": _highlight})
_MD.enable("table").enable("strikethrough")


def docs_root() -> Path | None:
    """Locate the documentation directory, or None when it is not installed."""
    candidates: list[Path] = []
    env = os.environ.get("RAKEDB_DOCS_DIR")
    if env:
        candidates.append(Path(env).expanduser())
    # Running from a source checkout: <repo>/docs.
    candidates.append(Path(__file__).resolve().parents[2] / "docs")
    # Installed wheel: data-files are placed under sys.prefix/share.
    candidates.append(Path(sys.prefix) / "share" / "rakedb" / "docs")
    for candidate in candidates:
        try:
            if candidate.is_dir() and any(candidate.glob("*.md")):
                return candidate.resolve()
        except OSError:
            continue
    return None


def resolve_path(root: Path, rel: str) -> Path | None:
    """Resolve a relative docs path, refusing traversal and non-files."""
    rel = (rel or "").replace("\\", "/").strip("/")
    if not rel:
        return None
    parts = [p for p in rel.split("/") if p not in {"", "."}]
    if not parts or any(p == ".." for p in parts):
        return None
    target = (root / Path(*parts)).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target if target.is_file() else None


def _title(path: Path) -> str:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                return line[2:].strip()
    except OSError:
        pass
    return path.stem.replace("-", " ").title()


def _section(rel: str) -> str:
    if "/" not in rel:
        return "overview"
    return rel.split("/", 1)[0]


def _section_title(section: str) -> str:
    if section in SECTION_TITLES:
        return SECTION_TITLES[section]
    return section.replace("-", " ").title()


def nav_tree(root: Path) -> list[dict]:
    """Sections with their pages, in display order."""
    sections: dict[str, list[dict[str, str]]] = {}
    for path in sorted(root.rglob("*.md")):
        if any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        rel = path.relative_to(root).as_posix()
        sections.setdefault(_section(rel), []).append({"path": rel, "title": _title(path)})
    ordered = [s for s, _ in SECTION_ORDER if s in sections]
    ordered += sorted(s for s in sections if s not in ordered)
    return [{"key": s, "title": _section_title(s), "pages": sections[s]} for s in ordered]


def flat_nav(tree: list[dict]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for section in tree:
        for page in section["pages"]:
            out.append({**page, "section": section["key"], "section_title": section["title"]})
    return out


def neighbours(tree: list[dict], current: str) -> tuple[dict | None, dict | None]:
    pages = flat_nav(tree)
    for index, page in enumerate(pages):
        if page["path"] == current:
            return (pages[index - 1] if index > 0 else None,
                    pages[index + 1] if index + 1 < len(pages) else None)
    return None, None


def breadcrumbs(tree: list[dict], current: str) -> list[dict[str, str | None]]:
    for section in tree:
        for page in section["pages"]:
            if page["path"] == current:
                return [{"title": "Documentation", "path": ""},
                        {"title": section["title"], "path": None},
                        {"title": page["title"], "path": current}]
    return [{"title": "Documentation", "path": ""}]


def rewrite_links(html: str, current: str) -> str:
    """Rewrite relative markdown/image links to in-app docs routes."""
    base = posixpath.dirname(current)

    def repl(match: re.Match[str]) -> str:
        attr, quote, value = match.group(1), match.group(2), match.group(3)
        if value.startswith(("http://", "https://", "#", "/", "mailto:", "data:", "tel:")):
            return match.group(0)
        target, sep, fragment = value.partition("#")
        if not target:
            return match.group(0)
        resolved = posixpath.normpath(posixpath.join(base, target))
        if resolved.startswith(".."):
            return match.group(0)
        if attr == "href" and target.lower().endswith(".md"):
            return f"{attr}={quote}/docs/{resolved}{sep}{fragment}{quote}"
        if attr == "src":
            return f"{attr}={quote}/docs-assets/{resolved}{quote}"
        return match.group(0)

    return _LINK_RE.sub(repl, html)


def render_doc(root: Path, rel: str) -> tuple[Path, str] | None:
    """Render one markdown doc to HTML, or None when it does not exist."""
    target = resolve_path(root, rel)
    if target is None or target.suffix.lower() != ".md":
        return None
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return None
    rel_path = target.relative_to(root).as_posix()
    return target, rewrite_links(_MD.render(text), rel_path)


def search_docs(root: Path, query: str, *, limit: int = 20) -> list[dict[str, str]]:
    """Search page titles and content; returns path/title/snippet matches."""
    q = (query or "").strip().lower()
    if len(q) < 2:
        return []
    results: list[dict[str, str]] = []
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        title = _title(path)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        lowered = text.lower()
        in_title = q in title.lower()
        index = lowered.find(q)
        if not in_title and index < 0:
            continue
        if index >= 0:
            start = max(0, index - 60)
            snippet = " ".join(text[start:index + len(q) + 120].split())
        else:
            snippet = next((line.strip() for line in text.splitlines()
                            if line.strip() and not line.startswith("#")), "")
        results.append({"path": rel, "title": title, "section": _section_title(_section(rel)),
                        "snippet": snippet})
        if len(results) >= limit:
            break
    return results
