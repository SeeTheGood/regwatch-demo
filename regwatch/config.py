"""Central configuration. Everything a compliance lead may tune lives here,
so new countries, sources or regimes are added by configuration (NF9)."""

from __future__ import annotations

import os
import re as _re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SOURCES_DIR = DATA_DIR / "sources"


@dataclass
class Thresholds:
    """Decision thresholds a compliance lead may tune (confidence, mapping, urgency, spot checks)."""
    # Classifier confidence below this goes to the low-confidence lane.
    classify_low_confidence: float = 0.70
    # Overall assessment confidence below this goes to the low-confidence lane.
    assessment_low_confidence: float = 0.80
    # Minimum retrieval score for a policy to count as "affected".
    mapping_min_score: float = 0.12
    # Below this score a match is "weak": its owner does not get the task; the
    # obligation is treated as a gap and goes to compliance triage.
    task_owner_min_score: float = 0.30
    # v4 deny-list relevance: obligation language from an in-scope regulator counts
    # as evidence of relevance even when no known regime matches (open topics).
    obligation_signal_weight: float = 2.0
    # A change effective within this many days is urgent (F9).
    urgent_days: int = 90
    # Share of high-confidence items still sent for full human review
    # (protects against automation bias).
    spot_check_rate: float = 0.10
    # Max retries the critic may request from a producing agent.
    max_rework: int = 1


@dataclass
class Reliability:
    """Retry, back-off, circuit-breaker and parallelism settings for the watchers (NF10)."""
    fetch_retries: int = 3
    fetch_backoff_s: float = 0.05
    # Consecutive failed runs before a source's circuit breaker opens.
    circuit_breaker_threshold: int = 3
    watcher_workers: int = 8


@dataclass
class Budget:
    """Token budget per document and model price, enforced by BudgetGuard (G5, NF11)."""
    # Cost guardrail per document (in "tokens" estimated from text length).
    max_tokens_per_doc: int = 60_000
    cost_per_1k_tokens_eur: float = 0.003


@dataclass
class AlertRules:
    """Ratios and SLAs that raise monitoring alerts."""
    low_confidence_ratio: float = 0.30
    human_override_ratio: float = 0.20
    approval_sla_hours: int = 24


@dataclass
class FirmProfile:
    """Illustrative scope for a less significant, multi-service institution."""

    name: str = "Hypothetical European financial institution"
    home_country: str = "DE"
    countries: tuple = ("ES", "PT", "FR", "BE", "NL", "LU", "CH", "IT", "SE",
                        "NO", "FI", "DK", "UK", "IE", "DE", "AT", "EU")
    business_lines: tuple = ("Deposits", "Lending", "Payments", "Investment services",
                             "Digital assets", "Institution-wide")
    licences: tuple = ("credit_institution", "investment_services", "mica_casp")
    exclusions: tuple = ("pension fund", "pensionskasse", "pensioenfonds",
                         "significant institutions only", "insurance undertaking",
                         "versicherungsunternehmen", "verzekeraar")

    def exclusion_signals(self, text: str) -> list[str]:
        # The ECB's "less significant institutions" are in scope, despite the shared suffix.
        text = _re.sub(r"\bless[\s-]+significant institutions only\b", "", text, flags=_re.I)
        return [term for term in self.exclusions if kw_in(text, term)]


@dataclass
class Settings:
    """All settings for one run; the output folder comes from REGWATCH_OUT."""
    thresholds: Thresholds = field(default_factory=Thresholds)
    reliability: Reliability = field(default_factory=Reliability)
    budget: Budget = field(default_factory=Budget)
    alerts: AlertRules = field(default_factory=AlertRules)
    firm: FirmProfile = field(default_factory=FirmProfile)
    out_dir: Path = field(default_factory=lambda: Path(os.environ.get("REGWATCH_OUT", ROOT / "out")))
    prompt_versions: dict = field(default_factory=lambda: {
        "classifier": "classifier-v2.0",
        "analyst": "analyst-v1.4",
        "mapper": "mapper-v1.2",
        "critic": "critic-v1.5",
    })
    model_version: str = os.environ.get("REGWATCH_MODEL", "mock-reasoner-1.0")


# Regulatory taxonomy: multilingual keywords per regime (EN, DE, NL, ES, FR, IT).
# v4: the taxonomy is used for ROUTING (owners, business lines, policy search),
# not for FILTERING. A publication that matches none of these regimes is still
# relevant when it contains obligation language; it goes to the "General" lane
# and always to human review. Relevance uses the profile's exclusions, not an
# allow-list of known topics.
GENERAL = "General"          # catch-all lane for requirements outside known regimes

REGIMES: dict[str, list[str]] = {
    "Deposit protection": ["deposit guarantee", "deposit insurance", "covered deposits",
                           "eligible deposits", "depositor information", "einlagensicherung",
                           "depositogarantie", "garantía de depósitos", "garantie des dépôts",
                           "garanzia dei depositi"],
    "Credit and lending": ["mortgage", "creditworthiness", "consumer credit", "credit agreement",
                           "loan origination", "hypothek", "kreditwürdig", "hypotheek", "hipoteca",
                           "crédit immobilier", "mutuo"],
    "Payment services": ["payment service", "payment institution", "psd2", "psd3", "sepa",
                         "instant payment", "strong customer authentication", "verification of payee",
                         "zahlungsdienst", "betaaldienst", "servicios de pago",
                         "services de paiement", "servizi di pagamento"],
    "MiCA": ["mica", "crypto-asset", "crypto asset", "kryptowert", "krypto",
             "cryptoactivo", "criptoactivo", "crypto-actif", "cripto-attività", "cryptobezit"],
    "DORA": ["dora", "ict third-party", "ict-drittdienstleister", "ikt-drittdienstleister",
             "ikt", "operational resilience", "digitale operationelle resilienz",
             "operationele weerbaarheid", "ict incident", "ict-related incident", "cyber",
             "penetration testing"],
    "MiFID II": ["mifid", "complex product", "complexe producten", "cfd", "derivative",
                 "derivat", "derivaten", "producto complejo", "apalancamiento", "leverage",
                 "marketing", "suitability", "appropriateness", "geschiktheid",
                 # v3: suitability/appropriateness tests in each language
                 # (gap found on a real AFM page about the "passendheidstoets")
                 "passendheid", "geeignetheit", "angemessenheit", "idoneidad", "conveniencia",
                 "adéquation", "caractère approprié", "adeguatezza", "appropriatezza",
                 # v4: other MiFID II conduct topics
                 "best execution", "bestmögliche ausführung", "inducement", "zuwendung",
                 "payment for order flow", "pfof", "costs and charges", "kosten und gebühren",
                 "transaction reporting", "product governance", "target market", "zielmarkt"],
    "AML": ["anti-money laundering", "aml", "geldwäsche", "witwassen", "blanqueo",
            "blanchiment", "riciclaggio", "travel rule", "amla", "know your customer", "kyc",
            "customer due diligence", "beneficial owner", "politically exposed",
            "terrorist financing", "terrorismusfinanzierung"],
    "PRIIPs": ["priips", "key information document", "basisinformationsblatt",
               "essentiële-informatiedocument", "documento de datos fundamentales",
               "document d'informations clés", "documento contenente le informazioni chiave"],
    "EMIR/SFTR": ["emir", "sftr", "trade repository", "transaktionsregister",
                  "clearing obligation", "securities financing transaction"],
    "CSDR": ["csdr", "settlement discipline", "settlement fail", "abwicklungsdisziplin",
             "cash penalties"],
    "Short Selling": ["short selling", "short sale", "leerverkauf", "netto-leerverkaufsposition",
                      "net short position", "shortpositie", "ventas en corto",
                      "vente à découvert", "vendite allo scoperto"],
    "MAR": ["market abuse", "marktmissbrauch", "marktmisbruik", "abuso de mercado",
            "abus de marché", "abusi di mercato", "insider dealing", "insider trading",
            "insiderhandel", "suspicious transaction", "market manipulation", "marktmanipulation"],
    "SFDR/ESG": ["sfdr", "sustainability", "nachhaltigkeit", "duurzaamheid", "sostenibilidad",
                 "durabilité", "sostenibilità", "esg", "greenwashing", "taxonomy regulation"],
    "Tax reporting": ["dac8", "dac7", "fatca", "common reporting standard", "withholding tax",
                      "quellensteuer", "kapitalertragsteuer", "dividendbelasting",
                      "tax reporting"],
    "Sanctions": ["sanction", "sanktion", "sancties", "sanciones", "embargo", "asset freeze",
                  "restrictive measures"],
    "Data protection": ["gdpr", "dsgvo", "general data protection", "personal data",
                        "personenbezogene daten", "persoonsgegevens", "datos personales",
                        "données personnelles", "dati personali"],
    "Investor compensation": ["investor compensation", "anlegerentschädigung",
                              "beleggerscompensatie",
                              "client asset", "safeguarding", "segregation"],
    "Prudential": ["investment firms regulation", "investment firms directive", "crr", "own funds",
                   "eigenmittel", "eigen vermogen", "capital requirement", "liquidity requirement",
                   "icaap", "icara"],
    "Governance": ["outsourcing", "auslagerung", "uitbesteding", "externalización",
                   "externalisation", "esternalizzazione", "remuneration", "vergütung",
                   "beloningsbeleid", "fit and proper", "internal governance", "whistleblow"],
    "Consumer protection": ["complaint", "beschwerde", "klacht", "reclamación", "réclamation",
                            "reclamo", "distance marketing", "fernabsatz", "consumer protection",
                            "verbraucherschutz", "finfluencer", "accessibility",
                            "barrierefreiheit"],
    "AI Act": ["ai act", "artificial intelligence", "künstliche intelligenz",
               "kunstmatige intelligentie", "inteligencia artificial", "intelligence artificielle"],
    GENERAL: [],             # no keywords: filled when nothing else matches
}

# Cross-cutting rules and new topics are reviewed institution-wide.
REGIME_BUSINESS_LINE: dict[str, str] = {
    "Deposit protection": "Deposits", "Credit and lending": "Lending",
    "Payment services": "Payments", "MiCA": "Digital assets",
    **dict.fromkeys(("MiFID II", "EMIR/SFTR", "PRIIPs", "Short Selling", "MAR",
                     "CSDR", "Investor compensation"), "Investment services"),
}

# Words that mark a sentence as an obligation, per language.
# v1 covered only "hard" verbs (must/shall). Testing on real publications showed
# that guidelines use "should", German FAQs use "soll", and Spanish and French
# texts often state duties as prohibitions or impersonal verbs ("se prohíbe",
# "devra", "impose"). v2 adds those forms.
OBLIGATION_MARKERS: dict[str, list[str]] = {
    "en": ["must", "shall", "are required to", "should", "may not", "prohibited",
           "establish requirements for"],
    "de": ["muss", "müssen", "haben sicherzustellen", "sind verpflichtet", "soll", "sollen",
           "sollte", "dürfen nicht"],
    "nl": ["moet", "moeten", "zijn verplicht", "dienen", "mogen niet"],
    "es": ["deberán", "deben", "están obligadas", "prohibición", "se prohíbe", "se obliga",
           "se limita"],
    "fr": ["doivent", "doit", "sont tenus", "devra", "devront", "impose", "interdit"],
    "it": ["devono", "deve", "sono tenuti", "è vietato"],
}



@lru_cache(maxsize=None)
def _kw_pattern(kw: str) -> "_re.Pattern[str]":
    # Prefix match at a word start: "ikt" matches "IKT-Drittdienstleister" but
    # not "beschikt" (a real false positive found on AFM text).
    return _re.compile(r"(?<![\w])" + _re.escape(kw), _re.IGNORECASE)


def kw_count(text: str, kw: str) -> int:
    """Count word-start matches of a keyword (case-insensitive); 'ikt' does not match 'beschikt'."""
    return len(_kw_pattern(kw).findall(text))


def has_obligation_language(text: str, language: str = "en") -> int:
    """Number of obligation markers (shall/must/muss/moet...) in the text. Checks the
    document's language plus English, because many national pages quote EU texts."""
    langs = {language, "en"}
    return sum(kw_count(text, m) for lang in langs for m in OBLIGATION_MARKERS.get(lang, []))


def kw_in(text: str, kw: str) -> bool:
    """True if the keyword occurs at a word start in the text."""
    return _kw_pattern(kw).search(text) is not None


settings = Settings()
