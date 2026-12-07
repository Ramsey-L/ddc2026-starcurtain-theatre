/*
 * ESP32 -> Kang_Butterfly BLE 控制固件
 *
 * 硬件: ESP32-D0WD-V3 (ESP32-WROOM-32, 4MB Flash)
 *       MAC 58:2a:bd:d4:51:c0
 *
 * 作用: ESP32 作为 BLE 中央设备(Central)，连接机械蝴蝶的 NUS 服务，
 *       以 20Hz 持续写入 20 字节 ASCII 控制帧。
 *
 * 串口协议 (115200 8N1, 每行以 \n 结束):
 *   PING                     -> PONG
 *   VER                      -> VER <版本>
 *   MAC                      -> MAC <本机蓝牙地址>
 *   SCAN                     -> 扫描 8 秒，逐个输出 DEV <addr> <rssi> <name>
 *   CONNECT [addr]           -> 连接蝴蝶(默认按名称 Kang_Butterfly 匹配)
 *   DISCONNECT               -> 断开
 *   HOLD <ly> <秒>           -> 油门 ly(0-200) 持续指定秒数，之后自动归零
 *   CTRL <lx> <ly> <rx> <ry> [秒]
 *                            -> 四个轴一起设定(各 0-200)；带秒数则限时，
 *                               不带秒数则常驻到下一条 CTRL 或 STOP
 *   RAW <18位数字>           -> 原样发送一帧
 *   STOP                     -> 立即归零
 *   STATUS                   -> 输出连接与统计信息
 *
 * 返回行:
 *   OK <描述>      命令被接受
 *   ERR <描述>     命令被拒绝或执行失败
 *   TELEM <原始>   蝴蝶回传的遥测(约 10Hz)
 *   STAT <k=v ...> 状态快照
 */

#include <Arduino.h>
#include <BLEDevice.h>
#include <BLEScan.h>
#include <BLEAdvertisedDevice.h>
#include <BLEUtils.h>

// ---------------------------------------------------------------- 常量

static const char *FW_VERSION = "1.0.0";

static const char *TARGET_NAME = "Kang_Butterfly";
static const char *TARGET_MAC = "90:da:72:94:59:1a";

static BLEUUID SVC_UUID("6e400001-b5a3-f393-e0a9-e50e24dcca9e");
static BLEUUID WRITE_UUID("6e400002-b5a3-f393-e0a9-e50e24dcca9e");
static BLEUUID NOTIFY_UUID("6e400003-b5a3-f393-e0a9-e50e24dcca9e");

static const uint32_t STREAM_PERIOD_MS = 50;  // 20Hz
static const size_t FRAME_LEN = 20;           // 18 位数字 + CRLF

// ---------------------------------------------------------------- 状态

static BLEClient *g_client = nullptr;
static BLERemoteCharacteristic *g_writeChr = nullptr;
static BLERemoteCharacteristic *g_notifyChr = nullptr;

static volatile bool g_connected = false;
static volatile int g_lx = 0;
static volatile int g_ly = 0;
static volatile int g_rx = 0;
static volatile int g_ry = 0;
static volatile uint32_t g_holdUntil = 0;
static volatile bool g_forever = false;  // CTRL 不带秒数时持续生效
static volatile uint32_t g_frames = 0;
static volatile uint32_t g_writes = 0;
static volatile uint32_t g_errors = 0;
static volatile uint32_t g_notifs = 0;
static volatile int g_sentLy = 0;

static char g_telem[80] = "";
static volatile bool g_telemFresh = false;

// ---------------------------------------------------------------- 工具

static void clampLy(int &v) {
  if (v < 0) v = 0;
  if (v > 200) v = 200;
}

static void clampAx(int &v) {
  if (v < 0) v = 0;
  if (v > 200) v = 200;
}

// 18 位数字: LX(3) LY(3) RX(3) RY(3) A B C D E F + CRLF = 20 字节
static void buildFrame(char *out, int ly) {
  snprintf(out, 24, "%03d%03d%03d%03d%d%d%d%d%d%d\r\n",
           g_lx, ly, g_rx, g_ry, 0, 0, 0, 0, 0, 0);
}

static void notifyCallback(BLERemoteCharacteristic *chr, uint8_t *data,
                           size_t len, bool isNotify) {
  size_t n = len < sizeof(g_telem) - 1 ? len : sizeof(g_telem) - 1;
  memcpy(g_telem, data, n);
  // 去掉尾部 CR/LF，方便打印
  while (n > 0 && (g_telem[n - 1] == '\r' || g_telem[n - 1] == '\n')) {
    n--;
  }
  g_telem[n] = 0;
  g_notifs++;
  // 回调上下文不能打印（会与主循环抢串口），只置标志由 loop 输出
  g_telemFresh = true;
}

// ---------------------------------------------------------------- 20Hz 发送任务

static void streamTask(void *param) {
  TickType_t last = xTaskGetTickCount();
  char frame[24];

  for (;;) {
    if (g_connected && g_writeChr != nullptr) {
      if (!g_forever && g_holdUntil != 0 &&
          (int32_t)(millis() - g_holdUntil) >= 0) {
        // 限时到期：四个轴一起归零，避免残留转向
        g_holdUntil = 0;
        g_lx = 0;
        g_ly = 0;
        g_rx = 0;
        g_ry = 0;
      }
      bool active = g_forever || (g_holdUntil != 0);
      int ly = active ? g_ly : 0;

      buildFrame(frame, ly);
      g_sentLy = ly;
      g_frames++;
      if (g_writeChr->writeValue((uint8_t *)frame, FRAME_LEN, false)) {
        g_writes++;
      } else {
        g_errors++;
      }
    }
    vTaskDelayUntil(&last, pdMS_TO_TICKS(STREAM_PERIOD_MS));
  }
}

// ---------------------------------------------------------------- 连接

static bool doConnect(BLEAddress addr) {
  if (g_client != nullptr) {
    g_client->disconnect();
    delete g_client;
    g_client = nullptr;
  }
  g_writeChr = nullptr;
  g_notifyChr = nullptr;
  g_connected = false;
  g_forever = false;
  g_holdUntil = 0;

  Serial.printf("OK 正在连接 %s\n", addr.toString().c_str());

  g_client = BLEDevice::createClient();

  if (!g_client->connect(addr)) {
    Serial.println("ERR 连接失败");
    delete g_client;
    g_client = nullptr;
    return false;
  }

  BLERemoteService *svc = g_client->getService(SVC_UUID);
  if (svc == nullptr) {
    Serial.println("ERR 未找到 NUS 服务 6e400001");
    g_client->disconnect();
    return false;
  }

  g_writeChr = svc->getCharacteristic(WRITE_UUID);
  if (g_writeChr == nullptr) {
    Serial.println("ERR 未找到写特征值 6e400002");
    g_client->disconnect();
    return false;
  }
  Serial.printf("OK 写特征值 %s\n", g_writeChr->getUUID().toString().c_str());

  g_notifyChr = svc->getCharacteristic(NOTIFY_UUID);
  if (g_notifyChr != nullptr && g_notifyChr->canNotify()) {
    // 先看描述符是否被枚举到（CCCD 0x2902）
    std::map<std::string, BLERemoteDescriptor *> *descs =
        g_notifyChr->getDescriptors();
    Serial.printf("DBG 通知特征值描述符数=%u\n",
                  descs ? (unsigned)descs->size() : 0u);

    g_notifyChr->registerForNotify(notifyCallback);
    Serial.printf("OK 通知特征值 %s\n", g_notifyChr->getUUID().toString().c_str());

    // 兜底：手动再写一次 CCCD，绕过库内静默失败
    BLERemoteDescriptor *cccd =
        g_notifyChr->getDescriptor(BLEUUID((uint16_t)0x2902));
    if (cccd != nullptr) {
      uint8_t on[2] = {0x01, 0x00};
      bool ok = cccd->writeValue(on, 2, false);
      Serial.printf("DBG 手动写 CCCD %s\n", ok ? "成功" : "失败");
    } else {
      Serial.println("DBG 未找到 CCCD 描述符");
    }
    Serial.printf("DBG MTU=%u\n", g_client->getMTU());
  } else {
    Serial.println("WARN 无通知特征值，遥测不可用");
  }

  g_connected = true;
  g_holdUntil = 0;
  g_ly = 0;
  g_frames = 0;
  g_writes = 0;
  g_errors = 0;
  Serial.println("OK 已连接，开始 20Hz 发送");
  return true;
}

// ---------------------------------------------------------------- 扫描

static bool g_scanHit = false;
static BLEAddress g_scanAddr("00:00:00:00:00:00");

class ScanCallback : public BLEAdvertisedDeviceCallbacks {
  void onResult(BLEAdvertisedDevice dev) {
    String name = dev.getName().c_str();
    String addr = dev.getAddress().toString().c_str();
    Serial.printf("DEV %s %d %s\n", addr.c_str(), dev.getRSSI(),
                  name.length() ? name.c_str() : "-");

    if (!g_scanHit) {
      bool matchName = name.equalsIgnoreCase(TARGET_NAME);
      bool matchMac = addr.equalsIgnoreCase(TARGET_MAC);
      if (matchName || matchMac) {
        g_scanHit = true;
        g_scanAddr = dev.getAddress();
        Serial.printf("OK 命中目标 %s RSSI=%d\n", addr.c_str(), dev.getRSSI());
      }
    }
  }
};

static void doScan(uint32_t seconds) {
  BLEScan *scan = BLEDevice::getScan();
  ScanCallback cb;
  scan->setAdvertisedDeviceCallbacks(&cb, true);
  scan->setActiveScan(true);
  scan->setInterval(100);
  scan->setWindow(99);

  g_scanHit = false;
  Serial.printf("OK 开始扫描 %lu 秒\n", (unsigned long)seconds);
  scan->start(seconds, false);
  scan->clearResults();
  scan->setAdvertisedDeviceCallbacks(nullptr, true);

  if (!g_scanHit) {
    Serial.println("ERR 未发现 Kang_Butterfly");
  }
}

// ---------------------------------------------------------------- 串口命令

static String g_line;

static void printStatus() {
  Serial.printf("STAT connected=%d lx=%d ly=%d rx=%d ry=%d sent_ly=%d "
                "frames=%lu writes=%lu "
                "errors=%lu notifs=%lu uptime=%lu\n",
                g_connected ? 1 : 0, g_lx, g_ly, g_rx, g_ry, g_sentLy,
                (unsigned long)g_frames,
                (unsigned long)g_writes, (unsigned long)g_errors,
                (unsigned long)g_notifs, (unsigned long)(millis() / 1000));
}

static void handleCommand(String cmd) {
  cmd.trim();
  if (cmd.length() == 0) return;

  String upper = cmd;
  upper.toUpperCase();

  if (upper == "PING") {
    Serial.println("PONG");
    return;
  }
  if (upper == "VER") {
    Serial.printf("VER %s\n", FW_VERSION);
    return;
  }
  if (upper == "MAC") {
    Serial.printf("MAC %s\n", BLEDevice::getAddress().toString().c_str());
    return;
  }
  if (upper == "STATUS") {
    printStatus();
    return;
  }
  if (upper == "SCAN") {
    doScan(8);
    return;
  }
  if (upper.startsWith("CONNECT")) {
    String arg = cmd.substring(7);
    arg.trim();
    if (arg.length() > 0) {
      doConnect(BLEAddress(arg));
      return;
    }
    doScan(10);
    if (!g_scanHit) return;
    doConnect(g_scanAddr);
    return;
  }
  if (upper == "DISCONNECT") {
    g_connected = false;
    g_holdUntil = 0;
    g_forever = false;
    if (g_client != nullptr) {
      g_client->disconnect();
    }
    Serial.println("OK 已断开");
    return;
  }
  if (upper == "STOP") {
    g_ly = 0;
    g_lx = 0;
    g_rx = 0;
    g_ry = 0;
    g_holdUntil = 0;
    Serial.println("OK 已归零");
    return;
  }
  if (upper.startsWith("CTRL")) {
    int lx = g_lx, ly = g_ly, rx = g_rx, ry = g_ry;
    int secs = 0;
    int n = sscanf(cmd.c_str(), "CTRL %d %d %d %d %d", &lx, &ly, &rx, &ry, &secs);
    if (n < 4) {
      Serial.println("ERR 用法: CTRL <lx> <ly> <rx> <ry> [秒]");
      return;
    }
    clampAx(lx);
    clampLy(ly);
    clampAx(rx);
    clampAx(ry);
    g_lx = lx;
    g_ly = ly;
    g_rx = rx;
    g_ry = ry;
    if (secs > 0) {
      g_holdUntil = millis() + (uint32_t)secs * 1000UL;
      g_forever = false;
    } else {
      g_holdUntil = 0;
      g_forever = true;  // 不设期限，直到下一条 CTRL 或 STOP
    }
    Serial.printf("OK ctrl lx=%d ly=%d rx=%d ry=%d %s\n", lx, ly, rx, ry,
                  secs > 0 ? "限时" : "常驻");
    return;
  }
  if (upper.startsWith("HOLD")) {
    int ly = 0;
    int secs = 0;
    if (sscanf(cmd.c_str(), "HOLD %d %d", &ly, &secs) < 1) {
      Serial.println("ERR 用法: HOLD <ly 0-200> [秒]");
      return;
    }
    clampLy(ly);
    if (secs <= 0) secs = 3;
    g_ly = ly;
    g_forever = false;
    g_holdUntil = millis() + (uint32_t)secs * 1000UL;
    Serial.printf("OK hold ly=%d %d秒\n", ly, secs);
    return;
  }
  if (upper.startsWith("RAW")) {
    String payload = cmd.substring(3);
    payload.trim();
    if (payload.length() != 18) {
      Serial.printf("ERR RAW 需要 18 位数字，收到 %u 位\n", payload.length());
      return;
    }
    if (!g_connected || g_writeChr == nullptr) {
      Serial.println("ERR 尚未连接");
      return;
    }
    char buf[24];
    snprintf(buf, sizeof(buf), "%s\r\n", payload.c_str());
    if (g_writeChr->writeValue((uint8_t *)buf, FRAME_LEN, false)) {
      Serial.println("OK RAW 已发送");
    } else {
      Serial.println("ERR RAW 写入失败");
    }
    return;
  }

  Serial.printf("ERR 未知命令: %s\n", cmd.c_str());
}

// ---------------------------------------------------------------- 主程序

void setup() {
  Serial.begin(115200);
  delay(300);

  Serial.println();
  Serial.println("=== ESP32 Butterfly BLE Controller ===");
  Serial.printf("固件版本 %s\n", FW_VERSION);

  BLEDevice::init("ESP32_Butterfly_Ctrl");
  Serial.printf("MAC %s\n", BLEDevice::getAddress().toString().c_str());
  Serial.printf("目标 %s / %s\n", TARGET_NAME, TARGET_MAC);
  Serial.println("输入 PING 测试，输入 CONNECT 连接蝴蝶");

  xTaskCreatePinnedToCore(streamTask, "stream", 4096, nullptr, 2, nullptr, 1);
}

void loop() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      if (g_line.length() > 0) {
        handleCommand(g_line);
        g_line = "";
      }
    } else if (g_line.length() < 64) {
      g_line += c;
    }
  }

  if (g_telemFresh) {
    g_telemFresh = false;
    Serial.printf("TELEM %s\n", g_telem);
  }

  if (g_connected && g_client != nullptr && !g_client->isConnected()) {
    g_connected = false;
    g_holdUntil = 0;
    Serial.println("ERR 连接已断开");
  }

  delay(5);
}
