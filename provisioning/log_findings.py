"""Look through Monitor log samples and point out what is unusual, in plain words.

find(view) takes [(hostname, samples)] (samples as metrics.load_log() returns them, oldest first) and
returns a list of findings, newest first. A finding is a dict:
    level  'bad', 'warn' or 'info'
    start  datetime of the first reading involved, end: of the last one
    pis    the Pis involved
    text   one sentence for the user
Pure functions only, so it can be tested without a window.
"""
from __future__ import annotations

import statistics
from datetime import timedelta

from provisioning import metrics

NOW_MASK = 0b1111                 # under-voltage, frequency capped, throttled, soft temperature limit
PAST_MASK = 0b1111 << 16          # the same, "since boot"
TEMP_JUMP = 10.0                  # C between two readings
HOT_OUTLIER = 8.0                 # C above the median of the other Pis
RAM_WARN, RAM_BAD = 80.0, 90.0
RAM_CLIMB = 15.0                  # percentage points from the first to the last fifth of the period
LOG_GAP_MIN = timedelta(minutes=5)
LEVEL_ORDER = {"bad": 0, "warn": 1, "info": 2}


def _t(dt):
    return dt.strftime("%d/%m %H:%M")


def _span(start, end):
    if end is None or end == start:
        return f"at {_t(start)}"
    if start.date() == end.date():
        return f"from {_t(start)} to {end:%H:%M}"
    return f"from {_t(start)} to {_t(end)}"


def _duration(start, end):
    minutes = round((end - start).total_seconds() / 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 90:
        return f"{minutes} min"
    hours = minutes / 60
    return f"{hours:.1f} h" if hours < 48 else f"{hours / 24:.1f} days"


def _flags(value, past=False):
    table = metrics.PAST_FLAGS if past else metrics.NOW_FLAGS
    names = [name for bit, name in table if value >> bit & 1]
    return ", ".join(names) if names else "power problem"


def _names(pis, everyone=None, limit=8):
    """'rpi-01, rpi-02 and rpi-03'. A long list is shortened, as 'all except ...' when that is shorter."""
    pis = sorted(pis)
    if len(pis) == 1:
        return pis[0]
    if len(pis) > limit:
        rest = sorted(set(everyone or []) - set(pis))
        if everyone and 0 < len(rest) <= 3:
            return f"{len(pis)} Pis: all except {_names(rest)}"
        return f"{len(pis)} Pis: " + ", ".join(pis[:limit - 2]) + f" and {len(pis) - (limit - 2)} more"
    return ", ".join(pis[:-1]) + " and " + pis[-1]


def _interval(samples):
    gaps = [(b["dt"] - a["dt"]).total_seconds() for a, b in zip(samples, samples[1:])]
    gaps = [g for g in gaps if g > 0]
    return statistics.median(gaps) if gaps else 60.0


def _runs(samples, test):
    """Consecutive runs of samples for which test(sample) is true: [(first index, last index)]."""
    runs, start = [], None
    for i, s in enumerate(samples):
        if test(s):
            if start is None:
                start = i
        elif start is not None:
            runs.append((start, i - 1))
            start = None
    if start is not None:
        runs.append((start, len(samples) - 1))
    return runs


def _finding(level, start, end, pis, text, kind="", **extra):
    item = {"level": level, "start": start, "end": end, "pis": list(pis), "text": text, "kind": kind}
    item.update(extra)
    return item


def _past(s):
    return (s.get("throttled_value") or 0) & PAST_MASK if s["ok"] else None


def pi_findings(name, samples):
    """Findings for one Pi."""
    out = []
    if not samples:
        return out
    interval = _interval(samples)
    gap_limit = timedelta(seconds=max(3 * interval, interval + 30))

    # Did not answer.
    if not any(s["ok"] for s in samples):
        why = sorted({s["status"] for s in samples if s["status"]})
        reason = f" ({'; '.join(why)})" if why else ""
        out.append(_finding("bad", samples[0]["dt"], samples[-1]["dt"], [name],
                            f"did not answer once in this period, {len(samples)} readings{reason}. "
                            f"Is it switched on, on the network and listed with the right IP?", "never"))
        return out
    for a, b in _runs(samples, lambda s: not s["ok"]):
        first, last = samples[a], samples[b]
        count = b - a + 1
        why = sorted({s["status"] for s in samples[a:b + 1] if s["status"]})
        back = samples[b + 1] if b + 1 < len(samples) else None
        before = samples[a - 1] if a > 0 else None
        rebooted = (back is not None and before is not None and before["ok"] and back["ok"]
                    and _past(before) and not _past(back))
        if back is None:
            tail = "and has not answered since (last log row)"
        else:
            tail = f"answered again at {back['dt']:%H:%M}" + (", rebooted (its since-boot power flags were "
                                                               "cleared)" if rebooted else "")
        reason = f" ({'; '.join(why)})" if why else ""
        if count == 1:
            text = f"missed one reading at {_t(first['dt'])}{reason}, {tail}."
        else:
            text = (f"did not answer for {count} readings, {_duration(first['dt'], last['dt'])} "
                    f"{_span(first['dt'], last['dt'])}{reason}, {tail}.")
        # One missed reading now and then is normal on a busy network; it only counts as a warning when
        # the Pi came back rebooted.
        level = "bad" if count > 1 or back is None else "warn" if rebooted else "info"
        out.append(_finding(level, first["dt"], last["dt"], [name],
                            text, "missed", count=count, rebooted=rebooted, open=back is None))

    # Power problems at the moment of a reading.
    for a, b in _runs(samples, lambda s: s["ok"] and (s.get("throttled_value") or 0) & NOW_MASK):
        flags = 0
        for s in samples[a:b + 1]:
            flags |= s["throttled_value"] & NOW_MASK
        count = b - a + 1
        first, last = samples[a]["dt"], samples[b]["dt"]
        text = (f"reported {_flags(flags)} right now in {count} reading{'s' if count > 1 else ''} "
                f"{_span(first, last)}. Check the power supply and cable.")
        out.append(_finding("bad", first, last, [name], text, "power", flags=flags))

    # Changes between two readings that answered: new since-boot flags, cleared flags (reboot), jumps.
    prev, missed_between = None, False
    for s in samples:
        if not s["ok"]:
            missed_between = True
            continue
        if prev is not None:
            p_past, s_past = _past(prev), _past(s)
            new = s_past & ~p_past if s_past is not None and p_past is not None else 0
            now = (s.get("throttled_value") or 0) & NOW_MASK
            if new and not now:
                out.append(_finding("warn", prev["dt"], s["dt"], [name],
                                    f"had {_flags(new >> 16)} between {_t(prev['dt'])} and {s['dt']:%H:%M}, "
                                    f"between two readings (the Pi reports it as 'since boot').", "past"))
            if p_past and not s_past:
                if not missed_between:   # otherwise the 'did not answer' finding already says it
                    out.append(_finding("warn", prev["dt"], s["dt"], [name],
                                        f"rebooted between {_t(prev['dt'])} and {s['dt']:%H:%M} without "
                                        f"missing a reading (its since-boot power flags were cleared).", "reboot"))
            close = s["dt"] - prev["dt"] <= gap_limit
            if close and prev["temp"] is not None and s["temp"] is not None and \
                    abs(s["temp"] - prev["temp"]) >= TEMP_JUMP:
                out.append(_finding("warn", prev["dt"], s["dt"], [name],
                                    f"temperature jumped from {prev['temp']:.1f} to {s['temp']:.1f} C in "
                                    f"{_duration(prev['dt'], s['dt'])} at {_t(s['dt'])}.", "jump",
                                    values=(prev["temp"], s["temp"])))
        prev, missed_between = s, False

    # A jump followed by a jump back within a few readings is one spike.
    jumps = [f for f in out if f["kind"] == "jump"]
    for first, second in zip(jumps, jumps[1:]):
        if first.get("merged") or second["start"] - first["end"] > 3 * gap_limit:
            continue
        a, b = first["values"], second["values"]
        if (a[1] - a[0]) * (b[1] - b[0]) < 0:
            out.remove(first)
            out.remove(second)
            second["merged"] = True
            word = "spiked" if a[1] > a[0] else "dropped"
            out.append(_finding("warn", first["start"], second["end"], [name],
                                f"temperature {word} from {a[0]:.1f} to {a[1]:.1f} C and back to {b[1]:.1f} C "
                                f"{_span(first['start'], second['end'])}. A sensor glitch or a short burst of "
                                f"load.", "spike"))

    # Hot.
    for limit, level, word in ((metrics.TEMP_BAD, "bad", "throttles from here"),
                               (metrics.TEMP_WARN, "warn", "warm")):
        for a, b in _runs(samples, lambda s: s["ok"] and s["temp"] is not None and s["temp"] >= limit):
            run = samples[a:b + 1]
            if level == "warn" and all(s["temp"] >= metrics.TEMP_BAD for s in run):
                continue
            peak = max(s["temp"] for s in run)
            out.append(_finding(level, run[0]["dt"], run[-1]["dt"], [name],
                                f"was {limit:.0f} C or hotter ({word}) {_span(run[0]['dt'], run[-1]['dt'])}, "
                                f"up to {peak:.1f} C.", "hot"))

    # RAM.
    for limit, level in ((RAM_BAD, "bad"), (RAM_WARN, "warn")):
        for a, b in _runs(samples, lambda s: s["ok"] and s["ram_pct"] is not None and s["ram_pct"] >= limit):
            run = samples[a:b + 1]
            if level == "warn" and all(s["ram_pct"] >= RAM_BAD for s in run):
                continue
            peak = max(s["ram_pct"] for s in run)
            out.append(_finding(level, run[0]["dt"], run[-1]["dt"], [name],
                                f"used {limit:.0f} % of its RAM or more {_span(run[0]['dt'], run[-1]['dt'])}, "
                                f"up to {peak:.1f} %.", "ram"))
    ram = [s for s in samples if s["ok"] and s["ram_pct"] is not None]
    if len(ram) >= 20:
        fifth = len(ram) // 5
        head = statistics.fmean(s["ram_pct"] for s in ram[:fifth])
        tail = statistics.fmean(s["ram_pct"] for s in ram[-fifth:])
        if tail - head >= RAM_CLIMB:
            out.append(_finding("warn", ram[0]["dt"], ram[-1]["dt"], [name],
                                f"RAM use climbed from about {head:.0f} % to {tail:.0f} % over this period. "
                                f"A program on the Pi may be leaking memory.", "climb"))

    # Readings that came back without some values.
    for a, b in _runs(samples, lambda s: s["ok"] and s["status"].startswith("No data for")):
        run = samples[a:b + 1]
        out.append(_finding("warn", run[0]["dt"], run[-1]["dt"], [name],
                            f"answered but sent {run[0]['status'][0].lower() + run[0]['status'][1:]} "
                            f"{_span(run[0]['dt'], run[-1]['dt'])} ({len(run)} readings).", "nodata"))

    # Holes in the log itself (the Monitor page was not logging, or this PC was off).
    for a, b in zip(samples, samples[1:]):
        if b["dt"] - a["dt"] > max(gap_limit, LOG_GAP_MIN):
            out.append(_finding("info", a["dt"], b["dt"], [name],
                                f"has no log rows between {_t(a['dt'])} and {_t(b['dt'])} "
                                f"({_duration(a['dt'], b['dt'])}).", "gap"))
    return out


def fleet_findings(view):
    """Findings that compare the Pis with each other."""
    out = []
    means = {}
    for name, samples in view:
        temps = [s["temp"] for s in samples if s["ok"] and s["temp"] is not None]
        if len(temps) >= 3:
            means[name] = (statistics.fmean(temps), samples[0]["dt"], samples[-1]["dt"])
    if len(means) >= 3:
        for name, (mean, start, end) in means.items():
            others = statistics.median(m for n, (m, _s, _e) in means.items() if n != name)
            if mean - others >= HOT_OUTLIER:
                out.append(_finding("warn", start, end, [name],
                                    f"runs {mean - others:.0f} C hotter than the other Pis in this period "
                                    f"(average {mean:.1f} C, the others {others:.1f} C). Check its fan, case "
                                    f"or airflow.", "outlier"))
    return out


def _merge_together(findings, kind, tolerance, describe, total):
    """total: (names of the Pis that answered at least once, names of all Pis in the view)."""
    """Findings of one kind on different Pis that start within tolerance of each other become one
    finding: several Pis failing at once points at something they share."""
    mine = sorted((f for f in findings if f["kind"] == kind), key=lambda f: f["start"])
    rest = [f for f in findings if f["kind"] != kind]
    groups = []
    for f in mine:
        group = groups[-1] if groups else None
        if group and f["start"] - group[0]["start"] <= tolerance and \
                f["pis"][0] not in {p for g in group for p in g["pis"]}:
            group.append(f)
        else:
            groups.append([f])
    for group in groups:
        # Two Pis that each miss one reading in the same minute can be chance; three or more, or longer
        # outages, are not.
        minor = all(g.get("count", 2) == 1 and not g.get("open") for g in group)
        if len(group) == 1 or (minor and len(group) < 3):
            rest.extend(group)
            continue
        pis = [g["pis"][0] for g in group]
        start = min(g["start"] for g in group)
        end = max(g["end"] for g in group)
        level = "bad" if any(g["level"] == "bad" for g in group) else "warn"
        rest.append(_finding(level, start, end, pis, describe(group, pis, start, end, total), kind + "-group",
                             parts=group))
    return rest


def _who(pis, everyone):
    names = _names(pis, everyone)
    return names if names.startswith(f"{len(pis)} Pis") else f"{len(pis)} Pis ({names})"


def _describe_missed(group, pis, start, end, total):
    alive, everyone = total
    every = len(alive) > 2 and set(alive) <= set(pis)
    who = f"All {len(pis)} Pis that were answering" if every else _who(pis, everyone)
    hint = ("The network, the switch, the power of the whole setup or this PC is the likely cause." if every
            else "Do they share a power supply, cable or switch?")
    text = f"{who} stopped answering at the same time, {_span(start, end)}. {hint}"
    rebooted = [g["pis"][0] for g in group if g.get("rebooted")]
    if rebooted:
        text += f" {_names(rebooted, everyone)} came back rebooted."
    open_ = [g["pis"][0] for g in group if g.get("open")]
    if open_ and len(open_) == len(pis):
        text += " None of them answered again before the last log row."
    elif open_:
        text += f" Still not answering at the last log row: {_names(open_, everyone)}."
    return text


def _describe_never(group, pis, start, end, total):
    return (f"{_who(pis, total[1])} did not answer once in this period. Are they switched on, on the network "
            f"and listed with the right IP?")


def _describe_power(group, pis, start, end, total):
    flags = 0
    for g in group:
        flags |= g.get("flags", 0)
    return (f"{_who(pis, total[1])} reported {_flags(flags)} at the same time, {_span(start, end)}. "
            f"Do they share a power supply?")


def _describe_reboot(group, pis, start, end, total):
    return (f"{_who(pis, total[1])} rebooted at about the same time, {_span(start, end)}. "
            f"A short power cut on a shared supply?")


def find(view):
    """All findings for [(hostname, samples)], most recent first; problems before warnings before info
    when they start at the same moment."""
    findings = []
    intervals = []
    for name, samples in view:
        findings.extend(pi_findings(name, samples))
        if len(samples) > 1:
            intervals.append(_interval(samples))
    findings.extend(fleet_findings(view))
    step = statistics.median(intervals) if intervals else 60.0
    tolerance = timedelta(seconds=max(1.5 * step, 90))
    everyone = [n for n, samples in view if samples]
    alive = [n for n, samples in view if any(s["ok"] for s in samples)]
    total = (alive, everyone)
    findings = _merge_together(findings, "missed", tolerance, _describe_missed, total)
    findings = _merge_together(findings, "never", timedelta(days=3650), _describe_never, total)
    findings = _merge_together(findings, "power", tolerance, _describe_power, total)
    findings = _merge_together(findings, "reboot", tolerance, _describe_reboot, total)
    # A log gap that every Pi has is one fact about the Monitor page, not one per Pi.
    gaps = {}
    for f in [f for f in findings if f["kind"] == "gap"]:
        gaps.setdefault((f["start"].replace(second=0), f["end"].replace(second=0)), []).append(f)
    for key, group in gaps.items():
        if len(group) > 1:
            for g in group:
                findings.remove(g)
            pis = [g["pis"][0] for g in group]
            who = "any Pi" if len(pis) == len(everyone) else _names(pis, everyone)
            findings.append(_finding("info", group[0]["start"], group[0]["end"], pis,
                                     f"No log rows for {who} between {_t(group[0]['start'])} and "
                                     f"{_t(group[0]['end'])} ({_duration(group[0]['start'], group[0]['end'])}): "
                                     f"the Monitor page was not logging.", "gap-group"))
    findings.sort(key=lambda f: (-f["start"].timestamp(), LEVEL_ORDER[f["level"]]))
    return findings


def summary(findings):
    """Short text for the header: how many problems and warnings."""
    bad = sum(1 for f in findings if f["level"] == "bad")
    warn = sum(1 for f in findings if f["level"] == "warn")
    if not bad and not warn:
        return "Nothing unusual found in this period."
    parts = []
    if bad:
        parts.append(f"{bad} problem{'s' if bad > 1 else ''}")
    if warn:
        parts.append(f"{warn} warning{'s' if warn > 1 else ''}")
    return " and ".join(parts) + " found in this period, see Findings."
