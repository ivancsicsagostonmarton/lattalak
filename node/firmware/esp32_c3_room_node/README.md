# ESP32-C3 helyiségcsomópont (szenzor + beavatkozó)

Arduino IDE-ben fordítható, **egységes** firmware az ESP32-C3 Super Mini panelekhez. **Minden panelre ugyanez a `.ino` kerül**; a szoba-specifikus beállítás egyetlen fájlban, a [`device_config.h`](device_config.h)-ban van (a szoba neve, lux-kalibráció, és a `SENSORS[]` lista: miből mi van a szobában). Így a firmware hardver- és prototípus-független.

A csomópont kettős szerepű:

1. **Beavatkozó:** fogadja a vezérlő `light/set` fényparancsait, és PWM-mel egy valódi, egyszínű 5V-os LED-füzért hajt meg (low-side MOSFET, lásd lentebb).
2. **Szenzor:** olvassa a valódi szenzorokat (PIR mozgás, mmWave radar OUT jelenlét, BH1750 lux, 0–N darab VL53L1X ToF áthaladásérzékelő), és **v2 telemetriát** publikál (`schema_version: 2`), benne a ToF-okból helyben kiszámolt **`crossings`** eseményekkel (`source: "esp32"`).

Ha a vezérlő kiesik (kapcsolatvesztés vagy hiányzó életjel), a node **helyi fallback** módba vált: a saját szenzoraiból kapcsol, amíg a központ vissza nem tér (lásd lent).

> A pontos láb-kiosztást lentebb a [Láb-kiosztás](#láb-kiosztás-esp32-c3-super-mini) szakasz foglalja össze (mi fix, mi szabad, mit tehetsz ToF-nak).

## Követelmények

- ESP32-C3 Super Mini;
- adatátvitelre alkalmas USB-C kábel;
- 2,4 GHz-es Wi-Fi-hálózat;
- Raspberry Pi MQTT broker a helyi hálózaton (a címét a `device_config.h` `MQTT_BROKER_HOST` értékébe írd);
- Arduino IDE 2.x.

Az ESP32-C3 nem támogat 5 GHz-es Wi-Fi-hálózatot.

## Arduino IDE előkészítése

1. Nyisd meg a **File → Preferences** ablakot.
2. Az **Additional Boards Manager URLs** mezőhöz add hozzá:

   ```text
   https://espressif.github.io/arduino-esp32/package_esp32_index.json
   ```

3. A **Boards Manager** felületen telepítsd az `esp32 by Espressif Systems` csomagot.
4. A **Library Manager** felületen telepítsd:
   - `PubSubClient` by Nick O'Leary;
   - `ArduinoJson` by Benoit Blanchon, 7-es főverzió;
   - `BH1750` by Christopher Laws (fényérzékelő);
   - `VL53L1X` by Pololu (ToF áthaladásérzékelő).
5. Válaszd a **Tools → Board → ESP32 Arduino → ESP32C3 Dev Module** panelt.
6. Állítsd a **USB CDC On Boot** értékét `Enabled` állapotra.

## Konfiguráció — két fájl

A beállítás **szét van választva**: a szoba-config megosztható/commitolható, a titok nem.

### 1. `device_config.h` — a szoba beállítása (commitolható)

Itt adod meg a szobát és a szenzorait. A kulcs a `SENSORS[]` lista: egy sor = egy szenzor. Egy új szobánál/szenzornál csak ezt írod át.

```cpp
inline constexpr char  ROOM_ID[] = "folyoso";   // a vezérlővel megosztott azonosító
inline constexpr float ROOM_AMBIENT_LUX = 10.0F; // lux-kalibráció (LED nélkül)
inline constexpr float ROOM_LED_MAX_LUX = 200.0F;// a füzér 100%-os hozzájárulása

inline constexpr SensorConfig SENSORS[] = {
    {PIR,    3, ""},          // mozgásérzékelő — GPIO3
    {RADAR,  4, ""},          // jelenlét (radar OUT) — GPIO4
    {LUX,    0, ""},          // fényerő (BH1750, I²C)
    {TOF,    0, "furdo"},  // ToF — XSHUT GPIO0, jegyzet: "fürdő felé"
    {TOF,    1, "dolgozo"},   // ToF — XSHUT GPIO1, jegyzet: "dolgozószoba felé"
    {BUTTON, 9, ""},          // gomb — GPIO9
};
```

- **A `TOF` sor `pin` mezője** a XSHUT (engedélyező) láb: `GPIOx` → közvetlen GPIO (most PCF8574 nélkül, 1–3 ToF-ig: GPIO0, GPIO1, GPIO10); `PCF` → a PCF8574 port-expanderen (sok ToF-hoz). A kettő keverhető. Részletek a [Láb-kiosztás](#láb-kiosztás-esp32-c3-super-mini) szakaszban.
- **A `TOF` `note` mezője** a te JEGYZETED (a vezérlő `side` címkéje) — a jelentését a vezérlő **tanulja**, a név szabad szöveg (akár `tof0`, `tof1`). Szobák között újrahasználható (a token tartalmazza a szobát is).
- **A PIR/RADAR/BUTTON `pin` mezője** a jel GPIO-lába (pl. `GPIO3`); a LUX-nál `NO_PIN` (fix I²C-cím).
- **Az I²C-címeket** (0x2A, 0x2B, …) a firmware osztja ki automatikusan; neked csak a XSHUT-forrás és a jegyzet kell.
- Ami nincs a listában, az nincs a szobában (ToF nélküli szoba: nincs `TOF` sor; gomb nélkül: nincs `BUTTON` sor).

### 2. `secrets.h` — a titkok (git-ignored, NE commitold)

```bash
cp secrets.h.example secrets.h
```

```cpp
#define WIFI_SSID "WIFI_SSID"
#define WIFI_PASSWORD "A_SAJAT_WIFI_JELSZAVAD"
#define MQTT_USERNAME "USERNAME"
#define MQTT_PASSWORD "PASSWORD"
```

A `ROOM_ID` **átkerült** a `device_config.h`-ba (a szoba-config része), a `secrets.h`-ban már csak a hálózati titkok vannak.

## Láb-kiosztás (ESP32-C3 Super Mini)

Melyik GPIO mire használható, mi fix, mi szabad. A `SENSORS[]` listában ezekből a lábakból válassz.

| GPIO | Használható? | Mire (alap node) | Megjegyzés |
|---|---|---|---|
| GPIO0 | ✅ szabad | ToF XSHUT (pl. 1. ToF) | strapping, de boot után bemenet/kimenetként szabad |
| GPIO1 | ✅ szabad | ToF XSHUT (pl. 2. ToF) | szabad |
| GPIO2 | ⛔ kerülendő | — | strapping (boot alatt figyelt) |
| GPIO3 | ✅ | **PIR** (mozgás) jel | digitális bemenet |
| GPIO4 | ✅ | **radar OUT** (jelenlét) | digitális bemenet |
| GPIO5 | ✅ | **fényfüzér PWM** (MOSFET gate) | a füzérnek fenntartva |
| GPIO6 | ✅ | **I²C SDA** (lux + ToF + PCF8574) | közös I²C adat |
| GPIO7 | ✅ | **I²C SCL** | közös I²C óra |
| GPIO8 | ⛔ kerülendő | — | strapping + beépített LED |
| GPIO9 | ✅ (óvatosan) | **gomb** | a BOOT lába; feltöltéskor NE nyomd |
| GPIO10 | ✅ szabad | tartalék / 3. ToF XSHUT | szabad |
| GPIO20/21 | ⛔ kerülendő | — | USB-soros konzol (Serial Monitor) |

**Biztonságosan használható:** GPIO0, 1, 3, 4, 5, 6, 7, 9 (óvatosan), 10. **Kerülendő:** GPIO2, 8, 20, 21.

### A ToF-ok XSHUT-ja: közvetlen GPIO vagy PCF8574

A ToF-ok (VL53L1X) mind 0x29-ről indulnak, ezért egyesével kell felélni (XSHUT) és átcímezni (ezt a firmware intézi).

- **`GPIOx` a listában → közvetlen GPIO-láb.** Kevés ToF-hoz (1–3) a legegyszerűbb; szabad lábak: GPIO0, GPIO1, GPIO10. Így most **PCF8574 nélkül** megy.
- **`PCF` a listában → PCF8574 I²C port-expander.** Ha több ToF kell, mint ahány szabad GPIO: a XSHUT-ok a PCF8574-re kerülnek (maga is az I²C-n lóg, nem fogyaszt ESP-lábat). A firmware a `PCF`-es ToF-okat sorrendben a P0, P1, … bitekre osztja, és érzékeli, van-e expander a buszon.

A két mód keverhető. Az egyedi I²C-címeket (0x2A, …) mindkét esetben a firmware osztja.

### Táp

- ESP32-C3 USB-C-ről (ez adja a Serial Monitort is).
- **3V3:** lux (BH1750) + ToF-ok logikája + PCF8574.
- **5V:** radar (mmWave) + PIR; az OUT/jel 3,3V szintű, közvetlenül köthető.
- **Közös GND** mindenhol (ESP + szenzorok + a füzér külön 5V tápjának GND-je).

## Feltöltés az első panelre

1. Nyisd meg az `esp32_c3_room_node.ino` fájlt az Arduino IDE-ben.
2. Csatlakoztasd az ESP32-C3 panelt USB-n.
3. Válaszd ki a megjelenő soros portot.
4. Ellenőrizd a `device_config.h`-ban a `ROOM_ID`-t és a `SENSORS[]` listát (a szobád szenzorai).
5. Kattints az **Upload** gombra.
6. Nyisd meg a **Serial Monitor** ablakot 115200 baud értékkel.

Sikeres induláskor ehhez hasonló sorok jelennek meg:

```text
[WIFI] Kapcsolodas: 
[MQTT] Kapcsolodas: 
[MQTT] Kapcsolodva, feliratkozas: lattalak/rooms/furdo/light/set
[TX] {"schema_version":1,...}
```

Ha a feltöltés nem indul, tartsd nyomva a panel **BOOT** gombját, röviden nyomd meg a **RESET** gombot, majd indítsd újra a feltöltést.

## Több panel beállítása

Minden panelre **ugyanaz a `.ino`** kerül; panelenként csak a `device_config.h`-t szabod a szobára: a `ROOM_ID`-t, a lux-kalibrációt és a `SENSORS[]` listát (a szoba tényleges szenzorai). Pl. egy ToF nélküli előszobában egyszerűen nincs `TOF` sor; egy négy ToF-os folyosón négy `TOF` sor van (GPIO-n és/vagy PCF8574-en).

A paneleket **nem kell egy időben** indítani. Amint egy panel csatlakozik a brokerhez, a vezérlő a megtartott (`retained`) fényparanccsal beállítja az aktuális fényerőt. A node a valódi szenzoraiból telemetriát publikál, amiből a vezérlő tanul.

## MQTT ellenőrzése a Raspberry Pi-n

```bash
mosquitto_sub -h 127.0.0.1 -p 1883 \
  -u "$MQTT_USERNAME" -P "$MQTT_PASSWORD" -t 'lattalak/#' -v
```

A központi vezérlőt külön terminálban indítsd:

```bash
cd ~/lattalak
export MQTT_HOST=127.0.0.1
export MQTT_USERNAME=felhasznalo
export MQTT_PASSWORD=jelszo
.venv/bin/adaptive-lighting --config config/system.toml controller
```

Egyetlen `furdo` panellel is ellenőrizhető a kapcsolat és a füzér vezérlése. A többszobás demóhoz (jelenlét-FSM, mozgásbecslés, elővilágítás) futtasd a Raspberry Pi-n a vezérlő mellett a szimulátort is (`simulator` parancs) — ez adja a három szoba összehangolt jelenlét-forgatókönyvét, és a vezérlő ennek megfelelően kapcsolja a panelekhez tartozó füzéreket.

## Egyszínű 5V LED-füzér bekötése

A firmware a fogadott fényerőt (`light_level`, 0–100%) valódi PWM-kimenetté alakítja a `GPIO5` lábon. A GPIO egy **logikai szintű N-csatornás MOSFET** kapuját hajtja, a MOSFET pedig a füzér GND-ágát kapcsolja. A fényerő 20 kHz-es PWM-mel szabályozott, így nincs hallható zümmögés, és a vezérlő `transition_ms` paramétere szerint lágyan fade-el.

### Szükséges alkatrészek

- egyszínű (nem címezhető) 5V-os LED-füzér;
- **külön 5V tápegység** a füzérhez, elegendő árammal (mérd meg a füzér teljes fehér fogyasztását);
- logikai szintű N-csatornás MOSFET (pl. IRLZ44N, AO3400) vagy kész MOSFET-kapcsolómodul;
- 220 Ω soros ellenállás a gate és a GPIO közé (opcionális, de ajánlott);
- 10 kΩ ellenállás a gate és a GND közé (lehúzó, hogy boot alatt a füzér ne villogjon).

### Bekötés (low-side kapcsolás, alapértelmezés)

```text
ESP32-C3 GPIO5 ──[220 Ω]── MOSFET gate
MOSFET gate ──[10 kΩ]── GND
MOSFET drain ────────── LED-füzér (−) GND-ága
MOSFET source ───────── közös GND
LED-füzér (+) ───────── külön 5V tápegység (+5V)
Külön 5V táp GND ────── közös GND (ESP32 GND + MOSFET source)
```

Fontos:

- A füzér +5V-ját **ne** az ESP32-C3 5V lábáról tápláld; hosszabb füzér túlterhelheti az USB-táplálást. Használj külön 5V tápot.
- Az ESP32 GND-jét, a MOSFET source-ot és a külső táp GND-jét **kösd össze** (közös föld), különben a PWM nem kapcsol megbízhatóan.
- Az ESP32-C3 GPIO-ja 3,3V logikát ad, ezért **logikai szintű** MOSFET kell, hogy 3,3V kapufeszültségen is teljesen bekapcsoljon.

### Beállítható paraméterek

A `device_config.h` fájlban:

| Konstans | Jelentés | Alap |
|---|---|---|
| `LIGHT_PWM_PIN` | A füzért meghajtó GPIO | `5` |
| `LIGHT_PWM_FREQ_HZ` | PWM-frekvencia | `20000` |
| `LIGHT_PWM_RESOLUTION` | PWM-felbontás (bit) | `8` |
| `LIGHT_PWM_INVERT` | `true`, ha invertáló (high-side) a driver | `false` |
| `LIGHT_SELFTEST_ON_BOOT` | bekapcsolási fel-le fade a bekötés ellenőrzéséhez | `true` |
| `PUBLISH_TELEMETRY` | `true`: valódi szenzorból v2 telemetriát publikál (crossingokkal); `false`: csak fény-végrehajtó (a jelenlétet a Pi szimulátora adja) | `true` |

### Gyors ellenőrzés Wi-Fi nélkül

Ha `LIGHT_SELFTEST_ON_BOOT` értéke `true`, feltöltés után a füzér azonnal végigcsinál egy rövid fel-le fade-et, mielőtt a Wi-Fi/MQTT elindulna. Így hálózat nélkül is látod, hogy a bekötés és a MOSFET jó. A soros naplóban megjelenik:

```text
[LIGHT] Bekapcsolasi onteszt: fel-le fade.
```

Ha a füzér nem reagál: ellenőrizd a közös GND-t, hogy logikai szintű-e a MOSFET, és hogy a `LIGHT_PWM_PIN` a ténylegesen bekötött lábra mutat.

> Megjegyzés: a `ledcAttach(pin, freq, resolution)` API az Arduino-ESP32 **core 3.x** része. A Boards Manager friss `esp32 by Espressif Systems` csomagjával ez az alapértelmezett.

## Áthaladás (crossing) detektálás

A ToF (VL53L1X) nyers távolságot (mm) mér. A node ebből **helyben** állítja elő a crossing-eseményt, és csak a kész `{side, ts_ms}` párt küldi (nem a nyers mm-t):

- a ToF nyugalomban közel állandó távolságot lát (a szemközti fal / az átjáró túloldala) — ezt egy lassú mozgóátlag (EMA) **adaptív alapvonalként** követi;
- amikor valaki elhalad, a mért távolság **hirtelen leesik** (a test közelebb) — ha a leesés nagyobb, mint `CROSSING_MIN_DROP_MM`, az egy áthaladás → esemény a `side` jegyzettel;
- a `CROSSING_REARM_MS` megakadályozza, hogy egy áthaladás több eseményt adjon.

A küszöböket (`device_config.h` crossing-szakasz) a saját hardvereden hangold a `sensor_bench` mérései alapján (üres átjáró nyugalmi mm-e vs. áthaladáskori leesés).

## Helyi fallback (ha a vezérlő kiesik)

Ha a központ nem elérhető, a node a **saját szenzoraiból** kapcsol, hogy a világítás ne álljon le. Két kiváltó ok:

1. **MQTT-kapcsolatvesztés (gyors):** ha megszakad a kapcsolat a brokerrel (a Pi/bróker meghalt), a node AZONNAL helyi módba vált — a belépéskor ne késsen a fény.
2. **Hiányzó vezérlő-életjel (lassabb):** ha a kapcsolat él, de a `controller/status` életjel `CONTROLLER_HEARTBEAT_TIMEOUT_MS`-nél tovább kimarad (a vezérlő folyamat elakadt), a node fallbackre vált.

A 2. trigger akkor is működik, ha a vezérlő szabályosan leállt (megtartott `online:false` státusz → azonnal fallback), vagy ha a kapcsolódás után a türelmi időn belül egyáltalán nem jön vezérlő-státusz. Az induláskori `FALLBACK_BOOT_GRACE_MS` alatt nincs fallback (a Wi-Fi + MQTT felállása).

Helyi módban: saját mozgásra/jelenlétre (PIR vagy radar) felkapcsol `LOCAL_ON_LEVEL`-re, és a szoba kiürülése után `LOCAL_OFF_DELAY_MS`-sel lekapcsol — csak a saját szoba, predikció nélkül (ahhoz a központ kell). A gomb helyben kapcsol: a kézi lekapcsolás a szoba kiürüléséig tart (a jelenlét nem kapcsolja vissza), a kézi felkapcsolás üres szobában is ég `LOCAL_MANUAL_ON_HOLD_MS`-ig.

A fallback alatt érkező fényparancsot (pl. az újracsatlakozáskor kapott megtartott `light/set`-et) a node megjegyzi, és amikor a kapcsolat ÉS az életjel visszatér, ezt alkalmazza — így a lámpa nem ragad a helyi szinten. Sikertelen MQTT-csatlakozásnál az újrapróba ritkul (5 s → 30 s), hogy a blokkoló kísérlet ne lassítsa a helyi reakciót.

## Időbélyeg és NTP

A node az időt elsőként a Pi-től kéri (`NTP_SERVER_PRIMARY`, a telepítő chrony-t állít be), másodikként a nyilvános poolból. Szinkron nélkül is küld telemetriát: a vezérlő a beérkezés idejével dolgozik, a node `timestamp_ms`-ét csak a sorrendhez és az áthaladások (`crossings[].ts_ms`) egymáshoz képesti idejéhez használja. Az áthaladás időbélyegét a node a küldéskor számolja az észlelés óta eltelt `millis()`-ből, így akkor is helyes, ha közben megjött az NTP-szinkron.

## Telemetria-ütem

A node változáskor (PIR, radar, fényszint, áthaladás) azonnal, egyébként `TELEMETRY_HEARTBEAT_MS` (5 s) időnként küld teljes állapotot. A vezérlő a lejáratokat (megerősítés, türelmi idő) a saját ciklusában lépteti, ezért a ritka telemetria nem késlelteti a lekapcsolást. A gomb 80 ms stabil állapot után, legfeljebb 400 ms-onként egyszer számít nyomásnak.

A fallback a `device_config.h`-ban kapcsolható (`ENABLE_LOCAL_FALLBACK`) és hangolható.
