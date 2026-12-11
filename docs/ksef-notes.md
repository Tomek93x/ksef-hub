# KSeF 2.0: źródła, wersje i ustalenia

Notatki z lektury oficjalnej dokumentacji (11.12.2026) i z testów na żywo ze środowiskiem TEST.
Przy każdej zmianie klienta KSeF: najpierw sprawdź, czy dokumentacja się nie zmieniła
(`api-changelog.md`), potem zaktualizuj ten plik.

## Źródła

| Źródło | Wersja / stan | Do czego |
|---|---|---|
| [CIRFMF/ksef-api](https://github.com/CIRFMF/ksef-api) – „KSeF 2.0 – Przewodnik dla Integratorów” | commit `5e35900` z 07.12.2026, changelog do **API 2.11.0** (TEST: 02.12.2026) | opis procesów, kody statusów, limity |
| `open-api.json` z tego repozytorium (`info.title = "KSeF API TE"`, serwer `https://api-test.ksef.mf.gov.pl/v2`) | jw. | kontrakty endpointów, schematy JSON, kody błędów |
| Interaktywna specyfikacja środowiska TEST | https://api-test.ksef.mf.gov.pl/docs/v2 | podgląd OpenAPI |
| Schemat FA(3): `faktury/schemy/FA/schemat_FA(3)_v1-0E.xsd` + `bazowe/*_v10-0E.xsd` | sha256 `b646b6b5…c06d958`, przestrzeń nazw `http://crd.gov.pl/wzor/2025/06/25/13775/` | walidacja XML przed wysyłką (kopie w `src/ksef_hub/fa3/schemas/`) |
| Schemat UPO `faktury/upo/schemy/upo-v4-3.xsd` | v4-3 | parsowanie UPO |
| Schemat `AuthTokenRequest` `auth/schemy/schemat_auth_v2-0.xsd` (jest też v2-1) | v2.0 | dokument do podpisu XAdES |
| Referencyjny klient MF [CIRFMF/ksef-client-csharp](https://github.com/CIRFMF/ksef-client-csharp) | commit `d4d9dc4` z 03.12.2026 | wzorzec podpisu XAdES (`SignatureService`), szablon faktury FA(3) |
| Strona MF dla integratorów | https://ksef.podatki.gov.pl (wsparcie dla integratorów → odsyła do repozytoriów CIRFMF) | punkt wejścia |

**Adres API.** W treści zadania pojawił się host `ksef-test.mf.gov.pl` – to adres z czasów
KSeF 1.0. Aktualna dokumentacja 2.0 podaje `https://api-test.ksef.mf.gov.pl/v2` (TEST),
`https://api-demo.ksef.mf.gov.pl/v2` (DEMO, przedprodukcja) i `https://api.ksef.mf.gov.pl/v2`
(PROD). Aplikacja dopuszcza wyłącznie host TEST.

## Środowisko TEST (srodowiska.md)
- Przyjmuje FA(2), FA(3), PEF(3), PEF_KOR(3). Dane **nie są izolowane** między integratorami:
  używamy wyłącznie losowych NIP-ów (z poprawną sumą kontrolną) i fikcyjnych danych.
- **Akceptuje samopodpisane certyfikaty** udające kwalifikowane – dzięki temu integracja działa
  bez kupowania certyfikatu. Osoba: `serialNumber = TINPL-<NIP>` (+ givenName, surname, CN, C);
  pieczęć firmy: `organizationIdentifier = VATPL-<NIP>` (+ O, CN, C; bez givenName/surname).
- Codzienne prace serwisowe 16:00–18:00 (możliwe przerwy) – test na żywo może wtedy padać.
- Limity zapytań 10× wyższe niż na PROD; `POST /testdata/rate-limits/production` włącza produkcyjne.

## Uwierzytelnienie (uwierzytelnianie.md, auth/podpis-xades.md)
1. `POST /auth/challenge` → `challenge` (ważny 10 min), `timestamp`, `timestampMs`, `clientIp`.
2. Dokument `AuthTokenRequest` (ns `http://ksef.mf.gov.pl/auth/token/2.0`): `Challenge`,
   `ContextIdentifier/Nip`, `SubjectIdentifierType = certificateSubject`.
3. Podpis **XAdES-BES otaczany (enveloped)**; detached jest odrzucany. Używamy: exc-C14N,
   SHA-256, RSA-SHA256 (PKCS#1 v1.5, ≥ 2048 b) albo ECDSA-SHA256 (P-256, podpis jako `r||s`),
   referencja do całego dokumentu (transformaty enveloped + exc-c14n) i do `SignedProperties`
   (typ `http://uri.etsi.org/01903#SignedProperties`), `SigningTime`, `SigningCertificate`
   (skrót SHA-256 certyfikatu + IssuerSerial). Struktura jak w `SignatureService` klienta C#.
4. `POST /auth/xades-signature` (`Content-Type: application/xml`) → 202 z `referenceNumber`
   i `authenticationToken` (JWT operacji).
5. `GET /auth/rev2/{referenceNumber}` z `Bearer <authenticationToken>` aż `status.code != 100`.
   `GET /auth/{ref}` jest przestarzałe (wycofanie 15.06.2027) – używamy `rev2`.
   Kody: 100 w toku, 200 sukces, 415 brak uprawnień, 425 unieważnione, 450 zły token,
   460 błąd certyfikatu, 470, 480 zablokowane, 500, 550 anulowane (ponów).
6. `POST /auth/token/redeem` (jednorazowo!) → `accessToken` (krótki, `exp` w JWT) i
   `refreshToken` (do 7 dni). Odświeżenie: `POST /auth/token/refresh` z `Bearer <refreshToken>`.
- Na DEMO/PROD dochodzi weryfikacja OCSP/CRL certyfikatu kwalifikowanego (status 100 może trwać);
  MF rekomenduje tam **certyfikat KSeF** (wydawany przez `/certificates/enrollments`, typ
  `Authentication`), który jest weryfikowany od razu.

**Tokeny KSeF.** Dotychczasowe endpointy tokenów (`POST/GET /tokens`) są oznaczone jako
przestarzałe (wycofanie 30.09.2027); od 01.01.2027 na PROD działają tokeny `rev2`
z określonym okresem ważności. Zgodnie z założeniem projektu (tokeny bezterminowe kończą się
z końcem 2026 r.) w ogóle nie używamy tokenów – tylko certyfikatu.

## Szyfrowanie i sesja interaktywna (sesja-interaktywna.md, bezpieczenstwo/klucze-publiczne-do-szyfrowania.md)
- `GET /security/public-key-certificates` → lista certyfikatów MF (DER w Base64), z polami
  `usage` (`KsefTokenEncryption` / `SymmetricKeyEncryption`), `publicKeyId`
  (SHA-256 z DER `SubjectPublicKeyInfo`, Base64), `validFrom`, `validTo`. Klucz może rotować –
  pobieramy listę przy każdej nowej sesji (cache krótkoterminowy) i wybieramy ważny certyfikat
  z `SymmetricKeyEncryption`.
- Na sesję: losowy klucz AES-256 (32 B) i IV (16 B). Klucz szyfrowany **RSAES-OAEP
  (MGF1-SHA256, SHA-256)**. Faktura: **AES-256-CBC + PKCS#7**.
- `POST /sessions/online` z `formCode = {systemCode: "FA (3)", schemaVersion: "1-0E", value: "FA"}`
  i `encryption = {encryptedSymmetricKey, initializationVector, publicKeyId}` → 201,
  `referenceNumber` sesji, `validUntil` (12 h).
- `POST /sessions/online/{ref}/invoices`: `invoiceHash` i `invoiceSize` (oryginał),
  `encryptedInvoiceHash`, `encryptedInvoiceSize`, `encryptedInvoiceContent` (Base64) → 202,
  numer referencyjny faktury. Weryfikacja jest asynchroniczna.
- `GET /sessions/{ref}/invoices/{invoiceRef}` → `status.code`: 100 przyjęta, 150 w trakcie,
  **200 sukces** (+ `ksefNumber`, `acquisitionDate`, `upoDownloadUrl`), 405, 410 zakres uprawnień,
  415, 430 błąd weryfikacji pliku, 435 błąd odszyfrowania, **440 duplikat**
  (`extensions.originalKsefNumber`), 450 błąd semantyki, 500, 550 (ponów).
- UPO faktury: `GET /sessions/{ref}/invoices/{invoiceRef}/upo` (XML, schemat UPO v4-3, podpisany
  przez MF).
- `POST /sessions/online/{ref}/close` (204) → sesja 170 „zamknięta”, potem 200 z `upo.pages[]`
  (zbiorcze UPO sesji).

## Pobieranie faktur (pobieranie-faktur/*.md, limity/limity-api.md)
- `POST /invoices/query/metadata?pageSize=&pageOffset=&sortOrder=` z filtrami: `subjectType`
  (`Subject1` sprzedawca, **`Subject2` nabywca – faktury zakupowe**), `dateRange`
  (`dateType`: `Issue`/`Invoicing`/`PermanentStorage`, `from`, `to`; maks. 3 miesiące).
  Odpowiedź: `invoices[]`, `hasMore`, `isTruncated` (limit 10 000), `permanentStorageHwmDate`.
- `GET /invoices/ksef/{ksefNumber}` → XML faktury. Zaraz po przyjęciu zwraca 400 z kodem
  **21165 „Faktura … nie jest jeszcze dostępna”** – traktujemy jako błąd przejściowy (ponów).
- MF zaleca synchronizację przyrostową do lokalnej bazy (nie odpytywanie KSeF przy każdej akcji
  użytkownika) i interwał nie krótszy niż 15 min. W aplikacji: synchronizacja uruchamiana
  przyciskiem albo zadaniem cyklicznym, wyniki zapisywane w bazie.

## Limity i błędy
- Limity liczone dla pary (kontekst, IP) w oknach przesuwnych req/s, req/min, req/h.
  Przekroczenie: **429** z nagłówkiem **`Retry-After`** (sekundy); blokada rośnie przy
  powtórkach. Klient: limiter po stronie klienta + ponawianie z `Retry-After` albo wykładniczy
  backoff z losowym rozrzutem.
- Nagłówek `X-Error-Format: problem-details` → błędy jako `application/problem+json`:
  400 `{title, status, detail, errors: [{code, description, details}], traceId}`,
  401, 403 (`reasonCode`: `missing-permissions`, `ip-not-allowed`, …), 410, 429.
  Stary format `{exception: {exceptionDetailList}}` jest przestarzały, ale parser go rozumie.
- Kody błędów spotkane w testach: 21001 nieczytelna treść, 21165 faktura jeszcze niedostępna,
  21405 błąd walidacji danych wejściowych.

## Numer KSeF (faktury/numer-ksef.md)
`NNNNNNNNNN-RRRRMMDD-XXXXXXXXXXXX-CC`: NIP sprzedawcy, data przyjęcia, 12 znaków hex,
CRC-8 (wielomian 0x07, start 0x00) z pierwszych 32 znaków, zapis hex wielkimi literami.
Symulator generuje numery w tym formacie, a walidator sprawdza sumę kontrolną.

## Ustalenia z testów na żywo (11.12.2026)
- Podpis XAdES z naszej implementacji (lxml + cryptography) przyjęty za pierwszym razem dla
  certyfikatu osoby RSA, osoby EC P-256 i pieczęci RSA; status 100 → 200 w ~1 s.
- Nowy losowy NIP z samopodpisanym certyfikatem `TINPL-<NIP>` od razu ma uprawnienia
  właściciela kontekstu (wysyłka faktur działa bez nadawania uprawnień).
- Faktura FA(3) z generatora (2 pozycje, 23% i 5%, przelew, rachunek) przeszła XSD lokalnie
  i weryfikację KSeF: 150 → 200 w ~2 s, numer KSeF nadany, UPO v4-3 pobrane.
- Zamknięcie sesji: 204, status 170, po ~2 s 200 z jedną stroną zbiorczego UPO.
- `clientIp` w odpowiedzi na challenge to publiczny adres klienta – nie zapisujemy go
  w fixture'ach ani logach.
- Pieczęć `VATPL-<NIP>` (samopodpisana) też od razu działa jako właściciel kontekstu – tak
  `ksef-hub seed-purchases` wysyła faktury „od dostawców” (inne NIP-y) na NIP firmy demo.
- Faktura wysłana przez dostawcę jest widoczna w `POST /invoices/query/metadata` nabywcy
  (`subjectType: Subject2`, `dateType: Invoicing`) po kilku sekundach; `GET /invoices/ksef/{n}`
  zwraca XML, który nasz parser FA(3) czyta bez strat (sprawdzone na fakturach innego wystawcy).
- `dateType: Invoicing` to data przyjęcia przez KSeF, nie data wystawienia: faktury z datą
  wystawienia sprzed miesięcy, wysłane dziś, mieszczą się w oknie „ostatnie 90 dni”.
- KSeF wykrywa duplikat po NIP sprzedawcy + numerze faktury (status 440). Wszyscy goście demo
  dzielą jeden NIP, dlatego numery faktur do wysyłki są w demo unikalne per użytkownik.
- `ksef-hub check-ksef` (uwierzytelnienie + lista certyfikatów MF) działa jako szybki test
  konfiguracji po wdrożeniu.
