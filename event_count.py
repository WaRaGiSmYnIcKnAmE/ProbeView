"""Count distinct firmware event numbers, never infer events from poll rate."""

from dataclasses import dataclass


def width(point):
    if point and not point.bits and point.fmt in ("B", "H", "I"):
        return point.size * 8


def validate(config, watch):
    if config == {}:
        return {}
    if isinstance(config, dict) and set(config) == {"name", "bits"}:
        name, bits = config["name"], config["bits"]
        if (
            isinstance(name, str)
            and type(bits) is int
            and bits in (8, 16, 32)
            and width(watch.get(name)) == bits
        ):
            return dict(config)
    raise ValueError(
        "Для контроля пропусков нужна наблюдаемая переменная uint8_t, uint16_t или uint32_t"
    )


@dataclass
class EventCount:
    name: str
    bits: int
    previous: int | None = None
    observed: int = 0
    missed: int = 0
    wraps: int = 0
    ambiguous: int = 0
    gaps: int = 0
    invalid: int = 0
    max_jump: int = 0

    def gap(self):
        self.previous = None
        self.gaps += 1

    def feed(self, rows):
        text = next(
            (v for group, _, name, _, v, _ in rows if not group and name == self.name),
            None,
        )
        modulus = 1 << self.bits
        try:
            value = int(text, 10)
            if not 0 <= value < modulus:
                raise ValueError
        except (ValueError, TypeError):
            self.invalid += 1
            self.previous = None
            return
        old, self.previous = self.previous, value
        if old is None or old == value:
            return
        jump = (value - old) % modulus
        if jump >= modulus // 2:
            self.ambiguous += 1
            return
        if value < old:
            # Even a plausible wrap could be a reboot. Suppress overall percentage.
            self.wraps += 1
        self.observed += 1
        self.missed += jump - 1
        self.max_jump = max(self.max_jump, jump)

    def brief(self):
        if self.invalid or self.gaps or self.ambiguous or self.wraps:
            return f"Пропуски по участкам ≈ {self.missed} • есть неопределённость"
        if not self.observed:
            return "Ожидание изменения счётчика"
        # Truncate rather than round 99.999% up to 100%.
        hundredths = 10000 * self.observed // (self.observed + self.missed)
        return f"Пропуски {self.missed} • охват номеров {hundredths // 100}.{hundredths % 100:02d}%"

    def report(self):
        return "\n".join(
            [
                f"Счётчик событий МК • {self.name} • {self.bits} бит",
                self.brief(),
                f"Видимых приращений {self.observed} • расчётных событий {self.observed + self.missed} • наибольший шаг {self.max_jump}",
                f"Возможных переполнений {self.wraps} • сбросов или неоднозначных скачков {self.ambiguous}",
                f"Разрывов связи {self.gaps} • кадров без корректного счётчика {self.invalid}",
                "Первый отсчёт каждого участка задаёт базу. Интервалы без связи исключены.",
                "Оценка относится к номерам при шаге +1 за событие, а не к содержимому событий.",
            ]
        )


def configure(parent):
    from PySide6.QtWidgets import QInputDialog

    items = [("Выключено", {})]
    for name, p in parent.watch.items():
        bits = width(p)
        if bits:
            items.append((f"{name} • {bits} бит", {"name": name, "bits": bits}))
    if len(items) == 1:
        parent.status.setText(
            "Добавьте в таблицу переменную uint8_t, uint16_t или uint32_t"
        )
        return
    selected = next(
        (i for i, (_, cfg) in enumerate(items) if cfg == parent.coverage_config), 0
    )
    choice, ok = QInputDialog.getItem(
        parent,
        "Контроль пропусков",
        "Выберите переменную, растущую на 1 за каждое событие МК.\nПервое значение задаёт базу. Итоги сохраняются в coverage.txt.",
        [label for label, _ in items],
        selected,
        False,
    )
    if ok:
        parent.coverage_config = dict(items)[choice]
        parent.controls()
        parent.status.setText(f"Контроль пропусков • {choice}")
