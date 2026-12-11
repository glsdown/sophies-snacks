import json
import logging
import re
import textwrap
from datetime import date
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Literal

import msgspec
from tqdm import tqdm

from scrapers.helpers import clean_text, consolidate_category, normalise_age, parse_number

logger = logging.getLogger()


class NutritionalInformation(msgspec.Struct):
    kcal: float | None = None
    protein: float | None = None
    carbohydrates: float | None = None
    sugar: float | None = None
    fat: float | None = None
    saturates: float | None = None
    fibre: float | None = None
    salt: float | None = None


class NormalisedProduct(msgspec.Struct):
    id: str | None = None
    brand: str | None = None
    name: str | None = None
    source: str | None = "scraped"
    serving_size_g: float | None = None
    age: str | None = None
    url: str | None = None
    description: str | None = None
    image_url: str | None = None
    category: str | None = None
    # The brand's own name for the product range, before consolidation
    range: str | None = None
    ingredients: list[str] = msgspec.field(default_factory=list)
    allergens: list[str] = msgspec.field(default_factory=list)
    may_contain: list[str] = msgspec.field(default_factory=list)
    warnings: list[str] = msgspec.field(default_factory=list)
    vegetarian: bool | Literal["unknown"] = "unknown"
    vegan: bool | Literal["unknown"] = "unknown"
    per_serving: NutritionalInformation = msgspec.field(
        default_factory=NutritionalInformation
    )
    per_100g: NutritionalInformation = msgspec.field(
        default_factory=NutritionalInformation
    )
    # Which side was calculated from the other and the serving size, if any
    nutrition_calculated: Literal["per_serving", "per_100g"] | None = None
    scraped_at: str | None = None


def apply_category(product: NormalisedProduct) -> NormalisedProduct:
    """Keep the brand's own category as `range` and set the common category"""
    product.range = product.category
    product.category = consolidate_category(
        product.brand, product.range, product.name
    )
    if product.category is None:
        logger.warning(f"No category for {product.brand}: {product.name}")
    return product


def _round_nutrient(field: str, value: float) -> float:
    """Calculated values are no more precise than a label: kcal whole, salt 2 dp, other grams 1 dp"""
    if field == "kcal":
        return float(round(value))
    return round(value, 1 if field != "salt" else 2)


def fill_missing_fibre(products: list[NormalisedProduct], always: bool = False) -> None:
    """
    Where a brand states fibre for some products, one without it has none (0).
    A brand that never states fibre is left as null, unless `always` is set
    (for brands whose products have no fibre by nature, such as yoghurts).
    """
    for side in ("per_100g", "per_serving"):
        tables = [getattr(p, side) for p in products]
        filled = [t for t in tables if any(v is not None for v in msgspec.structs.astuple(t))]
        if not always and not any(t.fibre is not None for t in filled):
            continue
        for t in filled:
            if t.fibre is None:
                t.fibre = 0.0


def clean_product_text(product: dict) -> dict:
    """Tidy whitespace in text fields, tidy the age, and make serving size a number"""
    for key in ("name", "description"):
        product[key] = clean_text(product.get(key))
    for key in ("ingredients", "warnings", "may_contain", "allergens"):
        if product.get(key):
            product[key] = [t for t in (clean_text(x) for x in product[key]) if t]
    product["age"] = normalise_age(product.get("age"))
    size = product.get("serving_size_g")
    if isinstance(size, str):
        product["serving_size_g"] = parse_number(size)
    return product


def fill_missing_nutrition(product: NormalisedProduct) -> NormalisedProduct:
    """
    Where only one of per_100g / per_serving is given and the serving size is
    known, calculate the other: per_serving = per_100g * size / 100.
    A side that has any value is never overwritten.
    """
    size = product.serving_size_g
    if not size:
        return product
    has_100g = any(v is not None for v in msgspec.structs.astuple(product.per_100g))
    has_serving = any(
        v is not None for v in msgspec.structs.astuple(product.per_serving)
    )
    if has_100g == has_serving:
        return product
    if has_100g:
        source, factor, target = product.per_100g, size / 100, "per_serving"
    else:
        source, factor, target = product.per_serving, 100 / size, "per_100g"
    calculated = NutritionalInformation(
        **{
            k: None if v is None else _round_nutrient(k, v * factor)
            for k, v in msgspec.structs.asdict(source).items()
        }
    )
    setattr(product, target, calculated)
    product.nutrition_calculated = target
    return product


class BaseScraper(ABC):
    output_files = Path(__file__).parent.parent / "data"
    brand: str
    # True where a missing fibre figure means none (e.g. an all-yoghurt brand)
    fibre_is_zero_if_missing: bool = False

    @property
    def file_stem(self) -> str:
        """Brand as a file name, e.g. "Ella's Kitchen" -> "ellas-kitchen" """
        stem = re.sub(r"[^a-z0-9]+", "-", self.brand.lower().replace("'", ""))
        return stem.strip("-")

    @abstractmethod
    def scrape(self) -> list[dict]:
        """Return list of raw product dicts"""
        return []

    @abstractmethod
    def normalise(self, product: dict) -> dict:
        """
        Return a cleaned version of the extracted product information
        Raises ValueError when product cannot be cleaned
        """
        return product

    def save_raw_product_data(self, products: list[dict]) -> None:
        """Save the raw products as json"""
        with open(self.output_files / "raw" / f"{self.file_stem}.json", "w") as f:
            json.dump(products, f)

    def save_normalised_product_data(self, products: list[NormalisedProduct]) -> None:
        """Save the normalised products as json"""
        with open(
            self.output_files / "normalised" / f"{self.file_stem}.json", "wb"
        ) as f:
            f.write(msgspec.json.encode(products))

    def save_error_product_data(self, products: list[dict]) -> None:
        """Save the errored products as json"""
        with open(
            self.output_files / "errors" / f"{self.file_stem}.json", "w"
        ) as f:
            json.dump(products, f)

    def normalise_products(
        self, products: list[dict], scraped_at: str
    ) -> tuple[list[NormalisedProduct], list[dict]]:
        """Normalise raw products, returning (normalised products, errors)"""
        final_list = []
        error_list = []
        for product in tqdm(products, desc=f"Normalising {self.brand}", unit="product"):
            try:
                # Clean up the product
                clean_product = clean_product_text(self.normalise(product=product))
                # Convert to the correct type
                clean_product = msgspec.convert(clean_product, type=NormalisedProduct)
                clean_product.scraped_at = scraped_at
                apply_category(clean_product)
                final_list.append(clean_product)
            except Exception as e:
                # If an error is raised, log it and add to the error list
                error_message = textwrap.dedent(
                    f"""
                    Error raised cleaning product:
                    {json.dumps(product)}

                    {e}
                    """
                )
                logger.error(error_message)
                error_list.append({"error": str(e), "product": product})

        # Brand-wide steps, then calculate whichever nutrition side is missing
        fill_missing_fibre(final_list, always=self.fibre_is_zero_if_missing)
        for product in final_list:
            fill_missing_nutrition(product)
        return final_list, error_list

    def renormalise(self) -> tuple[list[NormalisedProduct], list[dict]]:
        """
        Normalise the saved raw data again, without scraping.
        scraped_at is the date the raw file was saved.
        """
        raw_file = self.output_files / "raw" / f"{self.file_stem}.json"
        with open(raw_file) as f:
            products = json.load(f)
        scraped_at = date.fromtimestamp(raw_file.stat().st_mtime).isoformat()
        final_list, error_list = self.normalise_products(products, scraped_at)
        self.save_normalised_product_data(final_list)
        self.save_error_product_data(error_list)
        return final_list, error_list

    def process(self) -> tuple[list[NormalisedProduct], list[dict]]:
        """Returns a cleaned list of products scraped from the site"""

        # Scrape the products
        products = self.scrape()
        scraped_at = date.today().isoformat()

        # Store the raw data
        self.save_raw_product_data(products)

        # Clean products
        final_list, error_list = self.normalise_products(products, scraped_at)

        # Store the data
        self.save_normalised_product_data(final_list)
        self.save_error_product_data(error_list)
        return final_list, error_list
