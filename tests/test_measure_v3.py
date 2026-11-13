"""Story M1-3.10: key-word labels, the pass mark from the sheet, the GCT version, right/wrong/missing."""
import pytest

from gct.measure import g2
from gct.workspace.layout import GctError

from test_measure import DOCS, build, gold_row, write_gold  # noqa: F401  (conftest fixtures come with the session)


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
