# Installera V1 read_only-beta

Kör från källkodspaketets rot med Python 3.12. Paketindex behövs normalt för beroendena. Lägg familjeuppgifter och token utanför källkodsträdet.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[family-config,google-readonly]'
install -d -m 700 "$HOME/.config/family-activity-sync"
install -m 600 config/examples/family.example.yaml "$HOME/.config/family-activity-sync/family.yaml"
.venv/bin/family validate --config "$HOME/.config/family-activity-sync/family.yaml"
```

Fyll i `family.yaml`: föräldrar, barn, källkalendrar, Family Calendar-mål, föreningar, lag och bevakade aktivitetstyper. Exemplet är syntetiskt och kan valideras utan nätkontakt. `validate` kontrollerar YAML och befintliga JSON-scheman. Det styrker inte deltagande eller Google-åtkomst.

En **bevakad aktivitet** är ett urval av möjliga källposter. En **personligt verifierad aktivitet** kräver en styrkt personlig bindning, exakt känd Family-kopia eller uttryckligt personlig `calendar_only`-källa med barn. Övriga föreningsposter är osäkra kandidater, inte barnets schema. HOLD betyder att källa, identitet eller plan måste granskas.

## Google och direkt iCal

Skapa en egen Google OAuth authorized-user-token med Calendar events read scope. Calendar-only-läge accepterar exakt Calendar events read eller exakt Calendar events read plus Gmail read. Skrivscope och extra/otydliga scope avvisas. Förvara token som `google-reader-token.json` med filrättighet `0600` bredvid YAML, eller i en separat privat `--secrets`-katalog (`0700`). Kontot måste få läsa samtliga valda källkalendrar och Family-målet. Projektet skapar inte token interaktivt; se [Googles Calendar-guide](https://developers.google.com/workspace/calendar/api/quickstart/python) med eget konto.

En direkt HTTPS-iCal-URL anges genom privat `url_file` i YAML. URL:en ligger i en separat `0600`-fil, och barnen binds uttryckligen. Det syntetiska exemplet har ingen direkt iCal-källa.

## Läs och granska

Använd `mode: read_only` och `check_personal_invitations: false`. `family preview` kräver alla skrivflaggor av och skapar en ny privat engångskatalog (`0700`):

```sh
.venv/bin/family preview --config "$HOME/.config/family-activity-sync/family.yaml" --output "$HOME/.config/family-activity-sync/preview-001"
```

Lägg till `--secrets /privat/katalog` om lästoken ligger separat. Välj ett nytt outputnamn för varje prov; gammalt resultat skrivs inte över. Öppna `overview.html` lokalt. Där visas befintliga aktiviteter, föreslagna men **inte utförda** åtgärder och HOLD. `result.json` ger källstatus och antal. `private-review.json` innehåller personliga detaljer och får inte publiceras. Ingen scheduler, Calendar-skrivning, provider-Save eller e-postsändning görs.

Engelska Family-texter är standard. `communication_language: sv` väljer svenska standardtexter. Originalnamn och platsnamn behålls. Ny familjs live-OAuth, fullständig faktisk källåtkomst och obevakad schedulerdrift är inte verifierade av syntetiska tester. Digest-utskick, OSA och Calendar-skrivning ingår inte i denna beta.
