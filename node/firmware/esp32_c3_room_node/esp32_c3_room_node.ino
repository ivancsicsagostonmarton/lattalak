// ESP32-C3 szoba node, minden panelre ugyanez.
//
// Szobánkénti beállítás: device_config.h.
//
// Mit csinál:
//  - light/set parancsok -> PWM (fade-del)
//  - szenzorok: PIR, radar OUT, BH1750, VL53L1X ToF-ok
//  - ToF mm -> crossing események
//  - telemetria v2 a crossingokkal
//  - fallback: ha nincs vezérlő, maga kapcsol
//
// Könyvtárak: ArduinoJson (7.x), PubSubClient, BH1750, VL53L1X (Pololu).
// A PCF8574-et sima Wire-rel kezeljük.

#include <Arduino.h>
#include <ArduinoJson.h>
#include <BH1750.h>
#include <PubSubClient.h>
#include <VL53L1X.h>
#include <WiFi.h>
#include <Wire.h>
#include <sys/time.h>
#include <time.h>

#include "device_config.h"
#include "secrets.h"

#ifndef WIFI_SSID
#error "A WIFI_SSID nincs megadva a secrets.h fajlban."
#endif
#ifndef WIFI_PASSWORD
#error "A WIFI_PASSWORD nincs megadva a secrets.h fajlban."
#endif
#ifndef MQTT_USERNAME
#error "Az MQTT_USERNAME nincs megadva a secrets.h fajlban."
#endif
#ifndef MQTT_PASSWORD
#error "Az MQTT_PASSWORD nincs megadva a secrets.h fajlban."
#endif

namespace {

constexpr size_t SENSOR_COUNT = sizeof(SENSORS) / sizeof(SENSORS[0]);
constexpr size_t MAX_TOF = 8;  // ennyinél több úgysem lesz

WiFiClient networkClient;
PubSubClient mqttClient(networkClient);

char clientId[64];
char telemetryTopic[96];
char commandTopic[96];
char statusTopic[96];
char controllerStatusTopic[96];

uint32_t lastWifiAttemptMs = 0;
uint32_t lastMqttAttemptMs = 0;
uint32_t mqttRetryIntervalMs = MQTT_RETRY_INTERVAL_MS;  // ritkuló újrapróba
uint32_t mqttConnectedAtMs = 0;  // mikor csatlakozott
uint32_t lastTelemetryMs = 0;
uint32_t lastControllerHeartbeatMs = 0;  // utolsó vezérlő életjel
bool controllerSeen = false;  // jött-e már státusz

// Utolsó parancs a vezérlőtől. Fallback alatt is eltesszük, és a végén
// alkalmazzuk (a vezérlő csak változáskor küld).
bool haveCommand = false;
uint8_t lastCommandLevel = 0;
uint32_t lastCommandTransitionMs = 0;

// fény
float currentLightLevel = 0.0F;
float fadeStartLevel = 0.0F;
uint8_t targetLightLevel = 0;
uint32_t fadeStartedMs = 0;
uint32_t fadeDurationMs = 1;

// szenzor lábak
int pirPin = -1;
int radarPin = -1;
int buttonPin = -1;
bool hasLux = false;
BH1750 lightMeter;

// --- ToF, crossing ---
struct TofRuntime {
  VL53L1X dev;
  uint8_t xshut_src;  // GPIO vagy PCF
  uint8_t pcf_bit;  // PCF bit
  uint8_t i2c_addr;  // kiosztott I2C cím
  const char *side;  // side név
  bool ready;
  float baseline_mm;  // alapérték (EMA)
  bool baseline_init;
  bool in_event;  // épp megy-e áthaladás
  uint32_t last_event_ms;  // esés kezdete
  float event_min_mm;  // legkisebb érték az esés alatt
};
TofRuntime tofs[MAX_TOF];
size_t tofCount = 0;

// még el nem küldött crossingok
struct PendingCrossing {
  const char *side;
  uint32_t detected_ms;  // millis() észleléskor, küldéskor lesz belőle időbélyeg
};
PendingCrossing pendingCrossings[MAX_TOF];
size_t pendingCount = 0;

// gomb
int buttonStable = HIGH;
int buttonLastRead = HIGH;
uint32_t buttonChangedMs = 0;

bool pcfPresent = false;

// fallback állapot (a gomb is használja)
bool localFallbackActive = false;
uint32_t localVacantSinceMs = 0;
bool localLampOn = false;
bool localManualOff = false;  // kézzel le, amíg ki nem ürül
uint32_t localManualOnUntilMs = 0;  // kézzel fel
bool localManualOn = false;

// --- idő ---
uint64_t timestampMs() {
  timeval now{};
  if (gettimeofday(&now, nullptr) == 0 && now.tv_sec >= 1700000000L) {
    return static_cast<uint64_t>(now.tv_sec) * 1000ULL +
           static_cast<uint64_t>(now.tv_usec / 1000L);
  }
  return static_cast<uint64_t>(millis());
}

// --- PCF8574 ---
uint8_t pcfState = 0xFF;  // kimenetek állapota

void pcfWrite() {
  Wire.beginTransmission(PCF8574_ADDRESS);
  Wire.write(pcfState);
  Wire.endTransmission();
}

bool pcfProbe() {
  Wire.beginTransmission(PCF8574_ADDRESS);
  return Wire.endTransmission() == 0;
}

void pcfSet(uint8_t bit, bool high) {
  if (high) {
    pcfState |= (1U << bit);
  } else {
    pcfState &= ~(1U << bit);
  }
  pcfWrite();
}

// ToF XSHUT be/ki (GPIO vagy PCF)
void tofXshut(const TofRuntime &t, bool high) {
  if (t.xshut_src != PCF) {
    digitalWrite(t.xshut_src, high ? HIGH : LOW);
  } else if (pcfPresent) {
    pcfSet(t.pcf_bit, high);
  }
}

// --- fény ---
void updateLightFade() {
  const uint32_t elapsedMs = millis() - fadeStartedMs;
  if (elapsedMs >= fadeDurationMs) {
    currentLightLevel = static_cast<float>(targetLightLevel);
    return;
  }
  const float progress =
      static_cast<float>(elapsedMs) / static_cast<float>(fadeDurationMs);
  currentLightLevel =
      fadeStartLevel +
      (static_cast<float>(targetLightLevel) - fadeStartLevel) * progress;
}

void driveLight() {
  const float clamped = currentLightLevel < 0.0F
                            ? 0.0F
                            : (currentLightLevel > 100.0F ? 100.0F
                                                          : currentLightLevel);
  const uint32_t maxDuty = (1UL << LIGHT_PWM_RESOLUTION) - 1UL;
  uint32_t duty = static_cast<uint32_t>(clamped / 100.0F * maxDuty + 0.5F);
  if (LIGHT_PWM_INVERT) {
    duty = maxDuty - duty;
  }
  ledcWrite(LIGHT_PWM_PIN, duty);
}

void setupLightOutput() {
  ledcAttach(LIGHT_PWM_PIN, LIGHT_PWM_FREQ_HZ, LIGHT_PWM_RESOLUTION);
  currentLightLevel = 0.0F;
  targetLightLevel = 0;
  driveLight();
}

void runBootSelfTest() {
  Serial.println("[LIGHT] Bekapcsolasi onteszt: fel-le fade.");
  for (int level = 0; level <= 100; level += 5) {
    currentLightLevel = static_cast<float>(level);
    driveLight();
    delay(15);
  }
  for (int level = 100; level >= 0; level -= 5) {
    currentLightLevel = static_cast<float>(level);
    driveLight();
    delay(15);
  }
  currentLightLevel = 0.0F;
  driveLight();
}

void setLightTarget(uint8_t level, uint32_t transitionMs) {
  updateLightFade();
  fadeStartLevel = currentLightLevel;
  targetLightLevel = level;
  fadeStartedMs = millis();
  fadeDurationMs = max(transitionMs, 1UL);
  driveLight();
}

// --- szenzorok init ---
void setupSensorsFromList() {
  // 1) bemenetek és ToF-ok összeszedése
  size_t pcfBitCounter = 0;
  for (size_t i = 0; i < SENSOR_COUNT; ++i) {
    const SensorConfig &s = SENSORS[i];
    switch (s.kind) {
      case PIR:
        pirPin = s.pin;
        pinMode(pirPin, INPUT);
        break;
      case RADAR:
        radarPin = s.pin;
        pinMode(radarPin, INPUT);
        break;
      case BUTTON:
        buttonPin = s.pin;
        pinMode(buttonPin, INPUT_PULLUP);
        break;
      case LUX:
        hasLux = true;
        break;
      case TOF:
        if (tofCount < MAX_TOF) {
          TofRuntime &t = tofs[tofCount];
          t.xshut_src = s.pin;
          t.pcf_bit = (s.pin == PCF) ? pcfBitCounter++ : 0;
          t.i2c_addr = TOF_I2C_ADDRESS_BASE + static_cast<uint8_t>(tofCount);
          t.side = s.note;
          t.ready = false;
          t.baseline_mm = 0.0F;
          t.baseline_init = false;
          t.in_event = false;
          t.last_event_ms = 0;
          ++tofCount;
        }
        break;
    }
  }

  // 2) I2C + PCF8574
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  bool needPcf = false;
  for (size_t i = 0; i < tofCount; ++i) {
    if (tofs[i].xshut_src == PCF) {
      needPcf = true;
    }
  }
  if (needPcf) {
    pcfPresent = pcfProbe();
    Serial.printf("[I2C] PCF8574 @0x%02X: %s\n", PCF8574_ADDRESS,
                  pcfPresent ? "OK" : "NEM talalhato");
  }

  // 3) minden ToF letiltva (XSHUT LOW)
  for (size_t i = 0; i < tofCount; ++i) {
    if (tofs[i].xshut_src != PCF) {
      pinMode(tofs[i].xshut_src, OUTPUT);
    }
    tofXshut(tofs[i], false);
  }
  delay(10);

  // 4) ToF-ok egyesével be + új cím (mind 0x29-en indul)
  for (size_t i = 0; i < tofCount; ++i) {
    TofRuntime &t = tofs[i];
    tofXshut(t, true);
    delay(10);
    // Rövid I2C timeout, hogy egy beragadt ToF ne fogja meg a loopot (különben
    // kiesik az MQTT keepalive).
    t.dev.setTimeout(50);
    t.ready = t.dev.init();
    if (t.ready) {
      t.dev.setAddress(t.i2c_addr);
      t.dev.setDistanceMode(VL53L1X::Long);
      t.dev.setMeasurementTimingBudget(50000);
      t.dev.startContinuous(50);
    }
    Serial.printf("[TOF] #%u (side=%s, xshut=%s, addr=0x%02X): %s\n",
                  static_cast<unsigned>(i), t.side,
                  t.xshut_src != PCF ? "GPIO" : "PCF", t.i2c_addr,
                  t.ready ? "OK" : "HIBA");
  }

  // 5) fényérzékelő
  if (hasLux) {
    const bool ok = lightMeter.begin(BH1750::CONTINUOUS_HIGH_RES_MODE);
    Serial.printf("[LUX] BH1750: %s\n", ok ? "OK" : "HIBA");
  }
}

// --- crossing ---
void pollCrossings() {
  const uint32_t nowMs = millis();
  for (size_t i = 0; i < tofCount; ++i) {
    TofRuntime &t = tofs[i];
    if (!t.ready) {
      continue;
    }
    // Csak akkor olvasunk, ha van kész mérés, hogy ne blokkoljon. 50 ms-enként jön
    // új minta.
    if (!t.dev.dataReady()) {
      continue;
    }
    const uint16_t mm = t.dev.read(false);
    // timeoutOccurred() olvasáskor törlődik, ezért csak egyszer
    const bool timedOut = t.dev.timeoutOccurred();
    if (TOF_DEBUG) {
      Serial.printf("[TOFRAW] t=%lu side=%s mm=%u st=%u to=%d base=%.0f ev=%d\n",
                    static_cast<unsigned long>(nowMs), t.side, mm,
                    static_cast<unsigned>(t.dev.ranging_data.range_status),
                    timedOut ? 1 : 0, t.baseline_mm, t.in_event ? 1 : 0);
    }
    if (timedOut || mm == 0 || mm > CROSSING_VALID_MAX_MM) {
      continue;  // rossz mérés
    }
    if (!t.baseline_init) {
      t.baseline_mm = static_cast<float>(mm);
      t.baseline_init = true;
      continue;
    }
    const float drop = t.baseline_mm - static_cast<float>(mm);
    if (!t.in_event) {
      if (drop >= CROSSING_MIN_DROP_MM &&
          (nowMs - t.last_event_ms) >= CROSSING_REARM_MS) {
        // hirtelen esés -> valaki előtte van
        t.in_event = true;
        t.last_event_ms = nowMs;
        t.event_min_mm = static_cast<float>(mm);
        if (pendingCount < MAX_TOF) {
          pendingCrossings[pendingCount++] = {t.side, nowMs};
        }
        Serial.printf("[CROSS] side=%s (dist=%u, base=%.0f)\n", t.side, mm,
                      t.baseline_mm);
      } else if (-drop >= CROSSING_MIN_DROP_MM / 2) {
        // hirtelen távolodás (pl. becsukódott az ajtó): alapérték rögtön követi
        t.baseline_mm = static_cast<float>(mm);
      } else {
        // nyugalom: lassú követés
        t.baseline_mm += CROSSING_BASELINE_ALPHA *
                         (static_cast<float>(mm) - t.baseline_mm);
      }
    } else {
      // Vége: a minimumtól legalább a küszöb felével visszament. Az új érték lesz
      // az alapérték (pl. ha közben kinyílt az ajtó).
      const float now_mm = static_cast<float>(mm);
      if (now_mm < t.event_min_mm) {
        t.event_min_mm = now_mm;
      }
      if (now_mm - t.event_min_mm >= CROSSING_MIN_DROP_MM / 2) {
        t.in_event = false;
        if (drop >= CROSSING_MIN_DROP_MM / 2) {
          t.baseline_mm = now_mm;  // új nyugalmi helyzet
          Serial.printf("[CROSS] side=%s uj nyugalmi tavolsag: %u mm\n", t.side, mm);
        }
      } else if ((nowMs - t.last_event_ms) >= CROSSING_SETTLE_MS) {
        // Nem jött vissza (valami ott maradt): az aktuális lesz az alapérték.
        t.baseline_mm = now_mm;
        t.in_event = false;
        Serial.printf("[CROSS] side=%s uj nyugalmi tavolsag: %u mm\n", t.side, mm);
      }
    }
  }
}

// --- jelenlét ---
bool readPir() { return pirPin >= 0 && digitalRead(pirPin) == HIGH; }
bool readRadar() { return radarPin >= 0 && digitalRead(radarPin) == HIGH; }

float readLux() {
  if (hasLux) {
    const float v = lightMeter.readLightLevel();
    if (v >= 0.0F) {
      return v;
    }
  }
  // fényérzékelő nélkül becslés a lámpa szintjéből
  return max(0.0F, ROOM_AMBIENT_LUX + ROOM_LED_MAX_LUX * currentLightLevel / 100.0F);
}

// --- gomb ---
// Normál módban csak szól a vezérlőnek, fallbackben maga kapcsol (toggle).
void publishButton() {
  if (!mqttClient.connected()) {
    return;
  }
  char topic[96];
  snprintf(topic, sizeof(topic), "%s/rooms/%s/button", MQTT_BASE_TOPIC, ROOM_ID);
  mqttClient.publish(topic, "{\"schema_version\":1}", false);
  Serial.println("[BTN] gombnyomas publikalva");
}

void onButtonPressed() {
  if (localFallbackActive) {
    // Fallback toggle. Kézi lekapcsolás a kiürülésig tart, kézi felkapcsolás
    // LOCAL_MANUAL_ON_HOLD_MS-ig.
    localLampOn = !localLampOn;
    localVacantSinceMs = millis();
    localManualOff = !localLampOn;
    localManualOn = localLampOn;
    localManualOnUntilMs = millis() + LOCAL_MANUAL_ON_HOLD_MS;
    setLightTarget(localLampOn ? LOCAL_ON_LEVEL : 0, 300);
    Serial.printf("[BTN] helyi kapcsolas (fallback): %s\n",
                  localLampOn ? "BE" : "KI");
  } else {
    publishButton();  // normál mód: a vezérlő dönt
  }
}

uint32_t lastButtonActionMs = 0;

void pollButton() {
  if (buttonPin < 0) {
    return;
  }
  const int raw = digitalRead(buttonPin);
  if (raw != buttonLastRead) {
    buttonLastRead = raw;
    buttonChangedMs = millis();
  }
  // Debounce: 80 ms stabil, és min. 400 ms két nyomás közt (pattogás ellen).
  if (millis() - buttonChangedMs >= 80 && raw != buttonStable) {
    buttonStable = raw;
    if (buttonStable == LOW && (millis() - lastButtonActionMs) >= 400) {
      lastButtonActionMs = millis();
      onButtonPressed();
    }
  }
}

// --- telemetria v2 ---
// Csak változáskor (vagy életjelkor) küldünk, mert a sok egyforma üzenettől
// ~15 üzenet után eldobta a kapcsolatot.
bool lastSentPir = false;
bool lastSentRadar = false;
int lastSentLight = -1;
uint32_t lastTelemetrySentMs = 0;

void publishTelemetry() {
  if (!mqttClient.connected()) {
    return;
  }
  // NTP nélkül is küldünk, a vezérlő úgyis a beérkezés idejét használja.
  updateLightFade();

  const bool pir = readPir();
  const bool radar = readRadar();
  const int light = static_cast<int>(roundf(currentLightLevel));
  const bool changed =
      pir != lastSentPir || radar != lastSentRadar || light != lastSentLight ||
      pendingCount > 0;  // crossing mindig azonnal
  const bool heartbeat =
      (millis() - lastTelemetrySentMs) >= TELEMETRY_HEARTBEAT_MS;
  if (!changed && !heartbeat) {
    return;  // nincs változás és még nincs életjel -> nem küldünk
  }

  JsonDocument document;
  const uint64_t nowTs = timestampMs();
  const uint32_t nowMillis = millis();
  document["schema_version"] = 2;
  document["timestamp_ms"] = nowTs;
  document["node_id"] = ROOM_ID;
  document["pir"] = pir;
  document["radar_presence"] = radar;
  document["radar_motion"] = 0.0F;  // OUT módban nem kell
  document["illuminance_lux"] = roundf(readLux() * 10.0F) / 10.0F;
  document["light_level"] = light;
  document["source"] = "esp32";

  if (pendingCount > 0) {
    JsonArray arr = document["crossings"].to<JsonArray>();
    for (size_t i = 0; i < pendingCount; ++i) {
      JsonObject o = arr.add<JsonObject>();
      o["side"] = pendingCrossings[i].side;
      // ugyanazon a skálán, mint a timestamp_ms (akkor is, ha közben lett NTP)
      o["ts_ms"] = nowTs - static_cast<uint64_t>(nowMillis - pendingCrossings[i].detected_ms);
    }
  }

  char payload[768];
  const size_t length = serializeJson(document, payload, sizeof(payload));
  if (length == 0 || !mqttClient.publish(telemetryTopic, payload, false)) {
    Serial.println("[MQTT] A telemetria publikalasa sikertelen.");
    return;
  }
  // elküldve, frissítjük az utolsó állapotot
  lastSentPir = pir;
  lastSentRadar = radar;
  lastSentLight = light;
  lastTelemetrySentMs = millis();
  pendingCount = 0;  // elküldött crossingok törlése
  if (LATENCY_LOG) {
    Serial.printf("[LAT] tx pir=%d radar=%d t=%lu\n", pir ? 1 : 0, radar ? 1 : 0,
                  static_cast<unsigned long>(lastTelemetrySentMs));
  }
  Serial.printf("[TX] %s\n", payload);
}

// --- fallback ---
// (az állapota fent van a globálisok közt, mert a gomb is használja)

bool controllerReachable() {
  // A vezérlő akkor él, ha van MQTT és nemrég jött életjel.
  if (!mqttClient.connected()) {
    return false;
  }
  if (!controllerSeen) {
    // Induláskor várunk az első életjelre, de csak a türelmi időig.
    return (millis() - mqttConnectedAtMs) < CONTROLLER_HEARTBEAT_TIMEOUT_MS;
  }
  return (millis() - lastControllerHeartbeatMs) < CONTROLLER_HEARTBEAT_TIMEOUT_MS;
}

void runLocalFallback() {
  if (!ENABLE_LOCAL_FALLBACK) {
    return;
  }
  // Induláskor még ne menjen fallbackbe, különben ide-oda kapcsolgat.
  if (millis() < FALLBACK_BOOT_GRACE_MS) {
    return;
  }

  const bool reachable = controllerReachable();
  if (reachable) {
    if (localFallbackActive) {
      Serial.println("[FALLBACK] vege: a vezerlo ujra elerheto.");
      localFallbackActive = false;
      // Fallback után a legutóbbi parancs alkalmazása, különben a helyi szinten
      // ragadna a lámpa.
      if (haveCommand) {
        setLightTarget(lastCommandLevel, max(lastCommandTransitionMs, 500UL));
      }
    }
    return;  // normál mód
  }

  if (!localFallbackActive) {
    Serial.println("[FALLBACK] AKTIV: a node helyben kapcsol a sajat szenzorbol.");
    localFallbackActive = true;
    // a mostani állapotból indulunk, hogy ne villanjon
    localLampOn = targetLightLevel > 0;
    localVacantSinceMs = millis();
    localManualOff = false;
    localManualOn = false;
  }

  // Saját jelenlétre (PIR vagy radar) fel, kiürülés után LOCAL_OFF_DELAY_MS múlva le.
  // Nincs jóslás.
  const bool present = readPir() || readRadar();
  const bool vacantLong = (millis() - localVacantSinceMs) >= LOCAL_OFF_DELAY_MS;
  if (present) {
    localVacantSinceMs = millis();
  }
  if (localManualOff) {
    if (!present && vacantLong) {
      localManualOff = false;  // kiürült, a következő belépés felkapcsol
    }
    return;
  }
  if (localManualOn && static_cast<int32_t>(millis() - localManualOnUntilMs) >= 0) {
    localManualOn = false;  // kézi tartás lejárt
  }
  if (present) {
    if (!localLampOn) {
      localLampOn = true;
      if (LATENCY_LOG) {
        Serial.printf("[LAT] local_on t=%lu\n", static_cast<unsigned long>(millis()));
      }
      setLightTarget(LOCAL_ON_LEVEL, 500);
    }
  } else if (localLampOn && !localManualOn && vacantLong) {
    localLampOn = false;
    setLightTarget(0, 800);
  }
}

// --- MQTT ---
void onMqttMessage(char *topic, byte *payload, unsigned int length) {
  // 1) vezérlő életjel
  if (strcmp(topic, controllerStatusTopic) == 0) {
    JsonDocument doc;
    if (!deserializeJson(doc, payload, length)) {
      const bool online = doc["online"] | false;
      controllerSeen = true;
      if (online) {
        lastControllerHeartbeatMs = millis();
      } else {
        // A vezérlő leállt (online:false), rögtön fallback.
        lastControllerHeartbeatMs = millis() - CONTROLLER_HEARTBEAT_TIMEOUT_MS;
      }
    }
    return;
  }

  // 2) fényparancs
  if (strcmp(topic, commandTopic) != 0) {
    return;
  }
  JsonDocument document;
  if (deserializeJson(document, payload, length)) {
    Serial.println("[MQTT] Ervenytelen JSON parancs.");
    return;
  }
  const char *roomId = document["room_id"] | "";
  const int level = document["level"] | -1;
  const long transitionMs = document["transition_ms"] | 0L;
  if (strcmp(roomId, ROOM_ID) != 0 || level < 0 || level > 100 ||
      transitionMs < 0 || transitionMs > 60000L) {
    return;
  }
  // Mindig eltesszük, fallback alatt nem alkalmazzuk, csak utána.
  if (LATENCY_LOG) {
    Serial.printf("[LAT] cmd level=%d t=%lu\n", level, static_cast<unsigned long>(millis()));
  }
  haveCommand = true;
  lastCommandLevel = static_cast<uint8_t>(level);
  lastCommandTransitionMs = static_cast<uint32_t>(transitionMs);
  if (localFallbackActive) {
    return;
  }
  setLightTarget(lastCommandLevel, lastCommandTransitionMs);
}

void publishStatus(bool online) {
  JsonDocument document;
  document["schema_version"] = 1;
  document["room_id"] = ROOM_ID;
  document["online"] = online;
  document["ip"] = online ? WiFi.localIP().toString() : "";
  char payload[256];
  const size_t length = serializeJson(document, payload, sizeof(payload));
  if (length > 0) {
    mqttClient.publish(statusTopic, payload, true);
  }
}

void startWifi() {
  Serial.printf("[WIFI] Kapcsolodas: %s\n", WIFI_SSID);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  lastWifiAttemptMs = millis();
}

void maintainWifi() {
  if (WiFi.status() == WL_CONNECTED) {
    return;
  }
  // Újrapróba. Nem hívunk disconnect()-et minden próba előtt, mert az megszakította
  // a folyamatban levő csatlakozást ("sta is connecting" végtelenül). A
  // "sta is connecting" figyelmeztetés nem gond. Minden 3. próbánál teljes reset.
  if (millis() - lastWifiAttemptMs < WIFI_RETRY_INTERVAL_MS) {
    return;
  }
  static uint8_t attempts = 0;
  ++attempts;
  if (attempts % 3 == 0) {
    WiFi.disconnect(true);
    delay(100);
    WiFi.mode(WIFI_STA);
  }
  startWifi();
}

void maintainMqtt() {
  if (WiFi.status() != WL_CONNECTED || mqttClient.connected()) {
    return;
  }
  if (millis() - lastMqttAttemptMs < mqttRetryIntervalMs) {
    return;
  }
  lastMqttAttemptMs = millis();
  Serial.printf("[MQTT] Kapcsolodas: %s:%u\n", MQTT_BROKER_HOST, MQTT_BROKER_PORT);
  const bool connected =
      mqttClient.connect(clientId, MQTT_USERNAME, MQTT_PASSWORD, statusTopic, 1,
                         true, "{\"schema_version\":1,\"online\":false}");
  if (!connected) {
    Serial.printf("[MQTT] Sikertelen, allapot=%d\n", mqttClient.state());
    // Ritkuló újrapróba, hogy ne blokkolja sokszor a loopot.
    mqttRetryIntervalMs = min(mqttRetryIntervalMs * 2, MQTT_RETRY_MAX_INTERVAL_MS);
    return;
  }
  mqttRetryIntervalMs = MQTT_RETRY_INTERVAL_MS;
  mqttConnectedAtMs = millis();
  controllerSeen = false;  // az első státusz dönt
  mqttClient.subscribe(commandTopic, 1);
  mqttClient.subscribe(controllerStatusTopic, 1);  // fallbackhez
  publishStatus(true);
  Serial.printf("[MQTT] Kapcsolodva. Feliratkozas: %s es %s\n", commandTopic,
                controllerStatusTopic);
}

void buildIdentifiers() {
  const uint64_t chipId = ESP.getEfuseMac();
  snprintf(clientId, sizeof(clientId), "esp32-%s-%08lX", ROOM_ID,
           static_cast<unsigned long>(chipId & 0xFFFFFFFFULL));
  snprintf(telemetryTopic, sizeof(telemetryTopic), "%s/rooms/%s/telemetry",
           MQTT_BASE_TOPIC, ROOM_ID);
  snprintf(commandTopic, sizeof(commandTopic), "%s/rooms/%s/light/set",
           MQTT_BASE_TOPIC, ROOM_ID);
  snprintf(statusTopic, sizeof(statusTopic), "%s/rooms/%s/status",
           MQTT_BASE_TOPIC, ROOM_ID);
  snprintf(controllerStatusTopic, sizeof(controllerStatusTopic),
           "%s/controller/status", MQTT_BASE_TOPIC);
}

}  // namespace

void setup() {
  Serial.begin(115200);
  delay(500);

  buildIdentifiers();
  randomSeed(static_cast<uint32_t>(esp_random()));

  setupLightOutput();
  if (LIGHT_SELFTEST_ON_BOOT) {
    runBootSelfTest();
  }

  setupSensorsFromList();

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.persistent(false);
  startWifi();

  configTime(0, 0, NTP_SERVER_PRIMARY, NTP_SERVER_SECONDARY);
  mqttClient.setServer(MQTT_BROKER_HOST, MQTT_BROKER_PORT);
  mqttClient.setCallback(onMqttMessage);
  mqttClient.setBufferSize(MQTT_BUFFER_SIZE);
  mqttClient.setKeepAlive(60);  // nagyobb türelem
  mqttClient.setSocketTimeout(10);

  Serial.printf("[CONFIG] node=%s, kliens=%s, ToF=%u, telemetria=%s\n", ROOM_ID,
                clientId, static_cast<unsigned>(tofCount),
                PUBLISH_TELEMETRY ? "v2 (sajat szenzor)" : "KIKAPCSOLVA");
}

// --- késleltetésmérés (LATENCY_LOG) ---
bool latPrevPir = false;
bool latPrevRadar = false;

void latencyProbe() {
  if (!LATENCY_LOG) {
    return;
  }
  const bool pir = readPir();
  const bool radar = readRadar();
  if (pir && !latPrevPir) {
    Serial.printf("[LAT] pir_edge t=%lu\n", static_cast<unsigned long>(millis()));
  }
  if (radar && !latPrevRadar) {
    Serial.printf("[LAT] radar_edge t=%lu\n", static_cast<unsigned long>(millis()));
  }
  latPrevPir = pir;
  latPrevRadar = radar;
}

void loop() {
  latencyProbe();
  maintainWifi();
  maintainMqtt();
  mqttClient.loop();

  pollButton();
  pollCrossings();
  runLocalFallback();

  updateLightFade();
  driveLight();

  if (PUBLISH_TELEMETRY) {
    const uint32_t nowMs = millis();
    if (nowMs - lastTelemetryMs >= TELEMETRY_INTERVAL_MS) {
      lastTelemetryMs = nowMs;
      publishTelemetry();
    }
  }

  // Még egy loop() a munka után, hogy a keepalive ne essen ki.
  mqttClient.loop();
  delay(2);
}
