"""Price a few of your live listings with Apify, to check the token and the matches.

    python tools/check_apify.py        # 3 listings, about 25 cents of credit
    python tools/check_apify.py 5
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings
from core.listing_builder import build_comp_query
from core.reprice import card_data_from_listing
from services import apify_comps
from services.ebay_listings import fetch_active_listings
from services.price_sources import apify_sold


def main():
    if not settings.APIFY_TOKEN:
        raise SystemExit("No APIFY_TOKEN in .env. Get one at console.apify.com under "
                         "Settings > API & Integrations.")
    sample = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    for listing in fetch_active_listings(max_listings=sample, workers=4):
        card_data = card_data_from_listing(listing)
        quote = apify_sold(card_data)
        print("\n{}  (yours ${:.2f})".format(build_comp_query(card_data), listing["price"]))
        if quote:
            print("   sold ${price:.2f}, middle half ${low} to ${high}, {detail}".format(**quote))
        else:
            print("   no usable sold comps")
        problem = apify_comps.status()["problem"]
        if problem:
            raise SystemExit("   " + problem)
    state = apify_comps.status()
    print("\nUsed about ${:.2f} of ${:.2f} this month.".format(state["spent"], state["budget"]))


if __name__ == "__main__":
    main()
