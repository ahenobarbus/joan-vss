#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Страница для e-ink устройств Joan (VSS, HTML backend) с данными Home Assistant.

Резиновая вёрстка (rem от ширины вьюпорта) — под любую панель. Только стандартная библиотека.
Работает как HTTP-сервер (только внутри сети compose, наружу не публикуется):
  GET /?uuid=<Uuid устройства VSS>   страница (HTML без JS — рендерит WebKit внутри VSS);
                                    с uuid в шапке показывается заряд батареи из VSS API
  GET /health    ok
  GET /raw       JSON с тем, что собрано из HA/Open-Meteo/VSS (отладка)
  GET /entities  entity_id | имя | состояние HA — чтобы выбрать сущности

Режимы командной строки:
  joan_page.py --test   один проход: что вернуло HA, какие ошибки
  joan_page.py --list   список всех сущностей HA
  joan_page.py --html   напечатать HTML (можно открыть в браузере)

Настройка — переменные окружения:
  HA_URL             default http://host.docker.internal:8123
  HA_TOKEN           long-lived access token HA (обязателен)
  WEATHER_ENTITY     например weather.home (текущие условия)
  INDOOR_ENTITIES    до 3 сущностей для правой панели «Дома» (температура/влажность)
  ENTITIES           сущности для нижнего списка (комма-разделённые)
  CALENDAR_ENTITIES  календари HA (комма-разделённые)
  FORECAST_SOURCE    auto (HA → Open-Meteo) | ha | openmeteo | none
  FORECAST_DAYS      1..6, default 4      HOURLY_HOURS  0..12, default 6
  EVENT_DAYS         1..30, default 7     WIND_UNIT  m/s | km/h
  TZ_NAME            default Europe/Moscow (реально берётся из настроек HA)
  VSS_URL, VSS_API_KEY, VSS_API_SECRET  — VSS API для заряда батареи (Users → API key)
  PORT               default 8080         CACHE_TTL   секунды, default 60
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import math
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from wsgiref.handlers import format_date_time
from zoneinfo import ZoneInfo


# ---------------------------------------------------------------- конфиг

def _split(s: str) -> list[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def _int(val, default, lo, hi):
    try:
        return max(lo, min(hi, int(val)))
    except (TypeError, ValueError):
        return default


HA_URL = os.environ.get("HA_URL", "http://host.docker.internal:8123").rstrip("/")
HA_TOKEN = os.environ.get("HA_TOKEN", "").strip()
WEATHER_ENTITY = os.environ.get("WEATHER_ENTITY", "").strip()
CALENDARS = _split(os.environ.get("CALENDAR_ENTITIES", ""))
INDOOR = _split(os.environ.get("INDOOR_ENTITIES", ""))[:3]
ENTITIES = _split(os.environ.get("ENTITIES", ""))
FORECAST_DAYS = _int(os.environ.get("FORECAST_DAYS", "4"), 4, 1, 6)
# auto — сначала прогноз HA, при отказе Open-Meteo; ha | openmeteo | none
FORECAST_SOURCE = (os.environ.get("FORECAST_SOURCE", "auto") or "auto").strip().lower()
OPENMETEO_URL = os.environ.get("OPENMETEO_URL", "https://api.open-meteo.com/v1/forecast")
WIND_UNIT = (os.environ.get("WIND_UNIT", "m/s") or "m/s").strip().lower()   # m/s | km/h
HOURLY_HOURS = _int(os.environ.get("HOURLY_HOURS", "6"), 6, 0, 12)   # 0 — без почасового
# VSS API — заряд батареи устройства для страницы (?uuid=…). Аутентификация API key/secret
# (Users → API key): HMAC-подпись как в libpyvss, при 401 — Basic auth с key:secret.
VSS_URL = os.environ.get("VSS_URL", "http://vss:8081").rstrip("/")
VSS_API_KEY = os.environ.get("VSS_API_KEY", "").strip()
VSS_API_SECRET = os.environ.get("VSS_API_SECRET", "").strip()
EVENT_DAYS = _int(os.environ.get("EVENT_DAYS", "7"), 7, 1, 30)
TZ_NAME = os.environ.get("TZ_NAME", "Europe/Moscow").strip() or "Europe/Moscow"
PORT = _int(os.environ.get("PORT", "8080"), 8080, 1, 65535)
CACHE_TTL = _int(os.environ.get("CACHE_TTL", "60"), 60, 0, 3600)
HTTP_TIMEOUT = 8


class HaError(Exception):
    """Ошибка обращения к HA; текст показывается на странице."""


# ---------------------------------------------------------------- HA API

def _request(path, payload=None):
    if not HA_TOKEN:
        raise HaError("HA_TOKEN не задан в .env")
    data = None
    headers = {"Authorization": "Bearer " + HA_TOKEN, "Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(HA_URL + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise HaError(f"HA {e.code}: токен не принят — проверьте HA_TOKEN")
        raise HaError(f"HA {e.code} на {path}")
    except urllib.error.URLError as e:
        raise HaError(f"HA недоступен ({HA_URL}): {e.reason}")
    except OSError as e:
        raise HaError(f"HA недоступен ({HA_URL}): {e}")
    if not body:
        return None
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        raise HaError(f"HA вернул не JSON на {path}")


def ha_states() -> dict:
    rows = _request("/api/states")
    if not isinstance(rows, list):
        raise HaError("HA вернул не список на /api/states")
    return {s["entity_id"]: s for s in rows if isinstance(s, dict) and s.get("entity_id")}


def ha_call(domain, service, payload):
    """Вызов сервиса с ответом (service call response) → dict для одной сущности.

    Формат ответа REST бывает {"response": {entity: {...}}} или
    [{"response": {entity: {...}}}, ...] — обрабатываем оба.
    """
    resp = _request(f"/api/services/{domain}/{service}", payload)
    if isinstance(resp, list):
        resp = resp[0] if resp else None
    if isinstance(resp, dict) and "response" in resp:
        resp = resp["response"]
    if not isinstance(resp, dict):
        return {}
    if len(resp) == 1:
        first = next(iter(resp.values()))
        if isinstance(first, dict):
            return first
    return resp


_TZ = {"tz": None}
_CFG = {"cfg": None}


def get_config():
    """/api/config (кэш на процесс): time_zone, latitude, longitude."""
    if _CFG["cfg"] is None:
        try:
            cfg = _request("/api/config") or {}
        except HaError:
            cfg = {}
        if cfg:
            _CFG["cfg"] = cfg
    return _CFG["cfg"] or {}


def get_tz():
    if _TZ["tz"] is None:
        name = get_config().get("time_zone") or TZ_NAME
        try:
            _TZ["tz"] = ZoneInfo(name)
        except Exception:
            _TZ["tz"] = timezone(timedelta(hours=3))  # нет tzdata — Москва
    return _TZ["tz"]


# WMO weather code → условие в терминах HA
_FEELS = {"v": None, "at": 0.0}   # apparent_temperature из Open-Meteo (current)

WMO = {0: "sunny", 1: "partlycloudy", 2: "partlycloudy", 3: "cloudy", 45: "fog", 48: "fog",
       51: "rainy", 53: "rainy", 55: "rainy", 56: "rainy", 57: "rainy",
       61: "rainy", 63: "rainy", 65: "rainy", 66: "rainy", 67: "rainy",
       71: "snowy", 73: "snowy", 75: "snowy", 77: "snowy",
       80: "rainy", 81: "rainy", 82: "rainy", 85: "snowy", 86: "snowy",
       95: "lightning-rainy", 96: "lightning-rainy", 99: "lightning-rainy"}


def _openmeteo_get(params):
    cfg = get_config()
    try:
        lat, lon = float(cfg.get("latitude")), float(cfg.get("longitude"))
    except (TypeError, ValueError):
        raise HaError("Open-Meteo: в конфигурации HA нет latitude/longitude")
    tzname = getattr(get_tz(), "key", None) or TZ_NAME
    q = urllib.parse.urlencode({"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}",
                                "timezone": tzname, **params})
    req = urllib.request.Request(f"{OPENMETEO_URL}?{q}", headers={"User-Agent": "joan-page/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise HaError(f"Open-Meteo недоступен: {e}")
    cur = data.get("current") or {}
    if cur.get("apparent_temperature") is not None:
        _FEELS.update(v=cur["apparent_temperature"], at=time.time())
    return data


def openmeteo_daily(days):
    """Дневной прогноз Open-Meteo (без ключа) по координатам из конфига HA."""
    d = _openmeteo_get({"daily": "weather_code,temperature_2m_max,temperature_2m_min",
                        "forecast_days": days}).get("daily") or {}
    times, codes = d.get("time") or [], d.get("weather_code") or []
    hi, lo = d.get("temperature_2m_max") or [], d.get("temperature_2m_min") or []
    return [{"date": t, "condition": WMO.get(c, "cloudy"), "temperature": h, "templow": l}
            for t, c, h, l in zip(times, codes, hi, lo)]


def openmeteo_hourly(hours, tz, now):
    """Почасовой прогноз Open-Meteo: следующие `hours` целых часов после текущего.
    Заодно забирает current.apparent_temperature («ощущается») для текущей погоды."""
    h = _openmeteo_get({"current": "temperature_2m,apparent_temperature",
                        "hourly": "temperature_2m,precipitation_probability,weather_code",
                        "forecast_hours": min(48, hours + 24)}).get("hourly") or {}
    times = h.get("time") or []
    temps = h.get("temperature_2m") or []
    pops = h.get("precipitation_probability") or []
    codes = h.get("weather_code") or []
    start = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    out = []
    for t, tp, pp, c in zip(times, temps, pops, codes):
        dt, _ = _parse_dt(t, tz)
        if dt is None or dt < start:
            continue
        out.append({"dt": dt, "temperature": tp, "pop": pp, "condition": WMO.get(c, "cloudy")})
    return out[:hours]


# ---------------------------------------------------------------- VSS API (заряд батареи)

_batt_cache = {}
_UUID_RE = re.compile(r"[0-9a-f-]{8,64}")


def _vss_headers(endpoint, method="GET", content="", dt=None):
    """Заголовки HMAC-подписи как в libpyvss: Base64(HMAC-SHA256(secret, METHOD\\n<body\\n<type>\\n<date>\\n/<endpoint>))."""
    date = format_date_time(time.time() if dt is None else dt)
    ctype = "application/json"
    mac = hmac.new(VSS_API_SECRET.encode("utf-8"),
                   (method + "\n" + content + "\n" + ctype + "\n" + date + "\n/" + endpoint).encode("utf-8"),
                   hashlib.sha256)
    return {"Date": date, "Content-Type": ctype, "Accept": "application/json",
            "Authorization": VSS_API_KEY + ":" + base64.b64encode(mac.digest()).decode("ascii").strip()}


class _AuthFail(Exception):
    """VSS ответил редиректом — подпись/ключ не приняты."""


def _vss_get(path):
    if not (VSS_API_KEY and VSS_API_SECRET):
        raise HaError("VSS_API_KEY/VSS_API_SECRET не заданы в .env")
    endpoint = path.lstrip("/")
    headers = [_vss_headers(endpoint),   # HMAC (основной)
               {"Authorization": "Basic " + base64.b64encode(f"{VSS_API_KEY}:{VSS_API_SECRET}".encode()).decode(),
                "Accept": "application/json"}]   # запасной: Basic с key:secret
    last = None
    for hdr in headers:
        req = urllib.request.Request(VSS_URL + path, headers=hdr)
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                body = resp.read().decode("utf-8", "replace")
                if resp.geturl() != req.full_url:
                    raise _AuthFail()          # 3xx на /login — VSS так отвечает на плохую подпись
            try:
                return json.loads(body)
            except ValueError:
                raise HaError(f"VSS вернул не JSON на {path}")
        except _AuthFail:
            last = 401
        except urllib.error.HTTPError as e:
            last = e.code
            if e.code not in (401, 403):
                raise HaError(f"VSS {e.code} на {path}")
        except (urllib.error.URLError, OSError) as e:
            raise HaError(f"VSS недоступен ({VSS_URL}): {e}")
    raise HaError(f"VSS {last}: API key/secret не приняты (VSS_API_KEY/VSS_API_SECRET)")


def parse_device(dev):
    """Device object VSS → (уровень %, заряжается)."""
    st = dev.get("Status") or {}
    try:
        level = int(round(float(st.get("Battery"))))
    except (TypeError, ValueError, OverflowError):
        return None, None
    charging = (str(st.get("IsCharging", "")).strip().lower() in ("true", "1", "yes")
                or str(dev.get("State", "")).strip().lower() == "charging")
    return max(0, min(100, level)), charging


def vss_devices():
    """Список устройств VSS: [(uuid, battery, charging, state)]."""
    out = []
    for dev in _vss_get("/api/device/"):
        level, charging = parse_device(dev)
        out.append((str(dev.get("Uuid") or dev.get("UUID") or dev.get("uuid") or ""), level, charging,
                    str(dev.get("State") or "")))
    return out


def vss_battery(uuid):
    """(уровень %, заряжается) или (None, None); кэш CACHE_TTL секунд."""
    key = (uuid or "").strip().lower()
    if not _UUID_RE.fullmatch(key):
        return None, None                   # только hex-символы и дефисы: ключ попадает в URL пути
    hit = _batt_cache.get(key)
    if hit and CACHE_TTL and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    val = (None, None)
    if key:
        try:
            val = parse_device(_vss_get(f"/api/device/{key}"))
        except HaError:
            val = (None, None)
    _batt_cache[key] = (time.time(), val)
    return val


# ---------------------------------------------------------------- загрузка

def _alive(st):
    return bool(st) and st.get("state") not in (None, "unknown", "unavailable")


def _parse_dt(value, tz):
    """'2026-12-31T19:00:00+03:00' | '2026-12-31 19:00:00' | '2026-12-31' → (datetime|None, allday)."""
    if not value:
        return None, False
    s = str(value).strip()
    if len(s) == 10:
        try:
            return datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=tz), True
        except ValueError:
            return None, False
    try:
        dt = datetime.fromisoformat(s.replace(" ", "T"))
    except ValueError:
        return None, False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz), False


def _event_start(ev, tz):
    start = ev.get("start") or ev.get("start_time")
    if isinstance(start, dict):
        if start.get("date"):
            return _parse_dt(start["date"], tz)
        return _parse_dt(start.get("dateTime") or start.get("datetimes"), tz)
    return _parse_dt(start, tz)


def load(now=None):
    """Собирает всё, что нужно для страницы. Ошибки HA не бросает — кладёт в errors."""
    tz = get_tz()
    now = now or datetime.now(tz)
    errors: list[str] = []
    skipped: list[str] = []   # недоступные сущности — на страницу не выводятся, видны в --test
    states: dict = {}
    try:
        states = ha_states()
    except HaError as e:
        errors.append(str(e))

    sun = states.get("sun.sun") if _alive(states.get("sun.sun")) else None

    weather = states.get(WEATHER_ENTITY) if WEATHER_ENTITY else None
    if WEATHER_ENTITY and not _alive(weather):
        errors.append(f"{WEATHER_ENTITY}: {weather['state'] if weather else 'нет такой сущности'}")
        weather = None

    forecast, fc_source, fc_note = [], "", ""
    if weather and FORECAST_SOURCE != "none":
        if FORECAST_SOURCE in ("auto", "ha"):
            try:
                r = ha_call("weather", "get_forecasts", {"entity_id": WEATHER_ENTITY, "type": "daily"})
                forecast = r.get("forecast") or []
                fc_source = "HA"
            except HaError as e:
                if FORECAST_SOURCE == "ha":
                    errors.append(f"Прогноз: {e}")
                elif "HA 400" in str(e):
                    fc_note = f"{WEATHER_ENTITY} не поддерживает get_forecasts"
                else:
                    fc_note = f"прогноз HA: {e}"
        if not forecast and FORECAST_SOURCE in ("auto", "openmeteo"):
            try:
                forecast = openmeteo_daily(FORECAST_DAYS)
                fc_source = "Open-Meteo"
            except HaError as e:
                errors.append(str(e))

    hourly, hc_source = [], ""
    next_hour = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    if weather and HOURLY_HOURS and FORECAST_SOURCE != "none":
        if FORECAST_SOURCE in ("auto", "ha"):
            try:
                for it in ha_call("weather", "get_forecasts",
                                  {"entity_id": WEATHER_ENTITY, "type": "hourly"}).get("forecast") or []:
                    dt, _ = _parse_dt(it.get("datetime"), tz)
                    if dt is not None and dt >= next_hour:
                        hourly.append({"dt": dt, "temperature": it.get("temperature"),
                                       "pop": it.get("precipitation_probability"),
                                       "condition": it.get("condition")})
                hc_source = "HA"
            except HaError:
                pass
        if not hourly and FORECAST_SOURCE in ("auto", "openmeteo"):
            try:
                hourly, hc_source = openmeteo_hourly(HOURLY_HOURS, tz, now), "Open-Meteo"
            except HaError:
                pass  # почасовой необязателен; недоступность Open-Meteo уже видна в дневном
        hourly = hourly[:HOURLY_HOURS]

    events = []
    for cal in CALENDARS:
        st = states.get(cal)
        if not st:
            errors.append(f"Календарь {cal} нет такой сущности")
            continue
        try:
            r = ha_call("calendar", "get_events",
                        {"entity_id": cal, "type": "upcoming", "duration": {"days": EVENT_DAYS}})
            evs = r.get("events") or []
        except HaError as e:
            errors.append(f"Календарь {cal}: {e}")
            evs = []
        for ev in evs:
            start, allday = _event_start(ev, tz)
            if start is None:
                continue
            if not allday:
                end = ev.get("end") or {}
                end_dt = _parse_dt(end.get("dateTime") if isinstance(end, dict) else end, tz)[0]
                if end_dt and end_dt <= now:
                    continue  # уже закончилось
            ev = dict(ev)
            ev.update(_start=start, _allday=allday,
                      _summary=str(ev.get("summary") or ev.get("message") or "(без названия)").strip())
            events.append(ev)
    events.sort(key=lambda e: (e["_start"], e["_allday"]))
    dedup, seen = [], set()
    for ev in events:
        key = (ev["_start"], ev["_summary"])
        if key not in seen:
            seen.add(key)
            dedup.append(ev)
    events = dedup[:3]

    def pick(eid):
        st = states.get(eid)
        if not st:
            errors.append(f"{eid}: нет такой сущности")
            return None
        if not _alive(st):
            skipped.append(f"{eid}: {st.get('state')}")
            return None
        a = st.get("attributes") or {}
        return {"id": eid, "name": a.get("friendly_name") or eid,
                "state": st.get("state"), "unit": a.get("unit_of_measurement") or ""}

    indoor = [x for x in (pick(e) for e in INDOOR) if x]
    sensors = [x for x in (pick(e) for e in ENTITIES) if x]

    feels, feels_src = None, ""
    if weather:
        a = weather.get("attributes") or {}
        if a.get("apparent_temperature") is not None:          # 1) отдаёт сама интеграция HA
            feels, feels_src = a["apparent_temperature"], "HA"
        elif _FEELS["v"] is not None and time.time() - _FEELS["at"] < max(CACHE_TTL, 600):
            feels, feels_src = _FEELS["v"], "Open-Meteo"        # 2) посчитал Open-Meteo (с радиацией)
        else:                                                 # 3) формула Стедмана по данным HA
            w = wind_to_ms(a.get("wind_speed"), a.get("wind_speed_unit"))
            w = 0.0 if w is None else w
            fl = feels_like(a.get("temperature"), a.get("humidity"), w)
            if fl is not None:
                feels, feels_src = fl, "формула"

    return {"now": now, "weather": weather, "forecast": forecast[:FORECAST_DAYS],
            "events": events, "indoor": indoor, "sensors": sensors, "errors": errors,
            "skipped": skipped, "sun": (sun or {}).get("attributes") or {},
            "fc_source": fc_source, "fc_note": fc_note,
            "hourly": hourly, "hc_source": hc_source, "feels": feels, "feels_src": feels_src}


_cache = {"at": 0.0, "data": None}


def load_cached():
    if CACHE_TTL and _cache["data"] is not None and time.time() - _cache["at"] < CACHE_TTL:
        return _cache["data"]
    data = load()
    _cache.update(at=time.time(), data=data)
    return data


# ---------------------------------------------------------------- тексты

WD = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
WD_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
MON = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
       "августа", "сентября", "октября", "ноября", "декабря"]
MON_SHORT = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]

CONDITIONS = {
    "sunny": ("Ясно", "sunny"), "clear-night": ("Ясно", "moon"),
    "partlycloudy": ("Малооблачно", "partly"), "cloudy": ("Облачно", "cloud"),
    "rainy": ("Дождь", "rain"), "pouring": ("Ливень", "rain"), "rain": ("Дождь", "rain"),
    "snowy": ("Снег", "snow"), "snow": ("Снег", "snow"),
    "fog": ("Туман", "fog"), "hazy": ("Дымка", "fog"),
    "lightning": ("Гроза", "storm"), "lightning-rainy": ("Гроза с дождём", "storm"),
    "windy": ("Ветрено", "cloud"), "windy-variant": ("Ветрено", "cloud"),
    "exceptional": ("Шторм", "storm"),
}


def cond_label(c):
    return CONDITIONS.get(c, (None, "cloud"))[0] or str(c or "—")


def cond_icon(c):
    return CONDITIONS.get(c, (None, "cloud"))[1]


def esc(s):
    return html.escape(str(s), quote=True)


def fmt_temp(v):
    """Чистый текст (без экранирования): −4° | 3° | — при отсутствии/мусоре."""
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return "—"
    if not math.isfinite(x):
        return "—"
    n = int(math.floor(x + 0.5)) if x >= 0 else int(math.ceil(x - 0.5))   # арифметическое, не банковское
    return ("−" if n < 0 else "") + str(abs(n)) + "°"


def fmt_pop(pp):
    """Вероятность осадков: '60%' если ≥10%, иначе пусто (для e-ink меньше мусора)."""
    try:
        n = int(pp)
    except (TypeError, ValueError, OverflowError):
        return " "
    return f"{n}%" if n >= 10 else " "


_TO_MS = {"km/h": 1 / 3.6, "kmh": 1 / 3.6, "kph": 1 / 3.6, "mph": 0.44704,
          "kn": 0.514444, "kt": 0.514444, "knots": 0.514444, "ft/s": 0.3048, "fps": 0.3048}


def wind_to_ms(speed, unit):
    """Скорость ветра в м/с или None. Неизвестная единица считается м/с."""
    try:
        v = float(speed)
    except (TypeError, ValueError, OverflowError):
        return None
    return v * _TO_MS.get((unit or "").strip().lower(), 1.0) if math.isfinite(v) else None


def feels_like(temp, humidity, wind_ms):
    """«Ощущается как» — Australian Apparent Temperature (Steadman, BOM):
    AT = T + 0.33·e − 0.70·v − 4,  e = RH/100·6.105·exp(17.27T/(237.7+T)) [гПа], v — м/с.
    Работает во всём диапазоне: при жаре учитывает влажность, при холоде — ветер."""
    try:
        t, rh, v = float(temp), float(humidity), float(wind_ms)
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(x) for x in (t, rh, v)):
        return None
    e = rh / 100.0 * 6.105 * math.exp(17.27 * t / (237.7 + t))
    return t + 0.33 * e - 0.70 * v - 4.0


def fmt_wind(speed, unit):
    """Скорость ветра → строка в WIND_UNIT (default м/с). HA отдаёт km/h, m/s, mph, kn."""
    v = wind_to_ms(speed, unit)
    if v is None:
        return "—"
    if WIND_UNIT in ("km/h", "kmh", "kph"):
        v, out = v * 3.6, "км/ч"
    else:
        out = "м/с"
    s = f"{v:.1f}"
    return (s[:-2] if s.endswith(".0") else s) + " " + out


def icon(name, size):
    rays = "".join(f'<line x1="32" y1="5" x2="32" y2="12" transform="rotate({a} 32 32)"/>' for a in range(0, 360, 45))
    cloud = '<path d="M20 48h27a10 10 0 0 0 1-20a15 15 0 0 0-28-4a12 12 0 0 0 0 24z"/>'
    cloud_hi = f'<g transform="translate(0,-7)">{cloud}</g>'
    parts = {
        "sunny": f'<circle cx="32" cy="32" r="11"/><g stroke="currentColor" stroke-width="4" stroke-linecap="round">{rays}</g>',
        "moon": '<path d="M41 10a22 22 0 1 0 13 37a18 18 0 0 1-13-37z"/>',
        "partly": '<circle cx="44" cy="19" r="7"/>'
                  '<g stroke="currentColor" stroke-width="3" stroke-linecap="round">'
                  '<line x1="44" y1="3" x2="44" y2="8"/><line x1="44" y1="30" x2="44" y2="35"/>'
                  '<line x1="28" y1="19" x2="33" y2="19"/><line x1="55" y1="19" x2="60" y2="19"/>'
                  '<line x1="33" y1="8" x2="36" y2="11"/><line x1="52" y1="27" x2="55" y2="30"/>'
                  '<line x1="33" y1="30" x2="36" y2="27"/><line x1="52" y1="11" x2="55" y2="8"/></g>'
                  '<g transform="translate(-3,6)">' + cloud + '</g>',
        "cloud": cloud,
        "rain": cloud_hi + '<g stroke="currentColor" stroke-width="4" stroke-linecap="round">'
                          '<line x1="24" y1="47" x2="21" y2="57"/><line x1="34" y1="47" x2="31" y2="57"/>'
                          '<line x1="44" y1="47" x2="41" y2="57"/></g>',
        "snow": cloud_hi + '<g><circle cx="24" cy="50" r="3"/><circle cx="34" cy="56" r="3"/><circle cx="44" cy="50" r="3"/></g>',
        "storm": cloud_hi + '<path d="M34 40l-9 13h7l-4 11l13-15h-8l6-9z"/>',
        "fog": '<g stroke="currentColor" stroke-width="4" stroke-linecap="round">'
               '<line x1="12" y1="20" x2="52" y2="20"/><line x1="16" y1="31" x2="56" y2="31"/>'
               '<line x1="10" y1="42" x2="48" y2="42"/><line x1="18" y1="53" x2="50" y2="53"/></g>',
    }[name]
    return f'<svg class="i" width="{size}" height="{size}" viewBox="0 0 64 64" fill="currentColor" aria-hidden="true">{parts}</svg>'


def battery_html(battery):
    """Иконка батарейки с уровнем (+ молния при зарядке) и '52%'; '' если данных нет."""
    level, charging = battery or (None, None)
    if level is None:
        return ""
    fill = 19.0 * level / 100
    bolt = ('<svg class="batt bolt" width="12" height="16" viewBox="0 0 12 16" fill="currentColor">'
            '<polygon points="8,0 2,9 6,9 4,15 11,6 7,6 9,0"/></svg>') if charging else ""
    return (f'<svg class="batt" width="30" height="16" viewBox="0 0 30 16">'
            f'<rect x="1" y="1" width="25" height="14" rx="2" fill="none" stroke="currentColor" stroke-width="2"/>'
            f'<rect x="27" y="5" width="3" height="6" fill="currentColor"/>'
            f'<rect x="4" y="4" width="{fill:.1f}" height="8" fill="currentColor"/></svg>{bolt}'
            f'<b>{level}%</b>')


def day_label(d, today):
    if d == today:
        return "Сегодня"
    if d == today + timedelta(days=1):
        return "Завтра"
    return f"{WD_SHORT[d.weekday()]} {d.day} {MON_SHORT[d.month - 1]}"


# ---------------------------------------------------------------- HTML

CSS = """
html{font-size:2vw}                       /* 1rem = 2% ширины экрана: вёрстка масштабируется под любую панель */
html.dense{font-size:1.7vw}
html,body{margin:0;padding:0;background:#fff;color:#111;
 font-family:"DejaVu Sans","Liberation Sans","Noto Sans",Arial,sans-serif}
body{width:100vw;height:100vh;box-sizing:border-box;padding:.625rem 1.625rem;overflow:hidden;
 display:grid;gap:.5rem;align-content:space-between}
header{display:flex;justify-content:space-between;align-items:baseline;
 border-bottom:3px solid #111;padding-bottom:.3125rem}
.h1{font-size:2.125rem;font-weight:700}
.h2{font-size:1.375rem;color:#555;display:flex;align-items:center;gap:.5rem}
.h2 b{color:#111;font-weight:700}
main{display:grid;grid-template-columns:1.25fr 1fr;column-gap:1.625rem;align-items:center}
main.one{grid-template-columns:1fr}
.wx{display:flex;flex-wrap:wrap;align-items:center;gap:.25rem 1.125rem}
.temp{font-size:6.25rem;font-weight:700;line-height:1;letter-spacing:-.25rem}
.wx>.i{width:6.25rem;height:6.25rem}
.wxtext{flex:1 1 17.5rem;min-width:0}
.cond{font-size:2.375rem;font-weight:600}
.sub{font-size:1.5625rem;color:#333;margin-top:.125rem}
.ind{display:flex;flex-direction:column;gap:.25rem}
.ind div{display:flex;align-items:baseline;justify-content:space-between;
 border-bottom:2px solid #ddd;padding-bottom:.1875rem}
.ind b{font-size:3.5rem;font-weight:700;line-height:1}
.ind b small{font-size:.5em;font-weight:600;margin-left:.07em}
.ind span{font-size:1.5rem;color:#333}
.sec{border-top:3px solid #111;padding-top:.5rem}
.t{font-size:1.0625rem;font-weight:700;text-transform:uppercase;letter-spacing:.15rem;color:#555;margin-bottom:.25rem}
.fc{display:grid;gap:.375rem}
.day{display:flex;flex-direction:column;align-items:center;gap:.0625rem}
.day b{font-size:1.75rem;font-weight:700}
.day .r{font-size:2.125rem;color:#111;margin-top:.125rem}
.day .p{font-size:1.375rem;color:#444;min-height:1.375rem}
.hc .i{width:2.625rem;height:2.625rem}
.fc:not(.hc) .i{width:3.75rem;height:3.75rem}
.ev{font-size:1.625rem;line-height:1.35}.ev time{font-weight:700;display:inline-block;min-width:9.375rem}
.sens{display:grid;grid-template-columns:1fr 1fr;column-gap:1.625rem;row-gap:.0625rem;font-size:1.5rem}
.sens div{display:flex;justify-content:space-between;border-bottom:1px solid #ccc;padding:.0625rem 0}
.sens span{color:#555}.sens b{font-weight:600;white-space:nowrap}
.err{background:#ddd;border-left:.375rem solid #111;padding:.3125rem .625rem;font-size:1rem;line-height:1.3}
.i{flex:none;display:block}
.h2 .batt{width:1.875rem;height:1rem}
.h2 .bolt{width:.75rem;height:1rem}
"""


def render(d):
    now = d["now"]
    out = []
    html_cls = ' class="dense"' if (d["events"] or d["sensors"]) else ""   # плотный режим: всё в 0.85 раза
    out.append(f"<!doctype html><html lang=\"ru\"{html_cls}><head><meta charset=\"utf-8\">"
               f"<title>Joan</title><style>{CSS}</style></head><body>")
    out.append(f"<header><div class=\"h1\">{WD[now.weekday()].capitalize()}, {now.day} {MON[now.month - 1]}</div>"
               f"<div class=\"h2\">{battery_html(d.get('battery'))}<span>Обновлено {now:%H:%M}</span></div></header>")

    w = d["weather"]
    blocks = []
    if w:
        a = w.get("attributes") or {}
        cond = w.get("state")
        sub = []
        if d.get("feels") is not None:
            sub.append(f"ощущается {fmt_temp(d['feels'])}")
        if a.get("humidity") is not None:
            sub.append(f"влажность {a['humidity']}%")
        if a.get("wind_speed") is not None:
            sub.append(f"ветер {fmt_wind(a['wind_speed'], a.get('wind_speed_unit'))}")
        sn = d.get("sun") or {}
        rise, _ = _parse_dt(sn.get("next_rising"), now.tzinfo)
        set_, _ = _parse_dt(sn.get("next_setting"), now.tzinfo)
        if rise and set_:
            sub.append(f"восход {rise:%H:%M} · закат {set_:%H:%M}")
        blocks.append(
            f"<div class=\"wx\"><span class=\"temp\">{esc(fmt_temp(a.get('temperature')))}</span>"
            f"{icon(cond_icon(cond), 100)}"
            f"<div class=\"wxtext\"><div class=\"cond\">{esc(cond_label(cond))}</div>"
            f"<div class=\"sub\">{' · '.join(esc(x) for x in sub) or ' '}</div></div></div>")
    if d["indoor"]:
        rows = "".join(f"<div><span>{esc(x['name'])}</span><b>{esc(x['state'])}<small>{esc(x['unit'])}</small></b></div>"
                       for x in d["indoor"])
        blocks.append(f"<div class=\"ind\">{rows}</div>")
    if blocks:
        cls = " class=\"one\"" if len(blocks) == 1 else ""
        out.append(f"<main{cls}>{''.join(blocks)}</main>")

    hc = d.get("hourly") or []
    if hc:
        cols = []
        for it in hc:
            cols.append(f"<div class=\"day\"><b>{it['dt']:%H:%M}</b>"
                        f"{icon(cond_icon(it.get('condition')), 42)}"
                        f"<div class=\"r\">{esc(fmt_temp(it.get('temperature')))}</div>"
                        f"<div class=\"p\">{fmt_pop(it.get('pop'))}</div></div>")
        out.append(f"<section class=\"sec\"><div class=\"t\">Ближайшие часы</div>"
                   f"<div class=\"fc hc\" style=\"grid-template-columns:repeat({len(cols)},1fr)\">{''.join(cols)}</div></section>")

    fc = d["forecast"]
    if fc:
        today = now.date()
        cols = []
        for item in fc:
            dt = item.get("datetime") or item.get("date")
            start, _ = _parse_dt(dt, now.tzinfo)
            if start is None:
                continue
            hi = item.get("temperature", item.get("native_temperature"))
            lo = item.get("templow", item.get("native_templow"))
            rng = fmt_temp(hi) + (f" / {fmt_temp(lo)}" if lo is not None else "")
            cols.append(f"<div class=\"day\"><b>{day_label(start.date(), today)}</b>"
                        f"{icon(cond_icon(item.get('condition')), 60)}<div class=\"r\">{esc(rng)}</div></div>")
        if cols:
            out.append(f"<section class=\"sec\"><div class=\"t\">На несколько дней</div>"
                       f"<div class=\"fc\" style=\"grid-template-columns:repeat({len(cols)},1fr)\">{''.join(cols)}</div></section>")

    if d["events"]:
        today = now.date()
        lines = []
        for ev in d["events"]:
            st = ev["_start"]
            if ev["_allday"]:
                when = day_label(st.date(), today)
            elif st.date() == today:
                when = f"Сегодня {st:%H:%M}"
            elif st.date() == today + timedelta(days=1):
                when = f"Завтра {st:%H:%M}"
            else:
                when = f"{WD_SHORT[st.weekday()]} {st.day} {MON_SHORT[st.month - 1]} {st:%H:%M}"
            lines.append(f"<div class=\"ev\"><time>{esc(when)}</time>{esc(ev['_summary'])}</div>")
        out.append(f"<section class=\"sec\"><div class=\"t\">Календарь</div>{''.join(lines)}</section>")

    if d["sensors"]:
        cells = "".join(f"<div><span>{esc(x['name'])}</span><b>{esc(x['state'])} {esc(x['unit'])}</b></div>"
                        for x in d["sensors"])
        out.append(f"<section class=\"sec\"><div class=\"t\">Датчики</div><div class=\"sens\">{cells}</div></section>")

    if d["errors"]:
        out.append("<div class=\"err\">" + "<br>".join(esc(e) for e in d["errors"]) + "</div>")

    out.append("</body></html>")
    return "".join(out)


def _error_page(battery, *errs):
    return render({"now": datetime.now(get_tz()), "weather": None, "forecast": [], "events": [],
                   "indoor": [], "sensors": [], "errors": [str(e) for e in errs], "battery": battery})


def render_now(uuid=None):
    """Страница для WebKit. Падать не должна никогда: любая ошибка → страница с плашкой."""
    try:
        battery = vss_battery(uuid) if uuid else (None, None)
    except Exception as e:                      # заряд — необязательная мелочь
        traceback.print_exc()
        battery = (None, None)
    try:
        return render({**load_cached(), "battery": battery})
    except HaError as e:
        return _error_page(battery, e)
    except Exception as e:                      # неожиданное — лог + страница, а не оборванное соединение
        traceback.print_exc()
        return _error_page(battery, f"внутренняя ошибка: {e.__class__.__name__}: {e}")


def raw_json(d):
    """/raw: JSON с тем, что собрано (datetime — строкой)."""
    return json.dumps(d, ensure_ascii=False, indent=1, default=str)


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "joan-page/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write(f"{self.log_date_time_string()} {self.address_string()} {fmt % args}\n")

    def _send(self, code, ctype, body):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/":
            return self._send(200, "text/html; charset=utf-8", render_now((qs.get("uuid") or [""])[0]))
        if path == "/health":
            return self._send(200, "text/plain; charset=utf-8", "ok")
        if path == "/raw":
            try:
                d = load_cached()
            except Exception as e:
                return self._send(502, "text/plain; charset=utf-8", f"{e.__class__.__name__}: {e}\n")
            return self._send(200, "application/json; charset=utf-8", raw_json(d))
        if path == "/entities":
            try:
                lines = [f"{eid}\t{s.get('attributes', {}).get('friendly_name') or ''}\t{s.get('state')}"
                         for eid, s in sorted(ha_states().items())]
            except HaError as e:
                return self._send(502, "text/plain; charset=utf-8", str(e) + "\n")
            return self._send(200, "text/plain; charset=utf-8", "\n".join(lines) + "\n")
        self._send(404, "text/plain; charset=utf-8", "not found\n")


def main_cli(mode, now=None):
    """CLI-режимы; now — для тестов (по умолчанию текущее время)."""
    if mode == "--list":
        try:
            states = sorted(ha_states().items())
        except HaError as e:
            print("ОШИБКА:", e)
            return 1
        for eid, s in states:
            a = s.get("attributes") or {}
            print(f"{eid}\t{a.get('friendly_name') or ''}\t{s.get('state')} {a.get('unit_of_measurement') or ''}".rstrip())
        return 0
    if mode == "--html":
        try:
            print(render(load(now)))
        except HaError as e:
            print("ОШИБКА:", e)
            return 1
        return 0
    try:
        d = load(now)
    except HaError as e:
        print("ОШИБКА:", e)
        return 1
    print(f"HA: {HA_URL}  время HA: {d['now']:%Y-%m-%d %H:%M %Z}")
    w = d["weather"]
    if w:
        a = w.get("attributes") or {}
        print(f"Погода {WEATHER_ENTITY}: {w.get('state')} {fmt_temp(a.get('temperature'))}, "
              f"дней прогноза: {len(d['forecast'])}" + (f" (источник: {d['fc_source']})" if d['forecast'] else ""))
        if d.get("feels") is not None:
            print(f"Ощущается: {fmt_temp(d['feels'])} (источник: {d['feels_src']})")
    if d.get("fc_note"):
        print("прогноз:", d["fc_note"], "→ fallback Open-Meteo" if d["forecast"] else "")
    hc = d.get("hourly") or []
    if hc:
        print(f"Почасовой ({d.get('hc_source')}): " + "  ".join(f"{it['dt']:%H:%M} {fmt_temp(it.get('temperature'))} {fmt_pop(it.get('pop')).strip()}" for it in hc))
    for ev in d["events"]:
        print(f"Событие: {ev['_start']:%d.%m %H:%M}{' (весь день)' if ev['_allday'] else ''} {ev['_summary']}")
    for key in ("indoor", "sensors"):
        for x in d[key]:
            print(f"{key}: {x['id']} = {x['state']} {x['unit']}")
    for x in d.get("skipped", []):
        print(f"пропущено (unavailable): {x}")
    if not (VSS_API_KEY and VSS_API_SECRET):
        print("VSS: VSS_API_KEY/VSS_API_SECRET не заданы — заряд батареи на странице показываться не будет")
    else:
        try:
            for u, level, charging, state in vss_devices():
                print(f"VSS: {u} батарея={level if level is not None else '?'}%{' (заряжается)' if charging else ''} state={state}")
        except HaError as e:
            print("ОШИБКА:", e)
    if not d["indoor"] and not d["sensors"] and not w and not d["events"]:
        print("Ничего не настроено: укажите WEATHER_ENTITY / INDOOR_ENTITIES / ENTITIES / CALENDAR_ENTITIES в .env")
    for e in d["errors"]:
        print("ОШИБКА:", e)
    return 1 if d["errors"] else 0


def main(argv):
    if len(argv) > 1 and argv[1] in ("--test", "--list", "--html"):
        return main_cli(argv[1])
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    sys.stderr.write(f"joan-page: слушаю :{PORT}, HA {HA_URL}\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
