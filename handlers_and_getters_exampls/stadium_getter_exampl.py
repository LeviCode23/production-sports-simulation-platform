# tgbot/dialogs/stadium/stadium_getter.py
#
# Data providers (getters) for the Stadium dialog.
# Each getter is bound to a Window and supplies the template variables
# (texts, images, leaderboard data) that the UI layer renders.
#
# NOTE: Redis key names replaced with placeholders for confidentiality.

import json
from datetime import timedelta

from aiogram_dialog import DialogManager
from aiogram.enums import ContentType
from aiogram_dialog.api.entities import MediaAttachment, MediaId

from infrastructure.database.repo.requests import RequestsRepo
from infrastructure.database.models import WorldLeague
import tgbot.dialogs.user_squad.user_squad_getter as user_squad_getter
from tgbot.common import FORMATIONS_and_TRAINING_PLANS as fat
from photos.file_ids import FILE_IDs
from tgbot.middlewares.languages.translations_parts.stadium_texts import STADIUM_TEXTS
from tgbot.dialogs.stadium.league_rewards import get_reward_by_rank

import logging
logger = logging.getLogger(__name__)


def _t(dm: DialogManager, key: str) -> str:
    """Resolve a translation key using the user's language from dialog context."""
    lang = dm.middleware_data.get("language") or (dm.start_data or {}).get("language") or "ru"
    return STADIUM_TEXTS.get(lang, STADIUM_TEXTS["ru"]).get(key, key)


# Redis keys (placeholders — real keys redacted)
LEADERBOARD_CACHE_KEY = "lb:cache:top"
LEADERBOARD_ZSET_KEY = "lb:zset:main"


# ──────────────────────────────────────────────────
# Stadium main screen
# ──────────────────────────────────────────────────

async def stadium_main_photo(**kwargs):
    """Provide the main stadium menu image and button labels."""
    dialog_manager: DialogManager = kwargs.get("dialog_manager")
    image = MediaAttachment(
        ContentType.PHOTO,
        file_id=MediaId(FILE_IDs["stadium_menu"])
    )
    return {
        "photo": image,
        "stadium_intro": _t(dialog_manager, "stadium_intro"),
        "btn_play_match": _t(dialog_manager, "btn_play_match"),
        "btn_invite_to_match": _t(dialog_manager, "btn_invite_to_match"),
        "btn_check_squad": _t(dialog_manager, "btn_check_squad"),
        "btn_league_points": _t(dialog_manager, "btn_league_points"),
        "link_how_to_play": _t(dialog_manager, "link_how_to_play"),
    }


# ──────────────────────────────────────────────────
# Pre-match warning screen
# ──────────────────────────────────────────────────

async def warning_about_incomplete_squad(dialog_manager: DialogManager, **kwargs):
    """
    Build the warning message when the squad has issues
    (incomplete lineup, low stamina, low mood).

    Supports two formats:
      - Legacy: only incomplete squad (flat dialog_data fields)
      - Current: structured `problems` dict with all issue types
    """
    image = MediaAttachment(
        ContentType.PHOTO,
        file_id=MediaId(FILE_IDs["stadium_squad_check"])
    )

    problems = dialog_manager.dialog_data.get("problems")

    # Legacy path — only incomplete squad was tracked
    if not problems:
        empty_positions_number = dialog_manager.dialog_data.get("empty_positions_number", 11)
        not_empty_positions_number = 11 - empty_positions_number
        return {
            "photo": image,
            "warning_text": _t(dialog_manager, "warning_tpl").format(not_empty=not_empty_positions_number),
            "btn_play_anyway": _t(dialog_manager, "btn_play_anyway"),
            "btn_training_or_squad": _t(dialog_manager, "btn_training_or_squad"),
            "btn_back": _t(dialog_manager, "btn_back"),
        }

    # Current path — structured problem report
    empty_positions_number = problems.get("empty_positions_number", 0)
    not_empty_positions_number = max(0, 11 - empty_positions_number)
    stamina = problems.get("stamina", 0)
    mood = problems.get("mood", 0)

    lines = [_t(dialog_manager, "warning_multi_title")]

    if problems.get("incomplete"):
        lines.append(_t(dialog_manager, "problem_incomplete_tpl").format(
            not_empty=not_empty_positions_number
        ))
    if problems.get("low_stamina"):
        lines.append(_t(dialog_manager, "problem_stamina_tpl").format(value=stamina))
    if problems.get("low_mood"):
        lines.append(_t(dialog_manager, "problem_mood_tpl").format(value=mood))

    return {
        "photo": image,
        "warning_text": "\n".join(lines),
        "btn_play_anyway": _t(dialog_manager, "btn_play_anyway"),
        "btn_training_or_squad": _t(dialog_manager, "btn_training_or_squad"),
        "btn_back": _t(dialog_manager, "btn_back"),
    }


# ──────────────────────────────────────────────────
# Matchmaking search screen
# ──────────────────────────────────────────────────

async def searching_opponent_getter(dialog_manager: DialogManager, **kwargs):
    """Provide the 'searching for opponent' text."""
    return {"searching_text": _t(dialog_manager, "searching_text")}


# ──────────────────────────────────────────────────
# Squad check screen
# ──────────────────────────────────────────────────

async def check_squad(dialog_manager: DialogManager, **kwargs):
    """
    Load the user's full squad and render it alongside
    formation, tactic, stamina, mood and rating info.
    Reuses the user_squad_getter to build the card list.
    """
    repo: RequestsRepo = dialog_manager.middleware_data["repo"]
    language = dialog_manager.middleware_data.get("language", "ru")

    user_squad = await repo.user_squad.get_user_squad(dialog_manager.event.from_user.id)
    formation = user_squad.get("formation")
    rating = user_squad.get("rating")
    stamina = user_squad.get("stamina")
    mood = user_squad.get("mood")
    tactic = user_squad.get("tactic")

    # Delegate card list rendering to the shared user_squad_getter
    dialog_manager.dialog_data["all_cards"] = True
    output = await user_squad_getter.user_squad_getter(dialog_manager)

    # Localized tactic and formation labels
    formatted_tactic = fat.get_tactic_button_label(tactic, language)
    formation_dict = fat.FORMATION_DATA.get(formation)
    formatted_formation = formation_dict["button_label"] if formation_dict else formation

    squad_info_text = _t(dialog_manager, "squad_info_tpl").format(
        rating=rating, mood=mood, stamina=stamina,
        tactic=formatted_tactic, formation=formatted_formation
    )

    image = MediaAttachment(
        ContentType.PHOTO,
        file_id=MediaId(FILE_IDs["stadium_squad_check"])
    )

    return {
        "photo": image,
        "cards_list_text": output["cards_list_text"],
        "squad_info_text": squad_info_text,
        "btn_play_match": _t(dialog_manager, "btn_play_match"),
        "btn_training_or_squad": _t(dialog_manager, "btn_training_or_squad"),
        "btn_back": _t(dialog_manager, "btn_back"),
    }


# ──────────────────────────────────────────────────
# Leaderboard getters (points / goals / clean sheets)
# ──────────────────────────────────────────────────

async def league_points_results(dialog_manager: DialogManager, **kwargs):
    """Fetch and format the top-10 leaderboard ranked by points."""
    repo: RequestsRepo = dialog_manager.middleware_data["repo"]
    user_id = dialog_manager.event.from_user.id

    top10 = await repo.world_league.get_cached_top10_points()
    if not top10:
        return _empty_leaderboard_response(dialog_manager, category="points")

    lines = [_t(dialog_manager, "top_points_title")]
    for i, entry in enumerate(top10, 1):
        lines.append(f"{i}. 🏟 {entry['club_name']} - {entry['score']} 🎖")
        lines.append(f"👤: {entry['username']}")

    user_rank = await repo.world_league.get_points_rank(user_id)

    return {
        "text": "\n".join(lines),
        "user_rank": user_rank,
        "your_league_place": _t(dialog_manager, "your_league_place_tpl").format(rank=user_rank),
        "top_updated_hint": _t(dialog_manager, "top_updated_hint"),
        "btn_rewards": _t(dialog_manager, "btn_rewards"),
        "btn_top_goals": _t(dialog_manager, "btn_top_goals"),
        "btn_top_cleansheets": _t(dialog_manager, "btn_top_cleansheets"),
        "btn_back": _t(dialog_manager, "btn_back"),
    }


async def league_goals_results(dialog_manager: DialogManager, **kwargs):
    """Fetch and format the top-10 leaderboard ranked by goals scored."""
    repo: RequestsRepo = dialog_manager.middleware_data["repo"]
    user_id = dialog_manager.event.from_user.id

    top10 = await repo.world_league.get_cached_top10_goals()
    if not top10:
        return _empty_leaderboard_response(dialog_manager, category="goals")

    lines = [_t(dialog_manager, "top_goals_title")]
    for i, entry in enumerate(top10, 1):
        lines.append(f"{i}. 🏟 {entry['club_name']} - {entry['score']} ⚽")
        lines.append(f"👤: {entry['username']}")

    user_rank = await repo.world_league.get_goals_rank(user_id)

    return {
        "text": "\n".join(lines),
        "user_rank": user_rank,
        "your_goals_place": _t(dialog_manager, "your_goals_place_tpl").format(rank=user_rank),
        "top_updated_hint": _t(dialog_manager, "top_updated_hint"),
        "btn_rewards": _t(dialog_manager, "btn_rewards"),
        "btn_top_points": _t(dialog_manager, "btn_top_points"),
        "btn_top_cleansheets": _t(dialog_manager, "btn_top_cleansheets"),
        "btn_back": _t(dialog_manager, "btn_back"),
    }


async def league_clean_sheets_results(dialog_manager: DialogManager, **kwargs):
    """Fetch and format the top-10 leaderboard ranked by clean sheets."""
    repo: RequestsRepo = dialog_manager.middleware_data["repo"]
    user_id = dialog_manager.event.from_user.id

    top10 = await repo.world_league.get_cached_top10_cleansheets()
    if not top10:
        return _empty_leaderboard_response(dialog_manager, category="cleansheets")

    lines = [_t(dialog_manager, "top_cleansheets_title")]
    for i, entry in enumerate(top10, 1):
        lines.append(f"{i}. 🏟 {entry['club_name']} - {entry['score']} 🛡️")
        lines.append(f"👤: {entry['username']}")

    user_rank = await repo.world_league.get_clean_sheets_rank(user_id)

    return {
        "text": "\n".join(lines),
        "user_rank": user_rank,
        "your_cleansheets_place": _t(dialog_manager, "your_cleansheets_place_tpl").format(rank=user_rank),
        "top_updated_hint": _t(dialog_manager, "top_updated_hint"),
        "btn_rewards": _t(dialog_manager, "btn_rewards"),
        "btn_top_goals": _t(dialog_manager, "btn_top_goals"),
        "btn_top_points": _t(dialog_manager, "btn_top_points"),
        "btn_back": _t(dialog_manager, "btn_back"),
    }


def _empty_leaderboard_response(dialog_manager: DialogManager, category: str) -> dict:
    """
    Build a fallback response when leaderboard data is not yet available.
    Used by all three leaderboard getters to avoid duplicating the empty-state logic.
    """
    prefix_map = {
        "points": ("top_points_not_ready", "your_league_place_tpl"),
        "goals": ("top_goals_unavailable", "your_goals_place_tpl"),
        "cleansheets": ("top_cleansheets_unavailable", "your_cleansheets_place_tpl"),
    }
    text_key, place_key = prefix_map.get(category, prefix_map["points"])

    return {
        "text": _t(dialog_manager, text_key),
        "user_rank": "—",
        place_key.replace("_tpl", ""): _t(dialog_manager, place_key).format(rank="—"),
        "top_updated_hint": _t(dialog_manager, "top_updated_hint"),
        "btn_rewards": _t(dialog_manager, "btn_rewards"),
        "btn_top_goals": _t(dialog_manager, "btn_top_goals"),
        "btn_top_points": _t(dialog_manager, "btn_top_points"),
        "btn_top_cleansheets": _t(dialog_manager, "btn_top_cleansheets"),
        "btn_back": _t(dialog_manager, "btn_back"),
    }


# ──────────────────────────────────────────────────
# League rewards screen
# ──────────────────────────────────────────────────

async def league_rewards(dialog_manager: DialogManager, **kwargs):
    """
    Show the rewards table and the user's projected reward
    based on their current rank in the points leaderboard.
    """
    repo: RequestsRepo = dialog_manager.middleware_data["repo"]
    user_id = dialog_manager.event.from_user.id

    lang = dialog_manager.middleware_data.get("language") \
        or (dialog_manager.start_data or {}).get("language") or "ru"

    rank = await repo.world_league.get_points_rank(user_id)
    try:
        rank_int = int(rank)
    except Exception:
        rank_int = 0

    reward = get_reward_by_rank(rank_int) if rank_int > 0 else 0
    # Locale-aware number formatting
    reward_str = f"{reward:,}" if lang == "en" else f"{reward:,}".replace(",", " ")

    return {
        "rewards_title": _t(dialog_manager, "rewards_title"),
        "rewards_table": _t(dialog_manager, "rewards_table"),
        "your_reward": _t(dialog_manager, "your_reward_tpl").format(
            rank=(rank if rank_int > 0 else "—"), reward=reward_str + " 💵"
        ),
        "rewards_payout_hint": _t(dialog_manager, "rewards_payout_hint"),
        "btn_back": _t(dialog_manager, "btn_back"),
    }
