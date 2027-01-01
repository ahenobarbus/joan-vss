#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Локальная проверка joan_page.py без сети и без серверов: мокаем только HTTP-слой."""
import contextlib
import importlib.util
import io
import pathlib
import sys
from datetime import datetime, timedelta, timezone

spec = importlib.util.spec_from_file_location("joan_page", "joan_page.py")
jp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jp)

TZ = timezone(timedelta(hours=3))
NOW = datetime(2026, 12, 31, 19, 42, tzinfo=TZ)


def st(eid, state, **a):
    return {"entity_id": eid, "state": state, "attributes": a}


# почасовой HA: 7 значений через полночь, текущий час (19:00) должен отсеяться → 6
HOURLY_HA = [{"datetime": f"2026-12-31T{h:02d}:00:00+03:00" if h < 24 else f"2027-01-01T{h - 24:02d}:00:00+03:00",
              "temperature": 3 - i * 0.5, "precipitation_probability": 70 if i < 2 else (5 if i == 2 else 0),
              "condition": "rainy"} for i, h in enumerate(range(19, 26))]
OPENMETEO_H = [{"dt": NOW.replace(minute=0, second=0) + timedelta(hours=i), "temperature": 2.5,
                "pop": 45, "condition": "snowy"} for i in range(1, 8)]


STATES = [
    st("weather.forecast_home", "snowy", temperature=-4.3, humidity=82, wind_speed=3.2,
       wind_speed_unit="м/с", apparent_temperature=-9, friendly_name="Прогноз дома"),
    st("sensor.temp_home", "22.4", unit_of_measurement="°C", friendly_name="Дома"),
    st("sensor.hum_home", "41", unit_of_measurement="%", friendly_name="Влажность"),
    st("sensor.ups_charge", "100", unit_of_measurement="%", friendly_name="ИБП"),
    st("sensor.outside", "unavailable", unit_of_measurement="°C", friendly_name="Улица"),
    st("calendar.family", "on", friendly_name="Семья"),
    st("calendar.work", "on", friendly_name="Работа"),
    st("sun.sun", "below_horizon", next_rising="2027-01-01T09:03:00+03:00", next_setting="2027-01-01T16:58:00+03:00"),
]
FCST = {"forecast": [
    {"datetime": "2026-12-31T15:00:00+03:00", "condition": "snowy", "temperature": -2, "templow": -6},
    {"datetime": "2027-01-01T15:00:00+03:00", "condition": "partlycloudy", "temperature": -3, "templow": -8},
    {"datetime": "2027-01-02T15:00:00+03:00", "condition": "sunny", "temperature": 0, "templow": -5},
    {"datetime": "2027-01-03T15:00:00+03:00", "condition": "rain", "temperature": 2, "templow": 1},
    {"datetime": "2027-01-04T15:00:00+03:00", "condition": "cloudy", "temperature": 2, "templow": 0},
]}
FAMILY = {"events": [
    {"start": {"dateTime": "2026-12-31T18:00:00+03:00"}, "end": {"dateTime": "2026-12-31T19:30:00+03:00"}, "summary": "Уже закончилось"},
    {"start": {"dateTime": "2026-12-31T21:00:00+03:00"}, "end": {"dateTime": "2026-12-31T22:30:00+03:00"}, "summary": "Новый год <b>тест</b>"},
    {"start": {"date": "2027-01-01"}, "end": {"date": "2027-01-02"}, "summary": "Каникулы"},
]}
WORK = {"events": [
    {"start": {"dateTime": "2027-01-05T10:00:00+03:00"}, "end": {"dateTime": "2027-01-05T11:00:00+03:00"}, "message": "Стендап"},
]}


def fake_request(path, payload=None):
    if path == "/api/states":
        return STATES
    if path == "/api/config":
        return {"time_zone": "Europe/Moscow", "latitude": 55.75, "longitude": 37.62}
    if path == "/api/services/weather/get_forecasts":
        if payload.get("type") == "hourly":
            return {"response": {payload["entity_id"]: {"forecast": HOURLY_HA}}}
        return {"response": {payload["entity_id"]: FCST}}            # формат REST: dict
    if path == "/api/services/calendar/get_events":
        if payload["entity_id"] == "calendar.family":
            return {"response": {"calendar.family": FAMILY}}          # формат REST: dict
        return [{"response": {"calendar.work": WORK}}]                # формат REST: list
    raise AssertionError("unexpected request " + path)


jp._request = fake_request
jp.WEATHER_ENTITY = "weather.forecast_home"
jp.CALENDARS = ["calendar.family", "calendar.work"]
jp.INDOOR = ["sensor.temp_home", "sensor.hum_home"]
jp.ENTITIES = ["sensor.ups_charge", "sensor.outside", "sensor.nope"]
jp.FORECAST_DAYS = 4

def daily_days(h):
    """Число колонок в секции дневного прогноза (после «Ближайшие часы»)."""
    i = h.find("На несколько дней")
    return h[i:].count('class="day"') if i >= 0 else 0


d = jp.load(now=NOW)
out = jp.render(d)

checks = {
    "заголовок с датой": "Четверг, 31 декабря" in out,
    "текущая температура": ">−4°<" in out,
    "ощущается": "ощущается −9°" in out,
    "ветер м/с (HA дал 3.2 м/с)": "ветер 3.2 м/с" in out,
    "условие": "Снег" in out,
    "внутренние сущности": "Дома" in out and "22.4" in out and "<small>°C</small>" in out,
    "прогноз сегодня/завтра": "Сегодня" in out and "Завтра" in out,
    "4 дня прогноза": daily_days(out) == 4,
    "прогноз температуры": "−2° / −6°" in out and "0° / −5°" in out,
    "событие сегодня": "Сегодня 21:00" in out,
    "закончившееся событие отфильтровано": "Уже закончилось" not in out,
    "весь день": "Каникулы" in out,
    "событие другой день": "Вт 5 янв 10:00</time>Стендап" in out,
    "message как summary": "Стендап" in out,
    "экранирование": "&lt;b&gt;тест&lt;/b&gt;" in out and "<b>тест</b>" not in out,
    "сенсоры": "ИБП" in out and "100 %" in out,
    "ошибка недоступного сенсора": "sensor.outside" not in out,   # unavailable молча пропускается
    "ошибка отсутствующей сущности": "sensor.nope: нет такой сущности" in out,
    "солнце: восход–закат компактно": "солнце 09:03–16:58" in out and "восход" not in out,
    "резиновая страница 100vw/100vh + rem от 2vw": "width:100vw;height:100vh" in out and "html{font-size:2vw}" in out and "width:800px" not in out,
    "иконки: размер задаёт CSS (hc / не hc)": ".hc .i{width:2.625rem" in out and ".fc:not(.hc) .i{width:3.75rem" in out and 'class="fc hc"' in out,
    "нет скриптов": "<script" not in out,
    "нет SVG-иконок вне файла": "<svg" in out and "onload" not in out,
}
empty = jp.render({"now": NOW, "weather": None, "forecast": [], "events": [], "indoor": [], "sensors": [],
                   "errors": ["HA_TOKEN не задан в .env"]})
checks["ошибка без токена"] = "HA_TOKEN не задан в .env" in empty and "<main" not in empty

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc_list = jp.main_cli("--list")
    rc_test = jp.main_cli("--test", now=NOW)
    jp.main_cli("--html", now=NOW)
checks["--list"] = "weather.forecast_home\tПрогноз дома\tsnowy" in buf.getvalue()
test_out_a = buf.getvalue()
# в моке намеренно две битые сущности → --test обязан вернуть 1 и напечатать их
checks["--test exit 1 при битых сущностях"] = rc_test == 1
checks["--test печатает данные и ошибки"] = ("Погода weather.forecast_home: snowy −4°" in buf.getvalue()
                                              and "ОШИБКА: sensor.nope: нет такой сущности" in buf.getvalue()
                                              and "пропущено (unavailable): sensor.outside: unavailable" in buf.getvalue())
checks["--list exit 0"] = rc_list == 0


def failing_request(path, payload=None):
    raise jp.HaError("HA 401: токен не принят — проверьте HA_TOKEN")


jp._request = failing_request
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc_err = jp.main_cli("--test", now=NOW)
checks["--test exit 1 при ошибке"] = rc_err == 1 and "ОШИБКА: HA 401" in buf.getvalue()
checks["прогноз из HA (сценарий A)"] = d["fc_source"] == "HA" and d["fc_note"] == ""
checks["почасовой из HA"] = d["hc_source"] == "HA" and len(d["hourly"]) == 6
checks["почасовой: текущий час отсеян"] = "<b>20:00</b>" in out and "<b>19:00</b>" not in out
checks["почасовой: вероятность осадков"] = "70%" in out and ">5%<" not in out and ">0%<" not in out
checks["секция «Ближайшие часы»"] = "Ближайшие часы" in out and out.index("Ближайшие часы") < out.index("На несколько дней")
checks["fmt_pop"] = (jp.fmt_pop(5), jp.fmt_pop(10), jp.fmt_pop(60), jp.fmt_pop(None), jp.fmt_pop("x")) == (" ", "10%", "60%", " ", " ")
checks["плотный режим при датчиках"] = '<html lang="ru" class="dense">' in out
no_extra = jp.render({**d, "events": [], "sensors": []})
checks["обычный режим без лишних секций"] = '<html lang="ru">' in no_extra and 'class="dense"' not in no_extra
checks["--test печатает почасовой"] = "Почасовой (HA):" in test_out_a and "дней прогноза: 4 (источник: HA)" in test_out_a

# --- сценарий B: HA не отдаёт прогноз (400) → fallback Open-Meteo, без ошибки на странице
OPENMETEO = [{"date": "2026-12-31", "condition": "rain", "temperature": 3.2, "templow": 1.0},
             {"date": "2027-01-01", "condition": "partlycloudy", "temperature": 2.0, "templow": -2.0},
             {"date": "2027-01-02", "condition": "sunny", "temperature": 0.5, "templow": -4.0}]


def ha400_request(path, payload=None):
    if path == "/api/services/weather/get_forecasts":
        raise jp.HaError("HA 400 на /api/services/weather/get_forecasts")
    return fake_request(path, payload)


jp._request = ha400_request
jp.openmeteo_daily = lambda days: OPENMETEO[:days]
jp.openmeteo_hourly = lambda hours, tz, now: OPENMETEO_H[:hours]
d2 = jp.load(now=NOW)
out2 = jp.render(d2)
checks["B: источник Open-Meteo"] = d2["fc_source"] == "Open-Meteo" and len(d2["forecast"]) == 3
checks["B: почасовой Open-Meteo"] = d2["hc_source"] == "Open-Meteo" and len(d2["hourly"]) == 6 and "Ближайшие часы" in out2
checks["B: без ошибок на странице"] = not any(("Прогноз" in e or "Open-Meteo" in e) for e in d2["errors"]) and "get_forecasts" not in out2 and "Open-Meteo" not in out2
checks["B: прогноз отрендерен"] = daily_days(out2) == 3 and "Сегодня" in out2 and "Завтра" in out2
checks["B: температура из open-meteo"] = "3° / 1°" in out2 and "2° / −2°" in out2 and "−8°" not in out2
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    jp.main_cli("--test", now=NOW)
checks["B: --test показывает источник"] = "(источник: Open-Meteo)" in buf.getvalue() and "не поддерживает get_forecasts" in buf.getvalue()

# --- сценарий C: оба источника упали → ошибка на странице, остальное живо
jp.openmeteo_daily = lambda days: (_ for _ in ()).throw(jp.HaError("Open-Meteo недоступен: timeout"))
d3 = jp.load(now=NOW)
out3 = jp.render(d3)
checks["C: ошибка прогноза на странице"] = any("Open-Meteo недоступен" in e for e in d3["errors"]) and "Open-Meteo недоступен" in out3
checks["C: погода и сенсоры остались"] = d3["weather"] is not None and "Дождь" not in out3 and "Снег" in out3 and "ИБП" in out3
checks["C: --test exit 1"] = jp.main_cli("--test", now=NOW) == 1

# --- сценарий D: FORECAST_SOURCE=none → секции нет, ошибок нет
jp.FORECAST_SOURCE = "none"
d4 = jp.load(now=NOW)
checks["D: прогноз выключен"] = d4["forecast"] == [] and not any(("Прогноз" in e or "Open-Meteo" in e) for e in d4["errors"]) and 'class="fc"' not in jp.render(d4)
jp.FORECAST_SOURCE = "auto"

# --- батарея из VSS API
checks["parse_device"] = (jp.parse_device({"Status": {"Battery": "52"}, "State": "charging"}),
                          jp.parse_device({"Status": {"Battery": "80", "IsCharging": "true"}}),
                          jp.parse_device({"Status": {"Battery": "n/a"}}),
                          jp.parse_device({"Status": {"Battery": "150"}})) == ((52, True), (80, True), (None, None), (100, False))
bh = jp.battery_html((52, True))
checks["battery_html 52% + молния"] = 'width="9.9"' in bh and "<b>52%</b>" in bh and "polygon" in bh
checks["battery_html 100% без молнии"] = 'width="19.0"' in jp.battery_html((100, False)) and "polygon" not in jp.battery_html((100, False))
checks["battery_html нет данных"] = jp.battery_html((None, None)) == "" and jp.battery_html(None) == ""
out_b = jp.render({**d, "battery": (52, True)})
checks["заряд в шапке"] = out_b.index("batt") < out_b.index("Обновлено") and "<b>52%</b>" in out_b
checks["без заряда — только время"] = '<svg class="batt"' not in jp.render({**d, "battery": (None, None)}).split("</header>")[0]
checks["vss_battery без ключа"] = jp.vss_battery("abc") == (None, None)

# --- HMAC-подпись как в libpyvss
import hmac as _hmac, hashlib as _hl
jp.VSS_API_KEY, jp.VSS_API_SECRET = "key", "sec"
h0 = jp._vss_headers("api/device/abc", dt=0)
mac = _hmac.new(b"sec", b"GET\n\napplication/json\nThu, 01 Jan 1970 00:00:00 GMT\n/api/device/abc", _hl.sha256).digest()
checks["HMAC заголовки"] = (h0["Date"] == "Thu, 01 Jan 1970 00:00:00 GMT" and h0["Content-Type"] == "application/json"
                           and h0["Authorization"] == "key:" + __import__("base64").b64encode(mac).decode())
checks["HMAC меняется от пути/времени"] = jp._vss_headers("api/device/abd", dt=0)["Authorization"] != h0["Authorization"] \
    and jp._vss_headers("api/device/abc", dt=1)["Authorization"] != h0["Authorization"]

# --- _vss_get: HMAC → при 401 Basic с key:secret → оба 401 → HaError; 500 → HaError
import urllib.error as _ue, urllib.request as _ur
class _Resp:
    def __init__(self, data, url): self._d, self._u = data, url
    def read(self): return self._d.encode()
    def geturl(self): return self._u
    def __enter__(self): return self
    def __exit__(self, *a): return False
calls = []
def fake_urlopen(req, timeout=None):
    calls.append(req.headers)
    if len(calls) == 1 and scenario["first401"]:
        raise _ue.HTTPError(req.full_url, 401, "Unauthorized", None, None)
    if scenario["all401"]:
        raise _ue.HTTPError(req.full_url, 401, "Unauthorized", None, None)
    if scenario["e500"]:
        raise _ue.HTTPError(req.full_url, 500, "Server Error", None, None)
    if scenario["redirect"] and len(calls) == 1:
        return _Resp('<html>login</html>', 'http://vss:8081/login')   # VSS так отвечает на плохую подпись
    return _Resp('{"UUID": "abc"}', req.full_url)
scenario = {"first401": False, "all401": False, "e500": False, "redirect": False}
_orig_urlopen = _ur.urlopen
_ur.urlopen = fake_urlopen
try:
    calls.clear(); assert jp._vss_get("/api/device/abc") == {"UUID": "abc"}
    checks["_vss_get HMAC: один запрос, подпись проверяется"] = (len(calls) == 1 and calls[0].get("Authorization", "").startswith("key:")
        and calls[0]["Authorization"] == "key:" + __import__("base64").b64encode(_hmac.new(b"sec", ("GET\n\napplication/json\n" + calls[0]["Date"] + "\n/api/device/abc").encode(), _hl.sha256).digest()).decode())
    scenario["first401"] = True; calls.clear(); assert jp._vss_get("/api/device/abc") == {"UUID": "abc"}
    checks["_vss_get: 401 на HMAC → Basic key:secret"] = (len(calls) == 2 and calls[1].get("Authorization") == "Basic " + __import__("base64").b64encode(b"key:sec").decode())
    scenario.update(first401=False, all401=True); calls.clear()
    try: jp._vss_get("/api/device/abc"); checks["_vss_get: оба 401 → HaError"] = False
    except jp.HaError as e: checks["_vss_get: оба 401 → HaError"] = "не приняты" in str(e) and "401" in str(e) and len(calls) == 2
    scenario.update(all401=False, redirect=True); calls.clear(); assert jp._vss_get("/api/device/abc") == {"UUID": "abc"}
    checks["_vss_get: редирект (3xx) на HMAC → Basic"] = len(calls) == 2 and calls[1].get("Authorization", "").startswith("Basic ")
    scenario.update(redirect=False, e500=True); calls.clear()
    try: jp._vss_get("/api/device/abc"); checks["_vss_get: 500 → HaError без Basic"] = False
    except jp.HaError as e: checks["_vss_get: 500 → HaError без Basic"] = "VSS 500" in str(e) and len(calls) == 1
    scenario["e500"] = False
finally:
    _ur.urlopen = _orig_urlopen

jp._vss_get = lambda path: [{"Uuid": "ABC", "Status": {"Battery": "52"}, "State": "charging"},
                            {"uuid": "def", "Status": {"Battery": "7"}, "State": "sleeping"}] if path == "/api/device/" else {"Status": {"Battery": "7"}, "State": "sleeping"}
checks["vss_devices"] = jp.vss_devices() == [("ABC", 52, True, "charging"), ("def", 7, False, "sleeping")]
jp._batt_cache.clear()
U2 = "00000000-0000-4000-8000-000000000001"   # синтетический, формат как у Visionect
checks["vss_battery по uuid"] = jp.vss_battery(U2.upper()) == (7, False) and jp.vss_battery("") == (None, None)
jp._batt_cache.clear()
_orig_vss_get = jp._vss_get
def _no_call(path): raise AssertionError("не должно было быть запроса: " + path)
jp._vss_get = _no_call
checks["uuid фильтруется (path traversal)"] = (jp.vss_battery("../config"), jp.vss_battery("abc"), jp.vss_battery("00000000-0000-4000-8000-000000000002/../../x")) == ((None, None),) * 3
jp._vss_get = _orig_vss_get
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    jp.main_cli("--test", now=NOW)
checks["--test печатает устройства VSS"] = "VSS: ABC батарея=52% (заряжается) state=charging" in buf.getvalue()
jp._batt_cache.clear(); jp.VSS_API_KEY = ""; jp.VSS_API_SECRET = ""
checks["--test: ключ не задан"] = "VSS_API_KEY/VSS_API_SECRET не заданы" in test_out_a

# --- ветер: HA отдаёт km/h → м/с; целые без .0; WIND_UNIT=km/h возвращает км/ч
jp.WIND_UNIT = "m/s"
checks["ветер 20.5 km/h → 5.7 м/с"] = jp.fmt_wind("20.5", "km/h") == "5.7 м/с"
checks["ветер 36 km/h → 10 м/с"] = jp.fmt_wind(36, "km/h") == "10 м/с"
checks["ветер mph/kn"] = jp.fmt_wind("10", "mph") == "4.5 м/с" and jp.fmt_wind("10", "kn") == "5.1 м/с"
checks["ветер без единицы = м/с"] = jp.fmt_wind("3", None) == "3 м/с"
checks["ветер мусор → —"] = jp.fmt_wind("n/a", "km/h") == "—"
jp.WIND_UNIT = "km/h"
checks["WIND_UNIT=km/h"] = jp.fmt_wind("20.5", "km/h") == "20.5 км/ч" and jp.fmt_wind("5", "m/s") == "18 км/ч"
jp.WIND_UNIT = "m/s"

# --- детерминизм: реальное время не должно влиять на selftest (CI упал в 02:13 МСК из-за now-dependent проверки)
from datetime import datetime as _DT
class _FutureDT(_DT):
    @classmethod
    def now(cls, tz=None):
        return _DT(2027, 6, 1, 12, 0, tzinfo=tz or timezone.utc)
_real_dt = jp.datetime
jp.datetime = _FutureDT
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    jp.main_cli("--test", now=NOW)
checks["selftest не зависит от реального времени"] = "Почасовой (" in buf.getvalue() and " 20:00 " in buf.getvalue()
jp.datetime = _real_dt


# --- ревью: устойчивость к мусорным данным и внутренним ошибкам
checks["fmt_temp(None/inf/мусор) → —"] = (jp.fmt_temp(None), jp.fmt_temp("inf"), jp.fmt_temp("x"), jp.fmt_temp(-2.6)) == ("—", "—", "—", "−3°")
checks["fmt_temp: арифметическое округление"] = (jp.fmt_temp(2.5), jp.fmt_temp(-2.5), jp.fmt_temp(3.5), jp.fmt_temp(-0.5)) == ("3°", "−3°", "4°", "−1°")
checks["fmt_wind(None) → —"] = jp.fmt_wind(None, "km/h") == "—" and jp.fmt_wind("inf", "m/s") == "—"
checks["fmt_pop(inf) → пусто"] = jp.fmt_pop("inf") == " "
d_none = jp.load(now=NOW)
out_none = jp.render({**d_none, "forecast": [{"date": "2027-01-01", "condition": "sunny", "temperature": None, "templow": None}],
                      "hourly": [{"dt": NOW, "temperature": None, "pop": None, "condition": "rainy"}]})
checks["None-температуры не печатают None"] = "None" not in out_none and ">—<" in out_none and ">—°" not in out_none
checks["raw_json с datetime"] = '"dt": "20' in jp.raw_json(d) and jp.raw_json({**d, "hourly": [{"dt": NOW, "temperature": 1}]})[0] == "{"
def _boom(): raise RuntimeError("bug")
_orig_lc = jp.load_cached
jp.load_cached = _boom
page = jp.render_now(U2)
checks["render_now переживает внутреннюю ошибку"] = "внутренняя ошибка: RuntimeError: bug" in page and "</html>" in page
jp.load_cached = lambda: (_ for _ in ()).throw(jp.HaError("HA недоступен"))
checks["render_now: HaError → страница с ошибкой"] = "HA недоступен" in jp.render_now() and "</html>" in jp.render_now()
jp.load_cached = _orig_lc
def _boom_batt(u): raise ValueError("vss down")
_ob = jp.vss_battery; jp.vss_battery = _boom_batt
checks["render_now переживает ошибку заряда"] = 'class="cond"' in jp.render_now(U2) and "vss down" not in jp.render_now(U2)
jp.vss_battery = _ob
_orig_req = jp._request
jp._request = lambda path, payload=None: {"not": "a list"} if path == "/api/states" else _orig_req(path, payload)
try: jp.ha_states(); checks["ha_states: не список → HaError"] = False
except jp.HaError: checks["ha_states: не список → HaError"] = True
jp._request = lambda path, payload=None: [{"entity_id": "a.x"}, {"no_id": 1}, "junk"] if path == "/api/states" else _orig_req(path, payload)
checks["ha_states: мусорные строки пропускаются"] = jp.ha_states() == {"a.x": {"entity_id": "a.x"}}
jp._request = _orig_req
checks["без fullwidth-скобок"] = "（" not in pathlib.Path("joan_page.py").read_text(encoding="utf-8")
# --- «ощущается как»: три источника по приоритету (HA → Open-Meteo → формула Стедмана)
fl = jp.feels_like(4, 91, 5.8); fl2 = jp.feels_like(30, 40, 1.0); fl3 = jp.feels_like(-10, 80, 8.0)
checks["feels_like: Стедман (холод+ветер / жара / мороз)"] = abs(fl - (-1.6)) < 0.2 and abs(fl2 - 30.9) < 0.2 and abs(fl3 - (-18.8)) < 0.3
checks["feels_like: мусор → None"] = jp.feels_like(None, 91, 5) is None and jp.feels_like("inf", 1, 1) is None
checks["wind_to_ms"] = abs(jp.wind_to_ms(20.5, "km/h") - 5.694) < 0.01 and jp.wind_to_ms("x", "km/h") is None
checks["ощущается: приоритет атрибута HA"] = d["feels"] == -9 and d["feels_src"] == "HA"
jp._FEELS.update(v=2.5, at=__import__("time").time())
_orig_om_hourly = jp.openmeteo_hourly
jp._FEELS.update(v=None, at=0.0)
# погода без apparent_temperature → формула (T −4.3, RH 82, ветер 3.2 м/с → ≈ −9.3)
states_noattr = [{**x, "attributes": {k: v for k, v in x.get("attributes", {}).items() if k != "apparent_temperature"}} if x["entity_id"] == "weather.forecast_home" else x for x in STATES]
_orig_fake = fake_request
jp._request = lambda path, payload=None: states_noattr if path == "/api/states" else _orig_fake(path, payload)
d_f = jp.load(now=NOW)
checks["ощущается: формула по данным HA"] = d_f["feels_src"] == "формула" and abs(d_f["feels"] - (-9.34)) < 0.2 and "ощущается −9°" in jp.render(d_f)
jp._FEELS.update(v=2.5, at=__import__("time").time())
d_o = jp.load(now=NOW)
checks["ощущается: Open-Meteo current"] = d_o["feels_src"] == "Open-Meteo" and d_o["feels"] == 2.5 and "ощущается 3°" in jp.render(d_o)
jp._FEELS.update(v=None, at=0.0)
jp._request = _orig_fake
out_nofl = jp.render({**d, "feels": None})
checks["ощущается: нет данных → нет строки"] = "ощущается" not in out_nofl
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    jp.main_cli("--test", now=NOW)
checks["--test печатает ощущается + источник"] = "Ощущается: −9° (источник: HA)" in buf.getvalue()

bad = [k for k, v in checks.items() if not v]
for k, v in checks.items():
    print(("ok   " if v else "FAIL ") + k)
print(f"\nhtml {len(out)} bytes; failures: {len(bad)}")
sys.exit(1 if bad else 0)
