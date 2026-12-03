"""Offline checks of the static site (no network). Prints one problem per line as JSON.

  python3 .github/ci/check_site.py <site-dir>           -> JSON list of problems
  python3 .github/ci/check_site.py --compare base head  -> fails only on problems new in head

Checks (the plan's CI list, for a static Netlify site):
  sitemap   every sitemap URL is a file, returns 200 (exists), is canonical to itself, not noindex
  links     internal href/src in every page resolve to a file or a _redirects rule (no new 404s)
  jsonld    every application/ld+json block parses
  redirects every 301 in _redirects points to something that exists, with no chains or loops
"""

from __future__ import annotations

import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

SITE = "https://magicpencil.fun"
SKIP_DIRS = {".git", ".github", "node_modules", "docs", "Sample web UI", "scripts", "base", "head"}


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.refs: list[str] = []
        self.canonical: str | None = None
        self.robots = ""
        self.jsonld: list[str] = []
        self._in_ld = False
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.canonical = a.get("href")
        if tag == "meta" and a.get("name", "").lower() == "robots":
            self.robots = a.get("content", "").lower()
        for attr in ("href", "src"):
            if a.get(attr) and tag in ("a", "link", "script", "img", "source", "iframe"):
                if tag == "link" and a.get("rel", "").lower() in ("preconnect", "dns-prefetch", "canonical", "alternate"):
                    continue
                self.refs.append(a[attr])
        if tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self._in_ld, self._buf = True, []

    def handle_data(self, data):
        if self._in_ld:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._in_ld:
            self._in_ld = False
            self.jsonld.append("".join(self._buf))


def redirects(root: Path) -> dict[str, tuple[str, str]]:
    f = root / "_redirects"
    out = {}
    if f.exists():
        for line in f.read_text().splitlines():
            parts = line.split("#", 1)[0].split()
            if len(parts) >= 2:
                out[parts[0]] = (parts[1], parts[2] if len(parts) > 2 else "301")
    return out


def resolve(root: Path, path: str) -> Path | None:
    """URL path -> file, the way Netlify serves it (pretty URLs: /x -> x.html or x/index.html)."""
    path = unquote(path.split("?")[0].split("#")[0])
    rel = path.lstrip("/")
    cands = [root / rel] if rel else []
    if path.endswith("/") or not rel:
        cands.append(root / rel / "index.html")
    else:
        cands += [root / (rel + ".html"), root / rel / "index.html"]
    for c in cands:
        if c.is_file():
            return c
    return None


def html_files(root: Path):
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in files:
            if name.endswith(".html"):
                yield Path(dirpath) / name


def url_of(root: Path, f: Path) -> str:
    rel = f.relative_to(root).as_posix()
    return "/" + rel


def check(root: Path) -> list[str]:
    problems: list[str] = []
    rd = redirects(root)
    pages: dict[str, Page] = {}
    for f in html_files(root):
        p = Page()
        try:
            p.feed(f.read_text(errors="replace"))
        except Exception as e:  # noqa: BLE001
            problems.append(f"parse: {url_of(root, f)}: {e}")
            continue
        pages[url_of(root, f)] = p
        for i, block in enumerate(p.jsonld):
            try:
                json.loads(block)
            except ValueError as e:
                problems.append(f"jsonld: {url_of(root, f)} block {i + 1}: {e.msg}")
        base = SITE + url_of(root, f)
        for ref in p.refs:
            if ref.startswith(("mailto:", "tel:", "javascript:", "data:", "#", "{")) or "${" in ref:
                continue
            u = urlparse(urljoin(base, ref))
            if u.netloc and u.netloc not in ("magicpencil.fun", "www.magicpencil.fun"):
                continue
            if u.path in rd or u.path.rstrip("/") in rd:
                continue
            if resolve(root, u.path) is None:
                problems.append(f"link: {url_of(root, f)} -> {u.path}")
    # sitemap
    sm = root / "sitemap.xml"
    if not sm.exists():
        problems.append("sitemap: sitemap.xml missing")
    else:
        try:
            locs = [e.text.strip() for e in ET.parse(sm).getroot().iter() if e.tag.endswith("loc") and e.text]
        except ET.ParseError as e:
            problems.append(f"sitemap: not valid XML: {e}")
            locs = []
        for loc in locs:
            u = urlparse(loc)
            f = resolve(root, u.path)
            if f is None:
                problems.append(f"sitemap: {loc} has no file (would 404)")
                continue
            if u.path in rd:
                problems.append(f"sitemap: {loc} is redirected by _redirects")
            page = pages.get(url_of(root, f))
            if page is None:
                continue
            if "noindex" in page.robots:
                problems.append(f"sitemap: {loc} is noindex")
            if page.canonical is None:
                problems.append(f"sitemap: {loc} has no canonical")
            elif page.canonical.rstrip("/") != loc.rstrip("/"):
                problems.append(f"sitemap: {loc} canonical points to {page.canonical}")
    # redirects
    for src, (dst, code) in rd.items():
        if not code.startswith("30"):
            continue
        target = urlparse(dst).path if dst.startswith("http") else dst
        if target in rd:
            problems.append(f"redirect: chain {src} -> {dst} -> {rd[target][0]}")
        elif not dst.startswith("http") and resolve(root, target) is None:
            problems.append(f"redirect: {src} -> {dst} points to nothing")
    return sorted(set(problems))


def main(argv: list[str]) -> int:
    if argv[:1] == ["--compare"]:
        base, head = Path(argv[1]), Path(argv[2])
        before, after = set(check(base)), set(check(head))
        new, fixed = sorted(after - before), sorted(before - after)
        lines = ["## Site checks", ""]
        lines += [f"- ❌ new: {p}" for p in new] or ["✅ No new problems."]
        if fixed:
            lines += ["", f"Fixed by this PR: {len(fixed)}"] + [f"- ✅ {p}" for p in fixed[:50]]
        lines += ["", f"Problems already on main (not blocking): {len(before)}"]
        out = "\n".join(lines)
        print(out)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
                fh.write(out + "\n")
        return 1 if new else 0
    print(json.dumps(check(Path(argv[0] if argv else ".")), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
