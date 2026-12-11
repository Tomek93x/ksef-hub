# CLAUDE.md — zasady pracy w projekcie KSeF Hub

## Cel projektu
KSeF Hub to projekt portfolio: przetwarzanie faktur z pomocą AI i integracja z Krajowym Systemem
e-Faktur (KSeF 2.0), **wyłącznie środowisko TESTOWE** (`https://api-test.ksef.mf.gov.pl/v2`).

- **Wgrywanie faktury** (PDF lub zdjęcie): tekst z PDF, OCR gdy trzeba, LLM (Gemini; fake w testach)
  wypełnia schemat Pydantic z oceną pewności każdego pola.
- **Walidacja** (NIP, sumy, stawki VAT, daty) i ręczna poprawka pól z podświetleniem pewności.
- **XML FA(3)** generowany z danych i sprawdzany oficjalnym XSD przed wysyłką.
- **Klient KSeF 2.0**: uwierzytelnienie XAdES (certyfikat), sesja interaktywna, szyfrowanie
  AES-256-CBC + RSA-OAEP, status, numer KSeF, UPO, pobieranie faktur zakupowych.
- **Panel faktur**: filtry, statusy, historia zdarzeń, eksport CSV/PDF, wykresy.
- **Wysyłka asynchroniczna** (arq + Redis) z idempotencją i logiem audytowym.
- **Tryb demo**: logowanie jednym kliknięciem, fikcyjne firmy, przykładowe PDF-y, symulator KSeF
  (gdy brak certyfikatu), limity dla gości.

## Zasada nadrzędna: dokumentacja KSeF
Integrację opieramy na **aktualnej oficjalnej dokumentacji**, nie na pamięci: repozytorium MF
[CIRFMF/ksef-api](https://github.com/CIRFMF/ksef-api) (przewodnik, `open-api.json`, schematy XSD)
i specyfikacja OpenAPI środowiska TEST. Źródła, wersje i ustalenia są w `docs/ksef-notes.md`;
każdą zmianę w kliencie KSeF sprawdź najpierw z dokumentacją i dopisz ustalenia do notatek.
Tokeny KSeF działają tylko do końca 2026 r., dlatego uwierzytelniamy się **certyfikatem (XAdES)**.

## Stack
- Python 3.12+, FastAPI (async), Pydantic v2 + pydantic-settings
- SQLAlchemy 2 (async) + Alembic, PostgreSQL
- Redis + arq (wysyłka do KSeF, ekstrakcja, sprzątanie danych gości)
- Jinja2 + HTMX + Tailwind CSS (bez SPA), tryb jasny i ciemny
- lxml (FA(3), XSD, XAdES), cryptography (AES, RSA-OAEP, certyfikaty), httpx
- pytest (+ pytest-asyncio, respx), ruff (lint + format), mypy (strict)
- Docker Compose lokalnie; Helm na k3s (wspólny Postgres i Redis z JobRadar)
- Środowisko dewelopera: Windows + Git Bash + Docker Desktop

## Zasady pracy
1. **Samodzielność.** Rozsądne decyzje podejmujesz sam i zapisujesz je (z uzasadnieniem)
   w podsumowaniu kroku. Rzeczy wymagające akcji właściciela (certyfikaty, konta, klucze) trafiają
   do `docs/todo-owner.md` z instrukcją krok po kroku; praca idzie dalej z fallbackiem.
2. **Małe kroki.** Jedna zmiana = jedna spójna rzecz.
3. **Testy do każdej funkcji.** Przed zakończeniem kroku: `pytest`, `ruff check .`,
   `ruff format --check .`, `mypy src tests migrations`.
4. **Commity i push** po każdym kroku: Conventional Commits po angielsku
   (`type(scope): description`), potem `git push`. **Bez linii atrybucji** (`Co-Authored-By`,
   `Generated with Claude Code`). Nigdy nie commituj `.env`, certyfikatów ani kluczy.
5. **Podsumowanie po kroku:** co i dlaczego, decyzje, wynik testów, otwarte kwestie.
6. **Wdrożenie na serwer tylko po zgodzie właściciela.**

## Bezpieczeństwo i RODO (obowiązkowe)
- Certyfikaty, klucze prywatne, tokeny KSeF i klucz Gemini: tylko w `.env` (lokalnie) i Secret
  w klastrze. **Nigdy w repozytorium i nigdy w logach** (`SecretStr`, `__repr__` bez sekretów,
  tokeny dostępu tylko w pamięci procesu).
- Tylko środowisko TEST KSeF: adres bazowy jest sprawdzany przy starcie; adresy DEMO/PROD
  są odrzucane.
- Publiczne demo: komunikat „tylko dane testowe, nie wgrywaj prawdziwych faktur”, informacja,
  że treść dokumentu trafia do Google Gemini; dane i pliki gości usuwane po 24 h.
- Nagrane odpowiedzi KSeF w `tests/fixtures/ksef/` są zanonimizowane (bez IP, prawdziwych
  tokenów i danych osobowych; NIP-y losowe, testowe).

## Testy
- Jednostkowe: NIP, sumy, stawki, daty, XML FA(3) vs XSD, szyfrowanie, podpis XAdES.
- Klient KSeF na nagranych odpowiedziach (respx), bez sieci.
- Test na żywo ze środowiskiem TEST: `pytest -m live`, domyślnie pomijany, włączany
  `KSEFHUB_LIVE_TESTS=1`.
- End-to-end przepływu (upload → ekstrakcja → walidacja → XML → wysyłka do symulatora → UPO).

## Konwencje kodu
- Kod w `src/ksef_hub/` (layout `src/`), testy w `tests/`.
- Typowanie wszędzie; mypy strict. I/O asynchroniczne.
- Konfiguracja wyłącznie przez zmienne środowiskowe z prefiksem `KSEFHUB_`
  (`ksef_hub.config.Settings`).
- Zmiany schematu tylko przez migracje Alembic.
- Teksty interfejsu po polsku; kod, komentarze i commity po angielsku.
- Ścieżki i komendy muszą działać w Git Bash na Windows i w kontenerach Linux.

## Przydatne komendy
```bash
python -m venv .venv && source .venv/Scripts/activate   # Git Bash na Windows
pip install -e ".[dev]"
docker compose up -d postgres redis                     # Postgres :5434, Redis :6381
alembic upgrade head
pytest                                                  # bez sieci; Postgres z compose
KSEFHUB_LIVE_TESTS=1 pytest -m live                     # prawdziwy KSeF TEST
ruff check . && ruff format --check . && mypy src tests migrations
docker compose up --build
```
