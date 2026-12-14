"""Пересылка утреннего брифа в Telegram.

Бриф собирает облачная задача Claude (около 6:30) и кладёт в дашборд.
Этот скрипт без ИИ забирает его из базы и шлёт в Telegram, ПК не нужен.
Если брифа из Claude нет к 7:40, собирает короткую версию сам.
Секреты: DASH_TOKEN, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.
"""
import os
import re
import sys
from datetime import date, datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

import httpx

TZ = ZoneInfo("Europe/Oslo")
SB = "https://nxokrpuhnbcrwfmycygj.supabase.co/rest/v1/rpc"
KEY = "sb_publishable_ARnnrrUIN_VPWvrBkMR8rw_q1iGB_p8"  # публичный ключ, как в самом сайте
SITE = "https://dashmyboard.grachoff.workers.dev"
PLACES = [("Oslo", 59.91, 10.75), ("Drøbak", 59.66, 10.63)]


def plural(n, one, few, many):
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        w = one
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        w = few
    else:
        w = many
    return f"{n} {w}"


def wmo(c):
    if c == 0: return "ясно"
    if c <= 2: return "малооблачно"
    if c == 3: return "облачно"
    if c <= 48: return "туман"
    if c <= 57: return "морось"
    if c in (66, 67): return "ледяной дождь"
    if c <= 67: return "дождь"
    if c <= 77: return "снег"
    if c <= 82: return "ливень"
    if c <= 86: return "снегопад"
    return "гроза"


def rpc(client, fn, body):
    r = client.post(f"{SB}/{fn}", json=body, headers={"apikey": KEY, "Authorization": f"Bearer {KEY}"})
    r.raise_for_status()
    return r.json()


def weather(client):
    lat = ",".join(str(p[1]) for p in PLACES)
    lon = ",".join(str(p[2]) for p in PLACES)
    url = ("https://api.open-meteo.com/v1/forecast?latitude=" + lat + "&longitude=" + lon +
           "&daily=temperature_2m_min,temperature_2m_max,weather_code,precipitation_sum,wind_speed_10m_max"
           "&wind_speed_unit=ms&timezone=Europe%2FOslo&forecast_days=1")
    for _ in range(2):
        try:
            data = client.get(url, timeout=20).json()
            data = data if isinstance(data, list) else [data]
            out = []
            for (name, *_), d in zip(PLACES, data):
                d = d["daily"]
                f = lambda v: str(round(v)).replace("-", "−")
                s = f"{name}: {f(d['temperature_2m_min'][0])}…{f(d['temperature_2m_max'][0])} °C, {wmo(d['weather_code'][0])}"
                if d["wind_speed_10m_max"][0] > 10: s += f", ветер {round(d['wind_speed_10m_max'][0])} м/с"
                if d["precipitation_sum"][0] > 3: s += f", осадки {round(d['precipitation_sum'][0])} мм"
                out.append(s)
            return out
        except Exception as e:  # noqa: BLE001
            err = e
    print("weather failed:", err, file=sys.stderr)
    return ["Прогноз не найден"]


def kept(h, d):
    b = h.get("base") or {}
    if b.get("at") and d < (date.fromisoformat(b["at"]) - timedelta(days=b.get("n") or 0)).isoformat():
        return False
    if (h.get("log") or {}).get(d):
        return True
    if b.get("at") and (b.get("n") or 0) > 0:
        at = date.fromisoformat(b["at"])
        return (at - timedelta(days=b["n"])).isoformat() <= d < b["at"]
    return False


def streak(h, today):
    d = today - timedelta(days=1)  # серия до вчера включительно
    n = 0
    while n < 20000 and kept(h, d.isoformat()):
        n += 1
        d -= timedelta(days=1)
    return n


def goal_pct(g):
    info = g.get("info") or {}
    if info.get("pages"):
        return max(0, min(100, round((info.get("page") or 0) / info["pages"] * 100)))
    st = g.get("steps") or []
    if st:
        return round(sum(1 for x in st if x.get("done")) / len(st) * 100)
    return max(0, min(100, int(g.get("progress") or 0)))


def build(data, today, now):
    cats = {c["id"]: c for c in data.get("categories") or []}
    dated = {i for i, c in cats.items() if c.get("dated")}
    accent = {i for i, c in cats.items() if c.get("accent")}
    t = today.isoformat()
    week = (today + timedelta(days=7)).isoformat()
    tasks = data.get("tasks") or []
    key = lambda x: ((x.get("due") or "9999"), (x.get("time") or "99"))
    line = lambda x: ((x["time"][:5] + " ") if x.get("time") else "") + x["title"]

    today_t = sorted([x for x in tasks if x.get("category") in dated and x.get("due") == t], key=key)
    over = sorted([x for x in tasks if x.get("category") in dated and x.get("due") and x["due"] < t], key=key)
    soon = sorted([x for x in tasks if x.get("category") in dated and x.get("due") and t < x["due"] <= week], key=key)
    remind = [x for x in tasks if x.get("category") in accent and not x.get("due")]

    sections = []
    sections.append(("Погода", weather_lines))
    if today_t: sections.append(("Сегодня", [line(x) for x in today_t]))
    if over: sections.append(("Просрочено", [f"{line(x)} (с {x['due'][8:10]}.{x['due'][5:7]})" for x in over]))
    if remind: sections.append(("Напоминания", [x["title"] for x in remind[:10]]))
    if soon: sections.append(("Ближайшие 7 дней", [f"{x['due'][8:10]}.{x['due'][5:7]} {line(x)}" for x in soon[:8]]))

    gl = []
    for g in data.get("goals") or []:
        p = goal_pct(g)
        if p >= 100 or g.get("done"):
            continue
        s = f"{g['title']}: {p}%"
        if g.get("due"):
            left = (date.fromisoformat(g["due"]) - today).days
            s += f", осталось {plural(left, 'день', 'дня', 'дней')}" if left > 0 else (", срок сегодня" if left == 0 else ", срок прошёл")
        gl.append(s)
    hl = []
    for h in data.get("habits") or []:
        n = streak(h, today)
        hl.append(f"{h['title']}: {plural(n, 'день', 'дня', 'дней')} подряд" if n else f"{h['title']}: начни сегодня")
    if gl: sections.append(("Цели", gl))
    if hl: sections.append(("Привычки", hl))

    head = (f"Сегодня {plural(len(today_t), 'задача', 'задачи', 'задач')}"
            + (f", просрочено {len(over)}" if over else "") + ".")
    return head, sections


DAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
FALLBACK_AFTER = (7, 40)  # если бриф из Claude к этому времени не появился, собираем свой


def tg_text(day, headline, sections, note=""):
    parts = [f"☀️ <b>{DAYS[day.weekday()].capitalize()}, {day.strftime('%d.%m.%Y')}</b>"]
    if headline:
        parts.append(escape(headline))
    for title, ls in sections:
        if ls:
            parts.append(f"\n<b>{escape(title)}</b>\n" + "\n".join("• " + escape(str(x)) for x in ls))
    if note:
        parts.append(f"\n<i>{escape(note)}</i>")
    parts.append(f'\n<a href="{SITE}">Открыть Dash Board</a>')
    return "\n".join(parts)[:4000]


def send_tg(c, text):
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not (tg_token and chat):
        sys.exit("нет TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID")
    r = c.post(f"https://api.telegram.org/bot{tg_token}/sendMessage",
               json={"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True})
    print("telegram:", r.status_code)
    r.raise_for_status()


def backfill(c, path):
    """Отправить брифы из файла по очереди: [{date, headline, sections:[{title,lines}], note?}]"""
    import json
    import time
    items = json.load(open(path, encoding="utf-8"))
    for it in sorted(items, key=lambda x: x["date"]):
        day = date.fromisoformat(it["date"])
        secs = [(s["title"], s["lines"]) for s in it.get("sections", [])]
        send_tg(c, tg_text(day, it.get("headline", ""), secs, it.get("note", "")))
        time.sleep(1.5)


TASK_SEC = re.compile(r"сегодня|просроч|напомин|ближайш|задач", re.I)


def fresh_tasks(c, token, today, now, secs):
    """Бриф Claude собран в ~6:30. Перед отправкой заменяем разделы с задачами
    свежими (только невыполненные), чтобы в Telegram не попадали уже сделанные."""
    try:
        data = rpc(c, "get_my_brief_input", {"p_token": token})
        if not data:
            return secs
        _, live = build(data, today, now)
    except Exception as e:
        print("свежие задачи не получены:", e)
        return secs
    live_tasks = [(t, ls) for t, ls in live if TASK_SEC.search(t)]
    out, placed = [], False
    for t, ls in secs:
        if TASK_SEC.search(t):
            if not placed:
                out.extend(live_tasks)
                placed = True
            continue
        out.append((t, ls))
    if not placed:
        out[1:1] = live_tasks
    return out


# ---------- Красивое короткое утреннее сообщение ----------

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]
SKIP_SEC = re.compile(r"погод|цел|привыч|сегодня|просроч|напомин|ближайш|задач", re.I)


def wx_icon(c):
    if c == 0: return "☀️"
    if c <= 2: return "🌤"
    if c == 3: return "☁️"
    if c <= 48: return "🌫"
    if c <= 67: return "🌧"
    if c <= 77 or 85 <= c <= 86: return "🌨"
    if c <= 82: return "🌦"
    return "⛈"


def weather_short(client):
    """Одна строка: 🌨 Осло −6…1° · Дрёбак −6…0°, снег"""
    lat = ",".join(str(p[1]) for p in PLACES)
    lon = ",".join(str(p[2]) for p in PLACES)
    url = ("https://api.open-meteo.com/v1/forecast?latitude=" + lat + "&longitude=" + lon +
           "&daily=temperature_2m_min,temperature_2m_max,weather_code,wind_speed_10m_max"
           "&wind_speed_unit=ms&timezone=Europe%2FOslo&forecast_days=1")
    names = {"Oslo": "Осло", "Drøbak": "Дрёбак"}
    try:
        data = client.get(url, timeout=20).json()
        data = data if isinstance(data, list) else [data]
        f = lambda v: str(round(v)).replace("-", "−")
        parts, code, wind = [], 0, 0
        for (name, *_), d in zip(PLACES, data):
            d = d["daily"]
            code = max(code, d["weather_code"][0])
            wind = max(wind, d["wind_speed_10m_max"][0])
            parts.append(f"{names.get(name, name)} {f(d['temperature_2m_min'][0])}…{f(d['temperature_2m_max'][0])}°")
        s = f"{wx_icon(code)} " + " · ".join(parts) + f", {wmo(code)}"
        if wind > 10:
            s += f", ветер {round(wind)} м/с"
        return s
    except Exception as e:  # noqa: BLE001
        print("weather failed:", e, file=sys.stderr)
        return ""


def bar(p, n=8):
    k = max(0, min(n, round(p / 100 * n)))
    return "▰" * k + "▱" * (n - k)


def short(s, n=34):
    s = str(s).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def pretty(data, today, wx="", extra=()):
    """Короткое утреннее сообщение. Выполненные задачи, цели (100%) и привычки,
    отмеченные сегодня, не показываются."""
    e = escape
    cats = {c["id"]: c for c in data.get("categories") or []}
    dated = {i for i, c in cats.items() if c.get("dated")}
    accent = {i for i, c in cats.items() if c.get("accent")}
    t = today.isoformat()
    week = (today + timedelta(days=7)).isoformat()
    tasks = [x for x in data.get("tasks") or [] if not x.get("done")]
    key = lambda x: ((x.get("due") or "9999"), (x.get("time") or "99"))
    dd = lambda d: f"{d[8:10]}.{d[5:7]}"

    today_t = sorted([x for x in tasks if x.get("category") in dated and x.get("due") == t], key=key)
    over = sorted([x for x in tasks if x.get("category") in dated and x.get("due") and x["due"] < t], key=key)
    soon = sorted([x for x in tasks if x.get("category") in dated and x.get("due") and t < x["due"] <= week], key=key)
    remind = [x for x in tasks if x.get("category") in accent and not x.get("due")]

    out = [f"☀️ <b>{DAYS[today.weekday()].capitalize()}</b> · {today.day} {MONTHS[today.month - 1]}"]
    if wx:
        out.append(e(wx))

    if today_t or over:
        out.append("")
        out.append(f"📌 <b>Сегодня</b>" + (f" · {len(today_t)}" if len(today_t) > 1 else ""))
        for x in today_t:
            out.append(f"▸ " + (f"<code>{x['time'][:5]}</code> " if x.get("time") else "") + e(short(x["title"], 40)))
        for x in over[:5]:
            out.append(f"⚠️ {e(short(x['title'], 34))} <i>с {dd(x['due'])}</i>")
        if len(over) > 5:
            out.append(f"<i>…и ещё {len(over) - 5} просрочено</i>")
    else:
        out.append("")
        out.append("✨ <i>Дел на сегодня нет</i>")

    if soon:
        out.append("")
        out.append("🗓 <b>Скоро</b>")
        for x in soon[:4]:
            out.append(f"▸ <code>{dd(x['due'])}</code> {e(short(x['title'], 34))}")
        if len(soon) > 4:
            out.append(f"<i>…и ещё {len(soon) - 4}</i>")
    if remind:
        out.append("")
        out.append("🔔 " + " · ".join(e(short(x["title"], 26)) for x in remind[:4])
                   + (f" <i>+{len(remind) - 4}</i>" if len(remind) > 4 else ""))

    gl = []
    for g in data.get("goals") or []:
        p = goal_pct(g)
        if p >= 100 or g.get("done"):
            continue
        s = f"{bar(p)} <b>{p}%</b> {e(short(g['title'], 28))}"
        if g.get("due"):
            left = (date.fromisoformat(g["due"]) - today).days
            if left < 0:
                s += " <i>срок прошёл</i>"
            elif left <= 14:
                s += f" <i>⏳{left} дн.</i>"
        gl.append((p, s))
    if gl:
        out.append("")
        out.append("🎯 <b>Цели</b>")
        out += [s for _, s in sorted(gl, key=lambda v: -v[0])[:5]]

    hl = []
    for h in data.get("habits") or []:
        if (h.get("log") or {}).get(t):
            continue  # уже отмечена сегодня
        n = streak(h, today)
        hl.append((n, f"🔥{n} {e(short(h['title'], 30))}" if n else f"○ {e(short(h['title'], 30))}"))
    if hl:
        out.append("")
        out.append("💪 <b>Привычки</b>")
        out += [s for _, s in sorted(hl, key=lambda v: -v[0])]

    for title, ls in extra:
        ls = [str(x) for x in ls if str(x).strip()]
        if not ls or (len(ls) == 1 and re.search(r"\bнет\b", ls[0], re.I)):
            continue  # «писем нет» и подобное не показываем
        icon = "✉️" if re.search(r"пис|почт|mail", title, re.I) else "•"
        out.append("")
        if len(ls) == 1:
            out.append(f"{icon} {e(ls[0])}")
        else:
            out.append(f"{icon} <b>{e(title)}</b>")
            out += ["▸ " + e(x) for x in ls[:4]]

    out.append("")
    out.append(f'<a href="{SITE}">Открыть Dash Board →</a>')
    return "\n".join(out)[:4000]


def main():
    token = os.environ.get("DASH_TOKEN", "")
    force = os.environ.get("FORCE") == "1"
    now = datetime.now(TZ)
    today = now.date()
    t = today.isoformat()
    with httpx.Client(timeout=30) as c:
        if os.environ.get("BACKFILL"):
            backfill(c, os.environ["BACKFILL"])
            return
        if not token:
            sys.exit("нет секрета DASH_TOKEN")
        b = rpc(c, "get_brief", {"p_token": token}) or {}
        if b.get("tg") == t and not force:
            print("уже отправлено сегодня")
            return
        data = rpc(c, "get_my_brief_input", {"p_token": token})
        if not data:
            sys.exit("токен не подошёл")
        if b.get("date") == t:
            # бриф от Claude есть: задачи, цели, привычки и погоду берём свежие,
            # из брифа оставляем только остальное (например, письма)
            extra = [(s.get("title", ""), s.get("lines") or []) for s in b.get("sections") or []
                     if not SKIP_SEC.search(s.get("title", ""))]
        elif force or (now.hour, now.minute) >= FALLBACK_AFTER:
            extra = []  # Claude не успел: шлём без его разделов
        else:
            print("брифа из Claude пока нет, жду:", now.strftime("%H:%M"))
            return
        wx = weather_short(c)
        if not wx:
            wx = next((str((s.get("lines") or [""])[0]) for s in b.get("sections") or []
                       if b.get("date") == t and re.search(r"погод", s.get("title", ""), re.I)), "")
        send_tg(c, pretty(data, today, wx, extra))
        print("mark:", rpc(c, "mark_brief_tg", {"p_token": token, "p_date": t}))


weather_lines = []

if __name__ == "__main__":
    main()
