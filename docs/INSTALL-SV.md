## Read-only 1.1: local Family overview

For a calendar-only family, use `mode=read_only`,
`provider_inspection=false` and all write flags `false`. The Google reader
then requires only the Calendar read scope and creates no Gmail client.
Follow the [isolated profile guide](../host-install/v1-readonly-003-README.md)
to configure children, Google sources and a separate Family target; validate
the configuration, run a single read-only review, then open the private local
`journal/overview.html`. It separates existing activities, unexecuted
calendar proposals and HOLD rows needing manual review. An incomplete source
or destination is HOLD, never an empty calendar. No proposed action is
performed. A real new-family OAuth acceptance and unattended scheduler run
are not yet verified.

# Installation av read_only-beta

Detta paket är en teknisk kandidat för en egen, privat installation. Den
schemalagda körvägen behöver Python 3.12, paket från `requirements-live.txt`
och privata Google reader-credentials med läsrätt till relevanta kalendrar.
En Docker/Compose-väg finns, men är inte slutligt verifierad för en ny
familjs verkliga konton. Använd endast en separat privat konfigurations-
och journalkatalog utanför källträdet.

Kopiera de tre angivna syntetiska filerna i `config/examples/` till den
privata konfigurationskatalogen och ersätt samtliga exempelvärden med egna,
verifierade källor och barnbindningar. Sätt `installation.json` till
`mode=read_only`, `provider_inspection=false` och `gmail_send`,
`provider_save`, `calendar_write` till `false`. Välj valfritt
`communication_language=en|sv`; saknat fält betyder engelska. Fyll
Google reader-token med exakt de lässcope som koden kräver. Håll privata
filer `0600` och kataloger `0700`. Lägg aldrig token, personliga länkar,
godkända familjetexter eller journaler i repositoryt.

Compose-tjänsten `live_scheduler` är långlivad; källkodskommandot står nedan.
Den vanliga Compose-filen innehåller även en mobil tjänst som inte ingår
i denna beta. Kontrollera er privata profil och kör först nätlösa tester.
Ett generellt, fristående onboardingflöde för nya familjer är ännu inte
slutverifierat; ingen publik rekommendation om automatisk drift ges här.

En lokal nätlös testkörning från projektroten, med testberoenden
installerade i en separat miljö:

```bash
PYTHONPATH=src python -m pytest -q tests
```

Verklig körning kräver egna credentials och nätåtkomst och ligger utanför
denna kandidats nätlösa verifiering. Vid ofullständig läsning, oklar
identitet eller osäkert innehåll ska resultatet vara HOLD. Aktivera inte
skrivflaggor för att kringgå HOLD.

## Exakt källkodsväg

Följande kommandon körs från roten av det uppackade paketet. Den privata
katalogen ligger utanför källträdet. Python 3.12 måste ha venv och pip;
paketinstallationen kräver normalt ett Pythonpaketindex:

    FAS_PRIVATE_ROOT="$HOME/.config/family-activity-sync"
    install -d -m 700 "$FAS_PRIVATE_ROOT" "$FAS_PRIVATE_ROOT/config" "$FAS_PRIVATE_ROOT/journal"
    python3.12 -m venv "$FAS_PRIVATE_ROOT/venv"
    "$FAS_PRIVATE_ROOT/venv/bin/python" -m pip install -r requirements-live.txt
    install -m 600 config/examples/installation.example.json "$FAS_PRIVATE_ROOT/config/installation.json"
    install -m 600 config/examples/google-readonly.example.json "$FAS_PRIVATE_ROOT/config/google-readonly.json"
    install -m 600 config/examples/family.example.json "$FAS_PRIVATE_ROOT/config/family.json"

För kalenderläsning med provider_inspection=false behövs bara dessa tre
konfigurationsfiler. I installation.json: välj mode=read_only, låt alla tre
skrivflaggor vara false, bind de faktiska barnen, ange components för google
och family samt credentials för google_reader_token. digest.sender ska vara
samma konto som google-readonly.json/account. Engelska är standard om
communication_language saknas; sv väljer svenska. Kontrollera att barn-ID:n
och käll-ID:n överensstämmer mellan filerna. I family.json krävs minst en
Googlebunden source, ett separat Family Calendar-mål och minst en invitee;
direkta HTTPS-iCal/ICS-källor kan läggas till under calendar_only_sources
med stabilt id, type=calendar_only, url och explicit children. Denna beta
stöder ännu inte en profil med enbart direkt iCal.

Kontrollera schema och skrivflaggor lokalt utan token eller nätkontakt:

    FAS_CONFIG_ROOT="$FAS_PRIVATE_ROOT/config" PYTHONPATH=src "$FAS_PRIVATE_ROOT/venv/bin/python" - <<'PY'
    import os
    from pathlib import Path
    from v01_integration import load_family_bundle
    installation, *_ = load_family_bundle(Path(os.environ["FAS_CONFIG_ROOT"]))
    assert installation.mode == "read_only"
    assert installation.provider_inspection is False
    assert all(value is False for value in installation.writes.values())
    print("READ_ONLY_CONFIG_PASS")
    PY

Full verklig läsning kräver en separat Google OAuth authorized_user-token
under config/ med filrättighet 0600. Läsaren kräver exakt två scopes:
gmail.readonly och calendar.events.readonly enligt google_readonly.SCOPES,
även när Gmail-inspektion är avstängd. Kontot behöver läsåtkomst till
källkalendrarna och Family-målet. Skapa egen OAuth-klient och token utanför
paketet enligt Googles Gmail- och Calendar-guider, men använd projektets
två exakta scopes i stället för guidernas enskilda exempelscope:

    https://developers.google.com/workspace/gmail/api/quickstart/python
    https://developers.google.com/workspace/calendar/api/quickstart/python

Projektet har ingen interaktiv OAuth-registreringsingång. Den valfria
requirements-google.txt innehåller google-auth-oauthlib för separat
registrering. Använd aldrig en produktions-A03-token som installationstest.

När den privata profilen och token har verifierats startas den avsedda
långlivade ingången från paketroten:

    FAS_CONFIG_ROOT="$FAS_PRIVATE_ROOT/config" FAS_JOURNAL_ROOT="$FAS_PRIVATE_ROOT/journal" PYTHONPATH=src "$FAS_PRIVATE_ROOT/venv/bin/python" -m live_runtime scheduler

Scheduler har ingen engångsflagga. Mobil tjänst ingår inte i denna beta.
Källkodens syntetiska start och Family-planering har testats i en ren
temporär katalog utan externa paket eller nätkontakt. Extern
beroendeinstallation och en ny familjs verkliga OAuth-/kalenderåtkomst
har inte verifierats i det nätlösa testet.
