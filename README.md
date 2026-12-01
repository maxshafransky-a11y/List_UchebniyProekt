# Лист - локальный сервис обработки документов

Учебный проект: приём документов и фотографий, извлечение полей, сверка с исходником, выгрузка CSV/XLSX, поисковый PDF и печать PDF по HTML-шаблону. Сценарий варианта C разбирает заявки на стальные трубы; отсутствующие или противоречивые значения направляются на уточнение.

## Быстрая проверка текстового MVP

Нужны Python 3.12 и уже работающая совместимая модель. Этот путь не требует установки LibreOffice, Tesseract, Node.js и Chromium. Установка Python-зависимостей может потребовать интернет; время установки и загрузки модели здесь не измерено.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:INGEST_BASE_URL = 'http://127.0.0.1:18082/v1'
$env:INGEST_MODEL = 'local-qwen'
$env:INGEST_API_KEY = 'local-only'
.\.venv\Scripts\python.exe -m uvicorn ingest_api:app --host 127.0.0.1 --port 8000
```

Значения модели и ключа должны соответствовать настройкам вашего сервера. В другом окне PowerShell из папки проекта:

```powershell
$body = @{ text = 'Запрос на поставку: труба 57×3,5 мм, сталь 20, 120 м.' } | ConvertTo-Json
$result = Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/ingest' -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($body))
$result | ConvertTo-Json -Depth 8
$id = $result.id
if ($result.csv) { Invoke-WebRequest "http://127.0.0.1:8000/api/results/$id/csv" -OutFile "C01-$id.csv" }
$env:LIST_RESULT_ID = $id
.\.venv\Scripts\python.exe -c "import os,sqlite3; db=sqlite3.connect('ingest_data/audit.sqlite3'); print(db.execute('SELECT id,status,result FROM audit WHERE id=?',(os.environ['LIST_RESULT_ID'],)).fetchone()); db.close()"
```

При успехе ответ содержит `escalate: false` и имя CSV; скачанный файл сохраняется в текущей папке. Файл на сервере - `ingest_data/<id>.csv`, журнал - `ingest_data/audit.sqlite3`, таблица `audit`. При эскалации CSV отсутствует, а запись журнала содержит причину. Если задан `INGEST_DATA_DIR`, файлы находятся в этом каталоге: измените путь к журналу в последней команде.

## Быстрый запуск на Windows

Нужны Python 3.12, Node.js, pnpm и LibreOffice. Для распознавания изображений установите Tesseract с языками `rus`, `eng`, `osd`. Отдельное окружение OCR нужно из-за несовместимых версий зависимости `pdfminer-six`.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
py -3.12 -m venv .ocr-venv
.\.ocr-venv\Scripts\python.exe -m pip install -r requirements-ocr.txt
pnpm --dir print_forms install --frozen-lockfile
pnpm --dir print_forms exec playwright install chromium --only-shell
.\.venv\Scripts\python.exe run_local.py
```

Откройте [http://127.0.0.1:8000/](http://127.0.0.1:8000/). Без модели доступны печатные формы, OCR, подписанные поля и регистрационные карточки. Сценарий труб требует совместимую языковую модель. Остановка: Ctrl+C в окне запуска. Если LibreOffice или Tesseract не обнаружены автоматически, задайте переменные `SOFFICE` и `LOCAL_TESSERACT` путями к программам.

Для локальной Qwen запустите `run_local.py --with-model` после размещения `llama-server.exe` с библиотеками в `.runtime/llama/` и `Qwen3-4B-Instruct-2507-Q4_K_M.gguf` в `.runtime/models/`. Эти компоненты не включены. Либо задайте `INGEST_BASE_URL`, `INGEST_MODEL` и `INGEST_API_KEY` для совместимого сервера: убедитесь, что адрес и передача документов этому серверу вам подходят.

## Проверка учебного сценария

[Десять синтетических заявок с ожидаемыми полями](examples/cases.json) и [сохранённые результаты прогона](examples/results.json). Первые четыре примера дают строки CSV, остальные шесть требуют уточнения. Исторический прогон содержит статусы, извлечённые значения и ответы API; он не заменяет повторную проверку с установленной моделью и не является оценкой качества на реальных документах.

`POST /ingest` принимает JSON с полем `text`. На экране можно выбрать подписанные поля, регистрационную карточку или трубы, загрузить файл и проверить источник перед выгрузкой. Входные документы и результаты сохраняются локально в `ingest_data/`, включая текст в журнале SQLite. Не размещайте этот каталог в публичном доступе.

## Печатные формы

Файлы шаблона находятся в `print_forms/example.html`, `example.css` и `example.json`. Для создания PDF после установки зависимостей:

```powershell
cd print_forms
node cli.cjs example.html example.css example.json result.pdf
```

Шаблоны и данные должны быть доверенными. Локальный сервер печати доступен только на `127.0.0.1:3001`; он не предназначен для публикации в интернете. OCR и PDF выполняются локально. Модель получает текст по настроенному адресу.
## Материалы защиты

[Отчёт](defense/report.pdf) · [Текст отчёта](defense/report.md) · [Слайды](defense/slides.pdf) · [Короткое демо](defense/demo.mp4) · [Запись защиты](defense/defense.mp4) · [История проекта](defense/history.md) · [Журнал откликов](defense/outreach.csv) · [Пример CSV](examples/C01.csv).
