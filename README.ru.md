# joan-vss — свой сервер для Joan 6 и страница с данными Home Assistant

[![CI](https://github.com/ahenobarbus/joan-vss/actions/workflows/ci.yml/badge.svg)](https://github.com/ahenobarbus/joan-vss/actions/workflows/ci.yml)
**Русский** | [English](README.md)

Самостоятельный (on-premise) сервер **Visionect Software Suite (VSS) 7.6.5** в docker compose
для e-ink планшетов **Joan 6** без лицензии, плюс сервис **joan-page**, который рендерит для них
страницу: погода, почасовой и дневной прогноз, восход/закат, календарь, датчики и заряд батареи
самого устройства. Всё крутится на домашнем сервере (Linux + Docker) рядом с Home Assistant.

**Статус:** работает на двух Joan 6 (rev 2.5 B2, панель 1024×758), декабрь 2026.

<img src="docs/joan6.jpg" alt="Joan 6 со страницей" width="600">

*Joan 6 со страницей: погода, почасовой и дневной прогноз, заряд батареи в шапке.*

Репозиторий клонируется на сервер целиком (в командах ниже — `/srv/vss`), `.env` заполняется
по `.env.example` и в репозиторий не попадает (он в `.gitignore`). Проект не связан с Visionect —
см. «Лицензии и условия» в конце.

```
                         +------------------+
 Joan 6 xN --TLS:11113-> | vss 7.6.5        |        +----------------+
 Web UI ----:8081----->  | gateway, engine  |  HTTP  | joan-page      |---> HA REST API
                         | WebKit, admin UI |------> | :8080/?uuid=   |---> Open-Meteo
                         | postgres, redis  |        | static HTML    |---> VSS API
                         +------------------+        +----------------+
```

Web UI — `http://<IP_сервера>:8081`. Справа от joan-page: HA REST API (токен) · Open-Meteo (прогноз, без ключа) ·
VSS API `GET /api/device/{uuid}` (заряд батареи, API key). Устройства подключаются к шлюзу по TLS.

## Состав

| Контейнер | Образ | Роль | Порты |
|---|---|---|---|
| `vss` | `visionect/visionect-server-v3:7.6.5` | сервер устройств: gateway (PV3/TLS), engine + WebKit (рендер), админка | `8081` UI, `11113` устройства (`11112` — старое поколение протокола, закрыт) |
| `pdb` | `postgres:16` | БД VSS (`koala`) | только внутри сети compose |
| `vss-redis` | `redis:7-alpine` | кэш/очереди VSS | только внутри сети compose |
| `joan-page` | `python:3.12-slim` + `joan_page.py` | страница для Joan (stdlib, без зависимостей) | `8080` только внутри сети compose |

| Файл | Назначение |
|---|---|
| `README.md` / `README.ru.md` | документация: английская и русская (этот файл) |
| `docker-compose.yml` | весь стек (на сервере — тот же файл в `/srv/vss`) |
| `.env.example` | все переменные с комментариями; реальный `.env` — только на сервере в `/srv/vss` |
| `joan_page.py` | сервис страницы: HTTP-сервер + CLI для проверки (тот же файл смонтирован в контейнер) |
| `selftest_joan_page.py` | 94 проверки скрипта на моках (данные HA/Open-Meteo/VSS, HMAC, CLI, устойчивость к мусору), без сети и серверов |
| `.gitignore` | исключает `.env`, данные, кэш Python |
| `docs/` | фото: устройство со страницей, живой кадр из интерфейса VSS |

## Почему VSS 7.6.5

С **7.7.0** Visionect ввёл обязательные лицензии: без валидного `VSS_LICENSE_ID` лимит устройств
падает до 0. **7.6.5** (январь 2024) — последний образ, опубликованный на Docker Hub до этого, работает
без лицензии и лимита. Это не взлом, а старая версия: без обновлений и патчей безопасности, а по
текущим условиям Visionect лицензия нужна «для всех версий VSS» — для дома приемлемо, для
коммерческого использования покупайте лицензию. Актуальная 9.x даёт только триал на новый инстанс
(см. [Переход на VSS 9.x](#переход-на-vss-9x-триал).

## Установка с нуля (Linux + Docker Compose, x86_64 или arm64)

Нужны Docker и плагин compose. Если до сервера нет SSH/файлообмена, файлы доставляются heredoc'ами
(`sudo tee FILE >/dev/null <<'EOF' … EOF`; без `cat |` — под zsh тот вариант молча не применялся).
Содержимое — из этого каталога.

```bash
# 1. Docker + compose (Ubuntu/Debian; для других дистрибутивов — по документации Docker)
sudo apt update && sudo apt install -y docker.io docker-compose-v2
sudo usermod -aG docker "$USER" && newgrp docker

# 2. Файлы в /srv/vss: docker-compose.yml, joan_page.py (heredoc), .env — по .env.example
sudo mkdir -p /srv/vss && sudo chown "$USER":"$(id -gn)" /srv/vss && cd /srv/vss
# … docker-compose.yml и joan_page.py через sudo tee; затем:
sudo tee .env >/dev/null <<'EOF'
(содержимое .env.example с заполненными HA_TOKEN, VSS_API_KEY, VSS_API_SECRET)
EOF
sudo chown "$USER":"$(id -gn)" .env && chmod 600 .env

# 3. /dev/fuse нужен контейнеру vss
ls -l /dev/fuse || sudo modprobe fuse

# 4. Запуск и проверки
docker compose config -q && docker compose up -d
docker compose ps                      # vss, pdb (healthy), vss-redis, joan-page — Up
docker top vss -eo pid,etime,cmd       # networkmanager / gateway / admin / engine — Running
docker exec vss bash -c 'for p in 8081 11113; do (exec 3<>/dev/tcp/127.0.0.1/$p) 2>/dev/null && echo "$p open" || echo "$p closed"; done'
```

Админка: `http://<IP_сервера>:8081`, логин `admin`, пароль задаётся при первом входе — задать сразу,
порт открыт во всю LAN. Плитка **Firmware Server OFFLINE** на Status — косметика: `firmware.visionect.com:8089`
отдаёт 404, прошивки не нужны.

### Обязательный шаг: TLS-сертификат шлюза

Без сертификата шлюз 7.6.5 рвёт подключения устройств на handshake — Joan (и мобильный Configurator)
ходят к шлюзу по TLS. В `gateway.log` при этом единственная зацепка:
`Couldn't get TLS certificate modification time: stat /opt/visionect/vss/certs/server.crt: no such file or directory`.

```bash
cd /srv/vss
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -keyout /tmp/server.key -out /tmp/server.crt -subj "/CN=<IP_сервера>"
docker cp /tmp/server.crt vss:/opt/visionect/vss/certs/server.crt
docker cp /tmp/server.key vss:/opt/visionect/vss/certs/server.key
rm -f /tmp/server.key /tmp/server.crt
docker compose restart vserver3        # сертификат лежит в volume vss_vss_certs, переживает пересоздание
```

### API key для joan-page

*Users* → пользователь (удобно отдельный `joan-page`) → сгенерировать **API key** и **API secret** →
в `.env` (`VSS_API_KEY`, `VSS_API_SECRET`, в одинарных кавычках). Пароль админа нигде не хранится;
ключ отзывается регенерацией секрета.

### Токен Home Assistant

HA → профиль пользователя → **Безопасность → Long-lived access tokens** → создать → `HA_TOKEN` в `.env`.

## Подключение устройств Joan

Устройства с Bluetooth (Joan 6 rev 2.5) настраиваются **мобильным Joan Configurator**, остальные —
настольным по micro-USB (https://files.visionect.com/VisionectConfigurator/).

1. В приложении: Wi‑Fi → **Advanced connectivity** → нажать на сервер → **ввести IP сервера** (порт 11113).
   Не выбирать из «Cloud servers» — там по умолчанию облако Joan.
2. Требования к Wi‑Fi: Joan 6 — **только 2.4 ГГц**, b/g/n, **без Wi‑Fi 6 (ax)**, каналы 1–11, 20 МГц,
   WPA2‑PSK AES. Неверная полоса выглядит как «timeout 11113».
3. Первый контакт: в `gateway.log` появится `New PV3 connection from <ip>`, перед ним дважды
   `[error] couldn't get device session "<uuid>": not found` — норма (сессии ещё нет, VSS создаёт
   дефолтную с `http://demo.visionect.com/clock/`).
4. В админке: *Set user-friendly name*; *Change display orientation* → **Landscape** (по умолчанию
   Portrait 90°); каждой Joan — свой URL (см. ниже); *Advanced → Status & Settings* → снять
   *Automatic update to latest firmware*, если не хотите никаких прошивок.
5. Режим «от батареи»: *Sleep → Periodical*, **30 мин** (минимум в 7.6.5), Sleep Manager включается в
   *Settings → Global → Features*; *Settings → Automatic page reload* = **1500 с** (чуть короче синка,
   чтобы к пробуждению кадр был свежим). Альтернатива — *Idle Threshold* < 30 мин: сессия пересоздаётся
   на каждом синке и страница грузится заново.

После любого изменения страницы: *Devices → Restart session* — WebKit держит старый кадр,
*Refresh content* его не перезагружает.

## Страница joan-page

**URL устройства:** `http://joan-page:8080/?uuid=<UUID устройства>` (UUID — из списка *Devices*,
в API поле называется `Uuid`). Без `uuid` — всё то же, но без заряда батареи.

**Что на экране** (сверху вниз, резиновая вёрстка под весь экран):

| Секция | Источник | Примечание |
|---|---|---|
| Шапка: дата, батарея (иконка + %, молния при зарядке), «Обновлено HH:MM» | VSS API `GET /api/device/{uuid}` → `Status.Battery`, `Status.IsCharging`/`State` | кэш `CACHE_TTL` |
| Погода: температура, иконка, условие, ощущается/влажность/ветер/восход-закат | `WEATHER_ENTITY` (текущее), `sun.sun`; «ощущается» — см. ниже | ветер пересчитывается в `WIND_UNIT` (HA отдаёт km/h) |
| «Дома»: до 3 датчиков | `INDOOR_ENTITIES` | справа от погоды; если пусто — погода на всю ширину |
| Ближайшие часы: время, иконка, температура, вероятность осадков (≥10 %) | HA `weather.get_forecasts` hourly → fallback Open-Meteo | `HOURLY_HOURS` колонок, начиная со следующего целого часа |
| На несколько дней: день, иконка, мин/макс | HA daily → fallback Open-Meteo | `FORECAST_DAYS` |
| Календарь: ближайшие события | `CALENDAR_ENTITIES` (`calendar.get_events`) | до 3, закончившиеся отбрасываются |
| Датчики: список | `ENTITIES` | |
| Ошибки HA/VSS | | серая плашка — чтобы было видно на экране |

Недоступные сущности (`unavailable`/`unknown`) на страницу не попадают (видны в `--test`).
Если есть календарь или датчики — включается «плотный» режим (`html.dense`, масштаб 0.85).

<img src="docs/page-live-preview.png" alt="Живой кадр страницы в веб-интерфейсе VSS" width="600">

*Живой кадр в веб-интерфейсе VSS (1024×758).*

**«Ощущается как».** Три источника по приоритету: атрибут `apparent_temperature` у weather-сущности
HA (met.no его не отдаёт); `current.apparent_temperature` из Open-Meteo (модель Стедмана с учётом
солнечной радиации, забирается вместе с почасовым прогнозом); иначе Australian Apparent Temperature
по данным HA — `AT = T + 0.33·e − 0.70·v − 4`, где `e = RH/100 · 6.105 · exp(17.27T/(237.7+T))` —
давление пара в гПа, `v` — ветер в м/с (влажность занижает ощущение в жару, ветер усиливает холод).
`--test` печатает, какой источник сработал.

**Вёрстка.** Все размеры в `rem` от `html{font-size:2vw}` (1rem = 2 % ширины вьюпорта), тело
`100vw×100vh`, секции растянуты по высоте (`align-content:space-between`). Поэтому страница занимает
весь экран на любой панели — у Joan 6 rev 2.5 это **1024×758**, а не 800×600 (фиксированные 800×600
оставляли ~25 % пустыми). Общий масштаб — одно число `2vw`. Шрифт — DejaVu Sans из контейнера VSS;
свои шрифты можно положить в volume `vss_vss_fonts` (`/usr/share/fonts/truetype/customfonts`).

**Источники прогноза.** Не каждая weather-интеграция HA отдаёт прогноз (`weather.get_forecasts` → 400).
`FORECAST_SOURCE=auto` сначала пробует HA, при отказе берёт Open-Meteo (бесплатно, без ключа,
координаты и часовой пояс — из конфига HA, WMO-коды → условия HA). `none` — без прогноза.

**Аутентификация в VSS API.** HMAC-подпись как в официальной `libpyvss`:
`Authorization: <key>:<Base64(HMAC-SHA256(secret, "METHOD\n<body>\ncontent-type\n<date>\n/<endpoint>"))>`,
заголовки `Date` (RFC 1123 GMT), `Content-Type: application/json`. При 401/403 — запасной Basic auth
с `key:secret` (VSS это тоже принимает).

### Переменные `.env`

Полный список с комментариями — в `.env.example`. Ключевые: `HA_URL`, `HA_TOKEN`, `WEATHER_ENTITY`,
`INDOOR_ENTITIES`, `ENTITIES`, `CALENDAR_ENTITIES`, `FORECAST_SOURCE`, `FORECAST_DAYS`, `HOURLY_HOURS`,
`WIND_UNIT`, `VSS_URL`, `VSS_API_KEY`, `VSS_API_SECRET`. Значения с `$` — в одинарных кавычках
(compose иначе интерполирует). После правки — `docker compose up -d` (пересоздаёт `joan-page`).

### Команды joan-page

```bash
docker compose exec joan-page python3 /app/joan_page.py --test   # данные HA, прогноз (+источник), календарь, датчики, устройства VSS, ошибки
docker compose exec joan-page python3 /app/joan_page.py --list   # все entity_id HA: id, имя, состояние
docker compose exec joan-page python3 /app/joan_page.py --html   # готовый HTML в stdout
docker exec vss python3 -c "import urllib.request as u;print(u.urlopen('http://joan-page:8080/?uuid=<UUID>',timeout=8).read()[:600])"  # что видит VSS
```

HTTP внутри сети compose: `/` (страница), `/health`, `/raw` (JSON данных), `/entities` (список HA).
В контейнере `vss` нет `curl`/`ss` — проверки через его `python3` или `bash /dev/tcp`.

## Эксплуатация

```bash
cd /srv/vss
docker compose ps && docker stats --no-stream | grep -E 'vss|joan'
docker logs -f vss                           # только stdout supervisord'а
ls logs/ && tail -f logs/gateway.log         # настоящие логи: admin, engine, gateway, networkmanager
docker compose exec joan-page python3 /app/joan_page.py --test
```

Память: VSS idle ≈ 0.55 ГБ + WebKit-сессия на каждое устройство; `joan-page` ≈ 20 МБ.

**Обновление `joan_page.py` на сервере.** Правите файл здесь → `python3 selftest_joan_page.py`
→ переносите файл на сервер целиком (scp или heredoc; содержимое — из этого каталога):

```bash
# на сервере
cd /srv/vss
sudo tee joan_page.py >/dev/null <<'PYEOF'
…содержимое joan_page.py…
PYEOF
docker compose restart joan-page
docker compose exec joan-page python3 /app/joan_page.py --test
```

Файл смонтирован в контейнер как `./joan_page.py:/app/joan_page.py:ro` — после рестарта сервис
работает с новой версией. После обновления — *Restart session* в VSS. То же самое для
`docker-compose.yml` (затем `docker compose config -q && docker compose up -d`).

**Бэкап.**

```bash
cd /srv/vss
docker exec pdb pg_dump -U visionect koala > koala-$(date +%F).sql
sudo docker run --rm -v vss_vss_config:/from -v "$PWD/backup:/to" alpine cp -a /from/. /to/config
sudo docker run --rm -v vss_vss_devices:/from -v "$PWD/backup:/to" alpine cp -a /from/. /to/devices
sudo docker run --rm -v vss_vss_certs:/from -v "$PWD/backup:/to" alpine cp -a /from/. /to/certs
```

`docker compose down` данные не трогает; `down -v` удалит volumes VSS (конфиг, устройства, сертификат).

## Диагностика

| Симптом | Причина | Действие |
|---|---|---|
| Мобильный Configurator: «timeout / port 11113», порт с LAN открыт | шлюз без TLS-сертификата; в `gateway.log` `Couldn't get TLS certificate modification time` | сертификат, см. выше; затем в приложении Advanced connectivity → IP сервера |
| То же, сертификат на месте | облачный сервер в Advanced connectivity; Wi‑Fi 5 ГГц / ax | ввести IP; проверить параметры Wi‑Fi |
| Устройство не появляется в *Devices* | пакеты не доходят | `tail -f logs/gateway.log` во время попытки; `sudo ss -ltnp \| grep 11113`; ufw |
| `[error] couldn't get device session … not found` при первом контакте | норма | — |
| «Failed to load preview» в карточке устройства | баг live image API ≤7.7.x (fixed in 7.8.0) | косметика; живой кадр — на Status → Online devices; истина — экран |
| На экране/превью старая страница | WebKit не перезагружал URL | *Devices → Restart session* (при необходимости *Clear web cache*) |
| Заряд не показывается | нет `?uuid=`, нет ключей или 401 | `--test` покажет `VSS: …`; ключи в `.env` в одинарных кавычках |
| `HA 400` на `get_forecasts` | интеграция без прогноза | `FORECAST_SOURCE=auto` уже уходит в Open-Meteo; `none` — выключить |
| `ОШИБКА: HA_TOKEN не задан` / `HA 401` | токен | создать long-lived token, `docker compose up -d` |
| `VSS 401: API key/secret не приняты` | ключ/секрет | перегенерировать в *Users*, обновить `.env` |
| `firmware.visionect.com:8089` OFFLINE на Status | старый endpoint | игнорировать |
| `python3: can't open file '//joan_page.py'` | путь | в контейнере `/app/joan_page.py` |
| На экране плашка «внутренняя ошибка: …» | неожиданное исключение в `joan-page` | `docker compose logs joan-page` — там traceback; `--html` воспроизводит локально |
| `VSS вернул не JSON` / после обновления ключа снова 401 | VSS редиректит на /login — подпись не принята | перегенерировать key/secret, проверить одинарные кавычки в `.env` |

## Переход на VSS 9.x (триал)

В `.env`: `VSS_IMAGE=visionect/visionect-server-v3:latest`, в compose раскомментировать `VSS_LICENSE_ID`.
Новый инстанс стартует с триалом; после его окончания без оплаты устройства отключатся. Перед
переходом — бэкап: миграция БД 7.6.5 → 9.x необратима. Официальный compose для 9.x использует
postgres:18 с другим layout тома.

## Решения и ограничения

* VSS 7.6.5 — старая версия без патчей: `8081` не публиковать наружу (NPM/интернет), контейнер
  `privileged` — как в официальном compose; всё живёт только в LAN.
* `11112` закрыт — это порт первого поколения протокола (Visionect 6" Sign), Joan он не нужен.
* `postgres`/`redis` зафиксированы по мажорным версиям: апгрейд Postgres = dump/restore.
* `joan-page` — только stdlib (никаких pip-установок в образе), наружу не публикуется, токены
  только в `.env`. Контейнер закрыт наглухо: `read_only`, `cap_drop: ALL`, `no-new-privileges`,
  healthcheck по `/health`. `?uuid=` валидируется (только hex и дефисы — значение попадает в путь
  запроса к VSS API). Все внешние источники с fallback, `unavailable`-сущности пропускаются — на
  «глухом» дисплее ошибки показываются только когда это действительно ошибка конфигурации;
  любая внутренняя ошибка рендерится страницей с плашкой «внутренняя ошибка», а не обрывом соединения.
* `/raw` и `/entities` — отладочные эндпоинты (данные HA целиком), доступны только внутри сети compose.
* Отзыв API key — регенерация секрета в *Users*; пароль админа в системе не используется.
* Ориентация по умолчанию в UI — Portrait 90°, для горизонтально стоящей Joan 6 нужно Landscape.

## Разработка

`joan_page.py` намеренно один файл без зависимостей (single-file by design): он монтируется
в контейнер как есть и переносится на сервер одним heredoc'ом. Правки проверяются без сети и серверов:

```bash
python3 selftest_joan_page.py     # 94 проверки: моки HA/Open-Meteo/VSS, HMAC-вектор, REST, CLI, мусорные данные
python3 -m py_compile joan_page.py
docker compose --env-file .env.example config -q   # без .env compose ругается на незаданные переменные
```

Новые проверки добавляются в `selftest_joan_page.py` вместе с правками — это единственная
подстраховка перед переносом файла на сервер, где кроме `--test` ничего нет.
Те же проверки и `docker compose config` гоняются в GitHub Actions (`.github/workflows/ci.yml)`.

## Эволюция проекта

1. Стек VSS 7.6.5 в docker compose; устройства не подключались, пока шлюзу не дали TLS-сертификат.
2. `joan-page`: HA REST → статичный HTML; интеграция погоды HA не отдаёт прогноз → fallback Open-Meteo.
3. Ветер в м/с; крупная вёрстка + почасовой прогноз; заряд батареи в шапке через VSS API;
   аутентификация по API key (HMAC) вместо пароля админа.
4. Выяснилось, что панель Joan 6 rev 2.5 — 1024×758: вёрстка переведена на `rem` от ширины вьюпорта.

## Лицензии и условия

* Репозиторий содержит только собственный код и конфигурацию (compose, страница). Образ VSS
  скачивается с Docker Hub Visionect и распространяется по условиям Visionect.
* Использование VSS 7.6.5 без лицензии — на ваш страх и риск: по действующим условиям Visionect
  лицензия нужна для всех версий VSS. Для коммерческого использования покупайте лицензию.
* «Joan» и «Visionect» — товарные знаки их владельца; проект не аффилирован с компанией.
* Код проекта распространяется по лицензии MIT (см. `LICENSE`).
