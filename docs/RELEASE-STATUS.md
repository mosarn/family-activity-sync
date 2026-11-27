# Read-only 1.1 candidate status

The published 046 beta remains unchanged. This separate 1.1 candidate adds
Calendar-only scope, an isolated one-shot review entry and a private static
Family overview. The 1.1 code has only synthetic, networkless verification.
A prior real Family read used a different private family profile; it does not
prove new-family OAuth or unattended scheduler operation. Calendar writes,
provider Save and Digest dispatch remain disabled. CREATE/UPDATE/CANCEL are
proposals, not approvals.

# Read_only beta — verifierad nivå och begränsningar

Ett privat engångsprov för en familj gav kompletta Google-, direkt-iCal-
och Family-målläsningar, 17 engelska Family-projektioner, 15 åtskilda
samlingstider och sex exakt godkända privata instruktioner. Tre okända
aktiviteter låg kvar som HOLD. Noll externa skrivningar observerades i
kodvägen. Äldre produktionsägda kopior låg utanför provets aktuella
fönster; deras livebeteende bevisades inte där. Sexton
källbeskrivningar hade fortfarande en granskningsmarkering för annat
originalinnehåll. Innehållet är därför inte en fullständig översättning.

Detta paket innehåller ingen privat konfiguration eller godkänd familjetext.
Calendar-skrivning, provider-Save, mobil OSA och Digest-sändning är inte
del av read_only-betan. Svenska Family-standardtexter finns, men svenska
Digest-/OSA-texter är inte kompletta. Tidigare skapade Family-kopior är
inte migrerade till stagingägarskap. Planerade CREATE är inte godkända
för verklig skrivning.

Projektägaren har bekräftat rätt att publicera egen A03-kod och
stagingbearbetningar under MIT med notisen `Copyright (c) 2026 Mo Creations`.
LICENSE ingår och direkta, separat installerade Pythonberoenden är
dokumenterade. Ingen Docker-image ingår. Isolerad beroendeinstallation,
syntetisk start och en ren lokal publiceringshistorik är verifierade.
Verklig konfigurering med en ny familjs egna Googlekonton återstår som
dokumenterad begränsning.

Kandidatens testlista gäller read_only-funktioner och deras skrivspärrar.
Äldre syntetiska tester för OSA-commit och privat persistens ligger kvar i
intern staging men ingår inte i denna beta. Deras separata breda körning
har kända fel; de får inte beskrivas som passerade eller som verifierad
full OSA-/skrivfunktion.
