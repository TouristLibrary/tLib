# Развертывание TlibWebApp

Инструкция по установке и запуску приложения на Ubuntu Server.

## Предварительный шаг

Перед установкой приложения подготовьте сервер по инструкции [PREDEPLOY.md](PREDEPLOY.md) (создание ВМ, ОС, SSH, firewall).


## Установка (5 минут)

### Шаг 1: Подготовка директории на сервере

**Рекомендуемое расположение:** `/opt/TlibWebApp`

Подключитесь к серверу по SSH и создайте директорию:

```bash
ssh tlib-admin@server-ip

sudo mkdir -p /opt/TlibWebApp && sudo chown $USER:$USER /opt/TlibWebApp
```

> **Примечание:** Директорию в `/opt/` нельзя создать без sudo. Если вы используете WinSCP и видите ошибку "Permission denied", сначала выполните команды выше через SSH терминал (в WinSCP: Ctrl+T).

**Альтернативные варианты:**
- `/srv/TlibWebApp` — также стандартное место для сервисов
- `/home/tlib-admin/TlibWebApp` — для тестирования (не требует sudo)

**Отдельные диски для данных (если подготовлены в [PREDEPLOY.md](PREDEPLOY.md)):**

Если на сервере настроены отдельные диски (например, быстрый SSD для БД/кеша и медленный для архивов), создайте симлинки до копирования файлов:

```bash
# Быстрый диск — БД и кеш
for d in data.db data.cache; do sudo ln -s /mnt/fast/$d /opt/TlibWebApp/$d; done

# Медленный диск — архивы, загрузки, бэкапы
for d in data data.up data.new data.old; do sudo ln -s /mnt/slow/$d /opt/TlibWebApp/$d; done
```

> Симлинки прозрачны для приложения — оно работает с привычными путями (`data/`, `data.db/` и т.д.), а данные физически лежат на нужных дисках. Замените `/mnt/fast` и `/mnt/slow` на ваши реальные точки монтирования.

### Шаг 2: Копирование файлов на сервер

Скопируйте на сервер следующие директории и файлы:

| Тип | Что копировать |
|-----|----------------|
| Бэкенд | `config/`, `middlewares/`, `routers/`, `services/` |
| Фронтенд | `js/`, `css/`, `svg/` |
| Ресурсы | `assets/` |
| Скрипты установки | `tools/` (содержит `install_ubuntu*.sh`) |
| Скрипты запуска | `start_ubuntu*.sh` (в корне проекта) |
| Корневые файлы | `app.py`, `logging_config.py`, `requirements.txt`, `index.html`, `about.html`, `admin.html`, `login.html`, `upload.html`, `cloud.html`, `oldscan.html`, `png-viewer.html` |
| Документация | `doc/` (опционально) |

**Через SCP:**
```bash
# Директории
scp -r config middlewares routers services js css svg assets tools \
  tlib-admin@server-ip:/opt/TlibWebApp/

# Корневые файлы
scp app.py logging_config.py requirements.txt \
  index.html about.html admin.html login.html upload.html cloud.html oldscan.html png-viewer.html \
  start_ubuntu*.sh \
  tlib-admin@server-ip:/opt/TlibWebApp/
```

**Через WinSCP:** Подключитесь по SFTP, перейдите в `/opt/TlibWebApp/`, скопируйте перечисленные выше директории и файлы.

### Шаг 3: Настройка конфигурации

**Пути к архивам, кешу и базе данных** по умолчанию относительные и работают с симлинками из Шага 1. Если раскладка дисков отличается — скорректируйте нужную константу в указанном файле:

| Константа | Файл | По умолчанию |
|-----------|------|--------------|
| `DATA_DIRECTORY` | `config/app.py` | `"data"` |
| `CACHE_DIRECTORY` | `config/app.py` | `"data.cache"` |
| `DATABASE_PATH` | `config/database.py` | `"data.db/tlib.db"` |

**Размер кеша:** в `config/cache.py` значение `MAX_CACHE_SIZE` по умолчанию — 150 ГБ. Убедитесь, что на диске с кешем достаточно места, или уменьшите:

```python
MAX_CACHE_SIZE: int = 150 * 1024 * 1024 * 1024  # 150 ГБ
```

**Admin-панель и почта:** настройте доступ в `data.secret/.env`. Каталог не создаётся автоматически до первого запуска приложения — создайте его перед редактированием:

```bash
mkdir -p /opt/TlibWebApp/data.secret
nano /opt/TlibWebApp/data.secret/.env
```

Укажите email суперадмина, URL сайта, SMTP-доступ и (при необходимости) флаг cookie:

```
ROOT_ADMIN_EMAIL=admin@example.com
SITE_URL=https://yourdomain.com
SMTP_SENDER=you@gmail.com
SMTP_PASSWORD=пароль-приложения
# Необязательные, показаны значения по умолчанию:
# SMTP_SERVER=smtp.gmail.com
# SMTP_PORT=587
# AUTH_COOKIE_SECURE=true
# LOG_DEBUG_LEVEL=OFF
```

`ROOT_ADMIN_EMAIL` — всегда имеет права админа, нельзя отобрать через UI. Первый вход: откройте `https://yourdomain.com/admin`, введите email, кликните magic link из письма. Остальным админам права выдаются через секцию управления внизу страницы `/admin`.

`SITE_URL` также определяет префикс `[<домен>]` в теме всех исходящих писем (алерты, дайджест, уведомления о загрузке/публикации/удалении отчётов) — см. `MAIL_SUBJECT_PREFIX` в `config/security.py` и [ALERTS.md](details/ALERTS.md#структура-письма-алерта). Если `SITE_URL` не задан, тема начинается с заглушки `[tLib-unknown-host]`.

**SMTP обязателен для входа:** без `SMTP_SENDER` и `SMTP_PASSWORD` magic link не отправляется, и войти в `/admin` или `/upload.html` невозможно (`services/auth/email_service.py` вернёт ошибку отправки). Для Gmail с включённой 2FA используйте [App Password](https://myaccount.google.com/apppasswords), а не обычный пароль аккаунта. Проверить SMTP-настройки перед запуском можно утилитой `tools/check_smtp_gmail.py`.

`AUTH_COOKIE_SECURE` — флаг `Secure` на session-cookie, запрещающий браузеру отправлять его по незашифрованному HTTP. По умолчанию (если переменная не задана) — `true` (fail-secure): подходит для деплоя за HTTPS (Caddy или Tailscale Funnel). Для локального HTTP-режима (`start_ubuntu_local.sh`) задайте `AUTH_COOKIE_SECURE=false` явно, иначе браузер не сохранит cookie и вход не сработает.

**Смена сети у администратора:** сессия администратора при смене подсети (`/24` IPv4, `/64` IPv6) **не сбрасывается** — IP не является фактором аутентификации, а смена сети (мобильный интернет, VPN, поездка) для админа обычное дело. Вместо отказа в доступе пишется событие `ADMIN_IP_CHANGE` в `critical.log` (уровень LOW), которое попадает в суточный дайджест и в плитку «Admin IP Change» панели «Безопасность» на `/admin`. После записи IP сессии обновляется, поэтому одна смена сети даёт одну запись. Если смена сети не ваша — нажмите «Выйти со всех устройств» и войдите заново. Ограничение: при использовании Tailscale Funnel (`start_ubuntu_tailscale_funnel.sh`) событие не сработает, так как uvicorn запускается без `--proxy-headers` и все клиенты видны с одного адреса прокси.

**Production-режим:** отключите отладочное логирование.

`LOG_DEBUG_LEVEL` в `config/app.py` по умолчанию `"OFF"` и переопределяется переменной окружения `LOG_DEBUG_LEVEL` из `data.secret/.env` — так можно включить `debug.log` на тестовом стенде (`LOG_DEBUG_LEVEL=DEBUG`) без правки кода. На production `.env` эту переменную не задавайте — сработает дефолт `"OFF"`.

Убедитесь, что в `js/config/constants.js` стоит:

```javascript
export const DEBUG_MODE = false;
```

> `LOG_DEBUG_LEVEL = "OFF"` отключает запись серверного `debug.log`. `DEBUG_MODE = false` подавляет `console.log`/`console.debug` в браузере у пользователей.

### Шаг 4: Установка зависимостей

```bash
cd /opt/TlibWebApp && chmod +x tools/*.sh start_ubuntu*.sh
```

Выберите режим развертывания и запустите соответствующий скрипт:

| Режим | Команда | Подходит для |
|-------|---------|--------------|
| **A. Локальный** | `./tools/install_ubuntu_local.sh` | Внутренняя сеть, тестирование |
| **B. Tailscale Funnel** | `./tools/install_ubuntu_tailscale_funnel.sh` | Публичный HTTPS без настройки DNS |
| **C. Caddy** | `./tools/install_ubuntu_caddy.sh домен email` | Production с собственным доменом |

**Предварительно для Caddy (вариант C):**  
Настройте DNS запись вашего домена на IP сервера. См. [Инструкция по настройке DNS](details/DNS_SETUP.md).

**После установки для Tailscale Funnel (вариант B):**
```bash
sudo tailscale up && sudo tailscale set --operator=$USER
```

> **Автоматически создаваемые директории:**
> Скрипты установки и приложение автоматически создают все необходимые рабочие директории:
> - `data/`, `css/`, `js/`, `assets/`, `logs/` — при установке
> - `data.up/`, `data.new/`, `data.old/`, `data.up/10_up/`, `data.up/20_go/`, `data.up/30_processing/`, `data.up/40_error/` — при запуске приложения
> - `data.cache/`, `data.db/` — при первом использовании
>
> Исключение — `data.secret/`: приложение создаёт её само при инициализации `auth.db`, но для `.env` (Шаг 3) каталог нужен раньше первого запуска, поэтому там он создаётся вручную (`mkdir -p`).
>
> Если симлинки на отдельные диски уже созданы (Шаг 1), скрипты корректно используют их — директории создаются на целевых дисках. Остальное создавать вручную **не нужно**.

### Шаг 5: Запуск приложения

Запустите соответствующий скрипт:

```bash
# Для локального режима
./start_ubuntu_local.sh

# Для Tailscale Funnel
./start_ubuntu_tailscale_funnel.sh

# Для Caddy
./start_ubuntu_caddy.sh

# Или используйте универсальный wrapper (по умолчанию Tailscale Funnel)
./start_ubuntu.sh
```

**Доступ к приложению:**
- Локальный режим: `http://IP-СЕРВЕРА:8080/`
- Tailscale Funnel: `https://hostname.tailnet-name.ts.net/`
- Caddy: `https://yourdomain.com/`

---

## Проверка работоспособности

1. Откройте адрес приложения в браузере (`https://yourdomain.com` или Tailscale URL)
2. Должна загрузиться форма поиска
3. Введите любые параметры и нажмите "Найти"
4. Кликните на шифр в результатах — должен открыться список файлов архива

### Автоматическая верификация

На **рабочей машине** (не на сервере) запустите тесты — см. [tests/README.md](../tests/README.md).

---

## Автозапуск при перезагрузке

### systemd (рекомендуется)

```bash
sudo nano /etc/systemd/system/tlibapp.service
```

**Для локального режима:**
```ini
[Unit]
Description=TlibWebApp FastAPI Server (Local)
After=network.target

[Service]
Type=simple
User=tlib-admin
WorkingDirectory=/opt/TlibWebApp
ExecStart=/opt/TlibWebApp/start_ubuntu_local.sh
Restart=always
RestartSec=10
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
```

> **`TimeoutStopSec=15`** — страховка на случай, если graceful shutdown залипнет (например, на `to_thread`-операциях File Watcher), а не основной механизм остановки. Значение 15, а не меньше — чтобы не обрезать штатную отмену фоновых задач в `lifespan` при обычном рестарте.
>
> Сами зависшие запросы обрывает uvicorn: стартовые скрипты запускают его с `--timeout-graceful-shutdown 10`. Без этого флага uvicorn на остановке ждёт все открытые соединения и фоновые задачи запросов без ограничения — подготовку большого архива (на проде до 43 с) или клиента, который минутами не досылает форму поиска, — и остановку обрывает только SIGKILL systemd. С флагом через 10 с незавершённые запросы отменяются, и сервер штатно проходит shutdown-ветку `lifespan` (сброс статистики, остановка воркера рендера). Значение флага должно быть меньше `TimeoutStopSec`, иначе systemd убьёт процесс раньше. Прерванная подготовка архива восстанавливается сама: lock без `_prepare.json` снимается через `CACHE_STALE_LOCK_TIMEOUT_MINUTES` (5 мин), частичный PDF докручивается при следующем просмотре.
>
> Если юнит создан до появления `TimeoutStopSec` в этой инструкции, systemd ждёт 90 с по умолчанию. Проверка: `systemctl show tlibapp -p TimeoutStopUSec`. Добавить одной командой, без редактора и без рестарта сервиса (создаётся файл-дополнение к юниту, значение подействует при следующей остановке; последняя команда должна напечатать `TimeoutStopUSec=15s`):
>
> ```bash
> sudo mkdir -p /etc/systemd/system/tlibapp.service.d && printf '[Service]\nTimeoutStopSec=15\n' | sudo tee /etc/systemd/system/tlibapp.service.d/override.conf >/dev/null && sudo systemctl daemon-reload && systemctl show tlibapp -p TimeoutStopUSec
> ```

**Для Tailscale Funnel:**

> **Funnel настраивается один раз, отдельно от сервиса.** Конфигурация Tailscale Funnel персистентна — она хранится в состоянии `tailscaled` и переживает перезагрузки; сам `tailscaled` восстанавливает её после каждого старта, когда будет готов. Поэтому **не** вызывайте `tailscale funnel` из стартового/стоп-скрипта сервиса:
> - на старте сразу после загрузки `tailscaled` может быть ещё в состоянии `Starting` → `tailscale funnel --bg` вернёт ошибку, и до следующей перезагрузки сайт останется без публичного доступа (сам процесс приложения при этом поднимется нормально);
> - на остановке `tailscale funnel reset` может зависнуть, и systemd будет ждать `TimeoutStopSec` (по умолчанию 90 с) перед SIGKILL — перезагрузка/рестарт становятся медленными.
>
> Правильный порядок: включить Funnel **один раз** командой `tailscale funnel --bg 8080`, а юнит сервиса указывает на `start_ubuntu_local.sh` (тот же порт и хост, но без вызовов `tailscale`):

```ini
[Unit]
Description=TlibWebApp FastAPI Server (Tailscale Funnel)
After=network-online.target tailscaled.service
Wants=network-online.target tailscaled.service

[Service]
Type=simple
User=tlib-admin
WorkingDirectory=/opt/TlibWebApp
ExecStart=/opt/TlibWebApp/start_ubuntu_local.sh
Restart=always
RestartSec=10
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
```

> **Почему `Wants=`, а не `Requires=` для tailscaled:** сайт должен подниматься даже если Tailscale временно недоступен — без него теряется только публичный доступ, локальный/LAN остаётся рабочим. С `Requires=` остановка/сбой tailscaled остановил бы и приложение.
>
> `start_ubuntu_tailscale_funnel.sh` при этом не становится лишним — используйте его для ручных/интерактивных запусков (например, при первичной настройке Funnel) и для смены порта/hostname; под systemd постоянно работает не он.

> **Диск данных на отдельном носителе:** если `data/` (или `data.db`/`data.cache`) — симлинк на отдельный диск (USB, сетевой том), который монтируется не сразу при загрузке, добавьте в секцию `[Unit]` директиву `RequiresMountsFor=/путь/к/точке/монтирования` (например, `RequiresMountsFor=/mnt/usb_drive`). Она заставляет systemd дождаться монтирования перед стартом сервиса — без неё возможна гонка, когда `ExecStart` запускается раньше, чем диск примонтирован, и падает на создании рабочих директорий.

**Для Caddy:**
```ini
[Unit]
Description=TlibWebApp FastAPI Server (Caddy)
After=network.target caddy.service
Requires=caddy.service

[Service]
Type=simple
User=tlib-admin
WorkingDirectory=/opt/TlibWebApp
ExecStart=/opt/TlibWebApp/start_ubuntu_caddy.sh
Restart=always
RestartSec=10
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
```

Активация:
```bash
sudo systemctl daemon-reload && sudo systemctl enable tlibapp && sudo systemctl start tlibapp
```

---

## Публичный доступ (HTTPS)

### Tailscale Funnel (простой вариант)

Для публикации приложения в интернет без настройки портов и SSL:

1. Используйте `./tools/install_ubuntu_tailscale_funnel.sh` при установке
2. Настройте Tailscale: `sudo tailscale up` и `sudo tailscale set --operator=$USER`
3. Запустите: `./start_ubuntu_tailscale_funnel.sh`

Результат: публичный HTTPS адрес вида `https://hostname.tailnet-name.ts.net`

#### Watchdog публичной доступности (рекомендуется для Funnel)

Известный класс багов Tailscale: узел может сменить «домашний» DERP-релей (например, из-за разницы в задержке до соседних регионов всего в 1 мс), при этом пиры и ingress-серверы Funnel продолжают слать трафик на старый релей. Публичный сайт и SSH через tailnet перестают быть доступны на неопределённое время (наблюдалось — почти 2 часа), хотя сам сервер и приложение полностью исправны. Диагностический признак: `tailscale funnel status` по-прежнему пишет «Funnel on», `tailscale status --json` не показывает никаких `Health`-предупреждений, `localhost:8080` отвечает 200 — но публичный URL не открывается (в браузере обычно `PR_END_OF_FILE_ERROR`). Лечится только перезапуском `tailscaled` или перезагрузкой сервера; способа закрепить домашний DERP штатными средствами Tailscale нет.

Обычная проверка `curl https://hostname.tailnet-name.ts.net/` **не годится** для обнаружения — с самого сервера (и с любой машины в том же tailnet) имя резолвится через MagicDNS в адрес tailnet (`100.x.x.x`) и всегда отвечает 200, минуя реальный публичный ingress. Проверять нужно через собственный DNS-over-HTTPS, чтобы имя резолвилось так же, как для внешнего браузера:

```bash
curl --doh-url https://dns.google/dns-query https://hostname.tailnet-name.ts.net/health
```

Скрипт `tools/tlib-net-watchdog.sh` автоматизирует эту проверку: если локальное приложение отвечает, а публичный путь — нет (после двух попыток с паузой), перезапускает `tailscaled`. Установка (на сервере, после копирования `tools/`):

```bash
chmod +x /opt/TlibWebApp/tools/tlib-net-watchdog.sh

sudo tee /etc/systemd/system/tlib-net-watchdog.service >/dev/null <<'EOF'
[Unit]
Description=Watchdog публичной доступности TlibWebApp через Tailscale Funnel
After=network-online.target tailscaled.service

[Service]
Type=oneshot
ExecStart=/opt/TlibWebApp/tools/tlib-net-watchdog.sh https://hostname.tailnet-name.ts.net/health
EOF

sudo tee /etc/systemd/system/tlib-net-watchdog.timer >/dev/null <<'EOF'
[Unit]
Description=Периодическая проверка публичной доступности TlibWebApp

[Timer]
OnBootSec=5min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF

sudo systemctl daemon-reload && sudo systemctl enable --now tlib-net-watchdog.timer
```

Проверка: `journalctl -u tlib-net-watchdog -n 10 --no-pager` — без строки о перезапуске означает, что публичный путь сейчас живой; `systemctl list-timers tlib-net-watchdog` показывает следующий запуск.

> Для варианта с Caddy этот watchdog не нужен — там нет Tailscale Funnel и связанного с ним класса сбоев.

### Caddy + Let's Encrypt (с доменом)

Для развертывания с собственным доменом:

1. Настройте DNS запись (A или AAAA) для вашего домена на IP сервера
2. Используйте `./tools/install_ubuntu_caddy.sh yourdomain.com admin@yourdomain.com`
3. Запустите: `./start_ubuntu_caddy.sh`

Результат: автоматический HTTPS через Let's Encrypt на вашем домене

**Управление Caddy:**
```bash
sudo systemctl status caddy    # Статус
sudo systemctl restart caddy   # Перезапуск
sudo journalctl -u caddy -f    # Логи
```

---

## Зеркало data/ в pCloud (необязательно)

Каталог отчётов `data/` можно автоматически зеркалировать в облако pCloud —
одновременно резервная копия и публичное зеркало для ссылок вида
`PCLOUD_DATA_BASE_URL` (`config/database.py`). Синхронизация выполняется
программой **rclone** через systemd-службу и таймер (раз в 15 минут), полностью
вне кода приложения — без неё сайт работает как обычно.

Ниже — минимальная настройка для пользователя `tlib-admin` и приложения в
`/opt/TlibWebApp`; подставьте свои пути и папку в pCloud. Заглушку `<папка>` —
путь внутри pCloud, например `Public Folder/Tlib/data` — замените одинаково во всех
командах ниже.

**0. Публичные ссылки сайта.** `PCLOUD_DATA_BASE_URL` в `config/database.py` по умолчанию
указывает на зеркало tlib.ru — на своём сервере замените его на ссылку своей папки,
иначе `cloud.html` и столбец pCloud в XLSX-экспорте будут вести на чужое облако.
Прямые ссылки (`https://filedn.eu/...`) есть только у файлов внутри **Public Folder**:
она доступна на платных тарифах pCloud (Premium/Business) и включается вручную на
my.pcloud.com ([справка pCloud](https://help.pcloud.com/article/public-folder)). Всё
содержимое Public Folder публично — не кладите туда ничего, кроме `data/`. Без Public
Folder зеркало работает только как резервная копия.

**1. rclone без sudo** (в `~/.local/bin`, актуальная версия; пакет из apt устаревший).
Нужен `unzip` (`sudo apt install -y unzip`); на ARM-сервере замените в ссылке `amd64`
на `arm64`:

```bash
cd /tmp && curl -fsSL -o rclone.zip https://downloads.rclone.org/rclone-current-linux-amd64.zip && unzip -oq rclone.zip && mkdir -p ~/.local/bin && install -m 755 rclone-*-linux-amd64/rclone ~/.local/bin/rclone && rm -rf rclone.zip rclone-*-linux-amd64
```

**2. Подключение к pCloud:** `~/.local/bin/rclone config` → новый remote `pcloud`, тип `pcloud`.
Для европейского аккаунта в advanced config указать `hostname = eapi.pcloud.com`
(иначе — ошибка токена). На сервере без браузера ответить «No» на вопрос об
автоматической авторизации и выполнить предложенную `rclone authorize` на машине
с браузером ([Remote Setup](https://rclone.org/remote_setup/)).
Проверка: `~/.local/bin/rclone lsd pcloud:`.

**3. Первый прогон вручную, сначала пробный** (ничего не меняет — проверить список
удалений в облаке):

```bash
~/.local/bin/rclone sync /opt/TlibWebApp/data 'pcloud:<папка>' --dry-run -v
```

Затем тот же запуск без `--dry-run`. Направление всегда «сервер → облако»; `rclone move`
не использовать. `--max-delete` в службе ниже — предохранитель от зачистки облака,
если сервер увидит пустой `data/`; в ручном первом прогоне лимита нет — список удалений
уже проверен пробным прогоном.

Первый настоящий прогон большого `data/` может идти часами — запускайте его в фоне,
чтобы обрыв SSH его не прервал; прерванный прогон просто повторите, rclone докачает
только недостающее:

```bash
setsid nohup ~/.local/bin/rclone sync /opt/TlibWebApp/data 'pcloud:<папка>' -v --log-file ~/rclone-data.log < /dev/null > /dev/null 2>&1 &
```

Ход прогона: `tail -f ~/rclone-data.log`; закончился, когда `pgrep -x rclone` ничего не выводит.

**4. Служба и таймер** (sudo) — **только после окончания первого прогона**, иначе таймер
запустит второй rclone параллельно. `RequiresMountsFor` — реальный путь к `data/`: если диск
не смонтирован, прогон не запускается. systemd не разворачивает симлинки, поэтому если
`data/` — симлинк на отдельный диск (см. «Отдельные диски для данных» выше), укажите путь
назначения из `readlink -f /opt/TlibWebApp/data` (например, `/mnt/slow/data`).
`ExecStartPre` проверяет, что pCloud отдаёт список каталога. Без проверки сбой API обходится
дорого: при ошибке этого запроса rclone (проверено на 1.75.1) считает все файлы новыми и
заливает весь `data/` заново. При неудачной проверке `rclone sync` не запускается, следующая
попытка — по таймеру; текст ошибки — в `journalctl -u tlib-pcloud-sync.service`. Если каталог
в облаке удалён целиком, проверка падает до ручного прогона из шага 3.
`ExecStartPost` выполняется только при успешном `rclone sync` и обновляет метку для админки:

```bash
sudo tee /etc/systemd/system/tlib-pcloud-sync.service >/dev/null <<'EOF'
[Unit]
Description=Зеркало /opt/TlibWebApp/data в pCloud (rclone sync)
After=network-online.target
Wants=network-online.target
RequiresMountsFor=/opt/TlibWebApp/data

[Service]
Type=oneshot
User=tlib-admin
Nice=10
IOSchedulingClass=idle
ExecStartPre=/home/tlib-admin/.local/bin/rclone lsf --dirs-only "pcloud:<папка>" --config /home/tlib-admin/.config/rclone/rclone.conf
ExecStart=/home/tlib-admin/.local/bin/rclone sync /opt/TlibWebApp/data "pcloud:<папка>" --config /home/tlib-admin/.config/rclone/rclone.conf --max-delete 100 -v --log-file /home/tlib-admin/rclone-data.log
ExecStartPost=/usr/bin/touch /opt/TlibWebApp/logs/pcloud_sync.ok
EOF

sudo tee /etc/systemd/system/tlib-pcloud-sync.timer >/dev/null <<'EOF'
[Unit]
Description=Каждые 15 минут: зеркало data в pCloud

[Timer]
OnBootSec=5min
OnUnitInactiveSec=15min

[Install]
WantedBy=timers.target
EOF

sudo systemd-analyze verify /etc/systemd/system/tlib-pcloud-sync.service /etc/systemd/system/tlib-pcloud-sync.timer && sudo systemctl daemon-reload && sudo systemctl enable --now tlib-pcloud-sync.timer && sudo systemctl start --no-block tlib-pcloud-sync.service
```

Проверка: `systemctl status tlib-pcloud-sync.service` (`status=0/SUCCESS`),
`systemctl list-timers tlib-pcloud-sync.timer`, лог — `~/rclone-data.log`.

**Статус в админке и в письме.** Метка `logs/pcloud_sync.ok` — единственная связь
синхронизации с приложением. Панель администратора (`/admin`, раздел «Здоровье
системы») и ежедневный дайджест показывают по её возрасту один из трёх статусов
(устаревшая метка в дайджесте попадает ещё и в «ТРЕБУЕТ ВНИМАНИЯ»):

| Статус в админке | Когда |
|---|---|
| «Не настроено» | метки нет — зеркало не настроено на этом сервере (обычная ситуация, не ошибка) |
| «OK, N мин/ч назад» | последний прогон был успешным и недавно |
| «Не обновлялось N ч» | метка не обновлялась дольше `PCLOUD_SYNC_STALE_HOURS` (по умолчанию 2 часа) — стоит проверить службу и лог rclone на сервере |

Если синхронизацию решили отключить, удалите файл `logs/pcloud_sync.ok` вместе
со службой и таймером — иначе админка продолжит показывать «Не обновлялось».

---

## Управление

| Действие | Локальный | Tailscale Funnel | Caddy |
|----------|-----------|------------------|-------|
| Запуск | `./start_ubuntu_local.sh` | `./start_ubuntu_tailscale_funnel.sh` | `./start_ubuntu_caddy.sh` |
| Остановка | `Ctrl+C` или `pkill -f uvicorn` | `Ctrl+C` | `Ctrl+C` |
| Статус (systemd) | `sudo systemctl status tlibapp` | `sudo systemctl status tlibapp` | `sudo systemctl status tlibapp` и `sudo systemctl status caddy` |
| Логи приложения | `tail -f logs/app.log` | `tail -f logs/app.log` и `tail -f logs/funnel.log` | `tail -f logs/app.log` |
| Логи веб-сервера | - | - | `sudo journalctl -u caddy -f` |

---

## Troubleshooting

### "python: command not found"
```bash
python3 --version
# Используйте python3 вместо python
```

### "Address already in use"
```bash
# Найти процесс на порту 8080
sudo lsof -i :8080
# Завершить процесс
sudo kill -9 PID
```

### Не открывается из сети

Относится только к варианту `start_ubuntu_local.sh` (прямой доступ из LAN, `HOST=0.0.0.0`).
Для Caddy и Tailscale Funnel наружу смотрит прокси (`:443`), а uvicorn слушает `127.0.0.1:8080` — это норма, а не проблема.

```bash
# Проверить firewall
sudo ufw status
sudo ufw allow 8080/tcp

# Проверить что сервер слушает все интерфейсы
netstat -tulpn | grep :8080
# Для start_ubuntu_local.sh должно быть 0.0.0.0:8080.
# Для Caddy/Funnel правильно 127.0.0.1:8080 (наружу проксирует :443).
```

### "Module not found"
```bash
# Переустановить зависимости
rm -rf venv
# Запустите соответствующий install-скрипт
./tools/install_ubuntu_local.sh
# или ./tools/install_ubuntu_tailscale_funnel.sh
# или ./tools/install_ubuntu_caddy.sh yourdomain.com
```

### Сервис стартует через ~2 минуты после загрузки

Если юнит ждёт `network-online.target`, а в `systemd-analyze blame` видна строка
`systemd-networkd-wait-online.service` с временем ~2 минуты — этот сервис висит до
таймаута на машинах, где сетью управляет NetworkManager (networkd не настроен).

```bash
# Диагностика: кто задерживает network-online.target
systemd-analyze blame | grep -i wait-online
systemd-analyze critical-chain tlibapp.service

# Решение: замаскировать лишний wait-online (disable недостаточно — его подтягивает systemd-networkd)
sudo systemctl mask systemd-networkd-wait-online.service
```

После перезагрузки `network-online.target` обеспечивается только `NetworkManager-wait-online` (секунды).

### Сервис не стартует: "Permission denied" на ExecStart

Копирование `.sh` через SFTP/WinSCP сбрасывает бит исполняемости. После каждого
копирования стартовых скриптов восстанавливайте права и проверяйте юнит:

```bash
chmod +x /opt/TlibWebApp/start_ubuntu*.sh
systemd-analyze verify /etc/systemd/system/tlibapp.service
```

---

**Следующий шаг:** [Руководство администратора](ADMIN.md)
