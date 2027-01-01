"""Small closed grammar for triggers over numeric samples. No Python execution."""

import math
import operator
import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

_NAME = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*|\[\d+\])*"
_TOKEN = re.compile(
    rf"(?P<key>{_NAME})|"
    r"(?P<number>[+-]?(?:0[xX][a-fA-F0-9]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?))|"
    r"(?P<op>&&|\|\||==|!=|>=|<=|[!()><&|^])",
    re.ASCII,
)

_OPERATORS = {
    "||": (1, lambda a, b: bool(a) or bool(b)),
    "&&": (2, lambda a, b: bool(a) and bool(b)),
    "|": (3, operator.or_),
    "^": (4, operator.xor),
    "&": (5, operator.and_),
    "==": (6, operator.eq),
    "!=": (6, operator.ne),
    "<": (7, operator.lt),
    "<=": (7, operator.le),
    ">": (7, operator.gt),
    ">=": (7, operator.ge),
}


class _Parser:
    """Compile once into postfix instructions. Channel paths are opaque keys."""

    def __init__(self, expression):
        self.code = []
        self.names = set()
        self.tokens = []
        pos = 0
        while pos < len(expression):
            if expression[pos].isspace():
                pos += 1
                continue
            match = _TOKEN.match(expression, pos)
            if not match:
                raise ValueError(f"Недопустимый символ в позиции {pos + 1}")
            self.tokens.append((match.lastgroup, match[0]))
            if len(self.tokens) > 128:
                raise ValueError("Разделите условие на более короткие части")
            pos = match.end()
        self.tokens.reverse()
        self.expression(1)
        if self.tokens:
            raise ValueError(f"Лишний элемент «{self.peek()}»")
        if not self.names:
            raise ValueError("Добавьте хотя бы один канал")

    def peek(self):
        return self.tokens[-1][1] if self.tokens else None

    def expression(self, minimum):
        if not self.tokens:
            raise ValueError("Ожидается имя канала или число")
        kind, token = self.tokens.pop()
        if token == "(":
            self.expression(1)
            if self.peek() != ")":
                raise ValueError("Пропущена закрывающая скобка")
            self.tokens.pop()
        elif token == "!":
            self.expression(8)
            self.code.append(("not", None))
        elif kind == "key":
            self.names.add(token)
            self.code.append(("key", token))
        elif kind == "number":
            if "x" in token.lower():
                value = int(token, 16)
            elif "." in token or "e" in token.lower():
                value = float(token)
                if not math.isfinite(value):
                    raise ValueError("Число вне диапазона")
            else:
                value = int(token)
            self.code.append(("const", value))
        else:
            raise ValueError(f"Ожидалось имя или число вместо «{token}»")
        compared = False
        while self.peek() in _OPERATORS:
            priority, fn = _OPERATORS[self.peek()]
            if priority < minimum:
                break
            if priority >= 6 and compared:
                raise ValueError("Разделяйте сравнения оператором &&")
            compared = priority >= 6
            self.tokens.pop()
            self.expression(priority + 1)
            self.code.append(("binary", fn))


class Trigger:
    def __init__(self, config):
        text = config.get("expression", "")
        if not isinstance(text, str) or len(text) > 512:
            raise ValueError("Допустимо не более 512 символов")
        self.expression = " ".join(text.split())
        parser = _Parser(self.expression) if self.expression else None
        self.names = frozenset(parser.names if parser else ())
        self.code = parser.code if parser else []
        self.reset()

    def reset(self):
        self.active = False

    def check(self, values):
        if not self.code:
            return None
        stack = []
        try:
            for op, arg in self.code:
                if op == "key":
                    sample = values[arg]
                    if not isinstance(sample, (int, float)) or not math.isfinite(
                        sample
                    ):
                        return None
                    stack.append(sample)
                elif op == "const":
                    stack.append(arg)
                elif op == "not":
                    stack[-1] = not stack[-1]
                else:
                    b = stack.pop()
                    stack[-1] = arg(stack[-1], b)
        except (KeyError, TypeError, OverflowError):
            # Do not rearm on an incomplete or incompatible sample.
            return None
        previous = self.active
        self.active = bool(stack[0])
        if self.active and not previous:
            readings = ", ".join(f"{key}={values[key]}" for key in sorted(self.names))
            return f"{self.expression} • {readings}"
        return None


class TriggerDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Условный триггер")
        self.setMinimumWidth(530)
        cfg = parent.trigger_config
        layout = QVBoxLayout(self)
        self.enabled = QCheckBox("Отмечать выполнение условия в журнале аномалий")
        self.enabled.setChecked(bool(cfg.get("expression")))
        layout.addWidget(self.enabled)
        self.input = QLineEdit(cfg.get("expression", ""))
        self.input.setPlaceholderText("temperature > 26 && counter > 0")
        self.input.setMaxLength(512)
        layout.addWidget(self.input)
        self.channels = QComboBox()
        self.channels.addItems(
            sorted(
                {
                    f"{group}.{key}" if group else key
                    for group, key, p in parent.plan
                    if not p.aggregate
                }
            )
        )
        row = QHBoxLayout()
        row.addWidget(self.channels, 1)
        insert = QPushButton("Вставить канал")
        insert.setEnabled(bool(self.channels.count()))
        insert.clicked.connect(self.insert)
        row.addWidget(insert)
        layout.addLayout(row)
        hint = QLabel(
            "Включите анализ и запись. Все каналы должны быть в одной выборке. "
            "Первое совпадение создаёт событие. Повтор возможен после ложного результата. "
            "Для проверки бита используйте (GPIOA.IDR & 0x4) != 0."
        )
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.PlainText)
        layout.addWidget(hint)
        self.halt = QCheckBox("Запросить остановку ядра при обычной записи")
        self.halt.setChecked(bool(cfg.get("halt")))
        layout.addWidget(self.halt)
        warning = QLabel(
            "Остановка происходит после опроса. Она нарушает тайминги, может вызвать "
            "сброс watchdog и оставить оборудование в опасном состоянии. "
            "Используйте только на подготовленном стенде."
        )
        warning.setWordWrap(True)
        layout.addWidget(warning)
        self.warning = warning
        self.feedback = QLabel()
        self.feedback.setWordWrap(True)
        self.feedback.setTextFormat(Qt.PlainText)
        layout.addWidget(self.feedback)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Save).setText("Сохранить")
        self.buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        self.buttons.rejected.connect(self.reject)
        self.buttons.accepted.connect(self.save)
        layout.addWidget(self.buttons)
        self.enabled.toggled.connect(self.validate)
        self.halt.toggled.connect(self.validate)
        self.input.textChanged.connect(self.validate)
        self.input.textEdited.connect(lambda _: self.enabled.setChecked(True))
        self.validate()

    def insert(self):
        self.enabled.setChecked(True)
        self.input.insert(self.channels.currentText())
        self.input.setFocus()

    def validate(self):
        enabled = self.enabled.isChecked()
        self.halt.setEnabled(enabled)
        self.warning.setVisible(enabled and self.halt.isChecked())
        try:
            if enabled:
                trigger = Trigger({"expression": self.input.text()})
                if not trigger.names:
                    raise ValueError("Введите условие")
                missing = trigger.names - {
                    self.channels.itemText(i) for i in range(self.channels.count())
                }
                if missing:
                    raise ValueError(
                        "Добавьте в наблюдение • " + ", ".join(sorted(missing))
                    )
                self.feedback.setText("Условие проверено")
            else:
                self.feedback.setText("Триггер выключен")
            self.buttons.button(QDialogButtonBox.Save).setEnabled(True)
            return True
        except ValueError as e:
            self.buttons.button(QDialogButtonBox.Save).setEnabled(False)
            self.feedback.setText(str(e))
            return False

    def save(self):
        if self.validate():
            self.parent().trigger_config = (
                {"expression": self.input.text().strip(), "halt": self.halt.isChecked()}
                if self.enabled.isChecked()
                else {}
            )
            self.accept()
