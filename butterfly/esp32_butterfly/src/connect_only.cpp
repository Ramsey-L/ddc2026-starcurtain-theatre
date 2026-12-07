#include <Arduino.h>
#include <BLEAdvertisedDevice.h>
#include <BLEClient.h>
#include <BLEDevice.h>
#include <BLEScan.h>
#include <map>
#include <string>

namespace {
constexpr char oldButterfly[] = "90:da:72:94:59:1a";
std::map<std::string, uint8_t> candidates;
BLEClient *clients[2] = {};
std::string addresses[2];
String input;

class ScanResults : public BLEAdvertisedDeviceCallbacks {
  void onResult(BLEAdvertisedDevice device) override {
    const std::string address = device.getAddress().toString().c_str();
    if (address == oldButterfly) return;
    if (candidates.emplace(address, device.getAddressType()).second) {
      const bool nus = device.isAdvertisingService(BLEUUID("6e400001-b5a3-f393-e0a9-e50e24dcca9e"));
      Serial.printf("DEVICE %s RSSI=%d NUS=%d NAME=%s\n", address.c_str(), device.getRSSI(), nus, device.getName().c_str());
    }
  }
};

ScanResults results;

void connectButterfly(const std::string &address) {
  const auto candidate = candidates.find(address);
  if (candidate == candidates.end()) {
    Serial.println("ERR scan for this new butterfly first");
    return;
  }
  for (size_t i = 0; i < 2; ++i) {
    if (clients[i] && clients[i]->isConnected() && addresses[i] == address) {
      Serial.printf("CONNECTED %s\n", address.c_str());
      return;
    }
  }
  for (size_t i = 0; i < 2; ++i) {
    if (!clients[i]) clients[i] = BLEDevice::createClient();
    if (!clients[i]) {
      Serial.println("ERR no BLE client available");
      return;
    }
    if (clients[i]->isConnected()) continue;
    if (clients[i]->connect(BLEAddress(address.c_str()), candidate->second, 8000)) {
      addresses[i] = address;
      Serial.printf("CONNECTED %s\n", address.c_str());
    } else {
      Serial.printf("ERR connect %s\n", address.c_str());
    }
    return;
  }
  Serial.println("ERR both connection slots are in use");
}

void command(String line) {
  line.trim();
  line.toLowerCase();
  if (line == "scan") {
    candidates.clear();
    BLEScan *scan = BLEDevice::getScan();
    scan->clearResults();
    scan->start(8, false);
    Serial.printf("SCAN DONE %u\n", static_cast<unsigned>(candidates.size()));
  } else if (line.startsWith("link ")) {
    connectButterfly(line.substring(5).c_str());
  } else if (line == "links") {
    unsigned count = 0;
    for (size_t i = 0; i < 2; ++i) {
      if (clients[i] && clients[i]->isConnected()) {
        Serial.printf("CONNECTED %s\n", addresses[i].c_str());
        ++count;
      }
    }
    Serial.printf("LINKS %u\n", count);
  } else if (line == "ver") {
    Serial.println("VER CONNECT_ONLY");
  } else if (line.length()) {
    Serial.println("ERR allowed commands: SCAN, LINK, LINKS, VER");
  }
}
}

void setup() {
  Serial.begin(115200);
  BLEDevice::init("ESP32_Butterfly_Link");
  BLEScan *scan = BLEDevice::getScan();
  scan->setActiveScan(true);
  scan->setAdvertisedDeviceCallbacks(&results);
  Serial.println("VER CONNECT_ONLY");
}

void loop() {
  while (Serial.available()) {
    const char character = Serial.read();
    if (character == '\r' || character == '\n') {
      command(input);
      input = "";
    } else if (input.length() < 64) {
      input += character;
    }
  }
  delay(5);
}
