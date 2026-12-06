---
modified: 2026-12-06T20:00:00+05:00
---
# Миграция с `.mappings.json` на SQLite

В `octo-fiesta` (C# версия) индекс скачанного хранился в `.mappings.json`. Subshim использует SQLite. Этот документ описывает процесс миграции.

---

## Формат `.mappings.json` (старый)

```json
{
  "version": 1,
  "tracks": [
    {
      "provider": "yandex",
      "externalId": "12345",
      "localPath": "Artist/Album/01 - Track.flac",
      "contentHash": "sha256:...",
      "title": "Track",
      "artist": "Artist",
      "album": "Album",
      "durationSeconds": 180,
      "trackNumber": 1,
      "discNumber": 1,
      "year": 2020,
      "genre": "Electronic",
      "isrc": "ABC123456789",
      "explicit": false,
      "coverUrl": "https://...",
      "downloadedAt": "2025-01-15T10:30:00Z",
      "downloadedQuality": "lossless"
    }
  ]
}
```

---

## CLI команда миграции

```bash
# В контейнере
subshim migrate-mappings --input /data/.mappings.json --db /data/library.db

# Или через docker
docker run --rm -v "$PWD/data:/data" ghcr.io/<owner>/subshim:latest \
  migrate-mappings --input /data/.mappings.json --db /data/library.db
```

**Параметры:**
- `--input` — путь к `.mappings.json` (обязателен)
- `--db` — путь к SQLite БД (по умолчанию `/data/library.db`)
- `--dry-run` — только показать, что будет сделано, без записи
- `--force` — перезаписать существующие записи (по умолчанию skip)
- `--batch-size` — размер батча (по умолчанию 1000)

---

## Алгоритм миграции

1. **Валидация входного JSON**: проверить схему, версию.
2. **Открыть SQLite** (создать таблицы, если нет — схема из `storage-schema.sql`).
3. **Для каждого трека в JSON**:
   - Проверить, существует ли файл по `localPath` (относительно `downloads_dir`).
   - Если файл не найден — warning, пропустить (или `--force-missing`).
   - Вычислить `content_hash` (SHA-256) файла, если не задан или `--recompute-hash`.
   - Проверить уникальность `(provider, external_id)` в БД.
     - Если есть и `--force` — обновить.
     - Если есть и без `--force` — warning, пропустить.
   - Вставить/обновить запись в `tracks`.
   - Если есть `album`/`artist` — обновить/создать записи в `albums`/`artists` (агрегаты).
4. **Коммит** транзакции.
5. **Вывод**: статистика (успешно, пропущено, ошибок).

---

## Пример вывода

```text
$ subshim migrate-mappings --input /data/.mappings.json --db /data/library.db

📖 Чтение /data/.mappings.json...
✅ Версия 1, найдено 1247 треков
🔗 Открытие БД /data/library.db...
🔍 Проверка файлов...
   ✅ 1240 файлов найдено
   ⚠️  7 файлов не найдено (пропущены)
📝 Миграция...
   ✅ 1240 записей вставлено в tracks
   ✅ 89 альбомов создано в albums
   ✅ 234 исполнителя создано в artists
⏱️  Затрачено: 2.3 сек
✅ Миграция завершена успешно
```

---

## Обратная совместимость

После миграции `.mappings.json` **не удаляется** автоматически. Оператор может:
- Оставить как бэкап.
- Удалить вручную после проверки.
- Использовать `--backup` флаг для автоматического переименования в `.mappings.json.bak`.

---

## Проверка после миграции

```bash
# Посчитать треки в БД
sqlite3 /data/library.db "SELECT COUNT(*) FROM tracks;"

# Проверить несколько записей
sqlite3 /data/library.db "SELECT provider, external_id, title, artist FROM tracks LIMIT 5;"

# Проверить индексы
sqlite3 /data/library.db ".indexes"
```

---

## Распространённые проблемы

| Проблема | Решение |
|---|---|
| `UNIQUE constraint failed` | Запустить с `--force` или вручную почистить дубли в JSON |
| Файл не найден | Проверить `downloads_dir`, пути в JSON относительны к нему |
| Неверный `content_hash` | Запустить с `--recompute-hash` |
| Ошибка кодировки JSON | Убедиться, что файл в UTF-8 |

---

## Автоматизация в Docker

В `entrypoint.sh` можно добавить авто-миграцию при первом запуске:

```bash
#!/bin/bash
set -e

DB_PATH="/data/library.db"
MAPPINGS_PATH="/data/.mappings.json"

if [ ! -f "$DB_PATH" ] && [ -f "$MAPPINGS_PATH" ]; then
    echo "🔄 Обнаружен .mappings.json, запуск миграции..."
    subshim migrate-mappings --input "$MAPPINGS_PATH" --db "$DB_PATH"
    mv "$MAPPINGS_PATH" "$MAPPINGS_PATH.migrated"
    echo "✅ Миграция завершена, старый файл переименован"
fi

exec "$@"
```

Так при первом старте нового контейнера миграция пройдёт прозрачно.