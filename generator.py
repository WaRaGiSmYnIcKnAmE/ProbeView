"""Generate reviewable C trace patches in an isolated output directory."""

import os
import re
import tempfile
from dataclasses import dataclass
from difflib import diff_bytes, unified_diff
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from keil import parser, targets, text
from symbols import load_symbols


@dataclass(frozen=True)
class Site:
    key: str
    path: Path
    function: str
    line: int
    offset: int
    statement: str


def identifier(decl):
    while decl and decl.type != "identifier":
        decl = decl.child_by_field_name("declarator")
    return text(decl)


def walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        if not current.type.startswith("preproc_"):
            stack.extend(reversed(current.named_children))


def find_sites(data, path, symbols):
    """Only direct statements inside braces. Never duplicate side-effectful lvalues."""
    tree = parser().parse(data)
    for func in tree.root_node.named_children:
        if func.type != "function_definition" or func.has_error:
            continue
        name = identifier(func.child_by_field_name("declarator"))
        if not name:
            continue
        shadowed = set()
        statements = []
        for node in walk(func):
            if node.type in ("parameter_declaration", "declaration"):
                shadowed.update(
                    identifier(d) for d in node.children_by_field_name("declarator")
                )
            if (
                node.type == "expression_statement"
                and node.parent.type == "compound_statement"
            ):
                statements.append(node)
        for node in statements:
            expr = node.named_children[0] if node.named_children else None
            if not expr or expr.type not in (
                "assignment_expression",
                "update_expression",
            ):
                continue
            key = text(
                expr.child_by_field_name("argument") or expr.child_by_field_name("left")
            )
            if not re.fullmatch(r"[a-zA-Z_]\w*(?:\.\w+|\[\d+\])*", key, re.ASCII):
                continue
            if re.split(r"[.\[]", key)[0] in shadowed:
                continue
            point = symbols.get(key)
            if (
                not point
                or point.bits
                or not 1 <= point.size <= 4
                or not 0x20000000 <= point.address < 0x40000000
            ):
                continue
            yield Site(
                key, path, name, node.start_point.row + 1, node.end_byte, text(node)
            )


def discover(target, symbols):
    sources = {}
    groups = {}
    skipped = []
    total = 0
    for path in dict.fromkeys(target.files):
        if path.suffix.lower() != ".c":
            continue
        if not path.is_file() or path.stat().st_size > 4_000_000:
            skipped.append(path)
            continue
        data = path.read_bytes()
        total += len(data)
        if total > 64_000_000:
            raise ValueError("Исходники превышают 64 МБ")
        if any(
            token in data
            for token in (b"PV_TRACE", b"probeview_trace.h", b"probeview_config.h")
        ):
            skipped.append(path)
            continue
        for site in find_sites(data, path, symbols):
            groups.setdefault(site.key, []).append(site)
            sources[path] = data
    return groups, sources, skipped


def patch_bytes(root, sources, sites, clock):
    if not sites or len({site.key for site in sites}) != 1:
        raise ValueError("Выберите точки записи одной переменной")
    if not re.fullmatch(r"[a-zA-Z_]\w*", clock, re.ASCII):
        raise ValueError("Укажите имя функции времени без скобок")
    output = []
    for path in dict.fromkeys(site.path for site in sites):
        rel = path.relative_to(root).as_posix()
        if any(ord(c) < 32 or c in '"\\' for c in rel):
            raise ValueError("Недопустимый путь к исходнику")
        data = sources[path]
        chunks = []
        prev = 0
        for site in sorted(
            {s for s in sites if s.path == path}, key=lambda s: s.offset
        ):
            extra = f" PV_TRACE({site.key}, {clock}());".encode()
            chunks.extend([data[prev : site.offset], extra])
            prev = site.offset
        chunks.append(data[prev:])
        new = b"".join(chunks)
        nl = b"\r\n" if b"\r\n" in data else b"\n"
        bom = 3 if data.startswith(b"\xef\xbb\xbf") else 0
        new = new[:bom] + b'#include "probeview_config.h"' + nl + new[bom:]
        for line in diff_bytes(
            unified_diff,
            data.splitlines(True),
            new.splitlines(True),
            ("a/" + rel).encode(),
            ("b/" + rel).encode(),
        ):
            output.append(line)
            if not line.endswith(b"\n"):
                output.append(b"\n\\ No newline at end of file\n")
    return b"".join(output)


def export_bundle(folder, root, sources, sites, clock, n):
    if n not in [2**i for i in range(1, 11)]:
        raise ValueError("Неверная ёмкость")
    patch = patch_bytes(root, sources, sites, clock)
    for path in {site.path for site in sites}:
        if path.read_bytes() != sources[path]:
            raise ValueError(f"{path.name} изменён. Повторите импорт.")
    header = Path(__file__).with_name("probeview_trace.h").read_bytes()
    out = Path(tempfile.mkdtemp(prefix="ProbeView_", dir=folder))
    (out / "probeview_trace.h").write_bytes(header)
    (out / "probeview_config.h").write_text(
        f"""#ifndef PROBEVIEW_CONFIG_H
#define PROBEVIEW_CONFIG_H
#define PV_CAPACITY {n}u
#include "probeview_trace.h"
extern uint32_t {clock}(void);
#endif
""",
        encoding="ascii",
    )
    (out / "probeview.c").write_text(
        '#define PROBEVIEW_IMPLEMENTATION\n#include "probeview_config.h"\n',
        encoding="ascii",
    )
    (out / "changes.patch").write_bytes(patch)
    (out / "README.txt").write_text(
        f"""Канал {sites[0].key} • {len(sites)} точек • {20 + 12 * n} байт RAM под буфер
Проверьте патч и примените его на копии исходников из папки
{root}
git apply --check changes.patch
git apply changes.patch
Укажите полный путь к патчу, если он лежит в другой папке.
Добавьте probeview.c один раз в сборку C99 и каталог с заголовками в Include Paths.
Требуется внешняя функция uint32_t {clock}(void) с временем в мс с учётом сна.
Разрешён только один писатель. Не совмещайте запись из ISR и основного потока.
Проверьте новые затраты RAM по map-файлу. Пересоберите и прошейте устройство.
Откройте свежий AXF, выберите этот канал и включите «Буфер МК».
""",
        encoding="utf-8",
    )
    return out


class GeneratorDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Генератор диагностики Keil")
        self.resize(870, 690)
        layout = QVBoxLayout(self)
        browse = QPushButton("Открыть проект Keil…")
        browse.clicked.connect(self.browse)
        layout.addWidget(browse)
        self.info = QLabel(
            "Нужны проект µVision и его AXF. Исходники остаются без изменений."
        )
        self.info.setTextFormat(Qt.PlainText)
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        form = QFormLayout()
        self.channel = QComboBox()
        self.channel.currentTextChanged.connect(self.change_channel)
        form.addRow("Переменная", self.channel)
        self.clock = QLineEdit("rtc_ms")
        self.clock.textChanged.connect(self.preview)
        form.addRow("Функция времени в мс", self.clock)
        row = QHBoxLayout()
        self.capacity = QComboBox()
        self.capacity.addItems([str(2**i) for i in range(1, 11)])
        self.capacity.setCurrentText("64")
        self.capacity.currentTextChanged.connect(self.preview)
        self.ram = QLabel()
        row.addWidget(self.capacity)
        row.addWidget(self.ram)
        form.addRow("Событий в RAM", row)
        layout.addLayout(form)
        layout.addWidget(
            QLabel(
                "Выберите места записи в одном потоке выполнения. Не смешивайте прерывание и основной цикл."
            )
        )
        self.list = QListWidget()
        self.list.itemChanged.connect(self.preview)
        layout.addWidget(self.list, 1)
        self.diff = QPlainTextEdit()
        self.diff.setReadOnly(True)
        self.diff.setLineWrapMode(QPlainTextEdit.NoWrap)
        layout.addWidget(self.diff, 2)
        self.save = QPushButton("Экспортировать библиотеку и патч…")
        self.save.clicked.connect(self.export)
        layout.addWidget(self.save)
        self.preview()

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Проект µVision", "", "Keil (*.uvprojx *.uvproj *.UVPROJX *.UVPROJ)"
        )
        if not path:
            return
        try:
            opts = targets(path)
            target = opts[0]
            if len(opts) > 1:
                labels = [f"{i + 1}. {opt.name}" for i, opt in enumerate(opts)]
                choice, ok = QInputDialog.getItem(
                    self, "Keil", "Конфигурация", labels, 0, False
                )
                if not ok:
                    return
                target = opts[labels.index(choice)]
            axf = target.axf
            if not axf.is_file():
                axf, _ = QFileDialog.getOpenFileName(
                    self,
                    "Файл сборки",
                    str(Path(path).parent),
                    "AXF (*.axf *.elf *.AXF *.ELF)",
                )
                if not axf:
                    return
            groups, sources, skipped = discover(target, load_symbols(str(axf)))
            if not groups:
                raise ValueError(
                    f"Нет подходящих записей в SRAM. Пропущено файлов {len(skipped)}."
                )
            root = Path(os.path.commonpath([Path(path).parent, *sources]))
            self.channel.clear()
            self.groups, self.sources, self.root = groups, sources, root
            self.info.setText(
                f"{target.name} • корень патча {root} • пропущено файлов {len(skipped)}"
            )
            self.info.setToolTip("\n".join(map(str, skipped)))
            self.channel.addItems(sorted(groups))
        except Exception as exc:  # noqa: BLE001 - malformed AXF/XML in a GUI slot
            QMessageBox.warning(self, "Генератор", str(exc))

    def change_channel(self, key):
        self.list.clear()
        if key:
            for site in self.groups[key]:
                item = QListWidgetItem(
                    f"{site.path.relative_to(self.root)}:{site.line} • {site.function} • {site.statement}"
                )
                item.setCheckState(Qt.Unchecked)
                self.list.addItem(item)
        self.preview()

    def selected(self):
        return [
            self.groups[self.channel.currentText()][i]
            for i in range(self.list.count())
            if self.list.item(i).checkState() == Qt.Checked
        ]

    def preview(self):
        n = int(self.capacity.currentText())
        self.ram.setText(f"{20 + n * 12} байт RAM")
        self.save.setEnabled(False)
        if not self.selected():
            self.diff.setPlainText("Здесь появится предварительный патч.")
            return
        try:
            patch = patch_bytes(
                self.root, self.sources, self.selected(), self.clock.text().strip()
            )
            self.diff.setPlainText(patch.decode("utf-8", "replace"))
            self.save.setEnabled(True)
        except ValueError as exc:
            self.diff.setPlainText(str(exc))

    def export(self):
        folder = QFileDialog.getExistingDirectory(self, "Куда сохранить комплект")
        if not folder:
            return
        try:
            out = export_bundle(
                folder,
                self.root,
                self.sources,
                self.selected(),
                self.clock.text().strip(),
                int(self.capacity.currentText()),
            )
            QMessageBox.information(
                self, "Сохранено", f"{out}\nСледуйте инструкции README.txt в комплекте."
            )
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Генератор", str(exc))
