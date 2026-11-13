import json
import pytest

from conftest import grid, make_pdf
from gct.stages import extract


def test_r1_currency_and_extended_units_recognition():
    """R-1: Currency units and extended units vocabulary recognized."""
    # Currency units
    for u in ("INR", "₹", "Rs", "Rs.", "crore", "crores", "lakh", "lakhs", "INR crore", "₹ crore", "Rs crore"):
        assert extract._unit(u) is not None, f"Failed to recognise currency unit: {u}"
        assert extract._unit(u.lower()) is not None

    # Extended units
    for u in ("year", "years", "hours/week", "hours per week", "GJ", "TJ", "million", "billion", "nos", "nos."):
        assert extract._unit(u) is not None, f"Failed to recognise extended unit: {u}"

    # Rejection of unlisted / invalid units
    assert extract._unit("arbitrary_unknown_unit") is None
    assert extract._unit("footbars") is None


def test_r1_extract_unit_from_parentheticals():
    """R-1: Currency and extended units parsed from parenthetical headers."""
    assert extract._extract_unit("Revenue (INR crore)") == "INR crore"
    assert extract._extract_unit("Total spend (₹ in crore)") == "₹ crore"
    assert extract._extract_unit("Capital expenditure (Rs. in Lakhs)") == "Rs. Lakhs"
    assert extract._extract_unit("Working hours (hours/week)") == "hours/week"
    assert extract._extract_unit("Tenure (years)") == "years"
    assert extract._extract_unit("Energy (GJ)") == "GJ"
    assert extract._extract_unit("Market based (standalone)") is None


def test_r2_and_r4_column_header_joins_metric_text():
    """R-2, R-4: Table column headers join row labels in metric_text."""
    # Table where column 1 is Scope 1 emissions, row 1 is Passenger Vehicles
    reading = {
        "height": 792, "width": 612, "words": [],
        "tables": [{
            "bbox": [50, 100, 450, 250],
            "rows": [
                ["Segment", "Scope 1 emissions (tCO2e)", "Scope 2 emissions (tCO2e)"],
                ["Passenger Vehicles", "1,234", "567"],
                ["Commercial Vehicles", "2,345", "678"],
            ],
            "cells": [
                [[50, 100, 150, 130], [150, 100, 300, 130], [300, 100, 450, 130]],
                [[50, 130, 150, 160], [150, 130, 300, 160], [300, 130, 450, 160]],
                [[50, 160, 150, 190], [150, 160, 300, 190], [300, 160, 450, 190]],
            ]
        }]
    }
    claims = list(extract.rules(reading))
    claims_by_loc = {c["locator"]: c for c in claims}

    # Passenger Vehicles + Scope 1 emissions
    c1 = claims_by_loc["t0r1c1"]
    assert c1["value_text"] == "1,234"
    assert c1["value"] == 1234.0
    assert c1["unit_text"] == "tCO2e"
    assert "Passenger Vehicles" in c1["metric_text"]
    assert "Scope 1 emissions" in c1["metric_text"]

    # Commercial Vehicles + Scope 2 emissions
    c2 = claims_by_loc["t0r2c2"]
    assert c2["value_text"] == "678"
    assert c2["value"] == 678.0
    assert c2["unit_text"] == "tCO2e"
    assert "Commercial Vehicles" in c2["metric_text"]
    assert "Scope 2 emissions" in c2["metric_text"]


def test_r3_header_only_currency_units_attached_to_claim():
    """R-3: Printed units in column headers are attached to claims."""
    reading = {
        "height": 792, "width": 612, "words": [],
        "tables": [{
            "bbox": [50, 100, 450, 200],
            "rows": [
                ["Category", "FY24 (₹ in crore)", "FY23 (₹ in crore)"],
                ["R&D expenditure", "450", "380"],
            ],
            "cells": [
                [[50, 100, 150, 130], [150, 100, 300, 130], [300, 100, 450, 130]],
                [[50, 130, 150, 160], [150, 130, 300, 160], [300, 130, 450, 160]],
            ]
        }]
    }
    claims = list(extract.rules(reading))
    claims_by_loc = {c["locator"]: c for c in claims}

    c = claims_by_loc["t0r1c1"]
    assert c["value_text"] == "450"
    assert c["value"] == 450.0
    assert c["unit_text"] == "₹ crore"
    assert c["period_label"] == "FY24"
    assert "R&D expenditure" in c["metric_text"]


def test_table_title_band_unit_and_metric_propagation():
    """Table title band above table provides default unit and metric context."""
    words = [
        {"text": "Table", "x0": 50, "top": 50, "x1": 80, "bottom": 65, "dir": "ltr"},
        {"text": "1:", "x0": 82, "top": 50, "x1": 95, "bottom": 65, "dir": "ltr"},
        {"text": "Energy", "x0": 100, "top": 50, "x1": 140, "bottom": 65, "dir": "ltr"},
        {"text": "Consumption", "x0": 145, "top": 50, "x1": 220, "bottom": 65, "dir": "ltr"},
        {"text": "(MWh)", "x0": 225, "top": 50, "x1": 260, "bottom": 65, "dir": "ltr"},
    ]
    reading = {
        "height": 792, "width": 612, "words": words,
        "tables": [{
            "bbox": [50, 80, 450, 180],
            "rows": [
                ["Source", "FY24"],
                ["Grid electricity", "10,500"],
            ],
            "cells": [
                [[50, 80, 200, 110], [200, 80, 450, 110]],
                [[50, 110, 200, 140], [200, 110, 450, 140]],
            ]
        }]
    }
    claims = list(extract.rules(reading))
    assert len(claims) == 1
    c = claims[0]
    assert c["value_text"] == "10,500"
    assert c["value"] == 10500.0
    assert c["unit_text"] == "MWh"
    assert "Grid electricity" in c["metric_text"]
    assert "Energy Consumption" in c["metric_text"]


def test_text_claims_with_prefix_currency():
    """Prefix currency in body text (e.g., ₹ 4,560 or INR 500) extracted properly."""
    words = [
        {"text": "Total", "x0": 50, "top": 100, "x1": 80, "bottom": 115, "dir": "ltr"},
        {"text": "spending", "x0": 85, "top": 100, "x1": 140, "bottom": 115, "dir": "ltr"},
        {"text": "was", "x0": 145, "top": 100, "x1": 165, "bottom": 115, "dir": "ltr"},
        {"text": "INR", "x0": 170, "top": 100, "x1": 190, "bottom": 115, "dir": "ltr"},
        {"text": "500", "x0": 195, "top": 100, "x1": 215, "bottom": 115, "dir": "ltr"},
        {"text": "in", "x0": 220, "top": 100, "x1": 230, "bottom": 115, "dir": "ltr"},
        {"text": "FY24.", "x0": 235, "top": 100, "x1": 265, "bottom": 115, "dir": "ltr"},
    ]
    reading = {
        "height": 792, "width": 612, "words": words, "tables": []
    }
    claims = list(extract.rules(reading))
    assert len(claims) == 1
    c = claims[0]
    assert c["value_text"] == "500"
    assert c["value"] == 500.0
    assert c["unit_text"] == "INR"
    assert c["period_label"] == "FY24"
    assert "Total spending" in c["metric_text"]
    assert c["boxes"] == [[170, 100, 215, 115]]


def test_dated_period_header_never_joins_the_metric_text():
    assert extract._clean_metric_part("As at March 31, 2025") is None
    assert extract._clean_metric_part("Year ended 31 Mar 2024") is None
    assert extract._clean_metric_part("Marine waste") == "Marine waste"


def _label_reading(label_words, rows, cells, extra_cols=None):
    """A one-table page whose row label sits left of the table as loose words (no label cell)."""
    words, x = [], 20.0
    for w in label_words:
        if w == "2":  # a subscript starts inside the box of the word before it, as on the real pages
            x -= 4
        words.append({"text": w, "x0": x, "x1": x + 5 * len(w), "top": 105.0, "bottom": 115.0})
        x += 5 * len(w) + 3
    return {"height": 792, "width": 612, "words": words,
            "tables": [{"bbox": [300, 100, 400, 130], "rows": rows, "cells": cells}]}


def _one(label, row=("43,754",)):
    cells = [[[300.0 + 100 * i, 100.0, 400.0 + 100 * i, 130.0] for i in range(len(row))]]
    return list(extract.rules(_label_reading(label.split(), [list(row)], cells)))[0]


def test_unit_printed_after_row_label_is_the_claims_unit():
    """3.12: the unit words end the label; they move to unit_text and leave metric_text."""
    from gct.stages import match
    c = _one("Total Scope 1 emissions# Metric tonnes of CO 2")
    assert c["unit_text"] == "Metric tonnes of CO 2"
    assert c["metric_text"] == "Total Scope 1 emissions#"
    assert match.unit_of(c["unit_text"], None)[0] == "tco2"
    c = _one("Total Scope 1 emissions tCOe 2")
    assert (c["unit_text"], c["metric_text"]) == ("tCOe 2", "Total Scope 1 emissions")
    assert match.unit_of(c["unit_text"], None)[0] == "tco2e"
    c = _one("Total Scope 2 emissions tCO 2")
    assert (c["unit_text"], c["metric_text"]) == ("tCO 2", "Total Scope 2 emissions")
    assert match.unit_of(c["unit_text"], None)[0] == "tco2"


def test_unit_after_label_in_parallel_columns_block():
    """3.12: the second row-unit site (parallel numeric columns right of the table) behaves the same."""
    words = [{"text": t, "x0": x, "x1": x + 30, "top": 135.0, "bottom": 145.0}
             for t, x in (("Total", 20.0), ("emissions", 55.0), ("tCO", 120.0), ("2", 145.0))]
    words += [{"text": "FY", "x0": 420.0, "x1": 435.0, "top": 85.0, "bottom": 95.0},
              {"text": "25", "x0": 438.0, "x1": 450.0, "top": 85.0, "bottom": 95.0},
              {"text": "77", "x0": 420.0, "x1": 435.0, "top": 135.0, "bottom": 145.0}]
    reading = {"height": 792, "width": 612, "words": words, "tables": [{
        "bbox": [300, 100, 400, 160], "rows": [["h"], ["5"]],
        "cells": [[[300.0, 100.0, 400.0, 130.0]], [[300.0, 130.0, 400.0, 160.0]]]}]}
    par = [c for c in extract.rules(reading) if c["locator"] == "t0r1c1"]
    assert par and par[0]["value_text"] == "77"
    assert par[0]["unit_text"] == "tCO 2"
    assert par[0]["metric_text"] == "Total emissions"


def test_unit_after_label_changes_nothing_else():
    # no known unit at the end: label unchanged, unit stays empty
    c = _one("Number of employees")
    assert c["unit_text"] is None and c["metric_text"] == "Number of employees"
    # a one-letter ending is not tonnes
    for lab in ("Plant T", "Vitamin t"):  # _row_label already drops a lone unit word, so test the helper
        assert extract._split_trailing_unit(lab) == (lab, None)
    # the tail of a parenthesis cut across lines ("(GJ/ ₹)") is not a unit: the label keeps it whole
    lab = "Energy intensity per rupee (GJ/ ₹)"
    assert extract._split_trailing_unit(lab) == (lab, None)
    assert extract._split_trailing_unit("Waste in tonnes") == ("Waste", "in tonnes")
    # the label is only the unit: left whole, unit empty
    c = _one("tCO 2")
    assert c["unit_text"] is None and c["metric_text"] == "tCO 2"
    # a unit that already came from the parentheses wins and the label is untouched
    c = _one("Heat (GJ) Metric tonnes of CO 2")
    assert c["unit_text"] == "GJ" and c["metric_text"] == "Heat (GJ) Metric tonnes of CO 2"


def test_unit_after_label_yields_to_existing_sources():
    # figure suffix and unit column keep their unit; the label's tail stays in the label
    cells = [[[300.0, 100.0, 400.0, 130.0], [400.0, 100.0, 500.0, 130.0]]]
    reading = _label_reading("Waste Metric tonnes of CO 2".split(), [["12", "kg"]], cells)
    reading["tables"][0]["bbox"] = [300, 100, 500, 130]
    out = {c["locator"]: c for c in extract.rules(reading)}
    c = out["t0r0c0"]
    assert c["unit_text"] == "kg" and c["metric_text"] == "Waste Metric tonnes of CO 2"


def _cell_table(rows, y0=100.0, x0=20.0):
    """A table of text cells (100 wide, 30 tall), no words on the page."""
    cells = [[[x0 + 100 * c, y0 + 30 * r, x0 + 100 * (c + 1), y0 + 30 * (r + 1)] for c in range(len(row))]
             for r, row in enumerate(rows)]
    return {"bbox": [x0, y0, x0 + 100 * len(rows[0]), y0 + 30 * len(rows)], "rows": rows, "cells": cells}


def _cell_claims(*tables):
    return {c["locator"]: c for c in extract.rules({"height": 792, "width": 612, "words": [], "tables": list(tables)})}


def test_cell_label_sub_line_keeps_its_indicator_and_category():
    """3.13 AC 1: indicator cell + category cell make the label; an empty indicator cell carries the one above."""
    out = _cell_claims(_cell_table([
        ["Indicator", "Category", "FY25"],
        ["Falls", "Staff", "3"], ["", "Contractors", "4"],
        ["Burns", "Staff", "0"], ["", "Contractors", "1"], ["", "Visitors", "2"]]))
    assert out["t0r1c2"]["metric_text"].startswith("Falls Staff")
    assert out["t0r2c2"]["metric_text"].startswith("Falls Contractors")
    assert out["t0r3c2"]["metric_text"].startswith("Burns Staff")
    assert out["t0r4c2"]["metric_text"].startswith("Burns Contractors")
    assert out["t0r5c2"]["metric_text"].startswith("Burns Visitors")  # one level deep, the parent stays the indicator
    assert "Falls" not in out["t0r4c2"]["metric_text"]


def test_cell_label_category_is_not_a_claim():
    """3.13 AC 2: the category word is part of the label and is no longer stored as a value."""
    out = _cell_claims(_cell_table([
        ["Indicator", "Category", "FY25"], ["Falls", "Staff", "3"], ["", "Contractors", "4"]]))
    assert not [c for c in out.values() if c["value_text"] in ("Staff", "Contractors", "Falls")]  # nor the indicator
    assert {"t0r1c2", "t0r2c2"} <= set(out)


def test_cell_label_carry_stops_where_the_page_stops_it():
    """3.13 AC 4: a heading row, a row without a category and a new table end the carry."""
    out = _cell_claims(
        _cell_table([["Indicator", "Category", "FY25"],
                     ["Falls", "Staff", "3"], ["Heading", "", ""], ["", "Contractors", "4"],
                     ["Burns", "Staff", "5"], ["", "", "9"], ["", "Visitors", "6"]]),
        _cell_table([["", "Category", "FY25"], ["", "Staff", "7"]], y0=400.0))
    assert out["t0r3c2"]["metric_text"] == "Contractors"  # after a heading row: today's label, no parent
    assert out["t0r6c2"]["metric_text"] == "Visitors"      # after a row without category text
    assert out["t1r1c2"]["metric_text"] == "Staff"         # a parent never crosses a table boundary


def test_cell_label_needs_a_sub_line_table():
    """3.13: a text column is joined into the label only in a table that has sub-lines; a Yes cell stays a value."""
    out = _cell_claims(_cell_table([
        ["Policy", "Answer", "FY25"], ["Water policy", "Yes", "3"], ["Energy policy", "Published widely", "4"]]))
    assert out["t0r1c1"]["value_text"] == "Yes" and out["t0r1c1"]["metric_text"].startswith("Water policy")
    assert out["t0r2c2"]["metric_text"].startswith("Energy policy") and "Published" not in out["t0r2c2"]["metric_text"]


def _word_table(lines, values=None):
    """lines: [(text, x0, x1)] per row, several words on one row allowed; one figure cell per row at x 400 to 470."""
    words, rows, cells = [], [], []
    for i, ws in enumerate(lines):
        for text, x0, x1 in ws:
            words.append({"text": text, "x0": x0, "x1": x1, "top": 105.0 + 30 * i, "bottom": 115.0 + 30 * i})
        rows.append([values[i] if values else str(10 + i)])
        cells.append([[400.0, 100.0 + 30 * i, 470.0, 130.0 + 30 * i]])
    return {"height": 792, "width": 612, "words": words,
            "tables": [{"bbox": [400, 100, 470, 100 + 30 * len(lines)], "rows": rows, "cells": cells}]}


def _labels(reading):
    return {c["locator"]: c["metric_text"] for c in extract.rules(reading)}


def test_word_label_sub_line_under_the_last_word_keeps_the_parent():
    """3.13 AC 3: words sitting under the last word of the row above, which has words left of that column."""
    out = _labels(_word_table([
        [("Total", 20, 45), ("injuries", 48, 90), ("Staff", 150, 180)],
        [("Workers", 150, 178)],
        [("Fatalities", 20, 70), ("Staff", 150, 180)],
        [("Workers", 150, 178)],
        [("Others", 150, 175)]]))
    assert out["t0r1c0"] == "Total injuries Workers"
    assert out["t0r3c0"] == "Fatalities Workers"
    assert out["t0r4c0"] == "Fatalities Others"  # the parent is the row that printed its own indicator
    assert out["t0r0c0"] == "Total injuries Staff"


def test_word_label_parent_survives_a_nil_row_above():
    """3.13: the row above printed Nil (a word in the one cell); its label words still give the parent."""
    out = _labels(_word_table([
        [("No.", 20, 40), ("of", 43, 55), ("fatalities", 58, 100), ("Staff", 150, 180)],
        [("Workers", 150, 178)]], values=["Nil", "1"]))
    assert out["t0r1c0"].startswith("No. of fatalities Workers")  # the rest is the header cell "Nil" joining, as before


def test_word_label_wrong_parent_cases_stay_short():
    """3.13 run 1 read-back: a bullet-only head, a long text above, or a two-line row above gives no parent."""
    out = _labels(_word_table([
        [("(iv)", 20, 40), ("Sent", 50, 70), ("to", 73, 85), ("third-parties", 88, 150)],  # bullet, then long text
        [("-", 50, 55), ("No", 58, 70), ("treatment", 73, 120)],
        [("Share", 20, 45), ("of", 48, 58), ("a.", 100, 108), ("Purchases", 111, 150), ("with", 153, 175), ("related", 178, 215)],
        [("b.", 100, 108), ("Sales", 111, 135)],                                           # tail of four words
        [("4", 20, 30), ("Industrial", 60, 100), ("Businesses", 103, 150)],
        [("Consumer", 60, 100), ("Services", 103, 150)],
        [("Total", 60, 100)]]))
    assert out["t0r1c0"] == "- No treatment"
    assert out["t0r3c0"] == "b. Sales"
    assert out["t0r6c0"] == "Total"


def test_word_label_two_line_row_above_gives_no_parent():
    """3.13 run 1 read-back: words of two lines in the row above ("4 Industrial ... / Consumer Services") are no parent."""
    r = _word_table([
        [("4", 20, 30), ("Industrial", 60, 100), ("Services", 150, 180)],
        [("Total", 150, 178)]])
    r["words"][1]["top"], r["words"][1]["bottom"] = 100.0, 110.0  # "Industrial" printed a line higher
    r["words"][0]["top"], r["words"][0]["bottom"] = 100.0, 110.0
    assert _labels(r)["t0r1c0"] == "Total"


def test_cell_label_bullet_indicator_and_slash_category_are_not_sub_lines():
    """3.13 run 1 read-back: "II." is a bullet, not an indicator; a currency pair is a value, not a category."""
    out = _cell_claims(_cell_table([
        ["Item", "Name", "FY25"],
        ["II.", "Equity share capital", "5"], ["", "Reserves", "6"],
        ["Rate", "USD / INR", "7"], ["", "EUR / INR", "8"]]))
    assert out["t0r1c2"]["metric_text"] == "Equity share capital"
    assert out["t0r2c2"]["metric_text"] == "Reserves"
    assert out["t0r3c1"]["value_text"] == "USD / INR"


def test_word_label_is_unchanged_when_the_sub_line_is_not_one():
    """3.13 AC 3/4: no parent from a row without words left of the column, a wrapped line, or a wider label."""
    out = _labels(_word_table([
        [("Fatalities", 20, 70)],
        [("Workers", 150, 178)],                         # row above has nothing in that column
        [("Total", 20, 45), ("Staff", 150, 180)],
        [("hours", 20, 50), ("Workers", 150, 178)],      # flush-left words: a wrapped line, not a sub-line
        [("Contract", 150, 190), ("labour", 193, 225)],  # wider than the word above it
        [("Staff", 150, 180)]]))
    assert out["t0r1c0"] == "Workers"
    assert out["t0r3c0"] == "hours Workers"
    assert out["t0r4c0"] == "Contract labour"


def test_unit_header_rule():
    """3.14: a unit column is headed unit, units, uom, or ends in the word unit(s)."""
    for h in ("Unit", "units", "UoM", "Please specify unit", "Reporting unit", "Please specify units"):
        assert extract._is_unit_header(h), h
    for h in ("Unit cost", "Units sold", "Business unit name", "Community", "FY25", "", "Parameter"):
        assert not extract._is_unit_header(h), h


def _unit_table(head, rows):
    return _cell_claims(_cell_table([["Parameter", head, "FY25"], *rows]))


def test_unit_column_cell_is_the_unit_as_printed():
    """3.14: the cell under 'Please specify unit' is the unit, known to GCT or not; it is no claim and no label part."""
    out = _unit_table("Please specify unit", [["Total energy", "GJ - Giga Joules", "28,78,986"],
                                             ["Water", "kL", "5"], ["Waste", "-", "7"]])
    assert out["t0r1c2"]["unit_text"] == "GJ - Giga Joules"
    assert out["t0r2c2"]["unit_text"] == "kL"
    assert out["t0r3c2"]["unit_text"] is None  # a dash cell gives no unit
    assert "t0r1c1" not in out and "t0r2c1" not in out
    assert all("unit" not in c["metric_text"].lower() for c in out.values())


def test_unit_column_beats_title_default_and_dash_falls_back():
    reading = {"height": 792, "width": 612, "tables": [_cell_table([["Parameter (in Joules)", "Reporting unit", "FY25"],
                                                                    ["Energy", "GJ - Giga Joules", "9"], ["Heat", "-", "4"]])],
               "words": []}
    out = {c["locator"]: c for c in extract.rules(reading)}
    assert out["t0r1c2"]["unit_text"] == "GJ - Giga Joules"
    assert out["t0r2c2"]["unit_text"] == "in Joules"  # the table's own default still applies


def test_non_unit_headers_still_give_claims():
    """3.14: 'Unit cost' is a measure column, not a unit column; its figures stay claims."""
    out = _unit_table("Unit cost", [["Energy", "12", "9"]])
    assert out["t0r1c1"]["value_text"] == "12" and out["t0r1c2"]["value_text"] == "9"


def test_exact_unit_header_unchanged():
    out = _unit_table("Unit", [["Water", "kL", "5"]])
    assert out["t0r1c2"]["unit_text"] == "kL" and "t0r1c1" not in out


def _wordline(text, y, x=20.0):
    out = []
    for w in text.split():
        out.append({"text": w, "x0": x, "x1": x + 5 * len(w), "top": y, "bottom": y + 10})
        x += 5 * len(w) + 3
    return out


def _stated(tables, heads=()):
    """3.15: a page whose row labels are loose words left of each table. tables: [(top, [(label, figure), ...])];
    heads: [(top, text)] heading lines outside every row band. Returns {label: unit_text}."""
    words, boxes = [], []
    for y0, rows in tables:
        cells = [[[300.0, y0 + 12 * i, 400.0, y0 + 12 * i + 12]] for i in range(len(rows))]
        for i, (label, fig) in enumerate(rows):
            words += _wordline(label, y0 + 12 * i + 1) + [{"text": fig, "x0": 330.0, "x1": 360.0, "top": y0 + 12 * i + 1, "bottom": y0 + 12 * i + 11}]
        boxes.append({"bbox": [300, y0, 400, y0 + 12 * len(rows)], "rows": [[f] for _, f in rows], "cells": cells})
    for y, text in heads:
        words += _wordline(text, y)
    out = {}
    for c in extract.rules({"height": 792, "width": 612, "words": words, "tables": boxes}):
        if c["locator"].startswith("t"):
            label = next(l for _, rows in tables for l, f in rows if c["metric_text"].endswith(l))
            out[label] = c["unit_text"]
    return out


def test_unit_bracketed_on_sibling_rows_reaches_the_rows_without_one():
    """3.15 shape A: Tata p63. One bracket unit on sibling rows is the unit of the rows that print none."""
    out = _stated([(100.0, [("Total electricity consumption (A) (in GJ)", "5,32,976"), ("Total fuel consumption (B)", "7"),
                            ("Total energy consumed (A+B+C)", "5,32,983"),
                            ("Energy intensity per rupee of turnover (GJ/ ₹)", "0.0000026"),
                            ("Waste ratio of the plant", "4"), ("Women (% of staff)", "12"),
                            ("Total fuel consumption (D) (in GJ)", "9")])])
    assert out["Total electricity consumption (A) (in GJ)"] == "GJ"
    assert out["Total fuel consumption (B)"] == "GJ" and out["Total energy consumed (A+B+C)"] == "GJ"
    assert out["Energy intensity per rupee of turnover (GJ/ ₹)"] is None
    assert out["Waste ratio of the plant"] is None
    assert out["Women (% of staff)"] is None


def test_sibling_units_that_differ_give_nothing():
    out = _stated([(100.0, [("Energy (in GJ)", "5"), ("Water (in kilolitres)", "6"), ("Plain row", "7")])])
    assert out["Plain row"] is None and out["Energy (in GJ)"] == "GJ"


def test_sibling_rule_needs_a_unit_and_leaves_an_own_unit_alone():
    assert _stated([(100.0, [("Plain row", "7"), ("Another row", "8")])]) == {"Plain row": None, "Another row": None}
    out = _stated([(100.0, [("Energy (in GJ)", "5"), ("Fuel", "6 kg")])])
    assert out["Fuel"] == "kg"


def test_heading_unit_reaches_rows_below_it_over_two_lines_and_stops_at_the_next_heading():
    """3.15 shape B: Tata p72. The heading wraps; the bracket is on the second line. A second heading changes the unit
    for its table; a heading with no unit between tables ends the carry."""
    out = _stated([(120.0, [("Plastic waste (A)", "1,994"), ("Total (A+B)", "2,000"),
                            ("Waste intensity per rupee of turnover (MT/₹)", "0.00000015")]),
                   (190.0, [("Recycled", "73,673"), ("Total recovered", "78,369")]),
                   (250.0, [("Incineration", "40")]),
                   (310.0, [("Nil row", "9")])],
                  heads=[(99.0, "Total waste generated (in metric"), (109.0, "tonnes)"),
                         (165.0, "For each category of waste recovered (in kilolitres)"),
                         (232.0, "Waste disposed by nature of disposal method (in metric tonnes)"),
                         (290.0, "Something else entirely")])
    assert out["Plastic waste (A)"] == out["Total (A+B)"] == "metric tonnes"
    assert out["Waste intensity per rupee of turnover (MT/₹)"] is None
    assert out["Recycled"] == out["Total recovered"] == "kilolitres"
    assert out["Incineration"] == "metric tonnes"
    assert out["Nil row"] is None


def test_heading_unit_is_not_carried_from_above_another_table_or_far_away():
    out = _stated([(120.0, [("First", "1")]), (200.0, [("Second", "2")])], heads=[(105.0, "Waste (in metric tonnes)")])
    assert out["First"] == "metric tonnes" and out["Second"] is None
    far = _stated([(400.0, [("Row", "1")])], heads=[(105.0, "Waste (in metric tonnes)")])
    assert far["Row"] is None


def test_stated_once_units_yield_to_existing_sources():
    out = _stated([(120.0, [("Waste (in kg)", "5"), ("Other", "6")])], heads=[(105.0, "Waste generated (in metric tonnes)")])
    assert out["Waste (in kg)"] == "kg" and out["Other"] == "metric tonnes"


def test_a_bracket_in_running_text_is_not_a_table_unit():
    """3.15: Mahindra p162 "(Net)" and p167 "(Rs.)" sat in prose or captions above tables of other things."""
    out = _stated([(120.0, [("Options at the price", "44,113")])], heads=[(105.0, "Average price per share (Rs.)")])
    assert out["Options at the price"] is None
    out = _stated([(120.0, [("Deferred tax assets (Net)", "22,869"), ("Other row", "5")])],
                  heads=[(105.0, "Deferred tax Assets / (Liabilities) (Net)")])
    assert out["Other row"] is None  # the first row's own "(Net)" is the existing row-unit rule, not this story's
    out = _stated([(120.0, [("Row", "1")])], heads=[(105.0, "Waste (in metric tonnes) as reported by the plant")])
    assert out["Row"] is None


def test_stated_once_unit_reaches_the_parallel_column_too():
    """3.15: the column right of the table (the earlier-year figure on the Tata pages) takes the same unit as its row."""
    words = _wordline("Energy (in GJ)", 101.0) + _wordline("Fuel (B)", 113.0)
    words += [{"text": "FY", "x0": 420.0, "x1": 435.0, "top": 85.0, "bottom": 95.0}, {"text": "25", "x0": 438.0, "x1": 450.0, "top": 85.0, "bottom": 95.0},
              {"text": "5", "x0": 330.0, "x1": 340.0, "top": 101.0, "bottom": 111.0}, {"text": "6", "x0": 330.0, "x1": 340.0, "top": 113.0, "bottom": 123.0},
              {"text": "77", "x0": 420.0, "x1": 435.0, "top": 101.0, "bottom": 111.0}, {"text": "78", "x0": 420.0, "x1": 435.0, "top": 113.0, "bottom": 123.0}]
    reading = {"height": 792, "width": 612, "words": words, "tables": [{
        "bbox": [300, 100, 400, 124], "rows": [["5"], ["6"]],
        "cells": [[[300.0, 100.0, 400.0, 112.0]], [[300.0, 112.0, 400.0, 124.0]]]}]}
    out = {c["locator"]: c["unit_text"] for c in extract.rules(reading) if c["locator"].startswith("t0")}
    assert out["t0r1c0"] == "GJ" and out["t0r1c1"] == "GJ"


def test_rules_version_is_14():
    assert extract.RULES_VERSION == 14
