"""Brand palette. The hex values come from the brand colour sheet."""

from enum import StrEnum


class Colours(StrEnum):
    """Each hue runs from ``LEVEL_1`` (lightest) to ``LEVEL_4`` (darkest)."""

    BLACK_LEVEL_1 = "#bfbfbf"
    BLACK_LEVEL_2 = "#808080"
    BLACK_LEVEL_3 = "#404040"
    BLACK_LEVEL_4 = "#000000"

    BROWN_LEVEL_1 = "#ecd5b8"
    BROWN_LEVEL_2 = "#d1a672"
    BROWN_LEVEL_3 = "#834622"
    BROWN_LEVEL_4 = "#591f06"

    ORANGE_LEVEL_1 = "#fee3ac"
    ORANGE_LEVEL_2 = "#ffb458"
    ORANGE_LEVEL_3 = "#e37b45"
    ORANGE_LEVEL_4 = "#cc4e01"

    BLUE_LEVEL_1 = "#c5dfef"
    BLUE_LEVEL_2 = "#6ba5d7"
    BLUE_LEVEL_3 = "#0060b1"
    BLUE_LEVEL_4 = "#002d8b"

    YELLOW_LEVEL_1 = "#fefad5"
    YELLOW_LEVEL_2 = "#fef180"
    YELLOW_LEVEL_3 = "#e6cb00"
    YELLOW_LEVEL_4 = "#cca000"

    GREEN_LEVEL_1 = "#ddf8cd"
    GREEN_LEVEL_2 = "#c2e373"
    GREEN_LEVEL_3 = "#80c21d"
    GREEN_LEVEL_4 = "#0a8902"
