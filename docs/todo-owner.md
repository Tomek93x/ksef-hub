# Do zrobienia przez właściciela

Rzeczy, których nie da się (albo nie wolno) zrobić automatycznie. Aplikacja działa bez nich
w trybie zastępczym; każda pozycja mówi, co daje i jak to zrobić.

## 1. Klucz Gemini API (zrobione na produkcji 2026-12-11)
Produkcja (ksef.tomaszherman.eu) ma osobny klucz w Secret `ksef-hub-secrets` i
`KSEFHUB_LLM_PROVIDER: gemini` w `values-prod.yaml`. Poniższe kroki dotyczą lokalnego `.env`
i ewentualnej wymiany klucza.

**Bez tego:** ekstrakcja działa na regułach (`KSEFHUB_LLM_PROVIDER=fake`): bezbłędnie czyta
przykładowe faktury demo, słabo dowolne dokumenty, a skanów bez OCR nie czyta wcale.
**Z kluczem:** treść wgranych dokumentów trafia do Google Gemini – strona informuje o tym
gości (baner, strona „Dane i prywatność”, formularz wgrywania).

1. Wejdź na https://aistudio.google.com/apikey i utwórz klucz (albo użyj tego samego, co
   w JobRadar: `JOBRADAR_GEMINI_API_KEY` w `~/PycharmProjects/jobradar/.env.prod`).
2. Lokalnie dopisz do `.env`:
   ```
   KSEFHUB_LLM_PROVIDER=gemini
   KSEFHUB_GEMINI_API_KEY=<klucz>
   ```
3. Na serwerze: dopisz `KSEFHUB_GEMINI_API_KEY=<klucz>` do `.env.prod`, wgraj Secret
   (`docs/deploy.md`, krok 4) i ustaw `KSEFHUB_LLM_PROVIDER: gemini` w
   `deploy/helm/values-prod.yaml` (sekcja `config`), potem `helm upgrade`.

## 2. Certyfikat do KSeF TEST (nic nie trzeba robić)
Środowisko TEST akceptuje samopodpisane certyfikaty (sprawdzone na żywo: osoba RSA/EC
i pieczęć firmy). Polecenie

```bash
ksef-hub make-test-cert --out secrets        # domyślnie pieczęć dla NIP firmy demo
```

zapisuje certyfikat i klucz w `secrets/` (w `.gitignore`, uprawnienia 600) i nie wypisuje
klucza na ekran. Aplikacja czyta je ze zmiennych `KSEFHUB_KSEF_CERT_PEM` /
`KSEFHUB_KSEF_KEY_PEM` (base64 plików; lokalnie `.env`, w klastrze Secret). Sprawdzenie:
`ksef-hub check-ksef`. Bez certyfikatu aplikacja działa w trybie **symulatora KSeF**
(wyraźnie oznaczonym na stronie).

Na DEMO/PROD potrzebny byłby certyfikat kwalifikowany albo certyfikat KSeF – projekt celowo
z nich nie korzysta (adres jest blokowany w konfiguracji, dozwolone jest tylko TEST).

## 3. Tokeny KSeF (nie dotyczy)
Tokeny KSeF działają tylko do końca 2026 r.; projekt od początku uwierzytelnia się
certyfikatem (XAdES), więc nic nie trzeba migrować.
