import logging
import re
import time

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from tqdm import tqdm

from scrapers.base import BaseScraper, NutritionalInformation
from scrapers.helpers import format_number, normalise_allergen, parse_number, title_case

logger = logging.getLogger(__name__)

# The Collective's site is built on Wix: product details (ingredients, nutrition) are not
# in the page HTML. Each "find out more" button opens a popup whose content is a JSON file
# (rich text) served from Wix's asset host. The range page's HTML maps each button's popup
# id to its file name, and the browser's own request for the page JSON gives us the URL
# pattern to fetch it with. A headless browser is needed for that request pattern and for
# the buttons, which only exist once the page has rendered.
PAGE_JSON = "siteassets.parastorage.com/pages/pages/thunderbolt"

LABEL_TO_FIELD = {
    "fat": "fat",
    "of which saturates": "saturates",
    "carbohydrates": "carbohydrates",
    "of which sugars": "sugar",
    "protein": "protein",
    "salt": "salt",
}


class TheCollectiveScraper(BaseScraper):
    brand = "The Collective"
    fibre_is_zero_if_missing = True  # yoghurt: no fibre is stated because there is none
    domain = "https://www.thecollectivedairy.com"
    start_url = "https://www.thecollectivedairy.com/introducin-our-yogs"
    # The ranges linked from the "kids" section of the start page
    range_pages = [
        "suckies-with-benefits",
        "no-added-sugar-suckies",
        "pudstars",
        "natural-suckies",
        "suckies",
        "super-spoonies",
    ]
    rate_limit_s = 1.0
    json_url_template: str | None = None

    # ------------------------------------------------------------------ scrape

    def scrape(self) -> list[dict]:
        """Return list of raw product dicts"""
        products = []
        with sync_playwright() as p:
            # Uses the installed Chrome so no browser download is needed
            browser = p.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 900})

            self._check_range_links(page)

            for slug in tqdm(self.range_pages, desc="Scraping The Collective", unit="range"):
                for attempt in (1, 2):
                    try:
                        products.extend(self._scrape_range(page, slug))
                        break
                    except Exception as e:
                        logger.error(f"Error scraping The Collective range {slug} (attempt {attempt}): {e}")
                else:
                    raise RuntimeError(f"Could not scrape The Collective range {slug}")
            browser.close()
        return self._dedupe(products)

    @staticmethod
    def _dedupe(products: list[dict]) -> list[dict]:
        """
        Some ranges open the same popup as another range (e.g. the pudstars buttons open the
        super spoonies popups). Keep one product per popup: the tile whose label is part of
        the popup's title, else the first. Every tile that opened it is kept as "also_listed".
        """
        groups: dict[str, list[dict]] = {}
        for product in products:
            groups.setdefault(product["popup_id"], []).append(product)

        final = []
        for group in groups.values():
            def fits(product: dict) -> bool:
                title = " ".join(TheCollectiveScraper._paragraphs(product["blocks"][0])) if product["blocks"] else ""
                return (product["tile_text"] or "").lower() in title.lower()

            chosen = next((p for p in group if fits(p)), group[0])
            if len(group) > 1:
                chosen["also_listed"] = [
                    {"range": p["range"], "tile_text": p["tile_text"], "url": p["url"]}
                    for p in group
                    if p is not chosen
                ]
                logger.warning(
                    f"Popup {chosen['popup_id']} is opened from several ranges: "
                    f"{[p['range'] for p in group]}; kept {chosen['range']}"
                )
            final.append(chosen)
        return final

    def _load(self, page, url: str) -> None:
        def on_request(request):
            if (
                PAGE_JSON in request.url
                and "module=thunderbolt-features" in request.url
                and "pageId=" in request.url
            ):
                self.json_url_template = self.json_url_template or request.url

        page.on("request", on_request)
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.remove_listener("request", on_request)
        page.wait_for_timeout(2000)  # let the page finish hooking up its buttons

    def _check_range_links(self, page) -> None:
        """Warn if the start page no longer links to one of the ranges"""
        self._load(page, self.start_url)
        hrefs = page.eval_on_selector_all(
            "a[href]", "els => els.map(e => e.getAttribute('href'))"
        )
        for slug in self.range_pages:
            if not any(h and h.rstrip("/").endswith(f"/{slug}") for h in hrefs):
                logger.warning(f"Start page no longer links to range {slug}")

    def _scrape_range(self, page, slug: str) -> list[dict]:
        url = f"{self.domain}/{slug}"
        self._load(page, url)
        if not self.json_url_template:
            self._load(page, url)  # the page JSON request is occasionally served from cache
        range_name = page.title().split("|")[0].strip()

        # Each product tile: the button's nearest ancestor holding an image
        tiles = page.eval_on_selector_all(
            'a[data-popupid][aria-label="find out more"]',
            """buttons => buttons.map(b => {
                let e = b.parentElement;
                while (e && !e.querySelector('img')) e = e.parentElement;
                const img = e && e.querySelector('img');
                return {
                    popup_id: b.dataset.popupid,
                    tile_text: e ? e.innerText.split('\\n')[0].trim() : null,
                    image_url: img ? img.getAttribute('src') : null,
                };
            })""",
        )

        popup_files = dict(re.findall(r'"(\w{5})":"(c8e6cd_[0-9a-f]+_\d+)\.json"', page.content()))

        products = []
        for tile in tiles:
            file_name = popup_files.get(tile["popup_id"])
            if not file_name or not self.json_url_template:
                logger.error(f"No popup file for {slug} {tile['popup_id']}")
                blocks = []
            else:
                blocks = self._fetch_popup(page, file_name)
            products.append(
                {
                    "url": url,
                    "range": range_name,
                    "popup_id": tile["popup_id"],
                    "tile_text": tile["tile_text"],
                    "image_url": tile["image_url"],
                    "blocks": blocks,
                }
            )
            time.sleep(self.rate_limit_s)
        return products

    def _fetch_popup(self, page, file_name: str) -> list[str]:
        """Rich text blocks of a popup, fetched with the page's own request pattern"""
        url = re.sub(r"pageId=[^&]+", f"pageId={file_name}.json", self.json_url_template)
        try:
            response = page.request.get(url)
            if not response.ok:
                logger.error(f"Popup {file_name}: HTTP {response.status}")
                return []
            return self._rich_text_blocks(response.json())
        except Exception as e:
            logger.error(f"Error fetching popup {file_name}: {e}")
            return []

    @staticmethod
    def _rich_text_blocks(data) -> list[str]:
        """Every rich text html block in the popup JSON, in document order"""
        blocks = []

        def walk(node):
            if isinstance(node, dict):
                if isinstance(node.get("html"), str):
                    blocks.append(node["html"])
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(data)
        return blocks

    # --------------------------------------------------------------- normalise

    WEIGHT = re.compile(r"^(\d+(?:\.\d+)?\s*x\s*)?\d+(?:\.\d+)?\s*g$", re.I)

    def normalise(self, product: dict) -> dict:
        """
        Return a cleaned version of the extracted product information
        Raises ValueError when product cannot be cleaned

        The popup layout varies a little between products, so the blocks are found by
        their position around the pack weight ("90g") and "Average quantity per 100g":
            name, weight, [description], ingredients, [servings], [RI note],
            "Average quantity per 100g", nutrient labels, nutrient values
        """
        html_blocks = product.get("blocks") or []
        blocks = [self._paragraphs(b) for b in html_blocks]
        if not blocks:
            raise ValueError("Product has no popup content")

        weight_i = next((i for i, b in enumerate(blocks) if len(b) == 1 and self.WEIGHT.match(b[0])), None)
        avg_i = next((i for i, b in enumerate(blocks) if b and b[0].lower().startswith("average quantity per 100g")), None)
        if weight_i is None or weight_i == 0 or avg_i is None or avg_i + 2 >= len(blocks):
            raise ValueError("Popup does not have the expected name, weight and nutrition blocks")

        name = " ".join(blocks[weight_i - 1])
        if not name:
            raise ValueError("Product has no name")

        # Ingredients are the last block before the nutrition, ignoring servings and RI notes
        ing_i = avg_i - 1
        while ing_i > weight_i and blocks[ing_i][:1] and blocks[ing_i][0].lower().startswith(("servings per", "ri =")):
            ing_i -= 1
        if ing_i <= weight_i:
            raise ValueError("Popup has no ingredients")
        ingredient_paragraphs = blocks[ing_i]
        # Multipacks list the ingredients of each flavour as separate paragraphs
        lists = [q for q in ingredient_paragraphs if self._is_ingredient_list(q)]
        if not lists:
            raise ValueError("Could not find an ingredient list")

        description = " ".join(blocks[weight_i + 1]) if weight_i + 1 < ing_i else None

        return {
            "id": f"the-collective-{product['popup_id']}",
            "brand": self.brand,
            "name": title_case(name),
            "source": "scraped",
            "serving_size_g": self._parse_serving_size(blocks, blocks[weight_i][0]),
            # The site states no age; every product is treated as suitable from 4 months
            "age": "4+ Months",
            "url": product["url"],
            "description": description,
            "image_url": product.get("image_url"),
            "category": product.get("range"),
            "ingredients": self._parse_ingredients(lists),
            "allergens": self._parse_allergens(html_blocks[ing_i]),
            "may_contain": [],
            "warnings": [
                q
                for q in ingredient_paragraphs
                # "Our Suckies contain pasteurised cow's milk" and the allergy advice
                # ("For allergens see ingredients in bold") only restate the allergens
                if q not in lists
                and not re.match(r"^(our .+ contain pasteurised|allergy advice)", q, re.I)
            ],
            "vegetarian": "unknown",
            "vegan": "unknown",
            # Only per 100g is given, so per serving is left empty rather than calculated
            "per_serving": NutritionalInformation(),
            "per_100g": self._parse_nutrition(blocks[avg_i + 1], blocks[avg_i + 2]),
        }

    @staticmethod
    def _paragraphs(html: str) -> list[str]:
        """Text of each non-empty paragraph (or line) in a rich text block"""
        soup = BeautifulSoup(html, "html.parser")
        elements = soup.find_all("p") or [soup]
        texts = (
            re.sub(r"\s+", " ", e.get_text(" ", strip=True).replace("\u200b", "")).strip()
            for e in elements
        )
        return [t for t in texts if t]

    @classmethod
    def _parse_serving_size(cls, blocks: list[list[str]], weight: str) -> str | None:
        """
        'Serving size: 90g' -> '90'. When there is no such line, a pack weight of a single
        portion ('90g') is used, but a multipack ('6 X 42g') gives no serving size.
        """
        for paragraphs in blocks:
            for p in paragraphs:
                if p.lower().startswith("serving size"):
                    value = parse_number(p.split(":", 1)[-1])
                    if value is not None:
                        return format_number(value)
        if "x" not in weight.lower():
            value = parse_number(weight)
            return format_number(value) if value is not None else None
        return None

    @staticmethod
    def _is_ingredient_list(paragraph: str) -> bool:
        return bool(re.search(r"\blive yoghurt\b", paragraph, re.I)) and not paragraph.startswith("*")

    @staticmethod
    def _flavour_label(paragraph: str) -> str | None:
        """'Strawberry: Live yoghurt...' -> 'Strawberry' (multipacks label each flavour)"""
        m = re.match(r"^([A-Za-z][A-Za-z &']{0,30}?)\s*:\s*", paragraph)
        return m.group(1) if m else None

    @classmethod
    def _parse_ingredients(cls, lists: list[str]) -> list[str]:
        """
        Each paragraph is an ingredient list, e.g.
        'Live Yoghurt* ( Milk ) (75%), blackberry puree (6.2%), water' ->
        ['Live Yoghurt* (Milk) (75%)', 'blackberry puree (6.2%)', 'water']
        A flavour label ('Strawberry: ...') is kept on that list's first item.
        """
        result = []
        for paragraph in lists:
            label = cls._flavour_label(paragraph)
            text = paragraph[paragraph.index(":") + 1 :] if label else paragraph
            items, depth, current = [], 0, ""
            for char in text.strip().rstrip(". "):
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
            cleaned = [
                re.sub(r"\(\s+", "(", re.sub(r"\s+\)", ")", i)).strip() for i in items
            ]
            cleaned = [i for i in cleaned if i]
            if label and cleaned:
                cleaned[0] = f"{label}: {cleaned[0]}"
            result.extend(cleaned)
        return result

    @classmethod
    def _parse_allergens(cls, html: str) -> list[str]:
        """The allergy advice says allergens are in bold in the ingredient lists"""
        soup = BeautifulSoup(html, "html.parser")
        allergens = []
        for p in soup.find_all("p"):
            paragraph = re.sub(r"\s+", " ", p.get_text(" ", strip=True).replace("\u200b", "")).strip()
            if not cls._is_ingredient_list(paragraph):
                continue
            label = cls._flavour_label(paragraph)
            for span in p.find_all("span", style=re.compile(r"font-weight:\s*bold")):
                text = span.get_text(strip=True)
                # A bold flavour label ('Strawberry:') is not an allergen
                if text and text.rstrip(": ") != label:
                    name = normalise_allergen(text)
                    if name and name not in allergens:
                        allergens.append(name)
        return allergens

    @staticmethod
    def _parse_nutrition(labels: list[str], values: list[str]) -> NutritionalInformation:
        """Zip the label and value columns of the 'Average quantity per 100g' table"""
        if len(labels) != len(values):
            raise ValueError(f"Nutrition has {len(labels)} labels but {len(values)} values")

        info = NutritionalInformation()
        for label, value in zip(labels, values):
            key = re.sub(r"^[-\s]+", "", label.lower()).strip()
            if key == "energy":
                m = re.search(r"(\d+(?:\.\d+)?)\s*kcal", value, re.I)
                if not m:
                    raise ValueError(f"No kcal in energy value '{value}'")
                info.kcal = float(m.group(1))
            elif key in LABEL_TO_FIELD:
                setattr(info, LABEL_TO_FIELD[key], parse_number(value))
            elif key == "fibre":
                info.fibre = parse_number(value)
        return info
