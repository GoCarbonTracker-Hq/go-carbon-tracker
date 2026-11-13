"""Story M1-3.10: key-word labels, the pass mark from the sheet, the GCT version, right/wrong/missing."""
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import gct as gct_package
from gct.measure import g2
from gct.workspace.layout import GctError

from conftest import make_pdf
from test_measure import A, B, DOCS, NO_MARK, build, gold_row, no_report, scored, scrub_git_env, text_page, write_gold  # noqa: F401
from test_measure_v2 import make_claim, make_gold_row

gct_version = gct_package.__version__  # the fixture named gct is the CLI runner, so the package has another name


# AC 1
@pytest.mark.parametrize("words,text,ok", [
    (["consumed", "energy"], "Energy consumed in FY24", True),        # any order
    (["energy", "water"], "Energy consumed", False),                  # one word absent
    (["scope", "1"], "Scope 11 emissions", False),                    # whole words only
    (["scope", "1"], "Total Scope 1 emissions", True),
    (["scope", "1"], "scope 1", True),
    (["energy"], "Renewable energy consumed", True),
])
def test_metric_match_needs_every_key_word_as_a_whole_word(words, text, ok):
    assert g2.metric_match(text, {"metric": "ignored label", "key_words": words}) is ok


def test_metric_match_does_not_read_metric_or_aliases():
    row = {"metric": "energy consumed", "aliases": ["power used"], "key_words": ["water"]}
    assert not g2.metric_match("energy consumed", row) and not g2.metric_match("power used", row)
    assert g2.metric_match(None, row) is False


@pytest.mark.parametrize("bad", [None, [], [""], ["energy", "  "], ["..."]])
def test_load_gold_refuses_a_row_without_usable_key_words(tmp_path, bad):
    row = gold_row("acme-text-01", "a.pdf", 1, "4,560", "MWh", "energy consumed")
    if bad is None:
        del row["key_words"]
    else:
        row["key_words"] = bad
    gold = write_gold(tmp_path / "gold", DOCS, {"text": [row]})
    with pytest.raises(GctError) as e:
        g2.load_gold(gold)
    assert "acme-text-01" in str(e.value) and "key_words" in str(e.value)


# AC 7: two numbered pages on one PDF page; each row meets its own claim.
def test_two_facts_on_one_pdf_page_each_get_their_own_claim(ws, gct, make_file, tmp_path):
    build(gct, make_file)
    rows = [gold_row("acme-text-01", "a.pdf", 1, "4,560", "MWh", "energy consumed", key_words=["energy", "consumed"]),
            gold_row("acme-text-02", "a.pdf", 1, "120", "kL", "water withdrawn", key_words=["water", "withdrawn"])]
    r = gct("measure", "g2", "--gold", write_gold(tmp_path / "gold", DOCS, {"text": rows}), "--json")
    assert r.code == 0, r.out
    got = {x["id"]: x for x in r.data["rows"]}
    assert got["acme-text-01"]["claim"] != got["acme-text-02"]["claim"]
    assert "energy" in got["acme-text-01"]["metric_text"].lower() and "water" in got["acme-text-02"]["metric_text"].lower()
    assert got["acme-text-01"]["value_text"] == "4,560" and got["acme-text-02"]["value_text"] == "120"


# AC 4, 5, 6
def score(row, *claims):
    doc, ws_doc = {"company": "Acme Limited", "document_type": "BRSR"}, {"id": 1}
    parts = [make_claim(**c) if isinstance(c, dict) else c for c in claims]
    return g2.score_row({"kind": "text", **row}, doc, ws_doc, [c for c, _ in parts], {c["claim_version_id"]: r for c, r in parts})


def row_of(**kw):
    return {**make_gold_row(**kw), "printed_page": "7"}


def test_a_matching_claim_is_right_and_the_row_carries_its_printed_label_and_page():
    r = score(row_of(), {"id_": 1})
    assert (r["outcome"], r["wrong_parts"], r["verdict"]) == ("right", [], "Found")
    assert (r["metric"], r["printed_page"]) == ("energy consumed", "7")


@pytest.mark.parametrize("claim,parts,verdict", [
    ({"value": "9,999"}, ["number"], "Missed"),
    ({"unit": "kL"}, ["unit"], "Missed"),
    ({"start": "2022-04-01", "end": "2023-03-31"}, ["year"], "Partial"),
    ({"metric": "water withdrawn"}, ["label"], "Partial"),
    ({"boundary": "consolidated"}, ["company or group"], "Partial"),
    ({"company": "Other Limited"}, ["company"], "Partial"),
    ({"value": "9,999", "unit": "kL", "metric": "water withdrawn"}, None, "Missed"),   # nothing in common: missing
])
def test_a_row_with_a_claim_that_shares_a_label_or_the_number_is_wrong_naming_the_part(claim, parts, verdict):
    r = score(row_of(), {"id_": 1, **claim})
    assert r["verdict"] == verdict
    if parts is None:
        assert (r["outcome"], r["wrong_parts"], r["claim"]) == ("missing", [], None)
    else:
        assert (r["outcome"], r["wrong_parts"], r["claim"]) == ("wrong", parts, 1)   # a wrong-unit claim is not missing


def test_a_page_with_no_claim_is_missing_not_wrong():
    r = score(row_of(page=1), {"id_": 1, "page": 2})
    assert (r["outcome"], r["wrong_parts"], r["reason"], r["claim"]) == ("missing", [], "page has no current claim", None)
    assert score(row_of())["outcome"] == "missing"


def test_the_wrong_claim_is_chosen_by_key_words_then_fewest_wrong_parts_then_lowest_id():
    only_number = {"id_": 1, "metric": "water withdrawn", "unit": "kL"}                       # unit, label
    words_three = {"id_": 2, "value": "9", "unit": "kL", "start": "2022-04-01", "end": "2023-03-31"}  # number, unit, year
    words_two = {"id_": 3, "value": "8", "unit": "kL"}                                          # number, unit
    twin = {**words_two, "id_": 4}
    r = score(row_of(), only_number, words_three)
    assert (r["claim"], r["wrong_parts"]) == (2, ["number", "unit", "year"])            # key words before fewer parts
    for order in ((only_number, words_three, words_two, twin), (twin, words_two, words_three, only_number)):
        r = score(row_of(), *order)
        assert (r["claim"], r["wrong_parts"], r["outcome"]) == (3, ["number", "unit"], "wrong")   # fewest, then lowest id


# AC 6, AC 4 groups
def test_a_row_without_a_box_reports_null_evidence_and_the_counts_skip_it():
    found = score({**row_of(), "bbox": None}, {"id_": 1})
    assert (found["iou"], found["evidence_found"]) == (None, None)
    boxed = score({**row_of(), "bbox": [10, 10, 50, 50]}, {"id_": 1})
    assert (boxed["iou"], boxed["evidence_found"]) == (1.0, True)
    assert score({**row_of(), "bbox": [10, 10, 50, 50]}, {"id_": 1, "page": 2})["evidence_found"] is False
    s = g2.summarise([found, {**boxed, "id": "x"}])
    assert (s["evidence_found_among_found"], s["evidence_found_among_partial"]) == ("1/1 (100.0%)", "0/0")
    none = g2.summarise([found])
    assert none["evidence_found_among_found"] == "0/0" == none["evidence_found_among_partial"]


def test_groups_count_outcomes_and_wrong_parts():
    rows = [score(row_of(), {"id_": 1}), score(row_of(), {"id_": 1, "unit": "kL"}),
            score(row_of(), {"id_": 1, "metric": "water"}), score(row_of(page=3), {"id_": 1})]
    s = g2.summarise(rows)
    assert s["outcomes"] == {"right": 1, "wrong": 2, "missing": 1}
    assert s["wrong_parts"] == {"unit": 1, "label": 1}


def test_a_document_without_any_current_claim_is_refused_by_name(ws, gct, make_file, tmp_path):
    empty = make_pdf([text_page(["No figures on this page."])])
    build(gct, make_file, docs=(("a.pdf", A, "Acme Limited"), ("b.pdf", B, "Mahi Limited"), ("c.pdf", empty, "Acme Limited")))
    docs = [*DOCS, {"doc": "c.pdf", "sha256": hashlib.sha256(empty).hexdigest(), "company": "Acme Limited",
                    "document_type": "BRSR"}]
    rows = {"text": [gold_row("acme-text-01", "a.pdf", 1, "4,560", "MWh", "energy consumed")]}
    r = gct("measure", "g2", "--gold", write_gold(tmp_path / "gold", docs, rows), "--json")
    assert r.code == 4 and "c.pdf" in r.data["cause"] and "no current claim" in r.data["cause"] and no_report(ws)


# AC 3
HASH ="0123456789abcdef0123456789abcdef01234567"


def committed_repo(path, files):
    path.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text, encoding="utf-8")
    for argv in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                                                 "commit", "-qm", "c"]):
        subprocess.run(["git", *argv], cwd=path, check=True, capture_output=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, check=True, capture_output=True, text=True).stdout.strip()


def test_own_checkout_gives_its_head_with_source_git(tmp_path, monkeypatch):
    scrub_git_env(monkeypatch)
    head = committed_repo(tmp_path / "repo", {"gct/__init__.py": "", "gct/_commit.txt": "$Format:%H$\n"})
    assert g2._gct_commit(tmp_path / "repo" / "gct") == (head, "git")
    (tmp_path / "repo" / "gct" / "__init__.py").write_text("x")
    assert g2._gct_commit(tmp_path / "repo" / "gct") == (head + "-dirty", "git")


def test_a_copy_inside_another_repository_does_not_report_that_repositorys_head(tmp_path, monkeypatch):
    scrub_git_env(monkeypatch)
    committed_repo(tmp_path / "other", {"README": "r", "vendor/gct/__init__.py": "", "vendor/gct/_commit.txt": "$Format:%H$"})
    assert g2._gct_commit(tmp_path / "other" / "vendor" / "gct") == ("unknown", "none")
    (tmp_path / "other" / "vendor" / "gct" / "_commit.txt").write_text(HASH + "\n")
    assert g2._gct_commit(tmp_path / "other" / "vendor" / "gct") == (HASH, "export")


@pytest.mark.parametrize("text,expected", [
    (HASH, (HASH, "export")), (HASH + "\n", (HASH, "export")),
    ("$Format:%H$\n", ("unknown", "none")), (HASH[:39], ("unknown", "none")), (HASH + "0", ("unknown", "none")),
    ("g" * 40, ("unknown", "none")), ("", ("unknown", "none"))])
def test_an_export_names_its_commit_only_from_forty_hex_characters(tmp_path, monkeypatch, text, expected):
    scrub_git_env(monkeypatch)
    (tmp_path / "gct").mkdir()
    (tmp_path / "gct" / "_commit.txt").write_text(text, encoding="utf-8")
    assert g2._gct_commit(tmp_path / "gct") == expected
    assert g2._gct_commit(tmp_path / "nowhere" / "gct") == ("unknown", "none")  # no folder, no file


def test_the_report_names_the_gct_version_and_where_its_commit_came_from(ws, gct, scored):
    r = gct("measure", "g2", "--gold", scored, "--seed", 1)
    first = r.out.splitlines()[0]
    assert re.fullmatch(rf"published version 1, gct {re.escape(gct_version)} commit ([0-9a-f]{{40}}(-dirty)?|unknown)"
                        r" \((git|export|none)\), scorer version 4", first)
    assert g2.SCORER_VERSION == "4"
    data = gct("measure", "g2", "--gold", scored, "--seed", 1, "--json").data
    assert list(data)[:5] == ["published_version", "gct_commit", "scorer_version", "gct_version", "gct_commit_source"]
    assert data["gct_version"] == gct_version and data["gct_commit_source"] in ("git", "export", "none")


def test_a_git_archive_export_names_the_commit_it_was_cut_from(ws, gct, scored, tmp_path, monkeypatch):
    """The real thing: git archive HEAD into a folder with no .git, run the marker from that copy."""
    root = Path(g2.__file__).resolve().parents[2]
    scrub_git_env(monkeypatch)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    if not (root / ".git").exists() or not head:
        pytest.skip("not a git checkout")
    export = tmp_path / "export"
    export.mkdir()
    tar = subprocess.run(["git", "archive", "HEAD"], cwd=root, capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(export)], input=tar, check=True)
    run = subprocess.run(
        [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); from gct import cli; sys.exit(cli.main(sys.argv[2:]))",
         str(export), "measure", "g2", "--gold", str(scored), "--seed", "1"],
        cwd=tmp_path, capture_output=True, text=True, env={**os.environ, "GCT_WORKSPACE": str(ws)})
    assert run.returncode == 0, run.stderr
    first = run.stdout.splitlines()[0]
    print("EXPORT PROOF:", first)
    assert f"commit {head} (export)" in first


def test_a_commit_file_beside_the_package_is_committed_and_exported(tmp_path):
    root = Path(g2.__file__).resolve().parents[2]
    assert (root / "gct" / "_commit.txt").read_text().strip() == "$Format:%H$"
    assert "gct/_commit.txt export-subst" in (root / ".gitattributes").read_text().splitlines()
    assert '"_commit.txt"' in (root / "pyproject.toml").read_text()


# AC 2. The seeded sheet has 13 rows; 3 are Found with every dependent field machine-inferred, and 2 more are
# Found with a hand-resolved period or boundary (review-assisted, not counted in an automatic run).
RIGHT, ROWS, NOT_COUNTED = 3, 13, 2


def with_mark(gold, mark):
    """The sheet with another pass_mark (MANIFEST.json is not hashed by itself); NO_MARK removes the key."""
    path = gold / "MANIFEST.json"
    manifest = json.loads(path.read_text())
    manifest.pop("pass_mark", None)
    if mark is not NO_MARK:
        manifest["pass_mark"] = mark
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return gold


def result_of(gct, gold):
    r = gct("measure", "g2", "--gold", gold, "--seed", 1, "--json")
    assert r.code == 0, r.out
    return r.data


def test_result_is_at_or_above_the_pass_mark_before_adjudication(ws, gct, scored):
    data = result_of(gct, with_mark(scored, RIGHT))
    assert data["result"] == {
        "right": RIGHT, "rows": ROWS, "pass_mark": RIGHT, "found_not_counted": NOT_COUNTED,
        "verdict": "at or above the pass mark, before adjudication",
        "line": "Right 3 of 13 rows (2 more Found rows are review-assisted and not counted). Pass mark: at least 3."
                " At or above the pass mark, before adjudication."}
    out = gct("measure", "g2", "--gold", scored, "--seed", 1).out
    assert data["result"]["line"] in out


def test_result_is_below_the_pass_mark(ws, gct, scored):
    data = result_of(gct, with_mark(scored, RIGHT + 1))
    assert data["result"]["verdict"] == "below the pass mark"
    assert data["result"]["line"].endswith("Pass mark: at least 4. Below the pass mark.")


@pytest.mark.parametrize("mark", [None, NO_MARK])
def test_a_sheet_without_a_pass_mark_is_not_judged(ws, gct, scored, mark):
    data = result_of(gct, with_mark(scored, mark))
    assert data["result"]["pass_mark"] is None and data["result"]["verdict"] == "no pass mark"
    assert data["result"]["line"].endswith("Pass mark: not set; this run is not judged.")


@pytest.mark.parametrize("mark", [0, ROWS + 1, -1, "3", 2.5, True, False, [3]])
def test_a_pass_mark_that_is_not_an_integer_from_1_to_the_row_count_is_refused(ws, gct, scored, mark):
    r = gct("measure", "g2", "--gold", with_mark(scored, mark), "--json")
    assert r.code == 4 and "pass_mark" in r.data["cause"] and no_report(ws)


def test_a_sheet_with_no_rows_and_no_mark_is_never_at_or_above(ws, gct, make_file, tmp_path):
    build(gct, make_file)
    data = result_of(gct, write_gold(tmp_path / "gold", DOCS, {}))
    assert (data["result"]["right"], data["result"]["rows"], data["result"]["verdict"]) == (0, 0, "no pass mark")
    assert "at or above" not in data["result"]["line"].lower()
    assert gct("measure", "g2", "--gold", tmp_path / "gold", "--json").data["result"]["verdict"] == "no pass mark"
    refused = gct("measure", "g2", "--gold", with_mark(tmp_path / "gold", 1), "--json")
    assert refused.code == 4 and "pass_mark" in refused.data["cause"]


def test_groups_carry_no_verdict_and_the_report_has_no_headline_or_target_and_never_says_passed(ws, gct, scored):
    r = gct("measure", "g2", "--gold", with_mark(scored, RIGHT), "--seed", 1)
    report = json.loads(next(ws.parent.glob("g2-report-*.json")).read_text())
    for name in ("types", "document_types", "documents", "aggregate"):
        assert all("verdict" not in g and "re_adjudicate" in g for g in report[name]), name
    assert "headline" not in report and "target" not in report and "TARGET" not in vars(g2)
    text = r.out + json.dumps(report)
    assert "passed" not in text.lower() and "PASS" not in text


def test_the_sheet_is_named_by_its_manifest_sha256(ws, gct, scored):
    data = result_of(gct, with_mark(scored, RIGHT))
    sha = hashlib.sha256((scored / "MANIFEST.json").read_bytes()).hexdigest()
    assert data["gold"]["manifest_sha256"] == sha and "commit" in data["gold"]
    out = gct("measure", "g2", "--gold", scored, "--seed", 1).out
    assert f"Sheet test-gold, manifest {sha[:12]}" in out and "Gold test-gold commit" not in out


# Story M1-3.11 AC 3: another spelling of the same unit is the same unit.
@pytest.mark.parametrize("claim,gold", [
    ("t CO2e", "tCO2e"), ("Metric tonnes of CO2", "tCO2"), ("Kilolitres", "kL"),
    ("Rs. crores", "₹ crore"), ("metric tonnes", "tonnes"),
])
def test_equal_units_pass(claim, gold):
    assert g2.unit_match(claim, gold) is True


# AC 2: different stays different (the table is "same unit", never "same substance" or a conversion).
@pytest.mark.parametrize("claim,gold", [
    ("tCO2", "tCO2e"), ("tCO2e", "tCO2"), ("kg", "tonnes"), ("₹ crore", "₹ lakh"), ("₹ crore", "INR"),
    ("GJ - Giga Joules", "GJ"), ("Metric tonnes of CO2 equivalent", "tCO2"), ("widgets", "gadgets"),
])
def test_different_units_fail(claim, gold):
    assert g2.unit_match(claim, gold) is False


def test_a_unit_outside_the_table_passes_only_as_an_equal_string():
    assert g2.unit_match("GJ - Giga Joules", "gj - giga joules") is True
    assert g2.unit_via_table("GJ - Giga Joules", "gj - giga joules") is False


# AC 1: unit_via_table is true only when the table, not unit_key, made the pair equal.
def test_unit_via_table_is_false_for_a_pair_that_is_equal_as_strings():
    assert g2.unit_via_table("tCO2e", "t CO2e") is False   # unit_key already joins these
    assert g2.unit_via_table("kL", "kL") is False
    assert g2.unit_via_table("Rs. crores", "₹ crore") is True
    assert g2.unit_via_table("tCO2", "tCO2e") is False


# AC 4
def test_a_claim_with_no_unit_fails_a_kilolitre_row_but_passes_a_count_row():
    assert g2.is_measure("kilolitres") is True
    assert g2.unit_match(None, "kilolitres") is False
    assert g2.unit_match(None, "employees") is True


def test_a_table_unit_the_extractor_lacks_gets_the_ceiling_reason():
    assert "kilolitres" not in g2.EXTRACTOR_UNITS
    assert "unit not in the extractor's vocabulary" in g2.ceiling(row_of(unit="kilolitres"))


# AC 5
def test_the_row_says_when_the_table_made_the_unit_equal():
    via = score(row_of(unit="₹ crore"), {"id_": 1, "unit": "Rs. crores"})
    plain = score(row_of(unit="MWh"), {"id_": 1, "unit": "MWh"})
    none = score(row_of(), {"id_": 1, "page": 2})
    assert via["unit_via_table"] is True and plain["unit_via_table"] is False and none["unit_via_table"] is None


def test_the_report_names_the_unit_table_version_after_the_commit_source(ws, gct, scored):
    from gct.stages import match
    data = gct("measure", "g2", "--gold", scored, "--seed", 1, "--json").data
    assert list(data)[:6][-1] == "unit_table_version" and data["unit_table_version"] == match.UNITS_VERSION
    assert g2.SCORER_VERSION == "4"
    assert all("unit_via_table" in r for r in data["rows"])
