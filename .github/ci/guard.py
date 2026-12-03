"""Guard check for MagicPencil AI Corporation pull requests.

Runs from main's copy (workflow `guard.yml`, pull_request_target) and only *reads* the PR through
the GitHub API. It never checks out or runs PR code. It fails the PR when it:
  - touches a protected path (CI, guardrails, robots.txt, ads/affiliate code, verification files)
  - adds or removes ad/affiliate/analytics-install lines in any page
  - deletes or renames an .html page without a 301 for the old path in the PR's _redirects
Owner-made PRs are checked too; the owner can still merge past it as admin when needed.
"""

from __future__ import annotations

import base64
import fnmatch
import json
import os
import re
import sys
import urllib.request

PROTECTED_PATHS = [
    ".github/*",
    "guardrails/*",
    "robots.txt",
    "ads.txt",
    "netlify.toml",
    "js/affiliate-widget.js",
    "js/data/affiliate-products.js",
    "google*.html",
    "pinterest-*.html",
]
# Ads and affiliate code: agents may never add or remove these lines, in any file.
MONEY_LINE = re.compile(
    r"adsbygoogle|ca-pub-|pagead2|affiliate-widget|affiliate-products|amzn|amazon\.[a-z.]+/.*tag=", re.I
)
# The GA4 install: a new page may include it (it must, to be measured); existing pages may not
# change it, so the agents can't bend their own measurements.
MEASURE_LINE = re.compile(r"googletagmanager\.com/gtag|G-S4TFTTG0SD|gtag\('config'", re.I)

API = "https://api.github.com"


def gh(path: str):
    req = urllib.request.Request(
        API + path,
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def pr_files(repo: str, number: int) -> list[dict]:
    out, page = [], 1
    while True:
        batch = gh(f"/repos/{repo}/pulls/{number}/files?per_page=100&page={page}")
        out += batch
        if len(batch) < 100:
            return out
        page += 1


def redirects_at(repo: str, sha: str) -> dict[str, tuple[str, str]]:
    try:
        data = gh(f"/repos/{repo}/contents/_redirects?ref={sha}")
    except Exception:  # noqa: BLE001
        return {}
    text = base64.b64decode(data["content"]).decode()
    rules = {}
    for line in text.splitlines():
        parts = line.split("#", 1)[0].split()
        if len(parts) >= 2:
            rules[parts[0]] = (parts[1], parts[2] if len(parts) > 2 else "301")
    return rules


def is_protected(path: str) -> bool:
    return any(fnmatch.fnmatch(path, pat) for pat in PROTECTED_PATHS)


def old_paths(path: str) -> list[str]:
    """URL paths a deleted file used to answer on (Netlify serves both /x.html and /x)."""
    p = "/" + path
    out = [p]
    if p.endswith("/index.html"):
        out += [p[: -len("index.html")], p[: -len("/index.html")] or "/"]
    elif p.endswith(".html"):
        out.append(p[: -len(".html")])
    return out


def check(files: list[dict], redirects: dict[str, tuple[str, str]]) -> list[str]:
    problems = []
    for f in files:
        name, status = f["filename"], f["status"]
        for p in [name] + ([f["previous_filename"]] if f.get("previous_filename") else []):
            if is_protected(p):
                problems.append(f"protected path changed: {p} ({status})")
        gone = None
        if status == "removed":
            gone = name
        elif status == "renamed":
            gone = f.get("previous_filename")
        if gone and gone.endswith(".html"):
            ok = any(redirects.get(u, ("", ""))[1].startswith("301") for u in old_paths(gone))
            if not ok:
                problems.append(f"page deleted without a 301 in _redirects: /{gone}")
        if status != "removed" and f.get("patch"):
            for line in f["patch"].splitlines():
                if line[:1] not in "+-" or line.startswith(("+++", "---")):
                    continue
                if MONEY_LINE.search(line):
                    problems.append(f"ad/affiliate line changed in {name}: {line[:120]}")
                    break
                if status != "added" and MEASURE_LINE.search(line):
                    problems.append(f"analytics install changed in {name}: {line[:120]}")
                    break
        if status != "removed" and not f.get("patch") and f.get("changes", 0) and name.endswith(".html"):
            problems.append(f"diff too large to inspect for protected lines: {name}")
    return problems


def main() -> int:
    repo = os.environ["GITHUB_REPOSITORY"]
    event = json.load(open(os.environ["GITHUB_EVENT_PATH"]))
    pr = event["pull_request"]
    files = pr_files(repo, pr["number"])
    problems = check(files, redirects_at(repo, pr["head"]["sha"]))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    lines = ["## Guard check", ""] + (
        [f"- ❌ {p}" for p in problems] if problems else ["✅ No protected paths or lines touched."]
    )
    if summary:
        with open(summary, "a") as fh:
            fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
