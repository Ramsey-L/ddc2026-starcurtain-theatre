#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include "../../butterfly_voice_kit/protocol/esp_now_protocol.h"

namespace {
constexpr uint8_t broadcastAddress[] = {255, 255, 255, 255, 255, 255};
constexpr uint32_t pairWindowMs = 25000;
constexpr uint32_t lightWindowMs = 30000;
constexpr uint32_t takeoffHoldMs = 3400;
constexpr uint32_t disarmWindowMs = 15000;
constexpr uint32_t bootHeartbeatMs = 60000;
static_assert(sizeof(payload_t) == 28, "Unexpected AERO packet size");
uint32_t startedAt;
uint32_t lastSentAt;
uint32_t disarmDuration;
unsigned queued;
bool ready;
bool pairing;
bool lightTesting;
bool benchTesting;
bool stopping;
String line;

void command() {
  line.trim();
  if (line == "VER") {
    Serial.printf("AERO_PAIR_ONLY %s\n", ready ? "READY CH=1 BENCH_TEST" : "INIT_FAILED");
  } else if (line == "STOP" ||
             (line == "WAKE" && ready && !pairing && !lightTesting && !benchTesting)) {
    pairing = false;
    lightTesting = false;
    benchTesting = false;
    stopping = ready;
    disarmDuration = line == "WAKE" ? bootHeartbeatMs : disarmWindowMs;
    startedAt = millis();
    lastSentAt = startedAt - 20;
    Serial.println(line == "WAKE" ? "WAKE DISARMED 60s" : "DISARM TRANSMIT");
  } else if ((line == "PAIR" || line == "LEDTEST" || line == "BENCH") &&
             ready && !pairing && !lightTesting && !benchTesting && !stopping) {
    startedAt = millis();
    lastSentAt = startedAt - 20;
    queued = 0;
    pairing = line == "PAIR";
    lightTesting = line == "LEDTEST";
    benchTesting = line == "BENCH";
    if (pairing) Serial.println("PAIR WINDOW 25s");
    if (lightTesting) Serial.println("LED TEST 30s");
    if (benchTesting) Serial.println("BENCH START");
  }
}
}

void setup() {
  Serial.begin(115200);
  WiFi.persistent(false);
  if (!WiFi.mode(WIFI_STA) ||
      esp_wifi_set_channel(1, WIFI_SECOND_CHAN_NONE) != ESP_OK ||
      esp_now_init() != ESP_OK) return;
  esp_now_peer_info_t peer{};
  memcpy(peer.peer_addr, broadcastAddress, sizeof(broadcastAddress));
  peer.channel = 1;
  peer.ifidx = WIFI_IF_STA;
  ready = esp_now_add_peer(&peer) == ESP_OK;
}

void loop() {
  while (Serial.available()) {
    const char c = Serial.read();
    if (c == '\r' || c == '\n') {
      command();
      line = "";
    } else if (line.length() < 32) {
      line += c;
    }
  }
  const uint32_t now = millis();
  const uint32_t elapsed = now - startedAt;
  if (pairing && now - startedAt >= pairWindowMs) {
    pairing = false;
    Serial.printf("PAIR END QUEUED=%u\n", queued);
  }
  if (lightTesting && elapsed >= lightWindowMs) {
    lightTesting = false;
    Serial.printf("LED END QUEUED=%u\n", queued);
  }
  if (benchTesting && elapsed >= takeoffHoldMs) {
    benchTesting = false;
    stopping = true;
    startedAt = now;
    disarmDuration = disarmWindowMs;
    Serial.println("DISARM TRANSMIT");
  } else if (stopping && elapsed >= disarmDuration) {
    stopping = false;
    Serial.println("DISARM END");
  }
  if ((pairing || lightTesting || benchTesting || stopping) && now - lastSentAt >= 20) {
    lastSentAt = now;
    payload_t packet{};
    packet.type = pairing ? BROADCAST : JOYSTICK_DATA;
    if (!pairing) {
      auto &joystick = packet.joystick_data;
      joystick.lx = joystick.ly = joystick.rx = joystick.ry = 2048;
      joystick.button3 = benchTesting;
      joystick.button5 = benchTesting;
      joystick.button6 = lightTesting && elapsed % 6000 < 3000;
    }
    if (esp_now_send(broadcastAddress, reinterpret_cast<const uint8_t *>(&packet), sizeof(packet)) == ESP_OK) ++queued;
  }
  delay(1);
}
