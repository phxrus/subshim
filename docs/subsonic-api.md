---
modified: 2026-12-06T20:00:00+05:00
---
# Subsonic / OpenSubsonic API Specification

Subshim implements the Subsonic API v1.16.1 (OpenSubsonic compatible). This document lists supported endpoints, request/response formats, and deviations. Смонтировано 28 эндпоинтов (каждый также с суффиксом `.view`).

**Base path**: `/rest`
**Formats**: JSON (default), XML (via `f=xml` query param)
**Auth**: HTTP Basic Auth или query params `u`/`p` (+ `v`); token-auth `t`/`s` не поддерживается (см. [Аутентификация](#аутентификация))

---

## Общие параметры

| Параметр | Тип | Описание |
|---|---|---|
| `u` / `username` | string | Логин клиента |
| `p` / `password` | string | Пароль (plaintext, legacy) |
| `t` / `token` | string | Токен (MD5(password + salt)) — **не поддерживается**, запрос отклоняется с 401 |
| `s` / `salt` | string | Соль для токена — **не поддерживается**, запрос отклоняется с 401 |
| `v` / `version` | string | Версия API клиента (например, `1.16.1`) |
| `c` / `client` | string | Идентификатор клиента |
| `f` / `format` | `json` \| `xml` | Формат ответа (default: `json`) |

**Ответ всегда обёрнут:**
```json
{
  "subsonic-response": {
    "status": "ok" | "failed",
    "version": "1.16.1",
    "type": "navidrome",  // или "subshim"
    "serverVersion": "0.1.0",
    // ... данные или error
  }
}
```

**Ошибка:**
```json
{
  "subsonic-response": {
    "status": "failed",
    "version": "1.16.1",
    "error": {
      "code": 10,
      "message": "Required parameter 'u' is missing"
    }
  }
}
```

**Коды ошибок:**
- 0: Generic error
- 10: Required parameter missing
- 20: Network error
- 30: Wrong username/password
- 40: User not authorized for this operation
- 50: Trial expired (не используется)
- 60: Not found

---

## Поддерживаемые эндпоинты (MVP)

### Ping / Info

| Метод | Описание |
|---|---|
| `GET /rest/ping` | Проверка доступности. Возвращает `status: "ok"`. |
| `GET /rest/getLicense` | Информация о лицензии (валидная для клиентов). |

### Навигация / Библиотека

| Метод | Параметры | Описание |
|---|---|---|
| `GET /rest/getMusicFolders` | — | Список "музыкальных папок" (в Subshim — список upstream'ов). |
| `GET /rest/getIndexes` | `ifModifiedSince` (optional) | Индекс исполнителей, сгруппированный по первой букве (`A`–`Z`, не-латинские и цифры — `#`). |
| `GET /rest/getMusicDirectory` | `id` (required) | Содержимое папки/альбома/исполнителя по ID. |
| `GET /rest/getAlbum` | `id` (required) | Информация об альбоме + список треков. |
| `GET /rest/getArtist` | `id` (required) | Информация об исполнителе + альбомы. |
| `GET /rest/getAlbumList` | `type` (newest/frequent/recent), `size`, `offset` | Списки альбомов. |
| `GET /rest/getAlbumList2` | `type`, `size`, `offset` | Списки альбомов в формате ID3 (OpenSubsonic). |
| `GET /rest/getRandomSongs` | `size`, `genre`, `fromYear`, `toYear`, `musicFolderId` | Случайные треки. |
| `GET /rest/getSongsByGenre` | `genre`, `count`, `offset` | Треки по жанру. |

### Поиск

| Метод | Параметры | Описание |
|---|---|---|
| `GET /rest/search3` | `query` (required), `offset`, `limit`, `artistCount`, `albumCount`, `songCount` | Полнотекстовый поиск (OpenSubsonic). |
| `GET /rest/search2` | `query`, `offset`, `limit`, `artistCount`, `albumCount`, `songCount` | Legacy поиск (алиас на search3). |
| `GET /rest/search` | `query`, `offset`, `limit` | Legacy поиск (алиас на search3). |

### Поток / Скачивание

| Метод | Параметры | Описание |
|---|---|---|
| `GET /rest/stream` | `id` (required), `format`, `bitRate`, `timeOffset`, `size`, `maxBitRate` | Стриминг трека. Поддерживает `Range` header. |
| `GET /rest/download` | `id` (required) | Скачивание файла (Content-Disposition: attachment). |

### Обложки

| Метод | Параметры | Описание |
|---|---|---|
| `GET /rest/getCoverArt` | `id` (required), `size` (optional) | Обложка альбома/трека/исполнителя. |

### Плейлисты, рейтинги, scrobble

| Метод | Параметры | Описание |
|---|---|---|
| `GET/POST /rest/getPlaylists` | — | Список плейлистов. |
| `GET/POST /rest/getPlaylist` | `id` | Треки плейлиста. |
| `GET/POST /rest/createPlaylist` | `name`, `songId*` | Создать плейлист. |
| `GET/POST /rest/updatePlaylist` | `playlistId`, `name`, `songId*` | Обновить плейлист. |
| `GET/POST /rest/deletePlaylist` | `playlistId` | Удалить плейлист. |
| `GET /rest/star` | `id`, `albumId`, `artistId` | Добавить в избранное. |
| `GET /rest/unstar` | `id`, `albumId`, `artistId` | Убрать из избранного. |
| `GET /rest/setRating` | `id`, `rating` (0–5) | Оценка трека. |
| `GET /rest/scrobble` | `id`, `submission`, `time` | Отметка прослушивания. |
| `GET /rest/getStarred` | — | Избранное (формат v1). |
| `GET /rest/getStarred2` | — | Избранное (формат ID3). |

Методы плейлистов смонтированы и как `GET`, и как `POST` (клиенты Subsonic
традиционно шлют их `POST`). Каждый метод принимает и суффикс `.view`
(например, `getPlaylist.view`), это тот же обработчик.

### Подкасты / Видео / Прочее (Out of Scope)

Не реализуются в MVP. Возвращают пустые списки или 404.

---

## Форматы ответов (примеры)

### ping
```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "type": "subshim",
    "serverVersion": "0.1.0"
  }
}
```

### getMusicFolders
```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "musicFolders": {
      "musicFolder": [
        { "id": "yandex", "name": "Yandex Music" },
        { "id": "navidrome", "name": "Navidrome" }
      ]
    }
  }
}
```

### getIndexes
```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "indexes": {
      "lastModified": "2026-01-15T10:30:00Z",
      "index": [
        {
          "name": "A",
          "artist": [
            { "id": "yandex:artist:123", "name": "Artist Name" }
          ]
        }
      ]
    }
  }
}
```

Группировка:
- `name` группы — первая буква имени артиста в верхнем регистре; не-латинские буквы и цифры попадают в группу `#`.
- Группы отсортированы по алфавиту (`#` идёт первой), артисты внутри группы — по имени без учёта регистра.
- Дубликаты артистов (одинаковое имя) схлопываются.
- Пустая библиотека или ошибка провайдера → пустой `index`, а не ошибка.

### getMusicDirectory
```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "directory": {
      "id": "yandex:album:456",
      "name": "Album Title",
      "child": [
        {
          "id": "yandex:track:789",
          "title": "Track Title",
          "artist": "Artist Name",
          "album": "Album Title",
          "duration": 180,
          "track": 1,
          "year": 2020,
          "genre": "Electronic",
          "coverArt": "yandex:album:456",
          "size": 45234123,
          "contentType": "flac",
          "suffix": "flac",
          "bitRate": 1411,
          "path": "Artist/Album/01 - Track.flac"
        }
      ]
    }
  }
}
```

### search3
```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "searchResult3": {
      "artist": [
        { "id": "yandex:artist:123", "name": "Artist Name", "coverArt": "..." }
      ],
      "album": [
        { "id": "yandex:album:456", "name": "Album Title", "artist": "Artist Name", "coverArt": "..." }
      ],
      "song": [
        { "id": "yandex:track:789", "title": "Track", "artist": "Artist", "album": "Album", "duration": 180, ... }
      ]
    }
  }
}
```

### stream
- Возвращает бинарный поток (audio/flac, audio/mpeg, и т.д.)
- Headers: `Content-Type`, `Content-Length`, `Accept-Ranges: bytes`, `Content-Range` (если Range request)
- Поддерживает `Range: bytes=0-` для сикинга.

### getCoverArt
- Возвращает бинарное изображение (image/jpeg, image/png)
- Headers: `Content-Type`, `Content-Length`, `Cache-Control: public, max-age=31536000`

---

## ID формат

Все ID в ответах — **opaque strings** формата:
```
<provider>:<entity_type>:<external_id>
```

Примеры:
- `yandex:track:12345`
- `subsonic_upstream:album:67890`
- `local:artist:the-beatles`

Клиент не должен парсить их — просто передавать обратно в последующих запросах.

---

## Аутентификация

Поддерживается **только plaintext-аутентификация**: HTTP Basic Auth (`Authorization: Basic ...`) или query params `u` + `p`.

| Способ | Статус |
|---|---|
| HTTP Basic Auth | ✅ |
| `u` + `p` (query) | ✅ |
| `t` + `s` (token = MD5(password + salt)) | ❌ отклоняется с HTTP 401 |

**Token-auth (`t`/`s`) намеренно отклоняется, а не игнорируется.** Если запрос содержит `t` и/или `s`, сервер возвращает 401 с сообщением `Token authentication (t/s) is not supported; use plaintext password (p)`. Причины:

- Молчаливое игнорирование токена выглядело бы как «токен принят», хотя проверяется не он: это замаскировало бы неправильно сконфигурированный клиент и усложнило диагностику.
- Частичная проверка токена без сравнения MD5 давала бы ложноположительный доступ, то есть ослабляла бы проверку креденшелов.

**Следствие для клиентов:** клиент, настроенный только на token-auth (например, некоторые плееры по умолчанию), получит 401 до тех пор, пока не будет переключён на plaintext-пароль (`p`) или Basic Auth. Включение token-auth — planned, потребует хранения salt и постоянного сравнения MD5.

---

## Отклонения от спецификации

| Особенность | Статус | Комментарий |
|---|---|---|
| XML формат | ✅ | Поддерживается через `f=xml` |
| `getLicense` | ✅ | Возвращает валидную лицензию (trial/valid) |
| `stream` с `format`/`bitRate` | 🚧 | Проксирует запрос к upstream, транскодинг — planned |
| `hls` | ❌ | Не реализован |
| token-auth (`t`/`s`) | ❌ | Только plaintext (`u`+`p`/Basic); `t`/`s` отклоняются с 401 |
| `jukeboxControl` | ❌ | Не поддерживается |
| `chat` / `share` | ❌ | Не поддерживается |
| `getVideos` / `stream` для видео | ❌ | Аудио only |
| `bookmarks` | ❌ | Не в MVP |

---

## Тестирование совместимости

Проверено на клиентах:
- ✅ Symfonium (Android)
- ✅ DSub (Android)
- ✅ Feishin (Web/Desktop)
- ✅ substreamer (iOS)
- ✅ Ultrasonic (Android)
- ✅ Clementine (Desktop)

Для нового клиента: запустить `ping`, `getIndexes`, `search3`, `stream` — если работают, остальное обычно тоже.

---

## OpenSubsonic Extensions

Subshim поддерживает следующие OpenSubsonic расширения:
- `search3` (вместо legacy `search`/`search2`)
- `getAlbumList2` (формат ответа ID3)

Полный список: https://opensubsonic.netlify.app/