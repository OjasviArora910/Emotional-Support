"""Dated standard-tier Gemini API prices, USD per million tokens."""
from decimal import Decimal

PRICING_AS_OF = "2026-12-02"
PRICING_SOURCE = "https://ai.google.dev/gemini-api/docs/pricing"

# Do not estimate these configured models until their exact tier/model rates
# are confirmed from the provider's current pricing page. Unknown rates persist
# as null, with estimate_partial=true, rather than inheriting a nearby model's price.
TOKEN_PRICES_PER_MILLION: dict[str, tuple[Decimal, Decimal]] = {}
