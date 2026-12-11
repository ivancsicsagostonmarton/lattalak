# Szimulációs kísérletek eredménye

Mérőablak: 2026-03-20 06:00 UTC-től 36 óra, 1 s felbontás. Alaprajz: simulation_large.toml, rutinok: routines_large.toml (járási idő, mozdulatlan ülés, napfény és szimulált gombnyomás bekapcsolva). Minden érték 5 különböző véletlenmaggal futtatott szimuláció átlaga ± szórása; egy futásban átlagosan 48 belépés van üres szobába.

## 1. Reaktív vezérlés és a fúzió hatása

| Vezérlés | Hamis lekapcs. | Hamis felkapcs. | Sötétben foglalt (s) | Felesleges égés (s) | Felesleges arány | Égési idő (h) |
|---|---|---|---|---|---|---|
| Csak PIR, 8 s | 12863 ± 1775 | 26.4 ± 8.2 | 25880 ± 3679 | 452 ± 66 | 0.4 ± 0.1% | 35.82 ± 4.53 |
| Csak PIR, 30 s | 2764 ± 380 | 26.4 ± 8.2 | 5587 ± 743 | 1929 ± 254 | 1.2 ± 0.2% | 44.53 ± 5.34 |
| Csak PIR, 60 s | 814 ± 108 | 26.4 ± 8.2 | 1670 ± 211 | 4012 ± 503 | 2.4 ± 0.4% | 47.82 ± 5.49 |
| Csak PIR, 300 s | 0 ± 1 | 26.0 ± 7.8 | 37 ± 15 | 21073 ± 2644 | 10.9 ± 1.8% | 54.05 ± 5.51 |
| Csak radar, 15 s | 0 ± 0 | 1801.6 ± 217.0 | 0 ± 1 | 29701 ± 3460 | 14.7 ± 1.6% | 56.46 ± 6.00 |
| Fúzió, reaktív | 0 ± 0 | 0.2 ± 0.4 | 30 ± 8 | 476 ± 44 | 0.3 ± 0.1% | 41.54 ± 5.70 |

## 2. Tanulási görbe

| Betanítás | Megvilágított belépés | Átl. sötét idő belépéskor (s) | Sötétben foglalt (s) | Felesleges égés (s) | Hamis felkapcs. | Előrevilágítások száma | Előrevilágítás pontossága | Gombnyomás |
|---|---|---|---|---|---|---|---|---|
| reaktív | 5.9 ± 2.1% | 0.62 ± 0.14 | 30 ± 8 | 476 ± 44 | 0.2 ± 0.4 | 0.0 ± 0.0 | 0 ± 0% | 3.2 ± 2.3 |
| 0 nap | 22.4 ± 1.9% | 0.64 ± 0.21 | 33 ± 11 | 713 ± 54 | 4.0 ± 1.9 | 14.6 ± 1.3 | 55 ± 8% | 2.2 ± 2.3 |
| 1 nap | 39.7 ± 7.0% | 0.55 ± 0.16 | 27 ± 7 | 781 ± 100 | 6.6 ± 1.1 | 26.2 ± 1.3 | 60 ± 9% | 2.0 ± 0.7 |
| 3 nap | 59.6 ± 4.3% | 0.29 ± 0.03 | 14 ± 2 | 885 ± 76 | 6.2 ± 1.6 | 38.4 ± 5.9 | 65 ± 7% | 1.4 ± 0.9 |
| 7 nap | 67.2 ± 3.7% | 0.23 ± 0.06 | 11 ± 3 | 890 ± 72 | 6.0 ± 0.7 | 40.0 ± 3.7 | 74 ± 3% | 3.4 ± 1.9 |
| 14 nap | 72.4 ± 5.7% | 0.29 ± 0.18 | 14 ± 8 | 930 ± 96 | 7.0 ± 2.4 | 44.8 ± 7.9 | 73 ± 4% | 4.0 ± 1.9 |
| 28 nap | 73.7 ± 3.7% | 0.14 ± 0.05 | 7 ± 2 | 965 ± 148 | 5.8 ± 2.9 | 46.0 ± 8.2 | 74 ± 10% | 2.8 ± 2.9 |

## 3. A következő szoba jóslásának pontossága

Minden kiszámolt jóslat, a referenciával összevetve (lásd a modul leírását).

| Betanítás | Jóslatok száma | Pontosság (összes) | Belépéskor | Áthaladáskor | Előrevilágított jóslatok | Véletlen szint |
|---|---|---|---|---|---|---|
| 0 nap | 93 ± 9 | 77 ± 4% | 69 ± 6% | 89 ± 2% | 92 ± 9% | 56 ± 3% |
| 1 nap | 96 ± 14 | 89 ± 2% | 83 ± 4% | 99 ± 2% | 95 ± 4% | 57 ± 4% |
| 3 nap | 87 ± 6 | 90 ± 1% | 84 ± 2% | 99 ± 2% | 96 ± 2% | 55 ± 1% |
| 7 nap | 93 ± 12 | 92 ± 5% | 88 ± 8% | 99 ± 2% | 98 ± 2% | 57 ± 3% |
| 14 nap | 93 ± 14 | 93 ± 3% | 91 ± 5% | 97 ± 2% | 98 ± 3% | 57 ± 4% |
| 28 nap | 98 ± 11 | 95 ± 1% | 93 ± 2% | 97 ± 2% | 98 ± 1% | 59 ± 4% |

## 4. A bizonyossági küszöb hatása, 7 nap után

| Küszöb | Megvilágított belépés | Sötétben foglalt (s) | Felesleges égés (s) | Hamis felkapcs. | Előrevilágítások száma | Előrevilágítás pontossága |
|---|---|---|---|---|---|---|
| 0.4 | 72.3 ± 2.8% | 8 ± 2 | 985 ± 84 | 7.4 ± 1.5 | 47.0 ± 3.5 | 68 ± 3% |
| 0.5 | 71.4 ± 3.3% | 9 ± 2 | 936 ± 98 | 7.0 ± 1.2 | 44.8 ± 4.4 | 71 ± 3% |
| 0.6 | 67.2 ± 3.7% | 11 ± 3 | 890 ± 72 | 6.0 ± 0.7 | 40.0 ± 3.7 | 74 ± 3% |
| 0.7 | 59.3 ± 1.6% | 12 ± 2 | 838 ± 80 | 4.8 ± 0.8 | 34.8 ± 4.0 | 74 ± 5% |
| 0.8 | 40.9 ± 3.8% | 18 ± 3 | 801 ± 113 | 4.4 ± 0.9 | 24.8 ± 4.4 | 68 ± 6% |

## 5. A javítások hatása (ablációs vizsgálat, 14 nap után)

| Változat | Megvilágított belépés | Átl. sötét idő belépéskor (s) | Felesleges égés (s) | Hamis felkapcs. | Előrevilágítások száma | Pontosság |
|---|---|---|---|---|---|---|
| teljes rendszer | 72.4 ± 5.7% | 0.29 ± 0.18 | 930 ± 96 | 7.0 ± 2.4 | 44.8 ± 7.9 | 73 ± 4% |
| azonnali előrevilágítás (tanult időzítés nélkül) | 67.6 ± 3.6% | 0.35 ± 0.15 | 851 ± 80 | 4.6 ± 2.3 | 45.0 ± 5.6 | 66 ± 4% |
| dinamikus türelmi idő nélkül (kikapcsolva) | 72.8 ± 6.0% | 0.27 ± 0.15 | 748 ± 88 | 5.6 ± 2.2 | 41.6 ± 5.8 | 77 ± 4% |
| prefix-visszalépéssel (back-off, 3-as tömegküszöb) | 73.9 ± 3.6% | 0.25 ± 0.09 | 978 ± 78 | 7.6 ± 2.3 | 54.0 ± 5.2 | 62 ± 3% |
| gombnyomás nélküli felhasználó | 72.8 ± 4.9% | 0.28 ± 0.17 | 949 ± 76 | 6.8 ± 2.3 | 44.8 ± 7.9 | 74 ± 4% |
| gyakori kézi lekapcsolás (0,3 valószínűség) | 72.0 ± 5.5% | 0.29 ± 0.18 | 830 ± 150 | 7.0 ± 2.0 | 44.4 ± 7.8 | 67 ± 5% |

## 7. Egyszerűbb előrejelzők (14 nap után; az áthaladási szabály tanulás nélküli)

| Előrejelző | Megvilágított belépés | Átl. sötét idő belépéskor (s) | Felesleges égés (s) | Hamis felkapcs. | Előrevilágítások száma | Előrevilágítás pontossága | Jóslás pontossága belépéskor |
|---|---|---|---|---|---|---|---|
| reaktív (nincs előrejelzés) | 5.9 ± 2.1% | 0.62 ± 0.14 | 476 ± 44 | 0.2 ± 0.4 | 0.0 ± 0.0 | 0 ± 0% | 90 ± 4% |
| áthaladási szabály (tanulás nélkül) | 72.3 ± 1.7% | 0.23 ± 0.09 | 606 ± 48 | 0.6 ± 0.9 | 0.0 ± 0.0 | 0 ± 0% | 69 ± 6% |
| elsőrendű, kontextus nélkül | 46.4 ± 4.7% | 0.55 ± 0.18 | 815 ± 69 | 3.2 ± 2.8 | 32.2 ± 4.7 | 60 ± 6% | 66 ± 7% |
| változó rendű, kontextus nélkül | 72.4 ± 5.7% | 0.29 ± 0.18 | 913 ± 83 | 7.2 ± 1.5 | 45.6 ± 7.5 | 71 ± 2% | 87 ± 3% |
| áthaladási szabály + tanult modell a belépésre | 79.3 ± 1.9% | 0.22 ± 0.08 | 925 ± 71 | 6.6 ± 1.9 | 20.8 ± 7.5 | 56 ± 6% | 91 ± 4% |
| a javasolt modell | 72.4 ± 5.7% | 0.29 ± 0.18 | 930 ± 96 | 7.0 ± 2.4 | 44.8 ± 7.9 | 73 ± 4% | 91 ± 5% |

## 8. A lakók száma és az alaprajz hatása (14 nap után)

| Változat | Belépések | Megvilágított belépés | Felesleges égés (s) | Hamis felkapcs. | Előrevilágítás pontossága | Jóslás pontossága belépéskor | Véletlen szint |
|---|---|---|---|---|---|---|---|
| 8 szoba, 2 lakó (alap) | 48 ± 3 | 72.4 ± 5.7% | 930 ± 96 | 7.0 ± 2.4 | 73 ± 4% | 91 ± 5% | 57 ± 4% |
| 8 szoba, csak az 1. lakó | 25 ± 4 | 68.2 ± 9.6% | 484 ± 62 | 5.2 ± 1.3 | 72 ± 10% | 95 ± 3% | 54 ± 1% |
| 8 szoba, csak a 2. lakó | 26 ± 3 | 77.3 ± 7.9% | 460 ± 75 | 3.6 ± 2.4 | 71 ± 7% | 91 ± 3% | 53 ± 1% |
| 8 szoba, 3 lakó | 65 ± 4 | 73.3 ± 4.7% | 1255 ± 99 | 10.0 ± 2.8 | 75 ± 6% | 83 ± 3% | 57 ± 2% |
| 3 szoba (prototípus), 2 lakó, reaktív | 25 ± 0 | 0.0 ± 0.0% | 243 ± 4 | 0.2 ± 0.4 | 0 ± 0% | 95 ± 3% | 76 ± 0% |
| 3 szoba (prototípus), 2 lakó | 25 ± 0 | 79.2 ± 1.8% | 542 ± 44 | 5.4 ± 1.5 | 72 ± 5% | 87 ± 2% | 76 ± 0% |

## 9. Érzékenység a szenzormodell paramétereire (7 nap után, ötszörös érték)

| Változat | Hamis lekapcs. | Hamis felkapcs. | Sötétben foglalt (s) | Felesleges égés (s) | Megvilágított belépés | Jóslás pontossága belépéskor |
|---|---|---|---|---|---|---|
| alapbeállítás | 0 ± 0 | 6.0 ± 0.7 | 11 ± 3 | 890 ± 72 | 67.2 ± 3.7% | 88 ± 8% |
| PIR téves jelzés ×5 | 0 ± 0 | 7.4 ± 2.3 | 11 ± 2 | 937 ± 88 | 67.6 ± 3.2% | 88 ± 8% |
| radar téves jelzés ×5 | 0 ± 0 | 6.6 ± 1.9 | 16 ± 5 | 884 ± 67 | 67.1 ± 5.3% | 91 ± 3% |
| radar kimaradás ×5 | 0 ± 0 | 5.4 ± 2.1 | 12 ± 3 | 887 ± 47 | 65.8 ± 3.9% | 87 ± 4% |
| radar áthallás ×5 | 0 ± 0 | 9.6 ± 4.6 | 12 ± 2 | 992 ± 108 | 63.8 ± 4.5% | 83 ± 7% |

## 6. Alkalmazkodás megváltozott szokáshoz

Hétköznap reggelente az 1. lakó első folyosóra lépésekor a vezérlő által kiszámolt jóslat a változás után (a régi cél a fürdő, az új a dolgozószoba); a profil magjával.

| Felezési idő | Gombnyomás | Jóslatok napról napra (szoba, valószínűség) |
|---|---|---|
| 3.0 nap | nem | furdo 0.48, furdo 0.41, furdo 0.39, furdo 0.42, furdo 0.41, furdo 0.37, furdo 0.37, furdo 0.37, furdo 0.37, furdo 0.38, furdo 0.37, dolgozo 0.27, dolgozo 0.35, dolgozo 0.36 |
| 3.0 nap | igen | furdo 0.48, furdo 0.41, furdo 0.39, furdo 0.42, furdo 0.41, furdo 0.37, furdo 0.37, furdo 0.37, furdo 0.37, furdo 0.38, furdo 0.37, dolgozo 0.27, dolgozo 0.35, dolgozo 0.36 |
| 14.0 nap | nem | furdo 0.58, furdo 0.55, furdo 0.53, furdo 0.55, furdo 0.54, furdo 0.52, furdo 0.52, furdo 0.51, furdo 0.51, furdo 0.51, furdo 0.50, dolgozo 0.40, furdo 0.47, furdo 0.47 |
| 14.0 nap | igen | furdo 0.58, furdo 0.55, furdo 0.53, furdo 0.55, furdo 0.54, furdo 0.52, furdo 0.52, furdo 0.51, furdo 0.51, furdo 0.51, furdo 0.50, dolgozo 0.40, furdo 0.47, furdo 0.47 |
