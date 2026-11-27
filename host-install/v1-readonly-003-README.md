# READONLY-003 — isolerad Calendar-only-acceptans

Detta steg använder ordinarie stagingläsare och Family-planering, utan
scheduler, Gmail, providerinspektion eller Calendar-writer. Den syntetiska
profilen kan skapas separat i en lokal temporär katalog med
`0700`-kataloger och `0600`-konfigurationsfiler. Den innehåller två fiktiva
barn, två fiktiva källkalendrar och ett annat fiktivt Family-mål. Den har
ingen OAuth-token. `validate` PASS; `preflight` ger avsiktligt
`TEST_VALUES_REMAIN_HOLD`. Denna `/tmp`-profil är inte en liveprofil och
kan försvinna vid omstart.

## Ägarens separata privata profil

Skapa en beständig, ny profil **utanför källkodsträdet** i betrodd
SERVER-terminal. Kommandot avbryter om katalogen redan finns och skriver
aldrig över en tidigare profil:

```bash
cd /path/to/family-activity-sync
FAS_PROFILE="$HOME/.config/family-activity-sync-live/v1-readonly-003"
PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 python3 host-install/v1-readonly-003.py scaffold --profile "$FAS_PROFILE"
PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 python3 host-install/v1-readonly-003.py validate --profile "$FAS_PROFILE"
```

Profilen har `mode=read_only`, `provider_inspection=false`, alla tre
skrivflaggor false, inga Gmail-källor och ingen provider-/writercredential.
Ändra endast de privata filerna i `config/`; bevara `0600` och kataloger
`0700`. Använd inga produktions-ID:n, tokenfiler eller journaler.

1. Skapa två **separata testkällkalendrar** och ett tredje, separat
   **Family-testmål** i familjens eget Googlekonto. Kontot som skapar den
   privata OAuth-token måste kunna läsa alla tre. Lägg minst en framtida
   aktivitet med `Training`-prefix i vardera källa och gärna en avsiktligt
   okänd titel för HOLD-kontroll. Ändra käll-ID:n i både
   `google-readonly.json` och `family.json`, och mål-ID i `family.json`.
   Bind varje källa till rätt fiktivt/nytt barn. Byt alla syntetiska
   `example.invalid`-värden, inklusive konto, avsändarfält och mottagare,
   mot egna privata testvärden. Denna anvisning skapar inga kalenderposter.
2. Använd en **egen** Google OAuth Desktop-klient enligt den redan
   dokumenterade Google-quickstart-vägen i `docs/INSTALL-SV.md`. Begär
   **endast** `https://www.googleapis.com/auth/calendar.events.readonly`.
   Spara authorized-user-JSON som
   `$FAS_PROFILE/config/calendar-reader-token.json` med mode `0600`.
   `google-auth-oauthlib` finns i `requirements-google.txt` för det
   separata, manuella samtyckessteget. Skicka aldrig klientfil, token eller
   kalender-ID till ChatGPT eller Git.
3. Använd en separat Python 3.12-venv om paket saknas. Installera bara de
   dokumenterade Google-beroendena för denna kalenderprofil:

   ```bash
   python3.12 -m venv "$FAS_PROFILE/venv"
   "$FAS_PROFILE/venv/bin/python" -m pip install -r requirements-google.txt
   ```

   Detta är ett senare värdsteg; inga paket installerades i READONLY-003.
   Ingen Playwright-/providerinstallation behövs för detta prov.

## Ett enda senare verkligt läsprov

Kör först läsande `validate` och `preflight`. De granskar filrättigheter,
bindningar, kvarvarande syntetiska värden och Calendar-only-scope utan
Google-API-anrop. När båda PASS, kör `run` **en gång**:

```bash
cd /path/to/family-activity-sync
FAS_PROFILE="$HOME/.config/family-activity-sync-live/v1-readonly-003"
PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 "$FAS_PROFILE/venv/bin/python" host-install/v1-readonly-003.py validate --profile "$FAS_PROFILE"
PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 "$FAS_PROFILE/venv/bin/python" host-install/v1-readonly-003.py preflight --profile "$FAS_PROFILE"
PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 "$FAS_PROFILE/venv/bin/python" host-install/v1-readonly-003.py run --profile "$FAS_PROFILE"
```

`run` använder bara Calendar GET/list via befintlig Google-läsare, läser
alla konfigurerade källor och hela Family-målet, och planerar utan att
anropa `execute_one`. En OAuth-refresh kan anropa Googles tokenendpoint;
den är inte ett Calendar-write. Källfel eller ofullständigt mål ger HOLD,
aldrig en tom kalender. Osäkra titlar räknas som HOLD. En reserverad
`journal/attempt.json` stoppar omkörning. `journal/result.json` innehåller
endast sanerade antal, status och källkompletthet. `journal/private-review.json`
kan innehålla privata titlar och projektioner och har mode `0600`.
`journal/overview.html` är en lokal statisk översikt med samma privata
filrättighet. Den grupperar redan befintliga aktiviteter, föreslagna
ändringar och HOLD. Öppna den lokalt efter provet; den får inte läggas i
Git eller en publik webbserver. Vid ofullständig läsning visas en global
HOLD utan att kalendern behandlas som tom. En helt syntetisk
syntetiskt exempel i testsviten
visar formatet utan familjeuppgifter.
Terminalen skriver bara fasta statuskoder och antal. CREATE/UPDATE/CANCEL
är **planförslag**, aldrig skrivgodkända eller utförda.

Krav före liveprovet: tre riktiga testkalendrar, ersatta privata
konfigurationsvärden, Calendar-only-token med läsrätt, separat venv och
två PASS från `validate`/`preflight`. Inget av detta har gjorts i
READONLY-003. Ingen scheduler eller tjänst ska startas.
