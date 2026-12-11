import asyncio
import html
import logging
import re

import aiohttp
from bs4 import BeautifulSoup
from tqdm import tqdm

from scrapers.base import BaseScraper
from scrapers.helpers import format_number, normalise_allergen, parse_number

logger = logging.getLogger(__name__)

GRAPHQL_URL = "https://horizon-api.heinztohome.co.uk/graphql"

# The product details the site's own pages ask its API for
PRODUCT_QUERY = """
query ($sku: SKU!) {
  product(sku: $sku, strict: false) {
    sku
    title
    url
    images { original }
    content {
      key
      value {
        __typename
        ... on ProductContentStringValue { s: value }
        ... on ProductContentStringListValue { l: value }
        ... on ProductContentRichContentValue { r: value { content { type content } } }
        ... on ProductContentRichContentListValue { rl: value { content { type content } } }
      }
    }
  }
}
"""


class HeinzScraper(BaseScraper):
    brand = "Heinz"
    # Ages the site doesn't state, given by the owner (SKU -> age)
    AGE_OVERRIDES = {17922531: "12+ Months"}  # Macaroni & Cheese with Veggies Tray 5x200g
    domain = "https://heinztohome.co.uk"
    listing_url = "https://heinztohome.co.uk/c/heinz-baby/baby-build-a-box/"
    rate_limit_s = 1.0
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
        "Origin": "https://heinztohome.co.uk",
    }

    # ------------------------------------------------------------------ scrape

    def scrape(self) -> list[dict]:
        """
        Return list of raw product dicts. The listing page embeds the product SKUs;
        the product pages are rendered in the browser, so the details come from the
        site's GraphQL API, which is what its own pages use.
        """
        return asyncio.run(self._scrape())

    async def _scrape(self) -> list[dict]:
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout, headers=self.headers) as session:
            try:
                async with session.get(self.listing_url) as response:
                    response.raise_for_status()
                    listing = await response.text()
            except Exception as e:
                logger.error(f"Failed to fetch {self.listing_url}: {e}")
                return []

            skus = self._extract_skus(listing)
            logger.info(f"Found {len(skus)} Heinz products")

            products = []
            for sku in tqdm(skus, desc="Scraping Heinz products", unit="product"):
                await asyncio.sleep(self.rate_limit_s)
                product = await self._fetch_product(session, sku)
                # Bundles are made up of other products
                if product is not None and "bundle" not in (product["title"] or "").lower():
                    products.append(self._extract_raw_product(product))
            return products

    @staticmethod
    def _extract_skus(listing_html: str) -> list[int]:
        """Product links in the page's embedded data: '/p/<slug>/<sku>/'"""
        text = html.unescape(listing_html)
        skus = [int(s) for s in re.findall(r'"url":\[0,"/p/[^"]+/(\d+)/"', text)]
        return sorted(set(skus))

    async def _fetch_product(self, session: aiohttp.ClientSession, sku: int) -> dict | None:
        try:
            async with session.post(
                GRAPHQL_URL, json={"query": PRODUCT_QUERY, "variables": {"sku": sku}}
            ) as response:
                response.raise_for_status()
                data = await response.json()
        except Exception as e:
            logger.error(f"Failed to fetch Heinz product {sku}: {e}")
            return None
        if data.get("errors") or not (data.get("data") or {}).get("product"):
            logger.error(f"Heinz product {sku} not returned: {data.get('errors')}")
            return None
        return data["data"]["product"]

    @staticmethod
    def _extract_raw_product(product: dict) -> dict:
        """The API's text exactly as found. No interpretation."""
        content = {}
        for item in product.get("content") or []:
            value = item["value"]
            if "s" in value:
                content[item["key"]] = value["s"]
            elif "l" in value:
                content[item["key"]] = value["l"]
            elif "r" in value:
                content[item["key"]] = [c["content"] for c in value["r"]["content"]]
            elif "rl" in value:
                content[item["key"]] = [
                    c["content"] for rich in value["rl"] for c in rich["content"]
                ]
        return {
            "sku": product["sku"],
            "url": product.get("url"),
            "title": product.get("title"),
            "image_url": ((product.get("images") or [{}])[0]).get("original"),
            "ingredients": content.get("ingredients"),
            "nutritional_info": content.get("nutritionalInfo"),
            "synopsis": content.get("synopsis"),
            "pills": content.get("productPills"),
            "volume": content.get("volume"),
        }

    # --------------------------------------------------------------- normalise

    def normalise(self, product: dict) -> dict:
        """
        Return a cleaned version of the extracted product information
        Raises ValueError when product cannot be cleaned
        """
        sku, title, url = product.get("sku"), product.get("title"), product.get("url")
        if not sku or not title or not url:
            raise ValueError("Product is missing a sku, title or url")
        if not product.get("nutritional_info") or not product.get("ingredients"):
            raise ValueError("Product has no ingredients or nutritional information")

        per_100g, per_serving, serving_size_g = self._parse_nutrition(
            product["nutritional_info"], title, product.get("volume")
        )
        ingredients, allergens = self._parse_ingredients(product["ingredients"])

        pills = " ".join(product.get("pills") or []).lower()
        vegan: bool | str = "unknown"
        vegetarian: bool | str = (
            True if re.search(r"suitable for vegetarians|sultable for vegetarians", pills) else "unknown"
        )

        return {
            "id": f"heinz-{sku}",
            "brand": self.brand,
            "name": title,
            "source": "scraped",
            "serving_size_g": serving_size_g,
            "age": self._parse_age(title) or self.AGE_OVERRIDES.get(sku),
            "url": self.domain + url,
            "description": self._parse_description(product.get("synopsis")),
            "image_url": product.get("image_url"),
            "category": None,
            "ingredients": ingredients,
            "allergens": allergens,
            "may_contain": [],
            "warnings": [],
            "vegetarian": vegetarian,
            "vegan": vegan,
            "per_serving": per_serving,
            "per_100g": per_100g,
        }

    @staticmethod
    def _parse_age(title: str) -> str | None:
        """'... 6+ Months ...' -> '6+ Months'"""
        m = re.search(r"(\d+)\s*\+?\s*months?", title, re.IGNORECASE)
        return f"{m.group(1)}+ Months" if m else None

    @staticmethod
    def _parse_description(synopsis: list[str] | None) -> str | None:
        """The first paragraph of the product overview"""
        for block in synopsis or []:
            for p in BeautifulSoup(block, "html.parser").find_all("p"):
                if text := p.get_text(" ", strip=True):
                    return text
        return None

    @classmethod
    def _parse_ingredients(cls, blocks: list[str]) -> tuple[list[str], list[str]]:
        """
        '<p>Apple (90%), Strawberry (10%), ...</p><p><strong>Contains: Eggs, Milk</strong></p>'
        -> ingredients list, allergens ['eggs'->'egg', 'milk']. Allergens only come from a
        'Contains:' statement, as not every product has one.
        """
        text = "\n".join(
            p.get_text(" ", strip=True)
            for block in blocks
            for p in BeautifulSoup(block, "html.parser").find_all("p")
        )
        allergens: list[str] = []
        m = re.search(r"Contains:\s*(.*)", text, re.IGNORECASE)
        if m:
            statement = m.group(1)
            allergens = [
                name
                for part in re.split(r",|\band\b|&|\n", statement)
                if (name := normalise_allergen(part))
            ]
            text = text[: m.start()]
        # Duplicate statements ('Contains: Milk, Wheat & Egg' then 'Contains: Eggs, ...')
        for extra in re.findall(r"Contains:\s*([^\n]*)", text, re.IGNORECASE):
            allergens += [n for part in re.split(r",|\band\b|&", extra) if (n := normalise_allergen(part))]
        text = re.sub(r"Contains:.*", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
        ingredients = cls._split_top_level(text.replace("\n", " "))
        return ingredients, list(dict.fromkeys(allergens))

    @staticmethod
    def _split_top_level(text: str) -> list[str]:
        """'a (b, c), d.' -> ['a (b, c)', 'd'], splitting only on top-level commas"""
        items, depth, current = [], 0, ""
        for char in text.strip().strip(".,"):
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
        return [i for i in items if i]

    @staticmethod
    def _nutrient_field(label: str) -> str | None:
        label = re.sub(r"\s+", " ", label).strip().lower().lstrip("- ")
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
    def _parse_nutrition(
        cls, blocks: list[str], title: str, volume: list[str] | None
    ) -> tuple[dict, dict, str | None]:
        """
        The table's columns are 'Per 100g' and sometimes 'Per 3 Biscotti (15g)'.
        With that column its weight is the serving size. Otherwise the serving size
        is the unit weight in the pack description ('6 x 100g' -> 100) and per_serving
        is empty.
        Returns (per_100g, per_serving, serving size in grams as a string)
        """
        soup = BeautifulSoup("".join(blocks), "html.parser")
        rows = [
            [cell.get_text(" ", strip=True).replace("\xa0", " ") for cell in tr.find_all(["th", "td"])]
            for tr in soup.find_all("tr")
        ]
        if not rows:
            raise ValueError("No nutrition table")
        header = [c.lower() for c in rows[0]]
        if len(header) < 2 or not re.fullmatch(r"per\s*100\s*g", header[1]):
            raise ValueError(f"Second nutrition column is not per 100g: {rows[0]}")

        serving_col = None
        serving_size_g = None
        if len(header) > 2 and (
            m := re.search(r"\((\d+(?:\.\d+)?)\s*g\)", header[2])
        ):
            serving_col, serving_size_g = 2, format_number(float(m.group(1)))
        else:
            serving_size_g = cls._parse_unit_weight(" ".join(volume or []) or title) or cls._parse_unit_weight(title)

        def value(cell: str, field: str) -> float | None:
            if field == "kcal":
                m = re.search(r"(\d+(?:\.\d+)?)\s*kcal", cell, re.IGNORECASE)
                return float(m.group(1)) if m else None
            return parse_number(cell)

        per_100g: dict = {}
        per_serving: dict = {}
        for row in rows[1:]:
            field = cls._nutrient_field(row[0])
            if not field or len(row) < 2 or not row[1]:
                continue
            per_100g[field] = value(row[1], field)
            if serving_col and len(row) > serving_col and row[serving_col]:
                per_serving[field] = value(row[serving_col], field)
        if not per_100g:
            raise ValueError("Nutrition table has no recognised nutrients")
        return per_100g, per_serving, serving_size_g

    @staticmethod
    def _parse_unit_weight(text: str) -> str | None:
        """'6 x 100g' or '5x200g' -> '100' / '200'. '8 x 40g (320g)' -> '40'"""
        m = re.search(r"\d+\s*x\s*(\d+(?:\.\d+)?)\s*g\b", text, re.IGNORECASE)
        return format_number(float(m.group(1))) if m else None
