"""Dialogs of the Qt window."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from must_tui.csv_export import FULL_RANGE_WARNING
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


class SaveDataDialog(QDialog):
    """Save the plotted data to a CSV file: the samples fetched for the plot (default), or, ticked, each
    parameter's full data range fetched from MUST again (with a warning).

    Opened with `open()`; `on_save(path, full_range)` gets the file name as typed (not checked here) when Save is
    pressed, and isn't called on Cancel.
    """

    def __init__(self, default_path: str, samples: int, parameters: int, can_fetch: bool,
                 on_save: Callable[[str, bool], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Save plot data as CSV")
        self.on_save = on_save
        self.path_edit = QLineEdit(default_path)
        browse_button = QPushButton("Browse…")
        browse_button.clicked.connect(self._browse)
        self._file_dialog: QFileDialog | None = None
        what = QLabel(
            f"Saves the {samples:,} samples of the {parameters} plotted parameter(s) fetched for the plot (also the "
            "ones outside the time range shown): one row per sample, time (UTC), parameter, value."
        )
        what.setWordWrap(True)
        self.full_range_box = QCheckBox("Fetch the full data range of each parameter from MUST instead")
        self.full_range_box.setEnabled(can_fetch)
        if not can_fetch:
            self.full_range_box.setToolTip("Not connected to MUST")
        self.warning_label = QLabel(FULL_RANGE_WARNING)
        self.warning_label.setWordWrap(True)
        self.warning_label.setStyleSheet("QLabel { color: #c0392b; }")
        self.warning_label.setVisible(False)
        self.full_range_box.toggled.connect(self.warning_label.setVisible)
        self.full_range_box.toggled.connect(lambda _checked: self.adjustSize())
        self.error_label = QLabel("")
        self.error_label.setStyleSheet("QLabel { color: #c0392b; }")

        path_row = QHBoxLayout()
        path_row.addWidget(QLabel("File:"))
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(browse_button)
        buttons = QDialogButtonBox()
        self.save_button = buttons.addButton("Save", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.save)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(path_row)
        layout.addWidget(what)
        layout.addWidget(self.full_range_box)
        layout.addWidget(self.warning_label)
        layout.addWidget(self.error_label)
        layout.addWidget(buttons)
        self.setMinimumWidth(560)

    def save(self) -> None:
        path = self.path_edit.text().strip()
        if not path:
            self.error_label.setText("Enter a file name.")
            return
        self.accept()
        self.on_save(path, self.full_range_box.isChecked())

    def _browse(self) -> None:
        # open(), not getSaveFileName(): that one runs a nested event loop (see MainWindow.ask()).
        dialog = QFileDialog(self, "Save plot data as CSV", self.path_edit.text(), "CSV files (*.csv);;All files (*)")
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setDefaultSuffix("csv")
        dialog.setOption(QFileDialog.Option.DontConfirmOverwrite)  # the window asks, also for a typed name
        dialog.fileSelected.connect(self.path_edit.setText)
        dialog.finished.connect(lambda _result: dialog.deleteLater())
        self._file_dialog = dialog
        dialog.open()
