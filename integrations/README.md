# Ta i bruk integrasjonene

Kjør kommandoene fra prosjektmappen etter `uv sync`. Følg [oppsettet for Spond](../README.md#install-locally-with-uv) og kjør `uv run spond doctor` for å se hvilke deler som er klare. De valgfrie integrasjonene kan brukes hver for seg. Ingen av dem starter en bakgrunnsjobb.

## Svar og beskjeder fra lagene

```bash
uv run spond morning --text
uv run spond digest --hours 48 --text
uv run spond polls --text
```

**Svar trengs** viser invitasjoner, avstemninger og purringer med nærmeste svarfrist først. Hvis et tidligere svar er nullstilt, står det under **Endringer siden sist** med personens alias. Første kjøring etter oppgradering registrerer tidligere svar for senere sammenligning. Du må selv svare i Spond.

Morgenoversikten viser også innlegg, kommentarer og gruppebeskjeder fra siste døgn. Bruk `digest` for å lese på nytt eller se lenger tilbake uten å endre grunnlaget for neste morgen. Bruk `polls` for å se svaralternativene. En ukjent svarstatus bør sjekkes i Spond.

Bare gruppechatter som kan knyttes til en konfigurert gruppe, tas med. Direktemeldinger utelates. Vis oversikten på en privat skjerm, også i Raycast. Spond kan begrense antall treff. Oversikten varsler ved manglende kilder og avkortede lister. Se [kommandoer og grenser](../README.md#family-digest-polls-and-group-conversations).

## Les vedlegg

I morgenoversikten og sammendraget står filnavnet under innlegget, kommentaren eller gruppebeskjeden. Kjør `digest` uten `--text` og kopier `id` fra riktig fil i `attachments`. Du kan også finne ID-en med `posts`, `polls`, `comments` eller `messages`.

```bash
uv run spond digest --hours 48
uv run spond attachment VEDLEGGS_ID --text
uv run spond attachment VEDLEGGS_ID --page 2 --text
```

Bytt ut `VEDLEGGS_ID` med ID-en du kopierte. I MCP bruker du `get_attachment` med `input.id` og eventuelt `input.page`. Assistenten sjekker på nytt at vedlegget er tilgjengelig i en av gruppene dine. Eldre filer kan falle ut av [de siste innleggene og meldingene](../README.md#reading-attachments).

PDF-er leses lokalt når du ber om dem. På Mac viser `uv run spond doctor` om `pdf_reader_available` er sann. Hvis leseren mangler, kan du installere den med `brew install poppler`. Grensene er 20 MiB per PDF og 15 000 tegn per svar. Velg én side med `--page` hvis teksten blir avkortet. Skannede dokumenter uten tekstlag krever OCR. For bilder, video og andre filer kan du få en Spond-lenke. Hold både lenken og innholdet privat.

## Avreise og samkjøring

Legg egne anslag i minutter i den private familiefilen. Bruk stedsnavnene fra `uv run spond family --text`. Store og små bokstaver behandles likt.

```yaml
transport:
  default_minutes: 20
  buffer_minutes: 10
  venues:
    "Idrettshallen": 15
```

Ved oppmøte kl. 17.00 i Idrettshallen foreslår dette avreise kl. 16.35. Uten et anslag for stedet eller en standardverdi står avreisetiden åpen. Du kan overstyre anslagene for én kjøring med `--minutes 20 --buffer 5`.

```bash
uv run spond transport --days 7 --text
uv run spond morning --text
```

Beregningen bruker det tidligste av oppmøte og start. Den tar hensyn til påmeldte og ubesvarte invitasjoner. En tur med bare ubesvarte invitasjoner merkes som ubekreftet. Oversikten varsler om mulig behov for samkjøring hvis én sjåfør kan bli opptatt fra avreise til aktivitetens slutt på et annet sted eller har en kalenderavtale. Returreise og trafikk er ikke med i anslaget. Ingen adresser sendes til en karttjeneste.

## Apple Kalender

Med macOS 14 eller nyere og Swift-verktøyene fra Xcode kan du bygge en lokal hjelper. Kjør `authorize` manuelt når du ønsker å gi tilgang. Den kan utløse en dialog i macOS.

```bash
./integrations/apple-calendar/build.sh
.venv/bin/spond-calendar authorize
uv run spond conflicts --days 7 --apple-calendar
uv run spond transport --text --apple-calendar
uv run spond morning --text --apple-calendar
```

Hjelperen bruker [Apple EventKit](https://developer.apple.com/documentation/eventkit/accessing-the-event-store) med full lesetilgang til hendelser. Den har ingen skrivefunksjon. Bare start og slutt sendes videre til assistenten. Ledige, avlyste og avslåtte avtaler utelates. Egne eksporter utelates når kalenderen har beholdt eksportens UID. Kalenderen leses bare med `--apple-calendar`. Morgenoversikten varsler hvis kalenderen er utilgjengelig. De to andre kommandoene stopper med en feilmelding. Du kan også bruke [en lokal fil med opptatte perioder](../README.md#calendar-and-briefing-integration).

Bygg hjelperen på nytt hvis du gjenskaper `.venv`. For en egen plassering kan du sende en absolutt filsti til byggeskriptet og sette `SPOND_CALENDAR_HELPER` til samme sti.

### Eksport til andre kalendere

```bash
uv run spond calendar --output "$HOME/aktiviteter.ics" --days 30
```

Importer filen i ønsket kalender. Filen er et øyeblikksbilde som inneholder tittel, tid, sted og eventuelt oppmøte. Den tar med en aktivitet én gang hvis noen i familien har svart ja. Bruk `--tentative` for også å ta med ubesvarte invitasjoner som foreløpige. Avlyste aktiviteter utelates. Kommandoen oppgir hvor mange aktiviteter som manglet gyldig sluttid. Sjekk endringer og avlysninger i Spond etter import. Eksporten krever ingen tilgang til Apple Kalender.

## Treneroversikt og Trenas

```bash
uv run spond coach --group team-a --text
uv run spond coach --group team-a --names --text
uv run spond coach --group team-a
uv run spond trenas EVENT_ID --group team-a --output "$HOME/lag.trenas.json"
```

Bytt ut `team-a` med eget gruppealias og `EVENT_ID` med `event.id` fra JSON-oversikten. Treneroversikten teller svar fra inviterte. Den skiller mellom ja, nei, ubesvart, venteliste og ukjent status. Bruk bare `--names` der du kan vise navn privat. Skjulte svarlister gir en feilmelding.

Eksporten henter ett arrangement på nytt og kontrollerer gruppe og deltakere. Filen inneholder tidspunkt, navn, ID-er, roller og svar for de inviterte. Kontaktopplysninger, foresatte og fritekst fra beskrivelsen utelates. Eksporten stopper ved avlysning, manglende medlemmer eller motstridende svar.

Gjør filen tilgjengelig privat i Filer på iPhone. Velg **Hent fra Spond → Velg fil fra Spond-assistenten** i kampoppsettet eller treningsplanen i Trenas. Sjekk hentetid, tropp og spillere før **Bekreft import**. Endrede svar krever en ny eksport. Slett filen etter bruk. Kalender- og Trenas-eksportene krever en ny filsti hver gang.

## Oppgaveforslag til Todoist

```bash
uv run spond todoist
```

Forslagene bygger på ubesvarte invitasjoner de neste 30 dagene, åpne avstemninger med bekreftet manglende svar og innlegg på gruppeveggen de siste sju dagene. En eldre avstemning kan fortsatt kreve svar. Det kommer ett forslag per person som mangler svar. Ukjent status, kommentarer og chatmeldinger gir ingen oppgaver. Ord som «dugnad», «kioskvakt», «husk» og «ta med» kan gi forslag. Private samtaler leses ikke. En oppgitt svarfrist blir forfallsdato med klokkeslett. Utløpte frister utelates. Datoer i fritekst må vurderes manuelt.

Se gjennom `content`, `due` og `project_id` før du velger en `key`. Forhåndsvisningen fungerer uten Todoist-token. For å opprette én oppgave må prosessen få `TODOIST_API_TOKEN`. Sett eventuelt `SPOND_TODOIST_PROJECT_ID` før du henter forslagene. Standardmålet er innboksen.

```bash
SPOND_READ_ONLY=false uv run spond todoist --create KEY --confirm
```

Assistenten henter forslagene på nytt og avviser en utdatert nøkkel. [Todoist Sync API](https://developer.todoist.com/api/v1/) mottar oppgavetittel, eventuell frist og prosjektvalg. Tittelen kan inneholde personalias, gruppenavn eller arrangementstittel. Tekstutdrag fra innlegg og spørsmål fra avstemninger blir i forhåndsvisningen. En avstemning som er besvart, endret eller utløpt siden forhåndsvisningen, må vurderes på nytt. Hvert forslag har en stabil kommando-ID. Ved usikkert resultat må du kontrollere Todoist før du prøver igjen. Oppgaven endrer ingen svar i Spond.

## Raycast

Legg til mappen [raycast](raycast) som skriptmappe for [Raycast Script Commands](https://github.com/raycast/script-commands). Behold den sammen med `raycast-run` i prosjektet. De fem kommandoene viser morgenoversikt, familieplan, svarfrister, transport og treneroversikt. Treneroversikten ber om gruppealias og viser antall. Alle kjører med skrivetilgang til Spond og Todoist slått av. Raycast har egen historikk for morgenoversikten.

Skriptene bruker prosjektets `.venv/bin/spond` eller programmet angitt i `SPOND_CLI`. Gi Raycast tilgang til innloggingsvariablene eller opprett [de to postene i Nøkkelring](../README.md#macos-keychain) og slå på lesing fra Nøkkelring med en tom fil.

```bash
mkdir -p "$HOME/.config/spond-assistant"
touch "$HOME/.config/spond-assistant/use-keychain"
```

Etter at kalenderhjelperen har fått tilgang, kan du også opprette `~/.config/spond-assistant/use-apple-calendar` for å ta med kalenderen i Raycasts morgenoversikt og transportplan. Fjern den aktuelle markørfilen for å slå av funksjonen igjen. Ingen hemmeligheter skal ligge i skriptene eller markørfilene.
