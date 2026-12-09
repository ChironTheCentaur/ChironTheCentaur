#!/usr/bin/env python3
"""Rewrite the upstream-contributions block of README.md.

Lists, for one GitHub user, every merged ("accepted") and open PR to a repo the
user does not own (closed-unmerged PRs are left out), grouped by repo. For each
merged formal-conjectures PR it also lists the individual theorems it linked a
proof to (read from the PR diff: every added `formal_proof` attribute and the
theorem it decorates).

Only the text between the two marker comments is touched. Standard library only.
Run:  GITHUB_TOKEN=... python3 scripts/update_tracker.py [--readme README.md]
Self-test:  python3 scripts/update_tracker.py --self-test
"""
import argparse, json, os, re, sys, urllib.parse, urllib.request
from datetime import datetime, timezone

USER = "ChironTheCentaur"
# Display names and order for known repos; any other upstream repo is shown
# after these, under its own owner/name.
KNOWN = {
    "google-deepmind/formal-conjectures": "Google DeepMind · formal-conjectures",
    "facebookresearch/atlas-lean": "Meta FAIR · atlas-lean",
    "leanprover-community/mathlib4": "Lean · mathlib4",
}
BEGIN = "<!-- UPSTREAM-TRACKER:BEGIN -->"
END = "<!-- UPSTREAM-TRACKER:END -->"
API = "https://api.github.com"


def get(path, params=None):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "profile-upstream-tracker",
        **({"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]}
           if os.environ.get("GITHUB_TOKEN") else {}),
    })
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def search_prs(state):
    q = f"is:pr author:{USER} -user:{USER} " + ("is:merged" if state == "merged" else "is:open")
    out, page = [], 1
    while True:
        res = get("/search/issues", {"q": q, "per_page": 100, "page": page})
        items = res["items"]
        out += items
        if len(out) >= res["total_count"] or not items:
            break
        page += 1
    if len(out) != res["total_count"]:
        raise SystemExit(f"search {state}: got {len(out)} of {res['total_count']}")
    return out


THEOREM_RE = re.compile(r"^\s*(?:protected\s+|private\s+)?(?:theorem|lemma)\s+([^\s:({\[]+)")
URL_RE = re.compile(r'"(https?://[^"]+)"')


def theorems_from_patch(patch):
    """Names of theorems that gain a formal_proof attribute in this patch.

    Walks the unified diff. An added line mentioning `formal_proof` opens an
    attribute; the proof URL is the first quoted URL from there on; the next
    `theorem`/`lemma` line (added or context) closes it and gives the name.
    """
    found, pending, url = [], False, None
    for raw in (patch or "").splitlines():
        if raw.startswith("@@") or raw.startswith("-"):
            continue
        added = raw.startswith("+")
        line = raw[1:]
        if added and "formal_proof" in line:
            pending, url = True, None
        if pending:
            m = URL_RE.search(line)
            if m and url is None:
                url = m.group(1)
            t = THEOREM_RE.match(line)
            if t:
                found.append((t.group(1), url))
                pending = False
    return found


def theorems_from_title(title):
    return [(n, None) for n in re.findall(r"`([^`]+)`", title)]


def pr_theorems(repo, number, title):
    try:
        files = get(f"/repos/{repo}/pulls/{number}/files", {"per_page": 100})
        names = [t for f in files for t in theorems_from_patch(f.get("patch"))]
        if names:
            return names, "diff"
    except Exception as e:  # rate limit, too-large diff: fall back, say so
        print(f"warn: files for {repo}#{number}: {e}", file=sys.stderr)
    return theorems_from_title(title), "title"


def md_escape(s):
    return s.replace("|", "\\|").replace("<", "&lt;")


def render(data, now):
    lines = [BEGIN, ""]
    tm = sum(len(d["merged"]) for d in data["repos"].values())
    to = sum(len(d["open"]) for d in data["repos"].values())
    tt = sum(len(p["theorems"]) for d in data["repos"].values() for p in d["merged"])
    lines.append(f"**{tm} pull requests accepted upstream · {tt} theorems with linked proofs · "
                 f"{to} open** <sub>(updated {now:%Y-%m-%d})</sub>")
    lines.append("")
    for repo, d in data["repos"].items():
        if not d["merged"] and not d["open"]:
            continue
        lines.append(f"#### {KNOWN.get(repo, repo)}")
        lines.append("")
        if d["merged"]:
            lines.append(f"<details><summary><b>{len(d['merged'])} accepted</b>"
                         + (f" · {sum(len(p['theorems']) for p in d['merged'])} theorems"
                            if any(p["theorems"] for p in d["merged"]) else "")
                         + "</summary>\n")
            lines.append("| Merged | PR | What landed |")
            lines.append("|---|---|---|")
            for p in d["merged"]:
                if p["theorems"]:
                    what = ", ".join(f"[`{n}`]({u})" if u else f"`{n}`" for n, u in p["theorems"])
                    area = p.get("area")
                    what = (f"{area}: " if area else "") + what
                else:
                    what = md_escape(p["title"])
                lines.append(f"| {p['date']} | [#{p['number']}]({p['url']}) | {what} |")
            lines.append("\n</details>\n")
        if d["open"]:
            lines.append(f"<details><summary><b>{len(d['open'])} open</b></summary>\n")
            for p in d["open"]:
                lines.append(f"- [#{p['number']}]({p['url']}) {md_escape(p['title'])}")
            lines.append("\n</details>\n")
    lines.append(END)
    return "\n".join(lines)


AREA_RE = re.compile(r"^\w+\(([^)]+)\)")


def collect():
    data = {"repos": {}}
    for state in ("merged", "open"):
        for it in search_prs(state):
            repo = it["repository_url"].split("/repos/", 1)[1]
            d = data["repos"].setdefault(repo, {"merged": [], "open": []})
            p = {"number": it["number"], "url": it["html_url"], "title": it["title"],
                 "date": (it["pull_request"].get("merged_at") or it["created_at"])[:10],
                 "theorems": []}
            if state == "merged" and repo == "google-deepmind/formal-conjectures":
                p["theorems"], p["source"] = pr_theorems(repo, it["number"], it["title"])
                m = AREA_RE.match(it["title"])
                p["area"] = m.group(1) if m else None
            d[state].append(p)
    for d in data["repos"].values():
        for k in d:
            d[k].sort(key=lambda p: (p["date"], p["number"]), reverse=True)
    order = list(KNOWN) + sorted(r for r in data["repos"] if r not in KNOWN)
    data["repos"] = {r: data["repos"][r] for r in order if r in data["repos"]}
    return data


def splice(readme, block):
    if readme.count(BEGIN) != 1 or readme.count(END) != 1 or readme.index(BEGIN) > readme.index(END):
        raise SystemExit("README must contain each tracker marker exactly once, BEGIN before END")
    a, b = readme.index(BEGIN), readme.index(END) + len(END)
    return readme[:a] + block + readme[b:]


def self_test():
    # Planted control: patch shape copied from formal-conjectures PR #9673 (three
    # variants gaining one Palomar link), plus a decoy theorem with no new attribute
    # and a removed formal_proof line, which must NOT be reported.
    patch = "\n".join([
        "@@ -127,7 +127,9 @@",
        "-@[category research solved, AMS 11]",
        "+@[category research solved, AMS 11,",
        "+  formal_proof using lean4 at",
        '+    "https://palomar-registry.org/entry.html?id=P-58"]',
        " theorem erdos_1000.variants.liminf_eq_zero :",
        "@@ -136,7 +138,9 @@",
        "+@[category research solved, AMS 11, formal_proof using lean4 at \"https://x.org/a\"]",
        " theorem erdos_1000.variants.not_tendsto_zero (n : ℕ → ℕ) :",
        "@@ -145,7 +149,9 @@",
        "-@[category research solved, formal_proof using lean4 at \"https://old\"]",
        " theorem decoy_removed (n : ℕ) :",
        " @[category research solved, formal_proof using lean4 at \"https://already\"]",
        " theorem decoy_already_linked (n : ℕ) :",
        "+@[category research solved, AMS 11,",
        "+  formal_proof using lean4 at",
        '+    "https://palomar-registry.org/entry.html?id=P-58"]',
        "+theorem erdos_1000.variants.limsup_eq_one (n : ℕ → ℕ)",
    ])
    got = theorems_from_patch(patch)
    want = [("erdos_1000.variants.liminf_eq_zero", "https://palomar-registry.org/entry.html?id=P-58"),
            ("erdos_1000.variants.not_tendsto_zero", "https://x.org/a"),
            ("erdos_1000.variants.limsup_eq_one", "https://palomar-registry.org/entry.html?id=P-58")]
    assert got == want, got
    assert theorems_from_patch("") == []
    assert theorems_from_title("link proofs of `a` and `b.c`") == [("a", None), ("b.c", None)]
    # splice must refuse a README without exactly one marker pair
    for bad in ["no markers", BEGIN + BEGIN + END, END + BEGIN]:
        try:
            splice(bad, "x")
        except SystemExit:
            continue
        raise AssertionError("splice accepted bad README: " + bad)
    assert splice(f"a\n{BEGIN}\nold\n{END}\nb", "NEW") == "a\nNEW\nb"
    print("self-test PASS (3/3 planted theorems found, 2 decoys rejected, marker guard red on 3/3)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--readme", default="README.md")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--dump", help="also write collected data as JSON here")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    data = collect()
    if a.dump:
        with open(a.dump, "w") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)
    with open(a.readme, encoding="utf-8") as f:
        readme = f.read()
    new = splice(readme, render(data, datetime.now(timezone.utc)))
    strip = lambda t: re.sub(r"<sub>\(updated [^)]*\)</sub>", "", t)
    if strip(new) != strip(readme):  # a date-only change is not worth a commit
        with open(a.readme, "w", encoding="utf-8") as f:
            f.write(new)
        print("README updated")
    else:
        print("README unchanged")


if __name__ == "__main__":
    main()
