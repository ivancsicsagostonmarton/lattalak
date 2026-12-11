#pragma once

#include <Arduino.h>

// =====================================================================
//  SZOBA BEÁLLÍTÁS: panelenként csak ezt kell szerkeszteni, a .ino mindenhol
//  ugyanaz. Szoba neve, lux kalibráció, és a SENSORS[] lista (mi van a
//  szobában).
//
//  Jelszavak a secrets.h-ban vannak, nem itt.
// =====================================================================

// --- szoba azonosító ---
// Ugyanaz, mint a vezérlő configjában (a topikokban is ez van).
inline constexpr char ROOM_ID[] = "folyoso";

// --- lux kalibráció ---
// Külső fény LED nélkül és a füzér fénye 100%-on. Ha nincs fényérzékelő, ebből
// becsül.
inline constexpr float ROOM_AMBIENT_LUX = 10.0F;
inline constexpr float ROOM_LED_MAX_LUX = 200.0F;

// =====================================================================
//  SZENZORLISTA
// =====================================================================
// Soronként egy szenzor. A pin egy GPIO (GPIO0..GPIO10), ToF-nál PCF is lehet:
//   - PIR / RADAR / BUTTON: a jel lába
//   - LUX: NO_PIN (I2C, fix cím)
//   - TOF: az XSHUT lába
//        GPIOx -> közvetlenül GPIO-ról
//        PCF   -> PCF8574-ről (sorban P0, P1, ...). Keverhető.
// note csak ToF-nál kell: a side név a vezérlőnek, bármi lehet (pl. "folyoso").
//
// A ToF-ok I2C címét a firmware osztja ki (0x2A, 0x2B, ...).
//
// Ami nincs a listában, az nincs a szobában.

// GPIO nevek, hogy olvashatóbb legyen
inline constexpr uint8_t GPIO0 = 0, GPIO1 = 1, GPIO3 = 3, GPIO4 = 4, GPIO5 = 5;
inline constexpr uint8_t GPIO6 = 6, GPIO7 = 7, GPIO9 = 9, GPIO10 = 10;
inline constexpr uint8_t NO_PIN = 254;  // nincs láb
inline constexpr uint8_t PCF = 255;  // XSHUT a PCF8574-en

enum SensorKind : uint8_t { PIR, RADAR, LUX, TOF, BUTTON };

struct SensorConfig {
  SensorKind kind;
  uint8_t pin;  // GPIOx, PCF (csak ToF) vagy NO_PIN
  const char *note;  // ToF-nál a side, máshol ""
};

// --- folyosó node: 2 ToF, XSHUT GPIO-ról ---
// Szabad lábak: GPIO0, GPIO1, GPIO10 (README láb-kiosztás).
// Az előszoba és a dolgozó node-ja 1-1 ToF-ot kap "folyoso" note-tal.
inline constexpr SensorConfig SENSORS[] = {
    {PIR,    GPIO3,  ""},  // PIR
    {RADAR,  GPIO4,  ""},  // radar OUT
    {LUX,    NO_PIN, ""},  // BH1750, I2C 0x23
    {TOF,    GPIO0,  "furdo"},  // ToF, XSHUT GPIO0, előszoba felőli ajtó
    {TOF,    GPIO1,  "lepcso"},  // ToF, XSHUT GPIO1, dolgozó felőli ajtó
    {BUTTON, GPIO9,  ""},  // gomb, GPIO9 (BOOT, feltöltéskor ne nyomd)
    // sok ToF-nál PCF8574-ről: {TOF, PCF, "halo"}, {TOF, PCF, "nappali"}, ...
};

// --- ToF I2C címek innen felfelé ---
inline constexpr uint8_t TOF_I2C_ADDRESS_BASE = 0x2A;
// --- PCF8574 címe (csak ha van PCF-es ToF) ---
inline constexpr uint8_t PCF8574_ADDRESS = 0x20;

// --- I2C lábak ---
inline constexpr uint8_t PIN_I2C_SDA = 6;
inline constexpr uint8_t PIN_I2C_SCL = 7;

// =====================================================================
//  HÁLÓZAT, MQTT
// =====================================================================
inline constexpr char MQTT_BROKER_HOST[] = "192.168.1.10";  // a Pi IP címe
inline constexpr uint16_t MQTT_BROKER_PORT = 1883;
inline constexpr char MQTT_BASE_TOPIC[] = "lattalak";
// NTP: először a Pi (chrony), aztán a pool. Igazából szinkron nélkül is megy,
// a vezérlő a saját órájával számol.
inline constexpr char NTP_SERVER_PRIMARY[] = "192.168.1.10";  // általában ugyanaz, mint a broker
inline constexpr char NTP_SERVER_SECONDARY[] = "pool.ntp.org";

// Küldés: változáskor azonnal, különben 5 mp-enként életjel.
//   - ilyen gyakran nézi a loop, kell-e küldeni
inline constexpr uint32_t TELEMETRY_INTERVAL_MS = 500;
//   - életjel: teljes állapot akkor is, ha semmi nem változott (alap: 5 mp)
inline constexpr uint32_t TELEMETRY_HEARTBEAT_MS = 5000;
inline constexpr uint32_t WIFI_RETRY_INTERVAL_MS = 20000;  // teljes újrapróba csak ritkán
inline constexpr uint32_t MQTT_RETRY_INTERVAL_MS = 5000;  // első újrapróba
inline constexpr uint32_t MQTT_RETRY_MAX_INTERVAL_MS = 30000;  // max ennyire ritkul
// A sikertelen MQTT csatlakozás blokkol a TCP timeoutig, ezért ritkítjuk.
inline constexpr uint16_t MQTT_BUFFER_SIZE = 1024;  // v2 + crossings miatt nagyobb

// Valódi szenzorok + v2 telemetria. false: csak lámpát kapcsol, a jelenlét
// a szimulátorból jön.
inline constexpr bool PUBLISH_TELEMETRY = true;

// true: "[LAT]" sorok a soros portra millis()-szel (PIR/radar él, küldés,
// parancs, helyi felkapcsolás), késleltetés méréshez. Alapból false.
inline constexpr bool LATENCY_LOG = false;

// --- ToF debug ---
// true: minden ToF minta "[TOFRAW]" sorban a soros portra (a
// measurement_report.py tofraw ezt olvassa). Sok kimenet, alapból false.
inline constexpr bool TOF_DEBUG = false;

// =====================================================================
//  CROSSING
// =====================================================================
// Nyugalomban a ToF kb. állandót mér, ha valaki elmegy előtte, hirtelen
// leesik, aztán visszaáll. Csak a kész {side, ts_ms} eseményt küldjük.
inline constexpr uint16_t CROSSING_MIN_DROP_MM = 300;  // ekkora esés = áthaladás
inline constexpr uint16_t CROSSING_VALID_MAX_MM = 4000;  // e fölött zaj
inline constexpr float CROSSING_BASELINE_ALPHA = 0.02F;  // alapérték lassú követése (EMA)
inline constexpr uint32_t CROSSING_REARM_MS = 400;  // min. idő két esemény közt
// Vége: a minimumhoz képest legalább CROSSING_MIN_DROP_MM / 2-vel visszamegy.
// Nem kell az eredeti értékre visszaállnia (pl. 1200 -> 400 -> 1000, ha közben
// kinyílt az ajtó), az új érték lesz az alapérték.
// Ha ennyi ideig nem jön vissza (valami ott maradt), az aktuális érték lesz az.
inline constexpr uint32_t CROSSING_SETTLE_MS = 10000;

// =====================================================================
//  FALLBACK, ha nincs vezérlő
// =====================================================================
// Ilyenkor a node maga kapcsol a saját szenzoraiból. Mikor:
//   1) nincs MQTT kapcsolat -> azonnal
//   2) nem jön controller/status pár cikluson át -> kicsit később
// Vissza, ha megint van kapcsolat és életjel.
inline constexpr bool ENABLE_LOCAL_FALLBACK = true;
// Indulás után eddig nem megyünk fallbackbe, amíg felállnak a dolgok.
inline constexpr uint32_t FALLBACK_BOOT_GRACE_MS = 20000;
// 5 mp-enként jön életjel, ~3 kimaradás (15 mp) után fallback.
inline constexpr uint32_t CONTROLLER_HEARTBEAT_TIMEOUT_MS = 15000;
inline constexpr uint32_t LOCAL_OFF_DELAY_MS = 8000;  // fallbackben kiürülés után ennyivel le
inline constexpr uint8_t LOCAL_ON_LEVEL = 100;  // fallbackben ekkora fényerő
// Fallbackben a kézi felkapcsolás ennyi ideig ég üres szobában.
inline constexpr uint32_t LOCAL_MANUAL_ON_HOLD_MS = 600000;

// =====================================================================
//  LED FÜZÉR PWM
// =====================================================================
inline constexpr uint8_t LIGHT_PWM_PIN = 5;  // GPIO5
inline constexpr uint32_t LIGHT_PWM_FREQ_HZ = 20000;
inline constexpr uint8_t LIGHT_PWM_RESOLUTION = 8;
inline constexpr bool LIGHT_PWM_INVERT = false;
inline constexpr bool LIGHT_SELFTEST_ON_BOOT = true;
