"""Story M1-3.10: key-word labels, the pass mark from the sheet, the GCT version, right/wrong/missing."""
import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

import gct as gct_package
from gct.measure import g2
from gct.workspace.layout import GctError

from test_measure import DOCS, NO_MARK, build, gold_row, no_report, scored, scrub_git_env, write_gold  # noqa: F401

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


# AC 3
HASH = "0123456789abcdef0123456789abcdef01234567"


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
                        r" \((git|export|none)\), scorer version \d+", first)
    data = gct("measure", "g2", "--gold", scored, "--seed", 1, "--json").data
    assert list(data)[:5] == ["published_version", "gct_commit", "scorer_version", "gct_version", "gct_commit_source"]
    assert data["gct_version"] == gct_version and data["gct_commit_source"] in ("git", "export", "none")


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
