# Bot de compresion de video avanzado para telegram.

Un bot para **comprimir video grandes de telegram a tamaño minimo**, con sistema de **cola, progreso, cancelación** y mucho mas(en actualizaciones)

## ✨ Características del bot

 ## 🎯 Compresión Inteligente: 
 Reduce el tamaño de videos manteniendo buena calidad, en el codigo se explica donde puede cambiar la calidad.

## ⚡ Sistema de Cola
Maneja múltiples usuarios simultáneamente con límites configurables, en el codigo.

## 📊 Progreso en Tiempo Real: 
Muestra barra de progreso, velocidad, tiempo estimado, y tamaño, en la descarga, en comprimiendo, y subida a telegram, con img y duración del video comprimido.

##  🔄 Respuesta Directa: 
El video comprimido se envía como respuesta al video original que el usario envia, esto evita no perder de vista su compresión finalizada.

## cancelación ;

los usuarios pueden cancelar en cualquier momento durante el  proceso de los videos.

## 👑 Modo Admin : 
Privilegios especiales para administradores, en el codigo explico donde poner admin.


--- 

Puedes clonar mi repositorio y modificarlo
```bash
git clone https://github.com/Levonew-LVR/Compress-video-bot
```


### Comandos Disponibles:

- `/start` - Mensaje de bienvenida e instrucciones
- `/help` - Información de configuración y comandos
- `/cola` - Ver tu posición en la cola
- `/allcola` - Ver toda la cola de procesos
- `/limites` - Ver límites del bot
- `/vers` - Ver cambios recientes

--- 

## 🛠 Instalación y Configuración

```bash
pip install -r requirements.txt
```
---
### Configuración

1. **Obtener credenciales de Telegram**:
   - Ve a [my.telegram.org](https://my.telegram.org)
   - Crea una aplicación y obtén `API_ID` y `API_HASH`
   - Crea un bot con [@BotFather](https://t.me/BotFather) y obtén `BOT_TOKEN`

2. **Configurar variables** (en el código):

```python
API_ID = "tu_api_id"
API_HASH = "tu_api_hash"
BOT_TOKEN = "tu_bot_token"
ADMIN_USER_ID = tu_id_de_telegram  # Reemplaza con tu ID
```
3. **Configuración de compresión** (en el codigo):

```python
# la que vienen predeterminada
CONFIGURACION_PREDETERMINADA = {
    "TAMAÑO_OBJETIVO_MB": 150, # aqui vemos el objetivo del tamaño
    "RESOLUCION_ANCHO": 640, # Ancho de resolucion
    "RESOLUCION_ALTO": 360, # y alto
    "FPS_DESEADOS": 23 # los fotograma deseado.
}
```

---

### Límites Configurables (en el codigo)

```python
MAX_PERSONAS_EN_COLA = 5        # Máximo de personas únicas en cola
MAX_VIDEOS_POR_USUARIO = 3      # Máximo de videos por usuario
MAX_FILE_SIZE = 2* 1024 * 1024 * 1024  # 2GB tamaño máximo
```

## Ejecución


```bash
bash start.sh # o puede ser ./start.sh
```
---

## ⚠️ Aviso Importante

Este bot está diseñado para uso personal por el usario [Levo](https://github.com/levonew-LVR) compartiendo asi su codigo, para que lo usen y puedan modificarlo a su gusto.

Si quere ayudarme y mejorar el proyecto, puede contactarme en [![telegram](https://telegram.org/img/favicon-32x32.png)](https://t.me/levonew).

---
