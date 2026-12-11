from scrapers.base import NormalisedProduct
from scrapers.ellas_kitchen import EllasKitchenScraper
from scrapers.heinz import HeinzScraper
from scrapers.kiddylicious import KiddyliciousScraper
from scrapers.little_freddie import LittleFreddieScraper
from scrapers.little_yeos import LittleYeosScraper
from scrapers.organix import OrganixScraper
from scrapers.piccolo import PiccoloScraper
from scrapers.the_collective import TheCollectiveScraper

__all__ = [
    # Scraper list
    EllasKitchenScraper,
    HeinzScraper,
    KiddyliciousScraper,
    LittleFreddieScraper,
    LittleYeosScraper,
    OrganixScraper,
    PiccoloScraper,
    TheCollectiveScraper,
    # Normalised product
    NormalisedProduct,
]
