"""ProbeView desktop interface. All acquisition is handled by the controller."""

import time
from PySide6.QtCore import QPointF, QSettings, Qt
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)


class CompactLabel(QLabel):
    """Keep long filenames and device messages from resizing the window."""

    def __init__(self, value):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setText(value)

    def setText(self, value):
        self.setToolTip(value)
        super().setText(value)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(self.palette().windowText().color())
        rect = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.ElideMiddle, rect.width())
        painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, text)


class Readings(QTableWidget):
    def __init__(self, title, hint):
        super().__init__(0, 4)
        self.hint = hint
        self.flashes = {}
        self.setHorizontalHeaderLabels([title, "Адрес", "Значение", "HEX"])
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(32)
        header = self.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setMinimumSectionSize(110)
        for column, width in enumerate([125, 210, 178], 1):
            self.setColumnWidth(column, width)
        self.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.setMinimumHeight(114)

    def update_value(self, row, value, raw):
        old = self.item(row, 3).text()
        if old == raw:
            return
        if old != "—":
            self.flashes[row] = time.monotonic()
        self.item(row, 2).setText(value)
        self.item(row, 3).setText(raw)

    def fade(self):
        if self.flashes:
            now = time.monotonic()
            self.flashes = {row: t for row, t in self.flashes.items() if now - t < 0.85}
            self.viewport().update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.flashes:
            painter = QPainter(self.viewport())
            now = time.monotonic()
            for row, t in self.flashes.items():
                rect = self.visualRect(self.model().index(row, 2)).united(
                    self.visualRect(self.model().index(row, 3))
                )
                if not rect.intersects(event.rect()):
                    continue
                intensity = max(0, 1 - (now - t) / 0.85)
                painter.fillRect(rect, QColor(25, 190, 157, int(65 * intensity)))
                painter.fillRect(
                    rect.left(),
                    rect.top() + 3,
                    3,
                    max(0, rect.height() - 6),
                    QColor(15, 180, 145, int(255 * intensity)),
                )
            painter.end()
        if not self.rowCount():
            painter = QPainter(self.viewport())
            painter.setPen(self.palette().placeholderText().color())
            painter.drawText(
                self.viewport().rect(), Qt.AlignCenter | Qt.TextWordWrap, self.hint
            )


def panel():
    frame = QFrame()
    frame.setObjectName("panel")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 16, 16, 16)
    layout.setSpacing(10)
    return frame, layout


def heading(text):
    label = QLabel(text)
    label.setObjectName("heading")
    return label


def logo():
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor("#20d5b0"))
    painter.setPen(Qt.NoPen)
    painter.drawRoundedRect(0, 0, 64, 64, 15, 15)
    painter.setPen(QPen(QColor("#082622"), 5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.drawPolyline(
        [
            QPointF(x, y)
            for x, y in [(10, 39), (21, 39), (21, 20), (37, 20), (37, 44), (53, 44)]
        ]
    )
    painter.end()
    return QIcon(pixmap)


class Window(QMainWindow):
    def __init__(self, preferences=None):
        super().__init__()
        self.setWindowTitle("ProbeView · ST-LINK")
        icon = logo()
        self.setWindowIcon(icon)
        available = self.screen().availableGeometry()
        self.resize(
            min(1160, available.width() - 24), min(810, available.height() - 48)
        )
        self.preferences = (
            preferences
            if preferences is not None
            else QSettings("ProbeView", "ProbeView")
        )
        central = QWidget()
        self.setCentralWidget(central)
        page = QVBoxLayout(central)
        page.setContentsMargins(16, 10, 16, 10)
        page.setSpacing(10)

        bar = self.topbar = QHBoxLayout()
        bar.setSpacing(10)
        badge = QLabel()
        badge.setPixmap(icon.pixmap(32, 32))
        bar.addWidget(badge)
        brand = QLabel("ProbeView")
        brand.setObjectName("brand")
        bar.addWidget(brand)
        self.demo_badge = QLabel("ДЕМО")
        self.demo_badge.setObjectName("demoBadge")
        self.demo_badge.hide()
        bar.addWidget(self.demo_badge)
        bar.addSpacing(4)
        self.status = CompactLabel("Нет подключения")
        bar.addWidget(self.status, 1)
        self.theme = QPushButton()
        self.theme.setCheckable(True)
        self.theme.setChecked(self.preferences.value("dark", True, type=bool))
        self.theme.toggled.connect(self.apply_theme)
        self.log_btn = QPushButton("Начать запись")
        self.connect_btn = QPushButton("Подключить")
        self.connect_btn.setObjectName("accent")
        self.log_btn.setObjectName("record")
        for button in (self.theme, self.log_btn, self.connect_btn):
            bar.addWidget(button)
        page.addLayout(bar)

        body = QHBoxLayout()
        body.setSpacing(14)
        page.addLayout(body, 1)
        sidebar = QVBoxLayout()
        sidebar.setSpacing(10)
        body.addLayout(sidebar)
        setup, settings = panel()
        setup.setMinimumWidth(276)
        sidebar.addWidget(setup)
        settings.setContentsMargins(14, 12, 14, 12)
        settings.setSpacing(7)
        settings.addWidget(heading("Подключение"))
        self.adapter = QComboBox()
        settings.addWidget(self.adapter)
        self.firmware_btn = QPushButton("Прошивка ST-Link…")
        self.firmware_btn.setToolTip(
            "Проверка и обновление доступны до подключения к МК"
        )
        settings.addWidget(self.firmware_btn)
        self.reset = QCheckBox("Сброс при подключении")
        self.demo = QCheckBox("Демонстрационный режим")
        settings.addWidget(self.reset)
        settings.addWidget(self.demo)
        rate = QHBoxLayout()
        rate.addWidget(QLabel("Интервал"))
        self.interval = QSpinBox()
        self.interval.setRange(50, 60000)
        self.interval.setSingleStep(50)
        self.interval.setSuffix(" мс")
        self.interval.setValue(500)
        rate.addWidget(self.interval)
        settings.addLayout(rate)
        self.keil_btn = QPushButton("Проект Keil…")
        settings.addWidget(self.keil_btn)
        self.axf_btn = QPushButton("AXF / ELF")
        self.svd_btn = QPushButton("SVD")
        self.axf_label = CompactLabel("Файл Keil")
        self.svd_label = CompactLabel("Регистры МК")
        for button, label in (
            (self.axf_btn, self.axf_label),
            (self.svd_btn, self.svd_label),
        ):
            row = QHBoxLayout()
            button.setFixedWidth(96)
            row.addWidget(button)
            row.addWidget(label, 1)
            settings.addLayout(row)

        devices, content = panel()
        sidebar.addWidget(devices, 1)
        content.addWidget(heading("Периферия"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по названию")
        self.search.setClearButtonEnabled(True)
        content.addWidget(self.search)
        self.peripherals = QListWidget()
        self.peripherals.setMinimumHeight(66)
        content.addWidget(self.peripherals)
        self.search.textChanged.connect(self.filter_devices)
        self.peripherals.model().rowsInserted.connect(self.filter_devices)

        tables = QSplitter(Qt.Vertical)
        tables.setChildrenCollapsible(False)
        tables.setHandleWidth(12)
        body.addWidget(tables, 1)
        watch, upper = panel()
        tables.addWidget(watch)
        upper.addWidget(heading("Переменные"))
        entry = QHBoxLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText("Имя переменной из Keil")
        self.name.setClearButtonEnabled(True)
        entry.addWidget(self.name, 1)
        self.add_btn = QPushButton("Добавить")
        self.remove_btn = QPushButton("Удалить")
        entry.addWidget(self.add_btn)
        entry.addWidget(self.remove_btn)
        upper.addLayout(entry)
        self.variables = Readings("Имя", "Введите имя переменной и нажмите «Добавить»")
        upper.addWidget(self.variables)
        track = QHBoxLayout()
        self.hardware = QCheckBox("DWT • остановка при записи")
        self.hardware.setToolTip(
            "Аппаратная точка наблюдения. При записи ядром в выбранную переменную "
            "отладчик кратко останавливает МК. Это влияет на тайминги."
        )
        self.track_btn = QPushButton("Следить за выбранной")
        self.track_btn.setToolTip(
            "Выберите строку. Отдельная запись одной переменной приостанавливает обычный опрос."
        )
        self.track_status = CompactLabel("Опрос без остановки ядра")
        self.ring = QCheckBox("Буфер МК")
        self.ring.setToolTip(
            "Кольцевой буфер в ОЗУ сохраняет короткие события между опросами. В прошивке нужны probeview_trace.h и PV_TRACE для выбранной переменной."
        )
        track.addWidget(self.hardware)
        track.addWidget(self.ring)
        track.addWidget(self.track_status, 1)
        track.addWidget(self.track_btn)
        upper.addLayout(track)
        self.interval.setToolTip(
            "Период обычного опроса. Для наблюдения за одной переменной не применяется."
        )
        registers, lower = panel()
        tables.addWidget(registers)
        lower.addWidget(heading("Регистры"))
        self.registers = Readings("Регистр", "Отметьте периферию в списке слева")
        lower.addWidget(self.registers)
        tables.setSizes([408, 232])

        footer = QHBoxLayout()
        self.folder_btn = QPushButton("Папка журналов")
        self.folder_label = CompactLabel("Не выбрана")
        footer.addWidget(self.folder_btn)
        footer.addWidget(self.folder_label, 1)
        self.night_btn = QPushButton("Ночное дежурство")
        footer.addWidget(self.night_btn)
        self.analysis_btn = QPushButton("Анализ аномалий")
        footer.addWidget(self.analysis_btn)
        page.addLayout(footer)
        self.apply_theme(self.theme.isChecked())

    def filter_devices(self, _event=None, first=0, last=None):
        query = self.search.text().casefold().strip()
        stop = self.peripherals.count() if last is None else last + 1
        for index in range(first, stop):
            item = self.peripherals.item(index)
            item.setHidden(query not in item.text().casefold())

    def apply_theme(self, dark):
        self.preferences.setValue("dark", dark)
        self.theme.setText("Светлая тема" if dark else "Тёмная тема")
        if dark:
            bg, card, border, field = "#0e131a", "#171e28", "#303c4b", "#111821"
            fg, muted, accent, hover, selected = (
                "#edf3fb",
                "#9aaec3",
                "#20d5b0",
                "#243343",
                "#184c49",
            )
        else:
            bg, card, border, field = "#edf1f5", "#ffffff", "#d4dde6", "#f6f9fc"
            fg, muted, accent, hover, selected = (
                "#132232",
                "#52677b",
                "#007964",
                "#e7eef6",
                "#ccf3e9",
            )
        self.setStyleSheet(f"""
            QMenu {{background:{card}; border:1px solid {border}; padding:5px;}}
            QMenu::item {{padding:7px 24px 7px 12px;}}
            QMenu::item:selected {{background:{selected};}}
            QMenu::separator {{height:1px; background:{border}; margin:4px;}}
            QMainWindow, QDialog, QMessageBox {{ background: {bg}; }}
            QWidget {{ font-size: 13px; color: {fg}; selection-background-color: {selected};
                       selection-color: {fg}; }}
            QWidget:disabled {{ color: {muted}; }}
            QPushButton:disabled {{ border-color: transparent; }}
            QFrame#panel {{ background: {card}; border: 1px solid {border}; border-radius: 12px; }}
            QLabel#heading {{ font-size: 16px; font-weight: 600; }}
            QLabel#brand {{ font-size: 22px; font-weight: 700; }}
            QPushButton, QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QComboBox QAbstractItemView {{
                border-radius: 6px; border: 1px solid {border}; background: {field};
                padding: 6px 10px; min-height: 20px;
            }}
            QPushButton {{ background: {card}; font-weight: 500; }}
            QPushButton:hover, QListWidget::item:hover {{ background: {hover}; }}
            QPushButton:pressed, QListWidget::item:selected {{ background: {selected}; }}
            QLabel#demoBadge {{color: {accent}; border: 1px solid {accent}; border-radius: 5px;
                                  font-weight: 600; padding: 3px 6px;}}
            QPushButton#record[recording="true"]:enabled {{
                color: {"#35100d" if dark else "white"}; background: {"#ff9b8d" if dark else "#b63036"};
                border-color: transparent; font-weight: 600;
            }}
            QPushButton#accent[connected="false"]:enabled {{ background: {accent}; border-color: {accent};
                                          color: {"#07241f" if dark else "#ffffff"}; font-weight: 600; }}
            QTableWidget QLineEdit {{ min-height: 16px; padding: 1px 3px; }}
            QLineEdit:focus, QSpinBox:focus, QPushButton:focus {{ border-color: {accent}; }}
            QTableWidget, QListWidget, QHeaderView, QPlainTextEdit {{
                background: {card}; alternate-background-color: {field}; gridline-color: {border}; border: none;
            }}
            QHeaderView::section {{ background: {field}; color: {muted}; padding: 8px; border: none; }}
            QTableWidget::item, QListWidget::item {{ padding: 6px; border-radius: 3px; }}
            QCheckBox, QListWidget {{ spacing: 8px; }}
            QCheckBox::indicator, QListWidget::indicator, QTableWidget::indicator {{
                width: 14px; height: 14px; border-radius: 4px; background: {field};
                border: 1px solid {muted};
            }}
            QCheckBox::indicator:checked, QListWidget::indicator:checked, QTableWidget::indicator:checked {{
                background: {accent}; border: 2px solid {field}; width: 12px; height: 12px;
            }}
            QSplitter::handle {{ background: {bg}; }}
        """)
        for table in (self.variables, self.registers):
            palette = table.palette()
            palette.setColor(palette.ColorRole.PlaceholderText, QColor(muted))
            table.setPalette(palette)
