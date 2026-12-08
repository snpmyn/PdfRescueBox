from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterable, cast

from PySide6.QtCore import (
    QAbstractItemModel,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QRect,
    QSize,
    Qt,
)
from PySide6.QtGui import (
    QBrush,
    QCloseEvent,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QLinearGradient,
    QPainter,
    QPen,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.pdf_service import (
    CompressResult,
    InvalidPasswordError,
    PdfInfo,
    compress_pdf,
    format_bytes,
    inspect_pdf,
    merge_pdfs,
    pdf_to_images,
    split_pdf,
)
from core.worker import PdfTaskWorker
from ui.theme import AppTheme


class _FileListItemDelegate(QStyledItemDelegate):
    """控制首项上边距、末项下边距与相邻条目间距的列表项代理"""

    def __init__(
            self,
            top_pad: int = 0,
            bottom_pad: int = 0,
            item_gap: int = 6,
            parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._top_pad = top_pad
        self._bottom_pad = bottom_pad
        self._item_gap = item_gap

    def _vertical_offsets(self, index: QModelIndex | QPersistentModelIndex) -> tuple[int, int]:
        row = index.row()
        model = index.model()
        count = model.rowCount() if model else 0
        top_off = self._top_pad if row == 0 else 0
        bottom_off = 0
        if count > 0 and row == count - 1:
            bottom_off = self._bottom_pad
        elif count > 1 and row < count - 1:
            bottom_off = self._item_gap
        return top_off, bottom_off

    def sizeHint(
            self,
            option: QStyleOptionViewItem,
            index: QModelIndex | QPersistentModelIndex,
    ) -> QSize:
        base = super().sizeHint(option, index)
        top_off, bottom_off = self._vertical_offsets(index)
        return QSize(base.width(), max(1, base.height() + top_off + bottom_off))

    def paint(
            self,
            painter: QPainter,
            option: QStyleOptionViewItem,
            index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        top_off, bottom_off = self._vertical_offsets(index)
        visual_rect = option.rect.adjusted(0, top_off, 0, -bottom_off)
        if visual_rect.height() <= 0:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        is_selected = bool(option.state & QStyle.StateFlag.State_Selected)
        is_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        if is_selected:
            grad = QLinearGradient(visual_rect.left(), visual_rect.top(), visual_rect.right(), visual_rect.top())
            grad.setColorAt(0.0, QColor("#53227A"))
            grad.setColorAt(0.55, QColor("#B8255E"))
            grad.setColorAt(1.0, QColor("#C45614"))
            painter.setBrush(QBrush(grad))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(visual_rect, 9.0, 9.0)
            text_color = QColor("#ECEFF4")
            font = painter.font()
            font.setBold(True)
            painter.setFont(font)
        else:
            if is_hovered:
                painter.setBrush(QBrush(QColor("#242B37")))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(visual_rect, 9.0, 9.0)
            text_color = QColor(AppTheme.TEXT_PRIMARY)

        text_rect = visual_rect.adjusted(14, 0, -14, 0)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        painter.setPen(QPen(text_color))
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            text,
        )
        painter.restore()


class PageNumberButton(QPushButton):
    """页码按钮：选中/反选与悬停均在 paintEvent 中即时绘制，反选无需移开光标"""

    def __init__(self, page: int, parent: QWidget | None = None) -> None:
        super().__init__(str(page), parent)
        self._anchor = False
        self.setCheckable(True)
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_anchor(self, is_anchor: bool) -> None:
        if self._anchor != is_anchor:
            self._anchor = is_anchor
            self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        is_checked = self.isChecked()
        is_hovered = self.isEnabled() and self.underMouse()
        rect = self.rect().adjusted(1, 1, -1, -1)

        if not self.isEnabled():
            bg_brush = QBrush(QColor("#191E26"))
            border_color = QColor("#28303D")
            border_w = 1.5
            text_color = QColor("#4C5768")
        elif is_checked:
            grad = QLinearGradient(0, 0, rect.width(), rect.height())
            grad.setColorAt(0.0, QColor("#009B7A"))
            grad.setColorAt(1.0, QColor("#186FA8"))
            bg_brush = QBrush(grad)
            border_color = QColor("#C92B63") if self._anchor else QColor("#38B89B")
            border_w = 2.0 if self._anchor else 1.5
            text_color = QColor("#EBF2F7")
        else:
            bg_brush = QBrush(QColor("#2E3746") if is_hovered else QColor("#212834"))
            border_color = (
                QColor("#C92B63")
                if self._anchor
                else (QColor(AppTheme.BORDER_FOCUS) if is_hovered else QColor(AppTheme.BORDER_LIGHT))
            )
            border_w = 2.0 if self._anchor else 1.5
            text_color = QColor(AppTheme.TEXT_PRIMARY)

        painter.setBrush(bg_brush)
        painter.setPen(QPen(border_color, border_w))
        painter.drawRoundedRect(rect, 7.0, 7.0)

        font = self.font()
        font.setPointSize(10)
        font.setBold(is_checked or self._anchor)
        painter.setFont(font)
        painter.setPen(QPen(text_color))
        painter.drawText(
            rect,
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            self.text(),
        )
        painter.end()


class _PopupOptionRow(QPushButton):
    """下拉框单行条目"""

    def __init__(self, text: str, row_h: int = 24, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._selected = False
        self.setFixedHeight(row_h)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def set_selected_state(self, selected: bool) -> None:
        if self._selected != selected:
            self._selected = selected
            self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect()
        hovered = self.underMouse()

        if self._selected:
            grad = QLinearGradient(0, 0, rect.width(), 0)
            grad.setColorAt(0.0, QColor("#009474"))
            grad.setColorAt(1.0, QColor("#17699E"))
            painter.setBrush(QBrush(grad))
            painter.setPen(QPen(QColor("#36B397"), 1.0))
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 8.0, 8.0)
            text_color = QColor("#EBF2F7")
        elif hovered:
            painter.setBrush(QBrush(QColor("#2D3645")))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 8.0, 8.0)
            text_color = QColor(AppTheme.TEXT_PRIMARY)
        else:
            text_color = QColor(AppTheme.TEXT_PRIMARY)

        font = self.font()
        font.setPixelSize(11)
        font.setBold(self._selected)
        painter.setFont(font)
        painter.setPen(QPen(text_color))
        painter.drawText(
            rect.adjusted(6, 0, -6, 0),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            self.text(),
        )
        painter.end()


class _PopupMenuPanel(QFrame):
    """独立下拉弹出面板：上下左右四边内边距一致（pad），相邻条目间距固定（gap）"""

    def __init__(
            self,
            combo: QComboBox,
            pad: int = 8,
            gap: int = 6,
            row_h: int = 24,
    ) -> None:
        super().__init__(
            None,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self._combo = combo
        self._pad = pad
        self._gap = gap
        self._row_h = row_h
        self._buttons: list[_PopupOptionRow] = []
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.setBrush(QBrush(QColor(AppTheme.BG_CARD)))
        painter.setPen(QPen(QColor(AppTheme.BORDER_LIGHT), 1.5))
        painter.drawRoundedRect(rect, 10.0, 10.0)
        painter.end()

    def rebuild_items(self) -> None:
        for btn in self._buttons:
            btn.setParent(None)
            btn.deleteLater()
        self._buttons.clear()

        count = self._combo.count()
        inset = 1 + self._pad
        if count <= 0:
            self.setFixedSize(max(80, self._combo.width()), inset * 2)
            return

        current_idx = self._combo.currentIndex()
        fm = self.fontMetrics()
        max_text_w = max([fm.horizontalAdvance(self._combo.itemText(i)) for i in range(count)] or [0])

        inner_w = max(self._combo.width() - inset * 2, max_text_w + 28)
        total_w = inner_w + inset * 2
        total_h = inset * 2 + count * self._row_h + (count - 1) * self._gap

        self.setFixedSize(total_w, total_h)

        for idx in range(count):
            y = inset + idx * (self._row_h + self._gap)
            btn = _PopupOptionRow(self._combo.itemText(idx), row_h=self._row_h, parent=self)
            btn.setGeometry(inset, y, inner_w, self._row_h)
            btn.set_selected_state(idx == current_idx)
            btn.clicked.connect(lambda _checked=False, row=idx: self._select_row(row))
            btn.show()
            self._buttons.append(btn)

    def popup_at_combo(self) -> None:
        self.rebuild_items()
        bottom_left: QPoint = self._combo.mapToGlobal(QPoint(0, self._combo.height()))
        self.move(bottom_left.x(), bottom_left.y() + 2)
        self.show()
        self.raise_()

    def _select_row(self, row: int) -> None:
        self._combo.setCurrentIndex(row)
        self.hide()


class CenteredComboBox(QComboBox):
    """当前选中文本与下拉项均严格水平 + 垂直居中，弹出框四边内边距一致，条目间距固定"""

    POPUP_PAD = 8
    ITEM_GAP = 6
    ITEM_H = 24

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(32)
        self._popup_panel = _PopupMenuPanel(
            self,
            pad=self.POPUP_PAD,
            gap=self.ITEM_GAP,
            row_h=self.ITEM_H,
        )

    def showPopup(self) -> None:
        self._popup_panel.popup_at_combo()

    def hidePopup(self) -> None:
        self._popup_panel.hide()
        super().hidePopup()

    def sync_item_alignments(self) -> None:
        model = cast(QAbstractItemModel | None, self.model())
        if model is None:
            return
        for row in range(self.count()):
            idx = model.index(row, 0)
            model.setData(
                idx,
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                Qt.ItemDataRole.TextAlignmentRole,
            )

    def add_centered_item(self, text: str, user_data=None) -> None:
        super().addItem(text, user_data)
        self.sync_item_alignments()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect().adjusted(1, 1, -1, -1)
        bg_color = QColor("#191E26") if not self.isEnabled() else QColor(AppTheme.BG_INPUT)
        if self.isEnabled() and (self.hasFocus() or self.underMouse() or self._popup_panel.isVisible()):
            border_color = QColor(AppTheme.BORDER_FOCUS)
        else:
            border_color = QColor(AppTheme.BORDER_LIGHT)

        painter.setBrush(QBrush(bg_color))
        painter.setPen(QPen(border_color, 1.5))
        painter.drawRoundedRect(rect, 10.0, 10.0)

        text = self.currentText()
        if not text:
            painter.end()
            return

        text_rect: QRect = self.rect().adjusted(8, 0, -8, 0)
        text_color = QColor("#4C5768") if not self.isEnabled() else QColor(AppTheme.TEXT_PRIMARY)
        font = self.font()
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QPen(text_color))
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            text,
        )
        painter.end()


class FlowRowContainer(QWidget):
    """按实际行数自适应高度的流式换行容器"""

    def __init__(
            self,
            h_spacing: int = 6,
            v_spacing: int = 6,
            v_padding: int = 2,
            parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self._v_padding = max(0, v_padding)
        self._widgets: list[QWidget] = []
        self._in_relayout = False
        self._computed_height = 0
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("background-color: transparent; background: transparent;")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        hint = super().sizeHint()
        hint.setHeight(self._computed_height)
        return hint

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        hint.setHeight(self._computed_height)
        return hint

    def clear_widgets(self) -> None:
        for w in self._widgets:
            w.setParent(None)
            w.deleteLater()
        self._widgets.clear()
        self.relayout()

    def set_widgets(self, widgets: Iterable[QWidget]) -> None:
        for w in self._widgets:
            w.setParent(None)
            w.deleteLater()
        self._widgets = list(widgets)
        for w in self._widgets:
            w.setParent(self)
            w.show()
        self.relayout()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.relayout()

    def propagate_layout_update(self) -> None:
        self.updateGeometry()
        cur: QWidget | None = self.parentWidget()
        while cur is not None:
            lay = cur.layout()
            if lay is not None:
                lay.invalidate()
            cur.updateGeometry()
            cur = cur.parentWidget()

    def relayout(self) -> None:
        if self._in_relayout:
            return
        self._in_relayout = True
        try:
            if not self._widgets:
                old_h = self._computed_height
                self._computed_height = 0
                self.setFixedHeight(0)
                if old_h != 0:
                    self.propagate_layout_update()
                return

            parent_widget = self.parentWidget()
            parent_w = 0
            if parent_widget is not None:
                contents_margins = parent_widget.contentsMargins()
                parent_w = max(0, parent_widget.width() - contents_margins.left() - contents_margins.right())
            avail_w = max(120, self.width() or parent_w or 600)
            x = 0
            y = self._v_padding
            row_h = 0

            for w in self._widgets:
                hint = w.sizeHint()
                w_width = max(24, hint.width())
                w_height = max(24, hint.height())
                if x > 0 and x + w_width > avail_w:
                    x = 0
                    y += row_h + self._v_spacing
                    row_h = 0
                w.setGeometry(x, y, w_width, w_height)
                x += w_width + self._h_spacing
                row_h = max(row_h, w_height)

            total_h = y + row_h + self._v_padding
            if self._computed_height != total_h or self.height() != total_h:
                self._computed_height = total_h
                self.setFixedHeight(total_h)
                self.propagate_layout_update()
        finally:
            self._in_relayout = False


class PageRangeSelector(QWidget):
    """页码选择器：顶部工具栏紧贴卡片上方（保留边距），左下方页码滚动区，右下角承接主按钮"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._total_pages = 0
        self._selected_pages: set[int] = set()
        self._range_anchor: int | None = None
        self._range_mode = False
        self._page_buttons: dict[int, PageNumberButton] = {}
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("background-color: transparent; background: transparent;")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(8)

        self._btn_range_toggle = QPushButton("范围选择：关")
        self._btn_range_toggle.setObjectName("pageToolBtn")
        self._btn_range_toggle.setCheckable(True)
        self._btn_range_toggle.setChecked(False)
        self._btn_range_toggle.setFixedHeight(26)
        self._btn_range_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_range_toggle.toggled.connect(self._on_range_mode_toggled)

        self._btn_select_all = QPushButton("全选")
        self._btn_select_all.setObjectName("pageToolBtn")
        self._btn_select_all.setFixedHeight(26)
        self._btn_select_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_select_all.clicked.connect(self._select_all)

        self._btn_clear_pages = QPushButton("清空")
        self._btn_clear_pages.setObjectName("pageToolBtn")
        self._btn_clear_pages.setFixedHeight(26)
        self._btn_clear_pages.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_clear_pages.clicked.connect(self._clear_selection)

        self._lbl_expr = QLabel("默认全部页面")
        self._lbl_expr.setStyleSheet(
            f"color: {AppTheme.TEXT_PRIMARY}; font-size: 12px; font-weight: 600; background: transparent;"
        )
        self._lbl_expr.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        toolbar.addWidget(self._btn_range_toggle)
        toolbar.addWidget(self._btn_select_all)
        toolbar.addWidget(self._btn_clear_pages)
        toolbar.addWidget(self._lbl_expr, stretch=1)
        root.addLayout(toolbar)

        self._bottom_row = QHBoxLayout()
        self._bottom_row.setContentsMargins(0, 0, 0, 0)
        self._bottom_row.setSpacing(12)

        self._scroll_area = QScrollArea(self)
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll_area.setFixedHeight(64)
        self._scroll_area.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._scroll_area.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._scroll_area.setStyleSheet(
            "QScrollArea { background-color: transparent; background: transparent; border: none; }"
        )
        vp = self._scroll_area.viewport()
        vp.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        vp.setStyleSheet("background-color: transparent; background: transparent;")

        self.button_container = FlowRowContainer(h_spacing=6, v_spacing=6, v_padding=2, parent=self._scroll_area)
        self._scroll_area.setWidget(self.button_container)

        self._bottom_row.addWidget(self._scroll_area, stretch=1)
        root.addLayout(self._bottom_row)

        self._refresh_expr_label()
        self._refresh_controls_enabled()

    def bottom_row_layout(self) -> QHBoxLayout:
        return self._bottom_row

    def text(self) -> str:
        if not self._selected_pages or self._total_pages <= 0:
            return ""
        return self._format_pages_to_expr(sorted(self._selected_pages))

    def _refresh_expr_label(self) -> None:
        if self._total_pages <= 0:
            self._lbl_expr.setText("默认全部页面")
            self._lbl_expr.setStyleSheet(
                f"color: {AppTheme.TEXT_MUTED}; font-size: 12px; font-weight: 500; background: transparent;"
            )
            return
        expr = self.text()
        if expr:
            self._lbl_expr.setText(expr)
            self._lbl_expr.setStyleSheet(
                f"color: {AppTheme.ACCENT_MINT}; font-size: 12px; font-weight: 700; background: transparent;"
            )
        else:
            self._lbl_expr.setText("默认全部页面")
            self._lbl_expr.setStyleSheet(
                f"color: {AppTheme.TEXT_SECONDARY}; font-size: 12px; font-weight: 600; background: transparent;"
            )

    def _on_range_mode_toggled(self, checked: bool) -> None:
        self._range_mode = bool(checked)
        self._range_anchor = None
        self._selected_pages.clear()
        self._btn_range_toggle.setText("范围选择：开" if self._range_mode else "范围选择：关")
        self._refresh_expr_label()
        self._refresh_buttons_visual()
        self._refresh_controls_enabled()

    def set_total_pages(self, total_pages: int) -> None:
        safe_total = max(0, int(total_pages))
        self._total_pages = safe_total
        self._selected_pages.clear()
        self._range_anchor = None
        self._page_buttons.clear()

        if safe_total <= 0:
            self.button_container.clear_widgets()
        else:
            buttons: list[QPushButton] = []
            for p in range(1, safe_total + 1):
                btn = PageNumberButton(p, self)
                btn.clicked.connect(lambda _checked=False, page=p: self._on_page_button_clicked(page))
                self._page_buttons[p] = btn
                buttons.append(btn)
            self.button_container.set_widgets(buttons)

        self._scroll_area.setVisible(True)
        self._refresh_expr_label()
        self._refresh_buttons_visual()
        self._refresh_controls_enabled()
        self.button_container.propagate_layout_update()

    def set_controls_enabled(self, enabled: bool) -> None:
        has_pages = self._total_pages > 0
        self._btn_range_toggle.setEnabled(enabled and has_pages)
        self._btn_select_all.setEnabled(enabled and has_pages)
        self._btn_clear_pages.setEnabled(enabled and bool(self._selected_pages))
        for btn in self._page_buttons.values():
            btn.setEnabled(enabled)
            btn.update()

    def _refresh_controls_enabled(self) -> None:
        has_pages = self._total_pages > 0
        self._btn_range_toggle.setEnabled(has_pages)
        self._btn_select_all.setEnabled(has_pages)
        self._btn_clear_pages.setEnabled(bool(self._selected_pages))

    def _select_all(self) -> None:
        if self._total_pages <= 0:
            return
        self._range_anchor = None
        self._selected_pages = set(range(1, self._total_pages + 1))
        self._refresh_expr_label()
        self._refresh_buttons_visual()
        self._refresh_controls_enabled()

    def _clear_selection(self) -> None:
        self._range_anchor = None
        self._selected_pages.clear()
        self._refresh_expr_label()
        self._refresh_buttons_visual()
        self._refresh_controls_enabled()

    def _on_page_button_clicked(self, page: int) -> None:
        if self._total_pages <= 0 or page < 1 or page > self._total_pages:
            return

        modifiers = QApplication.keyboardModifiers()
        append_mode = bool(modifiers & Qt.KeyboardModifier.ControlModifier)

        if not self._range_mode:
            self._range_anchor = None
            if page in self._selected_pages:
                self._selected_pages.remove(page)
            else:
                self._selected_pages.add(page)
        elif self._range_anchor is None:
            self._range_anchor = page
            if append_mode:
                self._selected_pages.add(page)
            else:
                self._selected_pages = {page}
        else:
            start_p = min(self._range_anchor, page)
            end_p = max(self._range_anchor, page)
            new_range = set(range(start_p, end_p + 1))
            if append_mode:
                self._selected_pages.update(new_range)
            else:
                self._selected_pages = new_range
            self._range_anchor = None

        self._refresh_expr_label()
        self._refresh_buttons_visual()
        self._refresh_controls_enabled()

    def _refresh_buttons_visual(self) -> None:
        for page, btn in self._page_buttons.items():
            is_selected = page in self._selected_pages
            is_anchor = self._range_mode and page == self._range_anchor
            btn.blockSignals(True)
            btn.setChecked(is_selected)
            btn.blockSignals(False)
            btn.set_anchor(is_anchor)
            btn.update()

    @staticmethod
    def _format_pages_to_expr(sorted_pages: list[int]) -> str:
        if not sorted_pages:
            return ""
        ranges: list[str] = []
        start = prev = sorted_pages[0]
        for p in sorted_pages[1:]:
            if p == prev + 1:
                prev = p
            else:
                ranges.append(f"{start}-{prev}" if start != prev else str(start))
                start = prev = p
        ranges.append(f"{start}-{prev}" if start != prev else str(start))
        return ", ".join(ranges)


class DropZoneFrame(QFrame):
    """支持拖入 PDF 文件的工业多巴胺卡片区域"""

    def __init__(self, on_files_dropped, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_files_dropped = on_files_dropped
        self._active = False
        self.setAcceptDrops(True)
        self._apply_style(False)

    def _apply_style(self, active: bool) -> None:
        self._active = active
        if active:
            grad_css = f"stop:0 {AppTheme.BG_DROP_ZONE_ACTIVE}, stop:0.55 #1B2D3B, stop:1 #15312E"
            border_col = AppTheme.BORDER_FOCUS
            border_w = 2.5
        else:
            grad_css = f"stop:0 {AppTheme.BG_DROP_ZONE}, stop:0.65 #1E2430, stop:1 #241D2E"
            border_col = AppTheme.BORDER_LIGHT
            border_w = 2.0

        self.setStyleSheet(
            f"""
            DropZoneFrame {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    {grad_css}
                );
                border: {border_w}px dashed {border_col};
                border-radius: 16px;
            }}
            """
        )

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            urls = [u.toLocalFile() for u in event.mimeData().urls() if u.toLocalFile()]
            if any(p.lower().endswith(".pdf") for p in urls):
                self._apply_style(True)
                event.acceptProposedAction()
                return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._apply_style(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._apply_style(False)
        if not event.mimeData().hasUrls():
            event.ignore()
            return
        pdf_paths = [
            u.toLocalFile()
            for u in event.mimeData().urls()
            if u.toLocalFile() and u.toLocalFile().lower().endswith(".pdf")
        ]
        if pdf_paths:
            self._on_files_dropped(pdf_paths)
            event.acceptProposedAction()
        else:
            event.ignore()


class MainWindow(QMainWindow):
    PAD = 16
    TOP_RATIO = 1
    TAB_RATIO = 1

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(AppTheme.WINDOW_TITLE)

        screen = QApplication.primaryScreen()
        avail = screen.availableGeometry()
        init_w = int(avail.width() * 2 / 3)
        init_h = int(avail.height() * 2 / 3)

        self.setMinimumSize(680, 460)
        self.resize(init_w, init_h)

        self._files: list[PdfInfo] = []
        self._passwords: dict[str, str] = {}
        self._worker: PdfTaskWorker | None = None
        self._last_output_target: str | None = None
        self._retry_callback: Callable[[], None] | None = None
        self._retry_target_path: str | None = None
        self._last_selector_pdf_key: tuple[str, int, bool] | None = None
        self._force_close_after_worker = False

        self._init_ui()
        self._apply_base_styles()
        self._apply_block_heights(init_h)
        self._sync_page_selectors_with_active_pdf(force=True)
        self._refresh_ui_state()

    @staticmethod
    def _norm_path(path: str) -> str:
        return os.path.normcase(os.path.abspath(path))

    def _get_password(self, path: str) -> str | None:
        return self._passwords.get(self._norm_path(path))

    def _set_password(self, path: str, password: str) -> None:
        self._passwords[self._norm_path(path)] = password

    def _clear_password(self, path: str) -> None:
        self._passwords.pop(self._norm_path(path), None)

    def _prompt_password(self, file_name: str, prompt_text: str | None = None) -> str | None:
        text, ok = QInputDialog.getText(
            self,
            "输入 PDF 密码",
            prompt_text or f"“{file_name}”受密码保护，请输入打开密码：",
            QLineEdit.EchoMode.Password,
            "",
        )
        if not ok:
            return None
        return text

    def _ensure_pdf_unlocked(self, info: PdfInfo) -> bool:
        if not info.is_encrypted and not info.needs_password:
            return True

        pw = self._get_password(info.path)
        while True:
            try:
                updated = inspect_pdf(info.path, password=pw)
                info.page_count = updated.page_count
                info.file_size_bytes = updated.file_size_bytes
                info.is_encrypted = updated.is_encrypted
                info.needs_password = updated.needs_password
                if not info.needs_password and pw is not None:
                    self._set_password(info.path, pw)
                return not info.needs_password
            except InvalidPasswordError as exc:
                self._clear_password(info.path)
                pw = self._prompt_password(info.file_name, f"{exc}\n请重新输入密码：")
                if pw is None:
                    return False
            except Exception as exc:
                QMessageBox.warning(self, "无法解锁文件", str(exc))
                return False

    def _apply_block_heights(self, total_h: int) -> None:
        pad = self.PAD
        h3 = self._bottom_frame.sizeHint().height()
        rem_h = max(180, total_h - 2 * pad - 2 * pad - h3)
        ratio_total = self.TOP_RATIO + self.TAB_RATIO
        h1 = round(rem_h * self.TOP_RATIO / ratio_total)
        h2 = rem_h - h1

        self._drop_zone.setFixedHeight(h1)
        self._list_panel.setFixedHeight(h1)
        self._tabs.setFixedHeight(h2)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_bottom_frame"):
            self._apply_block_heights(event.size().height())

    def _init_ui(self) -> None:
        pad = self.PAD

        central = QWidget(self)
        self.setCentralWidget(central)
        page_layout = QVBoxLayout(central)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)

        purple_bg = QFrame(self)
        purple_bg.setObjectName("purpleBg")
        purple_bg.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        root_layout = QVBoxLayout(purple_bg)
        root_layout.setContentsMargins(pad, pad, pad, pad)
        root_layout.setSpacing(pad)

        top_layout = QHBoxLayout()
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(pad)

        self._drop_zone = DropZoneFrame(self._add_pdf_paths, self)
        drop_layout = QVBoxLayout(self._drop_zone)
        drop_layout.setContentsMargins(14, 14, 14, 14)
        drop_layout.setSpacing(4)

        lbl_drop_title = QLabel("拖入 PDF 文件到这里")
        lbl_drop_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_drop_title.setStyleSheet(
            f"font-size: 14px; font-weight: 700; color: {AppTheme.TEXT_PRIMARY}; background: transparent;"
        )

        lbl_drop_hint = QLabel("纯本地处理，不上传文件\n支持多选导入、加密解锁与合并顺序调整")
        lbl_drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_drop_hint.setStyleSheet(
            f"font-size: 11px; color: {AppTheme.TEXT_MUTED}; line-height: 1.3; background: transparent;"
        )

        btn_pick = QPushButton("选择 PDF 文件")
        btn_pick.setObjectName("primaryBtn")
        btn_pick.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_pick.clicked.connect(self._choose_files_dialog)

        drop_layout.addStretch(1)
        drop_layout.addWidget(lbl_drop_title)
        drop_layout.addWidget(lbl_drop_hint)
        drop_layout.addSpacing(2)
        drop_layout.addWidget(btn_pick, alignment=Qt.AlignmentFlag.AlignCenter)
        drop_layout.addStretch(1)

        self._list_panel = QFrame(self)
        self._list_panel.setObjectName("card")
        list_layout = QVBoxLayout(self._list_panel)
        list_layout.setContentsMargins(14, 14, 14, 14)
        list_layout.setSpacing(6)

        header_row = QHBoxLayout()
        self._lbl_file_summary = QLabel("已载入 0 份 PDF")
        self._lbl_file_summary.setStyleSheet(
            f"font-size: 13px; font-weight: 700; color: {AppTheme.TEXT_PRIMARY}; background: transparent;"
        )
        header_row.addWidget(self._lbl_file_summary)
        header_row.addStretch(1)

        self._btn_move_up = QPushButton("上移")
        self._btn_move_down = QPushButton("下移")
        self._btn_remove = QPushButton("移除")
        self._btn_clear = QPushButton("清空")
        for b in (self._btn_move_up, self._btn_move_down, self._btn_remove, self._btn_clear):
            b.setFixedHeight(28)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_move_up.clicked.connect(lambda: self._move_selected(-1))
        self._btn_move_down.clicked.connect(lambda: self._move_selected(1))
        self._btn_remove.clicked.connect(self._remove_selected)
        self._btn_clear.clicked.connect(self._clear_files)

        header_row.addWidget(self._btn_move_up)
        header_row.addWidget(self._btn_move_down)
        header_row.addWidget(self._btn_remove)
        header_row.addWidget(self._btn_clear)

        self._file_list = QListWidget(self)
        self._file_list.setItemDelegate(
            _FileListItemDelegate(top_pad=0, bottom_pad=0, item_gap=6, parent=self._file_list)
        )
        self._file_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._file_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
        self._file_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._file_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._file_list.setAutoScroll(False)
        self._file_list.currentRowChanged.connect(lambda _row: self._on_file_selection_changed())
        self._file_list.itemSelectionChanged.connect(self._on_file_selection_changed)

        list_layout.addLayout(header_row)
        list_layout.addWidget(self._file_list)

        top_layout.addWidget(self._drop_zone, stretch=3)
        top_layout.addWidget(self._list_panel, stretch=5)
        root_layout.addLayout(top_layout)

        self._tabs = QTabWidget(self)
        self._tabs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._tabs.addTab(self._build_split_tab(), "拆分页面")
        self._tabs.addTab(self._build_merge_tab(), "合并 PDF")
        self._tabs.addTab(self._build_compress_tab(), "压小体积")
        self._tabs.addTab(self._build_to_images_tab(), "转成图片")
        self._tabs.currentChanged.connect(lambda _idx: self._on_tab_changed())
        root_layout.addWidget(self._tabs)

        self._bottom_frame = QFrame(self)
        self._bottom_frame.setObjectName("card")
        self._bottom_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        bottom_layout = QVBoxLayout(self._bottom_frame)
        bottom_layout.setContentsMargins(14, 14, 14, 14)
        bottom_layout.setSpacing(6)

        self._progress = QProgressBar(self)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setTextVisible(True)
        self._progress.setFixedHeight(20)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(12)

        self._lbl_status = QLabel("就绪：请先载入 PDF 文件")
        self._lbl_status.setStyleSheet(
            f"font-size: 12px; font-weight: 500; color: {AppTheme.TEXT_SECONDARY}; background: transparent;"
        )
        self._lbl_status.setWordWrap(True)
        self._lbl_status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self._btn_open_out = QPushButton("打开输出位置")
        self._btn_open_out.setObjectName("secondaryAccentBtn")
        self._btn_open_out.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_open_out.setEnabled(False)
        self._btn_open_out.clicked.connect(self._open_output_location)

        status_row.addWidget(self._lbl_status, stretch=1, alignment=Qt.AlignmentFlag.AlignVCenter)
        status_row.addWidget(self._btn_open_out, alignment=Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignBottom)

        bottom_layout.addWidget(self._progress, alignment=Qt.AlignmentFlag.AlignTop)
        bottom_layout.addLayout(status_row)
        root_layout.addWidget(self._bottom_frame)

        page_layout.addWidget(purple_bg)

    def _on_tab_changed(self) -> None:
        current_tab = self._tabs.currentWidget()
        for selector in current_tab.findChildren(PageRangeSelector):
            selector.button_container.relayout()
            selector.button_container.propagate_layout_update()
        self._tabs.updateGeometry()
        central = self.centralWidget()
        if central is not None:
            central_layout = central.layout()
            if central_layout is not None:
                central_layout.invalidate()

    def _build_split_tab(self) -> QWidget:
        w = QWidget(self)
        w.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        w.setStyleSheet("background-color: transparent; background: transparent;")
        w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(8)

        self._split_page_selector = PageRangeSelector(self)
        layout.addWidget(self._split_page_selector)
        layout.addStretch(1)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.addStretch(1)
        self._btn_run_split = QPushButton("开始拆分并另存")
        self._btn_run_split.setObjectName("primaryBtn")
        self._btn_run_split.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._btn_run_split.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_run_split.clicked.connect(self._on_run_split)
        btn_row.addWidget(self._btn_run_split)
        layout.addLayout(btn_row)
        return w

    def _build_merge_tab(self) -> QWidget:
        w = QWidget(self)
        w.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        w.setStyleSheet("background-color: transparent; background: transparent;")
        w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)

        desc = QLabel("按上方文件列表的先后顺序 · 将多份 PDF 合并为一份新 PDF · 可用 上移 / 下移 调整顺序")
        desc.setStyleSheet(
            f"color: {AppTheme.TEXT_SECONDARY}; font-size: 12px; font-weight: 500; background: transparent;"
        )
        desc.setWordWrap(True)

        self._lbl_merge_tip = QLabel("至少需要 2 份 PDF 才能合并")
        self._lbl_merge_tip.setStyleSheet(
            f"color: {AppTheme.TEXT_MUTED}; font-size: 12px; font-weight: 600; background: transparent;"
        )

        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(0, 0, 0, 0)
        bottom_row.addStretch(1)
        self._btn_run_merge = QPushButton("合并并另存")
        self._btn_run_merge.setObjectName("primaryBtn")
        self._btn_run_merge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._btn_run_merge.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_run_merge.clicked.connect(self._on_run_merge)
        bottom_row.addWidget(self._btn_run_merge)

        layout.addWidget(desc)
        layout.addWidget(self._lbl_merge_tip)
        layout.addStretch(1)
        layout.addLayout(bottom_row)
        return w

    def _build_compress_tab(self) -> QWidget:
        w = QWidget(self)
        w.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        w.setStyleSheet("background-color: transparent; background: transparent;")
        w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)

        desc = QLabel(
            "按实际渲染 DPI 压制超清内嵌图像并清理冗余对象 · 扫描件 / 多图 PDF 效果明显 · 纯文字 PDF 空间有限")
        desc.setStyleSheet(
            f"color: {AppTheme.TEXT_SECONDARY}; font-size: 12px; font-weight: 500; background: transparent;"
        )
        desc.setWordWrap(True)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(10)
        lbl = QLabel("压缩档位：")
        lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        lbl.setStyleSheet(
            f"color: {AppTheme.TEXT_PRIMARY}; font-size: 12px; font-weight: 600; background: transparent;"
        )
        preset_row.addWidget(lbl)

        self._cmb_compress_preset = CenteredComboBox(self)
        self._cmb_compress_preset.add_centered_item("清晰优先（≤180 DPI，画质高）", "clear")
        self._cmb_compress_preset.add_centered_item("均衡（≤135 DPI，推荐日常传材料）", "balanced")
        self._cmb_compress_preset.add_centered_item("极限压小（≤96 DPI，适合严苛大小限制）", "compact")
        self._cmb_compress_preset.setCurrentIndex(1)
        self._cmb_compress_preset.setMinimumWidth(270)
        self._cmb_compress_preset.setCursor(Qt.CursorShape.PointingHandCursor)
        preset_row.addWidget(self._cmb_compress_preset)
        preset_row.addStretch(1)

        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(0, 0, 0, 0)
        bottom_row.addStretch(1)
        self._btn_run_compress = QPushButton("开始压小并另存")
        self._btn_run_compress.setObjectName("primaryBtn")
        self._btn_run_compress.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._btn_run_compress.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_run_compress.clicked.connect(self._on_run_compress)
        bottom_row.addWidget(self._btn_run_compress)

        layout.addWidget(desc)
        layout.addLayout(preset_row)
        layout.addStretch(1)
        layout.addLayout(bottom_row)
        return w

    def _build_to_images_tab(self) -> QWidget:
        w = QWidget(self)
        w.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        w.setStyleSheet("background-color: transparent; background: transparent;")
        w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(8)

        self._img_page_selector = PageRangeSelector(self)
        layout.addWidget(self._img_page_selector)
        layout.addStretch(1)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)

        lbl_f = QLabel("格式")
        lbl_f.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        lbl_f.setStyleSheet(f"color: {AppTheme.TEXT_PRIMARY}; font-weight: 500; background: transparent;")
        row.addWidget(lbl_f)

        self._cmb_img_fmt = CenteredComboBox(self)
        self._cmb_img_fmt.add_centered_item("PNG", "png")
        self._cmb_img_fmt.add_centered_item("JPG", "jpg")
        self._cmb_img_fmt.setFixedWidth(92)
        self._cmb_img_fmt.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(self._cmb_img_fmt)

        lbl_d = QLabel("清晰度 DPI")
        lbl_d.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        lbl_d.setStyleSheet(f"color: {AppTheme.TEXT_PRIMARY}; font-weight: 500; background: transparent;")
        row.addWidget(lbl_d)

        self._spn_dpi = QSpinBox(self)
        self._spn_dpi.setRange(72, 400)
        self._spn_dpi.setValue(150)
        self._spn_dpi.setSingleStep(25)
        self._spn_dpi.setFixedSize(92, 32)
        self._spn_dpi.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        line_edit = self._spn_dpi.lineEdit()
        line_edit.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        row.addWidget(self._spn_dpi)

        row.addStretch(1)

        self._btn_run_to_img = QPushButton("导出图片")
        self._btn_run_to_img.setObjectName("primaryBtn")
        self._btn_run_to_img.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._btn_run_to_img.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_run_to_img.clicked.connect(self._on_run_to_images)
        row.addWidget(self._btn_run_to_img)

        layout.addLayout(row)
        return w

    def _apply_base_styles(self) -> None:
        self.setStyleSheet(
            f"""
            QMainWindow {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 {AppTheme.BG_MAIN}, stop:0.55 #181D26, stop:1 #11151B
                );
            }}
            QFrame#purpleBg {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 {AppTheme.BG_MAIN}, stop:0.55 #181D26, stop:1 #11151B
                );
                border: none;
            }}
            QFrame#card {{
                background-color: {AppTheme.BG_CARD};
                border: 2px solid {AppTheme.BORDER_CARD};
                border-radius: 16px;
            }}
            QTabWidget::pane {{
                background-color: {AppTheme.BG_CARD};
                border: 2px solid {AppTheme.BORDER_CARD};
                border-top-right-radius: 16px;
                border-bottom-left-radius: 16px;
                border-bottom-right-radius: 16px;
                top: -2px;
            }}
            QTabBar::tab {{
                background-color: {AppTheme.BG_SUBTLE};
                color: {AppTheme.TEXT_MUTED};
                border: 2px solid {AppTheme.BORDER_CARD};
                border-bottom: none;
                border-top-left-radius: 12px;
                border-top-right-radius: 12px;
                padding: 8px 18px;
                margin-right: 4px;
                font-size: 12px;
                font-weight: 700;
            }}
            QTabBar::tab:selected {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 #53227A, stop:0.55 #B8255E, stop:1 #C45614
                );
                color: #ECEFF4;
                border: 2px solid #C92B63;
                border-bottom: none;
            }}
            QTabBar::tab:hover:!selected {{
                background-color: #2E3746;
                color: {AppTheme.TEXT_PRIMARY};
                border-color: {AppTheme.ACCENT_SKY};
            }}
            QPushButton {{
                background-color: {AppTheme.BG_SUBTLE};
                color: {AppTheme.TEXT_PRIMARY};
                border: 1.5px solid {AppTheme.BORDER_LIGHT};
                border-radius: 10px;
                padding: 6px 13px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton:hover:!disabled {{
                background-color: #313B4B;
                color: {AppTheme.TEXT_PRIMARY};
                border-color: {AppTheme.ACCENT_SKY};
            }}
            QPushButton:pressed:!disabled {{
                background-color: #1D232D;
            }}
            QPushButton:disabled {{
                background-color: #191E26;
                color: #4C5768;
                border-color: #28303D;
            }}
            QPushButton#pageToolBtn {{
                padding: 3px 11px;
                font-size: 11px;
                font-weight: 600;
                border-radius: 10px;
                background-color: #232A36;
                color: {AppTheme.TEXT_PRIMARY};
                border: 1.5px solid {AppTheme.BORDER_LIGHT};
            }}
            QPushButton#pageToolBtn:hover:!disabled {{
                background-color: #2E3746;
                color: {AppTheme.TEXT_PRIMARY};
                border: 1.5px solid {AppTheme.BORDER_FOCUS};
            }}
            QPushButton#pageToolBtn:checked {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 #009B7A, stop:1 #186FA8
                );
                color: #EBF2F7;
                border: 1.5px solid #38B89B;
                font-weight: 700;
            }}
            QPushButton#primaryBtn {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 {AppTheme.PRIMARY_BTN}, stop:1 {AppTheme.ACCENT_CORAL}
                );
                color: #ECEFF4;
                border: 1.5px solid #D95B38;
                border-radius: 12px;
                font-weight: 700;
                padding: 7px 16px;
            }}
            QPushButton#primaryBtn:hover:!disabled {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 {AppTheme.PRIMARY_BTN_HOVER}, stop:1 {AppTheme.ACCENT_ORANGE}
                );
                border-color: #E07A38;
            }}
            QPushButton#primaryBtn:pressed:!disabled {{
                background: {AppTheme.PRIMARY_BTN_PRESSED};
            }}
            QPushButton#secondaryAccentBtn {{
                background-color: #122B26;
                color: {AppTheme.SUCCESS_TEXT};
                border: 1.5px solid {AppTheme.ACCENT_MINT};
                border-radius: 10px;
                font-weight: 700;
                padding: 6px 14px;
            }}
            QPushButton#secondaryAccentBtn:hover:!disabled {{
                background-color: #183B34;
                border-color: #38B89B;
            }}
            QLineEdit, QSpinBox {{
                background-color: {AppTheme.BG_INPUT};
                color: {AppTheme.TEXT_PRIMARY};
                border: 1.5px solid {AppTheme.BORDER_LIGHT};
                border-radius: 10px;
                padding: 4px 10px;
                font-size: 12px;
                font-weight: 600;
            }}
            QSpinBox {{
                padding: 0px 6px;
            }}
            QLineEdit:focus, QSpinBox:focus {{
                border: 1.5px solid {AppTheme.BORDER_FOCUS};
            }}
            QComboBox {{
                color: {AppTheme.TEXT_PRIMARY};
                font-size: 11px;
                font-weight: 600;
                border: none;
                background: transparent;
            }}
            QComboBox::drop-down {{
                width: 0px;
                height: 0px;
                border: none;
                background: transparent;
            }}
            QComboBox::down-arrow {{
                image: none;
                width: 0px;
                height: 0px;
                border: none;
            }}
            QSpinBox::up-button, QSpinBox::down-button {{
                width: 0px;
                height: 0px;
                border: none;
                background: transparent;
            }}
            QSpinBox::up-arrow, QSpinBox::down-arrow {{
                image: none;
                width: 0px;
                height: 0px;
                border: none;
            }}
            QListWidget {{
                background-color: {AppTheme.BG_INPUT};
                color: {AppTheme.TEXT_PRIMARY};
                border: 1.5px solid {AppTheme.BORDER_LIGHT};
                border-radius: 12px;
                padding: 6px;
                font-size: 12px;
                font-weight: 500;
                outline: none;
            }}
            QListWidget::item {{
                padding: 6px 14px;
                border-radius: 9px;
                margin-bottom: 0px;
                outline: none;
            }}
            QListWidget::item:focus {{
                outline: none;
            }}
            QListWidget::item:selected {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 #53227A, stop:0.55 #B8255E, stop:1 #C45614
                );
                color: #ECEFF4;
                font-weight: 700;
                outline: none;
            }}
            QListWidget::item:hover:!selected {{
                background-color: #242B37;
            }}
            QProgressBar {{
                background-color: #14181F;
                border: 1.5px solid {AppTheme.BORDER_LIGHT};
                border-radius: 10px;
                text-align: center;
                color: {AppTheme.TEXT_PRIMARY};
                font-size: 11px;
                font-weight: 700;
            }}
            QProgressBar::chunk {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 {AppTheme.ACCENT_ORANGE},
                    stop:0.5 {AppTheme.ACCENT_CORAL},
                    stop:1 {AppTheme.ACCENT_MINT}
                );
                border-radius: 8px;
            }}
            """
        )

    def _choose_files_dialog(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择 PDF 文件",
            "",
            "PDF 文件 (*.pdf)",
        )
        if paths:
            self._add_pdf_paths(paths)

    def _add_pdf_paths(self, paths: list[str]) -> None:
        existing_norm = {self._norm_path(p.path) for p in self._files}
        errors: list[str] = []
        added_any = False

        for p in paths:
            norm = self._norm_path(p)
            if norm in existing_norm:
                continue
            try:
                info = inspect_pdf(p, password=self._get_password(p))
                if info.needs_password:
                    pw = self._prompt_password(info.file_name)
                    if pw is not None:
                        try:
                            info = inspect_pdf(p, password=pw)
                            if not info.needs_password:
                                self._set_password(p, pw)
                        except InvalidPasswordError as pw_exc:
                            errors.append(str(pw_exc))
                self._files.append(info)
                existing_norm.add(norm)
                added_any = True
            except Exception as exc:
                errors.append(str(exc))

        if added_any:
            self._rebuild_file_list(select_last=True)
            self._set_status(f"已载入 {len(self._files)} 份 PDF", AppTheme.TEXT_SECONDARY)

        self._sync_page_selectors_with_active_pdf()
        self._refresh_ui_state()

        if errors:
            QMessageBox.warning(self, "部分文件提示", "\n".join(errors[:5]))

    def _rebuild_file_list(self, select_row: int | None = None, select_last: bool = False) -> None:
        self._file_list.blockSignals(True)
        self._file_list.clear()
        top_pad = 0
        bottom_pad = 0
        item_gap = 6
        total_files = len(self._files)
        for idx, info in enumerate(self._files, start=1):
            if info.needs_password:
                lock_tag = " [加密·待输密码]"
            elif info.is_encrypted:
                lock_tag = " [加密·已解锁]"
            else:
                lock_tag = ""
            page_text = "未知页数" if info.needs_password else f"{info.page_count} 页"
            text = f"{idx}. {info.file_name}{lock_tag}  |  {page_text}  |  {format_bytes(info.file_size_bytes)}"
            item = QListWidgetItem(text)
            item.setToolTip(info.path)
            self._file_list.addItem(item)
            base_h = self._file_list.sizeHintForRow(idx - 1)
            if base_h > 0:
                extra = (top_pad if idx == 1 else 0) + (
                    bottom_pad if idx == total_files else (item_gap if total_files > 1 else 0)
                )
                item.setSizeHint(QSize(item.sizeHint().width(), base_h + extra))

        if self._files:
            if select_last:
                self._file_list.setCurrentRow(len(self._files) - 1)
            elif select_row is not None:
                self._file_list.setCurrentRow(max(0, min(len(self._files) - 1, select_row)))
            elif self._file_list.currentRow() < 0:
                self._file_list.setCurrentRow(0)
        self._file_list.blockSignals(False)

    def _move_selected(self, delta: int) -> None:
        row = self._file_list.currentRow()
        if row < 0:
            return
        target = row + delta
        if target < 0 or target >= len(self._files):
            return
        self._files[row], self._files[target] = self._files[target], self._files[row]
        self._rebuild_file_list(select_row=target)
        self._sync_page_selectors_with_active_pdf(force=True)
        self._refresh_ui_state()

    def _remove_selected(self) -> None:
        selected_rows = sorted({idx.row() for idx in self._file_list.selectedIndexes()})
        if not selected_rows:
            row = self._file_list.currentRow()
            if row < 0 or row >= len(self._files):
                return
            selected_rows = [row]

        first_row = selected_rows[0]
        for row in reversed(selected_rows):
            if 0 <= row < len(self._files):
                removed = self._files.pop(row)
                if all(self._norm_path(f.path) != self._norm_path(removed.path) for f in self._files):
                    self._clear_password(removed.path)

        self._rebuild_file_list(select_row=first_row)
        self._sync_page_selectors_with_active_pdf(force=True)
        self._refresh_ui_state()

    def _clear_files(self) -> None:
        self._files.clear()
        self._passwords.clear()
        self._file_list.blockSignals(True)
        self._file_list.clear()
        self._file_list.blockSignals(False)
        self._sync_page_selectors_with_active_pdf(force=True)
        self._refresh_ui_state()
        self._set_status("已清空文件列表", AppTheme.TEXT_SECONDARY)

    def _active_pdf(self) -> PdfInfo | None:
        if not self._files:
            return None
        row = self._file_list.currentRow()
        if 0 <= row < len(self._files):
            return self._files[row]
        return self._files[0]

    def _sync_page_selectors_with_active_pdf(self, force: bool = False) -> None:
        active = self._active_pdf()
        if active is None:
            key = None
            page_count = 0
        else:
            effective_pages = 0 if active.needs_password else active.page_count
            key = (self._norm_path(active.path), effective_pages, active.needs_password)
            page_count = effective_pages

        if not force and key == self._last_selector_pdf_key:
            return

        self._last_selector_pdf_key = key
        self._split_page_selector.set_total_pages(page_count)
        self._img_page_selector.set_total_pages(page_count)

    def _on_file_selection_changed(self) -> None:
        self._sync_page_selectors_with_active_pdf()
        self._refresh_ui_state()

    def _refresh_ui_state(self) -> None:
        busy = self._worker is not None and self._worker.isRunning()
        count = len(self._files)
        total_pages = sum(f.page_count for f in self._files if not f.needs_password)
        total_bytes = sum(f.file_size_bytes for f in self._files)
        locked_count = sum(1 for f in self._files if f.needs_password)

        if count == 0:
            self._lbl_file_summary.setText("已载入 0 份 PDF")
        else:
            locked_suffix = f" · {locked_count} 份待解锁" if locked_count > 0 else ""
            self._lbl_file_summary.setText(
                f"已载入 {count} 份 PDF · 共 {total_pages} 页 · {format_bytes(total_bytes)}{locked_suffix}"
            )

        selected_count = len(self._file_list.selectedIndexes())
        row = self._file_list.currentRow()
        # noinspection PyChainedComparisons
        has_valid_row = row >= 0 and row < count
        can_move_down = has_valid_row and row < count - 1
        can_remove = count > 0 and (selected_count > 0 or has_valid_row)

        # noinspection PyChainedComparisons
        self._btn_move_up.setEnabled(not busy and count > 1 and selected_count <= 1 and row > 0)
        # noinspection PyChainedComparisons
        self._btn_move_down.setEnabled(not busy and count > 1 and selected_count <= 1 and can_move_down)
        self._btn_remove.setEnabled(not busy and can_remove)
        self._btn_clear.setEnabled(not busy and count > 0)

        has_one = not busy and count >= 1
        can_merge = not busy and count >= 2

        self._btn_run_split.setEnabled(has_one)
        self._btn_run_merge.setEnabled(can_merge)
        self._btn_run_compress.setEnabled(has_one)
        self._btn_run_to_img.setEnabled(has_one)

        self._split_page_selector.set_controls_enabled(not busy)
        self._img_page_selector.set_controls_enabled(not busy)

        self._lbl_merge_tip.setText(
            f"当前将按顺序合并 {count} 份文件（共 {total_pages} 页）"
            if count >= 2
            else "至少需要 2 份 PDF 才能合并"
        )
        self._tabs.setEnabled(not busy)
        self._btn_open_out.setEnabled(not busy and bool(self._last_output_target))

    def _set_status(self, msg: str, color: str) -> None:
        self._lbl_status.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {color}; background: transparent;"
        )
        self._lbl_status.setText(msg)

    def _start_worker(
            self,
            func,
            *args,
            on_done,
            retry_callback: Callable[[], None] | None = None,
            retry_target_path: str | None = None,
            **kwargs,
    ) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._retry_callback = retry_callback
        self._retry_target_path = retry_target_path
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._set_status("正在处理...", AppTheme.TEXT_PRIMARY)

        worker = PdfTaskWorker(func, *args, parent=self, **kwargs)
        worker.progress_updated.connect(self._on_worker_progress)
        worker.task_succeeded.connect(lambda res: self._on_worker_success(on_done, res))
        worker.task_failed.connect(self._on_worker_failed)
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        self._refresh_ui_state()
        worker.start()

    def _on_worker_progress(self, current: int, total: int, message: str) -> None:
        if total > 0:
            pct = max(0, min(100, int(round(current / total * 100))))
            self._progress.setValue(pct)
        self._set_status(message, AppTheme.TEXT_PRIMARY)

    def _on_worker_success(self, on_done, result: object) -> None:
        self._retry_callback = None
        self._retry_target_path = None
        self._progress.setValue(100)
        on_done(result)

    def _on_worker_failed(self, err_msg: str, is_password_error: bool) -> None:
        self._progress.setValue(0)
        self._set_status(err_msg, AppTheme.ERROR_TEXT)

        retry_cb = self._retry_callback
        target_path = self._retry_target_path
        self._retry_callback = None
        self._retry_target_path = None

        if is_password_error and retry_cb and target_path:
            self._clear_password(target_path)
            pw = self._prompt_password(Path(target_path).name, f"{err_msg}\n请重新输入密码：")
            if pw is not None:
                self._set_password(target_path, pw)
                self._rebuild_file_list(select_row=self._file_list.currentRow())
                self._sync_page_selectors_with_active_pdf()
                self._worker = None
                retry_cb()
                return

        QMessageBox.warning(self, "处理失败", err_msg)

    def _on_worker_finished(self) -> None:
        finished_worker = self._worker
        self._worker = None
        if finished_worker is not None:
            finished_worker.deleteLater()
        if self._force_close_after_worker:
            self._force_close_after_worker = False
            self.close()
            return
        self._refresh_ui_state()

    def _on_run_split(self) -> None:
        target = self._active_pdf()
        if target is None or not self._ensure_pdf_unlocked(target):
            return
        pdf_info: PdfInfo = target
        self._rebuild_file_list(select_row=self._file_list.currentRow())
        self._sync_page_selectors_with_active_pdf()
        default_name = str(Path(pdf_info.path).with_name(f"{Path(pdf_info.path).stem}_拆分.pdf"))
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "保存拆分后的 PDF",
            default_name,
            "PDF 文件 (*.pdf)",
        )
        if not out_path:
            return
        expr = self._split_page_selector.text()
        pw = self._get_password(pdf_info.path)

        def _run_split_task() -> None:
            self._start_worker(
                split_pdf,
                pdf_info.path,
                out_path,
                page_expr=expr,
                password=self._get_password(pdf_info.path),
                on_done=self._on_split_done,
                retry_callback=_run_split_task,
                retry_target_path=pdf_info.path,
            )

        self._start_worker(
            split_pdf,
            pdf_info.path,
            out_path,
            page_expr=expr,
            password=pw,
            on_done=self._on_split_done,
            retry_callback=_run_split_task,
            retry_target_path=pdf_info.path,
        )

    def _on_split_done(self, saved_path: str) -> None:
        self._last_output_target = saved_path
        self._set_status(f"拆分完成：{Path(saved_path).name}", AppTheme.SUCCESS_TEXT)

    def _on_run_merge(self) -> None:
        if len(self._files) < 2:
            return
        for info in self._files:
            if not self._ensure_pdf_unlocked(info):
                return
        self._rebuild_file_list(select_row=self._file_list.currentRow())
        self._sync_page_selectors_with_active_pdf()

        first_dir = str(Path(self._files[0].path).parent)
        default_name = str(Path(first_dir) / "合并输出.pdf")
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "保存合并后的 PDF",
            default_name,
            "PDF 文件 (*.pdf)",
        )
        if not out_path:
            return
        paths = [f.path for f in self._files]

        def _run_merge_task() -> None:
            pw_map = {self._norm_path(p): self._get_password(p) for p in paths if self._get_password(p) is not None}
            self._start_worker(
                merge_pdfs,
                paths,
                out_path,
                passwords=pw_map,
                on_done=self._on_merge_done,
                retry_callback=_run_merge_task,
                retry_target_path=paths[0],
            )

        _run_merge_task()

    def _on_merge_done(self, saved_path: str) -> None:
        self._last_output_target = saved_path
        self._set_status(f"合并完成：{Path(saved_path).name}", AppTheme.SUCCESS_TEXT)

    def _on_run_compress(self) -> None:
        target = self._active_pdf()
        if target is None or not self._ensure_pdf_unlocked(target):
            return
        pdf_info: PdfInfo = target
        self._rebuild_file_list(select_row=self._file_list.currentRow())
        self._sync_page_selectors_with_active_pdf()
        preset = self._cmb_compress_preset.currentData() or "balanced"
        default_name = str(Path(pdf_info.path).with_name(f"{Path(pdf_info.path).stem}_已压小.pdf"))
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "保存压小后的 PDF",
            default_name,
            "PDF 文件 (*.pdf)",
        )
        if not out_path:
            return
        pw = self._get_password(pdf_info.path)

        def _run_compress_task() -> None:
            self._start_worker(
                compress_pdf,
                pdf_info.path,
                out_path,
                preset=preset,
                password=self._get_password(pdf_info.path),
                on_done=self._on_compress_done,
                retry_callback=_run_compress_task,
                retry_target_path=pdf_info.path,
            )

        self._start_worker(
            compress_pdf,
            pdf_info.path,
            out_path,
            preset=preset,
            password=pw,
            on_done=self._on_compress_done,
            retry_callback=_run_compress_task,
            retry_target_path=pdf_info.path,
        )

    def _on_compress_done(self, res: CompressResult) -> None:
        self._last_output_target = res.output_path
        in_str = format_bytes(res.input_size_bytes)
        out_str = format_bytes(res.output_size_bytes)
        if res.saved_bytes > 0:
            msg = f"压小完成：{in_str} → {out_str}（节省 {res.saved_ratio:.1f}%）"
            self._set_status(msg, AppTheme.SUCCESS_TEXT)
        else:
            msg = f"处理完成：{in_str} → {out_str}（文件已较紧凑，体积未明显减小）"
            self._set_status(msg, AppTheme.WARNING_TEXT)

    def _on_run_to_images(self) -> None:
        target = self._active_pdf()
        if target is None or not self._ensure_pdf_unlocked(target):
            return
        pdf_info: PdfInfo = target
        self._rebuild_file_list(select_row=self._file_list.currentRow())
        self._sync_page_selectors_with_active_pdf()
        default_dir = str(Path(pdf_info.path).with_name(f"{Path(pdf_info.path).stem}_图片"))
        out_dir = QFileDialog.getExistingDirectory(
            self,
            "选择图片导出文件夹",
            default_dir,
        )
        if not out_dir:
            return
        fmt = self._cmb_img_fmt.currentData() or "png"
        dpi = self._spn_dpi.value()
        expr = self._img_page_selector.text()
        pw = self._get_password(pdf_info.path)

        def _run_to_images_task() -> None:
            self._start_worker(
                pdf_to_images,
                pdf_info.path,
                out_dir,
                fmt=fmt,
                dpi=dpi,
                page_expr=expr,
                password=self._get_password(pdf_info.path),
                on_done=lambda generated: self._on_to_images_done(out_dir, generated),
                retry_callback=_run_to_images_task,
                retry_target_path=pdf_info.path,
            )

        self._start_worker(
            pdf_to_images,
            pdf_info.path,
            out_dir,
            fmt=fmt,
            dpi=dpi,
            page_expr=expr,
            password=pw,
            on_done=lambda generated: self._on_to_images_done(out_dir, generated),
            retry_callback=_run_to_images_task,
            retry_target_path=pdf_info.path,
        )

    def _on_to_images_done(self, out_dir: str, generated: list[str]) -> None:
        self._last_output_target = out_dir
        self._set_status(f"导出完成：共 {len(generated)} 张图片", AppTheme.SUCCESS_TEXT)

    def _open_output_location(self) -> None:
        if not self._last_output_target:
            return
        target = Path(self._last_output_target)
        folder = target if target.is_dir() else target.parent
        if not folder.exists():
            return

        try:
            if sys.platform.startswith("win"):
                if target.is_file():
                    subprocess.Popen(["explorer", "/select,", str(target)])
                else:
                    os.startfile(str(folder))
            elif sys.platform == "darwin":
                if target.is_file():
                    subprocess.Popen(["open", "-R", str(target)])
                else:
                    subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except OSError as exc:
            self._set_status(f"无法打开输出位置：{exc}", AppTheme.ERROR_TEXT)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._worker is not None and self._worker.isRunning():
            if self._force_close_after_worker:
                event.ignore()
                return
            reply = QMessageBox.question(
                self,
                "任务仍在运行",
                "当前有 PDF 任务正在后台处理，确定要等待任务结束后退出吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._force_close_after_worker = True
            self.setEnabled(False)
            self._set_status("正在等待当前任务安全结束...", AppTheme.TEXT_PRIMARY)
            event.ignore()
            return
        super().closeEvent(event)
