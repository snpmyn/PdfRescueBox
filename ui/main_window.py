from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterable, cast

from PySide6.QtCore import QRect, Qt, QAbstractItemModel
from PySide6.QtGui import QBrush, QCloseEvent, QColor, QDragEnterEvent, QDropEvent, QPainter, QPen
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
    parse_page_ranges,
    pdf_to_images,
    split_pdf,
)
from core.worker import PdfTaskWorker
from ui.theme import AppTheme

MAX_PAGE_BUTTONS = 24


class CenteredComboBox(QComboBox):
    """当前选中文本与下拉项均严格水平 + 垂直居中的 QComboBox"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(32)
        view = self.view()
        if view is not None:
            view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
            popup_win = view.window()
            if popup_win is not None and popup_win is not self.window():
                popup_win.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
                popup_win.setStyleSheet(
                    f"background-color: {AppTheme.BG_CARD}; border: 1.5px solid {AppTheme.BORDER_LIGHT}; border-radius: 8px;"
                )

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
        bg_color = QColor("#F8FAFC") if not self.isEnabled() else QColor(AppTheme.BG_INPUT)
        if self.isEnabled() and (self.hasFocus() or self.underMouse()):
            border_color = QColor(AppTheme.BORDER_FOCUS)
        else:
            border_color = QColor(AppTheme.BORDER_LIGHT)

        painter.setBrush(QBrush(bg_color))
        painter.setPen(QPen(border_color, 1.5))
        painter.drawRoundedRect(rect, 8.0, 8.0)

        text = self.currentText()
        if not text:
            painter.end()
            return

        text_rect: QRect = self.rect().adjusted(8, 0, -8, 0)
        text_color = QColor("#CBD5E1") if not self.isEnabled() else QColor(AppTheme.TEXT_PRIMARY)
        painter.setFont(self.font())
        painter.setPen(QPen(text_color))
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            text,
        )
        painter.end()


class FlowRowContainer(QWidget):
    """简单流式换行容器，用于按可用宽度自动排列页码按钮"""

    def __init__(self, h_spacing: int = 6, v_spacing: int = 6, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self._widgets: list[QWidget] = []
        self._in_relayout = False
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

    def clear_widgets(self) -> None:
        for w in self._widgets:
            w.setParent(None)
            w.deleteLater()
        self._widgets.clear()
        self._relayout()

    def set_widgets(self, widgets: Iterable[QWidget]) -> None:
        for w in self._widgets:
            w.setParent(None)
            w.deleteLater()
        self._widgets = list(widgets)
        for w in self._widgets:
            w.setParent(self)
            w.show()
        self._relayout()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        if self._in_relayout:
            return
        self._in_relayout = True
        try:
            if not self._widgets:
                if self.minimumHeight() != 0:
                    self.setMinimumHeight(0)
                    self.updateGeometry()
                return

            parent_widget = self.parentWidget()
            parent_w = parent_widget.width() if parent_widget is not None else 0
            avail_w = max(120, self.width() or parent_w or 600)
            x = 0
            y = 0
            row_h = 0

            for w in self._widgets:
                hint = w.sizeHint()
                w_width = max(34, hint.width())
                w_height = max(28, hint.height())
                if x > 0 and x + w_width > avail_w:
                    x = 0
                    y += row_h + self._v_spacing
                    row_h = 0
                w.setGeometry(x, y, w_width, w_height)
                x += w_width + self._h_spacing
                row_h = max(row_h, w_height)

            total_h = y + row_h
            if self.minimumHeight() != total_h:
                self.setMinimumHeight(total_h)
                self.updateGeometry()
        finally:
            self._in_relayout = False


class PageRangeSelector(QWidget):
    """页码选择器（默认挑选页面；开启范围开关后支持起止双点连选 + 表达式双向同步）"""

    def __init__(self, placeholder: str = "例如：1-3, 5, 8-10", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._total_pages = 0
        self._selected_pages: set[int] = set()
        self._range_anchor: int | None = None
        self._range_mode = False
        self._syncing = False
        self._page_buttons: dict[int, QPushButton] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)

        self._btn_range_toggle = QPushButton("范围选择：关")
        self._btn_range_toggle.setObjectName("pageToolBtn")
        self._btn_range_toggle.setCheckable(True)
        self._btn_range_toggle.setChecked(False)
        self._btn_range_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_range_toggle.toggled.connect(self._on_range_mode_toggled)

        self._btn_select_all = QPushButton("全选")
        self._btn_select_all.setObjectName("pageToolBtn")
        self._btn_select_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_select_all.clicked.connect(self._select_all)

        self._btn_clear_pages = QPushButton("清空")
        self._btn_clear_pages.setObjectName("pageToolBtn")
        self._btn_clear_pages.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_clear_pages.clicked.connect(self._clear_selection)

        self._lbl_hint = QLabel("未载入 PDF")
        self._lbl_hint.setStyleSheet(f"color: {AppTheme.TEXT_MUTED}; font-size: 11px; font-weight: 500;")

        toolbar.addWidget(self._btn_range_toggle)
        toolbar.addWidget(self._btn_select_all)
        toolbar.addWidget(self._btn_clear_pages)
        toolbar.addWidget(self._lbl_hint, stretch=1)
        root.addLayout(toolbar)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setMaximumHeight(102)
        self._scroll.setStyleSheet("background: transparent;")

        self._btn_container = FlowRowContainer(h_spacing=6, v_spacing=6, parent=self._scroll)
        self._scroll.setWidget(self._btn_container)
        root.addWidget(self._scroll)

        input_row = QHBoxLayout()
        input_row.setSpacing(10)

        lbl = QLabel("页码表达式（留空则全部）：")
        lbl.setStyleSheet(f"color: {AppTheme.TEXT_PRIMARY}; font-weight: 600; font-size: 12px;")
        input_row.addWidget(lbl)

        self.line_edit = QLineEdit(self)
        self.line_edit.setPlaceholderText(placeholder)
        self.line_edit.textChanged.connect(self._on_text_changed)
        input_row.addWidget(self.line_edit, stretch=1)

        root.addLayout(input_row)
        self._refresh_controls_enabled()

    def text(self) -> str:
        return self.line_edit.text()

    def _default_hint_text(self) -> str:
        if self._range_mode:
            return f"共 {self._total_pages} 页（范围模式）：依次点击起始页与结束页即可连选（按住 Ctrl 可追加）"
        return f"共 {self._total_pages} 页（挑选页面）：点击页码勾选或取消（按住 Ctrl 可多选）"

    def _on_range_mode_toggled(self, checked: bool) -> None:
        self._range_mode = bool(checked)
        self._range_anchor = None
        self._btn_range_toggle.setText("范围选择：开" if self._range_mode else "范围选择：关")
        if 0 < self._total_pages <= MAX_PAGE_BUTTONS:
            self._lbl_hint.setText(self._default_hint_text())
        self._refresh_buttons_visual()
        self._refresh_controls_enabled()

    def set_total_pages(self, total_pages: int) -> None:
        safe_total = max(0, int(total_pages))
        self._total_pages = safe_total
        self._selected_pages.clear()
        self._range_anchor = None
        self._page_buttons.clear()

        self._syncing = True
        try:
            self.line_edit.clear()
        finally:
            self._syncing = False

        if safe_total <= 0:
            self._btn_container.clear_widgets()
            self._scroll.setVisible(False)
            self._lbl_hint.setText("未载入 PDF（加密文件请先解锁）")
        elif safe_total <= MAX_PAGE_BUTTONS:
            buttons: list[QPushButton] = []
            for p in range(1, safe_total + 1):
                btn = QPushButton(str(p))
                btn.setObjectName("pageNumBtn")
                btn.setCheckable(True)
                btn.setFixedSize(38, 30)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda _checked=False, page=p: self._on_page_button_clicked(page))
                self._page_buttons[p] = btn
                buttons.append(btn)
            self._btn_container.set_widgets(buttons)
            self._scroll.setVisible(True)
            self._lbl_hint.setText(self._default_hint_text())
        else:
            self._btn_container.clear_widgets()
            self._scroll.setVisible(False)
            self._lbl_hint.setText(f"共 {safe_total} 页（页数较多已折叠按键），请直接在下方输入页码范围")

        self._refresh_buttons_visual()
        self._refresh_controls_enabled()

    def set_controls_enabled(self, enabled: bool) -> None:
        has_btn_grid = 0 < self._total_pages <= MAX_PAGE_BUTTONS
        self._btn_range_toggle.setEnabled(enabled and has_btn_grid)
        self._btn_select_all.setEnabled(enabled and has_btn_grid)
        self._btn_clear_pages.setEnabled(
            enabled and (bool(self._selected_pages) or bool(self.line_edit.text().strip())))
        self.line_edit.setEnabled(enabled)
        for btn in self._page_buttons.values():
            btn.setEnabled(enabled)

    def _refresh_controls_enabled(self) -> None:
        has_pages = 0 < self._total_pages <= MAX_PAGE_BUTTONS
        self._btn_range_toggle.setEnabled(has_pages)
        self._btn_select_all.setEnabled(has_pages)
        self._btn_clear_pages.setEnabled(bool(self._selected_pages) or bool(self.line_edit.text().strip()))

    def _select_all(self) -> None:
        if self._total_pages <= 0:
            return
        self._range_anchor = None
        self._selected_pages = set(range(1, self._total_pages + 1))
        self._sync_to_line_edit()
        self._lbl_hint.setText(f"已全选第 1-{self._total_pages} 页")
        self._refresh_buttons_visual()
        self._refresh_controls_enabled()

    def _clear_selection(self) -> None:
        self._range_anchor = None
        self._selected_pages.clear()
        self._syncing = True
        try:
            self.line_edit.clear()
        finally:
            self._syncing = False
        if 0 < self._total_pages <= MAX_PAGE_BUTTONS:
            self._lbl_hint.setText(self._default_hint_text())
        self._refresh_buttons_visual()
        self._refresh_controls_enabled()

    def _on_page_button_clicked(self, page: int) -> None:
        if self._total_pages <= 0 or page < 1 or page > self._total_pages:
            return

        modifiers = QApplication.keyboardModifiers()
        append_mode = bool(modifiers & Qt.KeyboardModifier.ControlModifier)

        if not self._range_mode:
            self._range_anchor = None
            if append_mode:
                if page in self._selected_pages:
                    self._selected_pages.remove(page)
                else:
                    self._selected_pages.add(page)
            else:
                if self._selected_pages == {page}:
                    self._selected_pages.clear()
                else:
                    self._selected_pages = {page}
            self._lbl_hint.setText(
                f"已选 {len(self._selected_pages)} 页（按住 Ctrl 可多选，开启“范围选择”可连选区间）"
                if self._selected_pages
                else self._default_hint_text()
            )
        elif self._range_anchor is None:
            self._range_anchor = page
            if append_mode:
                self._selected_pages.add(page)
                self._lbl_hint.setText(f"已追加起点第 {page} 页，请点击结束页")
            else:
                self._selected_pages = {page}
                self._lbl_hint.setText(f"已选起点第 {page} 页，请点击结束页（再点第 {page} 页可单选该页）")
        else:
            start_p = min(self._range_anchor, page)
            end_p = max(self._range_anchor, page)
            new_range = set(range(start_p, end_p + 1))
            if append_mode:
                self._selected_pages.update(new_range)
            else:
                self._selected_pages = new_range
            self._range_anchor = None
            range_desc = f"第 {start_p} 页" if start_p == end_p else f"第 {start_p}-{end_p} 页"
            self._lbl_hint.setText(f"已选 {range_desc}（点击任意页码可随时重选，按住 Ctrl 可追加）")

        self._sync_to_line_edit()
        self._refresh_buttons_visual()
        self._refresh_controls_enabled()

    def _sync_to_line_edit(self) -> None:
        expr = self._format_pages_to_expr(sorted(self._selected_pages))
        self._syncing = True
        try:
            self.line_edit.setText(expr)
        finally:
            self._syncing = False

    def _on_text_changed(self, text: str) -> None:
        if self._syncing:
            return
        if self._total_pages <= 0 or self._total_pages > MAX_PAGE_BUTTONS:
            self._refresh_controls_enabled()
            return

        cleaned = text.strip()
        self._range_anchor = None
        if not cleaned:
            self._selected_pages.clear()
            self._refresh_buttons_visual()
            self._refresh_controls_enabled()
            return

        parsed = self._try_parse_pages_for_preview(cleaned, self._total_pages)
        if parsed is not None:
            self._selected_pages = parsed
            self._refresh_buttons_visual()
        self._refresh_controls_enabled()

    def _refresh_buttons_visual(self) -> None:
        for page, btn in self._page_buttons.items():
            is_selected = page in self._selected_pages
            is_anchor = self._range_mode and page == self._range_anchor
            anchor_prop = "true" if is_anchor else "false"
            state_changed = btn.isChecked() != is_selected or btn.property("anchor") != anchor_prop
            btn.setChecked(is_selected)
            if state_changed:
                btn.setProperty("anchor", anchor_prop)
                btn.style().unpolish(btn)
                btn.style().polish(btn)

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

    @staticmethod
    def _try_parse_pages_for_preview(expr: str, total_pages: int) -> set[int] | None:
        try:
            indices = parse_page_ranges(expr, total_pages)
            return {idx + 1 for idx in indices}
        except ValueError:
            normalized = expr.replace("，", ",").replace("～", "-").replace("~", "-").replace("—", "-")
            result: set[int] = set()
            for raw_part in normalized.split(","):
                part = raw_part.strip()
                if not part:
                    continue
                if "-" in part:
                    bounds = [b.strip() for b in part.split("-")]
                    if len(bounds) != 2 or not bounds[1]:
                        return None
                    if not re.fullmatch(r"\d+", bounds[0]) or not re.fullmatch(r"\d+", bounds[1]):
                        return None
                    a, b = int(bounds[0]), int(bounds[1])
                    if 1 <= a <= b <= total_pages:
                        result.update(range(a, b + 1))
                    else:
                        return None
                else:
                    if not re.fullmatch(r"\d+", part):
                        return None
                    p = int(part)
                    if 1 <= p <= total_pages:
                        result.add(p)
                    else:
                        return None
            return result


class DropZoneFrame(QFrame):
    """支持拖入 PDF 文件的多巴胺卡片区域"""

    def __init__(self, on_files_dropped, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_files_dropped = on_files_dropped
        self._active = False
        self.setAcceptDrops(True)
        self._apply_style(False)

    def _apply_style(self, active: bool) -> None:
        self._active = active
        bg = AppTheme.BG_DROP_ZONE_ACTIVE if active else AppTheme.BG_DROP_ZONE
        border_col = AppTheme.BORDER_FOCUS if active else AppTheme.BORDER_ACCENT
        self.setStyleSheet(
            f"""
            DropZoneFrame {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 {bg}, stop:1 #FFF9EB
                );
                border: 2px dashed {border_col};
                border-radius: 14px;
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
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(AppTheme.WINDOW_TITLE)
        self.setMinimumSize(*AppTheme.WINDOW_MIN_SIZE)
        self.resize(*AppTheme.WINDOW_DEFAULT_SIZE)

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

    def _init_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(18, 18, 18, 18)
        root_layout.setSpacing(14)

        top_layout = QHBoxLayout()
        top_layout.setSpacing(14)

        drop_zone = DropZoneFrame(self._add_pdf_paths, self)
        drop_layout = QVBoxLayout(drop_zone)
        drop_layout.setContentsMargins(16, 16, 16, 16)
        drop_layout.setSpacing(8)

        lbl_drop_title = QLabel("拖入 PDF 文件到这里")
        lbl_drop_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_drop_title.setStyleSheet(
            f"font-size: 15px; font-weight: 700; color: {AppTheme.TEXT_PRIMARY};"
        )

        lbl_drop_hint = QLabel("纯本地处理，不上传文件\n支持多选导入、加密解锁与合并顺序调整")
        lbl_drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_drop_hint.setStyleSheet(
            f"font-size: 12px; color: {AppTheme.TEXT_MUTED}; line-height: 1.4;"
        )

        btn_pick = QPushButton("选择 PDF 文件")
        btn_pick.setObjectName("primaryBtn")
        btn_pick.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_pick.clicked.connect(self._choose_files_dialog)

        drop_layout.addStretch(1)
        drop_layout.addWidget(lbl_drop_title)
        drop_layout.addWidget(lbl_drop_hint)
        drop_layout.addSpacing(6)
        drop_layout.addWidget(btn_pick, alignment=Qt.AlignmentFlag.AlignCenter)
        drop_layout.addStretch(1)

        list_panel = QFrame(self)
        list_panel.setObjectName("card")
        list_layout = QVBoxLayout(list_panel)
        list_layout.setContentsMargins(14, 12, 14, 12)
        list_layout.setSpacing(10)

        header_row = QHBoxLayout()
        self._lbl_file_summary = QLabel("已载入 0 份 PDF")
        self._lbl_file_summary.setStyleSheet(
            f"font-size: 13px; font-weight: 700; color: {AppTheme.TEXT_PRIMARY};"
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
        self._file_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._file_list.currentRowChanged.connect(lambda _row: self._on_file_selection_changed())
        self._file_list.itemSelectionChanged.connect(self._on_file_selection_changed)

        list_layout.addLayout(header_row)
        list_layout.addWidget(self._file_list)

        top_layout.addWidget(drop_zone, stretch=3)
        top_layout.addWidget(list_panel, stretch=5)
        root_layout.addLayout(top_layout, stretch=4)

        self._tabs = QTabWidget(self)
        self._tabs.addTab(self._build_split_tab(), "拆分页面")
        self._tabs.addTab(self._build_merge_tab(), "合并 PDF")
        self._tabs.addTab(self._build_compress_tab(), "压小体积")
        self._tabs.addTab(self._build_to_images_tab(), "转成图片")
        root_layout.addWidget(self._tabs, stretch=4)

        bottom_frame = QFrame(self)
        bottom_frame.setObjectName("card")
        bottom_layout = QVBoxLayout(bottom_frame)
        bottom_layout.setContentsMargins(14, 12, 14, 12)
        bottom_layout.setSpacing(10)

        self._progress = QProgressBar(self)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setTextVisible(True)
        self._progress.setFixedHeight(20)

        status_row = QHBoxLayout()
        self._lbl_status = QLabel("就绪：请先载入 PDF 文件")
        self._lbl_status.setStyleSheet(f"font-size: 12px; font-weight: 500; color: {AppTheme.TEXT_SECONDARY};")
        self._lbl_status.setWordWrap(True)

        self._btn_open_out = QPushButton("打开输出位置")
        self._btn_open_out.setObjectName("secondaryAccentBtn")
        self._btn_open_out.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_open_out.setEnabled(False)
        self._btn_open_out.clicked.connect(self._open_output_location)

        status_row.addWidget(self._lbl_status, stretch=1)
        status_row.addWidget(self._btn_open_out)

        bottom_layout.addWidget(self._progress)
        bottom_layout.addLayout(status_row)
        root_layout.addWidget(bottom_frame)

    def _build_split_tab(self) -> QWidget:
        w = QWidget(self)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        desc = QLabel("使用当前选中的 PDF（未选中时默认使用列表第一份），按页码提取为独立新文件。")
        desc.setStyleSheet(f"color: {AppTheme.TEXT_SECONDARY}; font-size: 12px;")

        self._split_page_selector = PageRangeSelector("例如：1-3, 5, 8-10", self)

        action_row = QHBoxLayout()
        action_row.addStretch(1)
        self._btn_run_split = QPushButton("开始拆分并另存")
        self._btn_run_split.setObjectName("primaryBtn")
        self._btn_run_split.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_run_split.clicked.connect(self._on_run_split)
        action_row.addWidget(self._btn_run_split)

        layout.addWidget(desc)
        layout.addWidget(self._split_page_selector)
        layout.addLayout(action_row)
        layout.addStretch(1)
        return w

    def _build_merge_tab(self) -> QWidget:
        w = QWidget(self)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        desc = QLabel("按上方文件列表的先后顺序，将多份 PDF 合并为一份新 PDF（可用“上移/下移”调整顺序）。")
        desc.setStyleSheet(f"color: {AppTheme.TEXT_SECONDARY}; font-size: 12px;")

        row = QHBoxLayout()
        row.setSpacing(10)
        self._lbl_merge_tip = QLabel("至少需要 2 份 PDF 才能合并")
        self._lbl_merge_tip.setStyleSheet(f"color: {AppTheme.TEXT_MUTED}; font-weight: 500;")
        row.addWidget(self._lbl_merge_tip, stretch=1)

        self._btn_run_merge = QPushButton("合并并另存")
        self._btn_run_merge.setObjectName("primaryBtn")
        self._btn_run_merge.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_run_merge.clicked.connect(self._on_run_merge)
        row.addWidget(self._btn_run_merge)

        layout.addWidget(desc)
        layout.addLayout(row)
        layout.addStretch(1)
        return w

    def _build_compress_tab(self) -> QWidget:
        w = QWidget(self)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        desc = QLabel("按实际渲染 DPI 压制超清内嵌图像并清理冗余对象。扫描件/多图 PDF 效果明显；纯文字 PDF 空间有限。")
        desc.setStyleSheet(f"color: {AppTheme.TEXT_SECONDARY}; font-size: 12px;")

        row = QHBoxLayout()
        row.setSpacing(10)
        lbl = QLabel("压缩档位：")
        lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        lbl.setStyleSheet(f"color: {AppTheme.TEXT_PRIMARY}; font-weight: 500;")
        row.addWidget(lbl)

        self._cmb_compress_preset = CenteredComboBox(self)
        self._cmb_compress_preset.add_centered_item("清晰优先（≤180 DPI，画质高）", "clear")
        self._cmb_compress_preset.add_centered_item("均衡（≤135 DPI，推荐日常传材料）", "balanced")
        self._cmb_compress_preset.add_centered_item("极限压小（≤96 DPI，适合严苛大小限制）", "compact")
        self._cmb_compress_preset.setCurrentIndex(1)
        self._cmb_compress_preset.setMinimumWidth(270)
        self._cmb_compress_preset.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(self._cmb_compress_preset)

        row.addStretch(1)

        self._btn_run_compress = QPushButton("开始压小并另存")
        self._btn_run_compress.setObjectName("primaryBtn")
        self._btn_run_compress.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_run_compress.clicked.connect(self._on_run_compress)
        row.addWidget(self._btn_run_compress)

        layout.addWidget(desc)
        layout.addLayout(row)
        layout.addStretch(1)
        return w

    def _build_to_images_tab(self) -> QWidget:
        w = QWidget(self)
        layout = QVBoxLayout(w)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        desc = QLabel("将 PDF 页面渲染导出为图片到指定文件夹，适合发图预览、插入文档或逐页查看。")
        desc.setStyleSheet(f"color: {AppTheme.TEXT_SECONDARY}; font-size: 12px;")

        self._img_page_selector = PageRangeSelector("例如：1-5", self)

        row = QHBoxLayout()
        row.setSpacing(10)

        lbl_f = QLabel("格式：")
        lbl_f.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        lbl_f.setStyleSheet(f"color: {AppTheme.TEXT_PRIMARY}; font-weight: 500;")
        row.addWidget(lbl_f)

        self._cmb_img_fmt = CenteredComboBox(self)
        self._cmb_img_fmt.add_centered_item("PNG", "png")
        self._cmb_img_fmt.add_centered_item("JPG", "jpg")
        self._cmb_img_fmt.setFixedWidth(92)
        self._cmb_img_fmt.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(self._cmb_img_fmt)

        lbl_d = QLabel("清晰度 (DPI)：")
        lbl_d.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        lbl_d.setStyleSheet(f"color: {AppTheme.TEXT_PRIMARY}; font-weight: 500;")
        row.addWidget(lbl_d)

        self._spn_dpi = QSpinBox(self)
        self._spn_dpi.setRange(72, 400)
        self._spn_dpi.setValue(150)
        self._spn_dpi.setSingleStep(25)
        self._spn_dpi.setFixedSize(92, 32)
        self._spn_dpi.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        line_edit = self._spn_dpi.lineEdit()
        if line_edit is not None:
            line_edit.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        row.addWidget(self._spn_dpi)

        row.addStretch(1)

        self._btn_run_to_img = QPushButton("导出图片")
        self._btn_run_to_img.setObjectName("primaryBtn")
        self._btn_run_to_img.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_run_to_img.clicked.connect(self._on_run_to_images)
        row.addWidget(self._btn_run_to_img)

        layout.addWidget(desc)
        layout.addWidget(self._img_page_selector)
        layout.addLayout(row)
        layout.addStretch(1)
        return w

    def _apply_base_styles(self) -> None:
        self.setStyleSheet(
            f"""
            QMainWindow {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 {AppTheme.BG_MAIN}, stop:0.55 #F5F3FF, stop:1 #FFF5F8
                );
            }}
            QFrame#card {{
                background-color: {AppTheme.BG_CARD};
                border: 1.5px solid {AppTheme.BORDER_CARD};
                border-radius: 14px;
            }}
            QTabWidget::pane {{
                background-color: {AppTheme.BG_CARD};
                border: 1.5px solid {AppTheme.BORDER_CARD};
                border-top-right-radius: 14px;
                border-bottom-left-radius: 14px;
                border-bottom-right-radius: 14px;
                top: -1px;
            }}
            QTabBar::tab {{
                background-color: {AppTheme.BG_SUBTLE};
                color: {AppTheme.TEXT_SECONDARY};
                border: 1.5px solid {AppTheme.BORDER_LIGHT};
                border-bottom: none;
                border-top-left-radius: 10px;
                border-top-right-radius: 10px;
                padding: 8px 18px;
                margin-right: 4px;
                font-size: 12px;
                font-weight: 600;
            }}
            QTabBar::tab:selected {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 {AppTheme.PRIMARY_BTN}, stop:1 {AppTheme.ACCENT_CORAL}
                );
                color: #FFFFFF;
                border-color: transparent;
            }}
            QTabBar::tab:hover:!selected {{
                background-color: #EDE9FE;
                color: {AppTheme.TEXT_PRIMARY};
            }}
            QPushButton {{
                background-color: {AppTheme.BG_SUBTLE};
                color: {AppTheme.TEXT_SECONDARY};
                border: 1px solid {AppTheme.BORDER_LIGHT};
                border-radius: 8px;
                padding: 6px 13px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton:hover:!disabled {{
                background-color: #E9D5FF;
                color: {AppTheme.TEXT_PRIMARY};
            }}
            QPushButton:disabled {{
                background-color: #F8FAFC;
                color: #CBD5E1;
                border-color: #E2E8F0;
            }}
            QPushButton#pageToolBtn {{
                padding: 4px 11px;
                font-size: 11px;
                font-weight: 600;
                border-radius: 8px;
                background-color: #FAF5FF;
                color: {AppTheme.TEXT_SECONDARY};
                border: 1px solid {AppTheme.BORDER_LIGHT};
            }}
            QPushButton#pageToolBtn:hover:!disabled {{
                background-color: #EDE9FE;
                color: {AppTheme.TEXT_PRIMARY};
                border-color: {AppTheme.BORDER_FOCUS};
            }}
            QPushButton#pageToolBtn:checked {{
                background-color: #FFF1F2;
                color: {AppTheme.ERROR_TEXT};
                border: 1.5px solid {AppTheme.BORDER_ACCENT};
                font-weight: 700;
            }}
            QPushButton#pageNumBtn {{
                padding: 0px;
                font-size: 12px;
                font-weight: 600;
                border-radius: 8px;
                background-color: #FFFFFF;
                color: {AppTheme.TEXT_PRIMARY};
                border: 1.5px solid {AppTheme.BORDER_LIGHT};
            }}
            QPushButton#pageNumBtn:hover:!disabled {{
                background-color: #F5F3FF;
                border-color: {AppTheme.BORDER_FOCUS};
            }}
            QPushButton#pageNumBtn:checked {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 #DDD6FE, stop:1 #FBCFE8
                );
                color: {AppTheme.TEXT_PRIMARY};
                border: 1.5px solid {AppTheme.PRIMARY_BTN};
                font-weight: 700;
            }}
            QPushButton#pageNumBtn[anchor="true"] {{
                border: 2px solid {AppTheme.ACCENT_ORANGE};
            }}
            QPushButton#primaryBtn {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 {AppTheme.PRIMARY_BTN}, stop:1 {AppTheme.ACCENT_CORAL}
                );
                color: #FFFFFF;
                border: none;
                border-radius: 9px;
                font-weight: 700;
                padding: 7px 16px;
            }}
            QPushButton#primaryBtn:hover:!disabled {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 {AppTheme.PRIMARY_BTN_HOVER}, stop:1 #F43F5E
                );
            }}
            QPushButton#primaryBtn:pressed:!disabled {{
                background: {AppTheme.PRIMARY_BTN_PRESSED};
            }}
            QPushButton#secondaryAccentBtn {{
                background-color: #ECFDF5;
                color: {AppTheme.SUCCESS_TEXT};
                border: 1px solid #A7F3D0;
                border-radius: 8px;
                font-weight: 600;
                padding: 6px 14px;
            }}
            QPushButton#secondaryAccentBtn:hover:!disabled {{
                background-color: #D1FAE5;
            }}
            QLineEdit, QSpinBox {{
                background-color: {AppTheme.BG_INPUT};
                color: {AppTheme.TEXT_PRIMARY};
                border: 1.5px solid {AppTheme.BORDER_LIGHT};
                border-radius: 8px;
                padding: 4px 10px;
                font-size: 12px;
                font-weight: 500;
            }}
            QSpinBox {{
                padding: 0px 6px;
            }}
            QLineEdit:focus, QSpinBox:focus {{
                border: 1.5px solid {AppTheme.BORDER_FOCUS};
            }}
            QComboBox {{
                color: {AppTheme.TEXT_PRIMARY};
                font-size: 12px;
                font-weight: 500;
                border: none;
                background: transparent;
            }}
            QComboBox QAbstractItemView {{
                background-color: {AppTheme.BG_CARD};
                color: {AppTheme.TEXT_PRIMARY};
                border: 1.5px solid {AppTheme.BORDER_LIGHT};
                border-radius: 8px;
                padding: 4px;
                selection-background-color: #EDE9FE;
                selection-color: {AppTheme.TEXT_PRIMARY};
                outline: none;
            }}
            QComboBox QAbstractItemView::item {{
                min-height: 28px;
                padding: 4px 10px;
                border-radius: 6px;
            }}
            QComboBox QAbstractItemView::item:hover {{
                background-color: #F5F3FF;
                color: {AppTheme.TEXT_PRIMARY};
            }}
            QComboBox QAbstractItemView::item:selected {{
                background-color: #EDE9FE;
                color: {AppTheme.TEXT_PRIMARY};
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
                background-color: #FDFBFF;
                color: {AppTheme.TEXT_PRIMARY};
                border: 1.5px solid {AppTheme.BORDER_CARD};
                border-radius: 10px;
                padding: 4px;
                font-size: 12px;
            }}
            QListWidget::item {{
                padding: 6px 10px;
                border-radius: 7px;
                margin-bottom: 2px;
            }}
            QListWidget::item:selected {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 #EDE9FE, stop:1 #FCE7F3
                );
                color: {AppTheme.TEXT_PRIMARY};
                font-weight: 600;
            }}
            QListWidget::item:hover:!selected {{
                background-color: #F5F3FF;
            }}
            QProgressBar {{
                background-color: #F3E8FF;
                border: 1px solid {AppTheme.BORDER_LIGHT};
                border-radius: 10px;
                text-align: center;
                color: {AppTheme.TEXT_PRIMARY};
                font-size: 11px;
                font-weight: 700;
            }}
            QProgressBar::chunk {{
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 {AppTheme.PRIMARY_BTN},
                    stop:0.55 {AppTheme.ACCENT_CORAL},
                    stop:1 {AppTheme.ACCENT_ORANGE}
                );
                border-radius: 9px;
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
        self._lbl_status.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {color};")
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
