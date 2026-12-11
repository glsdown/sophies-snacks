import json
import logging
import re
from pathlib import Path

logger = logging.getLogger()

# Words that make the same product look different (packs, sizes, clearance pages)
_NOISE = re.compile(
    r"\b(multipack|clearance|offer|pack of \d+|\d+\s*x\s*\d+\s*(g|ml)?|\(?\d+\s*(g|gr|ml)\)?)\b",
    re.IGNORECASE,
)


# Same recipe but confirmed by the owner as different products, so not flagged for review
KNOWN_DISTINCT = [
    {"little-yeos-greek-style-mini-pots", "little-yeos-greek-style-pouch"},
]


def name_key(name: str | None) -> str:
    """'The Yellow One Multipack' -> 'the yellow one'; 'Puffs 4x15g' -> 'puffs'; 'Yog*rt' = 'Yogurt' = 'Yoghurt'"""
    text = re.sub(r"yog\*rt|yogurt", "yoghurt", (name or "").lower())
    text = _NOISE.sub(" ", text)
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _is_pack(product: dict) -> bool:
    return bool(_NOISE.search(product.get("name") or "") and re.search(
        r"multipack|pack of|\d\s*x\s*\d", product.get("name") or "", re.IGNORECASE
    ))


def _completeness(product: dict) -> int:
    filled = sum(v is not None for v in (product.get("per_100g") or {}).values())
    filled += sum(v is not None for v in (product.get("per_serving") or {}).values())
    filled += sum(bool(product.get(k)) for k in ("age", "description", "category", "ingredients", "serving_size_g"))
    return filled


def _nutrition_key(product: dict) -> str:
    return json.dumps(product.get("per_100g") or {}, sort_keys=True)


def dedupe(products: list[dict]) -> tuple[list[dict], dict]:
    """
    Merge products from the same brand that have the same name (ignoring pack and
    size words such as "Multipack" or "4x15g") and identical per-100g nutrition.
    The one kept is the single item over a pack, then the most complete, then the first.
    The others' URLs are kept on it as `also_listed`.

    Products that match on nutrition and ingredients but not on name are not merged
    (a pot and a pouch can share a recipe); they are listed for review.
    """
    groups: dict[tuple, list[int]] = {}
    for i, p in enumerate(products):
        groups.setdefault((p.get("brand"), name_key(p.get("name")), _nutrition_key(p)), []).append(i)

    drop: set[int] = set()
    removed = []
    for members in groups.values():
        if len(members) < 2:
            continue
        keep = min(members, key=lambda i: (_is_pack(products[i]), -_completeness(products[i]), i))
        kept = products[keep]
        kept["also_listed"] = [products[i].get("url") for i in members if i != keep and products[i].get("url")]
        for i in members:
            if i != keep:
                drop.add(i)
                removed.append({"removed": products[i].get("id"), "name": products[i].get("name"),
                                "kept": kept.get("id"), "kept_name": kept.get("name")})

    result = [p for i, p in enumerate(products) if i not in drop]

    # Same recipe under different names: for a person to review, not merged
    recipes: dict[tuple, list[dict]] = {}
    for p in result:
        recipes.setdefault((p.get("brand"), _nutrition_key(p), tuple(p.get("ingredients") or [])), []).append(p)
    review = [
        [{"id": p.get("id"), "name": p.get("name")} for p in v]
        for v in recipes.values()
        if len(v) > 1 and not any({p.get("id") for p in v} <= known for known in KNOWN_DISTINCT)
    ]
    return result, {"removed": removed, "review": review}


def dedupe_products() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    data_folder = Path(__file__).parent / "data"
    input_file = data_folder / "all_products.json"
    with open(input_file) as f:
        products = json.load(f)

    result, report = dedupe(products)

    with open(input_file, "w") as f:
        json.dump(result, f)
    with open(data_folder / "dedupe_report.json", "w") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    logger.info(
        f"De-duplicated {len(products)} -> {len(result)} products "
        f"({len(report['removed'])} removed, {len(report['review'])} groups to review; see dedupe_report.json)"
    )


if __name__ == "__main__":
    dedupe_products()
