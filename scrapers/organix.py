import asyncio
import logging
import re
from urllib.parse import urljoin

import aiohttp
from bs4 import BeautifulSoup, Tag
from tqdm import tqdm

from scrapers.base import BaseScraper

logger = logging.getLogger(__name__)

# Nutrition table labels (lowercased) -> NutritionalInformation fields
NUTRIENT_FIELDS = {
    "kcals": "kcal",
    "fat": "fat",
    "of which saturates": "saturates",
    "carbohydrates": "carbohydrates",
    "of which sugars": "sugar",
    "fibre": "fibre",
    "protein": "protein",
    "salt": "salt",
}


class OrganixScraper(BaseScraper):
    brand = "Organix"
    domain = "https://www.organix.com"
    listing_url = "https://www.organix.com/our-foods"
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
        async with aiohttp.ClientSession(
            timeout=timeout, headers=self.headers
        ) as session:
            links = await self._get_product_links(session)
            logger.info(f"Found {len(links)} Organix product links")
            ages = await self._get_filter_map(session, "Age")
            food_types = await self._get_filter_map(session, "Food Type")

            products = []
            for url in tqdm(links, desc="Scraping Organix products", unit="product"):
                html = await self._fetch(session, url)
                if html is not None:
                    product = self._extract_raw_product(url, html)
                    product["age_filters"] = ages.get(url, [])
                    product["food_type_filters"] = food_types.get(url, [])
                    products.append(product)
                await asyncio.sleep(self.rate_limit_s)
            return products

    async def _fetch(self, session: aiohttp.ClientSession, url: str) -> str | None:
        try:
            async with session.get(url) as response:
                if response.status == 200:
                    return await response.text()
                logger.warning(f"Failed to fetch {url}: HTTP {response.status}")
        except Exception as e:
            logger.error(f"Error fetching {url}: {e}")
        return None

    async def _get_product_links(
        self, session: aiohttp.ClientSession, query: str = ""
    ) -> list[str]:
        """Collect product page URLs from every page of the listing (optionally filtered)"""
        base = f"{self.listing_url}?{query}" if query else self.listing_url
        sep = "&" if query else "?"
        html = await self._fetch(session, base)
        if html is None:
            return []
        soup = BeautifulSoup(html, "html.parser")

        links = self._extract_product_links(soup)
        for page in range(1, self._get_last_page(soup) + 1):
            await asyncio.sleep(self.rate_limit_s)
            page_html = await self._fetch(session, f"{base}{sep}page={page}")
            if page_html is not None:
                links += self._extract_product_links(
                    BeautifulSoup(page_html, "html.parser")
                )

        # De-duplicate, preserving order
        return list(dict.fromkeys(links))

    async def _get_filter_map(
        self, session: aiohttp.ClientSession, group_label: str
    ) -> dict[str, list[str]]:
        """
        Map product URL -> labels from one group of the listing's filter
        (e.g. 'Age' -> '12 months +', 'Food Type' -> 'Fruit Snacks')
        """
        html = await self._fetch(session, self.listing_url)
        if html is None:
            return {}
        soup = BeautifulSoup(html, "html.parser")
        group = soup.select_one(
            f'select[name="tags[]"] optgroup[label="{group_label}"]'
        )
        if group is None:
            logger.warning(f"'{group_label}' filter not found on listing page")
            return {}

        mapping: dict[str, list[str]] = {}
        for option in group.find_all("option"):
            await asyncio.sleep(self.rate_limit_s)
            label = option.get_text(strip=True)
            for url in await self._get_product_links(
                session, f"tags%5B%5D={option['value']}"
            ):
                mapping.setdefault(url, []).append(label)
        return mapping

    def _extract_product_links(self, soup: BeautifulSoup) -> list[str]:
        links = []
        for card in soup.find_all("div", class_="card product_detail_page"):
            anchor = card.select_one("h5.card-title a[href]")
            if anchor:
                links.append(urljoin(self.domain, anchor["href"]))
        return links

    @staticmethod
    def _get_last_page(soup: BeautifulSoup) -> int:
        """Return the 0-based index of the last listing page"""
        pager = soup.find("ul", class_="pagination")
        if not pager:
            return 0
        pages = [
            int(m.group(1))
            for a in pager.find_all("a", href=True)
            if (m := re.search(r"page=(\d+)", a["href"]))
        ]
        return max(pages, default=0)

    def _extract_raw_product(self, url: str, html: str) -> dict:
        """Pull text from the page exactly as found. No interpretation."""
        soup = BeautifulSoup(html, "html.parser")

        def text_of(class_: str) -> str | None:
            div = soup.find("div", class_=class_)
            return div.get_text(" ", strip=True) if div else None

        image_url = None
        image_div = soup.find("div", class_="field--name-field-product-image")
        if image_div and (img := image_div.find("img")) and img.get("src"):
            image_url = urljoin(self.domain, img["src"])

        return {
            "url": url,
            "page_title": soup.title.get_text(strip=True) if soup.title else None,
            "name": text_of("field--name-field-title"),
            "intro_text": text_of("field--name-field-intro-text"),
            "banner_text": text_of("component__banner-text-description"),
            "image_url": image_url,
            "tables": self._extract_tables(soup),
        }

    @staticmethod
    def _extract_tables(soup: BeautifulSoup) -> dict[str, list[dict]]:
        """
        Every data table on the page, keyed by its heading, e.g.
        {"Allergens warning": [{"label": "This product contains:", "value": "Milk"}]}
        """
        tables = {}
        for table in soup.find_all("div", class_="component-data-table"):
            heading = table.find(["h2", "h3"])
            if not heading:
                continue
            rows = []
            for item in table.find_all("div", class_="data-table-item"):
                label = item.find("dt")
                value = item.find("div", class_="field")
                if label is None and value is None:
                    continue
                rows.append(
                    {
                        "label": _text(label),
                        "value": _text(value),
                    }
                )
            tables[heading.get_text(strip=True)] = rows
        return tables

    # --------------------------------------------------------------- normalise

    def normalise(self, product: dict) -> dict:
        """
        Return a cleaned version of the extracted product information
        Raises ValueError when product cannot be cleaned
        """
        url = product.get("url")
        if not url or not product.get("name"):
            raise ValueError("Product is missing a url or name")

        tables = product.get("tables", {})
        allergen_rows = _find_table(tables, "allergens")
        nutrition_rows = _find_table(tables, "nutritional information")

        ingredient_rows = _find_table(tables, "ingredients")
        allergens, may_contain, warnings, vegetarian, vegan = self._parse_allergens(
            allergen_rows, ingredient_rows
        )
        per_100g, per_serving, serving_header = self._parse_nutrition(nutrition_rows)

        return {
            "id": f"organix-{url.rstrip('/').split('/')[-1]}",
            "brand": self.brand,
            "name": product["name"],
            "source": "scraped",
            "serving_size_g": self._parse_serving_size(
                serving_header, product.get("name"), product.get("intro_text")
            ),
            "age": self._parse_age(product.get("age_filters"), product.get("page_title")),
            "url": url,
            "description": product.get("banner_text"),
            "image_url": product.get("image_url"),
            "category": self._parse_category(product.get("food_type_filters")),
            "ingredients": self._parse_ingredients(ingredient_rows),
            "allergens": allergens,
            "may_contain": may_contain,
            "warnings": warnings,
            "vegetarian": vegetarian,
            "vegan": vegan,
            "per_serving": per_serving,
            "per_100g": per_100g,
        }

    @staticmethod
    def _parse_ingredients(rows: list[dict]) -> list[str]:
        """'Wholegrain oats' / '48.5%' -> 'Wholegrain oats (48.5%)'. Skips Total and footnotes."""
        ingredients = []
        for row in rows:
            label, value = row.get("label"), row.get("value")
            if not label or not value or label.lower() == "total":
                continue
            ingredients.append(f"{label} ({value})")
        return ingredients

    @staticmethod
    def _parse_allergens(
        rows: list[dict], ingredient_rows: list[dict]
    ) -> tuple[list[str], list[str], list[str], bool | str, bool | str]:
        """
        Returns (allergens, may_contain, warnings, vegetarian, vegan).

        - 'This product contains: Gluten, Oats' -> allergens ['gluten', 'oats']
        - 'May contain traces of Tree Nuts and Milk as ...' (wherever it appears)
          -> kept word for word in warnings, and the stated items go in may_contain
        - 'For allergens ... see ingredients highlighted in CAPITAL letters.'
          -> kept in warnings, and allergens are the capitalised words in the
          ingredient names (e.g. 'Wholegrain OATS' -> 'oats')
        """
        allergens: list[str] = []
        may_contain: list[str] = []
        warnings: list[str] = []
        vegetarian: bool | str = "unknown"
        vegan: bool | str = "unknown"

        for row in rows:
            label = (row.get("label") or "").lower()
            value = (row.get("value") or "").strip()
            if not value:
                continue
            lowered = value.lower()
            if "this product contains" in label:
                if lowered == "no allergens":
                    continue
                if lowered.startswith("for allergens"):
                    warnings.append(value)
                    allergens += [
                        word.lower()
                        for ingredient in ingredient_rows
                        for word in re.findall(r"\b[A-Z]{3,}\b", ingredient.get("label") or "")
                    ]
                elif lowered.startswith("may contain"):
                    warnings.append(value)
                    may_contain += _parse_may_contain(value)
                else:
                    allergens += [a.strip().lower() for a in value.split(",") if a.strip()]
            elif "suitable for" in label:
                suitable = {s.strip().lower() for s in value.split(",")}
                if "vegetarian" in suitable:
                    vegetarian = True
                if "vegan" in suitable:
                    vegan = True
            elif "please note" in label or lowered.startswith("may contain"):
                warnings.append(value)
                may_contain += _parse_may_contain(value)

        # Anything vegan is also vegetarian, even if the page only lists "Vegan"
        if vegan is True:
            vegetarian = True

        # De-duplicate, preserving order
        return (
            list(dict.fromkeys(allergens)),
            list(dict.fromkeys(may_contain)),
            list(dict.fromkeys(warnings)),
            vegetarian,
            vegan,
        )

    @staticmethod
    def _parse_category(food_types: list[str] | None) -> str | None:
        """The listing's 'Food Type' filter label. None if absent."""
        if not food_types:
            return None
        if len(food_types) > 1:
            raise ValueError(f"Product is in several food types: {food_types}")
        return food_types[0]

    @staticmethod
    def _parse_nutrition(rows: list[dict]) -> tuple[dict, dict, str | None]:
        """
        Values are shown as '<per 100g> / <per serving>', with a header row
        such as 'Per 100g / Typical Value per 23g bar'.
        Returns (per_100g, per_serving, serving header text)
        """
        per_100g: dict = {}
        per_serving: dict = {}
        if not rows:
            return per_100g, per_serving, None

        header = next(
            (r["value"] for r in rows if r.get("label") == "-" and r.get("value")),
            None,
        )
        if not header:
            raise ValueError("Nutrition table has no header row")
        first_col, _, serving_col = (part.strip() for part in header.partition("/"))
        if not re.fullmatch(r"per\s*100\s*g", first_col, re.IGNORECASE):
            raise ValueError(f"First nutrition column is not per 100g: {header!r}")
        # Some products only list per 100g, with no serving column.
        # By decision, a serving for these is 100g, so per serving == per 100g.
        has_serving = bool(serving_col)
        if not has_serving:
            serving_col = "100g"

        for row in rows:
            field = NUTRIENT_FIELDS.get((row.get("label") or "").strip().lower())
            value = row.get("value")
            if not field or not value:
                continue
            parts = value.split("/")
            per_100g[field] = _parse_number(parts[0])
            if not has_serving:
                per_serving[field] = per_100g[field]
            elif len(parts) > 1:
                per_serving[field] = _parse_number(parts[1])

        return per_100g, per_serving, serving_col

    @staticmethod
    def _parse_serving_size(
        serving_header: str | None, name: str | None, intro_text: str | None
    ) -> str | None:
        """
        Serving weight in grams, as a string.
        Taken from the nutrition header ('per 23g bar', 'per 1/2 15g bag').
        Otherwise from the name / intro text if they state exactly one weight
        ('Available in 6 x 23g pack'). Otherwise None.
        """
        if serving_header:
            m = re.search(
                r"(?:(\d+)\s*/\s*(\d+)\s+)?(\d+(?:\.\d+)?)\s*(kg|g)\b",
                serving_header,
                re.IGNORECASE,
            )
            if m:
                grams = float(m.group(3)) * (1000 if m.group(4).lower() == "kg" else 1)
                if m.group(1):
                    grams *= int(m.group(1)) / int(m.group(2))
                return _format_number(grams)

        text = f"{name or ''} {intro_text or ''}"
        weights = {
            float(w) * (1000 if unit.lower() == "kg" else 1)
            for w, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(kg|g)\b", text, re.IGNORECASE)
        }
        if len(weights) == 1:
            return _format_number(weights.pop())
        return None

    @staticmethod
    def _parse_age(age_filters: list[str] | None, page_title: str | None) -> str | None:
        """
        '12 months +' / '3 years' (listing age filter) -> '12+ Months' / '3+ Years'.
        Falls back to the page title ('... | 12m+ Toddler ... | Organix').
        Raises ValueError if a product sits under several age filters.
        """
        pattern = r"\b(\d+)\s*(m|months?|y|yrs?|years?)\b"
        if age_filters:
            if len(age_filters) > 1:
                raise ValueError(f"Product is in several age filters: {age_filters}")
            text = age_filters[0]
        elif page_title and (m := re.search(pattern + r"\s*\+", page_title, re.I)):
            text = m.group()
        else:
            return None
        m = re.search(pattern, text, re.IGNORECASE)
        if not m:
            return None
        unit = "Months" if m.group(2).lower().startswith("m") else "Years"
        return f"{m.group(1)}+ {unit}"


# ------------------------------------------------------------------- helpers


def _text(tag: Tag | None) -> str | None:
    if tag is None:
        return None
    return tag.get_text(" ", strip=True) or None


def _find_table(tables: dict[str, list[dict]], keyword: str) -> list[dict]:
    """Rows of the first table whose heading contains keyword (case-insensitive)"""
    for heading, rows in tables.items():
        if keyword in heading.lower():
            return rows
    return []


def _parse_may_contain(sentence: str) -> list[str]:
    """
    'May contain traces of Tree Nuts, Soya and Milk as this food is made in...'
    -> ['tree nuts', 'soya', 'milk']. Empty if the sentence doesn't fit.
    """
    m = re.match(
        r"may contain(?: traces of)?\s+(.+?)(?:\s+as\s+this\b|\.|$)", sentence.strip(), re.I
    )
    if not m:
        return []
    return [
        item.strip().lower()
        for item in re.split(r",|\band\b", m.group(1))
        if item.strip()
    ]


def _parse_number(value: str) -> float | None:
    """'15g' -> 15.0, '<0.01g' -> 0.01 (upper bound used), '' -> None"""
    m = re.search(r"\d+(?:\.\d+)?", value)
    return float(m.group()) if m else None


def _format_number(value: float) -> str:
    return f"{value:g}"
