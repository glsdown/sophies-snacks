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
    "eggs": "egg",
    "almond": "almonds",
    "hazelnut": "hazelnuts",
    "cashew": "cashews",
    "soy": "soya",
    "peanut": "peanuts",
    "yoghurt": "milk",
    "yogurt": "milk",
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


# Common categories, so products can be compared across brands.
# A brand's own range name maps to a category; where it doesn't (or there is
# no range), keywords in the product name are tried, in order. Otherwise None.
_Y, _P, _M, _B, _PU = (
    "Yoghurts",
    "Pouches",
    "Meals",
    "Breakfast and cereals",
    "Puddings",
)
_S, _BB = "Finger foods and snacks", "Bars and biscuits"

RANGE_CATEGORIES = {
    "Ella's Kitchen": {
        "brekkie": _B, "baby rice": _B, "perfect puds": _PU,
        "marvellous meals": _M, "mini meals": _M, "toddler meals": _M,
        "single veggies": _P, "fruity blends": _P, "veggie blends": _P,
        "single fruits": _P, "smoothie fruits": _P, "fruit + veg blend": _P,
        "finger food": _S, "toddler snacks": _S, "kids snacks": _S,
        "yogurts": _Y,
    },
    "Kiddylicious": {
        "pouches": _P, "wafers": _BB, "cookie squares": _BB,
        "soft biscotti": _BB, "fruity bakes": _BB,
        "veggie straws": _S, "smoothie melts": _S, "munchy sticks": _S,
        "crispy tiddlers": _S, "fruit wriggles": _S, "coconut rolls": _S,
        "rice scoops": _S, "melty buttons": _S, "fruity drops": _S,
        "melty tubes": _S, "rice crunchers": _S,
    },
    "Little Freddie": {
        "home-style meals": _M, "greek style yoghurt": _Y,
        "simply fruit": _P, "full of veg": _P, "omega-3": _P,
    },
    "Organix": {
        "biscuits and savouries": _BB, "oaty bars, flapjacks and bites": _BB,
        "puffs and rice cakes": _S, "fruit snacks": _S,
    },
    "Piccolo": {"pouches": _P, "cooking range": _M},
}
# Whole brands in one category, except for the ranges listed above
BRAND_CATEGORIES = {"Little Yeos": _Y, "The Collective": _Y}
RANGE_OVERRIDES = {("The Collective", "pudstars"): _PU}
# Piccolo fruit and veg purées whose names give no hint of what they are
NAME_OVERRIDES = {
    ("Piccolo", name): _P
    for name in (
        "Piccolo Apple, Banana & Blueberry",
        "Piccolo Sweet Potato, Beetroot, Pear & Apple",
        "Piccolo Carrot, Sweet Potato & Butternut Squash",
        "Piccolo Strawberry Banana & Peach",
        "Piccolo Organic Apple, Banana & Kale 100g",
        "Piccolo Pear, Apple & Spring Greens",
    )
}

NAME_KEYWORDS = [
    (("melties", "crisplets", "puffs", "twirls", "squares", "crispy sticks",
      "fruit sticks", "multigrain balls", "fruit hearts"), _S),
    (("biscotti", "grain bar"), _BB),
    (("yoghurt", "yogurt", "yog*rt"), _Y),
    (("custard",), _PU),
    (("brekkie", "porridge"), _B),
    (("squeezy", "smoothie", "pouch", "blends"), _P),
    (("pasta stars", "chicken dinner", "macaroni", "curry", "paella",
      "beef", "chicken", "casserole", "bowl"), _M),
]


def consolidate_category(
    brand: str | None, range_name: str | None, name: str | None
) -> str | None:
    """Map a brand's range name (or failing that, the product name) to a common category"""
    key = (range_name or "").strip().lower()
    if (brand, key) in RANGE_OVERRIDES:
        return RANGE_OVERRIDES[(brand, key)]
    if brand in BRAND_CATEGORIES:
        return BRAND_CATEGORIES[brand]
    if category := RANGE_CATEGORIES.get(brand, {}).get(key):
        return category
    if (brand, name) in NAME_OVERRIDES:
        return NAME_OVERRIDES[(brand, name)]
    lowered = (name or "").lower()
    for keywords, category in NAME_KEYWORDS:
        if any(k in lowered for k in keywords):
            return category
    return None


def clean_text(text: str | None) -> str | None:
    """Collapse runs of whitespace (including non-breaking spaces) and trim: 'a\xa0 b ' -> 'a b'"""
    if text is None:
        return None
    return re.sub(r"\s+", " ", text).strip()


_SMALL_WORDS = {"a", "an", "and", "of", "the", "with", "in", "for", "to", "or"}


def title_case(text: str) -> str:
    """'tummy goodness blueberry and oats' -> 'Tummy Goodness Blueberry and Oats'"""
    words = text.split(" ")
    return " ".join(
        w if (i and w in _SMALL_WORDS) or not w else w[0].upper() + w[1:]
        for i, w in enumerate(words)
    )


def normalise_age(age: str | None) -> str | None:
    """'1+ Years' -> '12+ Months', so one age is not written two ways"""
    if age and (m := re.fullmatch(r"1\+\s*years?", age.strip(), re.IGNORECASE)):
        return "12+ Months"
    return age
