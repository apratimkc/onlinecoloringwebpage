"""Guard check for MagicPencil AI Corporation pull requests.

Runs from main's copy (workflow `guard.yml`, pull_request_target) and only *reads* the PR through
the GitHub API. It never checks out or runs PR code. It fails the PR when it:
  - touches a protected path (CI, guardrails, robots.txt, netlify.toml, verification files)
  - adds an AdSense publisher ID or Amazon tag that isn't the owner's (ads and affiliate code are
    otherwise the agency's to change: owner decision, 3 Dec 2026), or an Amazon short link
  - changes the analytics install on an existing page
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
    "netlify.toml",
    "google*.html",
    "pinterest-*.html",
]
# Ads and affiliate code are the agency's to change, but the money must reach the owner: every
# AdSense publisher ID and Amazon tag in an added line must be the owner's.
OWNER_ADSENSE = "3771304942675080"
OWNER_AMAZON_TAG = "arko09-20"
PUB_ID = re.compile(r"\bpub-(\d{10,20})\b")
AMAZON_CONTEXT = re.compile(r"amazon\.|amzn|affiliate|associate", re.I)
AMAZON_TAG = re.compile(r"(?:[?&;]|&amp;)tag=([A-Za-z0-9_.-]+)|[\"']?(?:tag|associateTag|partnerTag|trackingId)[\"']?\s*[:=]\s*[\"']([A-Za-z0-9_.-]+)[\"']", re.I)
SHORT_LINK = re.compile(r"\b(?:amzn\.to|amzn\.eu|a\.co)/", re.I)


def foreign_money(line: str, path: str) -> str | None:
    """Why an added line would send ad or affiliate money elsewhere, or None."""
    for m in PUB_ID.finditer(line):
        if m.group(1) != OWNER_ADSENSE:
            return f"AdSense publisher ID pub-{m.group(1)} isn't the owner's"
    if AMAZON_CONTEXT.search(line) or AMAZON_CONTEXT.search(path):
        for m in AMAZON_TAG.finditer(line):
            tag = m.group(1) or m.group(2)
            if tag and tag != OWNER_AMAZON_TAG:
                return f"Amazon tag {tag} isn't the owner's"
        if SHORT_LINK.search(line):
            return "Amazon short link (its tag can't be checked); use a full link with the owner's tag"
    return None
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
                why = foreign_money(line, name) if line.startswith("+") else None
                if why:
                    problems.append(f"{why} ({name}): {line[:120]}")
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
