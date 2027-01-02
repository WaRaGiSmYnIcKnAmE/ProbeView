"""Portable watch lists. Resolve symbols from trusted local project files only."""

import hashlib
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from PySide6.QtWidgets import QFileDialog, QMessageBox

from analysis_engine import channel
from symbols import load_svd, load_symbols
from triggers import Trigger

LIMIT = 4 * 1024 * 1024
FILTER = "Профиль ProbeView (*.pv.json)"


def require(ok, message="Некорректный профиль ProbeView"):
    if not ok:
        raise ValueError(message)


def names(items):
    return isinstance(items, list) and all(isinstance(n, str) and n for n in items)


def number(n):
    return type(n) in (float, int) and math.isfinite(n)


def rules(data, project=False):
    require(isinstance(data, dict))
    for rule in data.values():
        require(isinstance(rule, dict))
        for key, v in rule.items():
            if key == "origins" and project:
                require(names(v))
            elif key == "allowed" and project:
                require(isinstance(v, list) and all(map(number, v)))
            elif key == "counter":
                require(type(v) is bool)
            elif key == "when":
                require(isinstance(v, str) and v and "equals" in rule)
            else:
                require(
                    key in ("low", "high", "step", "timeout", "equals") and number(v)
                )
                if key in ("step", "timeout"):
                    require(v > 0)
        require(rule.get("low", -math.inf) <= rule.get("high", math.inf))
        require(("when" in rule) == ("equals" in rule))


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source(path, base):
    if not path:
        return None
    p = Path(path).resolve()
    name = p.relative_to(base) if p.is_relative_to(base) else p
    return {"file": name.as_posix(), "sha256": fingerprint(p)}


def validate_selection(d, watch, blocks):
    keys = {n for n, p in watch.items() if not p.aggregate}
    keys.update(channel(g, n) for g in d["peripherals"] for n in blocks[g])
    trigger = Trigger({"expression": d["trigger"]})
    require(trigger.names <= keys, "Для триггера нужны дополнительные каналы")
    coverage = d.get("coverage", {})
    require(isinstance(coverage, dict))
    if coverage:
        from event_count import validate

        coverage = validate(coverage, watch)
    return trigger, coverage


def save(window, path):
    path = Path(path).absolute()
    require(path.name.lower().endswith(".pv.json"), "Укажите расширение .pv.json")
    demo = window.demo.isChecked()
    axf, svd = ("", "") if demo else window.sources[:2]
    data = {
        "format": "ProbeView/1",
        "demo": demo,
        "axf": source(axf, path.parent),
        "svd": source(svd, path.parent),
        "keil": [] if demo else window.sources[2:],
        "project_rules": {} if demo else window.project_rules,
        "watch": list(window.watch),
        "peripherals": window.selected(),
        "analysis": window.config,
        "trigger": Trigger(window.trigger_config).expression,
        "interval": window.interval.value(),
        "adapter": window.adapter.currentData(),
        "coverage": getattr(window, "coverage_config", {}),
    }
    validate_selection(data, window.watch, window.blocks)
    payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode()
    require(len(payload) <= LIMIT, "Профиль больше 4 МиБ")
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(payload)
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def resolve(spec, base, extensions):
    if spec is None:
        return ""
    require(isinstance(spec, dict))
    name = spec.get("file")
    require(isinstance(name, str) and not name.replace("\\", "/").startswith("//"))
    p = (base / name).resolve()
    require(p.suffix.lower() in extensions and p.is_file(), f"Проверьте файл {p}")
    require(
        fingerprint(p) == spec.get("sha256"),
        f"Файл изменился • {p.name}. Загрузите его вручную и сохраните новый профиль.",
    )
    return str(p)


def restore(w, path):
    require(
        not (w.device or w.pending or w.capture or w.log), "Сначала отключите отладчик"
    )
    path = Path(path).absolute()
    with path.open("rb") as f:
        raw = f.read(LIMIT + 1)
    require(len(raw) <= LIMIT, "Профиль больше 4 МиБ")
    d = json.loads(raw)
    require(isinstance(d, dict) and d.get("format") == "ProbeView/1")
    demo = w.demo.isChecked()
    require(
        d.get("demo") is demo,
        "Выберите соответствующий режим • демонстрация или работа с платой",
    )
    require(names(d["keil"]) and len(d["keil"]) in (0, 2))
    cfg = d["analysis"]
    require(isinstance(cfg, dict) and set(cfg) == {"enabled", "learn", "rules"})
    require(
        type(cfg["enabled"]) is bool
        and type(cfg["learn"]) is int
        and 8 <= cfg["learn"] <= 1000
    )
    rules(cfg["rules"])
    rules(d["project_rules"], True)
    require(names(d["watch"]) and names(d["peripherals"]))
    require(
        type(d["interval"]) is int
        and w.interval.minimum() <= d["interval"] <= w.interval.maximum()
    )
    require(isinstance(d["adapter"], str))
    index = w.adapter.findData(d["adapter"])
    require(index >= 0, "Неизвестный адаптер")
    if demo:
        symbols, blocks = w.symbols, w.blocks
    else:
        axf = resolve(d["axf"], path.parent, (".axf", ".elf"))
        svd = resolve(d["svd"], path.parent, (".svd", ".xml"))
        symbols = load_symbols(axf) if axf else {}
        blocks = load_svd(svd) if svd else {}
    require(set(d["watch"]) <= symbols.keys(), "Переменные не найдены в AXF")
    require(set(d["peripherals"]) <= blocks.keys(), "Периферия не найдена в SVD")
    watch = {n: symbols[n] for n in d["watch"]}
    trigger, coverage = validate_selection(d, watch, blocks)
    # No UI changes before the entire profile and its sources are validated.
    if not demo:
        w.sources = [axf, svd, *d["keil"]]
        w.project_rules = d["project_rules"]
        w.axf_label.setText(Path(axf).name or "Файл Keil")
        w.svd_label.setText(Path(svd).name or "Регистры МК")
        w.read_config()
        w.adapter.setCurrentIndex(index)
    w.config = cfg
    w.trigger_config = (
        {"expression": trigger.expression, "halt": False} if trigger.expression else {}
    )
    for control in (w.hardware, w.reset, w.ring, w.cpu_action):
        control.setChecked(False)
    w.interval.setValue(d["interval"])
    w.symbols, w.blocks, w.watch = symbols, blocks, watch
    w.live.clear()
    w.collapsed.clear()
    if hasattr(w, "coverage_config"):
        w.coverage_config = coverage
    w.populate(d["peripherals"])


def install(window, tools):
    menu = tools.addMenu("Профиль проекта")
    load = menu.addAction("Открыть профиль…")
    write = menu.addAction("Сохранить профиль как…")

    def choose(saving):
        try:
            if saving:
                path, _ = QFileDialog.getSaveFileName(
                    window, "Сохранить профиль", "project.pv.json", FILTER
                )
                if not path:
                    return
                if not path.lower().endswith(".pv.json"):
                    path += ".pv.json"
                    if (
                        Path(path).exists()
                        and QMessageBox.question(window, "Профиль", f"Заменить {path}?")
                        != QMessageBox.Yes
                    ):
                        return
                save(window, path)
                window.status.setText(f"Профиль сохранён • {path}")
            else:
                path, _ = QFileDialog.getOpenFileName(
                    window, "Открыть профиль", "", FILTER
                )
                if path:
                    restore(window, path)
                    window.status.setText(
                        f"Профиль • {Path(path).name} • Сброс и остановка МК выключены"
                    )
        except Exception as error:  # noqa: BLE001 - catch third party parser failures at the Qt boundary
            QMessageBox.warning(
                window,
                "Профиль проекта",
                f"Проверьте профиль и файлы проекта.\n{error}",
            )

    load.triggered.connect(lambda: choose(False))
    write.triggered.connect(lambda: choose(True))
    menu.aboutToShow.connect(
        lambda: load.setEnabled(
            not (window.device or window.pending or window.capture or window.log)
        )
    )
