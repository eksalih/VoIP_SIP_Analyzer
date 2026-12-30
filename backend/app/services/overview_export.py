"""CSV and PDF files of the Overview numbers (beta)."""
import csv
import io
from datetime import datetime


def _cell(value) -> str:
    """Stop spreadsheet programs from running text that starts like a formula (extensions come from SIP)."""
    s = "" if value is None else str(value)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def _talk(seconds) -> str:
    if seconds is None:
        return ""
    s = int(round(seconds))
    return f"{s // 60}m {s % 60}s"


def ext_label(e: dict) -> str:
    return f"{e['name']} ({e['extension']})" if e.get("name") else str(e["extension"])


def _rows(o: dict) -> list[tuple[str, object]]:
    rows = [("Calls", o["total"]), ("Answered", o["answered"]), ("Missed", o["missed"]),
            ("Rejected", o["rejected"]), ("Failed", o["failed"]), ("Cancelled", o.get("cancelled", 0)),
            ("In progress", o["in_progress"])]
    if o["answer_rate"] is not None:
        rows.append(("Answer rate (%)", o["answer_rate"]))
    if o["avg_talk_seconds"] is not None:
        rows.append(("Average talk time", _talk(o["avg_talk_seconds"])))
    if o["recordings"]["count"]:
        rows.append(("Recordings", o["recordings"]["count"]))
    if o.get("after_hours") is not None:
        rows.append(("After hours", o["after_hours"]))
    return rows


def build_csv(o: dict, hours: int, generated: datetime) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Magicalsip overview", f"last {hours} hours", f"generated {generated:%Y-%m-%d %H:%M} UTC"])
    w.writerow([])
    w.writerow(["Metric", "Value"])
    for k, v in _rows(o):
        w.writerow([k, _cell(v)])
    for title, rows, col in (("Busiest extensions", o["busiest_extensions"], "calls"),
                             ("Most missed extensions", o["most_missed_extensions"], "missed")):
        if rows:
            w.writerow([])
            w.writerow([title, col.capitalize()])
            for r in rows:
                w.writerow([_cell(ext_label(r)), r[col]])
    if o["hourly"]:
        w.writerow([])
        w.writerow(["Hour (UTC)", "Total", "Answered", "Missed", "Other"])
        for h in o["hourly"]:
            w.writerow([_cell(h["hour"]), h["total"], h["answered"], h["missed"], h["other"]])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")        # BOM so Excel reads it as UTF-8


def build_pdf(o: dict, hours: int, generated: datetime, scope: str) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    styles = getSampleStyleSheet()
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm, title="Magicalsip overview")

    def table(data, widths=None):
        t = Table(data, colWidths=widths, hAlign="LEFT")
        t.setStyle(TableStyle([
            ("FONTSIZE", (0, 0), (-1, -1), 10),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef1f5")),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c8cdd4")),
            ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
            ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        return t

    story = [Paragraph("Magicalsip overview", styles["Title"]),
             Paragraph(escape(f"{scope} · last {hours} hours · generated {generated:%Y-%m-%d %H:%M} UTC"), styles["Normal"]),
             Spacer(1, 8 * mm)]
    if o["total"] == 0:
        story.append(Paragraph("No calls were seen in this period.", styles["Normal"]))
    else:
        story += [table([["Metric", "Value"]] + [[k, str(v)] for k, v in _rows(o)], [70 * mm, 40 * mm]), Spacer(1, 6 * mm)]
        for title, rows, col in (("Busiest extensions", o["busiest_extensions"], "calls"),
                                 ("Most missed extensions", o["most_missed_extensions"], "missed")):
            if rows:
                story += [Paragraph(title, styles["Heading3"]),
                          table([["Extension", col.capitalize()]] + [[ext_label(r), str(r[col])] for r in rows],
                                [70 * mm, 40 * mm]), Spacer(1, 4 * mm)]
    doc.build(story)
    return out.getvalue()
