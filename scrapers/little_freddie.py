import asyncio
import json
import logging
import re
from urllib.parse import unquote, urljoin

import aiohttp
from bs4 import BeautifulSoup
from tqdm import tqdm

from scrapers.base import BaseScraper
from scrapers.helpers import format_number, normalise_allergen, parse_number

logger = logging.getLogger(__name__)

# Ranges that aren't a single product (skipped)
SKIPPED_RANGES = {"Bundles"}


class LittleFreddieScraper(BaseScraper):
    brand = "Little Freddie"
    domain = "https://littlefreddie.com"
    listing_url = "https://littlefreddie.com/products"
    rate_limit_s = 1.0
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    }

    # ------------------------------------------------------------------ scrape

    def scrape(self) -> list[dict]:
        """Return list of raw product dicts"""
        return asyncio.run(self._scrape())

    async def _scrape(self) -> list[dict]:
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout, headers=self.headers) as session:
            html = await self._fetch(session, self.listing_url)
            if html is None:
                return []
            cards = self._extract_cards(html)
            logger.info(f"Found {len(cards)} Little Freddie products")

            products = []
            for card in tqdm(cards, desc="Scraping Little Freddie products", unit="product"):
                if card["range"] in SKIPPED_RANGES:
                    continue
                await asyncio.sleep(self.rate_limit_s)
                page = await self._fetch(session, card["url"])
                if page is not None:
                    products.append(self._extract_raw_product(card, page))
            return products

    async def _fetch(self, session: aiohttp.ClientSession, url: str) -> str | None:
        try:
            async with session.get(url) as response:
                response.raise_for_status()
                return await response.text()
        except Exception as e:
            logger.error(f"Failed to fetch {url}: {e}")
            return None

    def _extract_cards(self, listing_html: str) -> list[dict]:
        """
        The listing shows every product as a card carrying its filter values
        (range, dietary requirements, age) in 'fs-list-field' elements.
        """
        soup = BeautifulSoup(listing_html, "html.parser")
        cards = []
        for card in soup.select(".products-grid_list > .w-dyn-item"):
            link = card.select_one("a[href^='/products/']")
            if link is None:
                continue

            def field(name: str) -> list[str]:
                return [
                    text
                    for e in card.select(f"[fs-list-field='{name}']")
                    if (text := e.get_text(" ", strip=True))
                ]

            image = card.select_one("img.product-card_image")
            ranges, ages = field("range"), field("age")
            cards.append(
                {
                    "url": urljoin(self.domain, link["href"]),
                    "title": (field("title") or [None])[0],
                    "range": ranges[0] if ranges else None,
                    "ranges": ranges,
                    "dietary": field("dietary"),
                    "ages": ages,
                    "image_url": image.get("src") if image else None,
                }
            )
        return cards

    def _extract_raw_product(self, card: dict, html: str) -> dict:
        """Pull text from the page exactly as found. No interpretation."""
        soup = BeautifulSoup(html, "html.parser")

        description = None
        for script in soup.select("script[type='application/ld+json']"):
            try:
                data = json.loads(script.string or "")
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and data.get("@type") == "Product":
                description = data.get("description")
                break

        h1 = soup.select_one("h1")
        ingredients = soup.select_one(".product-header_ingredients")
        lines, bold = [], []
        if ingredients is not None:
            for p in ingredients.find_all("p"):
                for br in p.find_all("br"):
                    br.replace_with("\n")
                lines += [line.strip() for line in p.get_text().split("\n") if line.strip()]
            bold = [t for b in ingredients.find_all(["strong", "b"]) if (t := b.get_text(" ", strip=True))]

        nutrition = [
            [cell.get_text(" ", strip=True) for cell in item.find_all("div")]
            for item in soup.select(".product-header_nutritional-item")
        ]
        heading = soup.find("strong", string=lambda s: s and "per 100g" in s.lower())

        return {
            **card,
            "name": h1.get_text(" ", strip=True) if h1 else None,
            "description": description,
            "ingredient_lines": lines,
            "ingredient_bold": bold,
            "nutrition_heading": heading.get_text(" ", strip=True) if heading else None,
            "nutrition_rows": nutrition,
            "page_image_url": self._page_image(soup),
        }

    @staticmethod
    def _page_image(soup: BeautifulSoup) -> str | None:
        for script in soup.select("script[type='application/ld+json']"):
            try:
                data = json.loads(script.string or "")
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and data.get("@type") == "Product":
                return data.get("image")
        return None

    # --------------------------------------------------------------- normalise

    def normalise(self, product: dict) -> dict:
        """
        Return a cleaned version of the extracted product information
        Raises ValueError when product cannot be cleaned
        """
        url = product.get("url")
        name = product.get("name") or product.get("title")
        if not url or not name:
            raise ValueError("Product is missing a url or name")

        heading = (product.get("nutrition_heading") or "").lower()
        if "per 100g" not in heading:
            raise ValueError(f"Nutrition is not per 100g: {heading!r}")
        per_100g = self._parse_nutrition(product.get("nutrition_rows"))

        image_url = product.get("page_image_url") or product.get("image_url")
        serving_size_g = self._parse_serving_size(image_url)

        dietary = {d.lower() for d in product.get("dietary") or []}
        vegan: bool | str = True if "vegan" in dietary else "unknown"
        # Anything vegan is also vegetarian
        vegetarian: bool | str = True if "vegetarian" in dietary or vegan is True else "unknown"

        ingredients, advice = self._split_lines(product.get("ingredient_lines"))
        allergens, may_contain = self._parse_allergens(advice, product.get("ingredient_bold"))

        return {
            "id": f"little-freddie-{url.rstrip('/').split('/')[-1]}",
            "brand": self.brand,
            "name": name,
            "source": "scraped",
            "serving_size_g": serving_size_g,
            "age": self._parse_age(product.get("ages")),
            "url": url,
            "description": product.get("description"),
            "image_url": image_url,
            "category": product.get("range"),
            "ingredients": ingredients,
            "allergens": allergens,
            "may_contain": may_contain,
            "warnings": [],
            "vegetarian": vegetarian,
            "vegan": vegan,
            "per_serving": {},
            "per_100g": per_100g,
        }

    @staticmethod
    def _parse_age(ages: list[str] | None) -> str | None:
        """The listing's age value: '6m+' -> '6+ Months'"""
        if not ages:
            return None
        if len(set(ages)) > 1:
            raise ValueError(f"Product has several ages: {ages}")
        m = re.fullmatch(r"(\d+)\s*m\+?", ages[0].strip(), re.IGNORECASE)
        if not m:
            raise ValueError(f"Unrecognised age: {ages[0]!r}")
        return f"{m.group(1)}+ Months"

    @staticmethod
    def _parse_serving_size(image_url: str | None) -> str | None:
        """
        The pack size isn't written on the page; it's in the product image's filename
        ('..._130g_Beef Lasagne_FT_c.avif' -> '130'). None when the filename has no size.
        """
        if not image_url:
            return None
        filename = unquote(image_url.rsplit("/", 1)[-1])
        sizes = set(re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)g(?![a-z])", filename, re.IGNORECASE))
        return format_number(float(sizes.pop())) if len(sizes) == 1 else None

    @staticmethod
    def _split_lines(lines: list[str] | None) -> tuple[list[str], list[str]]:
        """
        Returns (ingredients, allergy advice lines). Footnotes ('*no organic
        certification') and the bold-text pointer aren't ingredients.
        The advice runs from 'Allergy Advice:' to the next footnote.
        """
        ingredients, advice = [], []
        in_advice = False
        for line in lines or []:
            lower = line.lower()
            if lower.startswith("allergy advice"):
                in_advice = True
                rest = line.split(":", 1)[1].strip() if ":" in line else ""
                if rest:
                    advice.append(rest)
            elif line.startswith("*"):
                in_advice = False
            elif in_advice or lower.startswith(("contains", "may contain")):
                advice.append(line)
            elif lower.startswith("for allergens"):
                continue
            else:
                ingredients.append(line)
        return ingredients, advice

    @staticmethod
    def _parse_allergens(
        advice: list[str], bold: list[str] | None
    ) -> tuple[list[str], list[str]]:
        """
        'Contains: Milk, Wheat (Gluten). May contain traces of soya, mustard and egg.'
        -> allergens ['milk', 'gluten'], may_contain ['soya', 'mustard', 'egg'].
        Where there's no advice, allergens are the bracketed words in bold ingredients
        ('oat flour (gluten)').
        """

        def names(text: str) -> list[str]:
            found = []
            for part in re.split(r",|\band\b|\+|&", text):
                # 'Wheat (Gluten)' -> the bracketed name
                part = re.sub(r"^.*\((.*)\).*$", r"\1", part)
                if name := normalise_allergen(part):
                    found.append(name)
            return found

        text = " ".join(advice)
        allergens: list[str] = []
        may_contain: list[str] = []
        m = re.search(r"may contain(?: traces of)?:?\s*(.*)", text, re.IGNORECASE)
        if m:
            may_contain = names(m.group(1).rstrip(". "))
            text = text[: m.start()]
        m = re.search(r"contains:?\s*(.*)", text, re.IGNORECASE)
        if m:
            allergens = names(m.group(1).rstrip(". "))
        elif not advice:
            for item in bold or []:
                if found := re.search(r"\(([^)]+)\)", item):
                    allergens += names(found.group(1))
        return list(dict.fromkeys(allergens)), list(dict.fromkeys(may_contain))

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
    def _parse_nutrition(cls, rows: list[list[str]] | None) -> dict:
        """Rows are [label, value]. Energy is '276kj/66kcal': only kcal is used."""
        per_100g: dict = {}
        for row in rows or []:
            if len(row) < 2:
                continue
            field = cls._nutrient_field(row[0])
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
