import json
import logging
import re
import textwrap
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Literal

import msgspec
from tqdm import tqdm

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
