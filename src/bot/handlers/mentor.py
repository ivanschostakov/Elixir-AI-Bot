"""Telegram mentor navigation; AI media stays on the existing gated transport."""
import asyncio
import hashlib
import logging
import re
import secrets
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from aiogram import F, Router, BaseMiddleware
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.exceptions import TelegramForbiddenError
from . import mentor_onboarding
import config
from src.ai.mentor_copy import QUESTIONS
from src.ai.helpers import with_action
from src.ai.webapp_client import WebappBotApiError
from src.bot.ai_maintenance import show_ai_maintenance
from src.ai.telegram_mentor import (BridgeError, configured, api, set_mentor_enabled,
    mentor_enabled, save_opening_question, clear_opening_question, opening_question,
    reminder_was_delivered, remember_delivery, forget_delivery)

router = Router(name="telegram_mentor")
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")
log = logging.getLogger("telegram_mentor")
_running_ai_callbacks = set()


class SettingsInput(StatesGroup):
    timezone = State()


class WeightInput(StatesGroup):
    value = State()


def button(label, action):
    return InlineKeyboardButton(text=label, callback_data="mentor:"+action)


def menu(gates=None):
    gates = gates or {}
    closed = {x.strip() for x in config.env("TELEGRAM_MENTOR_CLOSED_SECTIONS", "").split(",")}
    items = [("📅 Сегодня", "today"), ("🍽 Питание", "food"), ("🏋️ Тренировки", "workouts"),
             ("🧬 Мой курс", "course"), ("📊 Прогресс", "progress"), ("💬 Спросить наставника", "ask"),
             ("👤 Профиль", "profile"), ("⚙️ Настройки", "settings")]
    visible = [button(label, action) for label, action in items if gates.get(action, True) and action not in closed]
    rows = [[button("➕ Добавить еду", "meal")]] if gates.get("food", True) and "food" not in closed else []
    rows += [visible[i:i+2] for i in range(0, len(visible), 2)]
    return InlineKeyboardMarkup(inline_keyboard=[*rows, [button("🏠 Главное меню", "leave")]])


SECTIONS = {
    "food": ("🍽 Питание",[("➕ Добавить еду","meal"),
        ("♻️ Повторить прошлый приём","repeat_previous"),("⭐ Любимые блюда","favorites"),("🔎 Найти продукт","food_lookup"),("📊 Итоги за сегодня","nutrition"),("🍲 Что мне поесть?","suggest"),("📅 История питания","meals:0"),("🎯 Мои нормы КБЖУ","target")]),
    "progress": ("📊 Прогресс",[("⚖️ Добавить вес","weight"),("📏 Добавить замеры","measurement"),("📷 Добавить фото","progress_photo"),("📈 График веса","weight_chart"),("Последние измерения веса","history"),("Фото и замеры","measurements"),("🏋️ Прогресс тренировок","workout_results"),("📊 Отчёт за неделю","weekly"),("За месяц","monthly")]),
    "plan": ("🎯 Мой план",[("План на сегодня","daily_plan"),("Скорректировать план","adjust")]),
    "profile": ("Профиль",[("Мои данные и цель","data"),("Настроить профиль по шагам","setup_start"),("Изменить цель","goals")]),
    "settings": ("Настройки",[("Напоминания","reminders"),("Часовой пояс","timezone"),("Приватность","privacy")]),
    "ask": ("💬 Спросить наставника",[("🍲 Что поесть?","suggest"),("📊 Проанализировать мой день","analyze_day"),("🏋️ Скорректировать тренировку","reason:workout"),("⚖️ Почему вес стоит?","reason:plateau"),("🧬 Вопрос по моему курсу","specialist"),("💬 Задать свой вопрос","question"),("✏️ Скорректировать план","adjust")])}


def section_keyboard(section, profile=None):
    items = [("⚖️ Почему вес не растёт?" if action == "reason:plateau" and (profile or {}).get("goal") == "weight_gain" else label, action)
        for label, action in SECTIONS[section][1]]
    return InlineKeyboardMarkup(inline_keyboard=[*[ [button(label,action)] for label,action in items],
        [button("← Меню наставника","menu")]])


def back_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[[button("← Меню наставника","menu")]])


def response_keyboard(response):
    keyboard=back_keyboard()
    from .mentor_food import food_response_rows
    keyboard.inline_keyboard[0:0] = food_response_rows(response)
    if response.get("instruction_course_id") and re.search(r"(?:хотите|хочешь|нужно ли)[^\n]*\?", response.get("text", ""), re.I):
        keyboard.inline_keyboard.insert(0, [button("Да, кратко перечислить", f"instruction_more:{response['instruction_course_id']}")])
    draft=response.get("meal_draft")
    if draft:
        keyboard.inline_keyboard.insert(0,[button("✅ Записать в дневник",f"meal_confirm:{draft['id']}"),button("❌ Отменить",f"meal_cancel:{draft['id']}")])
        keyboard.inline_keyboard.insert(1,[button("✏️ Изменить",f"meal_edit:{draft['id']}"),button("➕ Добавить продукт",f"meal_add:{draft['id']}")])
    for key, label in (("target_draft", "Сохранить как мою норму"), ("program_draft", "Сохранить программу")):
        if response.get(key):
            entry = response[key]
            keyboard.inline_keyboard.insert(0, [button(label, f"record:confirm:{entry['id']}"), button("Отмена", f"record:cancel:{entry['id']}")])
            if key == "program_draft":
                keyboard.inline_keyboard.insert(1, [button("Изменить", f"record_edit:program:{entry['id']}")])
    for entry in response.get("record_drafts") or []:
        label = {"workout": "Записать тренировку", "activity_log": "Записать активность",
            "measurement": "Сохранить замеры", "wellbeing": "Сохранить самочувствие"}.get(entry["kind"], "Сохранить запись")
        keyboard.inline_keyboard.insert(0, [button(label, f"record:confirm:{entry['id']}"), button("Отмена", f"record:cancel:{entry['id']}")])
        keyboard.inline_keyboard.insert(1, [button("Изменить", f"record_edit:{entry['kind']}:{entry['id']}")])
        if entry["kind"] == "measurement":
            keyboard.inline_keyboard.insert(1, [button("➕ Добавить замер", f"measurement_add:{entry['id']}")])
    return keyboard


async def shop_button(bot):
    try: value=await bot.get_chat_menu_button()
    except Exception: value=None
    url=getattr(getattr(value,"web_app",None),"url",None) or config.env("TELEGRAM_SHOP_WEBAPP_URL","")
    if not url.startswith("https://"): raise BridgeError("WebApp магазина пока не настроен")
    return InlineKeyboardButton(text="🛒 Открыть магазин",web_app=WebAppInfo(url=url))


class MentorNavigationMiddleware(BaseMiddleware):
    async def __call__(self,handler,event,data):
        from .mentor_onboarding import pause
        from .mentor_panel import remember_message
        if isinstance(event, Message) and data.get("state"):
            await remember_message(data["state"], event)
        callback=getattr(event,"data",None) or ""
        message=getattr(event,"text",None) or ""
        command=message.split(maxsplit=1)[0].split("@")[0] if message else ""
        if callback in {"user:main_menu","user:main_menuu","user:ai:start","user:ai:free","user:ai:premium"} or command=="/start":
            pause(event.from_user.id)
            if mentor_enabled(event.from_user.id) and configured():
                try:
                    await api("/workspace/workout/discard-empty", {"telegram_user_id": event.from_user.id})
                except BridgeError:
                    log.warning("Could not discard empty mentor workout on exit")
            set_mentor_enabled(event.from_user.id,False)
            clear_opening_question(event.from_user.id,opening_question(event.from_user.id))
            state=data.get("state")
            if state: await state.clear()
        return await handler(event,data)


def fmt(value):
    return f"{float(value):,.2f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",") if value is not None else "не указан"


async def enter(message,user_id,state,*,onboarding=True):
    if not configured(): return await message.answer("Наставник пока недоступен. Попробуйте позже.")
    from .mentor_access import check_mentor_phone
    try:
        if onboarding and await check_mentor_phone(message, user_id, state):
            return
    except WebappBotApiError:
        return await message.answer("Сейчас не удалось проверить доступ. Попробуйте открыть наставника ещё раз через минуту.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button("Попробовать ещё раз", "open")]]), parse_mode=None)
    from .mentor_panel import MentorPanel, ReplyCards, clear_input
    await clear_input(state);set_mentor_enabled(user_id,True)
    if not isinstance(message, MentorPanel):
        message = ReplyCards(message, state, kind="navigation")
    clear_opening_question(user_id,opening_question(user_id))
    try:
        saved=await api("/dashboard",{"telegram_user_id":user_id});p=saved.get("profile",{})
        from . import mentor_onboarding as setup
        progress = setup.load(user_id)
        if onboarding and progress.get("status") == "active":
            return await setup.resume(message, user_id)
        if (onboarding and setup.needs_profile(saved) and progress.get("status") != "complete"
                and not progress.get("timezone_only")):
            return await setup.offer(message, user_id)
        if (onboarding and not progress.get("timezone_done") and not progress.get("timezone_only")
                and (not progress.get("step") or progress.get("status") == "complete")):
            return await setup.confirm_existing_timezone(message, user_id, saved)
        from .mentor_flows import home_view
        text=home_view(saved)
        question="С чем хотите помочь себе сегодня?" if onboarding else None
        if question:
            text+="\n\n"+question;save_opening_question(user_id,question)
    except BridgeError:
        saved = {}
        text="Наставник ElixirPeptide\n\nПрофиль сейчас не загрузился. Можно продолжить разговор или попробовать открыть меню позже."
    kb = menu(saved.get("workspace", {}).get("sections"))
    from . import mentor_onboarding as setup
    progress = setup.load(user_id)
    if progress.get("status") == "paused" or setup.needs_profile(saved):
        label = "Подтвердить часовой пояс" if progress.get("timezone_only") else "Продолжить настройку профиля"
        kb.inline_keyboard.insert(0, [button(label, "setup_start")])
    await message.answer(text,reply_markup=kb,parse_mode=None)


@router.message(Command("mentor"))
async def mentor_command(message:Message,state:FSMContext):
    await enter(message,message.from_user.id,state)


async def ask(message,uid,text,*,context=None):
    if await show_ai_maintenance(message):
        return
    from .mentor_panel import MentorPanel
    if isinstance(message, MentorPanel):
        message.kind = "form"
    save_opening_question(uid,text+("\nСлужебный контекст: "+context if context else ""))
    await message.answer(text,reply_markup=back_keyboard(),parse_mode=None)


def today_text(data):
    from .mentor_format import day
    t=data.get("totals", {"kcal": 0, "protein": 0, "fat": 0, "carbs": 0})
    target=data.get("workspace", {}).get("target") or {}
    lines=[f"📊 Ваши итоги за сегодня · {day(data.get('date', ''))}", ""]
    for key,label,unit in [("kcal","Калории","ккал"),("protein","Белки","г"),("fat","Жиры","г"),("carbs","Углеводы","г")]:
        value = f"{fmt(t[key])} / {fmt(target[key])} {unit}" if target.get(key) is not None else f"{fmt(t[key])} {unit} (норма не задана)"
        lines.append(f"{label}: ≈ {value}")
    lines += ["", "Учитываются только записанные приёмы пищи. КБЖУ — приблизительная оценка."]
    if not data.get("meals"):
        lines.insert(2, "Сегодня в дневнике ещё нет записанной еды.")
    remaining = data.get("workspace", {}).get("remaining")
    if remaining:
        labels = {"kcal": ("калории", "ккал"), "protein": ("белки", "г"), "fat": ("жиры", "г"), "carbs": ("углеводы", "г")}
        lines.append("\nДо сохранённой нормы: " + "; ".join(f"{labels[k][0]} {fmt(v)} {labels[k][1]}" for k, v in remaining.items()))
    else:
        lines.append("\nЧисловая норма не сохранена. Остаток не рассчитан.")
    from .mentor_insights import daily_insight
    lines.append("\n"+daily_insight(data))
    return "\n".join(lines)


def history_text(data):
    weights=data.get("weights",[])[-10:]
    if not weights:
        current=data.get("profile",{}).get("current_weight_kg")
        return (f"В профиле: {fmt(current)} кг.\n" if current is not None else "")+"Истории измерений пока нет. Запишите вес — начнём отслеживать динамику."
    zone=ZoneInfo(data["settings"]["timezone"])
    lines=["⚖️ Динамика веса",""]
    for w in weights[-10:]:
        date=datetime.fromisoformat(w['occurred_at']).astimezone(zone).strftime('%d.%m %H:%M')
        lines.append(f"{date} — {fmt(w['weight_kg'])} кг")
    if len(weights)>1:
        diff=weights[-1]['weight_kg']-weights[0]['weight_kg']
        lines.append("\nИзменение за показанную историю: " + f"{diff:+g}".replace(".", ",") + " кг")
    else: lines.append("\nДля сравнения нужно ещё одно измерение.")
    return "\n".join(lines)


def profile_text(p):
    from .mentor_format import ACTIVITY
    labels={"goal":"Цель","goal_detail":"Подробности цели","age":"Возраст","sex":"Пол","height_cm":"Рост, см","current_weight_kg":"Вес, кг",
        "target_weight_kg":"Целевой вес, кг","activity":"Активность","preferences":"Предпочтения","restrictions":"Ограничения"}
    values={"weight_loss":"снижение веса","maintain":"поддержание","weight_gain":"набор веса","custom":"своя цель","male":"мужской","female":"женский", **ACTIVITY}
    lines=[f"{label}: {fmt(p[key]) if isinstance(p[key], (int, float)) else values.get(str(p[key]),p[key])}" for key,label in labels.items() if p.get(key) is not None]
    filled = bool(lines)
    if p.get("sex") is None: lines.append("Пол: не указан")
    return "👤 Мои данные и цель\n\n"+("\n".join(lines)[:3400] if filled else "Профиль пока не заполнен.\nПол: не указан")+(
        "\n\nЧто хотите добавить или изменить? Например, текущий вес, цель, привычную активность или ограничения в питании. "
        "Можно рассказать только о том, что изменилось." if filled else
        "\n\nКакого результата вы хотите достичь? Например, снизить вес, набрать его или поддерживать нынешний. "
        "Начнём с цели, остальные детали уточню по ходу разговора.")


async def meal_question(uid):
    from .new_user_helpers import webapp_client, _resolve_last_used, _can_use_professor_mode, LAST_USED_PROFESSOR
    text = QUESTIONS["meal"]
    try:
        user = await webapp_client.get_user("tg_id", uid)
        mode, _ = _resolve_last_used(user)
        if mode == LAST_USED_PROFESSOR and getattr(user, "tg_phone", None) and _can_use_professor_mode(user):
            text += "\n\nМожно прислать фото еды, голосовое или кружочек с рассказом о приёме пищи. "
            text += "Если по фото не видны состав или размер порции, уточню их перед оценкой."
    except Exception:
        log.warning("Could not resolve mentor meal input options")
    return text


async def show_reminders(message,uid):
    from .mentor_flows import reminders_view
    return await reminders_view(message, uid)


async def run_ai_action(query,state,professor_bot,professor_client,expert_client,text,*,instruction_context=None):
    if await show_ai_maintenance(query.message):
        await query.answer()
        return True
    key = (query.from_user.id, query.data)
    if key in _running_ai_callbacks:
        await query.answer("Уже готовлю ответ на этот запрос.")
        return True
    _running_ai_callbacks.add(key)
    try:
        return await _run_ai_action(query, state, professor_bot, professor_client, expert_client, text,
            instruction_context=instruction_context)
    finally:
        _running_ai_callbacks.discard(key)


async def _run_ai_action(query,state,professor_bot,professor_client,expert_client,text,*,instruction_context=None):
    from src.ai.helpers import check_blocked, CHAT_NOT_BANNED_FILTER
    from src.bot.handlers.new_user import handle_single_ai_message
    if not await check_blocked(query) or not await CHAT_NOT_BANNED_FILTER(query): return
    # Same model/phone/quota/usage path as typed messages; only the chosen prompt is synthetic.
    started = time.monotonic()
    status_text = "⏳ Подбираю…" if query.data == "mentor:suggest" else "⏳ Готовлю инструкцию…" if query.data.startswith("mentor:course_instruction:") else "⏳ Готовлю ответ…"
    status = await query.message.answer(status_text, parse_mode=None)
    message=query.message.model_copy(update={"from_user":query.from_user,"text":text,"caption":None,
        "photo":None,"document":None,"video":None,"voice":None,"video_note":None,
        "message_id":status.message_id})
    message.as_(query.bot)
    retry = InlineKeyboardMarkup(inline_keyboard=[[button("Повторить", query.data.removeprefix("mentor:"))], [button("← Меню наставника", "menu")]])
    from src.ai.telegram_mentor import button_action
    task_token = button_action.set(query.data.removeprefix("mentor:"))
    cached = None
    sink = None
    if query.data.startswith("mentor:course_instruction:"):
        from . import mentor_instruction_cache as cache
        course_id = int(query.data.rsplit(":", 1)[-1])
        key = cache.cache_key(text, instruction_context or {})
        cached = cache.load(query.from_user.id, key)
        def sink(response, mode):
            response["instruction_course_id"] = course_id
            cache.store(query.from_user.id, key, response, mode)
    try:
        result = await handle_single_ai_message(message,state,professor_bot,professor_client,expert_client,
            callback_error_owner=True, cached_response=cached, response_sink=sink)
    except Exception:
        log.exception("Mentor AI callback failed | action=%s", query.data.split(":")[1])
        await status.edit_text("Не удалось получить ответ. Попробуйте ещё раз.", parse_mode=None,
            reply_markup=retry)
    else:
        if result is None:
            await status.edit_text("Ответ не получен. Попробуйте ещё раз.", parse_mode=None, reply_markup=retry)
        else:
            try: await status.delete()
            except Exception: log.warning("Mentor progress message could not be removed")
    finally:
        button_action.reset(task_token)
        log.info("Mentor AI callback timing | action=%s | elapsed_ms=%d", query.data.split(":")[1], (time.monotonic()-started)*1000)


@router.callback_query(F.data.startswith("mentor:"))
async def mentor_action(query:CallbackQuery,state:FSMContext,professor_bot=None,professor_client=None,expert_client=None):
    from .mentor_panel import MentorPanel, navigate_page, navigation_mode
    if query.data == "mentor:receipt":
        return await query.answer("Это действие уже выполнено.")
    if query.data.startswith("mentor:page:"):
        return await navigate_page(query, state)
    saved = await state.get_data()
    action = query.data.removeprefix("mentor:")
    owned_confirmation = action.split(":", 1)[0] in {"meal_confirm", "meal_cancel", "record", "input_save"}
    if not owned_confirmation and navigation_mode(query.message, saved, action=action) == "already_open":
        return await query.answer("Этот раздел уже открыт ниже в переписке.")
    panel = MentorPanel(query.message, state, saved_card=saved.get("mentor_panel", {}),
        cards=saved.get("mentor_cards", []), action=query.data.removeprefix("mentor:"))
    try:
        await perform_action(query, state, panel, professor_bot, professor_client, expert_client)
    except (BridgeError, WebappBotApiError):
        log.warning("Mentor navigation service unavailable | action=%s", action.split(":", 1)[0])
        await panel.answer("Сейчас не удалось загрузить этот шаг. Ваши записи сохранились; попробуйте ещё раз.", reply_markup=back_keyboard())
    finally:
        await panel.flush()


async def perform_action(query,state,message,professor_bot=None,professor_client=None,expert_client=None):
    uid=query.from_user.id;action=query.data.removeprefix("mentor:")
    await query.answer()
    if action.split(":", 1)[0] not in {"food_lookup", "estimate_record", "estimate_cancel"}:
        await state.update_data(mentor_food_lookup=False)
    from . import mentor_onboarding as setup
    if action.startswith("setup:"):
        try:
            return await setup.callback(query, state, message)
        except BridgeError as error:
            return await message.answer(str(error), parse_mode=None)
    if action == "setup_start":
        from .mentor_access import check_mentor_phone
        if await check_mentor_phone(message, uid, state, query.from_user.full_name):
            return
        from .mentor_panel import clear_input
        await clear_input(state)
        set_mentor_enabled(uid, True)
        clear_opening_question(uid, opening_question(uid))
        return await setup.resume(message, uid)
    if action not in {"open", "start"}:
        setup.pause(uid)
    # Navigation invalidates in-flight extraction; only its own review buttons keep a pending write.
    await state.update_data(form_token=secrets.token_hex(8),
        **({} if action.startswith(("input_save:", "input_edit:")) else {"pending_input": None}))
    if action=="leave":
        from src.bot.keyboards import user_keyboards
        from src.bot.texts import user_texts
        await api("/workspace/workout/discard-empty", {"telegram_user_id": uid})
        set_mentor_enabled(uid,False);await state.clear()
        clear_opening_question(uid,opening_question(uid))
        return await message.answer(user_texts.greetings.replace('full_name', query.from_user.full_name),reply_markup=user_keyboards.main_menu)
    if action in {"open","menu","start"}:
        await api("/workspace/workout/discard-empty", {"telegram_user_id": uid})
        return await enter(message,uid,state,onboarding=action!="menu" or not mentor_enabled(uid))
    if not mentor_enabled(uid):
        return await message.answer("Откройте наставника, чтобы продолжить.",reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button("🌿 Наставник ElixirPeptide","open")]]))
    await state.set_state(None);clear_opening_question(uid,opening_question(uid))
    try:
        from .mentor_flows import dispatch
        if action == "target_auto":
            saved = await api("/dashboard", {"telegram_user_id": uid})
            if setup.needs_profile(saved):
                return await setup.resume(message, uid)
        if await dispatch(query, state, action, professor_bot, professor_client, expert_client, panel=message): return
        if action in SECTIONS:
            saved = await api("/dashboard", {"telegram_user_id": uid}) if action == "ask" else {}
            return await message.answer(SECTIONS[action][0],reply_markup=section_keyboard(action, saved.get("profile")),parse_mode=None)
        if action=="meal" or action.startswith("meal:"):
            return await ask(message,uid,await meal_question(uid))
        if action=="weight":
            from .mentor_flows import form
            return await form(message, state, "weight", QUESTIONS["weight"])
        if action=="question": return await ask(message,uid,QUESTIONS["question"])
        if action in {"nutrition","history","data"}:
            data=await api("/dashboard",{"telegram_user_id":uid})
            if action == "data":
                return await setup.review(message, uid, data=data)
            section={"nutrition":"food","history":"progress","data":"profile"}[action]
            text={"nutrition":today_text,"history":history_text,"data":lambda d:profile_text(d['profile'])}[action](data)
            if action=="data": save_opening_question(uid,text)
            kb=section_keyboard(section)
            if action == "data":
                kb.inline_keyboard.insert(0, [button("Мужской", "sex:male"), button("Женский", "sex:female")])
            if action=="nutrition":
                from .mentor_flows import keyboard
                kb=keyboard([("🍽 Что поесть?","suggest")],[("📋 Все приёмы пищи","meals:0")],[("📷 Добавить еду","meal")])
            return await message.answer(text,reply_markup=kb,parse_mode=None)
        if action in {"daily_plan","suggest"}:
            text={"daily_plan":"Составь мой короткий практический план на сегодня по сохранённому профилю и дневнику. Используй имеющиеся данные, не начинай анкету заново.",
                  "suggest":"Что мне поесть сегодня с учётом моего профиля, ограничений и записанной еды? Предложи несколько простых вариантов, не записывая их в дневник."}[action]
            return await run_ai_action(query,state,professor_bot,professor_client,expert_client,text)
        if action.startswith(("meal_confirm:","meal_cancel:")):
            kind,value=action.split(":",1)
            result=await api("/journal/action",{"telegram_user_id":uid,"entry_id":int(value),"action":"confirm" if kind=="meal_confirm" else "cancel"})
            await state.update_data(pending_reviews=[e for e in (await state.get_data()).get("pending_reviews", []) if e["id"] != int(value)])
            text="Добавлено в дневник. Итоги за сегодня обновлены." if result['entry']['status']=='confirmed' else "Оценка не записана в дневник."
            if result['entry']['status']=='confirmed':
                entry=result['entry']
                text=f"Записано в дневник: {entry['name']}\n≈ {fmt(entry['kcal'])} ккал\nБелки: {fmt(entry['protein'])} г\nЖиры: {fmt(entry['fat'])} г\nУглеводы: {fmt(entry['carbs'])} г"
                try:
                    saved=await api("/dashboard", {"telegram_user_id":uid})
                except BridgeError:
                    log.warning("Meal saved; remaining nutrition could not be loaded")
                    saved={}
                remaining=saved.get("workspace", {}).get("remaining") or {}
                if remaining:
                    text+="\n\nОсталось: "+"; ".join(f"{fmt(remaining[k])} {unit}" for k,unit in [("kcal","ккал"),("protein","г белка")] if k in remaining)
            from .mentor_flows import keyboard
            return await message.complete(text,reply_markup=keyboard(
                [("Добавить еду", "meal")], [("Итоги за сегодня", "nutrition")]) ,replace=True)
        if action=="reminders": return await show_reminders(message,uid)
        if action.startswith("remind:"):
            value=action.removeprefix("remind:")
            settings=(await api("/dashboard",{"telegram_user_id":uid}))['settings']
            await api("/reminder/settings",{"telegram_user_id":uid,"timezone":settings['timezone'],"daily_time":None if value=='off' else value})
            return await show_reminders(message,uid)
        if action=="timezone":
            from .mentor_flows import form
            return await form(message, state, "timezone", QUESTIONS["timezone"])
        await message.answer("Эта старая кнопка больше не используется. Выберите действие в меню.",reply_markup=menu())
    except (BridgeError,ValueError) as error:
        text=str(error) if isinstance(error,BridgeError) else "Не удалось обработать действие. Откройте меню и попробуйте снова."
        await message.answer(text,reply_markup=back_keyboard(),parse_mode=None)


@router.message(lambda message: not (message.text or "").startswith("/") and not message.contact
                and mentor_onboarding.active(message.from_user.id))
@with_action()
async def onboarding_input(message: Message, state: FSMContext, professor_client=None, professor_bot=None, expert_client=None):
    from .mentor_onboarding import receive
    await receive(message, state, professor_client, professor_bot, expert_client)


@router.message(WeightInput.value)
async def save_weight(message: Message, state: FSMContext, professor_client=None, professor_bot=None, expert_client=None):
    from .mentor_flows import receive
    await state.update_data(form_kind="weight", form_prompt=QUESTIONS["weight"])
    await receive(message, state, professor_client, professor_bot, expert_client)


@router.message(SettingsInput.timezone)
async def timezone_input(message:Message,state:FSMContext,professor_client=None,professor_bot=None,expert_client=None):
    await save_timezone(message, state, professor_client, professor_bot, expert_client)


async def save_timezone(message,state,professor_client=None,professor_bot=None,expert_client=None):
    from .mentor_flows import receive
    await state.update_data(form_kind="timezone", form_prompt=QUESTIONS["timezone"])
    await receive(message, state, professor_client, professor_bot, expert_client)


async def reminder_loop(bot):
    while True:
        try:
            if configured():
                result=await api("/reminder/due",{})
                for item in result.get("items",[]):
                    receipt = {k: item[k] for k in ("telegram_user_id", "delivery_id", "token")}
                    try:
                        if not (await api("/reminder/check", {**receipt, "outcome": "sent"})).get("deliver"):
                            continue
                        if not reminder_was_delivered(item['telegram_user_id'], item['delivery_id']):
                            await send_reminder(bot, item)
                            remember_delivery(item['telegram_user_id'], item['delivery_id'])
                        await api("/reminder/ack", {**receipt, "outcome": "sent"})
                        forget_delivery(item['telegram_user_id'], item['delivery_id'])
                    except TelegramForbiddenError:
                        await api("/reminder/ack", {**receipt, "outcome": "blocked"})
                    except Exception:
                        log.warning("Mentor reminder delivery failed")
                        try: await api("/reminder/ack", {**receipt, "outcome": "retry"})
                        except Exception: log.warning("Mentor reminder retry ACK failed; lease will expire")
        except Exception:
            log.warning("Mentor reminder poll failed")
        await asyncio.sleep(60)


async def send_reminder(bot, item):
    from aiogram.types import BufferedInputFile
    from .mentor_flows import fmt as number, weight_chart_png
    markup=InlineKeyboardMarkup(inline_keyboard=[[button("Открыть наставника", "open")]])
    text=item['text']
    image=None
    if item['kind'] in {"evening", "weekly"}:
        saved=await api("/dashboard", {"telegram_user_id": item['telegram_user_id']})
        if saved.get("settings", {}).get("reminders", {}).get("detailed_reports"):
            if item['kind']=="evening":
                text=today_text(saved)
            else:
                from .mentor_flows import weekly_view
                text=weekly_view(saved)
                image=await asyncio.to_thread(weight_chart_png, saved)
    if image is not None:
        short = len(text.encode("utf-16-le")) // 2 <= 1000
        await bot.send_photo(item['telegram_user_id'], BufferedInputFile(image, filename="weekly-weight.png"), caption=text if short else "Динамика сохранённых измерений веса.", parse_mode=None, protect_content=True, reply_markup=markup if short else None)
        if not short:
            for start in range(0, len(text), 2000):
                await bot.send_message(item['telegram_user_id'], text[start:start+2000], parse_mode=None, protect_content=True, reply_markup=markup if start+2000 >= len(text) else None)
    else:
        await bot.send_message(item['telegram_user_id'], text, parse_mode=None, protect_content=True, reply_markup=markup)


from .mentor_flows import router as flows_router
router.include_router(flows_router)
