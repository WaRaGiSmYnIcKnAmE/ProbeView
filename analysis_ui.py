import math
from PySide6.QtCore import QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)
from analysis_engine import channel, number


class AnalysisDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Анализ аномалий")
        self.resize(990, 610)
        self.owner = parent
        active = bool(parent.log or parent.capture)
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.enabled = QCheckBox("Анализ при записи")
        self.enabled.setChecked(parent.config["enabled"])
        top.addWidget(self.enabled)
        top.addStretch()
        top.addWidget(QLabel("Обучение, изменений на канал"))
        self.learn = QSpinBox()
        self.learn.setRange(8, 1000)
        self.learn.setValue(parent.config["learn"])
        top.addWidget(self.learn)
        layout.addLayout(top)
        help = QLabel(
            "Сначала дайте устройству поработать штатно. Анализ изучит шаг, период и переходы по измерениям. "
            "Правила действуют сразу. «Рост» отмечает любое снижение. Для условных границ укажите имя другого канала и его значение в этом же опросе. Пустое поле отключает правило."
        )
        help.setWordWrap(True)
        layout.addWidget(help)
        self.keys = [channel(g, n) for g, n, p in parent.plan if not p.aggregate]
        session = parent.session_config()
        table = self.table = QTableWidget(len(self.keys), 9)
        table.setHorizontalHeaderLabels(
            [
                "Канал",
                "Мин.",
                "Макс.",
                "Макс. шаг",
                "Пауза, с",
                "Рост",
                "Если канал",
                "Равен",
                "Keil",
            ]
        )
        table.verticalHeader().hide()
        table.setColumnWidth(0, 200)
        table.setColumnWidth(5, 60)
        table.setColumnWidth(6, 150)
        for i, k in enumerate(self.keys):
            rule = parent.config["rules"].get(k, {})
            project = parent.project_rules.get(k, {}) if "keil" in session else {}
            cell = QTableWidgetItem(
                " • ".join(
                    f"{key}={value}"
                    for key, value in project.items()
                    if key != "origins"
                )
            )
            cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            cell.setToolTip(cell.text() + "\n" + "\n".join(project.get("origins", [])))
            table.setItem(i, 8, cell)
            item = QTableWidgetItem(k)
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            table.setItem(i, 0, item)
            for col, key in enumerate(
                ["low", "high", "step", "timeout", "counter", "when", "equals"], 1
            ):
                cell = QTableWidgetItem(str(rule.get(key, "")))
                if key == "counter":
                    cell.setText("")
                    cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                    cell.setCheckState(Qt.Checked if rule.get(key) else Qt.Unchecked)
                table.setItem(i, col, cell)
        layout.addWidget(table)
        for w in [table, self.learn, self.enabled]:
            w.setEnabled(not active)
        self.status = QLabel()
        layout.addWidget(self.status)
        self.events = QPlainTextEdit()
        self.events.setReadOnly(True)
        self.events.setMaximumHeight(155)
        layout.addWidget(self.events)
        bottom = QHBoxLayout()
        self.folder = QPushButton("Открыть папку анализа")
        self.folder.clicked.connect(
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(self.owner.analysis.path))
            )
        )
        bottom.addWidget(self.folder)
        buttons = QDialogButtonBox(
            QDialogButtonBox.Close
            if active
            else QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        if active:
            buttons.button(QDialogButtonBox.Close).setText("Закрыть")
        else:
            buttons.button(QDialogButtonBox.Save).setText("Сохранить")
            buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        bottom.addWidget(buttons)
        layout.addLayout(bottom)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_events)
        self.timer.start(500)
        self.update_events()

    def update_events(self):
        a = self.owner.analysis
        self.folder.setEnabled(a is not None)
        if a:
            self.status.setText(a.status())
            text = "".join(a.recent) or "Отклонений пока нет"
        else:
            self.status.setText("Запустите запись или наблюдение за одной переменной")
            text = "Чтобы добавить правила, сначала добавьте переменные или периферию."
        if self.events.toPlainText() != text:
            self.events.setPlainText(text)

    def save(self):
        rules = dict(self.owner.config["rules"])
        for i, k in enumerate(self.keys):
            rule = {}
            try:
                for col, key in enumerate(
                    ["low", "high", "step", "timeout", "counter", "when", "equals"], 1
                ):
                    cell = self.table.item(i, col)
                    text = cell.text().strip()
                    if key == "counter":
                        if cell.checkState() == Qt.Checked:
                            rule[key] = True
                    elif text:
                        if key == "when":
                            rule[key] = text
                        else:
                            v = number(text.replace(",", "."))
                            if not math.isfinite(v) or (
                                key in ("timeout", "step") and v <= 0
                            ):
                                raise ValueError()
                            rule[key] = v
                if rule.get("low", -math.inf) > rule.get("high", math.inf):
                    raise ValueError()
                if "when" in rule or "equals" in rule:
                    if (
                        rule.get("when") not in self.keys
                        or "equals" not in rule
                        or not ("low" in rule or "high" in rule)
                    ):
                        raise ValueError()
            except (ValueError, OverflowError):
                QMessageBox.warning(
                    self,
                    "Проверьте правило",
                    f"{k} • проверьте границы, положительный шаг и паузу. Для условия нужны граница, имя канала и число.",
                )
                return
            rules[k] = rule
        self.owner.config = dict(
            enabled=self.enabled.isChecked(), learn=self.learn.value(), rules=rules
        )
        self.accept()
