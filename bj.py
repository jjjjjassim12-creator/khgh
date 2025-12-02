import os
import re
import logging
from tempfile import TemporaryDirectory
from threading import Lock
from yt_dlp import YoutubeDL
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatAction
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters

pending_files = {}
FB_REGEX = re.compile(r"(https?://(?:www\.|m\.|web\.)?(?:facebook|fb)\.com[^\s]+|https?://fb\.watch/[A-Za-z0-9_-]+)")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

user_locks = {}
user_locks_lock = Lock()

def get_user_lock(user_id: int):
    with user_locks_lock:
        if user_id not in user_locks:
            user_locks[user_id] = Lock()
        return user_locks[user_id]

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("اهلا! ارسل لي رابط ستوري فيسبوك (فيديو او صورة) وانا احمله وارسله لك.")

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("ارسل رابط الستوري، و سأقوم بتحميله و إرساله هنا (صورة/فيديو).")

def download_fb(url: str, tmpdir: str, progress_callback=None):
    ydl_opts = {
        'outtmpl': os.path.join(tmpdir, '%(title)s.%(ext)s'),
        'format': 'best',
        'noplaylist': True,
        'quiet': True,
        'no_warnings': True,
    }
    if progress_callback:
        ydl_opts['progress_hooks'] = [progress_callback]
    with YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if 'requested_downloads' in info:
            files = [d.get('filepath') for d in info.get('requested_downloads', []) if d.get('filepath')]
            for f in files:
                if f and os.path.exists(f):
                    return f
        title = info.get('title') or 'download'
        ext = info.get('ext') or 'mp4'
        candidate = os.path.join(tmpdir, f"{title}.{ext}")
        if os.path.exists(candidate):
            return candidate
    return None

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text or update.message.caption or ''
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id

    match = FB_REGEX.search(text)
    if not match:
        await update.message.reply_text("لم أجد رابط فيسبوك صالح في الرسالة. أرسل رابط الستوري فقط.")
        return

    url = match.group(0)
    lock = get_user_lock(user_id)

    if not lock.acquire(blocking=False):
        await update.message.reply_text("انتظر قليلاً — هناك تنزيل جاري بالفعل لحسابك.")
        return

    msg = await update.message.reply_text("🔎 جاري التحضير...")

    try:
        with TemporaryDirectory() as tmpdir:
            def ydl_progress(d):
                status = d.get('status')
                if status == 'downloading':
                    downloaded = d.get('downloaded_bytes', 0)
                    total = d.get('total_bytes') or d.get('total_bytes_estimate')
                    if total:
                        pct = int(downloaded * 100 / total)
                        try:
                            context.bot.edit_message_text(chat_id=chat_id, message_id=msg.message_id, text=f"⬇️ تنزيل... {pct}%")
                        except:
                            pass
                elif status == 'finished':
                    try:
                        context.bot.edit_message_text(chat_id=chat_id, message_id=msg.message_id, text="✅ تم التحميل. جارٍ الإرسال...")
                    except:
                        pass

            await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)

            try:
                file_path = download_fb(url, tmpdir, progress_callback=ydl_progress)
            except Exception as e:
                logger.exception('Download failed')
                await update.message.reply_text(f"فشل التحميل: {e}")
                return

            if not file_path or not os.path.exists(file_path):
                await update.message.reply_text("لم أتمكن من تحميل الملف من الرابط.")
                return

            pending_files[user_id] = file_path

            keyboard = [[
                InlineKeyboardButton("📷 أريدها صورة", callback_data=f"as_photo:{user_id}"),
                InlineKeyboardButton("🎥 أريدها فيديو", callback_data=f"as_video:{user_id}")
            ]]
            reply_markup = InlineKeyboardMarkup(keyboard)

            await update.message.reply_text("اختر طريقة الإرسال:", reply_markup=reply_markup)
            return
    finally:
        lock.release()
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=msg.message_id)
        except:
            pass

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    await query.answer()

    if data.startswith("as_"):
        mode, uid = data.split(":")
        uid = int(uid)
        chat_id = query.message.chat.id

        if uid not in pending_files:
            await query.edit_message_text("❌ انتهت صلاحية الملف، أرسل الرابط مرة أخرى.")
            return

        file_path = pending_files.pop(uid)
        _, ext = os.path.splitext(file_path)
        ext = ext.lower()

        try:
            if mode == "as_photo" and ext in [".jpg", ".jpeg", ".png", ".webp"]:
                await context.bot.send_chat_action(chat_id, ChatAction.UPLOAD_PHOTO)
                with open(file_path, 'rb') as f:
                    await context.bot.send_photo(chat_id, f)
                await query.edit_message_text("📷 تم إرسال الصورة.")
            else:
                await context.bot.send_chat_action(chat_id, ChatAction.UPLOAD_VIDEO)
                with open(file_path, 'rb') as f:
                    await context.bot.send_video(chat_id, f)
                await query.edit_message_text("🎥 تم إرسال الفيديو.")
        except Exception as e:
            await query.edit_message_text(f"فشل الإرسال: {e}")

        try:
            os.remove(file_path)
        except:
            pass

async def main():
    token = input("📌 أدخل توكن البوت: ").strip()
    if not token:
        print("❌ لم يتم إدخال التوكن.")
        return

    app = Application.builder().token(token).build()

    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(CommandHandler('start', start))
    app.add_handler(CommandHandler('help', help_cmd))
    app.add_handler(MessageHandler(filters.TEXT | filters.Caption, handle_message))

    print("✅ Bot is running...")
    await app.run_polling()

if __name__ == '__main__':
    import asyncio

    try:
        asyncio.run(main())
    except RuntimeError:
        # إصلاح خطأ "Cannot close a running event loop"
        loop = asyncio.get_event_loop()
        loop.run_until_complete(main())