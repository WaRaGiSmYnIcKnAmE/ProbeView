"""Local, explainable anomaly detection. All mutable state belongs to the recorder."""

from collections import Counter, deque
from datetime import datetime
import json
import math
from statistics import median
import time
from xml.sax.saxutils import escape


def channel(group, name):
    return f"{group}.{name}" if group else name


def number(text):
    try:
        return int(text)
    except ValueError:
        return float(text)


class Signal:
    def __init__(self, n, rule):
        self.n = n
        self.rule = rule
        self.training = []
        self.profile = None
        self.reset()

    def reset(self):
        self.last = self.changed = None
        self.active = set()

    def exclude_pause(self, duration):
        if self.changed is not None:
            self.changed += duration

    def learn(self):
        steps, periods, values = zip(*self.training)
        typical = median(periods)
        jitter = median(abs(t - typical) for t in periods)
        self.period = (
            typical
            if typical > 0
            and jitter <= typical * 0.15
            and max(periods) <= typical * 1.6
            else None
        )
        self.counter = all(d > 0 for d in steps) and all(
            isinstance(v, int) for v in values
        )
        deltas = [abs(d) for d in steps]
        center = median(deltas)
        mad = median(abs(d - center) for d in deltas)
        self.jump = max(center * 3, center + 8 * mad, max(deltas))
        self.edges = {(v - d, v) for d, _, v in self.training}
        self.discrete = (
            all(isinstance(v, int) for v in values) and len(self.edges) <= self.n // 3
        )
        self.profile = {
            "период": self.period,
            "порог скачка": self.jump,
            "растущий счётчик": self.counter,
            "переходы": sorted(self.edges) if self.discrete else [],
        }
        self.training.clear()

    def check_time(self, now):
        if self.changed is None:
            return []
        limit = self.rule.get("timeout")
        if not limit and self.profile and self.period:
            limit = 1.75 * self.period
        if limit and now - self.changed >= limit and "pause" not in self.active:
            self.active.add("pause")
            return [
                (
                    "Пауза",
                    f"Нет изменения {now - self.changed:.3f} с, порог {limit:.3f} с",
                )
            ]
        return []

    def observe(self, v, now, values):
        out = []
        rule = self.rule

        def alarm(key, title, condition, reason):
            if condition:
                if key not in self.active:
                    out.append((title, reason))
                self.active.add(key)
            else:
                self.active.discard(key)

        invalid = not math.isfinite(v)
        alarm("invalid", "Некорректное число", invalid, str(v))
        if invalid:
            self.last = self.changed = None
            return out
        if "allowed" in rule:
            alarm(
                "enum",
                "Значение вне списка Keil",
                v not in rule["allowed"],
                f"{v} • допустимы {rule['allowed']}",
            )
        low, high = rule.get("low"), rule.get("high")
        other = rule.get("when")
        enabled = not other or values.get(other) == rule.get("equals")
        suffix = f" при {other} = {values[other]}" if other and enabled else ""
        if low is not None:
            alarm("low", "Ниже минимума", enabled and v < low, f"{v} < {low}{suffix}")
        if high is not None:
            alarm(
                "high", "Выше максимума", enabled and v > high, f"{v} > {high}{suffix}"
            )
        if self.last is None:
            self.last, self.changed = v, now
            return out
        out.extend(self.check_time(now))
        if v == self.last:
            return out
        prev = self.last
        d = v - prev
        dt = now - self.changed
        self.last, self.changed = v, now
        self.active.discard("pause")
        if not math.isfinite(d):
            return out
        detail = f"{prev} → {v}"
        if rule.get("counter") and d < 0:
            out.append(("Снижение счётчика", detail))
        if "step" in rule and abs(d) > rule["step"]:
            out.append(("Скачок", f"{detail}, порог {rule['step']}"))
        if self.profile:
            if self.counter and d < 0 and not rule.get("counter"):
                out.append(
                    ("Возможный сброс", detail + ", при обучении счётчик только рос")
                )
            elif self.discrete and (prev, v) not in self.edges:
                out.append(("Новый переход", detail + ", не встречался при обучении"))
            elif "step" not in rule and abs(d) > self.jump:
                out.append(("Необычный скачок", f"{detail}, порог {self.jump:g}"))
            if self.period and dt < 0.45 * self.period:
                out.append(
                    ("Раннее изменение", f"{dt:.3f} с, обычно {self.period:.3f} с")
                )
        elif self.n:
            self.training.append((d, dt, v))
            if len(self.training) >= self.n:
                self.learn()
        return out


class Analysis:
    def __init__(self, path, config, stream, clock=time.monotonic):
        self.path, self.config, self.stream, self.clock = path, config, stream, clock
        self.start = clock()
        self.started = self.stamp()
        self.signals = {}
        self.counts = Counter()
        from triggers import Trigger

        self.condition = Trigger(config.get("trigger", {}))
        self.triggered = False
        self.gaps = 0
        self.coverage = None
        self.total = self.trained = self.samples = 0
        self.recent = ()
        self.history = deque(maxlen=20000)
        self.incident = None
        self.last_tick = self.start
        self.cooldown = {}
        self.suppressed = 0
        self.graph = []
        self.stream.write("time\tchannel\ttype\treason\n")
        (path / "rules.json").write_text(
            json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @staticmethod
    def stamp():
        return datetime.now().astimezone().isoformat(timespec="milliseconds")

    def status(self):
        return f"Аномалии {self.total}  •  Обучено {self.trained}/{len(self.signals)}  •  Разрывы {self.gaps}"

    def event(self, key, kind, reason, now, stamp):
        if kind != "Условие" and now - self.cooldown.get((key, kind), -math.inf) < 5:
            self.suppressed += 1
            return
        self.cooldown[key, kind] = now
        line = f"{stamp}\t{key}\t{kind}\t{reason}\n"
        self.stream.write(line)
        self.recent = (line,) + self.recent[:99]
        if kind == "Разрыв связи":
            return
        self.total += 1
        self.counts[key, kind] += 1
        if self.incident is None:
            folder = self.path / f"Anomaly_{self.total:05d}"
            folder.mkdir()
            self.trigger = now
            self.focus = key
            self.graph = []
            with (folder / "before.txt").open("w", encoding="utf-8") as f:
                for t, k, v, line0 in self.history:
                    if t >= now - 60:
                        f.write(line0)
                        if k == key:
                            self.graph.append((t - now, v))
            self.after = (folder / "after.txt").open("w", encoding="utf-8")
            self.incident = folder
        with (self.incident / "report.txt").open("a", encoding="utf-8") as out:
            out.write(line)

    def finish_incident(self):
        if self.incident is None:
            return
        self.after.close()
        if self.graph:
            lo = min(v for _, v in self.graph)
            hi = max(v for _, v in self.graph)
            scale = max(abs(lo), abs(hi), 1)
            spread = (hi / scale - lo / scale) or 1
            coords = " ".join(
                f"{630 + 10 * t:.1f},{235 - 180 * (v / scale - lo / scale) / spread:.2f}"
                for t, v in self.graph
            )
            svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="960" height="280">
<rect width="100%" height="100%" fill="#101825"/>
<g fill="#e1edf7" font-family="sans-serif" font-size="15"><text x="30" y="27">{escape(self.focus)}  •  min {lo}   max {hi}</text>
<text x="30" y="265">−60 с</text><text x="630" y="265">Событие</text><text x="890" y="265">+30 с</text></g>
<path d="M630 40V242" stroke="#ff9666"/><polyline fill="none" stroke="#24ceae" stroke-width="2" points="{coords}"/></svg>'''
            (self.incident / "graph.svg").write_text(svg, encoding="utf-8")
        from cause import explain

        try:
            (self.incident / "causes.txt").write_text(
                explain(self.incident), encoding="utf-8"
            )
        except (ValueError, OSError, OverflowError) as error:
            self.stream.write(f"{self.stamp()}\tReport\tОшибка отчёта\t{error}\n")
        self.incident = None

    def gap(self, reason):
        self.condition.reset()
        self.gaps += 1
        if self.coverage:
            self.coverage.gap()
        self.finish_incident()
        self.history.clear()
        self.cooldown.clear()
        for signal in self.signals.values():
            signal.reset()
        self.event("SWD", "Разрыв связи", reason, self.clock(), self.stamp())

    def tick(self, now=None):
        if now is None:
            now = self.clock()
        if now - self.last_tick < 0.1:
            return
        self.last_tick = now
        if self.incident and now - self.trigger >= 30:
            self.finish_incident()
        for key, signal in self.signals.items():
            for kind, reason in signal.check_time(now):
                self.event(key, kind, reason, now, self.stamp())

    def feed(self, rows, now=None):
        if now is None:
            now = self.clock()
        if self.incident and now - self.trigger >= 30:
            self.finish_incident()
        values = {}
        stamps = {}
        for group, timestamp, name, _, value, _ in rows:
            stamps[channel(group, name)] = timestamp
            try:
                values[channel(group, name)] = number(value)
            except ValueError:
                continue
        self.samples += 1
        reason = self.condition.check(values)
        self.triggered = bool(reason)
        if reason:
            key = min(self.condition.names, default="Триггер")
            self.event(key, "Условие", reason, now, stamps.get(key, self.stamp()))
        for key, v in values.items():
            if key not in self.signals:
                self.signals[key] = Signal(
                    self.config["learn"], self.config["rules"].get(key, {})
                )
            signal = self.signals[key]
            learning = not signal.profile
            for kind, reason in signal.observe(v, now, values):
                if signal.rule.get("origins"):
                    reason += " • Keil " + " • ".join(signal.rule["origins"])
                self.event(key, kind, reason, now, stamps[key])
            if learning and signal.profile:
                self.trained += 1
        for group, stamp, name, address, value, raw in rows:
            key = channel(group, name)
            if key not in values or not math.isfinite(values[key]):
                continue
            line = f"{stamp}\t{key}\t{address}\t{value}\t{raw}\n"
            self.history.append((now, key, values[key], line))
            if self.incident:
                self.after.write(line)
                if key == self.focus and len(self.graph) < 40000:
                    self.graph.append((now - self.trigger, values[key]))

    def close(self):
        self.finish_incident()
        summary = [
            self.started,
            self.status(),
            f"Длительность {self.clock() - self.start:.1f} с • выборок {self.samples}",
            f"Повторы за 5 с, объединённые с предыдущим событием • {self.suppressed}",
        ]
        if self.coverage:
            summary.append(self.coverage.report())
        summary.extend(
            f"{k} • {kind} • {n}" for (k, kind), n in self.counts.most_common()
        )
        (self.path / "summary.txt").write_text("\n".join(summary), encoding="utf-8")
        profiles = {
            k: s.profile or {"изменений": len(s.training)}
            for k, s in self.signals.items()
        }
        (self.path / "profiles.json").write_text(
            json.dumps(profiles, ensure_ascii=False, indent=2), encoding="utf-8"
        )
