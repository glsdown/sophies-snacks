import asyncio
import json
import logging
import re

import aiohttp
from bs4 import BeautifulSoup

from scrapers.base import BaseScraper
from scrapers.helpers import format_number, normalise_allergen, parse_number

logger = logging.getLogger(__name__)

# Bold text in the ingredients that isn't an allergen
NON_ALLERGEN_BOLD = {"allergy advice", "bold", "suitable for vegetarians", "suitable for vegans"}


class LittleYeosScraper(BaseScraper):
    brand = "Little Yeos"
    fibre_is_zero_if_missing = True  # yoghurt: no fibre is stated because there is none
    domain = "https://www.yeovalley.co.uk"
    listing_url = "https://www.yeovalley.co.uk/our-food/little-yeos"
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    }

    # ------------------------------------------------------------------ scrape

    def scrape(self) -> list[dict]:
        """
        Return list of raw product dicts. The range page has no product pages: all
        products are in the page's embedded Next.js data, grouped in sub-ranges.
        A product listed under several sub-ranges is only kept for the first.
        """
        data = self._extract_page_data(asyncio.run(self._fetch(self.listing_url)))

        products, seen = [], set()
        for sub_range in data["productRange"]["subRanges"]:
            for item in sub_range.get("productsArray") or []:
                raw = self._extract_raw_product(sub_range, item)
                key = json.dumps(
                    [raw["name"], raw["ingredient_paragraphs"], raw["nutrition_tables"]]
                )
                if key in seen:
                    continue
                seen.add(key)
                products.append(raw)
        logger.info(f"Found {len(products)} Little Yeos products")
        return products

    async def _fetch(self, url: str) -> str:
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout, headers=self.headers) as session:
            async with session.get(url) as response:
                response.raise_for_status()
                return await response.text()

    @staticmethod
    def _extract_page_data(html: str) -> dict:
        script = BeautifulSoup(html, "html.parser").find("script", id="__NEXT_DATA__")
        if script is None or not script.string:
            raise ValueError("Little Yeos page has no embedded product data")
        return json.loads(script.string)["props"]["pageProps"]

    def _extract_raw_product(self, sub_range: dict, item: dict) -> dict:
        """Pull text from the data exactly as found. No interpretation."""
        sizes = item.get("sizes") or []
        image = (sizes[0].get("imageSrc") or "") if sizes else ""
        if image.startswith("//"):
            image = "https:" + image

        tables = [
            [[_text(cell) for cell in row.get("content", [])] for row in table.get("content", [])]
            for table in (item.get("nutritional") or {}).get("content", [])
            if table.get("nodeType") == "table"
        ]
        ingredients = item.get("ingredients") or {}
        return {
            "name": item.get("name"),
            "sub_range": sub_range.get("heading"),
            "anchor": sub_range.get("anchor"),
            "sizes": [s.get("size") for s in sizes],
            "ingredient_paragraphs": [
                _text(p) for p in ingredients.get("content", []) if _text(p).strip()
            ],
            "ingredient_bold": [
                text for p in ingredients.get("content", []) for text in _bold(p)
            ],
            "nutrition_tables": tables,
            "image_url": image or None,
        }

    # --------------------------------------------------------------- normalise

    # The site has no product descriptions, so each one is written from this template
    DESCRIPTION_TEMPLATE = (
        "{product_name} from Yeo Valley Organic's Little Yeos range. "
        "Dinky pots and pouches \u2013 perfect for little tummies."
    )

    def normalise(self, product: dict) -> dict:
        """
        Return a cleaned version of the extracted product information
        Raises ValueError when product cannot be cleaned
        """
        name = re.sub(r"\*[^*]*\*", "", product.get("name") or "").strip()
        if not name or not product.get("anchor"):
            raise ValueError("Product is missing a name")

        tables = product.get("nutrition_tables") or []
        if len(tables) != 1:
            raise ValueError(f"Expected one nutrition table, found {len(tables)}")
        per_100g = self._parse_nutrition(tables[0])

        paragraphs = product.get("ingredient_paragraphs") or []
        text = " ".join(paragraphs)
        # 'Suitable for vegetarians' / 'vegans' is stated in the ingredients text
        vegan: bool | str = (
            True if re.search(r"suitable for vegans", text, re.IGNORECASE) else "unknown"
        )
        vegetarian: bool | str = (
            True
            if vegan is True or re.search(r"suitable for vegetarians", text, re.IGNORECASE)
            else "unknown"
        )

        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        return {
            "id": f"little-yeos-{slug}",
            "brand": self.brand,
            "name": name,
            "source": "scraped",
            "serving_size_g": self._parse_serving_size(product.get("sizes")),
            # The site states no age; every product is treated as suitable from 4 months
            "age": "4+ Months",
            "url": f"{self.listing_url}#{product['anchor']}",
            "description": self.DESCRIPTION_TEMPLATE.format(product_name=name),
            "image_url": product.get("image_url"),
            "category": product.get("sub_range"),
            "ingredients": self._parse_ingredients(paragraphs),
            "allergens": self._parse_allergens(product.get("ingredient_bold")),
            "may_contain": [],
            "warnings": [],
            "vegetarian": vegetarian,
            "vegan": vegan,
            "per_serving": {},
            "per_100g": per_100g,
        }

    @staticmethod
    def _parse_serving_size(sizes: list[str] | None) -> str | None:
        """
        Sizes are '90g' or '6 X 45g' (a multipack): the single-unit weight is used.
        None when the sizes give different unit weights (e.g. '85g' and '6 X 45g').
        """
        weights = set()
        for size in sizes or []:
            m = re.search(r"(\d+(?:\.\d+)?)\s*g\s*$", (size or "").strip(), re.IGNORECASE)
            if not m:
                return None
            weights.add(float(m.group(1)))
        return format_number(weights.pop()) if len(weights) == 1 else None

    @staticmethod
    def _parse_ingredients(paragraphs: list[str]) -> list[str]:
        """
        Keeps the ingredient list only: drops 'ALLERGY ADVICE', 'Suitable for
        vegetarians' and the live cultures sentence. Where a product lists several
        flavours ('PEACH: ...  APRICOT: ...') each flavour's first item is prefixed
        with its flavour, as the page only gives one nutrition table for all of them.
        """
        items: list[str] = []
        for paragraph in paragraphs:
            text = re.sub(r"^\s*Ingredients:\s*", "", paragraph.strip(), flags=re.IGNORECASE)
            text = re.split(r"ALLERGY ADVICE", text, flags=re.IGNORECASE)[0]
            text = re.sub(r"Suitable for (?:vegetarians|vegans)\.?", "", text, flags=re.IGNORECASE)
            if text.lower().startswith("contains the following live cultures"):
                continue
            # Split into 'FLAVOUR: list' sections, if any
            # A flavour label is capitals followed by ':' ('PEACH:'), or '&' between two
            # capitalised words ('MANGO & VANILLA Organic yogurt'). A lone bold 'MILK' isn't one.
            sections = re.split(
                r"(?:^|\s)([A-Z]+ & [A-Z]+|[A-Z]+(?: [A-Z]+)*(?=:))(?::\s*|\s+(?=[A-Z][a-z]))",
                text,
            )
            if len(sections) > 1:
                pairs = zip(sections[1::2], sections[2::2])
                parts = [(label.strip(), body) for label, body in pairs]
            else:
                parts = [(None, text)]
            for label, body in parts:
                split = _split_top_level(body)
                if label and split:
                    split[0] = f"{label}: {split[0]}"
                items += split
        return items

    @staticmethod
    def _parse_allergens(bold: list[str] | None) -> list[str]:
        """Allergens are in bold in the ingredients ('organic yogurt (**milk**)')"""
        allergens = [
            name
            for text in bold or []
            if text.strip(" .:").lower() not in NON_ALLERGEN_BOLD
            for part in re.split(r",|\band\b", text)
            if (name := normalise_allergen(part))
        ]
        return list(dict.fromkeys(allergens))

    @staticmethod
    def _nutrient_field(label: str) -> str | None:
        label = re.sub(r"\s+", " ", label).strip().lower()
        if label.startswith("energy"):
            return "kcal"
        if "saturate" in label:
            return "saturates"
        if "sugar" in label:
            return "sugar"
        for prefix, field in (
            ("fat", "fat"),
            ("carbohydrate", "carbohydrates"),
            ("fibre", "fibre"),
            ("fiber", "fibre"),
            ("protein", "protein"),
            ("salt", "salt"),
        ):
            if label.startswith(prefix):
                return field
        return None

    @classmethod
    def _parse_nutrition(cls, rows: list[list[str]]) -> dict:
        """Rows are [label, value], headed 'TYPICAL VALUES', 'PER 100g'"""
        header = [c.strip().lower() for c in rows[0]] if rows else []
        if len(header) != 2 or not re.fullmatch(r"per\s*100\s*g", header[1]):
            raise ValueError(f"Nutrition column is not per 100g: {rows[:1]}")
        per_100g: dict = {}
        for row in rows[1:]:
            field = cls._nutrient_field(row[0]) if len(row) == 2 else None
            if not field:
                continue
            if field == "kcal":
                m = re.search(r"(\d+(?:\.\d+)?)\s*kcal", row[1], re.IGNORECASE)
                per_100g[field] = float(m.group(1)) if m else None
            else:
                per_100g[field] = parse_number(row[1])
        if not per_100g:
            raise ValueError("Nutrition table has no recognised nutrients")
        return per_100g


# ------------------------------------------------------------------- helpers


def _text(node: dict) -> str:
    """All the text in a Contentful rich-text node"""
    if node.get("nodeType") == "text":
        return node.get("value", "")
    return "".join(_text(child) for child in node.get("content", []))


def _bold(node: dict) -> list[str]:
    """The text of each bold run in a Contentful rich-text node"""
    if node.get("nodeType") == "text":
        is_bold = any(m.get("type") == "bold" for m in node.get("marks", []))
        return [node["value"].strip()] if is_bold and node.get("value", "").strip() else []
    return [text for child in node.get("content", []) for text in _bold(child)]


def _split_top_level(text: str) -> list[str]:
    """'a (b, c), d.' -> ['a (b, c)', 'd'], splitting only on top-level commas"""
    items, depth, current = [], 0, ""
    for char in text.strip().rstrip("."):
        if char in "([":
            depth += 1
        elif char in ")]":
            depth = max(0, depth - 1)
        if char == "," and depth == 0:
            items.append(current.strip())
            current = ""
        else:
            current += char
    items.append(current.strip())
    return [re.sub(r"\s+", " ", i).replace("( ", "(").replace(" )", ")") for i in items if i]
