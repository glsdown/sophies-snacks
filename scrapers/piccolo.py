import asyncio
import json
import logging
import re

import aiohttp
from bs4 import BeautifulSoup
from tqdm import tqdm

from scrapers.base import BaseScraper, NutritionalInformation
from scrapers.helpers import normalise_allergen, format_number, parse_number

logger = logging.getLogger(__name__)


class PiccoloScraper(BaseScraper):
    brand = "Piccolo"
    # Ages the site doesn't state, given by the owner (product URL -> age)
    AGE_OVERRIDES = {
        "https://www.mylittlepiccolo.com/products/babies/piccolo-organic-strawberry-fruit-crisplets/": "18+ Months",
    }
    domain = "https://www.mylittlepiccolo.com"
    # "Browse all" for each age group. (The Finger Foods category page itself is empty in the
    # raw HTML, but its products are in Browse All.) Accessories, clothing and bundles are in
    # here too: they have no nutrition table so they fail normalisation.
    listing_urls = [
        "https://www.mylittlepiccolo.com/product-category/babies/",
        "https://www.mylittlepiccolo.com/product-category/kids/",
    ]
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
            listing: dict[str, dict] = {}
            for url in self.listing_urls:
                html = await self._fetch(session, url)
                if html is None:
                    raise RuntimeError(f"Could not fetch {url}")
                for item in self._parse_listing(html):
                    listing.setdefault(item["url"], item)
                await asyncio.sleep(self.rate_limit_s)

            # Multipacks are skipped
            skipped = [i["listing_name"] for i in listing.values() if "multipack" in i["listing_name"].lower()]
            if skipped:
                logger.info(f"Skipping {len(skipped)} Piccolo multipacks: {skipped}")
            items = [i for i in listing.values() if "multipack" not in i["listing_name"].lower()]

            products = []
            for item in tqdm(items, desc="Scraping Piccolo products", unit="product"):
                html = await self._fetch(session, item["url"])
                if html is not None:
                    products.append(self._extract_raw_product(item, html))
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

    @staticmethod
    def _parse_listing(html: str) -> list[dict]:
        """Product links and names on a listing page"""
        soup = BeautifulSoup(html, "html.parser")
        items = []
        for div in soup.find_all("div", class_="products__item"):
            link = div.find("a", href=True)
            if not link:
                continue
            title = div.find("div", class_="products__item-title")
            items.append(
                {
                    "url": link["href"],
                    "listing_name": title.get_text(strip=True) if title else "",
                }
            )
        return items

    @staticmethod
    def _extract_raw_product(item: dict, html: str) -> dict:
        """Capture the product page as raw strings"""
        soup = BeautifulSoup(html, "html.parser")

        h1 = soup.find("h1")
        og_image = soup.find("meta", property="og:image")
        tags = soup.find("div", class_="hero-product__content-tags")
        description = soup.find("div", class_="hero-product__content-text")

        # Breadcrumb names from the page's JSON-LD
        breadcrumb: list[str] = []
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or "")
            except json.JSONDecodeError:
                continue
            for node in data.get("@graph", [data]) if isinstance(data, dict) else data:
                if isinstance(node, dict) and node.get("@type") == "BreadcrumbList":
                    breadcrumb = [
                        (e.get("item") or e).get("name", "") if isinstance(e.get("item") or e, dict) else ""
                        for e in node.get("itemListElement", [])
                    ]

        # Ingredients and nutrition: one "split" block per product table
        splits = []
        for split in soup.find_all("div", class_="c-product__nutrition-split"):
            ingredients = split.select_one(".c-product__nutrition-split-left .content p")
            heading = split.select_one(".c-product__nutrition-split-right h3")
            splits.append(
                {
                    "ingredients": ingredients.get_text(" ", strip=True) if ingredients else None,
                    "allergens_underlined": [
                        e.get_text(strip=True)
                        for e in (ingredients.find_all(["u", "span"]) if ingredients else [])
                        if e.name == "u" or "underline" in (e.get("style") or "")
                    ],
                    "nutrition_heading": heading.get_text(" ", strip=True) if heading else None,
                    "nutrition_rows": [
                        [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
                        for tr in split.select(".c-product__nutrition-split-right table tr")
                    ],
                }
            )

        # Accordion sections: the icons under "Dietary Requirements" (alt text)
        dietary: list[str] = []
        container = soup.find("div", class_="c-product-accordion__container")
        if container:
            headers = container.find_all("div", class_="c-product-accordion__header")
            bodies = container.find_all("div", class_="c-product-accordion__body")
            for header, body in zip(headers, bodies):
                if "dietary requirements" in header.get_text().lower():
                    dietary = [img.get("alt", "").strip() for img in body.find_all("img")]

        return {
            "url": item["url"],
            "listing_name": item["listing_name"],
            "name": h1.get_text(" ", strip=True) if h1 else None,
            "image_url": og_image["content"] if og_image else None,
            "breadcrumb": breadcrumb,
            "age_tags": [t.get_text(" ", strip=True) for t in tags.find_all("div", class_="tag")] if tags else [],
            "description": description.get_text(" ", strip=True) if description else None,
            "splits": splits,
            "dietary": dietary,
        }

    # --------------------------------------------------------------- normalise

    def normalise(self, product: dict) -> dict:
        """
        Return a cleaned version of the extracted product information
        Raises ValueError when product cannot be cleaned
        """
        url = product.get("url")
        name = product.get("name") or product.get("listing_name")
        if not url or not name:
            raise ValueError("Product is missing a url or name")

        splits = product.get("splits") or []
        if len(splits) != 1:
            raise ValueError(f"Expected one ingredients and nutrition block, found {len(splits)}")
        split = splits[0]

        info, serving_size = self._parse_nutrition(split.get("nutrition_heading"), split.get("nutrition_rows") or [])
        ingredients, may_contain, footnotes = self._parse_ingredients(split.get("ingredients"))

        dietary = {d.lower() for d in product.get("dietary") or []}
        vegan: bool | str = True if "vegan" in dietary else "unknown"
        # Anything vegan is also vegetarian
        vegetarian: bool | str = True if "vegetarian" in dietary or vegan is True else "unknown"

        if serving_size is None:
            # Only per 100g is given: the serving is taken as 100g, so per serving is per 100g
            per_100g, per_serving, serving_size = info, info, "100"
        else:
            # Only a per portion table is given
            per_100g, per_serving = NutritionalInformation(), info

        return {
            "id": f"piccolo-{url.rstrip('/').split('/')[-1]}",
            "brand": self.brand,
            "name": name,
            "source": "scraped",
            "serving_size_g": serving_size,
            "age": self._parse_age(product.get("age_tags"), name) or self.AGE_OVERRIDES.get(url),
            "url": url,
            "description": product.get("description") or None,
            "image_url": product.get("image_url"),
            "category": self._parse_category(product.get("breadcrumb")),
            "ingredients": ingredients,
            "allergens": self._parse_allergens(split.get("allergens_underlined")),
            "may_contain": may_contain,
            "warnings": footnotes,
            "vegetarian": vegetarian,
            "vegan": vegan,
            "per_serving": per_serving,
            "per_100g": per_100g,
        }

    @staticmethod
    def _parse_age(tags: list[str] | None, name: str | None = None) -> str | None:
        """
        '6 Months +' -> '6+ Months', '1 Year +' -> '1+ Years'. The lowest listed is used.
        Without a tag, an age stated in the name ('... 4x90g (3yrs+)') -> '3+ Years'.
        """
        if not tags and name and (m := re.search(r"\((\d+)\s*yrs?\+?\)", name, re.IGNORECASE)):
            return f"{m.group(1)}+ Years"
        found = []
        for text in tags or []:
            m = re.search(r"(\d+)\s*(month|year)s?", text, re.IGNORECASE)
            if not m:
                raise ValueError(f"Unrecognised age: {text!r}")
            number, unit = int(m.group(1)), m.group(2).lower()
            found.append((number * (12 if unit == "year" else 1), number, unit))
        if not found:
            return None
        _, number, unit = min(found)
        return f"{number}+ {unit.title()}s"

    @staticmethod
    def _parse_category(breadcrumb: list[str] | None) -> str | None:
        """
        'Home > Products > Pouches > Product' -> 'Pouches'. Products with no sub-category
        (the breadcrumb goes straight to 'Babies' or 'Kids') have none.
        """
        names = breadcrumb or []
        category = names[2] if len(names) > 3 else None
        return category if category and category not in ("Babies", "Kids") else None

    # Allergen names looked for in the underlined text, e.g. 'Organic Whole Milk Yoghurt (50%)'
    # -> 'milk'. Only a word the phrase itself states is used.
    ALLERGEN_WORDS = {
        "milk": r"\bmilk\b|\bcheese\b|\bcheddar\b|\bparmigiano\b",
        "wheat": r"\bwheat\b",
        "gluten": r"\bgluten\b",
        "egg": r"\beggs?\b",
        "celery": r"\bcelery\b",
        "almond": r"\balmonds?\b",
        "hazelnut": r"\bhazelnuts?\b",
        "tree nuts": r"\btree nuts?\b",
        "peanut": r"\bpeanuts?\b",
        "soy": r"\bsoy[a]?\b",
        "oat": r"\boat",
        "mustard": r"\bmustard\b",
        "sesame": r"\bsesame\b",
    }

    @classmethod
    def _parse_allergens(cls, underlined: list[str] | None) -> list[str]:
        """
        'All allergens are underlined'. Each underlined phrase becomes the allergen names it
        states ('Organic Whole Milk Yoghurt (50%)' -> 'milk'); a phrase that states none is kept
        dropped (a phrase like 'Organic Bananas (35%)'). 'gluten free' does not state gluten, and
        text from 'May contain' on belongs to may_contain.
        """
        allergens: list[str] = []
        for text in underlined or []:
            text = re.split(r"\bmay contain\b", text, flags=re.IGNORECASE)[0]
            text = re.sub(r"gluten[\s-]*free", "", text, flags=re.IGNORECASE)
            found = [n for n, pattern in cls.ALLERGEN_WORDS.items() if re.search(pattern, text, re.IGNORECASE)]
            # An underlined phrase that states no allergen ('Organic Bananas (35%)') is dropped
            found = [normalise_allergen(n) for n in found]
            allergens += [n for n in found if n not in allergens]
        return allergens

    @staticmethod
    def _parse_ingredients(text: str | None) -> tuple[list[str], list[str], list[str]]:
        """
        'A (2%), B, May contain traces of nuts and gluten. All allergens are underlined.'
        -> (['A (2%)', 'B'], ['nuts', 'gluten'], [])
        """
        if not text:
            raise ValueError("Product has no ingredients")
        text = re.sub(r"all allergens are underlined\.?", "", text, flags=re.IGNORECASE)

        may_contain: list[str] = []
        m = re.search(r"\bmay contain\b(.*?)(?=\.|\bcontains\b|$)\.?", text, re.IGNORECASE)
        if m:
            text = text[: m.start()] + text[m.end() :]
            stated = re.sub(r"^\s*(traces of)?", "", m.group(1), flags=re.IGNORECASE)
            # Piccolo prints 'peanuts nuts' for "peanuts and nuts"
            stated = stated.replace("peanuts nuts", "peanuts, nuts")
            may_contain = [n for i in re.split(r",|&|\band\b", stated) if (n := normalise_allergen(i))]

        items, depth, current = [], 0, ""
        for char in text:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            if char == "," and depth == 0:
                items.append(current)
                current = ""
            else:
                current += char
        items.append(current)
        cleaned = [re.sub(r"^(ingredients\s*:\s*)?[-\s]*", "", re.sub(r"\s+", " ", i).strip(" ."), flags=re.IGNORECASE) for i in items]
        cleaned = [i for i in cleaned if i]
        # Items starting with '*' are footnotes to the list ('*per 100g of melties')
        ingredients = [i for i in cleaned if not i.startswith("*")]
        footnotes = [i for i in cleaned if i.startswith("*")]
        if not ingredients:
            raise ValueError("Product has no ingredients")
        return ingredients, may_contain, footnotes

    @staticmethod
    def _parse_nutrition(
        heading: str | None, rows: list[list[str]]
    ) -> tuple[NutritionalInformation, str | None]:
        """
        Returns the nutrition and the serving size in g, which is None when the table is per 100g.

        The table's basis is in its header row ('Per 100g', 'Per serving (100g)', 'Per Portion
        (5g 8 Puffs)', or 'Per Pouch | 100g' where the second cell is the value column's 100g)
        or, when there is no header row, in the heading.
        """
        header = ""
        if rows and (len(rows[0]) == 1 or rows[0][-1].strip().lower() == "100g"):
            header = " ".join(rows[0])
            rows = rows[1:]
        basis = re.search(r"(\d+(?:\.\d+)?)\s*(g|ml)\b", header or heading or "", re.IGNORECASE)
        if not basis:
            raise ValueError(f"Could not tell what the nutrition table is per: {header or heading!r}")
        amount, unit = float(basis.group(1)), basis.group(2).lower()
        if unit == "ml":
            raise ValueError("Nutrition is per 100ml, not per 100g")

        fields = {
            "fat": "fat",
            "saturates": "saturates",
            "carbohydrate": "carbohydrates",
            "carbohydrates": "carbohydrates",
            "sugars": "sugar",
            "fibre": "fibre",
            "protein": "protein",
            "salt": "salt",
        }
        info = NutritionalInformation()
        for row in rows:
            if len(row) != 2:
                continue  # footnotes
            label = re.sub(r"\(.*?\)|\*|of which", "", row[0], flags=re.IGNORECASE).strip().lower()
            value = row[1]
            if label == "energy":
                # 'Energy (kcal) | 70', 'Energy | (kcal) 70' or 'Energy | 293kJ/70kcal'; kJ rows are skipped
                m = re.search(r"([\d.]+)\s*kcal", value, re.IGNORECASE) or re.search(r"kcal\)?\s*([\d.]+)", row[0] + " " + value, re.IGNORECASE)
                if m:
                    info.kcal = float(m.group(1))
            elif label in fields and not re.search(r"\(mg\)|\(µg\)", row[0] + value, re.IGNORECASE):
                setattr(info, fields[label], parse_number(re.sub(r"^\(\w+\)\*?", "", value.strip())))

        if info.kcal is None:
            raise ValueError("Nutrition table has no kcal value")
        return info, (None if amount == 100 else format_number(amount))
