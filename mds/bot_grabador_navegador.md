# Bot Grabador de Pantalla de Navegador (Telegram + Playwright + Auto-Email)

Este documento explica paso a paso la arquitectura, el funcionamiento y la configuración del **Bot Grabador de Navegador** ubicado en la carpeta `bot-grabador/`.

---

## 1. ¿Cómo funciona en términos simples?

El sistema combina **Playwright** (grabación nativa por pestaña en Chrome), **python-telegram-bot** (control remoto desde el celular) e **IMAP SSL** (lectura de notificaciones de Gmail):

1. **Modo manual**: Envíale `/grabar https://...` (o simplemente `/grabar NombreStreamer`) a tu bot en Telegram. Puedes abrir **múltiples páginas a la vez** (`#1`, `#2`, `#3`...), cada una en su propia pestaña y guardando su propio video `.webm` en `D:\GrabacionesBot`.
2. **Modo automático por Gmail**: Agregas tus streamers favoritas desde Telegram (`/agregar Radiant_Rin`). El bot revisa tu Gmail cada 45 segundos buscando correos nuevos de hoy; si detecta una notificación de alguna streamer de tu lista y aún no la está grabando, **inicia la grabación solo** y te avisa por Telegram.
3. **Auto-corte al terminar el vivo**: Cada 30 segundos el bot verifica si el reproductor `<video>` de cada pestaña sigue avanzando. Cuando la transmisión termina (3 chequeos seguidos sin avance luego del período de gracia inicial de 90 s), **detiene esa pestaña automáticamente**, guarda el `.webm` en `D:\GrabacionesBot` y te envía el resumen al chat.

```mermaid
sequenceDiagram
    actor Usuario as Usuario (Telegram)
    participant Gmail as Gmail (IMAP SSL)
    participant Bot as TelegramRecorderBot
    participant Watch as StreamerWatchlist
    participant Rec as PlaywrightBrowserRecorder
    participant Mon as StreamActivityMonitor

    Usuario->>Bot: /agregar Radiant_Rin
    Bot->>Watch: Guarda en D:\GrabacionesBot\watchlist.json

    loop Cada 45s
        Bot->>Gmail: Consulta correos UNSEEN de hoy
        Gmail-->>Bot: Correo de notificación (Radiant_Rin en vivo)
        Bot->>Rec: start("https://.../Radiant_Rin", expect_stream=True)
        Bot-->>Usuario: 📧 Grabación #1 iniciada automáticamente
    end

    loop Cada 30s
        Bot->>Rec: stop_finished_streams()
        Rec->>Mon: Inspecciona <video>.currentTime
        Mon-->>Rec: 3 chequeos sin avance (stream terminado)
        Rec-->>Bot: RecordingResult(video_path)
        Bot-->>Usuario: 🏁 Transmisión finalizada + archivo .webm
    end
```

---

## 2. Arquitectura y Principios SOLID

Cada módulo de `bot-grabador/` tiene una responsabilidad única (**SRP**) y se ensambla por inyección de dependencias en `main.py`:

| Archivo | Responsabilidad (SRP) | Principio clave aplicado |
| :--- | :--- | :--- |
| `bot-grabador/config.py` | Cargar y validar `.env` en estructuras inmutables (`BotConfig`, `EmailConfig`). | **SRP**: centraliza toda lectura de entorno. |
| `bot-grabador/watchlist.py` | Administrar y persistir la lista de streamers favoritas (`watchlist.json`) y buscar coincidencias en texto. | **SRP**: lógica de dominio pura sin depender de Telegram ni IMAP. |
| `bot-grabador/email_watcher.py` | Conectarse a Gmail vía `IMAP4_SSL` en un hilo separado (`asyncio.to_thread`) y detectar avisos nuevos. | **SRP + No bloqueo**: usa `BODY.PEEK[]` para no marcar como leídos tus correos personales ajenos al bot. |
| `bot-grabador/stream_monitor.py` | Inspeccionar el progreso de `<video>` en el DOM para detectar cuándo terminó una transmisión sin falsos positivos. | **SRP + OCP**: desacopla la heurística de detección del grabador. |
| `bot-grabador/recorder.py` | Gestionar el perfil persistente de Chrome y múltiples pestañas grabando `.webm` en paralelo (`PlaywrightBrowserRecorder`). | **DIP**: expone el protocolo `ScreenRecorder`. |
| `bot-grabador/telegram_bot.py` | Recibir comandos en Telegram, ejecutar los bucles periódicos asíncronos y responder con HTML seguro (`html.escape`). | **SRP + Seguridad**: evita errores de parseo con `_` o `*` en URLs. |
| `bot-grabador/main.py` | *Composition Root*: instancia y conecta todos los servicios. | **Inyección de Dependencias**. |

---

## 3. Cómo activar la vigilancia automática de Gmail (Paso a Paso)

Google no permite usar tu contraseña común en programas externos; en su lugar debes crear una **Contraseña de Aplicación** (toma 1 minuto):

1. Entra a tu cuenta de Google: [myaccount.google.com/security](https://myaccount.google.com/security)
2. Asegúrate de tener activada la **Verificación en 2 pasos**.
3. Entra directo a **Contraseñas de aplicaciones**: [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords)
4. Escribe un nombre (por ejemplo `Pevbot`) y pulsa **Crear**.
5. Google te mostrará un código de **16 letras** (ejemplo: `abcd efgh ijkl mnop`).
6. Abre `bot-grabador/.env` y completa:
   ```env
   EMAIL_ADDRESS=tu_correo@gmail.com
   EMAIL_APP_PASSWORD=abcd efgh ijkl mnop
   ```
   *(El bot quita los espacios automáticamente, así que puedes pegarla con o sin espacios).*
7. Reinicia el bot y envía en Telegram:
   - `/correo probar` → confirmará que el login a Gmail fue exitoso.
   - `/agregar Radiant_Rin AriaMallow` → agregará tus streamers favoritas a la vigilancia automática.

---

## 4. Todos los comandos de Telegram disponibles

### Grabación manual y control
- `/grabar <url_o_nombre>` — Abre una pestaña y empieza a grabar (soporta múltiples simultáneas: `#1`, `#2`, `#3`...).
- `/ir <url>` o `/ir <id> <url>` — Cambia la página de una grabación activa.
- `/estado` — Lista todas las grabaciones activas y sus segundos transcurridos.
- `/parar`, `/parar <id>` o `/parar todas` — Detiene una o todas las grabaciones y guarda los `.webm` en `D:\GrabacionesBot`.

### Vigilancia automática por correo
- `/favoritas` — Muestra tu lista de streamers vigiladas (indicando cuáles están grabándose en vivo).
- `/agregar <nombre_o_url>` — Agrega una o varias streamers separadas por espacio.
- `/quitar <nombre>` — Elimina una streamer de la lista.
- `/correo` — Muestra la configuración actual del lector de Gmail.
- `/correo probar` — Prueba en vivo el inicio de sesión IMAP con Gmail.
- `/ayuda` — Muestra el resumen de comandos y tu ID de usuario de Telegram.
