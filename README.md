# KSeF Hub

[![CI](https://github.com/Tomek93x/ksef-hub/actions/workflows/ci.yml/badge.svg)](https://github.com/Tomek93x/ksef-hub/actions/workflows/ci.yml)

**Od zdjęcia faktury do numeru KSeF.** KSeF Hub odczytuje fakturę z PDF-a lub skanu (tekst,
OCR, model językowy), waliduje ją jak księgowa, generuje XML w strukturze **FA(3)** zgodny
z oficjalnym schematem XSD i wysyła go do **środowiska testowego KSeF 2.0** (Krajowy System
e-Faktur), odbierając numer KSeF i UPO. Pobiera też faktury zakupowe wystawione na firmę.

**Demo:** https://ksef.tomaszherman.eu – przycisk „Wypróbuj demo”, bez rejestracji
(fikcyjna firma, dane usuwane po 24 h). Tylko środowisko testowe, tylko dane testowe.

![Panel](docs/screenshots/dashboard.png)

## Co potrafi

- **Odczyt faktury:** PDF z warstwą tekstową, PDF ze skanem albo zdjęcie (OCR Tesseract, język
  polski). Model (Gemini, za abstrakcją dostawcy; w testach ekstraktor regułowy) wypełnia
  schemat Pydantic: strony z NIP, pozycje, stawki VAT, kwoty, daty, waluta, płatność.
  **Każde pole ma ocenę pewności**, a formularz ją podświetla.
- **Walidacja:** suma kontrolna NIP, zgodność pozycji (ilość × cena, VAT, brutto) i podsumowania,
  VAT liczony od sumy w stawce, stawki z listy FA(3), kolejność i zakres dat, termin płatności,
  ostrzeżenia (mechanizm podzielonej płatności, brak podstawy zwolnienia, waluta obca bez kursu).
- **XML FA(3):** generator struktury `FA (3)` w wersji `1-0E` i walidacja względem **oficjalnego
  XSD** Ministerstwa Finansów przed każdą wysyłką; parser FA(3) dla faktur zakupowych.
- **Klient KSeF 2.0:** uwierzytelnienie podpisem **XAdES** certyfikatem (bez tokenów, które
  działają tylko do końca 2026 r.), sesja interaktywna, szyfrowanie AES-256-CBC + RSA-OAEP,
  wysyłka, statusy, numer KSeF (z weryfikacją CRC-8), UPO, zapytania o metadane i pobieranie
  faktur. Limity zapytań (przesuwne okno), ponowienia z wykładniczym backoffem i `Retry-After`,
  mapowanie kodów błędów na komunikaty po polsku.
- **Wysyłka asynchroniczna bez duplikatów:** kolejka arq + Redis; warunkowa zmiana statusu,
  częściowy unikalny indeks i id zadania sprawiają, że ta sama faktura nie trafi do KSeF dwa razy.
  Każda zmiana trafia do **logu audytowego** (oś czasu na stronie faktury).
- **Panel:** lista z filtrami (HTMX, bez przeładowania), statusy szkic → zwalidowana → w kolejce →
  wysłana → przyjęta/odrzucona, podgląd XML, eksport CSV i PDF, wykresy sprzedaży i zakupów
  w czasie oraz VAT do zapłaty, tryb jasny i ciemny, wersja mobilna.
- **Tryb demo:** logowanie jednym kliknięciem, fikcyjne firmy z poprawnymi NIP-ami, gotowe
  przykładowe faktury (poprawna, z błędami, skan), limity zapytań dla gości, **symulator KSeF**
  (gdy brak certyfikatu – wyraźnie oznaczony), automatyczne usuwanie danych gości po 24 h.

| Faktura z błędami: walidacja i pewność odczytu | Faktura przyjęta przez KSeF |
|---|---|
| ![Błędy](docs/screenshots/invoice-errors.png) | ![Przyjęta](docs/screenshots/invoice-accepted.png) |

| Lista faktur | Tryb ciemny |
|---|---|
| ![Lista](docs/screenshots/invoices.png) | ![Ciemny](docs/screenshots/dashboard-dark.png) |

## Przepływ faktury

```mermaid
flowchart LR
    U[Wgranie PDF / zdjęcia] --> T{Warstwa tekstowa?}
    T -- tak --> X[Tekst z PDF]
    T -- nie --> O[OCR Tesseract]
    O -- brak tekstu --> I[Obrazy stron]
    X --> L[Ekstrakcja: Gemini / reguły<br/>schemat Pydantic + pewność pól]
    O --> L
    I --> L
    L --> E[Szkic: poprawki w formularzu<br/>podświetlenie niskiej pewności]
    E --> V{Walidacja<br/>NIP, sumy, VAT, daty}
    V -- błędy --> E
    V -- OK --> F[XML FA 3 + walidacja XSD]
    F --> Q[Kolejka arq<br/>warunkowo: zwalidowana → w kolejce]
    Q --> S[Sesja interaktywna KSeF<br/>AES-256 + RSA-OAEP]
    S --> P{Status KSeF}
    P -- 100/150 --> P
    P -- 200 --> A[Przyjęta: numer KSeF + UPO]
    P -- 440 duplikat --> A
    P -- 4xx/5xx --> R[Odrzucona: komunikat<br/>ponowienie albo poprawka]
    R --> E
```

Uwierzytelnienie w KSeF 2.0:

```mermaid
sequenceDiagram
    participant H as KSeF Hub
    participant K as KSeF TEST API
    H->>K: POST /auth/challenge
    K-->>H: challenge, timestamp
    H->>H: AuthTokenRequest + podpis XAdES-BES (certyfikat)
    H->>K: POST /auth/xades-signature
    K-->>H: referenceNumber, authenticationToken
    loop do statusu 200
        H->>K: GET /auth/{ref}
    end
    H->>K: POST /auth/token/redeem
    K-->>H: accessToken, refreshToken
    Note over H: token w pamięci procesu,<br/>odświeżany przed wygaśnięciem
```

## Decyzje techniczne

- **Dokumentacja zamiast pamięci.** Integracja powstała na podstawie aktualnych materiałów MF:
  repozytorium [CIRFMF/ksef-api](https://github.com/CIRFMF/ksef-api) (API 2.11.0, `open-api.json`),
  oficjalnego klienta C# i schematów XSD. Źródła, wersje i ustalenia z testów na żywo:
  [`docs/ksef-notes.md`](docs/ksef-notes.md).
- **Certyfikat, nie token.** Tokeny KSeF wygasają z końcem 2026 r., więc od początku jest
  XAdES. Podpis napisany na `lxml` + `cryptography` (bez zależności od `signxml` w runtime);
  w testach `signxml` niezależnie weryfikuje podpis RSA i ECDSA.
- **Bramka KSeF jako protokół.** `KsefGateway` ma dwie implementacje: prawdziwy klient
  środowiska TEST i bezstanowy symulator (decyzja zakodowana w numerze referencyjnym). Reszta
  aplikacji nie wie, z którą rozmawia; tryb wybiera konfiguracja.
- **Tylko TEST.** Adres API jest walidowany przy starcie – DEMO i PROD są odrzucane.
- **Idempotencja na trzech poziomach:** warunkowy `UPDATE … WHERE status IN (…) RETURNING`,
  częściowy unikalny indeks (sprzedawca + numer dla faktur w KSeF / w kolejce) i id zadania
  arq z hashem XML; worker przed wysłaniem sprawdza status i istniejącą referencję.
  Duplikat wykryty przez KSeF (440) jest mapowany na „przyjęta” z oryginalnym numerem.
- **Kwoty jako `Decimal`,** zaokrąglenie HALF_UP do grosza, VAT od sumy w stawce (tak liczy
  FA(3)), tolerancja grosza na pozycję.
- **Ekstrakcja z oceną pewności.** Gemini dostaje `responseSchema` i zwraca pewność każdego pola;
  niepoprawne wartości (np. stawka 17%) są odrzucane pojedynczo, a nie całe odczytanie. Treść
  dokumentu jest w prompcie oznaczona jako dane, nie polecenia.
- **Server-side rendering:** Jinja2 + HTMX + Tailwind (budowany w obrazie Dockera, bez Node
  w runtime), wykresy jako SVG liczone w Pythonie – bez bibliotek JS i z tabelą jako alternatywą.
  Strict CSP (`script-src 'self'`), CSRF, nagłówki bezpieczeństwa.
- **Sekrety:** `SecretStr`, `__repr__` bez kluczy i tokenów, tokeny dostępu tylko w pamięci,
  certyfikat w Secret Kubernetesa. Nagrane odpowiedzi KSeF w testach są zanonimizowane.

## Wyzwania z API KSeF

- **Wersja 2.0 różni się od 1.0 niemal wszystkim:** inny host (`api-test.ksef.mf.gov.pl/v2`
  zamiast `ksef-test.mf.gov.pl`), nowy przepływ uwierzytelnienia (challenge → XAdES → status →
  redeem → refresh), nowy format błędów (`application/problem+json` po nagłówku
  `X-Error-Format`). Wiedza „z pamięci” i z blogów była nieaktualna – stąd zasada czytania
  OpenAPI i oficjalnego klienta przed każdą zmianą.
- **XAdES ręcznie:** kanonikalizacja exc-c14n, referencja do `SignedProperties`, podpis ECDSA
  w formacie `r||s` (nie DER), skróty liczone po wstawieniu podpisu do drzewa. Pierwsze
  podejście do `signxml` odrzucało podpis przez 159-bitowy numer seryjny certyfikatu
  (limit `xs:integer` w libxml2) – stąd 63-bitowe numery.
- **Asynchroniczność wszędzie:** uwierzytelnienie, przetwarzanie faktury (100 → 150 → 200),
  zamknięcie sesji i UPO trzeba odpytywać. Faktura ma numer KSeF chwilę wcześniej, niż da się
  ją pobrać (`21165` traktowane jako przejściowe).
- **Limity zapytań** w przesuwnym oknie (na sekundę, minutę i godzinę) – klient ma własny
  limiter i szanuje `Retry-After` przy 429.
- **FA(3) jest drobiazgowy:** kolejność elementów w podsumowaniu, mapowanie stawek na pola
  `P_13_x`/`P_14_x` (np. 0% krajowe, WDT i eksport to różne pola), obowiązkowe `JST`/`GV`
  u nabywcy, adnotacje z wartościami „2” jako „nie dotyczy”, kwoty VAT w PLN przy walucie obcej.
- **Wspólny NIP demo:** KSeF wykrywa duplikat po NIP sprzedawcy i numerze faktury, a wszyscy
  goście demo wystawiają faktury jednej firmy – numery do wysyłki są więc unikalne per gość.
- **Faktury zakupowe w TEST:** żeby było co pobierać, `ksef-hub seed-purchases` wysyła faktury
  „od dostawców” podpisane ich własnymi samopodpisanymi pieczęciami (TEST na to pozwala).

## Uruchomienie

```bash
docker compose up --build                 # http://localhost:8000 (symulator KSeF, ekstrakcja regułowa)
```

Rozwój (Python 3.12+, Git Bash na Windows albo dowolny Linux/macOS):

```bash
python -m venv .venv && source .venv/Scripts/activate   # Linux/macOS: .venv/bin/activate
pip install -e ".[dev]"
docker compose up -d postgres redis
alembic upgrade head
uvicorn ksef_hub.main:app --reload       # + w drugim terminalu: arq ksef_hub.worker.WorkerSettings
```

Prawdziwe środowisko TEST zamiast symulatora:

```bash
ksef-hub make-test-cert --out secrets     # samopodpisana pieczęć firmy demo
# base64 plików do .env jako KSEFHUB_KSEF_CERT_PEM / KSEFHUB_KSEF_KEY_PEM (patrz .env.example)
ksef-hub check-ksef                       # uwierzytelnienie w KSeF TEST
```

## Testy

```bash
pytest                                    # 129 testów, bez sieci (Postgres z compose)
KSEFHUB_LIVE_TESTS=1 pytest -m live       # prawdziwy KSeF TEST: wysyłka, numer, UPO, duplikat
ruff check . && ruff format --check . && mypy src tests migrations
```

- jednostkowe: NIP, walidacja sum i dat, mapowanie stawek, XML vs oficjalny XSD, parser FA(3),
  szyfrowanie, podpis XAdES (weryfikowany niezależnie przez `signxml`), numer KSeF (CRC-8);
- klient KSeF na **nagranych, zanonimizowanych odpowiedziach** prawdziwego API (respx);
- end-to-end przez HTTP: logowanie demo → wgranie przykładu → ekstrakcja → poprawki →
  walidacja → wysyłka do symulatora → numer KSeF i UPO, plus filtry, eksporty, limity, CSRF,
  izolacja danych między użytkownikami;
- test na żywo ze środowiskiem TEST, domyślnie pomijany.

## Wdrożenie

k3s + Helm (`deploy/helm/ksef-hub`) na serwerze dzielonym z innymi projektami: wspólny
Postgres (osobna baza i rola) i Redis, Traefik, cert-manager (HTTPS), obraz z GitHub Actions
w GHCR, limity zasobów, Job migracji, CronJob z fakturami od dostawców. Opis:
[`docs/deploy.md`](docs/deploy.md).

## Struktura

```
src/ksef_hub/
  domain/        model faktury, NIP, walidacja, numer KSeF
  extraction/    tekst/OCR, Gemini, ekstraktor regułowy
  fa3/           generator i parser FA(3), oficjalne XSD
  ksef/          klient API 2.0, XAdES, szyfrowanie, limity, bramka, symulator
  services/      cykl życia faktury, raporty, goście, limity
  web/           FastAPI, szablony Jinja2 + HTMX, wykresy SVG
  worker.py      zadania arq (ekstrakcja, wysyłka, statusy, zakupy, sprzątanie)
```

## Dane i prywatność

Publiczne demo: tylko dane testowe, nie wgrywaj prawdziwych faktur. Konta i pliki gości są
usuwane po 24 h (wylogowanie usuwa je od razu). Jeśli instancja ma klucz Gemini, treść
dokumentu trafia do Google Gemini – strona informuje o tym przed wgraniem pliku.
