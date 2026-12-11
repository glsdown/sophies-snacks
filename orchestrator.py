import json
import logging
import textwrap
from pathlib import Path

import msgspec
from tqdm import tqdm

# Local imports
import scrapers
from dedupe import dedupe_products
from scorer import add_scores

# Set logging
logger = logging.getLogger()
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


SCRAPERS = [
    scrapers.EllasKitchenScraper(),
    scrapers.HeinzScraper(),
    scrapers.KiddyliciousScraper(),
    scrapers.LittleFreddieScraper(),
    scrapers.LittleYeosScraper(),
    scrapers.OrganixScraper(),
    scrapers.PiccoloScraper(),
    scrapers.TheCollectiveScraper(),
]


def scrape_products():
    with tqdm(SCRAPERS, unit="brand") as bar:
        for scraper in bar:
            bar.set_description(f"Running pipeline for {scraper.brand}")
            scraper.process()


def combine_normalised_products():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    data_folder = Path(__file__).parent / "data"
    input_files = data_folder / "normalised"
    output_file = data_folder / "all_products.json"

    products = []

    for source_file in sorted(input_files.glob("*.json")):
        logger.info(f"Loading {source_file.name}")
        # Load the file
        with open(source_file, "r") as f:
            input_products = json.load(f)
            # Make sure all manual products are in the correct format
            if source_file.stem == "manual":
                for product in input_products:
                    try:
                        # Convert to the correct type
                        clean_product = msgspec.convert(
                            {**product, "source": "manual"},
                            type=scrapers.NormalisedProduct,
                        )
                        products.append(msgspec.to_builtins(clean_product))
                    except Exception as e:
                        # If an error is raised, log it and add to the error list
                        error_message = textwrap.dedent(
                            f"""
                            Error raised for manual product:
                            {json.dumps(product)}

                            {e}
                            """
                        )
                        logger.error(error_message)
                        raise
            else:
                # Add the normalised product list
                products += input_products

    # Store the data
    logger.info(f"Storing {len(products)} products in {output_file.name}")
    with open(output_file, "w") as f:
        json.dump(products, f)


def main() -> None:
    scrape_products()
    combine_normalised_products()
    dedupe_products()
    add_scores()


if __name__ == "__main__":
    main()
