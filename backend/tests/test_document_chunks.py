# SPDX-License-Identifier: Apache-2.0
"""PDF, CSV, TSV and Markdown cut into passages with places that can be checked (R08)."""

import pytest

import pdf_files as f
from rhizome.pipeline import chunking, pdf


@pytest.fixture(scope="module")
def paper():
    return pdf.parse(f.paper())


def with_word(parsed, word):
    found = [p for p in parsed.passages if word in p.text]
    assert found, word
    return found


def test_a_pdf_keeps_its_pages_headings_and_labels(paper):
    assert (paper.status, paper.detail) == ("ready", {"pages": 4, "unread_pages": [4]})
    p = with_word(paper, "numbatine")[0]
    assert p.locator == {"heading": ["1. Methods"], "pages": [1, 1]}
    assert "kept the nuclei from clumping." in p.text  # a word broken over two lines is whole again
    over = with_word(paper, "bilbyform")[0]
    assert over.locator == {"heading": ["2. Results"], "pages": [1, 2]}
    assert "as the bilbyform control shows, because no time was measured." in over.text  # goes on over the page
    fig = with_word(paper, "echidnal")
    assert len(fig) == 1 and fig[0].locator["label"] == "Figure 2" and fig[0].locator["pages"] == [2, 2]
    assert fig[0].text == "Figure 2. Nuclei per donor in the echidnal layer. Bars show the mean of three counts."
    assert not any("Journal of Invented" in p.text for p in paper.passages)  # the running head is no text of the paper


def test_a_table_over_two_pages_keeps_its_header_and_rows(paper):
    rows = [p for p in paper.passages if p.locator.get("table")]
    assert all(p.text.startswith("Donor | Age | Yield\n") and p.locator["label"] == "Table 1" for p in rows)
    assert rows[0].locator["rows"][0] == 2 and rows[-1].locator["rows"][1] == 41  # the header is row 1, once
    assert sum(p.text.count("Donor | Age") for p in rows) == len(rows)
    quokka = with_word(paper, "quokkaside")[0]
    n = quokka.text.split("\n").index("donor quokkaside | 54 years | 1238 nuclei")
    assert quokka.locator["rows"][0] + n - 1 == 35 and quokka.locator["pages"][1] == 3


def test_only_printed_labels_become_labels():
    page = f.column(["Figure 3 shows that the count rises with the age of the donor in every", "single sample that was taken."], y=600) \
        + f.column(["Fig. S4 | Counts by age.", "The line is a fit."], y=500, size=8, lead=10)
    out = pdf.parse(f.build([page]))
    assert [p.locator.get("label") for p in out.passages] == [None, "Fig. S4"]


@pytest.mark.parametrize("data, status", [
    (f.build([[], []]), "needs_ocr"), (f.build([f.column(["secret"])], locked=True), "encrypted"), (b"%PDF-1.4\nnothing", "damaged")])
def test_what_cannot_be_read_says_why(data, status):
    out = pdf.parse(data)
    assert out.status == status and not out.passages
    if status == "needs_ocr":
        assert out.detail == {"pages": 2, "unread_pages": [1, 2]}


def test_line_numbers_of_a_manuscript_are_not_text():
    lines = [f"word{i} goes on with the sentence of this manuscript line" for i in range(30)]
    page = [x for i, t in enumerate(lines) for x in ((30, 700 - 20 * i, 10, "R", str(i + 1)), (60, 700 - 20 * i, 10, "R", t))]
    text = " ".join(p.text for p in pdf.parse(f.build([page, page])).passages)
    assert "manuscript line word7 goes on" in text


def test_rows_are_counted_as_in_a_spreadsheet():
    src = "Table S1. Invented markers\n\ngene\tcluster\tnote\n" + "\n".join(
        'AT5\t5\t"two\nlines"' if i == 5 else f"AT{i}\t{i % 7}\tn{i}" for i in range(1, 300)) + "\n"
    out = chunking.delimited(src, tab=True)
    assert out.status == "ready" and out.detail == {"rows": 302, "columns": 3}
    assert all(p.text.startswith("gene\tcluster\tnote\n") and p.locator["heading"] == ["Table S1. Invented markers"] for p in out.passages)
    assert out.passages[0].locator["rows"][0] == 4 and out.passages[-1].locator["rows"][1] == 302
    p = with_word(out, "AT250\t")[0]
    assert p.locator["rows"][0] <= 253 <= p.locator["rows"][1]
    assert [a.locator["rows"][1] + 1 for a in out.passages[:-1]] == [b.locator["rows"][0] for b in out.passages[1:]]  # none twice, none lost


def test_a_wide_table_is_read_in_groups_of_columns():
    src = "gene," + ",".join(f"cell_{i}" for i in range(300)) + "\n" + "\n".join(
        f"G{r}," + ",".join(str(r * i % 9) for i in range(300)) for r in range(60))
    out = chunking.delimited(src)
    assert max(chunking.tokens(p.text) for p in out.passages) <= 1.1 * chunking.TARGET
    p = next(p for p in out.passages if "cell_250" in p.text)
    assert p.text.startswith("gene,") and "\nG" in p.text and p.locator["columns"][0] <= 252 <= p.locator["columns"][1]


@pytest.mark.parametrize("src, first", [("a;b\n1,5;2\n3;4\n", "a;b\n1,5;2\n3;4"), ("only one line", "only one line"), ("", None)])
def test_small_and_odd_tables(src, first):
    out = chunking.delimited(src)
    assert (out.passages[0].text if out.passages else None) == first and (out.status == "ready") == bool(first)


def test_passages_have_the_size_that_embedders_read():
    long = "# One\n\n" + " ".join(
        f"Sentence {i} says something rather ordinary about nuclei." for i in range(300)) + "\n\n## Two\n\n" + "".join(f"第{i}句话，讲的是细胞核。" for i in range(300))
    out = chunking.markdown(long)
    sizes = [chunking.tokens(p.text) for p in out.passages]
    assert max(sizes) <= 1.05 * chunking.TARGET and len(out.passages) > 5
    for a, b in zip(out.passages, out.passages[1:]):  # neighbours share about a tenth
        if a.locator["heading"] == b.locator["heading"]:
            shared = next(n for n in range(len(b.text), 0, -1) if a.text.endswith(b.text[:n]))
            assert 0 < chunking.tokens(b.text[:shared]) <= chunking.OVERLAP
