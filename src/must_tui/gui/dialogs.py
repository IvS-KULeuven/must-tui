"""Dialogs of the Qt window."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from must_tui.plotting import y_limits_from_text

AUTO = "auto"
"""The Y range dialog's result for "fit to the data"."""


class YRangeDialog(QDialog):
    """Set the plot's Y range once (Apply), fit it to the data (Auto), or Cancel.

    Opened with `open()` (window-modal, no nested event loop: that hung qasync, see `MainWindow.ask()`);
    `on_result` gets the `(low, high)` to show or `AUTO`, and isn't called on Cancel.
    """

    def __init__(self, current: tuple[float, float] | None,
                 on_result: Callable[[tuple[float, float] | str], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Y range")
        self.on_result = on_result
        self.low_edit = QLineEdit(_number(current[0]) if current else "")
        self.high_edit = QLineEdit(_number(current[1]) if current else "")
        self.error_label = QLabel("")
        self.error_label.setStyleSheet("QLabel { color: #c0392b; }")
        explanation = QLabel(
            "Show the Y-axis from Min to Max, as a zoom would: pan and zoom change it again, and the toolbar's "
            "Back returns to the view before. Auto fits the Y-axis to the plotted data."
        )
        explanation.setWordWrap(True)

        form = QFormLayout()
        form.addRow("Min:", self.low_edit)
        form.addRow("Max:", self.high_edit)
        buttons = QDialogButtonBox()
        self.apply_button = buttons.addButton("Apply", QDialogButtonBox.ButtonRole.AcceptRole)
        self.auto_button = QPushButton("Auto")
        buttons.addButton(self.auto_button, QDialogButtonBox.ButtonRole.ResetRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.apply_button.setDefault(True)  # Enter in a field
        self.apply_button.clicked.connect(self.apply)
        self.auto_button.clicked.connect(self.auto)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(explanation)
        layout.addLayout(form)
        layout.addWidget(self.error_label)
        layout.addWidget(buttons)
        self.setMinimumWidth(360)

    def apply(self) -> None:
        try:
            limits = y_limits_from_text(self.low_edit.text(), self.high_edit.text())
        except ValueError as exc:
            self.error_label.setText(str(exc))
            return
        self.accept()
        self.on_result(limits)

    def auto(self) -> None:
        self.accept()
        self.on_result(AUTO)


def _number(value: float) -> str:
    return f"{value:.6g}"
