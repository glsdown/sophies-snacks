import json
import logging
import re
from pathlib import Path

logger = logging.getLogger()

# Scored nutrients (per 100g) and whether a lower value is better
SCORED_FIELDS = {
    "sugar": "lower",
    "salt": "lower",
    "saturates": "lower",
    "fibre": "higher",
}
MIN_PRODUCTS = 3


def score_field(values: list[float | None], better: str) -> list[int | None]:
    """
    Score each value 1-10 (10 = best; the site shows it as half stars) by its percentile among the non-null values.
    Ties share a score, based on the middle of the tied group.
    Returns all None when fewer than MIN_PRODUCTS values are present.
    """
    present = [v for v in values if v is not None]
    n = len(present)
    if n < MIN_PRODUCTS:
        return [None] * len(values)

    scores = []
    for v in values:
        if v is None:
            scores.append(None)
            continue
        if better == "lower":
            better_count = sum(1 for o in present if o < v)
        else:
            better_count = sum(1 for o in present if o > v)
        tied = sum(1 for o in present if o == v)
        # Share of products doing better than this one (0 = best, <1 = worst)
        percentile = (better_count + tied / 2) / n
        scores.append(10 - int(percentile * 10))
    return scores


_FLAVOUR_LABEL = re.compile(r"^[^:,()]{1,60}:\s")


def _count_pieces(text: str) -> int:
    """Pieces split on commas that are not inside brackets, ignoring empty ones"""
    depth, current, pieces = 0, "", 0
    for ch in text + ",":
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            pieces += bool(current.strip())
            current = ""
        else:
            current += ch
    return pieces


def count_ingredients(ingredients: list[str]) -> tuple[int | None, bool]:
    """
    Returns (number of ingredients, whether it is per flavour).
    Commas inside brackets don't count. A product listing several flavours
    ("PEACH: ...", "APRICOT: ...") is counted per flavour, using the longest list.
    Returns (None, False) when there is no list, or the text is a paragraph
    rather than a list of ingredients.
    """
    if not ingredients:
        return None, False
    for text in ingredients:
        if (
            ("," not in text and re.search(r"\.\s+[A-Z]", text))
            or re.search(r"ingredients are suitable|government advises", text, re.I)
        ):
            return None, False
    multi = bool(_FLAVOUR_LABEL.match(ingredients[0]))
    lists: list[list[str]] = []
    for text in ingredients:
        if multi and _FLAVOUR_LABEL.match(text):
            lists.append([])
        if not lists:
            lists.append([])
        lists[-1].append(_FLAVOUR_LABEL.sub("", text) if multi else text)
    counts = [sum(_count_pieces(t) for t in items) for items in lists]
    return max(counts), len(lists) > 1


def add_scores() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    data_folder = Path(__file__).parent / "data"
    input_file = data_folder / "all_products.json"
    output_file = Path(__file__).parent / "site" / "products.json"

    with open(input_file) as f:
        products = json.load(f)

    for field, better in SCORED_FIELDS.items():
        values = [(p.get("per_100g") or {}).get(field) for p in products]
        scores = score_field(values, better)
        if all(s is None for s in scores):
            logger.warning(f"Not enough data to score {field}")
        for product, score in zip(products, scores):
            product.setdefault("scores", {})[field] = score

    for product in products:
        count, per_flavour = count_ingredients(product.get("ingredients") or [])
        product["ingredient_count"] = count
        product["ingredients_per_flavour"] = per_flavour

    # Second level: scores among the products in the same category
    by_category: dict[str, list[dict]] = {}
    for product in products:
        if product.get("category"):
            by_category.setdefault(product["category"], []).append(product)
    for product in products:
        product["category_scores"] = {}
    for category, members in by_category.items():
        for field, better in SCORED_FIELDS.items():
            values = [(p.get("per_100g") or {}).get(field) for p in members]
            for product, score in zip(members, score_field(values, better)):
                product["category_scores"][field] = score

    output_file.parent.mkdir(exist_ok=True)
    with open(output_file, "w") as f:
        json.dump(products, f)
    logger.info(f"Wrote {len(products)} scored products to {output_file}")


if __name__ == "__main__":
    add_scores()
