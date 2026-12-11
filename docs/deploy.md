# Wdrożenie

KSeF Hub działa lokalnie w Docker Compose, a produkcyjnie na serwerze k3s, który dzieli
z JobRadar Postgres, Redis, cert-managera i Traefika (opis serwera:
[JobRadar `docs/deploy.md`, „Wdrożenie produkcyjne”](https://github.com/Tomek93x/jobradar/blob/main/docs/deploy.md#wdrożenie-produkcyjne-tomaszhermaneu)).

| Komponent | Zasób | Uwagi |
|---|---|---|
| API (FastAPI) | Deployment + Service | uvicorn `--proxy-headers`; `/healthz` (liveness), `/readyz` (baza + Redis) |
| Worker (arq) | Deployment, strategia Recreate | ekstrakcja (OCR/Gemini), wysyłka do KSeF i odpytywanie statusu, synchronizacja zakupów, cron sprzątający gości |
| Migracje | Job na każdą rewizję | `alembic upgrade head`; API i worker czekają w init container (`ksef-hub wait-for-db --migrated`) |
| Faktury od dostawców | CronJob (co miesiąc, tylko w trybie TEST) | `ksef-hub seed-purchases`: faktury od fikcyjnych dostawców na NIP firmy demo |
| Ingress | Traefik + cert-manager | `ksef.tomaszherman.eu`, TLS z Let's Encrypt, przekierowanie HTTP → HTTPS |
| PostgreSQL, Redis | wspólne (`infra`) | osobna baza i rola `ksefhub`, Redis z osobnym numerem bazy |

Zasoby (requests/limits): API 50m/192Mi → 512Mi, worker 50m/192Mi → 768Mi (OCR i renderowanie
PDF), migracje i init containery po kilkadziesiąt MiB. Kontenery działają bez roota, z systemem
plików tylko do odczytu (zapis tylko do `/tmp` w `emptyDir`).

## Lokalnie: Docker Compose

```bash
cp .env.example .env          # opcjonalnie: klucz Gemini, certyfikat KSeF TEST
docker compose up --build     # http://localhost:8000
```

Obraz buduje się w trzech etapach: `assets` (Node: Tailwind CSS skanuje szablony, kopiuje
htmx), `build` (wirtualne środowisko Pythona), `runtime` (Python + Tesseract z językiem
polskim, bez Node). Bez certyfikatu aplikacja działa z symulatorem KSeF.

## Sekrety

Sekrety są tylko w lokalnym, ignorowanym przez git pliku `.env.prod` i w Secret
`ksef-hub-secrets` w klastrze. Nigdy w repozytorium, values ani logach.

| Klucz | Skąd |
|---|---|
| `KSEFHUB_DATABASE_URL` | `postgresql+asyncpg://ksefhub:<hasło>@postgres.infra.svc.cluster.local:5432/ksefhub` |
| `KSEFHUB_REDIS_URL` | `redis://:<hasło Redis>@redis.infra.svc.cluster.local:6379/<wolny numer bazy>` |
| `KSEFHUB_SESSION_SECRET` | `openssl rand -hex 32` |
| `KSEFHUB_KSEF_NIP` | NIP firmy demo (domyślny z `ksef_hub.demo.companies`) |
| `KSEFHUB_KSEF_CERT_PEM`, `KSEFHUB_KSEF_KEY_PEM` | `ksef-hub make-test-cert` (base64 plików PEM); bez nich: symulator |
| `KSEFHUB_GEMINI_API_KEY` (opcja) | Google AI Studio; wtedy też `KSEFHUB_LLM_PROVIDER=gemini` w `config` |

### Model Gemini

Model jest przypięty: `KSEFHUB_GEMINI_MODEL=gemini-3.5-flash-lite` (domyślnie w `config.py`
i jawnie w `values-prod.yaml`). Powód: 11.12.2026 zapytania o `gemini-2.5-flash` Google
obsługiwał już modelem `gemini-3.5-flash-lite` (pole `modelVersion` odpowiedzi, zapisywane
w fakturze jako `extraction_model`). Model zmieniał się więc bez zmiany w kodzie, a z nim
jakość odczytu i oceny pewności. Przy jawnej nazwie zmiana modelu to świadoma decyzja:
nowa wartość w `values-prod.yaml`, test na kilku fakturach, `helm upgrade`. Uwaga przy zmianie
generacji: Gemini 3.x odrzuca `thinkingBudget: 0` (HTTP 400 „invalid argument”) i przyjmuje
`thinkingLevel`; ekstraktor dobiera parametr po nazwie modelu (`thinking_config`), a treść błędu
od Google trafia do logu workera („gemini request failed”). Dostępne modele:
`curl -H "x-goog-api-key: $KLUCZ" https://generativelanguage.googleapis.com/v1beta/models`.

Certyfikat do środowiska TEST jest samopodpisany (pieczęć `VATPL-<NIP>`): KSeF TEST je
akceptuje, więc nie trzeba niczego zamawiać. Generowanie bez wypisywania klucza na ekran:

```bash
ksef-hub make-test-cert --out secrets          # secrets/ jest w .gitignore
printf 'KSEFHUB_KSEF_CERT_PEM=%s\nKSEFHUB_KSEF_KEY_PEM=%s\n' \
  "$(base64 -w0 secrets/ksef-test-cert.pem)" "$(base64 -w0 secrets/ksef-test-key.pem)" >> .env.prod
```

## Pierwsze wdrożenie na tomaszherman.eu

1. **Baza i rola** (na serwerze; hasło tylko na stdin):
   ```bash
   DB_PASSWORD=$(openssl rand -hex 32)
   printf '%s' "$DB_PASSWORD" | ssh admin@tomaszherman.eu sudo create-app-db ksefhub
   ```
2. **Numer bazy Redis:** JobRadar używa `/0`, Airport `/1`. Sprawdź wolny:
   `ssh admin@tomaszherman.eu "kubectl -n infra exec deploy/redis -- sh -c 'redis-cli -a \"\$REDIS_PASSWORD\" --no-auth-warning info keyspace'"`.
3. **`.env.prod`** z kluczami z tabeli wyżej (lokalnie, nie commitować).
4. **Secret** z pliku przez stdin SSH, bez wyświetlania:
   ```bash
   grep -v -e '^#' -e '^$' .env.prod | ssh admin@tomaszherman.eu \
     'kubectl create namespace ksef-hub --dry-run=client -o yaml | kubectl apply -f - &&
      kubectl -n ksef-hub create secret generic ksef-hub-secrets --from-env-file=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -'
   ```
5. **Chart** (obraz z CI: `ghcr.io/tomek93x/ksef-hub:sha-<commit>`, pakiet publiczny):
   ```bash
   scp -r deploy/helm admin@tomaszherman.eu:ksef-hub-deploy
   ssh admin@tomaszherman.eu 'helm upgrade --install ksef-hub ksef-hub-deploy/ksef-hub -n ksef-hub \
     -f ksef-hub-deploy/values-prod.yaml --set image.tag=sha-<commit> --wait --timeout 10m'
   ```
6. **Sprawdzenie:**
   ```bash
   kubectl -n ksef-hub get pods,certificate
   curl -sI https://ksef.tomaszherman.eu/healthz
   kubectl -n ksef-hub exec deploy/ksef-hub-api -- ksef-hub check-ksef   # tryb TEST
   kubectl -n ksef-hub create job seed-now --from=cronjob/ksef-hub-seed-purchases  # faktury zakupowe
   ```

## Aktualizacja i rollback

```bash
helm upgrade ksef-hub ksef-hub-deploy/ksef-hub -n ksef-hub -f ksef-hub-deploy/values-prod.yaml --set image.tag=sha-<commit>
helm rollback ksef-hub <rewizja> -n ksef-hub
```

Zmiana sekretów: popraw `.env.prod`, powtórz krok 4 i
`kubectl -n ksef-hub rollout restart deploy`.

## Rozwiązywanie problemów

| Objaw | Przyczyna i rozwiązanie |
|---|---|
| Pody wiszą na `Init:0/1` | Czekają na migrację: `kubectl -n ksef-hub logs job/ksef-hub-migrate-<N> -c migrate`; błąd hasła: sprawdź `KSEFHUB_DATABASE_URL`. |
| Plakietka „Symulator KSeF” mimo certyfikatu | Brak `KSEFHUB_KSEF_CERT_PEM`/`KEY_PEM` w Secret albo `KSEFHUB_KSEF_MODE=simulator`; `ksef-hub check-ksef` w podzie API pokaże przyczynę. |
| Wysyłka kończy się błędem 401/403 | Certyfikat dla innego NIP niż `KSEFHUB_KSEF_NIP` albo wygasł (ważny rok): wygeneruj nowy. |
| Brak faktur zakupowych w TEST | Ministerstwo czyści środowisko TEST; uruchom `seed-now` (krok 6). |
| Skany bez odczytu | Worker bez Tesseracta (obraz inny niż z Dockerfile) albo plik powyżej 5 stron (`MAX_PAGES`). |
