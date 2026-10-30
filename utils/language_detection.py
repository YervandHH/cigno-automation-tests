from lingua import Language, LanguageDetectorBuilder

SUPPORTED_LANGUAGES = [Language.ENGLISH, Language.FRENCH]

_detector = LanguageDetectorBuilder.from_languages(*SUPPORTED_LANGUAGES).build()


def confidence_for(text: str, language: Language) -> float:
    return _detector.compute_language_confidence(text, language)
