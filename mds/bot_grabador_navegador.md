# Bot Grabador de Pantalla de Navegador (Telegram + Playwright)

Este documento explica paso a paso la arquitectura, el funcionamiento y la configuración del **Bot Grabador de Navegador** ubicado en la carpeta `bot-grabador/`.

---

## 1. ¿Cómo funciona en términos simples?

En lugar de capturar el escritorio completo con programas externos como OBS o FFmpeg, el bot utiliza **Playwright** (una librería de automatización de navegadores de Microsoft) junto con **python-telegram-bot**:

1. Tú le envías un mensaje a tu bot en Telegram, por ejemplo: `/grabar https://www.wikipedia.org`.
2. El bot abre una instancia controlada del navegador **Chromium** con la grabación de video nativa de Playwright activada.
3. Mientras graba, puedes interactuar manualmente con la ventana (si `HEADLESS=false`) o enviarle `/ir <otra-url>` desde Telegram para cambiar de página.
4. Cuando envías `/parar`, Playwright cierra el contexto del navegador, finaliza el archivo `.webm` en `bot-grabador/grabaciones/`, y el bot te envía el video directamente al chat de Telegram (si pesa menos de 48 MB).

```mermaid
sequenceDiagram
    actor Usuario as Usuario (Telegram)
    participant Bot as TelegramRecorderBot
    participant Rec as PlaywrightBrowserRecorder
    participant Browser as Chromium (Playwright)

    Usuario->>Bot: /grabar https://ejemplo.com
    Bot->>Rec: start("https://ejemplo.com")
    Rec->>Browser: launch() + new_context(record_video_dir)
    Rec->>Browser: page.goto("https://ejemplo.com")
    Bot-->>Usuario: 🔴 Grabación iniciada

    opt Cambiar de página
        Usuario->>Bot: /ir https://otra-web.com
        Bot->>Rec: navigate("https://otra-web.com")
        Rec->>Browser: page.goto("https://otra-web.com")
        Bot-->>Usuario: 🌐 Navegador movido
    end

    Usuario->>Bot: /parar
    Bot->>Rec: stop()
    Rec->>Browser: page.close() + context.close()
    Browser-->>Rec: Guarda archivo .webm
    Rec-->>Bot: RecordingResult(video_path, duration)
    Bot-->>Usuario: ✅ Envía resumen + archivo .webm
```

---

## 2. Arquitectura y Principios SOLID

El código dentro de `bot-grabador/` fue dividido en módulos pequeños con responsabilidades bien definidas para facilitar el estudio y mantenimiento:

| Archivo | Responsabilidad (SRP) | Principio clave aplicado |
| :--- | :--- | :--- |
| `bot-grabador/config.py` | Cargar y validar el archivo `.env` en una estructura inmutable (`BotConfig`). | **SRP** (Responsabilidad Única): ningún otro archivo lee `os.getenv`. |
| `bot-grabador/recorder.py` | Controlar Chromium y la grabación `.webm` (`PlaywrightBrowserRecorder`). Define la interfaz `ScreenRecorder`. | **DIP** (Inversión de Dependencias): el bot depende del protocolo `ScreenRecorder`, no de Playwright directamente. |
| `bot-grabador/telegram_bot.py` | Recibir comandos de Telegram, validar autorización (`ALLOWED_USER_ID`) y enviar el video. | **SRP + Seguridad**: separa la interfaz de usuario de la lógica de grabación. |
| `bot-grabador/main.py` | *Composition Root*: configura logs, crea los objetos y los conecta entre sí. | **Inyección de Dependencias**: ensambla el sistema en un único punto. |
| `bot-grabador/.env.example` | Plantilla documentada de variables de entorno. | Seguridad: evita subir secretos reales a Git. |
| `bot-grabador/iniciar_bot.bat` | Lanzador rápido para Windows con doble clic. | Usabilidad en Windows. |

---

## 3. Detalle de decisiones técnicas importantes

- **Formateo seguro en Telegram (`ParseMode.HTML` + `html.escape`)**: En lugar del modo `Markdown` clásico (que falla si una URL contiene un guion bajo `_` sin cerrar), `telegram_bot.py` formatea las respuestas con HTML y escapa todos los textos dinámicos, además de registrar un manejador global de errores (`add_error_handler`) para que el bot nunca falle en silencio.
- **Múltiples grabaciones simultáneas (Multi-pestaña)**: Un mismo `BrowserContext` persistente puede abrir varias pestañas en paralelo (`context.new_page()`), y Playwright graba un archivo `.webm` independiente por cada pestaña (`grabacion_1_...webm`, `grabacion_2_...webm`). Al detener una grabación con `/parar 1`, solo se cierra esa pestaña mientras las demás continúan grabando; el navegador completo se cierra recién al detener la última sesión activa.
- **Perfil persistente y compatibilidad de inicio de sesión (`launch_persistent_context`)**: En lugar de abrir una sesión temporal tipo incógnito cada vez, `recorder.py` guarda un perfil de Chrome en `D:\GrabacionesBot\perfil_chrome` (configurable con `BROWSER_PROFILE_DIR`) y desactiva los indicadores básicos de automatización (`--enable-automation` / `AutomationControlled`). Así puedes iniciar sesión normalmente en los sitios web y tu sesión queda recordada para futuras grabaciones.
- **Concurrencia segura (`asyncio.Lock`)**: En `recorder.py` se usa un cerrojo asíncrono para evitar errores si envías `/grabar` dos veces seguidas muy rápido.
- **Limpieza garantizada (`try/finally`)**: Si una página falla al cargar o ocurre un error inesperado, `_cleanup_resources()` cierra el navegador y detiene Playwright para que no queden procesos `chrome.exe` consumiendo memoria RAM.
- **Entorno virtual en disco local (`C:\Users\carpi\.venvs\bot-grabador`)**: Al intentar crear el entorno virtual en la unidad `H:`, Windows arrojó `WinError 433` (desconexión momentánea del dispositivo al escribir miles de archivos pequeños). Por eso el entorno virtual se ubicó en el disco interno `C:`, mientras que el código fuente ligero vive en `bot-grabador/`. El script `iniciar_bot.bat` detecta automáticamente ese entorno.
- **Privacidad en Git (`.gitignore`)**: Se añadieron `bot-grabador/.env`, `bot-grabador/.venv/` y `bot-grabador/grabaciones/` al `.gitignore` para que ni tu token de Telegram ni tus videos grabados se suban jamás a GitHub.

---

## 4. Guía de configuración y uso paso a paso

### Paso 1: Crear tu bot en Telegram
1. Abre Telegram y busca el usuario verificado **@BotFather**.
2. Envíale el comando `/newbot`.
3. Elige un nombre visible (ejemplo: `Mi Grabador Web`) y un nombre de usuario terminado en `bot` (ejemplo: `mi_grabador_web_bot`).
4. `@BotFather` te devolverá un **token** parecido a `123456789:ABCdefGHIjklMNOpqrsTUVwxyz`. **No lo compartas con nadie.**

### Paso 2: Crear tu archivo `.env`
1. Dentro de la carpeta `bot-grabador/`, duplica el archivo `.env.example` y renómbralo a `.env`.
2. Abre `.env` y pega tu token:
   ```env
   TELEGRAM_BOT_TOKEN=tu_token_aqui
   ALLOWED_USER_ID=
   BROWSER_CHANNEL=chrome
   HEADLESS=false
   VIDEO_WIDTH=1280
   VIDEO_HEIGHT=720
   RECORDINGS_DIR=D:\GrabacionesBot
   ```
   *(Con `BROWSER_CHANNEL=chrome` el bot reutiliza el Google Chrome ya instalado en tu Windows, ahorrando espacio en disco. También puedes usar `msedge` o dejarlo vacío para usar Chromium integrado. `RECORDINGS_DIR` acepta tanto carpetas relativas como rutas absolutas en otro disco, por ejemplo `D:\GrabacionesBot`).*

### Paso 3: Iniciar el bot
- Haz doble clic en `bot-grabador/iniciar_bot.bat`, o ejecuta desde PowerShell:
  ```powershell
  & "$env:USERPROFILE\.venvs\bot-grabador\Scripts\python.exe" "bot-grabador\main.py"
  ```

### Paso 4: Proteger tu bot con `ALLOWED_USER_ID` (Recomendado)
1. Abre el chat de tu nuevo bot en Telegram y envíale `/start`.
2. El bot te responderá mostrando tu ID numérico de usuario (ejemplo: `987654321`).
3. Pega ese número en `ALLOWED_USER_ID=987654321` dentro de `bot-grabador/.env` y reinicia el bot. A partir de ese momento, solo tu cuenta de Telegram podrá abrir el navegador en tu PC.

### Comandos disponibles
- `/grabar <url>` — Abre una nueva pestaña en esa URL y comienza a grabar con un número de sesión (`#1`, `#2`, ...). Puedes ejecutarlo varias veces para grabar 2 o más páginas a la vez.
- `/ir <url>` o `/ir <id> <url>` — Navega a otra página sin detener la grabación (indica el `<id>` si hay más de una activa).
- `/estado` — Lista todas las grabaciones activas con su ID, URL actual y segundos transcurridos.
- `/parar` — Detiene la grabación (cuando solo hay una activa).
- `/parar <id>` — Detiene únicamente la grabación con ese número (ej: `/parar 1`) sin interrumpir las demás.
- `/parar todas` — Detiene todas las grabaciones activas a la vez.
- `/ayuda` — Muestra la ayuda y tu ID de usuario.
