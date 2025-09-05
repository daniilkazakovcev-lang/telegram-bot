import gspread
from google.oauth2.service_account import Credentials
from datetime import datetime
import random
import string
import os
import re
import asyncio
from decimal import Decimal, InvalidOperation
from functools import wraps
from tenacity import retry, stop_after_attempt, wait_exponential
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    CallbackContext,
    ConversationHandler,
    CallbackQueryHandler
)
from dotenv import load_dotenv
import logging

# Загружаем переменные из .env
load_dotenv()
TOKEN = os.getenv("TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID"))
SPREADSHEET_ID = os.getenv("SPREADSHEET_ID")
PROMO_PREFIX = os.getenv("PROMO_PREFIX", "promo")
PROMO_DIGITS = int(os.getenv("PROMO_DIGITS", 4))

# Проверка обязательных переменных
if not TOKEN:
    raise EnvironmentError("❌ Не задан TOKEN в .env")
if not ADMIN_ID:
    raise EnvironmentError("❌ Не задан ADMIN_ID в .env")
if not SPREADSHEET_ID:
    raise EnvironmentError("❌ Не задан SPREADSHEET_ID в .env")

# Настройка логирования
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO,
    handlers=[
        logging.FileHandler("bot.log", encoding="utf-8"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Состояния
(
    AGREEMENT,
    MAIN_MENU,
    AWAIT_CLIENT_NAME,
    AWAIT_CLIENT_COMPANY,
    AWAIT_CLIENT_PHONE,
    AWAIT_CLIENT_EMAIL,
    AWAIT_PAYMENT_DETAILS
) = range(7)

# Scopes для Google Sheets
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]


class ReferralSystem:
    def __init__(self):
        self.client = None
        self.sheet = None
        self.rating_cache = None
        self.rating_cache_time = None
        self.setup_google_sheets()

    def setup_google_sheets(self):
        """Подключение к Google Sheets"""
        try:
            if not os.path.exists("credentials.json"):
                raise FileNotFoundError("Файл credentials.json не найден")

            creds = Credentials.from_service_account_file("credentials.json", scopes=SCOPES)
            self.client = gspread.authorize(creds)

            spreadsheet = self.client.open_by_key(SPREADSHEET_ID)
            self.sheet = spreadsheet.sheet1

            # Проверка доступа
            self.sheet.get('A1')
            logger.info(f"✅ Подключено к таблице: {SPREADSHEET_ID}")
        except Exception as e:
            logger.critical(f"❌ Ошибка подключения к Google Sheets: {e}")
            raise

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=10))
    def _safe_sheet_call(self, func):
        return func()

    def get_user_data(self, user_id):
        """Получение данных пользователя по ID"""
        try:
            try:
                cell = self._safe_sheet_call(lambda: self.sheet.find(str(user_id), in_column=1))
                if cell:
                    row = cell.row
                else:
                    raise gspread.exceptions.CellNotFound
            except gspread.exceptions.CellNotFound:
                all_ids = self._safe_sheet_call(lambda: self.sheet.col_values(1))
                row = None
                for i, val in enumerate(all_ids, start=1):
                    if str(val).strip() == str(user_id):
                        row = i
                        break
                if not row:
                    return None

            values = self._safe_sheet_call(lambda: self.sheet.row_values(row))
            raw_headers = self._safe_sheet_call(lambda: self.sheet.row_values(1))
            headers = [h.strip().replace('\t', '').replace('\n', '').replace('\r', '') for h in raw_headers]

            if len(values) < len(headers):
                values += [''] * (len(headers) - len(values))

            data = dict(zip(headers, values))

            try:
                balance_str = data.get('Баланс', '0').strip() or '0'
                balance = Decimal(balance_str)
            except InvalidOperation:
                balance = Decimal('0')

            return {
                'row': row,
                'id': data.get('ID'),
                'name': data.get('Имя'),
                'username': data.get('Username'),
                'promo_codes': [pc.strip() for pc in data.get('Промокоды', '').split(';') if pc.strip()],
                'referrals': [r.strip() for r in data.get('Рефералы', '').split(',') if r.strip()],
                'balance': balance,
                'date': data.get('Дата регистрации'),
                'status': data.get('Статус'),
                'payment_details': data.get('Реквизиты'),
                'payout_request': data.get('Запрос выплаты'),
                'agreement_accepted': data.get('Принял оферту'),
                'active_promos': [pc.strip() for pc in data.get('Активные промокоды', '').split(';') if pc.strip()],
                'orders_count': int(data.get('Количество заказов', 0) or 0),
                'last_activity': data.get('Последняя активность'),
                'level': data.get('Уровень'),
                'client_email': data.get('Email клиента', ''),
                'company': data.get('Организация', ''),
                'phone': data.get('Телефон', ''),
                'last_promo': data.get('Последний промокод', '')
            }
        except Exception as e:
            logger.error(f"❌ Ошибка в get_user_ {e}")
            return None

    def register_user(self, user_id, username, full_name):
        if self.get_user_data(user_id):
            return None

        current_time = datetime.now().strftime("%d.%m.%Y %H:%M")

        row = [
            str(user_id),
            full_name,
            f"@{username}" if username else "Без username",
            "",  # Промокоды (D)
            "",  # Рефералы (E)
            "0",  # Баланс (F)
            current_time,  # Дата регистрации (G)
            "Активен",  # Статус (H)
            "",  # Реквизиты (I)
            "Нет",  # Запрос выплаты (J)
            "Да",  # Принял оферту (K)
            "",  # Активные промокоды (L)
            0,  # Количество заказов (M)
            current_time,  # Последняя активность (N)
            "Новичок",  # Уровень (O)
            "",  # Email клиента (P)
            "",  # Организация (Q)
            "",  # Телефон (R)
            ""  # Последний промокод (S)
        ]

        self._safe_sheet_call(lambda: self.sheet.append_row(row))
        logger.info(f"✅ Зарегистрирован новый пользователь: {user_id}")
        return True

    def accept_agreement(self, user_id):
        user = self.get_user_data(user_id)
        if user:
            self._safe_sheet_call(lambda: self.sheet.update_cell(user['row'], 11, "Да"))
            return True
        return False

    def generate_unique_promo_code(self):
        existing = set()
        try:
            codes = self._safe_sheet_call(lambda: self.sheet.col_values(4))
            for code in codes:
                if code.strip():
                    if code.lower().startswith(PROMO_PREFIX.lower()):
                        num_part = code[len(PROMO_PREFIX):]
                        if num_part.isdigit():
                            existing.add(int(num_part))
        except Exception as e:
            logger.warning(f"Не удалось прочитать промокоды: {e}")

        for _ in range(100):
            num_part = ''.join(random.choices(string.digits, k=PROMO_DIGITS))
            full_code = PROMO_PREFIX + num_part
            if int(num_part) not in existing:
                return full_code

        raise RuntimeError("Не удалось сгенерировать уникальный промокод")

    def generate_new_promo_code(self, user_id, client_name, company, phone, email):
        user = self.get_user_data(user_id)
        if not user:
            logger.warning(f"Пользователь не найден: {user_id}")
            return None

        new_code = self.generate_unique_promo_code()

        all_promos = user['promo_codes'][:]
        active_promos = user['active_promos'][:]

        if new_code not in all_promos:
            all_promos.append(new_code)
        if new_code not in active_promos:
            active_promos.append(new_code)

        batch = [
            {'range': f'D{user["row"]}', 'values': [[';'.join(all_promos)]]},
            {'range': f'L{user["row"]}', 'values': [[';'.join(active_promos)]]},
            {'range': f'P{user["row"]}', 'values': [[email]]},
            {'range': f'Q{user["row"]}', 'values': [[company]]},
            {'range': f'R{user["row"]}', 'values': [[phone]]},
            {'range': f'S{user["row"]}', 'values': [[new_code]]},
        ]
        self._safe_sheet_call(lambda: self.sheet.batch_update(batch))
        logger.info(f"✅ Промокод {new_code} создан и сохранён для {user_id}")

        self.update_user_level(user_id, len(all_promos))
        return new_code

    def update_user_level(self, user_id, promos_count):
        user = self.get_user_data(user_id)
        if not user:
            return

        if promos_count >= 20:
            level = "Эксперт"
        elif promos_count >= 10:
            level = "Профи"
        elif promos_count >= 5:
            level = "Активный"
        else:
            level = "Новичок"

        if user['level'] != level:
            self._safe_sheet_call(lambda: self.sheet.update_cell(user['row'], 15, level))

    def get_rating(self):
        now = datetime.now()
        if self.rating_cache and self.rating_cache_time and (now - self.rating_cache_time).seconds < 300:
            return self.rating_cache

        all_data = []
        try:
            rows = self._safe_sheet_call(lambda: self.sheet.get_all_values())
            if not rows or len(rows) < 2:
                return []

            headers = rows[0]
            headers = [h.strip().replace('\t', '').replace('\n', '').replace('\r', '') for h in headers]

            for i, row in enumerate(rows[1:], start=2):
                if not row or not row[0].strip():
                    continue
                if row[0].strip().lower() in ['id', 'пользователь', 'итого', 'общее'] or 'заказ' in row[0].lower():
                    continue

                row += [''] * (len(headers) - len(row))
                data = dict(zip(headers, row))

                try:
                    balance = Decimal(data.get('Баланс', '0').strip() or '0')
                except:
                    balance = Decimal('0')

                try:
                    orders = int(data.get('Количество заказов', '0').strip() or '0')
                except:
                    orders = 0

                referrals = [r for r in data.get('Рефералы', '').split(',') if r.strip()]
                promos = [p for p in data.get('Промокоды', '').split(';') if p.strip()]
                level = data.get('Уровень', 'Новичок')

                all_data.append({
                    'name': data.get('Имя', 'Аноним'),
                    'balance': balance,
                    'referrals_count': len(referrals),
                    'promos_count': len(promos),
                    'orders_count': orders,
                    'level': level
                })

            sorted_rating = sorted(all_data, key=lambda x: x['balance'], reverse=True)[:10]
            self.rating_cache = sorted_rating
            self.rating_cache_time = now
            return sorted_rating
        except Exception as e:
            logger.error(f"Ошибка при получении рейтинга: {e}")
            return []

    def get_statistics(self, user_id):
        user = self.get_user_data(user_id)
        if not user:
            return None

        total_refs = len(user['referrals'])
        total_promos = len(user['promo_codes'])
        conversion = (Decimal(total_refs) / Decimal(total_promos) * 100) if total_promos else Decimal('0')
        avg_order = user['balance'] / Decimal(user['orders_count']) if user['orders_count'] > 0 else Decimal('0')

        return {
            'total_earnings': user['balance'],
            'active_promos': len(user['active_promos']),
            'total_referrals': total_refs,
            'total_orders': user['orders_count'],
            'avg_order_value': avg_order,
            'conversion_rate': conversion,
            'level': user['level'],
            'promos_count': total_promos
        }

    def request_payout(self, user_id, amount, method, details):
        user = self.get_user_data(user_id)
        if not user or user['balance'] < amount:
            return False

        payout_info = f"{amount}₽|{method}|{details}|{datetime.now().strftime('%d.%m.%Y %H:%M')}"
        self._safe_sheet_call(lambda: self.sheet.update_cell(user['row'], 10, payout_info))
        self._safe_sheet_call(lambda: self.sheet.update_cell(user['row'], 6, "0"))
        return True

    def find_user_by_promo(self, promo_code: str):
        """Находит пользователя по промокоду (без учёта регистра)"""
        try:
            promo_col = self._safe_sheet_call(lambda: self.sheet.col_values(4))
            id_col = self._safe_sheet_call(lambda: self.sheet.col_values(1))

            promo_code_lower = promo_code.lower()

            for i, row_promos in enumerate(promo_col):
                if not row_promos.strip():
                    continue
                promos = [pc.strip() for pc in row_promos.split(';') if pc.strip()]
                for pc in promos:
                    if pc.lower() == promo_code_lower:
                        user_id = id_col[i] if i < len(id_col) else None
                        if user_id:
                            user_data = self.get_user_data(int(user_id))
                            return user_data
            return None
        except Exception as e:
            logger.error(f"Ошибка поиска по промокоду {promo_code}: {e}")
            return None

    def get_global_stats(self):
        """Возвращает общую статистику по системе"""
        try:
            rows = self._safe_sheet_call(lambda: self.sheet.get_all_values())
            if len(rows) < 2:
                return None

            total_partners = 0
            total_payouts = Decimal('0')
            total_active_promos = 0

            for row in rows[1:]:
                if not row or not row[0].strip():
                    continue

                try:
                    balance = Decimal(row[5].strip() or '0')
                    total_payouts += balance
                except:
                    pass

                try:
                    promos = row[3] if len(row) > 3 else ''
                    total_active_promos += len([p for p in promos.split(';') if p.strip()])
                except:
                    pass

                total_partners += 1

            return {
                'total_partners': total_partners,
                'total_payouts': total_payouts,
                'total_active_promos': total_active_promos
            }
        except Exception as e:
            logger.error(f"Ошибка при получении общей статистики: {e}")
            return None


class TelegramBot:
    def __init__(self):
        self.ref_system = ReferralSystem()
        self.app = Application.builder().token(TOKEN).build()
        self.app.bot_data['ref_system'] = self.ref_system
        self.setup_handlers()

    def get_main_keyboard(self):
        return ReplyKeyboardMarkup([
            ["💰 Баланс", "📊 Статистика"],
            ["🎫 Создать промокод", "📋 Мои промокоды"],
            ["💸 Вывод средств", "📚 Инф.материалы"],
            ["👤 Профиль", "🔄 Обновить"]
        ], resize_keyboard=True)

    def get_agreement_keyboard(self):
        return ReplyKeyboardMarkup([["✅ Принять оферту", "❌ Отклонить"]], resize_keyboard=True, one_time_keyboard=True)

    def get_payment_methods_keyboard(self):
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 Банковская карта", callback_data="payment_card")],
            [InlineKeyboardButton("📱 Мобильный телефон", callback_data="payment_phone")],
            [InlineKeyboardButton("👛 ЮMoney/Киви", callback_data="payment_wallet")],
            [InlineKeyboardButton("🔙 Назад", callback_data="back_main")]
        ])

    async def start(self, update: Update, context: CallbackContext):
        user = update.effective_user
        user_data = self.ref_system.get_user_data(user.id)

        if user_data and user_data['agreement_accepted'] == "Да":
            name = user.full_name or user.first_name or "Пользователь"
            await update.message.reply_text(
                f"👋 Добро пожаловать, {name}!\nВаш уровень: {user_data['level']}",
                reply_markup=self.get_main_keyboard()
            )
            return MAIN_MENU

        text = """\
📋 КРАТКАЯ ОФЕРТА

1. Предмет: Участие в реферальной программе.
2. Вознаграждение: 10% от суммы оплаченного заказа клиента.
3. Минимальная выплата: 1000 ₽.
4. График выплат: по вторникам и четвергам.
5. Промокод действует до первого использования.

✅ Принимая, вы соглашаетесь с условиями.

📘 Полная версия оферты:  
https://drive.google.com/file/d/18HqgPllOYrO_BvR8oj5eAv-PbOuFkv0y/view
"""
        await update.message.reply_text(
            text,
            parse_mode=None,
            reply_markup=self.get_agreement_keyboard()
        )
        return AGREEMENT

    async def agreement_accepted(self, update: Update, context: CallbackContext):
        user = update.effective_user
        user_data = self.ref_system.get_user_data(user.id)

        if not user_data:  # ✅ Исправлено: было if not user_
            success = self.ref_system.register_user(user.id, user.username, user.full_name or user.first_name)
            if not success:
                await update.message.reply_text(
                    "❌ Ошибка регистрации. Попробуйте позже.",
                    reply_markup=self.get_main_keyboard()
                )
                return MAIN_MENU
        else:
            self.ref_system.accept_agreement(user.id)

        name = user.full_name or user.first_name or "Пользователь"
        await update.message.reply_text(
            f"👋 Добро пожаловать, {name}!\nТеперь вы можете создавать промокоды для клиентов.",
            reply_markup=self.get_main_keyboard()
        )

        try:
            await context.bot.send_message(
                chat_id=ADMIN_ID,
                text=f"🆕 *Новый реферал зарегистрирован*\n\n"
                     f"👤 {name}\n"
                     f"🆔 {user.id}\n"
                     f"🔖 @{user.username if user.username else 'не указан'}",
                parse_mode='Markdown'
            )
        except Exception as e:
            logger.error(f"❌ Не удалось уведомить админа: {e}")

        return MAIN_MENU

    async def agreement_declined(self, update: Update, context: CallbackContext):
        await update.message.reply_text(
            "Вы не можете использовать бота без принятия оферты.",
            reply_markup=ReplyKeyboardRemove()
        )
        return ConversationHandler.END

    async def ask_client_name(self, update: Update, context: CallbackContext):
        await update.message.reply_text("👤 Введите имя и фамилию клиента:", reply_markup=ReplyKeyboardRemove())
        return AWAIT_CLIENT_NAME

    async def ask_client_company(self, update: Update, context: CallbackContext):
        raw_name = update.message.text.strip()

        if not raw_name or len(raw_name) < 2 or not re.match(r"^[а-яА-ЯёЁa-zA-Z\s\-]+$", raw_name):
            await update.message.reply_text("❌ Введите корректное имя (только буквы, пробелы и дефисы).")
            return AWAIT_CLIENT_NAME

        context.user_data['client_name'] = raw_name
        await update.message.reply_text("🏢 Введите наименование организации:")
        return AWAIT_CLIENT_COMPANY

    async def ask_client_phone(self, update: Update, context: CallbackContext):
        context.user_data['client_company'] = update.message.text.strip()
        await update.message.reply_text("📞 Введите телефон клиента:")
        return AWAIT_CLIENT_PHONE

    async def ask_client_email(self, update: Update, context: CallbackContext):
        raw_phone = update.message.text.strip()

        if not raw_phone or len(raw_phone) < 6 or not re.match(r"^[+]?[0-9\s\-\(\)]+$", raw_phone):
            await update.message.reply_text("❌ Введите корректный телефон (например, +7 999 123-45-67).")
            return AWAIT_CLIENT_PHONE

        context.user_data['client_phone'] = raw_phone
        await update.message.reply_text(
            "📧 Введите email клиента (или введите «нет»):",
            reply_markup=ReplyKeyboardMarkup([["нет"]], one_time_keyboard=True, resize_keyboard=True)
        )
        return AWAIT_CLIENT_EMAIL

    async def generate_and_send_promo(self, update: Update, context: CallbackContext):
        user = update.effective_user
        raw_email = update.message.text.strip()

        name = context.user_data.get('client_name', 'Клиент')
        company = context.user_data.get('client_company', 'Без названия')
        phone = context.user_data.get('client_phone', 'Не указан')

        email = "" if raw_email.lower() == "нет" else raw_email

        if email and not re.match(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$", email):
            await update.message.reply_text("❌ Неверный формат email. Попробуйте снова.")
            return AWAIT_CLIENT_EMAIL

        result = self.ref_system.generate_new_promo_code(user.id, name, company, phone, email)
        if not result:
            await update.message.reply_text(
                "❌ Ошибка при создании промокода.",
                reply_markup=self.get_main_keyboard()
            )
            return MAIN_MENU

        promo_code = result

        crm_keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("📤 Поделиться ссылкой на заявку", url="https://b24-1lggli.bitrix24site.ru/crm_form_1uhfo/")]
        ])

        await update.message.reply_text(
            f"✅ Готово!\n\n"
            f"👤 Клиент: {name}\n"
            f"🏢 Организация: {company}\n"
            f"📞 Телефон: {phone}\n"
            f"📧 Email: {email or 'не указан'}\n"
            f"🎟 Промокод: `{promo_code}`\n\n"
            f"📎 Передайте клиенту ссылку для заполнения заявки:",
            parse_mode='Markdown',
            reply_markup=crm_keyboard
        )

        await asyncio.sleep(0.3)
        await update.message.reply_text("Что дальше?", reply_markup=self.get_main_keyboard())
        return MAIN_MENU

    async def show_my_promos(self, update: Update, context: CallbackContext):
        user = update.effective_user
        data = self.ref_system.get_user_data(user.id)
        if not data:  # ✅ Исправлено: было if not 
            await update.message.reply_text("Ошибка загрузки данных.", reply_markup=self.get_main_keyboard())
            return MAIN_MENU

        active = '\n'.join(
            f"• {pc.split('_')[0]} → {pc.split('_', 1)[1].replace('_', ' ') if '_' in pc else 'Без имени'}"
            for pc in data['active_promos']
        ) or "Нет активных"

        await update.message.reply_text(f"🟢 Активные промокоды:\n{active}", parse_mode=None)

    async def show_balance(self, update: Update, context: CallbackContext):
        data = self.ref_system.get_user_data(update.effective_user.id)
        if not data:  # ✅ Исправлено
            await update.message.reply_text("Ошибка.")
            return
        await update.message.reply_text(f"💰 Баланс: {data['balance']:.2f} ₽", parse_mode=None)

    async def show_statistics(self, update: Update, context: CallbackContext):
        stats = self.ref_system.get_statistics(update.effective_user.id)
        if not stats:
            await update.message.reply_text("Ошибка загрузки статистики.")
            return
        text = f"""\
📊 Статистика:
Заработано: {stats['total_earnings']:.2f}₽
Рефералов: {stats['total_referrals']}
Конверсия: {stats['conversion_rate']:.1f}%
Уровень: {stats['level']}"""
        await update.message.reply_text(text, parse_mode=None)

    async def show_profile(self, update: Update, context: CallbackContext):
        user = update.effective_user
        data = self.ref_system.get_user_data(user.id)
        if not data:  # ✅ Исправлено
            await update.message.reply_text("Профиль не найден.")
            return
        text = f"""\
👤 Профиль
Имя: {data['name']}
Юзернейм: {data['username']}
Уровень: {data['level']}
Промокодов: {len(data['promo_codes'])}
Рефералов: {len(data['referrals'])}
Баланс: {data['balance']:.2f}₽
Дата регистрации: {data['date']}
Последняя активность: {data['last_activity']}
"""
        await update.message.reply_text(text, parse_mode=None)

    async def send_info_materials(self, update: Update, context: CallbackContext):
        try:
            with open("materials.jpg", "rb") as photo:
                await update.message.reply_photo(
                    photo=photo,
                    caption="📘 Информационные материалы для партнёров",
                    reply_markup=self.get_main_keyboard()
                )
        except FileNotFoundError:
            await update.message.reply_text(
                "📚 Информационные материалы\n\n"
                "Ссылка: https://example.com/materials\n"
                "Или свяжитесь с поддержкой.",
                reply_markup=self.get_main_keyboard()
            )

    async def withdraw_request(self, update: Update, context: CallbackContext):
        data = self.ref_system.get_user_data(update.effective_user.id)
        if not data or data['balance'] < Decimal('1000'):
            await update.message.reply_text("⚠️ Минимум 1000 ₽ для вывода.")
            return
        await update.message.reply_text("Выберите способ:", reply_markup=self.get_payment_methods_keyboard())
        return AWAIT_PAYMENT_DETAILS

    async def handle_payment_details(self, update: Update, context: CallbackContext):
        method = context.user_data.get('payment_method', 'Неизв.')
        details = update.message.text.strip()

        user = update.effective_user
        data = self.ref_system.get_user_data(user.id)

        success = self.ref_system.request_payout(user.id, data['balance'], method, details)

        if success:
            await update.message.reply_text(
                f"✅ Запрос на {data['balance']:.2f} ₽ отправлен!\nСкоро свяжемся.",
                reply_markup=self.get_main_keyboard()
            )
            await context.bot.send_message(
                ADMIN_ID,
                f"💸 Новый вывод:\n"
                f"Пользователь: {user.full_name}\n"
                f"ID: {user.id}\n"
                f"Сумма: {data['balance']:.2f}₽\n"
                f"Метод: {method}\n"
                f"Реквизиты: {details}"
            )
        else:
            await update.message.reply_text("❌ Ошибка при создании запроса.", reply_markup=self.get_main_keyboard())
        return MAIN_MENU

    async def handle_callback_query(self, update: Update, context: CallbackContext):
        query = update.callback_query
        await query.answer()

        if query.data == "payment_card":
            context.user_data['payment_method'] = "Карта"
            await query.edit_message_text("💳 Введите номер карты:")
        elif query.data == "payment_phone":
            context.user_data['payment_method'] = "Телефон"
            await query.edit_message_text("📱 Введите номер:")
        elif query.data == "payment_wallet":
            context.user_data['payment_method'] = "Кошелёк"
            await query.edit_message_text("👛 Введите номер:")
        elif query.data == "back_main":
            await query.edit_message_text("Меню:", reply_markup=self.get_main_keyboard())

    async def admin_panel(self, update: Update, context: CallbackContext):
        if update.effective_user.id != ADMIN_ID:
            return

        rows = self.ref_system._safe_sheet_call(lambda: self.ref_system.sheet.get_all_values())
        header = rows[0]
        header = [h.strip().replace('\t', '').replace('\n', '').replace('\r', '') for h in header]
        try:
            payout_col = header.index("Запрос выплаты")
        except ValueError:
            await update.message.reply_text("❌ Колонка 'Запрос выплаты' не найдена.")
            return

        requests = []
        for row in rows[1:]:
            if len(row) > payout_col and row[payout_col] and row[payout_col] != "Нет":
                requests.append(f"📄 {row[payout_col]}")

        text = "📨 Запросы на вывод:\n\n" + "\n\n".join(requests) if requests else "📭 Нет активных запросов"
        await update.message.reply_text(text)

    async def debug(self, update: Update, context: CallbackContext):
        if update.effective_user.id != ADMIN_ID:
            return
        user = update.effective_user
        data = self.ref_system.get_user_data(user.id)
        if not data:  # ✅ Исправлено
            await update.message.reply_text("❌ Не удалось загрузить данные")
            return
        text = f"""
🔍 DEBUG:
ID: {data['id']}
Имя: {data['name']}
Баланс: {data['balance']:.2f} ₽
Строка: {data['row']}
Принял оферту: {data['agreement_accepted']}
Промокодов: {len(data['promo_codes'])}
Рефералов: {len(data['referrals'])}
Уровень: {data['level']}
Email клиента: {data['client_email']}
"""
        await update.message.reply_text(text)

    async def help(self, update: Update, context: CallbackContext):
        text = """\
📚 Справка

Доступные команды:
/start — перезапуск
/help — эта справка
/profile — ваш профиль

💡 Используйте меню для:
- Создания промокодов
- Просмотра баланса
- Вывода средств
- Просмотра рейтинга"""
        await update.message.reply_text(text, parse_mode=None, reply_markup=self.get_main_keyboard())

    async def cancel(self, update: Update, context: CallbackContext):
        await update.message.reply_text("Отменено.", reply_markup=self.get_main_keyboard())
        return MAIN_MENU

    async def refresh_data(self, update: Update, context: CallbackContext):
        await update.message.reply_text("🔄 Обновлено", reply_markup=self.get_main_keyboard())

    async def admin_stats(self, update: Update, context: CallbackContext):
        if update.effective_user.id != ADMIN_ID:
            return

        stats = self.ref_system.get_global_stats()
        if not stats:
            await update.message.reply_text("❌ Не удалось получить статистику.")
            return

        text = f"""📊 *Статистика по системе*

👥 Всего партнёров: {stats['total_partners']}
💰 Общая сумма выплат: {stats['total_payouts']:.2f} ₽
🎟 Активных промокодов: {stats['total_active_promos']}"""
        await update.message.reply_text(text, parse_mode='Markdown')

    def setup_handlers(self):
        conv_handler = ConversationHandler(
            entry_points=[CommandHandler('start', self.start)],
            states={
                AGREEMENT: [
                    MessageHandler(filters.Regex('^✅ Принять оферту$'), self.agreement_accepted),
                    MessageHandler(filters.Regex('^❌ Отклонить$'), self.agreement_declined)
                ],
                MAIN_MENU: [
                    MessageHandler(filters.Regex('^💰 Баланс$'), self.show_balance),
                    MessageHandler(filters.Regex('^📊 Статистика$'), self.show_statistics),
                    MessageHandler(filters.Regex('^🎫 Создать промокод$'), self.ask_client_name),
                    MessageHandler(filters.Regex('^📋 Мои промокоды$'), self.show_my_promos),
                    MessageHandler(filters.Regex('^💸 Вывод средств$'), self.withdraw_request),
                    MessageHandler(filters.Regex('^📚 Инф.материалы$'), self.send_info_materials),
                    MessageHandler(filters.Regex('^👤 Профиль$'), self.show_profile),
                    MessageHandler(filters.Regex('^🔄 Обновить$'), self.refresh_data)
                ],
                AWAIT_CLIENT_NAME: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.ask_client_company)
                ],
                AWAIT_CLIENT_COMPANY: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.ask_client_phone)
                ],
                AWAIT_CLIENT_PHONE: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.ask_client_email)
                ],
                AWAIT_CLIENT_EMAIL: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.generate_and_send_promo)
                ],
                AWAIT_PAYMENT_DETAILS: [
                    MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_payment_details),
                    CommandHandler('cancel', self.cancel)
                ]
            },
            fallbacks=[
                CommandHandler('cancel', self.cancel),
                CommandHandler('start', self.start),
                CommandHandler('help', self.help)
            ]
        )
        self.app.add_handler(conv_handler)
        self.app.add_handler(CallbackQueryHandler(self.handle_callback_query))
        self.app.add_handler(CommandHandler('admin', self.admin_panel))
        self.app.add_handler(CommandHandler('help', self.help))
        self.app.add_handler(CommandHandler('profile', self.show_profile))
        self.app.add_handler(CommandHandler('debug', self.debug))
        self.app.add_handler(CommandHandler('notify', self.notify_referral))
        self.app.add_handler(CommandHandler('stats', self.admin_stats))

    async def notify_referral(self, update: Update, context: CallbackContext):
        """Админ-команда: /notify <промокод> <тип> [сумма]"""
        if update.effective_user.id != ADMIN_ID:
            await update.message.reply_text("❌ У вас нет прав.")
            return

        if len(context.args) < 2:
            await update.message.reply_text(
                "📌 Используйте:\n"
                "/notify <промокод> <тип> [сумма]\n\n"
                "• `заявка`\n"
                "• `договор 5000`\n"
                "• `оплата 5000`"
            )
            return

        promo = context.args[0].strip()
        event_type = context.args[1].lower()

        user_data = self.ref_system.find_user_by_promo(promo)
        if not user_data:  # ✅ Исправлено: было if not user_
            await update.message.reply_text(f"❌ Промокод `{promo}` не найден.")
            return

        try:
            if event_type == "заявка":
                text = f"""\
📩 *По вашему промокоду поступила заявка*

🎟 Промокод: `{promo}`
✅ Заявка зарегистрирована. Ожидайте заключения договора.
"""

            elif event_type == "договор":
                if len(context.args) < 3:
                    await update.message.reply_text("⚠️ Укажите сумму: /notify sanpit1234 договор 5000")
                    return
                try:
                    amount = Decimal(context.args[2])
                    text = f"""\
📄 *По вашему промокоду заключён договор*

🎟 Промокод: `{promo}`
💰 Сумма договора: {amount:.2f} ₽

Ожидайте поступления оплаты — после этого вам будет начислено вознаграждение.
"""
                except InvalidOperation:
                    await update.message.reply_text("❌ Неверный формат суммы.")
                    return

            elif event_type == "оплата":
                if len(context.args) < 3:
                    await update.message.reply_text("⚠️ Укажите сумму: /notify sanpit1234 оплата 5000")
                    return
                try:
                    amount = Decimal(context.args[2])
                    reward = amount * Decimal('0.10')
                    new_balance = user_data['balance'] + reward

                    self.ref_system._safe_sheet_call(
                        lambda: self.ref_system.sheet.update_cell(user_data['row'], 6, str(new_balance))
                    )

                    text = f"""\
✅ *По вашему промокоду поступила оплата*

🎟 Промокод: `{promo}`
💰 Сумма оплаты: {amount:.2f} ₽
💸 Вам начислено: {reward:.2f} ₽

Вознаграждение зачислено на ваш баланс.
"""
                except InvalidOperation:
                    await update.message.reply_text("❌ Неверный формат суммы.")
                    return

            else:
                await update.message.reply_text("❌ Неизвестный тип. Используйте: `заявка`, `договор`, `оплата`")
                return

            await context.bot.send_message(
                chat_id=user_data['id'],
                text=text.strip(),
                parse_mode='Markdown'
            )
            await update.message.reply_text(
                f"✅ Уведомление отправлено:\nПромокод: {promo}\nСобытие: {event_type.upper()}"
            )

        except Exception as e:
            await update.message.reply_text(f"❌ Ошибка: {e}")
            logger.error(f"Ошибка уведомления {user_data['id']}: {e}")

    def run(self):
        logger.info("🚀 Бот запущен")
        self.app.run_polling()


if __name__ == "__main__":
    try:
        bot = TelegramBot()
        bot.run()
    except Exception as e:
        logger.critical(f"🔴 Ошибка запуска: {e}")
        import os

# Убедимся, что переменные окружения загружены
if __name__ == "__main__":
    if not os.getenv("TOKEN"):
        print("❌ Переменная TOKEN не установлена!")
    else:
        print("✅ Запуск бота...")
        bot = TelegramBot()
        bot.run()