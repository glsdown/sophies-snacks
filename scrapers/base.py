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

from scrapers.helpers import consolidate_category, parse_number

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
    serving_size_g: str | None = None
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


def fill_missing_nutrition(product: NormalisedProduct) -> NormalisedProduct:
    """
    Where only one of per_100g / per_serving is given and the serving size is
    known, calculate the other: per_serving = per_100g * size / 100.
    A side that has any value is never overwritten.
    """
    size = parse_number(product.serving_size_g) if product.serving_size_g else None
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
            k: None if v is None else round(v * factor, 2)
            for k, v in msgspec.structs.asdict(source).items()
        }
    )
    setattr(product, target, calculated)
    product.nutrition_calculated = target
    return product


class BaseScraper(ABC):
    output_files = Path(__file__).parent.parent / "data"
    brand: str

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

    def process(self) -> tuple[list[NormalisedProduct], list[dict]]:
        """Returns a cleaned list of products scraped from the site"""

        # Scrape the products
        products = self.scrape()
        scraped_at = date.today().isoformat()

        # Store the raw data
        self.save_raw_product_data(products)

        # Clean products
        final_list = []
        error_list = []
        for product in tqdm(products, desc=f"Normalising {self.brand}", unit="product"):
            try:
                # Clean up the product
                clean_product = self.normalise(product=product)
                # Convert to the correct type
                clean_product = msgspec.convert(clean_product, type=NormalisedProduct)
                clean_product.scraped_at = scraped_at
                apply_category(clean_product)
                fill_missing_nutrition(clean_product)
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

        # Store the data
        self.save_normalised_product_data(final_list)
        self.save_error_product_data(error_list)
