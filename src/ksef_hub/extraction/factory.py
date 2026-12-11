"""Pick the extractor from settings."""

from ksef_hub.config import Settings
from ksef_hub.extraction.base import InvoiceExtractor
from ksef_hub.extraction.gemini import GeminiExtractor
from ksef_hub.extraction.rules import RuleBasedExtractor


def make_extractor(settings: Settings) -> InvoiceExtractor:
    if settings.llm_provider == "gemini" and settings.gemini_api_key is not None:
        return GeminiExtractor(
            settings.gemini_api_key.get_secret_value(), model=settings.gemini_model
        )
    return RuleBasedExtractor()
