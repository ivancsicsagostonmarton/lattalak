# Szenzor-mérőpad — bekötés és mérési útmutató (ESP32-C3-SuperMini)

Ez az útmutató egy **mérő/kipróbáló** összeállításhoz készült: összerakod egy
szoba node-ját, és a soros monitoron (Serial Monitor) látod, hogy az egyes
szenzorok **valójában** milyen adatot küldenek. Ebből pontosíthatók a
szimulátor szenzor-tartományai a tényleges hardvereddel.

A hozzá tartozó firmware: `node/firmware/sensor_bench/sensor_bench.ino`. A megjelenített
szenzort **gombnyomással váltod** (nem kell újrafordítani), így egyesével,
tisztán tudsz mérni, és közben a gomb is tesztelve van.

> Minden adat nyilvános gyártói/terjesztői forrásból; a bekötés előtt a saját
> modulod feliratát/adatlapját is ellenőrizd (a breakout-panelek lábkiosztása
> gyártónként eltérhet). A tartalom átfogalmazva.

## Fontos a SuperMini lábairól (olvasd el bekötés előtt)

- Az ESP32-C3 **bármelyik GPIO-ra** ráteheti az I²C-t és a soros portokat
  (GPIO matrix), ezért **nem** a panel alapértelmezett I²C-lábait (GPIO8/GPIO9)
  használjuk. GPIO8 és GPIO9 **strapping/boot** láb (GPIO9 a BOOT gomb, GPIO8-nak
  boot alatt HIGH-nak kell lennie), ezekre szenzort kötni gondot okozhat
  feltöltéskor/induláskor.
- **Kerüld:** GPIO2, GPIO8 (strapping/boot, GPIO8 a beépített LED), és a
  GPIO20/21-et (ezek az USB-soros konzol — a méréshez pont ezen jön a Serial
  Monitor kimenet).
- **GPIO9:** ez a BOOT gomb lába, de futás közben a **saját gombunkként**
  használjuk (lásd lent); csak feltöltéskor ne legyen lenyomva.
- **Biztonságosan használt lábak ehhez a mérőpadhoz:** GPIO0, GPIO1, GPIO3,
  GPIO4, GPIO5, GPIO6, GPIO7, GPIO10.

## Táp

- Az ESP32-C3-SuperMinit USB-C-ről táplálod a géppel (ez adja a Serial Monitort is).
- A **3,3V** láb a **fényérzékelőt** és mindkét **áthaladásérzékelő** logikáját
  táplálja.
- A **jelenlétérzékelő (radar)** 5V tápot kér (a panel **5V** lábáról); az OUT
  jele 3,3V szintű, közvetlenül köthető az ESP-hez.
- A **mozgásérzékelő (PIR)** jellemzően 5V tápot kér (a **5V** lábról); a
  kimenete 3,3V.
- **Minden GND közös** legyen (ESP GND + minden szenzor GND).

## Egy teljes szoba node érzékelői

Egy szobában (a pontosított igény szerint):

- **Mozgásérzékelő** (PIR) — gyors mozgás; egy digitális jelláb.
- **Jelenlétérzékelő** (mmWave radar) — a mozdulatlan (ülő, gépelő) embert is
  érzékeli; az **OUT lábat** használjuk (igen/nem jelenlét), UART nélkül.
- **2 áthaladásérzékelő** (lézeres távolságmérő) — a szoba **két külön
  átjárójánál**, két különböző szomszéd szoba felé. Nem egy ajtó két oldala: a
  vezérlő abból tudja, melyik szomszédot kell előre felkapcsolni, hogy melyik
  áthaladásérzékelő jelez.
- **Fényérzékelő** — környezeti megvilágítás.
- **Gomb** — a mérőpadon a szenzor-mód váltása.

A korábbi „két oldali PIR" ötlet **nem** egy szobán belül volt: az két szomszédos
**szoba** mozgásérzékelője, amiből a vezérlő a sorrendből tanul irányt. Egy
szobában egy mozgásérzékelő van.

## Miért OUT (és nem UART) a jelenlétérzékelőnél

A kapcsolási logikához elég a puszta „van-e bent valaki" jelzés: felkapcsolás =
mozgás ÉS jelenlét; bent maradás = jelenlét van (a radar a mozdulatlan embert is
látja); lekapcsolás = nincs jelenlét. A radar részletes mozgás-energiája ehhez
nem kell, ezért az egyszerűbb **OUT lábat** használjuk (egy jelláb), nem az
UART-ot. Állítsd a radar hardveres tartásidejét rövidre — a „meddig maradjon
jelenlét" döntést a vezérlő hozza.

## A két áthaladásérzékelő és az I²C-cím

Mindkét lézeres távolságmérő gyári I²C-címe azonos, ezért **egy buszon
ütköznének**. Feloldás az **engedélyező (XSHUT) lábbal**: induláskor mindkettőt
letiltva tartjuk, majd egyesével engedélyezzük és külön címre állítjuk. A firmware
ezt automatikusan elvégzi, csak a két engedélyező lábat kell bekötni.

Az áthaladásérzékelő **INT (megszakítás) lábára nincs szükség**: az ESP
pollozással olvassa (ez elhanyagolható terhelés), és nincs deep sleep, amiből
fel kéne ébreszteni. Két INT-láb fölöslegesen vinne el két GPIO-t.

## Pin-kiosztás (teljes szoba node)

| ESP32-C3 láb | Hova | Megjegyzés |
|---|---|---|
| 3V3 | fényérzékelő VCC, mindkét áthaladásérzékelő VIN | 3,3V tápág |
| 5V | jelenlétérzékelő VCC, mozgásérzékelő VCC | 5V tápág |
| GND | minden szenzor GND | közös föld |
| **GPIO6 (SDA)** | fényérzékelő + mindkét áthaladásérzékelő SDA | közös I²C adat |
| **GPIO7 (SCL)** | fényérzékelő + mindkét áthaladásérzékelő SCL | közös I²C óra |
| **GPIO0** | áthaladásérzékelő 1 engedélyező (XSHUT) | átcímzéshez |
| **GPIO1** | áthaladásérzékelő 2 engedélyező (XSHUT) | átcímzéshez |
| **GPIO3** | mozgásérzékelő (PIR) jelkimenet | digitális bemenet |
| **GPIO4** | jelenlétérzékelő (radar) OUT | igen/nem jelenlét |
| **GPIO9** | gomb egyik lába | másik láb GND-re; belső felhúzás |
| **GPIO5** | fényfüzér (MOSFET gate) | **fenntartva**; a mérőpad nem hajtja |
| GPIO10 | — | szabad tartalék |

Megjegyzések:

- **I²C megosztva:** a BH1750 (0x23) és a két ToF (induláskor átcímezve)
  ugyanazon a két vezetéken. A legtöbb breakout-on van felhúzó ellenállás; ha
  nincs, 4,7 kΩ SDA és SCL között a 3,3V-ra.
- **Gomb a GPIO9-en:** az egyik láb GPIO9, a másik GND; belső felhúzással
  (`INPUT_PULLUP`), nyugalomban HIGH, lenyomva LOW. **Fontos:** a GPIO9 egyben a
  panel BOOT lába — futás közben szabadon használható gombként, de **feltöltés/
  reset pillanatában ne tartsd lenyomva** (különben letöltő módba lép). A beépített
  BOOT gombot nem használjuk; a saját gombod van a GPIO9-en.
- **Engedélyező (XSHUT) láb:** ha a modulodon más néven van (pl. `SHUT`, `XSH`),
  az ugyanaz. A firmware ezeket a lábakat vezérli indításkor.
- **Fényfüzér (GPIO5):** ezt a lábat a füzérnek **fenntartjuk**, de a mérőpad nem
  hajtja — a tényleges füzér-vezérlés az éles node-firmware-ben lesz (a bekötés a
  `node/firmware/esp32_c3_room_node/README.md` low-side MOSFET-es ábrája szerint).

Ez a kiosztás a SuperMini biztonságos lábait használja; a GPIO10 szabad tartalék.

## Vezérlés gombbal (nincs újrafordítás)

A firmware induláskor **minden szenzort inicializál**, és a megjelenített
szenzor-módot **a gombbal váltod** — minden gombnyomás a következő módra lép:
`FENY → MOZGAS → JELENLET → ATHALADAS → MIND →` (és körbe). Minden váltáskor a
napló kiír egy `MODE,active,<mód>` sort. Így egy feltöltés elég, és a gomb is
tesztelve van. (Feltöltéskor/reset pillanatában ne tartsd lenyomva — GPIO9 = BOOT.)

## Mérés — ajánlott sorrend

A gombbal lépkedve haladj végig; az `init` sorokból induláskor látod, melyik
szenzor jelzett vissza OK-t.

1. **Fényérzékelő** — ezzel ellenőrzöd az I²C-t. Lux-érték jön; takard le /
   világíts rá, lásd a változást. Ha `init,HIBA`: I²C bekötés vagy cím gond.
2. **Mozgásérzékelő** — nyugalomban `pir=0`, mozgásra `1` (a modul tartásidejéig).
   Állítsd a modul potméterét rövid tartásidőre; mérd a téves jelzést nyugalomban.
3. **Jelenlétérzékelő** — `out=1`, ha érzékel valakit (a mozdulatlan, ülő embert
   is), `0`, ha üres a szoba. Mérd: járkálva, mozdulatlanul ülve, üres szoba.
4. **Áthaladásérzékelők (két átjáró)** — `ATHALADAS-1` és `ATHALADAS-2` távolság
   mm-ben. A firmware induláskor átcímezi a kettőt. Mérd átjárónként az üres kapu
   nyugalmi távolságát, és hogy mennyire esik le, amikor valaki elhalad az adott
   érzékelő előtt. A kettő két külön szomszéd felé mutat.
5. **MIND** — minden szenzor egyszerre. Játssz el valós helyzeteket (belépsz az
   egyik átjárón, leülsz, áthaladsz a másik felé, kimész). Ez a legértékesebb mérés.

## A mérés mentése

A firmware minden sort **CSV** formátumban ad: `t_ms,sensor,field,value` (az első
sor a fejléc). Az Arduino IDE **Serial Monitorában** a kiírt szöveget kijelölöd és
elmented (vagy bemásolod ide a chatbe). A CSV-forma miatt a kimenet rögtön
táblázatba/elemzőbe tölthető, nem kell a hosszú sorokban bogarászni.

## Mit kezdünk a mért adatokkal

A kész CSV-t (vagy jellemző részeit) átnézzük, és a **tényleges** tartományokat,
zajt, időzítést visszaírjuk a szimulátor szenzormodelljébe. Onnantól a
szimulátor a te valódi hardvered alapján gyárt adatot, nem adatlap-becslésből.
