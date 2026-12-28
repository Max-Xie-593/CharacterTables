import json
from datetime import datetime
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Optional

import cutlet
import pandas as pd
from ambr.enums import SpecialStat
from loguru import logger
from tqdm import tqdm

from models.general.constants import NONE_TEXT
from models.general.enums import CharacterTableColumnNames
from models.general.pandas_utils import extract_birthday, normalize_json
from .enums import GIColumnNames
from .constants import (
    GI_SPECIAL_ENUMS_COLUMNS,
    GI_COLUMNS,
    GI_STATS_COLUMNS,
    GI_BIRTHDAY_COLUMNS,
)

_VA_MAPPINGS_PATH = Path(__file__).with_name("va_mappings.json")
_VA_PLACEHOLDERS = {"——", "-"}

def convert_special_enums(dataFrame: pd.DataFrame) -> None:
    """function to extract special stats of GI characters

    Args:
        dataFrame (pd.DataFrame): DataFrame Object containing GI character information
    """
    for col_name, special_enum in GI_SPECIAL_ENUMS_COLUMNS.items():
        dataFrame[col_name] = dataFrame[col_name].apply(lambda x: special_enum(x).name)

def convert_release_time(dataFrame: pd.DataFrame) -> None:
    """function to convert the release date of GI characters to a ISO-formatted date. 

    Args:
        dataFrame (pd.DataFrame): DataFrame Object containing GI character information
    """
    dataFrame[
        GIColumnNames.RELEASEDATE
    ] = dataFrame[
        GIColumnNames.RELEASEDATE
    ].apply(
        lambda x: datetime.fromisoformat(x).date()
    )

def _load_va_mappings() -> dict[str, str]:
    """Load the curated raw-JP-to-English voice actor mapping table."""
    if not _VA_MAPPINGS_PATH.is_file():
        return {}
    with _VA_MAPPINGS_PATH.open("r", encoding="utf-8") as file:
        return json.load(file)


def _save_va_mappings(va_mappings: Mapping[str, str]) -> None:
    """Persist the updated raw-JP-to-English voice actor mapping table."""
    with _VA_MAPPINGS_PATH.open("w", encoding="utf-8") as file:
        json.dump(va_mappings, file, ensure_ascii=False, indent=4)
        file.write("\n")


def _romanize_single_va(name: str, katsu: cutlet.Cutlet) -> str:
    """Romanize a single VA name via cutlet, swapping 2-word names to Given Family order."""
    if not name or name in _VA_PLACEHOLDERS:
        return NONE_TEXT
    if name.isascii():
        return name

    romaji = katsu.romaji(name).strip()
    tokens = romaji.split()
    if len(tokens) == 2:
        return f"{tokens[1]} {tokens[0]}"
    return romaji or name


def _romanize_unseen_va(name: str, katsu: cutlet.Cutlet) -> str:
    """Romanize an unmapped JP VA string offline, handling placeholders and '&'-joined pairs."""
    stripped = name.strip()
    if not stripped or stripped in _VA_PLACEHOLDERS:
        return NONE_TEXT

    parts = [part.strip() for part in stripped.split("&") if part.strip()]
    if not parts:
        return NONE_TEXT
    return " & ".join(_romanize_single_va(part, katsu) for part in parts)


def convert_jp_va(dataFrame: pd.DataFrame) -> None:
    """Convert GI Japanese voice actor names to English offline via curated lookup and cutlet fallback.

    Args:
        dataFrame (pd.DataFrame): DataFrame Object containing GI character information
    """
    jp_names = dataFrame[GIColumnNames.CHARACTER_VOICE].str[2].apply(
        lambda x: x[GIColumnNames.VOICE_ACTOR] if isinstance(x, dict) else None
    )

    va_mappings = _load_va_mappings()
    unique_names = [
        str(name).strip()
        for name in jp_names.dropna().unique()
        if str(name).strip()
    ]

    logger.remove()
    logger.add(
        lambda msg: tqdm.write(msg, end=""),
        colorize=True,
        level="WARNING"
    )

    resolved: dict[str, str] = {}
    katsu: Optional[cutlet.Cutlet] = None
    mappings_updated = False

    for name_str in tqdm(unique_names, desc="Resolving VA Names", unit="name"):
        if name_str in va_mappings:
            resolved[name_str] = va_mappings[name_str]
            continue

        if katsu is None:
            katsu = cutlet.Cutlet()
            katsu.use_foreign_spelling = False

        romanized = _romanize_unseen_va(name_str, katsu)
        logger.warning(f"[cutlet fallback] Unmapped JP VA '{name_str}' -> '{romanized}'\n")
        resolved[name_str] = romanized
        va_mappings[name_str] = romanized
        mappings_updated = True

    if mappings_updated:
        _save_va_mappings(va_mappings)

    dataFrame[GIColumnNames.JP_VA] = jp_names.apply(
        lambda x: resolved[str(x).strip()] if pd.notna(x) and str(x).strip() else x
    )

def extract_max_hp_atk_def(dataFrame: pd.DataFrame, curve_data: Mapping) -> None:
    """function to extract the max stats of GI characters

    Args:
        dataFrame (pd.DataFrame): DataFrame Object containing GI character information
        curve_data (Mapping): growth curve data of GI characters
    """
    def calculate_upgrade_stat_values(
        base_stats: pd.Series,
        promotion_stats: pd.Series,
        curve_data: Mapping[str, Mapping[str, Mapping[str, float]]],
        level: int,
        ascended: bool,
    ) -> Mapping[str, float]:
        """helper function to calculate the max stats of GI characters. Copied from ambr-py due to incompatible typing.

        Args:
            base_stats (pd.Series): column data of GI character's stats at level 1
            promotion_stats (pd.Series): column data of GI character's stat gains on ascension
            curve_data (Mapping[str, Mapping[str, Mapping[str, float]]]): growth curve data of GI characters
            level (int): level to ascend to
            ascended (bool): is the character ascended

        Returns:
            Mapping[str, float]: dictionary of calculated character stats for GI
        """
        result: defaultdict[str, float] = defaultdict(float)

        for stat in base_stats:
            if stat[GIColumnNames.BASE_STATS_PROP_TYPE] is None:
                continue
            result[stat[GIColumnNames.BASE_STATS_PROP_TYPE]] = (
                stat[
                    GIColumnNames.BASE_STATS_INIT_VALUE
                    ] * curve_data[
                        str(level)
                    ][
                        GIColumnNames.CURVEINFO
                    ][
                        stat[GIColumnNames.BASE_STATS_GROWTH_TYPE]
                    ]
            )

        for promote in reversed(promotion_stats):
            if promote[GIColumnNames.PROMOTION_ADD_STATS] is None:
                continue
            if (
                level == promote[GIColumnNames.PROMOTION_UNLOCK_MAX_LEVEL] and 
                ascended
            ) or level > promote[GIColumnNames.PROMOTION_UNLOCK_MAX_LEVEL]:
                for stat in promote[GIColumnNames.PROMOTION_ADD_STATS]:
                    if stat[GIColumnNames.PROMOTION_STAT_VALUE] != 0:
                        result[
                            stat[CharacterTableColumnNames.ID]
                        ] += stat[GIColumnNames.PROMOTION_STAT_VALUE]
                        if stat[CharacterTableColumnNames.ID] in {
                            SpecialStat.CRITI_DMG, 
                            SpecialStat.CRIT_RATE
                        }:
                            result[stat[CharacterTableColumnNames.ID]] += 0.5
                break

        return result
    
    def extract_max_stats(dataFrame: pd.DataFrame, curve_data: Mapping) -> pd.DataFrame:
        """helper function to extract max stats of GI characters

        Args:
            dataFrame (pd.DataFrame): DataFrame Object containing GI characters information
            curve_data (Mapping): growth curve data of GI characters

        Returns:
            pd.DataFrame: characters stats converted into a DataFrame Object
        """
        return normalize_json(
            dataFrame.apply(
                lambda x: calculate_upgrade_stat_values(
                    *x, 
                    curve_data, 
                    90, 
                    True
                ),
                axis=1
            )
        ) 

    dataFrame[
        GI_STATS_COLUMNS["new_cols"]
    ] = extract_max_stats(
        dataFrame[
            GI_STATS_COLUMNS["upgrade_cols"]
        ], 
        curve_data
    )[
        GI_STATS_COLUMNS["stat_cols"]
    ].round(4)

def extract_energy_costs(dataFrame: pd.DataFrame) -> None:
    """function to extract the energy cost of GI character's ultimates

    Args:
        dataFrame (pd.DataFrame): DataFrame Object containing GI character information
    """
    dataFrame[GIColumnNames.ULTIMATECOST] = dataFrame[GIColumnNames.TALENTS].apply(
        lambda x: [
            y["cost"] 
            for y in x 
            if y["cost"] is not None
        ] 
    ).str[-1]

def process_gi_data(dataFrame: pd.DataFrame, curve_data: Optional[Any]) -> pd.DataFrame:
    """helper function that contains GI relevant functions to create the table

    Args:
        dataFrame (pd.DataFrame): DataFrame Object containing ZZZ game data
        curve_data (Optional[Any]): GI character growth curve data

    Returns:
        pd.DataFrame: cleaned up DataFrame Object containing GI game data
    """
    extract_birthday(dataFrame, GI_BIRTHDAY_COLUMNS)
    convert_special_enums(dataFrame)
    convert_release_time(dataFrame)
    convert_jp_va(dataFrame)
    extract_max_hp_atk_def(dataFrame, curve_data)
    extract_energy_costs(dataFrame)
    return pd.DataFrame(dataFrame[GI_COLUMNS])
