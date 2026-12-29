# EcoSync Protocol Specification (v1)

Единый протокол для всех клиентов EcoSync (Linux Mint демон, веб-панель и будущее Android-приложение).

## 1. Обнаружение устройств (Discovery)

- **Транспорт:** UDP Broadcast на порт `8766` каждые 3 секунды.
- **Fallback для точки доступа Android:** клиент дополнительно может опрашивать шлюз по умолчанию (`default gateway`) на порту `8765` (`/api/info`), если multicast/broadcast ограничен прошивкой.

### Формат UDP-маяка (JSON)

```json
{
  "magic": "ecosync_v1",
  "device_id": "a1b2c3d4e5f6",
  "name": "mint-laptop",
  "os": "linux",
  "http_port": 8765
}
```

## 2. Авторизация

Если на узле задан `ECOSYNC_TOKEN`:
- HTTP-запросы передают заголовок `X-EcoSync-Token: <token>`.
- WebSocket-подключения передают query-параметр `/ws?token=<token>`.

## 3. Канал управления (WebSocket `/ws`)

Все сообщения имеют единую обёртку:

```json
{
  "type": "<event_type>",
  "source": "<device_id>",
  "timestamp": 1735330000.123,
  "payload": {}
}
```

### Типы событий

| `type` | Направление | Описание `payload` |
|---|---|---|
| `hello` | Server → Client | Информация о текущем узле, список пиров, текущее состояние буфера, файлов, медиа и наушников |
| `peers.update` | Server → Client | Обновлённый список обнаруженных устройств |
| `clipboard.update` | Bidirectional | `{ "text": "...", "sha256": "...", "source_name": "mint-pc" }` |
| `file.added` | Server → Client | Метаданные нового файла `{ "id", "name", "size", "sha256", "sender", "created_at" }` |
| `media.state` | Server → Client | `{ "players": [...], "system_volume": 65, "muted": false }` |
| `media.command` | Client → Server | `{ "player_id": "...", "action": "play_pause|play|pause|next|previous|volume|system_volume|mute", "value": 0.8 }` |
| `audio.state` | Server → Client | `{ "devices": [{ "mac", "name", "connected", "battery", "kind" }] }` |
| `audio.command` | Client → Server | `{ "action": "connect|disconnect|handoff", "mac": "XX:XX:...", "from_peer_url": "http://..." }` |

## 4. Канал данных (HTTP API)

- `GET /api/info` — метаданные узла и доступные локальные IP-адреса.
- `GET /api/peers` — список пиров в сети; `POST /api/peers/manual` — добавить пир вручную по IP:порт.
- `GET /api/clipboard` / `POST /api/clipboard` — чтение и отправка буфера обмена.
- `GET /api/files` — список доступных файлов.
- `POST /api/files/upload` — потоковая загрузка файла (multipart/form-data или raw stream) с расчётом SHA-256 на лету.
- `GET /api/files/{file_id}/download` — потоковое скачивание файла.
- `DELETE /api/files/{file_id}` — удаление файла из общего хранилища.
- `GET /api/media` / `POST /api/media/command` — состояние и управление плеерами (MPRIS + системная громкость).
- `GET /api/audio/devices` / `POST /api/audio/command` — список Bluetooth-наушников, подключение/отключение и handoff между устройствами.
