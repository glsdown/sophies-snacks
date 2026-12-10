import logging

from tqdm import tqdm

from scrapers import OrganixScraper

SCRAPERS = [OrganixScraper()]


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    with tqdm(SCRAPERS, unit="brand") as bar:
        for scraper in bar:
            bar.set_description(f"Running pipeline for {scraper.brand}")
            scraper.process()


if __name__ == "__main__":
    main()
