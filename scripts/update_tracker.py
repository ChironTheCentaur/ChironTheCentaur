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
# How the user's own copyright lines name them. A file whose header carries a
# copyright line naming anyone else (other than the Formal Conjectures Authors,
# whose statements the user's proof files copy verbatim), or an "Origin:" pointing
# at someone else's repository, is third-party code and is not counted.
OWN_NAMES = ("Skyler Niedzielski", USER, "The Formal Conjectures Authors")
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


# ---- counting theorems and lemmas in accepted proof code --------------------

DECL_RE = re.compile(r"^[ \t]*(?:@\[[^\]\n]*\][ \t]*)?(?:(?:private|protected|noncomputable|nonrec|scoped)[ \t]+)*"
                     r"(?:theorem|lemma)[ \t]+\S", re.M)
IMPORT_RE = re.compile(r"^(?:public[ \t]+)?import[ \t]+([\w.«»']+)", re.M)
SKIP_ROOTS = {"Mathlib", "Std", "Lean", "Init", "Batteries", "Aesop", "Qq", "Plausible",
              "ProofWidgets", "LeanSearchClient", "ImportGraph", "Lake", "FormalConjectures"}
BLOB_RE = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/blob/([0-9a-f]{7,40})/([^#?]+)")
PALOMAR_RE = re.compile(r"palomar-registry\.org/entry(?:\.html)?\?id=([A-Z0-9-]+)")


def strip_comments(text):
    out, depth, i = [], 0, 0
    while i < len(text):
        if text.startswith("/-", i):
            depth, i = depth + 1, i + 2
        elif depth and text.startswith("-/", i):
            depth, i = depth - 1, i + 2
        elif depth:
            out.append("\n" if text[i] == "\n" else ""); i += 1
        elif text.startswith("--", i):
            j = text.find("\n", i); i = len(text) if j < 0 else j
        else:
            out.append(text[i]); i += 1
    return "".join(out)


COPYRIGHT_RE = re.compile(r"Copyright[^\n]*")
ORIGIN_RE = re.compile(r"Origin:[^\n]*?https://github\.com/([^/\s]+)/")


def third_party(text):
    head = "\n".join(text.splitlines()[:40])
    for line in COPYRIGHT_RE.findall(head):
        if not any(n.lower() in line.lower() for n in OWN_NAMES):
            return True
    return any(o.lower() != USER.lower() for o in ORIGIN_RE.findall(head))


def count_decls(text):
    return len(DECL_RE.findall(strip_comments(text)))


_http_cache = {}


def http_text(url):
    if url not in _http_cache:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "profile-upstream-tracker"})
            with urllib.request.urlopen(req, timeout=60) as r:
                _http_cache[url] = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            _http_cache[url] = None
    return _http_cache[url]


def crawl(repo, commit, path, seen):
    """Count theorem/lemma declarations in `path` and every module it imports from
    the same repo at the same commit. `seen` maps (repo, path) -> count, so a file
    shared by several proofs is counted once."""
    todo = [path]
    while todo:
        p = todo.pop()
        if (repo, p) in seen:
            continue
        text = http_text(f"https://raw.githubusercontent.com/{repo}/{commit}/{p}")
        if text is None:
            seen[(repo, p)] = 0
            continue
        seen[(repo, p)] = 0 if third_party(text) else count_decls(text)
        for mod in IMPORT_RE.findall(text):
            if mod.split(".")[0] not in SKIP_ROOTS:
                todo.append(mod.replace("«", "").replace("»", "").replace(".", "/") + ".lean")


def proof_source(url):
    """(repo, commit, path) of the user's own proof behind a formal_proof link, or None."""
    m = BLOB_RE.match(url)
    if m and m.group(1).lower() == USER.lower():
        return f"{m.group(1)}/{m.group(2)}", m.group(3), m.group(4)
    m = PALOMAR_RE.search(url)
    if m:
        raw = http_text(f"https://data.palomar-registry.org/entries/{m.group(1)}-v1.json")
        if raw:
            j = json.loads(raw)
            commit = j["source"]["commit"]
            repo = next((r["source_repository"] for r in j["preservation"]["repositories"]
                         if r["commit"] == commit), None)
            if repo and repo.split("/")[0].lower() == USER.lower():
                return repo, commit, j["formalization"]["solution_path"]
    return None


def decls_added_in_pr(repo, number):
    """theorem/lemma declarations a PR adds to .lean files (added lines only;
    a new file whose diff is too large to show is read whole)."""
    n, page = 0, 1
    while True:
        files = get(f"/repos/{repo}/pulls/{number}/files", {"per_page": 100, "page": page})
        for f in files:
            if not f["filename"].endswith(".lean"):
                continue
            if f.get("patch") is not None:
                added = "\n".join(l[1:] for l in f["patch"].splitlines()
                                   if l.startswith("+") and not l.startswith("+++"))
                n += count_decls(added)
            elif f["status"] == "added":
                n += count_decls(http_text(f["raw_url"]) or "")
        if len(files) < 100:
            return n
        page += 1


def md_escape(s):
    return s.replace("|", "\\|").replace("<", "&lt;")


def render(data, now):
    lines = [BEGIN, ""]
    tm = sum(len(d["merged"]) for d in data["repos"].values())
    to = sum(len(d["open"]) for d in data["repos"].values())
    tt = sum(len(p["theorems"]) for d in data["repos"].values() for p in d["merged"])
    tl = sum(d.get("decls", 0) for d in data["repos"].values())
    lines.append(f"**{tm} pull requests accepted upstream · {tt} problem statements proved · "
                 f"{tl:,} theorems and lemmas in the accepted proofs · {to} open** "
                 f"<sub>(updated {now:%Y-%m-%d})</sub>")
    lines.append("")
    for repo, d in data["repos"].items():
        if not d["merged"] and not d["open"]:
            continue
        lines.append(f"#### {KNOWN.get(repo, repo)}")
        lines.append("")
        if d["merged"]:
            lines.append(f"<details><summary><b>{len(d['merged'])} accepted</b>"
                         + (f" · {sum(len(p['theorems']) for p in d['merged'])} statements proved"
                            if any(p["theorems"] for p in d["merged"]) else "")
                         + (f" · {d['decls']:,} theorems and lemmas" if d.get("decls") else "")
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
    for repo, d in data["repos"].items():
        for k in ("merged", "open"):
            d[k].sort(key=lambda p: (p["date"], p["number"]), reverse=True)
        if repo == "google-deepmind/formal-conjectures":
            # proofs live outside the PR: follow each formal_proof link to the user's own
            # proof file and every module it imports; count each file once
            seen = {}
            for p in d["merged"]:
                for _, url in p["theorems"]:
                    src = url and proof_source(url)
                    if src:
                        crawl(*src, seen)
            d["decls"] = sum(seen.values())
            d["proof_files"] = sum(1 for v in seen.values() if v)
        else:
            d["decls"] = sum(decls_added_in_pr(repo, p["number"]) for p in d["merged"])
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
    # declaration counter: 4 real declarations; commented-out, docstring and
    # non-theorem lines must not count
    lean = "\n".join([
        "theorem a : True := trivial",
        "@[simp] lemma b : True := trivial",
        "private theorem c.d (n : ℕ) : n = n := rfl",
        "  protected nonrec theorem e : True := trivial",
        "-- theorem commented_out : True := trivial",
        "/-- doc mentioning",
        "theorem in_docstring : True -/",
        "/- outer /- nested -/ still comment",
        "lemma in_nested_block : True -/",
        "def theorem_like : Nat := 1",
        "example : True := trivial",
    ])
    assert count_decls(lean) == 4, count_decls(lean)
    assert IMPORT_RE.findall("public import Foo.Bar\nimport Mathlib.X\n-- x") == ["Foo.Bar", "Mathlib.X"]
    assert proof_source("https://github.com/someoneelse/r/blob/abcdef1/X.lean#L4") is None
    # authorship filter: own, own+FC statement copy and no header are kept;
    # other copyright holders and an Origin elsewhere are dropped
    assert not third_party("/-\nCopyright 2026 Skyler Niedzielski.\n-/\ntheorem a : True := trivial")
    assert not third_party("/-\nCopyright 2025-2026 The Formal Conjectures Authors.\nCopyright 2026 Skyler Niedzielski.\n-/")
    assert not third_party("module\ntheorem a : True := trivial")
    assert not third_party(f"/-\nOrigin: https://github.com/{USER}/rh-lab/x.lean\n-/")
    assert third_party("/-\nCopyright (c) 2026 Carlo Perassi. All rights reserved.\n-/")
    assert third_party("/-\nCopyright the PrimeNumberTheoremAnd contributors; Apache License 2.0\n-/")
    assert third_party("/-\nOrigin: `Diaz/SXDefs.lean` in https://github.com/carlok/diaz-modulus-lean\n-/")
    assert proof_source(f"https://github.com/{USER}/r/blob/abcdef1/A/X.lean#L4") == (f"{USER}/r", "abcdef1", "A/X.lean")
    print("self-test PASS (3/3 planted theorems found, 2 decoys rejected, marker guard red on 3/3, 4/4 declarations counted, 5 decoys skipped, authorship 4 kept + 3 dropped)")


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
