"""G2 measurement: score the current published version of a workspace against a frozen gold folder (story 3.6).

The rules are frozen as SCORER_VERSION; any change to them bumps the version and re-scores the previous baseline.
Claims come only from the published version. The working database is opened read-only for the page readings
(rung and method) and the run log costs, which the projection does not carry.
"""
import hashlib
import html
import json
import math
import random
import re
import secrets
import sqlite3
import subprocess
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import gct
from gct.stages import match
from gct.workspace import layout, published
from gct.workspace.layout import NOT_FOUND, REFUSED, GctError

SCORER_VERSION = "4"
KINDS = ("text", "table", "figure")
GOLD_FILES = {"text": "text.jsonl", "table": "tables.jsonl", "figure": "figures.jsonl"}
FIELDS = ("metric", "entity", "boundary", "period")
# What can be off on a claim, in report order: (judged field, name in the report).
PARTS = (("number", "number"), ("unit", "unit"), ("period", "year"), ("metric", "label"),
         ("boundary", "company or group"), ("entity", "company"))
CURRENCY = {"inr", "usd", "gbp", "eur"}
# Gold units with any of these words are units of measure (currency and scale, %, mass, emissions, energy, power,
# volume, distance, time); any other gold unit is a count noun ("employees", "vehicles", "meetings").
MEASURE_WORDS = CURRENCY | {
    "crore", "cr", "lakh", "lakhs", "million", "mn", "billion", "bn", "thousand", "k",
    "t", "tonne", "tonnes", "kg", "kt", "mt", "tco2e", "tco2", "co2e",
    "wh", "kwh", "mwh", "gwh", "gj", "tj", "mj", "kw", "mw", "gw",
    "m3", "kl", "ml", "l", "litre", "litres", "liter", "liters",
    "m", "km", "year", "years", "month", "months", "week", "weeks", "day", "days", "hour", "hours", "minutes",
}

# normalize and number_tokens: copied verbatim from services/hypergraph-rag/scripts/core/score_ground_truth.py 1.1.0.
_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")

# The 15 Rung-1 extractor units (from gct.stages.extract.UNITS)
EXTRACTOR_UNITS = {
    "tco2e", "tco2", "tonnes", "t", "kt", "mt", "mwh", "gwh", "kwh",
    "gj", "tj", "kl", "ml", "m3", "%", "million tonnes co2e", "ktco2e"
}

RECOGNISED_ORIGINS = {"machine-inferred", "accepted", "resolved"}
REVIEWED_ORIGINS = {"accepted", "resolved"}
UNRESOLVED_STATES = {"unresolved", "proposed", "unknown", "rejected"}


def classify_state(state: str | None) -> tuple[str, str | None]:
    """Classify state into (origin_kind, unrecognised_name).
    origin_kind is one of: 'machine-inferred', 'reviewed', 'unresolved'.
    """
    if state == "machine-inferred":
        return "machine-inferred", None
    if state in REVIEWED_ORIGINS:
        return "reviewed", None
    if state in UNRESOLVED_STATES or state is None:
        return "unresolved", None
    return "unresolved", str(state)


def is_string_answer(expected: str) -> bool:
    """True when expected answer has letters/words, meaning it's a string/word answer, not a pure numeric figure."""
    return bool(re.search(r"[a-zA-Z]", str(expected)))


def normalize(text: str) -> str:
    """Lowercase, NFKC, HTML-entity decode, keep [a-z0-9%.] word chars."""
    text = html.unescape(text)
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"[^a-z0-9%.]+", " ", text)
    # detach sentence-final periods so they don't glue words to numbers,
    # while keeping decimal points inside number tokens intact
    text = re.sub(r"\.(?!\d)", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def number_tokens(text: str) -> set[str]:
    """Number tokens with thousand separators stripped, decimals preserved."""
    return {m.group(0).replace(",", "") for m in _NUMBER_RE.finditer(text)}


def unit_key(unit: str) -> str:
    """normalize plus the listed table: ₹, rs, inr to inr; tco2e, tco2 e, tonnes co2e to tco2e; m³ to m3; percent to %."""
    words = ["inr" if w == "rs" else "%" if w == "percent" else w for w in normalize(unit.replace("₹", " inr ")).split()]
    return re.sub(r"\b(?:t co2e|tco2 e|tonnes co2e)\b", "tco2e", " ".join(words))


def is_measure(unit: str) -> bool:
    key = unit_key(unit)
    return "%" in key or bool(set(key.split()) & MEASURE_WORDS) or match.unit_of(unit, None)[0] is not None


def value_match(value_text: str, expected: str) -> bool:
    expected_str = str(expected)
    if is_string_answer(expected_str):
        # S-4: whole normalised string matching for word or string answers.
        # Digit-bearing strings are never compared by numeric equality.
        norm_expected = normalize(expected_str)
        return bool(norm_expected) and normalize(value_text) == norm_expected
    gold = number_tokens(expected_str)
    if not gold:
        word = normalize(expected_str)
        return bool(word) and normalize(value_text) == word
    return number_tokens(value_text) == gold


def unit_match(claim_unit: str | None, gold_unit: str | None, metric_text: str | None = None) -> bool:
    if gold_unit is None:
        return claim_unit is None
    if claim_unit is None:
        return not is_measure(gold_unit)
    # S-2: gold unit "% of <group>" matches claim unit "%" only when the group
    # words appear as a whole phrase, in order, in the claim's metric text.
    gold_norm = normalize(gold_unit)
    if gold_norm.startswith("% of "):
        group = gold_norm[5:].strip()  # everything after "% of "
        if unit_key(claim_unit) != "%":
            return False
        if not group or metric_text is None:
            return False
        metric_norm = f" {normalize(metric_text)} "
        return f" {group} " in metric_norm
    return unit_key(claim_unit) == unit_key(gold_unit) or unit_via_table(claim_unit, gold_unit)


def unit_via_table(claim_unit: str | None, gold_unit: str | None) -> bool:
    """Equal only through GCT's unit table: the same family and the same factor, and not already equal under unit_key.
    Never a conversion (tco2 is not tco2e, kg is not tonnes)."""
    if claim_unit is None or gold_unit is None or unit_key(claim_unit) == unit_key(gold_unit):
        return False
    (cf, cx, _), (gf, gx, _) = match.unit_of(claim_unit, None), match.unit_of(gold_unit, None)
    return cf is not None and cf == gf and cx == gx


def metric_match(metric_text: str | None, row: dict) -> bool:
    if metric_text is None:
        return False
    text = f" {normalize(metric_text)} "
    return all(f" {normalize(w)} " in text for w in row["key_words"])


def iou(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    inter = max(w, 0) * max(h, 0)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_head(folder: Path) -> str:
    """HEAD of the checkout holding folder, with -dirty when a tracked file differs from it."""
    try:
        r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=folder, capture_output=True, text=True, timeout=10)
        if r.returncode != 0 or not r.stdout.strip():
            return "unknown"
        st = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=folder, capture_output=True,
                            text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return r.stdout.strip() + ("-dirty" if st.returncode != 0 or st.stdout.strip() else "")


def _gct_commit(package: Path) -> tuple[str, str]:
    """(commit, source) of the running gct package folder: its own checkout's HEAD ("git"; never the HEAD of an
    enclosing repository the folder was only copied into), else the 40 hex characters `git archive` wrote into
    _commit.txt ("export"), else ("unknown", "none")."""
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=package, capture_output=True, text=True,
                             timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        top = ""
    if top and Path(top).resolve() == package.resolve().parent:
        head = _git_head(package)
        if head != "unknown":
            return head, "git"
    try:
        text = (package / "_commit.txt").read_text(encoding="utf-8").strip()
    except OSError:
        text = ""
    return (text, "export") if re.fullmatch(r"[0-9a-f]{40}", text) else ("unknown", "none")


def load_gold(folder: Path) -> tuple[dict, dict, list[dict]]:
    """(manifest, documents by file name, rows) after checking every scored file against MANIFEST.json."""
    folder = Path(folder).expanduser()
    names = ["documents.json", *GOLD_FILES.values()]
    for name in ["MANIFEST.json", *names]:
        if not (folder / name).is_file():
            raise GctError(NOT_FOUND, f"The gold folder {folder} has no {name}.",
                           "Point --gold at a folder with MANIFEST.json, documents.json, text.jsonl, tables.jsonl"
                           " and figures.jsonl.")
    manifest = json.loads((folder / "MANIFEST.json").read_text(encoding="utf-8"))
    listed = manifest.get("sha256", {})
    for name in dict.fromkeys([*names, *listed]):
        if not (folder / name).is_file() or listed.get(name) != _sha256(folder / name):
            raise GctError(REFUSED, f"The gold file {name} differs from its sha256 in MANIFEST.json.",
                           "A changed gold file is a new gold version: freeze it with a new MANIFEST.json first.")
    docs = {d["doc"]: d for d in json.loads((folder / "documents.json").read_text(encoding="utf-8"))["documents"]}
    rows = []
    for kind, name in GOLD_FILES.items():
        for line in (folder / name).read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append({**json.loads(line), "kind": kind})
    for r in rows:
        if r["doc"] not in docs:
            raise GctError(REFUSED, f"Gold row {r['id']} cites {r['doc']}, which documents.json does not list.",
                           "Fix the gold folder (a new gold version).")
        words = r.get("key_words")
        if not isinstance(words, list) or not words or not all(isinstance(w, str) and normalize(w) for w in words):
            raise GctError(REFUSED, f"Gold row {r['id']} has no usable key_words: a non-empty list of words that each"
                                    " hold a letter or digit.", "Fix the gold folder (a new gold version).")
    mark = manifest.get("pass_mark")
    if mark is not None and (type(mark) is not int or not 1 <= mark <= len(rows)):
        raise GctError(REFUSED, f"The sheet's pass_mark {mark!r} is not an integer from 1 to {len(rows)}, the number of rows.",
                       "Set pass_mark in MANIFEST.json to the least number of rows that must be right, or to null.")
    return manifest, docs, rows


def document_type(doc: dict, page: int) -> str:
    """The gold document's type; a page inside its brsr_section reports as BRSR."""
    s = doc.get("brsr_section")
    return "BRSR" if s and s["start_pdf_page"] <= page <= s["end_pdf_page"] else doc["document_type"]


def ceiling(row: dict) -> list[str]:
    """Why a row cannot be Found under rule 1 whatever the reading does (empty when it can)."""
    out = []
    if row["boundary"] == "segment":
        out.append("gold boundary segment")
    if row["unit"] and set(unit_key(row["unit"]).split()) & CURRENCY:
        out.append("gold currency unit")
    if not number_tokens(str(row["expected_answer"])):
        out.append("gold value is not a figure")
    # S-6: Two new named ceiling reasons:
    # 1. "unit not in the extractor's vocabulary"
    if row.get("unit") and is_measure(row["unit"]):
        uk = unit_key(row["unit"])
        if not (set(uk.split()) & CURRENCY) and uk not in EXTRACTOR_UNITS:
            out.append("unit not in the extractor's vocabulary")
    # 2. "string answer"
    if number_tokens(str(row["expected_answer"])) and is_string_answer(str(row["expected_answer"])):
        out.append("string answer")
    return out


def _evidence_box(refs: list[dict], page: int):
    """The smallest box enclosing the stored boxes of the refs on the page, or None."""
    boxes = [b for r in refs if r["page_number"] == page and r["boxes"] for b in json.loads(r["boxes"])]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _judge(c: dict, row: dict, company: str, refs: list[dict]) -> dict:
    value = value_match(c["value_text"], str(row["expected_answer"]))
    unit = unit_match(c["unit_text"], row["unit"], c.get("metric_text"))
    via_table = unit and unit_via_table(c["unit_text"], row["unit"])
    p = row["period"] or {}

    # S-5: origin classification
    period_origin, unrec_p = (
        classify_state(c["period_state"]) if "period_state" in c else ("machine-inferred", None)
    )
    boundary_origin, unrec_b = (
        classify_state(c["boundary_state"]) if "boundary_state" in c else ("machine-inferred", None)
    )

    # S-1: segment is an accepted gold boundary when the claim carries a printed segment name.
    boundary_ok = False
    if row["boundary"] == "unstated":
        boundary_ok = True
    elif row["boundary"] in ("standalone", "consolidated"):
        boundary_ok = (c["reporting_boundary"] == row["boundary"]
                       and boundary_origin in ("machine-inferred", "reviewed"))
    elif row["boundary"] == "segment":
        boundary_ok = (c["reporting_boundary"] == "segment"
                       and bool(c.get("boundary_detail"))
                       and boundary_origin in ("machine-inferred", "reviewed"))

    period_ok = (period_origin in ("machine-inferred", "reviewed")
                 and c["period_start"] is not None and c["period_end"] is not None
                 and (c["period_start"], c["period_end"]) == (p.get("start"), p.get("end")))

    ok = {
        "metric": metric_match(c["metric_text"], row),
        "entity": c["company"] == company,
        "boundary": boundary_ok,
        "period": period_ok,
    }
    failing = [f for f in FIELDS if not ok[f]]
    wrong = [name for part, name in PARTS if not {"number": value, "unit": unit, **ok}[part]]
    verdict = "Missed" if not (value and unit) else "Partial" if failing else "Found"
    box = _evidence_box(refs, row["page"])
    overlap = iou(box, row["bbox"]) if box and row.get("bbox") else 0.0

    # S-5: record origin of dependent fields for Found rows.
    # Dependent fields: period is always dependent; boundary is dependent when gold states one.
    row_origin = None
    if verdict == "Found":
        dependent_origins = [period_origin]
        if row["boundary"] != "unstated":
            dependent_origins.append(boundary_origin)
        if all(o == "machine-inferred" for o in dependent_origins):
            row_origin = "machine-inferred"
        elif any(o == "reviewed" for o in dependent_origins):
            row_origin = "review-assisted"
        else:
            row_origin = "unresolved"

    return {
        "claim": c, "unit_via_table": via_table, "verdict": verdict, "failing": failing if verdict == "Partial" else [],
        "value": value, "iou": overlap, "wrong_parts": wrong, "key_words": ok["metric"],
        "period_origin": period_origin, "boundary_origin": boundary_origin,
        "origin": row_origin,
        "unrecognised_states": [s for s in (unrec_p, unrec_b) if s is not None],
    }


RANK = {"Found": 0, "Partial": 1, "Missed": 2}


def score_row(row: dict, doc: dict, ws_doc: dict, claims: list[dict], refs: dict) -> dict:
    company = doc["company"]
    on_page = [c for c in claims if c["document_id"] == ws_doc["id"] and c["page_number"] == row["page"]]
    judged = [_judge(c, row, company, refs.get(c["claim_version_id"], [])) for c in on_page]
    best = min(judged, key=lambda j: (RANK[j["verdict"]], len(j["failing"]), -j["iou"], j["claim"]["id"]), default=None)
    verdict = best["verdict"] if best else "Missed"
    reason = None
    if verdict == "Missed":
        reason = ("gold value is not a figure" if not number_tokens(str(row["expected_answer"]))
                  else "page has no current claim" if not on_page
                  else "value matches, unit does not" if any(j["value"] for j in judged) else "no value match on the page")
    chosen = best if verdict != "Missed" else None
    elsewhere = None
    if verdict != "Found":
        elsewhere = any(c["document_id"] == ws_doc["id"] and c["page_number"] != row["page"]
                        and value_match(c["value_text"], str(row["expected_answer"])) for c in claims)
    # right / wrong / missing: wrong when a claim on the page has all the key words or the number. A Found or Partial
    # row shows its chosen claim; a wrong Missed row shows the claim with the key words first, then the fewest wrong
    # parts, then the lowest id.
    near = [j for j in judged if j["key_words"] or j["value"]]
    outcome = "right" if verdict == "Found" else "wrong" if near else "missing"
    shown = chosen or min(near, key=lambda j: (not j["key_words"], len(j["wrong_parts"]), j["claim"]["id"]), default=None)
    c = shown and shown["claim"]
    boxed = bool(row.get("bbox"))
    return {
        "id": row["id"], "kind": row["kind"], "company": company, "doc": row["doc"],
        "document_type": document_type(doc, row["page"]), "page": row["page"], "verdict": verdict,
        "failing": chosen["failing"] if chosen else [], "reason": reason,
        "outcome": outcome, "wrong_parts": shown["wrong_parts"] if outcome == "wrong" else [],
        "metric": row["metric"], "printed_page": row.get("printed_page"),
        "claim": c and c["id"], "value_text": c and c["value_text"], "unit_text": c and c["unit_text"],
        "metric_text": c and c["metric_text"], "iou": round(chosen["iou"], 4) if chosen and boxed else None,
        "evidence_found": (bool(chosen) and chosen["iou"] >= 0.5) if boxed else None,
        "value_elsewhere_in_document": elsewhere, "ceiling": ceiling(row),
        "period_origin": chosen and chosen.get("period_origin"),
        "boundary_origin": chosen and chosen.get("boundary_origin"),
        "origin": chosen and chosen.get("origin"),
        "boundary_detail": c and c.get("boundary_detail"),
        "unit_via_table": shown and shown["unit_via_table"],
    }


def _pct(k: int, n: int) -> str:
    return f"{k}/{n} ({100 * k / n:.1f}%)" if n else f"{k}/0"


def _evidence(rows: list[dict], verdict: str) -> str:
    """Evidence found among the rows of a verdict that have a gold box (a row with none says null, not no)."""
    boxed = [r for r in rows if r["verdict"] == verdict and r["evidence_found"] is not None]
    return _pct(sum(r["evidence_found"] for r in boxed), len(boxed))


def gate_found(rows: list[dict], review_assisted: bool) -> int:
    """The Found rows the gate counts: in an automatic run only those whose period and boundary are all
    machine-inferred; in a review-assisted run every Found row."""
    return sum(1 for r in rows if r["verdict"] == "Found" and (review_assisted or r.get("origin") == "machine-inferred"))


def summarise(rows: list[dict], review_assisted: bool = False) -> dict:
    """Counts with every percentage beside its count. Found never includes Partial."""
    n = len(rows)
    v = Counter(r["verdict"] for r in rows)
    found_total = v["Found"]
    partial = v["Partial"]
    found_auto = sum(1 for r in rows if r["verdict"] == "Found" and r.get("origin") == "machine-inferred")
    found_reviewed = sum(1 for r in rows if r["verdict"] == "Found" and r.get("origin") == "review-assisted")

    share = gate_found(rows, review_assisted) / n if n else None
    stuck = [r for r in rows if r["ceiling"]]
    return {
        "n": n, "found": found_total, "partial": partial, "missed": v["Missed"], "found_text": _pct(found_total, n),
        "re_adjudicate": share is not None and share > 0.95,
        "found_automatic": found_auto, "found_automatic_text": _pct(found_auto, n),
        "found_review_assisted": found_reviewed, "found_review_assisted_text": _pct(found_reviewed, n),
        "found_total": found_total,
        "evidence_found_among_found": _evidence(rows, "Found"),
        "evidence_found_among_partial": _evidence(rows, "Partial"),
        "outcomes": {o: sum(r["outcome"] == o for r in rows) for o in ("right", "wrong", "missing")},
        "wrong_parts": dict(Counter(p for r in rows for p in r["wrong_parts"])),
        "value_and_unit_on_gold_page": _pct(found_total + partial, n),
        "partial_failing": dict(Counter(f for r in rows if r["verdict"] == "Partial" for f in r["failing"])),
        "missed_reasons": dict(Counter(r["reason"] for r in rows if r["verdict"] == "Missed")),
        "value_elsewhere_in_document": sum(bool(r["value_elsewhere_in_document"]) for r in rows),
        "ceiling": {"rows": len(stuck), "of": n,
                    "reasons": dict(Counter(x for r in stuck for x in r["ceiling"]))},
    }


def result(rows: list[dict], mark: int | None, review_assisted: bool) -> dict:
    """The one judgement of a run: rows right against the sheet's pass mark. Never says passed: at or above the
    mark a person still checks the adjudication sample."""
    n, right = len(rows), gate_found(rows, review_assisted)
    left_out = sum(r["verdict"] == "Found" for r in rows) - right
    verdict = ("no pass mark" if mark is None else "at or above the pass mark, before adjudication" if right >= mark
               else "below the pass mark")
    line = f"Right {right} of {n} rows"
    if left_out:
        line += f" ({left_out} more Found {'row is' if left_out == 1 else 'rows are'} review-assisted and not counted)"
    line += ". " + ("Pass mark: not set; this run is not judged." if mark is None else
                    f"Pass mark: at least {mark}. " + verdict[0].upper() + verdict[1:] + ".")
    return {"right": right, "rows": n, "pass_mark": mark, "found_not_counted": left_out, "verdict": verdict, "line": line}


def _sample(rows: list[dict], companies: list[str], seed: int) -> list[dict]:
    """10% of Found per company and type, at least 10 (all when fewer), drawn over sorted gold ids."""
    rng, out = random.Random(seed), []
    for company in companies:
        for kind in KINDS:
            ids = sorted(r["id"] for r in rows if r["company"] == company and r["kind"] == kind and r["verdict"] == "Found")
            k = min(len(ids), max(10, math.ceil(0.1 * len(ids))))
            out.append({"company": company, "kind": kind, "found": len(ids), "ids": sorted(rng.sample(ids, k))})
    return out


def _method_mix(work: sqlite3.Connection, doc_id: int) -> list[dict]:
    rows = work.execute(
        "SELECT p.rung, p.method, COUNT(*) FROM page p WHERE p.document_id = ? AND p.id = (SELECT MAX(id) FROM page q"
        " WHERE q.document_id = p.document_id AND q.page_number = p.page_number) GROUP BY p.rung, p.method"
        " ORDER BY p.rung, p.method", (doc_id,)).fetchall()
    return [{"rung": r[0], "method": r[1], "pages": r[2]} for r in rows]


def _cost(work: sqlite3.Connection, doc_id: int) -> dict:
    est, conf, events = work.execute(
        "SELECT SUM(cost_estimated), SUM(cost_confirmed), COUNT(*) FROM run_event WHERE kind = 'cost'"
        " AND (item = ? OR item LIKE ?)", (str(doc_id), f"{doc_id}:%")).fetchone()
    reason = None if events else "no cost event in the run log for this document (no step called a model)"
    return {"estimated": est, "confirmed": conf, "reason": reason}


def _previous(path: str | None, manifest: dict) -> dict | None:
    if path is None:
        return None
    p = Path(path).expanduser()
    if not p.is_file():
        raise GctError(NOT_FOUND, f"There is no report at {p}.", "Give the JSON report of the previous run.")
    prev = json.loads(p.read_text(encoding="utf-8"))
    if prev["gold"]["sha256"] != manifest.get("sha256", {}):
        raise GctError(REFUSED, "The previous report scored a different gold version, so there is no delta.",
                       "A new gold version is a new baseline: score without --against.")
    return {**prev, "path": str(p)}


def delta(prev: dict, identity: dict, types: list[dict]) -> dict:
    """The change from a previous report, attributed to the scorer (same published version, new scorer version) or to
    the extraction (same scorer version, new published version), never to both at once. Versions are the same only
    when their identity (workspace, built_at, history_mark, sha256 of the file) is; a version number alone is not."""
    same_scorer, same_version = prev["scorer_version"] == SCORER_VERSION, prev.get("published") == identity
    if not same_scorer and not same_version:
        raise GctError(REFUSED, f"The previous report used scorer version {prev['scorer_version']} on published version"
                                f" {prev['published_version']}; both changed, so the delta cannot be attributed.",
                       f"First re-score published version {prev['published_version']} with scorer version "
                       f"{SCORER_VERSION} (gct publish restore makes it current), then compare against that report.")
    before = {(t["company"], t["kind"]): t for t in prev["types"]}
    return {
        "attributed_to": "extraction" if same_scorer else "scorer",
        "previous": {"report": prev["path"], "run_id": prev["run_id"], "published_version": prev["published_version"],
                     "scorer_version": prev["scorer_version"]},
        "types": [{"company": t["company"], "kind": t["kind"], "before": before[k]["found_text"],
                   "after": t["found_text"], "found_change": t["found"] - before[k]["found"],
                   "partial_change": t["partial"] - before[k]["partial"]}
                  for t in types if (k := (t["company"], t["kind"])) in before],
    }


def build_change_ledger(prev: dict | None, rows: list[dict], report_path: Path) -> list[dict]:
    """Every row whose verdict, failing list or ceiling differs between v1 and v2 appears in the change ledger."""
    if not prev or "rows" not in prev:
        return []
    prev_rows = {r["id"]: r for r in prev["rows"]}
    ledger = []
    for curr in rows:
        p = prev_rows.get(curr["id"])
        if not p:
            continue
        v_diff = p.get("verdict") != curr.get("verdict")
        f_diff = p.get("failing") != curr.get("failing")
        c_diff = p.get("ceiling") != curr.get("ceiling")
        if not (v_diff or f_diff or c_diff):
            continue

        # S-6: Attribute change to scorer:S-1 through scorer:S-6, or none
        rule = "none"
        if not v_diff and not f_diff and c_diff:
            rule = "scorer:S-6"
        elif curr.get("boundary") == "segment" or "segment" in str(curr.get("ceiling", [])):
            rule = "scorer:S-1"
        elif "% of" in str(curr.get("unit_text") or "") or "% of" in str(curr.get("metric_text") or ""):
            rule = "scorer:S-2"
        elif "tco2e" in str(curr.get("unit_text") or "").lower():
            rule = "scorer:S-3"
        elif is_string_answer(curr.get("value_text") or ""):
            rule = "scorer:S-4"
        elif curr.get("origin") != p.get("origin") or curr.get("period_origin") or curr.get("boundary_origin"):
            rule = "scorer:S-5"
        else:
            rule = "scorer:S-6"

        entry = {
            "id": curr["id"],
            "v1_verdict": p.get("verdict"),
            "v1_failing": p.get("failing", []),
            "v1_ceiling": p.get("ceiling", []),
            "v2_verdict": curr.get("verdict"),
            "v2_failing": curr.get("failing", []),
            "v2_ceiling": curr.get("ceiling", []),
            "attributed_to": rule,
            "claim_id": curr.get("claim"),
            "value_text": curr.get("value_text"),
            "unit_text": curr.get("unit_text"),
            "page": curr.get("page"),
            "doc": curr.get("doc"),
            "company": curr.get("company"),
        }
        if rule == "scorer:S-1":
            entry["segment_name"] = curr.get("boundary_detail") or curr.get("boundary_origin")
        ledger.append(entry)

    if ledger:
        ledger_path = report_path.with_name(
            report_path.name.replace("g2-report-", "g2-ledger-").replace(".json", ".jsonl")
        )
        ledger_path.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in ledger), encoding="utf-8")
    return ledger


def measure(workspace: str | None, gold: str, seed: int | None = None, against: str | None = None) -> dict:
    """Score the current published version. Refuses (nothing written) before any result exists."""
    root = layout.locate(workspace)
    manifest, docs, gold_rows = load_gold(Path(gold).expanduser())
    prev = _previous(against, manifest)
    work = published.open_version(root / layout.DB_NAME)  # read-only, like a published version
    try:
        try:
            current = published.current_version(work, root)
        except sqlite3.OperationalError:
            raise GctError(REFUSED, f"The working database in {root} cannot be read: SQLite adds its -wal and -shm"
                                    " files beside it to read it, and that folder is read-only.",
                           "Make the folder writable, or score a writable copy of the workspace.") from None
        if current is None or not current[1].is_file():
            raise GctError(REFUSED, "The workspace has no published version to score.",
                           "Build one with: gct publish build")
        version, path = current
        built_at, mark = work.execute("SELECT built_at, history_mark FROM published_version WHERE version = ?",
                                      (version,)).fetchone()
        identity = {"workspace": str(root), "built_at": built_at, "history_mark": mark, "sha256": _sha256(path)}
        proj = published.open_version(path)
        try:
            names = dict(proj.execute("SELECT id, name FROM company"))
            ws_docs = {r["sha256"]: dict(r) for r in proj.execute("SELECT id, company_id, logical_name, sha256 FROM document")}
            claims = [{**dict(r), "company": names[r["company_id"]]} for r in proj.execute(
                "SELECT id, company_id, document_id, page_number, claim_version_id, metric_text, value_text, unit_text,"
                " period_start, period_end, reporting_boundary, boundary_detail, period_state, boundary_state"
                " FROM claim WHERE claim_state = 'current' ORDER BY id")]
            refs = {}
            for r in proj.execute("SELECT claim_version_id, document_id, page_number, boxes FROM evidence_ref ORDER BY id"):
                refs.setdefault(r["claim_version_id"], []).append(dict(r))
        finally:
            proj.close()
        joined = {}
        for name, d in docs.items():
            if d["sha256"] in ws_docs:
                joined[name] = ws_docs[d["sha256"]]
                continue
            if any(w["logical_name"] == name for w in ws_docs.values()):
                raise GctError(REFUSED, f"The gold document {name} differs from the workspace document of that name"
                                        " (sha256).", "Score a workspace built from the gold documents' files.")
            raise GctError(REFUSED, f"The gold document {name} has no document row in published version {version}.",
                           "Add it with gct doc add, run the stages, then: gct publish build")
        companies = list(dict.fromkeys(d["company"] for d in docs.values()))
        for name, w in joined.items():
            if not any(c["document_id"] == w["id"] for c in claims):
                raise GctError(REFUSED, f"Published version {version} has no current claim in {name}.",
                               "Read and extract its documents, then: gct publish build")
        rows = [score_row(r, docs[r["doc"]], joined[r["doc"]], claims, refs)
                for r in sorted(gold_rows, key=lambda r: r["id"])]
        seed = secrets.randbelow(2 ** 31) if seed is None else seed
        is_review_assisted = "review-assisted" in str(root)
        documents = []
        for name, d in docs.items():
            mine = [r for r in rows if r["doc"] == name]
            mix = _method_mix(work, joined[name]["id"])
            documents.append({"doc": name, "company": d["company"], "document_type": d["document_type"],
                              "document_id": joined[name]["id"], **summarise(mine, review_assisted=is_review_assisted),
                              "method_mix": mix, "cost": _cost(work, joined[name]["id"])})
        above = sum(m["pages"] for d in documents for m in d["method_mix"] if m["rung"] > 1)
    finally:
        work.close()

    def group(keys):
        out = []
        for k in sorted({tuple(r[x] for x in keys) for r in rows}, key=lambda k: tuple(
                companies.index(v) if x == "company" else KINDS.index(v) if x == "kind" else v
                for x, v in zip(keys, k))):
            out.append({**dict(zip(keys, k)), **summarise([r for r in rows if tuple(r[x] for x in keys) == k], review_assisted=is_review_assisted)})
        return out

    types = [{"company": c, "kind": k, **summarise([r for r in rows if r["company"] == c and r["kind"] == k], review_assisted=is_review_assisted)}
             for c in companies for k in KINDS]
    change = prev and delta(prev, identity, types)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    report_path = root.parent / f"g2-report-v{version}-{run_id}.json"
    ledger = build_change_ledger(prev, rows, report_path)
    if change and ledger:
        change["ledger"] = ledger
        change["ledger_file"] = str(report_path.with_name(report_path.name.replace("g2-report-", "g2-ledger-").replace(".json", ".jsonl")))
    commit, commit_source = _gct_commit(Path(gct.__file__).parent)
    report = {
        "published_version": version, "gct_commit": commit, "scorer_version": SCORER_VERSION,
        "gct_version": gct.__version__, "gct_commit_source": commit_source,
        "unit_table_version": match.UNITS_VERSION, "status": "ok", "run_id": run_id, "report_path": str(report_path),
        "workspace": str(root), "published": identity,
        "gold": {"folder": str(Path(gold).expanduser().resolve()), "version": manifest.get("gold_version"),
                 "commit": _git_head(Path(gold).expanduser()), "sha256": manifest.get("sha256", {}),
                 "manifest_sha256": _sha256(Path(gold).expanduser() / "MANIFEST.json")},
        "result": result(rows, manifest.get("pass_mark"), is_review_assisted),
        "delta": change, "rows": rows, "types": types, "document_types": group(("company", "document_type", "kind")),
        "documents": documents,
        "runs": [{"row": "rung 1", "state": "scored"},
                 {"row": "local escalation",
                  "state": "not run" if not above else f"{above} pages read above rung 1, not scored separately"}],
        "adjudication": {"seed": seed, "missed": [r["id"] for r in rows if r["verdict"] == "Missed"],
                         "found_sample": _sample(rows, companies, seed)},
        "aggregate": [*({"kind": k, **summarise([r for r in rows if r["kind"] == k], review_assisted=is_review_assisted)} for k in KINDS),
                      {"kind": "all", **summarise(rows, review_assisted=is_review_assisted)}],
    }
    report_path.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    return report
