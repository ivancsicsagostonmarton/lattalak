# Adaptív, többhelyiséges világításvezérlés

Raspberry Pi-n futó MQTT-központ, szenzorfúziós vezérlő és többhelyiséges szimulátor egy prototípus-rendszerhez.

## Jelenlegi funkciók

- tetszőleges méretű, elágazó helyiséggráf (a teszthez egy 8 szobás, folyosó-központú alaprajz);
- a jelenlét- és mozgásforgatókönyvet a Raspberry Pi szimulátora állítja elő, **napszak- és naptípus-függő, több személyes rutinokból**;
- realisztikus, zajos PIR-, mmWave (radar jelenlét)- és luxadatok, ritka téves jelekkel;
- MQTT-alapú adatcsere, QoS 1;
- négyállapotú jelenlét-FSM (szenzorfúzió: felkapcsoláshoz PIR **és** radar a 2 s-os megerősítési ablakon belül, bent maradáshoz a radar elég);
- **szekvencia-alapú, felejtő tanulómodell**: a nyers esemény-láncokból (szobába érkezés + áthaladás) tanulja a szokásos útvonalakat, napszak-kontextussal;
- a következő helyiség **előrejelzése** és prediktív elővilágítása (mindig célfényerőre, a célszoba mért külső fényéből, a tanult átmeneti időhöz igazított ablakkal);
- **ideiglenes távozás**: a visszatérés tanult valószínűségével nyújtott lekapcsolási idő;
- opcionális **kézi szabályok** (előrevilágító szabály, napszakonkénti fényerő-plafon);
- felhasználói visszacsatolás (gomb) a téves előrevilágítás tanulásához — a szimulátor a gombnyomást is modellezi;
- luxfüggő célfényerő-szabályozás és lágy átmenet;
- **közös, kapcsolható óra**: élőben a valós idő, demóhoz/tanításhoz gyorsított, szinkron virtuális óra;
- **offline, gyors betanító mód** (MQTT nélkül) a vezérlő szokásainak gyors kialakításához;
- SQLite mérési napló és ground-truth adatok a kiértékeléshez;
- külső MQTT-üzenetek tartomány- és sémaellenőrzése;
- terminálos vezérlő-monitor (dashboard) az alaprajz élő megjelenítésével;
- ESP32-C3 fizikai beavatkozó: a vezérlő fényparancsát PWM-mel valódi LED-füzérre viszi.

## Architektúra

A jelenlét- és mozgásforgatókönyvet **a Pi szimulátora** adja; **a vezérlő** dönt a világításról; az **ESP32-k** a fizikai beavatkozók, amelyek a füzéreket hajtják. A szimuláció és a fizikai kimenet így külön rétegben van.

```text
 Pi: szimulátor ── telemetria + ground-truth ──┐
                                                ▼
                                       Mosquitto MQTT ──────► Pi: központi vezérlő
                                                ▲                      │
                                                │ fényparancs          ├─ FSM és szenzorfúzió
                                                │                      ├─ mozgás/predikció
      ESP32 (szoba) ── füzér ◄──────────────────┘                      └─ SQLite napló
```

- **Szimulációs üzemmód** (algoritmus tanítása/tesztelése/kiértékelése): a `simulator` adja az összehangolt többszobás jelenlétet; a füzérek ennek megfelelően kapcsolnak. Van ground-truth, így a predikció pontossága mérhető.
- **Fizikai mérés** (reakcióidő/késleltetés): egy ESP = egy szoba = egy füzér; a kommunikációs késleltetés és a helyi reakcióidő mérhető.

A szimulátor és az ESP32 firmware ugyanazokat a topikokat és JSON-sémákat használja.

## Raspberry Pi telepítés

Ajánlott rendszer: Raspberry Pi OS 64-bit, Python 3.11 vagy újabb.

```bash
cd lattalak
chmod +x scripts/install_raspberry_pi.sh
MQTT_USERNAME=felhasznalo MQTT_PASSWORD=jelszo ./scripts/install_raspberry_pi.sh
```

A telepítő:

1. telepíti a Mosquitto brokert és a Python virtuális környezetet;
2. létrehozza az `MQTT_USERNAME` / `MQTT_PASSWORD` környezeti változókban megadott MQTT-felhasználót;
3. letiltja a névtelen MQTT-hozzáférést;
4. újraindítja a brokert;
5. telepíti a Python-csomagot a projekt `.venv` könyvtárába.

A broker a helyi hálózat felől elérhető. Az internet felé ne továbbítsd az 1883-as portot; távoli eléréshez később TLS vagy VPN szükséges.

## Beállítás

A hitelesítő adatokat környezeti változók adják át:

```bash
export MQTT_HOST=127.0.0.1
export MQTT_PORT=1883
export MQTT_USERNAME=felhasznalo
export MQTT_PASSWORD=jelszo
```

A rendszer **kétféle konfigurációt** használ, és a kettő szét van választva:

- a **vezérlő configja** (helyiséggráf, napszak-sávok, algoritmus-paraméterek): a kis, 3 szobás [`config/system.toml`](config/system.toml) vagy a 8 szobás teszt-alaprajz [`config/simulation_large.toml`](config/simulation_large.toml);
- a **szimulátor lakóprofilja** (a lakók rutinjai, szenzorzaj): külön fájl, pl. [`config/routines_large.toml`](config/routines_large.toml) (teljes hét), [`config/routines_short.toml`](config/routines_short.toml) (1 nap) vagy [`config/routines_demo.toml`](config/routines_demo.toml) (idő-független, azonnal mozgó demó).

A vezérlő a szimulátortól **független** — a profil csak tesztadat-generálásra kell.

Konfiguráció ellenőrzése:

```bash
.venv/bin/adaptive-lighting --config config/simulation_large.toml check-config
```

## Futtatás — áttekintés

A fő parancsok (mind a `.venv/bin/adaptive-lighting --config <config>` után):

| Parancs | Mit csinál | MQTT | Idő |
|---|---|---|---|
| `controller` | az élő vezérlő | igen | valós (alap) vagy `--sim-start`-tal gyorsított |
| `simulator` | szenzorszimuláció | igen | `--time-scale`, `--sim-start` |
| `demo` | vezérlő **és** szimulátor egyszerre, közös órával | igen | `--time-scale`, `--sim-start` |
| `train` | **offline gyors betanítás** | nem | szimulált idő, a lehető leggyorsabban |
| `evaluate` | a mérési napló **kiértékelése** (metrikák) | nem | — |
| `experiment` | az **összes szimulációs kísérlet**, párhuzamosan | nem | szimulált idő |

### A közös, kapcsolható óra

- **`--sim-start` nélkül** a vezérlő a **valós (lokális) időt** követi. Ez az éles/élő mód: a ház központi órája az egyetlen időforrás — a vezérlő minden telemetriát a **beérkezés idejével** dolgoz fel, a node időbélyegét csak a sorrendhez és az áthaladások egymáshoz képesti idejéhez használja (így a node NTP-szinkronja nem feltétel).
- A napszak/naptípus időzónáját a config `[controller] timezone` mezője adja (pl. `"Europe/Budapest"`, a szimulációs configban `"UTC"`); a szimulátor **ugyanezt** használja, így a rutinok és a vezérlő napszakai nem csúsznak el.
- **`--sim-start "<időpont>"`** megadásakor a vezérlő egy **gyorsított virtuális órát** jár, a megadott időponttól, a `--time-scale`-lel skálázva. Így a **napszak-alapú tanulás** a megadott szimulált időben történik, a lokális órától függetlenül. Formátum: `07:00`, `07:00:00`, `2026-11-30 07:00` vagy `2026-11-30 07:00:00`.
- Ha a `controller` és a `simulator` **ugyanazt** a `--sim-start` + `--time-scale` párt kapja, a két virtuális óra szinkronban van.

### Élő vezérlő külön

```bash
.venv/bin/adaptive-lighting --config config/simulation_large.toml controller
```

### Szimulátor külön

```bash
.venv/bin/adaptive-lighting --config config/simulation_large.toml simulator \
  --routines config/routines_large.toml --time-scale 10
```

## Használati segédlet

### 1. Demó — EGY paranccsal, fix és mérhető (ajánlott)

A `demo` a vezérlőt és a szimulátort **egy folyamatban, pontosan egyszerre** indítja, közös órával. Alapból egy **rögzített, mérhető szeletet** játszik le: a nagy, realisztikus profil (`routines_large.toml`) egy **kanonikus péntek 06:00 → szombat 18:00** ablakát (teljes hétköznap + a hétvége eleje), fix seeddel — így **minden futás bitre azonos**. Ez adja a „tanítás előtt vs. után" mérés alapját.

```bash
# A kanonikus, fix demó (péntek + szombat eleje), 60x gyorsítva (~36 perc):
.venv/bin/adaptive-lighting --config config/simulation_large.toml demo --time-scale 60
```

A terminálon eseményvezérelt naplót látsz:

```text
🚶 lako-1   outside → Előszoba
➜  Előszoba       állapot: occupied
💡 Előszoba       →  45%  (occupied_lux_control)
🚶 lako-1   Előszoba → Folyosó
💡 Folyosó        →  42%  (occupied_lux_control)
💡 Előszoba       →   0%  (off)
```

**Rövidebb szelet** a `--duration`-nel (pl. csak a péntek reggeli csúcs):

```bash
.venv/bin/adaptive-lighting --config config/simulation_large.toml demo \
  --sim-start "2026-01-09 06:00" --duration 2h --time-scale 20
```

- `--sim-start` elfogad `HH:MM`-et vagy teljes `YYYY-MM-DD HH:MM`-et; utóbbival a **napot** (és így a hétköznap/hétvége naptípust) is te választod.
- `--duration` elfogad `2h` / `90m` / `3d` / `45s` utótagot (vagy puszta számot = másodperc).
- A `--time-scale` a gyorsítás.

> A `config/routines_demo.toml` (idő-független, azonnal mozgó körbejárás) továbbra is használható gyors füst-teszthez: `demo --routines config/routines_demo.toml --time-scale 5`.

### 2. Gyors betanítás — offline, MQTT nélkül

Ez a vezérlő szokásainak **gyors** kialakítására való: nincs bróker, nincs valósidő-várakozás, egy teljes hét másodpercek alatt lefut. A végén a tanult modellt a DB-be menti (az élő vezérlő induláskor visszatölti).

```bash
# Egy teljes hét betanítása (a profil days értéke), hétfő éjféltől:
.venv/bin/adaptive-lighting --config config/simulation_large.toml train \
  --routines config/routines_large.toml

# Rövidebb/hosszabb: a napok száma felülírható
.venv/bin/adaptive-lighting --config config/simulation_large.toml train \
  --routines config/routines_large.toml --days 3

# Részletes napló minden parancsról (egyébként csak az összegző):
.venv/bin/adaptive-lighting --config config/simulation_large.toml train \
  --routines config/routines_large.toml --verbose
```

A végén összegzőt ír: hány lámpaparancs, ebből hány prediktív, hány tanult él, hány visszacsatolás.

### 3. Tipikus mérési ív (reaktív → tanítás → prediktív)

A „prediktív vs. reaktív" összevetéshez:

1. **tiszta DB** (a `train` kumulatívan tanul, ezért méréshez tiszta lappal indíts):
   ```bash
   rm -f data/adaptive_lighting_sim.db*
   ```
2. **demó mérés tanulatlan vezérlővel** (reaktív viselkedés, a napló rögzíti);
3. **gyors betanítás** a `train`-nel;
4. **újabb demó mérés** — most a vezérlő már előre világít;
5. a két futás naplóját összevetve kimutatható a fejlődés.

### 4. Kiértékelés — a napló metrikái

Az `evaluate` a mérési naplóból (nem él, nem kell MQTT) számol:

- **előrejelzés pontossága:** az előrevilágítások közül hány lett találat (a lakó belépett és maradt) vs. téves (lejárt belépés nélkül) vagy elutasított (kézzel lekapcsolt) — a `feedback_events`-ből;
- **prediktív parancsok** aránya a `light_commands`-ból;
- **szabályozási hatékonyság:** a lámpa-idővonalat a `ground_truth` jelenléttel keresztezve a **feleslegesen (üres szobában) égett idő** és aránya (szobánként is).

```bash
.venv/bin/adaptive-lighting --config config/simulation_large.toml evaluate

# összevetéshez CSV-sorként is:
.venv/bin/adaptive-lighting --config config/simulation_large.toml evaluate --csv
```

Így a „reaktív → tanítás → prediktív" ív számszerűsíthető: futtass egy kört tanulatlan vezérlővel, mentsd az `evaluate` kimenetét, taníts a `train`-nel, futtass újra, és hasonlítsd össze a két riportot.

### 5. Szimulációs kísérletek — egy paranccsal

```bash
.venv/bin/adaptive-lighting --config config/simulation_large.toml experiment \
  --routines config/routines_large.toml --out docs/simulation-results.md
```

A csak-PIR időzítős alapmegoldás, a reaktív fúzió, a tanulási görbe (0–28 nap), a
következő szoba jóslásának pontossága (belépéskor és áthaladáskor külön, a véletlen
szinttel összevetve), a küszöb-vizsgálat, a javítások ablációja és a szokásváltozás
követése (3 és 14 napos felezési idő, gombnyomással és anélkül) fut le, párhuzamos
folyamatokban. Minden kísérlet több véletlenmaggal fut (`--seeds`, alapból 5), az
eredmény átlag ± szórás; mellette a `.json` fájl a futásonkénti nyers értékeket is
tartalmazza. A szimuláció
determinisztikus (stabil magképzés, nincs `PYTHONHASHSEED`-függés), így az eredmény
minden gépen azonos. A legutóbbi futás: [`docs/simulation-results.md`](docs/simulation-results.md).
Ez 16 processzormagon kb. fél óra.

A szimulált lakók élethűségét a profil `[simulation]` táblája hangolja: járási idő a
szobák között (`walk_time_s`), mozdulatlan ülés a PIR-modellben (`pir_still_after_s`,
`pir_still_motion_prob`), napszakfüggő napfény (`[daylight_peak_lux]`), valamint a
felhasználó gombnyomásai (`reject_wrong_prelight_prob`, `manual_on_dark_prob`).

### Terminálos vizsgáló nézet (vezérlő-monitor / dashboard)

A dashboard egy **önálló szkript** (`adaptive_lighting.dashboard`), amely külön terminálban fut, és **kizárólag azt mutatja, amit a vezérlő (és referenciaként a szimulátor) publikál** az MQTT-re — nem indít és nem módosít semmit. Így magát a vezérlőt lehet vizsgálni, függetlenül attól, hogy a telemetriát a szimulátor vagy valódi ESP32-k adják.

A 8 szobás alaprajzot **beégetve** rajzolja ki (a folyosó a központ), a szomszédságokat összekötő vonalakkal. Minden szobakártyán látszik:

- a **jelenlét-állapot** a vezérlő FSM-je szerint (🧍 bent · 🚶 mozgás · 🕓 ürülőben · 💤 üres);
- a **valós pozíció** (👤) a szimulátor ground-truth referenciájából, ha fut;
- a **lámpa** szintje (💡/⚫ + sávmérő + %);
- a parancs **indoka**; a vezérlő által **előrevilágított** szobát vastag keret és 🔮 jelzi.

```text
Lattalak vezérlő-monitor    🟢 vezérlő él ( 0.4 s)    💡 3/8 lámpa ég

                        ┌─ Fürdő ───────────┐
                        │ 🧍 bent van       │
                        │ 👤 valóban itt    │
                        │ 💡 ▕███████ ▏  82% │
                        │ lux-szabályzás    │
                        └─────────┬─────────┘
                                  │
┌─ Előszoba ────────┐   ┌─ Folyosó ─────────┐   ┌─ Háló ────────────┐   ┌─ Gardrób ─────────┐
│ 💤 üres           │   │ 🚶 mozgás         │   │ 🕓 ürülőben       │   │ 💤 üres           │
│ 👤 —              ├───┤ 👤 lako-1         ├───┤ 👤 —              ├───┤ 👤 —              │
│ ⚫ ▕        ▏   0% │   │ 💡 ▕█████   ▏  58% │   │ 💡 ▕██      ▏  31% │   │ ⚫ ▕        ▏   0% │
│ lekapcsolva       │   │ lux-szabályzás    │   │ kivárás           │   │ lekapcsolva       │
└───────────────────┘   └────┬─────────┬────┘   └───────────────────┘   └───────────────────┘
```

Fontos: a **jóslatot** a vezérlő nem külön MQTT-üzenetben küldi (a mérési naplóba, a `predictions` táblába viszont minden kiszámolt jóslat bekerül) — a dashboard a `light/set` indokából (`predicted_*`) látja, hogy egy szoba épp előrevilágított (🔮 + vastag keret). A vezérlő **életjelét** (`controller/status`, 5 mp) a fejléc mutatja (🟢/🟡/🔴).

#### Használat — a dashboarddal együtt

A legegyszerűbb a demót és a dashboardot két terminálban futtatni (a demó maga indítja a vezérlőt + szimulátort, a dashboard csak figyel). Mindkét terminálban előbb a broker-hitelesítés:

```bash
export MQTT_HOST=127.0.0.1 MQTT_USERNAME=felhasznalo MQTT_PASSWORD=jelszo
```

```bash
# 1. terminál – demó (vezérlő + szimulátor egyszerre)
.venv/bin/adaptive-lighting --config config/simulation_large.toml demo \
  --routines config/routines_demo.toml --time-scale 5

# 2. terminál – dashboard
.venv/bin/python -m adaptive_lighting.dashboard --config config/simulation_large.toml
```

A dashboard elsőként is indítható: amíg nincs vezérlő-üzenet, „⏳ várakozás…” áll a fejlécben. A `state`/`light/set` üzenetek megtartottak (`retained`), így a később indított dashboard azonnal megkapja az utolsó állapotot. Opcionális kapcsolók: `--refresh-hz` (alap 4), `--log-level` (alap WARNING).

A nyers MQTT-forgalom megtekintése (diagnosztika):

```bash
mosquitto_sub -h 127.0.0.1 -u "$MQTT_USERNAME" -P "$MQTT_PASSWORD" -t 'lattalak/#' -v
```

> **Sebesség-megjegyzés:** a demóhoz/dashboardhoz kis-közepes `--time-scale` (pl. 1–10) ajánlott. Nagyon nagy skálán (pl. 100×+) az MQTT-réteg túlterhelődhet a Pi-n; a **gyors betanítás** erre az `offline train` mód (nincs MQTT).

## Mérési napló

Az adatbázis helyét a config `[controller] database_path` adja (a teszt-configé: `data/adaptive_lighting_sim.db`).

Rekordszámok megjelenítése:

```bash
.venv/bin/adaptive-lighting --config config/simulation_large.toml db-summary
```

A ténylegesen használt táblák:

- `telemetry`: minden nyers szenzorüzenet;
- `light_commands`: a kiadott világítási parancsok (szint + indok: `occupied_*`, `predicted_*`/`prelight_*`, `rule_prelight`, `off`, `expired_off`, `manual_*`);
- `predictions`: minden kiszámolt jóslat (honnan, mit, milyen valószínűséggel, mekkora mintából);
- `ground_truth`: a szimulált személyek tényleges helye (a kiértékelés referenciája);
- `feedback_events`: a felhasználói visszacsatolások (téves előrevilágítás, kézi felülbírálás);
- `sequence_edges`: a tanult szekvencia-modell élei (ezt tölti vissza a vezérlő induláskor).

Konkrét adatok nézegetése (a `sqlite3` a Pi-n fent van):

```bash
sqlite3 data/adaptive_lighting_sim.db \
  "SELECT reason, COUNT(*) FROM light_commands GROUP BY reason;"
```

Tiszta lappal indulás (méréshez): töröld a DB-fájlt (a vezérlő/train újra létrehozza):

```bash
rm -f data/adaptive_lighting_sim.db*
```

## Helyi fejlesztői telepítés

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/adaptive-lighting --config config/system.toml check-config
```

## ESP32-C3 Arduino firmware

Az Arduino sketch itt található:

```text
node/firmware/esp32_c3_room_node/esp32_c3_room_node.ino
```

A Wi-Fi-jelszó helyi beállítását, az Arduino IDE előkészítését és a három panel eltérő `ROOM_ID` értékeit a [`node/firmware/esp32_c3_room_node/README.md`](node/firmware/esp32_c3_room_node/README.md) ismerteti.

## Hardveres kimenet

Az ESP32-C3 firmware a vezérlőtől kapott fényerőt (`light_level`, 0–100%) valódi PWM-kimenetté alakítja egy GPIO-n, amely egy logikai szintű N-csatornás MOSFET-en keresztül egyszínű 5V-os LED-füzért kapcsol. A bekötést, a beállítható paramétereket és a bekapcsolási öntesztet a [`node/firmware/esp32_c3_room_node/README.md`](node/firmware/esp32_c3_room_node/README.md) ismerteti.

A node alapból a saját szenzoraiból (PIR, radar OUT, BH1750, VL53L1X ToF-ok) publikál v2 telemetriát (`PUBLISH_TELEMETRY = true`): változáskor azonnal, egyébként 5 s-onként életjelként. Ha `false`, a node csak fény-végrehajtó, és a jelenlétet a Pi szimulátora adja.
