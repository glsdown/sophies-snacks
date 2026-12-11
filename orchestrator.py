import argparse
import functools
import http.server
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


def scrape_products(scrapers_to_run=SCRAPERS, renormalise=False):
    with tqdm(scrapers_to_run, unit="brand") as bar:
        for scraper in bar:
            bar.set_description(
                f"{'Re-normalising' if renormalise else 'Running pipeline for'} {scraper.brand}"
            )
            if renormalise:
                scraper.renormalise()
            else:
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


def select_scrapers(names: list[str] | None) -> list:
    """Scrapers in SCRAPERS matching the given names (file stem or brand, any case)"""
    if not names:
        return SCRAPERS
    wanted = {n.lower().replace("'", "") for n in names}
    chosen = [
        s for s in SCRAPERS if wanted & {s.file_stem, s.brand.lower().replace("'", "")}
    ]
    unknown = wanted - {n for s in chosen for n in (s.file_stem, s.brand.lower().replace("'", ""))}
    if unknown:
        available = ", ".join(s.file_stem for s in SCRAPERS)
        raise SystemExit(f"Unknown brand(s): {', '.join(sorted(unknown))}. Available: {available}")
    return chosen


def serve_site(port: int) -> None:
    handler = functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(Path(__file__).parent / "site")
    )
    print(f"Serving site/ at http://localhost:{port} (Ctrl+C to stop)")
    try:
        http.server.ThreadingHTTPServer(("", port), handler).serve_forever()
    except KeyboardInterrupt:
        pass


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scrape, combine, de-duplicate and score the baby snack data.",
        epilog="Examples:\n"
        "  python3 orchestrator.py                      scrape everything\n"
        "  python3 orchestrator.py -b heinz -b organix  scrape just these brands\n"
        "  python3 orchestrator.py --renormalise        re-normalise saved raw data (no scraping)\n"
        "  python3 orchestrator.py --combine-only       combine, de-duplicate and score only\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-b", "--brand", action="append", metavar="NAME",
        help="only this brand (file name such as 'ellas-kitchen', or its name); repeat for several",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--renormalise", action="store_true",
        help="re-normalise the saved data/raw files instead of scraping",
    )
    mode.add_argument(
        "--combine-only", action="store_true",
        help="skip scraping and normalising; just combine, de-duplicate and score",
    )
    parser.add_argument("--list", action="store_true", help="list the brands that will run, then exit")
    parser.add_argument(
        "--serve", nargs="?", type=int, const=8000, metavar="PORT",
        help="afterwards, serve site/ locally (default port 8000)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    chosen = select_scrapers(args.brand)
    if args.list:
        for s in chosen:
            print(f"{s.file_stem:16} {s.brand}")
        return
    if not args.combine_only:
        scrape_products(chosen, renormalise=args.renormalise)
    combine_normalised_products()
    dedupe_products()
    add_scores()
    if args.serve:
        serve_site(args.serve)


if __name__ == "__main__":
    main()
