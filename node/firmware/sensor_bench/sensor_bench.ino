// Szenzor teszt ESP32-C3 SuperMinire.
//
// Kiírja a soros portra (115200) CSV-ben, mit mérnek a szenzorok. Nincs Wi-Fi/MQTT,
// csak USB.
//
// A gomb lépteti a módot: FENY -> MOZGAS -> JELENLET -> ATHALADAS -> MIND -> vissza.
//
// Sorok: "t_ms,sensor,field,value" (fejléccel). A Serial Monitorból menthető.
//
// Bekötés (WIRING.md):
//   - PIR                 -> digitális jel
//   - radar               -> OUT láb
//   - 2 ToF               -> I2C, XSHUT-tal átcímezve
//   - fényérzékelő        -> I2C
//   - gomb                -> módváltás
// GPIO5 a füzérnek van fenntartva, itt nem használjuk.
//
// Könyvtárak: BH1750 (Christopher Laws), VL53L1X (Pololu).

#include <Arduino.h>
#include <BH1750.h>
#include <VL53L1X.h>
#include <Wire.h>

// --- lábak (WIRING.md) ---
static constexpr uint8_t PIN_I2C_SDA = 6;
static constexpr uint8_t PIN_I2C_SCL = 7;
static constexpr uint8_t PIN_TOF1_XSHUT = 0;  // ToF 1 XSHUT
static constexpr uint8_t PIN_TOF2_XSHUT = 1;  // ToF 2 XSHUT
static constexpr uint8_t PIN_MOTION = 3;  // PIR
static constexpr uint8_t PIN_PRESENCE_OUT = 4;  // radar OUT
static constexpr uint8_t PIN_BUTTON = 9;  // gomb (nem a BOOT)
// static constexpr uint8_t PIN_LAMP_PWM = 5;   // füzérnek fenntartva
// GPIO10: szabad

static constexpr uint8_t TOF1_ADDRESS = 0x2A;  // az elsőt átcímezzük
static constexpr uint8_t TOF2_ADDRESS = 0x29;  // a második marad

static constexpr uint32_t PRINT_INTERVAL_MS = 500;
static constexpr uint32_t BUTTON_DEBOUNCE_MS = 40;

// --- módok (gombbal) ---
enum class Mode : uint8_t { LIGHT = 0, MOTION, PRESENCE, CROSSING, ALL, COUNT };
Mode currentMode = Mode::CROSSING;

const char *modeName(Mode mode) {
  switch (mode) {
    case Mode::LIGHT: return "FENY";
    case Mode::MOTION: return "MOZGAS";
    case Mode::PRESENCE: return "JELENLET";
    case Mode::CROSSING: return "ATHALADAS";
    case Mode::ALL: return "MIND";
    default: return "?";
  }
}

BH1750 lightMeter;
VL53L1X tof1;
VL53L1X tof2;

bool lightReady = false;
bool tof1Ready = false;
bool tof2Ready = false;

uint32_t lastPrintMs = 0;

// gomb debounce, minden lenyomás vált
int buttonStable = HIGH;
int buttonLastRead = HIGH;
uint32_t buttonChangedMs = 0;

void csv(const char *sensor, const char *field, const String &value) {
  Serial.printf("%lu,%s,%s,%s\n", static_cast<unsigned long>(millis()), sensor,
                field, value.c_str());
}

void setupCrossingPair() {
  // Mindkét ToF le, aztán egyesével be és új cím, hogy ne ütközzenek.
  pinMode(PIN_TOF1_XSHUT, OUTPUT);
  pinMode(PIN_TOF2_XSHUT, OUTPUT);
  digitalWrite(PIN_TOF1_XSHUT, LOW);
  digitalWrite(PIN_TOF2_XSHUT, LOW);
  delay(10);

  digitalWrite(PIN_TOF1_XSHUT, HIGH);
  delay(10);
  tof1.setTimeout(500);
  tof1Ready = tof1.init();
  if (tof1Ready) {
    tof1.setAddress(TOF1_ADDRESS);
    tof1.setDistanceMode(VL53L1X::Long);
    tof1.setMeasurementTimingBudget(50000);
    tof1.startContinuous(50);
  }
  csv("ATHALADAS-1", "init", tof1Ready ? "OK" : "HIBA");

  digitalWrite(PIN_TOF2_XSHUT, HIGH);
  delay(10);
  tof2.setTimeout(500);
  tof2Ready = tof2.init();
  if (tof2Ready) {
    tof2.setAddress(TOF2_ADDRESS);
    tof2.setDistanceMode(VL53L1X::Long);
    tof2.setMeasurementTimingBudget(50000);
    tof2.startContinuous(50);
  }
  csv("ATHALADAS-2", "init", tof2Ready ? "OK" : "HIBA");
}

void setupSensors() {
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  setupCrossingPair();

  lightReady = lightMeter.begin(BH1750::CONTINUOUS_HIGH_RES_MODE);
  csv("FENY", "init", lightReady ? "OK" : "HIBA");

  pinMode(PIN_MOTION, INPUT);
  pinMode(PIN_PRESENCE_OUT, INPUT);
  pinMode(PIN_BUTTON, INPUT_PULLUP);
}

void announceMode() {
  csv("MODE", "active", modeName(currentMode));
}

void nextMode() {
  currentMode =
      static_cast<Mode>((static_cast<uint8_t>(currentMode) + 1) %
                        static_cast<uint8_t>(Mode::COUNT));
  announceMode();
}

void pollButton() {
  const int raw = digitalRead(PIN_BUTTON);
  if (raw != buttonLastRead) {
    buttonLastRead = raw;
    buttonChangedMs = millis();
  }
  if (millis() - buttonChangedMs >= BUTTON_DEBOUNCE_MS && raw != buttonStable) {
    buttonStable = raw;
    if (buttonStable == LOW) {  // lenyomás -> következő mód
      nextMode();
    }
  }
}

void printLight() {
  if (lightReady) {
    csv("FENY", "lux", String(lightMeter.readLightLevel(), 1));
  }
}

void printMotion() {
  csv("MOZGAS", "pir", String(digitalRead(PIN_MOTION)));
}

void printPresence() {
  csv("JELENLET", "out", String(digitalRead(PIN_PRESENCE_OUT)));
}

void printCrossing() {
  if (tof1Ready) {
    const uint16_t mm = tof1.read();
    csv("ATHALADAS-1", "dist_mm",
        tof1.timeoutOccurred() ? "timeout" : String(mm));
  }
  if (tof2Ready) {
    const uint16_t mm = tof2.read();
    csv("ATHALADAS-2", "dist_mm",
        tof2.timeoutOccurred() ? "timeout" : String(mm));
  }
}

void printReadings() {
  switch (currentMode) {
    case Mode::LIGHT: printLight(); break;
    case Mode::MOTION: printMotion(); break;
    case Mode::PRESENCE: printPresence(); break;
    case Mode::CROSSING: printCrossing(); break;
    case Mode::ALL:
      printLight();
      printMotion();
      printPresence();
      printCrossing();
      break;
    default: break;
  }
}

void setup() {
  Serial.begin(115200);
  delay(800);
  Serial.println();
  Serial.println("# Szenzor-meropad (ESP32-C3) - CSV kimenet");
  Serial.println("# Gombnyomas: kovetkezo szenzor-mod");
  Serial.println("t_ms,sensor,field,value");  // CSV fejléc
  setupSensors();
  announceMode();
}

void loop() {
  pollButton();
  if (millis() - lastPrintMs >= PRINT_INTERVAL_MS) {
    lastPrintMs = millis();
    printReadings();
  }
}
