import logging
import re

logger = logging.getLogger()


def retrieve_pack_size_g(pack_size: str) -> float:
    """
    Converts a string to a float pack size

    Examples:
        retrieve_pack_size_g("15") = 15.0
        retrieve_pack_size_g("18g") = 18.0
        retrieve_pack_size_g("6 x 23g") = 23.0
        retrieve_pack_size_g("1.1kg") = 1100.0
    """

    # Remove spaces and lowercase
    pack_size = re.sub(r"\s+", "", pack_size.lower())

    # Try returning simply as a float
    try:
        return float(pack_size)
    except Exception:
        pass

    # Extract values where there are other values
    if matches := re.findall(r"\d+[\.\d]*k{0,1}m{0,1}g{0,1}$", pack_size):
        try:
            pack_size = matches[-1]
            digits = float(re.sub(r"[^\d\.]+", "", pack_size))
            if pack_size.endswith("kg"):
                return digits * 1000
            elif pack_size.endswith("mg"):
                return digits / 1000
            else:
                # Assume g as default measure
                return digits
        except Exception:
            # Could not extract
            return -1

    # Didn't fit the pattern
    return -1


def parse_number(value: str) -> float | None:
    """'15g' -> 15.0, '<0.01g' -> 0.01 (the stated bound is used), '' -> None"""
    m = re.search(r"\d+(?:\.\d+)?", value)
    return float(m.group()) if m else None


def format_number(value: float) -> str:
    """15.0 -> '15', 7.5 -> '7.5'"""
    return f"{value:g}"


# Different spellings of the same allergen, so filters don't show duplicates
ALLERGEN_ALIASES = {
    "oat": "oats",
    "nut": "nuts",
    "egg white": "egg",
    "egg whites": "egg",
}


def normalise_allergen(text: str) -> str:
    """
    '(Milk)' -> 'milk', 'Egg whites' -> 'egg', 'Oat' -> 'oats'.
    Brackets, asterisks and other punctuation are dropped and the case lowered.
    """
    text = re.sub(r"[^\w\s-]", "", text.lower())
    text = re.sub(r"\s+", " ", text).strip()
    return ALLERGEN_ALIASES.get(text, text)
