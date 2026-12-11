import asyncio
import json
import logging
import re
from urllib.parse import urljoin

import aiohttp
from bs4 import BeautifulSoup, Tag
from tqdm import tqdm

from scrapers.base import BaseScraper
from scrapers.helpers import format_number, normalise_allergen, parse_number

logger = logging.getLogger(__name__)

# Cases and bundles repeat a single product, so they are not scraped
SKIP_RANGES = {"Bundle"}
# A dietary claim rather than a type of food, so it isn't used as the category
NON_CATEGORY_RANGES = {"Dairy free"}


class EllasKitchenScraper(BaseScraper):
    brand = "Ella's Kitchen"
    domain = "https://www.ellaskitchen.co.uk"
    shop_url = "https://www.ellaskitchen.co.uk/shop/all-products"
    # The shop page loads its product list from this endpoint (Craft CMS "Sprig")
    render_url = "https://www.ellaskitchen.co.uk/index.php?p=actions/sprig-core/components/render"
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
            shop_html = await self._fetch(session, self.shop_url)
            if shop_html is None:
                return []
            config = self._get_sprig_config(shop_html)

            # The default ordering isn't stable between pages, so the unfiltered
            # listing can repeat or miss products. Crawling every product range
            # as well makes sure nothing is missed.
            first = await self._fragment(session, config)
            if first is None:
                return []
            expected = self._get_total(first)
            links = await self._get_product_links(session, config)

            ranges: dict[str, list[str]] = {}
            for label, value in self._get_range_options(first):
                for url in await self._get_product_links(
                    session, config, [("productRanges[]", value)]
                ):
                    ranges.setdefault(url, []).append(label)
                    links.append(url)
            links = list(dict.fromkeys(links))
            if expected and len(links) < expected:
                logger.warning(f"Found {len(links)} products, the site says {expected}")

            skipped = [u for u in links if SKIP_RANGES & set(ranges.get(u, []))]
            links = [u for u in links if u not in skipped]
            logger.info(
                f"{len(links)} Ella's Kitchen products to scrape "
                f"({len(skipped)} cases and bundles skipped)"
            )

            products = []
            for url in tqdm(links, desc="Scraping Ella's Kitchen products", unit="product"):
                html = await self._fetch(session, url)
                if html is not None:
                    product = self._extract_raw_product(url, html)
                    product["range_filters"] = ranges.get(url, [])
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

    async def _fragment(
        self,
        session: aiohttp.ClientSession,
        config: str,
        extra: list[tuple[str, str]] | None = None,
    ) -> BeautifulSoup | None:
        """The product list the shop page loads for itself, as the page requests it"""
        params = [("sprig:config", config), *(extra or [])]
        try:
            async with session.get(
                self.render_url, params=params, headers={"HX-Request": "true"}
            ) as response:
                if response.status == 200:
                    return BeautifulSoup(await response.text(), "html.parser")
                logger.warning(f"Product list request failed: HTTP {response.status}")
        except Exception as e:
            logger.error(f"Error fetching product list: {e}")
        return None

    async def _get_product_links(
        self,
        session: aiohttp.ClientSession,
        config: str,
        extra: list[tuple[str, str]] | None = None,
    ) -> list[str]:
        """Collect product page URLs from every page of the (optionally filtered) list"""
        extra = extra or []
        soup = await self._fragment(session, config, extra)
        if soup is None:
            return []
        links = self._extract_product_links(soup)
        for page in range(2, self._get_last_page(soup) + 1):
            await asyncio.sleep(self.rate_limit_s)
            page_soup = await self._fragment(session, config, [*extra, ("page", str(page))])
            if page_soup is not None:
                links += self._extract_product_links(page_soup)
        return list(dict.fromkeys(links))

    @staticmethod
    def _get_sprig_config(shop_html: str) -> str:
        """The signed value the shop page sends to load its product list"""
        element = BeautifulSoup(shop_html, "html.parser").find(id="sprig-main-el")
        if element is None or not element.get("data-hx-vals"):
            raise ValueError("Could not find the product list configuration on the shop page")
        return json.loads(element["data-hx-vals"])["sprig:config"]

    def _extract_product_links(self, soup: BeautifulSoup) -> list[str]:
        links = []
        for anchor in soup.find_all("a", href=True):
            url = urljoin(self.domain, anchor["href"])
            if re.fullmatch(re.escape(self.domain) + r"/shop/[^/?#]+", url) and not url.endswith(
                "/all-products"
            ):
                links.append(url)
        return list(dict.fromkeys(links))

    @staticmethod
    def _get_last_page(soup: BeautifulSoup) -> int:
        pages = [
            int(a["s-val:page"])
            for a in soup.find_all("a", attrs={"s-val:page": True})
            if a["s-val:page"].isdigit()
        ]
        return max(pages, default=1)

    @staticmethod
    def _get_total(soup: BeautifulSoup) -> int | None:
        text = soup.find(string=re.compile(r"\d+\s+Products? Found"))
        return int(re.search(r"\d+", text).group()) if text else None

    @staticmethod
    def _get_range_options(soup: BeautifulSoup) -> list[tuple[str, str]]:
        """Product range filter options as (label, value)"""
        select = soup.find("select", attrs={"name": "productRanges[]"})
        if select is None:
            return []
        return [
            (_clean(o), o["value"]) for o in select.find_all("option") if o.get("value")
        ]

    def _extract_raw_product(self, url: str, html: str) -> dict:
        """Pull text from the page exactly as found. No interpretation."""
        soup = BeautifulSoup(html, "html.parser")
        details = soup.select_one(".product-info__details")

        raw = {
            "url": url,
            "page_title": soup.title.get_text(strip=True) if soup.title else None,
            "ages": [],
            "tagline": None,
            "descriptor": None,
            "paragraphs": [],
            "ingredient_paragraphs": [],
            "ingredient_bold": [],
            "dietary": [],
            "nutrition_tables": [],
            "image_url": None,
        }

        if details is not None:
            raw["ages"] = [
                text for a in details.select("p.product-age-range a") if (text := _clean(a))
            ]
            raw["tagline"] = _clean(details.find("h3"))
            raw["descriptor"] = _clean(details.find("h4"))
            raw["paragraphs"] = [
                text
                for p in details.find_all("p", recursive=False)
                if "product-age-range" not in (p.get("class") or [])
                if (text := _clean(p))
            ]

            ingredients = self._accordion(details, "ingredients")
            if ingredients is not None:
                raw["ingredient_paragraphs"] = [
                    text for p in ingredients.find_all("p") if (text := _clean(p))
                ]
                raw["ingredient_bold"] = [
                    text for b in ingredients.find_all(["strong", "b"]) if (text := _clean(b))
                ]

            dietary = self._accordion(details, "dietary requirements")
            if dietary is not None:
                raw["dietary"] = [text for p in dietary.find_all("p") if (text := _clean(p))]

            for table in details.select("table.product-nutrition__table"):
                raw["nutrition_tables"].append(
                    [
                        [_clean(cell, " ") or "" for cell in row.find_all(["th", "td"])]
                        for row in table.find_all("tr")
                    ]
                )

        image = soup.select_one(".product-gallery-image--main img")
        if image is not None:
            src = image.get("src") or image.get("data-src")
            raw["image_url"] = urljoin(self.domain, src) if src else None
        if raw["image_url"] is None:
            og = soup.find("meta", property="og:image")
            raw["image_url"] = og["content"] if og and og.get("content") else None
        return raw

    @staticmethod
    def _accordion(details: Tag, title: str) -> Tag | None:
        """The content of the accordion section with this heading"""
        for accordion in details.find_all("div", class_="accordion"):
            header = accordion.find("div", class_="accordion__header")
            if header is not None and _clean(header).lower() == title:
                return accordion.find("div", class_="accordion__content")
        return None

    # --------------------------------------------------------------- normalise

    def normalise(self, product: dict) -> dict:
        """
        Return a cleaned version of the extracted product information
        Raises ValueError when product cannot be cleaned
        """
        url = product.get("url")
        name = self._parse_name(product)
        if not url or not name:
            raise ValueError("Product is missing a url or name")

        tables = product.get("nutrition_tables") or []
        if len(tables) != 1:
            raise ValueError(f"Expected one nutrition table, found {len(tables)}")
        serving_size_g = self._parse_serving_size(product.get("descriptor"))
        per_100g, per_serving, serving_size_g = self._parse_nutrition(
            tables[0], serving_size_g
        )

        dietary = {d.lower() for d in product.get("dietary") or []}
        vegan: bool | str = True if "vegan" in dietary else "unknown"
        # Anything vegan is also vegetarian
        vegetarian: bool | str = True if "vegetarian" in dietary or vegan is True else "unknown"

        paragraphs = product.get("paragraphs") or []
        # Promotional paragraphs can come first; the product's own starts 'hello, I'm...'
        description = next(
            (p for p in paragraphs if p.lower().startswith("hello")),
            paragraphs[0] if paragraphs else None,
        )
        ingredients, may_contain = self._parse_ingredients(product.get("ingredient_paragraphs"))

        return {
            "id": f"ellas-kitchen-{url.rstrip('/').split('/')[-1]}",
            "brand": self.brand,
            "name": name,
            "source": "scraped",
            "serving_size_g": serving_size_g,
            "age": self._parse_age(product.get("ages")),
            "url": url,
            "description": description,
            "image_url": product.get("image_url"),
            "category": self._parse_category(product.get("range_filters")),
            "ingredients": ingredients,
            "allergens": self._parse_allergens(product.get("ingredient_bold")),
            "may_contain": may_contain,
            "warnings": [],
            "vegetarian": vegetarian,
            "vegan": vegan,
            "per_serving": per_serving,
            "per_100g": per_100g,
        }

    @staticmethod
    def _parse_name(product: dict) -> str | None:
        """'Apple Puree | Baby Food Pouch | Ella's Kitchen' -> 'Apple Puree'"""
        # Offer pages are titled 'Offer| Buy Cheesy Veg Waves Kids Snack | Ella's Kitchen'
        segments = [s.strip() for s in (product.get("page_title") or "").split("|")]
        segments = [re.sub(r"^Buy\s+", "", s) for s in segments if s.lower() != "offer"]
        title = segments[0] if segments else ""
        if title and title != "Ella's Kitchen":
            return title
        return product.get("descriptor") or None

    @staticmethod
    def _parse_ingredients(paragraphs: list[str] | None) -> tuple[list[str], list[str]]:
        """
        Items are separated by ' | ' in one paragraph, or each have a paragraph.
        Footnotes ('*I have no organic certification') aren't ingredients, and
        'I may contain gluten + soya' gives the may-contain allergens.
        Returns (ingredients, may_contain)
        """
        ingredients, may_contain = [], []
        for paragraph in paragraphs or []:
            for item in (i.strip("\ufeff \t") for i in paragraph.split("|")):
                if not item:
                    continue
                m = re.match(r"I may (?:contain|contact)\s+(.*)", item, re.IGNORECASE)
                if m:
                    parts = re.split(r",|\+|\band\b", m.group(1).rstrip(". "))
                    may_contain += [a for part in parts if (a := normalise_allergen(part))]
                elif not item.startswith("*"):
                    ingredients.append(item)
        return ingredients, list(dict.fromkeys(may_contain))

    @staticmethod
    def _parse_allergens(bold: list[str] | None) -> list[str]:
        """Allergens are shown in bold within the ingredients, e.g. 'yoghurt (**milk**)'"""
        allergens = [
            name
            for text in bold or []
            for part in text.split(",")
            if (name := normalise_allergen(part))
        ]
        return list(dict.fromkeys(allergens))

    @staticmethod
    def _parse_age(ages: list[str] | None) -> str | None:
        """
        '6 months +' -> '6+ Months', '7 - 9 months' -> '7+ Months', '3 years +' -> '3+ Years'.
        A product can list several ages: the lowest is used.
        """
        found = []
        for text in ages or []:
            m = re.search(r"(\d+)(?:\s*-\s*\d+)?\s*(month|year)s?", text, re.IGNORECASE)
            if not m:
                raise ValueError(f"Unrecognised age: {text!r}")
            number, unit = int(m.group(1)), m.group(2).lower()
            found.append((number * (12 if unit == "year" else 1), number, unit))
        if not found:
            return None
        _, number, unit = min(found)
        return f"{number}+ {unit.title()}s"

    @staticmethod
    def _parse_category(ranges: list[str] | None) -> str | None:
        """
        The shop's product range, e.g. 'Yogurts'. Where a product is in several, the
        first in the site's filter order is used (a stop-gap until categories are
        consolidated).
        """
        types = [r for r in ranges or [] if r not in NON_CATEGORY_RANGES]
        return types[0] if types else None

    @staticmethod
    def _parse_serving_size(descriptor: str | None) -> str | None:
        """
        The nutrition table's second column is 'Per Pack'. The pack weight is only
        stated in the product descriptor ('... pouch 6+ months 70g'), so it's used when
        it gives exactly one weight and isn't a multipack ('6 x 90g').
        """
        if not descriptor:
            return None
        # A multipack ('4 x 80g'): the table's column is per single pot/bag, so 80g
        multipack = re.findall(r"\d+\s*x\s*(\d+(?:\.\d+)?)\s*g\b", descriptor, re.IGNORECASE)
        if len(multipack) == 1:
            return format_number(float(multipack[0]))
        if re.search(r"\d\s*x\s*\d", descriptor, re.IGNORECASE):
            return None
        weights = {
            float(w) * (1000 if unit.lower() == "kg" else 1)
            for w, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(kg|g)\b", descriptor, re.IGNORECASE)
        }
        return format_number(weights.pop()) if len(weights) == 1 else None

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
    def _parse_nutrition(
        cls, rows: list[list[str | None]], serving_size_g: str | None
    ) -> tuple[dict, dict, str | None]:
        """
        Columns are normally 'Per 100g' and 'Per Pack'. Energy shows both units in one
        cell ('210KJ 50Kcal'), and only the kcal figure is used.

        Some products only have a 'Per Pack' column. That is only usable when the pack
        is stated as 100g (in the descriptor), as then per pack is per 100g.

        Returns (per_100g, per_serving, serving size in grams as a string)
        """
        rows = [[cell or "" for cell in row] for row in rows if any(row)]
        header = [cell.strip().lower() for cell in rows[0]] if rows else []
        per_pack_only = (
            len(header) == 2 and re.fullmatch(r"per\s*(pack|pot|pouch)", header[1]) is not None
        )
        if per_pack_only:
            if serving_size_g != "100":
                raise ValueError(
                    f"Nutrition is per pack only and the pack isn't stated as 100g: {rows[:1]}"
                )
            serving_size_g = "100"
        elif len(header) < 2 or not re.fullmatch(r"per\s*100\s*g", header[1]):
            raise ValueError(f"Second nutrition column is not per 100g: {rows[:1]}")
        has_serving = len(header) > 2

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
            if per_pack_only:
                per_serving[field] = per_100g[field]
            elif has_serving and len(row) > 2:
                per_serving[field] = value(row[2], field)
        if not per_100g:
            raise ValueError("Nutrition table has no recognised nutrients")
        return per_100g, per_serving, serving_size_g


# ------------------------------------------------------------------- helpers


def _clean(tag: Tag | None, separator: str = "") -> str | None:
    """Text of a tag with whitespace collapsed. None if there is none."""
    if tag is None:
        return None
    return re.sub(r"\s+", " ", tag.get_text(separator)).strip() or None
