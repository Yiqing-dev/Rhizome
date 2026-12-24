# SPDX-License-Identifier: Apache-2.0
"""Small PDF files made by hand: text at chosen places, sizes and weights, a page without text, a locked
file. No library needed, nothing taken from a real paper."""

from __future__ import annotations

FONTS = {"R": "Helvetica", "B": "Helvetica-Bold", "I": "Times-Italic"}


def build(pages: list[list[tuple]], locked: bool = False) -> bytes:
    """``pages``: lists of (x, y, size, font, text), y from the bottom; an empty list is a page with a picture only."""
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    objs += [f"<< /Type /Font /Subtype /Type1 /BaseFont /{n} /Encoding /WinAnsiEncoding >>".encode() for n in FONTS.values()]
    fonts = " ".join(f"/{k} {3 + i} 0 R" for i, k in enumerate(FONTS))
    kids = []
    for items in pages:
        text = "\n".join("BT /{} {} Tf 1 0 0 1 {} {} Tm ({}) Tj ET".format(
            f, size, x, y, t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")) for x, y, size, f, t in items)
        stream = (text or "0.5 g 100 100 300 400 re f").encode("cp1252")
        objs.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << {fonts} >> >> /Contents {len(objs)} 0 R >>".encode())
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()
    trailer = f"/Size {len(objs) + 1} /Root 1 0 R"
    if locked:  # the password that would fit these values is not the empty one
        trailer += f" /ID [<{'00' * 16}> <{'00' * 16}>] /Encrypt << /Filter /Standard /V 1 /R 2 /Length 40 /P -4 /O <{'ab' * 32}> /U <{'cd' * 32}> >>"
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, o)
    at = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + f"trailer << {trailer} >>\nstartxref\n{at}\n%%EOF\n".encode()


def column(lines: list[str], x: float = 60, y: float = 700, size: float = 10, font: str = "R", lead: float = 12) -> list[tuple]:
    return [(x, y - i * lead, size, font, t) for i, t in enumerate(lines)]


def table(rows: list[list[str]], y: float, xs: tuple = (60, 220, 380), size: float = 9) -> list[tuple]:
    return [(x, y - i * 13, size, "R", c) for i, row in enumerate(rows) for x, c in zip(xs, row)]


BODY = ["Tissue was collected at dawn and the nuclei were released with a dounce homogenizer,",
        "filtered twice and counted. The remaining text of this part describes ordinary steps",
        "at some length so that it reads like a paper and fills the page with even lines."]


def paper(note: str = "") -> bytes:
    """Three pages and a scan: a title, sections, a caption, a table that goes on over the page."""
    head = [(60, 760, 8, "R", "Journal of Invented Results")]
    foot = lambda n: [(300, 30, 8, "R", str(n))]  # noqa: E731
    rows = [[f"donor {i}", f"{20 + i} years", f"{1000 + 7 * i} nuclei"] for i in range(1, 41)]
    rows[33][0] = "donor quokkaside"
    names = ["Donor", "Age", "Yield"]
    return build([
        head + [(60, 725, 18, "B", "Invented nuclei of the retina")] + [(60, 690, 12, "B", "1. Methods")] + column(
            BODY + ["The buffer contained numbatine, which kept the nuclei from clump-", "ing. " + note], y=672)
        + [(60, 560, 12, "B", "2. Results")] + column([*BODY, "Pseudotime gives an order and never a rate, as the bilbyform control shows,"], y=542) + foot(1),
        head + column(["because no time was measured. " + BODY[0], BODY[1], BODY[2]], y=720)
        + column(["Figure 2. Nuclei per donor in the echidnal layer.", "Bars show the mean of three counts."], y=560, size=8, lead=10)
        + column(["Table 1. Donors and what they gave."], y=470, size=9) + table([names, *rows[:28]], y=450) + foot(2),
        head + table([names, *rows[28:]], y=720) + [(60, 520, 12, "B", "3. Discussion")] + column(BODY, y=500) + foot(3),
        [],
    ])
