"""
Zero-dependency crisp HiDPI vector icons rendered with QPainter.
Avoids QtSvg DLL overhead and inconsistent OS emoji rendering.
"""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


def _make_canvas(size: int, dpr: float = 2.0) -> tuple[QPixmap, QPainter]:
    px = QPixmap(int(size * dpr), int(size * dpr))
    px.setDevicePixelRatio(dpr)
    px.fill(Qt.GlobalColor.transparent)
    painter = QPainter(px)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    return px, painter


def _pen(color: str, width: float = 1.7) -> QPen:
    pen = QPen(QColor(color))
    pen.setWidthF(width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def cloud_upload_pixmap(color: str, size: int = 44) -> QPixmap:
    px, p = _make_canvas(size)
    s = size / 24.0
    p.scale(s, s)
    p.setPen(_pen(color, 1.7))

    cloud = QPainterPath()
    cloud.moveTo(6.5, 17.5)
    cloud.cubicTo(3.8, 17.5, 2.0, 15.6, 2.0, 13.2)
    cloud.cubicTo(2.0, 11.1, 3.5, 9.3, 5.6, 9.0)
    cloud.cubicTo(6.3, 6.0, 9.0, 4.0, 12.2, 4.0)
    cloud.cubicTo(15.9, 4.0, 18.8, 6.8, 19.0, 10.4)
    cloud.cubicTo(20.9, 10.8, 22.2, 12.3, 22.2, 14.1)
    cloud.cubicTo(22.2, 16.1, 20.5, 17.5, 18.5, 17.5)
    p.drawPath(cloud)

    # Up arrow
    p.drawLine(QPointF(12.0, 19.5), QPointF(12.0, 11.8))
    p.drawLine(QPointF(9.0, 14.6), QPointF(12.0, 11.6))
    p.drawLine(QPointF(15.0, 14.6), QPointF(12.0, 11.6))
    p.end()
    return px


def folder_icon(color: str, size: int = 16) -> QIcon:
    px, p = _make_canvas(size)
    p.scale(size / 24.0, size / 24.0)
    p.setPen(_pen(color, 1.9))
    path = QPainterPath()
    path.moveTo(3.0, 7.0)
    path.lineTo(3.0, 18.0)
    path.cubicTo(3.0, 19.1, 3.9, 20.0, 5.0, 20.0)
    path.lineTo(19.0, 20.0)
    path.cubicTo(20.1, 20.0, 21.0, 19.1, 21.0, 18.0)
    path.lineTo(21.0, 9.0)
    path.cubicTo(21.0, 7.9, 20.1, 7.0, 19.0, 7.0)
    path.lineTo(12.0, 7.0)
    path.lineTo(9.8, 4.5)
    path.lineTo(5.0, 4.5)
    path.cubicTo(3.9, 4.5, 3.0, 5.4, 3.0, 6.5)
    path.closeSubpath()
    p.drawPath(path)
    p.end()
    return QIcon(px)


def cube_icon(color: str, size: int = 16) -> QIcon:
    px, p = _make_canvas(size)
    p.scale(size / 24.0, size / 24.0)
    p.setPen(_pen(color, 1.9))

    top = [QPointF(12.0, 3.0), QPointF(20.0, 7.5), QPointF(12.0, 12.0), QPointF(4.0, 7.5)]
    hex_pts = [
        QPointF(12.0, 3.0),
        QPointF(20.0, 7.5),
        QPointF(20.0, 16.5),
        QPointF(12.0, 21.0),
        QPointF(4.0, 16.5),
        QPointF(4.0, 7.5),
    ]
    outline = QPainterPath(hex_pts[0])
    for pt in hex_pts[1:]:
        outline.lineTo(pt)
    outline.closeSubpath()
    p.drawPath(outline)

    p.drawLine(top[3], top[2])
    p.drawLine(top[1], top[2])
    p.drawLine(top[2], QPointF(12.0, 21.0))
    p.end()
    return QIcon(px)


def sun_icon(color: str, size: int = 16) -> QIcon:
    px, p = _make_canvas(size)
    p.scale(size / 24.0, size / 24.0)
    p.setPen(_pen(color, 1.9))
    p.drawEllipse(QRectF(7.5, 7.5, 9.0, 9.0))
    rays = [
        ((12.0, 2.5), (12.0, 4.8)),
        ((12.0, 19.2), (12.0, 21.5)),
        ((2.5, 12.0), (4.8, 12.0)),
        ((19.2, 12.0), (21.5, 12.0)),
        ((5.3, 5.3), (6.9, 6.9)),
        ((17.1, 17.1), (18.7, 18.7)),
        ((18.7, 5.3), (17.1, 6.9)),
        ((6.9, 17.1), (5.3, 18.7)),
    ]
    for a, b in rays:
        p.drawLine(QPointF(*a), QPointF(*b))
    p.end()
    return QIcon(px)


def moon_icon(color: str, size: int = 16) -> QIcon:
    px, p = _make_canvas(size)
    p.scale(size / 24.0, size / 24.0)
    p.setPen(_pen(color, 1.9))
    path = QPainterPath()
    path.moveTo(19.5, 14.5)
    path.cubicTo(18.1, 17.8, 14.7, 20.0, 11.0, 19.8)
    path.cubicTo(6.6, 19.6, 3.2, 15.9, 3.3, 11.5)
    path.cubicTo(3.4, 7.6, 6.2, 4.4, 9.9, 3.7)
    path.cubicTo(8.5, 6.0, 8.6, 9.0, 10.2, 11.3)
    path.cubicTo(12.2, 14.1, 16.0, 15.4, 19.5, 14.5)
    path.closeSubpath()
    p.drawPath(path)
    p.end()
    return QIcon(px)


def globe_icon(color: str, size: int = 15) -> QIcon:
    px, p = _make_canvas(size)
    p.scale(size / 24.0, size / 24.0)
    p.setPen(_pen(color, 1.8))
    p.drawEllipse(QRectF(3.0, 3.0, 18.0, 18.0))
    p.drawEllipse(QRectF(7.8, 3.0, 8.4, 18.0))
    p.drawLine(QPointF(3.5, 12.0), QPointF(20.5, 12.0))
    p.end()
    return QIcon(px)


def draw_chevron_down(painter: QPainter, center: QPointF, color: str, half_w: float = 4.0, half_h: float = 2.2) -> None:
    """Draw a crisp HiDPI downward chevron directly inside a widget paintEvent."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(_pen(color, 1.5))
    painter.drawLine(
        QPointF(center.x() - half_w, center.y() - half_h),
        QPointF(center.x(), center.y() + half_h),
    )
    painter.drawLine(
        QPointF(center.x() + half_w, center.y() - half_h),
        QPointF(center.x(), center.y() + half_h),
    )
    painter.restore()
