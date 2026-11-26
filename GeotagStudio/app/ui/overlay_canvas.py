"""Zoomable, draggable preview surface for post-capture overlays."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from app.services.image_renderer import RenderedFrame


class OverlayCanvas(QWidget):
    """Display the rendered frame and drag either text or map overlay."""

    position_changed = Signal(str, float, float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(460, 340)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._frame: RenderedFrame | None = None
        self._pixmap = QPixmap()
        self._zoom = 1.0
        self._draw_rect = QRectF()
        self._drag_layer = ""
        self._drag_offset = QPointF()

    def set_frame(self, frame: RenderedFrame | None) -> None:
        self._frame = frame
        self._pixmap = QPixmap()
        if frame is not None:
            self._pixmap.loadFromData(frame.preview_bytes())
        self.update()

    def set_zoom(self, value: float) -> None:
        self._zoom = max(0.2, min(3.0, float(value)))
        self.update()

    def fit(self) -> None:
        self._zoom = 1.0
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        _ = event
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#0b1420"))
        if self._pixmap.isNull():
            painter.setPen(QColor("#9aabbd"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Open a photo to begin")
            return
        image_size = self._pixmap.size()
        scaled = image_size.scaled(
            QSize(round(self.width() * self._zoom), round(self.height() * self._zoom)),
            Qt.AspectRatioMode.KeepAspectRatio,
        )
        self._draw_rect = QRectF(
            (self.width() - scaled.width()) / 2,
            (self.height() - scaled.height()) / 2,
            scaled.width(),
            scaled.height(),
        )
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(self._draw_rect.toRect(), self._pixmap)
        if self._frame is not None:
            sx = self._draw_rect.width() / self._frame.image.width
            sy = self._draw_rect.height() / self._frame.image.height
            for rect, color in (
                (self._frame.map_box, QColor("#56b4e9")),
                (self._frame.text_box, QColor("#7ed7a3")),
            ):
                if rect is None:
                    continue
                x0, y0, x1, y1 = rect
                box = QRectF(
                    self._draw_rect.left() + x0 * sx,
                    self._draw_rect.top() + y0 * sy,
                    (x1 - x0) * sx,
                    (y1 - y0) * sy,
                )
                painter.setPen(QPen(color, 1, Qt.PenStyle.DashLine))
                painter.drawRect(box)
        painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt override
        if self._frame is None or event.button() != Qt.MouseButton.LeftButton:
            return
        point = self._to_image_point(event.position())
        if point is None:
            return
        for layer, rect in (("text", self._frame.text_box), ("map", self._frame.map_box)):
            if rect is not None and rect[0] <= point.x() <= rect[2] and rect[1] <= point.y() <= rect[3]:
                self._drag_layer = layer
                self._drag_offset = QPointF(point.x() - rect[0], point.y() - rect[1])
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt override
        if self._frame is None:
            return
        if self._drag_layer:
            point = self._to_image_point(event.position())
            if point is None:
                return
            rect = self._frame.text_box if self._drag_layer == "text" else self._frame.map_box
            if rect is None:
                return
            x = point.x() - self._drag_offset.x()
            y = point.y() - self._drag_offset.y()
            x_fraction = x / max(1, self._frame.image.width - (rect[2] - rect[0]))
            y_fraction = y / max(1, self._frame.image.height - (rect[3] - rect[1]))
            self.position_changed.emit(self._drag_layer, max(0.0, min(1.0, x_fraction)), max(0.0, min(1.0, y_fraction)))
            event.accept()
            return
        point = self._to_image_point(event.position())
        hit = False
        if point is not None:
            for rect in (self._frame.text_box, self._frame.map_box):
                if rect is not None and rect[0] <= point.x() <= rect[2] and rect[1] <= point.y() <= rect[3]:
                    hit = True
                    break
        self.setCursor(Qt.CursorShape.OpenHandCursor if hit else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton and self._drag_layer:
            self._drag_layer = ""
            self.setCursor(Qt.CursorShape.OpenHandCursor)

    def _to_image_point(self, point: QPointF) -> QPointF | None:
        if self._frame is None or self._draw_rect.isEmpty() or not self._draw_rect.contains(point):
            return None
        return QPointF(
            (point.x() - self._draw_rect.left()) * self._frame.image.width / self._draw_rect.width(),
            (point.y() - self._draw_rect.top()) * self._frame.image.height / self._draw_rect.height(),
        )
