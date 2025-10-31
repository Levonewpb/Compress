import os
import subprocess
import json
import re
import time
import logging
import threading
import requests
from urllib.parse import urlparse, unquote
from datetime import datetime
from pathlib import Path
from collections import deque
import uuid
from pyrogram import Client, filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton
from pyrogram.enums import ParseMode
import asyncio
import nest_asyncio
import urllib
import pyrogram.errors
from dotenv import load_dotenv


# = CONFIGURACION DEL BOT =
load_dotenv() # archivo .env

ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID")) 
API_ID = os.getenv("API_ID")
API_HASH = os.getenv("API_HASH")
BOT_TOKEN = os.getenv("BOT_TOKEN")

CONFIGURACION_PREDETERMINADA = {
    "TAMAÑO_OBJETIVO_MB": 150,
    "TAMAÑO_MINIMO_MB": 1,
    "RESOLUCION_ANCHO": 640,
    "RESOLUCION_ALTO": 360,
    "FPS_DESEADOS": 23
}
MAX_PERSONAS_EN_COLA = 5 # user
MAX_VIDEOS_POR_USUARIO = 3 # Videos

MAX_FILE_SIZE = 2 * 1024 * 1024 * 1024
DIRECTORIO_TRABAJO = "/tmp/video_bot"
os.makedirs(DIRECTORIO_TRABAJO, exist_ok=True)

# = SISTEMA DE COLA =
cola_procesos = deque()
procesos_activos = {}
estadisticas = {}
lock = threading.Lock()
start_time_descarga = None

# = SISTEMA DE CANCELACIÓN =
procesos_cancelados = set()
cancelacion_lock = threading.Lock()

def marcar_como_cancelado(proceso_id):
    """Marca un proceso como cancelado"""
    with cancelacion_lock:
        procesos_cancelados.add(proceso_id)

def esta_cancelado(proceso_id):
    """Verifica si un proceso fue cancelado"""
    with cancelacion_lock:
        return proceso_id in procesos_cancelados

def limpiar_cancelacion(proceso_id):
    """Limpieza del estado de cancelación"""
    with cancelacion_lock:
        if proceso_id in procesos_cancelados:
            procesos_cancelados.remove(proceso_id)

# Configurar logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Inicializar Pyrogram Client
app = Client(
    "video_compression_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN
)

# = FUNCIONES PARA BARRA DE PROGRESO =
def crear_barra_progreso(porcentaje, largo=10):
    bloques_llenos = int(largo * porcentaje / 100)
    return "█" * bloques_llenos + "░" * (largo - bloques_llenos)

def formatear_tiempo(segundos):
    minutos = int(segundos // 60)
    segundos = int(segundos % 60)
    return f"{minutos:02d}:{segundos:02d}"

def formatear_tamaño(tamaño_bytes):
    if tamaño_bytes >= 1024 * 1024 * 1024:
        return f"{tamaño_bytes/(1024*1024*1024):.1f}GB"
    return f"{tamaño_bytes/(1024*1024):.1f}MB"

async def mantener_mensaje_activo(chat_id, message_id, texto_base, intervalo=10):
    # mantiene el mensaje activo
    try:
        contador = 0
        while True:
            await asyncio.sleep(intervalo)
            puntos = "." * (contador % 4)
            await app.edit_message_text(
                chat_id,
                message_id,
                f"{texto_base}\n\n⏳ Procesando{puntos}",
                parse_mode=ParseMode.MARKDOWN
            )
            contador += 1
    except:
        pass  

# = FUNCIONES DE COLA =
def agregar_a_cola(chat_id, url, message_id, nombre_original):
    """Agrega un proceso a la cola con límites por usuario"""
    with lock:
        # verifica si eres admin
        es_admin = (chat_id == ADMIN_USER_ID)

        if not es_admin:
            # CONTAR VIDEOS DEL USUARIO EN COLA Y ACTIVOS
            videos_en_cola_usuario = sum(1 for item in cola_procesos if item['chat_id'] == chat_id)
            videos_activos_usuario = sum(1 for item in procesos_activos.values() if item['chat_id'] == chat_id)
            total_videos_usuario = videos_en_cola_usuario + videos_activos_usuario

            # VERIFICAR LÍMITE DE VIDEOS
            if total_videos_usuario >= MAX_VIDEOS_POR_USUARIO:
                return False, None, 0, 0, f"❌ Has alcanzado el límite de {MAX_VIDEOS_POR_USUARIO} videos simultáneos. Espera a que terminen algunos."

        # VERIFICAR LÍMITE DE PERSONAS EN COLA (excepto admin)
        personas_unicas = set()
        for item in cola_procesos:
            personas_unicas.add(item['chat_id'])

        if chat_id in personas_unicas:
            
            pass
        elif len(personas_unicas) >= MAX_PERSONAS_EN_COLA and not es_admin:
            return False, None, 0, 0, f"❌ La cola está llena (máximo {MAX_PERSONAS_EN_COLA} personas). Intenta más tarde."

        proceso_id = str(uuid.uuid4())
        item_cola = {
            'proceso_id': proceso_id,
            'chat_id': chat_id,
            'url': url,
            'message_id': message_id,
            'nombre_original': nombre_original,
            'timestamp': time.time(),
            'es_admin': es_admin  # Guardarda estadísticas admin
        }

        cola_procesos.append(item_cola)

        # Calcular posición en cola y contar personas únicas
        posicion = len(cola_procesos)
        personas_actuales = len(set(item['chat_id'] for item in cola_procesos))

        # Contar videos del usuario
        videos_usuario = sum(1 for item in cola_procesos if item['chat_id'] == chat_id)
        videos_usuario += sum(1 for item in procesos_activos.values() if item['chat_id'] == chat_id)

        return True, proceso_id, posicion, personas_actuales, videos_usuario

def remover_de_cola(proceso_id):
    """Remueve un proceso específico de las estructuras de datos"""
    with lock:
        # Remover de procesos activos
        if proceso_id in procesos_activos:
            del procesos_activos[proceso_id]

        # También remover de la cola 
        for item in list(cola_procesos):
            if item['proceso_id'] == proceso_id:
                cola_procesos.remove(item)
                break

def obtener_estado_cola(chat_id):
    """Obtiene el estado de la cola para un usuario"""
    with lock:
        # Contar procesos en cola del usuario
        procesos_en_cola = []
        for i, item in enumerate(cola_procesos):
            if item['chat_id'] == chat_id:
                procesos_en_cola.append(i + 1)  # Posición en cola

        # Contar procesos activos del usuario
        procesos_activos_usuario = sum(1 for pid, item in procesos_activos.items() if item['chat_id'] == chat_id)

        # Calcular personas únicas en cola
        personas_unicas = len(set(item['chat_id'] for item in cola_procesos))

        # VERIFICAR SI ES ADMIN
        es_admin = (chat_id == ADMIN_USER_ID)

        return {
            'en_cola': procesos_en_cola,
            'activos': procesos_activos_usuario,
            'total_pendientes': len(procesos_en_cola) + procesos_activos_usuario,
            'personas_unicas': personas_unicas,
            'es_admin': es_admin
        }

def registrar_estadistica(chat_id):
    """Registrar que un usuario terminó un proceso hoy"""
    hoy = datetime.now().strftime("%Y-%m-%d")
    if hoy not in estadisticas:
        estadisticas[hoy] = {}
    if chat_id not in estadisticas[hoy]:
        estadisticas[hoy][chat_id] = 0
    estadisticas[hoy][chat_id] += 1


async def procesar_siguiente():
    """Procesa el siguiente elemento de la cola"""
    while True:
        if cola_procesos:
            with lock:
                if not cola_procesos:
                    await asyncio.sleep(1)
                    continue

                siguiente = cola_procesos[0]
                proceso_id = siguiente['proceso_id']
                chat_id = siguiente['chat_id']
                message_id = siguiente['url']  
                nombre_original = siguiente['nombre_original']

                procesos_activos[proceso_id] = siguiente
                cola_procesos.popleft()

            try:
                # Obtener el mensaje original con el video
                try:
                    message = await app.get_messages(chat_id, message_id)
                except Exception as e:
                    logger.error(f"Error obteniendo mensaje {message_id}: {e}")
                    continue

                await asyncio.sleep(2)  # Delay entre procesos

                # USAR LA NUEVA FUNCIÓN
                await procesar_video_desde_telegram(app, message, proceso_id)

                await asyncio.sleep(1)

            except Exception as e:
                logging.error(f"Error procesando video {proceso_id}: {e}")
                try:
                    await enviar_mensaje_seguro(chat_id, f"❌ Error al procesar el video: {str(e)}")
                except:
                    pass
            finally:
                if proceso_id in procesos_activos:
                    del procesos_activos[proceso_id]
                registrar_estadistica(chat_id)
        else:
            await asyncio.sleep(1)
            
async def iniciar_procesador_cola():
    """Arranca el procesador en segundo plano"""
    asyncio.create_task(procesar_siguiente())

# = FUNCIONES DE DESCARGA =

async def descargar_video_telegram(client, message, mensaje_progreso_id, proceso_id=None):
    """Descarga video directamente de Telegram con progreso"""
    global start_time_descarga
    
    try:
        # RESETEAR TIEMPO AL INICIO
        start_time_descarga = time.time()
        
        # Verificar cancelación
        if proceso_id and esta_cancelado(proceso_id):
            return None, "Proceso cancelado por el usuario"

        # Verificar que el mensaje tiene video
        if not message.video and not message.document:
            return None, "❌ El mensaje no contiene un video"

        # Obtener información del archivo
        if message.video:
            file_id = message.video.file_id
            file_size = message.video.file_size
            file_name = message.video.file_name or "video_telegram.mp4"
        else:
            # Es un documento (posible video)
            if not message.document.mime_type or "video" not in message.document.mime_type:
                return None, "❌ El archivo no es un video"
            file_id = message.document.file_id
            file_size = message.document.file_size
            file_name = message.document.file_name or "video_telegram.mp4"

        # Verificar tamaño del archivo
        es_admin = (message.from_user.id == ADMIN_USER_ID)
        if not es_admin and file_size > MAX_FILE_SIZE:
            return None, f"❌ El video es demasiado grande ({file_size/(1024*1024):.1f}MB). Límite: {MAX_FILE_SIZE/(1024*1024):.1f}MB"

        # Crear nombre de archivo temporal
        nombre_archivo = f"temp_{int(time.time())}_{message.chat.id}"
        ruta_video_original = os.path.join(DIRECTORIO_TRABAJO, nombre_archivo)

        # ACTUALIZAR MENSAJE DE PROGRESO INICIAL
        await editar_mensaje_seguro(
            message.chat.id,
            mensaje_progreso_id,
            f"📥 **DESCARGANDO DESDE TELEGRAM...**\n\n📁 Archivo: {file_name}\n⏳ Iniciando descarga...",
            parse_mode=ParseMode.MARKDOWN
        )

        # Descargar el video con progreso
        try:
            file_path = await client.download_media(
                message,
                file_name=ruta_video_original,
                progress=progreso_descarga_telegram,
                progress_args=(message.chat.id, mensaje_progreso_id, proceso_id, file_name)
            )
            
            if file_path and os.path.exists(file_path):
                return file_path, file_name
            else:
                return None, "❌ Error al descargar el video de Telegram"
                
        except Exception as e:
            return None, f"❌ Error en descarga: {str(e)}"

    except Exception as e:
        logger.error(f"Error en descargar_video_telegram: {e}")
        return None, f"❌ Error: {str(e)}"

async def progreso_descarga_telegram(current, total, chat_id, message_id, proceso_id, file_name):
    """Muestra progreso de descarga desde Telegram con control de 5 segundos"""
    global start_time_descarga
    
    # CONTROL DE FRECUENCIA - 5 SEGUNDOS
    INTERVALO_ACTUALIZACION = 5.0  
    
    # Inicializar tiempo si es la primera vez
    if 'start_time_descarga' not in globals():
        start_time_descarga = time.time()
    
    # Verificar cancelación
    if proceso_id and esta_cancelado(proceso_id):
        raise Exception("Descarga cancelada por el usuario")

    # VERIFICAR SI HA PASADO EL INTERVALO DE 5 SEGUNDOS
    tiempo_actual = time.time()
    if hasattr(progreso_descarga_telegram, 'ultima_actualizacion'):
        if tiempo_actual - progreso_descarga_telegram.ultima_actualizacion < INTERVALO_ACTUALIZACION:
            return  
    
    # Guardar tiempo de esta actualización
    progreso_descarga_telegram.ultima_actualizacion = tiempo_actual

    porcentaje = (current / total) * 100 if total > 0 else 0
    current_mb = current / (1024 * 1024)
    total_mb = total / (1024 * 1024)
    
    # Calcular tiempo transcurrido y velocidad
    elapsed_time = tiempo_actual - start_time_descarga
    if elapsed_time > 0:
        velocidad = current_mb / elapsed_time
    else:
        velocidad = 0

    if velocidad >= 1:
        velocidad_str = f"{velocidad:.2f} MB/s"
    else:
        velocidad_str = f"{(velocidad * 1024):.2f} KB/s"

    barra = crear_barra_progreso(porcentaje)
    tiempo_str = formatear_tiempo(elapsed_time)

    # BOTÓN DE CANCELAR
    teclado_cancelar = InlineKeyboardMarkup([
        [InlineKeyboardButton("❌ Cancelar Descarga", callback_data=f"cancelar_descarga_{proceso_id}")]
    ]) if proceso_id else None

    mensaje = (
        f"📥 **DESCARGANDO DESDE TELEGRAM**\n\n"
        f"📁 Archivo: {file_name}\n\n"
        f"{barra} {porcentaje:.1f}%\n\n"
        f"⏱️ Tiempo: {tiempo_str}\n"
        f"🚀 Velocidad: {velocidad_str}\n"
        f"📦 Progreso: {current_mb:.1f}MB / {total_mb:.1f}MB"
    )

    try:
        await editar_mensaje_seguro(
            chat_id=chat_id,
            message_id=message_id,
            texto=mensaje,
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=teclado_cancelar
        )
        print(f"🕐 DEBUG: Progreso descarga actualizado - {porcentaje:.1f}% (cada 5s)")  # Debug opcional
    except Exception as e:
        logger.error(f"Error al actualizar progreso de descarga Telegram: {e}")        
        
# = FUNCIONES DE COMPRESIÓN =
def obtener_info_video(ruta_video):
    try:
        cmd_info = [
            'ffprobe', '-v', 'quiet', '-print_format', 'json',
            '-show_format', '-show_streams', ruta_video
        ]

        result = subprocess.run(cmd_info, capture_output=True, text=True)
        if result.returncode == 0:
            return json.loads(result.stdout)
        return None
    except Exception as e:
        logger.error(f"Error al obtener info del video: {e}")
        return None

async def mostrar_progreso_compresion(porcentaje, tiempo_transcurrido, velocidad, tamaño_estimado, chat_id, message_id, proceso_id=None):
    barra = crear_barra_progreso(porcentaje)
    tiempo_str = formatear_tiempo(tiempo_transcurrido)

    if velocidad >= 1024:
        velocidad_str = f"{velocidad/1024:.1f} MB/s"
    else:
        velocidad_str = f"{velocidad:.1f} KB/s"

    # AGREGAR BOTÓN DE CANCELAR
    teclado_cancelar = InlineKeyboardMarkup([
        [InlineKeyboardButton("❌ Cancelar Compresión", callback_data=f"cancelar_compresion_{proceso_id}")]
    ]) if proceso_id else None

    mensaje = (
        f"🎬 **COMPRIMIENDO**\n\n"
        f"{barra} {porcentaje:.1f}%\n\n"
        f"⏱️ Tiempo: {tiempo_str}\n"
        f"🚀 Velocidad: {velocidad_str}\n"
        f"📦 Tamaño estimado: {tamaño_estimado:.1f}MB"
    )

    try:
        await app.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=mensaje,
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=teclado_cancelar  
        )
    except Exception as e:
        logger.error(f"Error al actualizar progreso de compresión: {e}")

async def mostrar_progreso_inicial_compresion(chat_id, message_id, proceso_id=None):
    barra = crear_barra_progreso(0)

    # AGREGAR BOTÓN DE CANCELAR
    teclado_cancelar = InlineKeyboardMarkup([
        [InlineKeyboardButton("❌ Cancelar Compresión", callback_data=f"cancelar_compresion_{proceso_id}")]
    ]) if proceso_id else None

    mensaje = (
        f"🎬 **COMPRIMIENDO**\n\n"
        f"{barra} 0.0%\n\n"
        f"⏱️ Tiempo: 00:00\n"
        f"🚀 Velocidad: 0.0 KB/s\n"
        f"📦 Tamaño estimado: 0.0MB"
    )

    try:
        await app.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=mensaje,
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=teclado_cancelar 
        )
    except Exception as e:
        logger.error(f"Error al mostrar progreso inicial de compresión: {e}")

def parsear_progreso_ffmpeg(linea, duracion_total):
    patron_tiempo = r"time=(\d+):(\d+):(\d+)\.(\d+)"
    match = re.search(patron_tiempo, linea)

    if match:
        horas = int(match.group(1))
        minutos = int(match.group(2))
        segundos = int(match.group(3))
        tiempo_actual = horas * 3600 + minutos * 60 + segundos

        if duracion_total > 0:
            porcentaje = (tiempo_actual / duracion_total) * 100
            return min(porcentaje, 100), tiempo_actual

    patron_frame = r"frame=\s*(\d+)"
    match_frame = re.search(patron_frame, linea)
    if match_frame and duracion_total > 0:
        # Estimación aproximada basada en frames
        frames_procesados = int(match_frame.group(1))
        # Asumir 25 FPS para estimación
        tiempo_estimado = frames_procesados / 25
        porcentaje = (tiempo_estimado / duracion_total) * 100
        return min(porcentaje, 100), tiempo_estimado

    return None, None

def limpiar_nombre_archivo(nombre):
    """Limpia el nombre del archivo de caracteres inválidos"""
    if not nombre or len(nombre) < 3:
        nombre = "video"

    nombre = nombre.split('?')[0]
    nombre = nombre.split('#')[0]

    caracteres_invalidos = ['<', '>', ':', '"', '/', '\\', '|', '?', '*', '%']
    for char in caracteres_invalidos:
        nombre = nombre.replace(char, '_')

    if '.' in nombre:
        nombre_base, extension = nombre.rsplit('.', 1)
        nombre_base = nombre_base[:50]
        nombre = f"{nombre_base}.{extension}"
    else:
        nombre = nombre[:50] + ".mp4"

    return nombre

async def comprimir_video(ruta_video_original, config, chat_id, message_id, nombre_original, proceso_id=None):
    try:
        # Verificar cancelación antes de empezar
        if proceso_id and esta_cancelado(proceso_id):
            return None, "Proceso cancelado por el usuario"

        info_video = obtener_info_video(ruta_video_original)
        if not info_video:
            return None, "Error al obtener información del video"

        duracion_total = float(info_video['format']['duration'])

        # Buscar pista en español
        pistas_audio = [s for s in info_video["streams"] if s["codec_type"] == "audio"]
        indice_audio = None
        for i, pista in enumerate(pistas_audio):
            lang = pista.get("tags", {}).get("language", "").lower()
            if lang == "spa" or lang == "es":
                indice_audio = i
                break

        if indice_audio is None and pistas_audio:
            indice_audio = 0  # usar la primera si no hay español

     # Calcular bitrate objetivo
        target_bitrate = int((config["TAMAÑO_OBJETIVO_MB"] * 8192) / duracion_total * 0.85)
        audio_bitrate = '96k'
        if target_bitrate > 500:
            target_bitrate = 300

        # Nombre limpio
        nombre_limpio = limpiar_nombre_archivo(nombre_original)
        nombre_base = nombre_limpio.rsplit('.', 1)[0] if '.' in nombre_limpio else nombre_limpio
        fps_text = f"{config['FPS_DESEADOS']}fps" if config['FPS_DESEADOS'] > 0 else "original-fps"
        nombre_comprimido = f"{nombre_base}_comprimido_{config['RESOLUCION_ANCHO']}x{config['RESOLUCION_ALTO']}_{fps_text}.mp4"
        ruta_video_comprimido = os.path.join(DIRECTORIO_TRABAJO, nombre_comprimido)

        # Filtro de video
        video_filter = f'scale={config["RESOLUCION_ANCHO"]}:{config["RESOLUCION_ALTO"]}:force_original_aspect_ratio=decrease,pad={config["RESOLUCION_ANCHO"]}:{config["RESOLUCION_ALTO"]}:(ow-iw)/2:(oh-ih)/2'
        if config["FPS_DESEADOS"] > 0:
            video_filter = f'fps={config["FPS_DESEADOS"]},' + video_filter

        # Selección de pistas
        map_args = ["-map", "0:v:0"]
        pistas_audio = [s for s in info_video["streams"] if s["codec_type"] == "audio"]
        indice_audio = None
        for i, pista in enumerate(pistas_audio):
            lang = pista.get("tags", {}).get("language", "").lower()
            if lang == "spa" or lang == "es":
                indice_audio = i
                break
        if indice_audio is None and pistas_audio:
            indice_audio = 0
        if indice_audio is not None:
            map_args += ["-map", f"0:a:{indice_audio}"]

        cmd = [
            "ffmpeg", "-i", ruta_video_original,
            "-vf", video_filter,
            "-c:v", "libx264",
            "-b:v", f"{target_bitrate}k",
            "-preset", "veryfast",
            "-crf", "23",
            "-af", "volume=1.3",
            "-c:a", "aac",
            "-ac", "2",
            "-b:a", audio_bitrate,
            "-movflags", "+faststart",
            *map_args,
            "-y",
            ruta_video_comprimido
        ]

        await mostrar_progreso_inicial_compresion(chat_id, message_id)

        proceso_ffmpeg = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            bufsize=1,
            errors="ignore"
        )

        inicio_tiempo = time.time()
        ultimo_tiempo = inicio_tiempo
        ultimo_tamaño = 0
        velocidad = 0
        ultima_actualizacion = inicio_tiempo

        while True:
            # VERIFICAR CANCELACIÓN DURANTE COMPRESIÓN
            if proceso_id and esta_cancelado(proceso_id):
                proceso_ffmpeg.terminate()
                if os.path.exists(ruta_video_comprimido):
                    os.remove(ruta_video_comprimido)
                return None, "Compresión cancelada por el usuario"

            if proceso_ffmpeg.poll() is not None:
                break

            linea = proceso_ffmpeg.stderr.readline()
            if not linea:
                time.sleep(0.1)
                continue

            porcentaje, tiempo_actual = parsear_progreso_ffmpeg(linea, duracion_total)

            if porcentaje is not None:
                tiempo_transcurrido = time.time() - inicio_tiempo
                tiempo_actual_momento = time.time()

                if tiempo_actual_momento - ultimo_tiempo >= 1.0:
                    if os.path.exists(ruta_video_comprimido):
                        tamaño_actual = os.path.getsize(ruta_video_comprimido) / (1024 * 1024)
                        velocidad = (tamaño_actual - ultimo_tamaño) / (tiempo_actual_momento - ultimo_tiempo)
                        ultimo_tamaño = tamaño_actual
                        ultimo_tiempo = tiempo_actual_momento


                    if tiempo_actual_momento - ultima_actualizacion >= 5.0:
                        await mostrar_progreso_compresion(
                            porcentaje, tiempo_transcurrido, velocidad,
                            ultimo_tamaño, chat_id, message_id, proceso_id
                        )
                        ultima_actualizacion = tiempo_actual_momento
        proceso_ffmpeg.wait()

        if os.path.exists(ruta_video_comprimido):
            tamaño_original_mb = os.path.getsize(ruta_video_original) / (1024 * 1024)
            tamaño_final_mb = os.path.getsize(ruta_video_comprimido) / (1024 * 1024)
            reduccion_porcentaje = ((tamaño_original_mb - tamaño_final_mb) / tamaño_original_mb) * 100
            tiempo_total = time.time() - inicio_tiempo

            config_info = f"\n⚙️ Configuración: {config['RESOLUCION_ANCHO']}x{config['RESOLUCION_ALTO']}, {fps_text}"
            mensaje_final = (
                f"🎬 **{nombre_comprimido}**\n\n"
                f"📊 Tamaño reducido de {tamaño_original_mb:.1f}MB a {tamaño_final_mb:.1f}MB "
                f"(-{reduccion_porcentaje:.1f}%)\n"
                f"⏱️ Tiempo total: {formatear_tiempo(tiempo_total)}"
                f"{config_info}\n"
                f"🤖Echo por tu bot @{(await app.get_me()).username}"
            )

            return ruta_video_comprimido, mensaje_final
        else:
            return None, "❌ Error en la compresión: No se creó el archivo"

    except Exception as e:
        logger.error(f"Error en comprimir_video: {e}")
        return None, f"❌ Error en la compresión: {str(e)}"

# = FUNCIONES PARA SUBIR A TELEGRAM =
start_time = None


def generar_miniatura(video_path, thumb_path="thumb.jpg"):
    """Genera una miniatura JPEG del video (320px de ancho máx)."""
    cmd = [
        "ffmpeg", "-i", video_path,
        "-ss", "00:01:01",  # capturar en el segundo 1
        "-vframes", "1",
        "-vf", "scale=320:-1",
        "-y", thumb_path
    ]
    subprocess.run(cmd, check=True)
    return thumb_path


def obtener_duracion(video_path):
    """Obtiene la duración del video en segundos usando ffprobe."""
    cmd = [
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_format", video_path
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    info = json.loads(result.stdout)
    return int(float(info["format"]["duration"]))


async def progreso_subida(current, total, chat_id, message_id, proceso_id=None):
    """Actualiza el progreso de subida"""
    global start_time

    # CONTROL DE FRECUENCIA
    INTERVALO_ACTUALIZACION = 5.0  

    # Verificar cancelación durante subida
    if proceso_id and esta_cancelado(proceso_id):
        raise Exception("Subida cancelada por el usuario")

    if start_time is None:
        start_time = time.time()

    tiempo_actual = time.time()
    if hasattr(progreso_subida, 'ultima_actualizacion'):
        if tiempo_actual - progreso_subida.ultima_actualizacion < INTERVALO_ACTUALIZACION:
            return  # actualiza solo 5seg
    
    # Guardar tiempo de esta actualización
    progreso_subida.ultima_actualizacion = tiempo_actual

    porcentaje = (current / total) * 100
    current_mb = current / (1024 * 1024)
    total_mb = total / (1024 * 1024)
    elapsed_time = tiempo_actual - start_time
    velocidad = (current_mb / elapsed_time) if elapsed_time > 0 else 0

    if velocidad >= 1:
        velocidad_str = f"{velocidad:.2f} MB/s"
    else:
        velocidad_str = f"{(velocidad * 1024):.2f} KB/s"

    barra = crear_barra_progreso(porcentaje)
    tiempo_str = formatear_tiempo(elapsed_time)

    # boton de cancelar
    teclado_cancelar = InlineKeyboardMarkup([
        [InlineKeyboardButton("❌ Cancelar Subida", callback_data=f"cancelar_subida_{proceso_id}")]
    ]) if proceso_id else None

    mensaje = (
        f"📤 **SUBIENDO**\n\n"
        f"{barra} {porcentaje:.1f}%\n\n"
        f"⏱️ Tiempo: {tiempo_str}\n"
        f"🚀 Velocidad: {velocidad_str}\n"
        f"📦 Progreso: {current_mb:.1f}MB / {total_mb:.1f}MB"
    )

    try:
        await app.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=mensaje,
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=teclado_cancelar  
        )
        print(f"✅ DEBUG Subida: Progreso actualizado - {porcentaje:.1f}% (cada 5s)")  # Debug opcional
    except Exception as e:
        logger.error(f"Error al actualizar progreso de subida: {e}")

async def subir_video_a_telegram(chat_id, video_path, caption, message_id, proceso_id=None, reply_to_message_id=None):
    """Sube un video con posibilidad de cancelar"""
    global start_time
    start_time = None

    # Verificar cancelación antes de empezar
    if proceso_id and esta_cancelado(proceso_id):
        return False, "Subida cancelada por el usuario"

    # Generar miniatura
    thumb_path = generar_miniatura(video_path)
    duracion = obtener_duracion(video_path)

    try:
        await app.send_video(
            chat_id=chat_id,
            video=video_path,
            caption=caption,
            duration=duracion,
            thumb=thumb_path,
            progress=progreso_subida,
            progress_args=(chat_id, message_id, proceso_id),
            reply_to_message_id=reply_to_message_id  
        )
        return True, "✅ Video subido correctamente a Telegram"
    except Exception as e:
        logger.error(f"Error subiendo video a Telegram: {e}")
        return False, f"❌ Error al subir el video: {str(e)}"
    finally:
        if os.path.exists(thumb_path):
            os.remove(thumb_path)
            
# = MANEJO DE COMANDOS DEL BOT =
@app.on_message(filters.command("start"))
async def send_welcome(client, message: Message):
    welcome_text = (
        "🎬 **¡Bienvenido al 🤖 **Bot de Compresión de Videos**\n\n"
            "📹 **Para usar el bot:**\n"
            "• Envía un video directamente\n"
            "• O envía un video como documento\n"
            "• El bot lo comprimirá automáticamente y lo subira a telegram\n\n"
            "⚙️ Usa /help para ver la Configuración y comandos disponibles\n"
        "Unete al canal de [compress](https://t.me/homelevo) para ver la actualizaciones del bot\n\n"
        "**(Versión. 1.7.3)**, si ves algun error contacta con el [soporte](https://t.me/+1wspSzFEfdFkYjJh)**."
    )
    await message.reply(welcome_text, parse_mode=ParseMode.MARKDOWN)

@app.on_message(filters.command("help"))
async def send_help(client, message: Message):
    help_text = (
        "⚙️ **Configuración actual del Bot:**\n"
        f"• Resolución: {CONFIGURACION_PREDETERMINADA['RESOLUCION_ANCHO']}x{CONFIGURACION_PREDETERMINADA['RESOLUCION_ALTO']}\n"
        f"• FPS: {CONFIGURACION_PREDETERMINADA['FPS_DESEADOS']}\n"
        f"• Tamaño objetivo: {CONFIGURACION_PREDETERMINADA['TAMAÑO_OBJETIVO_MB']}MB\n"
        "• **Comandos del bot**\n\n"
        "/cola y /allcola - Ver tu posición en la cola de procesamiento\n"
        "/limites muestra todo los limites que tiene el bot al conmprimir\n"
        "/adminstats (solo admin), ver todo los proceso en tiempo real\n"
        "/vers - Ver los cambios recientes del bot"
    )
    await message.reply(help_text, parse_mode=ParseMode.MARKDOWN)

@app.on_message(filters.command("vers"))
async def send_vers(client, message: Message):
    await message.reply(
        "🆕 **Cambios recientes del Bot**\n\n"
        "💬 Ahora el bot responde al vídeo original después de comprimir, esto es para no perder de vista y el orden de su conversión en cola, o proceso.\n\n"
        "▶️Detección automática de videos y ponerlo en cola, al igual que soporta 🎞️documentos de videos\n\n"
        "🔧 Sistema de cola optimizado y botones con cancelación en el progreso. \n\n"
        "🗜️💽Compresión inteligente con selección de pista de audio para  español (spa) con el formato de audio (aac)\n\n"
        "🚀 **Version 1.7.3** se arrglo alguna falta de ortografía."
    )

ADMIN_IDS = [ADMIN_USER_ID]

@app.on_message(filters.command("cola"))
async def comando_cola(client, message: Message):
    estado = obtener_estado_cola(message.chat.id)

    # Calcular personas únicas en cola
    with lock:
        personas_unicas = len(set(item['chat_id'] for item in cola_procesos))

    # VERIFICAR SI ES ADMIN
    es_admin = (message.chat.id == ADMIN_USER_ID)

    if estado['activos'] > 0:
        texto = f"⚙️ Tienes {estado['activos']} video(s) procesándose actualmente."
    elif estado['en_cola']:
        posiciones = ", ".join([f"#{pos}" for pos in estado['en_cola']])
        texto = f"⏳ Tienes {len(estado['en_cola'])} video(s) en cola. Posiciones: {posiciones}"
    else:
        texto = "✅ No tienes procesos pendientes en la cola."

    # TEXTO DE LÍMITES
    if es_admin:
        limites_texto = "♾️ **Modo Admin** - Sin límites de videos"
    else:
        limites_texto = f"📊 Límite personal: {estado['total_pendientes']}/{MAX_VIDEOS_POR_USUARIO} videos"

    texto += (
        f"\n\n📊 **Estado general de la cola:**\n"
        f"👥 Personas en cola: {personas_unicas}/{MAX_PERSONAS_EN_COLA}\n"
        f"📋 Videos en cola: {len(cola_procesos)}\n"
        f"🎬 Tus videos pendientes: {estado['total_pendientes']}\n"
        f"{limites_texto}"
    )

    await message.reply(texto)

@app.on_message(filters.command("allcola"))
async def comando_allcola(client, message: Message):
    if not cola_procesos:
        await message.reply("✅ La cola está vacía.")
        return

    # Agrupar por usuario y contar personas únicas
    with lock:
        usuarios = {}
        for i, item in enumerate(list(cola_procesos), start=1):
            user_id = item['chat_id']
            if user_id not in usuarios:
                usuarios[user_id] = []
            usuarios[user_id].append((i, item['nombre_original'], item.get('es_admin', False)))

        personas_unicas = len(usuarios)

    texto = (
        f"📋 **Cola actual de procesos**\n\n"
        f"👥 Personas en cola: {personas_unicas}/{MAX_PERSONAS_EN_COLA}\n"
        f"📊 Total de videos: {len(cola_procesos)}\n\n"
    )

    for user_id, videos in usuarios.items():
        # IDENTIFICAR ADMIN
        es_admin = videos[0][2]  # Tomar el flag de admin del primer video
        admin_badge = " 👑" if es_admin else ""

        texto += f"👤 User {user_id}{admin_badge}:\n"
        for pos, nombre, _ in videos:
            nombre_corto = nombre[:30] + "..." if len(nombre) > 30 else nombre
            texto += f"  #{pos} → 🎬 {nombre_corto}\n"
        texto += "\n"

    await message.reply(texto, parse_mode=ParseMode.MARKDOWN)
@app.on_message(filters.command("limites"))
async def comando_limites(client, message: Message):
    """Muestra información sobre los límites del bot"""
    es_admin = (message.chat.id == ADMIN_USER_ID)

    if es_admin:
        usuario_texto = "👑 **Eres Administrador**\n♾️ No tienes límites de videos"
    else:
        estado = obtener_estado_cola(message.chat.id)
        usuario_texto = f"📊 **Límite personal:** {estado['total_pendientes']}/{MAX_VIDEOS_POR_USUARIO} videos"

    texto = (
        f"⚙️ **LÍMITES DEL BOT**\n\n"
        f"{usuario_texto}\n\n"
        f"📋 **Límites generales:**\n"
        f"👥 Máximo de personas en cola: {MAX_PERSONAS_EN_COLA}\n"
        f"🎬 Videos por usuario: {MAX_VIDEOS_POR_USUARIO}\n"
        f"📦 Tamaño máximo por archivo: {MAX_FILE_SIZE/(1024*1024*1024):.1f}GB\n\n"
        f"💡 Usa /cola para ver tu estado actual"
    )

    await message.reply(texto, parse_mode=ParseMode.MARKDOWN)


@app.on_message(filters.command("adminstats"))
async def comando_adminstats(client, message: Message):
    if message.chat.id not in ADMIN_IDS:
        await message.reply("❌ No tienes permiso para usar este comando.")
        return

    hoy = datetime.now().strftime("%Y-%m-%d")
    total_hoy = 0
    detalle = ""

    if hoy in estadisticas:
        total_hoy = sum(estadisticas[hoy].values())
        for uid, count in estadisticas[hoy].items():
            detalle += f"👤 {uid}: {count}\n"

    texto = (
        f"📊 **Estadísticas globales del bot**\n\n"
        f"📅 Fecha: {hoy}\n"
        f"✅ Procesos completados hoy: {total_hoy}\n"
        f"⏳ Procesos en cola: {len(cola_procesos)}\n\n"
        f"📍 **Detalle por usuario:**\n{detalle if detalle else 'Nadie aún'}"
    )

    await message.reply(texto, parse_mode=ParseMode.MARKDOWN)

@app.on_message(filters.command("clear"))
async def cancelar_tareas(client, message):
    if message.from_user.id != ADMIN_USER_ID:
        await message.reply("❌ Solo el administrador puede cancelar las tareas.")
        return
    with lock:
        cola_procesos.clear()  # Limpiar la cola
        procesos_activos.clear()  # Limpiar procesos activos

    # Enviar mensaje de confirmación
    await message.reply("✅ Todas las tareas han sido canceladas.")

async def enviar_mensaje_seguro(chat_id, texto, parse_mode=None, reply_markup=None, max_retries=3):
    """
    Envía mensajes manejando errores de Flood Wait automáticamente
    """
    for intento in range(max_retries):
        try:
            return await app.send_message(
                chat_id=chat_id,
                text=texto,
                parse_mode=parse_mode,
                reply_markup=reply_markup
            )
        except pyrogram.errors.FloodWait as e:
            wait_time = e.value
            logger.warning(f"FloodWait: Esperando {wait_time} segundos (intento {intento + 1})")
            await asyncio.sleep(wait_time + 1)  # Esperar el tiempo requerido + 1 segundo
        except Exception as e:
            logger.error(f"Error enviando mensaje: {e}")
            break

    return None

async def editar_mensaje_seguro(chat_id, message_id, texto, parse_mode=None, reply_markup=None, max_retries=2):
    """
    Edita mensajes manejando errores de Flood Wait
    """
    for intento in range(max_retries):
        try:
            await app.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=texto,
                parse_mode=parse_mode,
                reply_markup=reply_markup
            )
            return True
        except pyrogram.errors.FloodWait as e:
            wait_time = e.value
            logger.warning(f"FloodWait al editar: Esperando {wait_time} segundos")
            await asyncio.sleep(wait_time + 1)
        except Exception as e:
            logger.error(f"Error editando mensaje: {e}")
            break

    return False

async def procesar_video_desde_telegram(client, message, proceso_id=None):
    """
    Procesa un video directamente desde Telegram
    """
    try:
        # Obtener nombre del archivo
        if message.video:
            nombre_original = message.video.file_name or "video_telegram.mp4"
        else:
            nombre_original = message.document.file_name or "video_telegram.mp4"
            
        # Guardar el ID del mensaje
        mensaje_original_id = message.id

        mensaje_progreso = await enviar_mensaje_seguro(
            message.chat.id,
            f"🔄 **INICIANDO PROCESO...**\n\n📁 Archivo: {nombre_original}\n⏳ Preparando...",
            parse_mode=ParseMode.MARKDOWN
        )

        if not mensaje_progreso:
            logger.error("No se pudo enviar mensaje inicial")
            return

        # DESCARGAR DESDE TELEGRAM (con progreso)
        ruta_video_original, mensaje_descarga = await descargar_video_telegram(
            client, 
            message, 
            mensaje_progreso.id,  
            proceso_id
        )

        if proceso_id and esta_cancelado(proceso_id):
            await editar_mensaje_seguro(
                message.chat.id,
                mensaje_progreso.id,
                "❌ **PROCESO CANCELADO**\n\nDescarga cancelada por el usuario."
            )
            return

        if not ruta_video_original:
            await editar_mensaje_seguro(
                message.chat.id,
                mensaje_progreso.id,
                f"❌ Error en la descarga: {mensaje_descarga}"
            )
            if proceso_id:
                remover_de_cola(proceso_id)
            return

        # CONTINÚA CON COMPRESIÓN (igual que antes)
        await editar_mensaje_seguro(
            message.chat.id,
            mensaje_progreso.id,
            f"✅ **DESCARGA COMPLETADA**\n\n📁 Archivo: {nombre_original}\n🎬 Iniciando compresión...",
            parse_mode=ParseMode.MARKDOWN
        )

        # COMPRIMIR (código existente)
        ruta_comprimido, mensaje_resultado = await comprimir_video(
            ruta_video_original,
            CONFIGURACION_PREDETERMINADA,
            message.chat.id,
            mensaje_progreso.id,
            nombre_original,
            proceso_id
        )

        # ...
        if proceso_id and esta_cancelado(proceso_id):
            await editar_mensaje_seguro(
                message.chat.id,
                mensaje_progreso.id,
                "❌ **PROCESO CANCELADO**\n\nCompresión cancelada por el usuario."
            )
            if os.path.exists(ruta_video_original):
                os.remove(ruta_video_original)
            if os.path.exists(ruta_comprimido):
                os.remove(ruta_comprimido)
            return

        if not ruta_comprimido:
            await editar_mensaje_seguro(
                message.chat.id,
                mensaje_progreso.id,
                f"❌ Error en compresión: {mensaje_resultado}"
            )
            if os.path.exists(ruta_video_original):
                os.remove(ruta_video_original)
            if proceso_id:
                remover_de_cola(proceso_id)
            return

        await editar_mensaje_seguro(
            message.chat.id,
            mensaje_progreso.id,
            f"✅ **COMPRESIÓN COMPLETADA**\n\n📁 Archivo: {nombre_original}\n📤 Iniciando subida...",
            parse_mode=ParseMode.MARKDOWN
        )

        # SUBIR
        exito_subida, mensaje_subida_texto = await subir_video_a_telegram(
            message.chat.id,
            ruta_comprimido,
            mensaje_resultado,
            mensaje_progreso.id,
            proceso_id,
            reply_to_message_id=mensaje_original_id
        )

        if proceso_id and esta_cancelado(proceso_id):
            await editar_mensaje_seguro(
                message.chat.id,
                mensaje_progreso.id,
                "❌ **PROCESO CANCELADO**\n\nSubida cancelada por el usuario."
            )
            if os.path.exists(ruta_video_original):
                os.remove(ruta_video_original)
            if os.path.exists(ruta_comprimido):
                os.remove(ruta_comprimido)
            return

        if exito_subida:
            await editar_mensaje_seguro(
                message.chat.id,
                mensaje_progreso.id,
                f"🎉 **¡PROCESO COMPLETADO!**\n\n📁 Archivo: {nombre_original}\n✅ Video procesado exitosamente"
            )
            
            # Esperar un poco y eliminar el mensaje
            await asyncio.sleep(5)
            try:
                await app.delete_messages(message.chat.id, mensaje_progreso.id)
            except:
                pass  # Ignorar si no se puede eliminar
            
        else:
            await enviar_mensaje_seguro(message.chat.id, f"❌ Error en subida: {mensaje_subida_texto}")

        # LIMPIAR ARCHIVOS
        if os.path.exists(ruta_video_original):
            os.remove(ruta_video_original)
        if os.path.exists(ruta_comprimido):
            os.remove(ruta_comprimido)

    except Exception as e:
        logger.error(f"Error en procesar_video_desde_telegram: {e}")
        try:
            await enviar_mensaje_seguro(message.chat.id, f"❌ **ERROR EN EL PROCESO**\n\n{str(e)}")
        except:
            pass
    finally:
        if proceso_id:
            remover_de_cola(proceso_id)
            limpiar_cancelacion(proceso_id)            
            
@app.on_message(filters.video | filters.document)
async def handle_video(client, message: Message):
    """Maneja videos enviados directamente al bot"""
    
    # Verificar que sea un video
    if message.document and not (message.document.mime_type and "video" in message.document.mime_type):
        await message.reply("❌ Por favor envía un video válido")
        return

    # Obtener nombre del archivo
    if message.video:
        nombre_original = message.video.file_name or "video_telegram.mp4"
        file_size = message.video.file_size
    else:
        nombre_original = message.document.file_name or "video_telegram.mp4"
        file_size = message.document.file_size

    # Verificar tamaño
    es_admin = (message.from_user.id == ADMIN_USER_ID)
    if not es_admin and file_size > MAX_FILE_SIZE:
        await message.reply(
            f"❌ El video es demasiado grande ({file_size/(1024*1024):.1f}MB). "
            f"Límite: {MAX_FILE_SIZE/(1024*1024):.1f}MB"
        )
        return

    status_msg = await message.reply(
        f"🎬 **VIDEO DETECTADO**\n\n📁 {nombre_original}\n⏳ Agregando a la cola...",
        parse_mode=ParseMode.MARKDOWN,
        reply_to_message_id=message.id
    )

    # Agregar a cola
    exito, proceso_id, posicion, personas_actuales, videos_usuario = agregar_a_cola(
        message.chat.id, 
        message.id,  
        status_msg.id, 
        nombre_original
    )

    if exito:
        estado = obtener_estado_cola(message.chat.id)
        es_admin = (message.chat.id == ADMIN_USER_ID)

        if es_admin:
            limite_texto = "♾️ **Admin** - Sin límites"
        else:
            limite_texto = f"📊 Límite: {videos_usuario}/{MAX_VIDEOS_POR_USUARIO} videos"

        mensaje_final = (
            f"⏳ **VIDEO AGREGADO A LA COLA**\n\n"
            f"📁 Archivo: {nombre_original}\n"
            f"📊 Posición: #{posicion}\n"
            f"👥 Personas en cola: {personas_actuales}/{MAX_PERSONAS_EN_COLA}\n"
            f"🎬 {limite_texto}\n\n"
            f"💡 El proceso comenzará automáticamente"
        )

        await status_msg.edit_text(mensaje_final, parse_mode=ParseMode.MARKDOWN)
    else:
        await status_msg.edit_text(f"❌ {proceso_id}")

@app.on_message(filters.text)
async def handle_text(client, message: Message):
    """Maneja mensajes de texto (ahora solo para ayuda)"""
    texto = message.text.strip()
    
    if texto.startswith(('http://', 'https://')):
        await message.reply(
            "❌ **Este bot ahora solo procesa videos enviados directamente**\n\n"
            "📹 **Cómo usar:**\n"
            "1. Envía un video directamente al bot\n"
            "2. O envía un video como documento\n"
            "3. El bot lo comprimirá y te lo devolverá\n\n"
            "⚠️ Los enlaces URL ya no están soportados"
        )
@app.on_callback_query()
async def handle_callback_query(client, callback_query):
    """Maneja los botones de cancelar"""
    data = callback_query.data
    user_id = callback_query.from_user.id

    # Verificar si es un comando de cancelación
    if data.startswith("cancelar_"):
        partes = data.split("_")
        if len(partes) >= 3:
            tipo = partes[1]  # descarga, compresion, subida
            proceso_id = partes[2]

            # Buscar el proceso en la cola o activos
            proceso_encontrado = None
            with lock:
                # Buscar en procesos activos
                for pid, item in procesos_activos.items():
                    if pid == proceso_id and item['chat_id'] == user_id:
                        proceso_encontrado = item
                        break

                # Si no está en activos, buscar en cola
                if not proceso_encontrado:
                    for item in cola_procesos:
                        if item['proceso_id'] == proceso_id and item['chat_id'] == user_id:
                            proceso_encontrado = item
                            break

            if proceso_encontrado:
                # Marcar como cancelado
                marcar_como_cancelado(proceso_id)

                # Remover de cola si está allí
                with lock:
                    for i, item in enumerate(list(cola_procesos)):
                        if item['proceso_id'] == proceso_id:
                            cola_procesos.remove(item)
                            break

                # Enviar mensaje de confirmación
                await callback_query.answer(f"✅ {tipo.capitalize()} cancelada", show_alert=True)

                # Actualizar el mensaje original
                try:
                    await callback_query.message.edit_text(
                        f"❌ **{tipo.upper()} CANCELADA**\n\nEl proceso fue cancelado por el usuario.",
                        parse_mode=ParseMode.MARKDOWN
                    )
                except:
                    pass

                # Enviar mensaje adicional
                await app.send_message(
                    user_id,
                    f"🛑 **Proceso cancelado**\n\nSe ha cancelado la {tipo} del video.",
                    parse_mode=ParseMode.MARKDOWN
                )
            else:
                await callback_query.answer("❌ No se pudo cancelar el proceso", show_alert=True)

    await callback_query.answer()


# ==================== INICIO DEL BOT ====================
async def main():
    print("🤖 Iniciando Bot de Compresión de Videos...")
    
    # Verificar variables de entorno primero
    required_vars = ["API_ID", "API_HASH", "BOT_TOKEN", "ADMIN_USER_ID"]
    missing_vars = [var for var in required_vars if not os.getenv(var)]
    
    if missing_vars:
        print(f"❌ Faltan variables de entorno: {missing_vars}")
        print("💡 Crea un archivo .env con:")
        for var in missing_vars:
            print(f"   {var}=tu_valor")
        return
    
    print("✅ Variables de entorno verificadas")
    print("🔗 Conectando a Telegram...")
    
    try:
        # Iniciar el cliente
        await app.start()
        
        # Verificar que el bot funciona
        bot_info = await app.get_me()
        print(f"✅ Bot conectado: @{bot_info.username} (ID: {bot_info.id})")
        print("🎯 Bot listo para recibir mensajes")
        
        # Iniciar el procesador de cola
        await iniciar_procesador_cola()
        print("✅ Sistema de cola iniciado")
        
        # Mantener el bot corriendo
        await asyncio.Event().wait()
        
    except pyrogram.errors.ApiIdInvalid:
        print("❌ API_ID o API_HASH inválidos")
    except pyrogram.errors.AccessTokenInvalid:
        print("❌ BOT_TOKEN inválido")
    except Exception as e:
        print(f"❌ Error de conexión: {e}")
    finally:
        # Asegurar que el bot se detenga correctamente
        if await app.is_connected():
            await app.stop()
            print("🔴 Bot desconectado")

if __name__ == "__main__":
    # Aplicar nest_asyncio para correr
    try:
        nest_asyncio.apply()
    except:
        pass
    
    # Ejecutar el bot
    asyncio.run(main())