# KSeF Hub – pytania rekrutacyjne i odpowiedzi

Pytania, które mogą paść na rozmowie o tym projekcie, z krótkimi odpowiedziami opartymi na
kodzie. Ścieżki prowadzą do miejsc, które warto mieć w pamięci.

## Ogólne

**1. Opowiedz w dwóch zdaniach, czym jest KSeF Hub.**
Aplikacja, która zamienia PDF albo zdjęcie faktury w ustrukturyzowane dane (OCR + model
językowy), waliduje je, generuje XML FA(3) zgodny z oficjalnym XSD i wysyła go do
środowiska testowego KSeF 2.0, odbierając numer KSeF i UPO. Ma panel z filtrami, wykresami
i eksportem, a publiczne demo działa bez rejestracji.

**2. Dlaczego akurat KSeF?**
To realny, aktualny problem polskich firm (obowiązek e-faktur od 2026 r.), z trudnym API:
podpis XAdES, szyfrowanie, asynchroniczne statusy, limity. Dobrze pokazuje integrację
z zewnętrznym systemem, a nie tylko CRUD.

**3. Co było najtrudniejsze?**
Uwierzytelnienie XAdES (kanonikalizacja, `SignedProperties`, format podpisu ECDSA) i to, że
dokumentacja KSeF 2.0 bardzo różni się od wersji 1.0 opisanej w większości materiałów
w sieci. Rozwiązaniem było czytanie `open-api.json` i oficjalnego klienta C# oraz szybkie
testy na żywo w środowisku TEST (`docs/ksef-notes.md`).

## KSeF i FA(3)

**4. Jak wygląda uwierzytelnienie w KSeF 2.0?**
`POST /auth/challenge` → dokument `AuthTokenRequest` z challenge i NIP-em → podpis XAdES-BES
(enveloped) certyfikatem → `POST /auth/xades-signature` → odpytywanie statusu do 200 →
`POST /auth/token/redeem` (jednorazowo) daje access i refresh token. Access token jest
odświeżany przed wygaśnięciem, a przy 401 robimy jedną ponowną próbę po pełnym
uwierzytelnieniu (`ksef/auth.py`).

**5. Dlaczego certyfikat, a nie token KSeF?**
Tokeny działają tylko do końca 2026 r. Certyfikat to docelowa metoda; w środowisku TEST
wystarcza samopodpisany (`TINPL-<NIP>` dla osoby, `VATPL-<NIP>` dla pieczęci).

**6. Jak szyfrujesz fakturę?**
Losowy klucz AES-256 i IV na sesję; klucz szyfrowany RSA-OAEP (SHA-256) kluczem publicznym MF
z `/security/public-key-certificates` (certyfikat z użyciem `SymmetricKeyEncryption`).
Faktura: AES-256-CBC z PKCS7, a w żądaniu skróty SHA-256 i rozmiary treści jawnej
i zaszyfrowanej (`ksef/crypto.py`).

**7. Skąd wiesz, że XML jest poprawny?**
Każdy XML przed wysyłką przechodzi walidację oficjalnym XSD FA(3) (pliki MF w repozytorium,
lokalny resolver zamiast pobierania z sieci). Testy budują faktury z różnymi stawkami,
walutą obcą i zwolnieniem i sprawdzają je XSD (`fa3/schema.py`, `tests/test_fa3.py`).

**8. Jakie pułapki ma FA(3)?**
Mapowanie stawek na pola `P_13_x`/`P_14_x` (0% krajowe, WDT i eksport to różne pola),
kolejność elementów, obowiązkowe `JST` i `GV` u nabywcy, adnotacje z wartością „2”
(nie dotyczy), VAT w PLN (`P_14_xW`) przy walucie obcej, VAT liczony od sumy w stawce.

**9. Jak obsługujesz limity i błędy API?**
Własny limiter w przesuwnym oknie (sekunda, minuta, godzina), ponowienia z wykładniczym
backoffem i jitterem dla błędów sieci, 5xx i 429 (z `Retry-After`), mapowanie formatu
problem-details na wyjątki z komunikatem po polsku. Kod 21165 („faktura jeszcze
niedostępna”) jest traktowany jako przejściowy (`ksef/client.py`, `ksef/errors.py`).

**10. Jak testujesz klienta bez dostępu do KSeF?**
Nagrałem prawdziwe odpowiedzi środowiska TEST, zanonimizowałem je (tokeny, IP, podpisy SAS)
i odtwarzam w testach przez `respx`. Osobny test na żywo (`pytest -m live`) jest domyślnie
pomijany i włączany zmienną środowiskową.

**11. Po co symulator KSeF?**
Żeby demo działało bez certyfikatu i żeby testy end-to-end nie zależały od sieci. Symulator
implementuje ten sam protokół co prawdziwa bramka (`KsefGateway`), jest bezstanowy (wynik
zakodowany w numerze referencyjnym), generuje poprawne numery KSeF z CRC-8 i UPO, a na
stronie jest wyraźnie oznaczony.

## Architektura i dane

**12. Jak zapewniasz, że faktura nie zostanie wysłana dwa razy?**
Trzy warstwy: (1) warunkowy `UPDATE invoices SET status='queued' WHERE id=… AND status IN
('validated', …) RETURNING id` – dwa kliknięcia, jedno wygrywa; (2) częściowy unikalny
indeks na (użytkownik, NIP sprzedawcy, numer) dla faktur w kolejce/wysłanych/przyjętych;
(3) deterministyczne id zadania arq. Worker przed wysłaniem sprawdza status i istniejącą
referencję. Jeśli mimo to KSeF zgłosi duplikat (440), mapujemy to na „przyjęta”
z oryginalnym numerem.

**13. Dlaczego arq, a nie Celery?**
Aplikacja jest w pełni asynchroniczna (FastAPI, SQLAlchemy async, httpx), arq działa na
asyncio i Redisie, ma crony i deduplikację po `_job_id`. Celery dodałby drugi model
współbieżności i więcej infrastruktury.

**14. Jak wygląda model danych?**
`users` (goście z `expires_at`), `uploaded_files` (bajty pliku, sha256), `invoices`
(kolumny do filtrowania + pełne dane jako JSONB + pewność pól + XML + dane KSeF + UPO),
`events` (log audytowy). Usunięcie gościa kasuje wszystko kaskadą.

**15. Dlaczego dane faktury jako JSONB, a pola do filtrowania jako kolumny?**
Faktura ma zagnieżdżoną strukturę (strony, pozycje), którą waliduje Pydantic; trzymanie jej
w JSONB upraszcza edycję i wersjonowanie schematu. Kolumny (numer, daty, NIP-y, kwoty)
są zdenormalizowane, bo po nich filtrujemy, sortujemy i agregujemy wykresy.

**16. Jak liczysz VAT do zapłaty?**
VAT należny z faktur sprzedaży minus naliczony z zakupów, tylko faktury przyjęte przez KSeF,
w PLN, grupowane po miesiącu daty wystawienia (świadome uproszczenie opisane przy wykresie).

## AI i ekstrakcja

**17. Jak działa ekstrakcja?**
Najpierw tekst z PDF (`pypdf`); jeśli go brak – render stron i OCR (Tesseract, `pol+eng`);
jeśli OCR niedostępny – obrazy stron trafiają do modelu multimodalnego. Gemini dostaje
`responseSchema` (JSON) i zwraca wartości oraz pewność każdego pola. Wynik waliduje Pydantic;
niepoprawne pola są odrzucane pojedynczo z notatką (`extraction/gemini.py`).

**18. Jak chronisz się przed prompt injection w dokumencie?**
Treść dokumentu jest w osobnej części promptu, oznaczona jako dane, a instrukcja systemowa
mówi, by ignorować polecenia z dokumentu. Co ważniejsze, model nic nie wykonuje – zwraca
JSON, który przechodzi walidację, a wysyłka do KSeF wymaga walidacji biznesowej i decyzji
użytkownika.

**19. Po co ekstraktor regułowy?**
Testy muszą być deterministyczne i offline, a demo musi działać bez klucza API. Ekstraktor
regułowy dobrze czyta faktury w układzie przykładów demo i ma tę samą abstrakcję
(`InvoiceExtractor`).

**20. Co oznacza pewność pola i jak jest pokazana?**
To ocena modelu (albo reguły: etykieta znaleziona, NIP z poprawną sumą kontrolną, wartość
wyliczona). Formularz podświetla pola: zielone ≥ 90%, żółte 70–89%, czerwone < 70% albo
brak. Pole poprawione ręcznie dostaje pewność 100%.

## Bezpieczeństwo i RODO

**21. Gdzie są sekrety?**
Lokalnie w `.env`, w klastrze w Secret (wgrywany przez stdin SSH, nie trafia do historii
powłoki). W kodzie `SecretStr`, `__repr__` bez kluczy i tokenów, tokeny KSeF tylko w pamięci
procesu. Repozytorium nie zawiera certyfikatów (`.gitignore`, sprawdzanie przed commitem).

**22. Jak zapobiegasz wysłaniu czegoś na produkcję KSeF?**
Adres bazowy jest walidowany przy starcie – dozwolony jest tylko host środowiska TEST.

**23. Jakie zabezpieczenia ma aplikacja webowa?**
Podpisane ciasteczko sesji (`HttpOnly`, `SameSite=Lax`, `Secure` na produkcji), token CSRF
dla formularzy i HTMX, CSP `script-src 'self'` (bez skryptów inline), `X-Frame-Options`,
izolacja danych użytkowników (każde zapytanie po `user_id`, test na to), limity dla gości
w Redisie, limit rozmiaru i rozpoznawanie typu pliku po sygnaturze, neutralizacja formuł
w eksporcie CSV, oryginalny plik serwowany z `CSP: sandbox`.

**24. Co z RODO na publicznym demo?**
Komunikat „tylko dane testowe”, informacja, że treść trafia do Google Gemini (gdy jest
klucz), automatyczne usuwanie danych gości po 24 h (cron w workerze), natychmiastowe
usunięcie przy wylogowaniu.

## Testy, CI, wdrożenie

**25. Jak wygląda strategia testów?**
Piramida: dużo testów jednostkowych domeny i FA(3), klient KSeF na nagraniach, testy
serwisów i workera na prawdziwym Postgresie, end-to-end przez HTTP (ASGI) z symulatorem
i „inline” kolejką, test zgodności migracji z modelami, test na żywo opcjonalnie. CI
wymusza testy bazodanowe (nie mogą się po cichu pominąć).

**26. Jak wdrażasz?**
GitHub Actions: lint (ruff, mypy strict), testy z Postgresem, walidacja chartu (helm lint +
kubeconform), obraz do GHCR (tagi `sha-…` i `latest`). Helm na k3s: Deployment API i workera,
Job migracji na rewizję, init containery czekające na migrację, CronJob, Ingress z TLS,
requests/limits, kontenery bez roota z read-only root FS.

**27. Dlaczego Tailwind jest budowany w Dockerze?**
Żeby obraz runtime nie miał Node, a CSS zawierał tylko użyte klasy. Etap `assets` instaluje
przypięte wersje Tailwind CLI i htmx i generuje pliki, które trafiają do pakietu Pythona.

**28. Co byś zrobił dalej?**
Sesja wsadowa (batch) dla wielu faktur, korekty faktur (KOR), obsługa załączników FA(3),
podgląd faktury zakupowej w formacie wizualizacji MF, metryki Prometheus dla czasów
odpowiedzi KSeF, webhook/powiadomienia o odrzuceniu, uprawnienia wielu użytkowników firmy.
