# -*- coding: utf-8 -*-
"""A legend PDF of a layer's default style, to go with a GeoPDF.

In a PDF the reader only sees the drawing, so what each colour and hatching
means is given here. It shows the default style the plugin applies (the
publisher's, where one is published): once the layers are exported the
user may restyle them, so the colours are written out too, to tell what was
changed.

rows: [{"swatch": {"outline": "#rrggbb", "hatch": "#rrggbb" or None,
"angle": degrees, "fill": "#rrggbb" or None}, "name": str,
"description": str, "style": str}]
"""

A4_MM = (210.0, 297.0)
MARGIN_MM = 15.0
ROW_MM = 9.0
SWATCH_MM = (12.0, 6.0)
COLUMNS_MM = (16.0, 50.0, 62.0)  # name, description, style: start after
# the swatch, as widths


def _mm(value, dpi):
    return value / 25.4 * dpi


def write(path, title, subtitle, rows, footer_lines):
    """Write the legend to ``path`` (A4 portrait, as many pages as the rows
    need)."""
    from qgis.PyQt.QtCore import QMarginsF, QPointF, QRectF, Qt
    from qgis.PyQt.QtGui import (
        QBrush,
        QColor,
        QFont,
        QPageLayout,
        QPageSize,
        QPainter,
        QPdfWriter,
        QPen,
    )

    writer = QPdfWriter(path)
    writer.setResolution(300)
    writer.setPageLayout(
        QPageLayout(
            QPageSize(QPageSize.PageSizeId.A4),
            QPageLayout.Orientation.Portrait,
            QMarginsF(0, 0, 0, 0),
        )
    )
    writer.setTitle(title)
    dpi = writer.resolution()
    painter = QPainter(writer)
    try:
        width = _mm(A4_MM[0] - 2 * MARGIN_MM, dpi)
        left = _mm(MARGIN_MM, dpi)
        bottom = _mm(A4_MM[1] - MARGIN_MM, dpi)
        title_font = QFont("Sans Serif")
        title_font.setPointSizeF(13)
        title_font.setBold(True)
        text_font = QFont("Sans Serif")
        text_font.setPointSizeF(8.5)
        small_font = QFont("Sans Serif")
        small_font.setPointSizeF(7.5)
        row_h = _mm(ROW_MM, dpi)
        swatch_w, swatch_h = (_mm(v, dpi) for v in SWATCH_MM)
        name_x = left + swatch_w + _mm(4, dpi)
        description_x = name_x + _mm(COLUMNS_MM[1] - 8, dpi)
        style_x = description_x + _mm(COLUMNS_MM[1], dpi)
        style_w = left + width - style_x

        def header():
            y = _mm(MARGIN_MM, dpi)
            painter.setFont(title_font)
            painter.setPen(QColor("#000000"))
            painter.drawText(
                QRectF(left, y, width, _mm(8, dpi)),
                int(
                    Qt.AlignmentFlag.AlignLeft
                    | Qt.AlignmentFlag.AlignVCenter
                ),
                title,
            )
            y += _mm(9, dpi)
            painter.setFont(small_font)
            painter.drawText(
                QRectF(left, y, width, _mm(10, dpi)),
                int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
                subtitle,
            )
            y += _mm(12, dpi)
            painter.setFont(text_font)
            pen = QPen(QColor("#666666"))
            pen.setWidthF(_mm(0.2, dpi))
            painter.setPen(pen)
            painter.drawLine(QPointF(left, y), QPointF(left + width, y))
            return y + _mm(2, dpi)

        def swatch(rect, spec):
            painter.save()
            painter.setClipRect(rect)
            if spec.get("fill"):
                color = QColor(spec["fill"])
                color.setAlphaF(spec.get("fill_opacity", 1.0))
                painter.fillRect(rect, color)
            if spec.get("hatch"):
                pen = QPen(QColor(spec["hatch"]))
                pen.setWidthF(_mm(spec.get("hatch_mm", 0.15), dpi))
                painter.setPen(pen)
                painter.translate(rect.center())
                painter.rotate(-float(spec.get("angle", 45.0)))
                step = _mm(1.5, dpi)
                reach = rect.width() + rect.height()
                offset = -reach
                while offset < reach:
                    painter.drawLine(
                        QPointF(-reach, offset), QPointF(reach, offset)
                    )
                    offset += step
            painter.restore()
            pen = QPen(QColor(spec.get("outline") or "#000000"))
            pen.setWidthF(_mm(spec.get("outline_mm", 0.2), dpi))
            painter.setPen(pen)
            painter.setBrush(QBrush())
            painter.drawRect(rect)

        wrap = int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap)
        columns = (
            (name_x, description_x - name_x - _mm(2, dpi), text_font, "name"),
            (
                description_x,
                style_x - description_x - _mm(2, dpi),
                text_font,
                "description",
            ),
            (style_x, style_w, small_font, "style"),
        )

        def needed(row):
            """The row's height: the tallest wrapped text, at least
            ROW_MM."""
            tallest = 0.0
            for x, w, font, key in columns:
                painter.setFont(font)
                tallest = max(tallest, painter.boundingRect(
                    QRectF(x, 0, w, 10 * row_h), wrap, row[key]
                ).height())
            return max(row_h, tallest + _mm(2.5, dpi))

        y = header()
        for row in rows:
            height = needed(row)
            if y + height > bottom - _mm(14, dpi):
                writer.newPage()
                y = header()
            rect = QRectF(
                left, y + (height - swatch_h) / 2, swatch_w, swatch_h
            )
            swatch(rect, row["swatch"])
            painter.setPen(QColor("#000000"))
            painter.setFont(text_font)
            flags = int(
                Qt.AlignmentFlag.AlignLeft
                | Qt.AlignmentFlag.AlignVCenter
                | Qt.TextFlag.TextWordWrap
            )
            for x, w, font, key in columns:
                painter.setFont(font)
                painter.drawText(QRectF(x, y, w, height), flags, row[key])
            y += height
        painter.setFont(small_font)
        painter.setPen(QColor("#333333"))
        footer = "\n".join(footer_lines)
        painter.drawText(
            QRectF(left, bottom - _mm(12, dpi), width, _mm(12, dpi)),
            int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
            footer,
        )
    finally:
        painter.end()
