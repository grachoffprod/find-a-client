"""Восстановить утренние брифы за прошлые дни и отправить их в Telegram по очереди.

Берёт данные дашборда и архив погоды. Писем из почты здесь нет.
Даты: файл brief/history.flag, строка вида 2026-11-26..2026-12-09
"""
import os
import sys
import time
from datetime import date, datetime, timedelta

import httpx

from brief.run import PLACES, TZ, plural, rpc, send_tg, streak, tg_text, wmo


def local_day(v):
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(TZ).date().isoformat()
    except ValueError:
        return str(v)[:10]


def weather_days(c, a, b):
    lat = ",".join(str(p[1]) for p in PLACES)
    lon = ",".join(str(p[2]) for p in PLACES)
    out = {}
    for base in ("https://archive-api.open-meteo.com/v1/archive", "https://api.open-meteo.com/v1/forecast"):
        try:
            url = (f"{base}?latitude={lat}&longitude={lon}&start_date={a}&end_date={b}"
                   "&daily=temperature_2m_min,temperature_2m_max,weather_code,precipitation_sum,wind_speed_10m_max"
                   "&wind_speed_unit=ms&timezone=Europe%2FOslo")
            data = c.get(url, timeout=30).json()
            data = data if isinstance(data, list) else [data]
            f = lambda v: "?" if v is None else str(round(v)).replace("-", "−")
            for (name, *_), d in zip(PLACES, data):
                d = d["daily"]
                for i, day in enumerate(d["time"]):
                    if d["temperature_2m_min"][i] is None or day in out and len(out[day]) >= len(PLACES):
                        continue
                    s = f"{name}: {f(d['temperature_2m_min'][i])}…{f(d['temperature_2m_max'][i])} °C, {wmo(d['weather_code'][i] or 0)}"
                    if (d["wind_speed_10m_max"][i] or 0) > 10: s += f", ветер {round(d['wind_speed_10m_max'][i])} м/с"
                    if (d["precipitation_sum"][i] or 0) > 3: s += f", осадки {round(d['precipitation_sum'][i])} мм"
                    out.setdefault(day, []).append(s)
        except Exception as e:  # noqa: BLE001
            print("weather", base, e, file=sys.stderr)
    return out


def brief_for(day, data, wx):
    t = day.isoformat()
    cats = {c["id"]: c for c in data.get("categories") or []}
    dated = {i for i, c in cats.items() if c.get("dated")}
    accent = {i for i, c in cats.items() if c.get("accent")}
    existed = lambda x: not x.get("created") or local_day(x["created"]) <= t
    open_then = lambda x: existed(x) and (not x.get("done") or (local_day(x.get("doneAt")) or "9999") >= t)
    tasks = [x for x in data.get("tasks") or [] if x.get("category") in dated | accent]
    key = lambda x: ((x.get("due") or ""), (x.get("time") or "99"))
    line = lambda x: ((x["time"][:5] + " ") if x.get("time") else "") + x["title"]
    today_t = sorted([x for x in tasks if x.get("due") == t and existed(x)], key=key)
    over = sorted([x for x in tasks if x.get("due") and x["due"] < t and open_then(x)], key=key)
    week = (day + timedelta(days=7)).isoformat()
    soon = sorted([x for x in tasks if x.get("due") and t < x["due"] <= week and existed(x)], key=key)
    remind = [x for x in tasks if x.get("category") in accent and not x.get("due") and open_then(x)]

    secs = [("Погода", wx.get(t) or ["Прогноз не найден"])]
    if today_t: secs.append(("Сегодня", [line(x) + (" ✓" if x.get("done") and local_day(x.get("doneAt")) == t else "") for x in today_t]))
    if over: secs.append(("Просрочено", [f"{line(x)} (с {x['due'][8:10]}.{x['due'][5:7]})" for x in over]))
    if remind: secs.append(("Напоминания", [x["title"] for x in remind[:10]]))
    if soon: secs.append(("Ближайшие 7 дней", [f"{x['due'][8:10]}.{x['due'][5:7]} {line(x)}" for x in soon[:8]]))
    gl = []
    for g in data.get("goals") or []:
        if g.get("created") and local_day(g["created"]) > t: continue
        if g.get("done_at") and local_day(g["done_at"]) < t: continue
        s = g["title"]
        if g.get("due"):
            left = (date.fromisoformat(g["due"]) - day).days
            s += f": осталось {plural(left, 'день', 'дня', 'дней')}" if left > 0 else (": срок сегодня" if left == 0 else ": срок прошёл")
        gl.append(s)
    hl = []
    for h in data.get("habits") or []:
        if h.get("created") and local_day(h["created"]) > t: continue
        n = streak(h, day)
        hl.append(f"{h['title']}: {plural(n, 'день', 'дня', 'дней')} подряд" if n else f"{h['title']}: начни сегодня")
    if gl: secs.append(("Цели", gl))
    if hl: secs.append(("Привычки", hl))
    head = f"Было {plural(len(today_t), 'дело', 'дела', 'дел')} на день" + (f", просрочено {len(over)}" if over else "") + "."
    return head, secs


def main():
    token = os.environ.get("DASH_TOKEN", "")
    if not token:
        sys.exit("нет секрета DASH_TOKEN")
    rng = open("brief/history.flag", encoding="utf-8").read().strip().split("..")
    a, b = date.fromisoformat(rng[0]), date.fromisoformat(rng[1])
    with httpx.Client(timeout=30) as c:
        data = rpc(c, "get_brief_history_input", {"p_token": token})
        if not data:
            sys.exit("токен не подошёл")
        wx = weather_days(c, a.isoformat(), b.isoformat())
        d = a
        while d <= b:
            head, secs = brief_for(d, data, wx)
            send_tg(c, tg_text(d, head, secs, "Восстановлено по данным дашборда, без писем."))
            time.sleep(1.5)
            d += timedelta(days=1)


if __name__ == "__main__":
    main()
