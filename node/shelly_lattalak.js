// Lattalak, Shelly 1 Mini Gen4 szkript
//
//  1. light/set -> relé (level >= ON_THRESHOLD: be, különben ki)
//  2. falikapcsoló -> üzenet a szoba button topikjára
//  3. a falikapcsoló magát a relét is kapcsolja (flip mód), így vezérlő nélkül is
//     sima kapcsolóként megy
//
// Shelly webes felületén kell beállítani:
//  - Input típus: Switch (billenő) vagy Button (nyomógomb)
//  - Switch bemeneti mód: flip (billenő) / momentary (nyomógomb)
//  - MQTT: be, szerver, felhasználó, jelszó
//  - Szkript: Run on startup

let ROOM_ID = "dolgozo";  // ugyanaz, mint a vezérlő configjában
let ROOT = "lattalak";  // topik gyökér (system.toml)
let ON_THRESHOLD = 1;  // e fölött (%) be
let DEBUG = true;  // true: eseményeket kiírja a konzolra

let LIGHT_TOPIC = ROOT + "/rooms/" + ROOM_ID + "/light/set";
let BUTTON_TOPIC = ROOT + "/rooms/" + ROOM_ID + "/button";
let BUTTON_PAYLOAD = '{"schema_version":1}';  // ugyanaz, mint az ESP-nél

let buttonBusy = false;  // dupla küldés ellen

function log(s) {
  if (DEBUG) {
    print(s);
  }
}

// ---- 1. light/set -> relé ----

function onLightSet(topic, message) {
  log("light/set: " + message);
  let cmd = null;
  try {
    cmd = JSON.parse(message);
  } catch (e) {
    log("nem JSON, eldobva");
    return;
  }
  if (cmd === null || typeof cmd.level !== "number") {
    log("nincs level mező, eldobva");
    return;
  }
  let on = Math.round(cmd.level) >= ON_THRESHOLD;
  Shelly.call("Switch.Set", { id: 0, on: on }, function (res, err, msg) {
    if (err !== 0) {
      print("Switch.Set hiba: " + err + " " + msg);
    }
  });
}

function subscribeLightSet() {
  MQTT.subscribe(LIGHT_TOPIC, onLightSet);
  print("Feliratkozva: " + LIGHT_TOPIC);
}

// Minden csatlakozáskor feliratkozunk (újra feliratkozás csak lecseréli a callbacket).
MQTT.setConnectHandler(subscribeLightSet);
if (MQTT.isConnected()) {
  subscribeLightSet();
}

// ---- 2. falikapcsoló -> button ----

function publishButton() {
  if (buttonBusy) {
    return;
  }
  buttonBusy = true;
  Timer.set(300, false, function () {
    buttonBusy = false;
  });
  // MQTT nélkül elvész az üzenet, de a kapcsoló attól még működik.
  let ok = MQTT.publish(BUTTON_TOPIC, BUTTON_PAYLOAD, 0, false);
  log("button -> " + BUTTON_TOPIC + " (" + (ok ? "elküldve" : "nincs MQTT") + ")");
}

// billenő: állapotváltás
Shelly.addStatusHandler(function (st) {
  log("status: " + JSON.stringify(st));
  if (st.component === "input:0" && st.delta && typeof st.delta.state === "boolean") {
    publishButton();
  }
});

// nyomógomb: rövid nyomás
Shelly.addEventHandler(function (ev) {
  log("event: " + JSON.stringify(ev));
  if (ev.component === "input:0" && ev.info && ev.info.event === "single_push") {
    publishButton();
  }
});
