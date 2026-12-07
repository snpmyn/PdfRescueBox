from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QThread, Signal

from core.pdf_service import InvalidPasswordError


class PdfTaskWorker(QThread):
    """通用后台 PDF 任务线程，接收任意可调用任务并回传进度与结果"""

    progress_updated = Signal(int, int, str)  # current, total, message
    task_succeeded = Signal(object)  # result payload
    task_failed = Signal(str, bool)  # error message, is_password_error

    def __init__(
            self,
            func: Callable[..., Any],
            *args: Any,
            parent=None,
            **kwargs: Any,
    ) -> None:
        super().__init__(parent)
        self._func = func
        self._args = args
        self._kwargs = kwargs

    def _emit_progress(self, current: int, total: int, message: str) -> None:
        self.progress_updated.emit(current, total, message)

    def run(self) -> None:
        try:
            kwargs = dict(self._kwargs)
            kwargs["progress_cb"] = self._emit_progress
            result = self._func(*self._args, **kwargs)
            self.task_succeeded.emit(result)
        except InvalidPasswordError as exc:
            self.task_failed.emit(str(exc) or "文件受密码保护，无法处理。", True)
        except PermissionError as exc:
            self.task_failed.emit(str(exc) or "文件权限不足，无法处理。", False)
        except ValueError as exc:
            self.task_failed.emit(str(exc) or "文件格式或参数无效。", False)
        except FileNotFoundError as exc:
            self.task_failed.emit(str(exc) or "找不到指定文件。", False)
        except Exception as exc:
            self.task_failed.emit(f"处理失败：{exc}", False)
