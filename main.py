from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

# 确保直接运行 `python main.py` 时也能稳定解析工程根目录
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ui.main_window import MainWindow  # noqa: E402


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("PDF 救急小盒子")

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
