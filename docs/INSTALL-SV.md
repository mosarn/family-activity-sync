# Installera V1 read_only-beta

Kör från källkodspaketets rot med Python 3.12. Paketindex behövs normalt för beroendena. Lägg familjeuppgifter och token utanför källkodsträdet.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[family-config,google-readonly]'
install -d -m 700 "$HOME/.config/family-activity-sync"
install -m 600 config/examples/family.example.yaml "$HOME/.config/family-activity-sync/family.yaml"
```

Fyll i `family.yaml`: föräldrar, barn, källkalendrar, Family Calendar-mål, föreningar, lag och bevakade aktivitetstyper. Exemplet är syntetiskt och kan valideras utan nätkontakt. `validate` kontrollerar YAML och befintliga JSON-scheman. Det styrker inte deltagande eller Google-åtkomst.

En **bevakad aktivitet** är ett urval av möjliga källposter. En **personligt verifierad aktivitet** kräver en styrkt personlig bindning, exakt känd Family-kopia eller uttryckligt personlig `calendar_only`-källa med barn. Övriga föreningsposter är osäkra kandidater, inte barnets schema. HOLD betyder att källa, identitet eller plan måste granskas.

## Google och direkt iCal

Använd ett Google Cloud-projekt som familjen kontrollerar. Aktivera Calendar API, konfigurera OAuth-skärmen och ladda ned en **Desktop app**-klient enligt [Googles Calendar-guide](https://developers.google.com/workspace/calendar/api/quickstart/python). En befintlig Desktop-klient i familjens projekt kan återanvändas om den har rätt API och OAuth-inställningar; skapa ingen extra klient bara för FamilySync. Om projektet är i testläge måste kontot vara tillåten testanvändare. För externa appar i läget Testing kan en Calendar-refresh-token löpa ut efter sju dagar enligt [Googles OAuth-dokumentation](https://developers.google.com/identity/protocols/oauth2); räkna då med nytt samtycke för fortsatt preview. Lägg klient-JSON utanför Git i samma privata katalog som YAML och sätt filrättighet `0600`.

Kör detta på datorn där webbläsaren öppnas. Kommandot öppnar Googles samtycke via en tillfällig lokal callback, begär **endast Calendar events read** och skapar en ny tokenfil utan att skriva över en befintlig:

```sh
install -m 600 /sökväg/till/nedladdad-desktop-klient.json "$HOME/.config/family-activity-sync/google-client.json"
.venv/bin/family connect-google --client "$HOME/.config/family-activity-sync/google-client.json" --token "$HOME/.config/family-activity-sync/google-reader-token.json"
```

Välj det Googlekonto som har läsbehörighet till **varje** vald källkalender och Family-målet. Kontot måste också anges som `google.reader_account` i YAML. Tokenfilen är privat (`0600`); lägg den aldrig i Git. En tidigare token kan användas om den har exakt Calendar events read eller exakt Calendar events read plus Gmail read. `connect-google` begär bara Calendar-scope för denna beta. Om token saknar refresh-behörighet eller Google ger andra scope, avbryts anslutningen utan tokenfil. Ta hand om en befintlig token separat innan ett nytt försök. En separat privat `--secrets`-katalog (`0700`) kan användas för token vid preview.

**Serverinstallation:** kör `connect-google` på en lokal dator med webbläsare och samma FamilySync-version. Överför sedan enbart `google-reader-token.json` via en betrodd krypterad kanal till serverns privata katalog (`0700`) och verifiera `0600` på filen innan `preview` körs där. Desktop-klienten behöver inte kopieras separat: tokenfilen innehåller dess klientuppgifter och ska därför skyddas som en hemlighet. Kommandot öppnar en lokal callback på den dator där det körs; ett vanligt SSH-anrop till en server utan lokal webbläsare är inte den dokumenterade vägen. Om samtycket avbryts eller callbacken uteblir avslutas försöket efter tio minuter utan att skapa tokenfilen.

En direkt HTTPS-iCal-URL anges genom privat `url_file` i YAML. URL:en ligger i en separat `0600`-fil, och barnen binds uttryckligen. Det syntetiska exemplet har ingen direkt iCal-källa.

## Läs och granska

Använd `mode: read_only` och `check_personal_invitations: false`. Kör `family validate` efter YAML-ändringarna och kontrollera kalender-ID:n och läsdelningen i Google. `family preview` kräver alla skrivflaggor av och skapar en ny privat engångskatalog (`0700`):

```sh
.venv/bin/family validate --config "$HOME/.config/family-activity-sync/family.yaml"
.venv/bin/family preview --config "$HOME/.config/family-activity-sync/family.yaml" --output "$HOME/.config/family-activity-sync/preview-001"
```

Lägg till `--secrets /privat/katalog` om lästoken ligger separat. Välj ett nytt outputnamn för varje prov; gammalt resultat skrivs inte över. Öppna `overview.html` lokalt. Där visas personligt verifierade aktiviteter, lagaktiviteter som **ännu inte är bekräftade** och övriga osäkra kandidater. Ange barn, förening, lag, kalenderkälla och vid behov `group: LT9 Vit` i rätt `memberships`-rad i familjens privata YAML. En fristående lagkod som `F2017` eller en entydig hel gruppfras som `LT9 Vit` kan då kopplas till rätt barn och källa. `P14` likställs inte med `P2014`. Osäkra delsträngar och tvetydiga träffar förblir osäkra; en lag- eller gruppträff ger aldrig bevis för personligt deltagande eller en planerad kalenderåtgärd. En okänd aktivitetstyp markeras som ej stödd i stället för att gissas som träning eller match. Den exakta Calendar-läsbehörigheten kontrolleras även efter en eventuell tokenförnyelse i minnet; misslyckad förnyelse ger HOLD och tokenfilen skrivs inte om. `result.json` ger källstatus och antal; `uncertain_candidates` omfattar även lagaktiviteterna. `private-review.json` innehåller personliga detaljer och får inte publiceras. Ingen scheduler, Calendar-skrivning, provider-Save eller e-postsändning görs.

Engelska Family-texter är standard. `communication_language: sv` väljer svenska standardtexter. Originalnamn och platsnamn behålls. Ny familjs live-OAuth, fullständig faktisk källåtkomst och obevakad schedulerdrift är inte verifierade av syntetiska tester. Digest-utskick, OSA och Calendar-skrivning ingår inte i denna beta.

För den lokala read_only-Digest-vyn efter en lyckad Family-preview, följ [Daily Digest preview](DAILY-DIGEST-PREVIEW.md). Den skapar privata HTML/text-filer utan Gmail-sändning.

**Endast lokal, opublicerad leveranskandidat:** [Daily Digest delivery](DAILY-DIGEST-DELIVERY.md) beskriver separat Gmail-konfiguration, opt-in `--execute`, en enda dagsreservation och hur användaren kan lägga kommandot i sin egen enda schemaläggare. Exempelkonfigurationen är inaktiv. Officiell OSA-data och separata OSA-mejl ingår ännu inte i den offentliga vägen. Ingen timer installeras av paketet.

**Lokal 004-kandidat:** [Officiell OSA-integration](OFFICIAL-RSVP.md) beskriver biblioteksvägen som förenar befintlig Digest med Svenskalag, SportAdmin och mobilformuläret. Den är inaktiv som standard. Live-drift kräver installationsspecifik, oberoende avsändarverifiering för Gmail-intake och en enda egen schemalagd kedja; paketet installerar ingen OSA-timer.

**Lokal 005-kandidat:** [Family Calendar-writer](CALENDAR-WRITER.md) beskriver en inaktiv biblioteksväg från komplett Family-preview till en exakt CREATE/UPDATE/REUSE med befintlig journal och läsande kontroll. Den kräver separat privat Calendar-skrivtoken, målbehörighet, uttrycklig aktivering och en enda vald schemaläggning. Ingen ny OAuth eller timer ingår.
