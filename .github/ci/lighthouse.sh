#!/usr/bin/env bash
# Lighthouse on the HTML pages a PR changes (at most 5), on main and on the PR, served locally.
# Fails if a page's SEO score drops, its performance drops by more than 10 points, or a new page
# scores under 90 SEO. Usage: lighthouse.sh <base-dir> <head-dir> <changed-files-list>
set -euo pipefail
BASE=$1 HEAD=$2 LIST=$3
pages=$(grep -E '\.html$' "$LIST" | grep -vE '^(docs|Sample web UI|scripts|\.github)/' | head -5 || true)
summary=${GITHUB_STEP_SUMMARY:-/dev/stdout}
echo "## Lighthouse (changed pages)" >> "$summary"
if [ -z "$pages" ]; then echo "No HTML pages changed." >> "$summary"; exit 0; fi

serve() { (cd "$1" && python3 -m http.server "$2" >/dev/null 2>&1 &) ; sleep 1; }
serve "$BASE" 8101; serve "$HEAD" 8102
score() {  # port path -> "perf seo" (0-100), or "- -" if the page doesn't exist there
  local dir=$1 port=$2 path=$3
  [ -f "$dir/$path" ] || { echo "- -"; return; }
  npx -y lighthouse@12.2.1 "http://127.0.0.1:$port/$path" --quiet --only-categories=performance,seo \
    --chrome-flags="--headless=new --no-sandbox" --output=json --output-path=/tmp/lh.json >/dev/null 2>&1 \
    || { echo "err err"; return; }
  python3 -c "import json;c=json.load(open('/tmp/lh.json'))['categories'];print(round(c['performance']['score']*100),round(c['seo']['score']*100))"
}
fail=0
echo "| Page | Perf main → PR | SEO main → PR | |" >> "$summary"
echo "|---|---|---|---|" >> "$summary"
while IFS= read -r p; do
  [ -f "$HEAD/$p" ] || continue
  read -r bp bs <<<"$(score "$BASE" 8101 "$p")"
  read -r hp hs <<<"$(score "$HEAD" 8102 "$p")"
  verdict="✅"
  if [ "$hp" = err ]; then verdict="❌ Lighthouse failed on the PR version"; fail=1
  elif [ "$bp" = "-" ] || [ "$bp" = err ]; then [ "$hs" -ge 90 ] || { verdict="❌ new page SEO < 90"; fail=1; }
  else
    [ "$hs" -ge "$bs" ] || { verdict="❌ SEO dropped"; fail=1; }
    [ "$hp" -ge $((bp - 10)) ] || { verdict="❌ performance dropped > 10"; fail=1; }
  fi
  echo "| \`$p\` | $bp → $hp | $bs → $hs | $verdict |" >> "$summary"
done <<<"$pages"
exit $fail
