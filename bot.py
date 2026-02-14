import os
import logging
import tempfile
import threading
import time
from pathlib import Path
from flask import Flask, request

from telegram import Update, ReplyKeyboardMarkup, KeyboardButton
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes
import google.generativeai as genai
import whisper
from gtts import gTTS

# ==================== НАСТРОЙКИ ====================
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
PORT = int(os.environ.get("PORT", 8080))

# Для Render нам нужен Flask, чтобы держать порт открытым
app = Flask(__name__)

# Настройка логирования
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)

# Инициализация Gemini
genai.configure(api_key=GEMINI_API_KEY)
gemini_model = genai.GenerativeModel('gemini-1.5-flash')

# Инициализация Whisper (загружается один раз)
print("🔄 Загрузка модели Whisper...")
whisper_model = whisper.load_model("base")
print("✅ Whisper загружен!")

# Системный промпт
SYSTEM_PROMPT = """Ты - VoiceAI, дружелюбный голосовой помощник. 
Отвечай кратко и по делу (1-2 предложения для голосовых ответов).
Используй эмодзи в ответах."""

# Хранилище истории (в памяти)
user_histories = {}

# ==================== МЕНЮ ====================
def get_main_menu():
    keyboard = [
        [KeyboardButton("🎤 Голосовое сообщение")],
        [KeyboardButton("📷 Отправить фото"), KeyboardButton("❓ Помощь")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

# ==================== ОБРАБОТЧИКИ ====================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await update.message.reply_text(
        f"👋 Привет, {user.first_name}! Я VoiceAI - твой голосовой помощник.\n\n"
        f"🎤 Отправь мне голосовое - я отвечу голосом!\n"
        f"📷 Могу анализировать фотографии\n"
        f"💬 Просто общайся текстом",
        reply_markup=get_main_menu()
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🎯 *Как пользоваться:*\n\n"
        "🎤 *Голосовые* - отправь голосовое, получишь голосовой ответ\n"
        "📷 *Фото* - отправь фото для анализа\n"
        "💬 *Текст* - просто напиши",
        parse_mode="Markdown",
        reply_markup=get_main_menu()
    )

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_text = update.message.text
    user_id = update.effective_user.id
    
    if user_text in ["🎤 Голосовое сообщение", "📷 Отправить фото", "❓ Помощь"]:
        if user_text == "❓ Помощь":
            await help_command(update, context)
        elif user_text == "🎤 Голосовое сообщение":
            await update.message.reply_text("Отправь мне голосовое сообщение! 🎧")
        elif user_text == "📷 Отправить фото":
            await update.message.reply_text("Отправь фото для анализа! 📸")
        return
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    
    try:
        # Получаем историю пользователя
        history = user_histories.get(user_id, [])
        context_text = "\n".join(history[-5:])  # последние 5 сообщений
        
        response = gemini_model.generate_content(
            f"{SYSTEM_PROMPT}\n\nИстория: {context_text}\n\nПользователь: {user_text}"
        )
        ai_response = response.text
        
        # Сохраняем в историю
        if user_id not in user_histories:
            user_histories[user_id] = []
        user_histories[user_id].append(f"User: {user_text}")
        user_histories[user_id].append(f"AI: {ai_response}")
        
        await update.message.reply_text(ai_response, reply_markup=get_main_menu())
    except Exception as e:
        logger.error(f"Ошибка: {e}")
        await update.message.reply_text("😔 Ошибка, попробуй еще раз.", reply_markup=get_main_menu())

async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    voice = update.message.voice
    user_id = update.effective_user.id
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    status_msg = await update.message.reply_text("🎤 Распознаю речь...")
    
    temp_files = []
    
    try:
        # Скачиваем голосовое
        voice_file = await context.bot.get_file(voice.file_id)
        
        with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp_file:
            temp_path = tmp_file.name
            temp_files.append(temp_path)
            await voice_file.download_to_drive(temp_path)
        
        # Распознаем через Whisper
        await status_msg.edit_text("🔍 Обрабатываю речь...")
        result = whisper_model.transcribe(temp_path, language="ru", fp16=False)
        recognized_text = result["text"].strip()
        
        if not recognized_text:
            recognized_text = "Не удалось распознать"
        
        await status_msg.edit_text(f"📝 Распознано: {recognized_text}\n\n🤔 Думаю...")
        
        # Получаем ответ от Gemini
        history = user_histories.get(user_id, [])
        context_text = "\n".join(history[-5:])
        
        response = gemini_model.generate_content(
            f"{SYSTEM_PROMPT}\n\nИстория: {context_text}\n\nПользователь сказал: {recognized_text}"
        )
        ai_response = response.text
        
        # Сохраняем в историю
        if user_id not in user_histories:
            user_histories[user_id] = []
        user_histories[user_id].append(f"User (voice): {recognized_text}")
        user_histories[user_id].append(f"AI: {ai_response}")
        
        # Озвучиваем ответ
        await status_msg.edit_text("🔊 Создаю голосовой ответ...")
        
        tts = gTTS(text=ai_response, lang='ru', slow=False)
        voice_output_path = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False).name
        temp_files.append(voice_output_path)
        tts.save(voice_output_path)
        
        # Отправляем голос
        with open(voice_output_path, 'rb') as audio:
            await update.message.reply_voice(
                voice=audio,
                caption=ai_response[:100] + ("..." if len(ai_response) > 100 else ""),
                reply_markup=get_main_menu()
            )
        
        await status_msg.delete()
        
    except Exception as e:
        logger.error(f"Ошибка голоса: {e}")
        await status_msg.edit_text("😔 Не удалось обработать голосовое.", reply_markup=get_main_menu())
    finally:
        for file_path in temp_files:
            try:
                Path(file_path).unlink(missing_ok=True)
            except:
                pass

async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    photo = update.message.photo[-1]
    caption = update.message.caption or "Что на этом фото?"
    
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
    status_msg = await update.message.reply_text("📸 Анализирую изображение...")
    
    temp_files = []
    
    try:
        # Скачиваем фото
        photo_file = await context.bot.get_file(photo.file_id)
        
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp_file:
            temp_path = tmp_file.name
            temp_files.append(temp_path)
            await photo_file.download_to_drive(temp_path)
        
        # Конвертируем в base64
        import base64
        with open(temp_path, "rb") as img_file:
            image_data = base64.b64encode(img_file.read()).decode('utf-8')
        
        # Отправляем в Gemini
        response = gemini_model.generate_content([
            f"{SYSTEM_PROMPT}\n\nПользователь спрашивает: {caption}",
            {"mime_type": "image/jpeg", "data": image_data}
        ])
        
        ai_response = response.text
        
        await status_msg.delete()
        await update.message.reply_text(ai_response, reply_markup=get_main_menu())
        
    except Exception as e:
        logger.error(f"Ошибка фото: {e}")
        await status_msg.edit_text("😔 Не удалось проанализировать фото.", reply_markup=get_main_menu())
    finally:
        for file_path in temp_files:
            try:
                Path(file_path).unlink(missing_ok=True)
            except:
                pass

# ==================== FLASK ДЛЯ RENDER ====================
@app.route('/')
def home():
    return "🤖 VoiceAI Bot is running!"

@app.route('/health')
def health():
    return "OK", 200

@app.route('/webhook', methods=['POST'])
def webhook():
    """Webhook endpoint для Telegram"""
    update = Update.de_json(request.get_json(force=True), application.bot)
    application.update_queue.put_nowait(update)
    return "OK", 200

def run_bot():
    """Запуск Telegram бота в отдельном потоке"""
    global application
    
    # Создаем приложение
    application = Application.builder().token(TELEGRAM_TOKEN).build()
    
    # Регистрируем обработчики
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    application.add_handler(MessageHandler(filters.VOICE, handle_voice))
    application.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    
    # Определяем, где мы запущены
    if os.environ.get('RENDER'):
        # На Render - используем webhook
        render_url = os.environ.get('RENDER_EXTERNAL_URL')
        if render_url:
            webhook_url = f"{render_url}/webhook"
            print(f"🔗 Устанавливаем webhook: {webhook_url}")
            application.run_webhook(
                listen="0.0.0.0",
                port=PORT,
                url_path='webhook',
                webhook_url=webhook_url
            )
    else:
        # Локально - используем polling
        print("🔄 Запуск в режиме polling (локально)")
        application.run_polling()

# ==================== ЗАПУСК ====================
if __name__ == "__main__":
    # Проверяем переменные
    if not TELEGRAM_TOKEN:
        raise ValueError("❌ Нет TELEGRAM_TOKEN!")
    if not GEMINI_API_KEY:
        raise ValueError("❌ Нет GEMINI_API_KEY!")
    
    print("🚀 Запуск VoiceAI бота...")
    
    # Запускаем бота в отдельном потоке
    bot_thread = threading.Thread(target=run_bot, daemon=True)
    bot_thread.start()
    
    # Запускаем Flask для Render
    app.run(host="0.0.0.0", port=PORT)