# tgbot/dialogs/stadium/stadium.py
#
# Dialog definition for the Stadium screen.
# Handles matchmaking flow, squad check, leaderboard views and rewards.
# Built with aiogram_dialog — each Window maps to a dialog state
# and is wired to a getter (data provider) and click handlers.

import asyncio
from functools import partial

from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram_dialog import Window, Dialog, DialogManager, StartMode
from aiogram_dialog.widgets.kbd import Button, Row, Group, Column, Url
from aiogram_dialog.widgets.text import Const, Format
from aiogram_dialog.widgets.media import DynamicMedia

from tgbot.handlers.matches.matchmaker import push_player_to_queue
from tgbot.handlers.matches.match_cooldown import is_on_match_cooldown, set_match_cooldown
from tgbot.services.func_status import is_play_match_enabled
from tgbot.dialogs.states import Stadium, UserSquad
from infrastructure.database.repo.requests import RequestsRepo
from tgbot.dialogs.stadium import stadium_getter as gt
from tgbot.middlewares.languages.translations_parts.stadium_texts import STADIUM_TEXTS

import logging
logger = logging.getLogger(__name__)

# Squad condition thresholds — if below these values,
# a warning is shown before entering matchmaking
LOW_STAMINA_THRESHOLD = 50
LOW_MOOD_THRESHOLD = 50

# Redis key template for invite cooldown (placeholder, real key redacted)
INVITE_COOLDOWN_KEY = "cd:invite:{player_id}"


def _t(m: DialogManager, key: str) -> str:
    """Resolve a translation key using the user's language from dialog context."""
    lang = (m.start_data or {}).get("language", "ru")
    return STADIUM_TEXTS.get(lang, STADIUM_TEXTS["ru"]).get(key, key)


# ──────────────────────────────────────────────────
# Click handlers
# ──────────────────────────────────────────────────

async def on_play_match(c: CallbackQuery, widget, m: DialogManager, force: bool = False):
    """
    Main matchmaking entry point.

    Validates that the feature is enabled, checks cooldown, then inspects
    the user's squad for completeness and stamina/mood thresholds.
    If any issues are found and `force` is False, redirects to a warning
    screen. Otherwise pushes the player into the matchmaking queue.
    """
    if not is_play_match_enabled():
        await c.answer(_t(m, "matchmaking_disabled"), show_alert=True)
        return

    player_id = c.from_user.id
    repo: RequestsRepo = m.middleware_data["repo"]
    redis = repo.redis.get("ETC")
    language = (m.start_data or {}).get("language", "ru")

    await repo.sponsors.get_or_create_day_sponsor_from_redis(player_id)

    # Check match cooldown
    on_cooldown, time_left = await is_on_match_cooldown(redis, player_id, language)
    if on_cooldown:
        await c.answer(_t(m, "cooldown_next_match_tpl").format(time=time_left), show_alert=True)
        return

    # Validate squad readiness: completeness, stamina, mood
    empty_positions_number = await repo.user_squad.empty_positions_count(player_id)
    user_squad = await repo.user_squad.get_user_squad(player_id)
    stamina = user_squad.get("stamina") or 0
    mood = user_squad.get("mood") or 0

    has_incomplete = empty_positions_number > 3
    has_low_stamina = stamina < LOW_STAMINA_THRESHOLD
    has_low_mood = mood < LOW_MOOD_THRESHOLD

    if (has_incomplete or has_low_stamina or has_low_mood) and not force:
        # Store problem details so the warning screen can display them
        m.dialog_data["problems"] = {
            "incomplete": has_incomplete,
            "low_stamina": has_low_stamina,
            "low_mood": has_low_mood,
            "empty_positions_number": empty_positions_number,
            "stamina": stamina,
            "mood": mood,
            "stamina_threshold": LOW_STAMINA_THRESHOLD,
            "mood_threshold": LOW_MOOD_THRESHOLD,
        }
        await m.switch_to(Stadium.warning_about_incomplete_squad)
        return

    # All checks passed — push player into the matchmaking queue
    ok = await push_player_to_queue(player_id, redis)
    await set_match_cooldown(redis, player_id, False, True)
    if not ok:
        await c.answer(_t(m, "already_in_queue"))
    else:
        await m.switch_to(Stadium.searching_opponent)


async def on_invite_to_match(c: CallbackQuery, widget, m: DialogManager):
    """
    Generate a deep-link invite for a friend match.
    Respects a per-user cooldown to prevent spam.
    """
    bot = m.middleware_data["bot"]
    repo: RequestsRepo = m.middleware_data["repo"]
    redis = repo.redis.get("ETC")
    lang = (m.start_data or {}).get("language", "ru")
    texts = STADIUM_TEXTS.get(lang, STADIUM_TEXTS["ru"])
    player_id = c.from_user.id

    # Check invite cooldown
    key = INVITE_COOLDOWN_KEY.format(player_id=player_id)
    ttl = await redis.ttl(key)
    if ttl > 0:
        hours, remainder = divmod(ttl, 3600)
        minutes, _ = divmod(remainder, 60)
        time_str = f"{hours}h {minutes}m"
        await c.answer(texts["invite_cooldown_tpl"].format(time=time_str), show_alert=True)
        return

    me = await bot.get_me()
    deep_link = f"https://t.me/{me.username}?start=invite-{player_id}"
    invite_text = texts["invite_message_tpl"].format(link=deep_link)

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=texts["btn_share_invite"], switch_inline_query=invite_text)]
    ])
    await c.message.answer(texts["invite_share_hint"], reply_markup=keyboard)
    await c.answer()


# ──────────────────────────────────────────────────
# Navigation handlers
# ──────────────────────────────────────────────────

async def on_check_squad(c: CallbackQuery, widget, m: DialogManager):
    """Navigate to the squad overview screen."""
    await m.switch_to(Stadium.check_squad)


async def on_league_points_results(c: CallbackQuery, widget, m: DialogManager):
    """Navigate to the leaderboard ranked by points."""
    await m.switch_to(Stadium.league_points_results)


async def on_league_goals_results(c: CallbackQuery, widget, m: DialogManager):
    """Navigate to the leaderboard ranked by goals scored."""
    await m.switch_to(Stadium.league_goals_results)


async def on_league_clean_sheets_results(c: CallbackQuery, widget, m: DialogManager):
    """Navigate to the leaderboard ranked by clean sheets."""
    await m.switch_to(Stadium.league_clean_sheets_results)


async def on_back_to_stadium_main(c: CallbackQuery, widget, m: DialogManager):
    """Return to the main stadium screen."""
    await m.switch_to(Stadium.stadium_main)


async def on_training_base(c: CallbackQuery, widget, m: DialogManager):
    """Switch to the training/squad editing dialog."""
    language = (m.start_data or {}).get("language")
    await m.start(
        state=UserSquad.training_base,
        mode=StartMode.RESET_STACK,
        data={"language": language, "from_stadium": True},
    )


async def on_league_rewards(c: CallbackQuery, widget, m: DialogManager):
    """Navigate to the league rewards screen."""
    await m.switch_to(Stadium.league_rewards)


async def on_back_generic(c: CallbackQuery, widget, m: DialogManager):
    """Go back one step in the dialog stack."""
    await m.back()


# ──────────────────────────────────────────────────
# Window definitions (aiogram_dialog)
# ──────────────────────────────────────────────────

# Main stadium menu — play, invite, check squad, view leaderboard
stadium_main_window = Window(
    DynamicMedia("photo"),
    Format("{stadium_intro}"),
    Button(Format("{btn_play_match}"), id="play_match", on_click=partial(on_play_match)),
    Button(Format("{btn_invite_to_match}"), id="invite_to_match", on_click=partial(on_invite_to_match)),
    Button(Format("{btn_check_squad}"), id="check_squad", on_click=partial(on_check_squad)),
    Button(Format("{btn_league_points}"), id="league_points_results", on_click=partial(on_league_points_results)),
    Url(Format("{link_how_to_play}"), url=Const("https://example.com/how-to-play")),

    state=Stadium.stadium_main,
    getter=gt.stadium_main_photo,
)

# Warning screen — shown when squad has issues before match
warning_about_incomplete_squad_window = Window(
    DynamicMedia("photo"),
    Format("{warning_text}"),
    Button(Format("{btn_play_anyway}"), id="play_match_anyway", on_click=partial(on_play_match, force=True)),
    Button(Format("{btn_training_or_squad}"), id="check_squad", on_click=partial(on_training_base)),
    Button(Format("{btn_back}"), id="back_to_stadium_main", on_click=partial(on_back_to_stadium_main)),

    state=Stadium.warning_about_incomplete_squad,
    getter=gt.warning_about_incomplete_squad,
)

# Matchmaking screen — displayed while waiting for an opponent
searching_opponent_window = Window(
    Format("{searching_text}"),
    state=Stadium.searching_opponent,
    getter=gt.searching_opponent_getter,
)

# Squad overview — review squad before playing
check_squad_window = Window(
    DynamicMedia("photo"),
    Format("{squad_info_text}"),
    Format("{cards_list_text}"),
    Button(Format("{btn_play_match}"), id="play_match", on_click=partial(on_play_match)),
    Button(Format("{btn_training_or_squad}"), id="check_squad", on_click=partial(on_training_base)),
    Button(Format("{btn_back}"), id="back_to_stadium_main", on_click=partial(on_back_to_stadium_main)),
    state=Stadium.check_squad,
    getter=gt.check_squad,
)

# Leaderboard views — points, goals, clean sheets
league_points_results_window = Window(
    Format("{text}"),
    Format("\n{your_league_place}"),
    Format("{top_updated_hint}"),
    Button(Format("{btn_rewards}"), id="league_rewards", on_click=partial(on_league_rewards)),
    Button(Format("{btn_top_goals}"), id="attack_league_points_results", on_click=partial(on_league_goals_results)),
    Button(Format("{btn_top_cleansheets}"), id="defense_league_points_results", on_click=partial(on_league_clean_sheets_results)),
    Button(Format("{btn_back}"), id="back_to_stadium_main", on_click=partial(on_back_to_stadium_main)),
    state=Stadium.league_points_results,
    getter=gt.league_points_results,
)

league_goals_results_window = Window(
    Format("{text}"),
    Format("{your_goals_place}"),
    Format("{top_updated_hint}"),
    Button(Format("{btn_rewards}"), id="league_rewards", on_click=partial(on_league_rewards)),
    Button(Format("{btn_top_points}"), id="league_points_results", on_click=partial(on_league_points_results)),
    Button(Format("{btn_top_cleansheets}"), id="defense_league_points_results", on_click=partial(on_league_clean_sheets_results)),
    Button(Format("{btn_back}"), id="back_to_stadium_main", on_click=partial(on_back_to_stadium_main)),
    state=Stadium.league_goals_results,
    getter=gt.league_goals_results,
)

league_clean_sheets_results_window = Window(
    Format("{text}"),
    Format("{your_cleansheets_place}"),
    Format("{top_updated_hint}"),
    Button(Format("{btn_rewards}"), id="league_rewards", on_click=partial(on_league_rewards)),
    Button(Format("{btn_top_goals}"), id="attack_league_points_results", on_click=partial(on_league_goals_results)),
    Button(Format("{btn_top_points}"), id="league_points_results", on_click=partial(on_league_points_results)),
    Button(Format("{btn_back}"), id="back_to_stadium_main", on_click=partial(on_back_to_stadium_main)),
    state=Stadium.league_clean_sheets_results,
    getter=gt.league_clean_sheets_results,
)

# Rewards info screen
league_rewards_window = Window(
    Format("{rewards_title}"),
    Format("{rewards_table}"),
    Format("{your_reward}"),
    Format("{rewards_payout_hint}"),
    Button(Format("{btn_back}"), id="rewards_back", on_click=on_back_generic),
    state=Stadium.league_rewards,
    getter=gt.league_rewards,
)

# Assemble all windows into the Stadium dialog
dialog = Dialog(
    stadium_main_window,
    warning_about_incomplete_squad_window,
    searching_opponent_window,
    check_squad_window,
    league_points_results_window,
    league_goals_results_window,
    league_clean_sheets_results_window,
    league_rewards_window,
)
