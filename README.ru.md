# model-peak-switch

[English](README.md) · **Русский**

В пиковые часы текущая основная модель Hermes дороже. Плагин отправляет исходящий запрос на
более дешёвую запасную модель — не трогая модельный маршрут в `config.yaml`, `agent.model` и
делегата.

Установка:

```bash
hermes plugins install npetroff24/hermes-plugin-model-peak-switch
hermes config set plugins.entries.model-peak-switch.settings.peak_model <id модели>
```

Второе поле обязательно: безопасной запасной модели по умолчанию не существует.

## Как работает

Единственный механизм — middleware `llm_request`. Он берёт `model`, `provider`, `base_url`,
`platform`, `session_id` из контекста запроса, поэтому следует за моделью, которую Hermes
реально использует — включая `/model` в чате и фолбэк. Когда у этой модели в публичном каталоге
`<base_url>/models` есть `cost.multipliers` с `factor > 1`, в исходящем запросе меняются `model`
(и уровень размышлений, и `max_tokens`) на `peak_model`. Вне окон запрос идёт на ту модель,
которую выбрал Hermes.

Делегат отсекается по `platform == "subagent"`, а не по имени модели: он может наследовать id
родителя. Нижняя панель показывает сконфигурированную модель — плагин её не меняет. Реальная
модель запроса видна в `/peak`, в чипе статусбара и в логе.

Окна берутся из публичного каталога, кэш 6 часов в памяти и в state плагина. На горячем пути
сети нет; `/peak check` и `/peak windows` обновляют кэш. Пустой кэш или исчезновение `peak_model`
у провайдера → перезаписи нет.

## Статусы

```
Status: deepseek-v4.1-flash has no peak hours — plugin idle
Status: deepseek-v4.1-flash has peak hours; set peak_model to switch
Status: peak model hy4-flash not found at provider — no switching
Status: peak, Hermes shows deepseek-v4.1-flash, requests go to hy4-flash
Next switch to deepseek-v4.1-flash at 14:00
```

`/peak all` — слоты, каталог, окна, последнее переключение. `/peak check` — проверка моделей,
уровней и лимитов. `/peak windows` — обновление каталога. `/peak on|off` — выключить/включить.

## Настройки

| ключ | по умолчанию | смысл |
|---|---|---|
| `peak_model` | **обязательно** | запасная модель на том же маршруте |
| `peak_effort` | `medium` | уровень размышлений запасной модели; список берётся из каталога для выбранной модели, недоступный уровень клампится к ближайшему слабее |
| `auto_switch` | `true` | автопереключение |
| `windows_source` | `auto` | `auto` = `cost.multipliers`, `manual` = строка ниже |
| `manual_windows` | `""` | `mon-fri 01:00-04:00,06:00-10:00 x2` (UTC) |
| `catalog_url` | `""` | явный URL; иначе `<base_url>/models` из контекста |
| `language` | `auto` | `auto` → `display.language` Hermes; `en`/`ru` принудительно |

## Статусбар Desktop

В пакете есть desktop-часть (`desktop/plugin.js`) и backend-маршрут
(`dashboard/plugin_api.py` + `manifest.json`). Hermes копирует desktop-часть в
`desktop-plugins/model-peak-switch/`, но у единого пакета она **выключена по умолчанию**: включи
её один раз в **Возможности → Плагины** (тумблер desktop-половины в строке `model-peak-switch`).
До этого плагин есть в списке, но его `register()` не вызывается и чипа нет. Чип показывает
`Active: <модель>` когда переключение активно, `Peak: inactive` когда у главной модели нет пиков,
и `⚠ Set backup` / `⚠ Backup missing` когда запасную нельзя использовать; причина — в подсказке
при наведении. В терминале чипа нет — там индикаторы `/peak` и лог.

Та же desktop-часть добавляет **Настройки → Плагины → Model Peak Switch**: главная модель
только для чтения, список запасных моделей из публичного каталога провайдера, уровень размышлений
из уровней, которые провайдер публикует для выбранной запасной модели, и кнопка Refresh.
Модель, которой больше нет в каталоге, остаётся видимой как `(not in catalog)`.

![Чип в статусбаре](docs/statusbar.png)

## Обновление 2.x → 3.0

`base_provider`, `base_model`, `base_effort`, `peak_provider` удалены: основная модель берётся из
контекста. Задай `peak_model`, старые ключи `base_*` можно удалить из настроек, затем `/peak check`.

## Ограничения

`required: true` только предупреждает и не блокирует установку (публичного `on_install` нет).
Сразу после `/model`, до первого запроса, `/peak` может показать прежнюю модель; чип берёт модель
из живого приложения. Смена между провайдерами запрещена: клиент и ключи относятся к одному маршруту.

## Раскрытие

- **Сеть:** `GET <base_url>/models` (или явный `catalog_url`, или фолбэки opencode) — публичный
  каталог моделей провайдера, без ключей. Запрос делает фоновый поток раз в сутки (и команды
  `/peak check` / `/peak windows` по требованию). На горячем пути `llm_request` сети нет; каталог
  кэшируется в памяти, state и `catalog.json` бессрочно — если обновление не удалось, прошлые окна
  продолжают действовать, а снимок показывает их возраст.
- **Фоновый поток:** один daemon-поток на процесс, просыпается раз в 30 минут и проверяет возраст
  кэша; одновременно каталог обновляет только один процесс (лок-файл `refresh.lock`). Поток
  завершается вместе с процессом, никакого демона вне Hermes нет.
- **Чтение:** `display.language` и `model.default` из конфига Hermes — чтобы следовать языку UI и
  выбранной модели.
- **Запись:** `status.json` и `catalog.json` в `<hermes home>/plugin-data/model-peak-switch/`
  (снимок для чипа и общий список моделей) и собственная настройка `auto_switch` по
  `/peak on|off`. Модельный маршрут в `config.yaml`, `agent.model` и `delegation.*` не пишутся.
- **Desktop:** опциональный чип опрашивает `/api/plugins/model-peak-switch/status` раз в 15 с;
  страница настроек читает `/models`, а `POST /refresh` обновляет публичный каталог провайдера
  без ключей.
- **Не используется:** `.env`, `auth.json` или другое хранилище ключей, shell-команды, фоновые
  процессы, телеметрия, self-update.

## Проверка

```bash
hermes plugins validate /path/to/hermes-plugin-model-peak-switch --install-deps
python -m pytest tests -q -p no:cacheprovider --rootdir=tests
hermes -z "/peak"
```

MIT · https://github.com/npetroff24/hermes-plugin-model-peak-switch
