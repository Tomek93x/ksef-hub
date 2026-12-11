# Do zrobienia przez właściciela

Rzeczy, których nie da się (albo nie wolno) zrobić automatycznie. Aplikacja działa bez nich
w trybie zastępczym; każda pozycja mówi, co daje i jak to zrobić.

## 1. Klucz Gemini API (opcjonalne, zalecane na produkcji)
**Bez tego:** ekstrakcja działa na regułach (`KSEFHUB_LLM_PROVIDER=fake`): dobrze czyta
przykładowe faktury demo, słabo dowolne dokumenty.

1. Wejdź na https://aistudio.google.com/apikey i utwórz klucz (albo użyj tego samego, co
   w JobRadar: `JOBRADAR_GEMINI_API_KEY` w `~/PycharmProjects/jobradar/.env.prod`).
2. Lokalnie dopisz do `.env`:
   ```
   KSEFHUB_LLM_PROVIDER=gemini
   KSEFHUB_GEMINI_API_KEY=<klucz>
   ```
3. Na serwerze klucz trafia do Secret `ksef-hub-secrets` (instrukcja w `docs/deploy.md`).

## 2. Certyfikat do KSeF TEST (nic nie trzeba robić)
Środowisko TEST akceptuje samopodpisane certyfikaty. Polecenie
`ksef-hub ksef make-test-cert --nip <NIP>` (albo `--random`) generuje certyfikat i klucz
do katalogu `secrets/` (w `.gitignore`); aplikacja czyta je ze zmiennych
`KSEFHUB_KSEF_CERT_PEM` / `KSEFHUB_KSEF_KEY_PEM` (lokalnie `.env`, w klastrze Secret).
Bez certyfikatu aplikacja działa w trybie **symulatora KSeF** (wyraźnie oznaczonym na stronie).

Na DEMO/PROD potrzebny byłby certyfikat kwalifikowany albo certyfikat KSeF – projekt celowo
z nich nie korzysta (tylko środowisko testowe).
