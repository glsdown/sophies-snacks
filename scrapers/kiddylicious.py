import asyncio
import logging
import re
from urllib.parse import quote, urljoin

import aiohttp
from bs4 import BeautifulSoup
from tqdm import tqdm

from scrapers.base import BaseScraper
from scrapers.helpers import format_number, normalise_allergen, parse_number

logger = logging.getLogger(__name__)

FILTER_GROUPS = ("product-range", "dietary-needs")


class KiddyliciousScraper(BaseScraper):
    brand = "Kiddylicious"
    domain = "https://www.kiddylicious.com"
    listing_url = "https://www.kiddylicious.com/gb/get-know-our-yummy-range"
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
            html = await self._fetch(session, self.listing_url)
            if html is None:
                return []
            links = await self._get_product_links(session)
            logger.info(f"Found {len(links)} Kiddylicious product links")

            filters = {}
            for group, options in self._get_filter_options(html).items():
                filters[group] = {}
                for label, query in options:
                    await asyncio.sleep(self.rate_limit_s)
                    for url in await self._get_product_links(session, query):
                        filters[group].setdefault(url, []).append(label)

            products = []
            for url in tqdm(links, desc="Scraping Kiddylicious products", unit="product"):
                html = await self._fetch(session, url)
                if html is not None:
                    product = self._extract_raw_product(url, html)
                    product["range_filters"] = filters["product-range"].get(url, [])
                    product["dietary_filters"] = filters["dietary-needs"].get(url, [])
                    product["age_filters"] = filters["age"].get(url, [])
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
        return list(dict.fromkeys(links))

    def _extract_product_links(self, soup: BeautifulSoup) -> list[str]:
        links = []
        for card in soup.find_all(class_="app-card"):
            for anchor in card.find_all("a", href=True):
                if "/gb/get-know-our-yummy-range/" in anchor["href"]:
                    links.append(urljoin(self.domain, anchor["href"]))
        return list(dict.fromkeys(links))

    @staticmethod
    def _get_last_page(soup: BeautifulSoup) -> int:
        """Return the 0-based index of the last listing page"""
        pages = [
            int(m.group(1))
            for pager in soup.find_all(class_=lambda c: c and "pager" in c)
            for a in pager.find_all("a", href=True)
            if (m := re.search(r"page=(\d+)", a["href"]))
        ]
        return max(pages, default=0)

    @staticmethod
    def _get_filter_options(listing_html: str) -> dict[str, list[tuple[str, str]]]:
        """
        Filter checkboxes on the listing page, as {group: [(label, query string)]}.
        e.g. {'product-range': [('Wafers', 'product-range%5B34%5D=34')],
              'age': [('6+ months', 'age=22')]}
        """
        soup = BeautifulSoup(listing_html, "html.parser")
        options: dict[str, list[tuple[str, str]]] = {g: [] for g in FILTER_GROUPS}
        options["age"] = [
            (
                link.get_text(" ", strip=True),
                f"age={link['data-bef-value']}",
            )
            for link in soup.select(".form-item-age a.bef-link")
            if link.get("data-bef-value") not in (None, "All")
        ]
        for box in soup.find_all("input", type="checkbox"):
            name, value = box.get("name") or "", box.get("value") or ""
            group = name.split("[", 1)[0]
            if group not in options or value == "All":
                continue
            label = soup.find("label", attrs={"for": box.get("id")})
            if label:
                options[group].append(
                    (label.get_text(" ", strip=True), f"{quote(name, safe='')}={value}")
                )
        return options

    def _extract_raw_product(self, url: str, html: str) -> dict:
        """Pull text from the page exactly as found. No interpretation."""
        soup = BeautifulSoup(html, "html.parser")

        content = soup.select_one(".app-product-detail__content")
        heading = content.find("h1") if content else None
        paragraphs = (
            [p.get_text(" ", strip=True) for p in content.select(".app-wysiwyg p")]
            if content
            else []
        )

        ingredients_text = None
        for details in soup.find_all("details", class_="app-expandable"):
            title = details.find("h3")
            if title and title.get_text(strip=True).lower() == "ingredients":
                body = details.select_one(".app-expandable__content")
                ingredients_text = body.get_text(" ", strip=True) if body else None

        tables = []
        for table in soup.select(".app-product-detail__nutritions table"):
            headers = [th.get_text(" ", strip=True) for th in table.select("thead th")]
            rows = [
                [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                for tr in table.select("tbody tr")
            ]
            tables.append({"headers": headers, "rows": rows})

        allergens_div = soup.select_one(".app-product-detail__allergens")
        allergen_paragraphs = (
            [p.get_text(" ", strip=True) for p in allergens_div.find_all("p")]
            if allergens_div
            else []
        )

        notice = soup.find(string=lambda s: s and "Please refer to the product label" in s)

        image_url = None
        detail = soup.select_one(".app-product-detail")
        if detail and (img := detail.find("img", src=True)):
            image_url = urljoin(self.domain, img["src"])

        return {
            "url": url,
            "page_title": soup.title.get_text(strip=True) if soup.title else None,
            "name": heading.get_text(" ", strip=True) if heading else None,
            "paragraphs": paragraphs,
            "ingredients_text": ingredients_text,
            "nutrition_tables": tables,
            "allergen_paragraphs": allergen_paragraphs,
            "notice": notice.strip() if notice else None,
            "image_url": image_url,
        }

    # --------------------------------------------------------------- normalise

    def normalise(self, product: dict) -> dict:
        """
        Return a cleaned version of the extracted product information
        Raises ValueError when product cannot be cleaned
        """
        url = product.get("url")
        if not url or not product.get("name"):
            raise ValueError("Product is missing a url or name")

        tables = product.get("nutrition_tables") or []
        if len(tables) != 1:
            raise ValueError(f"Expected one nutrition table, found {len(tables)}")
        per_100g, per_serving, serving_size_g = self._parse_nutrition(tables[0])

        dietary = {d.lower() for d in product.get("dietary_filters") or []}
        vegan: bool | str = True if "vegan" in dietary else "unknown"
        # Anything vegan is also vegetarian
        vegetarian: bool | str = True if "vegetarian" in dietary or vegan is True else "unknown"

        allergens, may_contain, allergen_notes = self._parse_allergens(
            product.get("allergen_paragraphs")
        )

        description = " ".join(
            p
            for p in product.get("paragraphs") or []
            if p and not p.lower().startswith("other available flavours")
        )

        return {
            "id": f"kiddylicious-{url.rstrip('/').split('/')[-1]}",
            "brand": self.brand,
            "name": product["name"],
            "source": "scraped",
            "serving_size_g": serving_size_g,
            "age": self._parse_age(product.get("age_filters")),
            "url": url,
            "description": description or None,
            "image_url": product.get("image_url"),
            "category": self._parse_category(product.get("range_filters")),
            "ingredients": self._split_ingredients(product.get("ingredients_text")),
            "allergens": allergens,
            "may_contain": list(
                dict.fromkeys(
                    may_contain
                    + self._inline_may_contain(product.get("ingredients_text"))
                )
            ),
            "warnings": allergen_notes + self._parse_warnings(product.get("notice")),
            "vegetarian": vegetarian,
            "vegan": vegan,
            "per_serving": per_serving,
            "per_100g": per_100g,
        }

    @staticmethod
    def _parse_age(age_filters: list[str] | None) -> str | None:
        """
        The listing's age filter label: '6+ months' -> '6+ Months', '3+ years' -> '3+ Years'.
        None if absent. Raises ValueError if a product sits under several ages.
        """
        if not age_filters:
            return None
        if len(age_filters) > 1:
            raise ValueError(f"Product is in several age filters: {age_filters}")
        m = re.search(r"(\d+)\s*\+?\s*(month|year)s?", age_filters[0], re.IGNORECASE)
        if not m:
            raise ValueError(f"Unrecognised age filter: {age_filters[0]!r}")
        return f"{m.group(1)}+ {m.group(2).title()}s"

    @staticmethod
    def _parse_category(ranges: list[str] | None) -> str | None:
        """The listing's 'product range' filter label, e.g. 'Wafers'"""
        if not ranges:
            return None
        if len(ranges) > 1:
            raise ValueError(f"Product is in several product ranges: {ranges}")
        return ranges[0]

    @staticmethod
    def _parse_allergens(paragraphs: list[str] | None) -> tuple[list[str], list[str], list[str]]:
        """
        'Gluten, Milk, Egg*, Nuts*' with the footnote
        '* May contain due to allergen being handled in the production facility'
        -> allergens ['gluten', 'milk'], may_contain ['egg', 'nuts'],
           notes ['May contain due to allergen being handled in the production facility']
        Products with no allergens block give three empty lists.
        """
        allergens: list[str] = []
        may_contain: list[str] = []
        notes: list[str] = []
        for paragraph in paragraphs or []:
            text = paragraph.strip()
            if not text:
                continue
            if text.startswith("*"):
                notes.append(text.lstrip("* ").strip())
                continue
            text = re.sub(r"^contains:?\s*", "", text, flags=re.IGNORECASE)
            if text.lower().rstrip(".") == "no allergens":
                continue
            for item in text.split(","):
                name = item.strip().rstrip(".")
                if not name:
                    continue
                target = may_contain if "*" in name else allergens
                if cleaned := normalise_allergen(name):
                    target.append(cleaned)
        return (
            list(dict.fromkeys(allergens)),
            list(dict.fromkeys(may_contain)),
            list(dict.fromkeys(notes)),
        )

    @staticmethod
    def _parse_warnings(notice: str | None) -> list[str]:
        """Keep the page's own advice to check the label, word for word"""
        if not notice:
            return []
        m = re.search(r"Please refer to the product label[^.]*\.", notice)
        return [m.group() if m else notice]

    @staticmethod
    def _inline_may_contain(text: str | None) -> list[str]:
        """
        '..., thiamin (vitamin B1). May contain egg, almond and milk' -> ['egg', 'almond', 'milk'].
        Only short phrases are used ('other cereals containing gluten' is skipped).
        """
        m = re.search(r"\bmay contain\b(.*)$", text or "", flags=re.IGNORECASE)
        if not m:
            return []
        parts = re.split(r",|&|\band\b", m.group(1))
        names = [normalise_allergen(part) for part in parts]
        return [n for n in names if n and len(n.split()) <= 2]

    @staticmethod
    def _split_ingredients(text: str | None) -> list[str]:
        """'Rice flour (75%), tapioca starch, ...' -> list, splitting only on top-level commas"""
        if not text:
            return []
        # A trailing "May contain ..." is an allergen note, not an ingredient
        # (the allergen notes on the page fill may_contain)
        text = re.split(r"[.\s]*\bmay contain\b", text, maxsplit=1, flags=re.IGNORECASE)[0]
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
        return [i for i in items if i]

    @staticmethod
    def _nutrient_field(label: str) -> str | None:
        label = re.sub(r"\s+", " ", label).strip().lower()
        if label == "energy (kcal)":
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
    def _parse_nutrition(cls, table: dict) -> tuple[dict, dict, str | None]:
        """
        Columns are 'per 100g' and, usually, 'per 4g pack'.
        Returns (per_100g, per_serving, serving size in grams as a string)
        """
        headers = table.get("headers") or []
        if len(headers) < 2 or not re.fullmatch(
            r"per\s*100\s*g", headers[1].strip(), re.IGNORECASE
        ):
            raise ValueError(f"Second nutrition column is not per 100g: {headers}")
        has_serving = len(headers) > 2

        per_100g: dict = {}
        per_serving: dict = {}
        for row in table.get("rows") or []:
            field = cls._nutrient_field(row[0]) if row else None
            if not field or len(row) < 2:
                continue
            per_100g[field] = parse_number(row[1])
            if has_serving and len(row) > 2:
                per_serving[field] = parse_number(row[2])
        if not per_100g:
            raise ValueError("Nutrition table has no recognised nutrients")

        serving_size_g = None
        if has_serving and (
            m := re.search(r"(\d+(?:\.\d+)?)\s*(kg|g)\b", headers[2], re.IGNORECASE)
        ):
            grams = float(m.group(1)) * (1000 if m.group(2).lower() == "kg" else 1)
            serving_size_g = format_number(grams)
        return per_100g, per_serving, serving_size_g
