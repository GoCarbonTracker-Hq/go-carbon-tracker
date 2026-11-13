"""Story M1-3.10: key-word labels, the pass mark from the sheet, the GCT version, right/wrong/missing."""
import hashlib
import json

import pytest

from gct.measure import g2
from gct.workspace.layout import GctError

from test_measure import DOCS, NO_MARK, build, gold_row, no_report, scored, write_gold  # noqa: F401  (scored is a fixture)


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
