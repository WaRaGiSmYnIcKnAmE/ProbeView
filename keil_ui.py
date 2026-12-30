from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QInputDialog,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QApplication,
)
from keil import targets, scan
from symbols import load_symbols


class Suggestions(QDialog):
    def __init__(self, parent, target, axf, data):
        super().__init__(parent)
        self.setWindowTitle("Keil • Проверка правил")
        self.resize(960, 570)
        layout = QVBoxLayout(self)
        self.proposals, writes, count, missing = data
        header = QLabel(
            f"{target.name} • {target.device} • {axf.name}\nФайлов найдено {count}, пропущено путей {len(missing)}. "
            "Отметьте правила для наблюдения. Проверьте условную компиляцию и совпадающие имена. Неотмеченные варианты не применяются."
        )
        header.setTextFormat(Qt.PlainText)
        header.setToolTip("\n".join(missing))
        header.setWordWrap(True)
        layout.addWidget(header)
        extra = [
            (key, locations)
            for key, locations in writes.items()
            if not any(p.key == key for p in self.proposals)
        ]
        table = self.table = QTableWidget(len(self.proposals) + len(extra), 3)
        table.setHorizontalHeaderLabels(
            ["Переменная", "Предложение", "Место в проекте"]
        )
        table.setColumnWidth(0, 200)
        table.setColumnWidth(1, 370)
        table.horizontalHeader().setStretchLastSection(True)
        for i, (key, reason, source) in enumerate(
            [(p.key, p.reason, p.source) for p in self.proposals]
            + [(k, "Только наблюдение", sites[0][2]) for k, sites in extra]
        ):
            for j, label in enumerate([key, reason, source]):
                cell = QTableWidgetItem(label)
                cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                cell.setToolTip(label)
                if j == 0:
                    cell.setFlags(cell.flags() | Qt.ItemIsUserCheckable)
                    cell.setCheckState(Qt.Unchecked)
                if j == 2:
                    cell.setToolTip(
                        "\n".join(
                            dict.fromkeys(
                                [source] + [site[2] for site in writes.get(key, [])]
                            )
                        )
                    )
                table.setItem(i, j, cell)
        layout.addWidget(table)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Открыть проект")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selection(self):
        chosen = {}
        for i in range(self.table.rowCount()):
            cell = self.table.item(i, 0)
            if cell.checkState() != Qt.Checked:
                continue
            rule = chosen.setdefault(cell.text(), {})
            if i < len(self.proposals):
                proposal = self.proposals[i]
                for field, value in proposal.rule.items():
                    if field in rule and rule[field] != value:
                        raise ValueError(
                            f"{cell.text()} • выберите одно правило для {field}"
                        )
                    rule[field] = value
                rule.setdefault("origins", []).append(proposal.source)
        return chosen


def open_project(window):
    path, _ = QFileDialog.getOpenFileName(
        window,
        "Проект Keil µVision",
        "",
        "Keil (*.uvprojx *.uvproj *.UVPROJX *.UVPROJ)",
    )
    if not path:
        return
    try:
        options = targets(path)
        target = options[0]
        if len(options) > 1:
            labels = [f"{i + 1}. {t.name} • {t.device}" for i, t in enumerate(options)]
            label, ok = QInputDialog.getItem(
                window, "Keil", "Конфигурация сборки", labels, 0, False
            )
            if not ok:
                return
            target = options[labels.index(label)]
        axf = target.axf
        if not axf.is_file():
            selected, _ = QFileDialog.getOpenFileName(
                window,
                "Укажите AXF этой конфигурации",
                str(Path(path).parent),
                "Keil (*.axf *.elf *.AXF *.ELF)",
            )
            if not selected:
                return
            axf = Path(selected)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            symbols = load_symbols(str(axf))
            data = scan(target, symbols)
        finally:
            QApplication.restoreOverrideCursor()
        dialog = Suggestions(window, target, axf, data)
        try:
            while dialog.exec():
                try:
                    rules = dialog.selection()
                    break
                except ValueError as e:
                    QMessageBox.warning(window, "Конфликт", str(e))
            else:
                return
        finally:
            dialog.deleteLater()
        window.sources = [str(axf), "", path, target.name]
        window.read_config()
        window.project_rules = rules
        window.watch = {k: symbols[k] for k in rules}
        window.symbols = symbols
        window.blocks = {}
        window.axf_label.setText(axf.name)
        window.svd_label.setText("Регистры МК")
        window.populate([])
        window.status.setText(
            f"{target.name} • переменных {len(symbols)} • выбрано {len(rules)}"
        )
    except Exception as e:
        QMessageBox.warning(window, "Импорт Keil", str(e))
